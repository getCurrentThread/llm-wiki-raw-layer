"""What every engine of the ingest and digest runners shares: the job it gets, the result it gives, the ways a call can
end, and the environment a CLI is started with. The engines: engine_cli.py, engine_api.py; the owner's choice of them:
engines.py."""
import os
import pathlib
from dataclasses import dataclass, field

from vault_tools import Scope

# How a call can end, and whether that stops the run with the call's files left as they were. The others are the
# batch's own fault: they cost its files a try.
ENDS = {
    "ok": False,
    "limit": True,       # the plan's usage limit, or too many requests
    "setup": True,       # the CLI is not installed, or the account or service does not have the model
    "signin": True,      # the CLI is signed out, or its sign-in ended
    "key": True,         # the API refused the key
    "billing": True,     # no credit, or a spend limit of the account
    "overload": True,    # the service has no room or an error of its own
    "network": True,     # the service was not reached
    "cap": True,         # the run's own cost cap (API engines)
    "unsafe": True,      # the CLI did not keep to the tools it was given: nothing more is sent to it
    "costly": False,     # this call alone needs more than the cap of a whole run: each run would pay for it anew
    "timeout": False,
    "error": False,
}

# A CLI gets these variables only. The rest may hold an API key, which the CLIs prefer to their sign-in: the owner would
# pay for what the plan covers.
KEEP = frozenset((
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS",
    # a Mac's: the sign-in is in the keychain of USER
    *(() if os.name == "nt" else ("HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE"))))


@dataclass(frozen=True)
class Job:
    """One call: `text` is its prompt, `rules` the text of the skill, `scope` what it may touch in `vault`."""
    vault: pathlib.Path
    text: str = field(repr=False)
    rules: str
    scope: Scope
    model: str
    timeout: float
    key: str = field(default="", repr=False)    # an API engine's
    left_usd: float = 0.0     # what an API engine may still spend in this run
    draft: bool = False       # no tools, JSON input on stdin


@dataclass(frozen=True)
class Result:
    """How a call ended. `text` is the model's last answer or, when it failed, why: without a key or a part of one."""
    end: str
    text: str = ""
    engine: str = ""
    model: str = ""                  # as the service named it
    cost_usd: float | None = None    # spent, or for a plan what the API would have cost; None when it is not known
    turns: int | None = None
    denials: int = 0                 # tool calls that were refused
    rc: int | None = None            # of a CLI
    tokens: dict | None = None       # all requests including repeated history, None if unavailable

    @property
    def outcome(self):
        """"ok", "stop" (the files stay as they were) or "error" (the batch's files failed)."""
        return "ok" if self.end == "ok" else "stop" if ENDS[self.end] else "error"


def child_env():
    return {k: v for k, v in os.environ.items() if k.upper() in KEEP}


def token_counts(new, cached, written, output):
    """Disjoint input categories. Reasoning is already in output."""
    if any(type(x) is not int or x < 0 for x in (new, cached, written, output)):
        return None
    return dict(new=new, cached=cached, written=written, output=output, total=new + cached + written + output)
