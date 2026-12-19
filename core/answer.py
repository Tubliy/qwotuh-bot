"""Answers Discord in one trip. Telling it first that an answer is coming takes a trip by itself, and people then read that the
bot "is thinking". So that only happens when something takes long. Discord gives up after three seconds."""
import asyncio
import logging
from functools import partial

import aiohttp
import discord
from discord.ext import commands

log = logging.getLogger("answer")
PATIENCE = 1.5  # seconds
ANSWERED = 40060  # what Discord says when it already has the first answer
LOST = discord.HTTPException, aiohttp.ClientError, OSError, asyncio.TimeoutError  # when something can't be sent or changed


class Late:
    """Tells Discord that the answer takes a while, once it does. Whoever answers holds the lock, so the two can't cross."""

    def __init__(self, response: discord.InteractionResponse, **how):
        self.response, self.how, self.lock, self.heard = response, how, asyncio.Lock(), False
        self.timer = asyncio.create_task(self.tell())

    async def tell(self) -> None:
        await asyncio.sleep(PATIENCE)
        async with self.lock:
            try:
                await self.first(self.response.defer, self.how)
            except LOST as e:
                log.warning("Discord didn't hear that the answer takes longer: %s", e)

    def done(self) -> bool:
        return self.heard or self.response.is_done()

    def surprise(self, error: discord.HTTPException) -> None:
        """When the connection drops right after Discord got the first answer, the library thinks it never arrived."""
        if error.code != ANSWERED:
            raise error
        self.heard = True

    async def first(self, answer, what: dict) -> bool:
        """Make this the first answer. False if Discord has one already."""
        if self.done():
            return False
        try:
            await answer(**what)
            return True
        except discord.HTTPException as e:
            self.surprise(e)
            again(what)
            return False


def files(what: dict) -> list[discord.File]:
    return [*(what.get("files") or what.get("attachments") or []), *([what["file"]] if what.get("file") else [])]


def again(what: dict) -> dict:
    """Files that were already read once, ready for another try."""
    for file in files(what):
        file.reset()
    return what


class Context(commands.Context):
    """What every command gets. Nothing in them has to know about this."""
    late: Late | None = None
    lost = False  # a post was sent, and nobody knows if Discord got it

    async def defer(self, *, ephemeral: bool = False) -> None:
        if self.interaction and not self.late:
            self.late = Late(self.interaction.response, ephemeral=ephemeral)

    async def send(self, content: str | None = None, **what) -> discord.Message:
        if not self.late:
            return await super().send(content, **what)
        async with self.late.lock:
            if (first := not self.late.done()) and self.late.how["ephemeral"]:
                what["ephemeral"] = True
            if not self.late.heard:
                self.lost = first
                try:
                    return await super().send(content, **what)
                except discord.NotFound:  # Discord gave up waiting. Coins may have moved, so people still have to see what came of it
                    if not first or what.pop("ephemeral", False):
                        raise
                    return await self.channel.send(content, **again(what))
                except discord.HTTPException as e:
                    self.late.surprise(e)
            what = {name: value for name, value in again(what).items() if value is not None}
            if not self.lost or what.get("ephemeral"):
                return await self.interaction.followup.send(content, wait=True, **what)
            self.lost = False  # Discord did get it, so change that one. A second one would leave its buttons dead
            same = {name: value for name, value in what.items() if name not in ("file", "files", "ephemeral")}
            return await self.interaction.edit_original_response(content=content, attachments=files(what), **same)


class Press:
    """The answer to a press on a button: either change the post it's on, or say something only they see. After `say`
    the post can't be changed anymore."""

    def __init__(self, interaction: discord.Interaction, says: bool = False):
        self.interaction = interaction
        self.late = Late(interaction.response, **({"ephemeral": True, "thinking": True} if says else {}))

    async def change(self, **what) -> None:
        async with self.late.lock:
            try:
                first = await self.late.first(self.interaction.response.edit_message, what)
            except discord.NotFound:  # Discord gave up waiting, or the post is gone and then this fails too
                await self.interaction.message.edit(**again(what))
            else:
                if not first:
                    await self.interaction.edit_original_response(**what)

    async def say(self, content: str, **what) -> None:
        async with self.late.lock:
            what["ephemeral"] = True
            if not await self.late.first(partial(self.interaction.response.send_message, content), what):
                await self.interaction.followup.send(content, **what)
