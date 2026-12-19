"""Highlights board, suggestions, saved answers, sticky notes, away status and birthdays."""
import asyncio
import datetime as dt
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.moderation import all_files, full_text
from core import config, lookup

log = logging.getLogger("community")
STAR = "⭐"
STARS_NEEDED = 4
LINK = re.compile(r"https?://[^\s<>|]+")
EMOJI = re.compile(r"<a?:[\w\\]+:\d+>")  # a custom emoji, after its underscores were escaped
STICKY_GAP = 15  # seconds between reposts, so a busy chat doesn't hit rate limits
BIRTHDAY_COINS = 5000
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")


class Community(commands.Cog):
    """Community"""

    def __init__(self, bot):
        self.bot = bot
        self.star_lock, self.sticky_lock = asyncio.Lock(), asyncio.Lock()
        self.sticky_at: dict[int, float] = {}
        self.sticky_wait: set[int] = set()

    async def cog_load(self):
        await self.load()
        self.birthdays.start()

    async def load(self) -> None:
        self.away = {r["user_id"]: r["reason"] for r in await self.bot.db.all("SELECT * FROM away")}
        self.stickies = {r["channel_id"]: r["text"] for r in await self.bot.db.all("SELECT * FROM stickies")}

    async def cog_unload(self):
        self.birthdays.cancel()

    def check_text(self, text: str) -> None:
        if self.bot.get_cog("Moderation").blocked(text):
            raise commands.BadArgument("I'm not posting that.")

    # --- highlights ---
    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self.star(payload)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self.star(payload)

    async def star(self, payload: discord.RawReactionActionEvent) -> None:
        guild = self.bot.home
        if str(payload.emoji) != STAR or not guild or payload.guild_id != guild.id:
            return
        board = lookup.channel(guild, "highlights")
        channel = guild.get_channel_or_thread(payload.channel_id)
        if not board or not channel or channel == board or not channel.permissions_for(guild.default_role).view_channel \
                or getattr(channel, "type", None) == discord.ChannelType.private_thread:
            return  # nothing private ends up on a public board
        try:
            async with self.star_lock:
                message = await channel.fetch_message(payload.message_id)
                count = next((r.count for r in message.reactions if str(r.emoji) == STAR), 0)
                row = await self.bot.db.one("SELECT post_id FROM stars WHERE message_id = ?", message.id)
                if row:  # only the number, or someone could swap their link after it got here
                    post = await board.fetch_message(row["post_id"])
                    await post.edit(content=re.sub(r"\*\*\d+\*\*", f"**{count}**", post.content, count=1))
                elif count >= STARS_NEEDED:
                    text, video = f"{STAR} **{count}** in {channel.mention}", self.playable(message)
                    if video:  # Discord only shows a player for a plain link, never inside an embed
                        name = discord.utils.escape_markdown(message.author.display_name)
                        said = discord.utils.escape_markdown(LINK.sub("", full_text(message)).strip())
                        said = lookup.names(message.guild, EMOJI.sub(lambda m: m[0].replace("\\", ""), said)[:700])
                        text += f" by **{name}** ([go to message](<{message.jump_url}>))\n{said}\n{video}"
                    post = await board.send(
                        text, embed=None if video else self.highlight(message),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    await self.bot.db.run("INSERT INTO stars VALUES (?, ?)", message.id, post.id)
        except discord.HTTPException as e:
            log.warning("Highlight not updated: %s", e)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self.unstar({payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self.unstar(payload.message_ids)

    async def unstar(self, message_ids: set[int]) -> None:
        """A deleted message leaves the board too."""
        async with self.star_lock:
            for mid in message_ids:
                row = await self.bot.db.one("SELECT post_id FROM stars WHERE message_id = ?", mid)
                if not row:
                    continue
                try:
                    if board := lookup.channel(self.bot.home, "highlights"):
                        await board.get_partial_message(row["post_id"]).delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException as e:
                    log.warning("Highlight not removed: %s", e)
                    continue
                await self.bot.db.run("DELETE FROM stars WHERE message_id = ?", mid)

    @staticmethod
    def playable(message: discord.Message) -> str | None:
        """The video or link to show, unless there's a picture or it was hidden as a spoiler."""
        text, files = full_text(message), all_files(message)
        kinds = [(a.content_type or "").split("/")[0] for a in files]
        if "image" in kinds or "||" in text or any(a.is_spoiler() for a in files):
            return None
        if "video" in kinds:
            return files[kinds.index("video")].url
        link = LINK.search(text)
        return link[0] if link and len(link[0]) < 900 else None  # a post fits 2,000 characters

    @staticmethod
    def highlight(message: discord.Message) -> discord.Embed:
        files = all_files(message)
        embed = discord.Embed(description=lookup.names(message.guild, full_text(message))[:4000], color=config.AMBER, timestamp=message.created_at)
        embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
        embed.add_field(name="", value=f"[Go to message]({message.jump_url})")
        image = next((a.url for a in files if (a.content_type or "").startswith("image/")), None)
        if image and not any(a.is_spoiler() for a in files):
            embed.set_image(url=image)
        return embed

    # --- suggestions ---
    @commands.hybrid_command()
    @commands.cooldown(1, 60, commands.BucketType.user)
    async def suggest(self, ctx, *, idea: commands.Range[str, 5, 1000]):
        """Suggest something for the stream or server. People vote on it."""
        self.check_text(idea)
        channel = lookup.channel(ctx.guild, "suggestions")
        if not channel:
            raise commands.BadArgument("There's no video-ideas channel yet.")
        embed = discord.Embed(title="Suggestion", description=lookup.names(ctx.guild, idea), color=config.VIOLET)
        embed.set_author(name=ctx.author.display_name, icon_url=ctx.author.display_avatar.url)
        await ctx.defer(ephemeral=True)
        post = await channel.send(embed=embed)
        for emoji in ("👍", "👎"):
            await post.add_reaction(emoji)
        await ctx.send(f"Posted: {post.jump_url}", ephemeral=True)

    # --- saved answers ---
    async def tag_names(self, _: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
        rows = await self.bot.db.all("SELECT name FROM tags WHERE name LIKE ? ORDER BY name LIMIT 25", f"%{typed.lower()}%")
        return [app_commands.Choice(name=r["name"], value=r["name"]) for r in rows]

    @commands.hybrid_command()
    @app_commands.autocomplete(name=tag_names)
    async def tag(self, ctx, name: str):
        """Post a saved answer."""
        row = await self.bot.db.one("SELECT text FROM tags WHERE name = ?", name.lower())
        if not row:
            raise commands.BadArgument("No saved answer with that name.")
        await ctx.send(row["text"])

    @commands.hybrid_command()
    @commands.has_permissions(manage_messages=True)
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(text="Leave empty to delete it. Use \\n for a new line.")
    async def settag(self, ctx, name: commands.Range[str, 1, 50], *, text: commands.Range[str, 1, 1900] = None):
        """Save, change or delete a saved answer."""
        name = name.lower()
        if text is None:
            gone = await self.bot.db.run("DELETE FROM tags WHERE name = ?", name)
            return await ctx.send(f"Deleted **{name}**." if gone.rowcount else "No saved answer with that name.", ephemeral=True)
        await self.bot.db.run(
            "INSERT INTO tags VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET text = excluded.text",
            name, text.replace("\\n", "\n"),
        )
        await ctx.send(f"Saved. Anyone can post it with `/tag {name}`.", ephemeral=True)

    # --- sticky notes ---
    @commands.hybrid_command()
    @commands.has_permissions(manage_messages=True)
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(text="Leave empty to remove it. Use \\n for a new line.")
    async def sticky(self, ctx, *, text: commands.Range[str, 1, 1900] = None):
        """Keep a note at the bottom of this channel."""
        async with self.sticky_lock:
            row = await self.bot.db.one("SELECT message_id FROM stickies WHERE channel_id = ?", ctx.channel.id)
            if row:
                await self.drop(ctx.channel, row["message_id"])
            if text is None:
                self.stickies.pop(ctx.channel.id, None)
                await self.bot.db.run("DELETE FROM stickies WHERE channel_id = ?", ctx.channel.id)
                return await ctx.send("Sticky note removed." if row else "There's no sticky note here.", ephemeral=True)
            self.stickies[ctx.channel.id] = text.replace("\\n", "\n")
            await self.repost(ctx.channel)
        await ctx.send("Sticky note set.", ephemeral=True)

    @staticmethod
    async def drop(channel, message_id: int) -> None:
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass

    async def move_sticky(self, channel) -> None:
        """Back to the bottom. One message waits out the gap for everyone, so the last move is never lost."""
        self.sticky_wait.add(channel.id)
        try:
            await asyncio.sleep(self.sticky_at.get(channel.id, -STICKY_GAP) + STICKY_GAP - time.monotonic())
        finally:
            self.sticky_wait.discard(channel.id)
        self.sticky_at[channel.id] = time.monotonic()  # a message during the repost waits its own turn
        async with self.sticky_lock:
            row = await self.bot.db.one("SELECT message_id FROM stickies WHERE channel_id = ?", channel.id)
            if row and channel.id in self.stickies:
                await self.drop(channel, row["message_id"])
                await self.repost(channel)

    async def repost(self, channel) -> None:
        text = self.stickies[channel.id]
        self.sticky_at[channel.id] = time.monotonic()
        message = await channel.send(f"📌 {text}")
        await self.bot.db.run(
            "INSERT INTO stickies VALUES (?, ?, ?) ON CONFLICT(channel_id) DO UPDATE "
            "SET message_id = excluded.message_id, text = excluded.text", channel.id, message.id, text,
        )

    # --- away status ---
    @commands.hybrid_command()
    async def afk(self, ctx, *, reason: commands.Range[str, 1, 150] = "Away"):
        """Tell people you're away when they mention you."""
        self.check_text(reason)
        self.away[ctx.author.id] = reason
        await self.bot.db.run("INSERT OR REPLACE INTO away VALUES (?, ?)", ctx.author.id, reason)
        await ctx.send("You're marked as away until you send a message.", ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not self.bot.is_home(message.guild) or message.author.bot:
            return
        try:
            if self.away.pop(message.author.id, None):
                await self.bot.db.run("DELETE FROM away WHERE user_id = ?", message.author.id)
                await message.channel.send(f"Welcome back, {message.author.mention}.", delete_after=8)
            notes = [f"**{m.display_name}** is away: {self.away[m.id]}" for m in message.mentions if m.id in self.away]
            if notes:
                await message.channel.send("\n".join(notes[:5]), delete_after=15, allowed_mentions=discord.AllowedMentions.none())
            if message.channel.id in self.stickies and message.channel.id not in self.sticky_wait:
                await self.move_sticky(message.channel)
        except discord.HTTPException as e:
            log.warning("Message extras failed in #%s: %s", message.channel, e)

    # --- birthdays ---
    @commands.hybrid_command()
    @app_commands.choices(month=[app_commands.Choice(name=m, value=i) for i, m in enumerate(MONTHS, 1)])
    async def birthday(self, ctx, month: int, day: commands.Range[int, 1, 31]):
        """Save your birthday, without the year, for a shoutout and coins."""
        try:
            dt.date(2024, month, day)  # a leap year, so 29 February is allowed
        except ValueError:
            raise commands.BadArgument("That date doesn't exist.")
        # Changing the date keeps the year it was last paid, so it can't be claimed twice.
        await self.bot.db.run(
            "INSERT INTO birthdays VALUES (?, ?, ?, 0) ON CONFLICT(user_id) DO UPDATE "
            "SET month = excluded.month, day = excluded.day", ctx.author.id, month, day,
        )
        await ctx.send(f"Saved: {MONTHS[month - 1]} {day}.", ephemeral=True)

    @tasks.loop(minutes=30)  # not once a day, or a restart at the wrong minute skips someone for a year
    async def birthdays(self):
        try:
            now = dt.datetime.now(dt.timezone.utc)
            if now.hour >= 16:
                await self.celebrate(now.date())
        except Exception:
            log.exception("Birthday round failed")

    async def celebrate(self, today: dt.date) -> None:
        guild = self.bot.home
        channel = guild and lookup.channel(guild, "general")
        if not channel:
            return
        days = [today.day]
        if (today.month, today.day) == (2, 28) and (today + dt.timedelta(days=1)).month == 3:
            days.append(29)
        for day in days:
            rows = await self.bot.db.all(
                "SELECT user_id FROM birthdays WHERE month = ? AND day = ? AND paid_year < ?", today.month, day, today.year
            )
            for row in rows:
                if not (member := guild.get_member(row["user_id"])):
                    continue
                await self.bot.db.run("UPDATE birthdays SET paid_year = ? WHERE user_id = ?", today.year, member.id)
                await self.bot.db.earn(member.id, coins=BIRTHDAY_COINS)
                try:
                    await channel.send(f"🎂 Happy birthday, {member.mention}! Here's {BIRTHDAY_COINS:,} {config.COIN}")
                except discord.HTTPException as e:
                    log.warning("Birthday post failed: %s", e)

    @birthdays.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Community(bot))
