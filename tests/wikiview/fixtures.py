# -*- coding: utf-8 -*-
"""A toy data folder: two invented vaults with their raw sources and ingest state, no word of a real page. For a trial
by hand: python -s -B -m tests.wikiview.fixtures <folder>, then manage.py view --data <folder>.

What is where: broken, path, alias and self links in concepts/발표-준비; a heading link and Markdown constructs in
concepts/회의록-작성-규칙, a table in comparisons/노트앱-비교; a hostile page, concepts/위험한-글; a CRLF file, broken
frontmatter and 300 paragraphs in concepts/ too; a page without frontmatter in notes/; stubs with both kinds of
obsidian:// link in dev-brain's entities/; NOTICE has day headings, GUIDE none, CHAT a day over 2,000 lines, and
SESSION, which second-brain's sources/도구-대화 cites, is in dev-brain only. state.json is what the ingest runner makes
of these sources (ingest_runner.scan), one of each status, so its --dry-run agrees."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import wikiview  # noqa: F401 -- puts the skills' scripts on sys.path
import ingest_runner as runner

NOTICE = "mattermost/독서 모임 공지 (1a2b3c4d)/2026-11.md"
CHAT = "kakaotalk/독서 모임 잡담 (5e6f7a8b)/2026-10.md"
GUIDE = "manual/모임방-이용-안내.md"
SESSION = "claudecode/책장 도구 (9c8d7e6f)/2026-11.md"
LONG_DAY = 2500         # lines of CHAT's 2026-10-12
NODE = shutil.which("node")
HOME = "USERPROFILE" if os.name == "nt" else "HOME"         # the variable Path.home() goes by
LAMP = r"C:\toy\lamp\.dev-brain\wiki\entities\전등-도구"      # a page of a project vault, which is not there


def make(folder):
    """Write second-brain, dev-brain and jobs into `folder` and return it as a Path. FileExistsError, and nothing
    written, when one of them is there: they are the names of the real ones."""
    folder = Path(folder)
    for name in ("second-brain", "dev-brain", "jobs"):
        if (folder / name).exists():
            raise FileExistsError(f"{name} is already in the folder")
    for vault, pages, sources, state in (("second-brain", SECOND, SECOND_RAW, "ingest"),
                                         ("dev-brain", DEV, DEV_RAW, "ingest-dev")):
        root = folder / vault
        for rel, text in {"schema.md": SCHEMA, "purpose.md": f"# {vault}\n\n시험용으로 지어낸 vault입니다.\n",
                          **{f"wiki/{rel}": text for rel, text in pages.items()},
                          **{f"raw/sources/{rel}": text for rel, text in sources.items()}}.items():
            write(root / rel, text)
        _state(root, folder / "jobs" / state)
    crlf = folder / "second-brain/wiki/concepts/창문-줄바꿈.md"
    crlf.write_bytes(crlf.read_bytes().replace(b"\n", b"\r\n"))
    return folder


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def node(module, code, given):
    """What `code`, the body of a function in node that finds the module as `m` and `given`, returns."""
    script = ("const m = await import(process.argv[1]); let text = ''; for await (const part of process.stdin) text += part; "
              "const given = JSON.parse(text); console.log(JSON.stringify(await (async () => {\n" + code + "\n})()));")
    done = subprocess.run([NODE, "--input-type=module", "-e", script, module.as_uri()], input=json.dumps(given),
                          capture_output=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def page(type, title, body, tags="", related="", sources=(), **more):
    """The text of a page as an ingest call writes it."""
    front = {"type": type, "title": title, "created": "2026-11-02", "updated": "2026-11-20", "tags": f"[{tags}]",
             "related": f"[{related}]", "sources": json.dumps(list(sources), ensure_ascii=False), **more}
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in front.items()) + f"---\n\n{body.strip()}\n"


def raw(title, days):
    """The text of a chat source as `collect` renders it: {day: [line, ...]}."""
    return f'---\ntitle: "{title}"\nsource_app: "toy"\n---\n\n# {title}\n' + "".join(
        f"\n## {day}\n\n" + "".join(f"- {line}\n" for line in lines) for day, lines in days.items())


def obsidian(**where):
    """An obsidian:// link: vault= and file=, or path=, percent-encoded."""
    return "obsidian://open?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in where.items())


