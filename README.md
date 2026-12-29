# llm-wiki-raw-layer

Archives your conversations and documents on a Windows PC or a Mac so you can search them from one place.
Six connectors build local, searchable archives. Selected records can also become source material
for a Markdown wiki.

[한국어](README.ko.md)

![Six sources feed capture, which appends to a local ledger and updates a SQLite FTS5 index. The index serves local search and optional Markdown export. Wiki ingest sends selected sources to the configured model.](docs/overview.svg)

- **Capture** reads from your own accounts and desktop apps and keeps an append-only record for each connector.
- **Search** looks across the archives or within one app, with filters for dates and the place where a record appeared.
- **Build a wiki** exports selected records as Markdown. You can run an optional ingest to turn those sources into linked wiki pages.

## How it works

| Connector | What it reads |
|---|---|
| [Gmail](gmail/README.md) (`gmail`) | Mail from your mailbox over IMAP, using a Google app password |
| [Discord](discord/README.md) (`discord`) | Messages retained in the Discord Desktop cache |
| [Notion](notion/README.md) (`notion`) | Pages and blocks available in the Notion Desktop cache |
| [Mattermost](mattermost/README.md) (`mattermost`) | Channel and direct messages visible to your account through the server's REST API |
| [Claude Code](claudecode/README.md) (`claudecode`) | Local conversation transcripts and selected tool-call summaries |
| [KakaoTalk](kakaotalk/README.md#scope-and-authorization) (`kakaotalk`) | Local records from your own signed-in Windows client and your own backups (Windows only) |

`manage.py capture` commits records to the app's ledger and updates its SQLite FTS5 search index
from the committed records. The index can be rebuilt from the ledger. Discord and Notion only see
what their desktop caches retain. A record disappearing from either cache leaves its archived
copy intact.

### Where your data goes

![Search reads the local index and collect saves Markdown on this PC. Wiki ingest sends source text to the selected provider. The images command sends photos to Claude and the next capture indexes the text it returns.](docs/data-flow.svg)

Keep archives, settings and credentials in the data folder outside the checkout. For an installation
under your Windows profile, that folder is `%USERPROFILE%\llm-wiki-data`. On a Mac it is
`~/llm-wiki-data`. Keep it private and use the connectors only with your own accounts and machine.
KakaoTalk uses the local Windows client outside the official API. Check the service terms before
using that connector.

`collect` writes Markdown to a local vault. An ingest sends that source text to the provider for
the model you select and can consume plan usage or API credits. Check the export scope before
approving it. For example, an empty `kk_wiki_include` exports every KakaoTalk room unless other
filters narrow the selection. `collect --prune` deletes orphaned source files. The optional
`images` command for Mattermost and KakaoTalk sends pictures from the configured channels or rooms
to Claude so their text can be indexed.

## Requirements

On Windows: Python 3.12 or later, PowerShell 7.3 or later and Git for Windows. On a Mac: Python 3.12
or later and Git from Apple's command line tools. Install `pycryptodome` in the interpreter you use
for KakaoTalk capture or the full test suite. Each connector requires its own local app or account
setup. The bundled agent skills install into Claude Code. If you use wiki ingest, you also need access
to an [ingest engine](llm.md#13-the-wiki-vault-headless-ingest).

## Install

Clone into your user folder. The commands below run from the folder containing `manage.py`. GitHub
access to this repository is required. On a Mac, start with the [macOS steps](#macos).

```powershell
git clone https://github.com/getCurrentThread/llm-wiki-raw-layer "$env:USERPROFILE\llm-wiki-raw-layer"
Set-Location "$env:USERPROFILE\llm-wiki-raw-layer"
python -s -B tools/bootstrap.py doctor
```

Read the [operations guide](llm.md) before setting up a live connector. It gives the checks for each
app, the points where the account owner needs to act, and the recovery steps. The default app
configuration is `config.json` in that app's folder under `%USERPROFILE%\llm-wiki-data\raw`.

### macOS

Gmail, Discord, Notion, Mattermost and Claude Code are supported. KakaoTalk is not: its connector
reads the files of the Windows client, and its commands say so and exit with code 2.

`git --version` must work (if it does not, run `xcode-select --install`), and `python3 --version`
must say 3.12 or later. Apple's own `python3` is older; [python.org](https://www.python.org/downloads/macos/)
has a newer one. Clone straight into your home folder. macOS guards Desktop, Documents and
Downloads, and a scheduled run cannot ask for access to them.

```sh
git clone https://github.com/getCurrentThread/llm-wiki-raw-layer ~/llm-wiki-raw-layer
cd ~/llm-wiki-raw-layer
python3 -m venv .venv
source .venv/bin/activate
python -s -B tools/bootstrap.py doctor
```

`activate` makes `python` this interpreter in the current terminal. Run it again in each new one.
The other commands in this file are the same on a Mac. Where an example sets `$config`, write
`config=~/llm-wiki-data/raw/mattermost/config.json` instead.

This sets up Claude Code, from the first capture to the scheduled one:

```sh
python -s -B manage.py setup claudecode
python -s -B -m claudecode.fetch --capture --config ~/llm-wiki-data/raw/claudecode/config.json
python -s -B manage.py check claudecode
python -s -B tools/bootstrap.py config set claudecode cc_sync true
python -s -B manage.py schedule install claudecode
python -s -B manage.py schedule run claudecode
python -s -B manage.py schedule status claudecode
```

What differs from Windows:

- **Data folder.** Only your account can open it (mode 0700). `~/llm-wiki-data` is a link to
  `~/llm-wiki-data.noindex`, a name that keeps Spotlight out.
- **Permissions.** Claude Code capture needs none. Discord and Notion are read from
  `~/Library/Application Support`, which macOS does not guard either. Do not grant Full Disk Access
  for this tool.
- **Schedule.** Tasks are LaunchAgents named `llm-wiki.<app>-capture` in `~/Library/LaunchAgents`.
  They run as you while you are signed in and need no administrator. A run missed during sleep
  starts at wake. One missed while the Mac was off waits for the next time.
- **Viewer.** `manage.py view` opens it in the browser. `llm-wiki.exe` is for Windows.

The [operations guide](llm.md#14-on-a-mac) has the Mac version of each step.

To uninstall, remove the task of each app you scheduled, then the skills if you installed them, the
app's own files and the checkout:

```sh
python -s -B manage.py schedule remove claudecode
python -s -B tools/bootstrap.py agents uninstall
rm -rf ~/Library/Application\ Support/llm-wiki ~/Library/Application\ Support/llm-wiki-raw-layer
cd ~ && rm -rf ~/llm-wiki-raw-layer
```

Your archive stays. It can hold the only copy of what the apps have deleted since. To delete it too,
with its settings and credentials: `rm -rf ~/llm-wiki-data ~/llm-wiki-data.noindex`.

### Mattermost setup example

Replace `https://mattermost.example.com` with your server's HTTPS URL. Adjust `mm_exclude_patterns`
if there are channels you want to skip. The example uses an empty list. The sign-in runs in your
terminal, prompts for credentials and retains only the session token. Keep the token file private.

```powershell
python -s -B manage.py setup mattermost
$config = Join-Path $env:USERPROFILE 'llm-wiki-data\raw\mattermost\config.json'
python -s -B tools/bootstrap.py config set mattermost mm_url 'https://mattermost.example.com'
python -s -B tools/bootstrap.py config set mattermost mm_exclude_patterns '[]'
python -s -B -m mattermost.fetch --login --config $config
python -s -B -m mattermost.fetch --auth-check --config $config
```

Once the sign-in check reports `authenticated`, follow the [Mattermost setup card](llm.md#64-mattermost)
for the bounded first fetch. At the step that enables live sync, set `mm_sync` and run capture. A
large first archive may take several runs.

```powershell
python -s -B tools/bootstrap.py config set mattermost mm_sync true
python -s -B manage.py capture mattermost --config $config
python -s -B manage.py check mattermost --config $config
```

### Scheduled capture and agent skills

Use the [operations guide](llm.md#5-generic-bring-up-steps) to register the capture tasks after
manual capture passes its checks. Scheduled capture needs a Git checkout. For Claude Code
integration, review `agents install --dry-run` before installing the global skills.

```powershell
python -s -B tools/bootstrap.py agents install --dry-run
python -s -B tools/bootstrap.py agents install
```

After moving or renaming the checkout, reinstall the skills and register the capture tasks again.
Both record the checkout path. See [agent integration](llm.md#11-agent-integration-claude-code).

## Use

### Search your archives

Use `search all` across connectors and `search <app>` for one connector. `--format skim` gives
numbered snippets. To read the full records, repeat the same query, filters, sort and limit with
`--pick` and `--max-text 0`. Positions can change after a capture, so check the source and date.
Read the full text and context when checking decisions, dates or later corrections.

![A sample meeting announcement says 14:00. The third snippet cuts off the correction. Reading results 1 and 3 in full with --pick 1,3 --max-text 0 reveals the new start time of 16:00.](docs/search-example.svg)

```powershell
python -s -B manage.py search all "meeting OR schedule" --limit 5 --format skim
python -s -B manage.py search all "meeting OR schedule" --limit 5 --pick 1,3 --max-text 0
python -s -B manage.py search all "meeting OR schedule" --since 7d --sort newest --format lines
python -s -B manage.py search mattermost "announcement" --in "team updates" --format lines
python -s -B manage.py search kakaotalk --in "room name" --sort newest --format lines
python -s -B manage.py search --help
```

### Export and open a wiki

The project provides two Obsidian-compatible vault templates, `second-brain` for general notes and
`dev-brain` for development. Use the [wiki setup guide](llm.md#13-the-wiki-vault-headless-ingest)
to create a vault, set the app's export scope and choose an ingest engine. Preview the export
before writing sources. The first command below counts the files it would write. Once a vault
exists, `search wiki` searches its pages and `view` opens the browser interface.

```powershell
python -s -B manage.py collect mattermost --dry-run
python -s -B manage.py search wiki "meeting OR schedule" --vault second-brain --format lines
python -s -B manage.py view
```

![Three illustrated views with sample data. Messages finds two meeting announcements, Graph links the minutes to related pages, and Progress shows how many sources were processed and the estimated cost of the next run.](docs/viewer.svg)

The viewer reads and edits pages, shows links in a graph and searches captured records. Its setup
screen walks through connector configuration, capture, tasks and vault creation. Its progress
screen shows ingest status and can start a run after you review the estimated cost. The server
listens on `127.0.0.1`. Keep the URL private because it contains the access key. Press Ctrl+C to
stop it.

On Windows, `python -s -B tools/build_exe.py` creates `llm-wiki.exe` and `llm-wiki.lnk` beside `manage.py`.
The desktop viewer opens even before a vault exists. To quit, choose **종료** (Exit) from the tray
icon's menu.
Keep the launcher with its checkout. If Smart App Control blocks the executable, open the shortcut.
To make a portable copy for a PC without Python, pass `--pack` with a new or empty destination
folder and move the resulting folder as a whole.

### Send messages

The administration commands are separate from capture. Run them only for an action you authorized.
Mattermost supports posts, replies and channel administration. Save the message to a UTF-8 file
and preview it with `--dry-run` before sending. Find the `channel_id` with
`search mattermost --list --in "team updates" --fields all`.

```powershell
python -s -B -m mattermost.admin post --channel-id '<channel id>' --message-file message.txt --dry-run
```

Replace the placeholder with the channel ID. To send the reviewed message, rerun without
`--dry-run`. The post command checks the last 60 posts for the same message before sending, and
supports text without attachments. See the [Mattermost admin notes](mattermost/README.md#administration-adminpy)
for batch plans and verification.

KakaoTalk sending works on Windows only. It is limited to your signed-in client, one plain-text
message at a time and at most 200 UTF-8 bytes. The supported client version is `26.9.1.5339`.
`sent` confirms success. After `unconfirmed` or `failed_after_write`, check the room before
retrying because the message may already be there.

### Model usage

`python -s -B -m tools.token_usage` reads saved ingest, digest, morning briefing and schedule
refresh records. `measured_tokens` adds new input, cache reads, cache writes and output.
`unknown_records` counts records excluded from that sum because their usage is unavailable.
Interactive chats and deleted logs are outside the report.

For supported sources, the Claude Code ingest path checks draft claims against cited source lines
before publishing. It handles one batch or oversized part by default, uses up to three calls per
verified batch and supports `--no-verified-draft` for the one-call editor. See the
[ingest runner notes](tools/agent_templates/skills/llm-wiki-ingest/SKILL.md#the-runner-scriptsingest_runnerpy)
for supported inputs, file-name summaries, call limits and retry behavior.
`python -s -B tools/benchmark_ingest.py --live long editor` benchmarks the live editor on synthetic
data in a temporary vault and uses Claude quota. The other scenarios are `prose` and `complex`.
Use `draft` in place of `editor` to benchmark the verified path.

## Tests

```powershell
python -s -m pip install pycryptodome
python -s -B manage.py test
python -s -B manage.py check
```

The suite builds synthetic data in temporary folders. The repository check verifies the connector
contracts and looks for tracked data files and live configuration values. See
`python -s -B manage.py --help` for the command list and `python -s -B manage.py help <command>`
for a command's synopsis.

## Repository layout

| Path | What it holds |
|---|---|
| [manage.py](manage.py) | Command entry point |
| [rawlayer/](rawlayer/) and [appkit/](appkit/) | Ledger, indexing, search and shared connector code |
| [config/apps.py](config/apps.py) | Connector registry, schedules and wiki export layout |
| [wikiview/](wikiview/) | Browser and desktop viewer |
| [tools/](tools/) | Bootstrap, desktop launcher builder and agent skill templates |
| [llm.md](llm.md) | Live setup, health checks and recovery |

## Provenance

The Mattermost fetcher was ported from mattertok 0.1.0, preserved in the repository's history.
Discord archives follow DiscordChatExporter JSON and the cache reader follows discrawl's
MIT-licensed Discord Desktop scanner. See the [Mattermost notes](mattermost/README.md#collection-and-authentication)
and [Discord notes](discord/README.md). The [ingest skill](tools/agent_templates/skills/llm-wiki-ingest/SKILL.md)
credits the LLM Wiki pattern document and the ingest rules of llm_wiki v0.6.13.
