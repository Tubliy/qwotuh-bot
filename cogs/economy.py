"""Q Coins, levels and prestige. Chatting earns both coins and XP once a minute."""
import asyncio
import random
import time

import discord
from discord import app_commands
from discord.ext import commands

from cogs.welcome import kept_roles
from core import cards, config, lookup

EARN_EVERY = 60
PRESTIGE_PRICE = 1_000_000
DAILY = (1000, 2000, 2500, 3000, 3500, 4000, 5000, 6000)

NOT_ENOUGH = "You don't have that many earned coins. Coins from TikTok gifts only work in the shop."


LEVEL_ROLES = (5, 10, 25, 50)
SLOTS = ("🍒", "🍋", "🍇", "🔔", "💎")


def slot_payout(reels: list[str]) -> int:
    """How many times the bet a spin pays. On average about 90% comes back, so it can't be farmed."""
    if len(set(reels)) == 1:
        return 20 if reels[0] == "💎" else 8
    return 1 if len(set(reels)) == 2 else 0


def level_for(xp: int) -> int:
    """Level n needs 50n(n+1) XP: 100, 300, 600, 1000..."""
    level = 0
    while 50 * (level + 1) * (level + 2) <= xp:
        level += 1
    return level


def xp_for(level: int) -> int:
    return 50 * level * (level + 1)


def prestige_name(n: int) -> str:
    return "Master Prestige" if n == 10 else f"Prestige {n}"


class Duel(discord.ui.View):
    def __init__(self, db, host: discord.Member, rival: discord.Member, amount: int):
        super().__init__(timeout=60)
        self.db, self.host, self.rival, self.amount = db, host, rival, amount
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user == self.rival:
            return True
        await interaction.response.send_message("This duel isn't yours.", ephemeral=True)
        return False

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
        # Bets are only taken now, so an unanswered duel never holds anyone's coins.
        if not await self.db.spend(self.host.id, self.amount, earned_only=True):
            return await interaction.response.edit_message(content=f"{self.host.mention} can't cover the bet.", view=None)
        if not await self.db.spend(self.rival.id, self.amount, earned_only=True):
            await self.db.earn(self.host.id, coins=self.amount)
            return await interaction.response.edit_message(content=f"{self.rival.mention} can't cover the bet.", view=None)
        winner = random.choice((self.host, self.rival))
        await self.db.earn(winner.id, coins=self.amount * 2)
        await interaction.response.edit_message(
            content=f"⚔️ {winner.mention} won the duel and **{self.amount * 2:,}** {config.COIN}", view=None,
        )

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(content=f"{self.rival.mention} declined the duel.", view=None)


