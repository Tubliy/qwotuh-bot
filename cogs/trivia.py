"""Trivia: five questions that everyone in chat can answer with a button. The first answer someone gives is the one that counts.
Coins are paid after every question, before anyone sees who was right, so nothing gets lost if it breaks off."""
import asyncio
import json
import logging
import random
import time
from collections import Counter
from functools import partial

import discord
from discord.ext import commands

from cogs.drops import crowd
from cogs.games import stage
from cogs.heists import Buttons, call_off, film, still
from cogs.potato import moving
from core import cards, config, drawing, party_art
from core.answer import LOST

log = logging.getLogger("trivia")
QUESTIONS = config.ROOT / "assets" / "trivia.json"  # each is the question, the right answer and three wrong ones
MANY, THINK, LOOK = 5, 15, 6  # questions, seconds to answer one, and seconds to see what it was
RIGHT, FAST = 300, 200  # coins for a right answer, and extra for the fastest one
EVERY = 30 * 60  # seconds between two rounds
BROKE_OFF = {"content": "**Trivia broke off.** Every right answer so far is paid.", "attachments": [], "view": None}


class Question(Buttons):
    def __init__(self, number: int):
        super().__init__(THINK)
        self.number, self.picked = number, {}  # who picked what, the fastest first
        for i, letter in enumerate("ABCD"):
            button = discord.ui.Button(label=letter, style=discord.ButtonStyle.primary)
            button.callback = partial(self.press, i)
            self.add_item(button)

    def words(self) -> str:
        """Who has answered, but not what."""
        who = f"\nLocked in: {crowd([m.id for m in self.picked])}" if self.picked else ""
        return f"**Question {self.number} of {MANY}.** Time's up <t:{int(self.ends)}:R>.{who}"

    async def press(self, pick: int, interaction: discord.Interaction):
        if self.done.is_set():
            return await interaction.response.defer()
        if interaction.user in self.picked:
            return await interaction.response.send_message(f"You're locked in with {'ABCD'[self.picked[interaction.user]]}.", ephemeral=True)
        self.picked[interaction.user] = pick
        await self.answer(interaction, lambda: {"content": self.words()})


class Trivia(commands.Cog):
    """Trivia"""

    def __init__(self, bot):
        self.bot = bot
        self.channel = None  # where one is going on. Only one at a time
        self.questions = json.loads(QUESTIONS.read_text("utf8"))

    @commands.Cog.listener()
    async def on_ready(self):
        """Tell the people whose round stopped with the bot."""
        if not self.channel:
            await call_off(self.bot, "trivia", BROKE_OFF)

    def pick(self, asked: list[int]) -> list[int]:
        """Not one that was asked lately."""
        return random.sample([i for i in range(len(self.questions)) if i not in asked], MANY)

    async def play(self, show, numbers: list[int]) -> None:
        async def card(at: int) -> tuple[str, list[str], bytes]:
            asked, *answers = self.questions[numbers[at]]
            random.shuffle(answers)
            return asked, answers, await drawing.draw(partial(party_art.question, asked, answers, at + 1, MANY))

        coins, quiet, seen = Counter(), 0, {}
        post, upcoming = await show(attachments=moving("trivia")), asyncio.ensure_future(card(0))
        await self.bot.db.set("trivia", [post.channel.id, post.id])  # so a restart can say it broke off
        await asyncio.sleep(party_art.SECONDS["trivia"])
        for at, number in enumerate(numbers):
            asked, answers, picture = await upcoming
            question = Question(at + 1)
            await show(content=question.words(), attachments=still(picture), view=question)
            question.ends = time.time() + THINK
            if at + 1 < MANY:
                upcoming = asyncio.ensure_future(card(at + 1))
            await question.decided()
            right = answers.index(self.questions[number][1])
            got = [m for m, pick in question.picked.items() if pick == right]
            pay = {m.id: RIGHT + (FAST if m == got[0] else 0) for m in got}
            await self.bot.db.pay(pay)
            coins.update(pay)
            seen |= {m.id: m for m in got}
            says = f"**It was {'ABCD'[right]}, {answers[right]}.** "
            if len(got) > 1:
                says += f"{crowd(list(pay))} got **{RIGHT}** {config.COIN}, and {got[0].mention} was the fastest and got {FAST} extra."
            elif got:
                says += f"Only {got[0].mention} got it, for **{RIGHT + FAST}** {config.COIN}."
            else:
                says += "Nobody got it." if question.picked else "Nobody answered."
            photos = await self.bot.get_cog("Economy").photos(got[:8])
            picture = asyncio.ensure_future(drawing.draw(partial(party_art.question, asked, answers, at + 1, MANY, right, photos)))
            await question.close(partial(film, show), content=says)
            await film(show, attachments=still(await picture))
            await asyncio.sleep(LOOK)
            quiet = 0 if question.picked else quiet + 1
            if quiet == 2:
                break
        await self.end(show, coins, seen)

    async def end(self, show, coins: Counter, seen: dict[int, discord.Member]) -> None:
        ranked = coins.most_common()
        if not ranked:
            return await show(content="**That's the game!** Nobody got one right this time.", attachments=[], view=None)
        lines = [f"{i}. <@{user}> got **{won:,}** {config.COIN}" for i, (user, won) in enumerate(ranked[:10], 1)]
        if len(ranked) > 10:
            lines.append(f"And {len(ranked) - 10} more got some too.")
        best = [seen[user] for user, _ in ranked[:3]]
        photos = await self.bot.get_cog("Economy").photos(best)
        top = [(photo, cards.printable(m.display_name, m.name), coins[m.id]) for photo, m in zip(photos, best)]
        picture = await drawing.draw(partial(party_art.podium, top))
        await show(content="\n".join(["**That's the game!**", *lines]), attachments=still(picture), view=None)

    @commands.hybrid_command()
    async def trivia(self, ctx):
        """Five quick questions for everyone in chat. Coins for every right answer, and extra for the fastest."""
        if self.channel:
            raise commands.BadArgument(f"There's already a round going on in {self.channel.mention}. Join in!")
        self.channel, show = ctx.channel, stage(ctx.send)
        try:
            last = await self.bot.db.get("last_trivia", {"at": 0, "asked": []})
            if (free := last["at"] + EVERY) > time.time():
                raise commands.BadArgument(f"The next round can start <t:{int(free) + 1}:R>.")
            await ctx.defer()
            numbers = self.pick(last["asked"])
            asked = (last["asked"] + numbers)[-len(self.questions) // 2:]
            await self.bot.db.set("last_trivia", {"at": time.time(), "asked": asked})
            try:
                await self.play(show, numbers)
            except discord.NotFound:  # a mod deleted the post
                raise commands.BadArgument("The post was deleted, so this round is over. Every right answer so far is paid.")
            except Exception:
                try:
                    await show(**BROKE_OFF)
                except LOST as e:
                    log.warning("Broken off round not updated: %s", e)
                raise
        finally:
            self.channel = None
            await self.bot.db.run("DELETE FROM settings WHERE key = 'trivia'")


async def setup(bot):
    await bot.add_cog(Trivia(bot))
