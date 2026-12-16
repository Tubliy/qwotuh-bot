"""Server log for the mods: deleted and edited messages, joins, leaves, roles and channels."""
import logging
import time
from collections import deque

import discord
from discord.ext import commands

from core import config, lookup

log = logging.getLogger("logs")
NEW_ACCOUNT_DAYS = 7
RAID_JOINS, RAID_SECONDS = 10, 30
RED, GRAY = 0xEF4444, 0x6B7280


class Logs(commands.Cog):
    """Server log"""

    def __init__(self, bot):
        self.bot = bot
        self.joins: deque[float] = deque(maxlen=RAID_JOINS)

    async def write(self, guild, title: str, text: str, color: int = GRAY, key: str = "serverlog", ping: str | None = None):
        channel = lookup.channel(guild, key)
        if not channel:
            return
        embed = discord.Embed(title=title, description=text[:4000], color=color, timestamp=discord.utils.utcnow())
        try:
            await channel.send(ping, embed=embed, allowed_mentions=discord.AllowedMentions(roles=bool(ping), users=False))
        except discord.HTTPException as e:
            log.warning("Server log not written: %s", e)

    def skip(self, message: discord.Message) -> bool:
        if not self.bot.is_home(message.guild) or message.author.bot:
            return True
        mods = lookup.role(message.guild, config.MOD_ROLE)  # mods read this log, so nothing they can't see goes in it
        return bool(mods and not message.channel.permissions_for(mods).view_channel)

    # --- messages ---
    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if self.skip(message):
            return
        files = "\n".join(a.filename for a in message.attachments)
        await self.write(
            message.guild, "Message deleted",
            f"{message.author.mention} in {message.channel.mention}\n\n{message.content or '*No text*'}"
            + (f"\n\nFiles: {files}" if files else ""), RED,
        )

    @commands.Cog.listener()
    async def on_bulk_message_delete(self, messages: list[discord.Message]):
        """/clear and spam clean-ups."""
        kept = [m for m in messages if not self.skip(m)]
        if kept:
            lines = "\n".join(f"{m.author.mention}: {m.content[:200] or '*No text*'}" for m in kept)
            await self.write(kept[0].guild, f"{len(kept)} messages deleted", f"In {kept[0].channel.mention}\n\n{lines}", RED)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if self.skip(after) or before.content == after.content:
            return
        await self.write(
            after.guild, "Message edited",
            f"{after.author.mention} in {after.channel.mention} ([jump]({after.jump_url}))\n\n"
            f"**Before**\n{before.content[:1800] or '*No text*'}\n\n**After**\n{after.content[:1800] or '*No text*'}",
            config.AMBER,
        )

    # --- members ---
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if not self.bot.is_home(member.guild):
            return
        if self.is_raid(time.monotonic()):  # first, because the log posts below can be held up
            mods = lookup.role(member.guild, config.MOD_ROLE)
            await self.write(
                member.guild, "Possible raid",
                f"{RAID_JOINS} people joined within {RAID_SECONDS} seconds. `/lockdown` stops everyone from posting.",
                RED, "modlog", mods.mention if mods else None,
            )
        age = (discord.utils.utcnow() - member.created_at).days
        note = f"\n⚠️ New account, made {age} days ago" if age < NEW_ACCOUNT_DAYS else ""
        await self.write(member.guild, "Member joined", f"{member.mention} ({member}){note}", config.GREEN)

    def is_raid(self, now: float) -> bool:
        self.joins.append(now)
        if len(self.joins) == RAID_JOINS and now - self.joins[0] < RAID_SECONDS:
            self.joins.clear()
            return True
        return False

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if self.bot.is_home(member.guild):
            roles = ", ".join(r.name for r in member.roles if not r.is_default()) or "none"
            await self.write(member.guild, "Member left", f"{member.mention} ({member})\nRoles: {roles}")

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if not self.bot.is_home(after.guild):
            return
        changes = []
        if before.nick != after.nick:
            changes.append(f"Nickname: {before.nick or '*none*'} → {after.nick or '*none*'}")
        if added := [r.mention for r in after.roles if r not in before.roles]:
            changes.append(f"Roles added: {' '.join(added)}")
        if removed := [r.mention for r in before.roles if r not in after.roles]:
            changes.append(f"Roles removed: {' '.join(removed)}")
        if changes:
            await self.write(after.guild, "Member updated", f"{after.mention}\n" + "\n".join(changes))

    # --- server ---
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        if self.bot.is_home(channel.guild):
            await self.write(channel.guild, "Channel created", f"{channel.mention} ({channel.name})")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if self.bot.is_home(channel.guild):
            await self.write(channel.guild, "Channel deleted", channel.name, RED)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        if self.bot.is_home(role.guild):
            await self.write(role.guild, "Role deleted", role.name, RED)


async def setup(bot):
    await bot.add_cog(Logs(bot))
