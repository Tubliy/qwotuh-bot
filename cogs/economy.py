"""Q Coins and levels. Chatting here or on the TikTok live earns both coins and XP once a minute."""
import asyncio
import io
import random
import time
from contextlib import suppress
from functools import partial

import aiohttp
import discord
from discord import app_commands, ui
from discord.ext import commands

from cogs.games import NOT_ENOUGH, stage
from cogs.shop import theirs
from core import board_art, cards, config, drawing, lookup, stash_art, streak_art, wheel_art
from core.answer import LOST, Press

EARN, EARN_EVERY = 100, 60  # coins, and the seconds in between
FACES = 40  # how many profile pictures to keep. About 70 KB each

LEVEL_ROLES = (5, 10, 25, 50)
QCOIN = config.ROOT / "assets" / "roles" / "qcoin.png"  # for people whose profile picture can't be loaded


def level_for(xp: int) -> int:
    """Level n needs 50n(n+1) XP: 100, 300, 600, 1000..."""
    level = 0
    while 50 * (level + 1) * (level + 2) <= xp:
        level += 1
    return level


def xp_for(level: int) -> int:
    return 50 * level * (level + 1)


class Board(ui.View):
    """Under the leaderboard. Works after a restart too."""

    def __init__(self, by: str = "coins"):
        super().__init__(timeout=None)
        for key, label in (("coins", "Coins"), ("xp", "Levels")):
            button = ui.Button(
                label=label, custom_id=f"top:{key}",
                style=discord.ButtonStyle.primary if key == by else discord.ButtonStyle.secondary)
            button.callback = partial(self.turn, by=key)
            self.add_item(button)

    async def turn(self, interaction: discord.Interaction, by: str) -> None:
        """Changes their own leaderboard. On someone else's, they get one only they see."""
        mine, economy = theirs(interaction), interaction.client.get_cog("Economy")
        press = Press(interaction, says=not mine)
        async with economy.turning:
            page = await economy.board(interaction.user, by)
            if mine:
                picture = page.pop("file", None)
                await press.change(attachments=[picture] if picture else [], **page)
            else:
                await press.say(**page)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Economy(commands.Cog):
    """Q Coins and levels"""

    def __init__(self, bot):
        self.bot = bot
        self.last: dict[int, float] = {}
        self.faces: dict[str, bytes] = {}  # the last profile pictures, so they don't have to be loaded every time
        self.turning = asyncio.Lock()  # one press after the other, so the last one is what stays

    async def cog_load(self):
        self.bot.add_view(Board())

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
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def coins(self, ctx, member: discord.Member = None):
        """See a Q Coin balance, and what it's kept in."""
        await ctx.defer()
        member = member or ctx.author
        data = await self.bot.db.user(member.id)
        total, [photo] = data["total"], await self.photos([member])
        if not total:
            line = "Chat, use /daily or grab a drop to fill it"
        else:
            place = next((i for i, (m, _) in enumerate(await self.ranking(ctx.guild, "coins"), 1) if m.id == member.id), None)
            line = f"#{place:,} on the leaderboard" if place else "Spend them in the /shop"
        gifts = f". {data['gifted']:,} of them came from TikTok gifts, and those are for the shop only." if data["gifted"] else ""
        what = photo, cards.printable(member.display_name, member.name), total, line
        await self.bot.get_cog("Games").reveal(
            stage(ctx.send), partial(stash_art.count, *what), partial(stash_art.counted, *what), f"**{total:,}** {config.COIN}{gifts}")

    async def ranking(self, guild: discord.Guild, by: str) -> list[tuple[discord.Member, int]]:
        """Best first. Admins aren't in it, because they can give themselves coins with /qset."""
        column = "xp" if by == "xp" else "coins + gifted"
        rows = await self.bot.db.all(f"SELECT user_id, {column} v FROM users WHERE {column} > 0 ORDER BY v DESC, user_id")
        return [(member, row["v"]) for row in rows
                if (member := guild.get_member(row["user_id"])) and not member.guild_permissions.administrator]

    async def photo(self, member: discord.Member) -> bytes:
        """Their profile picture. The coin if it can't be loaded, because one missing picture can't stop the rest."""
        asset = member.display_avatar.replace(size=256, format="png")  # a still, also of a moving one
        photo = self.faces.get(asset.url)  # a new picture has a new url
        if not photo:
            try:
                photo = self.faces[asset.url] = await asyncio.wait_for(asset.read(), 5)
            except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError):
                return QCOIN.read_bytes()
            if len(self.faces) > FACES:
                del self.faces[next(iter(self.faces))]  # the oldest
        return photo

    async def photos(self, members: list[discord.Member]) -> list[bytes]:
        return await asyncio.gather(*map(self.photo, members))

    async def board(self, viewer: discord.Member, by: str) -> dict:
        """The top 10, and whoever asked for it in the last spot. If they're already up there, number 11 has it."""
        ranked = await self.ranking(viewer.guild, by)
        mine = next((i for i, (member, _) in enumerate(ranked) if member.id == viewer.id), None)
        if viewer.guild_permissions.administrator:
            line = "Admins aren't on here, because they can give themselves coins."
        else:
            line = "Chat here or on the live to get on the board." if mine is None else f"You're **#{mine + 1:,}** of {len(ranked):,}."
        spots = [*range(min(10, len(ranked))), *([mine if mine and mine > 9 else 10] if len(ranked) > 10 else [])]
        if not spots:
            return {"content": "Nobody yet.", "view": Board(by)}
        photos = await self.photos([ranked[i][0] for i in spots])
        people = [{
            "place": i + 1, "name": cards.printable(ranked[i][0].display_name, ranked[i][0].name), "avatar": avatar,
            "value": f"Level {level_for(ranked[i][1])}" if by == "xp" else f"{ranked[i][1]:,}", "me": i == mine,
        } for i, avatar in zip(spots, photos)]
        picture = await drawing.draw(partial(board_art.board, people, "" if by == "xp" else board_art.COIN))
        return {"content": line, "view": Board(by), "file": discord.File(io.BytesIO(picture), "leaderboard.jpg")}

    @commands.hybrid_command()
    async def rank(self, ctx, member: discord.Member = None):
        """See a level and how far the next one is."""
        await ctx.defer()
        member = member or ctx.author
        worn = next((style for style, on in (await self.bot.db.styles(member.id)).items() if on), "")
        await ctx.send(file=await self.card(member, worn))

    async def card(self, member: discord.Member, style: str) -> discord.File:
        data = await self.bot.db.user(member.id)
        xp = data["xp"]
        place = next((i for i, (m, _) in enumerate(await self.ranking(member.guild, "xp"), 1) if m.id == member.id), None)
        level = level_for(xp)
        have, need = xp - xp_for(level), xp_for(level + 1) - xp_for(level)
        avatar, days = await self.photo(member), (await self.bot.get_cog("Streaks").of(member.id))["days"]
        picture = await drawing.draw(lambda: cards.rank(
            avatar, cards.printable(member.display_name, member.name), level, have, need, place, data["total"],
            (streak_art.small(days, 68), f"{days:,}") if days else None, style,
        ))
        return discord.File(picture, "rank.png")

    @commands.hybrid_command()
    async def daily(self, ctx):
        """Spin the wheel for your daily coins."""
        amount, games = random.choice(wheel_art.PRIZES), self.bot.get_cog("Games")
        wait = await self.bot.db.claim_daily(ctx.author.id, amount)
        if wait:
            return await ctx.send(f"Already claimed. Come back <t:{int(time.time() + wait)}:R>.", ephemeral=True)
        show, says = stage(ctx.send), "🎡 **Spinning the wheel...**"
        with suppress(*LOST):  # they're paid, so the wheel has to come
            await show(content=says)  # drawing it takes the host a moment
        what = (await self.photo(ctx.author), cards.printable(ctx.author.display_name, ctx.author.name), amount,
                random.uniform(-wheel_art.NEAR, wheel_art.NEAR), await games.line(ctx.author.id))
        await games.reveal(
            show, partial(wheel_art.spin, *what), partial(wheel_art.spun, *what),
            f"You got **{amount:,}** {config.COIN}\nYour next spin is <t:{int(time.time()) + 86400}:R>.", says=says)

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
    @commands.cooldown(1, 10, commands.BucketType.user)
    @app_commands.choices(by=[app_commands.Choice(name="Coins", value="coins"), app_commands.Choice(name="Level", value="xp")])
    async def leaderboard(self, ctx, by: str = "coins"):
        """Top 10 by coins or level."""
        await ctx.defer()
        await ctx.send(**await self.board(ctx.author, by))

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
