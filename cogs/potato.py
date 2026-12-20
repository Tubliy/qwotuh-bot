"""Hot potato: up to eight people bet the same and throw a potato at each other. Whoever has it when it blows up is out, and the
last one left gets all the bets. Nobody knows how long it takes. The lobby, the bets and paying back work like in a heist, and
only one of the two can go on at a time. Nobody's bet moves until someone has won, so if it breaks off everyone gets theirs back.
Only when the post is deleted are the ones who were out still out, or someone could undo that by deleting it."""
import asyncio
import io
import random
import time
from functools import partial

import discord
from discord.ext import commands

from cogs.heists import Buttons, Lobby, film, still
from core import cards, config, drawing, party_art
from core.answer import LOST

FUSE, LAST = (8, 20), (6, 14)  # seconds until it blows up, and with only two people left
LOOK = 4  # seconds to see who's out


def moving(name: str) -> list[discord.File]:
    return [discord.File(io.BytesIO(party_art.film(name)), f"{name}.gif")]


class Table(Lobby):
    least = 2

    def says(self) -> str:
        return (f"{self.host.mention} wants to play hot potato. It costs **{self.bet:,}** {config.COIN} to join, "
                "and the last one standing gets it all.")

    def picture(self, faces: list[bytes]) -> partial:
        return partial(party_art.table, faces, self.bet)


class Round(Buttons):
    """A button for everyone who's still in. Only whoever has the potato can throw it."""

    def __init__(self, left: list[discord.Member]):
        super().__init__(0)
        self.left, self.holder, self.thrower = left, random.choice(left), None
        names = [(m.display_name.strip() or m.name)[:14] for m in left]
        for i, (member, name) in enumerate(zip(left, names)):
            button = discord.ui.Button(label=member.name[:14] if names.count(name) > 1 else name, row=i // 2)
            button.callback = partial(self.throw, member)
            self.add_item(button)
        self.turn()

    def light(self) -> None:
        self.ends = time.time() + random.uniform(*(FUSE if len(self.left) > 2 else LAST))

    def can_get(self, member: discord.Member) -> bool:
        """Not straight back to whoever just threw it, unless there's nobody else."""
        return member != self.holder and (member != self.thrower or len(self.left) == 2)

    def turn(self) -> None:
        for member, button in zip(self.left, self.children):
            has = member == self.holder
            button.emoji, button.style = "🥔" if has else None, discord.ButtonStyle.danger if has else discord.ButtonStyle.primary
            button.disabled = not self.can_get(member)

    def page(self) -> dict:
        how = f"{self.thrower.mention} threw it. " if self.thrower else ""
        return {"content": f"## 🥔 {self.holder.mention} has it!\n{how}Press a name to throw it, before it blows up.", "view": self}

    async def throw(self, member: discord.Member, interaction: discord.Interaction):
        if interaction.user not in self.left:
            return await interaction.response.send_message("Only people who are still in can throw it.", ephemeral=True)
        if interaction.user != self.holder or not self.can_get(member) or self.done.is_set():
            return await interaction.response.defer()  # everyone is pressing, so don't tell each of them
        self.thrower, self.holder = interaction.user, member
        self.turn()
        try:
            await self.answer(interaction, self.page)
        except LOST:  # the post is the only way to know who has it, so change it another way
            async with self.editing:
                if not self.done.is_set():
                    await interaction.message.edit(**self.page())


class Potato(commands.Cog):
    """Hot potato"""

    def __init__(self, bot):
        self.bot = bot

    async def play(self, host: discord.Member, bet: int, show) -> None:
        games = self.bot.get_cog("Heists")
        crew, faces, note = await games.gather(Table(games, host, bet), show)
        left = list(crew)
        try:
            await self.rounds(games, show, left, faces, note, bet * len(crew))
        except discord.NotFound:
            await self.bot.db.lose_stakes([m.id for m in crew if m not in left])
            raise

    async def rounds(self, games, show, left: list[discord.Member], faces: dict[int, bytes], note: str, pot: int) -> None:
        """Until there's one person left. Whoever is out goes from `left`."""
        while len(left) > 1:
            now = Round(list(left))
            page = now.page()
            await show(**page | {"content": note + page["content"]}, attachments=moving("tick"))
            now.light()
            await now.decided()
            await film(show, view=None)  # if the post is gone, nobody could throw it anymore, so nobody is out
            out = now.holder
            left.remove(out)
            names, photos = [cards.printable(m.display_name, m.name) for m in (out, left[0])], [faces[m.id] for m in left]
            if len(left) == 1:
                await self.bot.db.win_stakes(left[0].id)
                picture = partial(party_art.crowned, photos[0], names[1], pot)
                over = f"{left[0].mention} is the last one standing and gets **{pot:,}** {config.COIN}!"
            else:
                picture = partial(party_art.burnt, faces[out.id], names[0], photos, pot)
                over = f"{out.mention} is out. {len(left)} people left, playing for **{pot:,}** {config.COIN}."
            boom, note = f"## 💥 BOOM!\n{out.mention} had it.", ""
            if len(left) > 1:
                after = await self.blow_up(show, now, boom, picture)
                await show(content=over, attachments=still(after))
                await asyncio.sleep(LOOK)
            else:
                async with games.ending(show, over):
                    after = await self.blow_up(show, now, boom, picture)
                    await show(content=over, attachments=still(after), view=None)

    async def blow_up(self, show, now: Round, says: str, then: partial) -> bytes:
        """Show it, and draw what comes after it meanwhile."""
        after = asyncio.ensure_future(drawing.draw(then))
        await now.close(partial(film, show), content=says, attachments=moving("boom"))
        await asyncio.sleep(party_art.SECONDS["boom"])
        return await after

    @commands.hybrid_command()
    async def potato(self, ctx, bet: commands.Range[int, 100, 10_000]):
        """Throw the potato before it blows up. Up to 8 people bet, and the last one standing gets it all."""
        if await self.bot.db.one("SELECT 1 FROM rooms WHERE channel_id = ?", ctx.channel.id):
            raise commands.BadArgument("Play that in a normal channel. Whoever owns this room could delete it when they're losing.")
        await self.bot.get_cog("Heists").run(ctx, bet, self.play)


async def setup(bot):
    await bot.add_cog(Potato(bot))
