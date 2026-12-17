"""Runs without Discord, TikTok or Twitch: python -m pytest"""
import asyncio
import contextlib
import copy
import datetime as dt
import gzip
import io
import itertools
import json
import logging
import sqlite3
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from discord.ext import commands
from PIL import Image, ImageChops, ImageDraw, ImageStat

import qwotuhbot
from cogs.community import Community
from cogs.drops import CHANNELS, EVERY, GAP, GOLDEN, KINDS, MESSAGES, SHARE, STAYS, Drops, Grab
from cogs.economy import Board, Economy, level_for, xp_for
from cogs.fun import ANSWERS, Fun, rps_result
from cogs.games import BOOST, BOX, BOX_PRICE, SLOTS, Duel, Games, slot_payout
from cogs.gifts import Gifts
from cogs.giveaways import Giveaways
from cogs import heists
from cogs.health import DAILY_MAX, NEEDED, Health
from cogs.live import BLIND_ROUNDS, Live
from cogs.logs import Logs, RAID_JOINS
from cogs.moderation import COPY_CHANNELS, Moderation, load_words, parse_duration
from cogs.server import Server, channel_changes, describe, plan, role_order
from cogs.shop import COLORS, ITEMS, PRESTIGE_PRICE, ROLE_LIMIT, TABS, Shop, ShopButton, clean_name, read_color, small_picture
from cogs.utility import Utility
from cogs.voice import Voice
from cogs.welcome import Welcome
from core import ball_art, cards, config, drawing, duel_art, game_art, heist_art, lookup, shop_art, social_art, stash_art
from core.blueprint import LAYOUT, ROLES
from core.db import Database
from core.live import IDLE, MAX_BLIND, MAX_BLIND_MANUAL, MISSES_TO_END, RESUME_WINDOW, read_fans, read_room, read_videos, step

ON, OFF, UNKNOWN = {"tiktok": True}, {"tiktok": False}, {"tiktok": None}


async def memory_db() -> Database:
    db = Database(":memory:")
    await db.connect()
    return db


# --- live alerts ---
def go_live(now=1000):
    action, state = step(IDLE, ON, now)
    assert action == "announce"
    return {**state, "message": 1, "channel": 2}


def go_offline(state, now):
    for _ in range(MISSES_TO_END):
        action, state = step(state, OFF, now)
    assert action == "end"
    return state


def test_announces_once():
    assert step(go_live(), ON, 1090)[0] is None


def test_one_missed_check_does_not_end_stream():
    state = go_live()
    action, state = step(state, OFF, 1090)
    assert action is None and state["active"]
    action, state = step(state, ON, 1180)
    assert action is None and state["misses"] == 0


def test_unknown_never_ends_a_stream():
    state = go_live()
    for i in range(20):
        action, state = step(state, UNKNOWN, 1000 + i)
        assert action is None
    assert state["active"]


def test_short_drop_resumes_without_a_new_ping():
    state = go_offline(go_live(), 2000)
    action, state = step(state, ON, 2000 + RESUME_WINDOW - 1)
    assert action == "resume" and state["message"] == 1


def test_next_stream_announces_again():
    state = go_offline(go_live(), 2000)
    action, state = step(state, ON, 2000 + RESUME_WINDOW + 1)
    assert action == "announce" and state["message"] is None


def test_second_platform_updates_same_post():
    action, state = step(go_live(), {"tiktok": True, "twitch": True}, 1090)
    assert action == "update" and state["platforms"] == ["tiktok", "twitch"]


def test_failed_post_is_retried():
    async def go():
        db = await memory_db()
        guild = MagicMock(text_channels=[], roles=[])
        cog = Live(NS(db=db, home=guild))
        cog.twitch = NS(stream={})
        assert await cog.apply(ON) == "no_channel"
        assert (await db.get("live", IDLE))["active"] is False
        channel = MagicMock(id=5, send=AsyncMock(return_value=NS(id=9)))
        channel.name = "🔴┃live-now"
        guild.text_channels = [channel]
        assert await cog.apply(ON) == "announce"
        assert (await db.get("live"))["message"] == 9
        sent = channel.send.call_args.kwargs
        assert sent["content"].startswith("@everyone ") and sent["allowed_mentions"].everyone is True
        assert await cog.apply(ON) is None and channel.send.call_count == 1  # everyone is pinged once per stream
        await db.close()
    asyncio.run(go())


def test_stream_nobody_can_confirm_is_closed():
    action, state = step(go_live(), UNKNOWN, 1000 + MAX_BLIND + 1)
    assert action == "end" and not state["active"]


def test_new_stream_after_the_bot_was_down_is_announced():
    action, state = step(go_live(), ON, 1000 + 24 * 3600)
    assert action == "announce" and state["message"] is None


def test_golive_post_survives_wrong_offline_answers():
    action, state = step(IDLE, ON, 1000, manual=True)
    assert action == "announce"
    for i in range(10):
        action, state = step(state, OFF, 1100 + i)
        assert action is None
    _, state = step(state, ON, 1200)  # confirmed by a real check, so normal counting is back
    assert step({**state, "misses": MISSES_TO_END - 1}, OFF, 1300)[0] == "end"


def test_golive_works_again_over_an_old_post():
    _, state = step(IDLE, ON, 1000, manual=True)
    assert step(state, ON, 1100, manual=True)[0] is None
    assert step(state, ON, 1000 + MAX_BLIND_MANUAL + 1, manual=True)[0] == "announce"


ROOM = {
    "status": 2, "title": " LIVEFEST FINAL DAY ", "coverUrl": "https://example.com/a.jpg", "startTime": 1500,
    "liveRoomStats": {"userCount": 321},
}


def test_reads_title_cover_and_viewers_from_tiktok():
    on, info = read_room(ROOM)
    assert on is True and info == {
        "title": "LIVEFEST FINAL DAY", "cover": "https://example.com/a.jpg", "viewers": 321, "started": 1500,
    }
    assert read_room({**ROOM, "status": 4}) == (False, {})  # the last stream's title must not leak
    assert read_room({**ROOM, "status": 99})[0] is None
    assert read_room({"status": "2"})[0] is True


def test_alert_uses_tiktok_details_and_closes_clean():
    async def go():
        db = await memory_db()
        message = MagicMock(edit=AsyncMock())
        channel = MagicMock(id=5, send=AsyncMock(return_value=NS(id=9)))
        channel.name = "live-now"
        channel.get_partial_message.return_value = message
        guild = MagicMock(text_channels=[channel], roles=[])
        guild.get_channel.return_value = channel
        cog = Live(NS(db=db, home=guild))
        began = int(time.time()) - 600
        cog.tiktok = NS(stream={"title": "Ranked grind", "cover": "x", "viewers": 50, "started": began})
        cog.twitch = NS(stream={})
        cog.cover = AsyncMock(return_value=MagicMock())
        assert await cog.apply(ON) == "announce"
        embed = channel.send.call_args.kwargs["embed"]
        assert embed.title == "Ranked grind" and embed.image.url == "attachment://live.jpg"
        assert (await db.get("live"))["started"] == began
        cog.tiktok.stream["viewers"], cog.edited = 80, 0
        await cog.apply(ON)  # refreshes the viewer count on the same post
        assert message.edit.call_args.kwargs["embed"].fields[0].value == "80" and channel.send.call_count == 1
        cog.tiktok.stream = {}
        for _ in range(MISSES_TO_END):
            action = await cog.apply(OFF)
        assert action == "end"
        last = message.edit.call_args.kwargs
        assert last["attachments"] == [] and [f.value for f in last["embed"].fields] == ["Ranked grind", "80"]
        await db.close()
    asyncio.run(go())


# --- TikTok gifts ---
def gift(sender=7, diamonds=1, count=1, msg=1, streaking=False, to=None):
    return NS(
        streaking=streaking, repeat_count=count, gift=NS(name="Rose", diamond_count=diamonds),
        user=NS(id=sender, display_id=f"user{sender}"), to_user=NS(display_id=to) if to else None, common=NS(msg_id=msg),
    )


def with_gifts(test):
    """Run an async test with a Gifts cog, a database and a channel that records posts."""
    async def go():
        db = await memory_db()
        channel = MagicMock(send=AsyncMock())
        channel.name = "stream-chat"
        roles = []
        for i, name in enumerate(("Supporter", "Super Supporter", "Legend Supporter")):
            role = MagicMock(id=i)
            role.name = name
            roles.append(role)
        member = MagicMock(roles=[], add_roles=AsyncMock())
        guild = MagicMock(text_channels=[channel], roles=roles)
        guild.get_member.return_value = member
        user = MagicMock(send=AsyncMock())
        bot = NS(db=db, home=guild, get_user=lambda _: user)
        economy = Economy(bot)
        bot.get_cog = lambda _: economy
        cog = Gifts(bot)
        cog.stream = 5000
        await test(cog, db, channel, member)
        await db.close()
    asyncio.run(go())


def test_gift_pays_linked_member_once():
    async def check(cog, db, channel, member):
        assert await db.use_link_code(await db.new_link_code(1), "7", "user7") == 1
        await cog.on_gift(gift(diamonds=10, count=5, msg=1))
        await cog.on_gift(gift(diamonds=10, count=5, msg=1))  # the same event again
        assert await db.coins(1) == 50 * config.COINS_PER_DIAMOND
    with_gifts(check)


def test_combo_counts_only_when_it_ends():
    async def check(cog, db, channel, member):
        for n in range(1, 5):
            await cog.on_gift(gift(count=n, msg=n, streaking=True))
        await cog.on_gift(gift(count=5, msg=9))
        assert await db.stream_diamonds(5000) == 5
    with_gifts(check)


def test_gift_to_a_guest_is_ignored():
    async def check(cog, db, channel, member):
        await cog.on_gift(gift(to="someoneelse", msg=1))
        await cog.on_gift(gift(to="Qwotuh", msg=2))
        assert await db.stream_diamonds(5000) == 1
    with_gifts(check)


def test_gifts_before_linking_are_paid_on_link():
    async def check(cog, db, channel, member):
        await cog.on_gift(gift(diamonds=200, msg=1))
        assert await db.coins(1) == 0
        code = await db.new_link_code(1)
        await cog.take_comment("7", "user7", f"hey link {code}")
        assert await db.linked("7") == 1
        data = await db.user(1)
        assert data["gifted"] == 200 * config.COINS_PER_DIAMOND and data["coins"] == 600  # gifts, watch bonus and chatting
        assert [r.name for r in member.add_roles.call_args.args] == ["Supporter"]
        await cog.take_comment("7", "user7", "hello again")
        assert (await db.user(1))["coins"] == 600  # nothing for a second message in the same minute
        cog.chatted.clear()
        cog.bot.get_cog("Economy").last.clear()  # a minute later
        await cog.take_comment("7", "user7", "still here")
        data = await db.user(1)
        assert data["coins"] == 700 and 30 <= data["xp"] <= 50  # the bonus is once per stream
        await cog.take_comment("8", "stranger", "hi")
        assert await db.coins(8) == 0
    with_gifts(check)


def test_link_codes_are_single_use_and_expire():
    async def go():
        db = await memory_db()
        code = await db.new_link_code(1)
        assert await db.use_link_code("xxxxx", "7", "a") is None
        assert await db.use_link_code(code, "7", "a") == 1
        assert await db.use_link_code(code, "8", "b") is None
        second = await db.new_link_code(2)
        assert await db.use_link_code(second, "7", "a") is None  # that TikTok belongs to member 1
        await db.run("UPDATE link_codes SET expires = ?", time.time() - 1)
        assert await db.use_link_code(second, "9", "c") is None
        await db.close()
    asyncio.run(go())


def test_gift_coins_cannot_be_gambled_but_can_be_spent():
    async def go():
        db = await memory_db()
        await db.earn(1, coins=100, gifted=400)
        assert not await db.spend(1, 101)
        assert await db.pay(1, 450) == 400  # gift coins first
        data = await db.user(1)
        assert (data["gifted"], data["coins"]) == (0, 50)
        assert await db.pay(1, 51) is None and await db.coins(1) == 50
        await db.close()
    asyncio.run(go())


def test_hype_goal_turns_on_double_coins_once():
    async def check(cog, db, channel, member):
        await cog.on_gift(gift(diamonds=1200, msg=1))
        first = await db.get("double_until")
        assert first > time.time()
        await cog.on_gift(gift(diamonds=5, msg=2))
        assert await db.get("double_until") == first
        assert sum("Hype goal" in (c.args[0] or "") for c in channel.send.call_args_list) == 1
    with_gifts(check)


def test_recap_posts_once():
    async def check(cog, db, channel, member):
        await cog.on_gift(gift(diamonds=5, msg=1))
        await cog.recap(5000)
        await cog.recap(5000)
        assert channel.send.call_count == 1
        assert "user7" in channel.send.call_args.kwargs["embed"].description
    with_gifts(check)


# --- coins ---
def test_cannot_overspend_even_at_the_same_time():
    async def go():
        db = await memory_db()
        await db.earn(1, coins=100)
        results = await asyncio.gather(*(db.spend(1, 60) for _ in range(5)))
        assert results.count(True) == 1 and await db.coins(1) == 40
        await db.close()
    asyncio.run(go())


def test_daily_pays_once():
    async def go():
        db = await memory_db()
        assert await db.claim_daily(1, 500) == 0
        assert await db.claim_daily(1, 500) > 86000
        assert await db.coins(1) == 500
        await db.close()
    asyncio.run(go())


def test_old_balances_import_once(tmp_path):
    async def go():
        file = tmp_path / "qcoins.json"
        file.write_text(json.dumps({"1": 250, "2": 40}))
        db = await memory_db()
        assert await db.import_old_coins(file) == 2
        assert await db.import_old_coins(file) == 0
        assert await db.coins(1) == 250
        await db.close()
    asyncio.run(go())


def test_levels():
    assert [level_for(x) for x in (0, 99, 100, 299, 300)] == [0, 0, 1, 1, 2]
    assert all(level_for(xp_for(n)) == n for n in range(50))


# --- small parts ---
@pytest.mark.parametrize("text, seconds", [("10m", 600), ("1h30m", 5400), ("2d", 172800), ("soon", 0), ("", 0), ("10", 0)])
def test_durations(text, seconds):
    assert parse_duration(text) == seconds


def test_rps():
    assert rps_result("rock", "scissors") == "You win."
    assert rps_result("rock", "paper") == "I win."
    assert rps_result("rock", "rock") == "Tie."


def test_spam_needs_six_fast_messages():
    cog = Moderation(None)
    assert cog.blocked("join discord.gg/abc") and not cog.blocked("my maine coon is cute")
    assert [cog.is_spam(1, 100 + i * 0.5) for i in range(6)] == [False] * 5 + [True]
    assert not any(cog.is_spam(2, 100 + i * 5) for i in range(20))


# --- server setup ---
def fake_guild(text=(), voice=(), roles=()):
    def make(cls, names, start):
        out = []
        for i, name in enumerate(names):
            c = MagicMock(spec=cls, id=start + i, category=None, last_message_id=None)
            c.name = name
            out.append(c)
        return out
    t, v = make(discord.TextChannel, text, 100), make(discord.VoiceChannel, voice, 200)
    r = make(discord.Role, roles, 300)
    for role in r:
        role.managed = False
        role.is_default.return_value = False
        role.color.value = 0
        role.__ge__ = lambda self, other: False
    for c in t:
        c.topic, c.slowmode_delay, c.category_id = None, 0, None
    for c in v:
        c.user_limit, c.category_id = 0, None
    for c in t + v:
        c.permissions_for.return_value = NS(send_messages=True, view_channel=True)
    guild = MagicMock(text_channels=t, voice_channels=v, categories=[], channels=t + v, roles=r)
    guild.name = "Test"
    return guild


def test_setup_reuses_channels_and_lists_the_rest():
    guild = fake_guild(["announcements", "welcome", "general", "old-stuff"], ["General"], ["Viewers", "Prestige 3"])
    p = plan(guild)
    matched = {w.name: h.name for _, _, chans in p["cats"] for w, h in chans if h}
    assert matched == {
        "📢┃announcements": "announcements", "👋┃welcome": "welcome", "💭┃general": "general", "🔊 General": "General",
    }
    assert [c.name for c in p["others"]] == ["old-stuff"]
    assert {w.name for w, h in p["roles"] if h} == {"Viewers", "Prestige 3"}
    preview = describe(guild, p)
    assert "old-stuff" in preview and "MEMBERS CAN NO LONGER POST" in preview


def test_public_help_chat_is_left_alone():
    p = plan(fake_guild(["help"]))
    assert [c.name for c in p["others"]] == ["help"]


def test_preview_lists_exactly_what_changes():
    want = next(c for cat in LAYOUT for c in cat.channels if c.name == "💭┃general")
    home = NS(id=1)
    same = NS(name=want.name, topic="", category_id=1)
    assert channel_changes(want, same, home) == {"topic": want.topic}
    same.topic, same.category_id = "written by a mod", 2
    assert channel_changes(want, same, home) == {"category": home}


class FakeRole:
    def __init__(self, id, pos, name=""):
        self.id, self.pos, self.name = id, pos, name
    def is_default(self):
        return self.pos == 0
    def __lt__(self, other):
        return self.pos < other.pos


