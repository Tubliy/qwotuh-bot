"""How many streams in a row someone showed up for. cogs/gifts.py counts them, because it's the one in the live."""
import time
from functools import partial

import discord
from discord.ext import commands

from cogs.games import stage
from cogs.gifts import REALLY_OVER
from core import cards, streak_art, streaks
from core.live import IDLE


class Streaks(commands.Cog):
    """Stream streaks"""

    def __init__(self, bot):
        self.bot = bot

    async def of(self, user_id: int) -> dict:
        """Their streak and their longest, if he's live on TikTok now and the bot is in there, and if they were there today.
        Also if they have a streak save, and if that's all that still holds it."""
        row = await self.bot.db.one("SELECT * FROM streaks WHERE user_id = ?", user_id) or {"last": -1, "days": 0, "best": 0}
        state, live = await self.bot.db.streak_day(), {**IDLE, **await self.bot.db.get("live", IDLE)}
        client = self.bot.get_cog("Gifts").client
        today = int(live["day"] or live["started"])
        over = state["day"] != today or not live["active"] and time.time() - live["ended"] >= REALLY_OVER  # he can still come back
        safe = streaks.goes_on(row["last"], state, over)
        save = bool(await self.bot.db.one("SELECT 1 FROM perks WHERE user_id = ? AND kind = 'save'", user_id))
        held = save and row["days"] > 0 and not safe and streaks.goes_on(row["last"], state, over, saved=True)
        return {"days": row["days"] if safe or held else 0, "best": row["best"], "save": save, "held": held,
                "live": live["active"] and bool(client and client.connected), "here": row["last"] >= today}

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def streak(self, ctx, member: discord.Member = None):
        """How many streams in a row you showed up for, and what the next ones pay."""
        await ctx.defer()
        member = member or ctx.author
        now = await self.of(member.id)
        days, soon = now["days"], now["live"] and not now["here"]
        if not await self.bot.db.one("SELECT 1 FROM tiktoks WHERE user_id = ?", member.id):
            line = f"Use /link on his {'live' if soon else 'next live'} to {'keep it going' if days else 'start one'}"
        elif soon:
            line = f"He's live! Chat there to {f'make it {days + 1:,}' if days else 'start one'}"
        elif not days:
            line = "Chat on his next live to start one"
        else:
            goal = streaks.next_reward(days)
            line = f"{goal - days} more stream{'' if goal - days == 1 else 's'} for {streaks.reward(goal):,} coins"
        text = f"🔥 **{streak_art.name(days)}**, {'1 stream so far' if days == 1 else f'{days:,} streams in a row'}" if days else "No streak right now"
        if now["best"] > days:
            text += f". The longest was {now['best']:,}"
        if now["held"]:
            text += ". 🧊 You missed one, and your streak save keeps it going if you come to the next"
        elif now["save"]:
            text += ". 🧊 A streak save is ready"
        [photo] = await self.bot.get_cog("Economy").photos([member])
        what = photo, cards.printable(member.display_name, member.name), days, line
        await self.bot.get_cog("Games").reveal(stage(ctx.send), partial(streak_art.burn, *what), partial(streak_art.burning, *what), f"{text}.")


async def setup(bot):
    await bot.add_cog(Streaks(bot))
