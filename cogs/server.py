"""/setup: shows what it would change, then applies it only after you press the button."""
import asyncio
import io
import json
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from core import config, lookup
from core.blueprint import LAYOUT, ROLES, RULES, STAFF_ROLES, Cat, Ch, Ro

log = logging.getLogger("setup")
ASSETS = config.ROOT / "assets"


def find(items, want: Ch | Ro | Cat, taken: set[int]):
    """First unclaimed item whose name matches, trying the exact name before aliases."""
    for name in (want.name, *getattr(want, "aliases", ())):
        for item in items:
            if item.id not in taken and lookup.plain(item.name) == lookup.plain(name):
                taken.add(item.id)
                return item
    return None


def plan(guild: discord.Guild) -> dict:
    """Match the blueprint to what's there. Reads only."""
    taken: set[int] = set()
    roles = [(want, find([r for r in guild.roles if not r.managed and not r.is_default()], want, taken)) for want in ROLES]
    cats = []
    for cat in LAYOUT:
        channels = []
        for want in cat.channels:
            pool = guild.voice_channels if want.voice else guild.text_channels
            old = find(pool, want, taken)
            if old or not want.optional:
                channels.append((want, old))
        cats.append((cat, find(guild.categories, cat, taken), channels))
    others = [c for c in guild.channels if c.id not in taken and not isinstance(c, discord.CategoryChannel)]
    return {"roles": roles, "cats": cats, "others": others}


def channel_changes(want: Ch, old, category) -> dict:
    """Only the settings that differ, so the preview and the edit always agree. A topic someone wrote is kept."""
    new = {}
    if old.name != want.name:
        new["name"] = want.name
    if not category or old.category_id != category.id:
        new["category"] = category
    if want.topic and not want.voice and not old.topic:
        new["topic"] = want.topic
    return new


def role_changes(want: Ro, old: discord.Role) -> dict:
    return {"name": want.name} if old.name != want.name else {}


def members_can(guild: discord.Guild, channel) -> discord.Permissions:
    """What a normal member can do there. Members all get the Viewers role, which can have its own rules."""
    return channel.permissions_for(lookup.role(guild, config.MEMBER_ROLE) or guild.default_role)


def can_post(guild: discord.Guild, channel) -> bool:
    return members_can(guild, channel).send_messages


def describe(guild: discord.Guild, p: dict) -> str:
    labels = {"category": "moved", "topic": "new topic"}
    has_icons = "ROLE_ICONS" in guild.features
    out = [f"SETUP PREVIEW FOR {guild.name}", "Nothing is deleted.",
           "Where members can no longer post, staff need Administrator or their own permission in that channel.",
           "", "CHANNELS"]
    for cat, have, channels in p["cats"]:
        was = "new category" if not have else "already here" if have.name == cat.name else f"was {have.name}"
        out.append(f"\n[{cat.name}] {was}{', hidden from members' if cat.staff else ''}")
        for want, old in channels:
            if not old:
                out.append(f"  + create  {want.name}")
                continue
            changes = channel_changes(want, old, have)
            notes = [labels[k] for k in changes if k in labels]
            if want.read_only and can_post(guild, old):
                notes.append("MEMBERS CAN NO LONGER POST")
            if cat.staff and members_can(guild, old).view_channel:
                notes.append("NOW HIDDEN FROM MEMBERS")
            title = f"{old.name}  ->  {want.name}" if "name" in changes else want.name
            out.append(f"  {'~ change' if changes or notes else '= keep  '} {title}{'  (' + ', '.join(notes) + ')' if notes else ''}")
    out += ["", "ROLES"]
    for want, old in p["roles"]:
        if not old:
            out.append(f"  + create  {want.name}")
            continue
        changes = role_changes(want, old)
        notes = ["new icon"] if has_icons else []
        if (changes or has_icons) and old >= guild.me.top_role:
            notes.append("CAN'T CHANGE: drag my role above it first")
        title = f"{old.name}  ->  {want.name}" if "name" in changes else want.name
        out.append(f"  {'~ change' if changes or notes else '= keep  '} {title}{'  (' + ', '.join(notes) + ')' if notes else ''}")
    out += ["", "NOT IN THE PLAN (left exactly as they are, check if any are useless)"]
    for c in p["others"]:
        last = getattr(c, "last_message_id", None)
        when = discord.utils.snowflake_time(last).strftime("last message %Y-%m-%d") if last else "no messages"
        out.append(f"  ? {c.name}  ({c.category or 'no category'}, {when if hasattr(c, 'last_message_id') else c.type})")
    return "\n".join(out)