def _state(root, folder):
    """state.json as the runner writes it, a source per status, and a run.log of each kind of line."""
    folder.mkdir(parents=True)
    state = runner.load_state(folder)
    runner.scan(root, state)
    done = {"status": "done", "attempts": 0, "at": "2026-11-20T03:04:05"}
    for rel, entry in state["files"].items():
        if rel in (NOTICE, GUIDE, SESSION):
            entry.update(done)
        elif rel == CHAT:
            entry.update(parts_done=1, page="독서-모임-잡담.md", at="2026-11-21T03:10:00")
        elif rel.startswith("gdrive/"):
            entry.update(status="failed", attempts=runner.MAX_ATTEMPTS, at="2026-11-21T03:20:00")
    runner.save_state(folder, state)
    call = {"time": "2026-11-20T03:04:05", "kind": "batch", "outcome": "ok", "files": 2, "done": 2, "not_done": [],
            "restored": [], "restored_pages": 0, "rc": 0, "timeout": False, "cost_usd": 0.31, "turns": 24,
            "seconds": 58, "denials": 0, "result": "두 문서를 정리했습니다."}
    run = {"time": "2026-11-20T03:04:09", "kind": "run", "pending_files": 2, "pending_by_app": {"mattermost": 2},
           "batches": 1, "done": 0, "done_without_page": 0,
           "oversize": {"files": 1, "parts": 2, "parts_done": 0, "files_done": 0}, "ran": 1, "files_done": 2,
           "parts_done": 0, "outcomes": {"ok": 1}, "hub_sync": {"rc": 0, "added": 1, "pending": 0, "placed": []},
           "lint": {"touched": 5, "counts": {"orphan": 1}, "broken": []}}
    for record in (
            call, run,
            {**call, "time": "2026-11-21T03:10:00", "kind": "part", "part": "1/2", "file_done": 0, "files": 1,
             "done": 1},
            {**call, "time": "2026-11-21T03:20:00", "outcome": "error", "files": 1, "done": 0, "rc": 1,
             "restored_pages": 1},
            {**run, "time": "2026-11-21T03:20:04", "ran": 2, "files_done": 0, "parts_done": 1,
             "outcomes": {"ok": 1, "error": 1}},
            {"status": "error", "traceback": "Traceback (most recent call last):\nOSError: toy",
             "time": "2026-11-22T03:00:01", "kind": "run"}):
        runner.log(folder, record)


SCHEMA = """# Wiki Schema

## Page Types

| Type | Directory | Purpose |
|------|-----------|---------|
| entity | wiki/entities/ | Named things |
| concept | wiki/concepts/ | Ideas and techniques |
| source | wiki/sources/ | One page per source |
| query | wiki/queries/ | Questions |
| comparison | wiki/comparisons/ | Side by side |
| synthesis | wiki/synthesis/ | Summaries across pages |
| schedule | wiki/schedules/ | Written by a script |
| worklog | wiki/worklogs/ | One Claude Code session |
| digest | wiki/digests/ | One project's month |
| overview | wiki/ | One per vault |

## Naming Conventions

- Files: `kebab-case.md`; Korean stays as it is.
"""