def test_new_roles_never_land_above_existing_staff():
    everyone, viewers, head_mod, bot = FakeRole(0, 0), FakeRole(1, 1), FakeRole(2, 2), FakeRole(3, 3)
    vip, prestige = FakeRole(10, 1), FakeRole(11, 1)
    guild = NS(roles=[everyone, viewers, head_mod, bot, vip, prestige], me=NS(top_role=bot))
    blueprint = {r.name: r for r in ROLES}
    order = role_order(guild, [(blueprint["Supporter"], vip), (blueprint["Level 5"], prestige)], viewers)
    assert order[viewers] < order[prestige] < order[vip] < order[head_mod]
    assert order[head_mod] < order[bot] and everyone not in order


def test_setup_run_twice_changes_no_names():
    names = [c.name for cat in LAYOUT for c in cat.channels if not c.voice]
    voices = [c.name for cat in LAYOUT for c in cat.channels if c.voice]
    p = plan(fake_guild(names, voices, [r.name for r in ROLES]))
    assert all(h and h.name == w.name for _, _, chans in p["cats"] for w, h in chans)
    assert all(h and h.name == w.name for w, h in p["roles"])
    assert p["others"] == []


def real_server():
    """The server as it was on 2026-12-16. HIDDEN channels aren't visible to members."""
    layout = {
        None: ["v:Chads: 653"],
        "🚨 | Important": ["welcome", "rules", "announcements", "merch", "prestige-roles", "socials"],
        "⚒ | Staff": ["testchannel", "staff-announcements", "admin-only", "mod-circlejerk", "discord-logs", "clip-timestamps", "v:mod-voice"],
        "💬 | Chat": ["coaching-request", "general", "mentalhealth", "rizzhelp", "memes", "petpics", "vibeoftheday", "music",
                     "bot-channel", "video-ideas", "tester", "react", "youtube-stream-ideas", "agencyrecruiting"],
        "📷 | Stream": ["emote-request", "clips", "screenshots"],
        "🎤 | Speak": ["v:general", "v:gaming", "v:rizzhelp", "v:afk", "v:stream", "v:Gayming secretly", "v:CREATOR TOURNEY 1v1", "v:WATCHPARTY"],
    }
    hidden = {"tester", "youtube-stream-ideas", "⚒ | Staff", *layout["⚒ | Staff"]}
    names = ["@everyone", "Muted", "QwotuhBot", "Tester", "Qwotuhbot #1 Op", "Staff", "Reaction Roles", "Notifications", "Code God",
             "Part Timer", "Viewers", *(f"Prestige {n}" for n in range(1, 10)), "Master Prestige", "Nitro Booster", "Chad", "Streamer",
             "IRLS", "Moderator", "Admin", "Bot", "Discord Manager", "Owner", "Disciples", "All Father"]
    roles = {}
    for i, name in enumerate(names):
        r = MagicMock(spec=discord.Role, id=1 + i, position=i, managed=name in ("QwotuhBot", "Reaction Roles", "Nitro Booster"), icon=None)
        r.name, r.pos, r.edit, r.display_icon = name, i, AsyncMock(), None
        r.is_default.return_value = i == 0
        r.__lt__ = lambda a, b: a.pos < b.pos
        r.__ge__ = lambda a, b: a.pos >= b.pos
        roles[name] = r
    ids, channels, cats = itertools.count(1000), [], []

    def make(cls, name, category=None, overwrites=None):
        c = MagicMock(spec=cls, id=next(ids), category=category, category_id=category.id if category else None)
        c.name, c.edit, c.set_permissions, c.topic, c.slowmode_delay, c.user_limit = name, AsyncMock(), AsyncMock(), None, 0, 0
        c.type, c.position, c.last_message_id = "text", 0, None
        c.send = AsyncMock(return_value=NS(id=5))
        c.overwrites = overwrites if overwrites is not None else {}
        c.overwrites_for = lambda who: discord.PermissionOverwrite()
        c.permissions_for = lambda who: NS(view_channel=c.overwrites.get(roles["@everyone"], NS(view_channel=True)).view_channel is not False,
                                           send_messages=True)
        return c
    closed = lambda: {roles["@everyone"]: discord.PermissionOverwrite(view_channel=False),
                      roles["Admin"]: discord.PermissionOverwrite(view_channel=True)}
    for cat, inside in layout.items():
        parent = None
        if cat:
            parent = make(discord.CategoryChannel, cat, overwrites=closed() if cat in hidden else {})
            cats.append(parent)
            channels.append(parent)
        mine = []
        for name in inside:
            voice, plain = name.startswith("v:"), name.removeprefix("v:")
            mine.append(make(discord.VoiceChannel if voice else discord.TextChannel, plain, parent,
                             closed() if name in hidden else {}))
        channels += mine
        if parent:
            parent.channels = mine
    of = lambda cls: [c for c in channels if isinstance(c, cls)]
    guild = MagicMock(text_channels=of(discord.TextChannel), voice_channels=of(discord.VoiceChannel), categories=cats, channels=channels,
                      roles=list(roles.values()), default_role=roles["@everyone"], features=["ROLE_ICONS", "COMMUNITY"])
    guild.name, guild.me.top_role = "Qwotuh's Server", roles["Bot"]
    guild.edit_role_positions, guild._state.http.bulk_channel_update = AsyncMock(), AsyncMock()

    async def create_text(name, category=None, reason=None, overwrites=None, **_):
        return make(discord.TextChannel, name, category, overwrites)

    async def create_voice(name, category=None, reason=None, overwrites=None, **_):
        return make(discord.VoiceChannel, name, category, overwrites)

    async def create_role(name, **_):
        r = MagicMock(spec=discord.Role, id=next(ids), pos=0.5)
        r.name, r.__lt__ = name, lambda a, b: a.pos < b.pos
        return r
    guild.create_text_channel = AsyncMock(side_effect=create_text)
    guild.create_voice_channel = AsyncMock(side_effect=create_voice)
    guild.create_category, guild.create_role = AsyncMock(), AsyncMock(side_effect=create_role)
    return guild, roles, {("v:" if isinstance(c, discord.VoiceChannel) else "") + c.name: c for c in channels}


def test_plan_fits_the_real_server():
    guild, _, _ = real_server()
    p = plan(guild)
    assert all(have for _, have, _ in p["cats"])  # the five categories are renamed, none are added
    new = [want.name for _, _, chans in p["cats"] for want, old in chans if not old]
    assert new == ["🎭┃get-roles", "🎫┃support", "🔴┃live-now", "💬┃stream-chat", "🎮┃game-chat", "⭐┃highlights", "🎁┃giveaways",
                   "➕ Create a Room", "🗒️┃server-log"]
    assert {c.name for c in p["others"]} == {"Chads: 653", "testchannel", "tester", "youtube-stream-ideas", "stream",
                                             "Gayming secretly", "CREATOR TOURNEY 1v1", "WATCHPARTY"}
    renamed = {old.name: want.name for want, old in p["roles"] if old and old.name != want.name}
    assert renamed == {"Notifications": "Live Pings"}


def test_setup_on_the_real_server_keeps_private_channels_private(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    async def go():
        guild, roles, at = real_server()
        db = await memory_db()
        panel = NS(panel=lambda: (discord.Embed(), discord.ui.View()))
        shop = NS(panel=AsyncMock(return_value={"content": "Shop", "view": discord.ui.View()}))
        cog = Server(NS(db=db, get_cog=lambda name: shop if name == "Shop" else panel))
        with patch("cogs.server.asyncio.sleep", AsyncMock()), patch("cogs.server.snapshot", return_value="{}"):
            problems = await cog.apply(guild)
        assert not [p for p in problems if "panel" not in p.lower()], problems
        for name in ("admin-only", "mod-circlejerk", "discord-logs", "staff-announcements", "clip-timestamps", "v:mod-voice", "⚒ | Staff"):
            for call in at[name].edit.call_args_list:
                assert "overwrites" not in call.kwargs, name  # moderators must not gain #admin-only
        for name in ("testchannel", "tester", "youtube-stream-ideas", "v:WATCHPARTY", "v:Gayming secretly", "v:Chads: 653"):
            at[name].edit.assert_not_called()
            at[name].set_permissions.assert_not_called()
        assert not any(c.delete.called for c in guild.channels) and not any(r.delete.called for r in guild.roles)
        made = {c.args[0]: c.kwargs for c in guild.create_text_channel.call_args_list}
        log_rules = made["🗒️┃server-log"]["overwrites"]
        assert log_rules[roles["@everyone"]].view_channel is False and log_rules[roles["Admin"]].view_channel is True
        assert log_rules[roles["Moderator"]].view_channel is True
        assert "overwrites" not in made["🔴┃live-now"]
        for name in ("Owner", "Discord Manager", "Disciples", "All Father", "Chad", "IRLS", "Streamer", "Muted"):
            roles[name].edit.assert_not_called()
        for name in ("Admin", "Moderator", "Viewers", "Prestige 1", "Prestige 9", "Master Prestige"):
            assert set(roles[name].edit.call_args.kwargs) == {"reason", "display_icon"}, name
        icons = {roles[f"Prestige {n}"].edit.call_args.kwargs["display_icon"] for n in range(1, 10)}
        assert len(icons) == 9
        order = guild.edit_role_positions.call_args.args[0]
        was = [r for r in sorted(roles.values(), key=lambda r: r.pos) if r.name != "@everyone"]
        assert sorted(was, key=order.get) == was and len(set(order.values())) == len(order)  # nobody moves up or down
        ladder = [r.name for r in sorted(order, key=order.get)]
        assert ladder[ladder.index("Viewers") + 1:ladder.index("Prestige 1")] == [
            "Clip Pings", "Event Pings", "Level 5", "Level 10", "Level 25", "Level 50",
            "Supporter", "Super Supporter", "Legend Supporter"]
        payload = guild._state.http.bulk_channel_update.call_args.args[1]
        assert len({x["id"] for x in payload}) == len(payload)
        place = {x["id"]: x["position"] for x in payload}
        assert place[at["testchannel"].id] > place[at["clip-timestamps"].id]  # unplanned ones go last in their category
        await db.close()
    asyncio.run(go())


def test_data_survives_updates_on_a_bot_host(monkeypatch, tmp_path):
    monkeypatch.delenv("DATA_DIR", raising=False)
    root = config.ROOT
    monkeypatch.setattr(config, "os", NS(name="posix", getenv=config.os.getenv, access=lambda *a: True, W_OK=2))
    assert config.data_dir(tmp_path) == tmp_path / "qwotuh"  # not inside the code folder
    assert config.data_dir(tmp_path / "missing") == root / "data"
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "mine"))
    assert config.data_dir(tmp_path) == tmp_path / "mine"


def test_mod_log_works_before_setup():
    guild, _, at = real_server()
    assert lookup.channel(guild, "modlog") is at["discord-logs"]
    assert lookup.channel(guild, "live") is None and lookup.channel(guild, "general") is at["general"]


def test_pinning_an_old_message_is_not_an_edit():
    async def go():
        cog = Moderation.__new__(Moderation)
        cog.exempt, cog.check_text = lambda m: False, AsyncMock()
        now = discord.utils.utcnow()
        for edited in (None, now - dt.timedelta(days=90)):
            await cog.on_raw_message_edit(NS(message=NS(edited_at=edited, content="x"), cached_message=None))
        cog.check_text.assert_not_called()
        await cog.on_raw_message_edit(NS(message=NS(edited_at=now, content="x"), cached_message=None))
        cog.check_text.assert_called_once()
    asyncio.run(go())


def test_lookup_ignores_decoration():
    assert lookup.plain("📢┃Announcements") == "announcements"


# --- community ---
def test_slots_never_pay_out_more_than_they_take():
    spins = list(itertools.product(SLOTS, repeat=3))
    assert 0.8 < sum(slot_payout(list(s)) for s in spins) / len(spins) < 1


