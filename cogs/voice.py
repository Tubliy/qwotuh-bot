"""Join "Create a Room" and get your own voice channel. It goes away when it's empty."""
import logging

import discord
from discord.ext import commands

from core import lookup

log = logging.getLogger("voice")
TRIGGER = "create-a-room"


class Voice(commands.Cog):
    """Voice rooms"""

    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if not self.bot.is_home(member.guild) or before.channel == after.channel:
            return
        try:
            joined = after.channel  # kept, because the library changes "after" when they move again
            if joined and lookup.plain(joined.name) == TRIGGER and await self.bot.db.get("lockdown") is None \
                    and not await self.bot.db.one("SELECT 1 FROM rooms WHERE channel_id = ?", joined.id):
                await self.open(member, joined)  # never from a room, or someone with that nickname would loop it
            if before.channel:
                await self.close_if_empty(before.channel)
        except discord.HTTPException as e:
            log.warning("Voice room: %s", e)

    async def open(self, member: discord.Member, trigger: discord.VoiceChannel) -> None:
        # The category's own rules still apply. The owner can rename it and set a limit.
        rules = dict(trigger.category.overwrites) if trigger.category else {}
        rules[member] = discord.PermissionOverwrite(manage_channels=True, connect=True, view_channel=True)
        room = await member.guild.create_voice_channel(
            f"🎧 {member.display_name}"[:100], category=trigger.category, overwrites=rules, reason="Voice room",
        )
        await self.bot.db.run("INSERT INTO rooms VALUES (?)", room.id)
        try:
            await member.move_to(room)
        except discord.HTTPException:  # they already left
            await self.close_if_empty(room)

    async def close_if_empty(self, channel) -> None:
        """Only ever deletes rooms this bot made, which are saved by ID."""
        if channel.members or not await self.bot.db.one("SELECT 1 FROM rooms WHERE channel_id = ?", channel.id):
            return
        try:
            await channel.delete(reason="Empty voice room")
        except discord.NotFound:
            pass
        await self.bot.db.run("DELETE FROM rooms WHERE channel_id = ?", channel.id)

    @commands.Cog.listener()
    async def on_ready(self):
        """Clean up rooms that emptied while the bot was off."""
        for row in await self.bot.db.all("SELECT channel_id FROM rooms"):
            channel = self.bot.get_channel(row["channel_id"])
            try:
                if channel:
                    await self.close_if_empty(channel)
                elif self.bot.home and not self.bot.home.unavailable:
                    await self.bot.db.run("DELETE FROM rooms WHERE channel_id = ?", row["channel_id"])
            except discord.HTTPException as e:
                log.warning("Voice room cleanup: %s", e)


async def setup(bot):
    await bot.add_cog(Voice(bot))
