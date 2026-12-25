# Claude Code raw-layer app

`cc_archive` holds the owner's Claude Code conversations, copied by `claudecode/fetch.py` from their `.claude` folder
(layout, projection and row fields: `fetch.py`, `origins.py`, `tests/`; search: `search claudecode --help`).

- Claude Code deletes transcripts after about 30 days: the archive is the only copy. A missing source file is never a
  deletion; its archive stays.
- Prompts and the first 200 characters of `Bash`/`PowerShell` commands are stored as typed: a secret typed there is kept.
  Tool results, thinking, attachments and pasted contents are left out on purpose.
- Any fetch error (`errors`) stops live capture (`cc_archive status=error`, exit 75); a file still growing or a non-JSON
  line is not one.
- Fetch output and exceptions carry counts and categories only, never text, paths, ids or names.
- Answers follow AGENTS.md's masking rules.
