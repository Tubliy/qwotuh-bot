"""qwotuhbot: run with `python qwotuhbot.py`. Settings live in .env (see .env.example)."""
import hashlib
import logging

import discord
from discord import app_commands
from discord.ext import commands

from core import config, drawing
from core.answer import Context
from core.db import Database

COGS = (
    "health", "live", "gifts", "server", "welcome", "roles", "tickets", "moderation", "logs", "economy", "games", "shop",
    "shows", "drops", "heists", "potato", "bosses", "trivia", "lottery", "bounties", "streaks", "giveaways", "community", "voice", "utility", "fun",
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
        self.last_seen = 0.0  # when the bot was last running, before this start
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
        self.last_seen = await self.db.get("last_seen", 0)
        for cog in COGS:
            await self.load_extension(f"cogs.{cog}")
        self.tree.copy_global_to(guild=discord.Object(config.GUILD_ID))
        await self.sync()

    async def sync(self) -> None:
        """Tell Discord which commands there are."""
        try:
            await self.tree.sync(guild=discord.Object(config.GUILD_ID))
        except discord.Forbidden:
            raise SystemExit(f"Can't reach server {config.GUILD_ID}. Check GUILD_ID, and that the bot was added there.")
        except discord.HTTPException:
            log.exception("Commands not updated, so Discord still has the ones from before")

    async def get_context(self, origin, /, *, cls=Context):
        return await super().get_context(origin, cls=cls)

    async def on_message(self, message: discord.Message):
        """Slash commands only, so messages are never read as commands."""

    def find_coin(self) -> None:
        """By name, so swapping the emoji in Discord is all it takes to change it everywhere."""
        emoji = discord.utils.get(self.home.emojis, name=config.COIN_NAME) if self.home else None
        config.COIN = str(emoji or "🪙")

    async def make_coin(self) -> None:
        """Upload the coin if the server has none, or only the first one. An emoji's picture can't be changed."""
        emoji = discord.utils.get(self.home.emojis, name=config.COIN_NAME) if self.home else None
        if not self.home or emoji and emoji.id != config.OLD_COIN_ID:
            return
        try:
            picture = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
            if emoji:  # kept under another name, because old messages still use it
                await emoji.edit(name=f"{config.COIN_NAME}_old", reason="Replaced by the new coin")
            try:
                config.COIN = str(await self.home.create_custom_emoji(name=config.COIN_NAME, image=picture, reason="Q Coin"))
            except discord.HTTPException:
                if emoji:
                    await emoji.edit(name=config.COIN_NAME, reason="The new coin couldn't be uploaded")
                raise
        except discord.HTTPException as e:
            log.warning("Coin emoji not made: %s", e)

    async def make_profile(self) -> None:
        """Put up the bot's own picture and banner, once for each new version of them."""
        avatar, banner = ((config.ROOT / "assets" / "bot" / name).read_bytes() for name in ("avatar.png", "banner.png"))
        version = hashlib.sha256(avatar + banner).hexdigest()
        if await self.db.get("profile") == version:
            return
        try:
            await self.user.edit(avatar=avatar, banner=banner)
        except discord.HTTPException as e:
            return log.warning("Profile picture not changed: %s", e)
        await self.db.set("profile", version)

    async def on_guild_available(self, guild: discord.Guild):
        """At every start, but not before the server's emojis are known."""
        if self.is_home(guild):
            self.find_coin()
            await self.make_coin()

    async def on_guild_emojis_update(self, guild: discord.Guild, before, after):
        if self.is_home(guild):
            self.find_coin()

    async def on_ready(self):
        log.info("Online as %s in %s", self.user, self.home or "no server. Check GUILD_ID")
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name="for the next stream | /help")
        )
        await self.make_profile()
        await self.draw_ahead()

    async def draw_ahead(self) -> None:
        """The animations that are always the same, so nobody has to wait for them. They're kept, so it's only work the first time."""
        for cog in list(self.cogs.values()):
            for picture in getattr(cog, "ahead", list)():
                try:
                    await drawing.draw(picture, ahead=True)
                except Exception:  # then it's tried again when someone needs it
                    log.warning("Not drawn ahead: %s", picture, exc_info=True)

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
        for send in (interaction.response.send_message, interaction.followup.send):  # the first only works if nothing was answered yet
            try:
                return await send(text, ephemeral=True)
            except (discord.HTTPException, discord.InteractionResponded):
                pass

    async def close(self):
        await super().close()
        await self.db.close()


def main():
    if not config.TOKEN:
        raise SystemExit("Set DISCORD_TOKEN in the host's settings, or copy .env.example to .env and fill it in.")
    discord.utils.setup_logging(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # or every look at TikTok fills a line, and hosts keep only the last few hundred
    log.info("Saving data in %s", config.DATA_DIR)
    QwotuhBot().run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
