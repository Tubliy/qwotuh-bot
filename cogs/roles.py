"""The role picker in #get-roles. One button per role: press to add, press again to remove."""
import discord
from discord.ext import commands

from core import config, lookup

PICKS = (("Live Pings", "🔴"), ("Event Pings", "🎁"), ("Clip Pings", "🎬"))


class RoleButton(discord.ui.Button):
    def __init__(self, name: str, emoji: str):
        super().__init__(label=name, emoji=emoji, custom_id=f"role:{lookup.plain(name)}")
        self.role_name = name

    async def callback(self, interaction: discord.Interaction):
        role = lookup.role(interaction.guild, self.role_name)
        if not role:
            return await interaction.response.send_message("That role isn't set up yet.", ephemeral=True)
        await interaction.response.defer()  # role changes can take longer than Discord waits for a reply
        had = role in interaction.user.roles
        try:
            await (interaction.user.remove_roles if had else interaction.user.add_roles)(role, reason="Role picker")
        except discord.Forbidden:
            return await interaction.followup.send("I can't hand out that role. Tell a mod.", ephemeral=True)
        await interaction.followup.send(f"{'Removed' if had else 'Added'} **{role.name}**.", ephemeral=True)


class RolePicker(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for pick in PICKS:
            self.add_item(RoleButton(*pick))


class Roles(commands.Cog):
    """Role picker"""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(RolePicker())  # keeps old buttons working after a restart

    def panel(self) -> tuple[discord.Embed, discord.ui.View]:
        embed = discord.Embed(
            title="Pick your roles",
            description="Choose what you get pinged for: when qwotuh goes live, events and giveaways, or new clips.\n\nPress again to remove one.",
            color=config.VIOLET,
        )
        return embed, RolePicker()


async def setup(bot):
    await bot.add_cog(Roles(bot))
