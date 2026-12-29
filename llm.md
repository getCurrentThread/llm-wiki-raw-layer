# llm.md — live operations guide for LLM agents

This file tells an LLM agent how to bring this repository's apps into live operation on a Windows machine, keep
them healthy and recover them, one gated step at a time. The commands are those of Windows; on a Mac read section 14
first, which says what takes their place. It covers operations only. Contracts and design live in
the code's docstrings and each `<app>/README.md`; this file links to them instead of
repeating them.

## 1. How to use this file

- Read the whole file before running anything. Then run Phase 0 (section 4) and the card of the app you were
  asked to operate (section 6), from its first step. Each card runs the generic steps of section 5 at the points
  it names, with its own keys, bounds and extra steps in between. Never run section 5 as a sequence on its own.
  Outside a card, run only the single section 5 steps that sections 4, 7, 8 or 9 name (for example 5.7–5.10 to
  bring back the task of an app that is already live).
- Start every session, new or resumed, with `python -s -B '<PROJECT>\tools\bootstrap.py' doctor` (section 4). It
  changes nothing, and it names each in-scope app's next step (`next`): resume the card there, after reading the
  steps before it. Record the gates you pass with `bootstrap.py checkpoint mark` (5.0), so that the next session
  can resume as well.
- Every executable step ends with a **gate**: a command and the result it must show. When a gate fails, stop. Do
  not improvise a workaround; report the step, the command, its exit code and the aggregate output (section 10).
- **[human]** marks a step only the owner can do: use the handshake in 7.1 and wait.
- **[elevated]** marks a step that needs an Administrator process (7.2). Every elevated call shows the owner a UAC
  prompt, so it is also [human]; name every app in one command to keep the clicks few.
- Use PowerShell 7.3 or newer (`pwsh`) as the shell that runs your commands. Windows PowerShell 5.1 and pwsh
  7.0–7.2 strip the double quotes inside native-command arguments, so a JSON list given to `config set` (5.3)
  arrives broken.
- Agent shells usually keep no variables between tool calls. Send every `$name = ...` definition (the `$k` of
  the section 3 reader, for example) in the same command that uses it.
- Run every command from `<PROJECT>`. Pass `--config <CFG>` to every command that accepts it (`--help` lists them);
  `setup` writes `<CFG>` itself.
- Placeholders appear bare in some commands and already inside quotes in others (for example 5.3
  and 7.4). Substitute every one before running a command:
  - Wrap a bare path in single quotes.
  - Where a placeholder is already quoted, replace only the placeholder and keep its quotes: 7.4's `'<FILE>'`
    becomes `'C:\...\app_password.txt'`.
  - Double every `'` inside a path: `'C:\Users\O''Brien\...'`.
  - A leftover `<` outside quotes is a redirection error. Inside quotes it silently becomes a literal path, so
    check before running.
  - Exception: `'<HOME>'` and `'<user>'` as the replacement text of `-replace` (the section 3 reader) are
    output, not placeholders. Keep them exactly as written: substituted, the mask would print the real profile
    path.
- In reports and messages, write placeholders instead of real paths: a profile path contains the Windows user
  name.

| placeholder | meaning |
|---|---|
| `<PROJECT>` | this checkout, the folder holding `manage.py` |
| `<HOME>` | the profile folder the checkout sits in, e.g. `C:\Users\<user>` |
| `<DATA_PARENT>` | `<HOME>\llm-wiki-data` (`config/settings.py`) |
| `<app>` | `gmail`, `discord`, `notion`, `mattermost`, `claudecode` or `kakaotalk` |
| `<DATA_ROOT>` | `<DATA_PARENT>\raw\<app>` |
| `<CFG>` | `<DATA_ROOT>\config.json` |
| `<PY>` | absolute path of the Python interpreter the scheduled task will start (0.2) |
| `<source_key>` | the app's `sources` entry, named in its card (6.1–6.4, 6.6) |
| `<sync_key>` | the app's sync option, named in its card (5.6) |
| `<REPO_URL>` | the clone URL of this repository, which the owner gives (section 4) |
| `<keys>` | the key names a `setup` line lists after `fill in config.json:` (5.1) |
| `<N>` | a fetch step bound, given by the app card |
| `<HEAD_SEQ>`, `<TOTAL>` | the `head_seq` that `check <app>` printed and the `total` of the 5.5 timeline command, in the step that records them |
| `<T0>` | the UTC start time printed in 5.8 step 1 |
| `<FILE>` | the credential file a card names for the token file handshake (7.4) |
| `<W0>` | the write time printed by the token file handshake (7.4) |
| `<task>` | a short name for the report file |

## 2. Ground rules

1. Always invoke Python as `python -s -B` (or `& '<PY>' -s -B`).
2. **kakaotalk** is a local-archive connector for the owner's own, signed-in KakaoTalk client on this machine
   (own data, local-only except the photos of 6.7 and the rooms that `collect` writes to the wiki, 13; see `kakaotalk/README.md`): operate, search and edit it like any other app (6.5). Its keys
   never leave its data root and are never printed.
   `mattermost/admin.py` and `kakaotalk/admin.py` write outward (Mattermost channels, webhooks and posts; messages
   through the owner's client): no step of this runbook runs them; run one only when the owner asks for that write.
3. **Report aggregates only.** Never write any of these into a message, a report (section 10) or a file in
   `<PROJECT>`, and never show them in quoted command output. Configs, credentials and archives under
   `<DATA_PARENT>` are the only files that may hold them:
   - message text, subjects, names, addresses or phone numbers;
   - message, thread, label, channel or page ids, and exclusion patterns;
   - account emails, tokens or app passwords;
   - the owner's Google account name, or the Windows user name in paths.

   The fetch steps' JSON lines, capture's
   lines, the index count lines and the `timeline`/`count` search modes are aggregate-only by design; other
   search modes print private plaintext. An index failure line or a traceback in task.log can hold profile paths,
   so read task.log only through the section 3 reader, or the 5.9 poll, which prints step lines only.
   `tools/bootstrap.py` masks its output the same way.
4. Data, archives, configs and tokens live only under `<DATA_PARENT>`. The exceptions are sources read in place
   and never copied out of `<DATA_PARENT>`: the discord and notion desktop sources (`dc_desktop_path`,
   `nt_desktop_path`), Claude Code's folder (`cc_claude_dir`) and the KakaoTalk client's (`sources.kakao_user_dir`; a
   capture works on a copy under `raw\.work`). Never copy any of them into the repository and never commit them
   (`config.json`, `raw/`, `index/`, `*.sqlite`, `*.jsonl` and `reports/` are gitignored).
5. Never ask a human to paste a secret into chat. Credentials move as files (the token file handshake, 7.4,
   or a download copied into `<DATA_ROOT>`), never as text.
6. Always name the app in `schedule` commands. Without one, `install` and `status` act on every app with a
   schedule (`run` and `remove` refuse).
7. Do not change code while operating. A bug found during operations is reported (symptom, command, exit code),
   not fixed.
8. Apps in scope: claudecode, discord, gmail, kakaotalk, mattermost and notion. Do not create other apps; slack
   and telegram apps must not be implemented.
9. Never commit or push this repository while operating.
10. Irreversible or replacing actions need the owner's explicit approval: `setup --force`,
    `check --rebuild-state`, `--full`, `schedule remove`, a new app password over one that signs in. Never delete, move, rename or re-create by hand `<DATA_PARENT>` or anything in it. The commands
    this file runs rewrite their own files there, at the steps that name them and with the approval above where it
    is listed; `capture --rebuild-index` needs none, because it rebuilds only the derived index from the ledger.

## 3. Exit codes and outputs

| command | exit codes |
|---|---|
| `capture` | 0 ok · 3 suspect · 75 busy or skipped · 2 refused · 1 error (the header of `rawlayer/core/capture.py`); 75 is also returned below the disk floor (nothing committed) |
| `-m <app>.fetch` | 0 ok · 75 `errors` above 0, busy, a network or API failure, or another non-auth category · 2 `auth_required`, `auth_failed`, `account_changed` (the last only from a sync run: `--auth-check` says it as `"same_account": false`) · 1 config or unexpected error · with `--capture`, a non-zero code of its `capture` step (the row above) is returned as is |
| `check` | 0 · 1 errors (including `differing_rows>0`) · 2 config refused. It does not test the ACL or Windows Search. |
| `tools/bootstrap.py` | 0 ok · 3 needs attention (`doctor`: an item under `need attention`; `config`: placeholders left or the config refused; `agents status`: an item not current; `agents uninstall`: an item kept; `elevated`: UAC declined, a code of an app that is not 0, or a task left alone; `protect`: the ACL is still refused; `tasks`: a task not current) · 2 refused, nothing written (usage, a key or value the app refuses, an edit that would make an accepted config refused, `config moved` on a config of this PC) · 1 error |

The exit codes of `search`, `setup`, `images`, `schedule` and `mattermost.fetch --login` are in the docstrings of
`rawlayer/core/search.py`, `rawlayer/commands/setup.py`, `rawlayer/commands/images.py`, `rawlayer/schedule.py` and
`appkit/archive.py`.

- **`check <app>` lines:**
  - `config: ok`
  - `seal prev_chain=0 segment_missing=0 segment_mismatch=0` (any other count: the ledger's hash chain or a segment
    is broken; exit 1, stop and report)
  - `replay check=yes differing_rows=N head_seq=N`
  - `check: ok errors=0 refused=0`

  While a capture runs (often the scheduled task), the seal and replay lines are missing: a `busy` line and
  `note: ledger busy ...; the folded state was not verified` print instead, with exit 0. That is not a pass: check
  again after the run.
- **Fetch output:** one JSON line with sorted keys (`appkit/archive.py`, `main`); gates quote its fields as
  `"errors": 0`. A failure line carries the category in `status` (e.g. `"status": "auth_required"`) and has no `errors`.
- **Scheduled task result:** the task returns the capture command's code, which is the capture step's. With a sync option on, the
  fetch runs inside capture: its failures (an expired token included) show as capture 75, and its counts
  (`errors`, `limited`, `messages_written`) are written nowhere.
- **`schedule status` output:** `last result:` prints the code, then its text from `RESULTS` in `rawlayer/schedule.py`; a
  code with no text is not ok.
- **task.log:** `<DATA_ROOT>\reports\task.log`.
  - Every run (the scheduled task, `capture`, a fetch step with `--capture`) appends a block; its format is in the
    docstring of `rawlayer/commands/capture.py`.
  - A step line is written when its step ends, so while capture works the
    newest block is the single line `run`. A run (scheduled, or a manual `capture` or `--capture`) is in progress
    while the newest block has no `step=index` line yet; elevated status shows a scheduled one as `running now`.
    A block that never gets one was stopped (section 9).
  - A run refused before its data root was known logs to `<DATA_PARENT>\task-refused.log` instead. A task whose
    interpreter or checkout could not start writes nothing.

  Read task.log only with this reader, which masks profile paths. `$k` is how many of the newest blocks it shows
  (an unfinished block counts as one): 1 unless a step asks for more.

  ```powershell
  $k = 1
  $log = @(Get-Content -LiteralPath '<DATA_ROOT>\reports\task.log' -Tail 400 -ErrorAction SilentlyContinue)
  $starts = @(for ($j = 0; $j -lt $log.Count; $j++) { if ($log[$j] -ceq 'run') { $j } })
  $user = [regex]::Escape((Split-Path $HOME -Leaf))
  if (-not $starts.Count) { 'no run line in the last 400 lines' } else { $log[$starts[[Math]::Max(0, $starts.Count - $k)]..($log.Count - 1)] -replace [regex]::Escape($HOME.Replace('\', '\\')), '<HOME>' -replace [regex]::Escape($HOME), '<HOME>' -replace "(?<=[\\/])$user(?![\w.-])", '<user>' }
  ```

  The reason lines under `step=capture`:
  - `capture done ... seq=N`: committed.
  - `<source_key> status=error`: that origin failed, for example the sync inside it. A line before it says where:
    `origin error <source_key> <Type> [errno=N] at <file>:<line>`.
  - `<source_key> status=unstable` (discord, mattermost and claudecode): the source kept changing through all three
    read passes, so nothing of that origin was read this run (another program was writing the archive). Capture
    still commits and exits 75.
  - `capture busy`, `capture skipped disk_floor=yes`, `refused: precondition or configuration` (rc 2; it never names the
    reason), and under `step=index` rc 75 with `<app>: busy reason=another index update holds the lock`: the section 9
    rows say what they mean. `status=suspect` (with `capture done ... suspect=N`, rc 3) has its section 9 row too.

## 4. Phase 0 — machine preflight (once per machine)

**Getting the code** (a machine without a checkout; Git for Windows first, 0.1). Clone with git, not from a zip,
into a folder under the owner's profile that no sync client (OneDrive and the like) manages:
`git clone '<REPO_URL>' "$HOME\llm-wiki-raw-layer"`. That folder is `<PROJECT>`. Another folder
name works too: the installed skills use the path that `agents install` recorded (section 11). Capture records the code version
from git, and the SYSTEM task finds `<DATA_PARENT>` through the profile that holds the checkout (0.1). An existing
checkout is never moved, re-cloned or updated (`git pull`) unless the owner asks: every task names its path, and
rule 7 applies to code updates too.
Gate: `git -C '<PROJECT>' rev-parse --is-inside-work-tree` prints `true`. `detected dubious ownership` instead (doctor:
`belongs to another account`) means that the folder is from an earlier Windows or another PC. Captures run, for they tell
git to trust it; `git pull` does not, until the owner agrees to
`git config --global --add safe.directory '<PROJECT>'`.

**Doctor.** `python -s -B '<PROJECT>\tools\bootstrap.py' doctor` runs from any folder, needs no elevation, and reads and
stats only: no lock, no file content, masked paths.
- Its `machine` block answers the gates of 0.1–0.3 and 0.5, except the shell. It checks that a `pwsh` 7.3 or newer
  is installed, not which shell runs your commands. So always run 0.1's `$PSVersionTable.PSVersion` and
  `$PSNativeCommandArgumentPassing` gates yourself, in your own shell. The rows below stay the definition of each
  gate; run a row's own command when doctor names a problem in it, or when the owner asks.
- Its `wiki` block, there once `<DATA_PARENT>\second-brain` exists (not with `--app`), lists the owner's tasks (6.7,
  13.10) with their last result and last run. One that is missing or whose last result is an error is an item under
  `need attention`; `75` (stopped on a limit or a lock) and `has not run yet` are not. `wiki-ingest-dev` is listed only
  when it is registered.