def test_duel_moves_coins_once():
    async def go():
        db = await memory_db()
        await db.earn(1, coins=100)
        await db.earn(2, coins=100)
        a, b = (NS(id=i, mention=n, name=n, display_name=n) for i, n in ((1, "a"), (2, "b")))
        games, faces = Games(NS(db=db)), [(config.ROOT / "assets" / "roles" / "viewer.png").read_bytes()] * 2
        click = NS(user=b, response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
        with quick():
            duel = Duel(games, a, b, 60, faces)
            await duel.accept.callback(click)
            await duel.accept.callback(click)  # double click
            assert sorted([await db.coins(1), await db.coins(2)]) == [40, 160]
            await db.earn(1, coins=200), await db.earn(2, coins=200)
            broken = patch("cogs.games.duel_art.fight", side_effect=MemoryError)
            for trouble in (patch.object(click, "edit_original_response", AsyncMock(side_effect=[forbidden(), None, None])), broken):
                with trouble:  # they're paid, so they also see who won
                    await Duel(games, a, b, 60, faces).accept.callback(click)
                    end = click.edit_original_response.await_args.kwargs
                    assert "won the duel" in end["content"] and end["attachments"][0].filename == "result.png"
            assert await db.coins(1) + await db.coins(2) == 600
            poor = Duel(games, a, b, 1000, faces)
            await poor.accept.callback(click)
        assert "can't cover" in click.edit_original_response.call_args.kwargs["content"]
        assert await db.coins(1) + await db.coins(2) == 600
        await db.close()
    asyncio.run(go())


def test_duel_is_a_fight():
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    faces, names = [coin, (config.ROOT / "assets" / "bot" / "avatar.png").read_bytes()], ["W" * 32, "x"]
    for winner in (0, 1, 0, 1):  # every fight goes differently
        data, seconds = duel_art.fight(faces, names, 2_000_000, winner)
        moving = Image.open(io.BytesIO(data))
        assert moving.n_frames > 60 and "loop" not in moving.info and len(data) < 6_000_000 and 5 < seconds < 11
    assert Image.open(duel_art.challenge(faces, names, "10 each")).size == Image.open(duel_art.fought(faces, names, 20, 1)).size == (1120, 630)


def test_8ball():
    async def go():
        db, guild, shop = await open_shop()
        sent = NS(edit=AsyncMock())
        ctx = NS(defer=AsyncMock(), send=AsyncMock(return_value=sent))
        with pytest.raises(commands.BadArgument):
            await Fun.eightball.callback(Fun(shop.bot), ctx, question="is he a slur")
        with pytest.raises(commands.BadArgument):  # only a bad word once it's cut
            with patch.object(shop.bot.get_cog("Moderation"), "blocked", lambda text: text.endswith("slur")):
                await Fun.eightball.callback(Fun(shop.bot), ctx, question="x" * 295 + " slurping")
        assert not ctx.defer.await_count
        for dropped in (None, aiohttp.ServerDisconnectedError()):  # the answer comes anyway
            ctx.send.side_effect = [dropped or sent, sent]
            with quick(), patch("random.choice", return_value=("no", "Not a chance")):
                await Fun.eightball.callback(Fun(shop.bot), ctx, question="hello " * 100)
            end = (ctx.send if dropped else sent.edit).await_args.kwargs
            assert end["content"] == f"> {('hello ' * 100)[:300]}\n🎱 Not a chance." and len(end.get("files") or end["attachments"]) == 1
        first = ctx.send.await_args_list[0].kwargs
        assert first["content"].startswith("> hello") and "chance" not in first["content"]  # the ball tells
        assert first["allowed_mentions"].to_dict() == {"parse": []}  # nobody gets pinged through the bot
        await db.close()
    asyncio.run(go())


def test_8ball_pictures():
    for mood, answer in ANSWERS:
        assert mood in ball_art.MOODS and ball_art.lines(answer)[1] > 60  # readable on a phone
        assert " ".join(ball_art.lines(answer)[0]) == answer
    still = Image.open(ball_art.shaken(answer, mood))
    data, seconds = ball_art.shake(answer, mood)
    moving = Image.open(io.BytesIO(data))
    assert still.size == (1120, 630) and "loop" not in moving.info and len(data) < 1_500_000 and 3 < seconds < 5
    moving.seek(moving.n_frames - 1)
    apart = ImageChops.difference(moving.convert("RGB"), still.convert("RGB").reduce(2)).convert("L")
    assert ImageStat.Stat(apart).mean[0] < 8  # it ends on the same picture


def test_voice_only_deletes_rooms_it_made():
    async def go():
        db = await memory_db()
        cog = Voice(NS(db=db))
        mine, theirs = (MagicMock(id=i, members=[], delete=AsyncMock()) for i in (1, 2))
        await db.run("INSERT INTO rooms VALUES (1)")
        await cog.close_if_empty(theirs)
        theirs.delete.assert_not_called()
        mine.members = ["someone"]
        await cog.close_if_empty(mine)
        mine.delete.assert_not_called()
        mine.members = []
        await cog.close_if_empty(mine)
        mine.delete.assert_called_once()
        await db.close()
    asyncio.run(go())


def test_birthday_pays_once_a_year():
    async def go():
        db = await memory_db()
        channel = MagicMock(send=AsyncMock())
        channel.name = "general"
        guild = MagicMock(text_channels=[channel])
        guild.get_member.return_value = MagicMock(id=1)
        cog = Community(NS(db=db, home=guild))
        await db.run("INSERT INTO birthdays VALUES (1, 2, 29, 0)")
        await cog.celebrate(dt.date(2027, 2, 28))  # not a leap year, so it's celebrated a day early
        await cog.celebrate(dt.date(2027, 2, 28))
        assert channel.send.call_count == 1 and await db.coins(1) == 5000
        await db.close()
    asyncio.run(go())


def test_stars_in_private_channels_stay_private():
    async def go():
        board, hidden = MagicMock(send=AsyncMock()), MagicMock()
        board.name = "highlights"
        hidden.permissions_for.return_value = NS(view_channel=False)
        hidden.fetch_message = AsyncMock()
        guild = MagicMock(id=1, text_channels=[board])
        guild.get_channel_or_thread.return_value = hidden
        await Community(NS(home=guild)).star(NS(emoji="⭐", guild_id=1, channel_id=2, message_id=3))
        hidden.fetch_message.assert_not_called()
    asyncio.run(go())


def test_raid_alert_needs_many_joins_fast():
    cog = Logs(None)
    assert [cog.is_raid(i) for i in range(RAID_JOINS)][-1] is True
    assert not any(cog.is_raid(1000 + i * 60) for i in range(50))


def test_cards_draw_any_name():
    avatar = cards.png(cards.Image.new("RGB", (64, 64), "red")).getvalue()
    assert cards.printable("ℵ𝓌ℴ", "plain_name") == "plain_name"
    for name in ("a", "w" * 32):
        assert cards.welcome(avatar, name, 1).getvalue()[:4] == b"\x89PNG"
    assert cards.rank(avatar, "x", 0, 0, 100, 1, 0).getvalue()[:4] == b"\x89PNG"


# --- bugs found in review ---
def test_new_stream_is_announced_over_an_old_open_post():
    _, state = step(IDLE, ON, 1000, manual=True)  # /golive hours before the real stream
    assert step(state, ON, 12000, began=11900)[0] == "announce"
    assert step(state, ON, 1300, began=1290)[0] is None  # posted a few minutes early: no second ping
    _, state = step(IDLE, ON, 1000, began=1000)
    assert step(state, ON, 19000, began=1000)[0] is None  # checks failed for hours, but it's the same stream


def test_golive_works_again_after_the_post_is_deleted():
    async def go():
        db = await memory_db()
        gone = discord.NotFound(MagicMock(status=404, reason=""), "")
        channel = MagicMock(id=5, send=AsyncMock(return_value=NS(id=9)))
        channel.name = "live-now"
        channel.get_partial_message.return_value = MagicMock(edit=AsyncMock())
        guild = MagicMock(text_channels=[channel], roles=[])
        guild.get_channel.return_value = channel
        cog = Live(NS(db=db, home=guild))
        assert await cog.apply(ON, manual=True) == "announce"
        assert await cog.apply(ON, manual=True) is None
        channel.get_partial_message.return_value.edit.side_effect = gone
        started = (await db.get("live"))["started"]
        with patch("cogs.live.time.time", return_value=time.time() + 4000):
            assert await cog.apply(ON, manual=True) == "announce" and channel.send.call_count == 2
        assert (await db.get("live"))["started"] == started  # same stream, so gifts and hype goals carry on
        await db.close()
    asyncio.run(go())


def test_cover_is_downloaded_whole():
    async def go():
        picture = bytes(range(256)) * 2400  # bigger than one network read

        async def serve(request):
            response = web.StreamResponse()
            await response.prepare(request)
            for i in range(0, len(picture), 16000):
                await response.write(picture[i:i + 16000])
                await asyncio.sleep(0)
            return response

        app = web.Application()
        app.router.add_get("/a.jpg", serve)
        async with TestServer(app) as server, aiohttp.ClientSession() as http:
            cog = Live(NS())
            cog.http = NS(get=lambda _: http.get(server.make_url("/a.jpg")))
            file = await cog.cover("https://example.com/a.jpg")
            assert file.fp.read() == picture
    asyncio.run(go())


def test_recap_waits_until_the_stream_cannot_resume():
    async def go():
        db = await memory_db()
        cog = Gifts(NS(db=db, home=None))
        cog.recap = AsyncMock()
        await db.set("live", {**IDLE, "started": 100, "ended": time.time() - 60})
        await cog.watch.coro(cog)
        cog.recap.assert_not_called()
        await db.set("live", {**IDLE, "started": 100, "ended": time.time() - RESUME_WINDOW - 5})
        await cog.watch.coro(cog)
        cog.recap.assert_called_once_with(100)
        cog.stream = 100
        await cog.watch.coro(cog)
        assert cog.stream == 0  # or the next TikTok stream would post this recap again
        await db.close()
    asyncio.run(go())


class FakeChannel:
    """Just enough of a channel for permissions to be set and read back."""
    def __init__(self, cid, rules=None, refuse=False, missing=()):
        self.id, self.rules, self.refuse, self.missing = cid, dict(rules or {}), refuse, set(missing)

    def overwrites_for(self, who):
        return discord.PermissionOverwrite(**dict(self.rules.get(who, {})))

    def permissions_for(self, who):
        everyone, own = self.overwrites_for(EVERYONE), self.overwrites_for(who)
        can = {p: next((v for v in (getattr(own, p), getattr(everyone, p)) if v is not None), True)
               for p in ("view_channel", "send_messages")}
        return NS(**can)

    async def set_permissions(self, who, overwrite, reason=None):
        await asyncio.sleep(0)
        # Discord refuses a change that names a permission the bot lacks, or deletes rules that aren't there.
        named = {k for k, v in overwrite if v is not None} if overwrite else set()
        if self.refuse or named & self.missing or (not overwrite and who not in self.rules):
            raise discord.Forbidden(MagicMock(status=403, reason=""), "")
        self.rules.pop(who, None)
        if overwrite:
            self.rules[who] = {k: v for k, v in overwrite if v is not None}


class PlainRole(NS):
    __hash__ = object.__hash__


EVERYONE, VIEWERS = PlainRole(id=1, name="@everyone"), PlainRole(id=2, name="Viewers")


def test_lockdown_closes_every_open_channel_and_undoes_exactly():
    async def go():
        db = await memory_db()
        text = FakeChannel(10)
        gated = FakeChannel(11, {EVERYONE: {"read_messages": False}, VIEWERS: {"read_messages": True, "send_messages": True}})
        read_only = FakeChannel(12, {EVERYONE: {"send_messages": False}})
        staff = FakeChannel(13, {EVERYONE: {"read_messages": False}})
        voice = FakeChannel(14)
        channels = {c.id: c for c in (text, gated, read_only, staff, voice)}
        before = {c.id: dict(c.rules) for c in channels.values()}
        guild = NS(text_channels=[text, gated, read_only, staff], voice_channels=[voice], default_role=EVERYONE,
                   roles=[EVERYONE, VIEWERS], get_channel=channels.get, get_role={1: EVERYONE, 2: VIEWERS}.get,
                   me=NS(guild_permissions=discord.Permissions.all()))
        cog = Moderation.__new__(Moderation)
        cog.bot, cog.locking = NS(db=db), False
        ctx = [NS(guild=guild, author="mod", defer=AsyncMock(), send=AsyncMock()) for _ in range(3)]
        await asyncio.gather(*(cog.lockdown.callback(cog, c) for c in ctx[:2]))  # two admins at once
        assert "Locked 3 channels" in ctx[0].send.call_args[0][0] and "already" in ctx[1].send.call_args[0][0]
        for c in (text, gated, voice):
            assert not c.permissions_for(VIEWERS).send_messages
            assert c.overwrites_for(EVERYONE).send_messages_in_threads is False
        assert read_only.rules == before[12] and staff.rules == before[13]
        await cog.lockdown.callback(cog, ctx[2])
        assert {c.id: c.rules for c in channels.values()} == before and await db.get("lockdown") is None
        await db.close()
    asyncio.run(go())


def test_lockdown_works_with_limited_permissions_and_never_gets_stuck():
    async def go():
        db = await memory_db()
        chat, counter = FakeChannel(10, missing=["create_public_threads"]), FakeChannel(14, refuse=True)
        mine = discord.Permissions.all()
        mine.create_public_threads = False
        guild = NS(text_channels=[chat], voice_channels=[counter], default_role=EVERYONE, roles=[EVERYONE],
                   get_channel={10: chat, 14: counter}.get, get_role={1: EVERYONE}.get, me=NS(guild_permissions=mine))
        cog = Moderation.__new__(Moderation)
        cog.bot = NS(db=db)
        for _ in range(3):  # raid after raid, with one channel the bot can never change
            assert "Locked 1 channels" in await cog.toggle_lockdown(guild, "mod")
            assert not chat.permissions_for(EVERYONE).send_messages
            assert "over." in await cog.toggle_lockdown(guild, "mod") and chat.rules == {}
        await db.close()
    asyncio.run(go())


def test_nickname_cannot_loop_voice_rooms():
    async def go():
        db = await memory_db()
        cog = Voice(NS(db=db, is_home=lambda g: True))
        cog.open, cog.close_if_empty = AsyncMock(), AsyncMock()
        trigger, room = MagicMock(id=1), MagicMock(id=2)
        trigger.name, room.name = "➕ Create a Room", "🎧 Create a Room"
        await db.run("INSERT INTO rooms VALUES (2)")
        await cog.on_voice_state_update(MagicMock(), NS(channel=None), NS(channel=trigger))
        await cog.on_voice_state_update(MagicMock(), NS(channel=trigger), NS(channel=room))
        assert cog.open.call_count == 1
        await db.set("lockdown", {"10:1": [None] * 3})
        await cog.on_voice_state_update(MagicMock(), NS(channel=None), NS(channel=trigger))
        assert cog.open.call_count == 1  # no new rooms to post in during a lockdown
        await db.close()
    asyncio.run(go())


def test_sticky_ends_up_at_the_bottom():
    async def go():
        db = await memory_db()
        log = ["note"]
        channel = MagicMock(id=7)

        async def send(text):
            log.append("note")
            return NS(id=len(log))
        channel.send = send
        cog = Community(NS(db=db, is_home=lambda g: True))
        cog.away, cog.stickies = {}, {7: "rules"}

        async def drop(*_):
            log.remove("note")
        cog.drop = drop
        await db.run("INSERT INTO stickies VALUES (7, 1, 'rules')")
        with patch("cogs.community.STICKY_GAP", 0.2):
            jobs = []
            for wait in (0, 0, 0, 0.08, 0):
                await asyncio.sleep(wait)
                log.append("chat")
                message = MagicMock(channel=channel, mentions=[])
                message.author.bot = False
                jobs.append(asyncio.create_task(cog.on_message(message)))
            await asyncio.gather(*jobs)
        assert log[-1] == "note" and log.count("note") == 1
        await db.close()
    asyncio.run(go())


def test_deleted_message_leaves_the_highlights():
    async def go():
        db = await memory_db()
        board = MagicMock()
        board.name = "highlights"
        board.get_partial_message.return_value.delete = AsyncMock()
        cog = Community(NS(db=db, home=MagicMock(text_channels=[board])))
        await db.run("INSERT INTO stars VALUES (1, 100), (2, 200)")
        await cog.on_raw_bulk_message_delete(NS(message_ids={1, 3}))
        board.get_partial_message.assert_called_once_with(100)
        assert [r["message_id"] for r in await db.all("SELECT message_id FROM stars")] == [2]
        await db.close()
    asyncio.run(go())


def test_setting_a_balance_never_leaves_a_hidden_debt():
    async def go():
        db = await memory_db()
        await db.earn(1, gifted=5000)
        cog = Economy(NS(db=db))
        for amount in (0, 300, 9000):
            await cog.qset.callback(cog, NS(send=AsyncMock()), NS(id=1, mention=""), amount)
            row = await db.user(1)
            assert row["total"] == amount and row["coins"] >= 0 and row["gifted"] >= 0
        await db.close()
    asyncio.run(go())


def test_accented_names_fall_back_to_the_username():
    assert cards.printable("José", "jose") == "jose" and cards.printable("Christian", "x") == "Christian"


def test_role_icons_fit_discord():
    for file in (config.ROOT / "assets" / "roles").glob("*.png"):
        with cards.Image.open(file) as icon:
            assert icon.size == (128, 128) and icon.mode == "RGBA" and file.stat().st_size < 256_000


# --- when saving fails ---
def named(name, **extra):
    thing = MagicMock(**extra)
    thing.name = name
    return thing


def test_full_disk_never_repeats_the_everyone_ping():
    async def go():
        db = await memory_db()
        channel = named("live-now", id=5, send=AsyncMock(return_value=NS(id=9)))
        channel.get_partial_message.return_value = MagicMock(edit=AsyncMock())
        guild = MagicMock(text_channels=[channel], roles=[])
        guild.get_channel.return_value = channel
        cog = Live(NS(db=db, home=guild))
        cog.tiktok, cog.twitch, cog.cover = NS(stream={}), NS(stream={}), AsyncMock(return_value=None)
        await db.conn.execute("PRAGMA query_only = ON")
        for _ in range(5):
            with pytest.raises(sqlite3.OperationalError):
                await cog.apply(ON)
        assert channel.send.call_count == 1
        await db.conn.execute("PRAGMA query_only = OFF")
        await cog.apply(ON)
        assert channel.send.call_count == 1 and (await db.get("live"))["message"] == 9 and cog.unsaved is None
        await db.close()
    asyncio.run(go())


def test_full_disk_never_repeats_reminders_or_winners():
    async def go():
        db = await memory_db()
        tools, prizes = Utility.__new__(Utility), Giveaways.__new__(Giveaways)
        tools.bot = prizes.bot = NS(db=db)
        tools.sent, tools.remind_now = set(), AsyncMock()
        prizes.done, prizes.tries, prizes.announce = set(), {}, AsyncMock()
        prizes.bot.home = NS(unavailable=False, get_member=lambda _: True)
        await db.run("INSERT INTO reminders (user_id, channel_id, due, text) VALUES (1, 2, 0, 'x')")
        await db.run("INSERT INTO giveaways VALUES (7, 1, 'x', 1, 0, 0)")
        await db.run("INSERT INTO giveaways VALUES (8, 1, 'y', 1, 0, 0)")
        await db.run("INSERT INTO entries (message_id, user_id) VALUES (8, 5)")
        await db.conn.execute("PRAGMA query_only = ON")
        for _ in range(8):
            await Utility.reminders.coro(tools)
            await Giveaways.check.coro(prizes)
        assert tools.remind_now.call_count == 1 and prizes.announce.call_count == 1 and prizes.done == {7}
        await db.conn.execute("PRAGMA query_only = OFF")
        for _ in range(2):
            await Utility.reminders.coro(tools)
            await Giveaways.check.coro(prizes)
        assert tools.remind_now.call_count == 1 and not tools.sent and not prizes.done
        assert prizes.announce.call_count == 2 and prizes.announce.call_args.args[1] == [5]  # 8 waited until it could save
        assert not await db.all("SELECT * FROM reminders") and not await db.all("SELECT * FROM giveaways WHERE ended = 0")
        await db.close()
    asyncio.run(go())


def test_half_a_save_is_undone():
    async def go():
        db = await memory_db()
        with pytest.raises(sqlite3.Error):
            async with db.writing():
                await db.conn.execute("INSERT INTO tags VALUES ('a', 'b')")
                await db.conn.execute("INSERT INTO nowhere VALUES (1)")
        await db.set("x", 1)  # the next save must not bring the half along
        assert not await db.all("SELECT * FROM tags")
        await db.close()
    asyncio.run(go())


# --- backups ---
def test_backup_comes_back_without_undoing_the_present(tmp_path):
    async def go():
        db = Database(tmp_path / "qwotuh.db")
        await db.connect()
        await db.earn(1, coins=500)
        await db.set("live", {"active": False})
        await db.run("INSERT INTO giveaways VALUES (7, 1, 'x', 1, 5, 0)")
        copy = (await db.backup()).read_bytes()
        await db.earn(1, coins=-500)
        await db.set("live", {"active": True})
        await db.run("INSERT INTO tempbans VALUES (3, 99)")
        with pytest.raises((sqlite3.DatabaseError, OSError)):
            await db.restore(b"not a backup")
        with pytest.raises(sqlite3.DatabaseError):
            await db.restore(gzip.compress(b"not a database either" * 100))
        assert await db.coins(1) == 0  # bad files change nothing
        await db.restore(copy)
        assert await db.coins(1) == 500
        assert await db.get("live") == {"active": True}  # or the stream would be announced again
        assert (await db.one("SELECT ended FROM giveaways"))["ended"] == 1  # or it would be drawn again
        assert (await db.one("SELECT until FROM tempbans WHERE user_id = 3"))["until"] == 99
        assert sorted(p.name for p in tmp_path.iterdir()) == ["backups", "qwotuh.db"]
        await db.close()
    asyncio.run(go())


def test_damaged_database_falls_back_to_the_backup(tmp_path):
    async def go():
        file = tmp_path / "qwotuh.db"
        db = Database(file)
        await db.connect()
        await db.earn(1, coins=500)
        await db.backup()
        await db.close()
        file.write_bytes(b"broken" * 5000)
        db = Database(file)
        await db.connect()
        assert await db.coins(1) == 500 and db.recovered
        await db.close()
        assert len(list(tmp_path.glob("qwotuh.db.damaged-*"))) == 1  # kept, never deleted
    asyncio.run(go())


def test_bad_backups_never_lead_to_an_empty_start(tmp_path):
    async def go():
        file, db = tmp_path / "qwotuh.db", Database(tmp_path / "qwotuh.db")
        await db.connect()
        await db.earn(1, coins=500)
        await db.run("INSERT INTO giveaways VALUES (7, 1, 'x', 1, 5, 0)")  # drawn since the backup
        await db.run("INSERT INTO giveaways VALUES (8, 1, 'x', 1, ?, 0)", time.time() + 9999)
        good = await db.backup()
        await db.close()
        (good.parent / "qwotuh-99990101-000000.db.gz").write_bytes(good.read_bytes()[:50])  # cut short
        (good.parent / "qwotuh-99990102-000000.db.gz").write_bytes(b"")
        for broken in (b"broken" * 5000, b"", None):  # None: stopped halfway through an earlier recovery
            file.unlink() if broken is None else file.write_bytes(broken)
            db = Database(file)
            await db.connect()
            assert await db.coins(1) == 500 and db.recovered == good.name
            assert [r["message_id"] for r in await db.all("SELECT message_id FROM giveaways WHERE ended = 0")] == [8]
            await db.close()
        good.unlink()
        file.write_bytes(b"broken" * 5000)
        for _ in range(2):  # no usable copy: stop, and leave the file for someone to look at
            with pytest.raises(sqlite3.DatabaseError):
                await Database(file).connect()
        assert file.read_bytes() == b"broken" * 5000
    asyncio.run(go())


def test_unfinished_backups_never_push_out_good_ones(tmp_path):
    async def go():
        db = Database(tmp_path / "qwotuh.db")
        await db.connect()
        good = await db.backup()
        with patch("core.db.gzip.compress", side_effect=OSError("no space")):
            with pytest.raises(OSError):
                await db.backup()
        assert [p.name for p in good.parent.iterdir()] == [good.name]
        await db.close()
    asyncio.run(go())


def test_restore_works_when_a_safety_copy_cannot_be_made(tmp_path):
    async def go():
        db = Database(tmp_path / "qwotuh.db")
        await db.connect()
        await db.earn(1, coins=500)
        copy = (await db.backup()).read_bytes()
        await db.earn(1, coins=-500)
        cog = Health(NS(db=db, get_cog=lambda _: NS(load=AsyncMock())))
        with patch.object(db, "backup", side_effect=sqlite3.DatabaseError("damaged")):
            await cog.restore(copy)
        assert await db.coins(1) == 500
        await db.close()
    asyncio.run(go())


def test_backup_moves_everything_to_a_new_host(tmp_path):
    async def go():
        old = Database(tmp_path / "old" / "qwotuh.db")
        await old.connect()
        await old.earn(1, coins=500)
        await old.run("INSERT INTO tempbans VALUES (3, 99)")
        await old.set("lockdown", {"1:2": [None]})
        await old.set("live", {"active": False})
        copy = (await old.backup()).read_bytes()
        await old.close()
        new = Database(tmp_path / "new" / "qwotuh.db")
        await new.connect()
        await new.set("live", {"active": True})  # it already announced a stream
        await new.restore(copy)
        assert await new.coins(1) == 500 and await new.get("lockdown") == {"1:2": [None]}
        assert len(await new.all("SELECT * FROM tempbans")) == 1 and await new.get("live") == {"active": True}
        await new.close()
    asyncio.run(go())


def test_recovery_remembers_the_stream_it_already_announced(tmp_path):
    async def go():
        file, db = tmp_path / "qwotuh.db", Database(tmp_path / "qwotuh.db")
        await db.connect()
        await db.set("live", {"active": False})
        await db.conn.executemany(
            "INSERT INTO gifts VALUES (?, 1, '1', 'x', 'y', 1, 1, NULL, 0)", [(f"{i}" * 50,) for i in range(2000)])
        await db.conn.commit()
        await db.backup()
        await db.set("live", {"active": True})
        page = (await db.one("SELECT rootpage FROM sqlite_master WHERE name = 'gifts'"))[0]
        size = (await db.one("PRAGMA page_size"))[0]
        await db.close()
        with file.open("r+b") as f:  # one bad page in another table
            f.seek((page - 1) * size)
            f.write(b"\0" * size)
        db = Database(file)
        await db.connect()
        assert db.recovered and await db.get("live") == {"active": True}
        await db.close()
    asyncio.run(go())


def test_backup_works_while_others_read(tmp_path):
    async def go():
        db = Database(tmp_path / "qwotuh.db")
        await db.connect()
        for i in range(50):
            await db.run("INSERT INTO tags VALUES (?, 'x')", str(i))
        for _ in range(15):
            await asyncio.gather(*(db.all("SELECT * FROM tags") for _ in range(10)), db.backup(), *(db.one("SELECT * FROM tags") for _ in range(10)))
        await db.close()
    asyncio.run(go())


def test_daily_backup_goes_to_the_owner_once(tmp_path):
    async def go():
        db = Database(tmp_path / "qwotuh.db")
        await db.connect()
        owner = MagicMock(send=AsyncMock())
        cog = Health(NS(db=db, home=None, get_user=lambda _: owner))
        await cog.daily()
        await cog.daily()
        assert owner.send.call_count == 1 and owner.send.call_args.kwargs["file"].filename.endswith(".db.gz")
        await db.close()
    asyncio.run(go())


# --- looking after itself ---
def test_errors_reach_the_owner_once_without_secrets(monkeypatch):
    async def go():
        monkeypatch.setattr(config, "TOKEN", "s3cret")
        owner = MagicMock(send=AsyncMock())
        cog = Health(NS(get_user=lambda _: owner))
        logger = logging.getLogger("test-errors")
        logger.propagate = False
        logger.addHandler(cog.errors)
        try:
            for i in range(3):
                logger.error("Broke %s with s3cret", i)
            logger.error("Attempting a reconnect in 5s")
            await cog.send_errors()
            logger.error("Broke %s with s3cret", 4)
            await cog.send_errors()
            assert owner.send.call_count == 1 and "s3cret" not in owner.send.call_args.args[0]
            assert "reconnect" not in owner.send.call_args.args[0]
            for i in range(20):
                logger.error(f"Different problem {i}")
                await cog.send_errors()
            assert owner.send.call_count == DAILY_MAX
        finally:
            logger.removeHandler(cog.errors)
    asyncio.run(go())


def test_failed_backup_is_reported_and_a_dropped_connection_is_not_fatal():
    async def go():
        owner = MagicMock(send=AsyncMock(side_effect=aiohttp.ClientOSError(104, "reset")))
        cog = Health(NS(get_user=lambda _: owner))
        assert await cog.tell_owner("hi") is False
        cog.send_errors = cog.restart_loops = cog.save_time = AsyncMock(__name__="fine")
        cog.daily = AsyncMock(side_effect=OSError("no space"), __name__="daily")
        logging.getLogger("bot").addHandler(cog.errors)
        try:
            await Health.look_after.coro(cog)
        finally:
            logging.getLogger("bot").removeHandler(cog.errors)
        assert "daily" in "".join(cog.errors.waiting.values())
    asyncio.run(go())


def test_staff_hear_once_when_tiktok_blocks_the_check():
    async def go():
        health = NS(warn=AsyncMock())
        cog = Live(NS(get_cog=lambda _: health))
        for _ in range(BLIND_ROUNDS * 2):
            await cog.watch_checks(None)
        assert health.warn.call_count == 1
        await cog.watch_checks(False)
        await cog.watch_checks(True)
        assert health.warn.call_count == 2 and cog.checked
    asyncio.run(go())


def test_status_names_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    rights = dict.fromkeys(NEEDED, True) | {"ban_members": False}
    channels = [named(n) for n in config.CHANNELS.values() if n != "mod-log"]
    roles = [named(r.name) for r in ROLES if r.name != "Supporter"]
    for role in roles:
        role.is_assignable.return_value = role.name != "Level 50"
    found = " ".join(Health.problems(MagicMock(me=NS(guild_permissions=NS(**rights)), text_channels=channels, roles=roles)))
    assert all(x in found for x in ("ban members", "mod-log", "Supporter", "Level 50")) and "general" not in found
    assert all(hasattr(discord.Permissions, p) for p in NEEDED)


def test_coin_emoji_is_found_by_name(monkeypatch):
    monkeypatch.setattr(config, "COIN", "?")
    coin = MagicMock(__str__=lambda _: "<:qcoin:5>")
    coin.name = "qcoin"
    bot = NS(home=MagicMock(emojis=[named("qcoin_old"), coin]))
    qwotuhbot.QwotuhBot.find_coin(bot)
    assert config.COIN == "<:qcoin:5>"
    bot.home.emojis = []
    qwotuhbot.QwotuhBot.find_coin(bot)
    assert config.COIN == "🪙"


def test_old_coin_is_swapped_once(monkeypatch):
    async def go():
        monkeypatch.setattr(config, "COIN", "?")
        old = named("qcoin", id=config.OLD_COIN_ID, edit=AsyncMock())
        new = named("qcoin", id=5)
        home = MagicMock(emojis=[old], create_custom_emoji=AsyncMock(return_value=new))
        await qwotuhbot.QwotuhBot.make_coin(NS(home=home))
        assert old.edit.call_args.kwargs["name"] == "qcoin_old" and config.COIN == str(new)
        home.emojis = [new]
        await qwotuhbot.QwotuhBot.make_coin(NS(home=home))
        assert home.create_custom_emoji.call_count == 1
        home.emojis = [old]
        home.create_custom_emoji.side_effect = discord.HTTPException(MagicMock(status=400), "no free slots")
        await qwotuhbot.QwotuhBot.make_coin(NS(home=home))
        assert old.edit.call_args.kwargs["name"] == "qcoin"  # back to how it was
    asyncio.run(go())


# --- new videos ---
def video_page(*ids, private=()):
    listed = [{"id": str(i), "desc": f"Video {i}", "coverUrl": "x", "privateItem": i in private} for i in ids]
    data = {"source": {"data": {"/embed/@qwotuh": {"videoList": listed}}}}
    return f'<script id="__FRONTITY_CONNECT_STATE__" type="application/json">{json.dumps(data)}</script>'


def test_socials_show_his_tiktok_numbers():
    async def go():
        info = {"userInfo": {"followerCount": 167900, "heartCount": 16900000}}
        html = f'<script id="__FRONTITY_CONNECT_STATE__" type="application/json">{json.dumps({"source": {"data": {"x": info, "y": 1}}})}</script>'
        fans = read_fans(html)
        assert fans == {"followers": 167900, "likes": 16900000}
        assert [social_art.short(n) for n in (0, 999, 1000, 9999, 167900, 999_999, 16_900_000)] == ["0", "999", "1K", "9.9K", "167.9K", "999.9K", "16.9M"]
        live = NS(fans={}, last={})
        cog, sent = Utility(NS(get_cog={"Live": live}.get)), []
        for live.fans, live.last in (({}, {}), (fans, {"tiktok": True, "twitch": None})):
            ctx = NS(defer=AsyncMock(), send=AsyncMock())
            await Utility.socials.callback(cog, ctx)
            what = ctx.send.call_args.kwargs
            sent.append(what["file"].fp.read())
            assert Image.open(io.BytesIO(sent[-1])).size == (1120, 630) and len(what["view"].children) == 4
        assert sent[0] != sent[1]
        with pytest.raises(StopIteration):
            read_fans(video_page(1))  # kept as it was then
    asyncio.run(go())


def test_new_video_is_posted_once():
    async def go():
        db, now = await memory_db(), int(time.time())
        old, new, newer = (now - 9000 << 32), (now - 600 << 32), (now - 60 << 32)
        channel = named("announcements", send=AsyncMock())
        clips = named("Clip Pings", mention="<@&3>")
        cog = Live(NS(db=db, home=MagicMock(text_channels=[channel], roles=[clips])))
        cog.cover = AsyncMock(return_value=None)
        pinned = now - 10**7 << 32
        await cog.new_videos(read_videos(video_page(pinned, old)))  # the first look only remembers
        channel.send.assert_not_called()
        for _ in range(2):
            await cog.new_videos(read_videos(video_page(pinned, newer, new, old, private={newer})))
        assert channel.send.call_count == 1
        sent = channel.send.call_args
        assert "<@&3>" in sent.args[0] and str(new) in sent.kwargs["embed"].url
        await cog.new_videos(read_videos(video_page(pinned, old)))  # he deleted it
        assert channel.send.call_count == 1
        await cog.new_videos(read_videos(video_page(pinned, newer + 5, newer, new, old)))  # two at once
        texts = [c.args[0] for c in channel.send.call_args_list[1:]]
        assert len(texts) == 2 and "<@&3>" in texts[0] and "<@&3>" not in texts[1]
        await db.close()
    asyncio.run(go())


def test_changed_video_page_is_an_error_not_an_empty_list():
    for html in ("<html></html>", '<script id="__FRONTITY_CONNECT_STATE__">{"source": {"data": {}}}</script>'):
        with pytest.raises(Exception):
            read_videos(html)


# --- hacked accounts and moderation ---
def post(text="", channel=1, files=(), forwards=()):
    return NS(
        content=text, attachments=[NS(size=s) for s in files], 
        message_snapshots=[NS(content=f if isinstance(f, str) else "", attachments=[] if isinstance(f, str) else [NS(size=f)])
                           for f in forwards],
        author=NS(id=1), channel=NS(id=channel),
    )


def test_same_post_in_many_channels_is_a_hacked_account():
    def caught(*posts, gap=5):
        cog = Moderation(None)
        return [cog.is_copied(p, now=100 + i * gap) for i, p in enumerate(posts)][-1]
    every = range(COPY_CHANNELS)
    assert caught(*(post("free nitro http://x.y", c) for c in every))
    assert caught(*(post(files=(123, 456), channel=c) for c in every))
    assert caught(*(post(forwards=["scam"], channel=c) for c in every))
    assert caught(*(post(forwards=[555], channel=c) for c in every))  # the same forwarded picture
    assert not caught(*(post(forwards=[555 + c], channel=c) for c in every))  # three different memes
    assert not caught(*(post("https://tenor.com/view/good-morning-sunshine-gif-12345", c) for c in every))
    assert caught(*(post("https://tenor.com/view/x", c, files=[123]) for c in every))  # a GIF link can't hide a picture
    assert not caught(*(post("gg", c) for c in every))  # short chat
    assert not caught(*(post("http://x.y", 1) for _ in every))  # one channel
    assert not caught(*(post(f"http://x.y/{c}", c) for c in every))  # different links
    assert not caught(*(post("http://x.y", c) for c in every), gap=100)  # spread out


def test_hacked_accounts_are_stopped_once_also_staff():
    async def go(staff, channels, burst):
        cog = Moderation(MagicMock())
        cog.bot.is_home = lambda g: True
        cog.log_action, cog.tell, cog.check_text = AsyncMock(), AsyncMock(), AsyncMock(return_value=False)
        cog.exempt = lambda m: staff

        async def slow(*a, **k):
            await asyncio.sleep(0.01)
        cog.clean_up = AsyncMock(side_effect=slow)
        guild = MagicMock(text_channels=[], roles=[], owner_id=0)
        member = MagicMock(spec=discord.Member, id=1, bot=False, guild=guild, guild_permissions=NS(manage_messages=staff))
        member.timeout = AsyncMock(side_effect=slow)

        def message(c):
            m = post("free nitro http://x.y", c)
            m.author, m.guild = member, guild
            return m
        await asyncio.gather(*(cog.on_message(message(c)) for c in range(channels)))
        assert member.timeout.call_count == cog.clean_up.call_count == cog.log_action.call_count == burst
    asyncio.run(go(False, 10, 1))  # ten channels at once is still one case
    asyncio.run(go(True, 4, 0))  # a mod posting one notice around
    asyncio.run(go(True, 8, 1))


def test_hacked_mod_is_reported_when_a_timeout_is_refused():
    async def go():
        channel = named("mod-log", send=AsyncMock())
        guild = MagicMock(text_channels=[channel], roles=[])
        cog = Moderation(MagicMock())
        cog.clean_up, cog.log_action, cog.tell = AsyncMock(), AsyncMock(), AsyncMock()
        refused = discord.Forbidden(MagicMock(status=403), "no")
        member = MagicMock(id=1, timeout=AsyncMock(side_effect=refused))
        await cog.stop_copies(MagicMock(author=member, guild=guild))
        cog.clean_up.assert_called_once()
        assert "role is too high" in channel.send.call_args.args[0] and cog.log_action.call_args.args[3] == "Posts removed"
    asyncio.run(go())


def test_added_words_are_blocked():
    assert load_words(["banana"]).search("a BANANA here") and not load_words().search("a banana here")
    words = load_words(["b@d!", "$$x"])
    assert words.search("so b@d!") and words.search("a $$x here") and not words.search("xb@d!")


def test_built_in_words_cannot_be_changed_by_command():
    async def go():
        db = await memory_db()
        cog = Moderation(NS(db=db))
        ctx = NS(send=AsyncMock())
        word = next(w.strip() for w in (config.ROOT / "badwords.txt").read_text(encoding="utf-8").splitlines() if len(w.strip()) > 2)
        with pytest.raises(discord.ext.commands.BadArgument):
            await cog.blockword.callback(cog, ctx, word=word)
        await cog.blockword.callback(cog, ctx, word="Banana")
        assert await db.get("words") == ["banana"] and cog.words.search("a banana")
        await cog.blockword.callback(cog, ctx, word="banana")
        assert await db.get("words") == [] and not cog.words.search("a banana")
        await db.close()
    asyncio.run(go())


def test_moderation_by_hand_becomes_a_case():
    async def go():
        mod, does = NS(log_action=AsyncMock()), discord.AuditLogAction
        cog = Logs(NS(user=NS(id=99), is_home=lambda g: True, get_cog=lambda _: mod))
        cog.write = AsyncMock()

        def entry(action, by=5, **after):
            return NS(
                guild=1, user_id=by, action=action, target=NS(id=7), reason=None,
                after=NS(**after), before=NS(name="general"),
            )
        await cog.on_audit_log_entry_create(entry(does.ban, by=99))  # the bot's own /ban is logged already
        mod.log_action.assert_not_called()
        await cog.on_audit_log_entry_create(entry(does.ban))
        await cog.on_audit_log_entry_create(entry(does.member_update, timed_out_until=discord.utils.utcnow()))
        await cog.on_audit_log_entry_create(entry(does.member_update, nick="x"))
        assert [c.args[3].split(" (")[0] for c in mod.log_action.call_args_list] == ["Ban", "Timeout"]
        role = entry(does.member_role_update, roles=[NS(id=3)])
        await cog.on_audit_log_entry_create(role)
        assert "by <@5>" in cog.write.call_args.args[2] and "Added: <@&3>" in cog.write.call_args.args[2]
        cog.write.reset_mock()
        await cog.on_audit_log_entry_create(entry(does.channel_delete))
        await cog.on_audit_log_entry_create(entry(does.role_update, permissions=discord.Permissions(administrator=True)))
        assert [c.args[1] for c in cog.write.call_args_list] == ["Channel deleted", "⚠️ Role became Administrator"]
    asyncio.run(go())


def test_returning_member_keeps_bought_roles_but_never_staff_ones():
    async def go():
        db = await memory_db()
        roles = [named(n) for n in ("Viewers", "Prestige 1", "Moderator", "Clip Pings")]
        tiers = NS(give_tiers=AsyncMock())
        cog = Welcome.__new__(Welcome)
        cog.bot = NS(db=db, is_home=lambda g: True, get_cog=lambda _: tiers)
        guild = MagicMock(roles=roles)
        member = MagicMock(id=1, bot=False, guild=guild, roles=roles, add_roles=AsyncMock())
        await cog.on_member_remove(member)
        member.roles = []
        await cog.give_roles(member)
        assert {r.name for r in member.add_roles.call_args.args} == {"Viewers", "Prestige 1", "Clip Pings"}
        await db.set("roles:1", ["Moderator"])  # even if it ever got saved
        await cog.give_roles(member)
        assert [r.name for r in member.add_roles.call_args.args] == ["Viewers"]
        tiers.give_tiers.assert_called_with(1, quiet=True)
        await db.close()
    asyncio.run(go())


def test_editing_a_message_never_changes_its_highlight():
    async def go():
        db = await memory_db()
        shown = MagicMock(content="⭐ **4** in <#2> by **x1** ([go to message](<u>))\nlook\nhttps://good.com", edit=AsyncMock())
        board = named("highlights", fetch_message=AsyncMock(return_value=shown))
        message = MagicMock(id=3, content="https://scam.com", reactions=[NS(emoji="⭐", count=5)], attachments=[])
        chat = MagicMock(fetch_message=AsyncMock(return_value=message))
        guild = MagicMock(id=1, text_channels=[board])
        guild.get_channel_or_thread.return_value = chat
        await db.run("INSERT INTO stars VALUES (3, 30)")
        await Community(NS(home=guild, db=db)).star(NS(emoji="⭐", guild_id=1, channel_id=2, message_id=3))
        assert shown.edit.call_args.kwargs["content"] == shown.content.replace("**4**", "**5**")
        await db.close()
    asyncio.run(go())


def test_highlights_show_a_player_for_videos_and_links():
    def clip(text="", *kinds, spoiler=False):
        files = [NS(content_type=k, url=f"https://cdn/{k}", is_spoiler=lambda: spoiler) for k in kinds]
        return NS(content=text, attachments=files, message_snapshots=[])
    assert Community.playable(clip("", "video/mp4")) == "https://cdn/video/mp4"
    assert Community.playable(clip("lol https://tiktok.com/@qwotuh/video/1 look")) == "https://tiktok.com/@qwotuh/video/1"
    forward = NS(content="", attachments=[], message_snapshots=[clip("wow", "video/mp4")])
    assert Community.playable(forward) == "https://cdn/video/mp4"
    for hidden in (clip("", "video/mp4", spoiler=True), clip("||https://x.y||"), clip("https://x.y", "image/png"), clip("gg")):
        assert Community.playable(hidden) is None


# --- the whole bot ---
def test_messages_never_run_commands():
    async def go():
        bot = qwotuhbot.QwotuhBot()
        bot.process_commands = AsyncMock()
        await bot.on_message(NS(content="!ping"))
        bot.process_commands.assert_not_called()
    asyncio.run(go())


def test_every_cog_loads(tmp_path, monkeypatch):
    async def go():
        monkeypatch.setattr(qwotuhbot.config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(qwotuhbot.config, "GUILD_ID", 1)
        bot = qwotuhbot.QwotuhBot()
        bot.tree.sync = AsyncMock()
        async with bot:
            await bot.setup_hook()
            assert len(bot.cogs) == len(qwotuhbot.COGS)
            commands = bot.tree.get_commands(guild=discord.Object(1))
            assert len(commands) == len({c.name for c in commands}) > 30
            for command in commands:
                command.to_dict(bot.tree)  # raises if Discord would reject the shape
            assert "drop:grab" in {b.custom_id for v in bot.persistent_views for b in v.children}
            assert bot.get_cog("Drops").tidy.is_running()
    asyncio.run(go())


# --- shop ---
class ShopRole:
    """Orders like Discord's: by position, then by who's newest."""
    def __init__(self, guild, id, position, name, color=0, icon=None):
        self.guild, self.id, self.position, self.name, self.color, self.icon = guild, id, position, name, discord.Color(color), icon
        self.mention = f"<@&{id}>"
    def is_default(self):
        return self.position == 0
    def __lt__(self, other):
        return (self.position, -self.id) < (other.position, -other.id)
    def __ge__(self, other):
        return not self < other
    async def edit(self, name, color=None, display_icon=None, reason=None):
        self.name, self.icon = name, display_icon or self.icon
        self.color = self.color if color is None else discord.Color(int(color))
    async def delete(self, reason=None):
        self.guild.by_id.pop(self.id)
        for m in self.guild.members.values():
            m.mine.discard(self.id)


class ShopGuild:
    name, features, emoji_limit = "Qwotuh's Server", ["ROLE_ICONS"], 50

    def __init__(self):
        self.by_id, self.members, self.ids, self.unavailable = {}, {}, itertools.count(100), False
        for i, name in enumerate(["@everyone", "Viewers", "Prestige 1", "Master Prestige", "Moderator", "Admin", "Bot", "Owner"]):
            self.by_id[i] = ShopRole(self, i, i, name, 0x111111 * (i % 7))
        self.me = NS(top_role=self.by_id[6])
        self.posts, self.emojis = {}, []
        self.modlog = named("mod-log", id=7, send=AsyncMock(side_effect=self.post), fetch_message=AsyncMock(side_effect=self.fetch),
                            get_partial_message=lambda id: NS(jump_url=f"https://discord.com/{id}"))
        self.general = named("general", id=8, send=AsyncMock())
        self.text_channels = [self.modlog, self.general]
    async def post(self, *_, file=None, view=None, **__):
        data = file.fp.read() if file else None
        post = NS(id=next(self.ids), components=["buttons"] if view else [], embeds=[], guild=self, attachments=[NS(read=AsyncMock(return_value=data))])
        self.posts[post.id] = post
        return post
    async def fetch(self, id):
        if id not in self.posts:
            raise discord.NotFound(NS(status=404, reason="gone"), "gone")
        return self.posts[id]
    @property
    def roles(self):
        return sorted(self.by_id.values())
    async def fetch_roles(self):
        return list(self.by_id.values())
    def get_role(self, id):
        return self.by_id.get(id)
    def get_member(self, id):
        return self.members.get(id)
    async def fetch_member(self, id):
        return self.members[id]
    def get_emoji(self, id):
        return next((e for e in self.emojis if e.id == id), None)
    async def create_custom_emoji(self, name, image, reason=None):
        emoji = NS(id=next(self.ids), name=name, image=image, animated=False)
        emoji.delete = AsyncMock(side_effect=lambda reason: self.emojis.remove(emoji))
        self.emojis.append(emoji)
        return emoji
    async def create_role(self, name, color, display_icon=None, reason=None):
        role = ShopRole(self, next(self.ids), 1, name, color, display_icon)
        self.by_id[role.id] = role
        return role
    async def edit_role_positions(self, positions, reason=None):
        assert not any(r.is_default() for r in positions)
        for role, at in positions.items():
            role.position = at
    def names(self):
        return [r.name for r in self.roles]


class ShopMember:
    bot, name, display_name, mention, display_avatar = False, "x", "x", "<@1>", NS(url="https://x")

    def __init__(self, guild, id, *roles):
        self.guild, self.id, self.mine, self.send, self.fail = guild, id, set(roles), AsyncMock(), None
        guild.members[id] = self
    @property
    def roles(self):
        return [r for r in self.guild.roles if r.id in self.mine]
    def get_role(self, id):
        return self.guild.get_role(id) if id in self.mine else None
    async def add_roles(self, *roles, reason=None):
        if self.fail:
            raise self.fail
        self.mine |= {r.id for r in roles}
    async def remove_roles(self, *roles, reason=None):
        self.mine -= {r.id for r in roles}


async def open_shop():
    db, guild = await memory_db(), ShopGuild()
    cogs = {name: NS(blocked=lambda text: "slur" in text, write=AsyncMock()) for name in ("Moderation", "Logs")}
    bot = NS(db=db, home=guild, get_cog=cogs.get, get_user=guild.get_member, on_slash_error=AsyncMock())
    cogs["Shop"], cogs["Games"] = Shop(bot), Games(bot)
    return db, guild, cogs["Shop"]


def press(shop, member, private=False, opened_by=None):
    """Someone using a button under the shop."""
    return NS(
        user=member, client=shop.bot, permissions=NS(moderate_members=True),
        message=NS(flags=NS(ephemeral=private), interaction_metadata=opened_by and NS(user=opened_by)),
        response=NS(defer=AsyncMock(), send_modal=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock(), is_done=lambda: True),
        followup=NS(send=AsyncMock()), edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
    )


def forbidden():
    return discord.Forbidden(NS(status=403, reason="no"), "no")


def test_shop_pages_are_complete():
    async def go():
        db, guild, shop = await open_shop()
        member, seen = ShopMember(guild, 1), []
        labels = lambda view: [b.item.label for b in view.children]
        assert labels((await shop.panel())["view"]) == ["For you", "Prestige"]  # nothing he hasn't agreed to
        assert labels((await shop.counter(member, "you"))["view"])[:3] == ["For you", "Prestige", "Name color"]
        with pytest.raises(commands.BadArgument):
            await shop.sell(press(shop, member), "dare", AsyncMock())
        await Shop.shopitem.callback(shop, NS(send=AsyncMock()), "shoutout")
        assert labels((await shop.panel())["view"]) == ["For you", "On stream", "Prestige"]
        await db.set("shop_off", [])
        draw = ImageDraw.Draw(Image.new("RGB", (9, 9)))
        for tab in TABS:
            picture = Image.open((await shop.picture(tab)).fp)
            assert picture.size == (shop_art.W, shop_art.H)
            page = await shop.counter(member, tab)
            rows = [len(row["components"]) for row in page["view"].to_components()]
            assert max(rows) <= 5 and len(rows) <= 5
            seen += [button.item.custom_id for button in page["view"].children]
        assert all(ShopButton.__discord_ui_compiled_template__.fullmatch(i) for i in seen)
        assert {i.split(":")[2] for i in seen if ":buy:" in i} == {*ITEMS, "prestige"}
        for key, item in ITEMS.items():  # nothing gets cut off with "…" on its card
            for words, size in ((item.name, shop_art.NAME), (item.note, shop_art.NOTE)):
                assert cards.fit(draw, words, size, 335)[1].size == size, words  # full size, so it can be read on a phone
            assert key in ("boost", "party", "box") or len(shop.form(key).to_dict()["title"]) <= 45
        worth = sum((ITEMS["boost"].price if prize == BOOST else prize) * n for prize, n in BOX.items()) / sum(BOX.values())
        assert sum(BOX.values()) == 1000 and 0.8 < worth / BOX_PRICE < 0.95
        first = shop.drawn["you"][1]
        await Shop.shopitem.callback(shop, NS(send=AsyncMock()), "party")
        await shop.picture("you")
        assert shop.drawn["you"][1] != first
        assert [b.item.label for b in (await shop.counter(member, "you"))["view"].children if b.item.disabled] == ["Coin party"]
        with pytest.raises(commands.BadArgument):
            await shop.sell(press(shop, member), "party", AsyncMock())
        await db.close()
    asyncio.run(go())


def test_shop_buttons_open_the_right_thing():
    async def go():
        db, guild, shop = await open_shop()
        me, other = ShopMember(guild, 1), ShopMember(guild, 2)
        mine, theirs = press(shop, me, opened_by=me), press(shop, me, opened_by=other)
        await ShopButton("tab", "stream").callback(mine)
        await ShopButton("tab", "stream").callback(theirs)  # opens their own instead of changing someone else's
        assert mine.edit_original_response.await_count == 1 and not theirs.edit_original_response.await_count
        assert theirs.followup.send.call_args.kwargs["ephemeral"]
        await ShopButton("buy", "color").callback(mine)  # no coins yet
        assert "costs 10,000" in str(shop.bot.on_slash_error.call_args.args[1]) and not mine.response.send_modal.await_count
        await db.earn(1, gifted=200_000)
        await ShopButton("buy", "box").callback(mine)
        assert "Gift coins" in str(shop.bot.on_slash_error.call_args.args[1])
        await ShopButton("buy", "color").callback(mine)
        form = mine.response.send_modal.call_args.args[0]
        form.children[0].component._values = ["Pink"]
        form.children[1].component._value = ""
        await form.on_submit(sent := press(shop, me, opened_by=me))
        assert me.roles[-1].name == "Color #F472B6" and await db.coins(1) == 190_000
        assert "190,000" in sent.edit_original_response.call_args.kwargs["content"]
        await ShopButton("buy", "prestige").callback(mine)
        sure = mine.followup.send.call_args.kwargs["view"]
        yes = press(shop, me, private=True)
        await sure.yes.callback(yes)
        await sure.yes.callback(yes)  # double click
        assert "Prestige 1" in [r.name for r in me.roles] and await db.coins(1) == 140_000
        await db.close()
    asyncio.run(go())


def test_prestige_is_paid_back_when_the_role_fails():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        await db.earn(1, coins=PRESTIGE_PRICE - 10, gifted=10)
        member.fail = forbidden()
        with pytest.raises(discord.Forbidden):
            await shop.buy_prestige(member, 1)
        data = await db.user(1)
        assert (data["coins"], data["gifted"]) == (PRESTIGE_PRICE - 10, 10) and not member.mine
        member.fail = None
        with pytest.raises(commands.BadArgument):  # one at a time, in order
            await shop.buy_prestige(member, 10)
        await shop.buy_prestige(member, 1)
        assert await db.coins(1) == 0 and [r.name for r in member.roles] == ["Prestige 1"]
        assert await db.get("roles:1") == ["Prestige 1"] and shop.next_rank(member) == 2
        await db.close()
    asyncio.run(go())


def test_bought_colors_show_over_ranks_but_stay_under_the_mods():
    async def go():
        db, guild, shop = await open_shop()
        one, two, mod = ShopMember(guild, 1, 3), ShopMember(guild, 2), ShopMember(guild, 3, 4)
        price = ITEMS["color"].price
        for who in (1, 2, 3):
            await db.earn(who, gifted=price * 2)
        await shop.buy_color(one, "Pink")
        await shop.buy_color(two, "", f"#{COLORS['Pink']:06x}")
        assert guild.names() == ["@everyone", "Viewers", "Prestige 1", "Master Prestige", "Color #F472B6", "Moderator", "Admin", "Bot", "Owner"]
        assert one.roles[-1] is two.roles[-1] and await db.coins(1) == price  # one shared role
        for who in (one, mod):  # already has it, or wouldn't see it
            with pytest.raises(commands.BadArgument):
                await shop.buy_color(who, "Pink")
        await shop.buy_color(one, "Blue")
        assert one.roles[-1].name == "Color #3B82F6" and "Color #F472B6" in guild.names() and await db.coins(1) == 0
        with pytest.raises(commands.BadArgument):  # can't pay
            await shop.buy_color(one, "Red")
        await shop.buy_color(two, "off")
        assert "Color #F472B6" not in guild.names() and not two.mine
        await shop.buy_color(two, "Pink")  # off and on again costs nothing
        assert two.roles[-1].name == "Color #F472B6" and await db.coins(2) == price
        await db.close()
    asyncio.run(go())


def test_color_someone_already_paid_for_is_given_back_free():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        await db.earn(1, coins=ITEMS["color"].price)
        await shop.buy_color(member, "Pink")
        await guild.get_role(max(member.mine)).delete()
        await shop.buy_color(member, "Pink")
        assert member.roles[-1].name == "Color #F472B6" and await db.coins(1) == 0
        await db.close()
    asyncio.run(go())


def test_failed_role_leaves_nothing_behind():
    async def go():
        db, guild, shop = await open_shop()
        member, before, price = ShopMember(guild, 1), guild.names(), ITEMS["role"].price
        await db.earn(1, coins=price)
        member.fail = forbidden()
        for buy in (shop.buy_color(member, "Pink"), shop.buy_role(member, "Cool")):
            with pytest.raises(discord.Forbidden):
                await buy
        member.fail = None
        guild.edit_role_positions = AsyncMock(side_effect=forbidden())
        with pytest.raises(discord.Forbidden):
            await shop.buy_role(member, "Cool")
        assert guild.names() == before and await db.coins(1) == price and not await db.all("SELECT * FROM perks")
        for i in range(ROLE_LIMIT):
            guild.by_id[1000 + i] = ShopRole(guild, 1000 + i, 1, f"r{i}")
        with pytest.raises(commands.BadArgument):
            await shop.buy_role(member, "Cool")
        assert await db.coins(1) == price
        await db.close()
    asyncio.run(go())


def test_own_role_lasts_a_month_and_can_be_extended():
    async def go():
        db, guild, shop = await open_shop()
        member, other = ShopMember(guild, 1), ShopMember(guild, 2)
        await db.earn(1, coins=ITEMS["role"].price * 3)
        await db.earn(2, coins=ITEMS["color"].price)
        await shop.buy_color(other, "Pink")
        await shop.buy_role(member, "Night Owl", "Gold", "", "🦉")
        assert guild.names()[3:7] == ["Master Prestige", "Night Owl", "Color #F472B6", "Moderator"]
        first = await shop.perk(1, "role")
        await shop.buy_role(member, "Early Bird")
        row = await shop.perk(1, "role")
        assert row["role_id"] == first["role_id"] and 29 * 86400 < row["until"] - first["until"] < 31 * 86400
        role = member.roles[-1]
        assert (role.name, role.color.value, role.icon) == ("Early Bird", COLORS["Gold"], "🦉")
        await shop.expire.coro(shop)
        assert "Early Bird" in guild.names()
        await db.run("UPDATE perks SET until = ? WHERE kind = 'role'", time.time() - 1)
        await shop.expire.coro(shop)
        assert "Early Bird" not in guild.names() and not member.mine and other.mine and not await shop.perk(1, "role")
        assert "Early Bird" in member.send.call_args.args[0]
        for icon in ("x", "<:pepe:1>"):
            with pytest.raises(commands.BadArgument):
                await shop.buy_role(member, "Back", icon=icon)
        await shop.buy_role(member, "Back")  # staff delete it, so the next one is new
        role = member.roles[-1]
        await role.delete()
        await shop.on_guild_role_delete(role)
        assert not await shop.perk(1, "role") and await shop.perk(2, "color")
        await db.close()
    asyncio.run(go())


def test_own_role_never_looks_like_a_real_one():
    guild = ShopGuild()
    for name in ("Moderator", "🛡️ moderator", "Head Admin", "HeadAdmin", "A D M I N", "mod", "mods", "Admin1", "4dmin", "m0d", "Móderator",
                 "Аdmin", "Моd", "Qwotuh's bestie", "realqwotuh", "Viewers!", "chads", "Level 5", "MasterPrestige", "Owner",
                 "co-owner", "ᴍᴏᴅᴇʀᴀᴛᴏʀ", "ᴀᴅᴍɪɴ", "Admın", "\u039c\u039fD", "🅰🅳🅼🅸🅽", "Prestige 1²", "Master Prestigeé", "Viewers²", "Head Ad\ufe0fmin", "Trial M\u034fod", "Mođ", "Ｍｏｄ", "Mo​d", "​", "  ", "<:crown:123>"):
        with pytest.raises(commands.BadArgument):
            clean_name(guild, name, None)
    for name in ("Bad Minion", "Badminton Champ", "Modern Art", "Debbie Downer", "Robot", "José", "🔥", "夜", "ᴠɪʙᴇs", "24:7 grind",
                 "👨‍👩‍👧 family", "🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"):
        assert clean_name(guild, f" {name} ", None) == name
    own = ShopRole(guild, 50, 1, "Night Owl")
    guild.by_id[50], guild.by_id[51] = own, ShopRole(guild, 51, 1, "Игрок 1")
    assert clean_name(guild, "Король 1", None) == "Король 1"
    assert clean_name(guild, "night owl", own) == "night owl"


def test_colors_people_type():
    assert read_color("Pink") == COLORS["Pink"] and read_color("Pink", " 7c3aed ") == 0x7C3AED and read_color("", "#000000") == 1
    assert read_color("") == 0
    for wrong in ("#fff", "blurple", "#7C3AEDFF"):
        with pytest.raises(commands.BadArgument):
            read_color("", wrong)


def test_order_is_settled_exactly_once():
    async def go():
        db, guild, shop = await open_shop()
        member, price = ShopMember(guild, 1), ITEMS["shoutout"].price
        await db.earn(1, coins=price * 2 - 500, gifted=500)
        order = lambda text, key="shoutout": shop.order(member, text, key)
        with pytest.raises(commands.BadArgument):
            await order("a slur")
        await order("hi *mom* [me](https://x.co)")
        assert guild.modlog.send.call_args.kwargs["silent"] and str(config.STREAMER_ID) not in guild.modlog.send.call_args.args[0]
        with pytest.raises(commands.BadArgument):  # one at a time
            await order("again")
        assert await db.coins(1) == price
        await shop.on_went_live()
        reminder = guild.modlog.send.call_args
        assert str(config.STREAMER_ID) in reminder.args[0] and "hi \\*mom\\*" in reminder.kwargs["embed"].description
        assert "](https://x.co" not in reminder.kwargs["embed"].description
        post = (await db.one("SELECT message_id FROM orders"))[0]
        assert await shop.close_order(post, refund=True) and not await shop.close_order(post, refund=False)
        data = await db.user(1)
        assert (data["coins"], data["gifted"]) == (price * 2 - 500, 500)  # the same kinds of coins
        await db.set("live", {"active": True})
        await order("now")
        assert str(config.STREAMER_ID) in guild.modlog.send.call_args.args[0] and not guild.modlog.send.call_args.kwargs["silent"]
        post = (await db.one("SELECT message_id FROM orders"))[0]
        await shop.on_raw_message_delete(NS(message_id=post + 1))
        assert await db.coins(1) == price
        await shop.on_raw_bulk_message_delete(NS(message_ids={post, 5}))
        assert await db.coins(1) == price * 2
        guild.modlog.send.side_effect = forbidden()
        with pytest.raises(discord.Forbidden):
            await order("third")
        assert await db.coins(1) == price * 2 and not await db.all("SELECT * FROM orders")
        await db.close()
    asyncio.run(go())


def test_two_open_questions_never_charge_twice_for_one_rank():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        pressed = copy.copy(member)  # Discord's buttons only know the roles from when they were pressed
        pressed.mine = frozenset()
        await db.earn(1, coins=PRESTIGE_PRICE * 2)
        questions = []
        for _ in range(2):
            click = press(shop, pressed, private=True)
            await ShopButton("buy", "prestige").callback(click)
            questions.append((click, click.followup.send.call_args.kwargs["view"]))
        (click, first), (_, second) = questions
        await first.yes.callback(press(shop, pressed, private=True))
        with pytest.raises(commands.BadArgument, match="already have"):
            await second.yes.callback(press(shop, pressed, private=True))
        assert await db.coins(1) == PRESTIGE_PRICE
        page = click.edit_original_response.call_args.kwargs
        assert [b.item.label for b in page["view"].children][-1] == "Buy Prestige 2 for 100,000" and page["attachments"]
        await db.close()
    asyncio.run(go())


def test_box_stays_private_in_a_private_shop():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        await db.earn(1, coins=BOX_PRICE * 2)
        for private in (True, False):
            click, yes = press(shop, member, private=private, opened_by=member), press(shop, member, private=True)
            await ShopButton("buy", "box").callback(click)
            with quick(), patch("random.choices", return_value=[1_000]):
                await click.followup.send.call_args.kwargs["view"].yes.callback(yes)
            assert yes.followup.send.call_args.kwargs["ephemeral"] is private
            assert f"{await db.coins(1):,}" in click.edit_original_response.call_args.kwargs["content"]
            await db.earn(1, coins=BOX_PRICE)
        await db.close()
    asyncio.run(go())


def test_order_never_gets_stuck_when_its_post_is_gone():
    async def go():
        db, guild, shop = await open_shop()
        await db.earn(2, coins=ITEMS["emoji"].price)
        await shop.order(ShopMember(guild, 2), "bigred", "emoji")
        guild.posts.clear()
        await shop.on_went_live()
        assert await db.coins(2) == ITEMS["emoji"].price
        guild.modlog.send.assert_awaited_once()
        member, price = ShopMember(guild, 1), ITEMS["song"].price
        await db.earn(1, coins=price)
        await shop.order(member, "a song", "song")
        guild.posts.clear()  # deleted while the bot was off
        await shop.order(member, "another song", "song")  # paid with the refund
        assert await db.coins(1) == 0 and len(await db.all("SELECT * FROM orders")) == 1
        next(iter(guild.posts.values())).components = []  # already marked, but never saved
        guild.modlog.send.reset_mock()
        await shop.on_went_live()
        guild.modlog.send.assert_not_called()
        assert await db.coins(1) == 0 and not await db.all("SELECT * FROM orders")
        await db.earn(1, coins=price)
        await shop.order(member, "a third song", "song")
        post = list(guild.posts.values())[-1]
        post.components, post.embeds = [], [discord.Embed().set_footer(text="Refunded, marked by a mod")]
        await shop.on_went_live()  # the refund was lost when an old backup was restored
        assert await db.coins(1) == price and not await db.all("SELECT * FROM orders")
        await db.close()
    asyncio.run(go())


def test_bought_emoji_waits_for_a_mod_and_leaves_after_a_month():
    async def go():
        db, guild, shop = await open_shop()
        member, picture = ShopMember(guild, 1), io.BytesIO()
        Image.new("RGB", (900, 600), "red").save(picture, "PNG")
        upload = lambda data: NS(size=len(data), read=AsyncMock(return_value=data))
        await db.earn(1, coins=ITEMS["emoji"].price * 2)
        for name, data in (("no spaces", picture.getvalue()), ("qcoin", picture.getvalue()), ("fine", b"not a picture")):
            with pytest.raises(commands.BadArgument):
                await shop.buy_emoji(member, name, upload(data))
        assert await db.coins(1) == ITEMS["emoji"].price * 2
        await shop.buy_emoji(member, "bigred", upload(picture.getvalue()))
        assert not guild.emojis
        post = next(iter(guild.posts.values()))
        make, guild.create_custom_emoji = guild.create_custom_emoji, AsyncMock(side_effect=forbidden())
        with pytest.raises(discord.Forbidden):
            await shop.close_order(post.id, False, post)
        guild.create_custom_emoji = make
        assert await shop.close_order(post.id, False, post)  # so it can be tried again
        assert Image.open(io.BytesIO(guild.emojis[0].image)).size == (128, 85) and guild.emojis[0].name == "bigred"
        with pytest.raises(commands.BadArgument):  # one each
            await shop.buy_emoji(member, "second", upload(picture.getvalue()))
        await db.run("UPDATE perks SET until = 1")
        await shop.expire.coro(shop)
        assert not guild.emojis and not await db.all("SELECT * FROM perks") and "bigred" in member.send.call_args.args[0]
        await db.close()
    asyncio.run(go())


def test_double_xp_and_coin_party():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        await db.earn(1, coins=ITEMS["boost"].price * 2 + ITEMS["party"].price * 2)
        for _ in range(2):  # the second one adds on to the first
            await shop.buy_boost(member)
            await shop.buy_party(member)
        now = time.time()
        assert 47 * 3600 < (await shop.perk(1, "boost"))["until"] - now < 49 * 3600
        assert 1.9 * 3600 < await db.get("double_until") - now < 2.1 * 3600 and await db.coins(1) == 0
        assert guild.general.send.await_count == 2
        await db.set("doublecoins", True)
        with pytest.raises(commands.BadArgument, match="already on"):
            await shop.buy_party(member)
        await db.set("doublecoins", False)
        shop.bot.is_home = lambda g: True
        economy, say = Economy(shop.bot), AsyncMock()
        with patch("random.randint", return_value=20):
            await economy.chat(1, say)
            await economy.chat(1, say)  # too soon
        assert (await db.user(1))["xp"] == 40 and await db.coins(1) == 200
        await db.close()
    asyncio.run(go())


def test_bought_roles_come_back_on_rejoin():
    async def go():
        db, guild, shop = await open_shop()
        member = ShopMember(guild, 1)
        await db.earn(1, coins=ITEMS["color"].price)
        await shop.buy_color(member, "Pink")
        await shop.add_boost(1)
        member.mine = set()
        ShopRole.is_assignable = lambda self: self < self.guild.me.top_role
        cog = Welcome.__new__(Welcome)
        cog.bot = NS(db=db, get_cog=lambda _: NS(give_tiers=AsyncMock()))
        await cog.give_roles(member)
        assert {r.name for r in member.roles} == {"Viewers", "Color #F472B6"}
        await db.close()
    asyncio.run(go())


# --- /coins ---
def test_coins_shows_what_they_are_kept_in():
    async def go():
        db, guild, shop = await open_shop()
        cog, games = Economy(shop.bot), shop.bot.get_cog("Games")
        cog.photo, games.reveal = AsyncMock(return_value=("x", None)), AsyncMock()
        me, admin = ShopMember(guild, 1), ShopMember(guild, 2)
        me.guild_permissions, admin.guild_permissions = NS(administrator=False), NS(administrator=True)
        await db.earn(1, coins=1200, gifted=50)
        await db.earn(2, coins=9000)
        for member, total, line, text in ((None, 1250, "#1 on the leaderboard", "50 of them"), (admin, 9000, "Spend them in the /shop", "9,000"),
                                          (ShopMember(guild, 3), 0, "Chat, use /daily or grab a drop to fill it", "**0**")):
            await Economy.coins.callback(cog, NS(author=me, guild=guild, defer=AsyncMock(), send=AsyncMock()), member)
            _, moving, still, said = games.reveal.call_args.args
            assert moving.args[2:] == still.args[2:] == (total, line) and text in said and ("gifts" in said) == (total == 1250)
        await db.close()
    asyncio.run(go())


def test_every_stash_has_its_picture():
    photo = (config.ROOT / "assets" / "bot" / "avatar.png").read_bytes()
    least = [s[0] for s in stash_art.STASHES]
    assert least == sorted(set(least)) and least[:2] == [0, 1]
    for coins, at in [(n, i) for i, n in enumerate(least)] + [(n - 1, i) for i, n in enumerate(least[1:])] + [(10**9, len(least) - 1)]:
        assert stash_art.level(coins) == at
    for coins in (0, 1, 5000, 10**9):
        still = Image.open(stash_art.counted(photo, "W" * 32, coins, "#1 on the leaderboard"))
        data, seconds = stash_art.count(photo, "W" * 32, coins, "#1 on the leaderboard")
        moving = Image.open(io.BytesIO(data))
        assert still.size == (1120, 630) and "loop" not in moving.info and len(data) < 3_000_000 and seconds < 4
        moving.seek(moving.n_frames - 1)
        apart = ImageChops.difference(moving.convert("RGB"), still.convert("RGB").reduce(2)).convert("L").crop((20, 110, 280, 220))
        assert ImageStat.Stat(apart).mean[0] < 12  # it ends on the same number


# --- leaderboard ---
def test_leaderboard_leaves_out_admins_and_shows_your_own_place():
    async def go():
        db, guild, shop = await open_shop()
        cog = Economy(shop.bot)
        red = cards.png(Image.new("RGB", (64, 64), "red")).getvalue()
        for i in range(1, 16):
            member = ShopMember(guild, i)
            member.display_name = member.name = f"member{i}"
            member.guild_permissions = NS(administrator=i == 1)
            asset = NS(url=f"https://x/{i}", read=AsyncMock(return_value=red))
            if i == 3:  # fails once
                asset.read.side_effect = [discord.NotFound(NS(status=404, reason="gone"), "gone"), red, red]
            member.display_avatar = NS(replace=lambda asset=asset, **_: asset)
            await db.earn(i, coins=100_000 - i * 1000, gifted=i, xp=i * 100)
        await db.earn(99, coins=10**9)  # left the server
        assert [m.id for m, _ in await cog.ranking(guild, "coins")] == list(range(2, 16))
        assert [m.id for m, _ in await cog.ranking(guild, "xp")] == list(range(15, 1, -1))

        async def spots(viewer, by="coins"):
            with patch("cogs.economy.board_art.board", return_value=io.BytesIO()) as draw:
                page = await cog.board(guild.members[viewer], by)
            return page["content"], [(p["place"], p["name"], p["value"], p["me"]) for p in draw.call_args.args[0]]
        line, seen = await spots(15)
        assert line == "You're **#14** of 14." and seen[0] == (1, "member2", "98,002", False)
        assert len(seen) == 11 and seen[-1] == (14, "member15", "85,015", True)
        line, seen = await spots(2)
        assert line == "You're **#1** of 14." and seen[0][3] and seen[-1][:2] == (11, "member12")
        line, seen = await spots(1)
        assert "Admins" in line and not any(me for *_, me in seen) and "member1" not in [name for _, name, *_ in seen]
        assert guild.members[3].display_avatar.replace().read.await_count == 2  # tried again, then kept
        assert (await spots(15, "xp"))[1][0][2] == "Level 5"

        page = await cog.board(guild.members[4], "coins")  # drawn for real
        assert Image.open(page["file"].fp).size[0] == 1200 and guild.members[5].display_avatar.replace().read.await_count == 1
        await db.run("DELETE FROM users WHERE user_id > 3")
        assert Image.open((await cog.board(guild.members[4], "xp"))["file"].fp).size[0] == 1200
        await db.run("DELETE FROM users")
        assert "file" not in await cog.board(guild.members[4], "coins")
        await db.close()
    asyncio.run(go())


def test_leaderboard_buttons_only_change_your_own():
    async def go():
        db, guild, shop = await open_shop()
        cogs, me, other = {"Economy": Economy(shop.bot)}, ShopMember(guild, 1), ShopMember(guild, 2)
        shop.bot.get_cog = cogs.get
        assert PRESTIGE_PRICE % 1000 == 0  # the picture says 50K
        cogs["Economy"].board = AsyncMock(side_effect=lambda member, by: {"content": by, "view": Board(by), "file": NS()})
        mine, not_mine = press(shop, me, opened_by=me), press(shop, me, opened_by=other)
        levels = next(b for b in Board().children if b.label == "Levels")
        await levels.callback(mine)
        await levels.callback(not_mine)
        assert mine.edit_original_response.call_args.kwargs["content"] == "xp" and not mine.followup.send.await_count
        assert len(mine.edit_original_response.call_args.kwargs["attachments"]) == 1
        assert not_mine.followup.send.call_args.kwargs["ephemeral"] and not not_mine.edit_original_response.await_count
        assert Board().is_persistent()
        cogs["Economy"].board = AsyncMock(return_value={"content": "Nobody yet.", "view": Board()})
        await levels.callback(mine)
        assert mine.edit_original_response.call_args.kwargs["attachments"] == []
        await db.close()
    asyncio.run(go())


# --- games ---
def quick():
    """Games without the wait."""
    return patch("cogs.games.asyncio.sleep", AsyncMock())


def test_games_settle_before_the_animation():
    async def go():
        db, guild, shop = await open_shop()
        games, member = shop.bot.get_cog("Games"), ShopMember(guild, 1)
        await db.earn(1, coins=1000, gifted=5000)
        shown_at = []

        async def show(**what):
            shown_at.append((await db.coins(1), [f.filename for f in what.get("attachments", [])], what.get("view")))
        with quick(), patch("random.random", return_value=0.1):
            await games.flip(member, 1000, show)
        assert [s[:2] for s in shown_at] == [(7000, ["game.gif"]), (7000, ["result.png"])]
        again = shown_at[-1][2]
        stranger = NS(user=NS(id=2), response=NS(send_message=AsyncMock()))
        assert not await again.interaction_check(stranger)
        click = press(shop, member)
        with quick(), patch("random.random", return_value=0.9):
            await again.children[1].callback(click)  # double it
            await again.children[1].callback(click)
        assert await db.coins(1) == 5000 and click.edit_original_response.await_count == 2
        await db.earn(1, coins=700)
        with quick(), patch("random.random", return_value=0.9):
            await games.flip(member, 100, show)
            assert len(shown_at[-1][2].children) == 2
            await games.flip(member, 400, show)
        assert [b.label for b in shown_at[-1][2].children] == ["Flip again"]  # 200 left, so no doubling
        with pytest.raises(commands.BadArgument):  # gift coins stay out of the games
            await games.spin(member, 201, show)
        await db.close()
    asyncio.run(go())


def test_game_result_shows_even_if_the_animation_cannot():
    async def go():
        db, guild, shop = await open_shop()
        games, member = shop.bot.get_cog("Games"), ShopMember(guild, 1)
        await db.earn(1, coins=BOX_PRICE)
        show = AsyncMock(side_effect=[forbidden(), None, None, None])
        with quick(), patch("random.choices", side_effect=[[10_000], [["diamond"] * 3][0]]):
            await games.open_box(member, show)
            assert show.await_count == 2 and "10,000" in show.call_args.kwargs["content"] and await db.coins(1) == 10_000
            await games.spin(member, 1000, show)
        assert "20x" in show.call_args.kwargs["content"] and await db.coins(1) == 29_000
        with quick(), patch("random.choices", return_value=[BOOST]):
            await games.open_box(member, AsyncMock())
        assert await shop.perk(1, "boost") and await db.coins(1) == 24_000
        await db.set("shop_off", ["box"])
        with pytest.raises(commands.BadArgument):  # also from the button under an earlier box
            await games.open_box(member, AsyncMock())
        assert await db.coins(1) == 24_000
        await db.close()
    asyncio.run(go())


def test_game_result_after_a_dropped_connection_or_a_deleted_post():
    async def go():
        games, sizes = Games(NS(db=None)), []

        async def show(**what):
            sizes.append(len(what["attachments"][0].fp.read()))
            if len(sizes) == 2:
                raise aiohttp.ServerDisconnectedError()
        with quick():
            await games.reveal(show, lambda: (b"moving", 0), lambda: io.BytesIO(b"still one"), "You won")
            assert sizes == [6, 9, 9]  # the whole picture again, not what was left of it
            gone = AsyncMock(side_effect=discord.NotFound(NS(status=404, reason="gone"), "gone"))
            await games.reveal(gone, lambda: (b"moving", 0), lambda: io.BytesIO(b"still one"), "You won")
            assert gone.await_count == 2
    asyncio.run(go())


def test_animations_play_to_the_end():
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    for gif, seconds in (
        game_art.flip(True), game_art.spin(["bell", "bell", "lemon"]), game_art.spin(["bell", "lemon", "lemon"]), game_art.unbox(),
        game_art.opening("bag", [coin], "x", 500), heist_art.drive([coin]), duel_art.fight([coin] * 2, ["a", "b"], 5, 0),
    ):
        moving, long = Image.open(io.BytesIO(gif)), 0
        for i in range(moving.n_frames - 1):
            moving.seek(i)
            long += moving.info["duration"]
        assert long / 1000 <= seconds < long / 1000 + 2


def test_pictures_are_drawn_one_at_a_time():
    async def go():
        busy, most = [], []

        def picture():
            busy.append(1)
            time.sleep(.01)
            most.append(len(busy))
            busy.pop()
            return len(most)
        with patch("core.drawing.tidy") as tidy:
            assert await asyncio.gather(*(drawing.draw(picture) for _ in range(4))) == [1, 2, 3, 4] and set(most) == {1}
            with pytest.raises(ZeroDivisionError):
                await drawing.draw(lambda: 1 / 0)
            assert tidy.call_count == 5 and await drawing.draw(picture) == 5
    asyncio.run(go())


# --- coin drops ---
async def drop_bot():
    db, guild, shop = await open_shop()
    posted = []

    async def send(text, file, view):
        post = NS(id=1000 + len(posted), text=text, file=file.filename, button=view.grab.label, delete=AsyncMock(), edit=AsyncMock())
        posted.append(post)
        return post
    channel = guild.general
    channel.send, channel.guild = AsyncMock(side_effect=send), guild
    channel.get_partial_message = lambda id: posted[id - 1000]
    shop.bot.get_channel = {channel.id: channel}.get
    drops, economy = Drops(shop.bot), Economy(shop.bot)
    shop.bot.is_home = lambda g: g is guild
    shop.bot.get_cog = {"Games": shop.bot.get_cog("Games"), "Economy": economy, "Drops": drops}.get
    economy.photo = AsyncMock(return_value=("x", None))
    return db, guild, drops, posted


def on_drop(drops, member, post):
    click = press(drops, member)
    click.message = NS(id=post.id)
    return click


def test_drop_pays_only_the_first():
    async def go():
        db, guild, drops, posted = await drop_bot()
        people = [ShopMember(guild, n) for n in range(1, 6)]
        assert await drops.post(guild.general, "chest") and posted[0].file == "drop.gif" and "treasure chest" in posted[0].text
        assert not await drops.post(guild.general)  # one at a time
        coins = (await db.get("drop"))["coins"]
        for p in people:
            await db.earn(p.id, coins=700, gifted=50)
        assert KINDS["chest"].low <= coins <= KINDS["chest"].high and f"{coins:,}" not in posted[0].text
        clicks = [on_drop(drops, p, posted[0]) for p in people]
        with quick():
            await asyncio.gather(*(Grab().grab.callback(c) for c in clicks))
            await Grab().grab.callback(clicks[0])  # pressed again
        have = sorted([((u := await db.user(p.id))["gifted"], u["coins"]) for p in people])
        assert have == [(50, 700)] * 4 + [(50, 700 + coins)] and not db.conn.in_transaction
        assert sum(c.followup.send.await_count for c in clicks) == 5
        winner = next(c for c in clicks if c.edit_original_response.await_count)
        shown = [c.kwargs for c in winner.edit_original_response.await_args_list]
        assert shown[0]["view"] is None and [f.filename for s in shown[1:] for f in s["attachments"]] == ["game.gif", "result.png"]
        assert f"{coins:,}" in shown[-1]["content"] and shown[-1]["view"] is None
        assert await drops.post(guild.general) and len(posted) == 2
        await Grab().grab.callback(old := on_drop(drops, people[0], posted[0]))  # the first one's button does nothing now
        assert old.followup.send.await_count == 1 and await db.get("drop")
        await db.close()
    asyncio.run(go())


def test_drop_nobody_wants_goes_away():
    async def go():
        db, guild, drops, posted = await drop_bot()
        await drops.post(guild.general, "bag")
        await drops.clear()
        assert await db.get("drop") and not posted[0].delete.await_count
        later = time.time() + STAYS + 1
        with patch("time.time", return_value=later):
            late = on_drop(drops, ShopMember(guild, 1), posted[0])
            await Grab().grab.callback(late)
            assert late.followup.send.await_count == 1 and await db.coins(1) == 0
            posted[0].delete.side_effect = discord.NotFound(NS(status=404, reason="gone"), "gone")  # a mod was quicker
            assert await drops.post(guild.general)  # doesn't have to wait for the clean-up
        assert posted[0].delete.await_count == 1 and (await db.get("drop"))["message"] == posted[1].id
        with patch.object(db, "set", AsyncMock(side_effect=sqlite3.OperationalError("full"))), patch("time.time", return_value=later * 2):
            with pytest.raises(sqlite3.OperationalError):
                await drops.post(guild.general)
        assert posted[2].delete.await_count == 1  # a drop that can't be paid doesn't stay up
        await db.close()
    asyncio.run(go())


def test_deleted_drop_makes_room_and_still_pays():
    async def go():
        db, guild, drops, posted = await drop_bot()
        await drops.post(guild.general, "bag")
        await drops.on_raw_message_delete(NS(message_id=5))
        assert not await drops.post(guild.general)
        await drops.on_raw_bulk_message_delete(NS(message_ids={5, posted[0].id}))
        assert await drops.post(guild.general, "vault")
        click = on_drop(drops, ShopMember(guild, 1), posted[1])
        coins = (await db.get("drop"))["coins"]
        click.edit_original_response.side_effect = discord.NotFound(NS(status=404, reason="gone"), "gone")  # deleted right after the press
        await Grab().grab.callback(click)
        assert await db.coins(1) == coins and f"{coins:,}" in click.followup.send.call_args.args[0]
        await db.close()
    asyncio.run(go())


def test_drops_come_from_people_talking_not_from_spam():
    drops, now = Drops(NS()), time.monotonic()

    def says(who, at):
        with patch("time.monotonic", return_value=now + at):
            return drops.is_time(who)
    assert not any(says(1, GAP + i) for i in range(50))  # fifty messages in a minute count once
    assert not any(says(1, GAP + i * EVERY) for i in range(1, 60))  # talking alone never brings one
    assert says(2, GAP + 60 * EVERY)
    start = GAP + 61 * EVERY
    assert not any(says(who, start + i * EVERY) for i in range(GAP // EVERY - 2) for who in (3, 4))  # too soon after the last
    assert says(3, start + GAP)
    drops.left = 3
    assert [says(who, start * 3) for who in (5, 6, 7)] == [False, False, True]


def test_golden_hour_brings_drops_three_times_as_often():
    async def go():
        db, guild, drops, posted = await drop_bot()
        start = time.monotonic()
        for golden, wait in ((False, GAP), (True, GAP / GOLDEN)):
            for at, comes in ((wait - 5, False), (wait + 5, True)):
                drops.last, drops.left, drops.people = start, 6 if golden else 2, {8}
                drops.counted.clear()
                with patch("time.monotonic", return_value=start + at):
                    drops.is_time(9, golden)
                    assert drops.is_time(7, golden) is comes
        assert not await drops.golden()
        await drops.post(guild.general, "bag")
        assert "golden" not in posted[0].text and posted[0].button == "Grab it"
        await db.set("live", {**IDLE, "active": True})
        await db.run("DELETE FROM settings WHERE key = 'drop'")
        await drops.post(guild.general, "bag")
        assert await drops.golden() and "golden hour" in posted[1].text
        await db.close()
    asyncio.run(go())


def test_winner_hears_it_when_the_post_is_gone_or_the_connection_drops():
    async def go():
        db, guild, drops, posted = await drop_bot()
        gone, dropped = discord.NotFound(NS(status=404, reason="gone"), "gone"), aiohttp.ServerDisconnectedError()
        for edits, private in ([None, None, gone], 1), ([dropped, None, None], 0):
            await drops.post(guild.general, "bag")
            coins, click = (await db.get("drop"))["coins"], on_drop(drops, ShopMember(guild, 1), posted[-1])
            click.edit_original_response.side_effect = edits
            with quick():
                await Grab().grab.callback(click)
            told = click.followup.send.await_args.args[0] if private else click.edit_original_response.await_args.kwargs["content"]
            assert f"{coins:,}" in told and click.followup.send.await_count == private
        await drops.post(guild.general, "group")
        drop = await db.get("drop")
        await db.set("drop", {**drop, "people": [1], "ends": time.time() - 1})
        posted[-1].edit.side_effect = [dropped, None, None]
        with quick():
            await drops.clear()
        assert f"{drop['coins']:,}" in posted[-1].edit.await_args.kwargs["content"]
        await db.close()
    asyncio.run(go())


def test_own_emoji_takes_photos_but_nothing_that_fills_the_memory():
    def photo(size, kind="JPEG", mode="RGB", **how):
        out = io.BytesIO()
        Image.new(mode, size, "red").save(out, kind, **how)
        return out.getvalue()
    for good in (photo((4032, 3024)), photo((4032, 3024), progressive=True), photo((2048, 2048), "PNG", "RGBA"), photo((300, 200), "PNG", "P"), photo((300, 200), "WEBP")):
        small = Image.open(io.BytesIO(small_picture(good)))
        assert max(small.size) == 128 and small.mode == "RGBA"
    layers = photo((64, 64), progressive=True)
    at = layers.rindex(b"\xff\xda")
    for bad in (photo((5000, 3000), progressive=True), layers[:at] + layers[at:-2] * 200 + layers[-2:], photo((3000, 3000), "PNG"), b"x"):
        with pytest.raises(commands.BadArgument):
            small_picture(bad)


def test_group_chest_is_shared_by_everyone_in_time():
    async def go():
        db, guild, drops, posted = await drop_bot()
        await drops.post(guild.general, "group")
        coins, people = (await db.get("drop"))["coins"], [ShopMember(guild, n) for n in range(1, 8)]
        clicks, naps = [on_drop(drops, p, posted[0]) for p in people], []
        slept = asyncio.Event()

        async def sleep(seconds):
            naps.append(seconds)
            await slept.wait()
        with patch("cogs.drops.asyncio", NS(**{**vars(asyncio), "sleep": sleep})), patch("cogs.games.asyncio.sleep", AsyncMock()):
            first = asyncio.create_task(Grab().grab.callback(clicks[0]))
            while not naps:
                await asyncio.sleep(0)
                await db.one("SELECT 1")
            await asyncio.gather(*(Grab().grab.callback(c) for c in clicks[1:]))
            await Grab().grab.callback(clicks[1])  # pressed again
            assert clicks[1].followup.send.await_count == 1 and len(naps) == 1 and SHARE - 1 < naps[0] < SHARE + 1
            assert not await drops.post(guild.general) and await db.coins(1) == 0
            with patch("time.time", return_value=time.time() + SHARE + 1):
                late = on_drop(drops, ShopMember(guild, 9), posted[0])
                await Grab().grab.callback(late)
                slept.set()
                await first
        assert [await db.coins(p.id) for p in people] == [coins // 7] * 7 and await db.coins(9) == 0
        shown = [c.kwargs for c in posted[0].edit.await_args_list]
        assert f"{coins // 7:,}" in shown[-1]["content"] and shown[-1]["attachments"][0].filename == "result.png" and not posted[0].delete.await_count
        assert await drops.post(guild.general)
        await db.close()
    asyncio.run(go())


def test_group_chest_opens_after_a_restart():
    async def go():
        db, guild, drops, posted = await drop_bot()
        for n, gone in enumerate((False, True)):
            await drops.post(guild.general, "group")
            drop = await db.get("drop")
            await db.set("drop", {**drop, "people": [1, 2], "ends": time.time() - 1})
            if gone:
                drops.bot.get_channel = lambda id: None  # nowhere to show it, but it's paid
            before = await db.coins(1)
            with quick():
                await drops.clear()
            assert await db.coins(1) - before == drop["coins"] // 2 and await db.get("drop") is None
            assert posted[n].edit.await_count == (0 if gone else 3)
        await db.close()
    asyncio.run(go())


def test_group_chest_that_gets_deleted_still_pays():
    async def go():
        db, guild, drops, posted = await drop_bot()
        for people, each in (([1, 2], 2), ([], 1)):
            await drops.post(guild.general, "group")
            drop, before = await db.get("drop"), await db.coins(1)
            await db.set("drop", {**drop, "people": people, "ends": time.time() + 20})
            await drops.on_raw_bulk_message_delete(NS(message_ids={drop["message"], 5}))
            assert await db.get("drop") is None and await db.coins(1) - before == (drop["coins"] // 2 if people else 0)
        await db.close()
    asyncio.run(go())


def test_drops_only_land_in_chat():
    async def go():
        db, guild, drops, posted = await drop_bot()
        drops.is_time, drops.post = MagicMock(return_value=True), AsyncMock(side_effect=[forbidden(), True])
        person, bot = NS(id=1, bot=False), NS(id=2, bot=True)
        for author, channel in ((person, guild.modlog), (bot, guild.general), (person, guild.general), (person, guild.general)):
            await drops.on_message(NS(guild=guild, author=author, channel=channel))
        assert drops.post.await_count == 2 and drops.is_time.call_count == 2
        await db.set("lockdown", {})
        await drops.on_message(NS(guild=guild, author=person, channel=guild.general))
        assert drops.post.await_count == 2
        await db.close()
    asyncio.run(go())


def test_every_drop_has_its_pictures():
    assert sum(d.times for d in KINDS.values()) == 100 and set(KINDS) == set(game_art.DROPS) and MESSAGES[0] > 1
    assert all(lookup.plain(config.CHANNELS.get(c, c)) in {lookup.plain(x.name) for cat in LAYOUT for x in cat.channels} for c in CHANNELS)
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    for kind, drop in KINDS.items():
        assert drop.low % 50 == drop.high % 50 == 0
        won = kind, [coin] * (8 if kind == "group" else 1), "W" * 32, drop.high
        still = Image.open(game_art.grabbed(*won))
        for moving in (game_art.fall(kind, drop.name), game_art.opening(*won)[0]):
            picture = Image.open(io.BytesIO(moving))
            assert picture.n_frames > 20 and "loop" not in picture.info and len(moving) < 2_000_000
        picture.seek(picture.n_frames - 1)  # the opening ends on the result, so swapping them can't be seen
        apart = ImageChops.difference(picture.convert("RGB"), still.convert("RGB").reduce(2)).convert("L")
        assert still.size == (1120, 630) and ImageStat.Stat(apart).mean[0] < 8


# --- heists ---
class Heist:
    """A heist without Discord: everyone's presses are scripted, and nothing gets drawn."""

    def __init__(self, db, guild, cog):
        self.db, self.guild, self.cog, self.shown, self.script = db, guild, cog, [], []

    async def show(self, **what):
        self.shown.append(what)
        if isinstance(what.get("view"), (heists.Choice, heists.Lobby)):
            for member, key in self.script.pop(0):
                click = press(self.cog, member)
                if isinstance(what["view"], heists.Lobby):
                    await getattr(what["view"], key).callback(click)
                else:
                    await what["view"].press(key, click)
        return NS(id=7, channel=NS(id=8))

    def texts(self):
        return [s["content"] for s in self.shown if "content" in s]


@pytest.fixture
def undrawn(monkeypatch):
    """Only the rules of a heist, because drawing takes long."""
    moving = heist_art.snip, heist_art.search, heist_art.grab, heist_art.drive
    monkeypatch.setattr(heists, "drawing", NS(draw=AsyncMock(
        side_effect=lambda picture: (b"", 0) if getattr(picture, "func", None) in moving else io.BytesIO(b""))))


async def heist_bot():
    db, guild, shop = await open_shop()
    cog, economy = heists.Heists(shop.bot), Economy(shop.bot)
    games = shop.bot.get_cog("Games")
    shop.bot.get_cog = {"Games": games, "Economy": economy, "Heists": cog}.get
    economy.photo = AsyncMock(return_value=("x", None))
    return Heist(db, guild, cog)


def rigged(wrong: list[str], police: list[int]):
    """Which wire and place are bad, and what the police roll."""
    return patch("cogs.heists.random", NS(choice=MagicMock(side_effect=wrong), randrange=MagicMock(side_effect=police)))


def test_heist_pays_each_for_their_own_choices(undrawn):
    async def go():
        h = await heist_bot()
        people = [ShopMember(h.guild, n) for n in range(1, 6)]
        for p in people:
            p.display_name, p.mention = f"p{p.id}", f"<@{p.id}>"
            await h.db.earn(p.id, coins=1000, gifted=50)
        a, b, c, d, e = people
        h.script = [
            [(p, "join") for p in (b, c, d, e)] + [(a, "start")],
            [(a, "red"), (b, "blue"), (c, "white"), (d, "red"), (e, "red"), (a, "blue")],  # a changes their mind in time
            [(a, "locker"), (b, "crate"), (d, "trash"), (e, "crate"), (e, "crate")],  # c is too slow, so it picks one
            [(a, "run"), (c, "more"), (d, "more")],
            [(c, "more"), (d, "more")],
            [(c, "run")],  # d is too slow, so d runs too
        ]
        with rigged(["yellow", "curtain", "crate"], [99, 99]), patch.object(heists, "THINK", .1):
            await h.cog.rob(a, 500, h.show)
        assert not h.script
        assert [(await h.db.user(p.id))["coins"] for p in people] == [500 + 800, 500, 500 + 1400, 500 + 1400, 500]
        assert [(await h.db.user(p.id))["gifted"] for p in people] == [50] * 5 and not await h.db.all("SELECT * FROM stakes")
        end = h.texts()[-1]
        assert "<@1> got away with **800**" in end and "<@2> got caught and lost **500**" in end and "<@4> got away with **1,400**" in end
        before_result = [t for t in h.texts() if "Red:" in t or "Blue:" in t][-1]
        assert "got caught" not in before_result  # the animation tells, not the text above it
        assert "Too slow: <@3>" in [t for t in h.texts() if "Locker:" in t][-1] and any("ran with" in t for t in h.texts())
        await h.db.close()
    asyncio.run(go())


def test_heist_vault_can_be_emptied_or_lost(undrawn):
    async def go():
        for police, has in ([19], 500), ([20, 30, 40, 50], 500 + 4000), ([20, 30, 40, 49], 500):
            h = await heist_bot()
            me = ShopMember(h.guild, 1)
            await h.db.earn(1, coins=1000)
            h.script = [[(me, "start")], [(me, "red")], [(me, "crate")], *[[(me, "more")] for _ in police]]
            with rigged(["blue", "trash"], list(police)):
                await h.cog.rob(me, 500, h.show)
            assert await h.db.coins(1) == has and not h.script
            await h.db.close()
    asyncio.run(go())


def test_heist_is_never_worth_farming():
    back, past = [], 9 / 16
    for level, times in enumerate(heists.LOOT):
        back.append(past * times)
        if level < len(heists.POLICE):
            past *= 1 - heists.POLICE[level] / 100
    assert len(heists.LOOT) == len(heists.POLICE) + 1 and max(back) < .95 and min(back) > .7
    assert list(heists.WIRES.choices) == list(heist_art.WIRES) and list(heists.PLACES.choices) == list(heist_art.SPOTS)
    assert len(heist_art.WIRES) == len(heist_art.SPOTS) == len(heist_art.PLACES) == 4


def test_heist_lobby(undrawn):
    async def go():
        h = await heist_bot()
        host, rich, poor = (ShopMember(h.guild, n) for n in (1, 2, 3))
        await h.db.earn(1, coins=500)
        await h.db.earn(2, coins=500)
        await h.db.earn(3, coins=499, gifted=5000)
        lobby = heists.Lobby(h.cog, host, 500)

        for member, what, crew, done in (
            (poor, "join", [host], False), (rich, "start", [host], False), (rich, "join", [host, rich], False),
            (rich, "join", [host, rich], False), (rich, "leave", [host], False), (rich, "leave", [host], False),
            (rich, "join", [host, rich], False), (host, "start", [host, rich], True), (rich, "leave", [host, rich], True),
        ):
            await getattr(lobby, what).callback(press(h.cog, member))
            assert (lobby.crew, lobby.done.is_set()) == (crew, done), what
        full = heists.Lobby(h.cog, host, 1)
        for n in range(10, 10 + heists.CREW + 2):
            await h.db.earn(n, coins=1)
            await full.join.callback(press(h.cog, ShopMember(h.guild, n)))
        assert len(full.crew) == heists.CREW and full.done.is_set()
        h.script = [[(host, "leave")]]
        await h.cog.rob(host, 500, h.show)
        assert "called it off" in h.texts()[-1] and await h.db.coins(1) == 500  # nothing is taken before it starts
        h.script = [[(rich, "join"), (host, "start")]]
        await h.db.run("UPDATE users SET coins = 0")  # spent while they were waiting
        await h.cog.rob(host, 500, h.show)
        assert "heist is off" in h.texts()[-1] and not await h.db.all("SELECT * FROM stakes")
        await h.db.close()
    asyncio.run(go())


def test_heist_that_breaks_off_pays_back(undrawn):
    async def go():
        h = await heist_bot()
        me = ShopMember(h.guild, 1)
        gone = discord.NotFound(NS(status=404, reason="gone"), "gone")
        ctx = NS(author=me, channel=NS(mention="#x"), defer=AsyncMock(), send=AsyncMock())
        await h.db.earn(1, coins=1000)
        for at, has in ((2, 1000), (4, 1300)):  # at the wires, then in the vault with 1.6 times the bet
            h.script = [[(me, "start")], [(me, "red")], [(me, "crate")], [(me, "more")]]
            asked = []

            async def show(**what):
                if isinstance(what.get("view"), (heists.Choice, heists.Lobby)):
                    asked.append(1)
                    if len(asked) == at:
                        raise gone
                return await h.show(**what)
            with rigged(["blue", "trash"], [99]), patch("cogs.heists.stage", lambda send: show):
                with pytest.raises(commands.BadArgument):
                    await heists.Heists.heist.callback(h.cog, ctx, 500)
            assert await h.db.coins(1) == has and h.cog.channel is None
        with pytest.raises(commands.BadArgument):
            await heists.Heists.heist.callback(h.cog, ctx, 5000)
        assert h.cog.channel is None
        h.cog.channel = ctx.channel
        with pytest.raises(commands.BadArgument):
            await heists.Heists.heist.callback(h.cog, ctx, 100)  # one at a time
        assert h.cog.channel is ctx.channel
        await h.db.stake([1], 300)
        await h.cog.cog_load()  # the bot stopped halfway
        assert await h.db.coins(1) == 1300
        await h.db.stake([1], 300)
        assert await h.db.stake([1], 1300) == [1]  # what was left over is paid back before the next one
        await h.db.close()
    asyncio.run(go())


def test_heist_tells_the_crew_when_it_breaks_off(undrawn):
    async def go():
        h = await heist_bot()
        me, said = ShopMember(h.guild, 1), []
        ctx = NS(author=me, channel=NS(mention="#x"), defer=AsyncMock(), send=AsyncMock())
        await h.db.earn(1, coins=1000)
        h.script = [[(me, "start")], [(me, "red")]]

        async def show(**what):
            if [a for a in what.get("attachments", []) if a.filename == "heist.gif"]:
                raise aiohttp.ServerDisconnectedError()  # only an animation, so it goes on without it
            if isinstance(what.get("view"), heists.Choice) and len(h.script) == 0:
                assert await h.db.get("heist") == [8, 7]
                raise discord.DiscordServerError(NS(status=500, reason="x"), "x")
            said.append(what.get("content"))
            return await h.show(**what)
        with rigged(["blue"], []), patch("cogs.heists.stage", lambda send: show), pytest.raises(discord.DiscordServerError):
            await heists.Heists.heist.callback(h.cog, ctx, 500)
        assert "broke off" in said[-1] and await h.db.coins(1) == 1000 and h.cog.channel is None and await h.db.get("heist") is None

        post = NS(edit=AsyncMock())  # the bot stopped in the middle of one
        h.cog.bot.get_channel = lambda id: NS(get_partial_message=lambda m: post) if id == 8 else None
        for saved, edits in (([8, 7], 1), ([9, 7], 1), (None, 1)):
            if saved:
                await h.db.set("heist", saved)
            await h.cog.on_ready()
            assert post.edit.await_count == edits and await h.db.get("heist") is None
        await h.db.set("heist", [8, 7])
        h.cog.channel = ctx.channel  # only reconnected, and it's still going on
        await h.cog.on_ready()
        assert await h.db.get("heist") and post.edit.await_count == 1
        await h.db.close()
    asyncio.run(go())


def test_heist_result_is_right_even_without_its_picture(undrawn):
    async def go():
        h = await heist_bot()
        me, said = ShopMember(h.guild, 1), []
        ctx = NS(author=me, channel=NS(mention="#x"), defer=AsyncMock(), send=AsyncMock())
        await h.db.earn(1, coins=1000)
        h.script = [[(me, "start")], [(me, "red")], [(me, "crate")], [(me, "run")]]

        async def show(**what):
            if isinstance(what.get("view"), heists.Choice):
                assert await h.db.get("heist") == [8, 7]  # since people could join, so a restart can say it's off
            if "heist is over" in (what.get("content") or "") and lost:
                raise lost.pop()
            said.append(what.get("content"))
            return await h.show(**what)
        script = h.script
        for times, has in ((1, 1300), (2, 1600)):  # the second one in a row is an error, but what they read is still true
            h.script, lost = list(script), [aiohttp.ServerDisconnectedError() for _ in range(times)]
            with rigged(["blue", "trash"], []), patch("cogs.heists.stage", lambda send: show):
                with pytest.raises(aiohttp.ServerDisconnectedError) if times == 2 else contextlib.nullcontext():
                    await heists.Heists.heist.callback(h.cog, ctx, 500)
            assert "got away with **800**" in said[-1] and await h.db.coins(1) == has
        await h.db.close()
    asyncio.run(go())


def test_heist_buttons_pressed_at_the_last_moment(undrawn):
    async def go():
        h = await heist_bot()
        host, other = ShopMember(h.guild, 1), ShopMember(h.guild, 2)
        for who in (host, other):
            lobby = heists.Lobby(h.cog, host, 500)
            lobby.crew.append(other)
            click = press(h.cog, who)

            async def answer():  # the heist starts while Discord is being answered
                crew.extend(lobby.crew)
                lobby.done.set()
            crew, click.response.defer = [], answer
            await lobby.leave.callback(click)
            assert who not in crew and not click.edit_original_response.await_count
            await lobby.wait_for(1)
            late = press(h.cog, ShopMember(h.guild, 3))
            await h.db.earn(3, coins=500)
            await lobby.join.callback(late)
            assert "Too late" in late.response.send_message.call_args.args[0] and not lobby.is_finished()

        choice, shown = heists.Choice([host, other], "?", heists.WIRES.choices), []
        first, second = press(h.cog, host), press(h.cog, other)

        async def slow(content):
            await asyncio.sleep(.02)
            shown.append(content)
        first.edit_original_response = second.edit_original_response = slow
        both = asyncio.gather(choice.press("red", first), choice.press("blue", second))
        await choice.wait_for(1)
        async with choice.editing:
            shown.append(choice.words(True))
        await both
        assert "Still thinking" not in shown[-1] and "Blue: <@1>" in shown[-1]  # the newest list is the one that stays
        await h.db.close()
    asyncio.run(go())


def test_heist_pictures():
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    for many in (1, 8):
        crew = [coin] * many
        for still in (heist_art.lobby(crew, 10_000), heist_art.wires(), heist_art.spots(), heist_art.vault(crew, 45_000, 50),
                      heist_art.getaway(crew, [80_000, 0] * 4 if many == 8 else [0], 10_000)):
            assert Image.open(still).size == (1120, 630)
        for wrong in ("red", "white"):  # somebody picked it, or nobody did
            assert len(heist_art.snip(crew, ["red"] * many, wrong, "x")[0]) < 2_000_000
        for wrong in ("crate", "locker"):
            assert len(heist_art.search(crew, ["crate"] * many, wrong, "x")[0]) < 2_000_000
        for stays in ([True] * many, [False] * many, [True] + [False] * (many - 1)):
            for busted in (True, False):
                gif, seconds = heist_art.grab(crew, stays, 800, 1000, busted, "x")
                assert len(gif) < 2_500_000 and seconds < 7
        assert heist_art.drive(crew)[1] < 3


def test_bot_puts_up_its_picture_once():
    async def go():
        db = await memory_db()
        bot = NS(db=db, user=NS(edit=AsyncMock(side_effect=[forbidden(), None])))
        for _ in range(3):
            await qwotuhbot.QwotuhBot.make_profile(bot)
        assert bot.user.edit.await_count == 2  # tried again after the error, then never again
        await db.close()
    asyncio.run(go())


def test_going_live_tells_the_shop_once():
    async def go():
        cog = Live.__new__(Live)
        cog.bot, cog.last = MagicMock(), {}
        cog.checkers = {"tiktok": NS(is_live=AsyncMock(return_value=True))}
        cog.apply, cog.watch_checks = AsyncMock(side_effect=["announce", None, "resume"]), AsyncMock()
        for _ in range(3):
            await cog.poll.coro(cog)
        cog.bot.dispatch.assert_called_once_with("went_live")
    asyncio.run(go())
