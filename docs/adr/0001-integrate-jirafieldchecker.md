# ADR 0001: Absorb JiraFieldChecker into JiraWorkItemWriter; build Epic and Story creation on top

Status: Proposed (draft for review)
Date: 2026-10-02
Supersedes: earlier drafts of this ADR.

## Context

### The pipeline this tool serves
1. **Epic Generation prompt** reads the Architecture Document and emits `epics.yaml`. It has no access to Jira, so it can only emit *proposed* keys (`@@Epic-NN@@`; the first drafts used `PROJ-Epic-NN`, which the app still accepts).
2. **This tool creates the Epics** in Jira, one at a time. It learns each real key as Jira returns it. TRASH (company-managed) and DROP (team-managed) are the sandbox projects.
3. **Story Prep (Mise) agent** runs one chat per Epic and emits one `[key]_YAML.md` per story.
4. **This tool creates the Stories**, each under its Epic. All stories under one Epic are processed as a unit.

**JiraFieldChecker** was a spike to get the custom fields created in TRASH. It has been absorbed into this tool and removed.

### What existed when this ADR was drafted
- **Writer (this repo):** Flask app that builds a payload from one story YAML and `PUT`s an edit to `/rest/api/2/issue/{key}`. Field IDs are hardcoded in `field_map.json` from an RTFD export (`customfield_10074/75/140/141`). Its `X-TBD-n` placeholder logic only handles an issue's own key.
- **Checker (sibling dir):** CLI that verifies readiness through create metadata and can create fields, contexts and screens (additive only). TRASH IDs were `customfield_10043` to `10049`.
- **Since then:** the writer sends through the gateway on REST API v3, field ids come from the Field check, `X-TBD-n` is retired and the Checker folder is deleted.

### What the producers emit
From the two agent prompts and `epics.yaml`:

| | Epic (`epics:` list) | Story (`jira_fields:`, one per file) |
|---|---|---|
| Identity | `key: "@@Epic-NN@@"` (proposed) | `key: "@@Story-EE-NN@@"` (proposed; `EE` = parent epic number) |
| Parent | none | `parent:` = the epic's key as given to the Mise agent (the real Jira key, decision 6) |
| Fields | `summary`, `description`, `phase`, `document_section_reference`, optional `relative_complexity_note` | `summary`, `description`, `acceptance_criteria`, `dependencies`, `technical_architectural_guardrails`, `unit_integration_test_specifications`, `implementation_prompt` |
| Cross-references | Epic descriptions cite other Epics by proposed key, including later ones ("deferred to @@Epic-07@@") | `dependencies` cite only stories **of the same epic** |

The producers first used `PROJ-Epic-NN` and `PROJ-Story-EE-NN`; decision 5 explains the change.

### Terminology: Jira "key" vs "issue ID"
Jira's create call returns both a **key** (`TRASH-12`) and a numeric **ID** (`10045`). Text, `parent` and links use the key; the ID is stable if the project is ever renamed or re-keyed. This ADR stores **both** in the key map and uses the key in all YAML and text. Where the requirements say "issue ID", read "the key Jira assigned, with the ID kept alongside".

### Where README v5 disagrees with the producers and the decisions below
README v5 is provisional. The items below need correcting in it when this work lands.

| Topic | README v5 | Resolution |
|---|---|---|
| Epic identity | `id` field, prompt update "pending" | Use the existing `key` (proposed key). No `id`. |
| Epics need key resolution? | "Epics do not need temporary IDs" | They do: Epic text cites other Epics. See decision 4. |
| Story parent field | `parent_epic` | `parent`, per the Mise spec. |
| `relative_complexity_note` | Not pushed | **Pushed** (decided): a human reads it in Jira, and embedding it in another field would let an AI misread it. |
| Cross-chat story references | Allowed | Same-epic only; each Epic's stories are processed as a whole. |
| Internal key format | `@@TRASH.Story.12-03@@` | See decision 5. |
| Field validation gate | New feature | Same job as the Checker's create-metadata check. See decision 2. |
| Credentials | Single `.env`, `JIRA_USER` + token against the site URL | Two service accounts via the gateway: `.env.writer` for the app; `.env.admin` for the Setup page's plan and apply and the Self-check's read-only admin check. See decisions 3 and 9. |

## Scope

