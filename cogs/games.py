"""Games for Q Coins. Coins are settled before anything moves, so an animation that fails can't cost anyone."""
import asyncio
import io
import logging
import random
import time
from contextlib import suppress
from functools import partial

import aiohttp
import discord
from discord.ext import commands

from core import cards, config, drawing, duel_art, game_art
from core.answer import LOST, Press

log = logging.getLogger("games")
SLOTS = game_art.SLOTS
BOX_PRICE = 5_000
WINS = 3  # different people that someone with a bounty on their head has to beat to get those coins themselves
REAL = 1_000  # a duel only counts for that with at least this much each, or a friend could lose a few for 1 coin
BOOST = "boost"  # a day of double XP instead of coins
# What's in a mystery box, and how many times out of 1,000. About 87% comes back, counting the XP at its shop price.
BOX = {1_000: 300, 2_500: 280, 5_000: 200, 7_500: 100, 10_000: 50, 25_000: 15, 50_000: 5, BOOST: 50}


def slot_payout(reels: list[str]) -> int:
    """How many times the bet a spin pays. On average about 90% comes back, so it can't be farmed."""
    if len(set(reels)) == 1:
        return 20 if reels[0] == "diamond" else 8
    return 1 if len(set(reels)) == 2 else 0


def box_odds() -> str:
    return ", ".join(f"{times / 10:g}% {'double XP for a day' if prize == BOOST else f'{prize:,}'}" for prize, times in BOX.items())


async def short(db, user_id: int, why: str = "That's too much.") -> str:
    """For someone who can't pay."""
    return f"{why} You have **{await db.coins(user_id):,}** {config.COIN}."


def stage(send):
    """Posts with `send` the first time, then keeps changing that post. Returns it."""
    sent = None

    async def show(**what):
        nonlocal sent
        if sent:
            await sent.edit(**what)
        else:
            what["files"] = what.pop("attachments", None)
            sent = await send(**{name: value for name, value in what.items() if value is not None})
        return sent
    return show


