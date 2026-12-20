# qwotuhbot

The utility bot for qwotuh's Discord server.

| Part | What it does |
| --- | --- |
| Stream alerts | Checks TikTok every minute. When qwotuh goes live it pings everyone once, under an animated picture of him in his neon room, with the stream's real title, cover picture and viewer count from TikTok. It keeps the count fresh, and when the stream ends the post turns into an animated goodbye with how long he was on. If he already pinged @everyone himself in #announcements or #live-now, the bot doesn't do it a second time (the Live Pings role is still pinged unless he did that too). Twitch works too. New TikTok videos are posted with a Clip Pings ping. `/live` `/golive` `/socials`, with his follower count |
| TikTok gifts | Joins the live and turns gifts into Q Coins for linked members, with supporter roles, hype goals that start double coins and a watch bonus. Every gift is said in #stream-chat: one of 100 diamonds or more gets its own message, and small ones within a minute share one. An hour after he's done for the day, #announcements gets a picture of that day's top gifters, with every restart added up, and nobody pinged. If he comes back that day, a new post with the full total replaces it. `/link` `/unlink` `/gifters` `/hype` |
| Stream streaks | Linked members who chat or gift on the live build a streak: 2,500 coins at 3 streams in a row, 5,000 at 5, 15,000 at 10 and 25,000 every 10 after that. `/streak` shows it as an animated flame that gets bigger and changes color, and `/rank` has a small one next to the name. Going live twice in a day is one stream, and a stream under 30 minutes, or one the bot couldn't listen to, ends nobody's streak |
| Server setup | `/setup server` previews the layout, gives you a backup file, then applies it when you press the button. It never deletes a channel. `/setup panels` reposts the rules, role picker, ticket panel and shop |
| Moderation | `/warn` `/note` `/timeout` `/untimeout` `/kick` `/ban` (for good or for a while) `/unban` `/history` `/delcase` `/clear` `/slowmode` `/lock` `/lockdown` `/role` `/nick` `/blockword`, plus automatic spam, invite, mass ping and banned word handling. An account that posts the same thing in three channels at once is treated as hacked: its posts go and it's timed out for a day. Members can right-click a message > Apps > Report message |
| Server log | Deleted and edited messages, joins, leaves, staff commands, and who changed a member's roles or created or deleted a channel or role. New account warnings, and raid alerts with a button that pauses invites. Bans, kicks and timeouts done by hand in Discord become cases too |
| Q Coins and levels | 100 coins a minute for chatting, here or on the TikTok live. `/coins` shows what someone's coins are kept in, from an empty wallet to a golden throne, and how far the next one is. `/daily` spins a wheel with eight prizes from 1,000 to 6,000 coins, once a day. `/give` `/leaderboard` `/rank`, with roles at levels 5, 10, 25 and 50. Admins are left off the leaderboard, because `/qset` lets them give themselves coins |
| Games | `/gamble` `/slots` `/duel`, all animated. A duel is a little fighting game with both profile pictures as heads, and each one is different: boxers in a ring, space knights with glowing swords, soldiers with rifles, dinosaurs, pirates or wizards, each with their own place, moves and knockout. The first two have a button to go again. `/8ball` shakes a magic 8 ball that rolls over to show its answer. `/ppsize` gives someone a very scientific measurement on a ruler, from Microscopic (with a magnifying glass) to Off the charts (the ruler falls off) |
| Heists | `/heist` with a bet, and up to eight people join. Everyone cuts a wire and picks a place to hide, and one in four of each gets you caught. In the vault you choose again and again to grab more or run with what you have, while the chance of police goes up. It pays 1.6 to 8 times the bet. One heist at a time, and if it breaks off halfway everyone who was still in gets their coins back and the post says so |
| Hot potato | `/potato` with a bet, for two to eight people. Whoever has the potato presses someone's name to throw it at them, and nobody knows when it blows up. Whoever has it then is out, until the last one standing gets all the bets. A heist and a hot potato can't go on at the same time, and if the bot restarts halfway everyone gets their bet back |
| Boss fights | About once a day a giant boss falls into the chat instead of a coin drop: Gary the Goose, King Goop or Crusher 3000. Everyone who presses "I'm in" fights it together for up to two minutes, and more people can join by hitting it. When it's about to smash you have six seconds to block. If you do, your next hit counts double, and if you don't you're knocked out for a moment. When someone stops fighting, their share of its health goes away. Beat it and every point of damage is a coin, plus 1,000 for whoever hit the hardest. If it gets away nobody gets anything. Admins can bring one anytime with `/boss` |
| Trivia | `/trivia` asks five questions that everyone in chat can answer with a button, 15 seconds each. A right answer pays 300 coins and the fastest one gets 200 extra. There are 236 questions about games, shows, the world and nature in `assets/trivia.json`, and one only comes back after about 23 rounds. There can be a round every 30 minutes |
| Lottery | `/lottery` shows the pot, with buttons to buy tickets for 500 coins each, 20 a week at most. It starts at 10,000 and everything people pay goes in. Every Sunday at 8 PM Eastern (9 PM in summer) the draw runs in general: everyone's profile picture tumbles around in the machine, one ball rolls out, and that person gets the whole pot. More tickets means a better chance. With fewer than three people the tickets wait for the next week |
| Wanted posters | `/bounty` puts coins on someone's head, at least 1,000, and the poster gets nailed to the wall with a crime of your choice or a random one. Whoever beats them in a `/duel` collects everything on their head. If they beat three different people first, they keep it themselves. Only duels for 1,000 or more count. After seven days with neither, everyone gets their coins back. `/wanted` shows who's worth the most |
| Coin drops | Every so often while people chat in general, stream chat or game chat, a coin stack, money bag, treasure chest or jackpot vault falls into the channel. The first to press the button gets the 500 to 30,000 coins inside, and nobody can after ten minutes. A group chest is shared by everyone who presses within 30 seconds of the first. While he's live drops come three times as often. Admins can drop one anytime with `/drop` |
| Shop | `/shop` shows a picture with buttons. For yourself there are name colors, your own role or emoji, double XP, prestige, six styles for the `/rank` card that you can try on first, and a streak save that covers one missed stream. For everyone to see there are coin parties, mystery boxes, fireworks with your own words, a pie in someone's face (one in ten slips and hits you), 20,000 coins raining on the others, and a hype bot that reacts to your messages for a day. Those shows play in general. Nobody gets a second pie within an hour, and if nobody comes to your coin rain you get the coins back. `/shopitem` takes something out of the shop or puts it in. Things qwotuh does on stream (shoutout, song, filter, dare, pick the game, play with him) are out until he picks some. Those orders wait in the mod log with Done and Refund buttons, and he is pinged about them when he goes live |
| Community | Highlights board (four ⭐ on a message), `/suggest`, `/birthday`, `/afk`, saved answers with `/tag`, `/sticky` notes, voice rooms people open themselves, giveaways, polls and reminders |
| Upkeep | Sends the owner a backup every day with a Restore button, and a message when something breaks or TikTok blocks the live check. `/status` lists anything that needs fixing. People who leave and come back keep their prestige, supporter and ping roles |
| Tools | `/embed` and `/announce` for posts with a picture and a ping, role picker, private tickets with saved copies, `/userinfo` `/serverinfo` `/avatar` `/help` |

