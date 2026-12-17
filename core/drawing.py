"""Every picture gets drawn through here: off the bot's own thread, one at a time, and what it needed is given back right after.
The free host has 256 MB for everything."""
import asyncio
import ctypes
import os
from concurrent.futures import ThreadPoolExecutor

artist = ThreadPoolExecutor(1, "artist")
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


async def draw(picture):
    """picture is a function without arguments, so use partial."""
    return await asyncio.get_running_loop().run_in_executor(artist, work, picture)
