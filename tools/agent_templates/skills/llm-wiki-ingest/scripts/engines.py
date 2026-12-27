r"""The engines an ingest or digest run can use, which of them the owner allows for each vault, and the session of one
run (open_session). Nothing changes engine by itself: a run whose engine may not be used is refused, not given another.

python -s -B engines.py                                           the engines, and what each vault uses and may use
python -s -B engines.py allow --vault V ENGINE [--confirm NAME]   let V use ENGINE. The first time for an engine it says
                                                                  which company gets what, and takes the company's name
                                                                  typed back (or as NAME)
python -s -B engines.py deny --vault V ENGINE                     no longer
python -s -B engines.py use --vault V ENGINE [--model M]          the engine of V's runs from now on, and its model
python -s -B engines.py cap USD                                   what one run of an API engine may cost
  V        second-brain, or dev-brain, which also stands for the project vaults
  ENGINE   a name in ENGINES

Settings: <data>\jobs\engines.json {"v": 1, "vaults": {vault: {"engine", "allowed": [engine]}}, "confirmed": {engine:
time}, "cap_usd", "models": {engine: model}}. Without the file, and in any other vault, there is claude-code only, which
needs no confirmation: a run used it before there was a choice. A file that cannot be read, or names an engine that is
not in ENGINES, refuses every run. The key of an API engine is the content of <data>\keys\<engine>.txt, never a variable
of the environment; nothing prints it.

Exit codes: 0 | 2 refused, the reason on stderr."""
import argparse
import dataclasses
import datetime
import json
import os
import pathlib
import sys
from collections.abc import Callable

import engine_api
import engine_cli
import source_draft
from engine_types import Job, Result
from vault_tools import SCOPES, write

DATA = pathlib.Path.home() / "llm-wiki-data"
SKILL = pathlib.Path(__file__).resolve().parents[1] / "SKILL.md"
VAULTS = ("second-brain", "dev-brain")
PROJECT_VAULT = ".dev-brain"     # the name of every project vault: its pages were dev-brain's, and so is its row
DEFAULT = "claude-code"
CAP_USD = 1.0
CALL_TIMEOUT = 1800
SENT = ("정리할 원본의 글(메시지, 메일, 문서, Claude Code 대화)과 정리에 필요한 위키 페이지. 다른 사람이 쓴 글도 그대로 "
        "보냅니다.")


@dataclasses.dataclass(frozen=True)
class Engine:
    """`data` is what the owner should know about how the company may use what it gets, one sentence. `billed`: each use
    is paid for with an API key, up to the cap of a run; the others use the plan the CLI is signed in to. `locked` says
    why it cannot be chosen yet."""
    label: str
    company: str
    country: str
    data: str
    billed: bool
    model: str
    call: Callable[[Job], Result]
    locked: str = ""


# `data` as the companies' pages said on 2026-12-24:
# code.claude.com/docs/en/data-usage, privacy.claude.com/en/articles/7996866, 7996868 and 10023548;
# help.openai.com/en/articles/5722486 and 7730893, developers.openai.com/api/docs/guides/your-data;
# antigravity.google/terms.
ENGINES = {
    "claude-code": Engine(
        "Claude Code", "Anthropic", "미국",
        "Claude 계정의 모델 개선 설정이 켜져 있으면 보낸 글을 모델 학습에 쓰고 최대 5년 보관하며, 꺼져 있으면 30일 보관합니다"
        "(정책 위반으로 표시된 글은 더 오래).", False, "sonnet", engine_cli.claude_code),
    "codex": Engine(
        "Codex", "OpenAI", "미국",
        "개인용 ChatGPT 요금제에서는 ChatGPT 설정의 데이터 제어에서 'Improve the model for everyone'을 끄지 않으면 보낸 글을 "
        "모델 학습에 쓸 수 있습니다.", False, "gpt-6.2-sol", engine_cli.codex),
    "agy": Engine(
        "Antigravity", "Google", "미국",
        "Antigravity 설정에서 'Enable Telemetry'를 끄지 않으면 보낸 글을 제품과 AI 모델 개선에 쓰고, Google 직원과 협력업체가 "
        "읽을 수 있습니다.", False, "gemini-4-neon-high", engine_cli.agy,
        locked="실제 실행으로 아직 확인하지 않은 엔진입니다."),
    "claude-api": Engine(
        "Claude API", "Anthropic", "미국",
        "따로 동의하지 않으면 보낸 글을 모델 학습에 쓰지 않고 30일 안에 지웁니다(정책 위반으로 표시된 글은 더 오래 보관).",
        True, "claude-sonnet-5-6", engine_api.claude_api),
    "openai-api": Engine(
        "OpenAI API", "OpenAI", "미국",
        "따로 동의하지 않으면 보낸 글을 모델 학습에 쓰지 않고, 악용을 감시하는 기록에 최대 30일 보관합니다(법이나 피해 방지에 "
        "필요하면 더 오래).", True, "gpt-6.2-sol", engine_api.openai_api),
}


