# Discord raw-layer app

`dc_archive` holds messages that `discord/fetch.py` recovers from Discord Desktop's cache, read-only
(archive layout, projection and search: `fetch.py`, `origins.py`, `tests/`, `search discord --help`).

- It reads only the HTTP cache and the service worker's cache storage under `dc_desktop_path`, never cookies, Local
  Storage or session tokens, and needs no token.
- Coverage is partial: only locally retained messages exist. Cache eviction is never evidence of deletion and creates no
  tombstones.
- Never remove known messages from a partition, or shrink `users.json`: the origin turns suspect and capture stops.
- Fetch output carries counts only.

The archive format follows DiscordChatExporter (DCE) JSON; the cache scan follows discrawl's MIT-licensed discorddesktop scanner.
