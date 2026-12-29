# -*- coding: utf-8 -*-
"""Which of the programs the project needs this PC has, for the setup. Each answer is looked up anew: the owner installs
a program and asks again. It names no path.

The Python that runs the viewer can be the one in RUNTIME, which llm-wiki.exe brings for itself. The scheduled tasks and
the skills start an installed one, so only that counts here."""
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, NamedTuple

import engine_cli

from rawlayer import conf, launchd, schedule
from tools import bootstrap

if not bootstrap.MAC:
    import winreg

RUNTIME = conf.PROJECT_DIR / "runtime"
LIMIT = 30              # seconds a program has to say its version


class Program(NamedTuple):
    id: str
    name: str
    find: Callable      # () -> (its version, None without one; whether that one will do)
    why: str            # what does not work without it
    url: str            # the vendor's page, and
    how: str            # what to do there
    again: str = ""     # the same where the one that is there will not do


def machine():
    with ThreadPoolExecutor(len(PROGRAMS)) as pool:
        return [_row(*pair) for pair in zip(PROGRAMS, pool.map(lambda program: program.find(), PROGRAMS))]


def _row(program, found):
    version, fit = found
    state = "missing" if version is None else "ok" if fit else "old"
    return {"id": program.id, "name": program.name, "state": state, "version": version, "why": program.why,
            "how": state == "old" and program.again or program.how, "url": program.url}


def python():
    """(the newest installed Python that starts, its version), or (None, None). A bare `python` is never tried: it can
    open the Microsoft Store."""
    for exe in _pythons():
        if not schedule.python_problem(exe) and not Path(exe).is_relative_to(RUNTIME):
            version = bootstrap.version_of([exe, "-s", "-B", "--version"], LIMIT)
            if version:
                return exe, version
    return None, None


def _python():
    _exe, version = python()
    return version and ".".join(map(str, version)), bool(version) and version >= bootstrap.PYTHON


def _pythons():
    """The python.exe of every registered Python (PEP 514) but the 32-bit ones, the newest version first and of one
    version the user's own first. On a Mac it is the one that runs the viewer, which brings none for itself there."""
    if bootstrap.MAC:
        return [sys.executable]
    found = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for company in _keys(root, r"Software\Python"):
            for tag in _keys(root, rf"Software\Python\{company}"):
                key = rf"Software\Python\{company}\{tag}"
                exe = _value(root, rf"{key}\InstallPath", "ExecutablePath")
                if exe and _value(root, key, "SysArchitecture") != "32bit":
                    version = re.findall(r"\d+", _value(root, key, "SysVersion"))[:2]
                    found.append(([int(n) for n in version], exe))
    return [exe for _version, exe in sorted(found, key=lambda row: row[0], reverse=True)]


def _git():
    git = bootstrap.git_state(path())
    return git["version"], git["machine_path"] is not False


def _pwsh():
    pwsh = bootstrap.pwsh_state(path())
    return pwsh["version"], pwsh["ok"]


def _claude():
    """The one the ingest starts, which is not any `claude` on the PATH."""
    version = bootstrap.version_of([str(engine_cli.CLAUDE), "--version"], LIMIT)
    return version and ".".join(map(str, version)), True


def path():
    """The PATH a program gets that starts now, then that of this process. The viewer may run for days, and what was
    installed meanwhile is on the first one only. On a Mac that of this process, then the usual folders."""
    if bootstrap.MAC:
        return os.pathsep.join([os.environ.get("PATH", ""), launchd.PATH])
    return os.path.expandvars(";".join([_value(winreg.HKEY_LOCAL_MACHINE, bootstrap.MACHINE_ENV, "Path"),
                                        _value(winreg.HKEY_CURRENT_USER, "Environment", "Path"),
                                        os.environ.get("PATH", "")]))


def _keys(root, path):
    try:
        with winreg.OpenKey(root, path) as key:
            return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except OSError:
        return []


def _value(root, path, name):
    """A text in the registry, "" when it is not there."""
    try:
        with winreg.OpenKey(root, path) as key:
            value = winreg.QueryValueEx(key, name)[0]
    except OSError:
        return ""
    return value if isinstance(value, str) else ""


PROGRAMS = (
    Program("python", "Python", _python,
            "이 화면은 프로그램에 함께 든 Python으로도 열리지만, 예약 수집과 스킬은 설치된 Python %d.%d 이상이 있어야 실행됩니다."
            % bootstrap.PYTHON,
            "https://www.python.org/downloads/",
            "‘standalone installer’를 내려받아 ‘Add python.exe to PATH’를 켜고 설치합니다."),
    Program("git", "Git", _git,
            "Git이 없으면 메시지 수집과 위키 정리가 시작되지 않습니다.",
            "https://git-scm.com/install/windows",
            "설치 파일을 내려받아 실행하고, Windows가 관리자 권한을 물으면 허용합니다.",
            "지금 있는 Git은 예약 수집을 실행하는 SYSTEM 계정의 PATH에 없으므로, 설치 파일을 다시 실행하고 관리자 권한을 허용합니다."),
    Program("pwsh", "PowerShell", _pwsh,
            "PowerShell 7.3 이상이 없으면 llm.md의 설정 명령이 제대로 실행되지 않습니다.",
            "https://apps.microsoft.com/detail/9MZ1SNWT0N5D",
            "Microsoft Store에서 PowerShell을 설치합니다.",
            "Windows 설정의 앱 목록에서 지금 있는 PowerShell 7을 제거하고, Microsoft Store에서 새로 설치합니다."),
    Program("claude", "Claude Code", _claude,
            "Claude Code가 없으면 이를 엔진으로 쓰는 위키 정리(기본값)와 일정 갱신, 아침 브리핑이 실행되지 않습니다.",
            "https://code.claude.com/docs/ko/setup",
            "PowerShell에 `irm https://claude.ai/install.ps1 | iex`를 붙여 넣어 설치하고, 새 창에서 `claude`를 실행해 로그인합니다."),
)
if bootstrap.MAC:
    _HOW = {
        "python": ("https://www.python.org/downloads/macos/",
                   "‘macOS installer’를 내려받아 설치하고, 터미널에서 그 `python3`으로 이 화면을 다시 엽니다."),
        "git": ("https://git-scm.com/install/mac",
                "터미널에 `xcode-select --install`을 붙여 넣어 Git이 든 Apple의 명령줄 도구를 설치합니다."),
        "claude": ("https://code.claude.com/docs/ko/setup",
                   "터미널에 `curl -fsSL https://claude.ai/install.sh | bash`를 붙여 넣어 설치하고, 새 창에서 `claude`를 실행해 "
                   "로그인합니다.")}
    PROGRAMS = tuple(p._replace(url=_HOW[p.id][0], how=_HOW[p.id][1]) for p in PROGRAMS if p.id in _HOW)
    PROGRAMS = (PROGRAMS[0]._replace(why="예약 수집과 스킬은 설치된 Python %d.%d 이상이 있어야 실행됩니다." % bootstrap.PYTHON),
                *PROGRAMS[1:])
