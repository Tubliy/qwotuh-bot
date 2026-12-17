"""Heists: up to eight people bet the same and break into the bank. Everyone picks a wire, a place to hide,
and in the vault when to run. Each result is saved before it's shown, and what someone has in the heist is kept in
the database, so a restart or an error in the middle pays it back."""
import asyncio
import io
import logging
import random
import time
from functools import partial
from typing import Callable, NamedTuple

import aiohttp
import discord
from discord.ext import commands

from cogs.games import NOT_ENOUGH, stage
from core import cards, config, drawing, heist_art

log = logging.getLogger("heists")
CREW = 8
JOIN, THINK = 60, 25  # seconds to join, and for each choice
# Of four wires and four places one is bad, so 9 in 16 get to the vault. Then each grab can bring the police.
# However far someone goes, about 75 to 90% of the bets comes back, so it can't be farmed.
LOOT = (1.6, 2, 2.8, 4.5, 8)  # times the bet
POLICE = (20, 30, 40, 50)  # percent
BROKE_OFF = {"content": "**The heist broke off.** Whoever was still in it got their coins back.", "attachments": [], "view": None}


class Danger(NamedTuple):
    ask: str
    choices: dict[str, tuple[str, str]]  # emoji and label
    still: Callable  # the picture with the question
    moving: Callable  # what happens to everyone
    bad: str  # for whoever picked the wrong one
    fine: str


WIRES = Danger(
    "**Cut a wire.** One of them sets off the alarm, and whoever cuts it is out. Too slow and one gets picked for you.",
    {"red": ("🟥", "Red"), "blue": ("🟦", "Blue"), "yellow": ("🟨", "Yellow"), "white": ("⬜", "White")},
    heist_art.wires, heist_art.snip, "cut the wrong wire and got caught", "The alarm was on the {} one",
)
PLACES = Danger(
    "**The guard is coming, hide!** He's going to look in one of these. Too slow and one gets picked for you.",
    {key: (emoji, heist_art.SPOTS[key]) for key, emoji in {"locker": "🚪", "crate": "📦", "trash": "🗑️", "curtain": "🎭"}.items()},
    heist_art.spots, heist_art.search, "got caught", "He only checked the {}",
)


def loot(bet: int, level: int) -> int:
    return round(bet * LOOT[level])


def who(people: list[discord.Member]) -> str:
    """For on a picture."""
    names = [cards.printable(p.display_name, p.name) for p in people]
    return " and ".join(names) if len(names) < 3 else f"{len(names)} people"


def tag(people: list[discord.Member]) -> str:
    return ", ".join(p.mention for p in people)


class Buttons(discord.ui.View):
    """Counts its own time, because Discord's starts over with every press."""

    def __init__(self):
        super().__init__(timeout=None)
        self.done = asyncio.Event()
        self.editing = asyncio.Lock()  # one edit at a time, so the newest is the one that stays

    async def wait_for(self, seconds: int) -> None:
        try:
            await asyncio.wait_for(self.done.wait(), seconds)
        except asyncio.TimeoutError:
            self.done.set()
        asyncio.get_running_loop().call_later(30, self.stop)  # until the buttons are gone, a late press still gets an answer

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Lobby(Buttons):
    def __init__(self, heists, host: discord.Member, bet: int):
        super().__init__()
        self.heists, self.host, self.bet = heists, host, bet
        self.crew, self.faces = [host], {}
        self.ends = int(time.time()) + JOIN

    async def page(self) -> dict:
        crew = list(self.crew)  # it can change meanwhile, and then the next picture is right
        for member in crew:
            if member.id not in self.faces:
                self.faces[member.id] = await self.heists.photo(member)
        picture = await drawing.draw(partial(heist_art.lobby, [self.faces[m.id] for m in crew], self.bet))
        return {
            "content": f"{self.host.mention} is planning a heist. It costs **{self.bet:,}** {config.COIN} to join and can pay "
                       f"up to {LOOT[-1]} times that. Starts <t:{self.ends}:R>.\nIn: {tag(crew)}",
            "attachments": [discord.File(picture, "heist.png")],
        }

    async def redraw(self, interaction: discord.Interaction) -> None:
        async with self.editing:
            if not self.done.is_set():
                await interaction.edit_original_response(**await self.page())

    @discord.ui.button(label="Join", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, _):
        member, say = interaction.user, partial(interaction.response.send_message, ephemeral=True)
        if member in self.crew:
            return await say("You're already in.")
        if (await interaction.client.db.user(member.id))["coins"] < self.bet:
            return await say(NOT_ENOUGH)
        if self.done.is_set() or len(self.crew) >= CREW or member in self.crew:
            return await say("Too late, they're leaving without you.")
        self.crew.append(member)
        await interaction.response.defer()
        await self.redraw(interaction)
        if len(self.crew) == CREW:
            self.done.set()

    @discord.ui.button(label="Start now", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, _):
        if interaction.user != self.host:
            return await interaction.response.send_message(f"Only {self.host.mention} can start it early.", ephemeral=True)
        self.done.set()
        await interaction.response.defer()

    @discord.ui.button(label="Leave", style=discord.ButtonStyle.secondary)
    async def leave(self, interaction: discord.Interaction, _):
        if interaction.user not in self.crew or self.done.is_set():
            return await interaction.response.send_message("You're not in this one." if not self.done.is_set() else "Too late.", ephemeral=True)
        if interaction.user == self.host:  # all before answering, because it may start meanwhile
            self.crew.clear()
            self.done.set()
        else:
            self.crew.remove(interaction.user)
        await interaction.response.defer()
        await self.redraw(interaction)


