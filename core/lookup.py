"""Find channels and roles by name, ignoring emoji, separators and case. And write people's names."""
import re

import discord

from core import config
from core.blueprint import LAYOUT, ROLES


def plain(name: str) -> str:
    """'📢┃Announcements' -> 'announcements', 'Live Pings' -> 'live-pings'"""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


# Text only, or the voice channel "General" would replace the aliases of #general.
CHANNEL_ALIASES = {plain(c.name): [plain(a) for a in c.aliases] for cat in LAYOUT for c in cat.channels if not c.voice}


def channel(guild: discord.Guild, key: str) -> discord.TextChannel | None:
    """By name first, then by the aliases in the blueprint, so the mod log works before /setup has run."""
    wanted = plain(config.CHANNELS.get(key, key))
    for name in (wanted, *CHANNEL_ALIASES.get(wanted, ())):
        if found := next((c for c in guild.text_channels if plain(c.name) == name), None):
            return found
    return None


def name(user, staff: bool = False) -> str:
    """Instead of a tag, in anything that doesn't ping them. Discord only sends the name along with a ping, so without one
    phones show @unknown-user. Staff also get the username, because display names change."""
    shown = user.name if "/" in user.display_name else user.display_name  # nobody's name becomes a link
    return f"**{discord.utils.escape_markdown(shown)}**" + (f" ({discord.utils.escape_markdown(user.name)})" if staff else "")


def names(guild: discord.Guild, text: str, staff: bool = False) -> str:
    """The same text with names where the tags were."""
    def swap(tag: re.Match) -> str:
        if member := guild.get_member(int(tag[1])):
            return name(member, staff)
        return f"{tag[0]} (`{tag[1]}`)" if staff else "**someone who left**"
    return re.sub(r"<@!?(\d+)>", swap, text)


ALIASES = {plain(r.name): [plain(a) for a in r.aliases] for r in ROLES}


def role(guild: discord.Guild, name: str) -> discord.Role | None:
    """By name first, then by the aliases in the blueprint."""
    by_name = {plain(r.name): r for r in guild.roles}
    for wanted in (plain(name), *ALIASES.get(plain(name), ())):
        if wanted in by_name:
            return by_name[wanted]
    return None
