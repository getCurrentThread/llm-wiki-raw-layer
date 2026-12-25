# -*- coding: utf-8 -*-
"""kakaotalk's side of `manage.py setup` (setup_defaults / setup_provision): the config's default source paths,
and the inputs the app derives itself (the root key and the keystore). `setup --provision` reruns
it on an existing config.json (the recovery path when a credential rotated), with `--scan` (the client's memory
fallback), `--root` (a root file to install, verified first) and `--restart-client`.

The root is the one input capture cannot read anywhere else: every room's DEK is wrapped under it, and no on-disk
artifact holds it. It is installed from `--root`, kept, or scanned from the running client's memory, in that
order, each verified by unwrapping the client's own store (keychain.root_status, the only honest oracle). The
keystore follows from it (write_keystore_for), and a key of the one before that still opens its room stays (keep).
Keys are credentials: this module prints counts, paths and statuses, never key material."""
from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import subprocess
import time
from pathlib import Path

from appkit import setup
from rawlayer import conf
from rawlayer.capture import fsio, paths

from . import keystore as kv
try:
    from . import wincrypt as kd
    from . import keychain
except ModuleNotFoundError as e:        # without pycryptodome the defaults are filled all the same
    if e.name != "Crypto":
        raise
    keychain = None


def store_file(udir) -> str | None:
    """The keystore store in a client user directory: appstate.dat (v2), else keystore.bin (v1)."""
    for name in ("appstate.dat", "keystore.bin"):
        p = os.path.join(udir, name)
        if os.path.exists(p):
            return p
    return None


def live_user_dir(users=None) -> str | None:
    """The client's live user directory: the non-backup folder under the users folder that holds a store."""
    for sub in kv.user_dirs(users):
        if store_file(sub):
            return sub
    return None


# ----------------------------------------------------------------- config defaults
def default_sources(cfg, users=None) -> dict:
    """The machine's defaults for config.example.json's placeholder sources: the detected client user
    directory and the app's own outputs under the data root."""
    out: dict[str, str] = {}
    udir = live_user_dir(users)
    if udir:
        out["kakao_user_dir"] = udir
    data_root = Path(cfg["data_root"])
    out["backup_decrypted"] = str(data_root / "backup_decrypted")   # backup's output
    out["keystore"] = str(data_root / "keys" / "keystore.json")     # keys'/setup's output
    return out


def fill_defaults(cfg, users=None, note=None) -> list:
    """Set the detected defaults for the config's unset sources, in place, and create the folder of backup's output;
    the keys filled. A user directory that is gone counts as unset once the client has another one."""
    defaults = default_sources(cfg, users)
    udir = setup.get(cfg, "sources.kakao_user_dir")
    if "kakao_user_dir" in defaults and isinstance(udir, str) and not os.path.isdir(udir):
        cfg["sources"]["kakao_user_dir"] = ""
    filled = setup.fill(cfg, note or (lambda _msg: None), {f"sources.{k}": v for k, v in defaults.items()},
                        folders=("sources.backup_decrypted",))
    return [key.removeprefix("sources.") for key in filled]


# ----------------------------------------------------------------- the root
def root_in(cands, store) -> bytes | None:
    """The candidate that unwraps the store's first entry — the oracle the memory scan tests each 32-byte
    window with (a wrong candidate passes with probability 2**-64; root_status verifies the whole store).
    HKDF is inlined as one-shot hmac.digest calls: this loop runs a million times."""
    if not store["map"]:
        return None
    relpath, wrapped = next(iter(store["map"].items()))
    salt = store["salt"]
    info = store["version"].encode("latin1") + relpath.encode("latin1")
    for cand in cands:
        try:
            keychain.aes_kw_unwrap(hmac.digest(hmac.digest(salt, cand, "sha256"), info + b"\x01", "sha256"),
                                   wrapped)
        except ValueError:
            continue
        return bytes(cand)
    return None


def scan_memory_root(store, pid=None, note=None):
    """A root lingering in the running client's memory, or None. The same candidate walk the DEK scan uses,
    tested with the unwrap oracle instead of the page-1 header."""
    cands, pid = kd.memory_candidates(pid)
    if note is not None:
        note(f"scanning KakaoTalk.exe (pid {pid}) for the root: {len(cands):,} candidates, a few minutes")
    return root_in(sorted(cands), store)