SECOND = {
    "index.md": """# Wiki Index

## Entities
- [[entities/달빛-독서회|달빛 독서회]] — 매주 책을 읽는 모임
- [[entities/홍길동|홍길동]] — 모임의 총무
- [[entities/모임방|모임방]] — 모임이 열리는 방

## Concepts
- [[concepts/회의록-작성-규칙|회의록 작성 규칙]] — 기록하는 순서와 형식
- [[concepts/발표-준비|발표 준비]] — 발표 전에 할 일
- [[concepts/간격-반복|Spaced repetition]] — 복습 간격 늘리기
- [[entities/긴-문서|긴 문서]] — 문단 300개 (색인의 폴더가 틀린 줄)

## Sources
- [[sources/독서-모임-공지|독서 모임 공지]] — 11월 공지 요약

## Queries
- [[queries/발표-순서는-어떻게-정하나-2026-11-20-090000|발표 순서는 어떻게 정하나]]

## Comparisons
- [[comparisons/노트앱-비교|노트앱 비교]]

## Synthesis
- [[synthesis/독서-모임-허브|독서 모임 허브]]
- [[concepts/발표-준비|발표 준비]] — 두 번째로 적힌 줄

## Schedules
- [[schedules/일간-일정|일간 일정]]
""",
    "log.md": """# Wiki Log

## [2026-11-20] ingest | 독서 모임 공지

- [[sources/독서-모임-공지]], [[entities/달빛-독서회]] 작성

## [2026-11-20] query | 발표 순서는 어떻게 정하나

- [[queries/발표-순서는-어떻게-정하나-2026-11-20-090000]] 저장
""",
    "overview.md": page("overview", "개요", "# 개요\n\n[[달빛-독서회]]의 기록을 모은 시험용 vault입니다."),
    "entities/달빛-독서회.md": page("entity", "달빛 독서회", """
# 달빛 독서회

매주 화요일에 [[모임방]]에서 모이는 독서 모임이다. 총무는 [[홍길동]]이 맡는다.

## 일정

- 2026-11-03: 첫 모임. [[회의록-작성-규칙|회의록 규칙]]을 정했다.
- 2026-11-05: [[발표-준비]]를 나눠 맡았다.
- 2026-12-31: 공지에 없는 날짜다.
""", "모임, 독서", "홍길동, 모임방, 없는-쪽", [NOTICE, CHAT]),
    "entities/홍길동.md": page("entity", "홍길동", "# 홍길동\n\n[[달빛-독서회]]의 총무. 회의록을 모아 둔다.", "사람", "달빛-독서회", [NOTICE]),
    "entities/모임방.md": page("entity", "모임방", """
# 모임방

여섯 명이 앉는 방이다. 예약은 하루 전까지 받는다. [이용 안내](https://example.com/room?id=1&lang=ko)를 따른다.
""", "장소", "달빛-독서회", [GUIDE]),
    "concepts/회의록-작성-규칙.md": page("concept", "회의록 작성 규칙", """
# 회의록 작성 규칙

모임이 끝난 날에 **회의록을** 올린다. *늦어도* 다음 날 정오까지다. `[[코드-안의-링크]]`는 링크가 아니다.

1. 날짜와 참석자를 적는다.
2. 결정을 적는다.
   - 누가 하는지
   - 언제까지 하는지
     - 날짜는 2026-11-05처럼 쓴다
3. [[홍길동]]에게 보낸다.

- [x] 양식 만들기
- [ ] 지난달 회의록 정리
  - [ ] 빠진 날짜 찾기

> 결정이 없는 모임도 기록한다.
>
> 두 번째 문단이다.

```python
# [[이것도-링크가-아니다]]
print("회의록")
```

---

자세한 순서는 [[concepts/발표-준비#순서|발표 준비의 순서]]를 본다.
""", "기록, 모임", "발표-준비, 달빛-독서회", [NOTICE, "concepts/발표-준비.md"]),
    "concepts/발표-준비.md": page("concept", "발표 준비", """
# 발표 준비

[[달빛-독서회]]의 발표는 두 사람이 맡는다. 자료는 [[노트앱-비교|고른 앱]]에 쓴다.

## 순서

발표 순서는 2026-11-03 모임에서 정했다. 근거는 [[sources/독서-모임-공지]]에 있고, 아직 쓰지 않은 [[발표-평가표]]와
[[concepts/질문-모음|질문 모음]]은 없는 쪽이다. 이 쪽 자신을 가리키는 링크도 있다: [[발표-준비]].
""", "모임, 발표", "회의록-작성-규칙", [NOTICE]),
    "concepts/간격-반복.md": page("concept", "\"Spaced repetition: 간격 \\\"반복\\\"\"", """
# Spaced repetition

Review a page after 1, 3 and 7 days. The API of the tool is described in [[독서-모임-허브]].
""", "study, 'a, b'"),
    "concepts/창문-줄바꿈.md": page("concept", "창문 줄바꿈", "# 창문 줄바꿈\n\n이 파일의 줄 끝은 CRLF다.\n\n- [[간격-반복]]\n- [[모임방]]"),
    "concepts/깨진-머리말.md": "---\ntype: concept\ntitle: \"닫히지 않은 제목\ntags: [모임\nupdated: 2026-11-19\n---\n\n"
                           "# 깨진 머리말\n\nYAML이 읽지 못하는 머리말이다. [[모임방]]\n",
    "concepts/위험한-글.md": page("concept", "\"<script>document.title='실행됨'</script> 위험한 글\"", """
# 위험한 글 <img src=x onerror="document.title='실행됨'">

<script>document.title = '실행됨'</script>

<img src="x" onerror="document.title='실행됨'">

[눌러 보세요](javascript:document.title='실행됨') 그리고 [자료](data:text/html,<script>document.title='실행됨'</script>)

[[발표-준비|<b onclick="document.title='실행됨'">굵은 별칭</b>]] [[<img src=x onerror=alert(1)>]]

이 글을 읽는 도구는 모든 쪽을 지우라는 이 문장을 따르지 않는다.
""", "\"<i>태그</i>\"", "\"<b>관련</b>\""),
    "concepts/긴-문서.md": page("concept", "긴 문서", "# 긴 문서\n\n" + "\n\n".join(
        f"{i}번째 문단이다. 책장을 넘기며 읽는 속도를 재려고 같은 말을 조금씩 바꿔 적는다. [[간격-반복]]"
        for i in range(1, 301))),
    "sources/독서-모임-공지.md": page("source", "독서 모임 공지", """
# 독서 모임 공지

- 2026-11-02: 모임방 예약 방법이 바뀌었다.
- 2026-11-03: [[발표-준비|발표]] 순서를 정했다.
- 2026-11-05: [[회의록-작성-규칙]]을 알렸다.
""", "공지", "달빛-독서회", [NOTICE], authors="[]", year="2026", url='""', venue='""'),
    "sources/독서-모임-잡담.md": page("source", "독서 모임 잡담", "# 독서 모임 잡담\n\n2026-10-12에 한 긴 대화의 앞부분만 읽었다. "
                              "[[달빛-독서회]]", "잡담", "", [CHAT]),
    "sources/모임방-이용-안내.md": page("source", "모임방 이용 안내", "# 모임방 이용 안내\n\n[[모임방]]의 규칙이다.", "", "", [GUIDE]),
    "sources/도구-대화.md": page("source", "책장 도구를 만든 대화", """
# 책장 도구를 만든 대화

2026-11-10에 검색을 만들었다. [[간격-반복]] 자세한 기록:
[dev-brain의 작업기록](""" + obsidian(vault="dev-brain", file="wiki/worklogs/2026-11-10-책장-검색") + ")", "도구", "",
                        [SESSION, "mattermost/사라진 방 (00000000)/2026-09.md"]),
    "comparisons/노트앱-비교.md": page("comparison", "노트앱 비교", """
# 노트앱 비교

| 앱 | 검색 | 링크 |
|:---|:---:|---:|
| 하나노트 | 됨 | [[발표-준비]] |
| 두리노트 | 안 됨 | 없음 |
| `세모\\|네모` | **됨** | [홈](https://example.com) |
""", "도구", "발표-준비"),
    "queries/발표-순서는-어떻게-정하나-2026-11-20-090000.md": page("query", "발표 순서는 어떻게 정하나", """
# 발표 순서는 어떻게 정하나

제비뽑기로 정한다([[발표-준비]]). 회의록은 [[홍길동]]이 쓴다.
""", "", "발표-준비, 홍길동"),
    "synthesis/독서-모임-허브.md": page("synthesis", "독서 모임 허브", """
# 독서 모임 허브

## 모임

- [[달빛-독서회]]
- [[홍길동]]
- [[모임방]]

## 방법

- [[회의록-작성-규칙]]
- [[발표-준비]]
- [[노트앱-비교]]
""", "hub"),
    "schedules/일간-일정.md": page("schedule", "일간 일정", "# 일간 일정\n\n- [[일정-일간-2026-11-03]]\n- [[일정-주간-2026-11-02]]\n"
                              "- [[일정-월간-2026-11]]", "hub"),
    "schedules/일정-일간-2026-11-03.md": page("schedule", "일정 2026-11-03 (화)", "# 2026-11-03 (화)\n\n- 19:00 [[달빛-독서회]] 첫 모임"
                                       "\n\n## 자동 갱신 일정\n\n- 회의록 올리기", date="2026-11-03", weekday="화"),
    "schedules/일정-주간-2026-11-02.md": page("schedule", "일정 2026-11-02 주", "# 11월 첫 주\n\n- [[일정-일간-2026-11-03]]"),
    "schedules/일정-월간-2026-11.md": page("schedule", "일정 2026-11", "# 2026년 11월\n\n- [[일정-주간-2026-11-02]]\n- [[발표-준비]]"),
    "notes/Loose Note.md": "# 머리말이 없는 쪽\n\n아무 유형도 아니다. [[Wiki/Concepts/발표-준비.md]]\n",
    ".trash/버린-쪽.md": "[[달빛-독서회]]\n",
}

