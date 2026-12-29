# -*- coding: utf-8 -*-
"""The project's apps, one App row each (rawlayer/registry.py): what the commands know of an app before its code is
imported. The label is the app's package (its folder next to manage.py), its data root's name and the <app> of every
command; its origins.py and search.py are imported when a process selects it. The rows are in name order: the order
of check, of `search all` and of every list of apps.

Never remove a row whose scheduled task is still registered (its runs would fail), nor one whose ledger already
holds its origins (every manifest holding their segments or containers would stop validating)."""
from appkit.setup import APP_DATA, credential_file, defaults, existing_path
from rawlayer.registry import App, Option, boolean, identifiers, nonnegative, text

GMAIL_EXCLUDED = ["SPAM", "TRASH", "DRAFT", "CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES"]
GMAIL_BODY_BYTES = 128 * 1024
GMAIL_PARTITION = 1000      # mails of one partition; what 0 means too


def _body_bytes(value):
    # nonnegative caps integers at 100000, less than GMAIL_BODY_BYTES
    if type(value) is not int or not 0 <= value <= 16 * 1024 * 1024:
        raise ValueError("body byte limit")
    return value


def _https(value):
    if not isinstance(value, str) or (value and not value.startswith("https://")):
        raise ValueError("mm_url")
    return value


def _kakaotalk_defaults(cfg, note):
    # the placeholders this app resolves itself: the client's user directory and its own outputs under the data root
    from kakaotalk import provision  # noqa: PLC0415
    provision.fill_defaults(cfg, note=note)


def _kakaotalk_provision(cfg, note, restart_client=False, scan=False, root=None):
    # the inputs no command can read anywhere else: the root key and the keystore
    from kakaotalk import provision  # noqa: PLC0415
    return provision.provision(cfg, note, restart_client, scan=scan, root_file=root)


