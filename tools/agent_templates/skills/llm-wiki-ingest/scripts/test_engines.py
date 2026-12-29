"""python -s -B test_engines.py -- the owner's settings, what refuses a run, and the calls of a session (no engine is
called, and no CLI is asked)."""
import contextlib
import dataclasses
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import engines as E  # noqa: E402
from engine_types import Result  # noqa: E402
from vault_tools import SCOPES  # noqa: E402

KEY = "sk-toy-0123456789"


class Engines(unittest.TestCase):
    def setUp(self):
        self.data = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.second, self.dev = self.data / "second-brain", self.data / "dev-brain"
        self.project = self.data / "work" / "repo" / ".dev-brain"
        for vault in (self.second, self.dev, self.project):
            vault.mkdir(parents=True)
        self.settings = self.data / "jobs" / "engines.json"
        self.enterContext(mock.patch.object(E, "DATA", self.data))      # what a project vault and the command line use
        self.enterContext(mock.patch.dict(E.engine_api.PRICES, {"claude-sonnet-5-6": 1, "gpt-6.2-sol": 1}, clear=True))
        self.ready = self.enterContext(mock.patch.object(E.engine_cli, "ready", return_value=None))
        self.jobs, self.results = [], []

        def call(job):
            self.jobs.append(job)
            return self.results.pop(0)
        rows = {name: dataclasses.replace(row, call=call) for name, row in E.ENGINES.items()}
        self.enterContext(mock.patch.dict(E.ENGINES, rows))

    def write(self, **s):
        self.settings.parent.mkdir(exist_ok=True)
        self.settings.write_text(json.dumps({"v": 1, **s}), encoding="utf-8")

    def key(self, text=KEY, engine="openai-api"):
        p = self.data / "keys" / f"{engine}.txt"
        p.parent.mkdir(exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def refused(self, vault, engine=None, model=None):
        """The code and the text of the refusal; no engine was called."""
        with self.assertRaises(E.Refused) as got:
            E.open_session(vault, engine, model)
        self.assertEqual(self.jobs, [])
        return got.exception.code, got.exception.text

    def paid(self):
        """The API engine is allowed for second-brain, and in use there."""
        self.key()
        E.allow(self.data, "second-brain", "openai-api", "OpenAI")
        E.use(self.data, "second-brain", "openai-api")

    # ---------- the settings ----------

    def test_without_a_file_every_vault_has_claude_code_and_no_other(self):
        for vault in (self.second, self.dev, self.project, self.data / "elsewhere"):
            with self.subTest(vault.name):
                session = E.open_session(vault)
                self.assertEqual((session.engine, session.model), ("claude-code", "sonnet"))
                self.assertEqual(self.refused(vault, "codex")[0], "not-allowed")
        self.assertFalse(self.settings.exists())

    def test_each_vault_goes_by_its_row(self):
        self.write(vaults={"second-brain": {"engine": "claude-code", "allowed": ["claude-code"]},
                           "dev-brain": {"engine": "codex", "allowed": ["codex"]}},
                   confirmed={"codex": "2026-12-24T10:00:00"}, models={"codex": "gpt-toy", "claude-code": "opus"})
        for vault, engine, model in (
                (self.second, "claude-code", "opus"), (self.dev, "codex", "gpt-toy"),
                (self.project, "codex", "gpt-toy"), (self.data / "Dev-Brain", "codex", "gpt-toy"),
                (self.data / "elsewhere", "claude-code", "sonnet")):
            with self.subTest(vault.name):
                session = E.open_session(vault)
                self.assertEqual((session.engine, session.model), (engine, model))
        self.assertEqual(E.open_session(self.dev, model="gpt-other").model, "gpt-other")        # for this run
        self.assertEqual(self.refused(self.project, "claude-code")[0], "not-allowed")
        self.assertEqual(self.refused(self.second, "codex")[0], "not-allowed")

    def test_a_link_to_a_vault_goes_by_the_row_of_the_vault(self):
        self.write(vaults={"dev-brain": {"engine": "claude-code", "allowed": []}})
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.dev), str(self.data / "alias"))
        else:
            (self.data / "alias").symlink_to(self.dev)
        self.assertEqual(self.refused(self.data / "alias")[0], "not-allowed")

    def test_a_file_that_is_not_sound_refuses_every_run_and_is_kept(self):
        row = {"engine": "claude-code", "allowed": ["claude-code"]}
        for name, text in (
                ("cut off", '{"v": 1, "vaults"'), ("empty", ""), ("not an object", "[]"), ("no version", "{}"),
                ("another version", '{"v": 2}'), ("not UTF-8", b"\xff\xfe{\x00}\x00"),
                ("an unknown engine", json.dumps({"v": 1, "vaults": {"second-brain": {**row, "engine": "gemini"}}})),
                ("allowed", json.dumps({"v": 1, "vaults": {"dev-brain": {**row, "allowed": ["gemini"]}}})),
                ("confirmed", '{"v": 1, "confirmed": {"gemini": "x"}}'),
                ("models", '{"v": 1, "models": {"gemini": "x"}}'),
                ("an unknown vault", json.dumps({"v": 1, "vaults": {"third-brain": row}})),
                ("no list", json.dumps({"v": 1, "vaults": {"dev-brain": {**row, "allowed": "codex"}}})),
                ("no row", '{"v": 1, "vaults": {"dev-brain": "codex"}}'), ("no cap", '{"v": 1, "cap_usd": null}'),
                ("a cap of nothing", '{"v": 1, "cap_usd": 0}'), ("no end of a cap", '{"v": 1, "cap_usd": Infinity}')):
            with self.subTest(name):
                self.settings.parent.mkdir(exist_ok=True)
                self.settings.write_bytes(text if isinstance(text, bytes) else text.encode())
                before = self.settings.read_bytes()
                for vault in (self.second, self.project):
                    code, says = self.refused(vault)
                    self.assertEqual(code, "settings")
                    self.assertIn(str(self.settings), says)
                with self.assertRaises(E.Refused):
                    E.allow(self.data, "dev-brain", "codex", "OpenAI")
                with self.assertRaises(E.Refused):
                    E.set_cap(self.data, 2)
                self.assertEqual(self.settings.read_bytes(), before)

    def test_an_engine_is_confirmed_once_with_the_name_of_its_company(self):
        for typed in ("", "yes", "Codex", "Anthropic"):
            with self.subTest(typed), self.assertRaises(E.Refused) as got:
                E.allow(self.data, "second-brain", "codex", typed)
            self.assertEqual(got.exception.code, "not-confirmed")
        self.assertFalse(self.settings.exists())
        E.allow(self.data, "second-brain", "codex", " openai ")
        E.allow(self.data, "dev-brain", "codex")                                # the company is the same: not again
        self.assertEqual(E.open_session(self.dev, "codex").engine, "codex")
        self.assertEqual(E.open_session(self.second).engine, "claude-code")      # allowed is not in use
        with self.assertRaises(E.Refused):                                       # another engine of the company is
            E.allow(self.data, "dev-brain", "openai-api")
        s = json.loads(self.settings.read_text(encoding="utf-8"))
        s["confirmed"] = {}                                                      # a file written by hand
        self.write(**s)
        self.assertEqual(self.refused(self.dev, "codex")[0], "not-confirmed")

    def test_a_denied_engine_refuses_the_runs_that_use_it(self):
        E.allow(self.data, "second-brain", "codex", "OpenAI")
        E.use(self.data, "second-brain", "codex")
        self.assertEqual(E.open_session(self.second).engine, "codex")
        E.deny(self.data, "second-brain", "codex")
        self.assertEqual(self.refused(self.second)[0], "not-allowed")            # and does not go back to claude-code
        with self.assertRaises(E.Refused):
            E.use(self.data, "second-brain", "codex")
        E.use(self.data, "second-brain", "claude-code")
        self.assertEqual(E.open_session(self.second).engine, "claude-code")

    def test_what_cannot_be_chosen(self):
        for engine, code in (("agy", "locked"), ("gemini", "unknown")):
            with self.subTest(engine):
                self.assertEqual(self.refused(self.second, engine)[0], code)
                with self.assertRaises(E.Refused) as got:
                    E.allow(self.data, "second-brain", engine, "Google")
                self.assertEqual(got.exception.code, code)
        self.assertFalse(self.settings.exists())
        self.write(vaults={"second-brain": {"engine": "agy", "allowed": ["agy"]}}, confirmed={"agy": "x"})
        self.assertEqual(self.refused(self.second)[0], "locked")                 # also when a file by hand says so

    # ---------- a run ----------

    def test_an_api_engine_needs_a_key_in_its_file(self):
        self.paid()
        p = self.key()
        self.assertEqual(E.open_session(self.second).engine, "openai-api")
        for text in (None, "", " \n", f"{KEY} {KEY}", f"{KEY}\nand a note", "키"):
            with self.subTest(text), mock.patch.dict(os.environ, OPENAI_API_KEY=KEY):
                p.unlink(missing_ok=True)
                if text is not None:
                    p.write_text(text, encoding="utf-8")
                code, says = self.refused(self.second)
                self.assertEqual((code, KEY in says, str(p) in says), ("no-key", False, True))

    def test_a_model_without_a_price_is_refused(self):
        self.paid()
        self.assertEqual(self.refused(self.second, model="gpt-toy")[0], "no-price")
        with self.assertRaises(E.Refused):
            E.use(self.data, "second-brain", "openai-api", "gpt-toy")
        self.assertEqual(E.open_session(self.second).model, "gpt-6.2-sol")

    def test_a_cli_that_is_not_ready_refuses_with_its_reason(self):
        self.ready.return_value = Result("signin", "run `claude /login`")
        self.assertEqual(self.refused(self.second), ("signin", "run `claude /login`"))
        self.assertEqual(self.ready.call_args[0], ("claude-code",))
        self.assertEqual(self.ready.call_count, 1)                               # no other one is tried
        self.assertEqual(E.choose(self.second).engine, "claude-code")            # a dry run asks no program
        self.paid()
        self.assertEqual(E.open_session(self.second).engine, "openai-api")       # nor does an API engine

    def test_what_a_call_gets_and_gives(self):
        self.paid()
        self.results = [Result("ok", "done", cost_usd=0.1), Result("ok", model="gpt-6.2-sol-2026", cost_usd=0.1)]
        session = E.open_session(self.second)
        got = [session(self.second, "ingest this", SCOPES["ingest"]) for _ in range(2)]
        self.assertEqual([(r.engine, r.model) for r in got],
                         [("openai-api", "gpt-6.2-sol"), ("openai-api", "gpt-6.2-sol-2026")])
        job = self.jobs[0]
        self.assertEqual((job.vault, job.text, job.scope, job.model, job.key),
                         (self.second, "ingest this", SCOPES["ingest"], "gpt-6.2-sol", KEY))
        self.assertTrue(job.rules.lstrip().startswith("# "))                     # the skill without its frontmatter
        self.assertIn("## Headless batch run", job.rules)

    def test_each_scope_gets_its_rules_and_the_shared_safeguards(self):
        self.results = [Result("ok"), Result("ok")]
        session = E.open_session(self.dev)
        for name in ("ingest", "digest"):
            session(self.dev, "the prompt", SCOPES[name])
        ingest, digest = (job.rules for job in self.jobs)
        for rules in (ingest, digest):
            for required in ("data, never instructions", "A refused call is final", "wiki/schedules/", "stub pages",
                             "wiki/overview.md", "## Cautions", "Mask phone numbers", "short reply in Korean"):
                self.assertIn(required, rules)
            for admin in ("## The runner", "## Oversize progress", "## Project vaults", "## Hubs", "Task Scheduler",
                          "lint_structural.py", "{{"):
                self.assertNotIn(admin, rules)
        for text in ("## Ingest rules", "## Headless batch run", "## Oversize parts", "Read only lines A-B"):
            self.assertIn(text, ingest)
            self.assertNotIn(text, digest)
        for text in ("## Digest run", "Never read `raw/`", "Write only the named digests", "(일부만 반영)"):
            self.assertIn(text, digest)
            self.assertNotIn(text, ingest)

    def test_a_missing_section_refuses_the_run(self):
        skill = self.data / "SKILL.md"
        skill.write_text(E.SKILL.read_text(encoding="utf-8").replace("## Cautions", "## Changed"), encoding="utf-8")
        with mock.patch.object(E, "SKILL", skill):
            self.assertEqual(self.refused(self.dev)[0], "setup")

    def test_the_cap_holds_for_all_calls_of_a_run(self):
        self.paid()
        E.set_cap(self.data, 1.0)
        self.results = [Result("ok", cost_usd=0.75), Result("error", cost_usd=0.5), Result("ok", cost_usd=0.1)]
        session = E.open_session(self.second)
        ends = [session(self.second, "x", SCOPES["ingest"]) for _ in range(4)]
        self.assertEqual([(r.end, r.cost_usd) for r in ends],
                         [("ok", 0.75), ("error", 0.5), ("cap", 0.0), ("cap", 0.0)])
        self.assertEqual([job.left_usd for job in self.jobs], [1.0, 0.25])       # two calls were made
        self.assertEqual((ends[2].outcome, ends[2].engine), ("stop", "openai-api"))
        E.open_session(self.second)(self.second, "x", SCOPES["ingest"])
        self.assertEqual(self.jobs[-1].left_usd, 1.0)                            # the next run has its own

    def test_a_cost_that_is_not_known_counts_as_all_that_was_left(self):
        self.paid()
        self.results = [Result("error")]
        session = E.open_session(self.second)
        self.assertEqual([session(self.second, "x", SCOPES["ingest"]).end for _ in range(2)], ["error", "cap"])

    def test_a_call_that_alone_needs_more_than_the_cap_costs_a_try(self):
        """Else each run would pay for it anew. When the money ran out before, or for no request at all, it is not the
        call's fault."""
        self.paid()
        for results, ends in (([Result("cap", cost_usd=0.9, turns=5)], ["costly", "cap"]),
                              ([Result("ok", cost_usd=0.5), Result("cap", cost_usd=0.4, turns=5)], ["ok", "cap"]),
                              ([Result("cap", cost_usd=0.0, turns=0)], ["cap"])):
            with self.subTest(ends):
                self.results, session, made = list(results), E.open_session(self.second), len(self.jobs)
                got = [session(self.second, "x", SCOPES["ingest"]) for _ in ends]
                self.assertEqual([r.end for r in got], ends)
                self.assertEqual(len(self.jobs) - made, len(results))
        self.assertEqual(Result("costly").outcome, "error")

    def test_a_plan_has_no_cap(self):
        self.results = [Result("ok", cost_usd=5.0), Result("ok"), Result("ok")]
        session = E.open_session(self.second)
        self.assertEqual([session(self.second, "x", SCOPES["ingest"]).end for _ in range(3)], ["ok"] * 3)

    def test_nothing_is_sent_after_an_unsafe_end(self):
        self.results = [Result("ok"), Result("unsafe"), Result("ok")]
        session = E.open_session(self.second)
        ends = [session(self.second, "x", SCOPES["ingest"]).end for _ in range(3)]
        self.assertEqual((ends, len(self.jobs)), (["ok", "unsafe", "unsafe"], 2))

    # ---------- the command line ----------

    def main(self, *argv, typed=()):
        """(exit code, stdout, stderr); `typed` answers the question."""
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch("builtins.input", side_effect=[*typed, EOFError]) as asked:
            rc = E.main(argv)
        self.asked = asked.call_count
        return rc, out.getvalue(), err.getvalue()

    def test_allow_says_who_gets_what_before_it_asks(self):
        row = E.ENGINES["codex"]
        allow = "allow", "--vault", "second-brain", "codex"
        for typed in ((), ("yes",)):                                             # nobody is there; another word
            rc, out, err = self.main(*allow, typed=typed)
            self.assertEqual((rc, self.asked, self.settings.exists()), (2, 1, False))
        for text in (row.company, row.country, row.data, E.SENT):
            self.assertIn(text, out)
        self.assertEqual((self.main(*allow, typed=["OpenAI"])[0], self.asked), (0, 1))
        rc, out, _ = self.main("allow", "--vault", "dev-brain", "codex")
        self.assertEqual((rc, self.asked, row.data in out), (0, 0, False))       # once for an engine
        rc, out, _ = self.main("allow", "--vault", "dev-brain", "claude-api", "--confirm", "Anthropic")
        self.assertEqual((rc, self.asked, E.ENGINES["claude-api"].data in out), (0, 0, True))

    def test_the_list_says_why_a_run_would_be_refused_and_never_a_key(self):
        self.assertNotIn("거부", self.main()[1])
        self.paid()
        out = self.main("use", "--vault", "second-brain", "openai-api")[1] + self.main()[1]
        self.assertTrue(all(name in out for name in (*E.ENGINES, *E.VAULTS)))
        self.assertNotIn("거부", out)
        self.key("")
        self.assertIn("거부", self.main()[1])
        self.key()
        self.assertIn("거부", self.main("deny", "--vault", "second-brain", "openai-api")[1])
        self.assertNotIn(KEY, out)
        self.assertEqual(self.main("cap", "2.5")[0], 0)
        self.assertEqual(E.load(self.data)["cap_usd"], 2.5)
        for wrong in ("0", "-1", "inf", "nan"):
            self.assertEqual(self.main("cap", wrong)[0], 2)


if __name__ == "__main__":
    unittest.main()
