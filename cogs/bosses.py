"""Boss fights: about once a day a giant boss shows up in chat instead of a coin drop, and everyone can fight it. Each point of
damage is a coin if it goes down in time. Now and then it's about to smash everyone, and whoever doesn't block is knocked out for
a moment. The coins are paid before anyone sees it go down, and if the bot restarts in the middle the post says it left."""
import asyncio
import logging
import math
import random
import time
from collections import Counter, deque
from functools import partial

import discord
from discord import app_commands
from discord.ext import commands

from cogs.drops import crowd
from cogs.heists import Buttons, call_off, film, still
from cogs.potato import moving
from core import cards, config, drawing, party_art
from core.answer import LOST

log = logging.getLogger("bosses")
EVERY = 20 * 60 * 60  # seconds between two that come by themselves
WAIT, JOIN, TIME = 10 * 60, 45, 120  # seconds it waits for the first person, then for the others, and to beat it
HEALTH = 2_500  # for each person who's in when it starts
DAMAGE, CRIT, COOLDOWN = (60, 140), 10, 2  # each hit, the percentage that does three times as much, and seconds between two of one person
GAP, WIND, OUT = (12, 18), 6, 10  # seconds between two smashes, to block one, and knocked out by one
BEST = 1_000  # extra for whoever did the most
LEFT = {"content": "**The boss left** in the middle of it, because something broke. Nobody lost any coins.", "attachments": [], "view": None}


class Call(Buttons):
    """Who's in? It's gone if nobody is, and the first one starts the clock."""

    def __init__(self, boss: party_art.Boss):
        super().__init__(WAIT)
        self.boss, self.people, self.first = boss, {}, asyncio.Event()

    def words(self) -> str:
        what = f"## {self.boss.name} {self.boss.line}!\n"
        if not self.people:
            return f"{what}Fight it together. Every point of damage is a coin, if you beat it. It leaves <t:{int(self.ends)}:R>."
        return f"{what}The fight starts <t:{int(self.ends)}:R>.\nIn: {crowd(list(self.people))}"

    @discord.ui.button(label="I'm in", emoji="👊", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, _):
        if interaction.user.id in self.people or self.done.is_set():
            return await interaction.response.send_message("Get ready, it starts in a moment.", ephemeral=True)
        self.people[interaction.user.id] = interaction.user
        if not self.first.is_set():
            self.ends = time.time() + JOIN
            self.first.set()
        await self.answer(interaction, lambda: {"content": self.words()})


