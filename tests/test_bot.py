"""Runs without Discord, TikTok or Twitch: python -m pytest"""
import asyncio
import datetime as dt
import itertools
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import qwotuhbot
from cogs.community import Community
from cogs.economy import SLOTS, Duel, Economy, level_for, slot_payout, xp_for
from cogs.fun import rps_result
from cogs.gifts import Gifts
from cogs.live import Live
from cogs.logs import Logs, RAID_JOINS
from cogs.moderation import Moderation, parse_duration
from cogs.server import Server, channel_changes, describe, plan, role_order
from cogs.voice import Voice
from core import cards, config, lookup
from core.blueprint import LAYOUT, ROLES
from core.db import Database
from core.live import IDLE, MAX_BLIND, MAX_BLIND_MANUAL, MISSES_TO_END, RESUME_WINDOW, read_room, step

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
        cog = Gifts(NS(db=db, home=guild, get_user=lambda _: user))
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
        assert data["gifted"] == 200 * config.COINS_PER_DIAMOND and data["coins"] == 500  # gifts + watch bonus
        assert [r.name for r in member.add_roles.call_args.args] == ["Supporter"]
        await cog.take_comment("7", "user7", "hello again")
        assert (await db.user(1))["coins"] == 500  # the bonus is once per stream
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
        assert not await db.spend(1, 101, earned_only=True)
        assert await db.spend(1, 450)
        data = await db.user(1)
        assert (data["gifted"], data["coins"]) == (0, 50)
        assert not await db.spend(1, 51)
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
        panel = lambda: NS(panel=lambda: (discord.Embed(), discord.ui.View()))
        cog = Server(NS(db=db, get_cog=lambda _: panel()))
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
        a, b = NS(id=1, mention="a"), NS(id=2, mention="b")
        duel = Duel(db, a, b, 60)
        click = NS(user=b, response=NS(edit_message=AsyncMock()))
        await duel.accept.callback(click)
        await duel.accept.callback(click)  # double click
        assert sorted([await db.coins(1), await db.coins(2)]) == [40, 160]
        poor = Duel(db, a, b, 1000)
        await poor.accept.callback(click)
        assert await db.coins(1) + await db.coins(2) == 200
        await db.close()
    asyncio.run(go())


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
    asyncio.run(go())
