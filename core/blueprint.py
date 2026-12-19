"""The server layout that /setup builds.

Existing channels and roles are matched by name or alias and reused, never replaced.
Nothing here deletes anything: channels it doesn't know are only listed for review.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Ch:
    name: str
    aliases: tuple[str, ...] = ()
    topic: str = ""
    voice: bool = False
    read_only: bool = False
    optional: bool = False  # tidied up if it's there, never created


@dataclass(frozen=True)
class Cat:
    name: str
    channels: tuple[Ch, ...]
    staff: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Ro:
    name: str
    color: int
    emoji: str
    icon: str = ""  # file in assets/roles, used when the server has role icons
    hoist: bool = False
    aliases: tuple[str, ...] = ()
    perms: tuple[str, ...] = field(default=())  # only used when the role is created


LAYOUT = (
    Cat("START HERE", (
        Ch("👋┃welcome", ("welcomes", "joins"), "Say hi to the newest people in the server.", read_only=True),
        Ch("📜┃rules", ("rule", "server-rules"), "Read these before you post.", read_only=True),
        Ch("📢┃announcements", ("announcement", "news"), "Big updates from qwotuh.", read_only=True),
        Ch("🎭┃get-roles", ("roles", "self-roles", "reaction-roles"), "Pick what you get pinged for.", read_only=True),
        Ch("🏆┃prestige-roles", topic="The Q Coin shop and every prestige rank.", optional=True),
        Ch("🔗┃socials", topic="Everywhere you can find qwotuh.", optional=True),
        Ch("👕┃merch", topic="Official merch.", optional=True),
        Ch("🎫┃support", ("ticket", "tickets"), "Open a private ticket with the mods.", read_only=True),
    ), aliases=("important",)),
    Cat("STREAM", (
        Ch("🔴┃live-now", ("live", "stream-alerts", "going-live"), "Posts here the moment the stream starts.", read_only=True),
        Ch("💬┃stream-chat", ("live-chat",), "Talk about the stream while it's on."),
        Ch("🎬┃clips", ("clip", "stream-clips"), "Best moments. Links or uploads."),
        Ch("📸┃screenshots", topic="Funniest frames from the stream.", optional=True),
        Ch("💡┃video-ideas", ("ideas", "suggestions", "stream-ideas"), "Use /suggest, then vote on what happens next."),
        Ch("🎥┃react", topic="Videos for qwotuh to react to.", optional=True),
        Ch("😎┃emote-request", topic="Emotes you want added.", optional=True),
    )),
    Cat("COMMUNITY", (
        Ch("💭┃general", ("general-chat", "main-chat", "main"), "Main chat."),
        Ch("🎮┃game-chat", ("gaming", "games", "gaming-chat"), "What you're playing, and finding people to play with."),
        Ch("😂┃memes", ("meme", "meme-spam"), "Memes only."),
        Ch("⭐┃highlights", ("starboard", "hall-of-fame"), "React with ⭐ to a message. Four stars puts it here.", read_only=True),
        Ch("🎁┃giveaways", ("giveaway",), "Enter with one button.", read_only=True),
        Ch("🪙┃bot-commands", ("bot-channel", "bot", "bots", "commands", "bot-spam", "qcoins"), "Run bot commands here. Start with /help."),
        Ch("🐶┃petpics", topic="Show us your pets.", optional=True),
        Ch("🎵┃music", topic="What you're listening to.", optional=True),
        Ch("✨┃vibeoftheday", topic="How's today going?", optional=True),
        Ch("😏┃rizzhelp", topic="Advice, good or bad.", optional=True),
        Ch("💜┃mentalhealth", topic="Be kind in here.", optional=True),
        Ch("🎓┃coaching-request", topic="Ask for coaching.", optional=True),
        Ch("🤝┃agencyrecruiting", topic="TikTok agency sign-ups.", optional=True),
    ), aliases=("chat",)),
    Cat("VOICE", (
        Ch("➕ Create a Room", ("join to create",), voice=True),
        Ch("🔊 General", ("hangout", "lounge", "voice"), voice=True),
        Ch("🎮 Gaming", voice=True),
        Ch("😏 Rizzhelp", voice=True, optional=True),
        Ch("💤 AFK", ("away",), voice=True),
    ), aliases=("speak",)),
    Cat("STAFF", (
        Ch("📣┃staff-announcements", optional=True),
        Ch("🔒┃admin-only", optional=True),
        Ch("🛡️┃mod-circlejerk", optional=True),
        Ch("📋┃mod-log", ("discord-logs", "logs", "log", "mod-logs", "bot-logs"), "Every moderation action, in order."),
        Ch("🗒️┃server-log", ("message-log", "audit-log"), "Deleted and edited messages, joins, leaves and role changes."),
        Ch("✂️┃clip-timestamps", optional=True),
        Ch("🛡️ mod-voice", voice=True, optional=True),
    ), staff=True),
)

MOD_PERMS = (
    "manage_messages", "moderate_members", "kick_members", "ban_members", "manage_threads",
    "mute_members", "move_members", "view_audit_log",
)

# Highest first. A role that's already there keeps its color, place and permissions, and only gets the icon.
ROLES = (
    Ro("Admin", 0xF5A524, "⚡", "admin.png", True, ("admins", "administrator")),
    Ro("Moderator", 0x22C55E, "🛡️", "mod.png", True, ("mod", "mods", "moderators"), MOD_PERMS),
    Ro("Master Prestige", 0xFACC15, "🏆", "master.png", True, ("prestige 10",)),
    *(Ro(f"Prestige {n}", c, "🎖️", f"prestige-{n}.png") for n, c in zip(
        range(9, 0, -1),
        (0xDE1616, 0xFA6E32, 0xD68E14, 0x3CB6F5, 0x2668E0, 0x96A0AC, 0xEC286E, 0x9248D6, 0x22AA55),
    )),
    Ro("Legend Supporter", 0xFF7A59, "🌟", "legend.png", True),
    Ro("Super Supporter", 0xFBBF24, "💖", "super.png", True),
    Ro("Supporter", 0xFDE68A, "💜", "supporter.png", True),
    Ro("Level 50", 0xF472B6, "🔥", "level-50.png"),
    Ro("Level 25", 0xC084FC, "⚔️", "level-25.png"),
    Ro("Level 10", 0x818CF8, "🎯", "level-10.png"),
    Ro("Level 5", 0x60A5FA, "🎮", "level-5.png"),
    Ro("Viewers", 0xA78BFA, "🎧", "viewer.png", True, ("viewer", "member", "members", "chads")),
    Ro("Live Pings", 0, "🔴", "live.png", aliases=("notifications", "live ping", "stream pings")),
    Ro("Event Pings", 0, "🎁", "event.png", aliases=("giveaway pings",)),
    Ro("Clip Pings", 0, "🎬", "clip.png"),
)

# New roles with these names go above everyone else. The rest go just above Viewers.
STAFF_ROLES = ("Admin", "Moderator")

RULES = (
    ("Respect people", "No harassment, bullying, hate speech, slurs or threats. Jokes stop when someone asks."),
    ("Keep it safe for work", "No sexual, gory or shocking content anywhere, profile pictures included."),
    ("No spam", "No flooding, mass pings or copy-paste."),
    ("No self-promo", "Don't promote your own content or services unless a mod says it's fine."),
    ("No politics or religion", "Take those somewhere else so everyone feels welcome here."),
    ("Use the right channel", "It keeps chat readable for everyone."),
    ("Behave in voice", "No mic spam or blasting music, and no recording without everyone's OK."),
    ("Protect privacy", "Don't share anyone's personal details, yours included."),
    ("No cheats or scams", "No hacks, account selling, fake giveaways or sketchy links."),
    ("Listen to the mods", "If you disagree with a call, open a ticket instead of arguing in chat."),
    ("Follow Discord's rules", "The Discord Terms and Community Guidelines apply here too."),
)