def snapshot(guild: discord.Guild) -> str:
    """Names, places and permissions before the change, so it can be put back."""
    return json.dumps({
        "channels": [{
            "id": c.id, "name": c.name, "type": str(c.type), "position": c.position,
            "category": c.category_id, "topic": getattr(c, "topic", None),
            "slowmode": getattr(c, "slowmode_delay", None), "user_limit": getattr(c, "user_limit", None),
            "overwrites": {str(t.id): [o.pair()[0].value, o.pair()[1].value] for t, o in c.overwrites.items()},
        } for c in guild.channels],
        "roles": [{
            "id": r.id, "name": r.name, "color": r.color.value, "hoist": r.hoist,
            "position": r.position, "permissions": r.permissions.value,
            "icon": str(r.display_icon) if r.display_icon else None,
        } for r in guild.roles],
    }, indent=1, ensure_ascii=False)


def role_order(guild: discord.Guild, created: list[tuple[Ro, discord.Role]], viewers: discord.Role | None) -> dict:
    """Place new roles only. Roles that were already there keep their order.

    New staff roles go on top, new community roles just above Viewers, so a bought or
    earned role never ends up above someone who moderates.
    """
    new_ids = {r.id for _, r in created}
    ladder = [r for r in sorted(guild.roles, reverse=True)
              if r < guild.me.top_role and not r.is_default() and r.id not in new_ids]
    staff = [r for want, r in created if want.name in STAFF_ROLES]
    community = [r for want, r in created if want.name not in STAFF_ROLES]
    at = next((i for i, r in enumerate(ladder) if viewers and r.id == viewers.id), len(ladder))
    ladder[at:at] = community
    # Number every role, the ones above the bot too and in the same order. A new role starts at the bottom without
    # moving the others up, so numbering only the part below the bot would count past the bot's own place.
    top = [r for r in sorted(guild.roles) if not r < guild.me.top_role and r.id not in new_ids]
    return {r: i for i, r in enumerate([*reversed(staff + ladder), *top], 1)}


class Confirm(discord.ui.View):
    def __init__(self, cog: "Server", user_id: int):
        super().__init__(timeout=600)
        self.cog, self.user_id = cog, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(label="Apply this setup", style=discord.ButtonStyle.success)
    async def apply(self, interaction: discord.Interaction, _):
        self.stop()
        if self.cog.running:
            return await interaction.response.edit_message(content="Setup is already running.", view=None)
        self.cog.running = True
        try:
            await interaction.response.edit_message(content="Working. This takes a few minutes.", view=None)
            problems = await self.cog.apply(interaction.guild)
            text = "Setup finished." if not problems else "Finished, except:\n" + "\n".join(f"- {p}" for p in problems)
        except Exception:
            log.exception("Setup stopped early")
            text = "Setup stopped early because of an error. Nothing was deleted. Run it again to finish the rest."
        finally:
            self.cog.running = False
        try:
            await interaction.followup.send(text[:1900], ephemeral=True)
        except discord.HTTPException:  # the reply window is 15 minutes
            if channel := lookup.channel(interaction.guild, "modlog"):
                await channel.send(text[:1900])

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", view=None, attachments=[])


