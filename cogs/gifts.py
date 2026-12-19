"""Joins qwotuh's TikTok live, pays Q Coins for gifts and chatting there, and posts the day's top gifters when he's done."""
import asyncio
import io
import logging
import re
import time
from functools import partial

import aiohttp
import betterproto2
import discord
from discord import app_commands
from discord.ext import commands, tasks
from TikTokLive import TikTokLiveClient
from TikTokLive.client.web.web_settings import WebDefaults
from TikTokLive.events import CommentEvent, GiftEvent

from cogs.economy import EARN, EARN_EVERY
from cogs.shop import small_picture
from core import board_art, cards, config, drawing, lookup, streaks
from core.answer import LOST
from core.db import LINK_MINUTES
from core.live import IDLE, MAX_BLIND
from core.shop_art import DIAMOND

log = logging.getLogger("gifts")
CODE = re.compile(r"\blink[\s-]*(\d{5})\b", re.I)
WATCH_BONUS = 500  # once per stream, for a linked member who chats on the live
TIERS = ((100, "Supporter"), (1_000, "Super Supporter"), (10_000, "Legend Supporter"))  # lifetime diamonds
HYPE_GOALS = (1_000, 5_000, 10_000, 25_000, 50_000)  # diamonds in one stream
HYPE_MINUTES = 15
RETRY = (60, 120, 300, 600)
REALLY_OVER = 3600  # he sometimes ends a stream on purpose and starts again, so the top gifters wait this long
TOO_LATE = 24 * 3600  # after this nobody needs the post anymore
SEND_AGAIN = (30, 120, 300)  # when Discord is down
TOGETHER, LINES = 60, 8  # small gifts within this many seconds share one message, up to this many lines
MOST, EVERY = 5, "all of them"  # TikTok accounts for each member, and what unlinks them all
SHOWN = 11  # gifters on the picture: three big ones and four full rows


def parse(cls, raw: bytes, /):
    """The library's own, with another name for the bytes. It calls them `data`, and that hid TikTok's module of the same name:
    a gift or chat message with the sender's fan club in it couldn't be read, and was dropped."""
    with io.BytesIO(raw) as stream:
        return cls().load(stream)


betterproto2.Message.parse = classmethod(parse)


