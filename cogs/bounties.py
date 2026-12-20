"""Wanted posters: anyone can put coins on someone's head, and whoever beats them in a /duel gets those. If nobody does it in time,
they go back. Someone who's wanted can also win the coins, or they'd never accept a duel."""
import io
import logging
import random
import time
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.games import REAL, WINS, short, stage
from cogs.shop import shown
from core import bounty_art, cards, config, drawing, lookup
from core.answer import LOST

log = logging.getLogger("bounties")
LEAST, DAYS = 1_000, 7
LISTED = 10
LONGEST = 40  # letters in a crime, or it doesn't fit
CRIMES = (
    "stealing the last slice of pizza", "saying one more game 5 hours ago", "eating chips with the mic on", "blaming the lag",
    "leaving everyone on read", "using light mode", "going AFK in the last round", "snoring in voice chat", "never saying gg",
    "being way too lucky", "spoiling the ending", "showing up late to the stream", "pineapple on pizza", "dancing without a license",
)


class Bounties(commands.Cog):
    """Bounties"""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.give_back.start()

    async def cog_unload(self):
        self.give_back.cancel()

    def crime(self, text: str | None) -> str:
        """What goes on the poster. The font only has plain letters."""
        moderation = self.bot.get_cog("Moderation")
        plain = " ".join("".join(c for c in (text or "").translate(cards.PLAIN) if 32 <= ord(c) < 127).split())
        if moderation.blocked(text or "") or moderation.blocked(plain):
            raise commands.BadArgument("I can't put that on a poster.")
        return f"for {plain.removeprefix('for ') or random.choice(CRIMES)}"

    @commands.hybrid_command()
    @commands.cooldown(1, 15, commands.BucketType.user)
    @app_commands.describe(
        amount=f"At least {LEAST:,}. You get it back if nobody catches them in {DAYS} days",
        crime="What they did, like: stealing my snacks. Leave empty for a random one",
    )
    async def bounty(self, ctx, member: discord.Member, amount: commands.Range[int, LEAST], *, crime: commands.Range[str, 1, LONGEST] = None):
        """Put coins on someone's head. Whoever beats them in a /duel gets them."""
        if member.bot or member == ctx.author:
            raise commands.BadArgument("Pick another member.")
        crime = self.crime(crime)
        await ctx.defer()
        total = await self.bot.db.add_bounty(member.id, ctx.author.id, amount, time.time() + DAYS * 86400)
        if not total:
            raise commands.BadArgument(await short(self.bot.db, ctx.author.id))
        [photo] = await self.bot.get_cog("Economy").photos([member])
        what = photo, cards.printable(member.display_name, member.name), crime, total
        says = f"🤠 {member.mention} is **wanted**!"
        await self.bot.get_cog("Games").reveal(
            stage(ctx.send), partial(bounty_art.nail_up, *what), partial(bounty_art.nailed, *what),
            f"{says} Beat them in a `/duel` to collect **{total:,}** {config.COIN}\n"
            f"If they beat {WINS} different people first, the coins are theirs.\n"
            f"Only duels for {REAL:,} or more count, and after {DAYS} days the coins go back.", says=says)

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def wanted(self, ctx):
        """See who has coins on their head right now."""
        await ctx.defer()
        rows = await self.bot.db.all("SELECT target, SUM(coins) coins FROM bounties GROUP BY target ORDER BY coins DESC, MIN(id)")
        people = [(member, row["coins"]) for row in rows if (member := ctx.guild.get_member(row["target"]))]
        if not people:
            return await ctx.send("Nobody is wanted right now. Put coins on someone's head with `/bounty`.")
        top = people[:bounty_art.SHOWN]
        photos = await self.bot.get_cog("Economy").photos([member for member, _ in top])
        picture = await drawing.draw(partial(bounty_art.board, [
            (photo, cards.printable(m.display_name, m.name), coins) for photo, (m, coins) in zip(photos, top)]))
        lines = [f"**{i}.** {lookup.name(member)} **{coins:,}** {config.COIN}" for i, (member, coins) in enumerate(people[:LISTED], 1)]
        if len(people) > LISTED:
            lines.append(f"And {len(people) - LISTED:,} more")
        await ctx.send(
            "\n".join([*lines, f"Beat one of them in a `/duel` for {REAL:,} or more to collect."]), file=discord.File(io.BytesIO(picture), "wanted.jpg"),
            allowed_mentions=discord.AllowedMentions.none())

    # --- duels ---
    def stakes(self, players: tuple[discord.Member, ...], heads: list[int], counts: bool) -> str:
        """For under a challenge: what else there is to win, if the bet is high enough."""
        return "".join(
            f"\n🤠 {player.mention} is wanted" + (
                f". Beating them also gets you **{coins:,}** {config.COIN}" if counts else
                f" for **{coins:,}** {config.COIN}, but only duels for {REAL:,} or more count.")
            for player, coins in zip(players, heads) if coins)

    async def show(self, channel, winner: discord.Member, loser: discord.Member, faces: list[bytes], names: list[str], got: tuple[int, int]) -> None:
        """After a duel: what it did for who was wanted. Faces, names and players are the winner's first. The coins are paid already."""
        (caught, kept), won, lost = got, lookup.name(winner), lookup.name(loser)
        ends = []
        if caught:
            ends.append((True, 1, f"caught by {names[0]}", caught, f"🚨 {won} caught {lost}",
                         f" and collects the bounty of **{caught:,}** {config.COIN}"))
        if kept:
            ends.append((False, 0, f"beat {WINS} people", kept, f"🤠 {won} got away",
                         f" by beating {WINS} people, and keeps the bounty of **{kept:,}** {config.COIN}"))
        for jail, who, line, coins, says, rest in ends:
            what = faces[who], names[who], line, coins, jail
            try:
                await self.bot.get_cog("Games").reveal(
                    stage(partial(channel.send, allowed_mentions=discord.AllowedMentions.none())), partial(bounty_art.close, *what),
                    partial(bounty_art.closed, *what), says + rest, says=f"{says}!")
            except LOST as e:
                log.warning("Bounty not shown: %s", e)

    # --- when nobody caught them ---
    @tasks.loop(minutes=5)
    async def give_back(self):
        guild = self.bot.home
        try:
            over = await self.bot.db.end_bounties(time.time())
        except Exception:
            return log.exception("Bounties not paid back")
        for row in over:
            member = guild and guild.get_member(row["target"])
            await self.bot.get_cog("Gifts").tell(
                row["payer"], f"Nobody caught {shown(member.display_name) if member else 'who you were after'} in {DAYS} days, "
                f"so your **{row['coins']:,}** Q Coins are back.")

    @give_back.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Bounties(bot))
