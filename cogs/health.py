"""Keeps the bot looked after: daily backups, a message to the owner when something breaks, and /status."""
import inspect
import io
import logging
import shutil
import time
from collections import deque

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import config, lookup
from core.blueprint import ROLES

log = logging.getLogger("health")
DAY = 86400
REPEAT = 6 * 3600  # the same problem is reported once in this long
DAILY_MAX = 5  # problem messages a day
NEEDED = (
    "view_channel", "send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads",
    "embed_links", "attach_files", "add_reactions", "read_message_history", "manage_roles", "manage_channels",
    "manage_messages", "manage_nicknames", "manage_threads", "manage_guild", "move_members", "moderate_members",
    "kick_members", "ban_members", "mention_everyone", "view_audit_log",
    "create_expressions", "manage_expressions",
)


class Errors(logging.Handler):
    """Collects errors from the log. The cog's loop sends them, so this never waits on Discord."""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)s: %(message)s"))
        self.waiting: dict[str, str] = {}

    def emit(self, record: logging.LogRecord) -> None:
        # Losing the connection for a moment is normal, and reporting our own trouble would go in circles.
        if record.name == "health" or "reconnect" in str(record.msg).lower() or len(self.waiting) >= 50:
            return
        text = self.format(record)
        for secret in (config.TOKEN, config.EULER_API_KEY, config.TWITCH_CLIENT_SECRET):
            if secret:
                text = text.replace(secret, "***")
        self.waiting[f"{record.name}: {record.msg}"] = text


class Sure(discord.ui.View):
    def __init__(self, cog: "Health", packed: bytes):
        super().__init__(timeout=300)
        self.cog, self.packed = cog, packed

    @discord.ui.button(label="Yes, go back to this copy", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, _):
        self.stop()
        await interaction.response.edit_message(content="Working on it.", view=None)
        try:
            await interaction.followup.send(await self.cog.restore(self.packed), ephemeral=True)
        except Exception:
            log.exception("Restore failed")
            await interaction.followup.send("That copy can't be used, so nothing changed.", ephemeral=True)