def bar(have: int, need: int, width: int = 14) -> str:
    filled = min(width, width * have // need)
    return "█" * filled + "░" * (width - filled)


def who(row, guild: discord.Guild) -> str:
    """A linked member, or their name on TikTok. That's also for whoever left."""
    member = guild.get_member(row["who"]) if row["who"] else None
    return lookup.name(member) if member else f"**@{discord.utils.escape_markdown(row['handle'])}**"


class Gifts(commands.Cog):
    """TikTok gifts"""

    def __init__(self, bot):
        self.bot = bot
        self.client: TikTokLiveClient | None = None
        self.stream, self.day, self.room = 0, 0, ""  # the stream he's on now, and the first one of that day
        self.chatted: dict[str, float] = {}  # when each TikTok account's last message was looked at
        self.fails, self.retry_at = 0, 0.0
        self.hype_lock, self.small_lock = asyncio.Lock(), asyncio.Lock()
        self.small = {"lines": {}, "post": None, "says": "", "until": 0.0}  # the message with the newest small gifts
        if config.EULER_API_KEY:
            WebDefaults.tiktok_sign_api_key = config.EULER_API_KEY

    async def cog_load(self):
        self.watch.start()
        self.tops.start()

    async def cog_unload(self):
        self.watch.cancel()
        self.tops.cancel()
        await self.leave()

    # --- connection ---
    @tasks.loop(seconds=20)
    async def watch(self):
        """Stay in the live while there is one."""
        try:
            state, live, now = {**IDLE, **await self.bot.db.get("live", IDLE)}, self.bot.get_cog("Live"), time.time()
            if state["active"] and "tiktok" in state["platforms"]:
                if self.stream != int(state["started"]):
                    self.stream, self.day = int(state["started"]), int(state["day"] or state["started"])
                    self.chatted.clear()
                    self.fails, self.retry_at = 0, 0.0
                room = live.tiktok.stream.get("room", "") if live.last.get("tiktok") else ""
                if room and room != self.room:  # he ended it and went on in a new one, which can be the same stream for us
                    self.room = room
                    self.fails, self.retry_at = 0, 0.0
                    if self.client and str(self.client.room_id) != room:
                        await self.leave()
                # Right after a start this can still be the stream from before the bot went off, and chat from now isn't from that day
                if not (self.client and self.client.connected) and now >= self.retry_at and now - state["seen"] <= MAX_BLIND:
                    await self.join(room)
                hears = bool(self.client and self.client.connected)
                await self.bot.db.keep_time(lambda day: streaks.listen(day, self.day, state["started"], time.time(), hears))
            else:
                await self.leave()
                day, off = int(state["day"] or state["started"]), live.last.get("tiktok") is False
                await self.bot.db.keep_time(lambda was: streaks.wait(was, day, state["ended"], now, off))
        except Exception:
            log.exception("TikTok watch round failed")

    @tasks.loop(seconds=20)
    async def tops(self):
        """On its own, so a post that takes long never keeps the bot out of the live."""
        try:
            await self.tally({**IDLE, **await self.bot.db.get("live", IDLE)})
        except Exception:
            log.exception("Top gifters round failed")

    @watch.before_loop
    @tops.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def join(self, room: str = "") -> None:
        """With the room it doesn't have to look for it on his page, which TikTok doesn't always let through."""
        await self.leave()
        client = TikTokLiveClient(unique_id=f"@{config.TIKTOK_USER}")
        client.add_listener(GiftEvent, self.on_gift)
        client.add_listener(CommentEvent, self.on_comment)
        try:
            task = await client.start(process_connect_events=False, room_id=int(room or 0))
            for _ in range(150):  # start() returns before TikTok has accepted the connection
                if client.connected or task.done():
                    break
                await asyncio.sleep(0.2)
            if not client.connected:
                refused = task.exception() if task.done() and not task.cancelled() else None
                raise refused or ConnectionError("TikTok didn't accept the connection")
        except Exception as e:
            self.retry_at = time.time() + RETRY[min(self.fails, len(RETRY) - 1)]
            self.fails += 1
            log.warning("Couldn't join the TikTok live (%s: %s)", type(e).__name__, e)
            await self.discard(client)
            if self.fails == 3:
                await self.bot.get_cog("Health").warn(
                    "⚠️ I can't join the TikTok live, so gifts aren't being counted right now. I'll keep trying."
                )
            return
        self.client, self.fails = client, 0
        log.info("Joined the TikTok live")

    async def leave(self) -> None:
        client, self.client = self.client, None
        if client:
            await self.discard(client)

    @staticmethod
    async def discard(client) -> None:
        try:
            await client.disconnect()
            await client.web.close()
        except Exception as e:
            log.debug("Closing the TikTok client: %s", e)

    # --- events from the live ---
    async def on_gift(self, event) -> None:
        try:
            await self.take_gift(event)
        except Exception:
            log.exception("Gift not handled")

    async def take_gift(self, event) -> None:
        if event.streaking or not event.gift or not event.user:
            return  # a combo is counted once, when it ends
        to = getattr(event.to_user, "display_id", "") if event.to_user else ""
        if to and to.lower() != config.TIKTOK_USER.lower():
            return  # sent to a guest on the live
        count = max(1, event.repeat_count)
        diamonds = count * event.gift.diamond_count
        if diamonds <= 0:
            return
        sender, handle = str(event.user.id), event.user.display_id or "someone"
        key = str(getattr(event.common, "msg_id", 0) or f"{sender}-{time.time()}")
        photo = next(iter(event.user.avatar_thumb.url_list), "") if event.user.avatar_thumb else ""
        if not await self.bot.db.add_gift(key, self.stream, sender, handle, event.gift.name, count, diamonds, photo):
            return
        user_id = await self.bot.db.linked(sender)
        if user_id:
            await self.pay(user_id, sender)
            await self.came(user_id)
        if diamonds >= config.GIFT_SHOUT_MIN:
            await self.say(self.thanks(handle, event.gift.name, count, diamonds, user_id) + ("" if user_id else ". Claim it with `/link`"))
        else:
            await self.say_small((sender, event.gift.name), handle, count, diamonds, user_id)
        async with self.hype_lock:  # two gifts at once must not both announce a goal
            await self.check_hype()

    @staticmethod
    def thanks(handle: str, gift: str, count: int, diamonds: int, user_id: int | None) -> str:
        amount = f"{diamonds * config.COINS_PER_DIAMOND:,} {config.COIN}"
        return f"🎁 **{discord.utils.escape_markdown(handle)}** sent {count}x {gift}{'' if gift.endswith(('!', '?', '.')) else '.'} " + (f"<@{user_id}> gets {amount}" if user_id else f"{amount} waiting")

    async def say_small(self, key: tuple[str, str], handle: str, count: int, diamonds: int, user_id: int | None) -> None:
        """The first one is there right away. The ones after it are added to that message, or a busy stream would bury the chat."""
        small, now = self.small, time.monotonic()
        if now >= small["until"] or key not in small["lines"] and len(small["lines"]) >= LINES:
            small = self.small = {"lines": {}, "post": None, "says": "", "until": now + TOGETHER}
        _, _, before, worth, _ = small["lines"].get(key, ("", "", 0, 0, None))
        small["lines"][key] = handle, key[1], before + count, worth + diamonds, user_id
        async with self.small_lock:
            says = "\n".join(self.thanks(*line) for line in small["lines"].values())
            if not all(line[-1] for line in small["lines"].values()):
                says += "\n-# Waiting coins are yours once you `/link` your TikTok."
            if says == small["says"]:
                return  # the one before this had it in already
            small["says"] = says
            if not small["post"]:
                small["post"] = await self.say(says)
                return
            try:
                await small["post"].edit(content=lookup.names(self.bot.home, says), allowed_mentions=discord.AllowedMentions.none())
            except LOST as e:
                log.info("Small gifts not updated: %s", e)
                small["post"] = await self.say(says)  # probably deleted

    async def on_comment(self, event) -> None:
        try:
            if event.user:
                await self.take_comment(str(event.user.id), event.user.display_id or "", event.content or "")
        except Exception:
            log.exception("Comment not handled")

    async def take_comment(self, sender: str, handle: str, text: str) -> None:
        if match := CODE.search(text):
            user_id = await self.bot.db.use_link_code(match[1], sender, handle)
            if user_id:
                self.chatted.pop(sender, None)
                diamonds = await self.pay(user_id, sender)
                extra = f" Your earlier gifts paid **{diamonds * config.COINS_PER_DIAMOND:,}** {config.COIN}." if diamonds else ""
                have = len(await self.bot.db.tiktoks(user_id))
                both = f" You have {have} TikToks linked now, and their gifts count together." if have > 1 else ""
                await self.tell(user_id, f"Linked to TikTok **@{handle}**. Your gifts now turn into Q Coins, and "
                    f"chatting on his live pays {EARN} a minute.{extra}{both}")
        now = time.monotonic()
        if now - self.chatted.get(sender, -EARN_EVERY) < EARN_EVERY:
            return
        self.chatted[sender] = now
        if user_id := await self.bot.db.linked(sender):
            first = await self.bot.db.run("INSERT OR IGNORE INTO attendance VALUES (?, ?)", self.stream, user_id)
            if first.rowcount == 1:
                await self.bot.db.earn(user_id, coins=WATCH_BONUS)
            await self.came(user_id)
            await self.bot.get_cog("Economy").chat(user_id, self.say)

    # --- rewards ---
    async def came(self, user_id: int) -> None:
        """For their streak. A gift counts too, because not everyone who gifts also chats."""
        days, coins, saved = await self.bot.db.came(user_id, self.day)
        if saved:
            await self.say(f"🧊 <@{user_id}>'s streak save did its job. They missed one and still have **{days} streams in a row**")
        if coins:
            await self.say(f"🔥 <@{user_id}> showed up to **{days} streams in a row** and earned {coins:,} {config.COIN}")

    async def pay(self, user_id: int, tiktok_id: str) -> int:
        diamonds = await self.bot.db.pay_gifts(user_id, tiktok_id)
        if diamonds:
            await self.give_tiers(user_id)
        return diamonds

    async def give_tiers(self, user_id: int, quiet: bool = False) -> None:
        guild = self.bot.home
        member = guild.get_member(user_id) if guild else None
        if not member:
            return
        total = (await self.bot.db.user(user_id))["diamonds"]
        earned = [lookup.role(guild, name) for need, name in TIERS if total >= need]
        new = [r for r in earned if r and r not in member.roles]
        if not new:
            return
        try:
            await member.add_roles(*new, reason="TikTok gifts")
            if not quiet:
                await self.say(f"💜 {member.mention} is now a **{new[-1].name}**")
        except discord.HTTPException as e:
            log.warning("Supporter role not given: %s", e)

    async def check_hype(self) -> None:
        total = await self.bot.db.stream_diamonds(self.stream)
        hype = await self.bot.db.get("hype", {})
        reached = hype.get("reached", 0) if hype.get("stream") == self.stream else 0
        goals = sum(total >= g for g in HYPE_GOALS)
        if goals <= reached:
            return
        await self.bot.db.set("hype", {"stream": self.stream, "reached": goals})
        until = max(time.time(), await self.bot.db.get("double_until", 0)) + HYPE_MINUTES * 60
        await self.bot.db.set("double_until", until)
        await self.say(
            f"🔥 **Hype goal {goals} hit!** {HYPE_GOALS[goals - 1]:,} diamonds this stream. "
            f"Double coins for everyone until <t:{int(until)}:t>."
        )

    # --- the day's top gifters ---
    async def tally(self, state: dict) -> None:
        """One post a day. If he comes back after it, one with the whole day's total takes its place."""
        if not self.bot.home or self.bot.home.unavailable:
            return  # while Discord reconnects it knows no channels, which doesn't mean they're gone
        day, told = int(state["day"] or state["started"]), await self.bot.db.get("recap")
        if not isinstance(told, dict) or told["day"] != day:
            if state["active"] and "tiktok" in state["platforms"] and self.stream < day:
                return  # until the other loop moves on, gifts still go under the old day, so its post has to wait for them
            if isinstance(told, dict):
                await self.post_top(told, state["ended"], day)  # the bot was off when that day ended
                told = await self.bot.db.get("recap")
            old = told.get("old", []) if isinstance(told, dict) else []
            told = {"day": day, "ended": 0, "total": 0, "channel": None, "post": None, "old": old}
            await self.bot.db.set("recap", told)
        if told.get("old"):
            told = await self.tidy(told)
        if not state["active"] and time.time() - state["ended"] >= REALLY_OVER:
            await self.post_top(told, state["ended"])

    async def post_top(self, told: dict, ended: float, until: int = 2**62) -> None:
        """told is what the last post for this day said, ended is when his last stream did."""
        guild = self.bot.home
        channel = guild and lookup.channel(guild, "announcements")
        if told["ended"] == ended or time.time() - ended > TOO_LATE or not channel:
            return
        rows = await self.bot.db.top_gifters(told["day"], until)
        now = {**told, "ended": ended, "total": sum(r["d"] for r in rows)}
        if now["total"] == told["total"]:
            return await self.bot.db.set("recap", now)
        top = [{**r, "who": member and member.id, "member": member} for r in rows[:SHOWN]  # whoever left is only on TikTok now
               for member in [guild.get_member(r["who"]) if r["who"] else None]]
        try:
            picture = await self.top_picture(top)
        except Exception:
            log.exception("Top gifters not drawn, so they're only written out")
            picture = None
        places = ("🥇", "🥈", "🥉", *(f"**{i}.**" for i in range(4, SHOWN + 1)))
        lines = [f"{place} {who(r, guild)}: {r['d']:,} 💎" for place, r in zip(places, top[:3] if picture else top)]
        people = "1 person" if len(rows) == 1 else f"{len(rows):,} people"
        lines.append(f"-# {people} gifted {now['total']:,} diamonds. Thank you! 💜")
        if waiting := sum(r["waiting"] for r in rows):
            lines.append(f"-# {waiting * config.COINS_PER_DIAMOND:,} Q Coins are unclaimed. Use `/link` on his next live to get yours.")
        await self.bot.db.set("recap", now)  # saved first: a missed post is better than one every 20 seconds
        post = await self.send_top(channel, "\n".join((f"**Top gifters of <t:{told['day']}:D>**", *lines)), picture, str(int(ended)))
        if not post:
            return
        old = [*now.get("old", []), *([[told["channel"], told["post"]]] if told["post"] else [])]
        now = {**now, "channel": channel.id, "post": post.id, "old": old}
        await self.bot.db.set("recap", now)
        await self.tidy(now)

    async def tidy(self, told: dict) -> dict:
        """Take down the day's earlier posts. One that can't go now is tried again next round."""
        left = []
        for channel_id, post in told["old"]:
            channel = self.bot.home and self.bot.home.get_channel(channel_id)
            try:
                if channel:
                    await channel.get_partial_message(post).delete()
            except (discord.NotFound, discord.Forbidden):
                pass  # gone already, or it never will be
            except LOST as e:
                log.warning("An earlier top gifters post is still up: %s: %s", type(e).__name__, e)
                left.append([channel_id, post])
        told = {**told, "old": left}
        await self.bot.db.set("recap", told)
        return told

    @staticmethod
    async def send_top(channel: discord.TextChannel, text: str, picture: bytes | None, nonce: str) -> discord.Message | None:
        for wait in (*SEND_AGAIN, 0):
            try:
                return await channel.send(
                    text, file=discord.File(io.BytesIO(picture), "gifters.jpg") if picture else discord.utils.MISSING,
                    allowed_mentions=discord.AllowedMentions.none(), nonce=nonce,  # the same one again is posted once
                )
            except LOST as e:
                if not wait or isinstance(e, discord.HTTPException) and e.status < 500:
                    log.error("Top gifters not posted: %s: %s", type(e).__name__, e)
                    return None
                await asyncio.sleep(wait)

    async def top_picture(self, top: list[dict]) -> bytes:
        people = [{
            "place": i, "name": cards.printable(m.display_name, m.name) if (m := r["member"]) else r["handle"], "avatar": photo,
            "value": f"{r['d']:,}", "me": False,
        } for i, (r, photo) in enumerate(zip(top, await self.faces(top)), 1)]
        return await drawing.draw(partial(board_art.board, people, DIAMOND, "gifters"))

    async def faces(self, top: list[dict]) -> list[bytes]:
        """From Discord for linked members, else from TikTok: the good one on their page, or the tiny one that came with the gift."""
        live, ask, faces = self.bot.get_cog("Live"), True, []
        for row in top:
            if row["member"]:
                faces.append(await self.bot.get_cog("Economy").photo(row["member"]))
                continue
            links = [row["photo"] or ""]
            if ask:
                try:
                    links.insert(0, await live.avatar(row["handle"], row["tiktok_id"]))
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:  # blocked, and asking on would only make it longer
                    log.warning("TikTok pages not loaded: %s: %s", type(e).__name__, e)
                    ask = False
                except Exception as e:
                    log.warning("No picture on a TikTok page: %s: %s", type(e).__name__, e)
            faces.append(await self.first_picture(links) or (config.ROOT / "assets" / DIAMOND).read_bytes())
        return faces

    async def first_picture(self, links: list[str]) -> bytes | None:
        for link in links:
            if data := await self.bot.get_cog("Live").picture(link):
                try:
                    return await drawing.draw(partial(small_picture, data, 256))
                except commands.BadArgument:
                    pass
        return None

    async def say(self, text: str | None = None, **extra) -> discord.Message | None:
        guild = self.bot.home
        channel = guild and (lookup.channel(guild, "stream") or lookup.channel(guild, "live"))
        if channel:
            try:
                return await channel.send(text and lookup.names(guild, text), allowed_mentions=discord.AllowedMentions.none(), **extra)
            except LOST as e:  # what comes after it still has to happen
                log.warning("Couldn't post in #%s: %s", channel, e)

    async def tell(self, user_id: int, text: str) -> None:
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(text)
        except LOST:
            pass  # DMs closed, or no connection. Others still have to hear theirs

    # --- commands ---
    @commands.hybrid_command()
    @commands.cooldown(1, 15, commands.BucketType.user)
    async def link(self, ctx: commands.Context):
        """Connect your TikTok to earn Q Coins for chatting and gifts on his live. Up to 5 accounts."""
        mine = await self.bot.db.tiktoks(ctx.author.id)
        have = "\n".join(f"**@{discord.utils.escape_markdown(t['handle'])}**: {t['d']:,} 💎" for t in mine)
        if len(mine) > 1:
            have += f"\nTogether: **{sum(t['d'] for t in mine):,}** 💎"
        if len(mine) >= MOST:
            return await ctx.send(f"Your TikToks:\n{have}\nThat's the most you can have. `/unlink` one to add another.", ephemeral=True)
        code = await self.bot.db.new_link_code(ctx.author.id)
        text = (
            (f"Your TikToks:\n{have}\n\nTo add another one, type this with it" if mine else "Type this")
            + f" in qwotuh's TikTok live chat:\n# link {code}\n"
            f"It works for {LINK_MINUTES} minutes, only while he's live. After that, chatting there pays {EARN} Q Coins a minute, "
            f"your first message of each stream {WATCH_BONUS} more, and gifts {config.COINS_PER_DIAMOND} per diamond. "
            "Gifts you already sent count too. Show up to streams in a row and your `/streak` pays as well."
        )
        await ctx.send(text, ephemeral=True)  # someone else could use a code they can see

    @commands.hybrid_command()
    async def unlink(self, ctx: commands.Context, tiktok: str = ""):
        """Disconnect a TikTok. You keep your coins."""
        mine, picked = await self.bot.db.tiktoks(ctx.author.id), tiktok.strip().lstrip("@").lower()
        if not mine:
            return await ctx.send("You don't have a TikTok linked.", ephemeral=True)
        gone = mine if picked == EVERY or not picked and len(mine) == 1 else [t for t in mine if picked in (t["tiktok_id"], t["handle"].lower())]
        names = ", ".join(f"**@{discord.utils.escape_markdown(t['handle'])}**" for t in gone or mine)
        if not gone:
            return await ctx.send(f"Which one? You have {names}. Pick it in `/unlink`.", ephemeral=True)
        for t in gone:
            await self.bot.db.run("DELETE FROM tiktoks WHERE tiktok_id = ? AND user_id = ?", t["tiktok_id"], ctx.author.id)
        await ctx.send(f"Unlinked {names}.", ephemeral=True)

    @unlink.autocomplete("tiktok")
    async def which(self, interaction: discord.Interaction, typed: str) -> list[app_commands.Choice[str]]:
        mine = await self.bot.db.tiktoks(interaction.user.id)
        every = [app_commands.Choice(name="All of them", value=EVERY)] if len(mine) > 1 else []
        return [app_commands.Choice(name=f"@{t['handle']}"[:100], value=t["tiktok_id"]) for t in mine if typed.lstrip("@").lower() in t["handle"].lower()] + every

    @commands.hybrid_command()
    @app_commands.choices(when=[
        app_commands.Choice(name="Latest stream", value="stream"), app_commands.Choice(name="All time", value="all"),
    ])
    async def gifters(self, ctx: commands.Context, when: str = "all"):
        """Top gifters, of the latest stream or all time."""
        state = {**IDLE, **await self.bot.db.get("live", IDLE)}  # everything he streamed that day, like the post about it
        rows = await self.bot.db.top_gifters(int(state["day"] or state["started"]) if when == "stream" else 0, limit=10)
        lines = [
            f"**{i}.** {who(r, ctx.guild)}: {r['d']:,} 💎" for i, r in enumerate(rows[:10], 1)
        ]
        embed = discord.Embed(title="Top gifters", description="\n".join(lines) or "Nobody yet.", color=config.CORAL)
        embed.set_footer(text=f"1 diamond = {config.COINS_PER_DIAMOND} Q Coins. Use /link to connect your TikTok.")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    async def hype(self, ctx: commands.Context):
        """How close this stream is to double coins for everyone."""
        state = {**IDLE, **await self.bot.db.get("live", IDLE)}
        until = await self.bot.db.get("double_until", 0)
        lines = [f"Double coins until <t:{int(until)}:t>."] if until > time.time() else []
        if state["active"]:
            total = await self.bot.db.stream_diamonds(int(state["started"]))
            goal = next((g for g in HYPE_GOALS if g > total), None)
            lines.append(f"`{bar(total, goal)}` {total:,} / {goal:,} 💎 to the next goal" if goal else "Every goal is done. 🔥")
        await ctx.send(embed=discord.Embed(
            title="Stream hype", description="\n".join(lines) or "Starts when qwotuh goes live.", color=config.CORAL,
        ))


async def setup(bot):
    await bot.add_cog(Gifts(bot))