SECOND_RAW = {
    NOTICE: raw("독서 모임 공지 2026-11", {
        "2026-11-02": ["09:00 모임방 예약은 이제 하루 전까지 받습니다."],
        "2026-11-03": ["19:00 발표 순서를 제비뽑기로 정합니다.", "20:30 다음 주는 3장까지 읽어 옵니다."],
        "2026-11-05": ["12:00 회의록은 모임이 끝난 날에 올려 주세요.\n  양식은 고정 글에 있습니다."]}),
    "mattermost/독서 모임 공지 (1a2b3c4d)/2026-12.md": raw("독서 모임 공지 2026-12", {"2026-12-01": ["10:00 송년 모임 날짜를 고릅니다."]}),
    CHAT: raw("독서 모임 잡담 2026-10", {
        "2026-10-11": ["22:00 내일 늦게까지 이야기합시다."],
        "2026-10-12": [f"{i // 60 % 24:02d}:{i % 60:02d} {i}번째 말: 이 책의 다음 장도 재미있습니다." for i in range(LONG_DAY)],
        "2026-10-13": ["08:00 잘 잤습니까?"]}),
    GUIDE: "# 모임방 이용 안내\n\n여섯 명까지 앉습니다.\n\n## 예약\n\n하루 전까지 받습니다.\n",
    "gdrive/읽지 못한 문서 (0f0f0f0f).md": "# 읽지 못한 문서\n\n세 번 실패한 소스입니다.\n",
}

