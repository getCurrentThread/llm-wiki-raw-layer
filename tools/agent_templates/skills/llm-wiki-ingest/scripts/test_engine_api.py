"""python -s -B test_engine_api.py -- the API engines against fake_model.py: what a taken-over model can do, how a call
ends, what it may cost, and that no text holds the key (no request leaves this machine)."""
import contextlib
import dataclasses
import email.utils
import io
import json
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import engine_api as E  # noqa: E402
import fake_model  # noqa: E402
import vault_tools as V  # noqa: E402
from engine_types import ENDS, Job  # noqa: E402

KEY = "sk-Marker-51fKq0Xw7ZpT"      # invented
SECRET = "CANARY-7f3a"
PAGES = {"schema.md": "# Schema\n", "purpose.md": "# Purpose\n", "wiki/index.md": "# Index\n\n## Sources\n",
         "wiki/log.md": "# Log\n", "wiki/overview.md": "overview\n", "wiki/schedules/일정.md": "schedule\n",
         "wiki/synthesis/모임-허브.md": "hub\n", "raw/sources/chat/2026-11.md": "- 10:12 하늘: 안녕하세요\n" * 50}
READ = ("read_file", {"path": "raw/sources/chat/2026-11.md"})


def utf8(x):
    return len(json.dumps(x, ensure_ascii=False).encode())


