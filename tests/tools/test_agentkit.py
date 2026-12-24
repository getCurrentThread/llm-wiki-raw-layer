# -*- coding: utf-8 -*-
"""tools/agentkit.py install / status / uninstall in a throwaway home: every round trip ends byte for byte where it started.
Not covered, on purpose: a manifest written by an older version (legacy format)."""
import contextlib
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.core import appfix as h
from tools import agentkit as K

APPS = ["claudecode", "discord", "gmail", "kakaotalk", "mattermost", "notion"]
OTHER = "\ufeff# Mine\n\n- a rule of my own"               # a BOM, no newline at the end


class Home(unittest.TestCase):
    def setUp(self):
        self.home, self.state = (Path(self.enterContext(tempfile.TemporaryDirectory(prefix=f"llmw-{x}-"))) for x in ("home", "state"))

    def kit(self):
        return K.Kit(home=self.home, state=self.state, found=APPS)

    def snapshot(self):
        return {p.relative_to(self.home).as_posix(): (p.read_bytes() if p.is_file() else None)
                for p in self.home.rglob("*")}

    def put(self, rel, text):
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


class InstallUninstall(Home):
    def test_round_trip_ends_byte_for_byte_where_it_started(self):
        for mine in (None, OTHER):                          # a fresh home, or a CLAUDE.md of the owner's
            with self.subTest(mine=mine):
                if mine:
                    self.put(".claude/CLAUDE.md", mine)
                before = self.snapshot()
                self.assertEqual(set(self.kit().status()[0].values()), {"absent"})
                self.assertEqual(len(self.kit().install()), len(K.GLOBAL_FILES) + len(K.COPIED_FILES))   # the skills
                rows, mismatch = self.kit().status()
                self.assertEqual((set(rows.values()), mismatch), ({"current"}, False))
                self.assertEqual(self.kit().install(), [])          # idempotent
                if mine:
                    self.assertEqual((self.home / ".claude/CLAUDE.md").read_bytes(), mine.encode("utf-8"))   # never touched
                self.kit().uninstall()
                self.assertEqual(self.snapshot(), before)           # the folders it created are gone too

    def test_the_owners_claude_md_is_not_read_or_written(self):
        self.put(".claude/CLAUDE.md", "# 내 규칙\r\n".encode("cp949"))      # not even UTF-8
        before = self.snapshot()[".claude/CLAUDE.md"]
        self.kit().install()
        self.assertEqual(set(self.kit().status()[0].values()), {"current"})
        self.kit().uninstall()
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_bytes(), before)

    def test_hand_changes_are_kept(self):
        self.kit().install()
        skill = self.home / ".claude/skills/llm-wiki-setup/SKILL.md"
        skill.write_bytes(skill.read_bytes() + b"\nmine\n")
        with self.assertRaises(K.Refused):
            self.kit().install()
        self.assertEqual(len(self.kit().uninstall()[1]), 1)
        self.assertTrue(skill.exists())

    def test_a_file_put_there_by_hand_that_equals_its_template_becomes_installs_own(self):
        """It was left out of the manifest: `current`, until its template changed and it was `foreign`, refused."""
        skills = self.home / ".claude/skills"
        shutil.copytree(K.TEMPLATES / "skills", skills, ignore=shutil.ignore_patterns("SKILL.md", "__pycache__"))
        self.kit().install()
        self.assertEqual(set(self.kit().status()[0].values()), {"current"})
        newer = {rel: text + "# newer\n" for rel, text in self.kit().files().items()}
        with mock.patch.object(K.Kit, "files", lambda kit: newer):
            self.assertEqual(set(self.kit().status()[0].values()), {"stale"})
            self.assertEqual(len(self.kit().install()), len(newer))
            self.kit().uninstall()                      # as what install wrote
        self.assertEqual([p for p in skills.rglob("*") if p.is_file()], [])

    def test_foreign_items_are_refused(self):
        for rel, raw in ((".claude/skills/llm-wiki-setup/SKILL.md", "남의 스킬\r\n".encode("cp949")),):   # not even UTF-8
            with self.subTest(rel=rel):
                self.put(rel, raw)
                before = self.snapshot()
                with self.assertRaises(K.Refused):
                    self.kit().install()
                with contextlib.suppress(K.Refused):        # not ours: left alone
                    self.kit().uninstall()
                self.assertEqual(self.snapshot(), before)
                (self.home / rel).unlink()


class Frontmatter(Home):
    CASES = 12
    INSTALLED = 0.2             # the share of cases installed for real, the rest compared with what install writes
    KEYS = ("description", "argument-hint", "allowed-tools", "tools", "model", "effort", "color", "disable-model-invocation")
    VALUES = ("sonnet", "a: b, c", '"quoted"', "[Bash, Read]", "<question or terms>", "한글 값", "{{APPS}}", "Bash(x:*)")

    def test_install_keeps_every_frontmatter_key(self):
        """for any frontmatter mapping in the skill template (the keys Claude Code reads and others, values
        with colons, quotes, brackets, non-ASCII and template variables), and for the shipped templates: install writes
        each file and reading it back gives every key and value in order (b1a2827)."""
        templates = self.home.parent / (self.home.name + "-templates")
        self.addCleanup(shutil.rmtree, templates, True)
        shutil.copytree(K.TEMPLATES, templates)

        def front(text):
            m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
            return [tuple(x.strip() for x in ln.split(":", 1)) for ln in m.group(1).splitlines()]

        def installed(case, full):
            (self.home / case).mkdir()
            kit = K.Kit(home=self.home / case, state=self.state / case, found=APPS)
            if not full:            # what install would write (file I/O is most of an install's time)
                return {rel: front(text) for rel, text in kit.files().items() if rel.endswith("/SKILL.md")}
            kit.install()
            return {rel: front((kit.home / rel).read_text(encoding="utf-8")) for _t, rel in K.GLOBAL_FILES}
        with mock.patch.object(K, "TEMPLATES", templates):
            apps = ", ".join(APPS)
            shipped = {rel: front((templates / t).read_text(encoding="utf-8")) for t, rel in K.GLOBAL_FILES}
            self.assertEqual(installed("shipped", True), shipped)

            def check(rng):
                want = {}
                for t, rel in K.GLOBAL_FILES:
                    pairs = [("name", t[:-3])] + [(k, rng.choice(self.VALUES)) for k in rng.sample(self.KEYS, rng.randrange(1, 6))]
                    body = (templates / t).read_text(encoding="utf-8").split("\n---\n", 1)[1]
                    (templates / t).write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in pairs) + "---\n" + body,
                                               encoding="utf-8")
                    want[rel] = [(k, v.replace("{{APPS}}", apps)) for k, v in pairs]
                self.assertEqual(installed(f"case{rng.random()}", rng.random() < self.INSTALLED), want)
            h.forall(check, self.CASES)


class Cli(Home):
    def test_exit_codes_and_masked_diff(self):
        printed = []
        with mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
            for argv, rc in ((["status"], 3), (["install", "--dry-run"], 0), (["install"], 0), (["status"], 0),
                             (["uninstall"], 0)):
                self.assertEqual(K.main(argv, kit=self.kit()), rc, argv)
                if argv == ["install", "--dry-run"]:
                    self.assertEqual(self.snapshot(), {})
                    self.assertIn("+++ <HOME>/.claude/skills/llm-wiki-raw-layer/SKILL.md", "\n".join(printed))
            self.put(".claude/skills/llm-wiki-setup/SKILL.md", "someone else's skill\n")
            self.assertEqual(K.main(["install"], kit=self.kit()), 2)
        self.assertNotIn(str(Path.home()), "\n".join(printed))