Slash commands only. Type `/` in chat to see them.

## 1. Get the bot's token

1. Open the [Discord developer portal](https://discord.com/developers/applications) and pick the bot's app.
2. **Bot > Reset Token**, then copy it. Do this even if you have the old one: it was saved in this repo's history, so treat it as leaked.
3. On the same page turn on **Server Members Intent** and **Message Content Intent**.
4. Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN`. On a bot host, put it in the host's token box instead.

The bot needs the Administrator permission while you run `/setup server`. Drag its role to the top of the role list, or it can't style the roles above it.

## 2. Twitch alerts (optional)

Register an app at [dev.twitch.tv/console](https://dev.twitch.tv/console) with `http://localhost` as the redirect URL, then put its client ID and secret in `.env`. TikTok alerts need no account. TikTok has no official way to check for lives, so if it ever blocks the check, `/golive` posts the alert by hand.

## TikTok gifts

A member runs `/link`, gets a code, and types it in the TikTok live chat. That proves the account is theirs. They can link up to five accounts this way, and the gifts of all of them count together for coins, supporter roles and the top gifters. `/link` also lists the ones they have, and `/unlink` takes one or all of them off. From then on chatting on the live pays 100 Q Coins a minute, the first message of each stream 500 more, and each gift 25 Q Coins per diamond (a Rose is 1 diamond), and gifts sent before linking are paid at that moment. Change the rate with `COINS_PER_DIAMOND` in `.env`.

The bot joins the live through the TikTokLive library, which is unofficial and uses Euler Stream to sign the connection. If the logs show rate limits, get a free key at [eulerstream.com](https://www.eulerstream.com) and set `EULER_API_KEY`. Gifts sent while the bot isn't connected can't be counted.

## 3. Host it on Fly.io

Install the tool:

```powershell
powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"
```

Then, from this folder, one at a time:

```powershell
fly auth signup
```

```powershell
fly launch --copy-config --no-deploy
```

```powershell
fly volumes create data --size 1 --region iad
```

```powershell
Get-Content .env | fly secrets import
```

```powershell
fly deploy --ha=false
```

`--ha=false` matters: two copies of the bot would answer everything twice. `fly logs` shows what it's doing. Run the last command again after changing the code.

Any host that runs a Dockerfile or `python main.py` works too. It needs a disk at `/data` that survives updates, or coins and cases are lost. The first line in the log says where the bot saves its data.

## 4. Set up the server

The coin is the server's emoji named `qcoin`. The bot finds it by name, so to change the picture, delete that emoji and upload another with the same name. If there is none when the bot starts, it uploads its own.

Run `/setup server`, read the preview, then press **Apply this setup**. Channels and roles that are already there keep their history, permissions and colors. They only get the new name, place or icon. Role icons need server boost level 2.

A copy of the old layout is saved in the data folder under `backups` each time. After setup you can take Administrator away, as long as the bot keeps Send Messages, Send Messages in Threads, Create Public Threads, Manage Roles, Manage Channels, Manage Messages, Manage Nicknames, Manage Threads, Manage Server, Create Expressions, Manage Expressions, View Audit Log, Move Members, Moderate Members, Kick, Ban, Read Message History and Mention Everyone. Without Mention Everyone the live ping notifies nobody, and without Read Message History the bot can't see that he already pinged everyone, so it pings too. `/status` says if one is missing.

To bring back old Q Coin balances, upload the old `qcoins.json` with `fly ssh sftp shell` and `put qcoins.json /data/qcoins.json`, then run `fly apps restart`.

Turn off **Public Bot** in the developer portal so nobody else can add the bot. It ignores commands from other servers either way.

The animated icon is `assets/logo.gif`. It needs server boost level 1, and the banner needs level 2. `python assets/make_icon.py` builds the icon again from the pictures in `assets/source` (needs numpy and ffmpeg). The live alert's two animations, `assets/live/live.gif` and `assets/live/ended.gif`, come from `python assets/make_live.py` the same way. They play once and stay on the last picture, and they're drawn ahead of time, so the alert never waits for them. The streak flames in `assets/streak` come from `python assets/make_flames.py`, and the lottery machine and the paper and wood of the wanted posters from `python assets/make_props.py`. The rank card styles are in `assets/cards`. Role icons are 128x128, twice Discord's minimum, so they stay sharp on phones.

## Run it locally

```powershell
pip install -r requirements.txt
```

```powershell
python qwotuhbot.py
```

Tests need `pytest` and make no network calls: `python -m pytest`.