class Again(discord.ui.View):
    """Under a result. Only the player can press it, and only once."""

    def __init__(self, player: discord.Member, choices: dict):
        super().__init__(timeout=120)
        self.player, self.change = player, None
        for label, play in choices.items():
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary if not self.children else discord.ButtonStyle.secondary)
            button.callback = partial(self.press, play)
            self.add_item(button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user == self.player:
            return True
        await interaction.response.send_message("That's someone else's game. Start your own with `/slots` or `/gamble`.", ephemeral=True)
        return False

    async def press(self, play, interaction: discord.Interaction):
        if self.is_finished():
            return  # two quick clicks
        if interaction.message.flags.ephemeral:  # can't be changed anymore if Discord gave up on this press, so ask before coins move
            await interaction.response.defer()
            if self.is_finished():
                return  # the other click was faster
        self.stop()
        show = Press(interaction).change
        try:
            await play(show)
        except Exception as e:
            with suppress(discord.HTTPException):  # first, because after an answer of its own the post can't be changed
                await show(view=None)
            await interaction.client.on_slash_error(interaction, e)

    async def on_timeout(self):
        try:
            await self.change(view=None)
        except discord.HTTPException:
            pass


class Duel(discord.ui.View):
    """The fight is drawn while the other one is still deciding, so it starts as soon as they accept."""

    def __init__(self, games, host: discord.Member, rival: discord.Member, amount: int, faces: list[bytes]):
        super().__init__(timeout=60)
        self.games, self.players, self.amount, self.faces = games, (host, rival), amount, faces
        self.names = [cards.printable(p.display_name, p.name) for p in self.players]
        self.line = f"{amount:,} each, winner takes {amount * 2:,}"
        self.message: discord.Message | None = None
        self.won, self.film = random.randrange(2), None
        self.theme = games.theme = random.choice([name for name in duel_art.THEMES if name != games.theme])  # not the same one twice in a row
        self.heads = 0, 0  # the bounties they were told about

    def prepare(self) -> None:
        self.film = asyncio.ensure_future(drawing.draw(partial(duel_art.fight, self.faces, self.names, self.amount * 2, self.won, self.theme), ahead=True))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user == self.players[1]:
            return True
        await interaction.response.send_message("This duel isn't yours.", ephemeral=True)
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)

    def drop_film(self) -> asyncio.Future:
        """It's 2 MB, and the library keeps old buttons for a long time."""
        film, self.film = self.film, None
        return film

    async def on_timeout(self):
        self.drop_film().cancel()
        if self.message:
            try:
                await self.message.edit(content="Nobody showed up. Duel cancelled.", view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, _):
        if self.is_finished():
            return  # two quick clicks
        self.stop()
        film, show, db, won, (host, rival) = self.drop_film(), Press(interaction).change, self.games.bot.db, self.won, self.players
        bounties, order = self.games.bot.get_cog("Bounties"), (won, 1 - won)  # the winner first
        winner, loser = (self.players[i] for i in order)
        # Bets are only taken now, so an unanswered duel never holds anyone's coins.
        broke, *got = await db.end_duel(winner.id, loser.id, self.amount, WINS if self.amount >= REAL else 0)
        if broke:
            return await show(content=f"<@{broke}> can't cover the bet.", view=None)
        says = f"⚔️ {host.mention} against {rival.mention}, for **{self.amount * 2:,}** {config.COIN}"
        with suppress(*LOST):  # they're paid, so the result has to come
            await show(content=says, view=None)  # so they can see that it's on. The fight takes a moment to send
        await self.games.reveal(
            show, film, partial(duel_art.fought, self.faces, self.names, self.amount * 2, won, self.theme),
            f"⚔️ {winner.mention} won the duel and **{self.amount * 2:,}** {config.COIN}"
            + (f"\nThe bounty on {loser.mention} was already gone." if self.heads[1 - won] and not got[0] else ""), says=says,
        )
        await bounties.show(interaction.channel, winner, loser, [self.faces[i] for i in order], [self.names[i] for i in order], got)

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, _):
        if self.is_finished():
            return  # they pressed the other one just before
        self.stop()
        self.drop_film().cancel()
        await Press(interaction).change(content=f"{self.players[1].mention} declined the duel.", view=None)