class Fight(Buttons):
    """Anyone can still join in by hitting it."""

    def __init__(self, boss: party_art.Boss, people: dict[int, discord.Member]):
        super().__init__(TIME)
        self.boss, self.people = boss, people
        self.health = self.most = HEALTH * len(people)
        self.damage = Counter()
        self.part, self.idle = set(people), set(people)  # whose part of the health is in there, and who of them did nothing since the last smash
        self.ready, self.out = {}, {}  # when each person can hit again, and is back on their feet
        self.raging, self.blocks, self.strong = False, set(), set()  # strong: blocked the last one, so the next hit counts double
        self.news = deque(maxlen=3)

    def words(self) -> str:
        full = math.ceil(10 * self.health / self.most)
        bar = f"{'🟥' * full}{'⬛' * (10 - full)} **{self.health:,}** left"
        if self.raging:
            blocks = f"Blocking: {crowd(list(self.blocks))}" if self.blocks else "Nobody is blocking yet."
            return f"## 🛡️ Block, it's going to smash!\n{bar}\n{blocks}"
        lines = [f"## Hit {self.boss.name}!", bar, f"It gets away <t:{int(self.ends)}:R>.", *self.news]
        if down := [u for u, until in self.out.items() if until > time.time()]:
            lines.append(f"💫 Knocked out: {crowd(down, 10)}. Back <t:{math.ceil(max(self.out.values()))}:R>.")
        return "\n".join(lines)

    async def over(self, seconds: float) -> bool:
        """Wait, or until it's down."""
        try:
            await asyncio.wait_for(self.done.wait(), seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def put(self, show, name: str) -> None:
        """The newest words with another animation. A press that comes in meanwhile waits for it."""
        async with self.editing:
            if not self.gone:
                await film(show, content=self.words(), attachments=moving(name), view=self)

    def smash(self) -> None:
        """Whoever didn't block is knocked out, and whoever did hits harder. Who did nothing since the last one isn't really there,
        so the others don't have to do what's left of their part."""
        self.idle -= self.blocks
        less = min(sum(max(0, HEALTH - self.damage[u]) for u in self.idle), self.most - HEALTH, self.health - 1)
        self.health, self.most = self.health - less, self.most - less
        hurt = [u for u in self.people if u not in self.blocks]
        self.out = dict.fromkeys(hurt, time.time() + OUT)
        self.strong |= self.blocks
        if self.blocks:
            self.news.append(f"🛡️ {crowd(list(self.blocks), 10)} blocked it. Your next hit counts double!")
        if less:
            self.news.append(f"😴 {crowd(list(self.idle), 10)} fell asleep, so it lost **{less:,}** health.")
        self.part -= self.idle
        self.raging, self.blocks, self.idle = False, set(), set(self.part)

    @discord.ui.button(label="Hit", emoji="👊", style=discord.ButtonStyle.danger)
    async def hit(self, interaction: discord.Interaction, _):
        user, now = interaction.user.id, time.time()
        if self.done.is_set() or now < max(self.ready.get(user, 0), self.out.get(user, 0)) or user in self.blocks:
            return await interaction.response.defer()  # people press fast, so don't tell them every time
        self.people[user], self.ready[user] = interaction.user, now + COOLDOWN
        lucky, double = random.randrange(100) < CRIT, user in self.strong
        damage = min(random.randint(*DAMAGE) * (3 if lucky else 1) * (2 if double else 1), self.health)
        self.strong.discard(user)
        self.health -= damage
        self.damage[user] += damage
        self.idle.discard(user)
        self.news.append(f"{'💥' if lucky or double else '👊'} <@{user}> hit it for **{damage:,}**{', critical!' if lucky else ', double!' if double else ''}")
        if not self.health:
            self.done.set()
        await self.answer(interaction, lambda: {"content": self.words()})

    @discord.ui.button(label="Block", emoji="🛡️", style=discord.ButtonStyle.primary)
    async def block(self, interaction: discord.Interaction, _):
        user = interaction.user.id
        if not self.raging and not self.done.is_set():
            late = time.time() < self.out.get(user, 0)  # the next picture takes a moment to show up
            return await interaction.response.send_message(
                "Too late, it already smashed." if late else "Not yet. Block when it's going to smash.", ephemeral=True)
        if self.done.is_set() or user in self.blocks or time.time() < self.out.get(user, 0):
            return await interaction.response.defer()
        self.people[user] = interaction.user
        self.blocks.add(user)
        await self.answer(interaction, lambda: {"content": self.words()})


class Bosses(commands.Cog):
    """Boss fights"""

    def __init__(self, bot):
        self.bot = bot
        self.fight = None  # the one that's going on. Only one at a time
        self.post, self.call = None, None

    @commands.Cog.listener()
    async def on_ready(self):
        """Tell the people whose fight stopped with the bot."""
        if not self.fight:
            await call_off(self.bot, "boss", LEFT)

    def deleted(self, message_ids: set[int]) -> None:
        """Someone removed the post, so don't wait for anyone to press its button."""
        if self.post in message_ids:
            self.call.done.set()
            self.call.first.set()

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        self.deleted({payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        self.deleted(payload.message_ids)

    async def due(self) -> bool:
        return not self.fight and time.time() > (await self.bot.db.get("last_boss", {"at": 0}))["at"] + EVERY

    async def arrive(self, channel) -> bool:
        """False if there's one already."""
        if self.fight:
            return False
        self.fight = True  # nobody else can, from here on
        try:
            before = (await self.bot.db.get("last_boss", {})).get("who")
            who = random.choice([one for one in party_art.BOSSES if one != before])
            call = Call(party_art.BOSSES[who])
            post = await channel.send(call.words(), files=moving(f"{who}-arrive"), view=call)
            self.post, self.call = post.id, call
            await self.bot.db.set("last_boss", {"at": time.time(), "who": who})
            await self.bot.db.set("boss", [channel.id, post.id])  # so a restart can say it left
        except BaseException:
            self.fight = None
            raise
        self.fight = asyncio.create_task(self.run(post, who, call))
        return True

    async def run(self, post: discord.Message, who: str, call: Call) -> None:
        show, self.end = post.edit, LEFT
        try:
            try:
                await asyncio.wait_for(call.first.wait(), WAIT)
            except asyncio.TimeoutError:
                call.stop()
                return await post.delete()
            await call.decided()
            await call.close(partial(film, show))
            await self.battle(show, who, call.people)
        except discord.NotFound:
            log.info("The boss was deleted")
        except Exception:
            log.exception("Boss fight broke off")
            try:
                await show(**self.end)
            except LOST as e:
                log.warning("Broken off fight not updated: %s", e)
        finally:
            self.fight = None
            await self.bot.db.run("DELETE FROM settings WHERE key = 'boss'")

    async def battle(self, show, who: str, people: dict[int, discord.Member]) -> None:
        boss, fight = party_art.BOSSES[who], Fight(party_art.BOSSES[who], people)
        await fight.put(show, f"{who}-fight")
        fight.ends = time.time() + TIME
        while (left := fight.ends - time.time()) > 0 and not await fight.over(min(random.uniform(*GAP), left)):
            if fight.ends - time.time() < WIND:
                continue  # no time for another one
            fight.raging = True
            await fight.put(show, f"{who}-rage")
            if await fight.over(WIND):
                break
            fight.smash()
            await fight.put(show, f"{who}-fight")
        fight.done.set()
        asyncio.get_running_loop().call_later(30, fight.stop)  # a late press still gets an answer
        if fight.health:
            over = f"**{boss.name} got away** with {fight.health:,} health left, so nobody gets anything. Hit harder next time!"
            self.end = {"content": over, "attachments": [], "view": None}
            return await fight.close(show, content=over, attachments=moving(f"{who}-away"))
        ranked = fight.damage.most_common()
        coins = dict(ranked)
        coins[ranked[0][0]] += BEST
        await self.bot.db.pay(coins)
        lines = [f"{i}. <@{user}> got **{coins[user]:,}** {config.COIN}" for i, (user, _) in enumerate(ranked[:10], 1)]
        if len(ranked) > 10:
            lines.append(f"And {len(ranked) - 10} more got a coin for each point of damage.")
        over = "\n".join([f"**{boss.name} is down!** <@{ranked[0][0]}> hit it the hardest and got {BEST:,} extra.", *lines])
        self.end = {"content": over, "attachments": [], "view": None}
        await self.bot.db.set("boss", [*await self.bot.db.get("boss"), over])  # for if the bot restarts right now
        best = [people[user] for user, _ in ranked[:3]]
        photos = asyncio.ensure_future(self.bot.get_cog("Economy").photos(best))
        await fight.close(partial(film, show), content=f"## {boss.name} is down!", attachments=moving(f"{who}-down"))
        top = [(photo, cards.printable(m.display_name, m.name), coins[m.id]) for photo, m in zip(await photos, best)]
        _, picture = await asyncio.gather(
            asyncio.sleep(party_art.SECONDS["down"]), drawing.draw(partial(party_art.beaten, who, top)))
        await show(content=over, attachments=still(picture), view=None)

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def boss(self, ctx):
        """Bring a boss to this channel for everyone to fight."""
        await ctx.defer(ephemeral=True)
        if not await self.arrive(ctx.channel):
            raise commands.BadArgument("There's already a boss. Beat that one first.")
        await ctx.send("Here it comes.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Bosses(bot))
