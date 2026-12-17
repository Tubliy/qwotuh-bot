"""Every picture gets drawn through here: off the bot's own thread, one at a time, and what it needed is given back right after.
The free host has 256 MB for everything. What nobody is waiting for yet is drawn on the side, and stands still meanwhile."""
import asyncio
import ctypes
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import _lru_cache_wrapper, partial

artist, later = ThreadPoolExecutor(1, "artist"), ThreadPoolExecutor(1, "later")
waiting, needed = 0, 0  # how many pictures people are waiting for, and how many of those were drawn ahead
free = threading.Event()  # drawing ahead goes on while this is set
free.set()
kept = {}  # pictures that are always the same, once they're drawn. Those don't have to wait in line
os.environ["JPEGMEM"] = "80M"  # some JPEGs unpack to a gigabyte. The JPEG library reads this and refuses those

try:  # Linux keeps most freed memory for later by itself, and a separate pile for each thread. Other systems don't have this
    libc = ctypes.CDLL("libc.so.6")
    libc.mallopt(-8, 1)  # M_ARENA_MAX: one pile for all threads
    libc.mallopt(-3, 128 * 1024)  # M_MMAP_THRESHOLD: anything this big, so every picture, goes straight back once it's done
    tidy = libc.malloc_trim
except (OSError, AttributeError):
    def tidy(_):
        """Nothing to do here."""


def work(picture):
    try:
        return picture()
    finally:
        tidy(0)


def give_way() -> None:
    """Animations call this before every frame."""
    if threading.current_thread().name.startswith("later"):
        free.wait()


def always_same(picture) -> tuple | None:
    """What to keep it under, or None if it's a new one every time."""
    what = picture if isinstance(picture, partial) else partial(picture)
    return (what.func, what.args, *what.keywords.items()) if isinstance(what.func, _lru_cache_wrapper) else None


def whose_turn() -> None:
    (free.clear if waiting and not needed else free.set)()


async def need(film):
    """What was drawn ahead, for someone who is waiting for it now. It doesn't give way anymore, or it might never be done."""
    global needed
    needed += 1
    whose_turn()
    try:
        return await film
    finally:
        needed -= 1
        whose_turn()


async def draw(picture, ahead: bool = False):
    """picture is a function without arguments, so use partial. `ahead` is for what nobody is waiting for yet."""
    global waiting
    if (name := always_same(picture)) in kept:
        return kept[name]
    run = asyncio.get_running_loop().run_in_executor
    if ahead:
        done = await run(later, work, picture)
    else:
        waiting += 1
        whose_turn()
        try:
            done = await run(artist, work, picture)
        finally:
            waiting -= 1
            whose_turn()
    if name:
        kept[name] = done
    return done
