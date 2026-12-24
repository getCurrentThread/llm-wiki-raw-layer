# -*- coding: utf-8 -*-
"""Toy messages: a data root <folder>/raw/<app> with its config, ledger and index for every app of MESSAGES, no word of
a real one. For a trial by hand: python -s -B -m tests.wikiview.ledgers <folder>, then manage.py view --data <folder>
(tests.wikiview.fixtures writes the vaults beside them).

The index is what the app's own fold makes of the ledger, so `manage.py search <app>` reads it like a real one. notion
has none. What is where: "회의" in every app; "정기 회의실" only in kakaotalk; HOSTILE and words that look like options in
discord; a mail of LONG lines; a session whose words are in its tools only."""
import datetime as dt
import gzip
import importlib
import json
import sys
from pathlib import Path

from rawlayer.core import search as core

HOSTILE = '<img src=x onerror=alert(1)> <script>alert(2)</script> [[글]] javascript:alert(3)'
LONG = 60

MESSAGES = {        # app: [(date, place, sender, text)], the oldest first in each place
    "claudecode": [
        ("2026-11-05 09:10", r"C:\toy\책장", "user", "대출 기록에서 회의 날짜를 뽑는 함수를 만들어줘"),
        ("2026-11-05 09:12", r"C:\toy\책장", "assistant", "Bash: python 책장.py --회의록 2026-11"),
    ],
    "discord": [
        ("2026-11-02 20:00", "달빛 서버 › 잡담", "gildong", "오늘 회의 끝나고 떡볶이 먹을 사람?"),
        ("2026-11-02 20:01", "달빛 서버 › 잡담", "영희", "저요!\n회의는 몇 시에 끝나요?"),
        ("2026-11-02 20:03", "달빛 서버 › 잡담", "gildong", "여덟 시 반이요 😀 늦으면 먼저 가 계세요"),
        ("2026-11-02 20:04", "달빛 서버 › 잡담", "영희", "네"),
        ("2026-11-03 11:00", "달빛 서버 › 도구", "철수", "실행할 때 --help 를 붙이면 설명이 나옵니다"),
        ("2026-11-03 11:01", "달빛 서버 › 도구", "철수", r"설정은 --config=C:\toy\x.json 처럼 줍니다"),
        ("2026-11-03 11:02", "달빛 서버 › 도구", "철수", "짧게는 -q x 로도 됩니다. 그리고 -word 는 빼는 낱말입니다"),
        ("2026-11-03 11:03", "달빛 서버 › 도구", "철수", "help, config, word, q, x"),
        ("2026-11-04 08:00", "달빛 서버 › 도구", "영희", "위험한글 " + HOSTILE),
    ],
    "gmail": [
        ("2026-11-01 08:30", "11월 모임 안내", "달빛 독서회 <moim@example.org>",
         "안녕하세요. 11월 회의는 3일 저녁 7시에 엽니다.\n장소는 지난달과 같습니다."),
        ("2026-11-06 18:00", "지난 회의록", "달빛 독서회 <moim@example.org>",
         "\n".join(f"{i}. 회차마다 나눈 이야기를 한 줄로 적었습니다." for i in range(1, LONG)) + "\n끝으로 가습기를 샀습니다."),
    ],
    "kakaotalk": [
        ("2026-10-30 21:00", "독서 모임", "홍길동", "다음 정기 회의실 예약했어요"),
        ("2026-10-30 21:01", "독서 모임", "김영희", "고맙습니다. 몇 명까지 들어가나요?"),
        ("2026-10-30 21:05", "독서 모임", "홍길동", "여덟 명이요"),
        ("2026-11-03 18:40", "독서 모임", "김영희", "회의 자료 두고 왔어요. 조금 늦습니다"),
    ],
    "mattermost": [
        ("2026-11-03 09:00", "모임 › 공지", "chulsoo", "**회의 안내**\n- 오늘 저녁 7시\n- 준비물: 책"),
        ("2026-11-03 09:05", "모임 › 공지", "younghee", "확인했습니다"),
    ],
}


