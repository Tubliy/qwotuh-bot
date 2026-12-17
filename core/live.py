"""Is the stream on, and does the server need to hear about it?

Kept free of Discord so it can be tested on its own: checkers answer True, False or
None (could not tell), and step() turns those answers into one action.
"""
import json
import logging
import re
import time

import aiohttp
from TikTokLive import TikTokLiveClient
from TikTokLive.client.web.routes.fetch_room_id_api import FetchRoomIdAPIRoute

from core import config

log = logging.getLogger("live")

MISSES_TO_END = 3  # offline answers in a row before a stream counts as over
RESUME_WINDOW = 20 * 60  # back within this long = same stream, no second ping
MAX_BLIND = 6 * 3600  # an unconfirmed stream is closed after this long
MAX_BLIND_MANUAL = 2 * 3600  # /golive may start a new post over one unconfirmed this long

IDLE = {"active": False, "platforms": [], "message": None, "channel": None, "started": 0, "ended": 0, "misses": 0,
        "seen": 0, "manual": False, "peak": 0, "title": ""}


def step(
    state: dict, status: dict[str, bool | None], now: float, manual: bool = False, began: float = 0,
) -> tuple[str | None, dict]:
    """Return (action, new state). Action is announce, resume, update, end or None.

    manual means someone ran /golive: offline answers are ignored until a check confirms it.
    began is when TikTok says this stream started. If that's well after the last sighting, it's a new stream.
    """
    state = {**IDLE, **state}
    live = [p for p, on in status.items() if on]

    if state["active"] and (
        now - state["seen"] > (MAX_BLIND_MANUAL if manual else MAX_BLIND) or began - state["seen"] > RESUME_WINDOW
    ):
        state.update(active=False, ended=state["seen"], misses=0, manual=False)
        if not live:
            return "end", state

    if live:
        state.update(misses=0, seen=now)
        if not manual:
            state["manual"] = False
        if not state["active"]:
            resumed = bool(state["message"]) and now - state["ended"] < RESUME_WINDOW
            if not resumed:
                state.update(platforms=[], message=None, channel=None, started=now, peak=0, title="")
            state.update(active=True, manual=manual)
            state["platforms"] = sorted({*state["platforms"], *live})
            return ("resume" if resumed else "announce"), state
        if new := set(live) - set(state["platforms"]):
            state["platforms"] = sorted({*state["platforms"], *new})
            return "update", state
        return None, state

    if state["manual"]:
        return None, state
    unknown = any(status.get(p) is None for p in state["platforms"])
    if state["active"] and not unknown:
        state["misses"] += 1
        if state["misses"] >= MISSES_TO_END:
            state.update(active=False, ended=now, misses=0)
            return "end", state
    return None, state


def read_room(room: dict) -> tuple[bool | None, dict]:
    """TikTok's room data -> (is it live, what to show). 2 is live, 3 is paused, 4 is over."""
    status = int(room.get("status") or 0)
    if status == 4:  # it keeps sending the last stream's title, so that's dropped here
        return False, {}
    if status not in (2, 3):
        return None, {}
    return True, {
        "title": (room.get("title") or "").strip(),
        "cover": room.get("coverUrl") or room.get("squareCoverImg") or "",
        "viewers": int((room.get("liveRoomStats") or {}).get("userCount") or 0),
        "started": int(room.get("startTime") or 0),
    }


VIDEO_PAGE = re.compile(r'<script id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>', re.S)


def read_videos(html: str) -> list[dict]:
    """TikTok's public embed page -> his latest videos, newest first. Raises if the page changed.

    Pinned videos come first on the page, so the order there means nothing. The top half of a video's id is when it was made.
    """
    pages = json.loads(VIDEO_PAGE.search(html)[1])["source"]["data"].values()
    listed = next(p["videoList"] for p in pages if isinstance(p, dict) and "videoList" in p)
    videos = [{
        "id": int(v["id"]), "made": int(v["id"]) >> 32, "title": (v.get("desc") or "").strip(), "cover": v.get("coverUrl") or "",
    } for v in listed if not v.get("privateItem")]
    return sorted(videos, key=lambda v: v["id"], reverse=True)


def read_fans(html: str) -> dict:
    """The same page -> his followers and likes."""
    pages = json.loads(VIDEO_PAGE.search(html)[1])["source"]["data"].values()
    info = next(p["userInfo"] for p in pages if isinstance(p, dict) and "userInfo" in p)
    return {"followers": int(info["followerCount"]), "likes": int(info["heartCount"])}


class TikTok:
    def __init__(self, user: str):
        self.user = user
        self.client = TikTokLiveClient(unique_id=f"@{user}")
        self.stream: dict = {}  # title, cover, viewers and start time, while live

    async def is_live(self) -> bool | None:
        try:
            data = await FetchRoomIdAPIRoute.fetch_user_room_data(self.client.web, self.user)
            on, self.stream = read_room(data["data"]["liveRoom"])
        except Exception as e:  # TikTok has no official API; any failure means "unknown"
            log.warning("TikTok check failed: %s: %s", type(e).__name__, e)
            return None
        return on


class Twitch:
    """Official Helix API. Stays off until a client id and secret are set."""

    def __init__(self, user: str, session: aiohttp.ClientSession):
        self.user, self.session = user, session
        self.token, self.expires = "", 0.0
        self.stream: dict = {}

    async def _auth(self) -> None:
        params = {
            "client_id": config.TWITCH_CLIENT_ID,
            "client_secret": config.TWITCH_CLIENT_SECRET,
            "grant_type": "client_credentials",
        }
        async with self.session.post("https://id.twitch.tv/oauth2/token", data=params) as r:
            r.raise_for_status()
            body = await r.json()
        self.token, self.expires = body["access_token"], time.time() + body["expires_in"] - 300

    async def is_live(self) -> bool | None:
        if not (config.TWITCH_CLIENT_ID and config.TWITCH_CLIENT_SECRET):
            return False
        try:
            if time.time() >= self.expires:
                await self._auth()
            headers = {"Client-Id": config.TWITCH_CLIENT_ID, "Authorization": f"Bearer {self.token}"}
            async with self.session.get(
                "https://api.twitch.tv/helix/streams", params={"user_login": self.user}, headers=headers
            ) as r:
                if r.status == 401:
                    self.expires = 0
                r.raise_for_status()
                data = (await r.json())["data"]
        except Exception as e:
            log.warning("Twitch check failed: %s", type(e).__name__)
            return None
        self.stream = data[0] if data else {}
        return bool(data)
