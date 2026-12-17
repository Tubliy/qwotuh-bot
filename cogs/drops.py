"""Coin drops: now and then something full of coins lands in chat, and the first to press the button gets it.
A group chest is for everyone who presses in time. While he's live they come three times as often."""
import asyncio
import io
import logging
import random
import time
from contextlib import suppress
from functools import partial
from typing import NamedTuple

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import cards, config, drawing, game_art, lookup
from core.live import IDLE

log = logging.getLogger("drops")
LOST = discord.HTTPException, aiohttp.ClientError, OSError  # when a post can't be changed


class Drop(NamedTuple):
    name: str
    low: int
    high: int
    times: int  # how many times out of 100


KINDS = {  # each has two pictures in assets/drops: closed and open
    "stack": Drop("coin stack", 500, 1_000, 50),
    "bag": Drop("money bag", 1_500, 3_000, 27),
    "group": Drop("group chest", 10_000, 20_000, 10),
    "chest": Drop("treasure chest", 5_000, 8_000, 10),
    "vault": Drop("jackpot vault", 20_000, 30_000, 3),
}
CHANNELS = ("general", "stream", "game-chat")
STAYS = 10 * 60  # seconds until nobody can grab it anymore
SHARE = 30  # seconds the others have after the first one is in on a group chest
GOLDEN = 3  # times as often while he's live
# A drop needs all of these since the last one. Each person counts once a minute, so spamming doesn't bring it closer.
GAP, MESSAGES, PEOPLE, EVERY = 25 * 60, (10, 25), 2, 60


def crowd(people: list[int]) -> str:
    """A message has no room for a hundred names."""
    more = len(people) - 25
    return ", ".join(f"<@{u}>" for u in people[:25]) + (f" and {more} more" if more > 0 else "")


