"""Small games and jokes."""
import random
from functools import partial

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from cogs.games import stage
from core import ball_art, config, lookup, pp_art

BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
ANSWERS = (
    ("yes", "Yes"), ("no", "No"), ("yes", "Obviously"), ("no", "Not a chance"), ("maybe", "Ask again after the stream"), ("yes", "Chat says yes"),
    ("no", "I wouldn't bet Q Coins on it"), ("yes", "Probably"), ("no", "Not looking good"), ("yes", "Sure, why not"),
)


def rps_result(you: str, me: str) -> str:
    return "Tie." if you == me else "You win." if BEATS[you] == me else "I win."


class Fun(commands.Cog):
    """Fun"""

    def __init__(self, bot):
        self.bot = bot

    def ahead(self) -> list:
        return [*(partial(ball_art.shake, answer, mood) for mood, answer in ANSWERS), *(partial(pp_art.measure, n) for n in range(1, pp_art.MOST + 1))]

    @commands.hybrid_command()
    @app_commands.choices(choice=[app_commands.Choice(name=c.title(), value=c) for c in BEATS])
    async def rps(self, ctx, choice: str):
        """Rock, paper, scissors."""
        choice = choice.lower()
        if choice not in BEATS:
            raise commands.BadArgument("Pick rock, paper or scissors.")
        mine = random.choice(list(BEATS))
        await ctx.send(f"I picked **{mine}**. {rps_result(choice, mine)}")

    @commands.hybrid_command()
    async def coinflip(self, ctx):
        """Flip a coin."""
        await ctx.send(f"🪙 **{random.choice(('Heads', 'Tails'))}**")

    @commands.hybrid_command(name="8ball")
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def eightball(self, ctx, *, question: str):
        """Ask the magic 8 ball a question."""
        question = question[:300]  # before checking, because the cut can make a new word
        if self.bot.get_cog("Moderation").blocked(question):
            raise commands.BadArgument("I'm not repeating that.")
        await ctx.defer()
        (mood, answer), asked = random.choice(ANSWERS), f"> {lookup.names(ctx.guild, question)}"
        quiet = partial(ctx.send, allowed_mentions=discord.AllowedMentions.none())  # or the bot could be made to ping people
        await self.bot.get_cog("Games").reveal(
            stage(quiet), partial(ball_art.shake, answer, mood), partial(ball_art.shaken, answer, mood), f"{asked}\n🎱 {answer}.", says=asked)

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def ppsize(self, ctx, member: discord.Member = None):
        """A very scientific measurement."""
        member = member or ctx.author
        await ctx.defer()
        n = random.randint(1, pp_art.MOST)
        [avatar] = await self.bot.get_cog("Economy").photos([member])
        only_them = partial(ctx.send, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]))
        await self.bot.get_cog("Games").reveal(
            stage(only_them), partial(pp_art.measure, n), partial(pp_art.measured, n, avatar),
            f"{member.mention}: 8{'=' * n}D **{pp_art.VERDICTS[n - 1][0]}**", says=f"Measuring {member.mention}...")

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def meme(self, ctx):
        """Get a random meme."""
        await ctx.defer()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                async with http.get("https://meme-api.com/gimme") as r:
                    r.raise_for_status()
                    data = await r.json()
        except (aiohttp.ClientError, TimeoutError):
            return await ctx.send("Couldn't get a meme right now.")
        if data.get("nsfw"):
            return await ctx.send("That one wasn't safe for work. Try again.")
        embed = discord.Embed(title=data["title"][:256], url=data["postLink"], color=config.VIOLET)
        await ctx.send(embed=embed.set_image(url=data["url"]).set_footer(text=f"r/{data['subreddit']}"))


async def setup(bot):
    await bot.add_cog(Fun(bot))