class Restore(discord.ui.View):
    """Under every backup. Still works after a restart."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Restore this backup", custom_id="health:restore")
    async def restore(self, interaction: discord.Interaction, _):
        if interaction.user.id != config.OWNER_ID or not interaction.message.attachments:
            return await interaction.response.send_message("Only the bot's owner can do that.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        packed = await interaction.message.attachments[0].read()
        made = discord.utils.format_dt(interaction.message.created_at, "f")
        await interaction.followup.send(
            f"This puts coins, levels, cases and everything else back to how they were on {made}. "
            "Anything that happened since then is lost.", view=Sure(interaction.client.get_cog("Health"), packed), ephemeral=True,
        )


class Health(commands.Cog):
    """Bot status"""

    def __init__(self, bot):
        self.bot = bot
        self.errors = Errors()
        self.started = time.time()
        self.told: dict[str, float] = {}
        self.sent: deque[float] = deque(maxlen=DAILY_MAX)

    async def cog_load(self):
        logging.getLogger().addHandler(self.errors)
        self.bot.add_view(Restore())
        self.look_after.start()

    async def cog_unload(self):
        logging.getLogger().removeHandler(self.errors)
        self.look_after.cancel()

    # --- telling people ---
    async def tell_owner(self, text: str, **extra) -> bool:
        try:
            owner = self.bot.get_user(config.OWNER_ID) or await self.bot.fetch_user(config.OWNER_ID)
            await owner.send(text[:1900], **extra)
            return True
        except Exception as e:  # also a dropped connection, which must not stop the loop for good
            log.warning("Couldn't message the owner: %s", e)
            return False

    async def warn(self, text: str) -> None:
        """For the owner and the mods."""
        await self.tell_owner(text)
        guild = self.bot.home
        if channel := guild and lookup.channel(guild, "modlog"):
            try:
                await channel.send(text)
            except Exception as e:
                log.warning("Mods not told: %s", e)

    # --- every minute ---
    @tasks.loop(minutes=1)
    async def look_after(self):
        for job in (self.send_errors, self.restart_loops, self.save_time, self.daily):
            try:
                await job()
            except Exception:  # on the bot's log, because errors from this one aren't sent to the owner
                logging.getLogger("bot").exception("Health job %s failed", job.__name__)

    @look_after.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()
        away = time.time() - self.bot.last_seen if self.bot.last_seen else 0
        if away > 600:
            await self.tell_owner(f"I'm back. I was offline for about {self.span(away)}.")
        if self.bot.db.recovered:
            await self.warn(
                f"My saved data was damaged, so I went back to the backup `{self.bot.db.recovered}`. "
                "Anything from after that backup is lost."
            )
            self.bot.db.recovered = ""

    @staticmethod
    def span(seconds: float) -> str:
        minutes = int(seconds) // 60
        if minutes < 60:
            return f"{minutes} min"
        return f"{minutes // 60} h {minutes % 60} min" if minutes < 1440 else f"{minutes // 1440} d {minutes % 1440 // 60} h"

    async def send_errors(self) -> None:
        now, waiting = time.time(), self.errors.waiting
        self.errors.waiting = {}
        new = {k: v for k, v in waiting.items() if now - self.told.get(k, 0) > REPEAT}
        if not new or len(self.sent) == DAILY_MAX and now - self.sent[0] < DAY:
            return
        self.told = {k: t for k, t in self.told.items() if now - t < REPEAT} | dict.fromkeys(new, now)
        self.sent.append(now)
        lines = "\n".join(f"- {text.splitlines()[0][:200]}" for text in list(new.values())[:8])
        await self.tell_owner(
            f"Something went wrong in the bot:\n{lines}",
            file=discord.File(io.BytesIO("\n\n".join(new.values()).encode()), "errors.txt"),
        )

    async def restart_loops(self) -> None:
        """A background job that crashed would stay off until the next restart."""
        for cog in self.bot.cogs.values():
            for name, loop in inspect.getmembers(cog, lambda o: isinstance(o, tasks.Loop)):
                if loop.failed():
                    logging.getLogger("bot").error("%s.%s stopped, so I started it again", cog.qualified_name, name)
                    loop.start()

    async def save_time(self) -> None:
        await self.bot.db.set("last_seen", time.time())

    async def daily(self) -> None:
        if time.time() - await self.bot.db.get("last_backup", 0) < DAY:
            return
        copy = await self.bot.db.backup()
        await self.bot.db.set("last_backup", time.time())
        home = self.bot.home
        problems = self.problems(home) if home and not home.unavailable else []
        text = "Daily backup of coins, levels, cases and settings. Keep it private."
        if problems:
            text += "\n\nThings to fix:\n" + "\n".join(f"- {p}" for p in problems)
        if not await self.tell_owner(text, file=discord.File(copy), view=Restore(), silent=True):
            await self.warn("I can't send the owner the daily backup. Their DMs may be closed to this server.")

    async def restore(self, packed: bytes) -> str:
        try:
            await self.bot.db.backup()  # in case this was the wrong choice
        except Exception as e:  # the data may be damaged, which is a good reason to restore
            log.warning("No safety copy made: %s", e)
        await self.bot.db.restore(packed)
        for name in ("Community", "Moderation"):  # these keep some of it in memory
            await self.bot.get_cog(name).load()
        log.warning("Restored a backup")
        return "Done. Everything is back to that copy."

    # --- status ---
    @staticmethod
    def problems(guild: discord.Guild) -> list[str]:
        """What's wrong and how to fix it."""
        me, out = guild.me, []
        if missing := [p.replace("_", " ") for p in NEEDED if not getattr(me.guild_permissions, p)]:
            out.append(f"My role is missing: {', '.join(missing)}.")
        for key, name in config.CHANNELS.items():
            channel = lookup.channel(guild, key)
            if not channel:
                out.append(f"I can't find a channel called {name}.")
            elif not channel.permissions_for(me).send_messages:
                out.append(f"I can't post in {channel.mention}.")
        roles = [(r.name, lookup.role(guild, r.name)) for r in ROLES if r.name not in ("Admin", config.MOD_ROLE)]
        if gone := [name for name, role in roles if not role]:
            out.append(f"These roles don't exist: {', '.join(gone)}. `/setup server` makes them.")
        if high := [role.name for _, role in roles if role and not role.is_assignable()]:
            out.append(f"Drag my role above these, or I can't give them: {', '.join(high)}.")
        if shutil.disk_usage(config.DATA_DIR).free < 100_000_000:
            out.append("The disk is almost full, so I may not be able to save.")
        return out

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    async def status(self, ctx):
        """Check that everything on the bot works."""
        live, gifts = self.bot.get_cog("Live"), self.bot.get_cog("Gifts")
        problems = self.problems(ctx.guild)
        embed = discord.Embed(
            title="Everything works" if not problems else "Needs attention",
            description="\n".join(f"- {p}" for p in problems)[:4000] or None, color=config.AMBER if problems else config.GREEN,
        )
        saved = await self.bot.db.get("last_backup", 0)
        embed.add_field(name="Running since", value=f"<t:{int(self.started)}:R>")
        embed.add_field(name="Last TikTok check", value=f"<t:{int(live.checked)}:R>" if live.checked else "None worked yet")
        embed.add_field(name="Last backup", value=f"<t:{int(saved)}:R>" if saved else "None yet")
        embed.add_field(name="In the live for gifts", value="Yes" if gifts.client and gifts.client.connected else "Not now")
        await ctx.send(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Health(bot))
