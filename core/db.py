"""All bot state in one SQLite file, so a restart or redeploy loses nothing."""
import asyncio
import json
import random
import time
from pathlib import Path

import aiosqlite

from core import config

# users.coins is earned in Discord. users.gifted comes from TikTok gifts, which cost real
# money, so it can be spent in the shop but never gambled or handed to someone else.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    coins INTEGER NOT NULL DEFAULT 0,
    gifted INTEGER NOT NULL DEFAULT 0,
    diamonds INTEGER NOT NULL DEFAULT 0,
    xp INTEGER NOT NULL DEFAULT 0,
    last_daily REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS links (
    user_id INTEGER PRIMARY KEY,
    tiktok_id TEXT NOT NULL UNIQUE,
    handle TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS link_codes (
    code TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE,
    expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS gifts (
    key TEXT PRIMARY KEY,
    stream INTEGER NOT NULL,
    tiktok_id TEXT NOT NULL,
    handle TEXT NOT NULL,
    name TEXT NOT NULL,
    count INTEGER NOT NULL,
    diamonds INTEGER NOT NULL,
    paid_to INTEGER,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS gifts_sender ON gifts(tiktok_id);
CREATE INDEX IF NOT EXISTS gifts_stream ON gifts(stream);
CREATE TABLE IF NOT EXISTS attendance (
    stream INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (stream, user_id)
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    mod_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS cases_user ON cases(user_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    due REAL NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS giveaways (
    message_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    prize TEXT NOT NULL,
    winners INTEGER NOT NULL,
    ends REAL NOT NULL,
    ended INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entries (
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    won INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS stars (message_id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tags (name TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stickies (channel_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS away (user_id INTEGER PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS birthdays (
    user_id INTEGER PRIMARY KEY,
    month INTEGER NOT NULL,
    day INTEGER NOT NULL,
    paid_year INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rooms (channel_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS reports (
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS tempbans (user_id INTEGER PRIMARY KEY, until REAL NOT NULL);
"""
LINK_MINUTES = 30


class Database:
    def __init__(self, path: Path | str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self.lock = asyncio.Lock()  # one writer at a time, so grouped writes commit together

    async def connect(self) -> None:
        if str(self.path) != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    async def run(self, sql: str, *args) -> aiosqlite.Cursor:
        async with self.lock:
            cur = await self.conn.execute(sql, args)
            await self.conn.commit()
            return cur

    async def one(self, sql: str, *args) -> aiosqlite.Row | None:
        async with self.conn.execute(sql, args) as cur:
            return await cur.fetchone()

    async def all(self, sql: str, *args) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    # --- settings ---
    async def get(self, key: str, default=None):
        row = await self.one("SELECT value FROM settings WHERE key = ?", key)
        return json.loads(row["value"]) if row else default

    async def set(self, key: str, value) -> None:
        await self.run(
            "INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            key, json.dumps(value),
        )

    # --- coins and xp ---
    async def user(self, user_id: int) -> dict:
        row = await self.one("SELECT * FROM users WHERE user_id = ?", user_id)
        data = dict(row) if row else {"coins": 0, "gifted": 0, "diamonds": 0, "xp": 0, "last_daily": 0}
        data["total"] = data["coins"] + data["gifted"]
        return data

    async def coins(self, user_id: int) -> int:
        return (await self.user(user_id))["total"]

    async def earn(self, user_id: int, coins: int = 0, xp: int = 0, gifted: int = 0) -> None:
        await self.run(
            "INSERT INTO users (user_id, coins, xp, gifted) VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE "
            "SET coins = coins + excluded.coins, xp = xp + excluded.xp, gifted = gifted + excluded.gifted",
            user_id, coins, xp, gifted,
        )

    async def spend(self, user_id: int, amount: int, earned_only: bool = False) -> bool:
        """Take coins only if the balance covers it. One statement, so no double spend."""
        if earned_only:
            cur = await self.run(
                "UPDATE users SET coins = coins - ? WHERE user_id = ? AND coins >= ?", amount, user_id, amount
            )
        else:  # gift coins go first, because they have fewer uses
            cur = await self.run(
                "UPDATE users SET coins = coins - (?1 - MIN(gifted, ?1)), gifted = gifted - MIN(gifted, ?1) "
                "WHERE user_id = ?2 AND coins + gifted >= ?1", amount, user_id,
            )
        return cur.rowcount == 1

    async def claim_daily(self, user_id: int, amount: int, cooldown: int = 86400) -> float:
        """Pay the daily reward. Returns 0 if paid, else the seconds left to wait."""
        now = time.time()
        await self.run("INSERT OR IGNORE INTO users (user_id) VALUES (?)", user_id)
        cur = await self.run(
            "UPDATE users SET coins = coins + ?, last_daily = ? WHERE user_id = ? AND last_daily <= ?",
            amount, now, user_id, now - cooldown,
        )
        if cur.rowcount == 1:
            return 0
        return (await self.user(user_id))["last_daily"] + cooldown - now

    # --- TikTok links and gifts ---
    async def new_link_code(self, user_id: int) -> str:
        now = time.time()
        await self.run("DELETE FROM link_codes WHERE expires < ? OR user_id = ?", now, user_id)
        while True:
            code = f"{random.SystemRandom().randrange(100000):05d}"
            cur = await self.run(
                "INSERT OR IGNORE INTO link_codes VALUES (?, ?, ?)", code, user_id, now + LINK_MINUTES * 60
            )
            if cur.rowcount == 1:
                return code

    async def use_link_code(self, code: str, tiktok_id: str, handle: str) -> int | None:
        """Tie a TikTok account to whoever asked for the code. None if it can't be used."""
        async with self.lock:
            row = await self.one("SELECT user_id FROM link_codes WHERE code = ? AND expires > ?", code, time.time())
            taken = await self.one("SELECT user_id FROM links WHERE tiktok_id = ?", tiktok_id)
            if not row or (taken and taken["user_id"] != row["user_id"]):
                return None
            await self.conn.execute("DELETE FROM link_codes WHERE code = ?", (code,))
            await self.conn.execute(
                "INSERT INTO links VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE "
                "SET tiktok_id = excluded.tiktok_id, handle = excluded.handle", (row["user_id"], tiktok_id, handle),
            )
            await self.conn.commit()
            return row["user_id"]

    async def linked(self, tiktok_id: str) -> int | None:
        row = await self.one("SELECT user_id FROM links WHERE tiktok_id = ?", tiktok_id)
        return row["user_id"] if row else None

    async def add_gift(self, key: str, stream: int, tiktok_id: str, handle: str, name: str, count: int, diamonds: int) -> bool:
        """Save a gift. False if this exact one was already saved."""
        cur = await self.run(
            "INSERT OR IGNORE INTO gifts (key, stream, tiktok_id, handle, name, count, diamonds, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", key, stream, tiktok_id, handle, name, count, diamonds, time.time(),
        )
        return cur.rowcount == 1

    async def pay_gifts(self, user_id: int, tiktok_id: str) -> int:
        """Pay out every unpaid gift from this account. Returns the diamonds paid for."""
        async with self.lock:
            row = await self.one(
                "SELECT COALESCE(SUM(diamonds), 0) d FROM gifts WHERE tiktok_id = ? AND paid_to IS NULL", tiktok_id
            )
            if not row["d"]:
                return 0
            await self.conn.execute(
                "UPDATE gifts SET paid_to = ? WHERE tiktok_id = ? AND paid_to IS NULL", (user_id, tiktok_id)
            )
            await self.conn.execute(
                "INSERT INTO users (user_id, gifted, diamonds) VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE "
                "SET gifted = gifted + excluded.gifted, diamonds = diamonds + excluded.diamonds",
                (user_id, row["d"] * config.COINS_PER_DIAMOND, row["d"]),
            )
            await self.conn.commit()
            return row["d"]

    async def stream_diamonds(self, stream: int) -> int:
        return (await self.one("SELECT COALESCE(SUM(diamonds), 0) d FROM gifts WHERE stream = ?", stream))["d"]

    # --- moderation cases ---
    async def add_case(self, user_id: int, mod_id: int, action: str, reason: str) -> int:
        cur = await self.run(
            "INSERT INTO cases (user_id, mod_id, action, reason, created) VALUES (?, ?, ?, ?, ?)",
            user_id, mod_id, action, reason, time.time(),
        )
        return cur.lastrowid

    async def import_old_coins(self, file: Path) -> int:
        """Bring balances over from the old bot's qcoins.json, once."""
        if not file.exists() or await self.get("old_coins_imported"):
            return 0
        balances = json.loads(file.read_text())
        async with self.lock:  # all or nothing, so an interrupted start can't pay anyone twice
            await self.conn.executemany(
                "INSERT INTO users (user_id, coins) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET coins = coins + excluded.coins",
                [(int(user_id), min(int(amount), 2**53)) for user_id, amount in balances.items()],
            )
            await self.conn.execute("INSERT OR REPLACE INTO settings VALUES ('old_coins_imported', 'true')")
            await self.conn.commit()
        return len(balances)
