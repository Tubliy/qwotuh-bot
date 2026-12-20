"""Heists: up to eight people bet the same and break into the bank. Everyone picks a wire, a place to hide,
and in the vault when to run. Each result is saved before it's shown, and what someone has in the heist is kept in
the database, so a restart or an error in the middle pays it back. Drawing takes a while on a small host, so the next
picture is drawn while people are watching an animation. Only what comes of a choice has to wait for it.
Hot potato uses the same lobby, bets and paying back."""
import asyncio
import io
import logging
import random
import time
from contextlib import asynccontextmanager
from functools import partial
from typing import Callable, NamedTuple

import aiohttp
import discord
from discord.ext import commands

from cogs.games import short, stage
from core import cards, config, drawing, heist_art

log = logging.getLogger("heists")
CREW = 8
JOIN, THINK = 60, 25  # seconds to join, and for each choice
# Of four wires and four places one is bad, so 9 in 16 get to the vault. Then each grab can bring the police.
# However far someone goes, about 75 to 90% of the bets comes back, so it can't be farmed.
LOOT = (1.6, 2, 2.8, 4.5, 8)  # times the bet
POLICE = (20, 30, 40, 50)  # percent
BROKE_OFF = {"content": "**The game broke off.** Every bet that was still in play was paid back.", "attachments": [], "view": None}


class Danger(NamedTuple):
    ask: str
    choices: dict[str, tuple[str, str]]  # emoji and label
    moving: Callable  # what happens to everyone
    bad: str  # for whoever picked the wrong one
    fine: str


WIRES = Danger(
    "**Cut a wire.** One of them sets off the alarm, and whoever cuts it is out. Too slow and one gets picked for you.",
    {"red": ("🟥", "Red"), "blue": ("🟦", "Blue"), "yellow": ("🟨", "Yellow"), "white": ("⬜", "White")},
    heist_art.snip, "cut the wrong wire and got caught", "The alarm was on the {} one",
)
PLACES = Danger(
    "**The guard is coming, hide!** He's going to look in one of these. Too slow and one gets picked for you.",
    {key: (emoji, heist_art.SPOTS[key]) for key, emoji in {"locker": "🚪", "crate": "📦", "trash": "🗑️", "curtain": "🎭"}.items()},
    heist_art.search, "got caught", "He only checked the {}",
)


def loot(bet: int, level: int) -> int:
    return round(bet * LOOT[level])


def who(people: list[discord.Member]) -> str:
    """For on a picture."""
    names = [cards.printable(p.display_name, p.name) for p in people]
    return " and ".join(names) if len(names) < 3 else f"{len(names)} people"


def still(picture: bytes) -> list[discord.File]:
    return [discord.File(io.BytesIO(picture), "heist.jpg")]


def tag(people: list[discord.Member]) -> str:
    return ", ".join(p.mention for p in people)


async def film(show, **what) -> bool:
    """Show an animation. What happens in it is saved already, so if the connection drops the game goes on without it."""
    try:
        await show(**what)
        return True
    except discord.NotFound:
        raise
    except (discord.HTTPException, aiohttp.ClientError) as e:
        log.warning("Animation not shown: %s", e)
        return False


async def call_off(bot, key: str, what: dict) -> None:
    """The bot stopped in the middle of a game. Say so on the post, which is saved under this key. If it was over already,
    how it went is saved with it."""
    if not (post := await bot.db.get(key)):
        return
    await bot.db.run("DELETE FROM settings WHERE key = ?", key)
    if channel := bot.get_channel(post[0]):
        try:
            await channel.get_partial_message(post[1]).edit(**what | {"content": text for text in post[2:]})
        except discord.HTTPException as e:
            log.info("Old game not updated: %s", e)


