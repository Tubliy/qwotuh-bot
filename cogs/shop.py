"""The Q Coin shop: a picture with buttons under it. Prices and texts live here, and the pictures are drawn from them."""
import asyncio
import io
import logging
import re
import time
import unicodedata
from contextlib import asynccontextmanager
from functools import partial
from typing import NamedTuple

import discord
from discord import app_commands, ui
from discord.ext import commands, tasks
from PIL import Image, ImageOps

from cogs.games import BOX_PRICE, box_odds, stage
from cogs.moderation import Moderation
from cogs.shows import WORDS
from cogs.welcome import kept_roles
from core import cards, config, drawing, lookup, shop_art
from core.answer import Press
from core.blueprint import ROLES
from core.live import IDLE

log = logging.getLogger("shop")
DAYS = 30  # how long a role or an emoji lasts
BOOST_HOURS, HYPE_HOURS, PARTY_HOURS = 24, 24, 1
ROLE_LIMIT = 240  # Discord allows 250, and staff need some room
REASON = "Bought with Q Coins"


class Item(NamedTuple):
    name: str
    price: int
    note: str  # under the name in the picture
    ask: str = ""  # what the buyer types, for things qwotuh does on stream
    hint: str = ""


ITEMS = {
    # Three to a row, in the picture and as buttons. Names and order are picked so three buttons fit next to each other on a phone.
    "color": Item("Name color", 10_000, "Yours to keep"),
    "emoji": Item("Own emoji", 30_000, f"For {DAYS} days"),
    "style": Item("Card style", 15_000, "For your /rank card"),
    "role": Item("Own role", 25_000, f"For {DAYS} days"),
    "boost": Item("Double XP", 10_000, f"For {BOOST_HOURS} hours"),
    "save": Item("Streak save", 15_000, "Miss a stream, keep it"),
    "party": Item("Coin party", 50_000, "Double coins for all"),
    "rain": Item("Coin rain", 20_000, "Others share them"),
    "pie": Item("Pie attack", 2_000, "Right in the face"),
    "box": Item("Mystery box", BOX_PRICE, "Up to 50,000 inside"),
    "fireworks": Item("Fireworks", 10_000, "With your own words"),
    "hype": Item("Hype bot", 8_000, f"A fan for {HYPE_HOURS} hours"),
    "shoutout": Item("Shoutout", 20_000, "He reads it out", "Your message"),
    "song": Item("Pick a song", 15_000, "He plays it live", "Song and artist"),
    "look": Item("Pick his filter", 15_000, "For 10 minutes", "Which filter or effect"),
    "dare": Item("Dare him", 40_000, "He does it live", "Your dare", "Nothing dangerous or against TikTok's rules. Those get refunded."),
    "game": Item("Pick the game", 50_000, "He plays it next", "Which game"),
    "play": Item("Play with him", 75_000, "One round, live", "Which game, and your name in it"),
}
PRESTIGE_PRICE = 50_000  # times the rank, so Master Prestige is ten times this
TABS = {  # what the button says, and the color around the cards
    "you": ("For you", (168, 85, 247)), "fun": ("Fun", (14, 165, 233)), "stream": ("Live", (244, 63, 148)),
    "prestige": ("Prestige", (250, 190, 30)),
}
SHELF = {  # six to a page
    "you": ["color", "emoji", "style", "role", "boost", "save"], "fun": ["party", "rain", "pie", "box", "fireworks", "hype"],
    "stream": [k for k, i in ITEMS.items() if i.ask],
}
EARNED = ("box", "rain")  # not for gift coins: those can't be gambled or given to others
# Until qwotuh picks what he wants to do on stream, those are off. /shopitem switches each one on.
OFF_AT_FIRST = SHELF["stream"]

COLORS = {
    "Red": 0xEF4444, "Orange": 0xF97316, "Gold": 0xFACC15, "Lime": 0xA3E635, "Green": 0x4ADE80, "Teal": 0x2DD4BF,
    "Sky": 0x38BDF8, "Blue": 0x3B82F6, "Purple": 0xA855F7, "Pink": 0xF472B6, "Rose": 0xFB7185, "White": 0xFFFFFF,
}
OFF = "off"
STAFF_NAME = re.compile(r"(?<!b)admin|moderat|staff|manager|qwotuh|\b(?:co|super|head)?(?:mods?|owners?|bots?)\d*\b")
# Letters from other alphabets that look like ours, then digits people write instead of letters.
ALIKE = str.maketrans("аеіјорсухѕһкмтвнгοανκιτερυ", "aeijopcyxshkmtbhroavkitepu")
ALIKE |= str.maketrans("ᴀʙᴄᴅᴇꜰғɢʜɪᴊᴋʟᴍɴᴏᴘʀꜱᴛᴜᴠᴡʏᴢ\u03bcıԁøđ", "abcdeffghijklmnoprstuvwyzmidod")
ALIKE |= {start + i: 97 + i for start in (0x1F150, 0x1F170) for i in range(26)}  # white letters on black
LEET = str.maketrans("013457", "oieast")


def prestige_name(n: int) -> str:
    return "Master Prestige" if n == 10 else f"Prestige {n}"