### In scope
1. **Jira client, field-readiness check and field setup** folded in from the Checker, then the Checker is retired. Setup uses the interim admin account and is a separate page from the day-to-day Epics and Stories pages.
2. **Config** (`config.json`: the site, the projects and the fields they use; secrets in `.env.*`), as README v5 plans. The Checker's field and issue-type declarations merge into it.
3. **Epic level:** ingest `epics.yaml`; review one at a time; validate; create; resolve proposed keys incrementally; record the key map.
4. **Epic export** with real Jira keys written back: one file per Epic, one combined file, or both (decision 6).
5. **Story level:** ingest `[key]_YAML.md`; verify the parent Epic exists and is an Epic; create under it; create links as both ends exist.
6. **An instructions page** in the app, derived from `SETUP-service-accounts.md`: creating the two service accounts, finding the cloud ID, token scopes, filling in the `.env` files, verifying, and the grant-then-revoke routine for the admin account (decision 3).
7. **SQLite persistence:** key map, push status, and a field-by-field record of what Jira held after each write (decision 12).
8. **Offline tests** against a stateful fake Jira; live checks are manual and gated.
9. **Adoption of existing Epics** after a lost database (decision 13).
10. **Team-managed projects** next to company-managed ones (decision 14).
11. **Links between Stories, and their direction** (decision 15); **issues deleted in Jira** (decision 16).
12. **Local protection** of the app and its **runtime** (decisions 17 and 18).

### Out of scope
- Granting or revoking the admin account's Jira administrator group membership. That stays a manual step in Atlassian's admin site; the app only documents it.
- A "check Jira against what we pushed" view over every issue the app created (the "is Jira current?" cross-check, a roadmap item in README v5). It is not built. (Edits to Epics after creation are in scope: decision 4.)
- Cross-epic story links (deliberately not encoded; ordering between epics is a human call).
- **Task and Bug.** People create them; the app creates and edits Epics and Stories only, in every project it manages.
- **Adoption of existing Stories** (matching Stories already in Jira after a lost database). Not built: a same-summary Story under the same parent stops the create instead.
- **Attaching the source YAML to Jira issues.** Planned, not designed (see the plan).
- **Hosting, or use by more than one person** (decision 18).

## Decision (proposed)

**1. Absorb the Checker's client as modules, at the top level beside `app.py`.** (The Checker folder is deleted, so nothing is imported from it; the code was copied in.) `jwi/access/jira_client.py` takes the Checker's `Jira` class, the service-account token with the cloud ID through the gateway (OAuth and the classic site-URL mode were not ported), and the retry rules: retry 429 for any method (Jira did not process the request, as Atlassian documents it) and 5xx for GET only. A failed or 5xx create is therefore never retried into a duplicate. Calls go through it, **with one exception: `/api/send` (Edit mode) uses a direct `requests.put`, so the client's retry rules do not apply to it** (one attempt, a 30-second timeout). `sys.exit`, `print` and `input` became exceptions and return values.

**2. The README's "field validation gate" is the Checker's create-metadata check.** Before any push, the gate confirms via `/issue/createmeta` that every field the issue uses is accepted for the target project and issue type. It also reports other required-on-create fields and whether `parent` is available (needed at Story level). This runs on the writer credential alone, live on every create, never from a saved file. Where Jira refuses the finer-grained context and screen reads (they need Administer Jira), the result degrades to "unknown", and `createmeta` remains the authority. For team-managed projects it is the only authority (decision 14).
- **Parent check (Stories):** the parent must exist, be in the same project, and be that project's Epic: its issue type id must equal the Epic type id read from the same project's create metadata, with the hierarchy level (1 for an Epic) only a cross-check. Jira's own refusal of a create is shown as it is, and nothing is assumed to be accepted in another project. Every dependency's link type must exist on the site (decision 15).
- **No preview while the gate refuses:** when the live gate fails, prepare returns the refusal and a `blocked` status, with no request body, and the duplicate search never runs before the parent has been read (an empty search under a missing parent cannot be told from "no duplicates").