class Refused(Exception):
    """A run that may not begin, or a change of the settings that may not be made. `code` is for run.log and the
    progress screen (the end that `ready` of a CLI gives, else a word of its own), `text` for the owner."""

    def __init__(self, code, text, engine=""):
        super().__init__(text)
        self.code, self.text, self.engine = code, text, engine


# ---------- the settings ----------

def _path(data):
    return data / "jobs" / "engines.json"


def _unset():
    return {"v": 1, "vaults": {v: {"engine": DEFAULT, "allowed": [DEFAULT]} for v in VAULTS}, "confirmed": {},
            "cap_usd": CAP_USD, "models": {}}


def load(data):
    """The settings of a data folder, whole: what its file leaves out is as without a file."""
    s, p, why = _unset(), _path(data), "내용이 맞지 않습니다"
    try:
        found = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return s
    except (OSError, ValueError) as e:
        found, why = None, type(e).__name__
    if not _sound(found):
        raise Refused("settings", f"엔진 설정 파일을 읽지 못했습니다({why}): {p}. 파일을 고치거나, 지우고 다시 설정하세요. 파일이 "
                                  "없으면 Claude Code만 씁니다.")
    return {**s, **found, "vaults": {**s["vaults"], **found.get("vaults", {})}}


def _sound(s):
    try:
        rows, models = s.get("vaults", {}), s.get("models", {})
        named = [*s.get("confirmed", {}).keys(), *models.keys(),
                 *(x for r in rows.values() for x in (r["engine"], *r["allowed"]))]
        return (s["v"] == 1 and rows.keys() <= set(VAULTS) and set(named) <= ENGINES.keys()
                and all(isinstance(r["allowed"], list) for r in rows.values())
                and all(isinstance(m, str) and m for m in models.values())
                and 0 < s.get("cap_usd", CAP_USD) < float("inf"))
    except (AttributeError, KeyError, TypeError):
        return False


def _save(data, s):
    p = _path(data)
    p.parent.mkdir(parents=True, exist_ok=True)
    write(p, json.dumps(s, ensure_ascii=False, indent=1).encode("utf-8"))


def _known(engine):
    """The row of an engine that can be chosen."""
    if engine not in ENGINES:
        raise Refused("unknown", f"모르는 엔진입니다: {engine}. 쓸 수 있는 이름: {', '.join(ENGINES)}", engine)
    if ENGINES[engine].locked:
        raise Refused("locked", f"{ENGINES[engine].label}: 아직 고를 수 없습니다. {ENGINES[engine].locked}", engine)
    return ENGINES[engine]


def unconfirmed(s, engine):
    """Whether the owner still has to confirm, by the settings `s`, that the sources may go to the company."""
    return engine != DEFAULT and engine not in s["confirmed"]


def _usable(s, vault, engine):
    """The row of an engine that the settings let the vault use."""
    e, row = _known(engine), s["vaults"][vault]
    if engine not in row["allowed"]:
        raise Refused("not-allowed", f"{e.label}: 이 위키에 허용하지 않은 엔진입니다.", engine)
    if unconfirmed(s, engine):
        raise Refused("not-confirmed", f"{e.label}: 글이 {e.company}({e.country})로 나가는 것을 아직 확인하지 않았습니다. "
                                       "engines.py allow로 확인하세요.", engine)
    return e


def _priced(engine, model):
    """No cap without a price."""
    if ENGINES[engine].billed and model not in engine_api.PRICES:
        raise Refused("no-price", f"{ENGINES[engine].label}: {model}의 가격을 몰라 비용 한도를 지킬 수 없습니다. 가격을 아는 "
                                  f"모델: {', '.join(engine_api.PRICES)}", engine)