def make(folder, messages=MESSAGES):
    """Write the apps of `messages` into <folder>/raw and return the folder as a Path."""
    folder = Path(folder)
    for app, rows in messages.items():
        root, origin = folder / "raw" / app, ORIGINS[app][0]
        segment, run = f"ledger/{origin}/2026/seg-00000001-{origin}-001.jsonl.gz", "1790000000000-0a1b"
        records = [{"origin": origin, "op": "put", "rev": 1, **rec} for rec in ORIGINS[app][1](rows)]
        for path in (root / "raw" / segment, root / "raw" / "manifests" / f"00000001-{run}.json"):
            path.parent.mkdir(parents=True)
        (root / "raw" / segment).write_bytes(gzip.compress("".join(json.dumps(r) + "\n" for r in records).encode()))
        _json(root / "raw" / "manifests" / f"00000001-{run}.json", {
            "seq": 1, "run": run, "type": "capture",
            "segments": [{"path": segment, "origin": origin, "records": len(records)}]})
        _json(root / "config.json", {"v": 1, "impl": "claude", "data_root": str(root.absolute()), "sources": {}})
        core.update(root, importlib.import_module(app + ".search").APP)
    return folder


def _json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _ms(date):
    return int(dt.datetime.fromisoformat(date + "+09:00").timestamp() * 1000)


def _numbers(values):
    """{value: "1", "2", ...} in the order they come."""
    return {value: str(i) for i, value in enumerate(dict.fromkeys(values), 1)}


def _claudecode(rows):
    for i, (date, place, sender, text) in enumerate(rows):
        native = {"ts": dt.datetime.fromisoformat(date + "+09:00").isoformat(), "n": i, "session": "s1", "uuid": f"u{i}",
                  "role": sender, "cwd": place, "text": text}
        if sender == "assistant":       # its words are a tool's: "<name>: <summary>"
            name, _, summary = text.partition(": ")
            native |= {"text": "", "tools": [{"name": name, "summary": summary}]}
        yield {"kind": "msg", "key": f"cc:msg:s1:u{i}", "native": native}


def _discord(rows):
    places, people = _numbers(row[1] for row in rows), _numbers(row[2] for row in rows)
    for place, i in places.items():
        guild, channel = place.split(" › ")
        yield {"kind": "guild", "key": f"dc:guild:9{i}", "native": {"name": guild}}
        yield {"kind": "ch", "key": f"dc:ch:{i}", "native": {"name": channel, "guild_id": f"9{i}"}}
    for name, i in people.items():
        yield {"kind": "user", "key": f"dc:user:{i}", "native": {"name": name}}
    for date, place, sender, text in rows:
        snowflake = (_ms(date) - 1420070400000) << 22
        yield {"kind": "msg", "key": f"dc:msg:{places[place]}:{snowflake}",
               "native": {"content": text, "author": {"id": people[sender]}}}


def _gmail(rows):
    for i, (date, place, sender, text) in enumerate(rows, 0xa1):
        yield {"kind": "msg", "key": f"gm:msg:{i:x}", "native": {
            "internal_date_ms": _ms(date), "thread_id": f"{i:x}", "subject": place, "from": sender,
            "to": "me@example.org", "body_text": text}}


def _kakaotalk(rows):
    rooms, people = _numbers(row[1] for row in rows), _numbers(row[2] for row in rows)
    for title, i in rooms.items():
        yield {"kind": "room", "key": f"kakao:{i}", "derived": {"title": title}}
    for n, (date, place, sender, text) in enumerate(rows, 1):
        yield {"kind": "msg", "key": f"kakao:{rooms[place]}:msg:{n}", "ts_ms": _ms(date),
               "native": {"type": 1, "message": text, "authorId": int(people[sender])}, "derived": {"sender": sender}}


def _mattermost(rows):
    places, people = _numbers(row[1] for row in rows), _numbers(row[2] for row in rows)
    for place, i in places.items():
        team, channel = place.split(" › ")
        yield {"kind": "ch", "key": f"mm:ch:c{i}", "native": {"channel_name": f"c{i}", "display": channel,
                                                            "team_name": team, "type": "O"}}
    for name, i in people.items():
        yield {"kind": "user", "key": f"mm:user:u{i}", "native": {"username": name}}
    for n, (date, place, sender, text) in enumerate(rows, 1):
        yield {"kind": "post", "key": f"mm:post:p{n}", "ts_ms": _ms(date), "native": {
            "message": text, "channel_id": f"c{places[place]}", "user_id": f"u{people[sender]}"}}


ORIGINS = {"claudecode": ("cc_archive", _claudecode), "discord": ("dc_archive", _discord),
           "gmail": ("gm_archive", _gmail), "kakaotalk": ("edb", _kakaotalk), "mattermost": ("mm_archive", _mattermost)}


if __name__ == "__main__":
    print(make(sys.argv[1]))
