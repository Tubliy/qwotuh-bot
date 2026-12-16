"""Small games and jokes."""
import random

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from core import config

BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
ANSWERS = (
    "Yes.", "No.", "Obviously.", "Not a chance.", "Ask again after the stream.", "Chat says yes.",
    "I wouldn't bet Q Coins on it.", "Probably.", "Not looking good.", "Sure, why not.",
)


def rps_result(you: str, me: str) -> str:
    return "Tie." if you == me else "You win." if BEATS[you] == me else "I win."


class Fun(commands.Cog):
    """Fun"""

    def __init__(self, bot):
        self.bot = bot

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
    async def eightball(self, ctx, *, question: str):
        """Ask a question, get an answer."""
        if self.bot.get_cog("Moderation").blocked(question):
            raise commands.BadArgument("I'm not repeating that.")
        await ctx.send(f"> {question[:300]}\n🎱 {random.choice(ANSWERS)}")

    @commands.hybrid_command()
    async def ppsize(self, ctx, member: discord.Member = None):
        """A very scientific measurement."""
        await ctx.send(f"{(member or ctx.author).mention}: 8{'=' * random.randint(1, 12)}D")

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
