# -*- coding: utf-8 -*-
"""The search over the captured messages: `manage.py search <app>` in every app at once, a process each, joined as
`search all` joins them.

Each process is told the viewer's data folder and the app's config in it, so a toy folder never answers with the
owner's messages. What the browser sends must have a form of PARAMS before one starts, and the query goes as the value
of --query in a single argument, as the sender does, so that none of it is read as an option."""
import os
import re
import subprocess
import threading
import unicodedata

from rawlayer import registry
from rawlayer.commands.search import PLACE_KEYS, ask, each, merge, searched
from rawlayer.core import search as core
from rawlayer.search import fts
from tools import bootstrap

from . import setup
from .find import MARK

SECONDS = 20                # for an app's answer; the app itself waits up to 15 for an index that is being written
MAX_QUERY = 1000            # characters, also of a sender; a command line holds 32,767
MAX_TEXT = 20_000           # characters of a message that are sent
SHORT = 300                 # characters of a long message while it is folded, and of a message around a hit
FOLDED = (400, 8)           # a message with more characters or line breaks than this is long
DAY = "(?:[0-9]{4}-[0-9]{2}-[0-9]{2})?"
PARAMS = {"sort": ("rank", "rank|newest", "rank or newest"), "limit": ("20", "[1-9][0-9]?|1[0-9][0-9]|200", "1 to 200"),
          "context": ("0", "[0-9]", "0 to 9"), "since": ("", DAY, "YYYY-MM-DD"), "until": ("", DAY, "YYYY-MM-DD")}
UNMARK = dict.fromkeys(map(ord, MARK))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)      # the server may be a program without a console


def apps(site, _query, _body):
    if bootstrap.locked(site.data):         # every app looks as if it had never collected anything then
        return 409, {"error": "locked", "message": setup.FOLDER["locked"]}
    return 200, {"apps": [{"name": app, "ready": _ready(site, app)} for app in registry.discover()]}


def messages(site, query, _body):
    """GET /api/messages?q=&sender=&since=&until=, one of them at least; without words the newest are first. The rows
    hold find.MARK around the words found. An app that could only match some of the words gives its rows
    when no app matched all of them, as `search wiki` does with the vaults."""
    try:
        words, marks = _words(query.get("q", ""))
        given = _params(query)
        sender = _line(query.get("sender", ""))
        if not (words or sender or given["since"] or given["until"]):
            raise core.usage("give words, a sender or a date")
        asked = _apps(query.get("app", ""))
    except core.Fail as e:
        return 400, {"error": "query", "message": e.args[1]}
    if not words:
        given["sort"] = "newest"
    argv = ["--json", "--width", str(SHORT), "--max-text", "0",
            *(f"--{name}={value}" for name, value in {"query": words, "sender": sender, **given}.items() if value)]
    search = Search()

    def one(app):
        config = _root(site, app) / "config.json"
        try:
            return ask(app, ["--config", str(config), "--data", str(site.data.absolute()), *argv], search.run)
        except subprocess.TimeoutExpired:
            return {"error": "timeout", "message": f"no answer in {SECONDS} s"}
        except OSError as e:
            return {"error": "error", "message": type(e).__name__}
    envs = each([app for app in asked if _ready(site, app)], one)
    if search.ended:            # no error: the browser would write one into its console at every pause in the typing
        return 200, {"ended": True, "total": 0, "relaxed": False, "rows": [], "apps": {}}
    if any(env.get("total") and not env.get("relaxed") for env in envs.values()):
        envs = {app: {**env, "total": 0, "rows": [], "relaxed": False} if env.get("relaxed") else env
                for app, env in envs.items()}
    found = merge(envs, int(given["limit"]), given["sort"], max_text=MAX_TEXT)
    return 200, {"total": found["total"], "relaxed": any(env.get("relaxed") for env in envs.values()),
                 "rows": [_row(row, marks) for row in found["rows"]],
                 "apps": {app: _state(env) for app, env in envs.items()}}


