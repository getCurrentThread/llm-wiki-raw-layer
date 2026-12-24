## Frontmatter

The first line of a page is `---`. Every page has these keys, each on one line:

```yaml
---
type: concept
title: "회의: 정하는 방법"
created: 2026-01-31
updated: 2026-01-31
tags: [회의, 절차]
related: [개발-팀, 의사결정]
sources: ["mattermost/개발 › 공지 (1a2b3c4d)/2026-01.md"]
---
```

- `type` is the page type of the page's folder (the table above).
- `title` is Korean, in double quotes when it holds a colon.
- `created` and `updated` are dates, `YYYY-MM-DD`. `created`, `type` and `title` never change; `updated` is the day of
  the last change.
- `related` holds bare file names without `.md`. Links with `[[ ]]` belong in the body only.
- `sources` names every source the page rests on, by its path below `raw/sources/`, in double quotes. A page without a
  source says so in its first paragraph.

## File names

- A page's file name is its title in kebab-case: Latin letters in lower case, words joined with `-`. Korean stays Korean;
  never romanize or translate it.
- A file name exists once in the vault, whatever the folder: links name a page by it.
- The slug of a source path, which names its summary page: the path below `raw/sources/` without `.md`, Latin letters in
  lower case, every run of other characters than letters, Korean included, and digits as one `-`, none at the end. The
  source `mattermost/개발 › 공지 (1a2b3c4d)/2026-01.md` has the page
  `wiki/sources/mattermost-개발-공지-1a2b3c4d-2026-01.md`.

## Pages

- Language: Korean, short declarative sentences. Names of products, commands, paths and code stay as they are.
- A page starts with `# <title>` and one paragraph that says what it is about. A reader who has never seen the source
  understands it.
- State what the sources say, and name the exact subject of each claim. Mark a guess with 추정. Write absolute dates, never
  "어제" or "다음 주".
- No long quotes: summarize, and quote at most a short phrase. Tables, settings, commands and code that matter are copied
  as they are.
- People: as `purpose.md` says. Never write a phone number, an email address, an account or card number, a password, a
  token or a key into the wiki.
- `[[file-name|text]]` links to a page that is there. A term without a page stays plain text.
- `## Related` at the end lists pages worth reading next, one `- [[file-name|title]]` a line.

## Contradiction Handling

When a source contradicts a page, neither claim is deleted. Both pages get a `## 모순` section with the two claims, the
source and the date of each, and which one is newer. When the newer one plainly replaces the older one (a date that
moved, a new version), the page states the newer one as the present and keeps the older one as history. When it stays
open, a page in `wiki/queries/` states the question and links both pages.

## Index and log

- `wiki/index.md` lists each page once, in the section of its folder: `- [[folder/file-name|Title]] — 한 줄 요약`. Add
  lines; never change or remove one.
- `wiki/log.md` is in the order of time: a new entry goes to the end of the file, `## [YYYY-MM-DD] ingest | Title` and a
  few bullets with the pages it made and changed. Older entries stay as they are.
- `wiki/overview.md` is the owner's introduction to the vault. An ingest does not change it.
