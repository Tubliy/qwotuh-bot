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
import threading
import time
from functools import lru_cache, partial
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import betterproto2
import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from discord.ext import commands
from PIL import Image, ImageChops, ImageDraw, ImageStat
from TikTokLive.events import CommentEvent, GiftEvent

import qwotuhbot
from cogs.community import Community
from cogs.drops import CHANNELS, EVERY, GAP, GOLDEN, KINDS, MESSAGES, SHARE, STAYS, Drops, Grab
from cogs.economy import FACES, Board, Economy, level_for, xp_for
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
from core import answer, ball_art, cards, config, drawing, duel_art, game_art, heist_art, lookup, pp_art, shop_art, social_art, stash_art
from core.blueprint import LAYOUT, ROLES
from core.db import Database
from core.live import IDLE, MAX_BLIND, MAX_BLIND_MANUAL, MISSES_TO_END, RESUME_WINDOW, TikTok, read_avatar, read_fans, read_room, read_videos, step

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
        async with fresh_db() as db:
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
            assert embed.title == "Ranked grind" and embed.image.url == "attachment://live.gif" and embed.thumbnail.url == "attachment://live.jpg"
            assert [f.filename for f in channel.send.call_args.kwargs["files"]][0] == "live.gif" and len(channel.send.call_args.kwargs["files"]) == 2
            assert (await db.get("live"))["started"] == began
            cog.tiktok.stream["viewers"], cog.edited = 80, 0
            await cog.apply(ON)  # refreshes the viewer count on the same post
            assert message.edit.call_args.kwargs["embed"].fields[0].value == "80" and channel.send.call_count == 1
            cog.tiktok.stream = {}
            for _ in range(MISSES_TO_END):
                action = await cog.apply(OFF)
            assert action == "end"
            last = message.edit.call_args.kwargs
            assert [f.filename for f in last["attachments"]] == ["ended.gif"] and [f.value for f in last["embed"].fields] == ["Ranked grind", "80"]
            assert last["embed"].image.url == "attachment://ended.gif" and last["embed"].description == "Live for 0h 10m." and last["embed"].thumbnail.url is None
    asyncio.run(go())


@contextlib.asynccontextmanager
async def fresh_db():
    """A test that fails halfway still closes its database, or the run never ends."""
    db = await memory_db()
    try:
        yield db
    finally:
        await db.close()


def his_post(ago, text="@everyone I'm live!", everyone=True, roles=(), by=None):
    return NS(
        author=NS(id=by or config.STREAMER_ID), created_at=dt.datetime.fromtimestamp(time.time() - ago, dt.timezone.utc),
        content=text, mention_everyone=everyone, raw_role_mentions=list(roles),
    )


def alert_with(posts, fail=None):
    """What the live alert sends, when these are the newest posts in #announcements. The stream began ten minutes ago."""
    async def go():
        async with fresh_db() as db:

            async def history(limit):
                if fail:
                    raise fail
                for post in posts[:limit]:
                    yield post

            async def quiet(limit):
                return
                yield

            announcements = named("announcements", id=4, history=history)
            live = named("live-now", id=5, send=AsyncMock(return_value=NS(id=9)), history=quiet)
            pings = named("Live Pings", id=3, mention="<@&3>")
            cog = Live(NS(db=db, home=MagicMock(text_channels=[announcements, live], roles=[pings])))
            cog.tiktok, cog.twitch, cog.cover = NS(stream={"started": time.time() - 600}), NS(stream={}), AsyncMock(return_value=None)
            assert await cog.apply(ON) == "announce"
            return live.send.call_args.kwargs
    return asyncio.run(go())


def test_alert_pings_everyone_and_the_role():
    sent = alert_with([his_post(86400, by=5)])
    assert sent["content"] == f"@everyone <@&3> **{config.TIKTOK_USER} went live!**"
    assert sent["allowed_mentions"].everyone is True and sent["allowed_mentions"].roles is True


def test_alert_doesnt_ping_everyone_again_when_he_did():
    sent = alert_with([his_post(120)])
    assert sent["content"] == f"<@&3> **{config.TIKTOK_USER} went live!**"  # people who muted everyone still hear about it
    assert sent["allowed_mentions"].everyone is False and sent["allowed_mentions"].roles is True
    sent = alert_with([his_post(120, "@everyone @Live Pings", roles=[3])])
    assert sent["content"] == f"**{config.TIKTOK_USER} went live!**"
    assert sent["allowed_mentions"].everyone is False and sent["allowed_mentions"].roles is False
    assert "@everyone" not in alert_with([his_post(1700)])["content"]  # a bit before the stream began


@pytest.mark.parametrize("posts", [
    [his_post(120, by=1)],  # someone else
    [his_post(1900)],  # long before it began
    [his_post(3 * 3600)],
    [his_post(120, "@here I'm live", everyone=True)],  # that only reaches the ones who are online
    [his_post(120, "starting soon", everyone=False)],
    [],
])
def test_alert_still_pings_everyone_otherwise(posts):
    assert alert_with(posts)["content"].startswith("@everyone ")


def test_alert_pings_when_it_cant_see_the_announcements():
    for fail in (discord.Forbidden(MagicMock(status=403, reason=""), ""), asyncio.TimeoutError(), RuntimeError("x")):
        assert alert_with([his_post(60)], fail)["content"].startswith("@everyone ")


def test_alert_doesnt_wait_for_a_channel_that_wont_answer():
    async def go():
        async with fresh_db() as db:

            async def stuck(limit):
                await asyncio.sleep(60)
                yield

            live = named("live-now", id=5, send=AsyncMock(return_value=NS(id=9)), history=stuck)
            cog = Live(NS(db=db, home=MagicMock(text_channels=[live], roles=[])))
            cog.tiktok, cog.twitch, cog.cover = NS(stream={}), NS(stream={}), AsyncMock(return_value=None)
            with patch("cogs.live.LOOK_FOR", .05):
                assert await cog.apply(ON) == "announce"
            assert live.send.call_args.kwargs["content"].startswith("@everyone ")
    asyncio.run(go())


def test_alert_keeps_what_it_read_before_something_went_wrong():
    async def go():
        async with fresh_db() as db:

            async def mine(limit):
                yield his_post(60)

            async def stuck(limit):
                await asyncio.sleep(60)
                yield

            announcements = named("announcements", id=4, history=mine)
            live = named("live-now", id=5, send=AsyncMock(return_value=NS(id=9)), history=stuck)
            cog = Live(NS(db=db, home=MagicMock(text_channels=[announcements, live], roles=[])))
            cog.tiktok, cog.twitch, cog.cover = NS(stream={}), NS(stream={}), AsyncMock(return_value=None)
            with patch("cogs.live.LOOK_FOR", .05):
                assert await cog.apply(ON) == "announce"
            assert "@everyone" not in live.send.call_args.kwargs["content"]
    asyncio.run(go())


def post_with_message():
    channel = named("live-now", id=5, send=AsyncMock(return_value=NS(id=9)))
    channel.get_partial_message.return_value = MagicMock(edit=AsyncMock())
    guild = MagicMock(text_channels=[channel], roles=[])
    guild.get_channel.return_value = channel
    return channel, guild


def test_post_has_the_right_animation_through_a_whole_stream():
    async def go():
        async with fresh_db() as db:
            channel, guild = post_with_message()
            edit = channel.get_partial_message.return_value.edit
            cog = Live(NS(db=db, home=guild))
            cog.tiktok, cog.twitch, cog.cover = NS(stream={"title": "x", "started": time.time() - 60}), NS(stream={}), AsyncMock(return_value=None)
            assert await cog.apply(ON) == "announce"
            sent = channel.send.call_args.kwargs
            assert [f.filename for f in sent["files"]] == ["live.gif"] and sent["embed"].image.url == "attachment://live.gif"
            cog.edited = 0
            await cog.apply(ON)  # the viewer count: the picture is already there
            assert "attachments" not in edit.call_args.kwargs and edit.call_args.kwargs["embed"].image.url == "attachment://live.gif"
            for _ in range(MISSES_TO_END):
                await cog.apply(OFF)
            assert [f.filename for f in edit.call_args.kwargs["attachments"]] == ["ended.gif"] and edit.call_args.kwargs["view"] is None
            assert await cog.apply(ON) == "resume"  # back after a short drop: the same post, with its own picture again
            assert [f.filename for f in edit.call_args.kwargs["attachments"]] == ["live.gif"]
            assert edit.call_args.kwargs["embed"].image.url == "attachment://live.gif" and edit.call_args.kwargs["embed"].title == "x"
            cog.edited = 0
            await cog.apply(ON)
            assert "attachments" not in edit.call_args.kwargs
            assert channel.send.call_count == 1
    asyncio.run(go())


def test_post_from_before_the_animation_gets_it_without_a_missing_picture():
    async def go():
        async with fresh_db() as db:
            channel, guild = post_with_message()
            edit = channel.get_partial_message.return_value.edit
            old = {**IDLE, "active": True, "platforms": ["tiktok"], "message": 9, "channel": 5, "started": time.time() - 900, "seen": time.time() - 60, "cover": True}
            del old["look"]  # what the last version saved
            await db.set("live", old)
            cog = Live(NS(db=db, home=guild))
            cog.tiktok, cog.twitch = NS(stream={"title": "x"}), NS(stream={})
            await cog.apply(ON)
            edit.assert_called_once()
            assert [f.filename for f in edit.call_args.kwargs["attachments"]] == ["live.gif"] and edit.call_args.kwargs["embed"].thumbnail.url is None
    asyncio.run(go())


def test_alert_goes_out_without_its_animation(tmp_path):
    async def go():
        async with fresh_db() as db:
            channel, guild = post_with_message()
            cog = Live(NS(db=db, home=guild))
            cog.tiktok, cog.twitch = NS(stream={"cover": "x"}), NS(stream={})
            cog.cover = AsyncMock(return_value=discord.File(io.BytesIO(b"x"), "live.jpg"))
            with patch("cogs.live.ART", tmp_path):
                assert await cog.apply(ON) == "announce"
            sent = channel.send.call_args.kwargs
            assert [f.filename for f in sent["files"]] == ["live.jpg"] and sent["embed"].image.url == "attachment://live.jpg"  # the stream's own picture, as before
            cog.cover = AsyncMock(return_value=None)
            await db.set("live", {**IDLE})
            with patch("cogs.live.ART", tmp_path):
                assert await cog.apply(ON) == "announce"
            assert channel.send.call_args.kwargs["files"] is discord.utils.MISSING  # nothing to attach at all
            for _ in range(MISSES_TO_END):
                with patch("cogs.live.ART", tmp_path):
                    await cog.apply(OFF)
            assert channel.get_partial_message.return_value.edit.call_args.kwargs["attachments"] == []
    asyncio.run(go())


def test_post_keeps_its_cover_when_the_animation_is_missing_at_a_refresh(tmp_path):
    async def go():
        async with fresh_db() as db:
            channel, guild = post_with_message()
            edit = channel.get_partial_message.return_value.edit
            cog = Live(NS(db=db, home=guild))
            cog.tiktok, cog.twitch = NS(stream={"cover": "x"}), NS(stream={})
            cog.cover = AsyncMock(return_value=discord.File(io.BytesIO(b"x"), "live.jpg"))
            with patch("cogs.live.ART", tmp_path):
                assert await cog.apply(ON) == "announce"
                for _ in range(2):
                    cog.edited = 0
                    await cog.apply(ON)
                    assert "attachments" not in edit.call_args.kwargs and edit.call_args.kwargs["embed"].image.url == "attachment://live.jpg"
            assert (await db.get("live"))["cover"] is True
            cog.edited = 0
            await cog.apply(ON)  # the file is back: the post gets its animation, and the cover goes
            assert [f.filename for f in edit.call_args.kwargs["attachments"]] == ["live.gif"]
    asyncio.run(go())


def test_animations_are_there_and_play_once():
    for name in ("live", "ended"):
        file = config.ROOT / "assets" / "live" / f"{name}.gif"
        with Image.open(file) as gif:
            assert gif.size == (560, 315) and gif.n_frames > 20 and "loop" not in gif.info  # no loop setting: plays once
            gif.seek(gif.n_frames - 1)
            assert gif.info["duration"] >= 3000  # and stays on the last picture
        assert file.stat().st_size < 2_500_000  # a phone has to load it


