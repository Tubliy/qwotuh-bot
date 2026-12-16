"""Everyday tools: help, reminders, polls, lookups and announcements."""
import io
import logging
import time
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.moderation import parse_duration
from core import config, lookup

log = logging.getLogger("utility")


class EmbedForm(discord.ui.Modal, title="Build a post"):
    heading = discord.ui.TextInput(label="Title", max_length=256)
    body = discord.ui.TextInput(label="Text", style=discord.TextStyle.paragraph, max_length=4000)
    color = discord.ui.TextInput(label="Color, like #7C3AED", required=False, max_length=7)
    image = discord.ui.TextInput(label="Image link", required=False, max_length=500, placeholder="https://")

    def __init__(self, channel: discord.TextChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        # Goes back with any error, so nobody has to type their post again.
        draft = discord.File(io.BytesIO(f"{self.heading}\n\n{self.body}".encode()), "your-post.txt")
        try:
            color = discord.Color.from_str("#" + str(self.color).lstrip("#")) if str(self.color) else config.VIOLET
        except ValueError:
            return await interaction.response.send_message(
                "That color isn't valid. Use one like #7C3AED. Here's your text back.", file=draft, ephemeral=True,
            )
        embed = discord.Embed(title=str(self.heading), description=str(self.body), color=color)
        if str(self.image):
            embed.set_image(url=str(self.image))
        try:
            sent = await self.channel.send(embed=embed)
        except discord.HTTPException as e:
            return await interaction.response.send_message(
                f"Couldn't post it: {e.text or e}\nHere's your text back.", file=draft, ephemeral=True,
            )
        await interaction.response.send_message(f"Posted: {sent.jump_url}", ephemeral=True)


class Utility(commands.Cog):
    """Tools"""

    def __init__(self, bot):
        self.bot = bot
        self.reminders.start()

    async def cog_unload(self):
        self.reminders.cancel()

    @commands.hybrid_command()
    async def help(self, ctx):
        """See every command you can use."""
        embed = discord.Embed(title="Commands", color=config.VIOLET, description="Type `/` in chat to use any of these.")
        for cog in self.bot.cogs.values():
            names = []
            for cmd in cog.get_commands():
                try:
                    if await cmd.can_run(ctx):
                        names.append(f"`{cmd.name}`")
                except commands.CommandError:
                    pass
            names += [
                f"`{c.name}`" for c in cog.get_app_commands()
                if not c.default_permissions or ctx.permissions >= c.default_permissions
            ]
            if names:
                embed.add_field(name=cog.description or cog.qualified_name, value=" ".join(names), inline=False)
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command()
    async def ping(self, ctx):
        """Check the bot is awake."""
        await ctx.send(f"Awake. {self.bot.latency * 1000:.0f} ms.")

    @commands.hybrid_command()
    async def socials(self, ctx):
        """Where to find qwotuh."""
        view = discord.ui.View()
        for label, url in (
            ("TikTok", f"https://www.tiktok.com/@{config.TIKTOK_USER}"),
            ("Twitch", f"https://www.twitch.tv/{config.TWITCH_USER}"),
            ("YouTube", "https://www.youtube.com/@qwotuh"),
            ("All links", "https://linktr.ee/qwotuh"),
        ):
            view.add_item(discord.ui.Button(label=label, url=url))
        await ctx.send("Follow qwotuh:", view=view)

    @commands.hybrid_command()
    async def userinfo(self, ctx, member: discord.Member = None):
        """Look up a member."""
        m = member or ctx.author
        embed = discord.Embed(color=m.color)
        embed.set_author(name=str(m), icon_url=m.display_avatar.url)
        embed.set_thumbnail(url=m.display_avatar.url)
        embed.add_field(name="Joined", value=discord.utils.format_dt(m.joined_at, "R"))
        embed.add_field(name="Account made", value=discord.utils.format_dt(m.created_at, "R"))
        roles = [r.mention for r in reversed(m.roles) if not r.is_default()]
        embed.add_field(name="Roles", value=" ".join(roles[:15]) or "None", inline=False)
        embed.set_footer(text=f"ID {m.id}")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    async def serverinfo(self, ctx):
        """Server stats."""
        g = ctx.guild
        embed = discord.Embed(title=g.name, color=config.VIOLET)
        if g.icon:
            embed.set_thumbnail(url=g.icon.url)
        embed.add_field(name="Members", value=f"{g.member_count:,}")
        embed.add_field(name="Boosts", value=f"{g.premium_subscription_count} (level {g.premium_tier})")
        embed.add_field(name="Created", value=discord.utils.format_dt(g.created_at, "D"))
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    async def avatar(self, ctx, user: discord.User = None):
        """See someone's avatar full size."""
        user = user or ctx.author
        await ctx.send(embed=discord.Embed(title=str(user), color=config.VIOLET).set_image(url=user.display_avatar.url))

    @commands.hybrid_command()
    @app_commands.describe(options="Two to ten options, separated by |", hours="How long it stays open")
    async def poll(self, ctx, question: str, options: str, hours: commands.Range[int, 1, 168] = 24):
        """Start a poll."""
        answers = [o.strip()[:55] for o in options.split("|") if o.strip()]
        if not 2 <= len(answers) <= 10:
            raise commands.BadArgument("Give 2 to 10 options separated by |.")
        if self.bot.get_cog("Moderation").blocked(f"{question} {options}"):
            raise commands.BadArgument("I'm not posting that.")
        poll = discord.Poll(question=question[:300], duration=timedelta(hours=hours))
        for answer in answers:
            poll.add_answer(text=answer)
        await ctx.send(poll=poll)

    @commands.hybrid_command()
    @app_commands.describe(when="Like 20m, 3h or 2d")
    async def remind(self, ctx, when: str, *, text: str):
        """Get a reminder later."""
        seconds = parse_duration(when)
        if not 0 < seconds <= 365 * 86400:
            raise commands.BadArgument("Use a time like 20m, 3h or 2d, up to a year.")
        if self.bot.get_cog("Moderation").blocked(text):
            raise commands.BadArgument("I'm not repeating that.")
        pending = await self.bot.db.one("SELECT COUNT(*) n FROM reminders WHERE user_id = ?", ctx.author.id)
        if pending["n"] >= 20:
            raise commands.BadArgument("You already have 20 reminders waiting.")
        due = time.time() + seconds
        await self.bot.db.run(
            "INSERT INTO reminders (user_id, channel_id, due, text) VALUES (?, ?, ?, ?)",
            ctx.author.id, ctx.channel.id, due, text[:500],
        )
        await ctx.send(f"Got it. I'll remind you <t:{int(due)}:R>.", ephemeral=True)

    @tasks.loop(seconds=15)
    async def reminders(self):
        try:
            for row in await self.bot.db.all("SELECT * FROM reminders WHERE due <= ?", time.time()):
                try:
                    await self.remind_now(row)
                except discord.HTTPException as e:
                    if e.status >= 500:
                        continue  # Discord is having trouble, so try again next round
                    log.warning("Reminder %s dropped: %s", row["id"], e)
                await self.bot.db.run("DELETE FROM reminders WHERE id = ?", row["id"])
        except Exception:
            log.exception("Reminder round failed")

    async def remind_now(self, row) -> None:
        user = discord.Object(row["user_id"])
        text = f"<@{user.id}> reminder: {row['text']}"
        try:
            channel = self.bot.get_channel(row["channel_id"]) or await self.bot.fetch_channel(row["channel_id"])
            await channel.send(text, allowed_mentions=discord.AllowedMentions(users=[user]))
        except (discord.NotFound, discord.Forbidden):  # channel gone, so try their DMs
            await (await self.bot.fetch_user(user.id)).send(text)

    @reminders.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command()
    @commands.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    async def announce(self, ctx, title: str, *, message: str):
        """Post a formatted announcement."""
        channel = lookup.channel(ctx.guild, "announcements")
        if not channel:
            raise commands.BadArgument("There's no announcements channel.")
        sent = await channel.send(embed=discord.Embed(
            title=title[:256], description=message.replace("\\n", "\n")[:4000], color=config.VIOLET
        ))
        await ctx.send(f"Posted: {sent.jump_url}", ephemeral=True)

    @app_commands.command()
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    async def embed(self, interaction: discord.Interaction, channel: discord.TextChannel):
        """Build a post with a title, color and image."""
        if not channel.permissions_for(interaction.user).send_messages:
            raise app_commands.CheckFailure
        await interaction.response.send_modal(EmbedForm(channel))


async def setup(bot):
    await bot.add_cog(Utility(bot))