Gate for Phase 0: its `machine` lines show no problem, and `need attention` lists no `machine` item.

Do 0.6 first: the installs in 0.1 and 0.2 and the exclusion in 0.5 can need the owner.

| step | action | gate |
|---|---|---|
| 0.1 | Prerequisites. This checkout sits under the owner's profile (`<HOME>\...`): outside a profile the owner's commands still work, but every SYSTEM run fails at start (`1 (capture error)`, no task.log block), so never move the checkout yourself. Git for Windows is installed machine-wide on PATH: the SYSTEM task's precheck runs `git` and refuses the data root when it cannot. PowerShell 7.3 or newer. The apps use the standard library only, no pip installs, except kakaotalk (6.5 step 2). If `pwsh` or `git` is missing: **[human]** the owner installs it (the Microsoft Store package of PowerShell needs no UAC prompt; an MSI or a machine-wide Git install shows one), then restart the agent session in pwsh. | `git --version` succeeds; `([Environment]::GetEnvironmentVariable('Path', 'Machine') -split ';').Where({ $_ -and (Test-Path -LiteralPath (Join-Path $_ 'git.exe')) }).Count` is 1 or more (the SYSTEM task sees only the machine PATH); `$PSVersionTable.PSVersion` is 7.3 or newer; `$PSNativeCommandArgumentPassing` is not `Legacy` |
| 0.2 | Choose `<PY>`. In a shell opened after any Python install: `python -s -B -c "import sys; print(sys.executable)"` (if `python` is missing or opens the Store, use `py -c ...`). `(Get-Command python).Source` is not the test: the python.org install manager's `python` is a `WindowsApps` alias that starts a real interpreter. If nothing qualifies: **[human]** install Python 3.12+ from python.org: the Python install manager needs no UAC prompt; the classic installer shows one unless **Use admin privileges when installing py.exe** is unticked. Then open a new shell and repeat. Wherever bare `python` does not start `<PY>`, run `& '<PY>' -s -B` in place of `python -s -B`. | `<PY>` is not under `\WindowsApps\`; `& '<PY>' -s -B --version` is 3.12 or newer |
| 0.3 | `python -s -B manage.py check`, then `python -s -B -c "from pathlib import Path; from rawlayer import conf; print(Path(conf.PROJECT_DIR).is_relative_to(Path.home().resolve()))"` | exit 0 with `apps: 6 apps, no collision`, `check: ok errors=0 refused=0`; the second command prints `True` |
| 0.4 | Optional: `python -s -B manage.py test core claudecode discord gmail kakaotalk mattermost notion`. This is the full suite an agent may run; every app's tests build synthetic data in temporary directories, kakaotalk's included. kakaotalk's tests need `pycryptodome` (6.5 step 2): until it is installed, leave `kakaotalk` out of the command and of the gate. | exit 0 and the last line `test: core ok; claudecode ok; discord ok; gmail ok; kakaotalk ok; mattermost ok; notion ok` |
| 0.5 | **[human]**, deferred to 5.1. If `<DATA_PARENT>` does not exist yet, skip this row in Phase 0: 5.1 creates it and sends you back here. Windows Search must not index `<DATA_PARENT>`; on a new profile it usually does. The owner excludes it: Indexing Options → Modify → untick the folder. This covers every app. | if `<DATA_PARENT>` exists, the 5.1 probe prints `search: ok`; otherwise the row is deferred to 5.1 |
| 0.6 | Confirm the owner is available for [human] and UAC steps in this session. | the owner confirms, or names a time; until then run no [human] or [elevated] step |

## 5. Generic bring-up steps

The app cards in section 6 run these steps at the points they name, with their own keys, bounds and commands.