**3. Setup keeps the two-account split, and the revocation is the safety control.** Creating fields, contexts and screen placements needs Administer Jira, so setup runs as `interim-site-admin` (`.env.admin`). That account is added to the Jira administrators group only while fields are being populated, then removed. Day-to-day work runs as `story-writer-bot` (`.env.writer`), whose token has **no site-level administrator scopes**. (Its rights inside a team-managed space are those the space's Access setting gives it; see decision 14 and the limits.)
- The Checker's create-field, add-context and add-to-screen code **is** ported, as the Setup page: a read phase that returns a plan, then an apply phase that performs only the items the user ticks. Fields and contexts are one approval group, and screens are another, as in `--yes` and `--yes-screens`. Additive only, as before.
- **Who reads `.env.admin`:** the Setup page's plan and apply routes, and the Self-check page's admin check, which signs in and makes read-only calls. The Epic, Story, Field check and Edit flows use `.env.writer` only; a test asserts that the Epic and Story flows and their routes never reference the admin credential. Neither credential is ever sent to the browser.
- **Setup never plans or applies anything for a team-managed project:** such a project has no screens or schemes to change, and `apply` refuses any item that belongs to one (decision 14).
- While the admin account is out of the administrators group, its token is inert for configuration changes. The Setup page reports that plainly (the Checker's "calls Jira refused" list) and links to the instructions page.
- If `.env.admin` is absent, the Setup page shows why, and its checklist for team-managed projects still works with the writer credential (read-only). Nothing else in the app depends on the admin account.
- The instructions page tells the operator to add `Interim-Site-Admin` to the Jira administrators group **only if they want the Setup page to create fields automatically**, and to remove it afterwards. Without that, the operator creates the missing fields in Jira by hand from the same field list.
- The instructions page is the setup guide rendered from its Markdown file; the Setup page's plan and checklist are what read the declared fields from `config.json`, so what they expect cannot drift from what the gate checks.

**4. Cross-references resolve when both ends exist, incrementally.** Epics are never blocked by later Epics, and Stories never reference fictional stories elsewhere.
- **Creating Epic B:** its own text is first rendered with every already-known key swapped in. Any reference to a not-yet-created Epic stays as the proposed key and is held as pending.
- **After B exists:** the tool finds every earlier Epic whose text referenced B's proposed key, re-renders it, and `PUT`s the update. A later Epic therefore fixes up the earlier ones that pointed at it.
- **Stories:** a Story's text that mentions a sibling Story is fixed up the same way. `dependencies` are held pending and created with `POST /issueLink` as soon as both stories exist, so by the end of the Epic's set all links exist. The direction of a link, the checks before one is made and what happens when an issue disappears from Jira are decisions 15 and 16.
- **Rendering** always starts from the original text with proposed keys, not from Jira's current text. Before a fix-up overwrites, the tool reads the issue from Jira and compares the fields it is about to write with the snapshot taken after its last write (decision 12). If someone edited the issue in Jira in the meantime, it stops and asks instead of overwriting. **Edit mode has neither this guard nor the gate:** it sends the reviewed JSON for the key given after a confirmation.
- **Matching** is whole-token only, so `@@Epic-1@@` never matches inside `@@Epic-17@@`.
- A payload with an unresolved key in a field **being sent** is refused, except for references deliberately held pending (shown as such in the review).

**5. Proposed keys must not look like Jira keys.** The Mise agent should write internal keys in a format that cannot be mistaken for a real key. The first drafts' `PROJ-Epic-NN` and `PROJ-Story-EE-NN` share the `ABC-nn` look. The key patterns live in one place in the code (`keys.FORMATS`), the old format is still accepted, and a new format needs no other change. **Decided format:** `@@Epic-03@@` and `@@Story-03-01@@` (no project-like prefix; the delimiters avoid Jira wiki markup and partial matches). `epics.yaml` has been regenerated in this format and used; the Epic Generation prompt and the Mise spec are being updated by the project owner.

**6. The database is the record, and the Epics are exportable.** As each Epic is created, the database (`workitems.db`, decision 12) gains its `jira_key` and `jira_id`. The export is built on request from the Epics file with every known key swapped in (not from Jira's current text, so a person's edit in Jira is not exported). It is shown as a preview and written to `output/` only when the person asks. It produces:
- **separate files**, one Epic each (the input the Mise agent takes, one chat per Epic), and/or
- **one combined file** (historical archive).

- **Per-Epic file:** the **bare Epic block** (decided), the same fields as one entry of the `epics:` list, with no wrapper, named by the real Jira key (for example `TRASH-12.epic.yaml`). The real key is stated explicitly in `key` inside the file. The combined file keeps the `epics:` list. Epic-level ingest therefore accepts either an `epics:` list or a single bare Epic block (the exported form is read back too); Story-level still requires `jira_fields:`.
- The exported Epic keeps its original proposed key in `proposed_key` and carries the real key in `key`. Epic text in the export has real keys swapped in wherever they are known; an Epic not yet created is listed, not exported.
- **This needs a Mise spec change.** See "Mise and Epic Generation changes" below. The tool also accepts a story whose `parent` is a proposed key and maps it through its key table, so a story generated the old way still works.

### Mise and Epic Generation changes (details for decision 6)

| Item | Today | After |
|---|---|---|
| Epic Generation: epic key | `key: "PROJ-Epic-NN"` | `key: "@@Epic-NN@@"` |
| Epic Generation: cross-references in text | cite `PROJ-Epic-NN` | cite `@@Epic-NN@@` |
| Mise input: Epic block | `key` is the proposed key | `key` is the **real Jira key**; `proposed_key` holds `@@Epic-NN@@` |
| Mise: story `key` | `PROJ-Story-EE-NN`, `EE` from the Epic's key | `@@Story-EE-NN@@`, `EE` from the Epic's **`proposed_key`** |
| Mise: story `parent` | the Epic's `key` as given (proposed) | the Epic's `key` as given (**now real**, such as `TRASH-12`) |
| Mise: Epic arrives with a real key | stop and ask the human for the Epic number | no longer a special case; the number comes from `proposed_key`. Stop and ask only if `proposed_key` is missing |
| Mise: dependencies between stories | cite sibling temporary keys | unchanged apart from the new format; `inward_issue` is the story that is blocked by its dependency, `outward_issue` is the dependency (decision 15) |
| Mise: link types | a table that includes a type the site lacks (`Depends`) | only types the site has (for example Blocks, Cloners, Duplicate, Relates); the app refuses any other before any write |
| Mise: a leftover `@@Epic-NN@@` token in Epic text | not applicable | an Epic that has not been created yet; cite it as written and never treat it as a real key |
| `relative_complexity_note` | ignore | unchanged; ignored, though now also pushed to Jira |

**Decided:** the Mise agent must see the real Jira key, stated explicitly in the exported Epic file. It writes `parent` as that real key, so each story file is self-describing and the tool only has to verify in Jira that the Epic exists. The alternative (leave `key` proposed, add a separate `jira_key`, map `parent` at push time) was rejected.

**7. Epics first, Stories second.** There is an Epics page and a Stories page (with Create and Edit modes); an Epic file given to the Stories page, or the other way round, is refused with a message that says which page to use. Pushing a story checks with Jira that `parent` exists and is an Epic (decision 2).

**8. Field IDs are rebuilt from Jira with GET calls, not hand-maintained.** The app can regenerate `field_ids.json` at any time: it matches each declared field by name and type, then confirms readiness per issue type with `GET /issue/createmeta/...`. For a company-managed project the fields come from `GET /field`; for a team-managed project they are matched by exact name and type in that project's own create metadata, because the site-wide list can hide them (decision 14). These are read-only calls that work on the writer credential, so no administrator is needed to refresh the file.
- `field_ids.json` is therefore a **by-product**, not a source of truth. It is git-ignored (site-specific). Each check checks every configured project on its own; **the file holds only the projects that passed the latest run** (with each one's style), and is removed when none passed, so a failed project's old entry is never trusted: it is rebuilt live when needed. **The pass/fail answer always comes from Jira**: no screen shows a saved report as a status, and deleting or corrupting the file changes nothing. The Field check page runs the check automatically each time it opens and shows each project's result; it is read-only for Jira.
- Where an id is needed (for example to build a payload) and the project is missing from `field_ids.json`, it is rebuilt by running the check; if the check fails the reason is shown and no id is guessed.
- If the check finds a field missing, ambiguous, or of the wrong type, the UI says so and points to the Setup page and the instructions page (or, for a team-managed project, the layout guide); it never falls back to RTFD IDs.
- `field_map.json` holds no custom fields at all, only the built-ins (`summary` and `description`) and the dependencies mapping; the list of custom fields, their YAML keys and their formats is `config.json`, and their ids come from this check. `fieldmap.fields_for(config, cache, project, issue_type, field_map)` combines the three for one issue type.
- The declared field list stays in `config.json` (see decision 10).

**9. The writer moves to the gateway and the service-account credentials.** (Confirmed: the Checker has been tested this way, and the connection was also validated with Postman.) Service-account tokens work only through `https://api.atlassian.com/ex/jira/{cloudId}/...`, not on the site URL. The writer's current `JIRA_BASE_URL` + `JIRA_USER` + token in `.env` therefore changes to `JIRA_EMAIL` + `JIRA_API_TOKEN` + `JIRA_CLOUD_ID` in `.env.writer`, with Basic auth, as `SETUP-service-accounts.md` describes.
- **Scopes the app uses:** `read:jira-work`, `write:jira-work`, `read:project:jira` (to read a project's style, decision 14) and, optionally, `read:jira-user`. They cover reading create metadata and issues, creating and editing issues, and creating issue links. They do not include any configuration scopes, which is intended.
- **`write:attachment:jira`** may also be on the token. It is reserved for a planned feature (attaching the source YAML of an Epic or Story to its issue) and nothing in the app uses it today. `write:jira-work` may already cover adding attachments, which would make it redundant. [assumed: the project owner's plan; not checked against a real attachment call]
- **Delete:** the app has no delete code. Whether the writer account can delete issues is **unverified**: Atlassian describes the classic scope `write:jira-work` as including deleting issues, so a leaked token may reach that far (see the limits).
- Scopes cannot be edited on an existing token, so if a call is refused with a scope error the fix is a new token.

**10. `config.json` has two jobs and one name.** README v5 plans a `config.json` for the Jira site and projects (git-ignored). The Checker's `config.json` (copied into this repo) declares the custom fields and which issue types use them. These are merged into one file: `site`, the `projects` (each with its issue types and the fields they use, and optionally a `style`, decision 14) and the field declarations (`type`, `yaml_key`, `format`). The cloud ID and credentials stay in the `.env.*` files, never in `config.json`. **Decided:** `config.json` is git-ignored, because it is local to one tenant and not needed to replicate the repo. A tracked `config.example.json` is the template for new users (copy it to `config.json` and set the project key). **A real-site `config.json` lists only the target project**, so that no write can land in another project. `field_map.json` is not part of this: it keeps only the built-in fields and the dependencies mapping (decision 8), and the formats are the ADF formats declared in `config.json` (decision 11). IDs are looked up per project and issue type. If the gate cannot find a required field, the UI points to the instructions page and does not fall back to RTFD IDs.

**11. The app uses Jira REST API v3 and Atlassian Document Format (ADF), not v2 and wiki markup.** (Decided after the Phase 2 live checks.) In v3 the description and the multi-line custom fields must be ADF objects; single-line custom fields stay plain strings.
- ADF text nodes are literal, so the snake_case names, asterisks and braces in Epic text need no escaping: ADF removed the wiki-markup concern.
- A small converter (`jwi/core/adf.py`) turns YAML text into ADF. Each multi-line custom field declares a `format` in `config.json` (validated by `jwi/core/settings.py`; allowed only on textarea fields; default `text`):

  | `format` | Stored in Jira as | Used for |
  |---|---|---|
  | `text` | paragraphs (blank line = new paragraph, newline = line break) | Relative Complexity Note, descriptions |
  | `gherkin` | one code block tagged `gherkin`, whitespace exact | Acceptance Criteria |
  | `markdown` | one code block tagged `markdown`, source kept character for character | Implementation Prompt, Technical & Architectural Guardrails |
  | `markdown-rendered` | Markdown pipe tables become real Jira tables; other text becomes paragraphs; `` `code` `` and `**bold**` become marks | Unit & Integration Test Specifications |

  **Decided:** the Implementation Prompt stays raw Markdown so it can be copied into an IDE agent exactly, even though it embeds the test-spec table verbatim; the same table in its own field renders as a grid. `markdown-rendered` deliberately covers only tables, inline code and bold; headings, lists and underscores stay literal text. The old `{noformat}` and `{{...}}` wrappers go away. The system fields (`summary`, `description`) are not in `config.json`; their layout stays in `field_map.json`.
- **Line breaks:** in the `text` format each source newline inside a paragraph becomes a line break, so Epic text wrapped at about 100 columns in the source looks ragged in a wide pane. How to handle that (change the producing prompt, or reflow in the converter) is open.
- Reading back, Jira returns ADF. See decision 12 for how the app uses that to detect edits made in Jira.
- Live check (TRASH): a plain-string description is refused with 400 ("not valid Atlassian Document Format"); creating an Epic and Stories with ADF, editing an Epic description to swap a proposed key for a real one, linking, and reading everything back all succeed with the writer's scopes. The 2,565-character Epic-01 description round-trips exactly. The same round trip was seen on a team-managed project (the plan's live results).
- JQL search (`/search/jql`) works on the writer credential, which the duplicate pre-checks need.

**12. Edits made in Jira are detected from Jira's own JSON, field by field, not from XML.** README v5 planned to hash the issue's XML export. That view lives only on the site domain (`/si/jira.issueviews:issue-xml/...`); through the gateway, where service-account tokens work, it answers 401. `GET /rest/api/3/issue/{key}` works on the gateway, so the record of what we wrote is built from that JSON.
- **What is stored: one record per write, and one record per managed field in it.**

  ```
  snapshot         uid (GUID, primary key) | issue_id | issue_key | entry_date | event
  snapshot_field   uid (-> snapshot)       | field_id | field_value | value_hash      (primary key: uid + field_id)
  ```

  `issue_id` is Jira's numeric id, which never changes; `issue_key` (TRASH-12) is kept as it was at the time. `entry_date` is a UTC timestamp with sub-second precision, and (`issue_id`, `entry_date`) is unique. The field rows point at their snapshot by `uid` instead of repeating the issue id and date, so two snapshots can never be confused if their timestamps collide; and `event` says why the snapshot was taken: `created`, `updated`, `observed` or `adopted` (decision 13).
- **The managed fields** are the ones configured for the issue type: `summary`, `description`, the custom fields in `config.json`, and `parent`. `field_value` is exactly what Jira returned for that field (a string, a parent key, or the ADF JSON, written as canonical JSON text), and `value_hash` is its SHA-256. A configured field that is empty in Jira is stored as `null`, not skipped.
- **The baseline comes from Jira, not from what we sent.** After every write (create, or a fix-up `PUT`) the app reads the issue back with `GET` and records the managed fields as Jira returned them. Later reads are compared to that record, Jira to Jira, so it does not matter whether Jira would have reshaped what we sent.
- **Comparison is field by field, on the fields that matter.** Anything that is not a managed field is never recorded and never compared: comments, labels, status, assignee, and any field added to Jira that is out of scope. A managed field with no earlier record (for example one added to `config.json` later) is "not tracked yet", not drift.
- **The overwrite guard looks only at the fields it is about to overwrite.** A key-swap fix-up rewrites a description, so only the description is compared; someone changing the Phase field in Jira does not block it, while someone editing the description does. When the guard finds a difference it first records an `observed` snapshot of what Jira holds now, so the history shows the person's edit instead of quietly absorbing it, then shows what Jira says against what we last wrote, and asks.
- **Updates by key add records, they do not replace them.** Each write is a new snapshot (a new `uid`), and the earlier ones are the history. **The baseline is the latest snapshot of our own writes or adoptions (`created`, `updated` or `adopted`), never an `observed` one**: an `observed` snapshot records what a person did, and if it became the baseline, a retry after a blocked update would compare Jira with that very edit, see no difference and overwrite it. Observing the same unchanged edit twice does not record it twice. This covers the fix-up edits of Epics and Stories; Edit mode does not use the guard (decision 4).
- **Format-sensitive, with a readable label.** Values are compared exactly, so a change of formatting counts. When two values differ, the report flattens both ADF values to text on the spot to say "words changed" or "formatting only"; no separate text fingerprint is stored.
- **Measured on TRASH (writer account, real Jira):** stored ADF was identical to the ADF sent for every field we use, including the table, and repeated reads are byte-stable. Adding a comment or a label left every managed field unchanged (a whole-issue hash changed, which is why that is not used). A reworded summary, one changed word in the description, a changed cell in a table, a changed custom field, and the app's own key-swap edit were each seen as a change to exactly that field; making words bold changed only the stored ADF, not the flattened text.

**13. Adoption of existing Epics (after a lost database).** The database is the only key map. If it is lost while Epics created by an earlier run still exist, the Epics page compares the file's Epics with the Epics in Jira, by summary (or an exported Epic's `jira_key`, or a person's choice), and offers to register the ones that already exist instead of creating them again.
- **Comparison:** each field is classified `same`, `formatting only`, `references only` (it differs only by proposed versus real keys) or `different`; keys are compared with proposed keys masked. An Epic is a **match** when no field is `different`.
- **Adopting a match writes nothing to Jira.** It registers the issue and records an `adopted` snapshot of what Jira holds now, which becomes the baseline. Formatting-only differences count as a match (a person probably fixed the formatting).
- **A difference is a person's decision**, shown side by side with the fields that match, who changed what and when (from the changelog) and the matching fields collapsed: **merge** (use that issue; differing fields are never overwritten later), **create a new Epic** (the duplicate prompt), **not now**, or **never match** (a separate, strongly worded confirmation; no undo; removing the Epic from the file is the easier, safer way to stop seeing it).
- **Policies:** two small tables keep a person's version safe: `adopted_field` (`formatting`: later key swaps are applied to Jira's own text so its formatting is kept; `diverged`: the field is never written) and `declined_match` (the permanent "never this issue for this Epic").
- Mentions of Epics that are not registered yet are queued as pending references, so they are fixed up when those Epics exist.
- **Not built for Stories** (out of scope): a Story with the same summary under the same parent stops the create instead.

**14. Team-managed projects are supported next to company-managed ones.** The target site is team-managed; the app creates and edits Epics and Stories only, in every project it manages, and every project id, issue type id and field id is resolved live, per project (nothing is copied between projects or hard-coded).
- **Style** is read once per project from Jira (`style`, then the `simplified` flag), falling back to an explicit `style` in `config.json` only when Jira refuses the project read. It is carried in the check's result, the cache and the Self-check page.
- **Create metadata is the authority.** A team-managed project has no screens, schemes or field contexts to read, so the check skips them: its issue types and its field ids come from that project's own create metadata, a field is create-ready when it is on that issue type's layout, and a field the site-wide list hides is still found there. A field missing from one issue type's layout fails only that type. Company-managed discovery is unchanged.
- **Each project passes or fails on its own**, and the cache keeps only those that passed (decision 8).
- **Setup never plans or applies anything for a team-managed project.** The fields are existing site-wide fields: a person adds them to the Epic and Story layouts in the space's layout editor, and the Setup page shows a live checklist (read with the writer account) and links to the guide `SETUP-team-managed-fields.md`.
- **The writer's rights in a team-managed space** are whatever the space's Access setting gives a service account (it cannot be added from the People page). What a real space needs is untested (see the limits).

**15. Links between Stories: direction, checks and words.** The Mise spec's meaning is that the story that "is blocked by" its dependency is the `inward_issue` of a `Blocks` link, and the dependency is the `outward_issue`. **Jira's API convention is the reverse:** the issue sent as `inwardIssue` is the one that gets the *outward* wording ("blocks"). This was observed live for **Blocks only**, on both project styles; the other link types are assumed to follow the same convention.
- **The ends are swapped when the `POST /issueLink` body is built, and only there** (in `story_flow.link_body`): `inwardIssue` is the dependency, `outwardIssue` the dependent story. **`pending_link` keeps the file's meaning**, so the stored rows read as the Mise spec does.
- **Before a link is made** its type must exist on the site (an unknown type, such as `Depends`, is refused for the whole set before any write), and the dependent story's existing links are read: a link already in the file's direction is recorded as present; for the directional types (those whose inward and outward wording differ) a link in the **reverse** direction is a conflict, reported and neither created nor removed; for a type with no direction (the wording is the same both ways) a link either way is the link.
- **A link is shown to a person in plain words** ("KEY-7 is blocked by KEY-6"), never as inward and outward. A refused link is recorded as failed with Jira's own words and is tried again only when a person asks.

**16. An issue deleted in Jira ("Deleted in Jira") and "forget".** A person can delete a registered Epic or Story in Jira without any prompt; its child Stories simply lose their parent.
- When a registered issue returns 404 on a read or an update, the app reports "registered here, no longer in Jira", naming both keys and saying that the issue may also simply not be visible to the writer account. It never retries and never recreates it.
- The parent check says the same when the parent Epic is gone, and no create or duplicate search is attempted. Edit mode makes one read for an issue the app registered, so it can say so before building an edit.
- **"Forget this mapping"** is an explicit, confirmed action that changes only the database: the registry row is removed, the snapshot history is kept, references the issue's own text was waiting on are dropped, text of other issues that had been rewritten with its key is queued to be updated again, and pending links keep waiting. A forgotten issue can be created again.

**17. Local protection: the app is for the browser tab it serves, on this machine.** It listens on `127.0.0.1` only, and one hook checks every request:
- **Host** (all requests, pages and static files): only `127.0.0.1` or `localhost`, on the real port.
- **Origin and Sec-Fetch-Site** (every request that is not a GET or HEAD): if sent, they must be this app's own page.
- **A per-run random token** on every `/api` route, put in each page's own HTML (never in a static file) and sent as a header; a page from an earlier run is told to reload. Every response carries `nosniff`, a frame-denying header and `frame-ancestors 'none'`, and pages and static files are served `no-cache` so a cached page cannot carry an old token. Debug mode is forced off.
- **It stops** other websites open in the same browser from driving the app, and DNS rebinding. **It cannot stop** any program running on the computer, which can fetch a page, read the token and call the routes (and can read `.env.writer` directly). The details, with what was verified, are in `docs/security-notes.md`.

**18. Runtime and dependencies.** The app runs on Flask's development server, which is **not for hosting**; it is meant for one person's computer. Dependencies are pinned to exact versions in `requirements.txt`, with the Python version recorded, and the dependency audit is re-run whenever a version changes and before a real run (the versions and the audit result are in `docs/security-notes.md`, not here). `workitems.db` is the only key map and holds the full Epic and Story text unencrypted: it and its backups stay out of Git and out of synced folders, it is backed up before each real session, and it is reset (moved aside) before the app is pointed at a real site. The steps are in the setup guide.

## Consequences
- The old RTFD field IDs go away. Targeting another project needs the fields to exist there first: created through the Setup page on a company-managed project, or added to the Epic and Story layouts in the layout editor on a team-managed one.
- The existing `.env` format (`JIRA_USER`, `JIRA_BASE_URL`) is replaced. Anyone with the old file must follow the instructions page.
- The Checker's `Test_1/2/3.bat` became the Self-check page: the installation check, the admin check (read-only) and the writer check. Writing is the Setup page.
- Epics get edited by the tool after creation (decision 4). The snapshot comparison (the overwrite guard) is what keeps a human's Jira edits from being silently lost.
- `relative_complexity_note` is visible in Jira. The Mise agent still ignores it per its spec, even though the exported per-Epic file carries it.
- `epics.yaml` is regenerated in the new key format. The Epic Generation prompt and the Mise spec are being updated by the project owner. The README now exists (`README.md`); it links to the setup guide's first-run checklist instead of repeating it.
- The Checker's `jira_trace_*.jsonl` and `.env.*` files contain site data and credentials. They must not move into this repo's history.
- The app is protected against other websites and DNS rebinding but not against other programs on the computer (decision 17), runs on a development server (decision 18), and keeps full text in an unencrypted local database that needs a backup before each real session and a reset before a real site.

## Risks
- **Duplicate issues** from a repeated or retried create. Mitigated by the persisted key map, a Jira-side check before create, and no automatic retry of a failed or 5xx create (only an HTTP 429 is retried, which Jira did not process).
- **Overwriting human edits** during the fix-up `PUT`s. Mitigated by the snapshot comparison (the overwrite guard). Edit mode has no guard.
- **Required fields beyond the custom ones.** The gate reports them before the first create.
- **Admin token left live.** Between setups the admin token still exists, with no administrator rights. Its expiry (at most 365 days) is the backstop. The instructions page should say to revoke it if the account is no longer needed.
- **A leaked writer token** can edit, and possibly delete, issues in every space the account can edit, not only the target space.
- **Any program on the computer can use the app** (decision 17); there is no user login.
- **Losing `workitems.db`** loses the key map, and Story adoption is not built.
- **A real space's Access setting** may not give the writer what it needs, or may give it more than it needs (untested).
- **API version through the gateway.** Resolved: the writer's scopes work for create, edit, link and search on `/rest/api/3` (decision 11). The same calls also worked on `/rest/api/2` in an earlier check, which is no longer used.

### Known limits (accepted, and things not verified)
Verified results are in the plan's live results, not repeated here.

**Accepted:**
1. **Links added by a person** are not edits of what we wrote and are ignored by the overwrite guard (links the app created are tracked separately). A link a person removes in Jira while the database says "created" is not noticed, and the app has no action to create it again.
2. **Saving a field unchanged in Jira's editor** may make Jira rewrite the ADF. That shows as "formatting only", never as changed words.
3. **Mixed "references only" and formatting changes (adoption).** If a field differs from the file only by proposed-vs-real keys but a person also changed its formatting, a later key swap re-renders it from the file and the person's formatting is lost.
4. **"Never match" has no undo.** It is deliberate: the confirmation is the safeguard, and removing the Epic from the file is the easier, safer way to stop seeing it.
5. **Adoption finds Epics by summary.** An Epic whose summary was changed in Jira is not offered automatically; it can be chosen from the "already in Jira under a different summary?" picker or by the exported Epic's `jira_key`. Stories are not adopted at all.
6. **"Create a new Epic anyway"** (and the Story equivalent) stays available after a duplicate warning, behind a confirmation.
7. **Fields missing from the Epics file are treated as intentionally empty** (for example `relative_complexity_note`); the preview warns but does not block.
8. **Edit mode has no gate and no overwrite guard**; it relies on a confirmation (decision 4).
9. **Pages do not flag a deleted issue** unless something reads it (a fix-up, the parent check, or Edit mode's read), and Edit mode and the Stories list have no "forget" button (decision 16).
10. **Wrapped source text** shows as ragged lines in Jira (decision 11).
11. **Local protection has limits** (decision 17), the Content-Security-Policy is only `frame-ancestors`, and the database and its backups are unencrypted.

**Not verified:**
1. The direction of **Cloners, Duplicate and Relates** links (decision 15).
2. The send path's handling of a 404 against real Jira (covered by offline tests only).
3. Whether the writer account **can delete** issues, and what Access setting a real team-managed space needs for the writer.
4. Whether `write:jira-work` already covers adding attachments.
5. A stricter Content-Security-Policy in a browser; restoring a backup of `workitems.db`; behaviour under hostile input or load.
6. Anything on a real company site: only the two sandbox projects were used.

## Open questions
1. **README:** it now exists and links to the setup guide's real-site first-run checklist, backup section and troubleshooting instead of copying them. It is revisited when the real-site run status changes.
2. **The Epic Generation prompt and the Mise spec:** being updated by the project owner, for the items in "Mise and Epic Generation changes" (key format, real-key `parent`, `proposed_key`, the link-type table and the dependency wording).
3. **Epic text line breaks:** change the producing prompt, or reflow in the converter (decision 11).
4. **Attaching the source YAML to Jira issues:** planned; which tickets (Epic, Story or both) is to be decided before any design.
5. **Routing `/api/send` through the Jira client**, so its retry rules and one place for calls apply (decision 1).
6. **The real-site run** and the **external review**, which come after this ADR is accepted (see the plan).

## Revision notes
This pass brought the ADR in line with what was built through the end of Phase 12.
- **Team-managed support** was moved from "out of scope" to a decision (14), and decisions 2, 3, 8 and 10 were updated to match.
- **Credentials:** the admin credential is read by the Setup page and the Self-check's admin check, not only by Setup (decision 3); the writer's scopes now include `read:project:jira`, and `write:attachment:jira` is recorded as reserved (decision 9).
- **Decision 10 versus 8 and 11:** `field_map.json` holds the built-in fields and the dependencies mapping only; formats are ADF formats declared in `config.json`.
- **Decision 1:** `/api/send` is stated to bypass the Jira client; the retry rule was stated exactly.
- **Corrected claims:** the database, not an in-memory list, is the record (6); the key patterns live in `keys.FORMATS` (5); the "check Jira" view is not built; the guard does not cover Edit mode (12); the instructions page is the rendered guide (3); the wiki-markup risk was removed (ADF).
- **Moved and new decisions:** adoption of existing Epics moved out of decision 12 into 13; 14 to 18 are new (team-managed, link direction, deleted in Jira, local protection, runtime and dependencies). Decision 4's parenthetical became a pointer to 15 and 16.
- **Order only:** the decisions are now in ascending order (8 and 9 swapped places, 10 moved before 11); no number changed, so references from other documents still point at the right decision.
- **Known limits** now list accepted limits and unverified items only; verified results are in the plan. Volatile facts (counts, versions, audit results) are left to `docs/security-notes.md` and the plan.
- **Open questions** were brought up to date; Status and Date are unchanged.
- **README:** it now exists, so the Consequences line and open question 1 say so (the rest of the ADR is unchanged).
- **Module files** now live under `jwi/<group>/` (core, access, fields, flows); module names are unchanged.
