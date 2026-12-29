# -*- coding: utf-8 -*-
"""python -s -B <PROJECT>/tools/bootstrap.py <command> ... -- the setup steps of llm.md as commands, for the agent
that brings this project's apps into live operation. Standard library only; it runs from any folder.

  doctor | config get|set|defaults|moved <app> | checkpoint show|mark|clear <app> | agents status|install|uninstall
  elevated install|status|run|remove <app>... | protect | tasks [install <name>...] | vault <name>

`--help` says what each command does and takes; llm.md says when to run it (doctor: section 4; config and checkpoint:
5.0 and 5.3; elevated: 7.2; protect: 9; agents: 11; vault: 13.2; tasks: 13.10). Every path printed is masked
(<DATA_PARENT>, <PROJECT>, <HOME>, <user>), and no config value, token or archive content is printed.

Exit codes: 0 ok / ready | 3 needs attention | 2 refused or usage | 1 error."""
import argparse
import concurrent.futures
import datetime
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

CORE_KEYS = ("v", "impl", "data_root")
CHECKPOINT = "bootstrap.json"
PROBE_TIMEOUT = 300
PYTHON = (3, 12)            # the oldest one the project runs on
MAC = sys.platform == "darwin"
PRIVATE_FOLDERS = ("Desktop", "Documents", "Downloads")     # macOS asks before a program reads them, and launchd's has
                                                            # nobody to ask
MACHINE_ENV = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"      # in HKLM
MACHINE_GUID = r"SOFTWARE\Microsoft\Cryptography"        # in HKLM
WINDOWS = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"        # in HKLM
# gmail's card has its own steps for the genesis (6.1.5) and turning sync on (6.1.6), kakaotalk's for setup and the
# first capture
CARD_STEPS = {"gmail": {"5.5": "6.1.5", "5.6": "6.1.6"}, "kakaotalk": {"5.1": "6.5.1", "5.5": "6.5.4"}}
# The step ids `checkpoint mark` takes, as llm.md 5.0 lists them: the steps of sections 5 and 8, gmail's numbered
# steps, the other cards (6.2-6.6) and their numbered steps (6.<card>.<step>), and genesis_complete (5.5)
GATES = ("5.1", "5.2", "5.3", "5.4", "5.5", "genesis_complete", "5.6", "5.7", "5.8", "5.9", "5.10",
         "6.1.1", "6.1.2", "6.1.3", "6.1.4", "6.1.5", "6.1.6", "6.1.7",
         "6.2", "6.2.1", "6.2.2", "6.2.3", "6.3", "6.3.1", "6.3.2", "6.3.3", "6.4", "6.4.1", "6.4.2", "6.4.3", "6.4.4",
         "6.5.1", "6.5.2", "6.5.3", "6.5.4", "6.5.5", "6.5.6", "6.6", "6.6.1", "6.6.2", "6.6.3", "8")
ON_THIS_PC = ("5.8", "5.9", "5.10")         # gates of the scheduled task, which a new Windows does not have
FIELDS = ("rc", "head_seq", "total", "errors", "limited", "messages_written", "posts_written", "channels", "pages",
          "excluded", "unavailable", "differing_rows")
# What each app needs before its first collection (llm.md section 6): (key, kind, step, why).
# kind: file/dir (the config path must be there), value (the option set) or import (the module)
NEEDS = {
    "claudecode": [("cc_claude_dir", "dir", "6.6", "the Claude Code source folder is not set or not there: "
                    "run config defaults claudecode, then check cc_claude_dir")],
    "gmail": [("gm_imap_user", "value", "6.1.3", "gm_imap_user is empty: the Gmail address to archive"),
              ("gm_imap_password_file", "file", "6.1.3", "no app password file yet: the owner creates one and "
               "saves it through the token file handshake")],
    "mattermost": [("mm_url", "value", "6.4", "mm_url is empty: the owner gives the server's https:// address"),
                   ("mm_token_file", "file", "6.4", "no session token yet: the owner signs in (--login)")],
    "discord": [("dc_desktop_path", "dir", "6.2", "the Discord desktop cache folder is not set or not "
                 "there (the desktop app installed and signed in)")],
    "notion": [("nt_desktop_path", "file", "6.3", "Notion's desktop database is not set or not there "
                "(the desktop app installed, signed in and synced)")],
    "kakaotalk": [("sources.kakao_user_dir", "dir", "6.5.1", "KakaoTalk's user folder is not set or not there: the "
                   "owner installs KakaoTalk and signs in, then run config defaults kakaotalk"),
                  ("Crypto.Cipher.AES", "import", "6.5.2", "pycryptodome is not installed where SYSTEM finds it: "
                   "<PY> -s -m pip install pycryptodome"),
                  ("sources.keystore", "file", "6.5.2", "no keystore yet: setup kakaotalk --provision --scan "
                   "--restart-client, with the owner's yes (it restarts KakaoTalk)")],
}
KINDS = {key: kind for needs in NEEDS.values() for key, kind, _s, _w in needs if kind in ("file", "dir")}
WIKI_FOLDER = "\\llm-wiki\\"
# The owner's tasks of the wiki layer: name -> the llm.md step that registers it
WIKI_TASKS = {"hub-sync": "13.10", "images": "6.7", "morning-brief": "13.10", "schedule-refresh": "13.10",
              "wiki-ingest": "13.10", "wiki-ingest-dev": "13.10"}
WIKI_OPTIONAL = ("wiki-ingest-dev",)        # shown when registered, never missed
# What their scripts' exit codes mean (schedule.RESULTS says it of a capture); 75 is no fault, the next run goes on
WIKI_RESULTS = {"1": "error", "2": "refused", "75": "stopped on a limit or a lock"}
SETUPKIT = {"elevated": "install, check, start or remove the apps' tasks as administrator, behind one prompt",
            "protect": "repair the data folder's ACL", "tasks": "the owner's tasks of the wiki layer",
            "vault": "make a new wiki vault"}       # tools/setupkit.py
_INT = re.compile(r"-?(0|[1-9][0-9]*)")
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}(\.[A-Za-z_][A-Za-z0-9_]{0,39})?$")
# where an argparse message starts to repeat what was typed: at its first quote (%r) or after one of these prefixes
_QUOTES = re.compile(r"""(?:['"]|(?<=unrecognized arguments:)|(?<=ambiguous option:)|(?<=unexpected option string:)).*""",
                     re.S)


class Refused(Exception):
    """A usage or precondition refusal: exit 2."""


