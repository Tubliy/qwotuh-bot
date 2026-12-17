"""Greets new members, gives them the Viewers role and keeps the member counter current."""
import logging
from functools import partial

import discord
from discord.ext import commands, tasks

from cogs.roles import PICKS
from core import cards, config, drawing, lookup

log = logging.getLogger("welcome")
COUNTER_ID = config._int("COUNTER_CHANNEL_ID", 1305085207917105172)
# Bought or picked by the member, so they come back with them. Never staff roles.
KEPT = {lookup.plain(name) for name in (*(f"Prestige {n}" for n in range(1, 10)), "Master Prestige", *(p[0] for p in PICKS))}


def kept_roles(member: discord.Member) -> list[str]:
    return [r.name for r in member.roles if lookup.plain(r.name) in KEPT]


class Welcome(commands.Cog):
    """Welcome messages"""

    def __init__(self, bot):
        self.bot = bot
        self.caught_up = False
        self.counter.start()

    async def cog_unload(self):
        self.counter.cancel()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.is_home(member.guild):
            return
        guild = member.guild
        await self.give_roles(member)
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
            picture = await drawing.draw(partial(
                cards.welcome, avatar, cards.printable(member.display_name, member.name), guild.member_count,
            ))
            file = discord.File(picture, "welcome.png")
            embed.set_image(url="attachment://welcome.png")
        except Exception:  # a greeting without its picture beats no greeting
            log.exception("Welcome picture failed")
            embed.set_footer(text=f"Member #{guild.member_count:,}")
        await channel.send(member.mention, embed=embed, file=file)

    async def give_roles(self, member: discord.Member) -> None:
        """Viewers for everyone, plus what someone had before they left."""
        names = [config.MEMBER_ROLE, *(n for n in await self.bot.db.get(f"roles:{member.id}", []) if lookup.plain(n) in KEPT)]
        bought = await self.bot.db.all("SELECT role_id FROM perks WHERE user_id = ? AND kind IN ('color', 'role')", member.id)
        found = [*(lookup.role(member.guild, n) for n in names), *(member.guild.get_role(row["role_id"]) for row in bought)]
        roles = [r for r in found if r and r not in member.roles]
        if high := [r.name for r in roles if not r.is_assignable()]:
            log.error("Can't give %s: move my role above it", ", ".join(high))
        if roles := [r for r in roles if r.is_assignable()]:
            try:
                await member.add_roles(*roles, reason="Joined")
            except discord.HTTPException as e:
                log.warning("Roles not given to %s: %s", member, e)
        await self.bot.get_cog("Gifts").give_tiers(member.id, quiet=True)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if not member.bot and self.bot.is_home(member.guild):
            await self.bot.db.set(f"roles:{member.id}", kept_roles(member))

    @commands.Cog.listener()
    async def on_guild_available(self, guild: discord.Guild):
        """People who joined while the bot was off still get their roles, just no late greeting."""
        since = self.bot.last_seen
        if self.caught_up or not since or not self.bot.is_home(guild):
            return
        self.caught_up = True
        viewers = lookup.role(guild, config.MEMBER_ROLE)
        missed = [m for m in guild.members if not m.bot and m.joined_at and m.joined_at.timestamp() > since and viewers not in m.roles]
        for member in missed[:100]:
            await self.give_roles(member)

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