def read_color(picked: str, typed: str = "") -> int:
    """A name from the list, or a code like #7C3AED. To Discord, 0 means no color."""
    if typed := typed.strip():
        if code := re.fullmatch(r"#?([0-9a-f]{6})", typed, re.I):
            return int(code[1], 16) or 1
        raise commands.BadArgument("That color code isn't valid. Type one like #7C3AED.")
    return COLORS.get(picked, 0)


def flat(text: str) -> str:
    """Fancy letters as plain ones, without anything invisible. For checking text, never for showing it."""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if c.isprintable())


def shown(text: str) -> str:
    """What someone typed, for a post by the bot. Without links that hide where they go."""
    return discord.utils.escape_markdown(text.replace("](", "] ("))


def squash(name: str) -> str:
    return lookup.plain(name).replace("-", "")


# lookup.role finds roles by name, so a bought "Viewers" could be taken for the real one.
BOT_ROLES = {squash(name) for r in ROLES for name in (r.name, *r.aliases)}


def clean_name(guild: discord.Guild, name: str, own: discord.Role | None) -> str:
    """A name for someone's own role. Nothing that looks like staff, or like a role that already exists."""
    if re.search(r"<a?:\w+:\d+>|:[a-z_]\w+:", name, re.I):
        raise commands.BadArgument("Server emojis don't work in role names. Use a normal one.")
    letters = "".join(c for c in unicodedata.normalize("NFKD", flat(name)) if unicodedata.category(c) not in ("Mn", "Me"))
    plain = lookup.plain(letters.lower().translate(ALIKE))
    taken = BOT_ROLES | {squash(r.name) for r in guild.roles if r != own}
    staff = any(STAFF_NAME.search(p) or STAFF_NAME.fullmatch(p.replace("-", "")) for p in (plain, plain.translate(LEET)))
    # Also as lookup.role reads it, which skips letters like ² and é instead of turning them into plain ones.
    if not flat(name).strip() or staff or squash(name) in BOT_ROLES or plain and squash(plain) in taken:
        raise commands.BadArgument("That name is taken or looks like a staff role. Pick another one.")
    # Kept as typed. The two exceptions hold joined emojis and some flags together.
    return " ".join("".join(
        c for c in name if c.isprintable() or c.isspace() or c == "‍" or "\U000e0020" <= c <= "\U000e007f").split())


def small_picture(data: bytes, size: int = 128) -> bytes:
    """Any picture as a small PNG. Discord takes one of 128 as an emoji."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            # Progressive ones can't be opened small. One made of thousands of layers would keep the bot busy for minutes
            heavy = "progressive" in im.info and (im.width * im.height > 13_000_000 or data.count(b"\xff\xda") > 100)
            im.draft("RGB", (256, 256))  # a phone photo is opened small right away
            if heavy or im.width * im.height > 2048 * 2048:
                raise commands.BadArgument("That picture is too big. Send a smaller one.")
            ImageOps.exif_transpose(im, in_place=True)  # a copy would need the memory twice
            if im.mode != "RGB":
                im = im.convert("RGBA")
            im.thumbnail((size, size), Image.LANCZOS)
            im = im.convert("RGBA")
            out = io.BytesIO()
            im.save(out, "PNG", optimize=True)
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise commands.BadArgument("I can't open that picture. Send a PNG or JPG.") from None


def theirs(interaction: discord.Interaction) -> bool:
    """If this shop was opened by whoever just pressed a button on it."""
    made_by = interaction.message.interaction_metadata
    return interaction.message.flags.ephemeral or bool(made_by and made_by.user.id == interaction.user.id)


class ShopButton(ui.DynamicItem[ui.Button], template=r"shop:(?P<what>tab|buy):(?P<key>\w+)"):
    """Works after a restart too, because all it needs is in its id."""

    def __init__(self, what: str, key: str, **look):
        super().__init__(ui.Button(custom_id=f"shop:{what}:{key}", **look))
        self.what, self.key = what, key

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["what"], match["key"])

    async def callback(self, interaction: discord.Interaction):
        shop = interaction.client.get_cog("Shop")
        try:
            await (shop.turn_to if self.what == "tab" else shop.pick)(interaction, self.key)
        except Exception as e:
            await interaction.client.on_slash_error(interaction, e)


class Form(ui.Modal):
    """Asks what's needed, then buys. `buy` gets the answers in the order of the questions."""

    def __init__(self, shop, key: str, buy, *questions: ui.Label):
        super().__init__(title=f"{ITEMS[key].name} for {ITEMS[key].price:,}", timeout=900)
        self.shop, self.key, self.buy = shop, key, buy
        for question in questions:
            self.add_item(question)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        fields = [question.component for question in self.children]
        answers = [f.value if isinstance(f, ui.TextInput) else next(iter(f.values), "") for f in fields]
        await self.shop.sell(interaction, self.key, partial(self.buy, interaction.user, *answers))

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await interaction.client.on_slash_error(interaction, error)


