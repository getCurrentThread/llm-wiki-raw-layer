# -*- coding: utf-8 -*-
"""capture refuses to start unless the data root is safe (SPEC 10.1): outside every git work tree, an ACL whose
entries all inherit (OI)(CI), and excluded from Windows Search while the indexer runs. On a Mac: outside every git
work tree, closed to other users (open_to_others) and out of Spotlight's reach (indexed). Elsewhere check() refuses.

Paths are taken as str or os.PathLike and handed to git, PowerShell and the comparison with the Search rules as
their text (os.fspath). prechecked() is check() once per path and process: capture's data root is the folder of the
fetch step's credentials too."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .. import conf
from .config import ConfigError


def in_work_tree(data_root):
    """True unless git positively says data_root is outside every work tree. safe.directory=*: as SYSTEM git
    refuses an admin-owned repo (dubious ownership, rc 128), which must not read as 'not a repository'."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "safe.directory=*", "-C", os.fspath(data_root),
                            "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, LC_ALL="C", LANGUAGE="C"))
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode == 0:
        return r.stdout.strip() != "false"
    return "not a git repository" not in r.stderr


def acl_info(paths):
    """{path: {path, protected, owner, rules: [{sid, rights, inh, prop, inherited, type}]}} via Get-Acl, keyed by
    each path's text (os.fspath)."""
    lst = ",".join("'" + os.fspath(p).replace("'", "''") + "'" for p in paths)
    script = (
        "$r=@(); foreach($p in @(" + lst + ")){ if(-not (Test-Path -LiteralPath $p)){ $r+=@{path=$p;missing=$true}; continue };"
        " $a=Get-Acl -LiteralPath $p; $rules=@(); foreach($x in $a.Access){ $sid=$x.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value;"
        " $rules+=@{sid=$sid;rights=[string]$x.FileSystemRights;inh=[string]$x.InheritanceFlags;prop=[string]$x.PropagationFlags;inherited=$x.IsInherited;type=[string]$x.AccessControlType} };"
        " $o=$null; try{$o=(New-Object Security.Principal.NTAccount($a.Owner)).Translate([Security.Principal.SecurityIdentifier]).Value}catch{};"
        " $r+=@{path=$p;protected=$a.AreAccessRulesProtected;owner=$o;rules=$rules} }; ConvertTo-Json -Depth 5 -Compress @($r)")
    # A PSModulePath inherited from pwsh 7 stops Windows PowerShell 5.1 from loading
    # Microsoft.PowerShell.Security (Get-Acl fails silently into an empty result).
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    exe = conf.system_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe"        # System32's, never PATH's
    r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"powershell rc={r.returncode}")
    out = r.stdout.decode("utf-8", "replace")
    if not out.strip():
        # baseline_check.ps_json returned None here and iterating it raised TypeError: capture exited 1
        # ("error TypeError"), not 2. Kept, so Task Scheduler's last-run result is the same as llm-wiki's.
        raise TypeError("Get-Acl printed nothing")
    data = json.loads(out)
    if isinstance(data, dict):
        data = [data]
    return {d["path"]: d for d in data}


def acl_defect(path):
    """(defect, info) of a folder's ACL: defect is "unreadable" when it lists no entry, "no_inherit" when an entry
    does not inherit (OI)(CI), else None; info is acl_info's answer for `path` (its text)."""
    info = acl_info([path]).get(path) or {}
    rules = info.get("rules") or []
    if not rules:
        return "unreadable", info
    if any("ContainerInherit" not in r["inh"] or "ObjectInherit" not in r["inh"] for r in rules):
        return "no_inherit", info
    return None, info


def open_to_others(path):
    """Off Windows: True unless `path` or a folder it lies in has mode 0700 or less, so that no other user gets in."""
    real = Path(path).resolve()
    return all(p.stat().st_mode & 0o077 for p in (real, *real.parents))


def indexed(path):
    """True when the Windows Search indexer runs and `path` is not under an excluded location. On a Mac, when Spotlight
    would read `path`: it leaves out what lies in a folder whose name ends in .noindex or begins with a dot, and the
    system's /private (tried on macOS 27; a .metadata_never_index file in a folder keeps nothing out)."""
    if sys.platform == "darwin":
        parts = Path(path).resolve().parts
        return parts[1:2] != ("private",) and not any(p.endswith(".noindex") or p.startswith(".") for p in parts)
    sc = conf.system_dir() / "sc.exe"        # System32's, never PATH's
    # sc.exe answers in the OEM code page, which Python's UTF-8 mode cannot decode on a Korean Windows
    if "RUNNING" not in subprocess.run([str(sc), "query", "WSearch"], capture_output=True, text=True,
                                       errors="replace").stdout:
        return False
    t = os.path.abspath(path).lower().rstrip("\\")    # text, compared with the rules' text
    best = None
    for _sub, p, inc in search_rules():
        if t == p or t.startswith(p + "\\"):
            if best is None or len(p) > len(best[0]):
                best = (p, inc)
    return best is None or best[1] != 0


def search_rules():
    """[(rule set, lower-case path, include 0/1)] of the Windows Search crawl scope ([] off Windows, as when the
    keys cannot be opened)."""
    if os.name != "nt":
        return []
    import winreg  # noqa: PLC0415
    base = r"SOFTWARE\Microsoft\Windows Search\CrawlScopeManager\Windows\SystemIndex"
    rules = []
    for sub in ("WorkingSetRules", "DefaultRules"):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base + "\\" + sub)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                kk = winreg.OpenKey(k, name)
                url = winreg.QueryValueEx(kk, "URL")[0]
                inc = winreg.QueryValueEx(kk, "Include")[0]
            except OSError:
                continue
            m = re.match(r"^file:///([A-Za-z]):\\(?:\[[^\]]+\]\\)?(.*)$", url)
            if not m:
                continue
            path = (m.group(1).upper() + ":\\" + m.group(2)).rstrip("*").rstrip("\\").lower()
            rules.append((sub, path, int(inc)))
    return rules


_PASSED = set()     # normalized paths whose precheck passed in this process (a refusal is never remembered)


def prechecked(path):
    """check(path), skipped for a path (os.path.normcase of its abspath) that already passed in this process."""
    key = os.path.normcase(os.path.abspath(path))
    if key not in _PASSED:
        check(path)
        _PASSED.add(key)


def check(data_root):
    # the data parent allowlist is enforced by Config, before any command writes
    if in_work_tree(data_root):
        raise ConfigError("data root inside a git work tree (or git could not tell)")
    if sys.platform == "darwin":
        if open_to_others(data_root):
            raise ConfigError("data root readable by other users (a folder above it must have mode 0700)")
        if indexed(data_root):
            raise ConfigError("data root not excluded from Spotlight")
        return
    if os.name != "nt":
        raise ConfigError("data root checks need Windows or macOS")
    root = os.fspath(data_root)     # acl_info keys its answer by the path's text
    defect = acl_defect(root)[0]
    if defect:
        raise ConfigError("data root ACL unreadable" if defect == "unreadable" else
                          "data root ACL entry without (OI)(CI)")
    if indexed(root):
        raise ConfigError("data root not excluded from Windows Search")
