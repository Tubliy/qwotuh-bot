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

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.games import short
from cogs.moderation import Moderation
from core import cards, config, drawing, game_art, lookup
from core.answer import LOST, Press
from core.live import IDLE

log = logging.getLogger("drops")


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
    "rain": Drop("coin rain", 20_000, 20_000, 0),  # never by itself, only from the shop
}
SHARED = ("group", "rain")  # for everyone who presses in time
CHANNELS = ("general", "stream", "game-chat")
STAYS = 10 * 60  # seconds until nobody can grab it anymore
SHARE = 30  # seconds the others have after the first one is in on a group chest
GOLDEN = 3  # times as often while he's live
# A drop needs all of these since the last one. Each person counts once a minute, so spamming doesn't bring it closer.
GAP, MESSAGES, PEOPLE, EVERY = 25 * 60, (10, 25), 2, 60


def crowd(people: list[int], most: int = 25) -> str:
    """A message has no room for a hundred names."""
    more = len(people) - most
    return ", ".join(f"<@{u}>" for u in people[:most]) + (f" and {more} more" if more > 0 else "")


def opening(drop: dict) -> str:
    """What the post starts with."""
    return f"**<@{drop['by']}> made it rain {drop['coins']:,} coins!**" if drop.get("by") else f"**A {KINDS[drop['kind']].name} dropped!**"