class Sure(ui.View):
    """One more press before the coins are gone. Nobody else sees it."""

    def __init__(self, label: str, action):
        super().__init__(timeout=120)
        self.action = action
        self.yes.label = label

    @ui.button(style=discord.ButtonStyle.success)
    async def yes(self, interaction: discord.Interaction, _):
        if self.is_finished():
            return  # two quick clicks
        self.stop()
        await interaction.response.edit_message(content="One moment…", view=None)
        try:
            await self.action(interaction)
        finally:
            await interaction.delete_original_response()

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class Looks(ui.View):
    """Try a card style on before buying it. Nobody else sees it."""

    def __init__(self, shop, opened: discord.Interaction, owned: dict[str, bool]):
        super().__init__(timeout=600)
        self.shop, self.opened, self.owned = shop, opened, owned
        self.style = None
        self.turning = asyncio.Lock()  # one after the other, so the last one they picked is what stays
        self.pick.options = [discord.SelectOption(label="The normal one", value=OFF), *(
            discord.SelectOption(label=name, value=key, description="You have it" if key in owned else None) for key, (name, _) in cards.STYLES.items())]
        self.remove_item(self.take)

    def says(self) -> str:
        if self.style is None:
            return f"Pick one to see your own card in it. Each is {ITEMS['style'].price:,}, and yours to keep."
        return "This is how it looks on you."

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.opened.is_expired():
            return True
        await interaction.response.send_message("That took too long. Open the card styles again from the shop.", ephemeral=True)
        return False

    @ui.select(placeholder="Pick one")
    async def pick(self, interaction: discord.Interaction, picked: ui.Select):
        press = Press(interaction)
        async with self.turning:
            if self.is_finished():
                return
            style = "" if picked.values[0] == OFF else picked.values[0]
            card = await self.shop.bot.get_cog("Economy").card(interaction.user, style)
            if self.is_finished():
                return  # they took the one before this
            self.style = style
            for option in picked.options:
                option.default = option.value == picked.values[0]
            self.take.label = "Use it" if not style or style in self.owned else f"Buy it for {ITEMS['style'].price:,}"
            self.take.custom_id = f"take:{style}"  # the old button can still be pressed until the new one is there, and it's for the old style
            if self.take not in self.children:
                self.add_item(self.take)
            await press.change(content=self.says(), attachments=[card], view=self)

    @ui.button(style=discord.ButtonStyle.success)
    async def take(self, interaction: discord.Interaction, _):
        if self.is_finished():
            return  # two quick clicks
        self.stop()
        style = interaction.data["custom_id"].removeprefix("take:")
        await interaction.response.edit_message(content="One moment…", attachments=[], view=None)
        try:
            await self.shop.sell(self.opened, "style", partial(self.shop.buy_style, interaction.user, style))
        finally:
            await interaction.delete_original_response()

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)


class OrderButtons(ui.View):
    """Under every order in the mod log."""

    def __init__(self, done: str = "Done"):
        super().__init__(timeout=None)
        self.done.label = done

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.permissions.moderate_members:
            return True
        await interaction.response.send_message("Only mods can do that.", ephemeral=True)
        return False

    async def finish(self, interaction: discord.Interaction, refund: bool) -> None:
        await interaction.response.defer()
        if not await interaction.client.get_cog("Shop").close_order(interaction.message.id, refund, interaction.message):
            return await interaction.followup.send("Someone already did this one.", ephemeral=True)
        embed = interaction.message.embeds[0]
        embed.color = 0x4B5563 if refund else config.GREEN
        embed.set_footer(text=f"{'Refunded' if refund else 'Done'}, marked by {interaction.user.display_name}")
        await interaction.edit_original_response(embed=embed, view=None)

    async def on_error(self, interaction: discord.Interaction, error: Exception, _):
        await interaction.client.on_slash_error(interaction, error)

    @ui.button(label="Done", style=discord.ButtonStyle.success, custom_id="order:done")
    async def done(self, interaction: discord.Interaction, _):
        await self.finish(interaction, refund=False)

    @ui.button(label="Refund", style=discord.ButtonStyle.secondary, custom_id="order:refund")
    async def refund(self, interaction: discord.Interaction, _):
        await self.finish(interaction, refund=True)