# --- TikTok gifts ---
def gift(sender=7, diamonds=1, count=1, msg=1, streaking=False, to=None):
    return NS(
        streaking=streaking, repeat_count=count, gift=NS(name="Rose", diamond_count=diamonds),
        user=NS(id=sender, display_id=f"user{sender}", avatar_thumb=NS(url_list=[f"https://tiktok.example/{sender}.webp"])), to_user=NS(display_id=to) if to else None, common=NS(msg_id=msg),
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


def wire(cls, **fields) -> bytes:
    """A message the way TikTok sends it. Built by hand, because making one with the library hides whether it can read it."""
    out = b""
    for name, value in fields.items():
        number = cls._betterproto.meta_by_field_name[name].number
        if isinstance(value, int):
            out += betterproto2.encode_varint(number << 3) + betterproto2.encode_varint(value)
        else:
            value = value.encode() if isinstance(value, str) else value
            out += betterproto2.encode_varint(number << 3 | 2) + betterproto2.encode_varint(len(value)) + value
    return out


def inside(cls, name):
    return cls._betterproto.cls_by_field[name]


def fan(event, sender=7) -> bytes:
    """Someone in his fan club."""
    user = inside(event, "user")
    club = inside(user, "fans_club")
    badge = wire(inside(club, "data"), club_name="QWO", level=12, user_fans_club_status=1)
    return wire(user, id=sender, display_id=f"user{sender}", fans_club=wire(club, data=badge), upcoming_event_list=b"")


def test_gifts_and_chat_from_his_fan_club_count():
    async def check(cog, db, channel, member):
        assert await db.use_link_code(await db.new_link_code(1), "7", "user7") == 1
        rose = wire(inside(GiftEvent, "gift"), id=5655, name="Rose", diamond_count=10, type=1)
        for msg, end in ((1, 0), (2, 1)):  # a combo of five: still going, then over
            await cog.on_gift(GiftEvent().parse(wire(
                GiftEvent, common=wire(inside(GiftEvent, "common"), msg_id=msg), gift=rose, user=fan(GiftEvent), repeat_count=5, repeat_end=end,
            )))
        assert await db.stream_diamonds(5000) == 50 and (await db.user(1))["gifted"] == 50 * config.COINS_PER_DIAMOND
        await cog.on_comment(CommentEvent().parse(wire(CommentEvent, user=fan(CommentEvent), content="hi qwotuh")))
        assert (await db.user(1))["coins"] == 600  # watch bonus and chatting
    with_gifts(check)


def test_everything_in_a_gift_or_chat_message_can_be_read():
    seen, todo = set(), [GiftEvent, CommentEvent]
    while todo:
        kind = todo.pop()
        if kind not in seen and hasattr(kind, "_betterproto"):
            seen.add(kind)
            kind.parse(b"")
            todo += kind._betterproto.cls_by_field.values()
    assert len(seen) > 100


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


# --- top gifters of the day ---
NINE_PM = dt.datetime(2026, 12, 18, 2, tzinfo=dt.timezone.utc).timestamp()  # for him, so still the 17th
HOUR = 3600


class Streamer:
    """His streams, the bot's checks and what's up in #announcements, on a clock that only moves when it's told to."""
    def __init__(self, db):
        self.db, self.now, self.live, self.began, self.sent, self.up, self.ids = db, NINE_PM, False, 0, [], {}, itertools.count(1000)
        self.posts = itertools.count(1)
        self.channel = MagicMock(id=5, send=self.send)
        self.channel.name = "announcements"
        self.channel.get_partial_message = lambda i: NS(delete=AsyncMock(side_effect=lambda: self.up.pop(i)))
        self.members = {}
        guild = MagicMock(text_channels=[self.channel], roles=[], get_member=self.members.get, get_channel={5: self.channel}.get, unavailable=False)
        self.cogs = {"Live": NS(tiktok=NS(stream={}), last={}, avatar=AsyncMock(side_effect=ValueError), picture=AsyncMock(return_value=None)),
                     "Health": NS(warn=AsyncMock())}
        self.bot = NS(db=db, home=guild, get_cog=self.cogs.get)
        self.start_bot()

    def start_bot(self):
        self.cog = Gifts(self.bot)
        self.cog.join = AsyncMock()

    async def send(self, text, **extra):
        post = NS(id=next(self.posts), text=text, **extra)
        self.sent.append(post)
        self.up[post.id] = post
        return post

    async def check(self, hours=0.0, every=5 * 60):
        """Let this much time go by, with the bot looking at TikTok and at its own list all along."""
        until = self.now + hours * HOUR
        while True:
            action, state = step({**IDLE, **await self.db.get("live", IDLE)}, {"tiktok": self.live}, self.now, began=self.began if self.live else 0)
            if action == "announce":
                state.update(message=1, channel=2)
            await self.db.set("live", state)
            await self.cog.watch.coro(self.cog)
            await self.cog.tops.coro(self.cog)
            if self.now >= until:
                return
            self.now += every

    async def stream(self, hours, *gifts):
        """gifts: who and how many diamonds."""
        self.live, self.began = True, self.now
        await self.check()
        for sender, diamonds in gifts:
            await self.cog.on_gift(gift(sender, diamonds, msg=next(self.ids)))
        await self.check(hours)
        self.live = False


def on_stream(test):
    async def go():
        db = await memory_db()
        him = Streamer(db)
        try:
            with patch("time.time", lambda: him.now):
                await test(him, db)
        finally:
            await db.close()  # or a failed test hangs
    asyncio.run(go())


def test_top_gifters_wait_until_he_is_really_done():
    async def check(him, db):
        await him.stream(2, (7, 10), (8, 500))
        await him.check(.1)  # ended it on purpose, and on again a few minutes later
        await him.stream(1, (7, 40))
        await him.check(.75)  # and this time it counts as a new stream
        await him.stream(3, (9, 100), (7, 1))  # past midnight
        assert len({r["stream"] for r in await db.all("SELECT stream FROM gifts")}) == 2
        await him.check(.9)
        assert not him.sent
        await him.check(.5)
        [post] = him.sent
        lines = post.text.split("\n")
        assert lines[0] == f"**Top gifters of <t:{int(NINE_PM)}:D>**"
        assert lines[1:4] == ["🥇 **@user8**: 500 💎", "🥈 **@user9**: 100 💎", "🥉 **@user7**: 51 💎"]
        assert lines[4] == "-# 3 people gifted 651 diamonds. Thank you! 💜" and f"{651 * config.COINS_PER_DIAMOND:,} Q Coins are unclaimed" in lines[5]
        assert post.file.filename == "gifters.jpg" and post.allowed_mentions.to_dict() == {"parse": []}
        him.start_bot()  # a restart of the bot doesn't post it again
        await him.check(8)
        assert len(him.sent) == 1
    on_stream(check)


def test_coming_back_the_same_day_replaces_the_post():
    async def check(him, db):
        him.now += 12.5 * HOUR  # 9:30 in the morning, then in the afternoon and at night
        await him.stream(1, (7, 10))
        await him.check(4.5)
        assert [p.text.count("10 💎") for p in him.up.values()] == [1]
        await him.stream(1, (8, 30))
        await him.check(5.5)
        await him.stream(5, (7, 5))  # until after midnight
        assert len(him.sent) == 2
        await him.check(2)
        [post] = him.up.values()  # the two earlier ones are gone
        assert len(him.sent) == 3 and "**@user8**: 30" in post.text and "**@user7**: 15" in post.text
        await him.check(16)
        await him.stream(2, (9, 77))  # the next evening is a new day
        await him.check(2)
        assert len(him.up) == 2 and "user9**: 77" in him.sent[-1].text and "user8" not in him.sent[-1].text
    on_stream(check)


def test_coming_back_without_new_gifts_posts_nothing_new():
    async def check(him, db):
        await him.stream(1, (7, 10))
        await him.check(1.5)
        await him.stream(1)
        await him.check(3)
        assert len(him.sent) == 1 and len(him.up) == 1
    on_stream(check)


def test_no_gifts_no_post():
    async def check(him, db):
        await him.check(1)
        await him.stream(2)
        with patch.object(db, "top_gifters", AsyncMock(wraps=db.top_gifters)) as look:
            await him.check(5)
        assert not him.sent and look.call_count == 1  # once is enough, not every 20 seconds
    on_stream(check)


def test_a_day_that_ended_while_the_bot_was_off_is_still_posted():
    async def check(him, db):
        await him.stream(2, (7, 10))
        await him.check(.5)
        him.now += 8 * HOUR
        him.start_bot()
        await him.check()
        assert len(him.sent) == 1 and "user7" in him.sent[0].text
        him.now += 14 * HOUR
        await him.stream(2, (8, 20))
        await him.check(.5)
        him.now += 14 * HOUR  # off again, and back when the next day's stream is already on
        him.start_bot()
        async def join(_):
            await him.cog.on_gift(gift(9, 1, msg="right away"))
        him.cog.join.side_effect = join
        await him.stream(1, (9, 30))
        assert len(him.sent) == 2 and "user8" in him.sent[1].text and "user9" not in him.sent[1].text
        await him.check(.5)
        him.now += 40 * HOUR  # nobody is waiting for this one anymore
        await him.check(3)
        assert len(him.sent) == 2
    on_stream(check)


def test_a_stream_that_never_stops_gets_a_post_a_day():
    async def check(him, db):
        for day in range(3):
            for _ in range(6):
                await him.stream(3.5, (day, 10))
                await him.check(.5)
        await him.check(2)
        assert [p.text.count("user") for p in him.sent] == [1, 1, 1] and len(him.up) == 3
    on_stream(check)


def test_quick_restarts_still_get_a_post_a_day():
    async def check(him, db):
        for gap in (16 * 60, 90):  # seen off for a moment, or never
            with patch("cogs.gifts.board_art.board", return_value=b"x") as draw:
                for i in range(21):  # 3.5 hours each, for three days and more
                    await him.stream(3.5, (i, 10))
                    if gap > 60:
                        await him.check(gap / HOUR)
                    him.live, him.began = True, him.now + gap  # with a new start time from TikTok, like a new room has
                him.live = False
                await him.check(2)
            days = [len(c.args[0]) for c in draw.call_args_list]
            assert len(days) == len(him.up) == 4 and sum(days) == 21 and max(days) <= 7  # each stream once, never over a day
            him.sent.clear(), him.up.clear()
            him.now += 30 * HOUR
            await db.run("DELETE FROM gifts")
    on_stream(check)


def test_slow_post_never_keeps_the_bot_out_of_the_live():
    async def check(him, db):
        stuck = asyncio.Event()

        async def send(text, **extra):
            await stuck.wait()  # Discord hangs
        him.channel.send = send
        await him.stream(1, (7, 10))
        await him.check(.5)
        him.now += HOUR
        posting = asyncio.create_task(him.cog.tops.coro(him.cog))
        await asyncio.sleep(.05)
        assert not posting.done()
        him.live, him.began = True, him.now
        him.cog.join.reset_mock()
        _, state = step({**IDLE, **await db.get("live", IDLE)}, ON, him.now, began=him.now)
        await db.set("live", state)
        await him.cog.watch.coro(him.cog)
        him.cog.join.assert_called_once()
        stuck.set()
        await posting
    on_stream(check)


def test_earlier_post_that_wont_delete_is_tried_again():
    async def check(him, db):
        await him.stream(1, (7, 10))
        await him.check(1.5)
        fails = iter([aiohttp.ServerDisconnectedError(), discord.DiscordServerError(MagicMock(status=503, reason="x"), "x")])
        delete = AsyncMock(side_effect=lambda: (_ for _ in ()).throw(next(fails)) if fails.__length_hint__() else him.up.pop(1))
        get = him.channel.get_partial_message
        him.channel.get_partial_message = lambda i: NS(delete=delete) if i == 1 else get(i)
        await him.stream(1, (8, 20))
        await him.check(1.05, every=60)
        assert list(him.up) == [1, 2] and (await db.get("recap"))["old"] == [[5, 1]]
        await him.check(.05, every=60)
        assert list(him.up) == [2] and (await db.get("recap"))["old"] == []
        him.channel.get_partial_message = lambda i: NS(delete=AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="x"), "x")))
        await him.stream(1, (9, 30))
        await him.check(2)
        assert (await db.get("recap"))["old"] == []  # deleted by hand already
        him.channel.get_partial_message = lambda i: NS(delete=AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403, reason="x"), "x")))
        await him.stream(1, (10, 40))
        await him.check(2)
        assert (await db.get("recap"))["old"] == []  # it never will be, so it isn't tried every 20 seconds
    on_stream(check)


def test_earlier_post_waits_while_discord_reconnects():
    async def check(him, db):
        await db.set("recap", {"day": 1, "ended": 0, "total": 0, "channel": None, "post": None, "old": [[5, 77]]})
        him.up[77] = "left over"
        him.bot.home.unavailable, him.bot.home.get_channel = True, lambda _: None
        await him.cog.tops.coro(him.cog)
        assert (await db.get("recap"))["old"] == [[5, 77]]
        him.bot.home.unavailable, him.bot.home.get_channel = False, {5: him.channel}.get
        await him.cog.tops.coro(him.cog)
        assert (await db.get("recap"))["old"] == [] and 77 not in him.up
        await him.stream(1, (7, 10))
        await him.check(.5)
        him.now += 9 * HOUR  # the bot didn't look in between, and now it's the morning
        him.bot.home.unavailable = True  # just when the next day starts
        await him.stream(1, (8, 20))
        him.bot.home.unavailable = False
        await him.check(.1)
        assert len(him.sent) == 1 and "user7" in him.sent[0].text and "user8" not in him.sent[0].text
    on_stream(check)


def test_gifts_right_after_a_new_day_starts_are_on_a_post():
    async def check(him, db):
        await him.stream(1, (7, 10))
        state = await db.get("live")
        him.now = state["day"] + 24.5 * HOUR
        state["seen"] = him.now - 60  # he stayed on all along, restarting so fast no check saw it
        _, state = step(state, ON, him.now, began=him.now - 120)
        assert state["day"] == him.now - 120
        await db.set("live", state)
        await him.cog.tops.coro(him.cog)  # before the loop that joins has seen the new stream
        assert not him.sent
        await him.cog.on_gift(gift(8, 500, msg="in between"))  # still under the old stream
        await him.cog.watch.coro(him.cog)
        await him.cog.tops.coro(him.cog)
        assert len(him.sent) == 1 and "user8**: 500" in him.sent[0].text
    on_stream(check)


