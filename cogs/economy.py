"""Q Coins and levels. Chatting here or on the TikTok live earns both coins and XP once a minute."""
import asyncio
import random
import time
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands

from cogs.games import NOT_ENOUGH
from core import cards, config, lookup

EARN, EARN_EVERY = 100, 60  # coins, and the seconds in between
DAILY = (1000, 2000, 2500, 3000, 3500, 4000, 5000, 6000)

LEVEL_ROLES = (5, 10, 25, 50)


def level_for(xp: int) -> int:
    """Level n needs 50n(n+1) XP: 100, 300, 600, 1000..."""
    level = 0
    while 50 * (level + 1) * (level + 2) <= xp:
        level += 1
    return level


def xp_for(level: int) -> int:
    return 50 * level * (level + 1)


class Economy(commands.Cog):
    """Q Coins and levels"""

    def __init__(self, bot):
        self.bot = bot
        self.last: dict[int, float] = {}

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if self.bot.is_home(message.guild) and not message.author.bot:
            await self.chat(message.author.id, partial(message.channel.send, delete_after=30))

    async def chat(self, user_id: int, say) -> None:
        """Coins and XP for talking, here or on the TikTok live. Once a minute for both together."""
        now, db, guild = time.monotonic(), self.bot.db, self.bot.home
        if now - self.last.get(user_id, -EARN_EVERY) < EARN_EVERY:
            return
        self.last[user_id] = now
        double = await db.get("doublecoins", False) or await db.get("double_until", 0) > time.time()
        boosted = await db.one("SELECT 1 FROM perks WHERE user_id = ? AND kind = 'boost' AND until > ?", user_id, time.time())
        before = (await db.user(user_id))["xp"]
        gained = random.randint(15, 25) * (2 if boosted else 1)
        await db.earn(user_id, coins=EARN * (2 if double else 1), xp=gained)
        level = level_for(before + gained)
        if level > level_for(before):
            await db.earn(user_id, coins=level * 500)
            await say(f"<@{user_id}> hit **level {level}** and earned {level * 500:,} {config.COIN}")
        if member := guild.get_member(user_id):  # someone on the live may have left the server
            roles = [lookup.role(guild, f"Level {n}") for n in LEVEL_ROLES if n <= level]
            if new := [r for r in roles if r and r not in member.roles and r.is_assignable()]:  # also after a rejoin
                await member.add_roles(*new, reason=f"Level {level}")

    @commands.hybrid_command()
    async def coins(self, ctx, member: discord.Member = None):
        """See a Q Coin balance."""
        member = member or ctx.author
        data = await self.bot.db.user(member.id)
        embed = discord.Embed(description=f"**{data['total']:,}** {config.COIN}", color=config.AMBER)
        if data["gifted"]:
            embed.set_footer(text=f"{data['gifted']:,} came from TikTok gifts. Those are for the shop only.")
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    async def rank(self, ctx, member: discord.Member = None):
        """See a level and how far the next one is."""
        await ctx.defer()
        member = member or ctx.author
        data = await self.bot.db.user(member.id)
        xp = data["xp"]
        place = await self.bot.db.one("SELECT COUNT(*) + 1 n FROM users WHERE xp > ?", xp)
        level = level_for(xp)
        have, need = xp - xp_for(level), xp_for(level + 1) - xp_for(level)
        avatar = await member.display_avatar.replace(size=256, static_format="png").read()
        picture = await asyncio.to_thread(
            cards.rank, avatar, cards.printable(member.display_name, member.name), level, have, need, place["n"], data["total"],
        )
        await ctx.send(file=discord.File(picture, "rank.png"))

    @commands.hybrid_command()
    async def daily(self, ctx):
        """Claim your daily coins."""
        amount = random.choice(DAILY)
        wait = await self.bot.db.claim_daily(ctx.author.id, amount)
        if wait:
            return await ctx.send(f"Already claimed. Come back <t:{int(time.time() + wait)}:R>.", ephemeral=True)
        await ctx.send(f"You got **{amount:,}** {config.COIN}")

    @commands.hybrid_command()
    async def give(self, ctx, member: discord.Member, amount: commands.Range[int, 1]):
        """Send coins to someone."""
        if member.bot or member == ctx.author:
            raise commands.BadArgument("Pick another member.")
        if not await self.bot.db.spend(ctx.author.id, amount):
            raise commands.BadArgument(NOT_ENOUGH)
        await self.bot.db.earn(member.id, coins=amount)
        await ctx.send(f"{ctx.author.mention} sent **{amount:,}** {config.COIN} to {member.mention}")

    @commands.hybrid_command()
    @app_commands.choices(by=[app_commands.Choice(name="Coins", value="coins"), app_commands.Choice(name="Level", value="xp")])
    async def leaderboard(self, ctx, by: str = "coins"):
        """Top 10 by coins or level."""
        column = "xp" if by in ("xp", "level") else "coins + gifted"
        rows = await self.bot.db.all(f"SELECT user_id, {column} v FROM users WHERE {column} > 0 ORDER BY {column} DESC LIMIT 50")
        lines = []
        for row in rows:
            if member := ctx.guild.get_member(row["user_id"]):
                value = f"level {level_for(row['v'])}" if column == "xp" else f"{row['v']:,} {config.COIN}"
                lines.append(f"**{len(lines) + 1}.** {member.mention}: {value}")
            if len(lines) == 10:
                break
        await ctx.send(embed=discord.Embed(
            title="Top levels" if column == "xp" else "Richest members",
            description="\n".join(lines) or "Nobody yet.", color=config.AMBER,
        ))

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def qset(self, ctx, member: discord.Member, amount: commands.Range[int, 0]):
        """Set someone's balance."""
        await self.bot.db.run(
            "INSERT INTO users (user_id, coins) VALUES (?1, ?2) ON CONFLICT(user_id) DO UPDATE "
            "SET coins = MAX(0, ?2 - gifted), gifted = MIN(gifted, ?2)", member.id, amount,
        )
        await ctx.send(f"{member.mention} now has **{amount:,}** {config.COIN}")

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def doublecoins(self, ctx):
        """Turn double coins on or off."""
        on = not await self.bot.db.get("doublecoins", False)
        await self.bot.db.set("doublecoins", on)
        await ctx.send(f"Double coins are **{'on' if on else 'off'}**.")


async def setup(bot):
    await bot.add_cog(Economy(bot))
