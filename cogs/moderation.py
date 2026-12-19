"""Mod commands, automatic moderation and the mod log. Every action is saved as a case."""
import logging
import re
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import config, lookup

log = logging.getLogger("mod")
SPAM_MESSAGES, SPAM_SECONDS = 6, 5
STRIKES = 3
MASS_PING = 8  # people mentioned in one message
COPY_CHANNELS, COPY_SECONDS = 3, 120  # the same post in this many channels within this long is a hacked account
STAFF_COPY_CHANNELS = 6  # staff do post one notice in a few channels
GIF = re.compile(r"https?://(?:[\w-]+\.)*(?:tenor|giphy|klipy)\.com/\S+", re.I)  # what Discord's GIF button sends
LONG_TEXT = 40  # shorter messages without a link or picture are never treated as copies
POSTING = ("send_messages", "send_messages_in_threads", "create_public_threads")  # what /lockdown turns off
INVITE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/[\w-]+", re.I)
DURATION = re.compile(r"(\d+)\s*([smhdw])", re.I)
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> int:
    """'1h30m' -> 5400. Returns 0 if it isn't a duration."""
    text = text.strip()
    if not re.fullmatch(rf"(?:{DURATION.pattern}\s*)+", text, re.I):
        return 0
    return sum(int(n) * UNITS[u.lower()] for n, u in DURATION.findall(text))


def full_text(message: discord.Message) -> str:
    """What it says, forwarded messages included."""
    return "\n".join([message.content, *(s.content for s in message.message_snapshots)]).strip()


def all_files(message: discord.Message) -> list[discord.Attachment]:
    return [*message.attachments, *(a for s in message.message_snapshots for a in s.attachments)]


def load_words(extra: list[str] = ()) -> re.Pattern | None:
    """badwords.txt plus the ones added with /blockword."""
    file = config.ROOT / "badwords.txt"
    words = [w.strip() for w in file.read_text(encoding="utf-8").splitlines() if w.strip()] if file.exists() else []
    words += extra
    # Whole words, also ones that start or end with a symbol. Plurals count. "maine" keeps a cat breed off the list.
    return re.compile(rf"(?<!maine[ -])(?<!\w)(?:{'|'.join(map(re.escape, words))})(?:s|es)?(?!\w)", re.I) if words else None


