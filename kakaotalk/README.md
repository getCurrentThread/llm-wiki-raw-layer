# kakaotalk: the KakaoTalk raw layer

Captures private KakaoTalk conversations into an append-only raw ledger and an FTS5 index. What it reads and how it
searches is in the code: `kakaotalk/origins.py` (three origins: `backup_decrypted`, `edb` and, for the text in
photos, `kk_image_text`), the docstring of `kakaotalk/search.py`, `kakaotalk/config.example.json`,
`python -s -B manage.py setup kakaotalk --help`.

## Scope and authorization

- Own data only: the owner's own, signed-in KakaoTalk account on this machine (the client's local databases and
  keystore, the owner's device backups). Not a tool for anyone else's data.
- Windows only. On a Mac setup, capture, images and schedule refuse (exit 2): the Mac client keeps its files encrypted
  in its own app container, which this project does not open.
- Everything stays local: plaintext only under `<DATA_ROOT>`, nothing captured is sent anywhere, with two exceptions
  the owner opts into. `manage.py collect kakaotalk` writes rooms to the wiki vault, whose ingest sends them to the LLM
  the owner chose (`llm.md` 13): those that `kk_wiki_include` names, and **every room while it is empty**.
  `manage.py images kakaotalk` downloads the photos of the rooms named in `kk_images_include` (none while it is empty)
  from KakaoTalk's image server and sends them to Claude, which returns the text in them. Run either only on the
  owner's explicit yes.
- Keys are credentials: they never leave the data root and are never printed or copied.
- `admin.py` sends only as that account, one message at a time, only when the owner asks.

## Setup and key recovery

- Setup resolves the config defaults and the root key itself (docstring of `kakaotalk/provision.py`).
- A capture reads rooms that the client made after the last `setup --provision` too: it unwraps their keys itself with
  the installed root (docstring of `kakaotalk/readers/edb.py`).
- Rooms that read as `no_key` mean a rotated root (logout, re-login, device added): rerun
  `manage.py setup kakaotalk --provision --scan` (the running client's memory) or `--root <hex file>` (verified
  before it is installed). A key of the keystore that still opens its room stays when the new keystore has none for it.
- Never run the memory scan unless the owner asks. `--scan` adds the keys of single rooms; the root is looked for in the
  memory of a running client without it too, by every `setup kakaotalk` (`--provision` or not) without `--root` that finds
  no live root installed. With the client closed nothing is scanned, unless
  `--restart-client` starts it.

## Administration (admin.py)

Commands and exit codes: the docstring of `kakaotalk/admin.py` and each command's `--help`.

- Run `check`, then `send --dry-run`; a real send only when the owner asks.
- The template and its `state.json` identify the account: credentials under `<DATA_PARENT>`, never printed.
- Only `sent` proves delivery. `unconfirmed` and `failed_after_write` mean the write may have happened (result
  unknown): check the room before resending. Exit 2 means nothing was sent (of `listen`:
  by the message that ended it).
- Not covered: rooms whose messages need `extra`, and replies (their structure is not reverse-engineered).
- `--room` resolves titles from the search index: a stale index resolves stale titles.
- A "server unstable" dialog after a send is the client's stale session, not a crash: restart the client, retry.
- Works only for the client versions in `VERSION_SPECS` (`check` refuses any other with `version_mismatch`); needs
  the `frida` package.
