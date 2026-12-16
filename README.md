# qwotuhbot

The utility bot for qwotuh's Discord server.

| Part | What it does |
| --- | --- |
| Stream alerts | Checks TikTok every minute. When qwotuh goes live it pings Live Pings once, with the stream's real title, cover picture and viewer count from TikTok, then keeps the count fresh and closes the post when the stream ends. Twitch works too. `/live` `/golive` |
| TikTok gifts | Joins the live and turns gifts into Q Coins for linked members, with supporter roles, hype goals that start double coins, a watch bonus and a recap after each stream. `/link` `/unlink` `/gifters` `/hype` |
| Server setup | `/setup server` previews the layout, gives you a backup file, then applies it when you press the button. It never deletes a channel. `/setup panels` reposts the rules, role picker and ticket panel |
| Moderation | `/warn` `/note` `/timeout` `/untimeout` `/kick` `/ban` (for good or for a while) `/unban` `/history` `/delcase` `/clear` `/slowmode` `/lock` `/lockdown` `/role` `/nick`, plus automatic spam, invite and banned word handling. Members can right-click a message > Apps > Report message |
| Server log | Deleted and edited messages, joins, leaves, role and channel changes, new account warnings and raid alerts |
| Q Coins and levels | `/coins` `/daily` `/give` `/gamble` `/slots` `/duel` `/leaderboard` `/rank` `/shop` `/buy`, with roles at levels 5, 10, 25 and 50 |
| Community | Highlights board (four ⭐ on a message), `/suggest`, `/birthday`, `/afk`, saved answers with `/tag`, `/sticky` notes, voice rooms people open themselves, giveaways, polls and reminders |
| Tools | `/embed` and `/announce` for posts, role picker, private tickets with saved copies, `/userinfo` `/serverinfo` `/avatar` `/help` |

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

A member runs `/link`, gets a code, and types it in the TikTok live chat. That proves the account is theirs. From then on each gift pays 25 Q Coins per diamond (a Rose is 1 diamond), and gifts sent before linking are paid at that moment. Change the rate with `COINS_PER_DIAMOND` in `.env`.

Coins from gifts work in the shop only. They can't be gambled or sent to others, because gifts cost real money.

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

Run `/setup server`, read the preview, then press **Apply this setup**. Channels and roles that are already there keep their history, permissions and colors. They only get the new name, place or icon. Role icons need server boost level 2.

A copy of the old layout is saved in the data folder under `backups` each time. After setup you can take Administrator away, as long as the bot keeps Send Messages, Send Messages in Threads, Create Public Threads, Manage Roles, Manage Channels, Manage Messages, Manage Nicknames, Manage Threads, Move Members, Moderate Members, Kick, Ban and Mention Everyone. Without Mention Everyone the live ping notifies nobody.

To bring back old Q Coin balances, upload the old `qcoins.json` with `fly ssh sftp shell` and `put qcoins.json /data/qcoins.json`, then run `fly apps restart`.

Turn off **Public Bot** in the developer portal so nobody else can add the bot. It ignores commands from other servers either way.

The animated icon is `assets/logo.gif`. It needs server boost level 1, and the banner needs level 2. `python assets/make_icon.py` builds the icon again from the pictures in `assets/source` (needs numpy and ffmpeg). Role icons are 128x128, twice Discord's minimum, so they stay sharp on phones.

## Run it locally

```powershell
pip install -r requirements.txt
```

```powershell
python qwotuhbot.py
```

Tests need `pytest` and make no network calls: `python -m pytest`.