class Parser(argparse.ArgumentParser):
    """argparse whose refusal (exit 2) never quotes what was typed: a KEY, an app or a gate may be a value."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: refused: {_QUOTES.sub('', message).rstrip(' :')}\n")


def _out(text=""):
    print(mask(text))


def _err(text, who="bootstrap"):
    print(mask(f"{who}: {text}"), file=sys.stderr)


def guarded(body, who="bootstrap", interrupted="interrupted"):
    """body() -> its exit code. A Refused is exit 2, an interrupt or any other error exit 1, each one masked line on
    stderr: never a traceback, which would print unmasked paths."""
    try:
        return body()
    except Refused as e:
        _err(f"refused: {e}", who)
        return 2
    except KeyboardInterrupt:
        _err(interrupted, who)
        return 1
    except Exception as e:  # noqa: BLE001
        _err(f"error {type(e).__name__}: {e}", who)
        return 1


# ---------------------------------------------------------------------------------------------------- masking

_MASKS = None


def _roots():
    """[(path, label)] to mask, from what can be known: the core's settings when they load, else the process's own
    profile (a broken settings.py or core must not leave a path unmasked)."""
    homes = {Path.home()}
    for var in ("USERPROFILE", "HOME"):
        if os.environ.get(var):
            homes.add(Path(os.environ[var]))
    out = [(PROJECT, "<PROJECT>")]
    try:
        from rawlayer import conf  # noqa: PLC0415
        homes.add(Path(getattr(conf.settings(), "HOME_DIR", None) or conf.user_home()))
        from rawlayer.capture import paths  # noqa: PLC0415
        out.append((Path(paths.DATA_PARENT), "<DATA_PARENT>"))
    except BaseException:  # noqa: BLE001 -- whatever the core raises, mask with what is known
        pass
    return out + [(h, "<HOME>") for h in homes]


def _mask_table():
    global _MASKS
    if _MASKS is None:
        roots = _roots()
        pairs = []
        for p, label in roots:
            forms = {str(p), p.as_posix()}
            try:
                forms |= {str(p.resolve()), p.resolve().as_posix()}
            except OSError:
                pass
            for s in forms:
                if len(s) > 3:
                    pairs += [(s, label), (s.replace("\\", "\\\\"), label)]
        pairs.sort(key=lambda x: -len(x[0]))
        users = {p.name for p, label in roots if label == "<HOME>" and p.name}
        users |= {os.environ[v] for v in ("USERNAME", "USER") if os.environ.get(v)}
        _MASKS = (pairs, sorted(users, key=len, reverse=True))
    return _MASKS


def mask(text):
    """`text` with the data parent, the checkout, the profile folder and the user name masked. It never raises: when
    masking itself fails, the text is replaced as a whole."""
    if not isinstance(text, str):
        return text
    try:
        pairs, users = _mask_table()
        for s, label in pairs:
            text = re.sub(re.escape(s), lambda _m, label=label: label, text, flags=re.IGNORECASE)
        for user in users:
            text = re.sub(r"(?<=[\\/])" + re.escape(user) + r"(?![\w.-])", "<user>", text, flags=re.IGNORECASE)
        return text
    except BaseException:  # noqa: BLE001
        return "(output withheld: it could not be masked)"


def mask_obj(obj):
    if isinstance(obj, str):
        return mask(obj)
    if isinstance(obj, dict):
        return {mask_obj(k): mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------------------------------- helpers

def _run(argv, timeout=120, cwd=None, flags=0):
    """(rc, stdout, stderr) of a child process; rc None when it could not start or timed out."""
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, cwd=cwd or PROJECT, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1"), creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return None, "", ""
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def _python(*args):
    return [sys.executable, "-s", "-B", *args]


def _manage(*args):
    return _python(str(PROJECT / "manage.py"), *args)


def path_state(v, kind="any"):
    """unset | placeholder | invalid | relative | there | missing | wrong_kind -- of a path value (stat only)."""
    from rawlayer.commands.setup import is_placeholder  # noqa: PLC0415
    if v is None or v == "":
        return "unset"
    if not isinstance(v, str):
        return "invalid"
    if is_placeholder(v):
        return "placeholder"
    if not os.path.isabs(v):
        return "relative"
    if not os.path.exists(v):
        return "missing"
    if (kind == "file" and not os.path.isfile(v)) or (kind == "dir" and not os.path.isdir(v)):
        return "wrong_kind"
    return "there"


def in_scope_apps():
    from rawlayer import registry  # noqa: PLC0415
    return registry.discover()


def _check_app(app):
    apps = in_scope_apps()
    if app not in apps:
        raise Refused(f"no app of that name in this project (apps: {', '.join(apps)})")


STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime(STAMP)


def _of_windows(key, name):
    """A value in HKLM as a 64-bit program sees it, None when it cannot be read."""
    try:
        import winreg  # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return winreg.QueryValueEx(k, name)[0]
    except (ImportError, OSError):
        return None


def pc():
    """A short hash that names this installation of Windows (MachineGuid, new at each one), or None when it cannot be
    read: `checkpoint mark` records it, doctor gives it as machine.pc."""
    guid = _of_windows(MACHINE_GUID, "MachineGuid")
    return None if guid is None else hashlib.sha256(str(guid).encode("utf-8")).hexdigest()[:12]


def of_this_pc(mark):
    """Whether a checkpoint was marked on this installation of Windows: it names this one, or it is from before marks
    named any and not from before this Windows was installed. What Windows does not say counts for it."""
    if "pc" in mark:
        return pc() in (None, mark["pc"])
    since = _of_windows(WINDOWS, "InstallDate")
    installed = since and datetime.datetime.fromtimestamp(since, datetime.timezone.utc).strftime(STAMP)
    return not installed or mark.get("at", "") >= installed


# ---------------------------------------------------------------------------------------------------- machine

def _machine_path_has(name):
    """True when a folder of the machine PATH (what SYSTEM sees) holds `name`; None off Windows or unreadable."""
    if os.name != "nt":
        return None
    try:
        import winreg  # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MACHINE_ENV) as k:
            value = winreg.QueryValueEx(k, "Path")[0]
    except OSError:
        return None
    for d in os.path.expandvars(value).split(";"):
        if d.strip() and Path(d.strip(), name).is_file():
            return True
    return False


def _version(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(x) for x in m.groups() if x is not None) if m else None


def version_of(argv, timeout):
    """The version a program prints, as numbers, or None when it does not run. It shows no console window: the viewer
    asks too (wikiview/machine.py), and it may have no console to share."""
    rc, out, _ = _run(argv, timeout, flags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return _version(out) if rc == 0 else None


def git_state(path=None):
    """What doctor reports of the git on `path`, a PATH (default: this process's)."""
    exe = shutil.which("git", path=path)
    v = version_of([exe, "--version"], 30) if exe else None
    return {"found": v is not None, "version": ".".join(map(str, v)) if v else None,
            "machine_path": _machine_path_has("git.exe")}


def pwsh_state(path=None):
    """The same of PowerShell 7."""
    exe = shutil.which("pwsh", path=path)
    v = version_of([exe, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"],
                   60) if exe else None
    return {"found": v is not None, "version": ".".join(map(str, v)) if v else None,
            "ok": v is not None and v[:2] >= (7, 3)}


def locked(folder):
    """Whether the folder is there and this account may not list it, as the data folder after a new Windows or from
    another PC. Then what is in it looks as if it were not there, to os.path: a Path raises before Python 3.14."""
    try:
        os.scandir(folder).close()
    except OSError as e:
        return isinstance(e, PermissionError)
    return False


def machine():
    """The machine facts llm.md Phase 0 gates on, and the problems among them: [(step, text)]."""
    from rawlayer import conf, schedule  # noqa: PLC0415
    from rawlayer.capture import paths, precheck  # noqa: PLC0415
    problems = []
    m = {"pc": pc()}
    exe = sys.executable
    py = {"version": ".".join(map(str, sys.version_info[:3])), "executable": exe,
          "flags_ok": bool(sys.flags.no_user_site and sys.flags.dont_write_bytecode)}
    py["problem"] = schedule.python_problem(exe) if os.name == "nt" or MAC else None
    if sys.version_info < PYTHON:
        problems.append(("0.2", "Python 3.12 or newer is needed"))
    if py["problem"]:
        problems.append(("0.2", py["problem"]))
    m["python"] = py
    git = shutil.which("git")
    m["git"] = git_state()
    if not m["git"]["found"]:
        problems.append(("0.1", "git does not run: Apple's command line tools have it (xcode-select --install)" if MAC
                         else "git does not run: Git for Windows is needed"))
    elif m["git"]["machine_path"] is False:
        problems.append(("0.1", "git is not on the machine PATH, which the SYSTEM task uses"))
    # what is installed, not the agent's own shell: 0.1's two shell gates stay the agent's to run in it
    m["pwsh"] = None if MAC else pwsh_state()       # a Mac's own shell runs the commands
    if m["pwsh"] and not m["pwsh"]["ok"]:
        problems.append(("0.1", "PowerShell 7.3 or newer (pwsh) is not installed; the runbook's commands need it"))
    co = {}
    try:
        home = conf.user_home(PROJECT)
        co["under_profile"] = PROJECT.resolve().is_relative_to(Path(home).resolve()) and \
            (os.name != "nt" or conf.profile_sid(home) is not None)
    except Exception:  # noqa: BLE001
        co["under_profile"], home = False, Path.home()

    def work_tree(*trust):
        rc, out, _ = _run([git, *trust, "-C", str(PROJECT), "rev-parse", "--is-inside-work-tree"], timeout=30)
        return rc == 0 and out.strip() == "true"
    co["work_tree"] = bool(git) and work_tree()
    # git refuses the folder of another Windows account (after a new Windows, or a copy that kept the owner) wherever it
    # is not told to trust it; capture, its precheck and `check` tell it
    co["foreign"] = bool(git) and not co["work_tree"] and work_tree("-c", "safe.directory=*")
    if not co["under_profile"]:
        problems.append(("0.1", "the checkout is not under the owner's profile: " +
                         ("the data folder would not be found" if MAC else "every SYSTEM run would fail")))
    if MAC and any(PROJECT.resolve().is_relative_to(Path(home, name).resolve()) for name in PRIVATE_FOLDERS):
        problems.append(("0.1", "the checkout is in Desktop, Documents or Downloads: macOS keeps scheduled runs out of "
                                "these folders; move it, best right below the home folder"))
    if co["foreign"]:
        problems.append(("4", "the checkout belongs to another account of Windows: captures run, but git refuses to "
                              "update it until the owner lets it: git config --global --add safe.directory <PROJECT>"))
    elif not co["work_tree"]:
        problems.append(("4", "the checkout is not a git work tree (getting the code: clone it with git)"))
    m["checkout"] = co
    rc, out, err = _run(_manage("check"), timeout=300)
    lines = [ln for ln in (out + err).splitlines() if ln.startswith(("apps:", "check:"))]
    m["check"] = {"rc": rc, "lines": lines}
    if rc != 0:
        problems.append(("0.3", "manage.py check did not pass"))
    dp = Path(paths.DATA_PARENT)
    d = {"exists": dp.is_dir()}
    if d["exists"]:
        from rawlayer.commands.setup import acl_problem, search_problem  # noqa: PLC0415
        d["locked"] = locked(dp)
        try:
            d["acl"] = acl_problem(dp) or "ok"
        except Exception as e:  # noqa: BLE001
            d["acl"] = f"not checked (error {type(e).__name__})"
        try:
            d["search"] = search_problem(dp) or "ok"
        except Exception as e:  # noqa: BLE001
            d["search"] = f"not checked (error {type(e).__name__})"
        d["in_work_tree"] = None if d["locked"] else precheck.in_work_tree(dp)
        if d["locked"]:
            problems.append(("9", "data parent: this account may not read it, so no app in it is seen: "
                                  "tools/bootstrap.py protect, if the owner agrees"))
        elif d["acl"] != "ok":
            problems.append(("9", f"data parent ACL: {d['acl']}: tools/bootstrap.py protect, if the owner agrees"))
        if d["search"] != "ok":
            problems.append(("0.5", f"data parent: {d['search']}"))
        if d["in_work_tree"]:
            problems.append(("9", "the data parent is inside a git work tree"))
    m["data_parent"] = d
    m["elevated"] = schedule.elevated()
    return m, problems


# ---------------------------------------------------------------------------------------------------- one app

def read_checkpoints(data_root):
    try:
        d = json.loads((Path(data_root) / "reports" / CHECKPOINT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    gates = d.get("gates") if isinstance(d, dict) else None
    return gates if isinstance(gates, dict) else {}


def run_state(info):
    """What doctor reports of a registered task's last run (info: schedule.run_infos)."""
    from rawlayer import schedule  # noqa: PLC0415
    shown, ok = schedule.result_text(info["last_result"])
    try:
        code = int(info["last_result"]) & 0xFFFFFFFF
    except (TypeError, ValueError):
        code = None
    return {"state": info["state"], "last_run": info["last_run"], "last_result": shown, "result_ok": ok,
            "next_run": info["next_run"], "never_ran": code == 0x41303, "running": code == 0x41301}


def importable(module):
    """Whether this interpreter imports `module`; doctor's probes run with -s, as SYSTEM has no user site."""
    try:
        importlib.import_module(module)
    except (ImportError, OSError):          # OSError: pycryptodome without its native library
        return False
    return True


def probe(app):
    """What doctor reports of one app, from a process that selects only it (one process, one app)."""
    from rawlayer import registry, schedule  # noqa: PLC0415
    from rawlayer.capture import fsio, paths  # noqa: PLC0415
    from rawlayer.capture.config import Config, ConfigError  # noqa: PLC0415
    from rawlayer.registry import default_config  # noqa: PLC0415
    from rawlayer.commands.setup import is_placeholder, placeholders  # noqa: PLC0415
    reg = registry.select(app)
    a = reg.apps[0]
    out = {"app": app, "unsupported": registry.unsupported(app)}
    for module in (key for key, kind, _s, _w in NEEDS.get(app, ()) if kind == "import"):
        out["library"] = importable(module)
    task = {}
    try:
        s = schedule.task_settings(app)
    except Exception as e:  # noqa: BLE001
        s, task["error"] = None, type(e).__name__
    if s is not None:
        task["name"] = s.task
        if registry.unsupported(app):
            task["registered"] = False
        elif schedule._windows() or MAC:
            back, _e = schedule._definition(s.task)
            if back is not None:
                task["registered"] = True
                try:
                    d = schedule.definition_state(s, app, back)     # as `schedule status` compares it
                    task.update({k: d[k] for k in ("enabled", "definition", "differs") if k in d})
                except Exception as e:  # noqa: BLE001
                    task["definition"] = f"unreadable ({type(e).__name__})"
                info = schedule._run_info(s.task)
                if info:
                    task.update(run_state(info))
            else:
                task["registered"] = False if schedule.elevated() or MAC else "unknown"
    out["task"] = task
    path = default_config(app)
    c = out["config"] = {"exists": os.path.isfile(path)}
    if not c["exists"]:
        return out
    try:
        raw = fsio.read_json(path)
        if not isinstance(raw, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as e:
        c.update(readable=False, why=str(e) if isinstance(e, ValueError) else type(e).__name__)
        return out
    c["readable"] = True
    c["moved"] = moved(raw)
    c["placeholders"] = placeholders(raw)
    defaults = {op.key: op.default for op in a.options}
    sync_key = next((k for k in defaults if k.endswith("_sync")), None)
    c["sync_key"] = sync_key
    c["sync"] = raw.get(sync_key, defaults.get(sync_key)) is True if sync_key else None
    files = {}
    sources = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    for k in a.source_keys:
        files[f"sources.{k}"] = path_state(sources.get(k), KINDS.get(f"sources.{k}", "dir"))
    for k, default in defaults.items():
        if k.endswith(("_file", "_path", "_dir")):
            files[k] = path_state(raw.get(k, default), KINDS.get(k, "any"))
    if files.get("sources.keystore") == "there" and os.path.getsize(sources["keystore"]) <= len("{}"):
        files["sources.keystore"] = "empty"             # what a scan that found no key leaves
    c["files"] = files
    c["values_set"] = sorted(k for k, default in defaults.items()
                             if isinstance(raw.get(k, default), str) and raw.get(k, default) != ""
                             and not is_placeholder(raw.get(k, default)))
    data_root = raw.get("data_root")
    try:
        cfg = Config(path)
        c["valid"] = True
        c["task_problems"] = schedule.task_problems(cfg, reg.apps)
        data_root = str(cfg.data_root)
    except ConfigError as e:
        c.update(valid=False, refused=str(e))
    except Exception as e:  # noqa: BLE001
        c.update(valid=False, refused=f"error {type(e).__name__}")
    if isinstance(data_root, str) and os.path.isdir(data_root) and paths.inside(data_root, paths.DATA_PARENT):
        info = schedule.last_run(data_root)
        if info is None:
            out["log"] = None
        elif "error" in info:
            out["log"] = {"error": info["error"]}
        else:
            out["log"] = {"steps": [{"at": ln.split()[0], "step": step, "rc": rc} for ln, step, rc in info["steps"]],
                          "complete": info["complete"], "newer_started": info["newer_started"]}
        out["checkpoints"] = read_checkpoints(data_root)
    return out


def index_state(app):
    """Total and freshness of the app's index, through the search command (it takes no lock)."""
    rc, out, err = _run(_manage("search", app, "--since", "1970-01-01", "--mode", "timeline", "--limit", "1",
                                "--json"), timeout=300)
    if rc == 0:
        try:
            env = json.loads(out)
            ix = env.get("index") or {}
            return {"state": "stale" if ix.get("stale") else "ok", "total": env.get("total"),
                    "seq": ix.get("seq"), "ledger_seq": ix.get("ledger_seq"), "updated_at": env.get("updated_at")}
        except (ValueError, AttributeError):
            return {"state": "error", "why": "unreadable search output"}
    text = err.lower()
    if rc == 75:
        return {"state": "busy"}
    for needle, state in (("no " + app + " index yet", "missing"), ("built by another version", "outdated"),
                          ("cannot be read", "unreadable"), ("config file unreadable", "not_configured"),
                          ("data_root must be", "not_configured")):
        if needle in text:
            return {"state": state}
    return {"state": "error", "rc": rc, "why": (err.strip().splitlines() or ["no message"])[-1][:200]}


def next_step(app, p, idx):
    """(llm.md step, why) for one app's state: the first gate it has not passed, by the app card's own step where
    the card runs a section 5 step as one of its numbered steps (CARD_STEPS)."""
    step, why = _next_step(app, p, idx)
    return CARD_STEPS.get(app, {}).get(step, step), why


def _unmet(app, p, c):
    """(step, why) of the first of the app's NEEDS that is not met, or None."""
    for key, kind, step, why in NEEDS.get(app, ()):
        if kind == "value":
            met = key in c.get("values_set", ())
        elif kind == "import":
            met = p.get("library") is not False
        else:
            met = (c.get("files") or {}).get(key) in ("there", "empty")
        if not met:
            return step, why
    return None


def _next_step(app, p, idx):
    c = p.get("config") or {}
    if p.get("unsupported"):
        return "8", p["unsupported"] + "; what is in its ledger can be searched"
    if p.get("timeout"):
        return "9", (f"the probe did not finish in {PROBE_TIMEOUT} s (a schtasks or ACL query may hang): run "
                     f"doctor --app {app} again, then report it (rule 7)")
    if p.get("error"):
        return "9", f"the app does not load ({p['error']}): report it (rule 7)"
    if not c.get("exists"):
        return "5.1", f"no config yet: python -s -B manage.py setup {app}"
    if not c.get("readable"):
        return "9", "config.json is not a readable JSON object" + (f" ({c['why']})" if c.get("why") else "")
    if c.get("moved"):
        return "5.3", ("config.json came from another PC, user name or drive: config moved "
                       f"{app}, then config defaults {app}")
    unmet = _unmet(app, p, c)
    if unmet and app == "kakaotalk":        # Config refuses its sources until they are there, and does not say which
        return unmet
    if c.get("placeholders"):
        return "5.3", "fill in config.json: " + ", ".join(c["placeholders"])
    if not c.get("valid"):
        return "5.3", f"config refused ({c.get('refused')})"
    if unmet:
        return unmet
    cps = {g: e for g, e in (p.get("checkpoints") or {}).items() if g not in ON_THIS_PC or of_this_pc(e)}
    idx = idx or {}
    synced = c.get("sync_key") is not None          # it has a fetch step, which collects first and then in each run
    state = idx.get("state")
    if state in ("missing", "not_configured") or (state in ("ok", "stale") and not idx.get("total")):
        if idx.get("total") == 0 and (c.get("files") or {}).get("sources.keystore") == "empty":
            return "6.5.2", "the capture found nothing it can read, as the keystore holds no key: scan again (6.5.2)"
        return "5.5", "nothing captured yet: " + ("the bounded first collection" if synced else f"capture {app}")
    if state == "outdated":
        return "9", f"the index was built by another version: capture {app} --rebuild-index"
    if state == "unreadable":
        return "9", (f"the index cannot be read: if a run is in progress (the section 3 reader), wait and run doctor "
                     f"again; otherwise capture {app} (it rolls back an index left mid-update), and --rebuild-index "
                     "only if that does not help")
    if state == "error":
        return "9", f"search failed: {idx.get('why')}"
    if synced and not c.get("sync"):
        # 5.5 finishes genesis before 5.8, so a recorded 5.10 implies it (an app live before this tool)
        if "genesis_complete" not in cps and "5.10" not in cps:
            return "5.5", ('finish genesis with larger bounds until "limited": false, then '
                           f"`bootstrap.py checkpoint mark {app} genesis_complete`")
        return "5.6", f"turn on {c.get('sync_key')}"
    if c.get("task_problems"):
        return "5.6", "schedule install would refuse: " + "; ".join(c["task_problems"])
    task = p.get("task") or {}
    registered = task.get("registered")
    log = p.get("log") or {}
    steps = log.get("steps") or []
    if registered is False:
        return "5.7", "no scheduled task yet: preview it (5.7), then install, check and start it (5.8)"
    # task.log cannot tell the task's runs from manual ones (a manual capture and --capture write the same blocks): without
    # elevation only a recorded 5.10 says the task was installed and ran
    if registered == "unknown" and "5.10" not in cps:
        return "5.7", ("the task cannot be read without elevation and no 5.10 checkpoint of this Windows is recorded: "
                       "check it elevated (8 step 2, 7.2), then record 5.10; if it is missing, install it (5.7, 5.8)")
    if registered is True:
        if task.get("enabled") is False and MAC:
            return "5.7", ("launchd has not loaded the task (turned off in System Settings, Login Items, or by hand): "
                           "ask the owner; to resume it, install it again (5.7, 5.8 with --replace)")
        if task.get("enabled") is False:
            return "5.7", ("the task is disabled (paused by hand in Task Scheduler): ask the owner; to resume it, "
                           "install it again (5.7, 5.8 with --replace), which registers it enabled")
        if task.get("definition") != "current":
            differs = f": {', '.join(task['differs'])}" if task.get("differs") else ""
            return "5.7", (f"the registered task is not this app's current definition ({task.get('definition')}"
                           f"{differs}): install it again (5.7, 5.8 with --replace)")
        if "result_ok" not in task:
            return "9", "the task is registered but its run info cannot be read: an elevated status (8 step 2)"
        # launchd forgets a task's runs at each sign-in: there a recorded 5.10 says that it ran
        if task.get("never_ran") and not (MAC and "5.10" in cps):
            return "5.8", "the task is installed but has not run yet: start it (5.8 `run`), then 5.9 and 5.10"
        if task.get("running"):
            return "5.9", "a run is in progress: wait for its step=index line (5.9), then 5.10"
        if task.get("result_ok") is False:
            return "9", f"the task's last result is not ok: {task.get('last_result')}"
    if log.get("error"):
        return "9", f"task.log cannot be read ({log['error']})"
    if steps and (not log.get("complete") or log.get("newer_started")):
        return "9", ("the newest run has no step=index line: it is still running, or it was stopped (the time limit, "
                     "or by hand); read it with the section 3 reader (section 9: 'stopped (time limit, or by hand)')")
    bad = [s for s in steps if s["rc"] != 0]
    if bad:
        return "9", "the newest run's " + ", ".join(f"{s['step']} rc={s['rc']}" for s in bad)
    if registered is True and MAC and "5.10" not in cps:
        return "5.10", "the task ran: check and record it (5.10), for launchd forgets it at the next sign-in"
    if registered == "unknown":
        return "8", "live by its 5.10 checkpoint; the task was not read (not elevated): 8 step 2 checks it"
    if state == "stale":
        return "8", "live; the index is behind the ledger (the next run's index step catches up)"
    return "8", "live: the health routine (section 8) when asked"


def _probe_child(app):
    rc, out, err = _run(_python(str(Path(__file__).resolve()), "_probe", app), timeout=PROBE_TIMEOUT)
    if rc is None:
        return {"app": app, "error": "the probe did not finish", "timeout": True}
    if rc != 0:
        return {"app": app, "error": (err.strip().splitlines() or [f"probe rc={rc}"])[-1][:200]}
    try:
        return json.loads(out)
    except ValueError:
        return {"app": app, "error": "unreadable probe output"}


# ---------------------------------------------------------------------------------------------------- the wiki tasks

def wiki():
    """({task: what doctor reports of it}, the problems among them [(step, text)]) of WIKI_TASKS, from one query of
    their folder; (None, []) on a machine without the wiki vault."""
    from rawlayer import schedule  # noqa: PLC0415
    from rawlayer.capture import paths  # noqa: PLC0415
    if not os.path.isdir(Path(paths.DATA_PARENT, "second-brain")):
        return None, []
    infos, tasks, problems = schedule.run_infos(WIKI_FOLDER), {}, []
    for name, step in WIKI_TASKS.items():
        info = infos.get((WIKI_FOLDER + name).casefold())
        if info:
            t = tasks[name] = {"registered": True, **run_state(info)}
            code = info["last_result"]
            if code in WIKI_RESULTS:
                t.update(last_result=f"{code} ({WIKI_RESULTS[code]})", result_ok=code == "75")
            if not t["result_ok"]:
                problems.append((step, f"{WIKI_FOLDER}{name}: last result {t['last_result']}"))
        elif name not in WIKI_OPTIONAL:
            tasks[name] = {"registered": False}
            problems.append((step, f"{WIKI_FOLDER}{name}: not registered" +
                             ("" if MAC else ", or not readable from this prompt") +
                             (f": tools/bootstrap.py tasks install {name}" if step == "13.10" else "")))
    return tasks, problems


def doctor(a):
    apps = in_scope_apps()
    named = a.app or []
    for app in named:
        _check_app(app)
    todo = named or apps
    report = {"v": 1}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        fm = ex.submit(machine)
        fw = None if named else ex.submit(wiki)
        probes = {app: ex.submit(_probe_child, app) for app in todo}
        idxs = {app: ex.submit(index_state, app) for app in todo}
        m, problems = fm.result()
        report["machine"] = m
        results = {}
        for app in todo:
            p = probes[app].result()
            idx = idxs[app].result()
            step, why = next_step(app, p, idx)
            entry = dict(p, index=idx, next={"step": step, "why": why})
            entry.pop("app", None)
            results[app] = entry
        tasks, wiki_problems = fw.result() if fw else (None, [])
    report["apps"] = results
    if tasks is not None:
        report["wiki"] = tasks
    attention = [f"machine {step}: {text}" for step, text in problems]
    for app, r in results.items():
        # an app that could not be probed counts whether or not it has a config
        configured = r.get("error") or (r.get("config") or {}).get("exists")
        if r["next"]["step"] != "8" and (configured or app in named):
            attention.append(f"{app} {r['next']['step']}: {r['next']['why']}")
    attention += [f"wiki {step}: {text}" for step, text in wiki_problems]
    report["attention"] = attention
    rc = 3 if attention else 0
    report["rc"] = rc
    if a.json:
        _out(json.dumps(mask_obj(report), ensure_ascii=False, indent=1))
    else:
        _print_doctor(report)
    return rc


def _print_wiki(tasks):
    _out(f"doctor: wiki  the owner's tasks under {WIKI_FOLDER}")
    for name, t in tasks.items():
        said = "not registered" + ("" if MAC else ", or not readable from this prompt")
        if t["registered"]:
            said = (f"registered ({t['state']}); last result {t['last_result']}; last run "
                    f"{'never' if t['never_ran'] else t['last_run']}")
        _out(f"  {name:<16}  {said}")


def _print_doctor(r):
    m = r["machine"]
    py, git, pw, co, dp = m["python"], m["git"], m["pwsh"], m["checkout"], m["data_parent"]
    _out("doctor: machine")
    _out(f"  python {py['version']}{'' if not py['problem'] else ' -- ' + py['problem']}; "
         f"<PY> candidate: {py['executable']}{'' if py['flags_ok'] else ' (run this tool with -s -B)'}")
    on_path = f"; machine PATH: { {True: 'yes', False: 'NO', None: 'unknown'}[git['machine_path']] }"
    _out(f"  git: {'ok ' + (git['version'] or '') if git['found'] else 'NOT FOUND'}{'' if MAC else on_path}")
    if pw:
        _out(f"  pwsh: {pw['version'] or 'NOT FOUND'}{'' if pw['ok'] else ' (7.3 or newer needed)'}")
    _out(f"  checkout: {'under the profile' if co['under_profile'] else 'NOT under the profile'}, "
         f"{'git work tree' if co['work_tree'] else 'of ANOTHER ACCOUNT' if co['foreign'] else 'NOT a git work tree'}")
    _out(f"  manage.py check: rc={m['check']['rc']}  " + " | ".join(m["check"]["lines"]))
    if dp["exists"]:
        _out(f"  data parent: there{', but this account may NOT READ it' if dp['locked'] else ''}; ACL {dp['acl']}; "
             f"{'Spotlight' if MAC else 'Windows Search'} {dp['search']}"
             f"{'; INSIDE a git work tree' if dp['in_work_tree'] else ''}")
    else:
        _out("  data parent: not created yet (manage.py setup <app> creates it)")
    if not MAC:
        _out(f"  elevated: {'yes' if m['elevated'] else 'no'}")
    for app, e in r["apps"].items():
        _out(f"doctor: {app}  next {e['next']['step']}: {e['next']['why']}")
        if e.get("error"):
            continue
        c = e.get("config") or {}
        if not c.get("exists"):
            continue
        if c.get("readable"):
            sync = "" if c.get("sync_key") is None else f"; {c['sync_key']} {'on' if c.get('sync') else 'off'}"
            state = "ok" if c.get("valid") else f"refused ({c.get('refused')})"
            _out(f"  config: {state}{sync}")
            missing = [k for k, v in (c.get("files") or {}).items() if v not in ("there", "unset")]
            if missing:
                _out("  paths not there: " + ", ".join(f"{k} ({(c['files'][k])})" for k in missing))
            for p in c.get("task_problems") or []:
                _out(f"  schedule install would refuse: {p}")
        ix = e.get("index") or {}
        extra = "" if ix.get("total") is None else f" total={ix['total']} seq={ix.get('seq')}/{ix.get('ledger_seq')}"
        _out(f"  index: {ix.get('state')}{extra}")
        t = e.get("task") or {}
        if t:
            reg = {True: "registered", False: "NOT registered", "unknown": "registration unknown (not elevated)"}.get(
                t.get("registered"), "unknown")
            if t.get("registered") is True:
                reg += f" ({'enabled' if t.get('enabled') else 'DISABLED'}; definition {t.get('definition')})"
            res = f"; last result {t['last_result']}; next run {t.get('next_run')}" if t.get("last_result") else ""
            _out(f"  task {t.get('name')}: {reg}{res}")
        log = e.get("log")
        if log and log.get("steps"):
            steps = ", ".join(f"{s['step']} rc={s['rc']}" for s in log["steps"])
            _out(f"  task.log newest run with steps ({log['steps'][-1]['at']}): {steps}"
                 f"{'' if log['complete'] else ' (no step=index: running or stopped)'}"
                 f"{'; a newer run has started and finished no step yet' if log.get('newer_started') else ''}")
        if e.get("checkpoints"):
            _out("  checkpoints: " + ", ".join(sorted(e["checkpoints"])))
    if "wiki" in r:
        _print_wiki(r["wiki"])
    if r["attention"]:
        _out(f"doctor: {len(r['attention'])} item(s) need attention")
        for t in r["attention"]:
            _out(f"  - {t}")
    else:
        _out("doctor: ok")


# ---------------------------------------------------------------------------------------------------- config

def parse_value(raw, string=False):
    """llm.md 5.3's rule: true/false/null, a plain integer, or a value starting with [ or { is JSON."""
    if string:
        return raw
    if raw in ("true", "false", "null") or raw[:1] in ("[", "{") or _INT.fullmatch(raw):
        try:
            return json.loads(raw)
        except ValueError:
            raise Refused("a value starting with [ or { must be valid JSON (--string keeps it as text)") from None
    return raw


def _app_config(app):
    """(the selected app's App row, config path, config dict)."""
    from rawlayer import registry  # noqa: PLC0415
    from rawlayer.capture import fsio  # noqa: PLC0415
    from rawlayer.registry import default_config  # noqa: PLC0415
    _check_app(app)
    a = registry.select(app).apps[0]
    path = default_config(app)
    if not path.is_file():
        raise Refused(f"{app} has no config.json yet: python -s -B manage.py setup {app}")
    try:
        cfg = fsio.read_json(path)
    except (OSError, ValueError) as e:
        where = f" ({e})" if isinstance(e, ValueError) else ""
        raise Refused(f"config.json is not readable JSON{where}: set the keys again with `config set` after fixing "
                      "it, or ask the owner") from None
    if not isinstance(cfg, dict):
        raise Refused("config.json is not a JSON object")
    return a, path, cfg


def write_config(path, cfg, accept=None):
    """setup's format (json.dumps(indent=2) + newline through write_text, .part then replace); the file it
    replaces is kept as config.json.prev. `accept(part)` sees the new file before it replaces the old one and
    raises Refused to keep the old one. False when nothing changed."""
    text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    old = path.read_bytes() if path.is_file() else None
    # compared as JSON text, not with ==, which takes true for 1 and 1 for 1.0 (a refused type could not be fixed)
    if old is not None and json.dumps(json.loads(old.decode("utf-8-sig")), sort_keys=True) == json.dumps(cfg,
                                                                                                     sort_keys=True):
        return False
    tmp = path.with_name("config.json.part")
    tmp.write_text(text, encoding="utf-8")
    try:
        if accept is not None:
            accept(tmp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if old is not None:
        path.with_name("config.json.prev").write_bytes(old)
    tmp.replace(path)
    return True


def _keeps_accepted(path):
    """An `accept` for write_config: a config Config accepts is never replaced by one it refuses."""
    from rawlayer.capture.config import Config, ConfigError  # noqa: PLC0415
    try:
        Config(path)
    except ConfigError:
        return None                         # not accepted yet (being filled in): any step forward is written

    def accept(part):
        try:
            Config(part)
        except ConfigError as e:
            raise Refused(f"the change would make the config refused ({e}); config.json is unchanged") from None
    return accept


def _validate(a, path, cfg):
    """Prints the placeholders left, Config refused or not, and what schedule install would refuse; returns rc."""
    from rawlayer import schedule  # noqa: PLC0415
    from rawlayer.capture.config import Config, ConfigError  # noqa: PLC0415
    from rawlayer.commands.setup import placeholders  # noqa: PLC0415
    lines, rc = [], 0
    left = placeholders(cfg)
    if left:
        rc = 3
        lines.append("fill in: " + ", ".join(left))
    try:
        c = Config(path)
    except ConfigError as e:
        rc = 3
        lines.append(f"config refused ({e})")
    else:
        lines.append("config ok")
        lines += [f"schedule install would refuse: {p}" for p in schedule.task_problems(c, [a])]
    for ln in lines:
        _out(f"config: {a.label}: {ln}")
    return rc


def _allowed(a, key, force):
    # an unknown KEY is never echoed: it may be a value typed in the wrong place (a host name, a pattern)
    if not _KEY.fullmatch(key):
        raise Refused("a KEY of the KEY VALUE pairs is not a config key")
    if key.startswith("sources."):
        if key[len("sources."):] not in a.source_keys:
            raise Refused(f"not a source key: {a.label} reads sources." + ", sources.".join(a.source_keys))
        return None
    if key in CORE_KEYS:
        if not force:
            raise Refused(f"{key} is set by setup; changing it needs --force (llm.md rule 10)")
        return None
    for op in a.options:
        if op.key == key:
            return op
    raise Refused(f"a KEY is not one of {a.label}'s options ({', '.join(op.key for op in a.options)})")


def _set(cfg, key, value):
    if key.startswith("sources."):
        if not isinstance(cfg.get("sources"), dict):
            cfg["sources"] = {}
        cfg["sources"][key[len("sources."):]] = value
    else:
        cfg[key] = value


def _kind(v):
    return {bool: "boolean", int: "integer", str: "string", list: "list", dict: "object", type(None): "null"}.get(
        type(v), type(v).__name__)


def moved(cfg):
    """True when the config came here with the data from another PC, user name or drive: its data root is no folder of
    this PC's data parent. (A data root elsewhere inside the data parent is one the owner chose.)"""
    from rawlayer.capture import paths  # noqa: PLC0415
    root = cfg.get("data_root")
    return isinstance(root, str) and os.path.isabs(root) and not (os.path.isdir(root) and
                                                                  paths.inside(root, paths.DATA_PARENT))


def config_moved(a_):
    """`config moved <app>`: a path in the old data root becomes the same path in this one, and one elsewhere in the old
    home (the folder that held the old data parent) the same path in this home when it is there, else unset (""). A
    path outside the old home stays, and so do the lists, which hold names and patterns."""
    from rawlayer.capture import paths  # noqa: PLC0415
    a, path, cfg = _app_config(a_.app)
    if not moved(cfg):
        raise Refused(f"{a.label}'s config.json is of this PC: nothing moved")
    parent, old = Path(paths.DATA_PARENT), cfg["data_root"]
    home = next((p.parent for p in Path(os.path.abspath(old)).parents if p.name.casefold() == parent.name.casefold()),
                None)

    def here(value):
        if not isinstance(value, str) or not os.path.isabs(value):
            return value
        for was, now, sure in ((old, path.parent, True), (home, parent.parent, False)):
            if was is not None and _inside(value, was):
                new = os.path.normpath(os.path.join(now, os.path.relpath(value, was)))
                return new if sure or os.path.exists(new) else ""
        return value

    said = []
    for prefix, part in (("", cfg), ("sources.", cfg.get("sources"))):
        for key, value in part.items() if isinstance(part, dict) else ():
            part[key] = here(value)
            if part[key] != value:
                said.append(f"{prefix}{key} " + ("moved" if part[key] else "unset: it is not on this PC"))
    write_config(path, cfg, _keeps_accepted(path))
    for ln in said:
        _out(f"config: {a.label} {ln}")
    return _validate(a, path, cfg)


def config_set(a_):
    from rawlayer.commands.setup import is_placeholder  # noqa: PLC0415
    a, path, cfg = _app_config(a_.app)
    if a_.pairs == ["-"]:
        # bytes decoded as UTF-8: a pipe would otherwise be read in the ANSI code page and garble Korean values
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode("utf-8")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise Refused("stdin is not UTF-8: pipe it from pwsh 7, or write non-ASCII characters as \\uXXXX "
                          "escapes") from None
        try:
            given = json.loads(text)
        except ValueError:
            raise Refused("stdin is not a JSON object") from None
        if not isinstance(given, dict) or not given:
            raise Refused("stdin is not a JSON object of {key: value}")
        pairs = list(given.items())
    else:
        if not a_.pairs or len(a_.pairs) % 2:
            raise Refused("give KEY VALUE pairs (or - and a JSON object on stdin)")
        pairs = [(a_.pairs[i], parse_value(a_.pairs[i + 1], a_.string)) for i in range(0, len(a_.pairs), 2)]
    for key, value in pairs:
        op = _allowed(a, key, a_.force)
        if is_placeholder(value) or (isinstance(value, list) and any(is_placeholder(x) for x in value)):
            raise Refused(f"{key}: the value still holds a <...> placeholder: substitute it")
        if key.startswith("sources.") and path_state(value, KINDS.get(key, "dir")) != "there":
            what = "file" if KINDS.get(key) == "file" else "folder"
            raise Refused(f"{key}: a source is the absolute path of an existing {what}")
        if op is not None:
            try:
                op.check(value)
            except (ValueError, TypeError):
                raise Refused(f"{key}: {a.label} refuses this value ({_kind(value)})") from None
    for key, value in pairs:
        _set(cfg, key, value)
    changed = write_config(path, cfg, _keeps_accepted(path))
    for key, value in pairs:
        _out(f"config: {a.label} {key} {'set' if changed else 'unchanged'} ({_kind(value)})")
    return _validate(a, path, cfg)


def config_defaults(a_):
    a, path, cfg = _app_config(a_.app)
    before = json.dumps(cfg, sort_keys=True)
    a.setup_defaults(cfg, lambda msg: _out(f"config: {a.label} {msg}"))
    changed = json.dumps(cfg, sort_keys=True) != before and write_config(path, cfg, _keeps_accepted(path))
    if not changed:
        _out(f"config: {a.label}: nothing to fill")
    return _validate(a, path, cfg)


MISSING = object()          # a key the config does not hold (a key holding null is not missing)


def describe_value(v, data_root, key="", option=False):
    """What `config get` prints for a value: its state, never the value itself (a path, an organisation's value or
    a credential), except booleans and integers. `option`: an app option,
    whose default applies only when the key is missing."""
    from rawlayer.commands.setup import is_placeholder  # noqa: PLC0415
    if v is MISSING:
        return "missing (the app's default applies)" if option else "missing"
    if v is None:
        return "null (checked as given, not as the default: remove the key or set a value)" if option else "null"
    if isinstance(v, bool) or isinstance(v, int):
        return json.dumps(v)
    if isinstance(v, list):
        return f"list of {len(v)}" + (" (placeholder)" if any(is_placeholder(x) for x in v) else "")
    if isinstance(v, dict):
        return f"object of {len(v)} key(s)"
    if not isinstance(v, str):
        return _kind(v)
    if v == "":
        return "empty"
    if is_placeholder(v):
        return "placeholder"
    if os.path.isabs(v):
        if key == "data_root":
            where = "the data root"
        elif isinstance(data_root, str) and _inside(v, data_root):
            where = "path in the data root"
        else:
            where = "path outside the data root"
        return f"{where}, {'there' if os.path.exists(v) else 'missing'}"
    return "set"


def _inside(path, parent):
    p = os.path.normcase(os.path.abspath(path)).rstrip("\\/")
    q = os.path.normcase(os.path.abspath(parent)).rstrip("\\/")
    return p == q or p.startswith(q + os.sep)


def config_get(a_):
    a, path, cfg = _app_config(a_.app)
    data_root = cfg.get("data_root")
    rows = {k: describe_value(cfg.get(k, MISSING), data_root, k) for k in CORE_KEYS}
    sources = cfg.get("sources") if isinstance(cfg.get("sources"), dict) else {}
    rows.update({f"sources.{k}": describe_value(sources.get(k, MISSING), data_root) for k in a.source_keys})
    rows.update({op.key: describe_value(cfg.get(op.key, MISSING), data_root, op.key, option=True)
                 for op in a.options})
    _out(f"config: {a.label}")
    width = max(len(k) for k in rows)
    for k, v in rows.items():
        _out(f"  {k:<{width}}  {v}")
    return _validate(a, path, cfg)


# ---------------------------------------------------------------------------------------------------- checkpoint

def _data_root(app):
    from rawlayer.capture import fsio, paths  # noqa: PLC0415
    from rawlayer.registry import default_config  # noqa: PLC0415
    _check_app(app)
    try:
        d = fsio.read_json(default_config(app)).get("data_root")
    except (OSError, ValueError, AttributeError):
        raise Refused(f"{app} has no readable config.json yet: python -s -B manage.py setup {app}") from None
    if not isinstance(d, str) or not os.path.isabs(d) or not os.path.isdir(d) or \
            not paths.inside(d, paths.DATA_PARENT):
        raise Refused(f"{app}'s data_root is not an existing folder inside the data parent")
    return Path(d)


def _field(text):
    name, sep, raw = text.partition("=")
    if not sep or name not in FIELDS:
        raise Refused(f"--field NAME=VALUE with NAME one of: {', '.join(FIELDS)}")
    if raw in ("true", "false"):
        return name, raw == "true"
    if _INT.fullmatch(raw):
        return name, int(raw)
    raise Refused(f"--field {name}: an integer, true or false")


def checkpoint(a_):
    root = _data_root(a_.app)
    f = root / "reports" / CHECKPOINT
    gates = read_checkpoints(root)
    if a_.action == "show":
        if not gates:
            _out(f"checkpoint: {a_.app}: none")
        for g in sorted(gates, key=lambda g: GATES.index(g) if g in GATES else len(GATES)):
            fields = " ".join(f"{k}={json.dumps(v)}" for k, v in sorted(gates[g].items()) if k != "at")
            _out(f"checkpoint: {a_.app} {g} at {gates[g].get('at')} {fields}".rstrip())
        return 0
    if a_.action == "mark":
        if a_.gate not in GATES:
            raise Refused(f"not a gate: one of {', '.join(GATES)}")
        entry = {"at": _now()}
        if this := pc():
            entry["pc"] = this
        entry.update(dict(_field(x) for x in a_.field or []))
        gates[a_.gate] = entry
    else:
        if a_.gate is None:
            gates = {}
        elif a_.gate in gates:
            del gates[a_.gate]
        else:
            raise Refused(f"no checkpoint of that gate for {a_.app}")
    f.parent.mkdir(exist_ok=True)
    tmp = f.with_name(CHECKPOINT + ".part")
    tmp.write_text(json.dumps({"v": 1, "app": a_.app, "gates": gates}, indent=1) + "\n", encoding="utf-8")
    tmp.replace(f)
    _out(f"checkpoint: {a_.app} {'marked ' + a_.gate if a_.action == 'mark' else 'cleared ' + (a_.gate or 'all')}")
    return 0


# ---------------------------------------------------------------------------------------------------- main

def parser():
    ap = Parser(prog="tools/bootstrap.py", description=__doc__.split("\n\n")[0],
                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("doctor", help="the state of the machine, the apps and the wiki tasks, and each app's next "
                                      "llm.md step")
    p.add_argument("--app", action="append", help="check only this app (repeatable)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("config", help="read or change an app's config.json (never printing its values)")
    cs = p.add_subparsers(dest="action", required=True)
    g = cs.add_parser("get", help="whether each key is set, missing or still a placeholder, and what is refused")
    g.add_argument("app")
    s = cs.add_parser("set", help="set KEY VALUE pairs, or with - a JSON object from stdin; the old config stays as "
                                      "config.json.prev")
    s.add_argument("app")
    s.add_argument("pairs", nargs="*", metavar="KEY VALUE")
    s.add_argument("--string", action="store_true", help="every VALUE is a string")
    s.add_argument("--force", action="store_true", help="allow v, impl and data_root")
    d = cs.add_parser("defaults", help="fill the keys that are unset with what the app finds on this PC")
    d.add_argument("app")
    m = cs.add_parser("moved", help="point a config.json that came from another PC, user name or drive at this one")
    m.add_argument("app")
    p = sub.add_parser("checkpoint", help="the llm.md gates an app has passed")
    p.add_argument("action", choices=("show", "mark", "clear"))
    p.add_argument("app")
    p.add_argument("gate", nargs="?")
    p.add_argument("--field", action="append", metavar="NAME=VALUE")
    p = sub.add_parser("_probe")
    p.add_argument("app")
    sub.add_parser("agents", help="the agent integration (tools/agentkit.py)", add_help=False)
    for name, text in SETUPKIT.items():
        sub.add_parser(name, help=text, add_help=False)
    return ap


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    if argv[:1] == ["agents"]:
        from tools import agentkit  # noqa: PLC0415
        return agentkit.main(argv[1:])
    if argv[:1] and (argv[0] in SETUPKIT or argv[0] == "_elevated"):
        from tools import setupkit  # noqa: PLC0415
        return setupkit.main(argv)
    a = parser().parse_args(argv)
    return guarded(lambda: _dispatch(a))


def _dispatch(a):
    if a.command == "doctor":
        return doctor(a)
    if a.command == "_probe":
        _check_app(a.app)
        print(json.dumps(probe(a.app), ensure_ascii=False))
        return 0
    if a.command == "config":
        return {"get": config_get, "set": config_set, "defaults": config_defaults, "moved": config_moved}[a.action](a)
    if a.command == "checkpoint":
        if a.action == "mark" and not a.gate:
            raise Refused("mark needs a GATE")
        return checkpoint(a)
    return 2


if __name__ == "__main__":
    sys.exit(main())
