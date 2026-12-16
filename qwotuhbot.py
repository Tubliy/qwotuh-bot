"""qwotuhbot: run with `python qwotuhbot.py`. Settings live in .env (see .env.example)."""
import logging

import discord
from discord import app_commands
from discord.ext import commands

from core import config
from core.db import Database

COGS = (
    "live", "gifts", "server", "welcome", "roles", "tickets", "moderation", "logs", "economy", "giveaways",
    "community", "voice", "utility", "fun",
)
log = logging.getLogger("bot")


def explain(error: Exception) -> str | None:
    """What to tell the person. None means it's a real bug."""
    if isinstance(error, (commands.CommandOnCooldown, app_commands.CommandOnCooldown)):
        return f"Slow down. Try again in {error.retry_after:.0f}s."
    # Before CheckFailure, because BotMissingPermissions is one.
    if isinstance(error, (discord.Forbidden, commands.BotMissingPermissions, app_commands.BotMissingPermissions)):
        return "I'm missing a permission for that, or that person's role is above mine."
    if isinstance(error, (commands.CheckFailure, app_commands.CheckFailure)):
        return "You don't have permission to use that."
    if isinstance(error, app_commands.TransformerError):
        return "I couldn't find that. They may have left the server."
    if isinstance(error, commands.UserInputError):
        return f"{error} Try `/help`."
    return None


class QwotuhBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned,  # required by the library, never used: see on_message
            intents=intents,
            help_command=None,
            owner_id=config.OWNER_ID,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False),
        )
        self.db = Database(config.DATA_DIR / "qwotuh.db")
        # Without this, someone could add the bot to their own server and print coins there.
        self.add_check(lambda ctx: self.is_home(ctx.guild))
        self.tree.error(self.on_slash_error)

    @property
    def home(self) -> discord.Guild | None:
        """The server this bot belongs to."""
        return self.get_guild(config.GUILD_ID)

    def is_home(self, guild: discord.Guild | None) -> bool:
        return guild is not None and guild.id == config.GUILD_ID

    async def setup_hook(self):
        await self.db.connect()
        if moved := await self.db.import_old_coins(config.DATA_DIR / "qcoins.json"):
            log.info("Imported %s balances from the old bot", moved)
        for cog in COGS:
            await self.load_extension(f"cogs.{cog}")
        guild = discord.Object(config.GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        try:
            await self.tree.sync(guild=guild)
        except discord.Forbidden:
            raise SystemExit(f"Can't reach server {config.GUILD_ID}. Check GUILD_ID, and that the bot was added there.")

    async def on_message(self, message: discord.Message):
        """Slash commands only, so messages are never read as commands."""

    async def on_ready(self):
        log.info("Online as %s in %s", self.user, self.home or "no server. Check GUILD_ID")
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name="for the next stream | /help")
        )

    async def on_command_error(self, ctx: commands.Context, error: Exception):
        while (inner := getattr(error, "original", None)) is not None:
            error = inner
        if not self.is_home(ctx.guild):
            return
        text = explain(error)
        if text is None:
            log.error("Command %s failed", ctx.command, exc_info=error)
            text = "Something broke on my side. It's been logged."
        try:
            await ctx.send(text, ephemeral=True)
        except discord.HTTPException:
            pass

    async def on_slash_error(self, interaction: discord.Interaction, error: Exception):
        while (inner := getattr(error, "original", None)) is not None:
            error = inner
        text = explain(error)
        if text is None:
            log.error("Slash command failed", exc_info=error)
            text = "Something broke on my side. It's been logged."
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        try:
            await send(text, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self):
        await super().close()
        await self.db.close()


def main():
    if not config.TOKEN:
        raise SystemExit("Set DISCORD_TOKEN in the host's settings, or copy .env.example to .env and fill it in.")
    discord.utils.setup_logging(level=logging.INFO)
    log.info("Saving data in %s", config.DATA_DIR)
    QwotuhBot().run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