def test_earlier_post_still_goes_after_the_next_day_started():
    async def check(him, db):
        await him.stream(1, (7, 10))
        await him.check(1.5)
        await db.set("recap", {**await db.get("recap"), "old": [[5, 77]]})  # one that couldn't be deleted yet
        him.up[77] = "left over"
        him.channel.get_partial_message = lambda i: NS(delete=AsyncMock(side_effect=discord.HTTPException(MagicMock(status=500), "x")))
        him.now += 20 * HOUR
        await him.stream(1, (8, 5))  # the next day
        assert (await db.get("recap"))["old"] == [[5, 77]] and (await db.get("recap"))["day"] == int(him.began)
        him.channel.get_partial_message = lambda i: NS(delete=AsyncMock(side_effect=lambda: him.up.pop(i)))
        await him.check()
        assert 77 not in him.up and (await db.get("recap"))["old"] == []
    on_stream(check)


def test_golive_while_tiktok_cant_be_checked_is_a_new_day():
    async def go():
        db = await memory_db()
        channel = MagicMock(id=5, send=AsyncMock(return_value=NS(id=9)))
        channel.name = "live-now"
        cog = Live(NS(db=db, home=MagicMock(text_channels=[channel], roles=[])))
        now = NINE_PM + 18 * HOUR  # 3 PM for him, the day after
        yesterday = now - 17 * HOUR
        cog.tiktok, cog.twitch, cog.cover = NS(stream={"started": yesterday, "title": "old"}), NS(stream={}), AsyncMock(return_value=None)
        await db.set("live", {**IDLE, "started": yesterday, "day": yesterday, "ended": yesterday + 2 * HOUR, "seen": yesterday + 2 * HOUR})
        cog.last = {"tiktok": None}  # the last check failed, so what it knows is from yesterday
        with patch("time.time", lambda: now):
            assert await cog.apply({"tiktok": True}, manual=True) == "announce"
        state = await db.get("live")
        assert state["day"] == state["started"] == now
        await db.close()
    asyncio.run(go())


def test_bot_that_was_off_counts_the_break_from_when_he_was_last_seen():
    async def check(him, db):
        await him.stream(3, (7, 10))
        him.now += 4.5 * HOUR  # he stopped while the bot was off
        him.start_bot()
        await him.check(.5)
        him.now += 3 * HOUR  # 8 AM for him: under four hours after the bot was back, but eight after he stopped, and a new day
        await him.stream(1, (8, 50))
        await him.check(2)
        assert len(him.up) == 2 and "user8" not in him.sent[0].text and "user7" not in him.sent[1].text
    on_stream(check)


def test_first_start_with_this_update_posts_nothing_old():
    async def check(him, db):
        old = {k: v for k, v in IDLE.items() if k != "day"}
        await db.set("live", {**old, "started": NINE_PM - 30 * HOUR, "ended": NINE_PM - 28 * HOUR})
        await db.set("recap", int(NINE_PM - 30 * HOUR))  # what it was before
        await db.add_gift("a", int(NINE_PM - 30 * HOUR), "7", "user7", "Rose", 1, 1)
        await him.check(1)
        assert not him.sent
        await him.stream(1, (8, 5))
        await him.check(2)
        assert len(him.sent) == 1 and "user7" not in him.sent[0].text
        _, state = step({**old, "started": 1000, "ended": 5000}, ON, 9000)  # the update came in the middle of a day
        assert state["day"] == 1000 and state["started"] == 9000
    on_stream(check)


def test_golive_before_tiktok_knows_keeps_every_gift_of_the_day():
    async def check(him, db):
        _, state = step(IDLE, ON, NINE_PM, manual=True)
        await db.set("live", {**state, "message": 1})
        await him.check()
        await him.cog.on_gift(gift(7, 10, msg="a"))
        _, state = step({**state, "active": False, "message": None, "ended": NINE_PM + 60}, ON, NINE_PM + 120, began=NINE_PM - 30)
        assert state["day"] == NINE_PM and int(state["started"]) >= int(state["day"])
    on_stream(check)


def test_top_gifters_survive_discord_trouble():
    async def check(him, db):
        down = discord.DiscordServerError(MagicMock(status=503, reason="down"), "down")
        real, tries = him.channel.send, []

        async def send(text, **extra):
            tries.append(extra["nonce"])
            assert extra["file"].fp.read(3) == b"\xff\xd8\xff"  # the whole picture, also the second time
            if len(tries) < 3:
                raise (down, aiohttp.ClientOSError())[len(tries) - 1]
            return await real(text, **extra)
        him.channel.send = send
        with patch("cogs.gifts.SEND_AGAIN", (.001, .001, .001)):
            await him.stream(1, (7, 10))
            await him.check(2)
        assert len(him.sent) == 1 and len(set(tries)) == 1 and len(tries) == 3  # Discord posts the same nonce once
        him.channel.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403, reason="no"), "no"))
        him.now += 20 * HOUR
        await him.stream(1, (7, 10))
        await him.check(3)
        assert him.channel.send.call_count == 1  # asking again wouldn't help
    on_stream(check)


def test_top_gifters_without_a_picture_lists_everyone_shown():
    async def check(him, db):
        with patch("cogs.gifts.board_art.board", side_effect=OSError("broken")):
            await him.stream(1, *((i, 100 - i) for i in range(1, 15)))
            await him.check(2)
        [post] = him.sent
        assert post.file is discord.utils.MISSING and post.text.count("💎") == 11 and "**11.** **@user11**: 89" in post.text
        assert "14 people" in post.text
    on_stream(check)


def test_linked_gifters_are_mentioned_and_those_who_left_are_not():
    async def check(him, db):
        him.members[1] = member = MagicMock(id=1, display_name="Kay", roles=[])
        him.cogs["Economy"] = NS(photo=AsyncMock(return_value=b"discord"))
        await db.use_link_code(await db.new_link_code(1), "7", "user7")
        await db.use_link_code(await db.new_link_code(2), "8", "user8")
        await him.stream(1, (7, 10), (8, 5), (9, 1))
        with patch("cogs.gifts.board_art.board", return_value=b"x") as draw:
            await him.check(2)
        text = him.sent[0].text
        assert "🥇 <@1>: 10" in text and "🥈 **@user8**: 5" in text and "<@2>" not in text
        assert f"-# {config.COINS_PER_DIAMOND} Q Coins are unclaimed" in text  # only user9's, the other two got theirs
        people = draw.call_args.args[0]
        assert [p["name"] for p in people] == ["Kay", "user8", "user9"] and people[0]["avatar"] == b"discord"
        assert him.cogs["Economy"].photo.call_args.args == (member,)
    on_stream(check)


def test_gifter_pictures_come_from_their_page_or_the_gift():
    def png(color):
        out = io.BytesIO()
        Image.new("RGB", (300, 300), color).save(out, "PNG")
        return out.getvalue()

    async def check(him, db):
        live, pictures = him.cogs["Live"], {"https://big/7": png("red"), "small7": png("blue"), "small8": png("blue"), "https://big/9": b"broken", "small9": png("green")}
        live.picture = AsyncMock(side_effect=pictures.get)
        top = [{"member": None, "handle": f"u{i}", "tiktok_id": str(i), "photo": f"small{i}"} for i in (7, 8, 9)] + [
            {"member": None, "handle": "u10", "tiktok_id": "10", "photo": None}]

        async def avatar(handle, tiktok_id):
            if tiktok_id == "8":
                raise ValueError("private")
            return f"https://big/{tiktok_id}"
        live.avatar = AsyncMock(side_effect=avatar)
        faces = [Image.open(io.BytesIO(f)).convert("RGB") for f in await him.cog.faces(top)]
        assert [f.getpixel((99, 99)) for f in faces[:3]] == [(255, 0, 0), (0, 0, 255), (0, 128, 0)] and faces[0].size == (256, 256)
        assert faces[3].size == Image.open(config.ROOT / "assets" / "games" / "diamond.png").size
        live.avatar = AsyncMock(side_effect=aiohttp.ClientResponseError(MagicMock(), (), status=403))
        faces = [Image.open(io.BytesIO(f)).convert("RGB") for f in await him.cog.faces(top)]
        assert [f.getpixel((99, 99)) for f in faces[:3]] == [(0, 0, 255), (0, 0, 255), (0, 128, 0)]
        assert live.avatar.call_count == 1  # TikTok said no, so the rest isn't asked for
    on_stream(check)


def test_reads_a_profile_picture_only_from_the_right_person():
    page = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">' + json.dumps({"__DEFAULT_SCOPE__": {
        "webapp.user-detail": {"userInfo": {"user": {"id": "77", "avatarMedium": "https://example.com/a.jpeg?x=1&y=2"}}}}}) + "</script>"
    assert read_avatar(page, "77") == "https://example.com/a.jpeg?x=1&y=2"
    with pytest.raises(ValueError):
        read_avatar(page, "78")
    with pytest.raises(Exception):
        read_avatar("<html>Verify you're human</html>", "77")


def test_top_gifters_use_the_newest_name_and_the_right_days():
    async def check(him, db):
        for key, stream, who, handle, diamonds in (("a", 10, "7", "old", 5), ("b", 20, "7", "new", 5), ("c", 20, "8", "x", 10), ("d", 30, "9", "y", 99)):
            him.now += 1
            await db.add_gift(key, stream, who, handle, "Rose", 1, diamonds, f"photo-{handle}")
        rows = await db.top_gifters(10, 30)
        assert [(r["handle"], r["d"], r["photo"], r["waiting"]) for r in rows] == [("new", 10, "photo-new", 10), ("x", 10, "photo-x", 10)]
        assert [r["handle"] for r in await db.top_gifters()] == ["y", "new", "x"]
        assert [r["handle"] for r in await db.top_gifters(limit=2)] == ["y", "new"]
        assert not await db.add_gift("a", 10, "7", "old", "Rose", 1, 5)
    on_stream(check)


def test_restarted_stream_is_joined_again():
    async def check(him, db):
        live = him.cogs["Live"]
        live.last, live.tiktok.stream = {"tiktok": True}, {"room": "111"}
        await him.stream(.1)
        him.cog.join.assert_called_with("111")
        him.cog.client = old = MagicMock(connected=True, room_id=111, disconnect=AsyncMock(), web=NS(close=AsyncMock()))
        him.cog.join.reset_mock()
        him.live = True
        await him.check(.1)
        him.cog.join.assert_not_called()
        live.tiktok.stream = {"room": "222"}  # the old room can stay open, but the gifts are in the new one
        him.cog.fails, him.cog.retry_at = 4, him.now + 600
        await him.check()
        him.cog.join.assert_called_once_with("222")
        old.disconnect.assert_awaited_once_with()
        old.web.close.assert_awaited_once_with()
        live.last = {"tiktok": None}  # a check that failed says nothing about the room
        him.cog.client = MagicMock(connected=True, room_id=222)
        await him.check(.1)
        assert him.cog.client and him.cog.join.call_count == 1
        him.cog.client = None  # and when it's an old room, he's found by his name
        await him.check()
        him.cog.join.assert_called_with("")
        live.last, him.cog.room = {"tiktok": True}, ""  # joined by name, and the check that comes in says it's the same room
        him.cog.client = MagicMock(connected=True, room_id=222)
        await him.check()
        assert him.cog.client and him.cog.join.call_count == 2 and him.cog.room == "222"
    on_stream(check)


def test_room_is_read_along_with_the_live_check():
    async def go():
        tiktok = TikTok("x")
        for user, room in (({"roomId": "987"}, "987"), ({}, ""), (None, "")):  # without it the alert still has to work
            with patch("core.live.FetchRoomIdAPIRoute.fetch_user_room_data", AsyncMock(return_value={"data": {"liveRoom": ROOM, "user": user}})):
                assert await tiktok.is_live() is True and tiktok.stream["room"] == room
        with patch("core.live.FetchRoomIdAPIRoute.fetch_user_room_data", AsyncMock(return_value={"data": {"liveRoom": {"status": 4}}})):
            assert await tiktok.is_live() is False and tiktok.stream == {}
    asyncio.run(go())


