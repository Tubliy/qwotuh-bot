"""Giveaways with one entry button. They finish on time even if the bot restarted."""
import logging
import random
import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.moderation import parse_duration
from core import config, lookup

log = logging.getLogger("giveaways")
MAX_TRIES = 5


class Enter(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Enter", emoji="🎉", style=discord.ButtonStyle.primary, custom_id="giveaway:enter")
    async def enter(self, interaction: discord.Interaction, _):
        db, mid, uid = interaction.client.db, interaction.message.id, interaction.user.id
        row = await db.one("SELECT ended, ends FROM giveaways WHERE message_id = ?", mid)
        if not row or row["ended"] or row["ends"] <= time.time():
            return await interaction.response.send_message("This one is over.", ephemeral=True)
        added = await db.run("INSERT OR IGNORE INTO entries (message_id, user_id) VALUES (?, ?)", mid, uid)
        if not added.rowcount:
            await db.run("DELETE FROM entries WHERE message_id = ? AND user_id = ?", mid, uid)
        await interaction.response.send_message("You're in. Good luck." if added.rowcount else "You're out.", ephemeral=True)


class Giveaways(commands.Cog):
    """Giveaways"""

    def __init__(self, bot):
        self.bot = bot
        self.tries: dict[int, int] = {}
        self.done: set[int] = set()  # announced, but not saved as ended yet

    async def cog_load(self):
        self.bot.add_view(Enter())
        self.check.start()

    async def cog_unload(self):
        self.check.cancel()

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(duration="Like 1h, 2d or 1w")
    async def giveaway(self, ctx, duration: str, winners: commands.Range[int, 1, 20], *, prize: str):
        """Start a giveaway."""
        seconds = parse_duration(duration)
        if not seconds:
            raise commands.BadArgument("Use a duration like 1h, 2d or 1w.")
        channel = lookup.channel(ctx.guild, "giveaways") or ctx.channel
        prize, ends = prize[:250], time.time() + seconds
        embed = discord.Embed(
            title=prize, color=config.VIOLET,
            description=f"Ends <t:{int(ends)}:R>\nWinners: **{winners}**\nHosted by {lookup.name(ctx.author)}",
        )
        ping = lookup.role(ctx.guild, "Event Pings")
        message = await channel.send(
            ping.mention if ping else None, embed=embed, view=Enter(),
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
        await self.bot.db.run(
            "INSERT INTO giveaways (message_id, channel_id, prize, winners, ends) VALUES (?, ?, ?, ?, ?)",
            message.id, channel.id, prize, winners, ends,
        )
        await ctx.send(f"Giveaway started: {message.jump_url}", ephemeral=True)

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(replace="Who loses the prize. Leave empty to add one more winner.")
    async def reroll(self, ctx, message_id: str, replace: discord.User = None):
        """Draw one new winner for a finished giveaway."""
        row = await self.bot.db.one(
            "SELECT * FROM giveaways WHERE message_id = ? AND ended = 1", int(message_id) if message_id.isdigit() else 0
        )
        if not row:
            raise commands.BadArgument("No finished giveaway with that message ID.")
        picked = await self.pick(row["message_id"], 1)
        if not picked:
            raise commands.BadArgument("Nobody is left to draw.")
        if replace:  # 2 = won, then replaced. Never drawn again.
            await self.bot.db.run(
                "UPDATE entries SET won = 2 WHERE message_id = ? AND user_id = ? AND won = 1", row["message_id"], replace.id
            )
        await self.announce(row, picked)
        await ctx.send("Drew a new winner.", ephemeral=True)

    @tasks.loop(seconds=20)
    async def check(self):
        guild = self.bot.home
        if not guild or guild.unavailable:
            return  # with no member list, everyone would look like they left
        try:
            due = await self.bot.db.all("SELECT * FROM giveaways WHERE ended = 0 AND ends <= ?", time.time())
        except Exception:
            return log.exception("Couldn't read giveaways")
        for row in due:
            mid = row["message_id"]
            if mid in self.done:
                await self.finish(mid)
                continue
            try:
                # Winners are saved before they're announced, so a retry names the same people.
                kept = await self.bot.db.all("SELECT user_id FROM entries WHERE message_id = ? AND won = 1", mid)
                picked = [r["user_id"] for r in kept] or await self.pick(mid, row["winners"])
                await self.announce(row, picked)
            except (discord.NotFound, discord.Forbidden) as e:
                log.error("Giveaway %s can't be announced: %s", mid, e)
            except sqlite3.Error:  # nothing was announced yet, so wait until saving works
                log.exception("Giveaway %s not drawn yet", mid)
                continue
            except Exception:
                log.exception("Giveaway %s failed", mid)
                self.tries[mid] = self.tries.get(mid, 0) + 1
                if self.tries[mid] < MAX_TRIES:
                    continue
            await self.finish(mid)

    async def finish(self, message_id: int) -> None:
        self.done.add(message_id)
        try:
            await self.bot.db.run("UPDATE giveaways SET ended = 1 WHERE message_id = ?", message_id)
            self.done.discard(message_id)
        except Exception:
            log.exception("Giveaway %s not saved as ended", message_id)

    @check.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def pick(self, message_id: int, count: int) -> list[int]:
        rows = await self.bot.db.all("SELECT user_id FROM entries WHERE message_id = ? AND won = 0", message_id)
        pool = [r["user_id"] for r in rows if self.bot.home.get_member(r["user_id"])]
        picked = random.SystemRandom().sample(pool, min(count, len(pool)))
        for user_id in picked:
            await self.bot.db.run("UPDATE entries SET won = 1 WHERE message_id = ? AND user_id = ?", message_id, user_id)
        return picked

    async def announce(self, row, picked: list[int]) -> None:
        channel = self.bot.get_channel(row["channel_id"]) or await self.bot.fetch_channel(row["channel_id"])
        entries = await self.bot.db.all("SELECT user_id, won FROM entries WHERE message_id = ?", row["message_id"])
        winners = ", ".join(f"<@{e['user_id']}>" for e in entries if e["won"] == 1)
        embed = discord.Embed(
            title=row["prize"], color=0x4B5563,
            description=f"Ended\nWinners: {lookup.names(self.bot.home, winners) or 'nobody entered'}\nEntries: {len(entries)}",
        )
        message = channel.get_partial_message(row["message_id"])
        await message.edit(embed=embed, view=None)
        if picked:
            names = ", ".join(f"<@{u}>" for u in picked)
            await message.reply(f"{names} won **{row['prize']}**. Open a ticket to claim it.")


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
