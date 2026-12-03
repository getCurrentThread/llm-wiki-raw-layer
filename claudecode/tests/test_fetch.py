"""Synthetic fetch step contracts; no owner sources are read."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from claudecode import fetch as cc
from appkit.archive import FetchError


class FetchTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source, self.root = tmp / "source", tmp / "archive"
        self.source.mkdir()

    def entry(self, ident="u1", content="synthetic prompt", **values):
        return {"type": "user", "sessionId": "session", "uuid": ident, "timestamp": "2026-01-01T00:00:00.000Z",
                "cwd": "synthetic-project", "gitBranch": "main", "message": {"content": content}, **values}

    def write(self, rows, rel="projects/project/session.jsonl", append=False):
        path = self.source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab" if append else "wb") as fh:
            fh.writelines(json.dumps(row).encode() + b"\n" for row in rows)
        return path

    def sync(self, **kwargs):
        return cc.sync(self.root, self.source, **kwargs)

    def manifest(self):
        return json.loads((self.root / "manifest.json").read_text())

    def rows(self, cid="session"):
        return [row for rel in self.manifest()["containers"][cid]["files"]
                for row in json.loads((self.root / rel).read_text())["rows"]]

    def test_skip_rules_invalid_lines_and_exact_row_fields(self):
        rows = [self.entry("type", type="system"), self.entry("meta", isMeta=True),
                self.entry("compact", isCompactSummary=True),
                self.entry("result", [{"type": "tool_result", "content": "hidden"}]),
                self.entry("thinking", [{"type": "thinking", "thinking": "hidden"}]),
                self.entry("empty", ""), self.entry("no-message", message=None)]
        rows += [self.entry(str(i), " \t" + p + "hidden") for i, p in enumerate(cc.PREFIXES)]
        mixed = [{"type": "text", "text": "one"}, {"type": "thinking", "thinking": "secret"},
                {"type": "tool_result", "content": "secret"}, {"type": "text", "text": "two"},
                {"type": "tool_use", "name": "Bash", "input": {"description": "run", "command": "x" * 201}}]
        rows += [[], self.entry("tool", [{"type": "tool_use", "name": "Read", "input": {}}]),
                 self.entry("keep", mixed, type="assistant", parentUuid="parent", message={"content": mixed, "model": "m"})]
        invalid = [self.entry(uuid=v) for v in (None, "bad:id", 1)] + [self.entry(sessionId=v) for v in ("bad:id", "bad\x00key")]
        invalid += [self.entry(timestamp=v) for v in (None, "invalid", "2026-01-01T00:00:00")]   # a key or time that cannot be one
        with self.write(invalid + rows).open("ab") as fh:
            fh.write(b"not json\n\xff\n")
        stats = self.sync()
        self.assertEqual((stats["errors"], stats["lines_bad"]), (0, len(invalid) + 2))
        self.assertEqual([r["uuid"] for r in self.rows()], ["tool", "keep"])
        row = self.rows()[1]
        self.assertEqual((row["n"], row["text"], row["model"], row["parent"]), (len(invalid) + len(rows) - 1, "one\n\ntwo", "m", "parent"))
        self.assertEqual(row["tools"], [{"name": "Bash", "summary": "run | " + "x" * 200}])
        self.assertEqual(set(row), {"session", "agent", "uuid", "parent", "n", "ts", "role", "cwd",
                                    "branch", "model", "text", "tools", "from"})
        self.assertNotIn("secret", json.dumps(row))

    def test_partial_append_full_and_deletion(self):
        path = self.write([self.entry()])
        with path.open("ab") as fh:
            fh.write(json.dumps(self.entry("u2")).encode())             # a line without its newline yet
        self.assertEqual(self.sync()["rows_written"], 1)
        self.assertEqual(self.sync(full=True)["rows_written"], 0)
        with path.open("ab") as fh:
            fh.write(b"\n")
        self.assertEqual(self.sync()["rows_written"], 1)
        before = self.manifest()
        path.unlink()
        self.assertEqual(self.sync()["files_gone"], 1)
        self.assertEqual((before["files"], before["containers"]),
                         (self.manifest()["files"], self.manifest()["containers"]))
        self.assertEqual([r["uuid"] for r in self.rows()], ["u1", "u2"])

    def test_append_during_read_keeps_before_fingerprint(self):
        path = self.write([self.entry()])
        before = path.stat()
        original_read = Path.read_bytes

        def growing_read(source):
            data = original_read(source)
            if source == path:
                self.write([self.entry("u2")], append=True)
                with path.open("ab") as fh:
                    fh.write(json.dumps(self.entry("u3")).encode())
                data = original_read(source)
            return data

        with patch.object(Path, "read_bytes", growing_read):
            stats = self.sync()
        self.assertEqual((stats["errors"], stats["rows_written"]), (0, 2))
        fingerprint = self.manifest()["files"][path.relative_to(self.source).as_posix()]
        self.assertEqual((fingerprint["size"], fingerprint["mtime_ns"]), (before.st_size, before.st_mtime_ns))
        self.assertEqual([row["uuid"] for row in self.rows()], ["u1", "u2"])

    def test_history_backfill_and_manifest_session_exclusion(self):
        clock = 2 * cc.DAY_MS
        self.write([self.entry()])
        self.write([self.entry(sessionId="sub")], "projects/project/sub/subagents/agent.jsonl")

        def history(session, timestamp):
            return {"sessionId": session, "timestamp": timestamp, "project": "synthetic",
                    "display": "old prompt", "pastedContents": {"secret": "never archive"}}
        self.write([history("session", 1), history("sub", 1), history("young", clock - 1),
                    history("boundary", clock - cc.DAY_MS), history("orphan", 1)], "history.jsonl")
        self.sync(clock=clock)
        rows = self.rows("history")
        self.assertEqual([r["session"] for r in rows], ["orphan"])
        self.assertEqual((rows[0]["uuid"], rows[0]["n"], rows[0]["ts"], rows[0]["role"]),
                         ("h1.orphan", 1, "1970-01-01T00:00:00.001Z", "prompt"))
        self.assertNotIn("pastedContents", json.dumps(rows))
        (self.source / "projects/project/session.jsonl").unlink()
        self.write([history("session", 2)], "history.jsonl", append=True)
        self.sync(clock=clock)
        self.assertEqual(len(self.rows("history")), 1)

    def test_read_failure_and_vanish(self):
        self.write([self.entry()])
        with patch.object(Path, "read_bytes", side_effect=PermissionError("private path")):
            self.assertEqual(self.sync()["errors"], 1)
        self.assertEqual(self.manifest()["containers"], {})
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError("private path")):
            stats = self.sync()
        self.assertEqual((stats["files_gone"], stats["errors"]), (1, 0))
        self.sync()
        previous = self.manifest()["containers"]
        self.write([self.entry("new")], append=True)
        with patch.object(Path, "read_bytes", side_effect=PermissionError("private path")):
            self.sync()
        self.assertEqual(previous, self.manifest()["containers"])

    def test_stats_and_archive_exceptions_are_categories_only(self):
        self.write([self.entry()], "projects/project/a.jsonl")
        self.write([self.entry()], "projects/project/b.jsonl")
        stats = self.sync(max_items=1)
        self.assertEqual((stats["limited"], stats["files_changed"], stats["files_seen"]), (True, 1, 2))
        self.assertEqual(set(stats), {"status", "files_seen", "files_changed", "files_gone", "rows_written",
                                      "partitions_written", "errors", "lines_bad", "limited"})
        self.assertTrue(all(isinstance(v, (int, bool)) for k, v in stats.items() if k != "status"))
        for raised, shown in ((OSError("synthetic private path"), "^archive_error$"), (FetchError("bad_archive"), "^bad_archive$")):
            with patch.object(cc.archive, "load", side_effect=raised), self.assertRaisesRegex(FetchError, shown):
                self.sync()
