"""The lottery: tickets cost coins, and every Sunday evening one of them wins the whole pot."""
import asyncio
import io
import logging
import time
from functools import partial

import discord
from discord.ext import commands, tasks

from cogs.games import short, stage
from core import cards, config, drawing, lookup, lottery_art
from core.answer import LOST, Press

log = logging.getLogger("lottery")
PRICE, MOST = 500, 20  # what a ticket costs, and how many one person can have
START = 10_000  # what's in the pot before anyone buys one
LEAST = 3  # with fewer people there's no draw, and the tickets stay for the next one
WEEK, FIRST = 7 * 86400, 4 * 86400 + 3600  # every Monday at 01:00 UTC, which is Sunday evening in America
MERGE = 5  # seconds to wait for more tickets before the pot is drawn again
TRIES = 5
PICTURE = "lottery.jpg"


def next_draw(now: float) -> int:
    return int(now + WEEK - (now - FIRST) % WEEK)


def many(count: int, what: str = "ticket") -> str:
    return f"{count:,} {what}{'' if count == 1 else 's'}"


class Buy(discord.ui.View):
    """Under the pot and under the last winner. Always for the next draw, also after a restart."""

    def __init__(self):
        super().__init__(timeout=None)
        for count in (1, 5, MOST):
            button = discord.ui.Button(
                label=f"Buy {count}", emoji=None if self.children else "🎟️", custom_id=f"lottery:{count}",
                style=discord.ButtonStyle.secondary if self.children else discord.ButtonStyle.success)
            button.callback = partial(self.buy, count)
            self.add_item(button)

    async def buy(self, count: int, interaction: discord.Interaction):
        await interaction.client.get_cog("Lottery").buy(Press(interaction, says=True), count)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Lottery(commands.Cog):
    """Lottery"""

    def __init__(self, bot):
        self.bot = bot
        self.old: set[int] = set()  # posts whose pot is about to be drawn again
        self.tries = 0  # more than that while a draw is being shown

    async def cog_load(self):
        self.bot.add_view(Buy())
        self.check.start()

    async def cog_unload(self):
        self.check.cancel()

    def ahead(self) -> list:
        return [lottery_art.tumble]

    async def state(self) -> dict:
        """When the next draw is, who won the last one, and if people were told."""
        state = await self.bot.db.get("lottery")
        if not state:
            state = {"draw": next_draw(time.time()), "last": None, "told": True}
            await self.bot.db.set("lottery", state)
        return state

    def here(self) -> set[int]:
        """Everyone who can win. Whoever left can't."""
        return {m.id for m in self.bot.home.members if not m.bot}

    # --- tickets ---
    async def pot(self) -> dict:
        """The post: what's in the pot, and when it's drawn."""
        state, (sold, can, people) = await self.state(), await self.bot.db.tickets(self.here())
        text = f"🎟️ The draw is <t:{state['draw']}:R>, on <t:{state['draw']}:f>."
        if people < LEAST:
            text += f" It needs at least {LEAST} people, or it waits another week."
        if state["last"] and state["told"] and not self.tries:  # or people read it here while the draw is still moving
            last = f"<@{state['last']['user']}>"
            text += f"\nLast winner: {lookup.names(self.bot.home, last)} with **{state['last']['coins']:,}** {config.COIN}"
        line = f"{many(can)} from {people:,} {'person' if people == 1 else 'people'}" if people else "No tickets sold yet"
        picture = await drawing.draw(partial(lottery_art.pot, START + sold * PRICE, line, f"{PRICE:,} each, {MOST} at most"))
        return {"content": text, "file": discord.File(io.BytesIO(picture), PICTURE)}

    async def buy(self, press: Press, count: int) -> None:
        user, db = press.interaction.user, self.bot.db
        bought, have = await db.buy_tickets(user.id, count, PRICE, MOST)
        draw, (_, can, _) = (await self.state())["draw"], await db.tickets(self.here())
        if bought:
            chance = have * 100 / max(can, have)
            for _ in range(2):  # they've paid, so if the connection drops, try again
                try:
                    await press.say(
                        f"You bought {many(bought)} for **{bought * PRICE:,}** {config.COIN}. You have **{have} of {MOST}** for the draw "
                        f"<t:{draw}:R>. Right now your chance is {f'{chance:.0f}%' if chance >= 1 else 'less than 1%'}.")
                    break
                except LOST as e:
                    log.warning("Someone wasn't told about their tickets: %s", e)
        elif have >= MOST:
            return await press.say(f"You have all {MOST} tickets already. The draw is <t:{draw}:R>.")
        else:
            count = min(count, MOST - have)
            return await press.say(await short(db, user.id, f"{many(count)} cost{'s' if count == 1 else ''} {count * PRICE:,}."))
        post = press.interaction.message
        if post.attachments and post.attachments[0].filename == PICTURE:
            await self.refresh(post)

    async def refresh(self, post: discord.Message) -> None:
        """Show the new pot. Everyone who buys in the same few seconds is on one picture, because drawing takes the host a while."""
        if post.id in self.old:
            return
        self.old.add(post.id)
        await asyncio.sleep(MERGE)
        self.old.discard(post.id)  # whoever buys from now on gets another one
        what = await self.pot()
        try:
            await post.edit(content=what["content"], attachments=[what["file"]], allowed_mentions=discord.AllowedMentions.none())
        except LOST as e:
            log.info("Pot not updated: %s", e)

    @commands.hybrid_command()
    @commands.cooldown(1, 5, commands.BucketType.user)
    async def lottery(self, ctx):
        """See the pot and buy tickets. One of them wins it all every Sunday."""
        await ctx.defer()
        await ctx.send(**await self.pot(), view=Buy(), allowed_mentions=discord.AllowedMentions.none())

    # --- the draw ---
    @tasks.loop(seconds=20)
    async def check(self):
        guild = self.bot.home
        if not guild or guild.unavailable or not guild.member_count or len(guild.members) < guild.member_count * .9:
            return  # the member list isn't there yet, so everyone would look like they left
        try:
            if await self.bot.db.get("lockdown") is None:
                await self.turn(guild)
        except Exception:
            log.exception("Lottery not drawn or not shown")

    @check.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def turn(self, guild: discord.Guild) -> None:
        state, now = await self.state(), time.time()
        channel = lookup.channel(guild, "general")
        if state["draw"] <= now:
            state = await self.bot.db.draw_lottery(self.here(), PRICE, START, LEAST, next_draw(now))
            *_, people = await self.bot.db.tickets(self.here())
            if people and channel:  # too few
                await channel.send(
                    f"🎟️ Only {people:,} {'person' if people == 1 else 'people'} here had lottery tickets, and a draw needs {LEAST}. "
                    f"They all still count for the next one: <t:{state['draw']}:f>.", view=Buy())
        if not state["told"]:
            self.tries += 1
            if channel and self.tries <= TRIES and (winner := guild.get_member(state["last"]["user"])):
                return await self.tell(channel, winner, state)
            log.error("Nobody was told who won the lottery: %s", state["last"])  # /lottery still says it, and they have the coins
            await self.told(state)
        self.tries = 0

    async def told(self, state: dict) -> None:
        await self.bot.db.set("lottery", {**state, "told": True})

    async def tell(self, channel, winner: discord.Member, state: dict) -> None:
        """Show the draw. They already have the coins."""
        async def show(**what):
            nonlocal sent
            first, sent = not sent, await post(**what)
            if first:  # from here on it can't come twice, not even if the bot stops
                await self.told(state)
            return sent

        post, sent, last = stage(channel.send), None, state["last"]
        others = [m for u in last["others"] if (m := channel.guild.get_member(u))]
        avatar, *faces = await self.bot.get_cog("Economy").photos([winner, *others])
        what = (avatar, faces, cards.printable(winner.display_name, winner.name), last["coins"],
                f"with {last['had']} of {many(last['sold'])}")
        if await self.bot.get_cog("Games").reveal(
            show, partial(lottery_art.draw, *what), partial(lottery_art.drawn, *what),
            f"🎟️ {winner.mention} won the lottery and takes the whole pot: **{last['coins']:,}** {config.COIN}\n"
            f"The next draw is <t:{state['draw']}:f>. Tickets are {PRICE:,} each.", says="🎟️ **It's time for the lottery draw!**",
        ):
            await sent.edit(view=Buy())
            await channel.send(f"🎉 Congratulations, {winner.mention}!")  # changing a post doesn't tell them


async def setup(bot):
    await bot.add_cog(Lottery(bot))
