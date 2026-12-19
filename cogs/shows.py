"""What people buy in the shop for everyone to see. The shop takes the order, and it all happens in general."""
import logging
import random
import time
from contextlib import suppress
from functools import partial

import discord
from discord.ext import commands

from cogs.games import stage
from core import cards, config, lookup, show_art
from core.answer import LOST

log = logging.getLogger("shows")
PIE_REST = 60 * 60  # seconds before the same person can get another pie in the face
SLIPS = .1  # how often it lands on whoever threw it
WORDS = 24  # letters that fit in the sky
HYPE, HYPE_EVERY = ("🔥", "👑", "💯", "🚀", "💜", "🐐", "😎"), 10  # what the hype bot reacts with, and the seconds in between. No ⭐, that's a vote


class Shows(commands.Cog):
    """Shows"""

    def __init__(self, bot):
        self.bot = bot
        self.hyped: dict[int, float] = {}

    async def general(self, guild: discord.Guild) -> discord.TextChannel:
        """Where everyone can see it."""
        if await self.bot.db.get("lockdown") is not None:
            raise commands.BadArgument("The server is locked right now, so nobody could join in. Try it again later.")
        if channel := lookup.channel(guild, "general"):
            return channel
        raise commands.BadArgument("There's no general channel to show it in yet.")

    async def put_on(self, channel, member: discord.Member, price: int, says: str, ping: list[discord.Member], play):
        """Paid once the first post is up. The rest is for after that, so the next one in the shop doesn't wait for it."""
        show = stage(partial(channel.send, allowed_mentions=discord.AllowedMentions(users=ping)))
        async with self.bot.get_cog("Shop").paying(member.id, price) as gifted:
            await show(content=says)

        async def rest():
            try:
                await play(show, says)
            except Exception:  # whatever it was, they didn't get what they paid for
                log.warning("Show not finished", exc_info=True)
                await self.bot.db.earn(member.id, coins=price - gifted, gifted=gifted)
                with suppress(*LOST):
                    await show(content=f"That didn't work, so {lookup.name(member)} got the coins back.", attachments=[], view=None)
        return rest

    async def faces(self, *members: discord.Member) -> tuple[list[bytes], list[str]]:
        return await self.bot.get_cog("Economy").photos(list(members)), [cards.printable(m.display_name, m.name) for m in members]

    async def pie(self, member: discord.Member, price: int, picked: discord.abc.User) -> tuple[str, partial]:
        target = member.guild.get_member(picked.id)
        if not target or target.bot or target == member:
            raise commands.BadArgument("Pick another member.")
        shop = self.bot.get_cog("Shop")
        if (safe := await shop.perk(target.id, "pied")) and safe["until"] > time.time():
            raise commands.BadArgument(f"{target.display_name} can't get another pie yet. Try again <t:{int(safe['until'])}:R>.")
        channel = await self.general(member.guild)
        hit, ping = int(random.random() >= SLIPS), [target] if target.id != config.STREAMER_ID else []  # he'd hear about it all day
        me, them = lookup.name(member), target.mention if ping else lookup.name(target)
        creamed = (target,) if hit else (target, member)

        async def play(show, says):
            try:
                what = *await self.faces(member, target), hit
                await self.bot.get_cog("Games").reveal(
                    show, partial(show_art.pie, *what), partial(show_art.pied, *what),
                    f"🥧 {me} got {them} right in the face!" if hit else
                    f"🥧 It slipped! {me} wanted to get {them} and got a face full of cream.", says=says)
            except Exception:  # the coins go back, so they can try again
                for who in creamed:
                    await self.bot.db.run("DELETE FROM perks WHERE user_id = ? AND kind = 'pied'", who.id)
                raise
        after = await self.put_on(channel, member, price, f"🥧 {me} is throwing a pie at {them}...", ping, play)
        for who in creamed:
            await shop.save(who.id, "pied", 0, 0, time.time() + PIE_REST)
        return f"🥧 It's in the air! Go look in {channel.mention}.", after

    async def fireworks(self, member: discord.Member, price: int, words: str) -> tuple[str, partial]:
        words, own = " ".join(words.translate(cards.PLAIN).split()), cards.printable(member.display_name, member.name)
        if any(not 32 <= ord(c) < 127 for c in words):
            raise commands.BadArgument("Only normal letters, numbers and signs fit in the sky, so no emojis.")
        if self.bot.get_cog("Moderation").blocked(words):
            raise commands.BadArgument("That has a word or a link that isn't allowed here.")
        channel = await self.general(member.guild)

        async def play(show, says):
            [photo], _ = await self.faces(member)
            what = photo, words or own, f"from {own}" if words else "lights up the sky"
            await self.bot.get_cog("Games").reveal(
                show, partial(show_art.fireworks, *what), partial(show_art.lit, *what), f"🎆 {lookup.name(member)} lit up the sky!", says=says)
        return f"🎆 Here they come! Go look in {channel.mention}.", await self.put_on(
            channel, member, price, f"🎆 {lookup.name(member)} is setting off fireworks...", [], play)

    async def rain(self, member: discord.Member, price: int) -> str:
        channel = await self.general(member.guild)
        drops = self.bot.get_cog("Drops")
        if drops.lock.locked() or not await drops.post(channel, "rain", by=member.id, coins=price):
            raise commands.BadArgument("There's a drop out already. Wait until someone grabbed it.")
        return f"🌧️ It's raining in {channel.mention}! If nobody comes, you get your coins back."

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """The hype bot likes everything they say. Not in threads, because tickets are threads."""
        author, now = message.author, time.monotonic()
        if author.bot or not self.bot.is_home(message.guild) or isinstance(message.channel, discord.Thread):
            return
        if now - self.hyped.get(author.id, -HYPE_EVERY) < HYPE_EVERY:
            return
        if await self.bot.db.one("SELECT 1 FROM perks WHERE user_id = ? AND kind = 'hype' AND until > ?", author.id, time.time()):
            self.hyped[author.id] = now
            with suppress(*LOST):  # a mod deleted it, or they blocked the bot
                await message.add_reaction(random.choice(HYPE))


async def setup(bot):
    await bot.add_cog(Shows(bot))