class Search:
    """The processes of one search. It ends those of the search before it: the screen asks again while the owner types,
    and nobody reads the answer to half a word."""
    lock = threading.Lock()
    newest = None

    def __init__(self):
        self.children, self.ended = [], False
        with Search.lock:
            before, Search.newest = Search.newest, self
            if before:
                before.ended = True
                for child in before.children:
                    child.kill()

    def run(self, cmd, **options):
        """subprocess.run for `ask`, within SECONDS."""
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, **options) as child:
            with Search.lock:
                self.children.append(child)
                if self.ended:
                    child.kill()
            try:
                out, _err = child.communicate(timeout=SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise
        return subprocess.CompletedProcess(cmd, child.returncode, out)


# ---------- what the browser sent

def _words(query):
    """(the query for the apps, its marks). The language refuses a query of an excluded word alone, so there "-word"
    can only be meant as text: it is quoted."""
    query = re.sub(r'^-[^\s"“”＂]+$', r'"\g<0>"', _line(query))
    return query, core.compile_query(query)[0].marks if query else ()


def _line(text):
    if len(text) > MAX_QUERY or "\0" in text:
        raise core.usage(f"a text to search for has at most {MAX_QUERY} characters")
    return text.strip()


def _params(query):
    given = {}
    for name, (default, form, words) in PARAMS.items():
        given[name] = query.get(name) or default
        if not re.fullmatch(form, given[name]):
            raise core.usage(f"{name} must be {words}")
    for name in ("since", "until"):
        if given[name]:
            core.parse_when(given[name], 0)     # refuses the 31st of February
    return given


def _apps(name):
    every = registry.discover()
    if name and name not in every:
        raise core.usage("app must be one of " + ", ".join(every))
    return [name] if name else every


def _root(site, app):
    return site.data.absolute() / "raw" / app


def _ready(site, app):
    return os.path.isfile(_root(site, app) / "index" / f"{app}.sqlite")


# ---------- what the apps answered

def _state(env):
    if "error" in env:
        return {"error": env["error"], "message": env["message"]}
    return {"total": env["total"], **({"stale": True} if env["index"]["stale"] else {})}


def _row(row, marks):
    """A row as the screen shows it, whatever the app calls its fields. snippet: the part of a long text to show while
    it is folded."""
    text = _text(row)
    place = filter(None, (row.get("guild") or row.get("team"), next((row[k] for k in PLACE_KEYS if row.get(k)), "")))
    shown = {"app": row["app"], "date": row.get("date", ""), "place": _marked(_clean(" › ".join(place)), marks),
             "sender": _marked(_sender(row), marks), "text": _marked(text, marks)}
    if len(text) > FOLDED[0] or text.count("\n") > FOLDED[1]:
        shown["snippet"] = fts.highlight(text, marks, SHORT, MARK)
    if row.get("cut"):
        shown["cut"] = True
    if "context" in row:
        shown["context"] = [{"hit": True} if near.get("hit") else {
            "date": near.get("date", ""), "sender": _sender(near),
            "text": fts.highlight(_text(near), marks, SHORT, MARK)} for near in row["context"]]
    return shown


def _sender(row):
    return _clean(row.get("sender") or row.get("role") or "")


def _text(row):
    """What the search read of a message, without the subject and the sender a mail's begins with: they have a place of
    their own."""
    return _clean(searched(row).removeprefix(f"{row.get('subject')}\n{row.get('sender')}\n").strip())


def _clean(text):
    """The text as fts.occurrences takes it, without a MARK of its own."""
    return unicodedata.normalize("NFC", text).translate(UNMARK)


def _marked(text, marks):
    out, end = [], 0
    for start, stop, _term in sorted(fts.occurrences(text, marks), key=lambda o: (o[0], -o[1])):
        if start >= end:
            out += text[end:start], MARK[0], text[start:stop], MARK[1]
            end = stop
    return "".join(out) + text[end:]


ROUTES = {("GET", "/api/messages/apps"): apps, ("GET", "/api/messages"): messages}