def root_path(data_root) -> Path:
    return Path(data_root, "keys", "root_v2.hex")


def install_root(path: Path, root: bytes) -> Path:
    """The root's file under the protected data root, written atomically; the hex never travels elsewhere."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("root_v2.hex.part")
    tmp.write_text(root.hex(), encoding="ascii")
    tmp.replace(path)
    return path


def client_exe() -> str | None:
    """Where KakaoTalk.exe lives: the running client's own path, else the standard install locations."""
    try:
        exe = conf.system_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe"       # never PATH's
        out = subprocess.run(
            [str(exe), "-NoProfile", "-Command",
             "(Get-Process -Name KakaoTalk -ErrorAction SilentlyContinue).Path"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        if out:
            return out.splitlines()[0].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    cands = []
    env = os.environ.get("LOCALAPPDATA")
    if env:
        cands.append(os.path.join(env, "Kakao", "KakaoTalk", "KakaoTalk.exe"))
    for root in (r"C:\Program Files (x86)", r"C:\Program Files"):
        cands.append(os.path.join(root, "Kakao", "KakaoTalk", "KakaoTalk.exe"))
    return next((p for p in cands if os.path.exists(p)), None)


def relaunch_client(note):
    """(Re)start KakaoTalk.exe and wait out its auto-login: the only window in which a client that keeps the
    root in memory after deriving can be scanned. Returns the new pid, or None."""
    exe = client_exe()
    if exe is None:
        note("KakaoTalk.exe was not found on this machine")
        return None
    if kd._find_pid():
        subprocess.run(["taskkill", "/f", "/im", "KakaoTalk.exe"], capture_output=True, timeout=60)
        for _ in range(30):
            if not kd._find_pid():
                break
            time.sleep(0.5)
    note("starting KakaoTalk.exe and waiting for its auto-login (about half a minute)")
    try:
        subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
    except OSError as e:
        note(f"could not start the client (error {type(e).__name__})")
        return None
    for _ in range(60):                     # the client takes ~20s to show its window and log in
        pid = kd._find_pid()
        if pid:
            time.sleep(20)                  # the auto-login settles (the 2026-10-03 observation)
            return kd._find_pid() or pid
        time.sleep(1)
    note("KakaoTalk.exe did not come up")
    return None


# ----------------------------------------------------------------- the keystore (the old keys command)
def derive_entries(root: bytes, store: dict, udir: str, deks: dict | None = None) -> dict:
    """The keystore entries for every store entry the root unwraps: each key checked against its room file's
    page-1 header oracle when the file is there. Entries that do not unwrap are left out, so capture reads
    those rooms as no_key rather than with a bogus key. `deks`: this (root, store)'s unwrap_store result when
    the caller already has it."""
    if deks is None:
        deks = keychain.unwrap_store(root, store)
    entries = {}
    for relpath in store["map"]:
        dek = deks.get(relpath)
        if dek is None:
            continue
        p = os.path.join(udir, relpath)
        entries[relpath] = {
            "chatId": kv.chatid_of_relpath(relpath),
            "key_hex": dek.hex(),
            "header_ok": keychain.verify_dek(dek, p) if os.path.exists(p) else None,
        }
    return entries


def scan_fallback(udir, keyed_chats, note, have=()) -> dict:
    """Room files on disk a live root did not key: recover their DEKs from the running client's memory. The
    client's chat-list database rides along when it has no entry yet (one more target of the same walk — the
    edb origin's room titles come from it)."""
    targets = []
    chat_data = os.path.join(udir, "chat_data")
    names = sorted(os.listdir(chat_data)) if os.path.isdir(chat_data) else []
    for name in names:
        p = os.path.join(chat_data, name)
        if name == "chatListInfo.edb":
            if "chat_data\\chatListInfo.edb" in have:
                continue
        else:
            cid = kv.chatid_of_relpath(name)
            if cid is None or cid in keyed_chats or not os.path.exists(p):
                continue
        try:
            head = fsio.read_shared(p, limit=kd.PAGE)
        except OSError:
            continue
        if len(head) >= kd.PAGE:
            targets.append((p, head[16:32], head[kd.PAGE - kd.SC_RESERVE:kd.PAGE - kd.SC_RESERVE + 16]))
    if not targets:
        return {}
    note(f"memory scan of {len(targets)} unkeyed room/chat-list file(s) "
         "(KakaoTalk.exe must be running; tens of seconds)")
    try:
        hits, ncand = kd.scan_memory_keys(targets)
    except (RuntimeError, OSError) as e:
        note(f"  scan not available: {e}")
        return {}
    note(f"  {len(hits)} key(s) recovered from {ncand:,} candidates")
    return {os.path.basename(p): key for p, key in hits.items()}


def keystore_file(cfg) -> str | None:
    """The keystore that the config names, None while it names none."""
    ks = (cfg.get("sources") or {}).get("keystore")
    return ks if isinstance(ks, str) and "<" not in ks and ">" not in ks else None


def read_keystore(path) -> dict:
    """{relpath: entry} of a keystore; {} when there is none, or something else is there. OSError when it cannot be read
    now: its keys can be the only ones, so nobody may take it for empty and write over it."""
    try:
        found = fsio.read_json(path)
    except (FileNotFoundError, ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def opened(entries: dict, relpath: str) -> bool:
    """Whether a keystore has a key for this file that opened it: what capture asks for."""
    entry = entries.get(relpath)
    return isinstance(entry, dict) and entry.get("header_ok") is True


def fits(udir, relpath: str, entry) -> bool:
    """Whether the key of a keystore's entry opens its file now."""
    with contextlib.suppress(KeyError, TypeError, ValueError):          # an entry that holds no key
        return keychain.verify_dek(bytes.fromhex(entry["key_hex"]), os.path.join(udir, relpath))
    return False


def keep(udir, entries: dict, old: dict) -> dict:
    """`entries` with those of the `old` keystore that still open their files where it has none that does."""
    return entries | {relpath: {**entry, "header_ok": True} for relpath, entry in old.items()
                      if not opened(entries, relpath) and fits(udir, relpath, entry)}


def write_keystore(path: str, entries: dict) -> None:
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(entries, fh, ensure_ascii=True, indent=1)
    os.replace(tmp, path)


def write_keystore_for(cfg, note, root, store, udir, old, scan=False, deks=None) -> tuple[dict, list]:
    """The old keys command's body: write the configured keystore source from `root` (or, with scan=True and no
    root, from whatever the memory fallback recovers) and what the `old` one has beyond that (keep). Returns what it
    holds then and the attention lines. No root and no scan writes nothing — the refusal the old command made."""
    if root is None and not scan:
        return old, []
    entries = derive_entries(root, store, udir, deks) if root is not None else {}
    if scan:
        keyed = {kv.chatid_of_relpath(r) for r in entries}
        for name, key in scan_fallback(udir, keyed, note, have=set(entries)).items():
            relpath = "chat_data\\" + name
            if relpath in entries:
                continue
            p = os.path.join(udir, relpath)
            entries[relpath] = {"chatId": kv.chatid_of_relpath(relpath), "key_hex": key.hex(),
                                "header_ok": keychain.verify_dek(key, p)}
    whole = old
    if ks := keystore_file(cfg):
        whole = keep(udir, entries, old)
        write_keystore(ks, whole)
        rooms = sum(1 for relpath in whole if kv.chatid_of_relpath(relpath) is not None)
        ok = sum(1 for relpath in whole if opened(whole, relpath))
        note(f"keystore written: {ks} ({len(whole)} entries, {rooms} rooms, {ok} header-verified)")

    if root is not None and store["map"] and not entries and not scan:
        return whole, ["the root unwrapped nothing while the store has entries: the root has likely rotated "
                       "(logout/re-login/device added). Recover one (setup --provision --scan) or install a new one "
                       "with --root."]
    return whole, []


# ----------------------------------------------------------------- the setup_provision hook
def provision(cfg, note, restart_client=False, scan=False, root_file=None) -> list:
    """Install a live root under <data_root>/keys, write the keystore (setup_provision's body). Returns the attention lines; an empty list means the app's
    capture inputs are as ready as this machine allows."""
    src = cfg.get("sources") or {}
    udir = src.get("kakao_user_dir")
    if not isinstance(udir, str) or ("<" in udir and ">" in udir):
        return ["kakao_user_dir is not set: the keys come from the client's user directory"]
    sp = store_file(udir)
    if sp is None:
        return ["no keystore store in the client user directory (appstate.dat / keystore.bin)"]
    if keychain is None:
        return ["pycryptodome is not installed for this Python, and the keys need it"]

    try:
        old = read_keystore(keystore_file(cfg))
    except OSError as e:
        return [f"the keystore cannot be read now (error {type(e).__name__}), so nothing was changed"]

    # the app's own output dir inside the data root exists from the start (a source path must)
    bak = src.get("backup_decrypted")
    if isinstance(bak, str) and "<" not in bak and ">" not in bak and paths.inside(Path(bak), Path(cfg["data_root"])):
        os.makedirs(bak, exist_ok=True)

    store = kv.load_store(sp)
    installed = root_path(cfg["data_root"])
    root, st, deks = None, None, None               # deks: unwrap_store(root, store), unwrapped once per root

    if root_file is not None:                       # --root: the operator's file, verified before installing
        cand = keychain.read_root_hex(root_file)
        if cand is None:
            return [f"the root file {root_file} is not a 64-hex-character 32-byte root"]
        deks = keychain.unwrap_store(cand, store)
        st = keychain.root_status(cand, store, deks)
        if st["alive"] or st["partial"]:
            install_root(installed, cand)
            root = cand
            kind = "alive" if st["alive"] else "partial"
            note(f"root installed from {root_file} ({st['unwrapped']}/{st['entries']} entries unwrapped, {kind})")
        else:
            return [f"the root file {root_file} unwraps nothing (a rotated root is suspected)"]
    else:
        root = keychain.read_root_hex(str(installed)) if installed.exists() else None
        deks = keychain.unwrap_store(root, store) if root is not None else None
        st = keychain.root_status(root, store, deks) if root is not None else None
        if st is not None:
            kind = "alive" if st["alive"] else ("partial" if st["partial"] else "dead (rotated?)")
            note(f"root at keys/root_v2.hex: {st['unwrapped']}/{st['entries']} entries unwrapped ({kind})")
        if st is None or not st["alive"]:
            deks = None                             # not held through the scan; re-derived if this root stays
            pid = kd._find_pid()
            if restart_client:                      # relaunch_client stops a running client first
                pid = relaunch_client(note) or kd._find_pid()   # no exe found: scan the running client
            if pid is not None:
                try:
                    found = scan_memory_root(store, pid=pid, note=note)
                except (RuntimeError, OSError) as e:
                    note(f"memory scan not available: {e}")
                    found = None
                if found is not None:
                    deks = keychain.unwrap_store(found, store)
                    fst = keychain.root_status(found, store, deks)
                    install_root(installed, found)
                    root, st = found, fst
                    note(f"root recovered from the client's memory "
                         f"({fst['unwrapped']}/{fst['entries']} entries unwrapped)")
                else:
                    note("the client's memory holds no root (current clients wipe it right after deriving it)")

    kept, problems = write_keystore_for(cfg, note, root, store, udir, old, scan=scan, deks=deks)
    del deks

    if problems:
        return problems
    if st is not None and (st["alive"] or st["partial"]):
        return []
    # a room is read only when its keystore entry holds a verified key, so count those against the room files
    keyed = sum(1 for relpath in kept if opened(kept, relpath))
    # the capture's room files: chatLogs_<digits>.edb only (chatListInfo.edb, cli_http_*.edb etc. are not rooms)
    rooms = sorted(n for n in os.listdir(os.path.join(udir, "chat_data")) if re.fullmatch(r"chatLogs_[0-9]+\.edb", n)) \
        if udir and os.path.isdir(os.path.join(udir, "chat_data")) else []
    keyed = min(keyed, len(rooms))
    if rooms and keyed == len(rooms):
        return []
    return [f"no live root on this machine: {keyed} of {len(rooms)} .edb rooms have a verified key and are read; "
            f"the other {len(rooms) - keyed} read as no_key until a root is derived "
            "(setup --provision [--scan] recovers one)"]