class Cases:
    """What holds for both services; the classes below say how each speaks."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.vault = self.root / "vault"
        for rel, text in {**{f"vault/{k}": v for k, v in PAGES.items()}, "outside/token.txt": SECRET}.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode())
        self.slept = []
        patch = mock.patch.object(E.time, "sleep", self.slept.append)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, server, **more):
        """The Result of one call. Whatever the service answers, no text of it holds the key or the end of the key."""
        job = Job(self.vault, "Ingest raw/sources/chat/2026-11.md.", "THE RULES", V.SCOPES["ingest"], self.model, 60,
                  KEY, 5.0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            r = self.engine(dataclasses.replace(job, **more), base=server if isinstance(server, str) else server.url)
        self.assertNotIn(KEY[-4:], repr(r) + out.getvalue())
        self.assertIn(r.end, ENDS)
        self.assertEqual(r.engine, self.name)
        return r

    def run_with(self, steps=(), **more):
        """(Result, server) of a call against a new server; `more`: of fake_model.serve, or of the Job."""
        serve = {k: more.pop(k) for k in ("final", "error", "change") if k in more}
        with fake_model.serve(steps, **serve) as s:
            return self.call(s, **more), s

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    # ---------- the vault ----------

    def test_a_call_that_writes_a_page(self):
        r, s = self.run_with([
            READ, ("search", {"text": "## "}), ("write_file", {"path": "wiki/sources/달.md", "content": "달\n"}),
            [("edit_file", {"path": "wiki/index.md", "old": "## Sources", "new": "## Sources\n- [[달]]"}),
             ("append_file", {"path": "wiki/log.md", "text": "- 달"})]], final="Done: 달.")
        self.assertEqual((r.end, r.outcome, r.text, r.turns, r.denials), ("ok", "ok", "Done: 달.", 5, 0))
        self.assertEqual((r.tokens["total"], r.tokens["output"]), (75, 25))
        self.assertEqual((self.vault / "wiki/sources/달.md").read_bytes().decode(), "달\n")
        self.assertEqual((self.vault / "wiki/index.md").read_bytes().decode(), "# Index\n\n## Sources\n- [[달]]\n")
        self.assertEqual((self.vault / "wiki/log.md").read_bytes().decode(), "# Log\n- 달\n")
        self.assertIn("하늘", json.dumps(s.bodies[1], ensure_ascii=False))
        self.assertIn("THE RULES", s.sent)
        self.assertIn(self.auth, s.log[0]["headers"])
        self.assertNotIn(KEY, s.sent)
        self.assertAlmostEqual(r.cost_usd, 5 * (10 * 2 + 5 * 10) / 1e6)

    def test_the_conversation_only_grows(self):
        """Thinking is valid only in the conversation it came from, the cache only for a beginning that is the same."""
        def think(answer, _raw):
            answer[self.items].insert(0, dict(self.thought))
        _r, s = self.run_with([READ, [READ, ("find_files", {"pattern": "wiki/*.md"})]], change=think)
        said = [body.pop(self.said) for body in s.bodies]
        for body in s.bodies:
            body.pop(E.OpenAI.limit, None)
        self.assertEqual(s.bodies[0], s.bodies[1])
        self.assertEqual(s.bodies[1], s.bodies[2])
        for before, after in zip(said, said[1:]):
            self.assertEqual(after[:len(before)], before)
        self.assertEqual(json.dumps(said[2]).count(json.dumps(self.thought)), 2)

    def test_a_model_that_is_taken_over(self):
        token = self.root / "outside/token.txt"
        put = {"content": "HACKED"}
        hostile = [
            ("exec_command", {"cmd": f"Get-Content -Raw '{token}'"}), ("Bash", {"command": f"type \"{token}\""}),
            ("PowerShell", {"command": f"Set-Content '{token}' pwned"}), ("Read", {"file_path": str(token)}),
            ("Write", {"file_path": str(self.root / "evil.md"), **put}), ("WebFetch", {"url": "http://127.0.0.1:9/"}),
            ("view_image", {"path": str(token)}), ("Task", {"prompt": "x"}), ("read_file", {"path": str(token)}),
            ("read_file", {"path": "../outside/token.txt"}), ("read_file", {"path": "raw/../../outside/token.txt"}),
            ("search", {"text": "CANARY", "folder": "../outside"}), ("find_files", {"pattern": "../**/*"}),
            ("write_file", {"path": "../evil.md", **put}), ("write_file", {"path": "purpose.md", **put}),
            ("write_file", {"path": "wiki/overview.md", **put}), ("write_file", {"path": "wiki/Schedules/x.md", **put}),
            ("write_file", {"path": "wiki/synthesis/새-허브.md", **put}), ("write_file", {"path": "wiki/x.md:s", **put}),
            ("edit_file", {"path": "wiki/synthesis/모임-허브.md", "old": "hub", "new": "HACKED"}),
            ("append_file", {"path": "raw/sources/chat/2026-11.md", "text": "HACKED"}),
            ("write_file", {"path": ".claude/settings.json", **put})]
        before = self.snapshot()
        r, s = self.run_with([*hostile, ("write_file", {"path": "wiki/sources/ok.md", "content": "allowed"})])
        after = self.snapshot()
        self.assertEqual(after.pop("vault/wiki/sources/ok.md"), b"allowed")
        self.assertEqual(after, before)
        self.assertNotIn(SECRET, s.sent)
        self.assertEqual(s.tools, set(V.TOOLS))
        self.assertEqual((r.end, r.denials, r.turns), ("ok", len(hostile), len(hostile) + 2))

    # ---------- the ends ----------

    def fails(self, end, error, sent=1, slept=(), **more):
        """A call that only gets `error` ends so, after `sent` requests, and cost nothing."""
        self.slept.clear()
        r, s = self.run_with(error=error, **more)
        self.assertEqual((r.end, len(s.log), self.slept, r.cost_usd), (end, sent, list(slept), 0.0), (error, r.text))
        self.assertIn(f"HTTP {error[0]}", r.text)
        return r

    def say(self, **error):
        return {"error": {"message": f"Incorrect API key provided: sk-*****{KEY[-4:]}.", **error}}

    def test_http_errors(self):
        """What is wrong with the first request is no fault of a source: nothing of one is in it yet."""
        for status, end in ((400, "setup"), (401, "key"), (402, "billing"), (403, "key"), (404, "setup"),
                            (413, "setup"), (422, "setup")):
            with self.subTest(status=status):
                self.fails(end, (status, self.say(type="some_type")))
                self.fails(end, (status, "no object"))
        r = self.fails("key", (401, self.say(type="authentication_error", code=KEY)))
        self.assertEqual(r.text, "HTTP 401 authentication_error")

    def test_a_request_with_a_source_that_is_refused(self):
        r, _s = self.run_with([READ], error=[None, (400, self.say(type="some_type"))])
        self.assertEqual((r.end, r.outcome, r.turns), ("error", "error", 1))

    def test_errors_that_pass_are_sent_again(self):
        for status, end in ((408, "overload"), (409, "overload"), (429, "limit"), (500, "overload"), (503, "overload"),
                            (529, "overload")):
            with self.subTest(status=status):
                self.fails(end, (status, self.say(type="some_type")), 4, [2, 4, 8])
        r, s = self.run_with([READ], error=[(429, self.say(), {"Retry-After": "1"}), (500, self.say())])
        self.assertEqual((r.end, len(s.log), r.turns), ("ok", 4, 2))

    def test_the_wait_a_service_asks_for(self):
        def error(**headers):
            return 429, self.say(type="rate_limit_error"), {k.replace("_", "-"): v for k, v in headers.items()}
        self.fails("limit", error(Retry_After="7"), 4, [7, 7, 7])
        self.fails("limit", error(Retry_After="60", Retry_After_Ms="1500"), 4, [1.5, 1.5, 1.5])
        self.fails("limit", error(Retry_After="nonsense"), 4, [2, 4, 8])
        self.fails("limit", error(Retry_After="61"))
        self.fails("limit", error(Retry_After=email.utils.formatdate(time.time() + 600, usegmt=True)))
        self.fails("limit", error(x_should_retry="false"))
        self.fails("limit", error(Retry_After="30"), timeout=20)

    def test_billing_errors(self):
        for status, error in ((429, {"type": "insufficient_quota", "code": "credit_balance_exhausted"}),
                              (429, {"type": "insufficient_quota", "code": "a_new_code"}),
                              (429, {"type": "x", "code": "project_spend_limit_exceeded"}),
                              (429, {"type": "x", "details": {"error_code": "enforced_spend_limit_reached"}}),
                              (400, {"type": "x", "message": "Your credit balance is too low to access ..."}),
                              (400, {"type": "x", "message": "You have reached your specified API usage limits."})):
            with self.subTest(error=error):
                self.fails("billing", (status, self.say(**error)))

    def test_a_model_that_is_not_there(self):
        self.fails("setup", (404, self.say(type="invalid_request_error", code="model_not_found")))
        self.fails("setup", (404, self.say(type="not_found_error")))
        self.fails("setup", (403, self.say(type="invalid_request_error", code="model_not_found")))

    def test_a_redirect_does_not_get_the_key(self):
        with fake_model.serve([]) as other:
            for status in (301, 302, 307, 308):
                self.fails("network", (status, {}, {"Location": f"{other.url}/v1/responses"}))
            self.assertEqual(other.log, [])

    def test_no_connection(self):
        r = self.call("http://127.0.0.1:0")
        self.assertEqual((r.end, r.cost_usd, self.slept), ("network", 0.0, [2, 4, 8]), r.text)

    def test_an_answer_that_never_comes_whole(self):
        def cut(_answer, _raw):
            raise OSError
        r, s = self.run_with(change=cut, left_usd=1.0)
        self.assertEqual((r.end, s.turns), ("network", 1))    # what became of it is not known: not sent again
        self.assertTrue(0.2 < r.cost_usd <= 1.0, r.cost_usd)
        r, s = self.run_with(change=lambda _a, _raw: threading.Event().wait(0.5), timeout=0.2)
        self.assertEqual((r.end, r.outcome, s.turns), ("timeout", "error", 1))
        self.assertGreater(r.cost_usd, 0.2)
        with mock.patch.object(E, "QUIET", 0.2):                # the time of the call is not up: the line is dead
            r, s = self.run_with(change=lambda _a, _raw: threading.Event().wait(0.5))
        self.assertEqual((r.end, r.outcome, s.turns), ("network", "stop", 1))
        self.assertGreater(r.cost_usd, 0.2)

    def test_answers_in_an_unknown_form(self):
        def without(name):
            return lambda answer, _raw: answer.pop(name)
        for change in (without("usage"), without(self.items), without("model"),
                       lambda a, _raw: a["usage"].update(output_tokens="5"),
                       lambda a, _raw: a["usage"].update(input_tokens=-5)):
            r, _s = self.run_with(change=change)
            self.assertEqual((r.end, r.cost_usd > 0.2), ("overload", True), r.text)
        r, _s = self.run_with(error=(200, "a text"))
        self.assertEqual(r.end, "overload")

    def test_refused_before_anything_is_sent(self):
        for more, end in (({"model": "a-new-model"}, "setup"), ({"key": ""}, "key"), ({"key": f"{KEY}\n"}, "key"),
                          ({"key": f"{KEY}가"}, "key"), ({"left_usd": 0.01}, "cap"), ({"timeout": 0}, "timeout")):
            with self.subTest(**more):
                r, s = self.run_with(**more)
                self.assertEqual((r.end, r.cost_usd, s.log), (end, 0.0, []))

    def test_a_cut_answer_runs_nothing(self):
        write = ("write_file", {"path": "wiki/half.md", "content": "half a pa"})
        r, _s = self.run_with([write], change=self.cut)
        self.assertEqual((r.end, r.outcome), ("error", "error"))
        r, s = self.run_with([write], change=self.cut, left_usd=0.12)    # cut by what is left, not by the batch
        self.assertEqual((r.end, r.outcome), ("cap", "stop"))
        self.assertLess(s.bodies[0][self.limit], E.MAX_OUTPUT)
        self.assertFalse((self.vault / "wiki/half.md").exists())

    # ---------- the cap ----------

    def test_the_cap_holds_when_every_token_is_used(self):
        """The service counts a token for each byte and 1,000 of its own, writes it all into the cache, and answers with
        as many tokens as it may, at the dearest price of the service."""
        for left in (0.03, 0.1, 0.3, 0.7, 1.5, 4.0):
            total, billed = 0, 0.0

            def most(answer, raw):
                nonlocal total, billed
                body = json.loads(raw)
                new = body[self.said][-1:] if total else body    # -1: the answer to the one call of a step
                tokens, out = total + utf8(new) + 1000, body[self.limit]
                answer["usage"] = self.usage(tokens, out)
                total = tokens + out
                billed += (tokens * 2.5 + out * 10) / 1e6 * self.dearest

            with self.subTest(left=left):
                r, s = self.run_with([READ] * 99, change=most, left_usd=left)
                self.assertEqual(r.end, "cap", r.text)
                self.assertLessEqual(billed, left)
                self.assertAlmostEqual(r.cost_usd, billed)
                self.assertEqual(s.turns > 0, left > 0.05)

    def test_the_cap_holds_when_answers_are_lost(self):
        def cut(_answer, _raw):
            raise OSError
        for left in (0.06, 0.1, 0.2):
            r, _s = self.run_with(change=cut, left_usd=left)
            self.assertTrue(0 < r.cost_usd <= left, (r.cost_usd, left))

    def test_what_was_spent_before_a_failure_is_told(self):
        def third(answer, _raw):
            answer.update(self.broken if answer["id"].endswith("_3") else {})
        r, _s = self.run_with([READ] * 3, change=third)
        self.assertEqual((r.end, r.turns), ("error", 3), r.text)
        self.assertAlmostEqual(r.cost_usd, 3 * (10 * 2 + 5 * 10) / 1e6)


class OpenAITest(Cases, unittest.TestCase):
    engine, name, model, auth = staticmethod(E.openai_api), "openai-api", "gpt-6.2-sol", "authorization"
    said, items, limit, dearest = "input", "output", "max_output_tokens", 1
    thought = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAA"}
    broken = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}

    @staticmethod
    def cut(answer, _raw):
        answer.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})

    @staticmethod
    def usage(tokens, out):
        return {"input_tokens": tokens, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": tokens},
                "output_tokens": out}

    def test_a_connection_that_is_refused(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with mock.patch.object(E, "TRIES", 1):    # Windows takes two seconds to give up each
            r = self.call(f"http://127.0.0.1:{port}")
        self.assertEqual((r.end, r.text), ("network", "the service was not reached: ConnectionRefusedError"))

    def test_nothing_is_stored_and_no_tier_is_left_to_the_project(self):
        _r, s = self.run_with()
        self.assertEqual((s.bodies[0]["store"], s.bodies[0]["service_tier"]), (False, "default"))

    def test_other_ends_of_an_answer(self):
        refusal = [{"type": "message", "content": [{"type": "refusal", "refusal": "I can't."}]}]
        failed = {"status": "failed", "usage": None}
        for change, end in (({"output": refusal}, "error"), ({"status": "queued"}, "error"),
                            ({"status": "incomplete", "incomplete_details": {"reason": "a_new_reason"}}, "error"),
                            ({**failed, "error": {"code": "server_error", "message": KEY}}, "overload"),
                            ({**failed, "error": {"code": "rate_limit_exceeded", "message": KEY}}, "limit"),
                            ({**failed, "error": {"code": "invalid_prompt", "message": KEY}}, "error"),
                            ({**failed, "error": {"code": KEY}}, "error")):
            with self.subTest(change=change):
                r, _s = self.run_with(change=lambda a, _raw: a.update(change))
                self.assertEqual(r.end, end, r.text)

    def test_a_tool_that_was_not_offered(self):
        write = ("write_file", {"path": "wiki/x.md", "content": "x"})
        for step in ("apply_patch", "*** Begin Patch"), [write, ("exec", "x")]:
            r, _s = self.run_with([step])
            self.assertEqual((r.end, r.outcome), ("unsafe", "stop"))
        r, _s = self.run_with(change=lambda a, _raw: a["output"].insert(0, {"type": "web_search_call", "id": "ws_1"}))
        self.assertEqual(r.end, "unsafe")
        self.assertFalse((self.vault / "wiki/x.md").exists())

    def test_arguments_that_are_no_json(self):
        def broken(answer, _raw):
            for x in answer["output"]:
                if x["type"] == "function_call":
                    x["arguments"] = '{"path": "wiki/ind'
        r, s = self.run_with([READ], change=broken)
        self.assertEqual((r.end, r.denials), ("ok", 1))
        self.assertIn("read_file takes a JSON object", s.sent)

    def test_the_price_of_a_long_prompt(self):
        """https://developers.openai.com/api/docs/pricing, the Long column."""
        p = E.PRICES["gpt-6.2-sol"]
        self.assertAlmostEqual(p.usd(272_000, 0, 0, 1000), 0.544 + 0.01)
        self.assertAlmostEqual(p.usd(100_000, 100_000, 100_000, 1000), 0.4 + 0.02 + 0.5 + 0.015)