class Server(commands.Cog):
    """Server setup"""

    def __init__(self, bot):
        self.bot = bot
        self.running = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.guild is not None and interaction.guild == self.bot.home

    setup_group = app_commands.Group(
        name="setup",
        description="Build the server layout",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    @setup_group.command(name="server", description="Preview the new layout, then choose whether to apply it")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_server(self, interaction: discord.Interaction):
        guild = interaction.guild
        files = [
            discord.File(io.BytesIO(describe(guild, plan(guild)).encode()), "preview.txt"),
            discord.File(io.BytesIO(snapshot(guild).encode()), "backup-before-setup.json"),
        ]
        await interaction.response.send_message(
            "Here's what would change, plus a backup of the current layout. Nothing gets deleted.",
            files=files, view=Confirm(self, interaction.user.id), ephemeral=True,
        )

    @setup_group.command(name="panels", description="Post the rules, role picker, ticket panel and shop")
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_panels(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        posted, problems = await self.panels(interaction.guild)
        text = f"Posted: {', '.join(posted) or 'nothing'}."
        await interaction.followup.send("\n".join([text, *(f"- {p}" for p in problems)])[:1900], ephemeral=True)

    async def apply(self, guild: discord.Guild) -> list[str]:
        backup = config.DATA_DIR / "backups" / time.strftime("setup-%Y%m%d-%H%M%S.json")
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(snapshot(guild), encoding="utf-8")
        p, problems = plan(guild), []

        async def attempt(label: str, coro):
            try:
                return await coro
            except discord.HTTPException as e:
                log.warning("%s: %s", label, e)
                problems.append(f"{label}: {e.text or e}")
                return None

        # --- roles ---
        has_icons = "ROLE_ICONS" in guild.features
        roles: dict[str, discord.Role] = {}
        created = []
        for want, old in p["roles"]:
            icon = {}
            if has_icons:
                file = ASSETS / "roles" / want.icon
                icon["display_icon"] = file.read_bytes() if want.icon and file.exists() else want.emoji
            if old:
                roles[want.name] = old
                changes = {**role_changes(want, old), **icon}
                if changes and old >= guild.me.top_role:
                    problems.append(f"Role {old.name}: it's above mine, so drag my role to the top and run this again")
                elif changes:
                    await attempt(f"Role {old.name}", old.edit(reason="Server setup", **changes))
            else:
                new = await attempt(f"Role {want.name}", guild.create_role(
                    name=want.name, color=discord.Color(want.color), hoist=want.hoist, reason="Server setup",
                    permissions=discord.Permissions(**dict.fromkeys(want.perms, True)), **icon,
                ))
                if new:
                    roles[want.name] = new
                    created.append((want, new))
        # New roles, plus ranks that an unfinished run left under Viewers.
        low, new_ids = roles.get(config.MEMBER_ROLE), {r.id for _, r in created}
        place = [(want, r) for want in ROLES if (r := roles.get(want.name)) and (
            r.id in new_ids or low and r < low and want.name.startswith(("Level ", "Legend ", "Super ", "Supporter")))]
        if place:
            await attempt("Role order", guild.edit_role_positions(role_order(guild, place, low), reason="Server setup"))

        # --- channels ---
        mods, viewers = roles.get(config.MOD_ROLE), roles.get(config.MEMBER_ROLE)
        can_ping = guild.me.guild_permissions.mention_everyone
        if not can_ping:
            problems.append("I don't have Mention Everyone, so the live alert won't notify anyone until I do")

        def staff_only(target) -> dict:
            """Hide from members, keeping every other permission already set there."""
            rules = dict(target.overwrites) if target else {}
            for who, show in ((guild.me, True), (mods, True), (guild.default_role, False)):
                if who:
                    rule = rules.get(who, discord.PermissionOverwrite())
                    rule.update(view_channel=show, **({"send_messages": True} if show else {}))
                    rules[who] = rule
            if viewers in rules:  # an allow on the member role would win over the line above
                rules[viewers].update(view_channel=False)
            return rules

        order = []
        for cat, have, channels in p["cats"]:
            if not have:
                have = await attempt(f"Category {cat.name}", guild.create_category(
                    cat.name, overwrites=staff_only(None) if cat.staff else {}, reason="Server setup",
                ))
            else:
                changes = {"name": cat.name} if have.name != cat.name else {}
                if cat.staff and members_can(guild, have).view_channel:
                    changes["overwrites"] = staff_only(have)
                if changes:
                    await attempt(f"Category {cat.name}", have.edit(reason="Server setup", **changes))
            if not have:
                continue
            order.append((have, []))
            modlog = next((old for want, old in channels if old and lookup.plain(want.name) == config.CHANNELS["modlog"]), None)
            for want, old in channels:
                if old:
                    changes = channel_changes(want, old, have)
                    if cat.staff and members_can(guild, old).view_channel:  # one that's hidden keeps its own list
                        changes["overwrites"] = staff_only(old)
                    if changes:
                        await attempt(f"Channel {old.name}", old.edit(reason="Server setup", **changes))
                    channel = old
                else:
                    make = guild.create_voice_channel if want.voice else guild.create_text_channel
                    extra = {} if want.voice else {"topic": want.topic}
                    if cat.staff:  # the same people who can see the mod log
                        extra["overwrites"] = staff_only(modlog)
                    channel = await attempt(f"Channel {want.name}", make(want.name, category=have, reason="Server setup", **extra))
                if not channel:
                    continue
                order[-1][1].append(channel)
                if want.read_only:
                    await self.lock(guild, channel, want, can_ping, attempt)
                await asyncio.sleep(0.3)
        await attempt("Channel order", self.sort(guild, order))
        _, failed = await self.panels(guild)
        return problems + failed

    @staticmethod
    async def lock(guild, channel, want: Ch, can_ping: bool, attempt) -> None:
        """Members can read but not post. Only these flags change."""
        mine = channel.overwrites_for(guild.me)
        mine.update(view_channel=True, send_messages=True, embed_links=True, attach_files=True)
        if can_ping:
            mine.update(mention_everyone=True)
        members = channel.overwrites_for(guild.default_role)
        members.update(send_messages=False, create_public_threads=False, create_private_threads=False)
        if lookup.plain(want.name) == config.CHANNELS["support"]:  # tickets are threads in here
            mine.update(create_private_threads=True, send_messages_in_threads=True, manage_threads=True)
            members.update(send_messages_in_threads=True)
        if await attempt(f"My access to {want.name}", channel.set_permissions(guild.me, overwrite=mine)) is None \
                and channel.overwrites_for(guild.me).send_messages is False:
            return  # don't close a channel the bot can't post in
        await attempt(f"Permissions {want.name}", channel.set_permissions(guild.default_role, overwrite=members))
        viewers = lookup.role(guild, config.MEMBER_ROLE)
        if viewers and (theirs := channel.overwrites_for(viewers)).send_messages:
            theirs.update(send_messages=False)
            await attempt(f"Permissions {want.name}", channel.set_permissions(viewers, overwrite=theirs))

    @staticmethod
    async def sort(guild: discord.Guild, order) -> None:
        """Put everything in the planned order with one request instead of one per channel."""
        planned = {c.id for c, _ in order}
        cats = [c for c, _ in order] + [c for c in guild.categories if c.id not in planned]
        payload = [{"id": c.id, "position": i} for i, c in enumerate(cats)]
        ours = {c.id for _, chans in order for c in chans}
        for cat, chans in order:
            rest = [c for c in cat.channels if c.id not in ours]  # not in the plan: after the rest, same order
            payload += [{"id": c.id, "position": i} for i, c in enumerate([*chans, *rest])]
        await guild._state.http.bulk_channel_update(guild.id, payload, reason="Server setup")

    async def panels(self, guild: discord.Guild) -> tuple[list[str], list[str]]:
        posted, problems = [], []
        rules = discord.Embed(title="Server rules", color=config.VIOLET, description="\n\n".join(
            f"**{i}. {title}**\n{text}" for i, (title, text) in enumerate(RULES, 1)
        ))
        for key, post in (
            ("rules", {"embed": rules}),
            ("roles", dict(zip(("embed", "view"), self.bot.get_cog("Roles").panel()))),
            ("support", dict(zip(("embed", "view"), self.bot.get_cog("Tickets").panel()))),
            ("shop", await self.bot.get_cog("Shop").panel()),
        ):
            channel = lookup.channel(guild, key)
            if not channel:
                problems.append(f"No {config.CHANNELS.get(key, key)} channel for its panel")
                continue
            try:
                await self.post_panel(channel, key, **post)
                posted.append(channel.name)
            except discord.HTTPException as e:
                problems.append(f"Panel in {channel.name}: {e.text or e}")
        return posted, problems

    async def post_panel(self, channel, key: str, file: discord.File | None = None, **post) -> None:
        if old := await self.bot.db.get(f"panel:{key}"):  # update in place instead of stacking copies
            try:
                return await channel.get_partial_message(old).edit(**post, attachments=[file] if file else [])
            except discord.NotFound:
                pass
        if file:
            file.reset()  # the try above may have read it
        message = await channel.send(**post, **({"file": file} if file else {}))
        await self.bot.db.set(f"panel:{key}", message.id)


async def setup(bot):
    await bot.add_cog(Server(bot))