class Moderation(commands.Cog):
    """Moderation"""

    def __init__(self, bot):
        self.bot = bot
        self.words = load_words()
        self.recent: dict[int, deque] = defaultdict(lambda: deque(maxlen=SPAM_MESSAGES))
        self.posts: dict[int, deque] = defaultdict(lambda: deque(maxlen=10))
        self.stopping: set[int] = set()  # accounts being dealt with right now
        self.locking = False
        self.report_menu = app_commands.ContextMenu(name="Report message", callback=self.report)

    async def cog_load(self):
        await self.load()
        self.bot.tree.add_command(self.report_menu)
        self.end_bans.start()

    async def load(self) -> None:
        self.words = load_words(await self.bot.db.get("words", []))

    async def cog_unload(self):
        self.bot.tree.remove_command(self.report_menu.name, type=self.report_menu.type)
        self.end_bans.cancel()

    async def log_action(self, guild, user, mod, action: str, reason: str) -> int:
        case = await self.bot.db.add_case(user.id, mod.id, action, reason)
        if channel := lookup.channel(guild, "modlog"):
            embed = discord.Embed(title=f"Case {case}: {action}", color=config.AMBER, timestamp=discord.utils.utcnow())
            embed.add_field(name="Member", value=f"{lookup.name(user, staff=True) if getattr(user, 'name', '') else f'<@{user.id}>'} (`{user.id}`)")
            embed.add_field(name="By", value=lookup.names(guild, f"<@{mod.id}>", staff=True))
            embed.add_field(name="Reason", value=reason[:1000], inline=False)
            await channel.send(embed=embed)
        return case

    @staticmethod
    def check_rank(ctx: commands.Context, member: discord.Member) -> None:
        if member == ctx.guild.owner or member.top_role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
            raise commands.CheckFailure
        if member.top_role >= ctx.guild.me.top_role:
            raise commands.BotMissingPermissions(["a higher role"])

    @staticmethod
    async def tell(user, text: str) -> None:
        try:
            await user.send(text)
        except discord.HTTPException:
            pass  # DMs closed

    # --- automatic ---
    def blocked(self, text: str) -> bool:
        """For commands that make the bot repeat what someone typed."""
        return bool(self.words and self.words.search(text) or INVITE.search(text))

    def exempt(self, message: discord.Message) -> bool:
        if not self.bot.is_home(message.guild) or message.author.bot or not isinstance(message.author, discord.Member):
            return True
        if isinstance(message.channel, discord.Thread) and message.channel.owner_id == self.bot.user.id:
            return True  # tickets: people quote what they're reporting
        return message.channel.permissions_for(message.author).manage_messages

    async def check_text(self, message: discord.Message) -> bool:
        """Remove banned words, invites and mass pings. True if the message was removed."""
        text = full_text(message)
        if self.words and self.words.search(text):
            await message.delete()
            await self.strike(message, "Banned word")
            return True
        if INVITE.search(text):
            await message.delete()
            await message.channel.send(f"{message.author.mention}, no server invites here.", delete_after=8)
            return True
        if len(set(message.raw_mentions)) >= MASS_PING:
            await message.delete()
            await self.quiet(message.author, 10, "Mass ping")
            await self.log_action(message.guild, message.author, self.bot.user, "Timeout (10m)", "Mass ping")
            return True
        return False

    async def quiet(self, member: discord.Member, minutes: int, reason: str) -> bool:
        """Time someone out and tell them why. False if their role is too high for that."""
        until = discord.utils.utcnow() + timedelta(minutes=minutes)
        try:
            await member.timeout(until, reason=reason)
        except discord.Forbidden:
            return False
        await self.tell(member, f"You can't post in {member.guild.name} until {discord.utils.format_dt(until, 'f')}: {reason}")
        return True

    def is_copied(self, message: discord.Message, channels: int = COPY_CHANNELS, now: float | None = None) -> bool:
        """The same link, picture or long text in several channels at once. Hacked accounts post scams that way."""
        now, text, files = now or time.monotonic(), full_text(message), all_files(message)
        if not files and (GIF.fullmatch(text) or not text):
            return False
        if not (files or message.message_snapshots or "http" in text.lower() or len(text) >= LONG_TEXT):
            return False
        post = (text.lower(), tuple(sorted(a.size for a in files)))
        seen = self.posts[message.author.id]
        seen.append((now, message.channel.id, post))
        return len({where for at, where, what in seen if what == post and now - at < COPY_SECONDS}) >= channels

    async def stop_copies(self, message: discord.Message) -> None:
        member = message.author
        self.posts.pop(member.id, None)
        self.stopping.add(member.id)  # the rest of the burst is still coming in
        try:
            reason = "Posted the same thing in several channels. The account may be hacked."
            stopped = await self.quiet(member, 24 * 60, reason)
            await self.clean_up(message, COPY_SECONDS)
        finally:
            self.stopping.discard(member.id)
        await self.log_action(message.guild, member, self.bot.user, "Timeout (1d)" if stopped else "Posts removed", reason)
        mods = lookup.role(message.guild, config.MOD_ROLE)
        if channel := lookup.channel(message.guild, "modlog"):
            await channel.send(
                f"{mods.mention if mods else ''} {member.mention} posted the same thing in several channels, "
                "so I deleted it. "
                + ("They're timed out for a day. `/untimeout` if it was harmless, `/ban` if it wasn't." if stopped else
                   "**Their role is too high for me to time them out, so someone has to check that account now.**"),
                allowed_mentions=discord.AllowedMentions(roles=True, users=False),
            )

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        message, before = payload.message, payload.cached_message
        edited = message.edited_at  # pinning an old message sends this event too, and that isn't the author's doing
        if not edited or discord.utils.utcnow() - edited > timedelta(minutes=5):
            return
        if self.exempt(message) or (before and before.content == message.content):
            return
        try:
            await self.check_text(message)
        except discord.HTTPException as e:
            log.error("Edited message not checked in #%s: %s", message.channel, e)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.id in self.stopping:
            return
        try:
            # Before the exemption, because a mod's account can be hacked too.
            if self.bot.is_home(message.guild) and not message.author.bot and isinstance(message.author, discord.Member) \
                    and message.author.id != message.guild.owner_id:
                staff = message.author.guild_permissions.manage_messages
                if self.is_copied(message, STAFF_COPY_CHANNELS if staff else COPY_CHANNELS):
                    return await self.stop_copies(message)
            if self.exempt(message):
                return
            if await self.check_text(message):
                return
            if self.is_spam(message.author.id):
                await self.quiet(message.author, 10, "Spam")
                await self.clean_up(message)
                await self.log_action(message.guild, message.author, self.bot.user, "Timeout (10m)", "Spam")
        except discord.HTTPException as e:
            log.error("Automod failed in #%s: %s", message.channel, e)

    async def clean_up(self, message: discord.Message, seconds: int = 30) -> None:
        """Remove the whole burst, also when it was spread over several channels."""
        since = discord.utils.utcnow() - timedelta(seconds=seconds)

        def burst(m: discord.Message) -> bool:
            return m.guild == message.guild and m.author == message.author and m.created_at > since

        for channel in {m.channel for m in self.bot.cached_messages if burst(m)} | {message.channel}:
            try:
                await channel.purge(limit=50, check=burst)
            except discord.HTTPException as e:
                log.warning("Spam not removed from #%s: %s", channel, e)

    def is_spam(self, user_id: int, now: float | None = None) -> bool:
        now = now or time.monotonic()
        times = self.recent[user_id]
        times.append(now)
        if len(times) == SPAM_MESSAGES and now - times[0] < SPAM_SECONDS:
            times.clear()
            return True
        return False

    async def strike(self, message: discord.Message, reason: str) -> None:
        member, since = message.author, time.time() - 30 * 86400
        await self.log_action(message.guild, member, self.bot.user, "Strike", reason)
        row = await self.bot.db.one(
            "SELECT COUNT(*) n FROM cases WHERE user_id = ?1 AND action = 'Strike' AND created > ?2 AND id > "
            "COALESCE((SELECT MAX(id) FROM cases WHERE user_id = ?1 AND action IN ('Ban', 'Strike limit')), 0)",
            member.id, since,
        )
        if row["n"] >= STRIKES:
            # A word filter can't read context, so a person decides on bans.
            await self.quiet(member, 24 * 60, f"{STRIKES} strikes")
            await self.log_action(
                message.guild, member, self.bot.user, "Strike limit",
                f"{STRIKES} strikes in 30 days. Timed out for a day. Use /history to review and /ban if it's deserved.",
            )
        else:
            await message.channel.send(
                f"{member.mention}, watch the language. Strike {row['n']} of {STRIKES}.", delete_after=10
            )

    # --- commands ---
    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    async def warn(self, ctx, member: discord.Member, *, reason: str):
        """Warn a member and save it."""
        self.check_rank(ctx, member)
        await ctx.defer()
        case = await self.log_action(ctx.guild, member, ctx.author, "Warning", reason)
        await self.tell(member, f"You were warned in {ctx.guild.name}: {reason}")
        await ctx.send(f"Warned {member.mention}. Case {case}.")

    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.describe(duration="Like 10m, 2h or 1d. 28 days at most.")
    async def timeout(self, ctx, member: discord.Member, duration: str, *, reason: str = "No reason given"):
        """Stop a member from talking for a while."""
        self.check_rank(ctx, member)
        seconds = parse_duration(duration)
        if not 0 < seconds <= 28 * 86400:
            raise commands.BadArgument("Use a duration like 10m, 2h or 1d, up to 28d.")
        await ctx.defer()
        await member.timeout(timedelta(seconds=seconds), reason=f"{ctx.author}: {reason}"[:512])
        await self.tell(member, f"You're timed out in {ctx.guild.name} for {duration}: {reason}")
        await self.log_action(ctx.guild, member, ctx.author, f"Timeout ({duration})", reason)
        await ctx.send(f"{member.mention} is timed out for {duration}.")

    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    async def untimeout(self, ctx, member: discord.Member):
        """End a timeout early."""
        self.check_rank(ctx, member)
        await ctx.defer()
        await member.timeout(None, reason=str(ctx.author))
        await self.log_action(ctx.guild, member, ctx.author, "Timeout removed", "Ended early")
        await ctx.send(f"{member.mention} can talk again.")

    @commands.hybrid_command()
    @commands.has_permissions(kick_members=True)
    @app_commands.default_permissions(kick_members=True)
    async def kick(self, ctx, member: discord.Member, *, reason: str = "No reason given"):
        """Kick a member."""
        self.check_rank(ctx, member)
        await ctx.defer()
        await self.tell(member, f"You were kicked from {ctx.guild.name}: {reason}")
        await member.kick(reason=f"{ctx.author}: {reason}"[:512])
        await self.log_action(ctx.guild, member, ctx.author, "Kick", reason)
        await ctx.send(f"Kicked {member}.")

    @commands.hybrid_command()
    @commands.has_permissions(ban_members=True)
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(duration="Like 1d or 2w. Leave empty for a permanent ban.", delete="Also delete what they posted")
    @app_commands.choices(delete=[
        app_commands.Choice(name="Nothing", value=0), app_commands.Choice(name="Last hour", value=3600),
        app_commands.Choice(name="Last day", value=86400), app_commands.Choice(name="Last 7 days", value=604800),
    ])
    async def ban(self, ctx, user: discord.User, reason: str = "No reason given", duration: str = None, delete: int = 0):
        """Ban someone, for good or for a while, even if they already left."""
        seconds = parse_duration(duration) if duration else 0
        if duration and not 0 < seconds <= 365 * 86400:
            raise commands.BadArgument("Use a duration like 1d or 2w, up to a year.")
        member = ctx.guild.get_member(user.id)
        if member:
            self.check_rank(ctx, member)
        await ctx.defer()
        if member:
            await self.tell(member, f"You were banned from {ctx.guild.name}{f' for {duration}' if duration else ''}: {reason}")
        await ctx.guild.ban(user, reason=f"{ctx.author}: {reason}"[:512], delete_message_seconds=delete)
        if seconds:
            await self.bot.db.run("INSERT OR REPLACE INTO tempbans VALUES (?, ?)", user.id, time.time() + seconds)
        else:
            await self.bot.db.run("DELETE FROM tempbans WHERE user_id = ?", user.id)
        await self.log_action(ctx.guild, user, ctx.author, "Ban", reason + (f" (for {duration})" if duration else ""))
        await ctx.send(f"Banned {user}{f' for {duration}' if duration else ''}.")

    @tasks.loop(minutes=1)
    async def end_bans(self):
        guild = self.bot.home
        if not guild or guild.unavailable:
            return
        try:
            for row in await self.bot.db.all("SELECT user_id FROM tempbans WHERE until <= ?", time.time()):
                user = discord.Object(row["user_id"])
                try:
                    await guild.unban(user, reason="Temporary ban is over")
                    if channel := lookup.channel(guild, "modlog"):
                        who = lookup.name(await self.bot.fetch_user(user.id), staff=True)
                        await channel.send(f"{who} can join again, because their temporary ban is over.", allowed_mentions=discord.AllowedMentions.none())
                except discord.NotFound:
                    pass  # already unbanned by hand
                except discord.HTTPException as e:
                    log.error("Couldn't lift the ban on %s: %s", user.id, e)
                    continue  # try again next round
                await self.bot.db.run("DELETE FROM tempbans WHERE user_id = ?", user.id)
        except Exception:
            log.exception("Temporary ban round failed")

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        if self.bot.is_home(guild):  # unbans made in Discord itself too, so an old timer can't lift a later ban
            await self.bot.db.run("DELETE FROM tempbans WHERE user_id = ?", user.id)

    @end_bans.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command()
    @commands.has_permissions(ban_members=True)
    @app_commands.default_permissions(ban_members=True)
    async def unban(self, ctx, user: discord.User):
        """Lift a ban."""
        await ctx.defer()
        await ctx.guild.unban(user, reason=str(ctx.author))
        await self.bot.db.run("DELETE FROM tempbans WHERE user_id = ?", user.id)
        await self.log_action(ctx.guild, user, ctx.author, "Unban", "Ban lifted")
        await ctx.send(f"Unbanned {user}.")

    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    async def history(self, ctx, user: discord.User = None):
        """Show a member's cases."""
        user = user or ctx.author
        rows = await self.bot.db.all("SELECT * FROM cases WHERE user_id = ? ORDER BY id DESC LIMIT 15", user.id)
        lines = [f"`{r['id']}` **{r['action']}** <t:{int(r['created'])}:R>: {r['reason'][:80]}" for r in rows]
        embed = discord.Embed(title=f"Cases for {user}", description="\n".join(lines) or "Clean record.", color=config.AMBER)
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    async def delcase(self, ctx, case: int):
        """Remove a case, strikes included."""
        row = await self.bot.db.one("SELECT * FROM cases WHERE id = ?", case)
        if not row:
            raise commands.BadArgument("No case with that number.")
        if row["user_id"] == ctx.author.id:
            raise commands.CheckFailure
        if member := ctx.guild.get_member(row["user_id"]):
            self.check_rank(ctx, member)
        await ctx.defer(ephemeral=True)
        await self.bot.db.run("DELETE FROM cases WHERE id = ?", case)
        if channel := lookup.channel(ctx.guild, "modlog"):
            await channel.send(
                lookup.names(ctx.guild, f"{ctx.author.mention} removed case {case} ({row['action']}) from <@{row['user_id']}>: ", staff=True)
                + row["reason"][:500],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await ctx.send(f"Case {case} removed.", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_messages=True)
    @app_commands.default_permissions(manage_messages=True)
    async def clear(self, ctx, amount: commands.Range[int, 1, 200], member: discord.Member = None):
        """Delete recent messages, from everyone or one person."""
        await ctx.defer(ephemeral=True)
        left = amount

        def wanted(m: discord.Message) -> bool:
            nonlocal left
            if left and (member is None or m.author == member):
                left -= 1
                return True
            return False

        gone = await ctx.channel.purge(limit=amount if not member else 500, check=wanted)
        if channel := lookup.channel(ctx.guild, "modlog"):
            await channel.send(
                f"{lookup.name(ctx.author, staff=True)} cleared {len(gone)} messages in {ctx.channel.mention}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await ctx.send(f"Deleted {len(gone)} messages.", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_channels=True)
    @app_commands.default_permissions(manage_channels=True)
    async def slowmode(self, ctx, seconds: commands.Range[int, 0, 21600]):
        """Set slowmode here. 0 turns it off."""
        await ctx.channel.edit(slowmode_delay=seconds)
        await ctx.send(f"Slowmode is {seconds}s." if seconds else "Slowmode is off.")

    @commands.hybrid_command()
    @commands.has_permissions(manage_channels=True)
    @app_commands.default_permissions(manage_channels=True)
    async def lock(self, ctx):
        """Lock this channel, or unlock it if it's locked."""
        rules = ctx.channel.overwrites_for(ctx.guild.default_role)
        locking = rules.send_messages is not False
        rules.send_messages = False if locking else None
        await ctx.channel.set_permissions(ctx.guild.default_role, overwrite=rules, reason=str(ctx.author))
        await ctx.send("Channel locked." if locking else "Channel unlocked.")

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def lockdown(self, ctx):
        """Stop everyone from posting, in every channel. Run it again to undo."""
        await ctx.defer()
        if self.locking:  # a second admin a moment later must not undo the first one
            return await ctx.send("Lockdown is already being changed. Wait for that to finish.")
        self.locking = True
        try:
            await ctx.send(await self.toggle_lockdown(ctx.guild, str(ctx.author)))
        finally:
            self.locking = False

    async def toggle_lockdown(self, guild: discord.Guild, by: str) -> str:
        saved, failed = await self.bot.db.get("lockdown"), set()
        locking = saved is None
        if locking:
            saved, everyone = {}, guild.default_role
            members = lookup.role(guild, config.MEMBER_ROLE) or everyone
            for channel in [*guild.text_channels, *guild.voice_channels]:
                can = channel.permissions_for(members)
                if not (can.view_channel and can.send_messages):
                    continue  # read-only already, which keeps tickets in #support working
                for who in {everyone, members}:
                    rules = channel.overwrites_for(who)
                    if who == everyone or any(getattr(rules, p) for p in POSTING):
                        saved[f"{channel.id}:{who.id}"] = [getattr(rules, p) for p in POSTING]
            await self.bot.db.set("lockdown", saved)  # saved first, so it can always be undone
        mine = guild.me.guild_permissions
        for key, values in saved.items():
            if locking:  # naming a thread permission the bot lacks makes Discord refuse the whole change
                values = [False if p == "send_messages" or getattr(mine, p) else v for p, v in zip(POSTING, values)]
            if not await self.set_posting(guild, key, values, by):
                failed.add(key.split(":")[0])
        if not locking and not failed:
            await self.bot.db.set("lockdown", None)
        channels = {key.split(":")[0] for key in saved}
        text = f"🔒 Locked {len(channels - failed)} channels. Run `/lockdown` again to undo." if locking \
            else "🔓 Lockdown is mostly over. Run it again to retry the rest." if failed else "🔓 Lockdown is over."
        return text + (f" {len(failed)} channels couldn't be changed." if failed else "")

    @staticmethod
    async def set_posting(guild: discord.Guild, key: str, values: list, by: str) -> bool:
        channel, who = guild.get_channel(int(key.split(":")[0])), guild.get_role(int(key.split(":")[1]))
        if not channel or not who:
            return True  # deleted since
        rules = channel.overwrites_for(who)
        if all(getattr(rules, p) == v for p, v in zip(POSTING, values)):
            return True  # already like that: never locked, or undone before
        rules.update(**dict(zip(POSTING, values)))
        try:
            await channel.set_permissions(who, overwrite=None if rules.is_empty() else rules, reason=by)
            return True
        except discord.HTTPException as e:
            log.warning("Lockdown skipped #%s: %s", channel, e)
            return False

    @commands.hybrid_command()
    @commands.has_permissions(moderate_members=True)
    @app_commands.default_permissions(moderate_members=True)
    async def note(self, ctx, user: discord.User, *, text: commands.Range[str, 1, 1000]):
        """Save a private note about someone. They aren't told."""
        await ctx.defer(ephemeral=True)
        case = await self.log_action(ctx.guild, user, ctx.author, "Note", text)
        await ctx.send(f"Saved as case {case}.", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_nicknames=True)
    @app_commands.default_permissions(manage_nicknames=True)
    async def nick(self, ctx, member: discord.Member, *, name: commands.Range[str, 1, 32] = None):
        """Change a nickname. Leave the name empty to reset it."""
        self.check_rank(ctx, member)
        await member.edit(nick=name, reason=str(ctx.author))
        await ctx.send(f"{member.mention} is now **{name or member.global_name or member.name}**.", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_roles=True)
    @app_commands.default_permissions(manage_roles=True)
    async def role(self, ctx, member: discord.Member, role: discord.Role):
        """Give someone a role, or take it away if they have it."""
        if role.is_default() or role.managed:
            raise commands.BadArgument("That role can't be given by hand.")
        if role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
            raise commands.CheckFailure
        if role >= ctx.guild.me.top_role:
            raise commands.BotMissingPermissions(["a higher role"])
        had = role in member.roles
        await (member.remove_roles if had else member.add_roles)(role, reason=str(ctx.author))
        await ctx.send(f"{'Took' if had else 'Gave'} **{role.name}** {'from' if had else 'to'} {member.mention}.", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(word="Leave empty to see the list")
    async def blockword(self, ctx, *, word: commands.Range[str, 3, 40] = None):
        """Block a word, or unblock it if it's already blocked."""
        words = await self.bot.db.get("words", [])
        if word is None:
            return await ctx.send(f"Blocked here: ||{', '.join(words)}||" if words else "No words added yet.", ephemeral=True)
        word = word.strip().lower()
        if len(word) < 3:
            raise commands.BadArgument("Use at least 3 letters.")
        if (always := load_words()) and always.search(word):
            raise commands.BadArgument("That one is always blocked. It's in the bot's own list, so I can't change it here.")
        removing = word in words
        words = [w for w in words if w != word] if removing else [*words, word]
        if len(words) > 200:
            raise commands.BadArgument("That's 200 words already. Remove one first.")
        await self.bot.db.set("words", words)
        self.words = load_words(words)
        await ctx.send(f"||{word}|| is {'allowed again' if removing else 'blocked now'}.", ephemeral=True)

    async def report(self, interaction: discord.Interaction, message: discord.Message):
        """Right-click a message > Apps > Report message."""
        channel = lookup.channel(interaction.guild, "modlog") if self.bot.is_home(interaction.guild) else None
        if not channel:
            return await interaction.response.send_message("Reports aren't set up here.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        new = await self.bot.db.run("INSERT OR IGNORE INTO reports VALUES (?, ?)", message.id, interaction.user.id)
        if not new.rowcount:
            return await interaction.followup.send("You already reported that one.", ephemeral=True)
        first = (await self.bot.db.one("SELECT COUNT(*) n FROM reports WHERE message_id = ?", message.id))["n"] == 1
        embed = discord.Embed(title="Reported message", description=lookup.names(interaction.guild, full_text(message), staff=True)[:3500] or "*No text*", color=0xEF4444)
        embed.add_field(name="Author", value=lookup.name(message.author, staff=True))
        embed.add_field(name="Reported by", value=lookup.name(interaction.user, staff=True))
        embed.add_field(name="Where", value=f"[{message.channel.mention}]({message.jump_url})")
        mods = lookup.role(interaction.guild, config.MOD_ROLE)
        files = []
        try:  # a copy, in case the author deletes it
            files = [await a.to_file(spoiler=True) for a in all_files(message)[:3] if a.size < 8_000_000] if first else []
        except discord.HTTPException as e:
            log.warning("Reported files not copied: %s", e)
        await channel.send(  # one ping per message, however many people report it
            mods.mention if mods and first else None, embed=embed, files=files,
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
        await interaction.followup.send("Sent to the mods. Thanks.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Moderation(bot))
