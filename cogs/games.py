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

log = logging.getLogger("games")
NOT_ENOUGH = "You don't have that many earned coins. Coins from TikTok gifts only work in the shop."
SLOTS = game_art.SLOTS
BOX_PRICE = 5_000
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


def stage(send):
    """Posts with `send` the first time, then keeps changing that post. Returns it."""
    sent = None

    async def show(**what):
        nonlocal sent
        if sent:
            await sent.edit(**what)
        else:
            what["files"] = what.pop("attachments")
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
        self.stop()
        await interaction.response.defer()
        try:
            await play(interaction.edit_original_response)
        except Exception as e:
            await interaction.client.on_slash_error(interaction, e)
            await interaction.edit_original_response(view=None)

    async def on_timeout(self):
        try:
            await self.change(view=None)
        except discord.HTTPException:
            pass


class Duel(discord.ui.View):
    def __init__(self, games, host: discord.Member, rival: discord.Member, amount: int, faces: list[bytes]):
        super().__init__(timeout=60)
        self.games, self.players, self.amount, self.faces = games, (host, rival), amount, faces
        self.names = [cards.printable(p.display_name, p.name) for p in self.players]
        self.line = f"{amount:,} each, winner takes {amount * 2:,}"
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user == self.players[1]:
            return True
        await interaction.response.send_message("This duel isn't yours.", ephemeral=True)
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)

    async def on_timeout(self):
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
        await interaction.response.defer()
        show, db, (host, rival) = interaction.edit_original_response, self.games.bot.db, self.players
        # Bets are only taken now, so an unanswered duel never holds anyone's coins.
        if not await db.spend(host.id, self.amount):
            return await show(content=f"{host.mention} can't cover the bet.", view=None)
        if not await db.spend(rival.id, self.amount):
            await db.earn(host.id, coins=self.amount)
            return await show(content=f"{rival.mention} can't cover the bet.", view=None)
        won = random.randrange(2)
        await db.earn(self.players[won].id, coins=self.amount * 2)
        says = f"⚔️ {host.mention} against {rival.mention}, for **{self.amount * 2:,}** {config.COIN}"
        with suppress(discord.HTTPException, aiohttp.ClientError, OSError):  # they're paid, so the result has to come
            await show(content=says, view=None)
        await self.games.reveal(
            show, partial(duel_art.fight, self.faces, self.names, self.amount * 2, won),
            partial(duel_art.fought, self.faces, self.names, self.amount * 2, won),
            f"⚔️ {self.players[won].mention} won the duel and **{self.amount * 2:,}** {config.COIN}", says=says,
        )

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(content=f"{self.players[1].mention} declined the duel.", view=None)


class Games(commands.Cog):
    """Games"""

    def __init__(self, bot):
        self.bot = bot

    async def reveal(
        self, show, moving, still, text: str, again: dict | None = None, player=None, says: str | None = None,
    ) -> bool:
        """Play the animation once, then swap it for the result. `says` is the text until then. False if the post is gone."""
        try:
            gif, seconds = await drawing.draw(moving)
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
            await show(content=text, attachments=[discord.File(picture, "result.png")], view=view)
        except discord.NotFound:  # a mod deleted it
            return False
        except (aiohttp.ClientError, OSError):  # the connection dropped, so once more
            await show(content=text, attachments=[discord.File(io.BytesIO(picture.getvalue()), "result.png")], view=view)
        return True

    async def line(self, user_id: int) -> str:
        return f"Balance: {await self.bot.db.coins(user_id):,}"

    async def again(self, label: str, play, player: discord.Member, amount: int) -> dict:
        choices = {label: partial(play, player, amount)}
        if (await self.bot.db.user(player.id))["coins"] >= amount * 2:
            choices["Double it"] = partial(play, player, amount * 2)
        return choices

    async def flip(self, player: discord.Member, amount: int, show) -> None:
        db = self.bot.db
        if not await db.spend(player.id, amount):
            raise commands.BadArgument(NOT_ENOUGH)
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
            raise commands.BadArgument(NOT_ENOUGH)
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
        """A mystery box from the shop. Only for earned coins, because gift coins cost real money."""
        db = self.bot.db
        await self.bot.get_cog("Shop").check_open("box")
        if not await db.spend(player.id, BOX_PRICE):
            raise commands.BadArgument(f"A box costs {BOX_PRICE:,}. {NOT_ENOUGH}")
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
        faces = [await p.display_avatar.replace(size=256, static_format="png").read() for p in (ctx.author, member)]
        view = Duel(self, ctx.author, member, amount, faces)
        picture = await drawing.draw(partial(duel_art.challenge, faces, view.names, view.line))
        view.message = await ctx.send(
            f"{member.mention}, {ctx.author.mention} wants to duel for **{amount:,}** {config.COIN}. You have a minute.",
            file=discord.File(picture, "duel.png"), view=view,
        )


async def setup(bot):
    await bot.add_cog(Games(bot))