class Grab(discord.ui.View):
    """Under a drop. Works after a restart too."""

    def __init__(self, label: str = "Grab it"):
        super().__init__(timeout=None)
        self.grab.emoji, self.grab.label = config.COIN, label

    @discord.ui.button(label="Grab it", style=discord.ButtonStyle.success, custom_id="drop:grab")
    async def grab(self, interaction: discord.Interaction, _):
        await interaction.response.defer()
        drops, db = interaction.client.get_cog("Drops"), interaction.client.db
        async with drops.lock:  # a drop that was only just posted may not be saved yet
            drop = await db.get("drop")
            if not drop or drop["message"] != interaction.message.id or drop["ends"] <= time.time():
                return await interaction.followup.send("That one's gone.", ephemeral=True)  # also if the winner taps twice
            if drop["kind"] != "group":
                await db.pay_drop([interaction.user.id])
            elif interaction.user.id in drop["people"]:
                return await interaction.followup.send("You're in. Wait for it to open.", ephemeral=True)
            else:
                await drops.join(interaction, drop)
        if drop["kind"] == "group":
            return await drops.wait(drop)
        shown = False
        try:
            shown = await drops.open(interaction, drop)
        except LOST as e:
            log.warning("Winner not shown: %s", e)
        if not shown:  # a mod deleted it meanwhile, but the coins are paid
            await interaction.followup.send(f"You got **{drop['coins']:,}** {config.COIN}", ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Drops(commands.Cog):
    """Coin drops"""

    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()  # one thing at a time, so there's never more than one drop out
        self.counted: dict[int, float] = {}
        self.people: set[int] = set()
        self.start_over()

    async def cog_load(self):
        self.bot.add_view(Grab())
        self.tidy.start()

    async def cog_unload(self):
        self.tidy.cancel()

    # --- when ---
    def start_over(self) -> None:
        self.last, self.left = time.monotonic(), random.randint(*MESSAGES)
        self.people.clear()

    async def golden(self) -> bool:
        return {**IDLE, **await self.bot.db.get("live", IDLE)}["active"]

    def is_time(self, user_id: int, golden: bool = False) -> bool:
        """Count someone talking. True when that brings the next drop."""
        often = GOLDEN if golden else 1
        now = time.monotonic()
        if now - self.counted.get(user_id, -EVERY) < EVERY:
            return False
        self.counted[user_id] = now
        self.people.add(user_id)
        self.left -= often
        if self.left > 0 or now < self.last + GAP / often or len(self.people) < PEOPLE:
            return False
        self.start_over()
        return True

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not self.bot.is_home(message.guild) or message.author.bot:
            return
        if message.channel not in [lookup.channel(message.guild, name) for name in CHANNELS]:
            return
        if self.is_time(message.author.id, await self.golden()) and await self.bot.db.get("lockdown") is None:
            try:
                await self.post(message.channel)
            except discord.HTTPException as e:
                log.warning("No drop in #%s: %s", message.channel, e)

    # --- the drop ---
    async def post(self, channel, kind: str | None = None) -> bool:
        """False if the last one is still waiting for someone."""
        async with self.lock:
            await self.clear()
            if await self.bot.db.get("drop"):
                return False
            kind = kind or random.choices(list(KINDS), [d.times for d in KINDS.values()])[0]
            drop, ends, group = KINDS[kind], time.time() + STAYS, kind == "group"
            rule = f"Press the button to get a share. It opens {SHARE} seconds after the first person is in." if group else \
                "The first to grab it keeps what's inside."
            golden = "\nIt's golden hour: he's live, so drops come three times as often." if await self.golden() else ""
            moving = await drawing.draw(partial(game_art.fall, kind, drop.name))
            message = await channel.send(
                f"**A {drop.name} dropped!** {rule} Gone <t:{int(ends)}:R>.{golden}",
                file=discord.File(io.BytesIO(moving), "drop.gif"), view=Grab("I'm in" if group else "Grab it"),
            )
            try:
                await self.bot.db.set("drop", {
                    "message": message.id, "channel": channel.id, "ends": ends, "kind": kind,
                    "coins": random.randrange(drop.low, drop.high + 1, 50), "people": [],
                })
            except Exception:
                await message.delete()  # its button could never work
                raise
            return True

    async def open(self, interaction: discord.Interaction, drop: dict) -> bool:
        """Show who got it and what was inside. The coins are already theirs. False if the post is gone."""
        member, kind, name = interaction.user, drop["kind"], KINDS[drop["kind"]].name
        show = interaction.edit_original_response
        got = f"{member.mention} grabbed the {name}!"
        with suppress(*LOST):  # the result still has to come
            await show(content=got, view=None)  # at once, so nobody keeps pressing while the pictures are drawn
        won = kind, await self.photos([member]), f"{cards.printable(member.display_name, member.name)} got it first", drop["coins"]
        return await self.reveal(show, won, f"{got} There were **{drop['coins']:,}** {config.COIN} inside.", got)

    async def photos(self, members: list) -> list[bytes]:
        economy, coin = self.bot.get_cog("Economy"), (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
        return [photo or coin for _, photo in await asyncio.gather(*(economy.photo(m) for m in members))]

    async def reveal(self, show, won: tuple, text: str, says: str) -> bool:
        return await self.bot.get_cog("Games").reveal(
            show, partial(game_art.opening, *won), partial(game_art.grabbed, *won), text, says=says)

    # --- group chests ---
    async def join(self, interaction: discord.Interaction, drop: dict) -> None:
        """One more in on it. The first one starts the clock."""
        if not drop["people"]:
            drop["ends"] = time.time() + SHARE
        drop["people"].append(interaction.user.id)
        await self.bot.db.set("drop", drop)
        try:
            await interaction.edit_original_response(
                content=f"**A group chest dropped!** Press to get a share. Opens <t:{int(drop['ends'])}:R>.\nIn: {crowd(drop['people'])}")
        except discord.HTTPException as e:
            log.warning("Group chest not updated: %s", e)

    async def wait(self, drop: dict) -> None:
        if len(drop["people"]) == 1:  # only once for each chest. If the bot stops meanwhile, the clean-up opens it
            await asyncio.sleep(max(0, drop["ends"] - time.time()) + .1)
            async with self.lock:
                await self.clear()

    async def share(self, drop: dict, message) -> None:
        """Open a group chest for everyone who's in."""
        people = drop["people"]
        share = await self.bot.db.pay_drop(people)
        each = f"**{share:,}** {config.COIN}{' each' if len(people) > 1 else ''}"
        got = f"{crowd(people)} opened the group chest!"
        if not message:
            return
        here = [m for u in people if (m := self.bot.home.get_member(u))][:game_art.SHOWN]
        line = f"{len(people)} people share {drop['coins']:,}" if len(people) > 1 else "Nobody else showed up"
        try:
            with suppress(*LOST):
                await message.edit(content=got, view=None)
            await self.reveal(message.edit, ("group", await self.photos(here), line, share), f"{got} They got {each}.", got)
        except LOST as e:  # the coins are paid anyway
            log.warning("Group chest not shown: %s", e)

    async def clear(self) -> None:
        """Open a group chest when it's time, and take away a drop that nobody grabbed."""
        drop = await self.bot.db.get("drop")
        if not drop or drop["ends"] > time.time():
            return
        channel = self.bot.get_channel(drop["channel"])  # finds threads too
        if drop["people"]:
            return await self.share(drop, channel and channel.get_partial_message(drop["message"]))
        if channel:
            try:
                await channel.get_partial_message(drop["message"]).delete()
            except discord.HTTPException as e:
                log.info("Old drop not deleted: %s", e)
        await self.bot.db.run("DELETE FROM settings WHERE key = 'drop'")

    async def deleted(self, message_ids: set[int]) -> None:
        """Someone removed the post, so it isn't waiting for anyone and a new one can come."""
        async with self.lock:
            drop = await self.bot.db.get("drop")
            if not drop or drop["message"] not in message_ids:
                return
            if drop["people"]:  # they were in on time, so they get their share
                await self.bot.db.pay_drop(drop["people"])
            else:
                await self.bot.db.run("DELETE FROM settings WHERE key = 'drop'")

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self.deleted({payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self.deleted(payload.message_ids)

    @tasks.loop(minutes=1)
    async def tidy(self):
        async with self.lock:
            await self.clear()

    @tidy.before_loop
    async def ready_first(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(kind="Leave empty for a random one")
    @app_commands.choices(kind=[app_commands.Choice(name=d.name.capitalize(), value=key) for key, d in KINDS.items()])
    async def drop(self, ctx, kind: str = None):
        """Drop coins in this channel for the first person to grab."""
        await ctx.defer(ephemeral=True)
        if not await self.post(ctx.channel, kind):
            raise commands.BadArgument("The last drop is still waiting for someone to grab it.")
        await ctx.send("Dropped.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Drops(bot))