class Grab(discord.ui.View):
    """Under a drop. Works after a restart too."""

    def __init__(self, label: str = "Grab it"):
        super().__init__(timeout=None)
        self.grab.emoji, self.grab.label = config.COIN, label

    @discord.ui.button(label="Grab it", style=discord.ButtonStyle.success, custom_id="drop:grab")
    async def grab(self, interaction: discord.Interaction, _):
        press = Press(interaction)
        drops, db = interaction.client.get_cog("Drops"), interaction.client.db
        async with drops.lock:  # a drop that was only just posted may not be saved yet
            drop = await db.get("drop")
            if not drop or drop["message"] != interaction.message.id or drop["ends"] <= time.time():
                return await press.say("That one's gone.")  # also if the winner taps twice
            if drop.get("by") == interaction.user.id:
                return await press.say("This one's from you, so it's for the others.")
            if drop["kind"] not in SHARED:
                await db.pay_drop([interaction.user.id])
            elif interaction.user.id in drop["people"]:
                return await press.say("You're in. Wait for it to open.")
            else:
                await drops.join(press, drop)
        if drop["kind"] in SHARED:
            return await drops.wait(drop)
        shown = False
        try:
            shown = await drops.open(press, drop)
        except LOST as e:
            log.warning("Winner not shown: %s", e)
        if not shown:  # a mod deleted it meanwhile, but the coins are paid
            await press.say(f"You got **{drop['coins']:,}** {config.COIN}")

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
            boss = self.bot.get_cog("Bosses")
            try:
                if boss and await boss.due():  # once a day it's a boss instead
                    await boss.arrive(message.channel)
                else:
                    await self.post(message.channel)
            except discord.HTTPException as e:
                log.warning("Nothing dropped in #%s: %s", message.channel, e)

    # --- the drop ---
    async def post(self, channel, kind: str | None = None, by: int | None = None, coins: int = 0) -> bool:
        """False if the last one is still waiting for someone. `by` is whoever pays for it, and how much."""
        async with self.lock:
            await self.clear()
            if await self.bot.db.get("drop"):
                return False
            kind = kind or random.choices(list(KINDS), [d.times for d in KINDS.values()])[0]
            ends, group, (name, low, high, _) = time.time() + STAYS, kind in SHARED, KINDS[kind]
            drop = {"kind": kind, "ends": ends, "coins": coins or random.randrange(low, high + 1, 50), "people": [], "by": by}
            rule = f"Press the button to get a share. It opens {SHARE} seconds after the first person is in." if group else \
                "The first to grab it keeps what's inside."
            golden = "\nIt's golden hour: he's live, so drops come three times as often." if await self.golden() else ""
            moving = await drawing.draw(partial(game_art.fall, kind, name))
            message = await channel.send(
                f"{opening(drop)} {rule} Gone <t:{int(ends)}:R>.{golden}",
                file=discord.File(io.BytesIO(moving), "drop.gif"), view=Grab("I'm in" if group else "Grab it"),
            )
            try:
                if not await self.bot.db.put_drop({**drop, "message": message.id, "channel": channel.id}):
                    raise commands.BadArgument(await short(self.bot.db, by))
            except Exception:
                await message.delete()  # its button could never work
                raise
            return True

    async def open(self, press: Press, drop: dict) -> bool:
        """Show who got it and what was inside. The coins are already theirs. False if the post is gone."""
        member, name = press.interaction.user, KINDS[drop["kind"]].name
        got, line = f"{member.mention} grabbed the {name}!", f"{cards.printable(member.display_name, member.name)} got it first"
        return await self.reveal(
            press.change, drop, [member], line, drop["coins"], got, f"There were **{drop['coins']:,}** {config.COIN} inside.")

    async def reveal(self, show, drop: dict, members: list, line: str, amount: int, says: str, text: str) -> bool:
        async def film():
            nonlocal photos
            photos = await self.bot.get_cog("Economy").photos(members)
            return await drawing.draw(partial(game_art.opening, drop["kind"], photos, line, amount))

        photos, moving = [], asyncio.ensure_future(film())
        with suppress(*LOST):  # the result still has to come
            await show(content=says, view=None)  # at once, so nobody keeps pressing while it's being drawn
        return await self.bot.get_cog("Games").reveal(
            show, moving, lambda: game_art.grabbed(drop["kind"], photos, line, amount), f"{says} {text}", says=says)

    def ahead(self) -> list:
        return [partial(game_art.fall, kind, drop.name) for kind, drop in KINDS.items()]

    # --- group chests ---
    async def join(self, press: Press, drop: dict) -> None:
        """One more in on it. The first one starts the clock."""
        if not drop["people"]:
            drop["ends"] = time.time() + SHARE
        drop["people"].append(press.interaction.user.id)
        await self.bot.db.set("drop", drop)
        try:
            await press.change(
                content=f"{opening(drop)} Press to get a share. Opens <t:{int(drop['ends'])}:R>.\nIn: {crowd(drop['people'])}")
        except LOST as e:  # they're in, so the clock has to start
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
        name = KINDS[drop["kind"]].name
        got = f"{crowd(people)} caught <@{drop['by']}>'s {name}!" if drop.get("by") else f"{crowd(people)} opened the {name}!"
        if not message:
            return
        here = [m for u in people if (m := self.bot.home.get_member(u))][:game_art.SHOWN]
        line = f"{len(people)} people share {drop['coins']:,}" if len(people) > 1 else "Nobody else showed up"
        try:
            await self.reveal(message.edit, drop, here, line, share, got, f"They got {each}.")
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
        await self.take_back(drop)

    async def take_back(self, drop: dict) -> None:
        """Nobody got it. Whoever paid for it gets their coins back."""
        if not drop.get("by"):
            return await self.bot.db.run("DELETE FROM settings WHERE key = 'drop'")
        await self.bot.db.pay_drop([drop["by"]])
        if user := self.bot.get_user(drop["by"]):
            await Moderation.tell(user, f"Nobody came to your {KINDS[drop['kind']].name}, so you got your {drop['coins']:,} Q Coins back.")

    async def deleted(self, message_ids: set[int]) -> None:
        """Someone removed the post, so it isn't waiting for anyone and a new one can come."""
        async with self.lock:
            drop = await self.bot.db.get("drop")
            if not drop or drop["message"] not in message_ids:
                return
            if drop["people"]:  # they were in on time, so they get their share
                await self.bot.db.pay_drop(drop["people"])
            else:
                await self.take_back(drop)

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