class Games(commands.Cog):
    """Games"""

    def __init__(self, bot):
        self.bot, self.theme = bot, None  # of the last duel

    async def reveal(
        self, show, moving, still, text: str, again: dict | None = None, player=None, says: str | None = None,
    ) -> bool:
        """Play the animation once, then swap it for the result. `says` is the text until then. False if the post is gone.
        `moving` draws it, or is already being drawn."""
        def result() -> discord.File:
            return discord.File(io.BytesIO(picture), "result.jpg")

        try:
            gif, seconds = await (drawing.need(moving) if asyncio.isfuture(moving) else drawing.draw(moving))
            await show(content=says, attachments=[discord.File(io.BytesIO(gif), "game.gif")], view=None)
            start = time.monotonic()
            picture = await drawing.draw(still)
            await asyncio.sleep(max(0, seconds - (time.monotonic() - start)))
        except Exception:  # whatever it was, coins may have moved, so the result has to come
            log.warning("Animation not shown", exc_info=True)
            picture = await drawing.draw(still)
        view = Again(player, again) if again else None
        if view:
            view.change = show
        try:
            await show(content=text, attachments=[result()], view=view)
        except discord.NotFound:  # a mod deleted it
            return False
        except (aiohttp.ClientError, OSError):  # the connection dropped, so once more
            await show(content=text, attachments=[result()], view=view)
        return True

    async def line(self, user_id: int) -> str:
        return f"Balance: {await self.bot.db.coins(user_id):,}"

    async def again(self, label: str, play, player: discord.Member, amount: int) -> dict:
        choices = {label: partial(play, player, amount)}
        if await self.bot.db.coins(player.id) >= amount * 2:
            choices["Double it"] = partial(play, player, amount * 2)
        return choices

    async def flip(self, player: discord.Member, amount: int, show) -> None:
        db = self.bot.db
        if not await db.spend(player.id, amount):
            raise commands.BadArgument(await short(db, player.id))
        won = random.random() < 0.48
        if won:
            await db.earn(player.id, coins=amount * 2)
        await self.reveal(
            show, partial(game_art.flip, won), partial(game_art.flipped, won, amount, await self.line(player.id)),
            f"You won **{amount:,}** {config.COIN}" if won else f"You lost **{amount:,}** {config.COIN}",
            await self.again("Flip again", self.flip, player, amount), player,
        )

    async def spin(self, player: discord.Member, amount: int, show) -> None:
        db = self.bot.db
        if not await db.spend(player.id, amount):
            raise commands.BadArgument(await short(db, player.id))
        reels = random.choices(SLOTS, k=3)
        times = slot_payout(reels)
        if times:
            await db.earn(player.id, coins=amount * times)
        big, note, text = {
            0: (f"-{amount:,}", "", f"You lost **{amount:,}** {config.COIN}"),
            1: ("Bet back", "A pair. ", "A pair. You get your bet back."),
        }.get(times, (f"+{amount * times:,}", f"{'Diamonds pay' if times == 20 else 'Three of a kind pays'} {times}x. ",
                      f"{times}x! You won **{amount * times:,}** {config.COIN}"))
        await self.reveal(
            show, partial(game_art.spin, reels), partial(game_art.spun, reels, big, times > 0, note + await self.line(player.id)), text,
            await self.again("Spin again", self.spin, player, amount), player,
        )

    async def open_box(self, player: discord.Member, show) -> None:
        """A mystery box from the shop."""
        db = self.bot.db
        await self.bot.get_cog("Shop").check_open("box")
        if not await db.spend(player.id, BOX_PRICE):
            raise commands.BadArgument(await short(db, player.id, f"A box costs {BOX_PRICE:,}."))
        prize = random.choices(list(BOX), list(BOX.values()))[0]
        if prize == BOOST:
            await self.bot.get_cog("Shop").add_boost(player.id)
            big, text = "Double XP!", "You got **double XP for a day**"
        else:
            await db.earn(player.id, coins=prize)
            big, text = f"+{prize:,}", f"There were **{prize:,}** {config.COIN} inside"
        await self.reveal(
            show, game_art.unbox, partial(game_art.unboxed, big, await self.line(player.id)), f"{player.mention} opened a mystery box. {text}",
            {f"Open another for {BOX_PRICE:,}": partial(self.open_box, player)}, player,
        )

    def ahead(self) -> list:
        return [partial(game_art.flip, True), partial(game_art.flip, False), game_art.reels, game_art.unbox]

    # --- commands ---
    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def gamble(self, ctx, amount: commands.Range[int, 1]):
        """Flip a coin. Double or nothing, 48% to win."""
        await ctx.defer()
        await self.flip(ctx.author, amount, stage(ctx.send))

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def slots(self, ctx, amount: commands.Range[int, 1]):
        """Spin the slots. Three of a kind pays 8x, diamonds 20x."""
        await ctx.defer()
        await self.spin(ctx.author, amount, stage(ctx.send))

    @commands.hybrid_command()
    @commands.cooldown(1, 15, commands.BucketType.user)
    async def duel(self, ctx, member: discord.Member, amount: commands.Range[int, 1]):
        """Challenge someone. Winner takes both bets."""
        if member.bot or member == ctx.author:
            raise commands.BadArgument("Pick another member.")
        await ctx.defer()
        faces = await self.bot.get_cog("Economy").photos([ctx.author, member])
        view = Duel(self, ctx.author, member, amount, faces)
        picture = await drawing.draw(partial(duel_art.challenge, faces, view.names, view.line, view.theme))
        view.prepare()
        heads = [await self.bot.db.bounty(player.id) for player in view.players]
        if amount >= REAL:
            view.heads = heads
        view.message = await ctx.send(
            f"{member.mention}, {ctx.author.mention} wants to duel for **{amount:,}** {config.COIN}. You have a minute."
            + self.bot.get_cog("Bounties").stakes(view.players, heads, amount >= REAL),
            file=discord.File(io.BytesIO(picture), "duel.jpg"), view=view,
        )


async def setup(bot):
    await bot.add_cog(Games(bot))