def allow(data, vault, engine, confirm=""):
    """Let the vault use the engine. The first time for an engine, `confirm` is the name of its company, as the owner
    typed it below that company, its country, `data` and SENT."""
    s, e = load(data), _known(engine)
    if unconfirmed(s, engine):
        if confirm.strip().casefold() != e.company.casefold():
            raise Refused("not-confirmed", f"{e.label}: 회사 이름({e.company})을 그대로 입력해야 허용합니다. 바뀐 것은 없습니다.", engine)
        s["confirmed"][engine] = datetime.datetime.now().isoformat(timespec="seconds")
    if engine not in s["vaults"][vault]["allowed"]:
        s["vaults"][vault]["allowed"].append(engine)
    _save(data, s)


def deny(data, vault, engine):
    """The vault may not use the engine. When it is the one its runs use, they are refused until `use` names another."""
    s = load(data)
    _known(engine)
    s["vaults"][vault]["allowed"] = [x for x in s["vaults"][vault]["allowed"] if x != engine]
    _save(data, s)


def use(data, vault, engine, model=None):
    """The engine of the vault's runs from now on; `model` is the engine's in every vault."""
    s = load(data)
    _usable(s, vault, engine)
    if model:
        _priced(engine, model)
        s["models"][engine] = model
    s["vaults"][vault]["engine"] = engine
    _save(data, s)


def set_cap(data, usd):
    if not 0 < usd < float("inf"):
        raise Refused("cap", "비용 한도는 0보다 큰 금액이어야 합니다.")
    _save(data, {**load(data), "cap_usd": usd})


# ---------- a run ----------

def _rules():
    """Only the skill sections for this job. A renamed or missing section must never silently drop a rule."""
    sections = {}
    for block in SKILL.read_text(encoding="utf-8").split("\n## ")[1:]:
        title, _, body = block.partition("\n")
        if title in sections or not body.strip():
            raise Refused("setup", f"SKILL.md의 섹션이 중복되거나 비어 있습니다: {title}")
        sections[title] = "## " + block.strip()
    jobs = {"ingest": ("Ingest rules", "Headless batch run", "Oversize parts"), "digest": ("Digest run",)}
    rules = {}
    for name, titles in jobs.items():
        try:
            parts = [sections[t] for t in ("Headless calls", *titles, "Cautions")]
        except KeyError as e:
            raise Refused("setup", f"SKILL.md에 필요한 섹션이 없습니다: {e}") from e
        rules[SCOPES[name]] = "\n\n".join([f"# Second brain: {name.title()}", *parts])
    rules["draft"] = source_draft.INSTRUCTIONS
    rules["verify"] = source_draft.VERIFY
    return rules


class Session:
    """The calls of one run, all by one engine. `left_usd` is what those of an API engine may still cost: a call whose
    cost is not known counts as all of it. After an `unsafe` or `costly` end, or with nothing left, it makes no further
    call and gives a Result that says so."""

    def __init__(self, engine, model, key="", cap_usd=0.0):
        self.engine, self.model, self.left_usd, self._cap = engine, model, cap_usd, cap_usd
        self._key, self._over = key, None
        self._rules = _rules()
        self.can_draft = engine == "claude-code"

    def __call__(self, vault, text, scope, *, draft=False, verify=False):
        """The Result of one call: `text` in `vault`, with the tools of `scope`."""
        if self._over:
            return self._over
        e, whole = ENGINES[self.engine], self.left_usd == self._cap
        if (draft or verify) and (not self.can_draft or scope != SCOPES["ingest"]):
            raise ValueError("only Claude Code ingest can draft")
        rules = self._rules["verify" if verify else "draft" if draft else scope]
        r = e.call(Job(vault.resolve(), text, rules, scope, self.model, CALL_TIMEOUT, self._key,
                       self.left_usd, draft or verify))
        end = "costly" if r.end == "cap" and whole and r.turns else r.end
        r = dataclasses.replace(r, end=end, engine=self.engine, model=r.model or self.model)
        if e.billed:
            self.left_usd -= self.left_usd if r.cost_usd is None else r.cost_usd
        if r.end in ("unsafe", "costly") or e.billed and self.left_usd <= 0:
            self._over = Result("unsafe" if r.end == "unsafe" else "cap", "이 실행에서는 더 호출하지 않습니다.", self.engine,
                                r.model, cost_usd=0.0, turns=0)
        return r


def _place(vault):
    """(data folder, name of its row in the settings, "" for none) of a vault, by its own name or, for a link, the name
    of what it leads to. The settings are those of the folder the vault is in: a toy data folder has its own."""
    for p in (pathlib.Path(os.path.abspath(vault)), vault.resolve()):
        name = p.name.casefold()
        if name in VAULTS:
            return p.parent, name
        if name == PROJECT_VAULT:
            return DATA, "dev-brain"
    return DATA, ""


