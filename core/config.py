"""Settings. Secrets and per-host values come from the environment (see .env.example)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _int(name: str, default: int = 0) -> int:
    return int(os.getenv(name) or default)


TOKEN = os.getenv("DISCORD_TOKEN", "")
GUILD_ID = _int("GUILD_ID", 1227465710834417704)  # Qwotuh's Server
OWNER_ID = _int("OWNER_ID", 400402306836856833)
STREAMER_ID = _int("STREAMER_ID", 795417945105891352)


def data_dir(disk: Path = Path("/data")) -> Path:
    """Bot hosts wipe the code folder on every update and keep a disk at /data, so coins and cases go there."""
    if chosen := os.getenv("DATA_DIR"):
        return Path(chosen)
    return disk / "qwotuh" if os.name != "nt" and disk.is_dir() and os.access(disk, os.W_OK) else ROOT / "data"


DATA_DIR = data_dir()

TIKTOK_USER = os.getenv("TIKTOK_USER", "qwotuh")
TWITCH_USER = os.getenv("TWITCH_USER", "qwotuh")
TWITCH_CLIENT_ID = os.getenv("TWITCH_CLIENT_ID", "")
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET", "")
LIVE_POLL_SECONDS = max(30, _int("LIVE_POLL_SECONDS", 60))

# TikTok gifts. One diamond is TikTok's own unit of gift value (a Rose is 1).
COINS_PER_DIAMOND = _int("COINS_PER_DIAMOND", 25)
GIFT_SHOUT_MIN = _int("GIFT_SHOUT_MIN", 100)  # diamonds before a gift gets its own message
EULER_API_KEY = os.getenv("EULER_API_KEY", "")  # optional, raises the limit on joining lives

COIN_NAME = "qcoin"  # the server's emoji with this name
OLD_COIN_ID = 1367163106282963066  # the first picture, replaced by assets/roles/qcoin.png
COIN = "🪙"  # replaced by that emoji once the bot is connected

VIOLET = 0x7C3AED
CORAL = 0xFF5A5F
AMBER = 0xF5A524
GREEN = 0x22C55E

# Channels and roles are found by these names, so renaming one in Discord only
# needs a change here. Emoji and separators are ignored (see core.lookup).
CHANNELS = {
    "welcome": "welcome",
    "announcements": "announcements",
    "live": "live-now",
    "stream": "stream-chat",
    "roles": "get-roles",
    "shop": "prestige-roles",
    "support": "support",
    "modlog": "mod-log",
    "serverlog": "server-log",
    "highlights": "highlights",
    "suggestions": "video-ideas",
    "general": "general",
}
MEMBER_ROLE = "Viewers"
LIVE_PING_ROLE = "Live Pings"
CLIP_PING_ROLE = "Clip Pings"
MOD_ROLE = "Moderator"
