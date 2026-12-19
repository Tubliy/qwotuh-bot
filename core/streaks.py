"""How many streams in a row someone showed up for, and what that pays. Kept free of Discord so it can be tested on its own.

It counts his stream days, so ending a stream and starting again the same day is still one. Only the bot can see who was there.
When it wasn't listening itself, or he was only on for a moment, that day costs nobody their streak.
"""
from core.live import BREAK

REWARDS = {3: 2_500, 5: 5_000, 10: 15_000}
EVERY, THEN = 10, 25_000  # and this each time after those
REAL_STREAM = 30 * 60  # seconds
ROUND = 60  # how often the time is added up
UNSEEN = 10 * 60  # after a stream, this long without a look at whether he's on again counts as missed
# His newest stream day, the last two before it that count, and the bot's time in it
NEW = {"day": 0, "before": 0, "earlier": 0, "heard": 0, "missed": 0, "at": 0}


def reward(days: int) -> int:
    return REWARDS.get(days) or (THEN if days and days % EVERY == 0 else 0)


def next_reward(days: int) -> int:
    """The streak that pays next."""
    return next(n for n in range(days + 1, days + EVERY + 1) if reward(n))


def counts(state: dict) -> bool:
    """Was he on long enough, and did the bot hear nearly all of it?"""
    return state["heard"] >= max(REAL_STREAM, 4 * state["missed"])


def on_day(state: dict, day: int) -> dict:
    """The same, or a fresh one if he started a new day."""
    if state["day"] >= day:
        return state
    before, earlier = (state["day"], state["before"]) if counts(state) else (state["before"], state["earlier"])
    return {**NEW, "day": day, "before": before, "earlier": earlier}


def listen(state: dict, day: int, started: float, now: float, hears: bool) -> dict:
    """While he's live. What's between two calls is missed if the bot was off, or wasn't in the live."""
    state = on_day(state, day)
    gap = now - max(started, state["at"])
    if gap < ROUND:
        return state
    heard = min(gap, 2 * ROUND) if hears else 0
    return {**state, "at": now, "heard": state["heard"] + heard, "missed": state["missed"] + gap - heard}


def wait(state: dict, day: int, ended: float, now: float, off: bool) -> dict:
    """After he ended it. He can go on again that same day, and if the bot couldn't see that, it missed it.
    off means it just looked, and he isn't on."""
    until = min(now, ended + BREAK)
    gap = until - max(ended, state["at"])
    if state["day"] != day or gap < ROUND or not off and until == now:
        return state
    return {**state, "at": until, "missed": state["missed"] + (gap if gap > UNSEEN else 0)}


def goes_on(last: float, state: dict, over: bool = False, saved: bool = False) -> bool:
    """Can a streak from that day still grow? over means he's done with his newest day, and saved that they can miss one."""
    needed = [state["day"]] if over and counts(state) else []
    return last >= [*needed, state["before"], state["earlier"]][saved]
