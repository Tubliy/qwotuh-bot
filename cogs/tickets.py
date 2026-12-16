"""Support tickets as private threads, so they need no extra channels."""
import io
import logging

import discord
from discord.ext import commands

from core import config, lookup

log = logging.getLogger("tickets")


async def open_ticket(interaction: discord.Interaction) -> discord.Thread | None:
    """The member's open ticket, if they have one."""
    saved = await interaction.client.db.get(f"ticket:{interaction.user.id}")
    thread = interaction.guild.get_thread(saved) if saved else None
    return thread if thread and not thread.archived else None


class CloseTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close ticket", emoji="🔒", custom_id="ticket:close")
    async def close(self, interaction: discord.Interaction, _):
        await interaction.response.send_message(f"Closed by {interaction.user.mention}.")
        try:
            await self.save(interaction)
        except discord.HTTPException as e:
            log.warning("Ticket transcript not saved: %s", e)
        await interaction.channel.edit(archived=True, locked=True)

    async def save(self, interaction: discord.Interaction) -> None:
        """A copy for the mods, so old tickets stay searchable."""
        channel = lookup.channel(interaction.guild, "modlog")
        if not channel:
            return
        lines = []
        async for m in interaction.channel.history(limit=1000, oldest_first=True):
            parts = [m.clean_content, *(f"{e.title or ''}: {e.description or ''}".strip(": ") for e in m.embeds)]
            text = " ".join(filter(None, parts))
            files = " ".join(a.url for a in m.attachments)
            lines.append(f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author}: {text} {files}".rstrip())
        file = discord.File(io.BytesIO("\n".join(lines).encode()), f"ticket-{interaction.channel.id}.txt")
        await channel.send(f"Ticket closed: **{discord.utils.escape_markdown(interaction.channel.name)}**", file=file)


class TicketReason(discord.ui.Modal, title="Open a ticket"):
    about = discord.ui.TextInput(label="What's it about?", max_length=80)
    details = discord.ui.TextInput(label="Details", style=discord.TextStyle.paragraph, max_length=1000)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if thread := await open_ticket(interaction):
            return await interaction.followup.send(f"You already have one open: {thread.mention}", ephemeral=True)
        try:
            thread = await self.create(interaction)
        except discord.HTTPException as e:
            log.error("Ticket not opened: %s", e)
            return await interaction.followup.send("I couldn't open the ticket. Please message a mod.", ephemeral=True)
        await interaction.followup.send(f"Your ticket is open: {thread.mention}", ephemeral=True)

    async def create(self, interaction: discord.Interaction) -> discord.Thread:
        thread = await interaction.channel.create_thread(
            name=f"{interaction.user.display_name} - {self.about}"[:100],
            type=discord.ChannelType.private_thread,
            invitable=False,
            auto_archive_duration=10080,  # 7 days, the longest Discord allows
        )
        await interaction.client.db.set(f"ticket:{interaction.user.id}", thread.id)
        await thread.add_user(interaction.user)
        mods = lookup.role(interaction.guild, config.MOD_ROLE)
        embed = discord.Embed(title=str(self.about), description=str(self.details), color=config.VIOLET)
        embed.set_author(name=str(interaction.user), icon_url=interaction.user.display_avatar.url)
        await thread.send(
            mods.mention if mods else None, embed=embed, view=CloseTicket(),
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
        return thread


class OpenTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open a ticket", emoji="🎫", style=discord.ButtonStyle.primary, custom_id="ticket:open")
    async def open(self, interaction: discord.Interaction, _):
        if thread := await open_ticket(interaction):
            return await interaction.response.send_message(f"You already have one open: {thread.mention}", ephemeral=True)
        await interaction.response.send_modal(TicketReason())


class Tickets(commands.Cog):
    """Support tickets"""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(OpenTicket())
        self.bot.add_view(CloseTicket())

    def panel(self) -> tuple[discord.Embed, discord.ui.View]:
        embed = discord.Embed(
            title="Need a mod?",
            description="Reports, appeals, prize claims or anything private. Only you and the mods can see your ticket.",
            color=config.VIOLET,
        )
        return embed, OpenTicket()


async def setup(bot):
    await bot.add_cog(Tickets(bot))