def test_gifters_command_shows_the_whole_day():
    async def check(him, db):
        await him.stream(1, (7, 10))
        await him.check(1)
        await him.stream(1, (8, 5), (7, 1))
        ctx = NS(send=AsyncMock())
        await him.cog.gifters.callback(him.cog, ctx, "stream")
        assert ctx.send.call_args.kwargs["embed"].description == "**1.** **@user7**: 11 💎\n**2.** **@user8**: 5 💎"
        him.now += 30 * HOUR
        await him.stream(1, (9, 1))
        await him.cog.gifters.callback(him.cog, ctx, "stream")
        assert "user9" in ctx.send.call_args.kwargs["embed"].description and "user7" not in ctx.send.call_args.kwargs["embed"].description
        await him.cog.gifters.callback(him.cog, ctx, "all")
        assert ctx.send.call_args.kwargs["embed"].description.count("user") == 3
    on_stream(check)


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
        db, guild, shop = await open_shop()
        await db.earn(1, coins=100)
        await db.earn(2, coins=100)
        a, b = ShopMember(guild, 1), ShopMember(guild, 2)
        a.mention, b.mention = "<@1>", "<@2>"
        games, faces = shop.bot.get_cog("Games"), [(config.ROOT / "assets" / "roles" / "viewer.png").read_bytes()] * 2

        def duel(amount):
            out = Duel(games, a, b, amount, faces)
            out.prepare()
            return out, press(shop, b)
        with quick():
            (game, click), again = duel(60), press(shop, b)
            film = game.film
            await film  # drawn while they were still deciding
            with patch("core.drawing.need", side_effect=drawing.need) as need:  # now it goes before what others asked for
                await game.accept.callback(click)
            assert need.await_args.args == (film,)
            await game.accept.callback(again)  # double click
            await game.decline.callback(again)
            assert sorted([await db.coins(1), await db.coins(2)]) == [40, 160] and not changes(again)
            assert [[f.filename for f in c.get("attachments", ())] for c in changes(click)] == [[], ["game.gif"], ["result.jpg"]]
            assert "against" in changes(click)[0]["content"] and not click.response.defer.await_count  # they see at once that it's on
            assert not game.film  # 2 MB, and the library keeps old buttons for a long time
            await db.earn(1, coins=200), await db.earn(2, coins=200)
            for broken in (False, True):  # they're paid, so they also see who won
                with patch("cogs.games.duel_art.fight", side_effect=MemoryError) if broken else contextlib.nullcontext():
                    game, click = duel(60)
                    if not broken:
                        click.response.edit_message.side_effect = [forbidden(), None, None]
                    await game.accept.callback(click)
                end = changes(click)[-1]
                assert "won the duel" in end["content"] and end["attachments"][0].filename == "result.jpg"
                assert f"{[a, b][game.won].mention} won" in end["content"]
            assert await db.coins(1) + await db.coins(2) == 600
            game, click = duel(1000)
            await game.accept.callback(click)
        assert "can't cover" in changes(click)[-1]["content"]
        assert await db.coins(1) + await db.coins(2) == 600
        game, click = duel(50)
        film = game.film
        click.response.edit_message.side_effect, click.message.edit = discord.NotFound(NS(status=404, reason="late"), "late"), AsyncMock()
        await game.decline.callback(click)
        await asyncio.sleep(0)
        assert "declined" in click.message.edit.await_args.kwargs["content"] and film.cancelled() and not game.film
        assert await db.coins(1) + await db.coins(2) == 600
        assert [await game.interaction_check(press(shop, who)) for who in (a, b, ShopMember(guild, 3))] == [False, True, False]
        await db.earn(1, coins=1000)  # now only the other one can't pay
        game, click = duel(1000)
        await game.accept.callback(click)
        assert "can't cover" in changes(click)[-1]["content"] and await db.coins(1) + await db.coins(2) == 1600
        await db.close()
    asyncio.run(go())


