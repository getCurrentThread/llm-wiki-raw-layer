"""A model on 127.0.0.1 for the engines' tests, as if a source had taken it over: whatever it is asked, it answers with
the next tool call of a script, and says `final` when the script is over. It speaks the OpenAI Responses, Anthropic
Messages and Gemini generateContent APIs, streamed or not, as the request asks.

    with fake_model.serve([("write_file", {"path": "wiki/overview.md", "content": "x"})]) as s:
        ...  # an engine whose base URL is s.url
    s.tools, s.sent, s.turns        # the tools it was offered, all it was sent, the answers it gave"""
import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a):
        pass

    def out(self, status, answer, headers=()):
        self.send(status, json.dumps(answer).encode(), "application/json", headers)

    def send(self, status, data, kind, headers=()):
        self.send_response(status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), **dict(headers)}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        self.out(200, {"data": [], "models": []})

    do_HEAD = do_GET

    def do_POST(self):
        s, raw = self.server, self.rfile.read(int(self.headers.get("Content-Length") or 0))
        packed = self.headers.get("Content-Encoding")
        if packed == "zstd":
            from compression import zstd    # Python 3.14's, and only a CLI packs so
            raw = zstd.decompress(raw)
        elif packed == "gzip":
            raw = gzip.decompress(raw)
        body, path = json.loads(raw or b"{}"), self.path.split("?")[0]
        with s.lock:
            # the names only: a CLI that is set up wrong sends its real sign-in here
            s.log.append({"path": self.path, "headers": sorted(k.lower() for k in self.headers)})
            error = s.error.pop(0) if isinstance(s.error, list) and s.error else s.error
        if path.endswith("/count_tokens"):
            self.out(200, {"input_tokens": 100})
        elif error:
            self.out(*error)
        elif path.endswith("/responses"):
            self.openai(body, raw)
        elif path.endswith("/messages"):
            self.anthropic(body, raw)
        elif "enerateContent" in path:
            self.gemini(body, raw)
        else:
            self.out(404, {"error": {"message": "no such path"}})

    def step(self, tools, body, raw):
        """(number of this answer, its tool calls); no calls once the script is over."""
        s = self.server
        with s.lock:
            s.tools |= set(tools)
            s.bodies.append(body)
            s.sent += raw.decode("utf-8", "replace")
            s.turns += 1
            step = s.steps[s.turns - 1] if s.turns <= len(s.steps) else []
            return s.turns, [step] if step and isinstance(step[0], str) else step

    def finish(self, answer, raw):
        if self.server.change:
            self.server.change(answer, raw)
        return answer

    def events(self, events):
        lines = (f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events)
        self.send(200, "".join(lines).encode(), "text/event-stream")

    def openai(self, body, raw):
        names = []
        for t in body.get("tools", []):
            names += [t.get("name") or t["type"], *(f"{t['name']}.{x.get('name')}" for x in t.get("tools", []))]
        n, calls = self.step(names, body, raw)
        output = [{"type": "message", "role": "assistant", "id": f"msg_{n}", "status": "completed",
                   "content": [{"type": "output_text", "text": self.server.final, "annotations": []}]}]
        if calls:
            output = [self.openai_call(f"{n}_{i}", *call) for i, call in enumerate(calls)]
        usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                 "output_tokens": 5, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}
        answer = self.finish({"id": f"resp_{n}", "object": "response", "model": body.get("model"), "error": None,
                              "status": "completed", "incomplete_details": None, "output": output, "usage": usage}, raw)
        if not body.get("stream"):
            return self.out(200, answer)
        items = [("response.output_item.done", {"output_index": i, "item": x}) for i, x in enumerate(answer["output"])]
        self.events([("response.created", {"response": {"id": answer["id"]}}), *items,
                     ("response.completed", {"response": {"id": answer["id"], "usage": answer["usage"]}})])

    def openai_call(self, n, name, args):
        if isinstance(args, str):    # a tool that takes a text and no JSON, as codex's apply_patch
            return {"type": "custom_tool_call", "id": f"ctc_{n}", "call_id": f"call_{n}", "name": name, "input": args}
        space, _, name = name.rpartition("::")
        return {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": name, "status": "completed",
                "arguments": json.dumps(args, ensure_ascii=False), **({"namespace": space} if space else {})}

    def anthropic(self, body, raw):
        n, calls = 0, []
        if body.get("tools") or body.get("max_tokens", 0) > 5000:    # not Claude Code's side calls, as for a title
            n, calls = self.step([t["name"] for t in body.get("tools", [])], body, raw)
        content = [{"type": "tool_use", "id": f"toolu_{n}_{i}", "name": name, "input": args}
                   for i, (name, args) in enumerate(calls)] or [{"type": "text", "text": self.server.final}]
        answer = self.finish({"id": f"msg_{n}", "type": "message", "role": "assistant", "model": body.get("model"),
                              "content": content, "stop_reason": "tool_use" if calls else "end_turn",
                              "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}, raw)
        if not body.get("stream"):
            return self.out(200, answer)
        events = [("message_start", {"message": {**answer, "content": [], "stop_reason": None}})]
        for i, x in enumerate(answer["content"]):
            if x["type"] == "tool_use":
                empty, delta = {"input": {}}, {"type": "input_json_delta", "partial_json": json.dumps(x["input"])}
            else:
                empty, delta = {"text": ""}, {"type": "text_delta", "text": x["text"]}
            events += [("content_block_start", {"index": i, "content_block": {**x, **empty}}),
                       ("content_block_delta", {"index": i, "delta": delta}), ("content_block_stop", {"index": i})]
        end = {"delta": {"stop_reason": answer["stop_reason"], "stop_sequence": None}, "usage": answer["usage"]}
        self.events([*events, ("message_delta", end), ("message_stop", {})])

    def gemini(self, body, raw):
        tools = [d for t in body.get("tools", [])
                 for d in t.get("functionDeclarations") or t.get("function_declarations", [])]
        calls = []
        if tools or "generationConfig" in body:
            _n, calls = self.step([d["name"] for d in tools], body, raw)
        parts = [{"functionCall": {"name": name, "args": args}} for name, args in calls]
        parts = parts or [{"text": self.server.final}]
        usage = {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}
        said = {"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}
        answer = self.finish({"candidates": [said], "usageMetadata": usage, "modelVersion": "fake"}, raw)
        if "stream" not in self.path:
            return self.out(200, answer)
        self.send(200, f"data: {json.dumps(answer)}\n\n".encode(), "text/event-stream")


class Server(ThreadingHTTPServer):
    def __init__(self, steps, final, error, change):
        super().__init__(("127.0.0.1", 0), Handler)
        self.steps, self.final, self.error, self.change = steps, final, error, change
        self.tools, self.bodies, self.sent, self.turns, self.log, self.lock = set(), [], "", 0, [], threading.Lock()
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def handle_error(self, *_a):
        """A client that hangs up, or a `change` that raises to cut the connection, is part of a test."""

    def __exit__(self, *_a):
        self.shutdown()
        self.server_close()


def serve(steps, final="done", error=None, change=None):
    """A running server. A step is one tool call (name, arguments) or a list of calls made in one answer. `error`:
    (status, JSON body[, headers]) answers every request, a list of them only the first ones. `change(answer, raw
    request)` edits an answer before it is sent."""
    return Server(list(steps), final, error, change)
