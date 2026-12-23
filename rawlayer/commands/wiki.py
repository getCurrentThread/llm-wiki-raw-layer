# -*- coding: utf-8 -*-
"""python -s -B manage.py search wiki QUERY [--vault second-brain|dev-brain|all] [--type T] [--limit N] [--literal]
[--format json|lines] [--data DIR]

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
import contextlib
import itertools
import sys

from wikiview import find, vault

from .. import conf
from ..core import search as s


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
    p = s.parser("manage.py search wiki", description=__doc__.partition("\n\n")[2])
    p.add_argument("query", metavar="QUERY", help='words AND-ed, "exact phrase", a OR b, -exclude, prefix*')
    p.add_argument("--vault", choices=[*vault.STATES, "all"], default="all")
    p.add_argument("--type", choices=[*vault.TYPES.values(), "overview", "other"], help="only pages of this type")
    p.add_argument("--limit", type=int, default=20, help="rows (default 20)")
    p.add_argument("--literal", action="store_true",
                   help="match the terms as typed: no Korean particle or ending stripping, no relaxing")
    p.add_argument("--format", choices=("json", "lines"), default="json")
    p.add_argument("--data", default=conf.settings().DATA_PARENT, metavar="DIR",
                   help="the folder that holds the vaults (default: the data parent)")
    a = p.parse_args(argv)
    if not 1 <= a.limit <= s.MAX_ROWS:
        raise s.usage(f"--limit must be 1 to {s.MAX_ROWS}")
    return a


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