class Buttons(discord.ui.View):
    """Counts its own time, because Discord's starts over with every press."""

    def __init__(self, seconds: float):
        super().__init__(timeout=None)
        self.ends = time.time() + seconds  # people see this count down
        self.done = asyncio.Event()
        self.editing = asyncio.Lock()  # one edit at a time, so the newest is the one that stays
        self.newest, self.gone = None, False

    async def decided(self) -> None:
        try:
            await asyncio.wait_for(self.done.wait(), self.ends - time.time())
        except asyncio.TimeoutError:
            self.done.set()
        asyncio.get_running_loop().call_later(30, self.stop)  # until the buttons are gone, a late press still gets an answer

    async def answer(self, interaction: discord.Interaction, page: Callable[[], dict], last: bool = False) -> None:
        """Show what a press changed, all in one go, because people wait for every trip to Discord.
        When many press at once only the newest is shown. The last one also takes the buttons away."""
        free = self.newest is None and not self.editing.locked()  # the lock alone is open for a moment while others still wait
        if not free:  # Discord only waits three seconds for an answer
            await interaction.response.defer()
        self.newest = interaction  # only now, or in a big crowd there's always a newer one that isn't ready either
        edit = interaction.response.edit_message if free else interaction.edit_original_response
        async with self.editing:
            if last:
                if not self.gone:  # or it would take them off the next question
                    await edit(**page(), view=None)
                    self.gone = True
            elif free or self.newest is interaction and not self.done.is_set():
                await edit(**page())
            if self.newest is interaction:
                self.newest = None

    async def close(self, show, **what) -> None:
        """Take the buttons away, unless the last press did."""
        async with self.editing:
            if not self.gone:
                self.gone = True
                await show(**what, view=None)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Lobby(Buttons):
    least = 1  # people it takes

    def __init__(self, heists, host: discord.Member, bet: int):
        super().__init__(JOIN)
        self.heists, self.host, self.bet = heists, host, bet
        self.crew, self.faces = [host], {}

    def says(self) -> str:
        return (f"{self.host.mention} is planning a heist. It costs **{self.bet:,}** {config.COIN} to join and can pay "
                f"up to {LOOT[-1]} times that.")

    def picture(self, faces: list[bytes]) -> partial:
        return partial(heist_art.lobby, faces, self.bet)

    async def page(self) -> dict:
        crew = list(self.crew)  # it can change meanwhile, and then the next picture is right
        for member in crew:
            if member.id not in self.faces:
                self.faces[member.id] = await self.heists.bot.get_cog("Economy").photo(member)
        picture = await drawing.draw(self.picture([self.faces[m.id] for m in crew]))
        return {"content": f"{self.says()} Starts <t:{int(self.ends)}:R>.\nIn: {tag(crew)}", "attachments": still(picture)}

    async def redraw(self, interaction: discord.Interaction) -> None:
        """When many join at once only the newest picture is drawn."""
        self.newest = interaction
        await interaction.response.defer()
        async with self.editing:
            if self.newest is interaction and not self.done.is_set():
                await interaction.edit_original_response(**await self.page())
            if self.newest is interaction:
                self.newest = None

    @discord.ui.button(label="Join", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, _):
        member, say = interaction.user, partial(interaction.response.send_message, ephemeral=True)
        if member in self.crew:
            return await say("You're already in.")
        if (await interaction.client.db.user(member.id))["coins"] < self.bet:
            return await say(await short(interaction.client.db, member.id))
        if self.done.is_set() or len(self.crew) >= CREW or member in self.crew:
            return await say("Too late, it's starting without you.")
        self.crew.append(member)
        await self.redraw(interaction)
        if len(self.crew) == CREW:
            self.done.set()

    @discord.ui.button(label="Start now", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, _):
        if interaction.user != self.host:
            return await interaction.response.send_message(f"Only {self.host.mention} can start it early.", ephemeral=True)
        if len(self.crew) < self.least:
            return await interaction.response.send_message("Nobody else is in yet.", ephemeral=True)
        if self.done.is_set():
            return await interaction.response.defer()
        self.done.set()
        await self.answer(interaction, dict, last=True)

    @discord.ui.button(label="Leave", style=discord.ButtonStyle.secondary)
    async def leave(self, interaction: discord.Interaction, _):
        if interaction.user not in self.crew or self.done.is_set():
            return await interaction.response.send_message("You're not in this one." if not self.done.is_set() else "Too late.", ephemeral=True)
        if interaction.user == self.host:  # all before answering, because it may start meanwhile
            self.crew.clear()
            self.done.set()
        else:
            self.crew.remove(interaction.user)
        await self.redraw(interaction)


class Choice(Buttons):
    """Everyone who's still in it picks one, and can change it until the last one has picked or the time is up."""

    def __init__(self, crew: list[discord.Member], ask: str, choices: dict[str, tuple[str, str]]):
        super().__init__(THINK)
        self.crew, self.ask, self.choices = crew, ask, choices
        self.picked: dict[int, str] = {}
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
        return "\n".join([self.ask if over else f"{self.ask} Time's up <t:{int(self.ends)}:R>.", *lines])

    async def press(self, key: str, interaction: discord.Interaction):
        if interaction.user not in self.crew:
            return await interaction.response.send_message("You're not in there. Start the next one with `/heist`.", ephemeral=True)
        if self.done.is_set():
            return await interaction.response.defer()
        self.picked[interaction.user.id] = key
        if last := len(self.picked) == len(self.crew):
            self.done.set()  # so the drawing starts right now
        await self.answer(interaction, lambda: {"content": self.words(last)}, last)