**5.0 The bootstrap tool.** `tools/bootstrap.py` does the config edits and the bookkeeping of these steps; its docstring
and `--help` give the commands and what they print (never a config value). Run it as `python -s -B tools/bootstrap.py ...`.
- `checkpoint mark <app> <step> [--field NAME=VALUE ...]`: record each passed gate in
  `<DATA_ROOT>\reports\bootstrap.json`. It takes only these steps:
  - section 5: `5.1`, `5.2`, `5.3`, `5.4`, `5.5`, `genesis_complete` (5.5), `5.6`, `5.7`, `5.8`, `5.9`, `5.10`;
  - gmail (6.1): `6.1.1`, `6.1.2`, `6.1.3`, `6.1.4`, `6.1.5`, `6.1.6`, `6.1.7`;
  - discord (6.2): `6.2`, `6.2.1`, `6.2.2`, `6.2.3`; notion (6.3): `6.3`, `6.3.1`, `6.3.2`, `6.3.3`;
    mattermost (6.4): `6.4`, `6.4.1`, `6.4.2`, `6.4.3`, `6.4.4`;
    kakaotalk (6.5): `6.5.1`, `6.5.2`, `6.5.3`, `6.5.4`, `6.5.5`, `6.5.6`;
    claudecode (6.6): `6.6`, `6.6.1`, `6.6.2`, `6.6.3`;
  - the health routine: `8`.

  `6.<card>.<n>` is numbered step `<n>` of a card whose steps are a numbered list, and a bare card id is a gate
  the card names without a step. Fields are integers or booleans: `rc`, `head_seq`, `total`, `errors`, `limited`,
  `messages_written`, `posts_written`, `channels`, `pages`, `excluded`, `unavailable`, `differing_rows`.

  A mark also names the Windows it was made on (`pc`, a hash that doctor's `machine` block has too). On another PC, or
  after Windows was installed again, doctor leaves out the `5.8`, `5.9` and `5.10` that came with the data: the task
  they stand for is not there. A mark without `pc`, from before marks had one, is one of these when it is older than
  this Windows (its `InstallDate`).

**5.1 Setup.** `python -s -B manage.py setup <app>` creates `<DATA_PARENT>` when it is missing and writes `<CFG>` (the
docstring of `rawlayer/commands/setup.py` lists what it fills and checks).
The app card lists what stays for you to fill.
Gates:
- Read every line. Exit 0, or exit 3 with `fill in config.json: <keys>; then manage.py check <app>`. `<CFG>` is
  written even when the same run also prints `data parent:` problem lines.
- A `data parent: not excluded from Windows Search` line: do 0.5 now. A `data parent:` line about the ACL: stop
  and use its section 9 row.
- After any `data parent:` line, verify with this read-only probe, never by rerunning `setup`. Once the config
  exists, `setup` exits 2 before it checks anything.
  `python -s -B -c "from rawlayer.capture.paths import DATA_PARENT as d; from rawlayer.commands.setup import acl_problem, search_problem; print('acl:', acl_problem(d) or 'ok'); print('search:', search_problem(d) or 'ok')"`
  Gate: `acl: ok` and `search: ok`.
- Exit 2 because the config already exists: keep it. Use `--force` only when the owner asks, because it replaces
  the config.

**5.2 Archive folder.** 5.1 creates `<DATA_ROOT>\archive`. For a config written before `setup` filled defaults,
run `python -s -B tools/bootstrap.py config defaults <app>`.
Gate: `Test-Path -LiteralPath <DATA_ROOT>\archive` is True. Inside `<DATA_ROOT>` the folder inherits the protected
ACL.

**5.3 Fill the config** with a JSON-safe edit, never a text edit: a text edit broke the backslashes once and
`check` refused the config (exit 2, `config unreadable`).
`python -s -B tools/bootstrap.py config set <app> sources.<source_key> '<DATA_ROOT>\archive' <key> <value> ...`
- Values `true`, `false`, `null`, plain integers (`0`, `-5`) and values starting with `[` or `{` are parsed as
  JSON. Anything else, `007` and `3.5` included, is a string.
- Source paths go under `sources.<source_key>`; app options are top-level keys. `v`, `impl` and `data_root` need
  `--force`, which needs the owner's approval (rule 10).
- Pass a list as one argument: `'["one", "two"]'`.
- Never end a quoted Windows path with a backslash.

**A config from another PC.** Data copied from another PC, user name or drive brings a `<CFG>` that names the old
paths: doctor's `next` is 5.3 and says so. Run `python -s -B tools/bootstrap.py config moved <app>`, then
`config defaults <app>`. `config moved` points every path under the old profile at this one; a path that is not here (an
app not installed yet) becomes unset, and doctor names the step that fills it. Then go on where doctor says; the
scheduled task has to be installed anew (5.7–5.10).

If the tool itself exits 1 (an error), stop and report; never fall back to a text edit of `<CFG>`.

Gate: `config set` exits 0 with `config ok` (exit 3 with `fill in:` names the keys still to set), and
`python -s -B manage.py check <app> --config <CFG>` exits 0 with `config: ok`.

**5.4 Authenticate** (apps with a fetch step). Do the app card's auth steps, then
`python -s -B -m <app>.fetch --auth-check --config <CFG>`
Gate: exit 0 with `"status": "authenticated"` (gmail, mattermost) or `"status": "local_ready"` (discord,
notion and claudecode, which need no authentication).

**5.5 Bounded first collection.** Always run the fetch step before the first `capture`: capture of an empty
archive exits 75.
`python -s -B -m <app>.fetch --max-items <N> --capture --config <CFG>`
Gates:
- The fetch step exits 0 with `"errors": 0`. `"limited": true` only means work is pending.
- `python -s -B manage.py check <app> --config <CFG>` shows `differing_rows=0` and `head_seq` of 1 or more.
- `python -s -B manage.py search <app> --since 1970-01-01 --mode timeline --limit 0 --json --config <CFG> | ConvertFrom-Json | Select-Object total, @{n='stale'; e={$_.index.stale}}`
  shows `total` above 0 and `stale` False.
  - A selector such as `--since` is required even in aggregate modes, and it drops undated rows.
  - `--limit 0` is allowed only with `timeline`.

Finish genesis before 5.8: repeat with a larger bound until `"limited": false`. `--max-items 0` means
unlimited; for notion, 0 falls back to `nt_max_pages`, which is unlimited at its default 0. The task's time limit
is one hour, so it must not start on a large backlog. This holds for gmail too: 6.1 keeps `gm_sync` false until manual genesis is complete.
Once a run reports `"limited": false` with these gates passed, record it:
`python -s -B tools/bootstrap.py checkpoint mark <app> genesis_complete --field limited=false --field head_seq=<HEAD_SEQ>`.
Until it is recorded (or 5.10, which comes after genesis), doctor's `next` for an app with sync off stays 5.5.

**5.6 Turn on sync**, only where the app card allows it:
`python -s -B tools/bootstrap.py config set <app> <sync_key> true`.
Gates:
- That command exits 0, and `config set` prints no `schedule install would refuse:` line.
- `python -s -B tools/bootstrap.py config get <app>` shows `<sync_key>` as `true`.
- `check <app> --config <CFG>` exits 0 and prints no line starting with
  `note: schedule install would refuse this config:`.

**5.7 Preview the task.**
`python -s -B manage.py schedule install <app> --config <CFG> --python <PY> --dry-run > $null`
Gate: exit 0. The XML holds profile paths, so it is discarded. On exit 2 the reason stays visible on stderr:
interpreter, data-root precheck (ACL, Windows Search, git work tree) or the app's `task_checks`.

**5.8 [elevated] Install, check and start** (one UAC prompt).
1. Print the start time and keep it as `<T0>`: `[DateTime]::UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")`.
2. `& '<PY>' -s -B tools/bootstrap.py elevated install <app>` (7.2): the `install`, `status` and `run` of
   `manage.py schedule`, in this order. The task will run on the Python that runs this command.

Gates, each on a field of the app in the JSON answer:
- `"install": 0`, with `schedule: registered \llm-wiki\<app>-capture: ... as SYSTEM` and
  `definition read back: as registered` in its `lines`. On another code nothing else ran for the app: fix it
  (section 9) and repeat 5.8. `null` means that a task was there, and `was` says which: `current` is as good as
  installed; one that `differs` or is `disabled` was left alone. Replace it with the same command and
  `--replace <app>`, a disabled one only after asking the owner, who paused it.
- `"status": 0`, with `schedule: \llm-wiki\<app>-capture registered (enabled)`, `definition: current (...)` and
  `last result:` `has not run yet` or `0 (ok)`.
- `"run": 0`, with `schedule: started \llm-wiki\<app>-capture once`. This SYSTEM smoke run proves that SYSTEM can
  read the config, credentials and archive. `null` beside `"was": "current"`: the task had run before, so
  skip 5.9; 5.10 shows how that run ended.

From a non-elevated prompt, status can exit 3 with `not registered, or not readable from this prompt`. That is
not evidence that the task is missing.

**5.9 Wait for the SYSTEM run** (no elevation). Every 30 s, for at most the task's limit, run one short poll:

```powershell
Select-String -LiteralPath '<DATA_ROOT>\reports\task.log' -Pattern '^(\S+) step=(capture|index) rc=' -ErrorAction SilentlyContinue |
  Where-Object { $_.Matches[0].Groups[1].Value -gt '<T0>' } | ForEach-Object Line
```

Stop when it prints a `step=index` line. If it has printed nothing after 2 minutes, run the section 3 reader:
- A newest block of only `run` means capture is still working: keep polling.
- Otherwise the run never reached capture: go to 5.10 now. If `<DATA_PARENT>\task-refused.log` was written after
  `<T0>`, the run was refused before its data root was known.

Gate: the new lines read `step=capture rc=0` and `step=index rc=0`. With sync on, the fetch step runs inside the
capture step; there is no separate line for it.

**5.10 [elevated] Final status.** `python -s -B tools/bootstrap.py elevated status <app>`.
Gate: `"status": 0` and `last result:` `0 (ok)`. Status also lists the newest run's step lines, which must all show
`rc=0`. On `running now`, the run is still going: wait and repeat 5.10 later.
After `0 (ok)`, run `python -s -B manage.py check <app> --config <CFG>` and the 5.5 timeline command once more.
Their `head_seq` and `total`, with `next run:` from this status, form the report's `baseline:` line (section 10).
Record the pass, which lets a non-elevated doctor report the app as live:
`python -s -B tools/bootstrap.py checkpoint mark <app> 5.10 --field head_seq=<HEAD_SEQ> --field total=<TOTAL>`.

**Several apps, or the fewest UAC prompts.**
1. Run each card through 5.7.
2. Print `<T0>` (5.8 step 1), then run `elevated install` with every app's name (prompt 1). It does every install,
   then every status, then every run. Gate each app by 5.8.
3. Poll each app (5.9) with that `<T0>`.
4. Run `elevated status` with every app's name (prompt 2), and finish 5.10 per app.

If one app's `install` is not 0, gate the other apps normally. After the fix, repeat 5.8 for the failed app alone.

## 6. App cards

Every task is `\llm-wiki\<app>-capture`; its start times, intervals and run limit (one hour, except kakaotalk's 2 h) are in
the `schedule` of each app's row in `config/apps.py`.

### 6.1 gmail (IMAP, app password)

Values:
- `gm_imap_password_file` = `<DATA_ROOT>\app_password.txt` (5.1 fills it)
- `gm_imap_user` = the Gmail address to archive. The owner gives it; it is no secret, but never echo it in a
  report (rule 3). Set it in 5.3.

The fetch step reads Gmail over IMAP with a Google app password ([gmail/README.md](gmail/README.md)). Keep `gm_sync` false until
6.1.6, and keep the default `gm_exclude_labels`.

**6.1.1** Run 5.1–5.3, with `gm_imap_user` in 5.3.

**6.1.2 Already set up?** If `Test-Path -LiteralPath <DATA_ROOT>\app_password.txt` is True and
`python -s -B -m gmail.fetch --auth-check --config <CFG>` exits 0: run
`python -s -B manage.py check gmail --config <CFG>`, note its `head_seq`, and skip to 6.1.5. If the file exists
but the check fails, use 6.1.7 instead. Otherwise continue with 6.1.3.

**6.1.3 [human] App password.** Never create another app password, or replace a file that signs in, without the
owner's explicit approval (rule 10).
1. Run the 7.4 token file handshake's command with `<FILE>` = `<DATA_ROOT>\app_password.txt`, and keep its `<W0>`.
2. **[human]** Ask the owner (7.1), e.g. "Google 계정에 2단계 인증이 켜져 있어야 합니다.
   https://myaccount.google.com/apppasswords 에서 앱 이름(예: llm-wiki)을 입력하고 '만들기'를 누른 다음, 표시된
   16자리 앱 비밀번호를 방금 열린 메모장 탭에 붙여넣고 Ctrl+S로 저장한 뒤 Ctrl+W로 그 탭을 닫아 주세요. 채팅에는
   붙여넣지 마세요." If the page offers no app password (2-Step Verification with security keys only, a work or
   school account, or Advanced Protection), stop and report: this account cannot use the gmail app.
3. Gate: the handshake's gate, with the same path. Never open, print or read back the file, and take no
   screenshot, snapshot or text dump of the app passwords page (7.3).

**6.1.4** Run 5.4. Gate: exit 0 with `"status": "authenticated"`. Exit 2 `auth_required`: the address in
`gm_imap_user` or the app password is wrong. Check the address with the owner without echoing it, correct it
with 5.3, and run 5.4 again; if it still fails, repeat 6.1.3 once with the owner's approval (rule 10).

**6.1.5 Bounded genesis.** `python -s -B -m gmail.fetch --max-items 200 --capture --config <CFG>`
Gate: exit 0 and `"errors": 0`, then the 5.5 gates. `"limited": true` means messages remain. On a new archive,
`"messages_written"` must be above 0. When 6.1.2 sent you here with a `head_seq` of 1 or more,
`"messages_written": 0` is fine (no new mail since the last sync).

Repeat with a larger bound until `"limited": false`, before 6.1.6, then record it:
`python -s -B tools/bootstrap.py checkpoint mark gmail genesis_complete --field limited=false --field head_seq=<HEAD_SEQ>`
(doctor's `next` names these steps 6.1.5 and 6.1.6). Every run first lists the whole mailbox, then fetches one
message per IMAP round trip: give `--max-items 1000` a long tool timeout, or run it in the background and wait.
A run stops fetching 3000 seconds after it starts. The listing counts toward that time but is never cut short,
and the capture and index that follow the sync are outside it. Gmail allows about 2,500 MB of IMAP downloads a
day, so a large mailbox may take several days; a capped day can show as exit 75 with
`"errors": 1` (what was fetched is kept), or with `"status"` `api_error` or `transport_error` when the sign-in is
refused too.

**6.1.6** Only after genesis is complete (`"limited": false` in 6.1.5), run 5.6 with `gm_sync`. `task_checks`
refuses the install unless `gm_imap_user` is set and the app password file exists at a protected path. Then run
5.7–5.10.

**6.1.7 Recovery.** Use it when the gmail task shows a non-ok last result. When the owner reports a Google
password change, a removed app password or a Google account problem, start at step 3 without waiting for a
failed run.
1. If `last result:` is `the interpreter or a file the action names was not found`, the run never started and
   task.log has no block for it: use that section 9 row. For `stopped (time limit, or by hand)`, use its row.
2. Read the newest block with the section 3 reader. Under `step=capture`:
   - `capture busy`: another process held the ledger lock (`capture`, a fetch step's `--capture` step, or
     `check`). The lock is released when that process ends; watch the next run. If the next run is busy too,
     report it. Never list process command lines to find the holder: they hold profile paths.
   - `capture skipped disk_floor=yes`: use the section 9 disk row.
   - rc 2 with `refused: precondition or configuration`: use the section 9 capture 2 row.
   - rc 3 with `gm_archive status=suspect`: use the section 9 suspect row; do not continue to step 3.
   - `origin error gm_archive ...` and `gm_archive status=error`: the sync inside capture failed. Go to step 3.
3. Run `python -s -B -m gmail.fetch --auth-check --config <CFG>`.
   - **Exit 2 `auth_required`:** the app password was revoked (a Google password change revokes every app
     password, or the owner removed it), or the file is missing or unreadable. With the owner's approval
     (rule 10), redo 6.1.3: a new app password into the same file, which the handshake reopens. Then 6.1.4 and
     step 4.
   - **Exit 1:** stop and report.
   - **Exit 75 `transport_error` or `api_error`:** network trouble, or Gmail's daily IMAP limit. Retry once
     later, then report `status`. Exit 75 with any other status: stop and report.
   - **Exit 0:** go to step 4.
4. `"same_account"` in that answer says whether the account is the archive's (`null`: the archive has none yet). On
   `false` do what the `account_changed` bullet below says, without the run. Otherwise, while no run is in progress
   (the section 3 reader's newest block has its `step=index` line), run
   `python -s -B -m gmail.fetch --max-items 200 --config <CFG>`. It runs without `--capture`; the next scheduled run
   captures what it writes.
   - **Exit 0 with `"limited": false`:** after a fix in step 3 (a new app password), go to step 5. With no fix, the
     cause was probably transient (network, quota, busy). If the two newest scheduled runs have both failed (the
     section 3 reader with `$k = 2`), stop now. Otherwise watch the next run, and stop if it fails too. When you
     stop, report (section 10) each failing block's step and reason lines, `head_seq` and `total`, and ask before
     any repair.
   - **Exit 2 `account_changed`:** `gm_imap_user` names another account than the one the archive is bound
     to. Ask the owner for the original address without naming it, e.g. "이전에 연결한 것과 같은 Gmail 주소를
     확인해 주세요", and correct it with 5.3; the app password must be that account's (6.1.3). If it persists,
     stop: the archive is bound to its first account, and another mailbox needs its own data root.
   - **Exit 0 with `"limited": true`:** more new mail than the bound; what was fetched is kept. It is not a
     stall. Run it again (a larger bound such as `--max-items 1000` is fine) until `"limited": false`, then follow
     the bullet above for that.
   - **Exit 75 with `"errors"` above 0:** run the same command once more, later. Every run
     lists the mailbox afresh, so a message that vanished between a listing and its fetch is gone from the next
     one. Gmail's daily IMAP limit (6.1.5) can look the same: with much mail left to fetch, wait a day. If that second
     run exits 75 too, stop and report.
   - **Exit 2 `auth_required`:** the app password failed in the meantime. Go back to step 3.
   - **`collector_busy`:** another fetch run, scheduled or manual, holds the lock. Retry after it.
   - **Anything else** (exit 75 with another `status`, exit 1): stop and report `status`, `errors`,
     `limited` and `messages_written`.
5. After any fix, prove it under SYSTEM. After a disk-floor skip, check both numbers of the section 9 disk row
   first. Print `<T0>` (5.8 step 1), then `python -s -B tools/bootstrap.py elevated run gmail`, then 5.9
   and 5.10.

### 6.2 discord

The fetch step reads the Discord desktop cache in `dc_desktop_path` (`<HOME>\AppData\Roaming\discord`)
read-only: no token, and only the messages the cache still holds ([discord/README.md](discord/README.md)).
**[human]** The Discord desktop app must be installed and signed in.

Steps:
1. Run 5.1–5.3. 5.1 fills `sources.dc_archive` = `<DATA_ROOT>\archive` and, when that folder is there,
   `dc_desktop_path`. It must be absolute: under SYSTEM, `%APPDATA%` points to the system profile.
   Gate: `Test-Path -LiteralPath` on `dc_desktop_path` is True.
2. Run 5.4, then 5.5 with `<N>` = 5; it bounds channels. Then finish genesis. Channels to leave out go into
   `dc_exclude_patterns` (case-insensitive fragments of the server, category or channel name). The desktop cache gives
   no server or category name, so on a new archive only a channel's name can match, and not before the cache holds it;
   `dc_channel_ids` keeps only the channels it lists, and is the sure way. Set them with `tools/bootstrap.py config set` (5.3), and never echo either.
3. Run 5.6 with `dc_sync`, then 5.7–5.10.

Recovery:
- `desktop_missing` (exit 75): `dc_desktop_path` is not an existing folder. Correct it (5.3), then rerun 5.4.
- Exit 3 suspect: use the section 9 suspect row.

### 6.3 notion

The fetch step reads the Notion desktop database in `nt_desktop_path`
(`<HOME>\AppData\Roaming\Notion\notion.db`) read-only, so Notion can stay open: no token, and only what the
desktop app has synced ([notion/README.md](notion/README.md)). **[human]** The Notion desktop app must be installed,
signed in and synced. If that file does not exist, for example with a Store install, ask the owner where the
database is.

Steps:
1. Run 5.1–5.3. 5.1 fills `sources.nt_archive` = `<DATA_ROOT>\archive` and, when the database is at its
   standard place, `nt_desktop_path`, which must be absolute. Gate: `Test-Path` on that file is True.
2. Run 5.4, then 5.5 with `<N>` = 3; it bounds pages. Then finish genesis with larger bounds until
   `"limited": false`.
3. Run 5.6 with `nt_sync`, then 5.7–5.10.

Recovery:
- `desktop_missing` (exit 75): `nt_desktop_path` is not an existing file, or Notion has not synced yet.
- Exit 3 suspect: use the section 9 suspect row.

### 6.4 mattermost

The fetch step reads the server's REST API with the owner's session token
([mattermost/README.md](mattermost/README.md)).

Values (5.1 fills the token file):
- `mm_url` = the server's `https://` address, which the owner gives
- `mm_token_file` = `<DATA_ROOT>\token.txt`
- `mm_exclude_patterns` = `[]` unless the owner names channels to skip. Each pattern is a plain text fragment,
  not a glob or regex: a channel is skipped when its display name or name contains it, ignoring case, and it is
  never fetched. Never report the patterns.
  Pass a list as one argument, e.g. `'["one", "two"]'`.
- `mm_files_max_mb` = `0` (no attached files kept) unless the owner wants them kept: then the size cap in MB
  they give. Kept files go to `<DATA_ROOT>\archive\files\` outside the ledger, and the first runs after turning
  it on may end with `"limited": true` until every file is kept.
- `mm_images_include` = `[]` (no picture is sent to Claude) and `mm_images_days` = `30`: 6.7.

**Sign-in [human].** The owner runs, in their own terminal from `<PROJECT>`:
`python -s -B -m mattermost.fetch --login --config <CFG>`
It asks for the login id, the password (not shown) and, when the account uses one, an MFA code. It keeps only the
session token in `mm_token_file` and prints `"status": "auth_ready"`; the password is never stored. Repeated failed
sign-ins can lock the account: after one `auth_failed`, stop and ask. `mfa_required` comes only when a program pipes
the answers in, as `llm-wiki.exe` does: the account wants a code and none was given. Never pipe them in yourself (rule
5). A personal access token, where the server
allows one, can go into the token file instead (the 7.4 token file handshake); it does not expire.
`MM_TOKEN` takes precedence over the file whenever it is set, and SYSTEM does not see user variables: start the
5.4 and 5.5 commands with `$env:MM_TOKEN = $null;` in the same command.

Steps:
1. Run 5.1–5.3 with the values above.
2. The sign-in above, then 5.4. Gate: `"status": "authenticated"`.
3. Run 5.5 with `<N>` = 20; it bounds channels. A new archive downloads whole histories at four requests a
   second, and a run also stops by itself after 40 minutes with `"limited": true`. A run
   begins with the same channels each time, so repeat with a larger bound (`--max-items 0`: every channel) until
   `"limited": false`.
   - `"unavailable"` counts channels whose history the server refused (HTTP 403/404: left, archived, or no
     permission). They keep their files and are not errors, unless every channel was refused.
   - `"excluded"` counts channels skipped by `mm_exclude_patterns`.
   - Every scheduled run also reads the whole archive within the one-hour limit: the section 3 reader's
     `step=capture` line must show `seconds=` under 2700, or stop and report it before 5.7.
4. Run 5.6 with `mm_sync`, then 5.7–5.10.

Recovery:
- `auth_required` (exit 2; with `mm_sync` on, capture 75 with `mm_archive status=error`): the session expired or
  was revoked. **[human]** sign in again, then rerun `--auth-check`. `"same_account": false` in its answer is the
  `account_changed` below.
- `auth_failed` from `--login`: wrong id, password or MFA code. Stop and ask.
- `api_error` with a 3xx `http_status`: the server redirected and the fetch step never follows a redirect, so
  `mm_url` is not the server's own address. Ask the owner for it.
- Exit 75 with `"errors"` above 0: a channel or user lookup failed. With `mm_sync` on, the origin commits nothing
  in such a run; a one-off failure clears on the next run. If it repeats, run `--auth-check`, then report.
- Exit 2 `account_changed`: stop. The archive belongs to the account and server that first synced into it;
  another account needs its own data root.
- Exit 3 suspect: use the section 9 suspect row.

### 6.5 kakaotalk

Capture reads the client's own files: there is no fetch step and no sync option, so 5.4–5.6 do not apply. Read only the
summary lines each command prints, never config values, room names or message text. Stop and report on any refusal.
**[human]** KakaoTalk for PC must be installed and signed in.

Steps:
1. **Setup.** `python -s -B manage.py setup kakaotalk`: creates the data root and `config.json`, sets the default
   sources. Exit 0, or exit 3. `fill in config.json: sources.kakao_user_dir` means that the client is not installed or
   was never signed in: once it is, run `python -s -B tools/bootstrap.py config defaults kakaotalk`. `config refused
   (path missing or relative)` means that step 2 is still to do. With `pycryptodome` installed, no working root yet and
   the client running, it already scans the client's memory for the root, which can take minutes.
2. **Live root (scan).** The keys need `pycryptodome` where SYSTEM finds it:
   `& '<PY>' -s -B -c "import Crypto"` exits 0, or with the owner's yes run `& '<PY>' -s -m pip install pycryptodome`.
   When pip ends with `check the permissions`, `<PY>` is installed for all users: **[human]** the owner runs that command
   in a terminal opened as administrator. pip's `--user` is no way out: SYSTEM does not see what it installs.
   Then `python -s -B manage.py setup kakaotalk --provision --scan --restart-client`: scans the
   running `KakaoTalk.exe` memory for the root key, restarting the client first so the key is in memory. It can take
   up to 1200 s. Preconditions: the owner is at the machine and has saved or closed anything open in KakaoTalk, since
   the restart closes the client. Run it with a command timeout of at least 1200 s, or in the background and poll its
   output every 60 s until it exits. Do not kill it part-way. Report the summary lines: a live root found, or `the client's memory holds no root` (then capture reads the
   `.edb` rooms as `no_key` until a root is derived). With a live root installed each capture also reads the rooms
   that the client made since, without a new search.
3. **Check.** `python -s -B manage.py check kakaotalk`: report its pass/fail lines.
4. **Index.** `python -s -B manage.py capture kakaotalk` builds the index. Like every capture, run it only when the
   owner asks (AGENTS.md).
5. **Schedule.** 5.7–5.10 with `kakaotalk` (`\llm-wiki\kakaotalk-capture`, 01:14 / 3 h / 2 h; `config/apps.py`).
6. **Photos (optional).** `kk_images_include` = `[]` (no photo is sent to Claude): 6.7.

### 6.6 claudecode

The fetch step reads the owner's local Claude Code files read-only ([claudecode/README.md](claudecode/README.md)); no
human step or sign-in is needed. Secrets typed into prompts or Bash commands are kept as typed: never echo
conversation text or commands.

Steps:
1. Run 5.1–5.3, then `python -s -B tools/bootstrap.py config defaults claudecode`. Defaults fill
   `sources.cc_archive` = `<DATA_ROOT>\archive` and `cc_claude_dir` = `<HOME>\.claude`. The source must be an
   absolute existing folder because SYSTEM has another home. Gate: `Test-Path -LiteralPath` on the configured
   `cc_claude_dir` with `-PathType Container` is True; print only the boolean, never its contents. A missing
   folder is a stop: report `source_missing`, without creating it. Run 5.4; gate: `"status": "local_ready"` and
   `"authentication_required": false`.
2. First run `python -s -B -m claudecode.fetch --max-items 20 --config <CFG>`; it bounds changed source
   files and prints counts only. Gate: exit 0, `"errors": 0`; `"limited": true` means files remain. Then run
   `python -s -B -m claudecode.fetch --capture --config <CFG>` without a bound. Gate: exit 0,
   `"errors": 0`, `"limited": false`, then all 5.5 check and search gates. Record `genesis_complete` as in 5.5.
3. Run `python -s -B tools/bootstrap.py config set claudecode cc_sync true`, pass 5.6's gates, then run
   5.7–5.10 for the shared dry run, installation and SYSTEM proof.

Recovery: `source_missing` means `cc_claude_dir` is not an absolute existing folder; correct it with
`config set claudecode cc_claude_dir` (5.3), then repeat the source gate. Nonzero `errors` is a stop: report
counts only. Source files removed by Claude Code's cleanup remain archived; do not delete archive partitions.

### 6.7 Text in pictures: mattermost and kakaotalk (optional, the owner's choice)

`manage.py images <app>` has Claude transcribe the pictures people post, and the next capture makes the text searchable
under its message. It sends private pictures to Claude, on the owner's own Claude Code sign-in: turn it on, run it or
schedule it only on the owner's explicit yes. What it takes, keeps and prints: `python -s -B manage.py images <app> --help`.

1. The owner names the channels or rooms in `mm_images_include` / `kk_images_include`: a list of whole names, ignoring
   case; for mattermost a channel, `team/channel` or a team (all its channels; the team's name in the URL). A renamed
   room falls out of the list. Never report them.
2. `python -s -B manage.py images <app> --dry-run`. Gate: exit 0; report `candidates` and `new`.
3. A first `python -s -B manage.py images <app> --limit 10`. Gate: exit 0 and a `text` above 0; report the counts and
   `cost_usd`. The next capture records and indexes the texts. The answers are in `<DATA_ROOT>\image_text.json`: never
   edit or restore it by hand. When it is gone, the next run takes it back from the ledger.
4. The daily task, under the owner's account, with no elevation and never as SYSTEM (`images` refuses as LocalSystem,
   exit 2). A photo's link in KakaoTalk works for 3 days, so a task that runs less often misses photos. List only the
   apps whose include is set: the others exit 2.
   The owner's `<DATA_PARENT>\jobs\images\run.cmd` runs them one after another, keeps their output and shows a failure
   of either:
```bat
@echo off
cd /d <PROJECT>
set log="<DATA_PARENT>\jobs\images\run.log"
set rc=0
echo ==== %date% %time% >> %log%
for %%a in (mattermost kakaotalk) do "<PY>" -s -B manage.py images %%a >> %log% 2>&1 || call set rc=%%errorlevel%%
echo exit=%rc% >> %log%
exit /b %rc%
```
```powershell
$me = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -Hidden -MultipleInstances IgnoreNew -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskPath '\llm-wiki\' -TaskName images -Principal $me -Settings $set `
  -Trigger (New-ScheduledTaskTrigger -Daily -At 03:45) `
  -Action (New-ScheduledTaskAction -Execute '<DATA_PARENT>\jobs\images\run.cmd' -WorkingDirectory '<DATA_PARENT>\jobs\images')
```
Gate: `Start-ScheduledTask -TaskPath '\llm-wiki\' -TaskName images`, then its `LastTaskResult` in `Get-ScheduledTaskInfo` is 0, or
75 after a usage limit (the next run goes on). `schedule status` does not report this task, and
`Unregister-ScheduledTask -TaskPath '\llm-wiki\' -TaskName images` removes it.

## 7. Human-in-the-loop handshakes

**7.1 Asking.**
- Send one short message in the owner's language: what to do, where, and any time limit. Then wait for the reply.
  Wait for it before an elevated command (7.2), whose UAC prompt appears at once.
- For steps without a deadline, prefer polling an observable result (e.g. `Test-Path`) over asking again.
- Never ask for secrets. Name folders as `%USERPROFILE%\...`, never with the user name.
- Human-only steps:
  - sign-ins, passwords, 2-Step codes, CAPTCHAs, phone verification, billing
  - terms or policy checkboxes, unless explicitly delegated
  - creating an app password and pasting it into a file handshake's Notepad tab
  - every UAC **Yes**
  - installing or connecting browser extensions

**7.2 Elevation.** Typing `! <command>` into an agent chat is not elevated.
`python -s -B tools/bootstrap.py elevated install|status|run|remove <app>...` runs that `manage.py schedule` command
for each app in one administrator's process, behind one UAC prompt, and prints one JSON answer with the codes and the
masked output of each app (`elevated --help`: the fields, `--replace`). It uses each app's `<CFG>`.

- Gate each app on its own codes. The command's exit code is 0 only when every app passed. `run` starts a task whose
  `was` is `current` and no other (`"run": null`): install that one first (5.8).
- `"elevated": "declined"`: the owner said no, and nothing ran. Ask once more through 7.1, then stop and report.
- `"elevated": "failed"`: the administrator's process did not start, or ended without an answer. Learn the state with
  `elevated status` before anything else.
- The command blocks until the owner answers UAC and the batch ends. Run it with a timeout of at least 300 s, or in
  the background and wait for it. If it is killed anyway, the batch may still run after a late Yes: wait a minute, then
  learn the state with `elevated status`.
- Nothing else may run elevated but `protect` (section 9, the ACL). `remove` needs the owner's explicit approval
  (rule 10), and a request to pause or stop an app's schedule is not that approval by itself. Tell the owner that there is no disable command, and that `remove` unregisters only that app's task
  while its config, archive and data stay. Then wait for a yes.
  - Gate: `"remove": 0` and `schedule: removed \llm-wiki\<app>-capture`. An `elevated status <app>` afterwards says
    `"was": "absent"`.
  - Then, without elevation, `python -s -B tools/bootstrap.py checkpoint clear <app> 5.10`: a doctor without
    elevation takes a recorded 5.10 as proof that the task is there, and would report the app as live (`8`).
    Clear it the same way when an `elevated status` shows a task deleted outside this file.
  - To bring the task back, run 5.7–5.10; 5.10 records the checkpoint again.

**7.3 Browser automation.**
- Use your own browser extension or integration that drives the owner's signed-in browser. Do not enable Chrome
  remote debugging (CDP) or start a separate profile unless the owner asks.
- Work in a new tab. Never read cookies, storage or saved passwords, and never report the titles or URLs of
  existing tabs.
- Report progress as booleans. Account and developer-portal URLs can carry account or application ids, so do not
  print them.
- Those pages show the signed-in account's name and email. Find controls by their label with a targeted element
  query (find by text or role) rather than with full-page snapshots or screenshots. Never quote snapshot text in
  messages or reports.
- On pages that show a token, an app password or another secret (6.1.3), take no screenshot, accessibility
  snapshot or page-text dump. The owner copies the secret into the token file handshake's Notepad tab (7.4)
  themselves.

**7.4 Token file handshake.** A credential moves into `<FILE>` (the card names it, under `<DATA_ROOT>`) without
passing through chat. Create the file in place, so that it inherits the data root's ACL; an existing file is
reopened for the owner to overwrite, never deleted (rule 10). The command prints the file's write time:

```powershell
$t = '<FILE>'; if (-not (Test-Path -LiteralPath $t)) { New-Item -ItemType File -Path $t | Out-Null }; (Get-Item -LiteralPath $t).LastWriteTimeUtc.Ticks; Start-Process notepad -ArgumentList ('"' + $t + '"')
```

Keep the printed number as `<W0>`. Then **[human]**, e.g. "방금 열린 메모장 탭에 값 한 줄만 붙여넣고 Ctrl+S로 저장한
다음 Ctrl+W로 그 탭을 닫아 주세요. 창만 닫으면 메모장이 다음 실행 때 그 탭을 다시 엽니다. 채팅에는 붙여넣지 마세요."
Closing the tab, not only the window, keeps Windows 11 Notepad's session restore from holding a copy of the secret
outside `<DATA_PARENT>`.
Gate, without opening or printing the file:
`$f = Get-Item -LiteralPath '<FILE>'; $f.Length -gt 0 -and $f.LastWriteTimeUtc.Ticks -gt <W0>`
prints True.

## 8. Steady-state health routine

Run this per app after a scheduled run or when asked.

0. `python -s -B '<PROJECT>\tools\bootstrap.py' doctor`, without elevation. An app whose `next` is `8` has
   nothing outstanding that doctor can see. Any other `next` names the step or section 9 row to go to first.
   Doctor's task lines are `registration unknown` without elevation: step 2 is still the proof. An app that went
   live before this tool has no `5.10` checkpoint, so its `next` is `5.7` (`5.5`, or gmail's `6.1.5`, when its
   sync is off): run this routine, and once steps 2–5 pass, record `5.10` with
   the command at the end of 5.10 (`<HEAD_SEQ>` from step 4, `<TOTAL>` from step 5). A recorded 5.10 also stands
   for genesis, which 5.5 finishes before 5.8.
1. Baseline: read the newest `<PROJECT>\reports\<app>-*.md` and take its `baseline:` line. If there is none, say
   so and treat this run as the baseline.
2. **[elevated]** `python -s -B tools/bootstrap.py elevated status` with the name of every app to check (7.2).
   Gate per app: `"status": 0`, `registered (enabled)`, `definition: current`, and `last result:` `0 (ok)`. On
   `running now`, wait for the run to end (at most the limit), then start again at step 2. Note `next run:`.

   If the owner cannot answer a UAC prompt now (for example, they asked from another device), skip step 2 and run
   steps 1 and 3–5 without elevation. Report `last result` and `next run` as not verified, take the newest block's
   `step=capture` rc from step 3 as the latest run's result, and offer step 2 for when the owner is at the
   machine.
3. The section 3 reader: the newest block has `step=capture rc=0` and `step=index rc=0`.
4. `check <app> --config <CFG>`: `differing_rows=0` and `check: ok`.
   - `head_seq` never decreases. Every capture that commits raises it by one, even when nothing changed; task.log
     shows this as `capture done ... seq=N`.
   - If `head_seq` is unchanged across scheduled runs, none of them committed: read their blocks with the
     section 3 reader, `$k` set to the number of runs since the baseline (8 for a day of 3-hourly runs).
   - A `ledger busy` note is not a pass: check again after the run.
5. The 5.5 timeline command: `stale` is False. `total` normally does not drop. A drop alone is not a failure,
   because rows deleted at the source are hidden from it (gmail: also messages moved to Trash or Spam). Report the
   change.

Report per app (section 10): exit codes, `head_seq`, `total`, the last result and the next run.

## 9. Troubleshooting

**Re-register** is the recovery sequence the rows below name: for each app it covers, run 5.7 (with a new `<PY>`
when that is the fix); print `<T0>` (5.8 step 1); run 5.8's command on that `<PY>` once with every one of them, each
also as `--replace <app>`, and gate them by 5.8; then run 5.9 per app and one 5.10 for all of them.

| symptom | cause | fix |
|---|---|---|
| `setup` exit 2, config already there | existing config | keep it; `--force` only on the owner's request |
| `setup` line `data parent: not excluded from Windows Search`; `schedule install` (also `--dry-run`) exit 2 `config refused (data root not excluded from Windows Search)`. A fetch step exit 1 with `"error_type": "ConfigError"` (every other app that has one) or `{"app": "gmail", "status": "error"}` (gmail) can mean this or any other config or precheck problem; run 5.7's dry run to see which. A capture refusal names no reason (capture 2 row) | the indexer would index private data | **[human]** 0.5, then the 5.1 probe (not `setup`, which is refused once the config exists) |
| `setup` line `data parent:` about the ACL (`without (OI)(CI)`, `not protected`, `ACL unreadable`); `schedule install` (also `--dry-run`) exit 2 `config refused (data root ACL ...)`; doctor's `data parent: this account may not read it` | `<DATA_PARENT>` was not created by `setup`, or its ACL was changed. What this account may not read is of the Windows account of before (a new installation, another PC): every app in it looks as if it had never been set up, so run no `setup` | stop and report. Never delete, move, rename or re-create `<DATA_PARENT>`: it holds every app's data, kakaotalk's included. Never hand-edit ACLs. **[human]** the owner decides whether `python -s -B tools/bootstrap.py protect` may give the folder the ACL that `setup` gives a new one (SYSTEM, Administrators and the owner; every other entry goes). It asks for UAC only when this account may not change it. Gate: exit 0, and the 5.1 probe |
| `check` exit 2, `config unreadable` | invalid JSON after a text edit (backslashes); the message names the line and column | stop and report: `tools/bootstrap.py config set` cannot read invalid JSON. **[human]** the owner repairs the file, or approves (rule 10) putting back the `config.json.prev` that the last `config set` kept, or `setup --force` |
| `check` refuses a path | a source folder that is missing or not absolute, or a data root outside `<DATA_PARENT>` | create it, use absolute paths |
| `check` prints `ledger busy`, no replay line | a capture is running | not verified yet; check again after it finishes |
| capture 2: `last result:` `2 (capture refused)`, or task.log `step=capture rc=2` with `refused: precondition or configuration` | the config or the data-root precheck failed: a missing path, a data root inside a git work tree, the ACL, Windows Search | run 5.7's dry run without elevation; its stderr names the reason. If the dry run exits 0, the cause is most likely one that only SYSTEM meets: git missing from the machine PATH (rerun the 0.1 machine-PATH git gate) |
| capture 3: `last result:` `3 (capture suspect)`, or task.log `<source_key> status=suspect` | a known key vanished from a fully read container; nothing of that origin was committed. kakaotalk's `edb` commits what is new and only marks nothing as gone: many old messages are missing from the client at once (it was installed again, or rooms were cleared), or no room opened with the keys | report it; do not force (no `--full`, no `--rebuild-state`). Ask the owner whether the archive was damaged or the account switched |
| `search` exit 2, `give a query or ...` | aggregate modes still need a selector | add `--since 1970-01-01` or an app selector |
| `search` exit 2, no index yet | never captured | run the fetch step (5.5) or `capture` |
| `search` exit 2, index damaged or another version | outdated or broken index | `capture <app> --config <CFG> --rebuild-index` |
| `check` exit 1, `differing_rows>0` | folded state disagrees with the ledger | report it. With the owner's approval (it rebuilds the folded state from the ledger and changes neither the ledger nor the index), run `check <app> --config <CFG> --rebuild-state`. It prints `replay check=no differing_rows=N head_seq=N`, where N is what it found before rebuilding, and exits 0. `ledger busy` instead means nothing was rebuilt: retry after the run. A `seal` line with a count above 0 also blocks it (exit 1, nothing rebuilt): stop and report. Then `check` again: `differing_rows=0`, `head_seq` unchanged. If it still differs, stop and report |
| capture 75 on a first run | empty archive (no manifest yet) | run the fetch step before `capture` |
| capture 75, task.log line `capture skipped disk_floor=yes` | free space on the data drive minus the run's peak is under 10 GiB. The peak is 1 GiB plus the archive JSON that capture reads: gmail `exports` and `state`, discord `exports`, claudecode and notion every `*.json`, mattermost none; for kakaotalk it is 1 GiB plus twice the largest room file of the client (`chatLogs_*.edb` with its `-wal`) | report free GiB: `[math]::Round((Get-PSDrive -Name (Split-Path '<DATA_PARENT>' -Qualifier).TrimEnd(':')).Free / 1GB, 1)`, and the GiB needed (an upper bound that prints no names; mattermost: 11; kakaotalk: 11 plus twice that file, not this command): `$s = 0; foreach ($f in Get-ChildItem -LiteralPath '<DATA_ROOT>\archive' -Recurse -Filter *.json -File -ErrorAction SilentlyContinue) { $s += $f.Length }; [math]::Round(11 + $s / 1GB, 1)`. **[human]** the owner frees space on that drive until free GiB is above the GiB needed. Never delete or move files yourself, least of all under `<DATA_PARENT>`. Before any SYSTEM proof run (6.1.7 step 5), check both numbers again |
| capture 75 with task.log line `capture busy`, or `step=index rc=75` with `<app>: busy reason=another index update holds the lock` | another process held the ledger lock (`capture`, a fetch step's `--capture` step, `check`, or the scheduled task) or the index lock (another run's index step) | wait and retry later; the lock dies with its process, so a repeat means some process still holds it. If the next scheduled run also shows it, report it. Never list process command lines to find the holder: they hold profile paths |
| `schedule install` exit 2, elevation | not an Administrator process | 7.2 |
| `schedule install` exit 2, task check (e.g. `app gmail: gm_sync requires gm_imap_user`) | the sync option without what it needs | fix the config, rerun 5.7 |
| Store-alias refusal, or `last result:` `the interpreter or a file the action names was not found` | `WindowsApps` alias, or a moved or removed interpreter (e.g. after a Python upgrade). The run never started, so task.log has no block for it | choose a real `<PY>` (0.2). Every app's task names the interpreter it was installed with, usually the same one. Find the in-scope apps with a task from the bring-up reports in `<PROJECT>\reports\`, or with one `elevated status` (7.2) of the in-scope apps whose `<CFG>` exists (a `was` other than `absent` means it has a task). Re-register them with the new `<PY>` |
| elevated status: `definition: its action is not this project's ...` | the checkout was moved, or the task was registered from another checkout | if `<PROJECT>` is no longer under `<HOME>`, stop and ask (0.1). Otherwise re-register, from this checkout, each in-scope app with a task |
| `last result:` `1 (capture error)` and no task.log block written after the run started | the run died before `capture` began: the checkout is outside a user profile (0.1), or an import failed | run 0.3's second command without elevation. `False`: the checkout is outside the profile; stop and tell the owner that every SYSTEM run fails there and that the checkout must sit under `%USERPROFILE%` (0.1); never move it yourself. `True`: stop and report (rule 7) |
| `last result:` `stopped (time limit, or by hand)`, or a block without `step=index` | the run limit was hit (one hour, kakaotalk's two) | finish genesis manually with bounded fetch runs (5.5); a mattermost run whose capture alone (6.4 step 3) passes the limit: stop and report it. kakaotalk has no fetch step to bound, and a capture commits only at its end: without a `step=capture` line nothing was kept, and the next run starts over. With the owner's yes run `capture kakaotalk` once by hand, where no limit holds; if a scheduled run then passes the limit again, stop and report it |
| `running now` longer than the limit | a hung run | wait for the limit to stop it, then read the section 3 reader |
| non-elevated status exit 3, `not registered, or not readable from this prompt` | SYSTEM task not readable without elevation | `elevated status` (7.2) |
| gmail not-ok last result; `--auth-check` exit 2 | `auth_required` (app password revoked, or its file missing) | 6.1.7 |


## 10. Reporting

Write `<PROJECT>\reports\<app>-<YYYYMMDD-HHMM>-<task>.md` (gitignored; create the folder first if it is missing)
for every bring-up, health check and recovery, and reply with its summary. Include:
- a line `baseline: head_seq=N total=N next_run=<time>` carrying this run's values, taken at the end of the task
  while no run is in progress: `head_seq` from `check <app> --config <CFG>`, `total` from the 5.5 timeline command
  (for a bring-up, the ones after 5.10; for a health check, section 8 steps 4 and 5), and `next_run` from the last
  `schedule status`; then the change from the previous baseline;
- for each step: the step id, the command (placeholders instead of real paths), its exit code and the aggregate
  fields (counts, booleans, `head_seq`, `total`);
- what the human did, described without values;
- what remains, with the `next run:` time from `schedule status`.

Never include the items listed in rule 3.

## 11. Agent integration (Claude Code)

`python -s -B tools/bootstrap.py agents ...` (`tools/agentkit.py`; `--help` and its docstring give the items, states,
options and the manifest) renders `tools/agent_templates/` into Claude Code's global configuration, so that the ledgers can
be searched and this runbook found from any folder: the skills under
`tools/agent_templates/skills/` (`llm-wiki-raw-layer`, `llm-wiki-setup`, `llm-wiki-query`, `llm-wiki-ingest`, `llm-wiki-lint`,
`llm-wiki-morning-brief`, `llm-wiki-schedule-refresh`; a `SKILL.md` is rendered, the scripts beside it are copied). It needs
no elevation and touches no data.

The last two run unattended (13.10) and read what is private from files the owner writes under `<DATA_PARENT>\jobs\`;
without them they refuse (`no_sources`, exit 2). Back them up with the ledgers: nothing in this repository can rebuild them.
- `morning-brief\out\sources.md`: the searches (app, query, rooms) and the timetable rows to drop.
- `schedule-refresh\sources.md`: the channels, rooms and queries, whom an item must concern, what goes into Talk Calendar;
  `schedule-refresh\sources.json`: `{"categories": [...]}`, the Talk Calendar categories.
- `morning-brief\kakao_app.txt` (the Kakao app's key) and `kakao_token.json`, which `morning_brief.py --auth` writes: the
  refresh uses them too. No folder that a Claude call may read holds them.

1. `agents status`. `project_mismatch` means the integration points at another checkout; an item that is `modified` or `foreign` is for the owner to move away by hand.
2. `agents install --dry-run`. Show the owner the diff and wait for an explicit yes: it rewrites their global
   configuration (rule 10).
3. With that yes, the same command without `--dry-run`. `install` refuses a `modified` or `foreign` item and replaces
   nothing: the owner moves it away by hand first.
   Gate: `agents status` exits 0.
4. Re-run `install` after `git pull` or a moved checkout: a template change shows as `stale`, a moved one as
   `project_mismatch`. Until then the morning brief and the schedule refresh make no call (`no_checkout` in run.log).

## 12. (removed)

Dense retrieval (`manage.py embed`, `search --hybrid`) was removed on 2026-12-05. A `<app>.vec.sqlite` or `.vec.lock` left in a data root's `index` folder is unused.

## 13. The wiki vault (headless ingest)

The wiki layer on top of the ledgers is the wiki vault `<DATA_PARENT>\second-brain`, an Obsidian vault: Markdown
pages under `wiki\`, built from the sources under `raw\sources\`. No app watches the folder. The owner's Claude Code
skill `llm-wiki-ingest` (installed by section 11 into `<HOME>\.claude\skills\`) ingests new or changed sources with
headless calls of the engine the owner chose for the vault (Claude Code, `claude -p`, until they choose another), run by
its `scripts\ingest_runner.py`.
`python -s -B manage.py collect <app>` (the pipeline's third step: source, fetch, archive, capture, ledger and index,
collect, the vault's `raw\sources\`, headless ingest, wiki pages) renders an app's index as Markdown sources under
`<DATA_PARENT>\second-brain\raw\sources\<app>\`. Which apps export, with which prefix and layout: the `wiki` of each
app's row in `config/apps.py` (`rawlayer/registry.py`); the files: the docstring of `rawlayer/collect.py`. KakaoTalk only
when the owner asks for it (AGENTS.md). The sources hold plaintext like the index, so the project stays
under `<DATA_PARENT>`. Ingest sends the sources' text to the company of the vault's engine (13.12), by default to
Anthropic under the owner's Claude Code sign-in: private messages leave the machine. That choice is the owner's. The
command prints counts only; run it only when the owner asks. It refuses to run as LocalSystem (exit 2, nothing read or
written), so it can never be a SYSTEM task.

**13.1 Ingest tooling (owner).** Claude Code, or the engine of 13.12, is ready under the owner's account, and the
`llm-wiki-ingest` skill sits in `<HOME>\.claude\skills\` (section 11) with its `scripts\ingest_runner.py` (its docstring and the
skill's `SKILL.md` are the manual). Gate: `python -s -B '<HOME>\.claude\skills\llm-wiki-ingest\scripts\ingest_runner.py' --dry-run`
exits 0. Look only at its counts (`pending_files`, `pending_by_app`, `batches`, `done`): the plan also lists source
paths, which carry channel, room and session labels.

**13.2 Vault (owner).** The vault is `<DATA_PARENT>\second-brain`; dev-brain, beside it, holds the Claude Code work.
`python -s -B tools/bootstrap.py vault second-brain` (or `dev-brain`) makes one that is not there yet, with these files.
A folder of that name that is no vault it leaves alone: **[human]** the owner moves or renames it.
Its `purpose.md` says what the wiki is for, the output language and how people are to be named: the owner makes it theirs
before the first ingest. Its `schema.md` holds the page types (every page cites its `sources`; no long quotes);
`wiki\index.md` and `wiki\log.md` are the catalog and the log that ingest appends to.
Open the folder as an Obsidian vault. Gate: `Test-Path '<DATA_PARENT>\second-brain\schema.md'` and
`Test-Path '<DATA_PARENT>\second-brain\wiki'` are both `True`.

**13.3 Ingest runs (owner).** Each run of the runner takes the sources that are new or changed since their last ingest
(its docstring and `SKILL.md` say how). Its state (`state.json`, `run.log`, the lock) is in
`<DATA_PARENT>\jobs\ingest`. The owner's daily task `\llm-wiki\wiki-ingest` (03:00) runs it with a bounded `--limit`, under
the owner's account with limited rights, never as SYSTEM; it never runs `collect`. Gate: after a run,
`state.json` marks the run's files `done`, and a page under `wiki\sources\` names each in its frontmatter `sources`.

**13.4 Config.** Set `python -s -B tools/bootstrap.py config set <app> <p>_wiki_project '<DATA_PARENT>\second-brain'`, where
`<p>` is `dc`, `gm`, `mm`, `nt`, `kk` or `cc`, the prefix of the app's `wiki` in `config/apps.py`. The optional keys
`<p>_wiki_include`, `<p>_wiki_exclude` and `<p>_wiki_since` narrow what is written (`rawlayer/collect.py`, docstring); the two
lists are JSON lists of substrings, or of whole names after a `=`, and non-ASCII ones go in as a JSON object on stdin:
`config set <app> -`. `--project`, `--include`, `--exclude` and `--since` replace the keys for one run.

Gate: exit 0.

**13.5 Count.** Run `python -s -B manage.py collect <app> --dry-run`. Gate: exit 0 and a line
`collect: <app> dry-run files=N written=N unchanged=N held=N filtered=N redacted=N orphans=N` (the counts:
`rawlayer/collect.py`). Show the owner the counts before the first run: every file ingested costs usage of the engine's
plan, or money.

**13.6 Export.** Run `python -s -B manage.py collect <app>`.

Gate:
- The command exits 0, and running it again prints `written=0`.
- The runner's dry run (13.1) counts the new files under `pending_by_app`, and after the runs that take them, a page
  under `wiki\sources\` names `<app>/...` in its frontmatter `sources`.

For a first ingest, go app by app. Start with the app whose dry run (13.5) shows the fewest files: it measures the
cost of one file. Narrow the large apps with `<p>_wiki_include` and `<p>_wiki_since`.

**13.7 Ingest progress.** The statuses in the runner's `state.json` (`done`, `pending`, `failed`, `oversize`), what stops a
run, and `--app <app>`: the `llm-wiki-ingest` skill's `SKILL.md` and the runner's docstring.

**13.8 Daily export (optional, the owner's choice).** This may only be a task under the owner's account, with no
elevation and never as SYSTEM: `manage.py collect` refuses as LocalSystem (exit 2). Its actions run one after another.
List only the apps whose `<p>_wiki_project` is set: the others exit 2.
```powershell
$acts = 'claudecode','discord','gmail','mattermost','notion' | ForEach-Object {
  New-ScheduledTaskAction -Execute '<PY>' -Argument "-s -B manage.py collect $_" -WorkingDirectory '<PROJECT>' }
Register-ScheduledTask -TaskName 'llm-wiki-wiki-export' -Action $acts -Trigger (New-ScheduledTaskTrigger -Daily -At 04:30) `
  -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1))
```
Gate: `Start-ScheduledTask llm-wiki-wiki-export`, then `(Get-ScheduledTaskInfo llm-wiki-wiki-export).LastTaskResult`
is 0. The task does not belong to `schedule`: `schedule status` does not report it, and `Unregister-ScheduledTask
llm-wiki-wiki-export` removes it. It only writes sources: the ingest task (13.3) takes them on its next runs.

**13.9 Orphans.** `orphans=N` counts the files under `raw\sources\<app>\` that a run no longer produces. They are kept
(`rawlayer/collect.py`, docstring). `--prune` deletes the files only; the pages under `wiki\` that cite them stay, citing a
missing source, until someone cleans them up by hand. Run it only on the owner's explicit yes, after a
`--prune --dry-run` that shows the count. When nothing should be exported any more (an include narrowed to nothing), the
owner deletes the files by hand.

**13.10 The owner's tasks.** Five tasks under `\llm-wiki\` run as the owner, only while the owner is signed in, with no
elevation: `images` (daily, `manage.py images`), which 6.7 registers, and the four of the wiki layer.
`python -s -B tools/bootstrap.py tasks` lists the four, and `tasks install <name>...` registers them, from the owner's
own prompt; `tasks --help` says when each runs and what it does. They run on the Python that runs the command, so run it
as `& '<PY>' -s -B`. `hub-sync` and `wiki-ingest` start a skill's script; `morning-brief` and `schedule-refresh` start `<DATA_PARENT>\jobs\<task>\run.cmd`, the owner's file, which runs `morning_brief.py` or
`schedule_refresh.py` of the installed skill (`<PY> -s -B <script>`), appends the output to `run.log` beside it and ends
with the script's exit code (`set rc=%errorlevel%` right after it, `exit /b %rc%` last): without that a refusal shows as
0. Install the skills and put the private files in place first (section 11). A task that differs is replaced only with
`--replace`. Gate: `tasks` calls each one that was installed `current`, and after its first time doctor's `wiki` block shows its last
result as `0 (ok)` (75 from `wiki-ingest`: another run held the lock, or a limit; 2: its engine may not be used or is signed out, 13.12).
The task `wiki-ingest-dev`, the ingest of dev-brain, is optional and off by the owner's choice: do not register it.
Without it `project_vaults.py apply` and `mirror` run only after a dev-brain ingest started by hand, or by hand
themselves (the `llm-wiki-ingest` skill, "Project vaults").

**13.11 The viewer.** `python -s -B manage.py view` opens the vaults in the browser until Ctrl+C. The address it prints
holds a key made at each start: whoever has it can read the vaults and search the messages, so leave it out of reports.
Obsidian may stay open beside it: a page changed there is shown anew when the viewer's window gets the focus. Gate: the
browser shows the overview page, and the menu above the page list names every vault the machine has. Exit 75: the port
is taken, by another viewer as a rule; `--port N` takes another one. Its 진행 screen starts an ingest with the installed
`ingest_runner.py`: only the owner presses that button, since it sends sources to the company the screen names and uses
the plan or money. The run goes on when the browser and the viewer are closed. Its 설정 screen does the steps of this
file for the owner, from the apps' configs and first collection to the tasks and the wiki, each when its button is
pressed: those presses are the owner's too.

Without a terminal: `python -s -B tools/build_exe.py` makes `llm-wiki.exe` in the project folder, which opens the same viewer
in a window with an icon beside the clock (`manage.py app --help`). It downloads Python's embeddable package from python.org,
12 MB, and refuses any other file. Gate: it exits 0, and the owner's double click opens the window. Do not start the exe from
an elevated prompt: it refuses. A change of the code needs no new build.

**13.12 The engine (optional, the owner's choice).** `engines.py` beside the runner says which engine may ingest a vault:
Claude Code and Codex use the sign-in of their CLI, the Claude and OpenAI APIs a key and money, up to a cap per run. Its
docstring is the manual. The owner runs `engines.py allow --vault <vault> <engine>` themselves, reads which company gets
what and how it may use it, and types the company's name: never type or pass it for them. Then `engines.py use` puts the
engine in use. The key of an API engine is a file the owner makes, `<DATA_PARENT>\keys\<engine>.txt`. Gate:
`python -s -B '<HOME>\.claude\skills\llm-wiki-ingest\scripts\engines.py'` exits 0, and below the vault's line stands no
refusal. A run whose engine may not be used exits 2, the reason in `run.log`; it never takes another engine.

## 14. On a Mac

The steps, gates and rules above hold on a Mac too, with the changes of this section. gmail, discord, notion,
mattermost and claudecode are supported. kakaotalk is not: its card (6.5) is for Windows, its commands exit 2 with `not
supported on macOS`, and doctor's `next` for it is `8`.

**Reading the commands.** `<HOME>` is `/Users/<user>`; paths take `/` in place of `\`; the shell is zsh, so skip the
PowerShell gates and quote paths in single quotes. `python` is `<PROJECT>/.venv/bin/python` (0.2), in an agent shell by
its whole path. `Test-Path -LiteralPath X` is `test -e 'X'`; `> $null` is `> /dev/null`; for the counts of the 5.5
timeline command read `total` and `index.stale` in its JSON. A backslash in a task's name is a dot:
`\llm-wiki\<app>-capture` is the LaunchAgent `llm-wiki.<app>-capture`, the file
`<HOME>/Library/LaunchAgents/llm-wiki.<app>-capture.plist`.

| step | on a Mac |
|---|---|
| 0.1 | Git comes with Apple's command line tools: when `git --version` does not run, **[human]** `xcode-select --install`. No PowerShell. The checkout is a folder right under `<HOME>`, not in Desktop, Documents, Downloads or iCloud Drive: macOS asks before a program reads those, and nobody can answer for a scheduled run. |
| 0.2 | `python3 --version` is 3.12 or newer (Apple's is older: **[human]** python.org), then `python3 -m venv <PROJECT>/.venv`. `<PY>` is `<PROJECT>/.venv/bin/python`. |
| 0.5, 5.1 | Nothing for the owner to do. `setup` makes the folder `<HOME>/llm-wiki-data.noindex` with mode 0700, which Spotlight leaves out by its name, and `<DATA_PARENT>` a link to it. `data parent: readable by other users` or `Spotlight reads it`: `tools/bootstrap.py protect` mends both, on the owner's yes, without a prompt. It moves the folder to that name and changes nothing in it. |
| 5.3 | `config moved` is for data from another Mac. Paths of Windows are not translated: `setup <app> --force` (rule 10), then set the values again. |
| 5.7 | `--dry-run` prints the property list of the LaunchAgent. |
| 5.8, 5.10, 7.2 | The same `elevated` commands, but they run at once, as the owner: no prompt, no administrator, never `sudo` (refused). `lines` say `as you, while you are signed in`. A task that is `disabled` was turned off in System Settings, General, Login Items, or by hand. launchd keeps no times, and forgets how a run ended when the owner signs out: `has not run yet` after a new sign-in is no fault once 5.10 is recorded. |
| 5.8, 5.9 | `<T0>` is `date -u +%Y-%m-%dT%H:%M:%SZ`; the poll is below this table. |
| 6.2, 6.3 | The sources are `<HOME>/Library/Application Support/discord` and `<HOME>/Library/Application Support/Notion/notion.db`. |
| 6.4 | In place of `$env:MM_TOKEN = $null;`: `env -u MM_TOKEN` before the command. |
| 7.4 | `(umask 077; touch '<FILE>'); stat -f %m '<FILE>'; open -e '<FILE>'` prints `<W0>` and opens the file in TextEdit: "방금 열린 텍스트 편집기 창에 값 한 줄만 붙여넣고 Command+S로 저장한 다음 창을 닫아 주세요. 채팅에는 붙여넣지 마세요." Gate: `test -s '<FILE>'`, and `stat -f %m` prints a later time. |
| 13.10 | `tasks install` registers LaunchAgents as well. The owner's program of `morning-brief` and `schedule-refresh` is `run.sh`, started by `/bin/sh`; its last line is `exit` with the script's code. |
| 13.11 | `manage.py view`, in the browser. There is no `llm-wiki.exe` and no `manage.py app`. |

The 5.9 poll shows the last two step lines; both have to be later than `<T0>`. Below it the section 3 reader, with the
same mask (`k` is how many blocks):

```sh
grep -E '^[^ ]+ step=(capture|index) rc=' '<DATA_ROOT>/reports/task.log' | tail -n 2
k=1; tail -n 400 '<DATA_ROOT>/reports/task.log' | sed "s#$HOME#<HOME>#g" | awk -v k=$k '$0 == "run" { n++ } { b[n] = b[n] $0 "\n" } END { for (i = (n > k ? n - k + 1 : 1); i <= n; i++) printf "%s", b[i] }'
```

**When it runs.** Only while the owner is signed in. A run missed in sleep starts at the wake, one missed while the Mac was
off waits for its next time.

**Tasks that Windows registers with PowerShell** (6.7 `images`, 13.8 the daily export). The owner's
`<DATA_PARENT>/jobs/<name>/run.sh` holds the commands and ends with their worst exit code. This registers it as
`llm-wiki.<name>` at 03:45, and starts it once:

```sh
P="$HOME/Library/LaunchAgents/llm-wiki.<name>.plist"
plutil -create xml1 "$P" && plutil -insert Label -string llm-wiki.<name> "$P"
plutil -insert ProgramArguments -json '["/bin/sh", "<DATA_PARENT>/jobs/<name>/run.sh"]' "$P"
plutil -insert StartCalendarInterval -json '{"Hour": 3, "Minute": 45}' "$P"
launchctl bootstrap gui/$(id -u) "$P" && launchctl kickstart gui/$(id -u)/llm-wiki.<name>
```

Gate: `launchctl list llm-wiki.<name>` shows `"LastExitStatus" = 0`.

**Removing it all**, on the owner's yes: `elevated remove` with every scheduled app; for each other `llm-wiki.*.plist` in
`<HOME>/Library/LaunchAgents`, `launchctl bootout gui/$(id -u)/<its name without .plist>`, then delete the file;
`agents uninstall`; then `<PROJECT>` and the folders `llm-wiki` and `llm-wiki-raw-layer` in
`<HOME>/Library/Application Support`. The archive stays in `<DATA_PARENT>` and `<HOME>/llm-wiki-data.noindex`. Only the owner
deletes those two: they can hold the only copy of what is gone at the source.
