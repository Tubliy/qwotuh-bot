"""Posts one announcement when qwotuh goes live on TikTok or Twitch, and closes it after."""
import asyncio
import io
import logging
import time
from urllib.parse import quote

import aiohttp
import discord
from discord.ext import commands, tasks

from core import config, lookup
from core.live import IDLE, TikTok, Twitch, read_avatar, read_fans, read_videos, step

log = logging.getLogger("live")
URLS = {
    "tiktok": f"https://www.tiktok.com/@{config.TIKTOK_USER}/live",
    "twitch": f"https://www.twitch.tv/{config.TWITCH_USER}",
}
REFRESH = 5 * 60  # how often the viewer count on the post is updated
BLIND_ROUNDS = 30  # failed TikTok checks in a row before the staff hear about it
NEW_VIDEO = 48 * 3600  # older videos are never announced as new
VIDEO_FAILS = 36  # failed checks in a row, so six hours, before it counts as broken
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
LABELS = {"tiktok": "Watch on TikTok", "twitch": "Watch on Twitch"}
ART = config.ROOT / "assets" / "live"  # the two animations, drawn ahead of time by assets/make_live.py
BEFORE = 20 * 60  # a post of his up to this long before the stream began counts as the announcement of it
NEVER_OLDER = 6 * 3600  # but not one from this long ago
LOOKED_AT = 30  # posts read in each channel
LOOK_FOR = 6  # seconds for all of it. The alert doesn't wait longer than that to find out
PICTURES = {"live": "attachment://live.gif", "ended": "attachment://ended.gif"}


def film(name: str) -> discord.File | None:
    """An animation for the post. Without it the post is still sent."""
    try:
        return discord.File(io.BytesIO((ART / f"{name}.gif").read_bytes()), f"{name}.gif")
    except OSError as e:
        log.warning("No %s picture for the post: %s", name, e)
        return None


def links(platforms: list[str]) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for p in platforms:
        view.add_item(discord.ui.Button(label=LABELS[p], url=URLS[p]))
    return view


