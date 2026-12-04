# Gmail raw-layer app

`gm_archive` holds mail that `gmail/fetch.py` reads over IMAP (archive layout, labels, exclusions, projection and
search: `fetch.py`, `imap.py`, `origins.py`, `tests/`, `search gmail --help`, `gmail/config.example.json`).

- Sign-in is IMAP with a Google app password only; never extract credentials from a browser or mail client. App
  passwords need 2-Step Verification (not with security keys only, a work or school account, or Advanced Protection)
  and a password change revokes them.
- An app password grants the whole mailbox with no read-only scope, so the fetch step itself stays read-only: EXAMINE,
  `BODY.PEEK[]`, UID SEARCH, never STORE, COPY, APPEND or EXPUNGE.
- The app password file stays under `<DATA_PARENT>`; never print or read it back.
- IMAP keeps no change history: every run lists the whole mailbox, and only a run that fetched every eligible message
  retires ids it no longer lists. A failed or bounded run retires nothing.
- Gmail limits a user to 15 IMAP connections and, by report, about 2,500 MB of IMAP downloads a day: a large
  mailbox's genesis may take several days of bounded runs (`--max-items`).
- A message captured before it was excluded keeps its content.
- Not implemented: Takeout seeding, attachment content indexing, credential extraction.
