# -*- coding: utf-8 -*-
"""The commands over the wiki vaults: `search wiki` (SEARCH), `view` (VIEW) and `app` (APP)."""
import argparse
import contextlib
import itertools
import sys
import webbrowser

from wikiview import find, server, vault

from .. import conf
from ..core import search as s

SEARCH = """python -s -B manage.py search wiki QUERY [--vault second-brain|dev-brain|all] [--type T] [--limit N]
[--literal] [--format json|lines] [--data DIR]

Ranked search over the titles and bodies of the wiki vaults' pages, not the messages (`search all`). The index is built
in memory for the call, so it is always the pages as they are now. Join the key words of a question, and the words its
answer would use, with OR: the pages with the most and the rarest of them come first, and none is lost for one word it
lacks.

With several vaults their rows take turns by rank, each row naming its vault. It is one search: when a vault holds a
page with every term, a vault that could only match some of them (relaxed) gives no rows.

Output: one object {"query", "normalized_query"?, "relaxed"?, "total", "rows": [{"vault", "key", "title", "type",
"updated", "path" (the file to read), "snippet" (matches in [ ])}], "notes"?}; --format lines: a "#" line of totals,
then updated | vault | title | path | snippet per page.

Exit codes: 0 ok (0 hits too) | 2 refused (usage, bad query, no such vault) | 1 error. A failure is a line on stderr."""
VIEW = """python -s -B manage.py view [--port 8765] [--no-open] [--data DIR]

The wiki vaults in the browser: read, search and edit their pages, search the captured messages, set up the apps, the
wiki and their scheduled tasks, and start an ingest, which goes on when the viewer ends. The server answers on 127.0.0.1
only and to the address it prints and opens, which holds a new key each start: whoever has it can read the vaults and
the messages. A page changed on disk is shown as it is now at the next request. The browser's history keeps the names of
the pages and sources opened and the words looked for in the pages and the lint list, not those looked for in the
messages, and a browser that syncs its history sends them along; a private window keeps none. Ctrl+C ends it.

Exit codes: 0 ended by Ctrl+C | 2 refused (usage, no vault in the data folder) | 75 the port is taken | 1 error."""
APP = """python -s -B manage.py app [--data DIR]

The viewer without a terminal, what llm-wiki.exe starts (tools/build_exe.py): a window of its own and an icon beside
the clock. Closing the window ends nothing: a click on the icon, or another start, brings it back. The icon's menu ends
the app. There is one app per data folder, which needs no vault yet. Its server is `view`'s, on port 8766 or any free
one, and the address of its window opens it only once. What the window keeps (sizes, history) and a log of starts, ends
and errors are in %LOCALAPPDATA%\\llm-wiki. It does not run elevated. Windows only: on a Mac use `view`.

Exit codes: 0 ended by the menu, or shown by the app that already runs | 3 refused or an error, told in a message box |
2 usage."""


def search_wiki(argv):
    s.setup_stdio()
    try:
        a = _arguments(argv)
        envs = [_search(name, a) for name in (vault.STATES if a.vault == "all" else [a.vault])]
    except s.Fail as e:
        print(f"search: {e.args[1]}", file=sys.stderr)
        return e.args[2]
    except Exception as e:  # noqa: BLE001
        print(f"search: error {type(e).__name__}: {e}", file=sys.stderr)
        return s.EXIT_ERR
    envs = [e for e in envs if e["total"] and "relaxed" not in e] or envs
    turns = itertools.zip_longest(*(e["rows"] for e in envs))
    env = {**envs[0], "total": sum(e["total"] for e in envs), "rows": [r for t in turns for r in t if r][:a.limit]}
    print(_lines(env) if a.format == "lines" else s.dumps(env))
    return 0


def _arguments(argv):
    p = s.parser("manage.py search wiki", description=SEARCH.partition("\n\n")[2])
    p.add_argument("query", metavar="QUERY", help='words AND-ed, "exact phrase", a OR b, -exclude, prefix*')
    p.add_argument("--vault", choices=[*vault.STATES, "all"], default="all")
    p.add_argument("--type", choices=[*vault.TYPES.values(), "overview", "other"], help="only pages of this type")
    p.add_argument("--limit", type=int, default=20, help="rows (default 20)")
    p.add_argument("--literal", action="store_true",
                   help="match the terms as typed: no Korean particle or ending stripping, no relaxing")
    p.add_argument("--format", choices=("json", "lines"), default="json")
    _data_option(p)
    a = p.parse_args(argv)
    if not 1 <= a.limit <= s.MAX_ROWS:
        raise s.usage(f"--limit must be 1 to {s.MAX_ROWS}")
    return a


def _data_option(p):
    p.add_argument("--data", default=conf.settings().DATA_PARENT, metavar="DIR",
                   help="the folder that holds the vaults (default: the data parent)")


def _search(name, a):
    """The envelope of one vault, its rows as the command prints them."""
    try:
        v = vault.load(name, a.data)
    except LookupError as e:
        raise s.usage(str(e)) from None
    index = find.build(v)
    with contextlib.closing(index.con):
        env = find.search(index, a.query, a.type, a.limit, a.literal)
    marks = str.maketrans(dict(zip(find.MARK, "[]")))
    env["rows"] = [{"vault": name, **row, "path": str(v.pages[row["key"]].path),
                    "snippet": row["snippet"].translate(marks)} for row in env["rows"]]
    return env


def _lines(env):
    rows, relaxed = env["rows"], " relaxed" if env.get("relaxed") else ""
    return "\n".join([f"# wiki total={env['total']} shown={len(rows)}{relaxed}",
                      *(f"# note: {note}" for note in env.get("notes", ())),
                      *(" | ".join(r[k] for k in ("updated", "vault", "title", "path", "snippet")) for r in rows)])


def app(argv):
    if sys.platform != "win32" and not {"-h", "--help"} & set(argv):
        print("app: its window and icon are for Windows; here `view` shows the same in the browser", file=sys.stderr)
        return s.EXIT_USAGE
    from wikiview import app as viewer  # noqa: PLC0415 -- it loads the libraries of the desktop
    s.setup_stdio()
    p = _parser("app", APP)
    _data_option(p)
    return viewer.main(p.parse_args(argv).data)


def _parser(name, text):
    return argparse.ArgumentParser(prog=f"manage.py {name}", description=text.partition("\n\n")[2],
                                   formatter_class=argparse.RawDescriptionHelpFormatter)


def view(argv):
    s.setup_stdio()
    p = _parser("view", VIEW)
    p.add_argument("--port", type=int, default=8765, help="0 takes any free one (default 8765)")
    p.add_argument("--no-open", action="store_true", help="only print the address")
    _data_option(p)
    a = p.parse_args(argv)
    if not 0 <= a.port <= 65535:
        p.error("--port must be 0 to 65535")
    if not server.Site(a.data).names():
        p.error("no wiki vault in the data folder")
    try:
        httpd = server.Server(a.data, a.port)
    except OSError:
        print(f"view: port {a.port} is taken (a viewer that still runs?); give another with --port", file=sys.stderr)
        return s.EXIT_BUSY
    with httpd, contextlib.suppress(KeyboardInterrupt):
        print(httpd.url, flush=True)
        if not a.no_open:
            webbrowser.open(httpd.url)
        httpd.serve_forever()
    return 0