class Live(commands.Cog):
    """Stream alerts"""

    def __init__(self, bot):
        self.bot = bot
        self.last: dict[str, bool | None] = {}
        self.edited = 0.0
        self.tiktok = self.twitch = None
        self.lock = asyncio.Lock()  # a poll and /golive at once must not both announce
        self.unsaved: dict | None = None  # what's true but couldn't be saved. Without it a full disk means a ping a minute
        self.checked, self.blind = 0.0, 0  # last TikTok check that worked, and failures since
        self.video_fails = 0
        self.fans: dict = {}  # followers and likes on TikTok, for /socials

    async def cog_load(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        self.twitch = Twitch(config.TWITCH_USER, self.http)
        self.tiktok = TikTok(config.TIKTOK_USER)
        self.checkers = {"tiktok": self.tiktok, "twitch": self.twitch}
        self.poll.start()
        self.videos.start()

    async def cog_unload(self):
        self.poll.cancel()
        self.videos.cancel()
        await self.http.close()

    @tasks.loop(seconds=config.LIVE_POLL_SECONDS)
    async def poll(self):
        try:
            self.last = {name: await c.is_live() for name, c in self.checkers.items()}
            if await self.apply(self.last) == "announce":
                self.bot.dispatch("went_live")  # the shop lists the shoutouts that are waiting
        except Exception:  # one bad round must not stop the loop for good
            log.exception("Live check round failed")
        try:
            await self.watch_checks(self.last.get("tiktok"))
        except Exception:
            log.exception("Staff not told about the TikTok check")

    async def watch_checks(self, tiktok: bool | None) -> None:
        """A blocked check looks just like him being offline, so say something."""
        if tiktok is None:
            self.blind += 1
            if self.blind == BLIND_ROUNDS:
                await self.bot.get_cog("Health").warn(
                    f"⚠️ I haven't been able to check TikTok for {BLIND_ROUNDS * config.LIVE_POLL_SECONDS // 60} minutes. "
                    "If he goes live, post it with `/golive`. I'll say when it works again."
                )
            return
        if self.blind >= BLIND_ROUNDS:
            await self.bot.get_cog("Health").warn("✅ TikTok checks work again.")
        self.checked, self.blind = time.time(), 0

    # --- new videos ---
    @tasks.loop(minutes=10)
    async def videos(self):
        try:
            async with self.http.get(
                f"https://www.tiktok.com/embed/@{config.TIKTOK_USER}", headers={"User-Agent": "Mozilla/5.0 (compatible; discord-bot)"}
            ) as r:
                r.raise_for_status()
                page = await r.text()
            found = read_videos(page)
        except Exception as e:
            self.video_fails += 1
            if self.video_fails == VIDEO_FAILS:  # an error, so the owner hears about it
                log.error("I can't see new TikTok videos any more, so they aren't being posted: %s: %s", type(e).__name__, e)
            return log.warning("New videos not checked: %s: %s", type(e).__name__, e)
        self.video_fails = 0
        try:
            self.fans = read_fans(page)
        except Exception as e:  # only for show, so the last numbers stay
            log.warning("Followers not read: %s: %s", type(e).__name__, e)
        try:
            await self.new_videos(found)
        except Exception:
            log.exception("New video not posted")

    async def new_videos(self, found: list[dict]) -> None:
        """Post each new one once, with a single ping. The first time, it only remembers what's there."""
        last = await self.bot.db.get("videos")
        if not found or last is not None and found[0]["id"] <= last:
            return
        channel = lookup.channel(self.bot.home, "announcements") if self.bot.home else None
        if last is not None and not channel:
            return
        await self.bot.db.set("videos", found[0]["id"])  # saved first: a missed post is better than one every ten minutes
        if last is None:
            return
        role = lookup.role(self.bot.home, config.CLIP_PING_ROLE)
        new = [v for v in reversed(found) if v["id"] > last and time.time() - v["made"] <= NEW_VIDEO]
        for i, video in enumerate(new):
            await self.post_video(channel, video, f"{role.mention} " if role and i == 0 else "")

    async def post_video(self, channel: discord.TextChannel, video: dict, ping: str) -> None:
        cover = await self.cover(video["cover"])
        url = f"https://www.tiktok.com/@{config.TIKTOK_USER}/video/{video['id']}"
        embed = discord.Embed(title=video["title"][:256] or "New TikTok", url=url, color=config.VIOLET)
        if cover:
            embed.set_image(url="attachment://live.jpg")
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Watch on TikTok", url=url))
        await channel.send(
            f"{ping}**{config.TIKTOK_USER} posted a new TikTok**", embed=embed,
            file=cover or discord.utils.MISSING, view=view, allowed_mentions=discord.AllowedMentions(roles=True),
        )

    @poll.before_loop
    @videos.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def apply(self, status: dict[str, bool | None], manual: bool = False) -> str | None:
        async with self.lock:
            return await self._apply(status, manual)

    async def _apply(self, status: dict[str, bool | None], manual: bool) -> str | None:
        guild = self.bot.home
        if not guild:
            return "no_channel"
        before = {**IDLE, **(self.unsaved or await self.bot.db.get("live", IDLE))}
        now = time.time()
        # What TikTok last said, unless that check failed: /golive while it can't check mustn't take an old stream's start
        room = self.tiktok.stream if self.tiktok and status.get("tiktok") and (not manual or self.last.get("tiktok")) else {}
        action, state = step(before, status, now, manual, min(room.get("started", 0), now))
        if state["active"]:
            state["title"] = room.get("title") or state["title"]
            state["peak"] = max(state["peak"], room.get("viewers", 0))
        if manual and action != "announce" and not await self.edit(guild, state):
            action = "announce"  # the post is gone, so /golive makes a new one for the same stream
        if action == "announce":
            channel = lookup.channel(guild, "live") or lookup.channel(guild, "announcements")
            if not channel:
                log.error("No live-now or announcements channel to post in")
                return "no_channel"  # state is not saved, so the next round tries again
            if before["active"] and before["message"]:  # an old post nobody closed
                await self.edit(guild, {**before, "active": False, "ended": before["seen"]})
            role = lookup.role(guild, config.LIVE_PING_ROLE)
            cover, gif = await self.cover(room.get("cover", "")), film("live")
            state.update(cover=bool(cover), look="live" if gif else "")
            everyone, roles = await self.his_pings(guild, max(state["started"] - BEFORE, now - NEVER_OLDER))
            ping_role = bool(role) and role.id not in roles
            if everyone:
                log.info("He already pinged everyone himself, so I don't")
            message = await channel.send(
                # The role is in there too, for people who mute @everyone but picked Live Pings.
                content=" ".join([*([] if everyone else ["@everyone"]), *([role.mention] if ping_role else []), f"**{config.TIKTOK_USER} went live!**"]),
                embed=self.embed(state),
                files=[f for f in (gif, cover) if f] or discord.utils.MISSING,
                view=links(state["platforms"]),
                allowed_mentions=discord.AllowedMentions(everyone=not everyone, roles=ping_role),
            )
            state.update(message=message.id, channel=channel.id)
            self.edited = now
        elif action or state["active"] and now - self.edited >= REFRESH:
            self.edited = now
            await self.edit(guild, state)
        self.unsaved = state
        await self.bot.db.set("live", state)
        self.unsaved = None
        return action

    async def his_pings(self, guild: discord.Guild, since: float) -> tuple[bool, set[int]]:
        """What he pinged himself in the announcements since then, so nobody gets the same ping twice. Not knowing means pinging."""
        everyone, roles = False, set()

        async def read():
            nonlocal everyone
            for channel in {c.id: c for c in (lookup.channel(guild, "announcements"), lookup.channel(guild, "live")) if c}.values():
                async for post in channel.history(limit=LOOKED_AT):  # the newest first
                    if post.created_at.timestamp() < since:
                        break
                    if post.author.id == config.STREAMER_ID:
                        text = post.content or ""  # @here alone only reaches the people who are online
                        everyone |= bool(post.mention_everyone) and ("@here" not in text or "@everyone" in text)
                        roles.update(post.raw_role_mentions)

        try:
            await asyncio.wait_for(read(), LOOK_FOR)
        except Exception as e:  # whatever it found before this is kept
            log.warning("Couldn't see if he announced it himself: %s: %s", type(e).__name__, e)
        return everyone, roles

    async def cover(self, url: str) -> discord.File | None:
        """TikTok's cover links stop working after a while, so the picture goes in the post itself."""
        data = await self.picture(url)
        return discord.File(io.BytesIO(data), "live.jpg") if data else None

    async def avatar(self, handle: str, tiktok_id: str) -> str:
        """The link to someone's profile picture on TikTok, big enough to look good."""
        async with self.http.get(f"https://www.tiktok.com/@{quote(handle)}", headers={"User-Agent": BROWSER}) as r:
            r.raise_for_status()
            page = await r.text()
        return read_avatar(page, tiktok_id)

    async def picture(self, url: str) -> bytes | None:
        if not url.startswith("https://"):
            return None
        try:
            async with self.http.get(url) as r:
                r.raise_for_status()
                data = await r.read()
            return data if 0 < len(data) <= 8_000_000 else None
        except Exception as e:
            log.warning("TikTok picture not loaded: %s", type(e).__name__)
            return None

    async def edit(self, guild: discord.Guild, state: dict) -> bool:
        """Update the post. False if it's gone."""
        channel = guild.get_channel(state["channel"])
        if not channel:
            return False
        try:
            message = channel.get_partial_message(state["message"])
            if not state["active"]:
                gif = film("ended")
                state.update(cover=False, look="ended" if gif else "")  # the pictures change when the stream ends
                await message.edit(embed=self.embed(state), view=None, attachments=[gif] if gif else [])
            elif state.get("look") == "live":
                await message.edit(embed=self.embed(state), view=links(state["platforms"]))
            elif gif := film("live"):  # open again after it ended, or posted before it had a picture
                state.update(cover=False, look="live")
                await message.edit(embed=self.embed(state), view=links(state["platforms"]), attachments=[gif])
            else:  # no picture to put on it, so what's on it stays
                state["look"] = "" if state.get("look") == "ended" else state.get("look", "")
                await message.edit(embed=self.embed(state), view=links(state["platforms"]))
        except discord.NotFound:
            log.info("The live announcement was deleted by hand")
            return False
        return True

    def embed(self, state: dict) -> discord.Embed:
        started = int(state["started"])
        if not state["active"]:
            minutes = int(state["ended"] - started) // 60  # 0 when no check ever confirmed the stream
            embed = discord.Embed(
                title="Stream ended",
                description=f"Live for {minutes // 60}h {minutes % 60}m." if minutes > 0 else None,
                color=0x4B5563,
            )
            if picture := PICTURES.get(state.get("look", "")):
                embed.set_image(url=picture)
            if state.get("title"):
                embed.add_field(name="Stream", value=state["title"][:1000], inline=False)
            if state.get("peak"):
                embed.add_field(name="Most viewers", value=f"{state['peak']:,}")
            return embed
        stream = self.twitch.stream if self.twitch and "twitch" in state["platforms"] else {}
        embed = discord.Embed(
            title=(state.get("title") or stream.get("title") or f"{config.TIKTOK_USER} is live now")[:256],
            description=f"Started <t:{started}:R>",
            url=URLS[state["platforms"][0]],
            color=config.CORAL,
        )
        if stream.get("game_name"):
            embed.add_field(name="Playing", value=stream["game_name"])
        viewers = (self.tiktok.stream.get("viewers", 0) if self.tiktok else 0) + stream.get("viewer_count", 0)
        if viewers:
            embed.add_field(name="Watching", value=f"{viewers:,}")
        picture = PICTURES.get(state.get("look", ""))
        if picture:
            embed.set_image(url=picture)
        small = embed.set_thumbnail if picture else embed.set_image  # without the animation the stream's own picture is the big one
        if state.get("cover"):
            small(url="attachment://live.jpg")
        elif stream.get("thumbnail_url"):
            image = stream["thumbnail_url"].replace("{width}", "1280").replace("{height}", "720")
            small(url=f"{image}?t={started}")
        return embed

    @commands.hybrid_command()
    async def live(self, ctx: commands.Context):
        """Is qwotuh live right now?"""
        on = [p for p, s in self.last.items() if s]
        if on:
            title = self.tiktok.stream.get("title") if "tiktok" in on else ""
            await ctx.send(f"Live right now{': **' + discord.utils.escape_markdown(title) + '**' if title else '.'}", view=links(on))
        elif None in self.last.values() or not self.last:
            await ctx.send("I can't tell right now. Check the links.", view=links(list(URLS)))
        else:
            await ctx.send("Not live at the moment. You'll get a ping here when he is.", view=links(list(URLS)))

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @discord.app_commands.default_permissions(manage_guild=True)
    async def golive(self, ctx: commands.Context):
        """Post the live announcement now, without waiting for the automatic check."""
        action = await self.apply({"tiktok": True, "twitch": self.last.get("twitch")}, manual=True)
        if action == "announce":
            self.bot.dispatch("went_live")
        await ctx.send({
            "announce": "Posted.",
            "no_channel": "I couldn't find a live-now or announcements channel to post in.",
            "resume": "Reopened the last post. No new ping, since it ended minutes ago.",
            "update": "Updated the post that's already up. No new ping.",
        }.get(action, "An announcement is already up."), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Live(bot))
