"""Greets new members, gives them the Viewers role and keeps the member counter current."""
import asyncio
import logging

import discord
from discord.ext import commands, tasks

from core import cards, config, lookup

log = logging.getLogger("welcome")
COUNTER_ID = config._int("COUNTER_CHANNEL_ID", 1305085207917105172)


class Welcome(commands.Cog):
    """Welcome messages"""

    def __init__(self, bot):
        self.bot = bot
        self.counter.start()

    async def cog_unload(self):
        self.counter.cancel()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.is_home(member.guild):
            return
        guild = member.guild
        if role := lookup.role(guild, config.MEMBER_ROLE):
            try:
                await member.add_roles(role, reason="New member")
            except discord.Forbidden:
                log.error("Can't give %s: move my role above it", role.name)
        channel = lookup.channel(guild, "welcome")
        if not channel:
            return
        rules, roles = lookup.channel(guild, "rules"), lookup.channel(guild, "roles")
        steps = [f"Read {rules.mention}"] if rules else []
        steps += [f"Pick your pings in {roles.mention}"] if roles else []
        embed = discord.Embed(
            title=f"Welcome, {member.display_name}",
            description="\n".join(steps) or "Glad you made it.",
            color=config.VIOLET,
        )
        file = discord.utils.MISSING
        try:
            avatar = await member.display_avatar.replace(size=256, static_format="png").read()
            picture = await asyncio.to_thread(
                cards.welcome, avatar, cards.printable(member.display_name, member.name), guild.member_count,
            )
            file = discord.File(picture, "welcome.png")
            embed.set_image(url="attachment://welcome.png")
        except Exception:  # a greeting without its picture beats no greeting
            log.exception("Welcome picture failed")
            embed.set_footer(text=f"Member #{guild.member_count:,}")
        await channel.send(member.mention, embed=embed, file=file)

    @tasks.loop(minutes=10)  # Discord allows two renames per channel every ten minutes
    async def counter(self):
        channel = self.bot.get_channel(COUNTER_ID)
        if not channel:
            return
        name = f"Chads: {sum(not m.bot for m in channel.guild.members):,}"
        if channel.name != name:
            try:
                await channel.edit(name=name)
            except discord.HTTPException as e:
                log.warning("Counter not updated: %s", e)

    @counter.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Welcome(bot))