class Economy(commands.Cog):
    """Q Coins and levels"""

    def __init__(self, bot):
        self.bot = bot
        self.last: dict[int, float] = {}

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not self.bot.is_home(message.guild) or message.author.bot:
            return
        user, now = message.author, time.monotonic()
        if now - self.last.get(user.id, -EARN_EVERY) < EARN_EVERY:
            return
        self.last[user.id] = now
        double = await self.bot.db.get("doublecoins", False) or await self.bot.db.get("double_until", 0) > time.time()
        row = await self.bot.db.one("SELECT xp FROM users WHERE user_id = ?", user.id)
        before = row["xp"] if row else 0
        gained = random.randint(15, 25)
        await self.bot.db.earn(user.id, coins=200 if double else 100, xp=gained)
        level = level_for(before + gained)
        if level > level_for(before):
            await self.bot.db.earn(user.id, coins=level * 500)
            await message.channel.send(
                f"{user.mention} hit **level {level}** and earned {level * 500:,} {config.COIN}", delete_after=30
            )
        roles = [lookup.role(message.guild, f"Level {n}") for n in LEVEL_ROLES if n <= level]
        if new := [r for r in roles if r and r not in user.roles and r.is_assignable()]:  # also after a rejoin
            await user.add_roles(*new, reason=f"Level {level}")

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
        if not await self.bot.db.spend(ctx.author.id, amount, earned_only=True):
            raise commands.BadArgument(NOT_ENOUGH)
        await self.bot.db.earn(member.id, coins=amount)
        await ctx.send(f"{ctx.author.mention} sent **{amount:,}** {config.COIN} to {member.mention}")

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def gamble(self, ctx, amount: commands.Range[int, 1]):
        """Double or nothing, 48% to win."""
        if not await self.bot.db.spend(ctx.author.id, amount, earned_only=True):
            raise commands.BadArgument(NOT_ENOUGH)
        if random.random() < 0.48:
            await self.bot.db.earn(ctx.author.id, coins=amount * 2)
            await ctx.send(f"🎰 You won **{amount:,}** {config.COIN}")
        else:
            await ctx.send(f"💀 You lost **{amount:,}** {config.COIN}")

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def slots(self, ctx, amount: commands.Range[int, 1]):
        """Spin the slots. Three of a kind pays 8x, diamonds 20x."""
        if not await self.bot.db.spend(ctx.author.id, amount, earned_only=True):
            raise commands.BadArgument(NOT_ENOUGH)
        reels = random.choices(SLOTS, k=3)
        times = slot_payout(reels)
        if times:
            await self.bot.db.earn(ctx.author.id, coins=amount * times)
        result = {
            0: f"You lost **{amount:,}** {config.COIN}", 1: "A pair. You get your bet back.",
        }.get(times, f"You won **{amount * times:,}** {config.COIN}")
        await ctx.send(f"{' | '.join(reels)}\n{result}")

    @commands.hybrid_command()
    @commands.cooldown(1, 15, commands.BucketType.user)
    async def duel(self, ctx, member: discord.Member, amount: commands.Range[int, 1]):
        """Challenge someone. Winner takes both bets."""
        if member.bot or member == ctx.author:
            raise commands.BadArgument("Pick another member.")
        view = Duel(self.bot.db, ctx.author, member, amount)
        view.message = await ctx.send(
            f"{member.mention}, {ctx.author.mention} wants to duel for **{amount:,}** {config.COIN}. You have a minute.", view=view,
        )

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
    async def shop(self, ctx):
        """See what prestige costs."""
        lines = [f"**{prestige_name(n)}**: {PRESTIGE_PRICE * n:,} {config.COIN}" for n in range(1, 11)]
        embed = discord.Embed(title="Prestige shop", description="\n".join(lines), color=config.AMBER)
        embed.set_footer(text="Buy with /buy and the prestige number, in order.")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @commands.cooldown(1, 10, commands.BucketType.user)
    async def buy(self, ctx, prestige: commands.Range[int, 1, 10]):
        """Buy your next prestige role."""
        role = lookup.role(ctx.guild, prestige_name(prestige))
        if not role:
            raise commands.BadArgument("That prestige role isn't set up yet.")
        owned = {lookup.plain(r.name) for r in ctx.author.roles}
        if lookup.plain(role.name) in owned:
            raise commands.BadArgument("You already have that one.")
        if prestige > 1 and lookup.plain(prestige_name(prestige - 1)) not in owned:
            raise commands.BadArgument(f"Buy {prestige_name(prestige - 1)} first.")
        if role >= ctx.guild.me.top_role:
            raise commands.BotMissingPermissions(["manage_roles"])
        price = PRESTIGE_PRICE * prestige
        if not await self.bot.db.spend(ctx.author.id, price):
            raise commands.BadArgument(f"That costs {price:,} and you have {await self.bot.db.coins(ctx.author.id):,}.")
        try:
            await ctx.author.add_roles(role, reason="Bought with Q Coins")
        except discord.HTTPException:
            await self.bot.db.earn(ctx.author.id, gifted=price)  # refund, as shop-only coins
            raise
        # Saved now too, so it isn't lost if they leave while the bot is off.
        await self.bot.db.set(f"roles:{ctx.author.id}", sorted({*kept_roles(ctx.author), role.name}))
        await ctx.send(f"{ctx.author.mention} is now **{role.name}** 🎖️")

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