class Shop(commands.Cog):
    """Shop"""

    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()  # one purchase at a time, so roles and records can't cross
        self.drawn: dict[str, tuple[list, bytes]] = {}  # each page's picture, and what was off when it was drawn

    async def cog_load(self):
        self.bot.add_view(OrderButtons())
        self.bot.add_dynamic_items(ShopButton)
        self.expire.start()

    async def cog_unload(self):
        self.expire.cancel()
        self.bot.remove_dynamic_items(ShopButton)

    @commands.Cog.listener()
    async def on_ready(self):
        for tab in TABS:  # so nobody has to wait for them
            await self.picture(tab)

    def ahead(self) -> list:
        return [cards.looks]

    async def off(self) -> list[str]:
        """What can't be bought right now."""
        return await self.bot.db.get("shop_off", OFF_AT_FIRST)

    # --- the pages ---
    async def tabs(self, opened: str | None = None) -> list[ShopButton]:
        """A button for each page that has something on it."""
        off = await self.off()
        return [
            ShopButton("tab", key, label=label, row=0,
                       style=discord.ButtonStyle.primary if opened in (key, None) else discord.ButtonStyle.secondary)
            for key, (label, _) in TABS.items() if key == "prestige" or set(SHELF[key]) - set(off)
        ]

    async def picture(self, tab: str) -> discord.File:
        off = await self.off()
        if tab not in self.drawn or self.drawn[tab][0] != off:
            if tab == "prestige":
                cards = [{
                    "picture": f"roles/{'master' if n == 10 else f'prestige-{n}'}.png",
                    "name": "Master" if n == 10 else f"Prestige {n}", "note": "", "price": f"{PRESTIGE_PRICE * n // 1000}K", "on": True,
                } for n in range(1, 11)]
            else:
                cards = [{
                    "picture": f"shop/{key}.png", "name": ITEMS[key].name, "note": ITEMS[key].note, "on": key not in off,
                    "price": "Not right now" if key in off else f"{ITEMS[key].price:,}",
                } for key in SHELF[tab]]
            page = await drawing.draw(partial(shop_art.page, cards, 5 if tab == "prestige" else 3, TABS[tab][1]))
            self.drawn[tab] = off, page
        return discord.File(io.BytesIO(self.drawn[tab][1]), "shop.jpg")

    def next_rank(self, member: discord.Member) -> int:
        """The first prestige they don't have, 11 if that's none."""
        owned = {lookup.plain(r.name) for r in member.roles}
        return next((n for n in range(1, 11) if lookup.plain(prestige_name(n)) not in owned), 11)

    async def counter(self, member: discord.Member, tab: str) -> dict:
        """What's around the picture: the balance, and the buttons that fit this page."""
        off, view = await self.off(), ui.View(timeout=None)
        for button in await self.tabs(tab):
            view.add_item(button)
        if tab == "prestige":
            n = self.next_rank(member)
            label = f"Buy {prestige_name(n)} for {PRESTIGE_PRICE * n:,}" if n < 11 else "You have every rank"
            view.add_item(ShopButton("buy", "prestige", label=label, style=discord.ButtonStyle.success, row=1, disabled=n > 10))
        for i, key in enumerate(SHELF.get(tab, ())):
            view.add_item(ShopButton(
                "buy", key, label=ITEMS[key].name, style=discord.ButtonStyle.success, row=1 + i // 3, disabled=key in off))
        return {"content": f"You have **{await self.bot.db.coins(member.id):,}** {config.COIN}. Tap what you want.", "view": view}

    async def panel(self) -> dict:
        """For the shop channel. It belongs to nobody, so every button opens a shop only that person sees."""
        view = ui.View(timeout=None)
        for button in await self.tabs():
            view.add_item(button)
        return {"view": view, "file": await self.picture("prestige"), "content": (
            "**Tap a button to open the shop.**\nYou earn Q Coins by chatting here and on the TikTok live, with `/daily`, "
            "and with gifts on the live. Run `/link` once so the live counts too.")}

    async def turn_to(self, interaction: discord.Interaction, tab: str) -> None:
        mine = theirs(interaction)
        press = Press(interaction, says=not mine)
        page, picture = await self.counter(interaction.user, tab), await self.picture(tab)
        if mine:
            await press.change(**page, attachments=[picture])
        else:
            await press.say(**page, file=picture)

    # --- buying ---
    async def pick(self, interaction: discord.Interaction, key: str) -> None:
        """Someone pressed an item. Ask what's missing, or if they're sure."""
        member, rank = interaction.user, self.next_rank(interaction.user)
        if key == "prestige" and rank > 10:
            raise commands.BadArgument("You have every rank.")
        name, price = (prestige_name(rank), PRESTIGE_PRICE * rank) if key == "prestige" else ITEMS[key][:2]
        earned = key in EARNED
        have = (await self.bot.db.user(member.id))["coins" if earned else "total"]
        # Anyone can try the styles on. Switching a color off, or on again, is free.
        if have < price and key != "style" and not (key == "color" and await self.perk(member.id, "color")):
            raise commands.BadArgument(
                f"{name} costs {price:,} and you have {have:,}{' earned coins. Gift coins do not work for this one' if earned else ''}.")
        if form := self.form(key):
            return await interaction.response.send_modal(form)
        await interaction.response.defer()
        if key == "style":
            looks = Looks(self, interaction, await self.bot.db.styles(member.id))
            picture = discord.File(io.BytesIO(await drawing.draw(cards.looks)), "styles.jpg")
            return await interaction.followup.send(looks.says(), file=picture, view=looks, ephemeral=True)
        question = {
            "prestige": f"Buy **{name}**?", "boost": f"Earn twice the XP for {BOOST_HOURS} hours?",
            "party": f"Give everyone double coins for {PARTY_HOURS} hour?", "box": f"Open a mystery box? What can be inside:\n{box_odds()}",
            "save": "Buy a streak save? If you miss one of his streams, it keeps your stream streak going. "
                    "It also works for the last one you missed, if you haven't been back since.",
            "rain": f"Drop {price:,} coins in general? Everyone else who presses the button gets a share. If nobody does, you get them back.",
            "hype": f"Get a fan? The bot reacts to your messages for {HYPE_HOURS} hours.",
        }[key]

        async def action(sure: discord.Interaction):
            if key == "box":  # shown to everyone, unless the shop itself is private
                private = interaction.message.flags.ephemeral
                await self.bot.get_cog("Games").open_box(member, stage(partial(sure.followup.send, wait=True, ephemeral=private)))
                return await self.refresh(interaction)
            buy = {"prestige": partial(self.buy_prestige, member, rank), "boost": partial(self.buy_boost, member),
                   "party": partial(self.buy_party, member), "save": partial(self.buy_save, member), "hype": partial(self.buy_hype, member),
                   "rain": partial(self.bot.get_cog("Shows").rain, member, price)}[key]
            await self.sell(interaction, key, buy)
        await interaction.followup.send(question, view=Sure(f"Yes, for {price:,}", action), ephemeral=True)

    def form(self, key: str) -> Form | None:
        def line(label, hint=None, **what):
            return ui.Label(text=label, description=hint, component=ui.TextInput(**what))

        def colors(*more):
            options = [discord.SelectOption(label=name) for name in COLORS] + list(more)
            return ui.Label(text="Color", component=ui.Select(options=options, required=False, placeholder="Pick one"))
        code = line("Or your own color code", "Like #7C3AED", required=False, max_length=7)
        if key == "color":
            off = discord.SelectOption(label="Switch my color off", value=OFF, description="Picking the same one again later is free")
            return Form(self, key, self.buy_color, colors(off), code)
        if key == "role":
            return Form(
                self, key, self.buy_role, line("Name", max_length=30), colors(), code,
                line("Icon", "One emoji, shown next to your name", required=False, max_length=8))
        if key == "emoji":
            return Form(
                self, key, self.buy_emoji, line("Name", "Letters, numbers and _", min_length=2, max_length=32),
                ui.Label(text="Picture", description="A still PNG or JPG. Square works best. A mod checks it first.", component=ui.FileUpload()))
        shows = self.bot.get_cog("Shows")
        if key == "pie":
            return Form(self, key, lambda member, target: shows.pie(member, ITEMS[key].price, target), ui.Label(
                text="Who gets it?", description="One in ten slips and lands on you", component=ui.UserSelect(placeholder="Pick someone", required=True)))
        if key == "fireworks":
            return Form(self, key, lambda member, words: shows.fireworks(member, ITEMS[key].price, words), line(
                "What it says", "Leave it empty for your name", required=False, max_length=WORDS))
        if key in SHELF["stream"]:
            item = ITEMS[key]
            return Form(self, key, partial(self.order, key=key), line(item.ask, item.hint or None, min_length=2, max_length=200))
        return None

    async def check_open(self, key: str) -> None:
        if key in await self.off():
            raise commands.BadArgument("The shop doesn't have that right now.")

    async def sell(self, interaction: discord.Interaction, key: str, buy) -> None:
        """buy returns what to tell them. Shows also return the rest of the show, for once that's done."""
        async with self.lock:
            await self.check_open(key)
            sold = await buy()
        text, after = sold if isinstance(sold, tuple) else (sold, None)
        try:
            await interaction.followup.send(text, ephemeral=True)
            await self.refresh(interaction, next((tab for tab, keys in SHELF.items() if key in keys), "prestige"))
        finally:
            if after:
                await after()

    async def refresh(self, interaction: discord.Interaction, tab: str | None = None) -> None:
        """The balance changed, and maybe the next rank. Without a tab, whatever page is open stays open."""
        if not theirs(interaction):
            return
        try:
            # Asked for now, because a button press only knows the roles from before it.
            member = await interaction.user.guild.fetch_member(interaction.user.id)
            page = await self.counter(member, tab or "you")
            if tab:
                await interaction.edit_original_response(**page, attachments=[await self.picture(tab)])
            else:
                await interaction.edit_original_response(content=page["content"])
        except discord.HTTPException as e:
            log.warning("Shop page not refreshed: %s", e)  # what they bought is already theirs

    @asynccontextmanager
    async def paying(self, user_id: int, price: int):
        """Takes the coins, and gives the same kind back if what they were for doesn't work out."""
        gifted = await self.bot.db.pay(user_id, price)
        if gifted is None:
            raise commands.BadArgument(f"That costs {price:,} and you have {await self.bot.db.coins(user_id):,}.")
        try:
            yield gifted
        except BaseException:
            await self.bot.db.earn(user_id, coins=price - gifted, gifted=gifted)
            raise

    async def buy_prestige(self, member: discord.Member, rank: int) -> str:
        member = await member.guild.fetch_member(member.id)  # two open questions must not both charge for one rank
        role = lookup.role(member.guild, prestige_name(rank))
        if not role:
            raise commands.BadArgument("That prestige role isn't set up yet.")
        if self.next_rank(member) != rank:
            raise commands.BadArgument("You already have that one.")
        if role >= member.guild.me.top_role:
            raise commands.BotMissingPermissions(["manage_roles"])
        async with self.paying(member.id, PRESTIGE_PRICE * rank):
            await member.add_roles(role, reason=REASON)
        # Saved now too, so it isn't lost if they leave while the bot is off.
        await self.bot.db.set(f"roles:{member.id}", sorted({*kept_roles(member), role.name}))
        return f"You're now **{role.name}** 🎖️"

    async def longer(self, user_id: int, kind: str, hours: int) -> float:
        """Another one adds on to what they have."""
        had = await self.perk(user_id, kind)
        until = max(time.time(), had["until"] if had else 0) + hours * 3600
        await self.save(user_id, kind, 0, 0, until)
        return until

    async def add_boost(self, user_id: int) -> float:
        return await self.longer(user_id, "boost", BOOST_HOURS)

    async def buy_boost(self, member: discord.Member) -> str:
        async with self.paying(member.id, ITEMS["boost"].price):
            until = await self.add_boost(member.id)
        return f"🚀 Double XP until <t:{int(until)}:f>."

    async def buy_hype(self, member: discord.Member) -> str:
        async with self.paying(member.id, ITEMS["hype"].price):
            until = await self.longer(member.id, "hype", HYPE_HOURS)
        return f"🤖 I'm your biggest fan until <t:{int(until)}:f>."

    async def buy_save(self, member: discord.Member) -> str:
        if not await self.bot.db.one("SELECT 1 FROM tiktoks WHERE user_id = ?", member.id):
            raise commands.BadArgument("Streaks need your TikTok account. Run `/link` first.")
        if await self.perk(member.id, "save"):
            raise commands.BadArgument("You already have one. It waits until you miss a stream.")
        async with self.paying(member.id, ITEMS["save"].price):
            await self.save(member.id, "save", 0, 0, None)
        return "🧊 Your streak save is ready. It gets used when you miss a stream and come to the next one."

    async def buy_style(self, member: discord.Member, style: str) -> str:
        owned = await self.bot.db.styles(member.id)
        if owned.get(style) or not style and not any(owned.values()):
            raise commands.BadArgument("That's already your card.")
        async with self.paying(member.id, 0 if not style or style in owned else ITEMS["style"].price):
            await self.bot.db.wear(member.id, style)
        return f"Your card is now **{cards.STYLES[style][0]}**. See it with `/rank`." if style else \
            "Your card is the normal one again. Going back to one you have is free."

    async def buy_party(self, member: discord.Member) -> str:
        if await self.bot.db.get("doublecoins", False):
            raise commands.BadArgument("Double coins are already on for everyone.")
        async with self.paying(member.id, ITEMS["party"].price):
            until = max(time.time(), await self.bot.db.get("double_until", 0)) + PARTY_HOURS * 3600
            await self.bot.db.set("double_until", until)
        if channel := lookup.channel(member.guild, "general"):
            try:
                await channel.send(
                    f"🎉 {lookup.name(member)} bought a coin party! Double coins for everyone until <t:{int(until)}:t>.",
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as e:
                log.warning("Coin party not announced: %s", e)
        return f"🎉 Everyone earns double coins until <t:{int(until)}:t>."

    # --- roles and emojis ---
    async def perk(self, user_id: int, kind: str):
        return await self.bot.db.one("SELECT * FROM perks WHERE user_id = ? AND kind = ?", user_id, kind)

    async def save(self, user_id: int, kind: str, thing: int, color: int, until: float | None) -> None:
        await self.bot.db.run("INSERT OR REPLACE INTO perks VALUES (?, ?, ?, ?, ?)", user_id, kind, thing, color, until)

    @staticmethod
    def mods(guild: discord.Guild) -> discord.Role:
        """Bought roles go right under Moderator: above every rank, so a color shows, but never above someone who moderates."""
        role = lookup.role(guild, config.MOD_ROLE)
        if not role or role >= guild.me.top_role:
            raise commands.BotMissingPermissions(["manage_roles"])
        return role

    async def color_roles(self, guild: discord.Guild, color: int | None = None) -> list[discord.Role]:
        rows = await self.bot.db.all(
            "SELECT DISTINCT role_id FROM perks WHERE kind = 'color' AND (?1 IS NULL OR color = ?1)", color)
        return [role for row in rows if (role := guild.get_role(row["role_id"]))]

    async def make(self, member: discord.Member, name: str, color: int, under: discord.Role, icon: str = "") -> discord.Role:
        """Create a role, put it in its place and hand it over. All of it or nothing."""
        guild = member.guild
        if len(guild.roles) >= ROLE_LIMIT:
            raise commands.BadArgument("The server has no room for more roles. Tell a mod.")
        role = await guild.create_role(name=name, color=color, reason=REASON, **({"display_icon": icon} if icon else {}))
        try:
            # Asked for now, because right after another purchase the bot's own list can still be the old one.
            order = [r for r in sorted(await guild.fetch_roles()) if not r.is_default() and r != role]
            order.insert(order.index(under), role)
            # Every role gets a number, like in /setup: a new one starts at the bottom without moving the others up.
            await guild.edit_role_positions({r: i for i, r in enumerate(order, 1)}, reason=REASON)
            await member.add_roles(role, reason=REASON)
        except BaseException:
            await role.delete(reason="Couldn't finish it")
            raise
        return role

    async def let_go(self, guild: discord.Guild, user_id: int, role_id: int) -> None:
        """Take a bought role off someone. It's deleted when nobody else paid for it."""
        role, member = guild.get_role(role_id), guild.get_member(user_id)
        if not role:
            return
        try:
            if not await self.bot.db.one("SELECT 1 FROM perks WHERE role_id = ? AND user_id != ?", role_id, user_id):
                await role.delete(reason="Nobody has it any more")
            elif member:
                await member.remove_roles(role, reason="No longer theirs")
        except discord.NotFound:
            pass  # already gone

    async def buy_color(self, member: discord.Member, picked: str, typed: str = "") -> str:
        guild, had = member.guild, await self.perk(member.id, "color")
        if picked == OFF and not typed.strip():
            if not had:
                raise commands.BadArgument("You don't have a bought color.")
            await self.let_go(guild, member.id, had["role_id"])
            await self.save(member.id, "color", -1, had["color"], None)
            return "Your color is off. Picking the same one again is free."
        value = read_color(picked, typed)
        if not value:
            raise commands.BadArgument("Pick a color, or type a code like #7C3AED.")
        if high := [r.name for r in member.roles if r.color.value and r >= self.mods(guild)]:
            raise commands.BadArgument(f"Your {high[-1]} role sits above the shop's colors, so you wouldn't see it.")
        same = had and had["color"] == value
        if same and member.get_role(had["role_id"]):
            raise commands.BadArgument("That's already your color.")
        async with self.paying(member.id, 0 if same else ITEMS["color"].price):
            if shared := await self.color_roles(guild, value):
                role = shared[0]
                await member.add_roles(role, reason=REASON)
            else:
                role = await self.make(member, f"Color #{value:06X}", value, self.mods(guild))
            await self.save(member.id, "color", role.id, value, None)
        if had and had["role_id"] != role.id:
            await self.let_go(guild, member.id, had["role_id"])
        return f"Your name is now {role.mention}."

    async def buy_role(self, member: discord.Member, name: str, picked: str = "", typed: str = "", icon: str = "") -> str:
        """Buying it again changes it and adds another month."""
        guild, value, icon = member.guild, read_color(picked, typed), icon.strip()
        had = await self.perk(member.id, "role")
        role = guild.get_role(had["role_id"]) if had else None
        name = clean_name(guild, name, role)
        if self.bot.get_cog("Moderation").blocked(flat(name)):
            raise commands.BadArgument("You can't call it that.")
        if icon and "ROLE_ICONS" not in guild.features:
            raise commands.BadArgument("The server needs more boosts for role icons. Leave that one empty.")
        if icon and not any(ord(c) > 0x2000 for c in icon):
            raise commands.BadArgument("The icon has to be one normal emoji, like 🔥.")
        under = min([self.mods(guild), *await self.color_roles(guild)])  # a bought name color stays on top
        until = max(time.time(), had["until"] if had else 0) + DAYS * 86400
        async with self.paying(member.id, ITEMS["role"].price):
            try:
                if role:
                    look = {**({"color": value} if value else {}), **({"display_icon": icon} if icon else {})}
                    await role.edit(name=name, reason=REASON, **look)
                    await member.add_roles(role, reason=REASON)
                else:
                    role = await self.make(member, name, value, under, icon)
            except discord.HTTPException as e:
                if icon and e.status == 400:
                    raise commands.BadArgument("Discord doesn't take that as an icon. Use one normal emoji, like 🔥.") from None
                raise
            await self.save(member.id, "role", role.id, value, until)
        await self.bot.get_cog("Logs").write(
            guild, "Own role bought", f"{member.mention} has {role.mention} (**{shown(name)}**). "
            "If that name isn't okay, an admin can delete the role.")
        return f"{role.mention} is yours until <t:{int(until)}:D>."

    async def buy_emoji(self, member: discord.Member, name: str, picture: discord.Attachment) -> str:
        guild, had = member.guild, await self.perk(member.id, "emoji")
        if had and guild.get_emoji(had["role_id"]):
            raise commands.BadArgument(f"You already have one until <t:{int(had['until'])}:D>.")
        if not re.fullmatch(r"\w{2,32}", name, re.ASCII):
            raise commands.BadArgument("The name can only have letters, numbers and _.")
        if name.lower().startswith(config.COIN_NAME) or name.lower() in {e.name.lower() for e in guild.emojis}:
            raise commands.BadArgument("There's already an emoji with that name.")
        if sum(not e.animated for e in guild.emojis) >= guild.emoji_limit - 3:
            raise commands.BadArgument("The server has no room for more emojis. Tell a mod.")
        if not picture or picture.size > 10_000_000:
            raise commands.BadArgument("Send a picture smaller than 10 MB.")
        small = await drawing.draw(partial(small_picture, await picture.read()))
        return await self.order(member, name, key="emoji", file=discord.File(io.BytesIO(small), "emoji.png"))

    @tasks.loop(minutes=10)
    async def expire(self):
        guild = self.bot.home
        if not guild or guild.unavailable:
            return
        try:
            async with self.lock:  # someone may be adding another month right now
                for row in await self.bot.db.all("SELECT * FROM perks WHERE until <= ?", time.time()):
                    kind, member, name = row["kind"], guild.get_member(row["user_id"]), None
                    try:
                        if kind == "emoji" and (emoji := guild.get_emoji(row["role_id"])):
                            name = f"emoji {emoji.name}"
                            await emoji.delete(reason=f"Its {DAYS} days are over")
                        elif kind == "role" and (role := guild.get_role(row["role_id"])):
                            name = f"role {role.name}"
                            await self.let_go(guild, row["user_id"], row["role_id"])
                    except discord.HTTPException as e:
                        log.error("Can't take back the %s: %s", name, e)
                        continue
                    await self.bot.db.run("DELETE FROM perks WHERE user_id = ? AND kind = ?", row["user_id"], kind)
                    if member and name:
                        await Moderation.tell(
                            member, f"Your {DAYS} days with the {name} in {guild.name} are over. You can get a new one in `/shop`.")
        except Exception:
            log.exception("Couldn't check for things that ran out")

    @expire.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        """Staff deleted someone's own role, so it doesn't come back."""
        await self.bot.db.run("DELETE FROM perks WHERE role_id = ? AND kind = 'role'", role.id)

    # --- orders: things qwotuh or a mod does ---
    async def order(self, member: discord.Member, text: str, key: str, file: discord.File | None = None) -> str:
        """Paid now and posted in the mod log, where it's marked as done or refunded."""
        item, db = ITEMS[key], self.bot.db
        if self.bot.get_cog("Moderation").blocked(flat(text)):
            raise commands.BadArgument("That has a word or a link that isn't allowed here.")
        channel = lookup.channel(member.guild, "modlog")
        if not channel:
            raise commands.BadArgument("There's no mod-log channel to send it to yet.")
        old = await db.one("SELECT message_id FROM orders WHERE user_id = ? AND item = ?", member.id, key)
        if old and await self.waiting(channel, old["message_id"]):
            raise commands.BadArgument("You already have one of those waiting.")
        live = key != "emoji" and {**IDLE, **await db.get("live", IDLE)}["active"]
        embed = discord.Embed(
            title="Emoji to check" if key == "emoji" else f"{item.name}, for the stream", description=shown(text), color=config.AMBER)
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        async with self.paying(member.id, item.price) as gifted:
            post = await channel.send(
                f"<@{config.STREAMER_ID}>, from {member.mention}" if live else member.mention, embed=embed, silent=not live,
                view=OrderButtons("Add it" if key == "emoji" else "Done"), **({"file": file} if file else {}))
            await db.run("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", post.id, member.id, key, text, item.price, gifted)
        if key == "emoji":
            return "A mod checks it first. I'll message you when it's in the server, and you get your coins back if it isn't okay."
        when = "He's live, so I told him right away." if live else "He gets it when he goes live next."
        return f"{when} I'll message you when it's done. If he can't do it, the mods refund you."

    async def waiting(self, channel: discord.TextChannel, message_id: int) -> bool:
        """False, and settled, if the post went with its channel or while the bot was off, or if it lost its buttons."""
        try:
            post = await channel.fetch_message(message_id)
            if post.components:
                return True
            refund = any((e.footer.text or "").startswith("Refunded") for e in post.embeds)  # an order back from an old backup
        except discord.NotFound:
            refund = True
        await self.close_order(message_id, refund)
        return False

    async def close_order(self, message_id: int, refund: bool, post: discord.Message | None = None):
        """None if it was already closed."""
        async with self.bot.db.writing():
            row = await self.bot.db.one("DELETE FROM orders WHERE message_id = ? RETURNING *", message_id)
        if not row:
            return None
        text = f"{ITEMS[row['item']].name}: done. Thanks for being part of the stream!"
        if refund:
            await self.bot.db.earn(row["user_id"], coins=row["price"] - row["gifted"], gifted=row["gifted"])
            text = f"{ITEMS[row['item']].name} didn't happen, so you got your {row['price']:,} Q Coins back."
        elif row["item"] == "emoji" and post:
            try:
                emoji = await post.guild.create_custom_emoji(name=row["text"], image=await post.attachments[0].read(), reason=REASON)
            except BaseException:
                await self.bot.db.run("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", *row)
                raise
            await self.save(row["user_id"], "emoji", emoji.id, 0, time.time() + DAYS * 86400)
            text = f"Your emoji :{emoji.name}: is in the server for {DAYS} days."
        if user := self.bot.get_user(row["user_id"]):
            await Moderation.tell(user, text)
        return row

    async def deleted(self, message_ids: set[int]) -> None:
        """Without its post an order has no buttons, so the coins go back."""
        for row in await self.bot.db.all("SELECT message_id FROM orders"):
            if row["message_id"] in message_ids:
                await self.close_order(row["message_id"], refund=True)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self.deleted({payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self.deleted(payload.message_ids)

    @commands.Cog.listener()
    async def on_went_live(self):
        """Sent by the live check. Now is the time to do them."""
        channel = lookup.channel(self.bot.home, "modlog") if self.bot.home else None
        if not channel:
            return
        rows = await self.bot.db.all("SELECT * FROM orders ORDER BY message_id")
        rows = [r for r in rows if await self.waiting(channel, r["message_id"]) and r["item"] != "emoji"]
        if not rows:
            return
        lines = [
            f"**{ITEMS[r['item']].name}** from <@{r['user_id']}>: {shown(r['text'])} "
            f"([mark it]({channel.get_partial_message(r['message_id']).jump_url}))" for r in rows[:10]
        ]
        if len(rows) > 10:
            lines.append(f"And {len(rows) - 10} more.")
        await channel.send(
            f"<@{config.STREAMER_ID}>", allowed_mentions=discord.AllowedMentions(users=True),
            embed=discord.Embed(title="Paid for, and waiting for this stream", description=lookup.names(self.bot.home, "\n\n".join(lines), staff=True), color=config.AMBER),
        )

    # --- commands ---
    @commands.hybrid_command()
    @commands.cooldown(1, 10, commands.BucketType.user)
    async def shop(self, ctx):
        """Spend your Q Coins."""
        await ctx.defer()
        await ctx.send(**await self.counter(ctx.author, "you"), file=await self.picture("you"))

    @commands.hybrid_command()
    @commands.has_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    @app_commands.choices(item=[app_commands.Choice(name=item.name, value=key) for key, item in ITEMS.items()])
    async def shopitem(self, ctx, item: str):
        """Take something out of the shop, or put it back."""
        if item not in ITEMS:
            raise commands.BadArgument("Pick one from the list.")
        off = await self.off()
        off = [k for k in off if k != item] if item in off else [*off, item]
        await self.bot.db.set("shop_off", off)
        await ctx.send(f"**{ITEMS[item].name}** is {'out of' if item in off else 'back in'} the shop.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Shop(bot))