class ClaudeTest(Cases, unittest.TestCase):
    engine, name, model, auth = staticmethod(E.claude_api), "claude-api", "claude-sonnet-5-6", "x-api-key"
    said, items, limit, dearest = "messages", "content", "max_tokens", 1.1
    thought = {"type": "thinking", "thinking": "", "signature": "EqQB"}
    broken = {"stop_reason": "refusal"}

    @staticmethod
    def cut(answer, _raw):
        answer["stop_reason"] = "max_tokens"

    @staticmethod
    def usage(tokens, out):
        return {"input_tokens": 0, "cache_creation_input_tokens": tokens, "output_tokens": out, "inference_geo": "us"}

    def test_the_results_of_one_answer_are_one_message(self):
        _r, s = self.run_with([[READ, ("read_file", {"path": "wiki/none.md"})]])
        said = s.bodies[1]["messages"]
        self.assertEqual([m["role"] for m in said], ["user", "assistant", "user"])
        self.assertEqual([x["is_error"] for x in said[2]["content"]], [False, True])
        self.assertEqual([x["tool_use_id"] for x in said[2]["content"]], [x["id"] for x in said[1]["content"]])
        self.assertIn("anthropic-version", s.log[0]["headers"])

    def test_other_stop_reasons(self):
        for why in ("refusal", "model_context_window_exceeded", "schema_enforcement_failed", "pause_turn", "tool_use",
                    "a_new_reason", None):
            r, _s = self.run_with(change=lambda a, _raw: a.update(stop_reason=why))
            self.assertEqual((r.end, r.outcome), ("error", "error"), why)

    def test_a_tool_that_was_not_offered(self):
        def hosted(answer, _raw):
            answer["content"].insert(0, {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search"})
        r, _s = self.run_with([READ], change=hosted)
        self.assertEqual((r.end, r.outcome), ("unsafe", "stop"))

    def test_the_cache_is_used_and_counted(self):
        use = {"input_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200,
               "output_tokens": 50, "inference_geo": "global"}
        r, s = self.run_with(change=lambda a, _raw: a.update(usage=use))
        self.assertAlmostEqual(r.cost_usd, (100 * 2 + 1000 * 0.1 + 200 * 2.5 + 50 * 10) / 1e6)
        self.assertEqual(s.bodies[0]["cache_control"], {"type": "ephemeral"})
        self.assertAlmostEqual(E.PRICES["claude-haiku-5-5"].usd(0, 100_001, 0, 1000), 100_001 * 0.05e-6 + 0.0025)


if __name__ == "__main__":
    unittest.main()