APPS = {app.label: app for app in (
    App("claudecode", archive="cc",
        options=(Option("cc_sync", False, boolean), Option("cc_claude_dir", "", text)),
        wiki=("cc", "chat"),        # a session is a conversation: `manage.py collect claudecode`
        schedule={"task": r"\llm-wiki\claudecode-capture", "start": "02:44", "every_hours": 3, "limit_hours": 1,
                  "description": "Capture Claude Code transcripts and update its search index"},
        setup_defaults=lambda cfg, note: defaults(cfg, note, data={"sources.cc_archive": "archive"},
                                                  home={"cc_claude_dir": (".claude",)}),
        task_checks=lambda cfg: existing_path(cfg, "cc_sync", "cc_claude_dir", "folder", "home")),

    App("discord", archive="dc",
        options=(Option("dc_exclude_patterns", [], identifiers, attr="dc_exclude"),
                 Option("dc_sync", False, boolean), Option("dc_channel_ids", [], identifiers),
                 Option("dc_desktop_path", "", text)),
        wiki=("dc", "chat"),
        schedule={"task": r"\llm-wiki\discord-capture", "start": "00:14", "every_hours": 3, "limit_hours": 1,
                  "description": "Capture Discord archive and update its search index"},
        # the archive in the data root; the desktop cache folder in the owner's profile (SYSTEM's %APPDATA% is the
        # system profile's), filled only when it is there
        setup_defaults=lambda cfg, note: defaults(cfg, note, data={"sources.dc_archive": "archive"},
                                                  home={"dc_desktop_path": (*APP_DATA, "discord")}),
        # the task runs as SYSTEM, whose %APPDATA% is the system profile's: the desktop cache must be named
        task_checks=lambda cfg: existing_path(cfg, "dc_sync", "dc_desktop_path", "folder", "%APPDATA%")),

    App("gmail", archive="gm",
        options=(Option("gm_sync", False, boolean), Option("gm_imap_user", "", text),
                 Option("gm_imap_password_file", "", text), Option("gm_exclude_labels", GMAIL_EXCLUDED, identifiers),
                 Option("gm_volatile_labels", ["UNREAD"], identifiers),
                 Option("gm_body_max_bytes", GMAIL_BODY_BYTES, _body_bytes),
                 Option("gm_partition_max_messages", GMAIL_PARTITION, nonnegative)),
        wiki=("gm", "mail"),
        schedule={"task": r"\llm-wiki\gmail-capture", "start": "00:44", "every_hours": 3, "limit_hours": 1,
                  "description": "Capture Gmail archive and update its search index"},
        # the archive and the app password file, both in the data root
        setup_defaults=lambda cfg, note: defaults(cfg, note, data={"sources.gm_archive": "archive",
                                                                   "gm_imap_password_file": "app_password.txt"}),
        task_checks=lambda cfg: credential_file(cfg, "gm_sync", "gm_imap_user", "gm_imap_password_file",
                                                "the app password file", "app password")),

    # config.json "sources": absolute paths that must exist
    # kk_images_include: the rooms whose photos `manage.py images kakaotalk` sends to Claude (whole titles,
    # casefolded; [] = none)
    App("kakaotalk", source_keys=("backup_decrypted", "kakao_user_dir", "keystore"),
        options=(Option("kk_images_include", [], identifiers),),
        wiki=("kk", "chat"),        # `manage.py collect kakaotalk`, only when the owner asks
        schedule={"task": r"\llm-wiki\kakaotalk-capture", "start": "01:14", "every_hours": 3, "limit_hours": 2,
                  "description": "llm-wiki-raw-layer kakaotalk: capture the KakaoTalk inputs into the raw ledger every "
                                 "3 h, then update the search index"},
        setup_defaults=_kakaotalk_defaults, setup_provision=_kakaotalk_provision,
        windows_only="it reads the chat files of KakaoTalk for Windows, and the Mac client keeps its own encrypted in "
                     "its app container, which this project does not open"),

    # the archive directory (mattertok's format; the app's fetch step keeps it current). Channels whose display name
    # or name contains one of mm_exclude_patterns (casefolded) are not read (mattertok's rule). mm_sync: live capture
    # runs the app's fetch step first (mattermost/fetch.py); mm_url is the server and mm_token_file a private file
    # under the data parent holding the session token `--login` writes. mm_files_max_mb: the fetch step also keeps
    # each attached file of at most this many MB (0: none). mm_images_include: the channels whose pictures
    # `manage.py images mattermost` sends to Claude, of the posts of the last mm_images_days days: whole
    # names, casefolded, of channels, of teams (every channel of it; the name in the URL) or team/channel; [] = none.
    App("mattermost", archive="mm",
        options=(Option("mm_exclude_patterns", [], identifiers, attr="mm_exclude"),
                 Option("mm_sync", False, boolean), Option("mm_url", "", _https),
                 Option("mm_token_file", "", text), Option("mm_files_max_mb", 0, nonnegative),
                 Option("mm_images_include", [], identifiers), Option("mm_images_days", 30, nonnegative)),
        wiki=("mm", "chat"),
        schedule={"task": r"\llm-wiki\mattermost-capture", "start": "02:14", "every_hours": 3, "limit_hours": 1,
                  "description": "llm-wiki-raw-layer mattermost: capture the Mattermost archive into the raw ledger "
                                 "every 3 h, then update the search index"},
        # the archive and the token file --login writes, in the data root; mm_url and mm_exclude_patterns are the
        # owner's to give (an organisation's values, never defaults)
        setup_defaults=lambda cfg, note: defaults(cfg, note, data={"sources.mm_archive": "archive",
                                                                   "mm_token_file": "token.txt"}),
        task_checks=lambda cfg: credential_file(cfg, "mm_sync", "mm_url", "mm_token_file", "a token file", "token")),

    App("notion", archive="nt",
        options=(Option("nt_sync", False, boolean), Option("nt_page_ids", [], identifiers),
                 Option("nt_max_pages", 0, nonnegative), Option("nt_desktop_path", "", text)),
        wiki=("nt", "page"),
        schedule={"task": r"\llm-wiki\notion-capture", "start": "03:29", "every_hours": 6, "limit_hours": 1,
                  "description": "Capture Notion archive and update its search index"},
        # the archive in the data root; Notion's database in the owner's profile (SYSTEM's %APPDATA% is the system
        # profile's), filled only when it is there
        setup_defaults=lambda cfg, note: defaults(cfg, note, data={"sources.nt_archive": "archive"},
                                                  home={"nt_desktop_path": (*APP_DATA, "Notion", "notion.db")}),
        task_checks=lambda cfg: existing_path(cfg, "nt_sync", "nt_desktop_path", "file", "%APPDATA%")),
)}