class Choice(Buttons):
    """Everyone who's still in it picks one, and can change it until the last one has picked or the time is up."""

    def __init__(self, crew: list[discord.Member], ask: str, choices: dict[str, tuple[str, str]]):
        super().__init__()
        self.crew, self.ask, self.choices = crew, ask, choices
        self.picked: dict[int, str] = {}
        self.ends = int(time.time()) + THINK
        for i, (key, (emoji, label)) in enumerate(choices.items()):
            button = discord.ui.Button(label=label, emoji=emoji, style=discord.ButtonStyle.secondary)
            button.callback = partial(self.press, key)
            self.add_item(button)

    def words(self, over: bool = False) -> str:
        """Who picked what, for all to see."""
        lines = [f"{emoji} {label}: {tag(theirs)}" for key, (emoji, label) in self.choices.items()
                 if (theirs := [m for m in self.crew if self.picked.get(m.id) == key])]
        if left := [m for m in self.crew if m.id not in self.picked]:
            lines.append(f"{'Too slow' if over else 'Still thinking'}: {tag(left)}")
        return "\n".join([self.ask if over else f"{self.ask} Time's up <t:{self.ends}:R>.", *lines])

    async def press(self, key: str, interaction: discord.Interaction):
        if interaction.user not in self.crew:
            return await interaction.response.send_message("You're not in there. Start the next one with `/heist`.", ephemeral=True)
        if self.done.is_set():
            return await interaction.response.defer()
        self.picked[interaction.user.id] = key
        if len(self.picked) == len(self.crew):
            self.done.set()
        await interaction.response.defer()
        async with self.editing:
            if not self.done.is_set():  # after the last one, ask() does it
                await interaction.edit_original_response(content=self.words())