def choose(vault, engine=None, model=None):
    """The Session of a run in `vault`, by the settings unless `engine` or `model` says otherwise for this run; Refused
    when it may not be. Starts no program, so a CLI may still not be ready."""
    data, name = _place(vault)
    s, name = (load(data), name) if name else (_unset(), VAULTS[0])
    engine = engine or s["vaults"][name]["engine"]
    e = _usable(s, name, engine)
    model = model or s["models"].get(engine) or e.model
    if not e.billed:
        return Session(engine, model)
    key = _key(data, engine)
    _priced(engine, model)
    return Session(engine, model, key, s["cap_usd"])


def open_session(vault, engine=None, model=None):
    """choose, and the CLI is ready."""
    session = choose(vault, engine, model)
    if not ENGINES[session.engine].billed and (no := engine_cli.ready(session.engine)):
        raise Refused(no.end, no.text, session.engine)
    return session


def _key(data, engine):
    p = data / "keys" / f"{engine}.txt"
    try:
        key = p.read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        key = ""
    # http.client names the value of a header it does not take in its error, which would end up in run.log
    if not key or not all("!" <= c <= "~" for c in key):
        raise Refused("no-key", f"{ENGINES[engine].label}: API 키 파일이 없거나 비어 있거나, 키 말고 다른 것이 들어 있습니다: {p}", engine)
    return key


# ---------- the command line ----------

def _engine_line(name, e):
    cost = "쓴 만큼 청구" if e.billed else "로그인한 요금제 사용"
    return f"  {name:<12} {e.label}, {e.company}({e.country}), {cost}, 기본 모델 {e.model}" + (
        f"\n{'':15}아직 고를 수 없습니다: {e.locked}" if e.locked else "")


def _vault_line(data, vault):
    """What the vault uses and may use, and why a run would be refused now."""
    s = load(data)
    engine, allowed = s["vaults"][vault]["engine"], s["vaults"][vault]["allowed"]
    line = (f"  {vault + ':':<13} {ENGINES[engine].label} ({s['models'].get(engine) or ENGINES[engine].model}), "
            f"허용한 엔진: {', '.join(ENGINES[x].label for x in allowed) or '없음'}")
    try:
        choose(data / vault)
    except Refused as no:
        line += f"\n{'':16}지금은 실행이 거부됩니다. {no.text}"
    return line


def _notice(data, engine):
    e = ENGINES[engine]
    cost = f"{e.company} API 계정에 쓴 만큼 청구됩니다. 실행 한 번에 ${load(data)['cap_usd']:.2f}까지 씁니다." if e.billed \
        else f"{e.label}에 로그인한 요금제의 사용량을 씁니다. 한도를 넘으면 계정에 사 둔 크레딧을 쓸 수 있습니다."
    return f"{e.label}\n  받는 회사: {e.company} ({e.country})\n  보내는 것: {SENT}\n  쓰임새: {e.data}\n  비용: {cost}"


def _typed(company):
    try:
        return input(f"허용하려면 회사 이름({company})을 그대로 입력하세요: ")
    except EOFError:      # nobody is there
        return ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    for cmd in ("allow", "deny", "use"):
        p = sub.add_parser(cmd)
        p.add_argument("--vault", required=True, choices=VAULTS)
        p.add_argument("engine")
        if cmd == "allow":
            p.add_argument("--confirm", metavar="NAME")
        if cmd == "use":
            p.add_argument("--model")
    sub.add_parser("cap").add_argument("usd", type=float)
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        if a.cmd == "allow":
            confirm = a.confirm or ""
            e = _known(a.engine)
            if unconfirmed(load(DATA), a.engine):
                print(_notice(DATA, a.engine))
                confirm = _typed(e.company) if a.confirm is None else confirm
            allow(DATA, a.vault, a.engine, confirm)
        elif a.cmd == "deny":
            deny(DATA, a.vault, a.engine)
        elif a.cmd == "use":
            use(DATA, a.vault, a.engine, a.model)
        elif a.cmd == "cap":
            set_cap(DATA, a.usd)
        else:
            print("엔진", *(_engine_line(*x) for x in ENGINES.items()), sep="\n")
        s = load(DATA)
        print("위키", *(_vault_line(DATA, v) for v in ([a.vault] if "vault" in a else VAULTS)), sep="\n")
        print(f"API 엔진의 비용 한도: 실행 한 번에 ${s['cap_usd']:.2f}")
    except Refused as no:
        print(no.text, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
