# Telegram downloader bot (2 GB) for Altare

One container runs both processes:

1. `telegram-bot-api --local` on 127.0.0.1:8081 (never exposed publicly),
   which lifts the bot upload limit from 50 MB to 2 GB.
2. `bot.py`, an owner-only "download everything" bot: send a link, pick a
   quality with the inline buttons (360p–4K or MP3), get the file back.
   Engines, in order: aria2 for magnet/torrent, Spotify matched-track search,
   yt-dlp (~1800 extractors: Instagram, YouTube, X/Twitter, TikTok, Facebook,
   Aparat, Pinterest, Reddit, Twitch, Vimeo, SoundCloud, Bandcamp, Google
   Drive, Dropbox…), gallery-dl for photo posts/albums, gdown for Drive,
   aria2 for direct files of any type (pdf, zip, apk…). Music can also be
   requested by name ("آهنگ …") and playlists download their first 10 items.

## Environment variables (set in the Altare console, never in chat)

| Name | Value |
| --- | --- |
| `BOT_TOKEN` | Token of a **new** bot created in @BotFather for the downloader |
| `TELEGRAM_API_ID` | api_id from https://my.telegram.org (API development tools) |
| `TELEGRAM_API_HASH` | api_hash from the same page |
| `OWNER_ID` | Your numeric Telegram id |

Use a separate bot for the downloader. Moving the existing channel bot to a
local server would break the channel-posting setup that talks to
api.telegram.org, because a bot can be logged in to only one Bot API server
at a time. A brand-new bot has never used the cloud API, so no `logOut`
step is needed; if the token was ever used against api.telegram.org, call
`https://api.telegram.org/bot<TOKEN>/logOut` once before first start.

## Deploy on Altare

- App Hosting from a GitHub repository containing these files (Altare builds
  the Dockerfile), or a Docker App from a published image of this project.
- No public port is needed: the bot long-polls the local server, which
  long-polls Telegram. Leave the port empty (worker).
- Suggested size: the free slice (4 GiB RAM, 125% CPU, 15 GiB disk) is
  enough; downloads are deleted after sending. Practical file ceiling is
  the disk, well under the 2 GB Telegram limit for normal videos.
- Region: Amsterdam or Singapore (free regions).

## Notes

- Public links only; private/login-walled content is reported, not bypassed.
- Only `OWNER_ID` gets answers; everyone else is ignored silently.
- Keep yt-dlp fresh: redeploy to pick up the latest version when a site
  changes and downloads start failing.