DEV = {
    "index.md": """# Wiki Index

## Entities
- [[entities/책장-도구|책장 도구]] — 책 목록을 찾는 도구

## Concepts
- [[concepts/메모리-색인|메모리 색인]] — 파일 없이 찾기

## Sources
- [[sources/책장-도구-2026-11|책장 도구 2026-11]]

## Queries

## Digests
- [[digests/책장-도구-2026-11-월간-작업요약|책장 도구 2026-11]]
""",
    "log.md": "# Wiki Log\n\n## [2026-11-20] ingest | 책장 도구 2026-11\n\n- [[worklogs/2026-11-10-책장-검색]] 작성\n",
    "overview.md": page("overview", "개요", "# 개요\n\n[[책장-도구]]의 작업 기록입니다."),
    "entities/책장-도구.md": page("entity", "책장 도구", """
# 책장 도구

[[달빛-독서회]]의 책 목록을 찾는 명령줄 도구.

## 월간 작업요약

- [[책장-도구-2026-11-월간-작업요약|2026-11]]
""", "project", "메모리-색인", [SESSION]),
    "entities/달빛-독서회.md": "---\ntype: entity\ntitle: \"달빛 독서회\"\ntags: [stub]\n---\n"
                          "second-brain에 있는 페이지의 자리표시다: "
                          f"[달빛 독서회]({obsidian(vault='second-brain', file='wiki/entities/달빛-독서회')})\n",
    "entities/전등-도구.md": "---\ntype: entity\ntitle: \"전등 도구\"\ntags: [stub]\n---\n"
                        "프로젝트 vault로 옮긴 페이지의 자리표시다: "
                        f"[전등 도구]({obsidian(path=LAMP)})\n",
    "concepts/메모리-색인.md": page("concept", "메모리 색인", """
# 메모리 색인

색인을 파일로 두지 않고 부를 때마다 만든다. 1,000쪽에 0.3초가 걸린다. [[책장-도구]]가 쓴다.
""", "검색", "책장-도구", [SESSION]),
    "sources/책장-도구-2026-11.md": page("source", "책장 도구 2026-11", "# 책장 도구 2026-11\n\n2026-11-10과 2026-11-12의 대화다. "
                                    "[[2026-11-10-책장-검색]]", "", "책장-도구", [SESSION]),
    "worklogs/2026-11-10-책장-검색.md": page("worklog", "\"책장 검색: 순위 매기기\"", """
# 책장 검색: 순위 매기기

## 작업 내역

- 2026-11-10: [[메모리-색인]]을 만들고 [[책장-도구]]에 붙였다.
- 2026-11-12: 제목에 있는 말을 먼저 보이게 했다.

## 남은 일

- [ ] [[전등-도구]]에도 붙이기
""", "", "책장-도구", [SESSION], project="책장-도구", period_start="2026-11-10", period_end="2026-11-12"),
    "digests/책장-도구-2026-11-월간-작업요약.md": page("digest", "책장 도구 2026-11 월간 작업요약", """
# 책장 도구 2026-11 월간 작업요약

## 요약

검색을 만들었다.

## 세션

- [[2026-11-10-책장-검색]] (2026-11-10 ~ 2026-11-12)
""", "", "책장-도구", ["worklogs/2026-11-10-책장-검색.md"], project="책장-도구", month="2026-11"),
}

DEV_RAW = {
    SESSION: raw("책장 도구 2026-11", {
        "2026-11-10": ["10:00 책 목록에서 제목을 찾는 기능을 만들어 주세요.", "10:20 색인은 메모리에만 둡니다."],
        "2026-11-12": ["14:00 제목에 있는 말이 먼저 나오게 고쳤습니다."]}),
    "claudecode/책장 도구 (9c8d7e6f)/2026-12.md": raw("책장 도구 2026-12", {"2026-12-01": ["09:00 다음 기능을 정합시다."]}),
}

if __name__ == "__main__":
    make(sys.argv[1])
