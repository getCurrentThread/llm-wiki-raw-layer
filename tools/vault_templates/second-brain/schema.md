# Schema of the second-brain vault

How the pages of this wiki are made. Ingest follows it for every source: change it only with care, since a change holds
for every later page. What the wiki is for, and how people are named, is in `purpose.md`.

`raw/sources/<app>/...` holds the sources. They are never changed: the wiki is written from them, into `wiki/`.

## Page types

| type | folder | what it is |
|---|---|---|
| `source` | `wiki/sources/` | the summary of one source, exactly one per source |
| `entity` | `wiki/entities/` | a person, organisation, team, project, product or place that matters beyond one source |
| `concept` | `wiki/concepts/` | an idea, method, rule, technology or procedure |
| `synthesis` | `wiki/synthesis/` | a view across several sources: timelines and hubs |
| `comparison` | `wiki/comparisons/` | two or more things side by side, with a table |
| `query` | `wiki/queries/` | an answer worth keeping, or an open question |
| `schedule` | `wiki/schedules/` | days, weeks and months, written by a script |

One folder per type, no folders inside them. `wiki/index.md`, `wiki/log.md` and `wiki/overview.md` have no type of these.

- A source page: what the source is (app, room or sender, period), `## 요약`, `## 주요 내용` by topic, `## 결정과 할 일` when
  there are some, `## Related`. A source of small talk gets a few lines.
- An entity page: what it is and its part in the owner's work or life, then facts by topic, each with its date.
- A concept page: the definition, why it matters here, how it is used.
- An entity or concept gets a page of its own when it is central to a source or returns in several. A term that is only
  mentioned gets none.

{{RULES}}

## Timelines

A timeline tells what happened in one thing over a period, for example a course, a project or an incident. It is a
`synthesis` page whose file name ends in `-타임라인`, with three more frontmatter keys:

```yaml
kind: 운영
period_start: 2026-01-05
period_end: 2026-03-27
```

- `kind` is `커리큘럼`, `운영`, `사건` or `개인`: the monthly schedule pages list the timeline under it.
- An entry is `- 2026-01-05: ...`, always with the year, in the order of time.
- One timeline per source and period. Do not gather many sources in one timeline, and do not extend one for ever: start a
  new page for the next period.

## Schedules

`wiki/schedules/` holds `일정-일간-<YYYY-MM-DD>`, `일정-주간-<the Monday>`, `일정-월간-<YYYY-MM>` and `일간-일정`. Only the script
of the skill llm-wiki-schedule-refresh writes there: an ingest never makes or changes a page of the type `schedule`. A
date that a source tells goes into the source page, and into a timeline when it belongs to one.

## Hubs

A hub is a `synthesis` page tagged `hub` whose file name ends in `-허브`. It lists the pages of one large topic, and is
the entry point of the graph.

- It holds only `- [[file-name|title]]` lines under `##` sections, source pages under `## 출처` with one `### <app>` each,
  and `## Related`.
- The owner decides that there is a hub, and which sections it has. The script `hub_sync.py` adds new pages to it. An
  ingest never makes or changes a hub.