class Heists(commands.Cog):
    """Heists"""

    def __init__(self, bot):
        self.bot = bot
        self.channel = None  # where one is going on. Only one at a time

    async def cog_load(self):
        await self.bot.db.pay_stakes()  # the bot stopped in the middle of one

    @commands.Cog.listener()
    async def on_ready(self):
        """Tell the people whose game stopped with the bot."""
        if not self.channel:
            await call_off(self.bot, "heist", BROKE_OFF)

    def ahead(self) -> list:
        return [heist_art.wires, heist_art.spots]

    async def ask(self, show, crew: list, text: str, choices: dict, picture: bytes) -> Choice:
        choice = Choice(crew, text, choices)
        await show(content=choice.words(), attachments=still(picture), view=choice)
        await choice.decided()
        return choice

    async def outcome(self, show, choice: Choice, moving) -> tuple[bytes, float]:
        """Draw what comes of it while the buttons are being taken away."""
        drawn = asyncio.ensure_future(drawing.draw(moving))
        await choice.close(show, content=choice.words(True))
        return await drawn

    async def play(self, show, moving: tuple[bytes, float], then):
        """Show an animation, and draw what comes after it meanwhile."""
        gif, seconds = moving
        seen = await film(show, attachments=[discord.File(io.BytesIO(gif), "heist.gif")])
        _, after = await asyncio.gather(asyncio.sleep(seconds if seen else 0), drawing.draw(then))
        return after

    async def danger(self, show, crew: list, faces: dict, danger: Danger, picture: bytes, before: str = "") -> tuple[list, str, tuple]:
        """Whoever picks the wrong one is out. Returns who isn't, what happened, and the animation of it."""
        choice = await self.ask(show, crew, before + danger.ask, danger.choices, picture)
        picks = [choice.picked.get(m.id) or random.choice(list(danger.choices)) for m in crew]  # too slow: any of them
        wrong = random.choice(list(danger.choices))  # only now, so it can't be found out
        caught = [m for m, pick in zip(crew, picks) if pick == wrong]
        line = f"{who(caught)} {danger.bad}" if caught else danger.fine.format(danger.choices[wrong][1].lower())
        moving = await self.outcome(show, choice, partial(danger.moving, [faces[m.id] for m in crew], picks, wrong, line))
        await self.bot.db.lose_stakes([m.id for m in caught])  # if the post is gone, nobody got this far
        return [m for m in crew if m not in caught], f"{tag(caught)} {danger.bad}.\n" if caught else "", moving

    async def vault(self, show, crew: list, faces: dict, bet: int, before: str, moving: tuple) -> tuple[dict[int, int], tuple]:
        """Grab more or run, again and again. `moving` is how they got in. Returns what everyone got out with, and the last animation."""
        db, out = self.bot.db, {}
        await db.raise_stakes(loot(bet, 0))
        for level, police in enumerate(POLICE):
            if not crew:
                break
            now, more = loot(bet, level), loot(bet, level + 1)
            picture = await self.play(show, moving, partial(heist_art.vault, [faces[m.id] for m in crew], now, police))
            choice = await self.ask(
                show, crew, f"{before}**You're in the vault!** You have **{now:,}** {config.COIN}{' each' if len(crew) > 1 else ''}. "
                f"Grab more to get **{more:,}**, but there's a {police}% chance the police come and you lose it all. Too slow and you run.",
                {"more": ("💰", "Grab more"), "run": ("🏃", f"Run with {now:,}")}, picture,
            )
            stays = [choice.picked.get(m.id) == "more" for m in crew]  # too slow: run
            ran, left = [m for m, s in zip(crew, stays) if not s], [m for m, s in zip(crew, stays) if s]
            busted = bool(left) and random.randrange(100) < police
            line = f"The police got {who(left)}" if busted else "The vault is empty!" if level + 1 == len(POLICE) else "Nobody heard a thing"
            moving = await self.outcome(show, choice, partial(heist_art.grab, [faces[m.id] for m in crew], stays, now, more, busted, line))
            await db.pay_stakes([m.id for m in ran])
            out |= {m.id: now for m in ran}
            if busted:
                await db.lose_stakes([m.id for m in left])
            elif left:
                await db.raise_stakes(more)
            before = f"{tag(ran)} ran with **{now:,}** {config.COIN}{' each' if len(ran) > 1 else ''}.\n" if ran else ""
            crew = [] if busted else left
        await db.pay_stakes([m.id for m in crew])  # they took everything there was
        return out | {m.id: loot(bet, len(POLICE)) for m in crew}, moving

    async def gather(self, lobby: Lobby, show) -> tuple[list[discord.Member], dict[int, bytes], str]:
        """Wait for people to join and take their bets. Returns who's in, their faces, and who couldn't pay. Nobody if it's off."""
        async def off(why: str) -> tuple:
            await show(content=why, attachments=[], view=None)
            return [], {}, ""
        post = await show(**await lobby.page(), view=lobby)
        await self.bot.db.set("heist", [post.channel.id, post.id])  # so a restart can say it's off
        await lobby.decided()
        await lobby.close(show)  # someone who joined just now may still be getting drawn, so this waits for that
        crew, faces = list(lobby.crew), lobby.faces
        if not crew:
            return await off(f"{lobby.host.mention} called it off.")
        if len(crew) < lobby.least:
            return await off("Nobody else joined, so it's off. Nobody paid anything.")
        paid = await self.bot.db.stake([m.id for m in crew], lobby.bet)
        broke, crew = [m for m in crew if m.id not in paid], [m for m in crew if m.id in paid]
        for member in crew:
            if member.id not in faces:
                faces[member.id] = await self.bot.get_cog("Economy").photo(member)
        note = f"{tag(broke)} couldn't cover the bet.\n" if broke else ""
        if len(crew) < lobby.least:
            await self.bot.db.pay_stakes()
            return await off(f"{note}That's not enough people, so it's off.")
        return crew, faces, note

    @asynccontextmanager
    async def ending(self, show, over: str):
        """For showing how it went. Everyone has their coins already, so what they read has to be right, also without a picture."""
        self.end = {"content": over, "attachments": [], "view": None}
        await self.bot.db.set("heist", [*await self.bot.db.get("heist"), over])  # for if the bot restarts right now
        try:
            yield
        except discord.NotFound:
            raise
        except Exception:
            log.warning("End of the game not shown", exc_info=True)
            await show(**self.end)

    async def rob(self, host: discord.Member, bet: int, show) -> None:
        crew, faces, note = await self.gather(Lobby(self, host, bet), show)
        if not crew:
            return
        out = {}
        left, note, moving = await self.danger(show, crew, faces, WIRES, await drawing.draw(heist_art.wires), note)
        if left:
            picture = await self.play(show, moving, heist_art.spots)
            left, note, moving = await self.danger(show, left, faces, PLACES, picture, note)
        if left:
            out, moving = await self.vault(show, left, faces, bet, note, moving)
        won = [out.get(m.id, 0) for m in crew]
        lines = [f"{m.mention} got away with **{w:,}** {config.COIN}" if w else f"{m.mention} got caught and lost **{bet:,}**" for m, w in zip(crew, won)]
        over = "\n".join(["**The heist is over.**", *lines])
        async with self.ending(show, over):
            if away := [faces[m.id] for m in crew if m.id in out]:
                moving = await self.play(show, moving, partial(heist_art.drive, away))
            picture = await self.play(show, moving, partial(heist_art.getaway, [faces[m.id] for m in crew], won, bet))
            await show(content=over, attachments=still(picture), view=None)

    async def run(self, ctx, bet: int, play) -> None:
        """A game that everyone bets on. `play` gets the host, the bet, and a way to show things. Only one at a time."""
        if self.channel:
            raise commands.BadArgument(f"There's already a game going on in {self.channel.mention}. Join it if it hasn't started yet, or wait until it's over.")
        self.channel, self.end, show = ctx.channel, BROKE_OFF, stage(ctx.send)
        try:
            if (await self.bot.db.user(ctx.author.id))["coins"] < bet:
                raise commands.BadArgument(await short(self.bot.db, ctx.author.id))
            await ctx.defer()
            try:
                await play(ctx.author, bet, show)
            except discord.NotFound:  # a mod deleted the post
                over = self.end is not BROKE_OFF  # then everyone has what they won
                raise commands.BadArgument(self.end["content"] if over else "The post was deleted, so every bet that was still in play was paid back.")
            except Exception:
                await self.bot.db.pay_stakes()
                try:
                    await show(**self.end)
                except (discord.HTTPException, aiohttp.ClientError) as e:
                    log.warning("Broken off game not updated: %s", e)
                raise
        finally:
            self.channel = None
            await self.bot.db.pay_stakes()  # nothing, unless it broke off halfway
            await self.bot.db.run("DELETE FROM settings WHERE key = 'heist'")

    @commands.hybrid_command()
    async def heist(self, ctx, bet: commands.Range[int, 100, 10_000]):
        """Rob the bank with up to 7 others. Everyone bets the same and picks for themselves."""
        await self.run(ctx, bet, self.rob)


async def setup(bot):
    await bot.add_cog(Heists(bot))
