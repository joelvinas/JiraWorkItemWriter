# Team-managed findings (Phase 10b, Steps 1 and 2)

Observed live on 2026-10-04 on the site `rooting-for-data`, as the writer account (Story-Writer-Bot), **GET calls only**, through the gateway on REST API v3. No credentials appear here. Anything not checked is marked **not checked**.

## Step 1: what Jira reports

| | DROP "BobbyTables" | TRASH "DeleteMe-API-Test" |
|---|---|---|
| Project id | `10037` | `10036` (recreated; the old `10003` is gone) |
| `style` | `next-gen` | `classic` |
| `simplified` | `true` | `false` |
| Issue types (id, name, hierarchy level) | 10051 Subtask (-1), **10052 Epic (1)**, **10053 Story (0)**, 10054 Bug (0), 10055 Task (0) | **10000 Epic (1)**, **10017 Story (0)**, 10018 Sub-task (-1), 10019 Bug (0), 10020 Task (0) |
| Epic and Story exist | yes, both | yes, both |

Every issue type id differs between the two projects, so no id can be carried from one project to another. Bug and Task exist in both, and are not managed by this app.

### The seven custom fields

All seven are **site-wide**: `GET /field` and `GET /field/search` each list every one exactly once, with no `scope`, and there are no same-name duplicates.

| Field | Id | Type |
|---|---|---|
| Phase | `customfield_10050` | short text |
| Document Section Reference | `customfield_10051` | short text |
| Relative Complexity Note | `customfield_10052` | paragraph (textarea) |
| Implementation Prompt | `customfield_10047` | paragraph |
| Acceptance Criteria | `customfield_10053` | paragraph |
| Technical & Architectural Guardrails | `customfield_10054` | paragraph |
| Unit & Integration Test Specifications | `customfield_10055` | paragraph |

The ids are the same in both projects.

### Create metadata (`/issue/createmeta/{key}/issuetypes/{id}`)

- **DROP Epic** (21 fields) and **DROP Story** (22 fields): every configured field is present with the expected name and type. Nothing is missing. Required on create: Summary, Issue Type, Project, Reporter (no other required fields).
- **TRASH Epic** (18) and **TRASH Story** (20): every configured field is present. Required on create: Summary, Issue Type, Project. Reporter is not asked for.
- Team-managed adds fields that company-managed does not show here (Development, Story point estimate, Rank, Issue color on Epic, Flagged, Reporter); company-managed shows Components, Fix versions and Priority instead. None of these matter to us.
- **`parent`** is on the Story create metadata in both: `schema {type: issuelink, system: parent}`, not required, operation `set`. Neither project's createmeta lists which issue types are allowed as a parent, so **whether an Epic is accepted as a Story's parent was not checked**. DROP and TRASH each hold only one Story and no Epic, so there was nothing to probe with a GET. This is settled by the first real Story create (Step 4 / Phase 11).
- `parent` is on **Story only**. Epic has no `parent` field (as expected: it is the top level).

### What the writer is not allowed to read

These return `401 Unauthorized; scope does not match` for the writer, in both projects: `GET /issuetypescreenscheme/project`, `GET /screens`, `GET /field/{id}/context`. They are admin-scope calls (`manage:jira-configuration` and friends). The writer's token also returns normal results for `GET /project/{key}`, `/issuetype/project`, `/field`, `/field/search`, createmeta and `/search/jql`.

### Other observations
- `GET /search/jql` with `project = DROP` fails with a 400: `DROP` is a JQL reserved word and the key must be quoted (`project = "DROP"`). Anything that builds JQL from a project key must quote it. The duplicate check in `epic_flow.find_issues` already quotes the key (`project = "{project}"`), so it is not affected.
- DROP-1 ("Delete This") exists, is a Story, has no parent, and its Acceptance Criteria is empty. TRASH-1 ("Delete this") is a Story with no parent.

## Step 2: the existing code, unchanged

`config.json` already lists DROP beside TRASH, each with Epic and Story only and the same fields (a config change, not a code change). I ran the Field check (`POST /api/fields/check`) as the writer with a throwaway directory, so nothing in the real folder was written.

**TRASH (company-managed): works.** Epic `10000` and Story `10017`; all seven fields `found` and `creatable`; Story has `parent_available: true`; no other required fields. Also reported: the `context` and `screens` detail for each field is `null`, because the writer cannot read those (the check marks it creatable from createmeta, as designed).

**DROP (team-managed): refused, by design of the old assumption.** The check stops with:

> DROP: team-managed project; only company-managed projects are supported

and returns no per-issue-type report for DROP. Because of that one problem the whole result is `ok: false`, **so the cache `field_ids.json` is not written, and TRASH's good result is not saved either**. The Epics page then falls back to the earlier cache or rebuilds each time.

The refusal is the only team-managed handling that exists (`jwi/fields/field_discovery.py`, near line 150). Nothing else was reached, so these were **not exercised** for DROP: field lookup, issue-type resolution, createmeta comparison, create, edit.

## What differs from the assumptions in the plan

| Phase | Assumed | Observed |
|---|---|---|
| 3 Field discovery | Company-managed only; a team-managed project is an error. Walks contexts and screens (admin-only detail) to explain a missing field. | The createmeta alone is enough to say "create-ready" for both styles: it is authoritative and the writer can read it. The context/screen walk is unavailable to the writer and not needed. The refusal of team-managed is the only blocker. All seven fields are site-wide, so the existing lookup by exact name finds them in `GET /field` already. |
| 4 Setup | Plan/apply creates fields, contexts and screens. | Not possible on team-managed (no screens or schemes to change). The fields are added per issue type from the space's layout editor, by a person. The seven fields were already created site-wide by Setup on TRASH and just need adding to each type's layout. |
| 9 Epic create | Project and issue-type ids resolved live; duplicate check by JQL. | Ids are resolved live from the project, and they differ per project, so that part holds. The JQL for the duplicate check must quote the project key (`"DROP"`), which is a reserved word; the existing code already does (`epic_flow.find_issues`). |
| 11 Story create | `parent` verified against Story createmeta. | `parent` is present on Story createmeta in both styles, but createmeta does not say Epics are accepted. That can only be shown by a create (or an attempt). |

## Gaps and open points (for your approval before Step 3)
1. The whole Field check is blocked by one team-managed project, and a failure in one project stops the cache being written for all. Step 3 should check each project on its own.
2. Whether the Epic- and Story-creating flow, and the Upload (edit) flow, work on a team-managed project is **not checked**; it needs Step 3's change first, then Step 4.
3. Whether Jira accepts an Epic as a Story's parent in DROP: **not checked** (see above).
