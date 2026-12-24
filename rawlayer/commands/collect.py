# -*- coding: utf-8 -*-
"""python -s -B manage.py collect <app> [--config CFG] [--project DIR] [--include S ...] [--exclude S ...]
       [--since YYYY-MM] [--dry-run] [--prune]

The third pipeline step, source --fetch--> archive --capture--> ledger + index --collect--> wiki sources: renders
the app's index as Markdown sources of the wiki vault (the layout and the settings are the app's wiki in config/apps.py;
rawlayer/collect.py holds the logic and the output spec, llm.md 13 the runbook). It is where private data leaves the
raw layer (the vault's headless ingest sends the sources to its LLM): run it only when the owner asks, never from a
scheduled task, and never as LocalSystem (refused, exit 2, nothing read or written). --prune deletes orphaned source
files, whose wiki pages then cite a missing source: only on the owner's explicit yes.

Exit codes: 0 ok | 2 refused (config, project, app, index, LocalSystem) | 75 busy | 1 error."""
import argparse
import sys

from .. import collect as C
from .. import registry
from ..capture import fsio, paths, publicout
from ..capture.publicout import lit
from ..core import search as s
from ..registry import default_config


def is_system():
    """True when this process runs as LocalSystem (token user SID S-1-5-18)."""
    return fsio.token_user_sid() == "S-1-5-18"


def main(argv=None):
    """argv: <app> [--config CFG] [--project DIR] [--include S ...] [--exclude S ...] [--since YYYY-MM] [--dry-run]
    [--prune] (the dispatcher has selected the app)."""
    if is_system():     # a task registered with the pre-capture arguments (`collect <app> --config ...`)
        publicout.say(lit("collect refused: running as LocalSystem; run it as the owner's account (llm.md 13)"))
        return s.EXIT_USAGE
    ap = argparse.ArgumentParser(prog="manage.py collect", description=C.__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app")
    ap.add_argument("--config", help="the app's config (default <DATA_PARENT>/raw/<app>/config.json)")
    ap.add_argument("--project", help="the wiki vault root, instead of the config's <p>_wiki_project")
    ap.add_argument("--include", action="append", help='a label substring to keep, or "=" and the whole label (repeat), instead of <p>_wiki_include; "" keeps every label')
    ap.add_argument("--exclude", action="append",
                    help='the same to leave out (repeat), instead of <p>_wiki_exclude; it wins over --include')
    ap.add_argument("--since", help="the first month, YYYY-MM, instead of <p>_wiki_since")
    ap.add_argument("--dry-run", action="store_true", help="count what would be written, write nothing")
    ap.add_argument("--prune", action="store_true",
                    help="delete the orphaned source files (their wiki pages stay, citing a missing source)")
    a = ap.parse_args(argv)
    s.setup_stdio()
    try:
        app = registry.app(a.app)
        if app is None or app.wiki is None:
            raise C.Refused(f"{a.app} declares no wiki export (its wiki in config/apps.py)")
        prefix, kind = app.wiki
        search = getattr(registry.search_modules().get(a.app), "APP", None)
        if "chunk_units" not in (search or {}):
            raise C.Refused(f"{a.app} has no search APP that chunks its index (chunk_units in {a.app}/search.py)")
        search = s.complete(search)
        config = a.config or default_config(a.app)
        data_root = s.load_data_root(config)
        cfg = fsio.read_json(config)
        include = a.include and [part for part in a.include if part]
        project, include, exclude, since = C.settings(cfg, prefix, a.project, include, a.exclude, a.since)
        root = C.target(project, paths.DATA_PARENT, f"{prefix}_wiki_project")
        con, _meta, fresh = s.open_search(data_root, search)
        try:
            if note := s.stale_note(search, fresh):
                print("# note: " + note, file=sys.stderr)
            rep = C.export(a.app, kind, search, con, root, include=include, since=since, dry_run=a.dry_run,
                           prune=a.prune, exclude=exclude, stale=fresh["stale"])
        finally:
            con.close()
    except (C.Refused, registry.RegistryError) as e:
        print(f"collect: {e}", file=sys.stderr)
        return s.EXIT_USAGE
    except s.Fail as e:                 # the config or the index refused (usage), or an index write held it (busy)
        if e.args[0] == "busy":
            print("collect: the index is busy (being rebuilt); run again later", file=sys.stderr)
            return s.EXIT_BUSY
        print(f"collect: {e.args[1]}", file=sys.stderr)
        return e.args[2]
    except Exception as e:  # noqa: BLE001 -- the type only: a message can carry a path holding a label
        print(f"collect: error {type(e).__name__}", file=sys.stderr)
        return s.EXIT_ERR
    print(f"collect: {a.app}{' dry-run' if a.dry_run else ''} " + " ".join(f"{k}={v}" for k, v in rep.items()))
    return s.EXIT_OK

