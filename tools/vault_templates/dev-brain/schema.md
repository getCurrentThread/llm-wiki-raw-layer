# Schema of the dev-brain vault

How the pages of this wiki are made. Ingest and the monthly digests follow it: change it only with care, since a change
holds for every later page. What the wiki is for, and how people are named, is in `purpose.md`.

`raw/sources/claudecode/...` holds the sources, one folder per Claude Code session and one file per part of it. They are
never changed: the wiki is written from them, into `wiki/`.

## Page types

| type | folder | what it is |
|---|---|---|
| `source` | `wiki/sources/` | the summary of one source, exactly one per source |
| `worklog` | `wiki/worklogs/` | what was done in one source, exactly one per source (section Worklogs) |
| `entity` | `wiki/entities/` | a project, tool, library, service or machine |
| `concept` | `wiki/concepts/` | a technique, a cause of a fault with its remedy, a convention, a decision |
| `digest` | `wiki/digests/` | one project in one month (section Digests) |
| `comparison` | `wiki/comparisons/` | two or more things side by side, with a table |
| `query` | `wiki/queries/` | an answer worth keeping, a view across several pages, or an open question |

One folder per type, no folders inside them. `wiki/index.md`, `wiki/log.md` and `wiki/overview.md` have no type of these.
This vault has no hubs and no schedules.

- A source page: which project and period, `## 요약` in 3 to 5 sentences, `## 주요 내용` with what was found out, `## Related`
  with its worklog and its project. The course of the work is in the worklog, not here.
- An entity page of a project: what it is for, how it is built, the decisions that still hold and why. Its file name is the
  project's name as the worklogs' `project` has it. `## 월간 작업요약` at its end lists its digests.
- An entity or concept gets a page of its own when it is central to a session or returns in several. A command, file or
  library that is only mentioned gets none.
- Paths, commands, versions and error texts are copied exactly.

{{RULES}}

## Worklogs

Every source gets one worklog beside its summary: `wiki/worklogs/<slug of the source path>-작업기록.md`. Later parts of a long
source update the same page. Three more frontmatter keys, which the monthly digests are made from:

```yaml
project: llm-wiki-raw-layer
period_start: 2026-01-30
period_end: 2026-02-02
```

- `project` is the name of the project the session worked in: the name of its repository, or of its folder when there is
  none. All sessions of one project carry the same name, so look for it in `wiki/entities/` and the other worklogs first.
- `period_start` and `period_end` are the first and the last day of the work in the source, `YYYY-MM-DD`.
- `related` names the project's entity page, `sources` the one source.
- The body has these sections, empty ones left out:
  - `## 목표`: what was asked for.
  - `## 작업 내역`: `- YYYY-MM-DD: ...`, in the order of time.
  - `## 결정`: what was chosen, over what, and why.
  - `## 결과`: what works now, with what proves it (tests, commits, measurements).
  - `## 남은 일`: what was left open.

## Digests

A digest is the work on one project in one month: `wiki/digests/<project>-<YYYY-MM>-월간-작업요약.md`, `type: digest`. Only a
digest run writes it, from the worklogs whose period touches the month; an ingest never makes or changes one.

- `sources` lists every worklog it was made from as `"worklogs/<file name>.md"`, `related` the project's entity page.
- `## 요약`: 3 to 5 sentences on the whole month.
- `## 한 일`: by topic, not by session, with dates. `## 결정`, `## 결과` and `## 남은 일` as in a worklog; what a later session
  of the month finished is not open any more.
- `## 세션`: one line for each worklog, `- [[file-name|title]] (기간)`.
- The project's entity page gets a line for it under `## 월간 작업요약`, and `wiki/index.md` one under `## Digests`.

## Stubs

A page tagged `stub` stands for a page that is in another vault. It holds one line with an `obsidian://` link to it.
The script `project_vaults.py` makes stubs when it moves the pages of a repository into a vault of its own. Never edit or
extend a stub and never make a second page beside it: link to it as to any page.
