"""All bot state in one SQLite file, so a restart or redeploy loses nothing."""
import asyncio
import gzip
import json
import logging
import os
import random
import sqlite3
import time
import zlib
from collections.abc import Container
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from core import config, streaks

log = logging.getLogger("db")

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
CREATE TABLE IF NOT EXISTS tiktoks (  -- someone can have more than one
    tiktok_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    handle TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tiktoks_user ON tiktoks(user_id);
-- Before that it was one each, in here. Old backups still have it.
CREATE TABLE IF NOT EXISTS links (user_id INTEGER PRIMARY KEY, tiktok_id TEXT NOT NULL UNIQUE, handle TEXT NOT NULL);
INSERT OR IGNORE INTO tiktoks SELECT tiktok_id, user_id, handle FROM links;
DROP TABLE links;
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
CREATE TABLE IF NOT EXISTS gifters (  -- the small profile picture TikTok sent with their last gift. The link works for two days
    tiktok_id TEXT PRIMARY KEY,
    photo TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attendance (
    stream INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (stream, user_id)
);
CREATE TABLE IF NOT EXISTS streaks (
    user_id INTEGER PRIMARY KEY,
    last INTEGER NOT NULL,  -- the newest stream day they were there
    days INTEGER NOT NULL,
    best INTEGER NOT NULL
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
INSERT OR IGNORE INTO settings VALUES ('born', random());  -- tells a new, empty database from the one a backup came from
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
CREATE TABLE IF NOT EXISTS perks (  -- bought in the shop. until is empty for what people keep
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,  -- color, role, emoji, boost, hype, save for a streak, pied while nobody can throw another one, or one for each card style, like style:gold
    role_id INTEGER NOT NULL,  -- the emoji's id for an emoji, -1 for a color that's switched off, 1 for the card style they use
    color INTEGER NOT NULL,
    until REAL,
    PRIMARY KEY (user_id, kind)
);
CREATE TABLE IF NOT EXISTS stakes (  -- what everyone in the heist has in it right now. Paid back if the bot stops halfway
    user_id INTEGER PRIMARY KEY,
    coins INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (  -- for the next lottery draw
    user_id INTEGER PRIMARY KEY,
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bounties (  -- coins on someone's head. They go back to the payer if nobody gets them in time
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target INTEGER NOT NULL,
    payer INTEGER NOT NULL,
    coins INTEGER NOT NULL,
    until REAL NOT NULL,
    beaten TEXT NOT NULL DEFAULT '[]'  -- everyone the target won a duel from since
);
CREATE TABLE IF NOT EXISTS orders (  -- paid for, and waiting for qwotuh or a mod
    message_id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    item TEXT NOT NULL,
    text TEXT NOT NULL,
    price INTEGER NOT NULL,
    gifted INTEGER NOT NULL  -- how much of the price was gift coins, so a refund gives back the same kind
);
"""
PAY_STAKES = (  # back to their owners
    "UPDATE users SET coins = coins + (SELECT s.coins FROM stakes s WHERE s.user_id = users.user_id) "
    "WHERE user_id IN (SELECT user_id FROM stakes)"
)
PAID_DROP = "key = 'drop' AND json_extract(value, '$.by') IS NOT NULL"  # someone bought it in the shop
PAY_DROP = (
    f"UPDATE users SET coins = coins + (SELECT json_extract(value, '$.coins') FROM settings WHERE {PAID_DROP}) "
    f"WHERE user_id = (SELECT json_extract(value, '$.by') FROM settings WHERE {PAID_DROP})"
)
EARN = "INSERT INTO users (user_id, coins) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET coins = coins + excluded.coins"
TAKE = "UPDATE users SET coins = coins - ? WHERE user_id = ? AND coins >= ?"
LINK_MINUTES = 30
COPIES = 3  # backups kept next to the database
# What is true right now. Bringing back an old copy must not repeat a live alert or forget a lockdown.
CURRENT = {  # table and which rows
    "settings": "key IN ('live', 'recap', 'hype', 'lockdown', 'videos', 'last_seen', 'last_backup', 'heist', 'lottery') "
                "OR key LIKE 'panel:%' OR key LIKE 'ticket:%' OR key = 'drop' AND json_extract(value, '$.by') IS NULL",
    "rooms": "1", "tempbans": "1", "stars": "1", "stickies": "1",
    "perks": "kind != 'save'",  # those go with the streaks, or a used one would be gone while the streak is back to before that
}


def check_copy(file: Path) -> None:
    """Raises if this isn't a healthy copy of this bot's database."""
    conn = sqlite3.connect(file)
    try:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("damaged")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"users", "cases", "settings", "gifts"} <= tables:
            raise sqlite3.DatabaseError("not this bot's data")
    finally:
        conn.close()


def prepare_copy(copy: Path, running: Path, before: float) -> None:
    """Make a copy ready to take over: nothing is drawn or sent twice, and what's true right now stays true."""
    def born(conn):
        try:
            return conn.execute("SELECT value FROM settings WHERE key = 'born'").fetchone()
        except sqlite3.DatabaseError:
            return None

    now, then = sqlite3.connect(running if running.exists() else ":memory:"), sqlite3.connect(copy)
    try:
        same = born(now) in (None, born(then))  # on a new host the running one is empty, and that must not win
        then.executescript(SCHEMA)
        with then:
            then.execute("UPDATE giveaways SET ended = 1 WHERE ends <= ?", (before,))
            then.execute("DELETE FROM reminders WHERE due <= ?", (before,))
            then.execute(PAY_STAKES)  # a heist that was going on when the copy was made
            then.execute("DELETE FROM stakes")
            then.execute(PAY_DROP)
            then.execute(f"DELETE FROM settings WHERE {PAID_DROP}")
            # Made while he was live, it doesn't know who came later that day. So missing that stream costs nobody their streak.
            then.execute("UPDATE settings SET value = json_set(value, '$.missed', 1000000000) WHERE key = 'streakday'")
        for table, which in CURRENT.items():
            try:
                rows = now.execute(f"SELECT * FROM {table} WHERE {which}").fetchall()
            except sqlite3.DatabaseError as e:
                log.warning("Can't read %s, so that part comes from the backup: %s", table, e)
                continue
            try:
                with then:
                    if same:
                        then.execute(f"DELETE FROM {table} WHERE {which}")
                    if rows:
                        then.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
            except sqlite3.IntegrityError as e:
                log.warning("Damaged rows in %s, so that part comes from the backup: %s", table, e)
    finally:
        now.close()
        then.close()


class Database:
    def __init__(self, path: Path | str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self.lock = asyncio.Lock()  # one writer at a time, so grouped writes commit together
        self.recovered = ""  # the backup that replaced a damaged file at this start

    async def connect(self) -> None:
        file = Path(self.path)
        if str(file) != ":memory:":
            file.parent.mkdir(parents=True, exist_ok=True)
        try:
            # SQLite would quietly start over with an empty file, and everyone would be at zero.
            if str(file) != ":memory:" and self.copies() and not (file.exists() and file.stat().st_size):
                raise sqlite3.DatabaseError("missing or empty")
            await self.open()
        except sqlite3.OperationalError:
            raise  # locked or no space: the file itself is fine
        except sqlite3.DatabaseError as e:
            await self.close()
            await self.recover(e)

    async def recover(self, why: Exception) -> None:
        """Use the newest backup that works. Nothing is moved until one is ready."""
        file, new = Path(self.path), Path(self.path).with_suffix(".new")
        try:
            for copy in reversed(self.copies()):
                try:
                    plain = gzip.decompress(copy.read_bytes())
                except (OSError, EOFError, zlib.error):
                    continue
                new.write_bytes(plain)  # a full disk raises here, before anything changed
                try:
                    check_copy(new)
                    break
                except sqlite3.DatabaseError:
                    continue
            else:
                raise why
            log.error("The database is damaged (%s), so I'm using the backup %s", why, copy.name)
            # The last save is about when the bot last ran. What came due later still has to happen.
            prepare_copy(new, file, file.stat().st_mtime if file.exists() else time.time())
            if file.exists():
                os.replace(file, f"{file}.damaged-{int(time.time())}")
            Path(f"{file}-journal").unlink(missing_ok=True)  # it belongs to the damaged file
            os.replace(new, file)
        finally:
            new.unlink(missing_ok=True)
        await self.open()
        self.recovered = copy.name

    async def open(self) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        if (await self.one("PRAGMA quick_check"))[0] != "ok":
            raise sqlite3.DatabaseError("failed its check")
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    @asynccontextmanager
    async def writing(self):
        """Everything inside is saved together, or not at all."""
        async with self.lock:
            try:
                yield
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()  # or the next write would save this half
                raise

    async def run(self, sql: str, *args) -> aiosqlite.Cursor:
        async with self.writing():
            return await self.conn.execute(sql, args)

    # --- backups ---
    def copies(self) -> list[Path]:
        return sorted((Path(self.path).parent / "backups").glob("qwotuh-*.db.gz"))

    async def backup(self) -> Path:
        """Save a small copy of everything next to the database. Only the newest few are kept."""
        folder = Path(self.path).parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        plain, part = folder / "copy.tmp", folder / "copy.gz.tmp"
        packed = folder / time.strftime("qwotuh-%Y%m%d-%H%M%S.db.gz")
        plain.unlink(missing_ok=True)
        try:
            async with self.lock:
                await self.conn.execute("VACUUM INTO ?", (str(plain),))
            await asyncio.to_thread(lambda: part.write_bytes(gzip.compress(plain.read_bytes())))
            os.replace(part, packed)  # only a finished copy gets the real name
        finally:
            plain.unlink(missing_ok=True)
            part.unlink(missing_ok=True)
        for old in self.copies()[:-COPIES]:
            old.unlink(missing_ok=True)
        return packed

    async def restore(self, packed: bytes) -> None:
        """Go back to a copy. Raises and changes nothing if it can't be used."""
        new = Path(self.path).with_suffix(".new")
        try:
            new.write_bytes(await asyncio.to_thread(gzip.decompress, packed))
            await asyncio.to_thread(check_copy, new)
            async with self.lock:
                await asyncio.to_thread(prepare_copy, new, Path(self.path), time.time())
                await self.conn.close()
                try:
                    os.replace(new, self.path)
                finally:
                    await self.open()
        finally:
            new.unlink(missing_ok=True)

    # Both read in one step, because SQLite refuses a backup while a read is half done.
    async def one(self, sql: str, *args) -> aiosqlite.Row | None:
        rows = await self.all(sql, *args)
        return rows[0] if rows else None

    async def all(self, sql: str, *args) -> list[aiosqlite.Row]:
        return list(await self.conn.execute_fetchall(sql, args))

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

    async def spend(self, user_id: int, amount: int) -> bool:
        """Take earned coins, if there are enough. One statement, so no double spend."""
        return (await self.run(TAKE, amount, user_id, amount)).rowcount == 1

    async def pay(self, user_id: int, price: int) -> int | None:
        """Take the price for something in the shop, gift coins first. Returns how many of those it took, None if it's too much."""
        async with self.writing():
            have = await self.user(user_id)
            if have["total"] < price:
                return None
            gifted = min(have["gifted"], price)
            await self.conn.execute(
                "UPDATE users SET coins = coins - ?, gifted = gifted - ? WHERE user_id = ?", (price - gifted, gifted, user_id))
            return gifted

    async def styles(self, user_id: int) -> dict[str, bool]:
        """The card styles someone has, and if it's the one they use."""
        rows = await self.all("SELECT kind, role_id FROM perks WHERE user_id = ? AND kind LIKE 'style:%'", user_id)
        return {row["kind"].partition(":")[2]: row["role_id"] == 1 for row in rows}

    async def wear(self, user_id: int, style: str) -> None:
        """Use this style from now on. They keep the others. Empty is the normal card."""
        async with self.writing():
            await self.conn.execute("UPDATE perks SET role_id = 0 WHERE user_id = ? AND kind LIKE 'style:%'", (user_id,))
            if style:
                await self.conn.execute("INSERT OR REPLACE INTO perks VALUES (?, ?, 1, 0, NULL)", (user_id, f"style:{style}"))

    async def put_drop(self, drop: dict) -> bool:
        """Remember what's out. Whoever bought it pays in the same step, and it's False if they can't."""
        async with self.writing():
            if drop.get("by") and (await self.conn.execute(TAKE, (drop["coins"], drop["by"], drop["coins"]))).rowcount != 1:
                return False
            await self.conn.execute("INSERT OR REPLACE INTO settings VALUES ('drop', ?)", (json.dumps(drop),))
            return True

    async def pay_drop(self, people: list[int]) -> int:
        """Split the coin drop that's out between these people, once. Returns what each got."""
        async with self.writing():
            drop = await self.get("drop")
            if not drop:
                return 0
            share = drop["coins"] // len(people)
            await self.conn.execute("DELETE FROM settings WHERE key = 'drop'")
            await self.conn.executemany(EARN, [(user_id, share) for user_id in people])
            return share

    # --- heists: one at a time, so every stake belongs to the same one ---
    async def stake(self, user_ids: list[int], bet: int) -> list[int]:
        """Put everyone's bet aside. Returns who could pay."""
        async with self.writing():
            await self.conn.execute(PAY_STAKES)  # left over from one that couldn't be finished
            await self.conn.execute("DELETE FROM stakes")
            paid = []
            for user_id in user_ids:
                if (await self.conn.execute(TAKE, (bet, user_id, bet))).rowcount == 1:
                    await self.conn.execute("INSERT INTO stakes VALUES (?, ?)", (user_id, bet))
                    paid.append(user_id)
            return paid

    async def raise_stakes(self, coins: int) -> None:
        """What everyone still inside gets if they leave now."""
        await self.run("UPDATE stakes SET coins = ?", coins)

    async def lose_stakes(self, user_ids: list[int]) -> None:
        async with self.writing():
            await self.conn.executemany("DELETE FROM stakes WHERE user_id = ?", [(u,) for u in user_ids])

    async def pay_stakes(self, user_ids: list[int] | None = None) -> None:
        """Hand out what's set aside for these people, or for everyone."""
        async with self.writing():
            for which, args in [("", ())] if user_ids is None else [(" AND user_id = ?", (u,)) for u in user_ids]:
                await self.conn.execute(PAY_STAKES + which, args)
                await self.conn.execute("DELETE FROM stakes WHERE 1" + which, args)

    # --- the lottery ---
    async def buy_tickets(self, user_id: int, count: int, price: int, most: int) -> tuple[int, int]:
        """Up to `most` for each person. Returns how many they got, none if it's too expensive, and how many they have now."""
        async with self.writing():
            row = await self.one("SELECT count FROM tickets WHERE user_id = ?", user_id)
            have = row["count"] if row else 0
            count = max(0, min(count, most - have))
            if count and (await self.conn.execute(TAKE, (count * price, user_id, count * price))).rowcount != 1:
                count = 0
            if count:
                await self.conn.execute(
                    "INSERT INTO tickets VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET count = count + excluded.count", (user_id, count))
            return count, have + count

    async def tickets(self, here: Container[int]) -> tuple[int, int, int]:
        """How many are in the pot, how many of those can still win, and how many people have those. Whoever left can't win."""
        rows = await self.all("SELECT * FROM tickets")
        can = [row["count"] for row in rows if row["user_id"] in here]
        return sum(row["count"] for row in rows), sum(can), len(can)

    async def draw_lottery(self, here: Container[int], price: int, start: int, least: int, following: int) -> dict:
        """Pay the whole pot to one ticket of someone who's still here, and start over. With fewer than `least` people only the
        date moves. Saves and returns when the next draw is, and who won."""
        async with self.writing():
            rows = await self.all("SELECT * FROM tickets")
            can, state = [row for row in rows if row["user_id"] in here], {**(await self.get("lottery")), "draw": following}
            if len(can) >= least:
                [won] = random.SystemRandom().choices(can, [row["count"] for row in can])
                sold = sum(row["count"] for row in rows)
                others = [row["user_id"] for row in can if row is not won]
                state |= {"told": False, "last": {
                    "user": won["user_id"], "coins": start + sold * price, "had": won["count"], "sold": sold,
                    "others": random.sample(others, min(11, len(others)))}}
                await self.conn.execute(EARN, (won["user_id"], state["last"]["coins"]))
                await self.conn.execute("DELETE FROM tickets")
            await self.conn.execute("INSERT OR REPLACE INTO settings VALUES ('lottery', ?)", (json.dumps(state),))
            return state

    # --- bounties ---
    async def add_bounty(self, target: int, payer: int, coins: int, until: float) -> int:
        """Returns how much is on their head now, or 0 if the payer doesn't have the coins."""
        async with self.writing():
            if (await self.conn.execute(TAKE, (coins, payer, coins))).rowcount != 1:
                return 0
            await self.conn.execute("INSERT INTO bounties (target, payer, coins, until) VALUES (?, ?, ?, ?)", (target, payer, coins, until))
            return await self.bounty(target)

    async def bounty(self, user_id: int, wins: int = 0) -> int:
        """What's on someone's head, or only the part that was there while they beat this many people."""
        return (await self.one(
            "SELECT COALESCE(SUM(coins), 0) c FROM bounties WHERE target = ? AND json_array_length(beaten) >= ?", user_id, wins))["c"]

    async def end_duel(self, winner: int, loser: int, bet: int, wins: int) -> tuple[int | None, int, int]:
        """Move the bet, and the bounties that are decided by this. With 0 wins, they don't count. All at once, so nobody's coins
        are gone if the bot stops. Returns who can't pay, and then nothing happened. Else what was on the loser's head, and what
        was on the winner's own if they beat `wins` people by now."""
        async with self.writing():
            for player in (winner, loser):
                if (await self.user(player))["coins"] < bet:
                    return player, 0, 0
            caught = kept = 0
            if wins:
                await self.conn.execute(
                    "UPDATE bounties SET beaten = json_insert(beaten, '$[#]', ?) WHERE target = ? "
                    "AND ? NOT IN (SELECT value FROM json_each(beaten))", (loser, winner, loser))
                caught, kept = await self.bounty(loser), await self.bounty(winner, wins)
                await self.conn.execute(
                    "DELETE FROM bounties WHERE target = ? OR target = ? AND json_array_length(beaten) >= ?", (loser, winner, wins))
            await self.conn.execute(TAKE, (bet, loser, bet))
            await self.conn.execute(EARN, (winner, bet + caught + kept))
            return None, caught, kept

    async def end_bounties(self, now: float) -> list[aiosqlite.Row]:
        """Give back the ones nobody collected in time. Returns those."""
        async with self.writing():
            rows = await self.all("SELECT * FROM bounties WHERE until <= ?", now)
            await self.conn.executemany(EARN, [(row["payer"], row["coins"]) for row in rows])
            await self.conn.executemany("DELETE FROM bounties WHERE id = ?", [(row["id"],) for row in rows])
            return rows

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
        async with self.writing():
            row = await self.one("SELECT user_id FROM link_codes WHERE code = ? AND expires > ?", code, time.time())
            taken = await self.one("SELECT user_id FROM tiktoks WHERE tiktok_id = ?", tiktok_id)
            if not row or (taken and taken["user_id"] != row["user_id"]):
                return None
            await self.conn.execute("DELETE FROM link_codes WHERE code = ?", (code,))
            await self.conn.execute(
                "INSERT INTO tiktoks VALUES (?, ?, ?) ON CONFLICT(tiktok_id) DO UPDATE SET handle = excluded.handle",
                (tiktok_id, row["user_id"], handle),
            )
            return row["user_id"]

    async def linked(self, tiktok_id: str) -> int | None:
        row = await self.one("SELECT user_id FROM tiktoks WHERE tiktok_id = ?", tiktok_id)
        return row["user_id"] if row else None

    async def tiktoks(self, user_id: int) -> list[aiosqlite.Row]:
        """Every TikTok account someone has linked, and d, the diamonds it gifted."""
        return await self.all(
            "SELECT t.tiktok_id, t.handle, COALESCE(SUM(g.diamonds), 0) d FROM tiktoks t LEFT JOIN gifts g USING (tiktok_id) "
            "WHERE t.user_id = ? GROUP BY t.tiktok_id ORDER BY d DESC, t.handle", user_id,
        )

    async def add_gift(
        self, key: str, stream: int, tiktok_id: str, handle: str, name: str, count: int, diamonds: int, photo: str = "",
    ) -> bool:
        """Save a gift. False if this exact one was already saved."""
        async with self.writing():
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO gifts (key, stream, tiktok_id, handle, name, count, diamonds, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key, stream, tiktok_id, handle, name, count, diamonds, time.time()),
            )
            if photo:
                await self.conn.execute("INSERT OR REPLACE INTO gifters VALUES (?, ?)", (tiktok_id, photo))
            return cur.rowcount == 1

    async def top_gifters(self, start: int = 0, end: int = 2**62, limit: int = -1) -> list[aiosqlite.Row]:
        """Everyone who gifted in the streams from start until end, with the most first. who is set if they're linked, and then
        all their accounts count together."""
        return await self.all(  # with a single MAX, SQLite takes the handle from that same row, so it's their newest
            "SELECT g.tiktok_id, g.handle, MAX(g.created) last, SUM(g.diamonds) d, l.user_id who, p.photo, "
            "SUM(CASE WHEN g.paid_to IS NULL THEN g.diamonds ELSE 0 END) waiting "
            "FROM gifts g LEFT JOIN tiktoks l USING (tiktok_id) LEFT JOIN gifters p USING (tiktok_id) "
            "WHERE g.stream >= ? AND g.stream < ? GROUP BY COALESCE(l.user_id, g.tiktok_id) ORDER BY d DESC, last LIMIT ?", start, end, limit,
        )

    async def pay_gifts(self, user_id: int, tiktok_id: str) -> int:
        """Pay out every unpaid gift from this account. Returns the diamonds paid for."""
        async with self.writing():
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
            return row["d"]

    async def stream_diamonds(self, stream: int) -> int:
        return (await self.one("SELECT COALESCE(SUM(diamonds), 0) d FROM gifts WHERE stream = ?", stream))["d"]

    # --- streaks ---
    async def streak_day(self) -> dict:
        return await self.get("streakday", streaks.NEW)

    async def keep_time(self, count) -> None:
        """Add to his newest stream day. count makes what it is now out of what it was."""
        async with self.writing():
            before = await self.streak_day()
            if (now := count(before)) != before:
                await self.conn.execute("INSERT OR REPLACE INTO settings VALUES ('streakday', ?)", (json.dumps(now),))

    async def came(self, user_id: int, day: int) -> tuple[int, int, bool]:
        """Someone showed up on this stream day. Returns their streak, what it paid and if it took their streak save.
        Zeros if they were counted already."""
        async with self.writing():
            row = await self.one("SELECT * FROM streaks WHERE user_id = ?", user_id)
            if row and row["last"] >= day:
                return 0, 0, False
            state = streaks.on_day(await self.streak_day(), day)
            goes_on = bool(row) and streaks.goes_on(row["last"], state)
            saved = bool(row) and not goes_on and streaks.goes_on(row["last"], state, saved=True) and (
                await self.conn.execute("DELETE FROM perks WHERE user_id = ? AND kind = 'save'", (user_id,))).rowcount == 1
            days = row["days"] + 1 if goes_on or saved else 1
            await self.conn.execute(
                "INSERT OR REPLACE INTO streaks VALUES (?, ?, ?, ?)", (user_id, day, days, max(days, row["best"] if row else 0)))
            if coins := streaks.reward(days):
                await self.conn.execute(EARN, (user_id, coins))
            return days, coins, saved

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
        async with self.writing():  # all or nothing, so an interrupted start can't pay anyone twice
            await self.conn.executemany(
                "INSERT INTO users (user_id, coins) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET coins = coins + excluded.coins",
                [(int(user_id), min(int(amount), 2**53)) for user_id, amount in balances.items()],
            )
            await self.conn.execute("INSERT OR REPLACE INTO settings VALUES ('old_coins_imported', 'true')")
        return len(balances)
