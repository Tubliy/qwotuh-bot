"""Server log for the mods: deleted and edited messages, joins, leaves, roles and channels."""
import logging
import time
from collections import deque
from datetime import timedelta

import discord
from discord.ext import commands

from cogs.moderation import all_files, full_text
from core import config, lookup

log = logging.getLogger("logs")
NEW_ACCOUNT_DAYS = 7
RAID_JOINS, RAID_SECONDS = 10, 30
RED, GRAY = 0xEF4444, 0x6B7280


# Staff commands that change something without making a case.
STAFF = {"lock", "lockdown", "slowmode", "role", "nick", "clear", "qset", "doublecoins", "blockword", "golive", "delcase", "drop"}


class PauseInvites(discord.ui.View):
    """On raid alerts. Moderators can't use /lockdown, so this is their brake."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Pause invites for an hour", style=discord.ButtonStyle.danger, custom_id="raid:pause")
    async def pause(self, interaction: discord.Interaction, _):
        if not interaction.permissions.moderate_members:
            return await interaction.response.send_message("Only mods can do that.", ephemeral=True)
        await interaction.response.defer()
        until = discord.utils.utcnow() + timedelta(hours=1)
        try:
            await interaction.guild.edit(invites_disabled_until=until, reason=f"Raid, {interaction.user}")
        except discord.HTTPException as e:
            return await interaction.followup.send(f"Discord didn't allow it: {e.text or e}", ephemeral=True)
        await interaction.followup.send(f"{interaction.user.mention} paused invites until {discord.utils.format_dt(until, 't')}.")


class Logs(commands.Cog):
    """Server log"""

    def __init__(self, bot):
        self.bot = bot
        self.joins: deque[float] = deque(maxlen=RAID_JOINS)

    async def cog_load(self):
        self.bot.add_view(PauseInvites())

    async def write(
        self, guild, title: str, text: str, color: int = GRAY, key: str = "serverlog", ping: str | None = None, view=None,
    ):
        channel = lookup.channel(guild, key)
        if not channel:
            return
        embed = discord.Embed(title=title, description=lookup.names(guild, text, staff=True)[:4000], color=color, timestamp=discord.utils.utcnow())
        try:
            await channel.send(ping, embed=embed, view=view, allowed_mentions=discord.AllowedMentions(roles=bool(ping), users=False))
        except discord.HTTPException as e:
            log.warning("Server log not written: %s", e)

    def skip(self, message: discord.Message) -> bool:
        if not self.bot.is_home(message.guild) or message.author.bot:
            return True
        mods = lookup.role(message.guild, config.MOD_ROLE)  # mods read this log, so nothing they can't see goes in it
        return bool(mods and not message.channel.permissions_for(mods).view_channel)

    # --- messages ---
    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if self.skip(message):
            return
        files = "\n".join(a.filename for a in all_files(message))
        await self.write(
            message.guild, "Message deleted",
            f"{message.author.mention} in {message.channel.mention}\n\n{full_text(message) or '*No text*'}"
            + (f"\n\nFiles: {files}" if files else ""), RED,
        )

    @commands.Cog.listener()
    async def on_bulk_message_delete(self, messages: list[discord.Message]):
        """/clear and spam clean-ups."""
        kept = [m for m in messages if not self.skip(m)]
        if kept:
            lines = "\n".join(f"{m.author.mention}: {full_text(m)[:200] or '*No text*'}" for m in kept)
            await self.write(kept[0].guild, f"{len(kept)} messages deleted", f"In {kept[0].channel.mention}\n\n{lines}", RED)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if self.skip(after) or before.content == after.content:
            return
        await self.write(
            after.guild, "Message edited",
            f"{after.author.mention} in {after.channel.mention} ([jump]({after.jump_url}))\n\n"
            f"**Before**\n{before.content[:1800] or '*No text*'}\n\n**After**\n{after.content[:1800] or '*No text*'}",
            config.AMBER,
        )

    # --- members ---
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not self.bot.is_home(member.guild):
            return
        if self.is_raid(time.monotonic()):  # first, because the log posts below can be held up
            mods = lookup.role(member.guild, config.MOD_ROLE)
            await self.write(
                member.guild, "Possible raid",
                f"{RAID_JOINS} people joined within {RAID_SECONDS} seconds. If they aren't real, pause invites below. "
                "An admin can stop everyone from posting with `/lockdown`.",
                RED, "modlog", mods.mention if mods else None, PauseInvites(),
            )
        age = (discord.utils.utcnow() - member.created_at).days
        note = f"\n⚠️ New account, made {age} days ago" if age < NEW_ACCOUNT_DAYS else ""
        cases = (await self.bot.db.one("SELECT COUNT(*) n FROM cases WHERE user_id = ?", member.id))["n"]
        note += f"\n⚠️ Has {cases} earlier case{'s' if cases > 1 else ''}. See `/history`" if cases else ""
        await self.write(member.guild, "Member joined", f"{lookup.name(member, staff=True)}{note}", config.GREEN)

    def is_raid(self, now: float) -> bool:
        self.joins.append(now)
        if len(self.joins) == RAID_JOINS and now - self.joins[0] < RAID_SECONDS:
            self.joins.clear()
            return True
        return False

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if self.bot.is_home(member.guild):
            roles = ", ".join(r.name for r in member.roles if not r.is_default()) or "none"
            await self.write(member.guild, "Member left", f"{lookup.name(member, staff=True)}\nRoles: {roles}")

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if not self.bot.is_home(after.guild):
            return
        if before.nick != after.nick:
            await self.write(
                after.guild, "Nickname changed", f"{after.mention}: {before.nick or '*none*'} → {after.nick or '*none*'}",
            )

    # --- server ---
    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        """What staff do by hand in Discord. The bot's own commands already log themselves."""
        if not self.bot.is_home(entry.guild) or entry.user_id == self.bot.user.id or not entry.user_id:
            return
        does, by, target = discord.AuditLogAction, f"by <@{entry.user_id}>", entry.target
        action = {does.ban: "Ban", does.unban: "Unban", does.kick: "Kick"}.get(entry.action)
        if entry.action == does.member_update and hasattr(entry.after, "timed_out_until"):
            until = entry.after.timed_out_until
            action = f"Timeout (until {until:%b %d %H:%M} UTC)" if until else "Timeout removed"
        if action and target:
            await self.bot.get_cog("Moderation").log_action(
                entry.guild, target, discord.Object(entry.user_id), action, entry.reason or "Done by hand, no reason given",
            )
        elif entry.action == does.member_role_update and target and target.id != entry.user_id:
            added, removed = (" ".join(f"<@&{r.id}>" for r in getattr(side, "roles", [])) for side in (entry.after, entry.before))
            changes = (f"\nAdded: {added}" if added else "") + (f"\nRemoved: {removed}" if removed else "")
            await self.write(entry.guild, "Roles changed", f"<@{target.id}> {by}{changes}")
        elif entry.action == does.channel_create:
            await self.write(entry.guild, "Channel created", f"<#{target.id}> {by}")
        elif entry.action == does.channel_delete:
            await self.write(entry.guild, "Channel deleted", f"**{entry.before.name}** {by}", RED)
        elif entry.action == does.role_delete:
            await self.write(entry.guild, "Role deleted", f"**{entry.before.name}** {by}", RED)
        elif entry.action == does.bot_add:
            await self.write(entry.guild, "⚠️ Bot added", f"<@{target.id}> {by}. Remove it if nobody expected this.", RED)
        elif entry.action in (does.role_create, does.role_update) and self.made_admin(entry):
            await self.write(entry.guild, "⚠️ Role became Administrator", f"<@&{target.id}> {by}", RED)

    @commands.Cog.listener()
    async def on_command_completion(self, ctx: commands.Context):
        if self.bot.is_home(ctx.guild) and ctx.command.name in STAFF:
            used = " ".join(f"{k}: {v}" for k, v in ctx.kwargs.items() if v is not None)
            await self.write(ctx.guild, "Staff command", f"{ctx.author.mention} used `/{ctx.command.name}` in {ctx.channel.mention}\n{used}")

    @staticmethod
    def made_admin(entry: discord.AuditLogEntry) -> bool:
        now, was = getattr(entry.after, "permissions", None), getattr(entry.before, "permissions", None)
        return bool(now and now.administrator and not (was and was.administrator))


async def setup(bot):
    await bot.add_cog(Logs(bot))