class Heists(commands.Cog):
    """Heists"""

    def __init__(self, bot):
        self.bot = bot
        self.channel = None  # where one is going on. Only one at a time

    async def cog_load(self):
        await self.bot.db.pay_stakes()  # the bot stopped in the middle of one

    @commands.Cog.listener()
    async def on_ready(self):
        """Tell the people whose heist stopped with the bot."""
        post = await self.bot.db.get("heist")
        if not post or self.channel:
            return
        await self.forget()
        if channel := self.bot.get_channel(post[0]):
            try:
                await channel.get_partial_message(post[1]).edit(**BROKE_OFF)
            except discord.HTTPException as e:
                log.info("Old heist not updated: %s", e)

    async def forget(self) -> None:
        await self.bot.db.run("DELETE FROM settings WHERE key = 'heist'")

    async def photo(self, member: discord.Member) -> bytes:
        _, photo = await self.bot.get_cog("Economy").photo(member)
        return photo or (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()

    async def ask(self, show, crew: list, text: str, choices: dict, still) -> dict[int, str]:
        picture = await drawing.draw(still)
        choice = Choice(crew, text, choices)
        await show(content=choice.words(), attachments=[discord.File(picture, "heist.png")], view=choice)
        await choice.wait_for(THINK)
        async with choice.editing:
            await show(content=choice.words(True), view=None)  # at once, so nobody keeps pressing while it's being drawn
        return choice.picked

    async def play(self, show, moving) -> None:
        gif, seconds = await drawing.draw(moving)
        try:
            await show(attachments=[discord.File(io.BytesIO(gif), "heist.gif")])
        except discord.NotFound:
            raise
        except (discord.HTTPException, aiohttp.ClientError) as e:  # what happens is saved, so go on without it
            return log.warning("Animation not shown: %s", e)
        await asyncio.sleep(seconds)

    async def danger(self, show, crew: list, faces: dict, danger: Danger, before: str = "") -> tuple[list, str]:
        """Whoever picks the wrong one is out. Returns who isn't, and what happened."""
        picked = await self.ask(show, crew, before + danger.ask, danger.choices, danger.still)
        picks = [picked.get(m.id) or random.choice(list(danger.choices)) for m in crew]  # too slow: any of them
        wrong = random.choice(list(danger.choices))  # only now, so it can't be found out
        caught = [m for m, pick in zip(crew, picks) if pick == wrong]
        await self.bot.db.lose_stakes([m.id for m in caught])
        line = f"{who(caught)} {danger.bad}" if caught else danger.fine.format(danger.choices[wrong][1].lower())
        await self.play(show, partial(danger.moving, [faces[m.id] for m in crew], picks, wrong, line))
        return [m for m in crew if m not in caught], f"{tag(caught)} {danger.bad}.\n" if caught else ""

    async def vault(self, show, crew: list, faces: dict, bet: int, before: str) -> dict[int, int]:
        """Grab more or run, again and again. Returns what everyone got out with."""
        db, out = self.bot.db, {}
        await db.raise_stakes(loot(bet, 0))
        for level, police in enumerate(POLICE):
            if not crew:
                break
            now, more = loot(bet, level), loot(bet, level + 1)
            picked = await self.ask(
                show, crew, f"{before}**You're in the vault!** You have **{now:,}** {config.COIN}{' each' if len(crew) > 1 else ''}. "
                f"Grab more to get **{more:,}**, but there's a {police}% chance the police come and you lose it all. Too slow and you run.",
                {"more": ("💰", "Grab more"), "run": ("🏃", f"Run with {now:,}")},
                partial(heist_art.vault, [faces[m.id] for m in crew], now, police),
            )
            stays = [picked.get(m.id) == "more" for m in crew]  # too slow: run
            ran, left = [m for m, s in zip(crew, stays) if not s], [m for m, s in zip(crew, stays) if s]
            busted = bool(left) and random.randrange(100) < police
            await db.pay_stakes([m.id for m in ran])
            out |= {m.id: now for m in ran}
            if busted:
                await db.lose_stakes([m.id for m in left])
            elif left:
                await db.raise_stakes(more)
            line = f"The police got {who(left)}" if busted else "The vault is empty!" if level + 1 == len(POLICE) else "Nobody heard a thing"
            await self.play(show, partial(heist_art.grab, [faces[m.id] for m in crew], stays, now, more, busted, line))
            before = f"{tag(ran)} ran with **{now:,}** {config.COIN}{' each' if len(ran) > 1 else ''}.\n" if ran else ""
            crew = [] if busted else left
        await db.pay_stakes([m.id for m in crew])  # they took everything there was
        return out | {m.id: loot(bet, len(POLICE)) for m in crew}

    async def rob(self, host: discord.Member, bet: int, show) -> None:
        lobby = Lobby(self, host, bet)
        post = await show(**await lobby.page(), view=lobby)
        await self.bot.db.set("heist", [post.channel.id, post.id])  # so a restart can say it's off
        await lobby.wait_for(JOIN)
        async with lobby.editing:  # someone who joined just now may still be getting drawn
            crew, faces = list(lobby.crew), lobby.faces
            await show(view=None)
        if not crew:
            return await show(content=f"{host.mention} called it off.", attachments=[], view=None)
        paid = await self.bot.db.stake([m.id for m in crew], bet)
        broke, crew = [m for m in crew if m.id not in paid], [m for m in crew if m.id in paid]
        for member in crew:
            if member.id not in faces:
                faces[member.id] = await self.photo(member)
        note = f"{tag(broke)} couldn't cover the bet.\n" if broke else ""
        if not crew:
            return await show(content=f"{note}The heist is off.", attachments=[], view=None)
        left, out = crew, {}
        for part in (WIRES, PLACES):
            if left:
                left, note = await self.danger(show, left, faces, part, note)
        if left:
            out = await self.vault(show, left, faces, bet, note)
        won = [out.get(m.id, 0) for m in crew]
        lines = [f"{m.mention} got away with **{w:,}** {config.COIN}" if w else f"{m.mention} got caught and lost **{bet:,}**" for m, w in zip(crew, won)]
        over = "\n".join(["**The heist is over.**", *lines])
        self.end = {"content": over, "attachments": [], "view": None}
        try:
            if away := [faces[m.id] for m in crew if m.id in out]:
                await self.play(show, partial(heist_art.drive, away))
            picture = await drawing.draw(partial(heist_art.getaway, [faces[m.id] for m in crew], won, bet))
            await show(content=over, attachments=[discord.File(picture, "heist.png")], view=None)
        except discord.NotFound:
            raise
        except Exception:  # everyone has their coins already, so what they read has to be right
            log.warning("End of the heist not shown", exc_info=True)
            await show(**self.end)

    @commands.hybrid_command()
    async def heist(self, ctx, bet: commands.Range[int, 100, 10_000]):
        """Rob the bank with up to 7 others. Everyone bets the same and picks for themselves."""
        if self.channel:
            raise commands.BadArgument(f"There's already a heist going on in {self.channel.mention}. Join it if it hasn't started yet, or wait until it's over.")
        self.channel, self.end, show = ctx.channel, BROKE_OFF, stage(ctx.send)
        try:
            if (await self.bot.db.user(ctx.author.id))["coins"] < bet:
                raise commands.BadArgument(NOT_ENOUGH)
            await ctx.defer()
            try:
                await self.rob(ctx.author, bet, show)
            except discord.NotFound:  # a mod deleted the post
                raise commands.BadArgument("The heist was deleted, so whoever was still in it got their coins back.")
            except Exception:
                await self.bot.db.pay_stakes()
                try:
                    await show(**self.end)
                except (discord.HTTPException, aiohttp.ClientError) as e:
                    log.warning("Broken off heist not updated: %s", e)
                raise
        finally:
            self.channel = None
            await self.bot.db.pay_stakes()  # nothing, unless it broke off halfway
            await self.forget()


async def setup(bot):
    await bot.add_cog(Heists(bot))
