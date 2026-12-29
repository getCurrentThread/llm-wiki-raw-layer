# -*- coding: utf-8 -*-
"""python -s -B manage.py images <app> [--limit N] [--dry-run] [--config CFG]

The text in the pictures people post becomes part of the app's ledger: Claude transcribes each picture once, the
answers are kept in <data_root>/image_text.json (appkit/images.py), and the next capture records and indexes them, so
that a search finds the picture's message. All the text of a picture is kept, up to 4,000 characters; the owner's
mm-brief, where the idea comes from, kept only what it needed for a schedule.

It sends private pictures to Claude: run it only on the owner's explicit yes. It takes the pictures of the rooms and
channels the config names (mm_images_include, kk_images_include: whole names, casefolded: a room's title; a channel's,
its team's or team/channel; empty = none,
refused) in the messages the ledger already has: mattermost, the last mm_images_days days; kakaotalk, the 3 days a
photo's link works. It runs as the owner, whose sign-in to Claude Code it uses, and is refused as LocalSystem.

It prints one line of counts: candidates (the pictures there are), new (not looked at before), then what became of
them: text, empty (no text in it), unread (Claude left it out, also when sent alone), failed (Claude fails on it but not
on the next ones), unsupported (not JPEG, PNG, GIF or WebP) and too_large are never sent again; not_fetched is tried again by the next run; left = new ones still to do; cost_usd as Claude Code
gives it. --dry-run prints candidates and new, and fetches and sends nothing.

Exit codes: 0 ok | 2 refused (config, app, index, LocalSystem, no claude.exe, no sign-in to the app) | 75 busy, or a usage limit |
1 a call to Claude failed, or an error. What was read before a run ended is kept."""
import argparse
import importlib
import importlib.util
import os
import sys
import time

from appkit import images
from appkit.archive import FetchError

from .. import registry
from ..capture import publicout
from ..capture.config import Config, ConfigError
from ..capture.publicout import lit
from ..core import search as s
from .collect import is_system

ENDED = {75: "a usage limit ended the run", 1: "a call to Claude failed", 2: "the sign-in to the app expired"}


def main(argv=None):
    """argv: <app> [--config CFG] [--limit N] [--dry-run] (the dispatcher has selected the app)."""
    if is_system():
        publicout.say(lit("images refused: running as LocalSystem; run it as the owner's account"))
        return s.EXIT_USAGE
    ap = argparse.ArgumentParser(prog="manage.py images", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app")
    ap.add_argument("--config", help="the app's config (default <DATA_PARENT>/raw/<app>/config.json)")
    ap.add_argument("--limit", type=int, default=100, help="look at N pictures at most, the oldest first (default 100)")
    ap.add_argument("--dry-run", action="store_true", help="count the pictures; fetch and send nothing")
    a = ap.parse_args(argv)
    if a.limit < 1:
        ap.error("--limit must be at least 1")
    s.setup_stdio()
    try:
        if importlib.util.find_spec(a.app + ".images") is None:
            raise s.usage(f"{a.app} has no pictures to read (no {a.app}/images.py)")
        app = importlib.import_module(a.app + ".images")
        cfg = Config(a.config or registry.default_config(a.app))
        include = {name.casefold() for name in getattr(cfg, app.INCLUDE)}
        if not include:
            raise s.usage(f"{app.INCLUDE} is empty in the config: it names the rooms or channels whose pictures may go "
                          "to Claude")
        if not a.dry_run and not images.CLAUDE.is_file():
            raise s.usage("Claude Code is not installed (~/.local/bin/claude)" if os.name != "nt" else
                          "Claude Code is not at ~/.local/bin/claude.exe")
        con, _meta, _fresh = s.open_search(cfg.data_root, s.complete(registry.search_modules()[a.app].APP))
        try:
            pictures = [p for p in app.pictures(cfg, con, int(time.time() * 1000))
                        if include & {name.casefold() for name in p.names}]
        finally:
            con.close()
        rc, counts = images.run(cfg.data_root, app.ORIGIN, pictures, None if a.dry_run else app.fetcher(cfg),
                                a.limit, a.dry_run)
    except ConfigError as e:
        print(f"images: config refused ({e})", file=sys.stderr)
        return s.EXIT_USAGE
    except s.Fail as e:
        print(f"images: {e.args[1]}", file=sys.stderr)
        return e.args[2]
    except FetchError as e:
        print(f"images: {e.category}", file=sys.stderr)
        return s.EXIT_BUSY if e.category in ("collector_busy", "archive_busy") else s.EXIT_USAGE
    except Exception as e:  # noqa: BLE001 -- the type only: a message can carry a path or a link
        print(f"images: error {type(e).__name__}", file=sys.stderr)
        return s.EXIT_ERR
    print(f"images: {a.app}{' dry-run' if a.dry_run else ''} " + " ".join(f"{k}={v}" for k, v in counts.items()))
    if rc:
        print(f"images: {ENDED[rc]}", file=sys.stderr)
    return rc