def test_duel_shows_who_got_paid():
    async def go():
        db, guild, shop = await open_shop()
        a, b, coin = ShopMember(guild, 1), ShopMember(guild, 2), (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
        where = set()
        await db.earn(1, coins=1000), await db.earn(2, coins=1000)

        def slow(*_):
            where.add(threading.current_thread().name[:5])
            time.sleep(.1)
            return b"x", 0
        for won in (0, 1):
            with quick(), patch("random.randrange", return_value=won), patch("cogs.games.duel_art.fight", side_effect=slow) as fight, \
                    patch("cogs.games.duel_art.fought", return_value=b"x") as fought:
                game, before = Duel(shop.bot.get_cog("Games"), a, b, 60, [b"", b""]), await db.coins(won + 1)
                game.prepare()
                await game.accept.callback(click := press(shop, b))
            assert await db.coins(won + 1) == before + 60 and fight.call_count == 1  # drawn once, while they were deciding
            assert fight.call_args.args[2:] == fought.call_args.args[2:] == (120, won)
            assert list(changes(click)[0]) == ["content", "view"]  # not drawn yet, so first they see that it's on
            assert where == {"later"}  # where others don't have to wait for it
            with patch.object(duel_art, "sign", wraps=duel_art.sign) as sign:
                duel_art.fight([coin] * 2, ["anna", "bert"], 5, won)
                assert sign.call_args.args[0] == f"{['anna', 'bert'][won]} wins!"
                duel_art.fought([coin] * 2, ["anna", "bert"], 5, won)
                assert sign.call_args.args[0] == f"{['anna', 'bert'][won]} wins the duel"
        await db.close()
    asyncio.run(go())
#2


def test_duel_command_prepares_the_fight():
    async def go():
        db, guild, shop = await open_shop()
        games, economy, sent = shop.bot.get_cog("Games"), Economy(shop.bot), []
        shop.bot.get_cog = {"Economy": economy}.get
        coin, a, b = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes(), ShopMember(guild, 1), ShopMember(guild, 2)
        economy.photo = AsyncMock(side_effect=lambda who: coin if who is a else coin + b" ")
        a.bot = b.bot = False
        a.display_name = "anna"
        post = NS(edit=AsyncMock())

        async def send(text, file, view):
            sent.extend([(file.filename, view.film is not None), view])  # nobody can accept before there's a fight
            return post
        await Games.duel.callback(games, NS(author=a, defer=AsyncMock(), send=send), b, 10)
        first, view = sent
        assert first == ("duel.jpg", True) and economy.photo.await_count == 2
        assert view.faces == [coin, coin + b" "] and view.names == ["anna", "x"]
        film = view.film
        await view.on_timeout()  # nobody answered
        await asyncio.sleep(0)
        assert "cancelled" in post.edit.call_args.kwargs["content"] and post.edit.call_args.kwargs["view"] is None
        assert film.cancelled() and not view.film
        await db.close()
    asyncio.run(go())


def test_duel_is_a_fight():
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    faces, names = [coin, (config.ROOT / "assets" / "bot" / "avatar.png").read_bytes()], ["W" * 32, "x"]
    for winner in (0, 1, 0, 1):  # every fight goes differently
        data, seconds = duel_art.fight(faces, names, 2_000_000, winner)
        moving = Image.open(io.BytesIO(data))
        assert moving.n_frames > 60 and "loop" not in moving.info and len(data) < 3_500_000 and 5 < seconds < 15
    for still in (duel_art.challenge(faces, names, "10 each"), duel_art.fought(faces, names, 20, 1)):
        assert Image.open(io.BytesIO(still)).size == (1120, 630) and len(still) < 400_000


def test_fighters_look_right():
    """White stays white in every pose, nobody is pushed out of the picture, and no letter is cut off at its edge."""
    for pose in duel_art.POSES:
        for side in (0, 1):
            with Image.open(duel_art.ART / "duel" / f"{pose}.png") as im:
                art = im.convert("RGBA").reduce(2)
            if side:
                art = art.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            white = ImageChops.darker(art.convert("RGB").convert("HSV").getchannel("V").point(lambda n: 255 * (n > 235)), art.getchannel("A"))
            white = ImageChops.darker(white, art.convert("RGB").convert("HSV").getchannel("S").point(lambda n: 255 * (n < 15))).point(lambda n: 255 * (n > 250))
            assert min(ImageStat.Stat(duel_art.small_body(pose, side).convert("RGB"), white).mean) > 215, (pose, side)

    out, show = [], duel_art.Fight.show

    def watch(self, poses=("stance", "stance"), hop=(0, 0), turn=(0, 0), **how):
        for i, pose in enumerate(poses):
            if pose == "hit":
                art, x, _ = self.look(i, pose, round(turn[i]))
                left, _, right, _ = art.getchannel("A").point(lambda n: 255 * (n > 60)).getbbox()
                at = self.x[i] + x - art.width / 2
                out.extend([-(at + left), at + right - duel_art.WIDE])
        show(self, poses, hop, turn, **how)
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    with patch.object(duel_art.Fight, "show", watch), patch("random.shuffle"):  # three hits in a row for each
        for winner in (0, 1):
            duel_art.fight([coin] * 2, ["a", "b"], 5, winner)
    assert max(out) < 3
    jake = game_art.sign("jake", 58, 350, (255, 255, 255), 7, 1, "lm").getchannel("A")
    assert jake.crop((0, 0, 1, jake.height)).getextrema() == (0, 0)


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


def test_ppsize():
    async def go():
        db, guild, shop = await open_shop()
        member, other = ShopMember(guild, 1), ShopMember(guild, 2)
        cogs = {"Economy": NS(photos=AsyncMock(return_value=[QCOIN_BYTES()])), "Games": shop.bot.get_cog("Games")}
        bot = NS(get_cog=cogs.get)
        sent = NS(edit=AsyncMock())
        ctx = NS(defer=AsyncMock(), send=AsyncMock(return_value=sent), author=member)
        for n in (1, 7, 12):
            with quick(), patch("random.randint", return_value=n) as rolled, patch("cogs.fun.pp_art.measured", wraps=pp_art.measured) as drew:
                await Fun.ppsize.callback(Fun(bot), ctx, other)
            assert rolled.call_args.args == (1, pp_art.MOST) and drew.call_args.args == (n, QCOIN_BYTES())  # their face on it
            first, end = ctx.send.await_args.kwargs, sent.edit.await_args.kwargs
            assert first["content"] == f"Measuring {other.mention}..." and [f.filename for f in first["files"]] == ["game.gif"]
            assert first["allowed_mentions"].users == [other] and first["allowed_mentions"].everyone is False and first["allowed_mentions"].roles is False
            assert end["content"] == f"{other.mention}: 8{'=' * n}D **{pp_art.VERDICTS[n - 1][0]}**" and [f.filename for f in end["attachments"]] == ["result.jpg"]
            assert cogs["Economy"].photos.await_args.args == ([other],)  # whose face goes on it
        await Fun.ppsize.callback(Fun(bot), ctx)
        assert cogs["Economy"].photos.await_args.args == ([member],) and member.mention in ctx.send.await_args.kwargs["content"]
        assert ctx.defer.await_count == 4 and Fun.ppsize._buckets._cooldown  # it draws, so not too often
        await db.close()
    asyncio.run(go())


def QCOIN_BYTES() -> bytes:
    return (config.ROOT / "assets" / "games" / "qcoin.png").read_bytes()


@pytest.mark.parametrize("n", range(1, pp_art.MOST + 1))
def test_ppsize_pictures(n):
    data, seconds = pp_art.measure(n)
    moving = Image.open(io.BytesIO(data))
    assert moving.size == (560, 315) and "loop" not in moving.info and len(data) < 400_000 and 2 < seconds < 4.5
    moving.seek(moving.n_frames - 1)
    still = Image.open(io.BytesIO(pp_art.measured(n, None)))
    assert still.size == (1120, 630)
    apart = ImageChops.difference(moving.convert("RGB"), still.convert("RGB").reduce(2)).convert("L")
    assert ImageStat.Stat(apart).mean[0] < 8 and apart.resize((14, 8), Image.BOX).getextrema()[1] < 50  # it ends on the same picture, everywhere
    mine = Image.open(io.BytesIO(pp_art.measured(n, QCOIN_BYTES()))).convert("RGB")
    face = ImageChops.difference(mine, still.convert("RGB")).getbbox()
    assert face and face[2] < 200 and face[3] < 180  # their face is in the corner, and nothing else changed
    headline, line = pp_art.VERDICTS[n - 1]
    assert game_art.sign(headline, 104, game_art.W - 80, (255, 255, 255), 12, 1).width < 1150  # fits on one line, big
    assert len(pp_art.VERDICTS) == pp_art.MOST and len({h for h, _ in pp_art.VERDICTS}) == pp_art.MOST


@pytest.mark.parametrize("n", range(2, pp_art.MOST + 1))  # a 1 gets smaller at the end
def test_ppsize_picture_says_what_the_text_says(n):
    back, art, _ = pp_art.scene(n, pp_art.times(n)["end"], 1)
    at = [x for one, x, _ in art if one is pp_art.letter("=", 1)]
    assert len(at) == n and all(round(b - a, 6) == pp_art.PITCH for a, b in zip(at, at[1:]))  # one = for each, a mark apart
    verdict = game_art.sign(pp_art.VERDICTS[n - 1][0], 104, game_art.W - 80, pp_art.mood(n)[1], 12, 1)
    assert any(one is verdict for one, _, _ in art) and back == ("lose" if n <= 3 else "win" if n >= 9 else "calm")


def test_ppsize_glass_keeps_its_colors():
    """A GIF has 256 colors. The room seen through the glass has its own, or the glass changes color when the picture comes."""
    data, _ = pp_art.measure(1)
    moving = Image.open(io.BytesIO(data))
    moving.seek(moving.n_frames - 1)
    still = Image.open(io.BytesIO(pp_art.measured(1, None))).convert("RGB").reduce(2)
    x, y = (round(v / 2) for v in pp_art.scene(1, pp_art.times(1)["end"], 1)[2])
    for box in ((x - 30, y + 26, x + 30, y + 34), (x + 40, y + 40, x + 70, y + 60)):  # the room under the 8=D in the glass, and the handle
        apart = ImageChops.difference(moving.convert("RGB").crop(box), still.crop(box))
        assert max(ImageStat.Stat(apart).mean) < 6


def test_ppsize_jokes_show():
    """A 1 shrinks and gets the magnifying glass, and a 12 makes the ruler fall off. The rest keep the ruler, with no glass."""
    for n in range(1, pp_art.MOST + 1):
        end = pp_art.times(n)["end"]
        _, art, lens = pp_art.scene(n, end, 1)
        rulers = [one for one in art if one[0].size == pp_art.ruler(0, 1).size]
        assert (lens is not None) == (n == 1) and (not rulers) == (n == pp_art.MOST)
        _, before, _ = pp_art.scene(n, pp_art.times(n)["d"] - .01, 1)
        assert any(one[0] is pp_art.letter("=", 1) for one in before) and not any(one[0] is pp_art.letter("D", 1) for one in before)
    letters = [one for one in pp_art.scene(1, pp_art.times(1)["end"], 1)[1] if one[2] == pp_art.BASE - pp_art.SIZE * .4]
    assert len(letters) == 3 and all(one[0].height < pp_art.letter("D", 1).height * .4 for one in letters)  # 8=D, tiny now


def test_8ball_pictures():
    for mood, words in ANSWERS:
        assert mood in ball_art.MOODS and ball_art.lines(words)[1] > 60  # readable on a phone
        assert " ".join(ball_art.lines(words)[0]) == words
    still = Image.open(io.BytesIO(ball_art.shaken(words, mood)))
    data, seconds = ball_art.shake(words, mood)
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


# --- answering ---
class Asked:
    """A command someone used, up to Discord's side of it. `log` is what it got to hear."""

    def __init__(self, late: bool = False):
        self.log, self.files, self.known, self.hurry = [], [], not late, asyncio.Event()
        response = NS(is_done=lambda: bool(self.log and self.log[0] != "refused"), defer=self.defer, send_message=self.direct)
        self.interaction = NS(
            response=response, followup=NS(send=self.after), is_expired=lambda: False, command=NS(), _baton=None, client=None,
            channel=NS(), guild=None, user=None)
        message = NS(channel=NS(send=self.channel), _state=None)
        self.ctx = answer.Context(message=message, bot=None, view=None, interaction=self.interaction)

    async def defer(self, **how):
        await self.hurry.wait()
        self.log.append(("thinking", how["ephemeral"]))

    async def direct(self, content, ephemeral, file, **_):
        self.files.append(file and file.fp.read())
        if not self.known:
            self.log.append("refused")
            raise discord.NotFound(NS(status=404, reason="gone"), {"code": 10062, "message": "Unknown interaction"})
        self.log.append((content, ephemeral))
        return NS(resource=MagicMock(spec=discord.InteractionMessage))

    async def after(self, content, ephemeral, wait, **_):
        self.log.append(("after", content, ephemeral))

    async def channel(self, content, file=None):
        self.files.append(file and file.fp.read())
        self.log.append(("channel", content))


def test_commands_only_think_when_it_takes_long(monkeypatch):
    async def go():
        for hidden in (False, True):  # quick: one answer, and nothing after it
            quickly = Asked()
            monkeypatch.setattr(answer, "PATIENCE", .01)
            await quickly.ctx.defer(ephemeral=hidden)
            await quickly.ctx.send("hi")
            await quickly.ctx.late.timer
            assert quickly.log == [("hi", hidden)]
        slowly = Asked()
        await slowly.ctx.defer()
        await asyncio.sleep(.05)
        answering = asyncio.ensure_future(slowly.ctx.send("hi"))  # while Discord is still hearing that it takes longer
        await asyncio.sleep(.01)
        assert not slowly.log
        slowly.hurry.set()
        await answering
        assert slowly.log == [("thinking", False), ("after", "hi", False)]
        plain = Asked()
        await plain.ctx.send("hi")  # most commands never say that it can take longer
        assert plain.log == [("hi", False)] and not plain.ctx.late
        # Discord had stopped waiting. Coins may have moved, so it's shown anyway, but never what only one person should see.
        monkeypatch.setattr(answer, "PATIENCE", 60)
        for hidden in (False, True):
            late = Asked(late=True)
            await late.ctx.defer(ephemeral=hidden)
            file = discord.File(io.BytesIO(b"whole picture"), "x.jpg")
            if hidden:
                with pytest.raises(discord.NotFound):
                    await late.ctx.send("hi", file=file)
                assert late.log == ["refused"]
            else:
                await late.ctx.send("hi", file=file)
                assert late.log == ["refused", ("channel", "hi")] and late.files == [b"whole picture"] * 2
            late.ctx.late.timer.cancel()
    asyncio.run(go())


def test_every_command_gets_the_quick_answers():
    async def go():
        bot = qwotuhbot.QwotuhBot()
        bot._connection.user = NS(id=1)
        assert type(await bot.get_context(NS(content="", author=NS(id=1), _state=None))) is answer.Context
    asyncio.run(go())


def test_presses_are_answered_in_one_trip(monkeypatch):
    async def go():
        shop = NS(bot=None)
        one = answer.Press(press(shop, None))
        await one.change(content="a")
        await one.change(content="b")
        await one.say("c")
        click = one.interaction
        assert [c["content"] for c in changes(click)] == ["a", "b"] and click.response.edit_message.await_count == 1
        assert told(click) == ["c"] and click.followup.send.await_count == 1 and not click.response.defer.await_count
        one = answer.Press(press(shop, None), says=True)
        await one.say("only you", view=1)
        assert one.interaction.response.send_message.call_args.kwargs == {"ephemeral": True, "view": 1}
        monkeypatch.setattr(answer, "PATIENCE", 0)
        for says, how in ((False, {}), (True, {"ephemeral": True, "thinking": True})):
            slow = answer.Press(press(shop, None), says)
            await slow.late.timer
            assert slow.interaction.response.defer.call_args.kwargs == how
            await (slow.say("x") if says else slow.change(content="x"))
            assert (told(slow.interaction) or [changes(slow.interaction)[0]["content"]]) == ["x"]
            assert not slow.interaction.response.edit_message.await_count and not slow.interaction.response.send_message.await_count
        monkeypatch.setattr(answer, "PATIENCE", 60)
        missed = answer.Press(press(shop, None))  # Discord had stopped waiting
        missed.interaction.response.edit_message.side_effect = discord.NotFound(NS(status=404, reason="gone"), "gone")
        missed.interaction.message.edit = AsyncMock()
        file = discord.File(io.BytesIO(b"whole"), "x.gif")
        for how in ("files", "attachments"):  # the first try has read them
            file.fp.read()
            assert answer.again({how: [file]}) and file.fp.read() == b"whole"
        await missed.change(content="paid", attachments=[file])
        assert missed.interaction.message.edit.call_args.kwargs["attachments"][0].fp.read() == b"whole"
        for timer in asyncio.all_tasks() - {asyncio.current_task()}:
            timer.cancel()
    asyncio.run(go())


def test_press_waits_until_discord_heard_that_it_takes_longer(monkeypatch):
    assert .5 < answer.PATIENCE < 2  # Discord gives up after three seconds, and telling it takes a trip too

    async def go():
        monkeypatch.setattr(answer, "PATIENCE", 0)
        for says in (False, True):
            click, hurry, done = press(NS(bot=None), None), asyncio.Event(), []

            async def defer(**_):
                await hurry.wait()
                done.append(1)
            click.response.is_done, click.response.defer = lambda: bool(done), defer
            one = answer.Press(click, says)
            await asyncio.sleep(.01)
            answering = asyncio.ensure_future(one.say("x") if says else one.change(content="x"))
            await asyncio.sleep(.01)
            hurry.set()
            await answering
            assert not click.response.send_message.await_count and not click.response.edit_message.await_count
            assert (told(click) or [changes(click)[0]["content"]]) == ["x"]
    asyncio.run(go())
#14


def test_slow_presses_change_the_post_they_are_on(monkeypatch):
    """Discord has to hear which answer is coming. After the wrong one the post stays as it was, and they get "thinking" below it."""
    async def go():
        monkeypatch.setattr(answer, "PATIENCE", 0)
        db, guild, shop = await open_shop()
        economy, me, other = Economy(shop.bot), ShopMember(guild, 1), ShopMember(guild, 2)
        shop.bot.get_cog = {"Shop": shop, "Economy": economy}.get

        async def board(who, by):
            await asyncio.sleep(.02)
            return {"content": f"{by} for {who.id}", "view": Board(by)}
        economy.board = board
        levels = next(b for b in Board().children if b.label == "Levels")
        for button in (ShopButton("tab", "prestige"), levels):
            for by, how in ((me, {}), (other, {"ephemeral": True, "thinking": True})):
                await button.callback(click := press(shop, me, opened_by=by))
                assert click.response.defer.call_args.kwargs == how
                assert (len(changes(click)), len(told(click))) == ((1, 0) if by is me else (0, 1))
        assert told(click) == ["xp for 1"]
        await db.close()
    asyncio.run(go())
#8


def test_leaderboard_presses_take_turns_and_are_all_answered(monkeypatch):
    async def go():
        monkeypatch.setattr(answer, "PATIENCE", .01)
        db, guild, shop = await open_shop()
        economy, me, seen = Economy(shop.bot), ShopMember(guild, 1), []
        shop.bot.get_cog = {"Economy": economy}.get

        async def board(who, by):
            await asyncio.sleep(.1 if by == "coins" else 0)
            return {"content": by, "view": Board(by)}
        economy.board = board
        coins, levels = Board().children
        clicks = [press(shop, me, opened_by=me) for _ in range(2)]
        for click in clicks:
            click.response.edit_message = click.edit_original_response = AsyncMock(side_effect=lambda **what: seen.append(what["content"]))
        pressed = asyncio.gather(coins.callback(clicks[0]), levels.callback(clicks[1]))
        await asyncio.sleep(.06)
        assert clicks[1].response.defer.await_count == 1  # also while it waits for the one before it
        await pressed
        assert seen == ["coins", "xp"]  # what they pressed last is what stays
        await db.close()
    asyncio.run(go())
#10


def test_answers_arrive_after_a_lost_reply(monkeypatch):
    """Discord got the first answer, but the connection dropped before it could say so. Coins have moved, so the rest has to come."""
    has = discord.HTTPException(NS(status=400, reason="x"), {"code": answer.ANSWERED, "message": "already acknowledged"})

    def known(*_, **__):
        raise has

    async def go():
        monkeypatch.setattr(answer, "PATIENCE", 60)
        click = press(NS(bot=None), None)
        one = answer.Press(click)

        def lost(**_):
            if click.response.edit_message.await_count > 1:
                known()
            raise aiohttp.ServerDisconnectedError
        click.response.edit_message.side_effect = lost
        with pytest.raises(aiohttp.ServerDisconnectedError):
            await one.change(content="moving")
        file = discord.File(io.BytesIO(b"whole"), "x.gif")
        file.fp.read()
        await one.change(content="result", attachments=[file])
        assert file.fp.read() == b"whole"
        await one.change(content="more")
        assert [c.kwargs["content"] for c in click.edit_original_response.await_args_list] == ["result", "more"]
        assert click.response.edit_message.await_count == 2  # and not again after that
        await one.say("only you")
        assert click.followup.send.await_count == 1 and not click.response.send_message.await_count
        one = answer.Press(press(NS(bot=None), None), says=True)
        one.interaction.response.send_message.side_effect = known
        await one.say("only you")
        assert one.interaction.followup.send.call_args.kwargs == {"ephemeral": True}
        click.response.edit_message.side_effect = forbidden()  # anything else is still an error
        with pytest.raises(discord.Forbidden):
            await answer.Press(click).change(content="x")

        file = discord.File(io.BytesIO(b"whole"), "x.gif")
        for how in ({"files": [file]}, {"file": file}):
            for dropped in (False, True):  # whether the library heard by itself that Discord has the post already
                ask = Asked()
                await ask.ctx.defer()
                first, after, change = AsyncMock(side_effect=[aiohttp.ServerDisconnectedError()] * dropped + [has]), AsyncMock(), AsyncMock()
                ask.interaction.edit_original_response = change
                ask.interaction.response.send_message, ask.interaction.followup.send = first, after
                if dropped:
                    with pytest.raises(aiohttp.ServerDisconnectedError):
                        await ask.ctx.send("moving")
                file.fp.read()
                await ask.ctx.send("result", view=None, **how)  # in the post that's already there, or its buttons stay dead
                assert change.await_args.kwargs == {"content": "result", "attachments": [file]} and file.fp.read() == b"whole"
                await ask.ctx.send("one more", **how)
                assert after.await_args.args == ("one more",) and after.await_args.kwargs == {"wait": True, **how}
                assert file.fp.read() == b"whole" and first.await_count == 1 + dropped and change.await_count == after.await_count == 1
                ask.ctx.late.timer.cancel()
        for hidden in (False, True):  # nothing private in a post everyone sees
            ask = Asked()
            await ask.ctx.defer(ephemeral=hidden)
            ask.interaction.response.send_message, ask.interaction.edit_original_response = AsyncMock(side_effect=known), AsyncMock()
            await ask.ctx.send("secret", ephemeral=True)
            assert ask.log == [("after", "secret", True)] and not ask.interaction.edit_original_response.await_count
        monkeypatch.setattr(answer, "PATIENCE", 0)
        ask = Asked()
        ask.interaction.response.defer = AsyncMock(side_effect=known)
        await ask.ctx.defer()
        await ask.ctx.late.timer
        await ask.ctx.send("hi", ephemeral=False)  # Discord only has "is thinking", and a change wouldn't ping anyone
        assert ask.log == [("after", "hi", False)]
        slow = answer.Press(press(NS(bot=None), None))
        slow.interaction.response.defer.side_effect = known
        await slow.late.timer
        await slow.change(content="x")
        assert slow.interaction.edit_original_response.await_count == 1
        for timer in asyncio.all_tasks() - {asyncio.current_task()}:
            timer.cancel()
    asyncio.run(go())


def test_errors_are_told_once_whichever_way_is_open(caplog):
    async def go():
        for done, refused in ((False, False), (True, False), (False, True)):
            click = press(NS(bot=None), None)
            if done:
                await click.response.defer()
            for way in (click.response,):
                if done or refused:  # answered already, or just now by the timer
                    way.send_message.side_effect = discord.InteractionResponded(MagicMock()) if done else forbidden()
            await qwotuhbot.QwotuhBot.on_slash_error(None, click, commands.HybridCommandError(commands.BadArgument("no")))
            assert click.followup.send.await_count == (done or refused) and told(click)[-1] == "no Try `/help`."
            assert (click.followup.send if done or refused else click.response.send_message).call_args.kwargs == {"ephemeral": True}
        assert not caplog.records
        await qwotuhbot.QwotuhBot.on_slash_error(None, press(NS(bot=None), None), ValueError("a real bug"))
        assert len(caplog.records) == 1
    asyncio.run(go())


def test_unchanging_pictures_are_drawn_ahead():
    async def go():
        drawn = []

        def broken():
            raise MemoryError

        def picture(n):
            drawn.append((n, threading.current_thread().name[:5]))
        bot = NS(cogs={"a": NS(ahead=lambda: [partial(picture, 1), broken, partial(picture, 2)]), "b": NS()})
        await qwotuhbot.QwotuhBot.draw_ahead(bot)
        assert drawn == [(1, "later"), (2, "later")]  # so nobody waits for them
        for cog in (Games(None), Drops(None), Fun(None), heists.Heists(None)):
            assert cog.ahead()
        assert len(Fun(None).ahead()) == len(ANSWERS) + pp_art.MOST  # all of them fit
        assert ball_art.shake.cache_info().maxsize == len(ANSWERS) and pp_art.measure.cache_info().maxsize == pp_art.MOST
        assert len(KINDS) == game_art.fall.cache_info().maxsize
        kept = [game_art.flip, game_art.unbox, game_art.reels, heist_art.wires, heist_art.spots]
        assert all(hasattr(picture, "cache_info") for picture in kept)
    asyncio.run(go())


def test_what_is_drawn_ahead_is_what_gets_used():
    async def go():
        here, drew = threading.get_ident(), []
        await qwotuhbot.QwotuhBot.draw_ahead(NS(cogs={"a": NS(ahead=lambda: [lambda: drew.append(threading.get_ident())])}))
        assert drew and here not in drew  # or the bot hangs for as long as it draws
        bot = NS(user=1, home=1, change_presence=AsyncMock(), make_profile=AsyncMock(), draw_ahead=AsyncMock())
        await qwotuhbot.QwotuhBot.on_ready(bot)
        assert bot.draw_ahead.await_count == 1

        db, guild, drops, posted = await drop_bot()
        games, shop, member = drops.bot.get_cog("Games"), Shop(drops.bot), ShopMember(guild, 1)
        cogs = {"Games": games, "Drops": drops, "Shop": shop, "Fun": Fun(drops.bot), "Heists": heists.Heists(drops.bot), "Moderation": NS(blocked=lambda _: False)}
        drops.bot.get_cog = cogs.get
        kept = [game_art.flip, game_art.unbox, game_art.reels, game_art.fall, ball_art.shake, heist_art.wires, heist_art.spots, pp_art.measure]
        drawing.kept.clear()
        for art in kept:
            art.cache_clear()
        await qwotuhbot.QwotuhBot.draw_ahead(NS(cogs=cogs))
        await shop.on_ready()
        drawn = [art.cache_info().misses for art in kept]
        assert all(drawn) and set(shop.drawn) == set(TABS)
        await db.earn(1, coins=10 ** 6)
        with quick():
            for luck in (.1, .9):
                with patch("random.random", return_value=luck):
                    await games.flip(member, 1, AsyncMock())
            await games.spin(member, 1, AsyncMock())
            await games.open_box(member, AsyncMock())
            for one in ANSWERS:
                with patch("random.choice", return_value=one):
                    await Fun.eightball.callback(cogs["Fun"], NS(defer=AsyncMock(), send=AsyncMock()), question="x")
            cogs["Economy"] = NS(photos=AsyncMock(return_value=[b""]))
            for n in range(1, pp_art.MOST + 1):
                with patch("random.randint", return_value=n), patch("cogs.fun.pp_art.measured", return_value=b""):
                    await Fun.ppsize.callback(cogs["Fun"], NS(defer=AsyncMock(), send=AsyncMock(), author=member))
        for kind in KINDS:
            await db.run("DELETE FROM settings WHERE key = 'drop'")
            await drops.post(guild.general, kind)
        assert [art.cache_info().misses for art in kept] == drawn  # nothing had to be drawn again
        await db.close()
    asyncio.run(go())
#12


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
    """Someone using a button under the shop. Like Discord it takes one answer, and what comes after that goes another way."""
    answered = []
    response = NS(is_done=lambda: bool(answered), **{
        name: AsyncMock(side_effect=lambda *_, **__: answered.append(1)) for name in ("defer", "send_modal", "edit_message", "send_message")})
    return NS(
        user=member, client=shop.bot, permissions=NS(moderate_members=True),
        message=NS(flags=NS(ephemeral=private), interaction_metadata=opened_by and NS(user=opened_by)),
        response=response, followup=NS(send=AsyncMock()), edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
    )


def changes(click) -> list[dict]:
    """What someone's press made of the post."""
    return [call.kwargs for way in (click.response.edit_message, click.edit_original_response) for call in way.await_args_list]


def told(click) -> list[str]:
    """What only they got to read."""
    return [(call.args or [call.kwargs["content"]])[0] for way in (click.response.send_message, click.followup.send) for call in way.await_args_list]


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
        assert len(changes(mine)) == 1 and not told(mine) and not changes(theirs)
        assert theirs.response.send_message.call_args.kwargs["ephemeral"] and len(told(theirs)) == 1
        files = changes(mine)[0]["attachments"][0], theirs.response.send_message.call_args.kwargs["file"]
        assert [f.fp.read() for f in files] == [shop.drawn["stream"][1]] * 2  # the page they asked for, and all of it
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
        cog.photo, games.reveal = AsyncMock(return_value=b"x"), AsyncMock()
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
        still = Image.open(io.BytesIO(stash_art.counted(photo, "W" * 32, coins, "#1 on the leaderboard")))
        data, seconds = stash_art.count(photo, "W" * 32, coins, "#1 on the leaderboard")
        moving = Image.open(io.BytesIO(data))
        assert still.size == (1120, 630) and "loop" not in moving.info and len(data) < 3_000_000 and seconds < 4
        moving.seek(moving.n_frames - 1)
        apart = ImageChops.difference(moving.convert("RGB"), still.convert("RGB").reduce(2)).crop((20, 110, 280, 220)).reduce(4).convert("L")
        assert ImageStat.Stat(apart).mean[0] < 24  # it ends on the same number. Another one is at least 27 apart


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
                asset.read.side_effect = [discord.NotFound(NS(status=404, reason="gone"), "gone"), red]
            member.display_avatar = NS(replace=lambda asset=asset, **_: asset)
            await db.earn(i, coins=100_000 - i * 1000, gifted=i, xp=i * 100)
        await db.earn(99, coins=10**9)  # left the server
        assert [m.id for m, _ in await cog.ranking(guild, "coins")] == list(range(2, 16))
        assert [m.id for m, _ in await cog.ranking(guild, "xp")] == list(range(15, 1, -1))

        async def spots(viewer, by="coins"):
            with patch("cogs.economy.board_art.board", return_value=b"") as draw:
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
        assert changes(mine)[0]["content"] == "xp" and len(changes(mine)[0]["attachments"]) == 1 and not told(mine)
        assert not_mine.response.send_message.call_args.kwargs["ephemeral"] and told(not_mine) == ["xp"] and not changes(not_mine)
        assert Board().is_persistent()
        cogs["Economy"].board = AsyncMock(return_value={"content": "Nobody yet.", "view": Board()})
        await levels.callback(mine)
        assert changes(mine)[-1]["attachments"] == []
        await db.close()
    asyncio.run(go())


def test_everyone_is_next_to_their_own_photo():
    async def go():
        db, guild, shop = await open_shop()
        cog, reads = Economy(shop.bot), []
        with patch.object(cog, "photo", AsyncMock(side_effect=lambda member: member.id)), patch("cogs.economy.board_art.board", return_value=b"") as draw:
            for i in range(1, 16):
                ShopMember(guild, i).guild_permissions = NS(administrator=False)
                await db.earn(i, coins=1000 - i)
            await cog.board(guild.members[14], "coins")
        assert [p["avatar"] for p in draw.call_args.args[0]] == [*range(1, 11), 14]

        def member(n, url):
            async def read():
                reads.append(url)
                return url.encode()
            return NS(id=n, display_avatar=NS(replace=lambda **_: NS(url=url, read=read)))
        assert [await cog.photo(member(1, url)) for url in ("old", "new")] == [b"old", b"new"]  # they changed it
        for n in range(FACES + 5):
            await cog.photo(member(n, f"{n}"))
        assert len(cog.faces) == FACES  # 256 MB is all there is
        reads.clear()
        await cog.photo(member(0, f"{FACES + 4}"))
        assert not reads
        stuck = NS(display_avatar=NS(replace=lambda **_: NS(url="stuck", read=asyncio.Event().wait)))
        with patch("cogs.economy.asyncio", NS(**{**vars(asyncio), "wait_for": lambda what, _: asyncio.wait_for(what, .01)})):
            assert await asyncio.wait_for(cog.photo(stuck), 1) == (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
        await db.close()
    asyncio.run(go())
#11


# --- games ---
def quick():
    """Games without the wait."""
    return patch("cogs.games.asyncio", NS(**{**vars(asyncio), "sleep": AsyncMock()}))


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
        assert [s[:2] for s in shown_at] == [(7000, ["game.gif"]), (7000, ["result.jpg"])]
        again = shown_at[-1][2]
        stranger = NS(user=NS(id=2), response=NS(send_message=AsyncMock()))
        assert not await again.interaction_check(stranger)
        click = press(shop, member)
        with quick(), patch("random.random", return_value=0.9):
            await again.children[1].callback(click)  # double it
            await again.children[1].callback(click)
        assert await db.coins(1) == 5000 and len(changes(click)) == 2 and not click.response.defer.await_count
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
        with quick() as clock:
            await games.reveal(show, lambda: (b"moving", 7), lambda: b"still one", "You won")
            assert 6 < clock.sleep.await_args.args[0] <= 7  # the result waits for the end of the animation
            assert sizes == [6, 9, 9]  # the whole picture again, not what was left of it
            gone = AsyncMock(side_effect=discord.NotFound(NS(status=404, reason="gone"), "gone"))
            await games.reveal(gone, lambda: (b"moving", 0), lambda: b"still one", "You won")
            assert gone.await_count == 2
    asyncio.run(go())


def test_flip_and_spin_show_what_was_paid():
    async def go():
        db, guild, shop = await open_shop()
        games, member, reels = shop.bot.get_cog("Games"), ShopMember(guild, 1), ["bell", "bell", "lemon"]
        await db.earn(1, coins=1000)
        for luck, won in ((.1, True), (.9, False)):
            with quick(), patch("random.random", return_value=luck), patch("cogs.games.game_art.flip", return_value=(b"x", 0)) as moving, \
                    patch("cogs.games.game_art.flipped", return_value=b"x") as still:
                await games.flip(member, 100, AsyncMock())
            assert moving.call_args.args == (won,) and still.call_args.args[0] is won
        with quick(), patch("random.choices", return_value=reels), patch("cogs.games.game_art.spin", return_value=(b"x", 0)) as moving, \
                patch("cogs.games.game_art.spun", return_value=b"x") as still:
            await games.spin(member, 100, AsyncMock())
        assert moving.call_args.args[0] == still.call_args.args[0] == reels
        await db.close()
    asyncio.run(go())

    def end(gif, box):
        moving = Image.open(io.BytesIO(gif))
        moving.seek(moving.n_frames - 1)
        return moving.convert("RGB").crop(box)

    def apart(a, b):
        return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean)
    for won in (True, False):  # the coin when they win, the skull when they don't
        sides = []
        for name in ("qcoin", "skull"):
            page = game_art.small_rays(game_art.CALM).copy()
            game_art.put(page, game_art.icon(f"games/{name}.png", 150), 280, 176)
            sides.append(apart(end(game_art.flip(won)[0], (205, 101, 355, 251)), page.crop((205, 101, 355, 251))))
        assert (sides[0] < sides[1]) is won
    for reels in (["diamond", "cherry", "bell"], ["lemon"] * 3):
        still = Image.open(io.BytesIO(game_art.spun(reels, "", False, ""))).convert("RGB").reduce(2)
        assert apart(end(game_art.spin(reels)[0], (60, 60, 500, 210)), still.crop((60, 60, 500, 210))) < 20
#6


def test_again_without_the_coins_leaves_no_dead_buttons():
    async def go():
        db, guild, shop = await open_shop()
        games, member, show = shop.bot.get_cog("Games"), ShopMember(guild, 1), AsyncMock()
        await db.earn(1, coins=100)
        shop.bot.on_slash_error = partial(qwotuhbot.QwotuhBot.on_slash_error, None)
        with quick(), patch("random.random", return_value=.9):
            await games.flip(member, 100, show)
        again = show.await_args.kwargs["view"]
        await again.children[0].callback(click := press(shop, member))
        assert changes(click) == [{"view": None}] and click.response.edit_message.await_count == 1  # before the error becomes the answer
        assert len(told(click)) == 1 and "have that many" in told(click)[0]
        await again.on_timeout()
        assert show.await_args.kwargs == {"view": None}
        await db.close()
    asyncio.run(go())
#7


def test_film_keeps_every_moment():
    back, dot = Image.new("RGB", game_art.SMALL, game_art.CALM[0]), Image.new("RGBA", (40, 40), game_art.GOLD)
    film = game_art.Film([back], [dot], [game_art.GOLD])
    for x, stays in ((100, 30), (100, 200), (300, 40)):
        film.move(back, [(dot, x, 100)], stays)
    film.add(film.page.copy(), 60)
    with patch("core.drawing.give_way") as way:  # before each frame
        film.move(back, [(dot, 500, 100)])
    assert way.call_count == 1
    gif, seconds = film.done(1)
    moving, long = Image.open(io.BytesIO(gif)), []
    for i in range(moving.n_frames):
        moving.seek(i)
        long.append(moving.info["duration"])
    assert long == [230, 100, 5000] and 1.33 <= seconds < 1.4  # the last one stays until the result is there
    film = game_art.Film([back], [dot], [game_art.GOLD])
    film.add(page := film.flat(back))
    page.paste(film.flat(Image.new("RGB", page.size, game_art.GOLD)))  # whoever made the page may go on using it
    film.add(page)
    assert Image.open(io.BytesIO(film.done()[0])).convert("RGB").getpixel((5, 5)) == film.flat(back).convert("RGB").getpixel((5, 5))
#16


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
        assert long / 1000 <= seconds < long / 1000 + 3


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


def test_pictures_nobody_waits_for_give_way():
    async def go():
        order = []

        def film(name):
            for i in range(5):
                drawing.give_way()
                order.append(f"{name}{i}")
                time.sleep(.02)
            return name
        ahead = asyncio.ensure_future(drawing.draw(partial(film, "a"), ahead=True))
        while not order:
            await asyncio.sleep(.001)
        assert await drawing.draw(partial(film, "b")) == "b" and await ahead == "a"
        start = order.index("b0")
        assert start < 4 and len([one for one in order[start:order.index("b4")] if one[0] == "a"]) <= 1  # only the frame it was on
        with pytest.raises(ZeroDivisionError):
            await drawing.draw(lambda: 1 / 0)
        assert await asyncio.wait_for(drawing.draw(partial(film, "c"), ahead=True), 5) == "c"  # also goes on after something broke
        # Once someone waits for it, it gets done no matter how many others are in line.
        order.clear()
        ahead = asyncio.ensure_future(drawing.draw(partial(film, "e"), ahead=True))
        others = [asyncio.ensure_future(drawing.draw(partial(film, "f"))) for _ in range(6)]
        await asyncio.sleep(.06)
        assert order.count("e1") == 0 and await drawing.need(ahead) == "e" and not others[2].done()
        film_again = asyncio.ensure_future(drawing.draw(partial(film, "g"), ahead=True))
        await asyncio.sleep(.05)
        assert "g1" not in order and not others[-1].done()  # the next one gives way again
        film_again.cancel()
        with pytest.raises(asyncio.CancelledError):
            await drawing.need(film_again)
        await asyncio.gather(*others)
        assert drawing.needed == drawing.waiting == 0 and drawing.free.is_set()

        calls = []

        @lru_cache
        def same(n, big=1):
            calls.append(n)
            return n * big
        assert [await drawing.draw(partial(same, 2)) for _ in range(2)] == [2, 2] and calls == [2]
        assert await drawing.draw(partial(same, 2, big=3)) == 6  # not mixed up
        busy = asyncio.ensure_future(drawing.draw(partial(film, "d")))
        await asyncio.sleep(.01)
        assert await drawing.draw(partial(same, 2)) == 2 and not busy.done()  # what's already drawn doesn't wait in line
        await busy
    asyncio.run(go())


def test_private_box_asks_discord_before_it_costs_anything():
    async def go():
        db, guild, shop = await open_shop()
        games, member, show = shop.bot.get_cog("Games"), ShopMember(guild, 1), AsyncMock()
        await db.earn(1, coins=BOX_PRICE * 2)
        with quick(), patch("random.choices", return_value=[1_000]):
            await games.open_box(member, show)
            again, have = show.await_args.kwargs["view"], await db.coins(1)
            click = press(shop, member, private=True)
            click.response.defer.side_effect = discord.NotFound(NS(status=404, reason="late"), "late")  # this post can't be changed anymore
            with pytest.raises(discord.NotFound):
                await again.children[0].callback(click)
            assert await db.coins(1) == have == 6_000
            first, clicks = len(show.await_args_list), [click, press(shop, member, private=True)]
            await db.earn(1, coins=BOX_PRICE)  # enough for two
            for click in clicks:
                click.response.defer.side_effect = partial(asyncio.sleep, .01)  # so both are asking at the same time
            await asyncio.gather(*(again.children[0].callback(click) for click in clicks))
            assert await db.coins(1) == 7_000 and len(show.await_args_list) == first  # the button still worked, and opened one box
            await db.spend(1, 1_000)
            await games.reveal(show, lambda: (b"x", 0), lambda: b"x", "", {"x": partial(games.open_box, member)}, member)
            await show.await_args.kwargs["view"].children[0].callback(click := press(shop, member, private=True))
        assert click.response.defer.await_count == 1 and len(changes(click)) == 2 and await db.coins(1) == 2_000
        await db.close()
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
    economy.photo = AsyncMock(return_value=(config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes())
    return db, guild, drops, posted


def on_drop(drops, member, post):
    click = press(drops, member)
    click.message = NS(id=post.id, edit=AsyncMock(side_effect=discord.NotFound(NS(status=404, reason="gone"), "gone")))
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
        assert [len(told(c)) for c in clicks].count(1) == 5
        shown = next(changes(c) for c in clicks if changes(c))
        assert shown[0]["view"] is None and [f.filename for s in shown[1:] for f in s["attachments"]] == ["game.gif", "result.jpg"]
        assert f"{coins:,}" in shown[-1]["content"] and shown[-1]["view"] is None
        assert await drops.post(guild.general) and len(posted) == 2
        await Grab().grab.callback(old := on_drop(drops, people[0], posted[0]))  # the first one's button does nothing now
        assert len(told(old)) == 1 and await db.get("drop")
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
            assert len(told(late)) == 1 and await db.coins(1) == 0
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
        click.response.edit_message.side_effect = click.edit_original_response.side_effect = discord.NotFound(
            NS(status=404, reason="gone"), "gone")  # deleted right after the press
        await Grab().grab.callback(click)
        assert await db.coins(1) == coins and f"{coins:,}" in told(click)[-1]
        await db.close()
    asyncio.run(go())


def test_group_chest_with_a_crowd_while_discord_has_trouble():
    async def go():
        db, guild, drops, posted = await drop_bot()
        people, down = [ShopMember(guild, n) for n in range(1, 13)], discord.DiscordServerError(NS(status=500, reason="x"), "x")
        await drops.post(guild.general, "group")
        click = on_drop(drops, people[0], posted[0])
        click.response.edit_message.side_effect = down
        with patch("cogs.drops.asyncio", NS(**{**vars(asyncio), "sleep": AsyncMock()})) as clock:
            await Grab().grab.callback(click)
        assert clock.sleep.await_count == 1  # they're in, so the clock runs
        drop = await db.get("drop")
        await db.set("drop", {**drop, "people": [p.id for p in people], "ends": time.time() - 1})
        posted[0].edit.side_effect = [None, None, down]
        with quick(), patch("cogs.drops.game_art.grabbed", return_value=b"x") as still:
            await drops.clear()  # an error here would stop the clean-up for good
        assert len(still.call_args.args[1]) == game_art.SHOWN and await db.coins(12) == drop["coins"] // 12
        await drops.post(guild.general, "bag")
        with quick(), patch("cogs.drops.game_art.grabbed", return_value=b"x") as still:
            await Grab().grab.callback(click := on_drop(drops, people[0], posted[1]))
        assert len(still.call_args.args[1]) == 1 and all("grabbed the money bag" in c["content"] for c in changes(click))
        await db.close()
    asyncio.run(go())
#15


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
        for edits, private in ([None, gone], 1), ([dropped, None], 0):
            await drops.post(guild.general, "bag")
            coins, click = (await db.get("drop"))["coins"], on_drop(drops, ShopMember(guild, 1), posted[-1])
            click.edit_original_response.side_effect = edits
            with quick():
                await Grab().grab.callback(click)
            assert f"{coins:,}" in (told(click)[0] if private else changes(click)[-1]["content"]) and len(told(click)) == private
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
        with patch("cogs.drops.asyncio", NS(**{**vars(asyncio), "sleep": sleep})), quick():
            first = asyncio.create_task(Grab().grab.callback(clicks[0]))
            while not naps:
                await asyncio.sleep(0)
                await db.one("SELECT 1")
            await asyncio.gather(*(Grab().grab.callback(c) for c in clicks[1:]))
            await Grab().grab.callback(clicks[1])  # pressed again
            assert len(told(clicks[1])) == 1 and len(naps) == 1 and SHARE - 1 < naps[0] < SHARE + 1
            assert not await drops.post(guild.general) and await db.coins(1) == 0
            with patch("time.time", return_value=time.time() + SHARE + 1):
                late = on_drop(drops, ShopMember(guild, 9), posted[0])
                await Grab().grab.callback(late)
                slept.set()
                await first
        assert [await db.coins(p.id) for p in people] == [coins // 7] * 7 and await db.coins(9) == 0
        shown = [c.kwargs for c in posted[0].edit.await_args_list]
        assert f"{coins // 7:,}" in shown[-1]["content"] and shown[-1]["attachments"][0].filename == "result.jpg" and not posted[0].delete.await_count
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
        still = Image.open(io.BytesIO(game_art.grabbed(*won)))
        for moving in (game_art.fall(kind, drop.name), game_art.opening(*won)[0]):
            picture = Image.open(io.BytesIO(moving))
            assert picture.n_frames > 20 and "loop" not in picture.info and len(moving) < 2_000_000
        picture.seek(picture.n_frames - 1)  # the opening ends on the result, so swapping them can't be seen
        apart = ImageChops.difference(picture.convert("RGB").reduce(4), still.convert("RGB").reduce(8)).convert("L")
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
                self.shown += [call.kwargs for call in click.response.edit_message.await_args_list]
        return NS(id=7, channel=NS(id=8))

    def texts(self):
        return [s["content"] for s in self.shown if "content" in s]


@pytest.fixture
def undrawn(monkeypatch):
    """Only the rules of a heist, because drawing takes long."""
    moving = heist_art.snip, heist_art.search, heist_art.grab, heist_art.drive
    monkeypatch.setattr(heists, "drawing", NS(draw=AsyncMock(
        side_effect=lambda picture: (b"", 0) if getattr(picture, "func", None) in moving else b"")))


async def heist_bot():
    db, guild, shop = await open_shop()
    cog, economy = heists.Heists(shop.bot), Economy(shop.bot)
    games = shop.bot.get_cog("Games")
    shop.bot.get_cog = {"Games": games, "Economy": economy, "Heists": cog}.get
    economy.photo = AsyncMock(return_value=(config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes())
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
        await lobby.start.callback(again := press(h.cog, host))
        assert again.response.defer.await_count == 1 and not again.response.edit_message.await_count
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
        heists.drawing.draw = AsyncMock(side_effect=lambda picture: (b"", 3) if getattr(picture, "func", None) is heist_art.snip else b"x")

        async def show(**what):
            if [a for a in what.get("attachments", []) if a.filename == "heist.gif"]:
                raise aiohttp.ServerDisconnectedError()  # only an animation, so it goes on without it
            if isinstance(what.get("view"), heists.Choice) and len(h.script) == 0:
                assert await h.db.get("heist") == [8, 7] and what["attachments"][0].fp.read() == b"x"
                raise discord.DiscordServerError(NS(status=500, reason="x"), "x")
            said.append(what.get("content"))
            return await h.show(**what)
        with rigged(["blue"], []), patch("cogs.heists.stage", lambda send: show), patch.object(heists.asyncio, "sleep", AsyncMock()) as sleep:
            with pytest.raises(discord.DiscordServerError):
                await heists.Heists.heist.callback(h.cog, ctx, 500)
        sleep.assert_awaited_once_with(0)  # nobody sees that animation, so nobody waits for it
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

            async def starts():  # the heist starts while Discord is being answered
                crew.extend(lobby.crew)
                lobby.done.set()
            crew, click.response.defer = [], starts
            await lobby.leave.callback(click)
            assert who not in crew and not click.edit_original_response.await_count
            await lobby.decided()
            late = press(h.cog, ShopMember(h.guild, 3))
            await h.db.earn(3, coins=500)
            await lobby.join.callback(late)
            assert "Too late" in late.response.send_message.call_args.args[0] and not lobby.is_finished()

        people = [ShopMember(h.guild, n) for n in range(1, 6)]
        for one in people:
            one.mention = f"<@{one.id}>"
        for early in (5, 3):  # everyone picks at the same moment, or the time runs out on two of them
            choice, shown, clicks = heists.Choice(people, "?", heists.WIRES.choices), [], [press(h.cog, one) for one in people]

            async def slow(content, view=False):
                await asyncio.sleep(.02)
                shown.append((content, view))
            for click in clicks:
                click.response.edit_message = click.edit_original_response = slow
            choice.ends = time.time() + (5 if early == 5 else .01)
            pressing = asyncio.gather(*(choice.press("red", click) for click in clicks[:early]))
            await choice.decided()
            await choice.close(slow, content=choice.words(True))
            assert shown[-1] == (choice.words(True), None) and "Still thinking" not in shown[-1][0]  # the newest list is the one that stays
            assert [view for _, view in shown].count(None) == 1 and len(shown) <= 3  # nobody waits for five lists after each other
            await pressing
            assert len(shown) <= 3 and [c.response.defer.await_count for c in clicks[:early]] == [0] + [1] * (early - 1)
            await choice.press("blue", late := press(h.cog, people[4]))
            assert late.response.defer.await_count == 1 and 5 not in choice.picked or early == 5

        choice = heists.Choice([host], "?", heists.WIRES.choices)  # the answer to the last press got lost, so the bot does it
        lost = press(h.cog, host)
        lost.response.edit_message.side_effect = aiohttp.ServerDisconnectedError()
        with pytest.raises(aiohttp.ServerDisconnectedError):
            await choice.press("red", lost)
        await choice.decided()
        await choice.close(show := AsyncMock())
        assert show.await_args.kwargs == {"view": None}
        await h.db.close()
    asyncio.run(go())


def test_heist_post_deleted_while_choosing_costs_nobody(undrawn):
    async def go():
        for presses, picks, police, has in (
            ([""], ["red"] * 3, [], 1000),  # both are too slow at the wires, and get caught
            (["red", "crate", "more"], ["blue", "trash"], [0], 1300),  # one is too slow in the vault, and the police come for the other
        ):
            h = await heist_bot()
            people = [ShopMember(h.guild, 1), ShopMember(h.guild, 2)]
            for one in people:
                await h.db.earn(one.id, coins=1000)
            ctx = NS(author=people[0], channel=NS(mention="#x"), defer=AsyncMock(), send=AsyncMock())
            h.script = [[(people[1], "join"), (people[0], "start")], *[[(one, key) for one in people if key] for key in presses]]
            h.script[-1] = h.script[-1][:1]

            async def show(**what):
                if "Too slow:" in what.get("content", "") and not what["view"]:
                    raise discord.NotFound(NS(status=404, reason="gone"), "gone")
                return await h.show(**what)
            with rigged(picks, police), patch("cogs.heists.stage", lambda send: show), patch.object(heists, "THINK", .05):
                with pytest.raises(commands.BadArgument):
                    await heists.Heists.heist.callback(h.cog, ctx, 500)
            assert not h.script and [await h.db.coins(one.id) for one in people] == [has] * 2  # they never saw what happened
            await h.db.close()
    asyncio.run(go())


def test_heist_presses_while_discord_is_slow(undrawn):
    async def go():
        h = await heist_bot()
        people, log = [ShopMember(h.guild, n) for n in range(1, 7)], []
        for one in people:
            await h.db.earn(one.id, coins=1000)

        def clicked(member, then=lambda: None):
            async def edit(**what):
                await asyncio.sleep(.05)
                log.append(what)
                then()

            async def defer():
                await asyncio.sleep(.03)
            click = press(h.cog, member)
            click.response.edit_message, click.edit_original_response = AsyncMock(side_effect=edit), AsyncMock(side_effect=edit)
            click.response.defer = AsyncMock(side_effect=defer)
            return click
        lobby, start = heists.Lobby(h.cog, people[0], 500), clicked(people[0])
        joining = [asyncio.ensure_future(lobby.join.callback(clicked(people[1])))]
        while not lobby.editing.locked():
            await asyncio.sleep(0)
        joining.append(asyncio.ensure_future(lobby.start.callback(start)))
        await lobby.decided()
        await lobby.close(clicked(people[0]).edit_original_response)
        await asyncio.gather(*joining)  # the start had to wait for the join, and by now the wires are up, so it keeps off the buttons
        assert not start.edit_original_response.await_count and [what.get("view", 1) for what in log] == [1, None]

        log.clear()
        choice, late, tasks = heists.Choice(people, "?", heists.WIRES.choices), [clicked(one) for one in people[2:5]], []
        first = clicked(people[0], lambda: tasks.extend(asyncio.ensure_future(choice.press("red", click)) for click in late))
        await asyncio.gather(choice.press("red", first), choice.press("red", clicked(people[1])))  # the others press right between these two
        await asyncio.gather(*tasks)
        assert len(tasks) == 3 and len(log) <= 3 and all(click.response.defer.await_count == 1 for click in late)  # so nobody waits in line
        await choice.press("red", after := clicked(people[2]))
        assert after.response.edit_message.await_count == 1  # and once it's quiet again a press is answered in one go
        await h.db.close()
    asyncio.run(go())


def test_heist_lobby_ends_with_the_newest_crew(undrawn):
    """Discord takes a moment for every edit here. What it does last is what people see."""
    async def go():
        h, log = await heist_bot(), []
        people = [ShopMember(h.guild, n) for n in range(1, 7)]
        for one in people:
            one.mention = f"<@{one.id}>"
            await h.db.earn(one.id, coins=1000)

        def clicked(member, then=lambda: None):
            async def edit(**what):
                then()
                for _ in range(20):  # everyone else goes on meanwhile
                    await asyncio.sleep(0)
                log.append(what.get("content", "buttons gone"))
            click = press(h.cog, member)
            click.edit_original_response = click.response.edit_message = edit
            return click
        lobby, clicks = heists.Lobby(h.cog, people[0], 500), [clicked(one) for one in people[1:]]
        async with lobby.editing:  # an edit that takes forever
            joining = asyncio.gather(*(lobby.join.callback(click) for click in clicks))
            while sum(c.response.defer.await_count for c in clicks) < 5:  # Discord doesn't wait for long, so they're all answered first
                await asyncio.sleep(.001)
        await joining
        assert len(log) <= 2 and all(one.mention in log[-1] for one in people)

        async def show(**what):
            if isinstance(view := what.get("view"), heists.Lobby):  # someone joins just before the time is up
                joins.append(asyncio.ensure_future(view.join.callback(clicked(people[1], view.done.set))))
            elif isinstance(view, heists.Choice):
                assert people[1].mention in log[0]  # so it can't end up over the wires
                raise InterruptedError
            return NS(id=7, channel=NS(id=8))
        log.clear()
        joins = []
        with pytest.raises(InterruptedError):
            await h.cog.rob(people[0], 500, show)
        await h.db.close()
    asyncio.run(go())


def test_heist_draws_while_discord_answers(undrawn):
    """Every trip to Discord takes a moment, and the drawing doesn't wait for it."""
    async def go():
        h, log = await heist_bot(), []
        me = ShopMember(h.guild, 1)
        await h.db.earn(1, coins=1000)

        async def draw(picture):
            log.append(getattr(picture, "func", picture).__name__)
            return (b"", 0) if log[-1] == "snip" else b""

        async def slow(**what):
            await asyncio.sleep(.4)
            log.append("buttons gone")

        async def show(**what):
            if view := what.get("view"):
                click = press(h.cog, me)
                click.response.edit_message = slow
                pressed = view.start.callback if isinstance(view, heists.Lobby) else lambda click: view.press("red", click)
                asyncio.get_running_loop().call_later(.3, lambda: asyncio.ensure_future(pressed(click)))
            elif what.get("attachments"):
                raise InterruptedError  # the animation
            return NS(id=7, channel=NS(id=8))
        heists.drawing.draw = draw
        with rigged(["blue"], []), pytest.raises(InterruptedError):
            await h.cog.rob(me, 500, show)
        assert log == ["lobby", "wires", "buttons gone", "snip", "buttons gone"]
        await h.db.close()
    asyncio.run(go())


def test_heist_draws_ahead(monkeypatch):
    """Nobody waits for a picture that could have been drawn while they were looking at the one before it."""
    async def go():
        h, log, real = await heist_bot(), [], asyncio.sleep
        me = ShopMember(h.guild, 1)
        await h.db.earn(1, coins=1000)
        h.script = [[(me, "start")], [(me, "red")], [(me, "crate")], [(me, "more")], [(me, "run")]]

        async def draw(picture):
            name = getattr(picture, "func", picture).__name__
            log.append(f"draw {name}")
            return (name.encode(), 3) if name in ("snip", "search", "grab", "drive") else name.encode()

        async def sleep(seconds):
            log.append("play")
            for _ in range(3):
                await real(0)
            log.append("over")

        async def show(**what):
            if what.get("attachments"):
                log.append(f"show {what['attachments'][0].fp.read().decode()}")
            return await h.show(**what)
        monkeypatch.setattr(heists, "drawing", NS(draw=draw))
        with rigged(["blue", "trash"], [99]), patch.object(heists.asyncio, "sleep", sleep):
            await h.cog.rob(me, 500, show)
        order = ["snip", "spots", "search", "vault", "grab", "vault", "grab", "drive", "getaway"]
        expected = ["draw lobby", "show lobby", "draw wires", "show wires", "draw snip"]
        for now, then in zip(order, order[1:]):
            if now in ("snip", "search", "grab", "drive"):
                expected += [f"show {now}", "play", f"draw {then}", "over"]
            else:  # people are choosing, and what comes of it can't be drawn before
                expected += [f"show {now}", f"draw {then}"]
        assert log == [*expected, "show getaway"]
        assert await h.db.coins(1) == 1500 and not await h.db.all("SELECT * FROM stakes")
        await h.db.close()
    asyncio.run(go())


def test_heist_animations_leave_nothing_behind(monkeypatch):
    """Only where something moved gets drawn, so every frame is compared to the whole page."""
    coin, whole = (config.ROOT / "assets" / "bot" / "avatar.png").read_bytes(), []
    move, add = heist_art.Show.move, heist_art.Show.add

    def keep(film, page):
        page = page.quantize(palette=film.colors, dither=Image.Dither.NONE).convert("RGB").tobytes()
        if not whole or whole[-1] != page:
            whole.append(page)

    def moving(self, back, art, *time):
        page = back.copy()
        for one, x, y in art:
            game_art.put(page, one, x / 2, y / 2)
        keep(self, page)
        move(self, back, art, *time)

    def adding(self, page, *rest):
        if page.size == game_art.SMALL:
            keep(self, page)
        add(self, page, *rest)
    monkeypatch.setattr(heist_art.Show, "move", moving)
    monkeypatch.setattr(heist_art.Show, "add", adding)
    for moves, *what in (
        (heist_art.snip, [coin] * 2, ["red", "blue"], "red", "x"), (heist_art.search, [coin] * 2, ["crate", "trash"], "crate", "x"),
        (heist_art.grab, [coin] * 2, [True, False], 800, 1000, False, "x"), (heist_art.drive, [coin]),
    ):
        whole.clear()
        film = Image.open(io.BytesIO(moves(*what)[0]))
        frames = []
        for i in range(film.n_frames):
            film.seek(i)
            frames.append(film.convert("RGB").tobytes())
        assert frames == whole, moves


def test_heist_pictures():
    coin = (config.ROOT / "assets" / "roles" / "qcoin.png").read_bytes()
    for many in (1, 8):
        crew = [coin] * many
        for still in (heist_art.lobby(crew, 10_000), heist_art.wires(), heist_art.spots(), heist_art.vault(crew, 45_000, 50),
                      heist_art.getaway(crew, [80_000, 0] * 4 if many == 8 else [0], 10_000)):
            assert Image.open(io.BytesIO(still)).size == (1120, 630) and len(still) < 400_000
        for wrong in ("red", "white"):  # somebody picked it, or nobody did
            assert len(heist_art.snip(crew, ["red"] * many, wrong, "x")[0]) < 1_000_000
        for wrong in ("crate", "locker"):
            assert len(heist_art.search(crew, ["crate"] * many, wrong, "x")[0]) < 1_000_000
        for stays in ([True] * many, [False] * many, [True] + [False] * (many - 1)):
            for busted in (True, False):
                gif, seconds = heist_art.grab(crew, stays, 800, 1000, busted, "x")
                assert len(gif) < 1_200_000 and seconds < 7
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
