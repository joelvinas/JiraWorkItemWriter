# ADR 0001: Absorb JiraFieldChecker into JiraWorkItemWriter; build Epic and Story creation on top

Status: Proposed (draft for review)
Date: 2026-10-02
Supersedes: earlier drafts of this ADR.

## Context

### The pipeline this tool serves
1. **Epic Generation prompt** reads the Architecture Document and emits `epics.yaml`. It has no access to Jira, so it can only emit *proposed* keys (`PROJ-Epic-NN`).
2. **This tool creates the Epics** in Jira (TRASH is the sandbox project), one at a time. It learns each real key as Jira returns it.
3. **Story Prep (Mise) agent** runs one chat per Epic and emits one `[key]_YAML.md` per story.
4. **This tool creates the Stories**, each under its Epic. All stories under one Epic are processed as a unit.

**JiraFieldChecker** was a spike to get the custom fields created in TRASH. It is to be absorbed into this tool and removed.

### What exists today
- **Writer (this repo):** Flask app that builds a payload from one story YAML and `PUT`s an edit to `/rest/api/2/issue/{key}`. Field IDs are hardcoded in `field_map.json` from an RTFD export (`customfield_10074/75/140/141`). Its `X-TBD-n` placeholder logic only handles an issue's own key.
- **Checker (sibling dir):** CLI that verifies readiness through create metadata and can create fields, contexts and screens (additive only). TRASH IDs are `customfield_10043` to `10049`.

### What the producers emit
From the two agent prompts and `epics.yaml`:

| | Epic (`epics:` list) | Story (`jira_fields:`, one per file) |
|---|---|---|
| Identity | `key: "PROJ-Epic-NN"` (proposed) | `key: "PROJ-Story-EE-NN"` (proposed; `EE` = parent epic number) |
| Parent | none | `parent:` = the epic's key as given to the Mise agent |
| Fields | `summary`, `description`, `phase`, `document_section_reference`, optional `relative_complexity_note` | `summary`, `description`, `acceptance_criteria`, `dependencies`, `technical_architectural_guardrails`, `unit_integration_test_specifications`, `implementation_prompt` |
| Cross-references | Epic descriptions cite other Epics by proposed key, including later ones ("deferred to PROJ-Epic-07") | `dependencies` cite only stories **of the same epic** |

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
| Credentials | Single `.env`, `JIRA_USER` + token against the site URL | Two service accounts via the gateway: `.env.writer` for the app, `.env.admin` for the Setup page only. See decisions 3 and 9. |

## Scope

### In scope
1. **Jira client, field-readiness check and field setup** folded in from the Checker, then the Checker is retired. Setup uses the interim admin account and is a separate page from day-to-day upload.
2. **Config** (`config.json`: domain, project name, project key; secrets in `.env`), as README v5 plans. The Checker's field and issue-type declarations merge into it.
3. **Epic level:** ingest `epics.yaml`; review one at a time; validate; create; resolve proposed keys incrementally; record the key map.
4. **Epic export** with real Jira keys written back: one file per Epic, one combined file, or both (decision 6).
5. **Story level:** ingest `[key]_YAML.md`; verify the parent Epic exists and is an Epic; create under it; create links as both ends exist.
6. **An instructions page** in the app, derived from `SETUP-service-accounts.md`: creating the two service accounts, finding the cloud ID, token scopes, filling in the `.env` files, verifying, and the grant-then-revoke routine for the admin account (decision 3).
7. **SQLite persistence:** key map, push status, and a field-by-field record of what Jira held after each write (decision 12).
8. Tests against a mocked Jira, following `tests/test_payload.py` and `tests/test_app.py`.

### Out of scope
- Team-managed projects (the Checker rejects them).
- Granting or revoking the admin account's Jira administrator group membership. That stays a manual step in Atlassian's admin site; the app only documents it.
- Epic edit and the "is Jira current?" cross-check (roadmap in README v5).
- Cross-epic story links (deliberately not encoded; ordering between epics is a human call).

## Decision (proposed)

**1. Absorb the Checker's client as modules, at the top level beside `app.py`.** (The Checker folder is being deleted, so nothing is imported from it; the code is copied in.) `jira_client.py` takes the `Jira` class, auth modes (scoped token plus cloud ID, OAuth, classic token) and retry rules: retry 429 for any method, retry 5xx for GET only, so a create is never retried into a duplicate. All calls go through it. `sys.exit`, `print` and `input` become exceptions and return values.

**2. The README's "field validation gate" is the Checker's create-metadata check.** Before any push, the gate confirms via `/issue/createmeta` that every field the issue uses is accepted for the target project and issue type. It also reports other required-on-create fields and whether `parent` is available (needed at Story level). This runs on the writer credential alone. Where Jira refuses the finer-grained context and screen reads (they need Administer Jira), the result degrades to "unknown", as the Checker already does, and `createmeta` remains the authority.

**3. Setup keeps the two-account split, and the revocation is the safety control.** Creating fields, contexts and screen placements needs Administer Jira, so setup runs as `interim-site-admin` (`.env.admin`). That account is added to the Jira administrators group only while fields are being populated, then removed. Day-to-day work runs as `story-writer-bot` (`.env.writer`), which never has administrator rights.
- The Checker's create-field, add-context and add-to-screen code **is** ported, as the Setup page: a read phase that returns a plan, then an apply phase that performs only the items the user ticks. Fields and contexts are one approval group, and screens are another, as in `--yes` and `--yes-screens`. Additive only, as before.
- `.env.admin` is read **only** by the Setup page. The upload pages use `.env.writer`. Neither credential is ever sent to the browser.
- While the admin account is out of the administrators group, its token is inert for configuration changes. The Setup page reports that plainly (the Checker's "calls Jira refused" list) and links to the instructions page.
- If `.env.admin` is absent, the Setup page shows the instructions page and a read-only check using the writer credential. Nothing else in the app depends on it.
- The instructions page tells the operator to add `Interim-Site-Admin` to the Jira administrators group **only if they want the Setup page to create fields automatically**, and to remove it afterwards. Without that, the operator creates the missing fields in Jira by hand from the same field list.
- The instructions page lists the declared fields (name, type, description, issue types) from config, so what it tells an administrator to expect cannot drift from what the gate checks.

**4. Cross-references resolve when both ends exist, incrementally.** Epics are never blocked by later Epics, and Stories never reference fictional stories elsewhere.
- **Creating Epic B:** its own text is first rendered with every already-known key swapped in. Any reference to a not-yet-created Epic stays as the proposed key and is held as pending.
- **After B exists:** the tool finds every earlier Epic whose text referenced B's proposed key, re-renders it, and `PUT`s the update. A later Epic therefore fixes up the earlier ones that pointed at it.
- **Stories:** `dependencies` are held pending and created with `POST /issueLink` as soon as both stories exist. The Epic's stories are processed as a whole, so by the end of the Epic all links exist. (Phase 11: a link is checked against the inward Story's existing links first, so it is never made twice; a refused link is recorded as failed and tried again only on request; the Edit flow no longer carries links. A Story's parent is checked per target project: its issue type id must equal the Epic type id from that project's own create metadata, with `hierarchyLevel` only as a cross-check. A registered Epic or Story that Jira no longer has is reported as "registered here, no longer in Jira", never retried or recreated; a person can confirm "forget this mapping", which changes only the local database and keeps the snapshot history.)
- **Rendering** always starts from the original text with proposed keys, not from Jira's current text. Before overwriting, the tool reads the issue from Jira and compares its managed fields with the snapshot taken after its last write (decision 12). If someone edited the issue in Jira in the meantime, it stops and asks instead of overwriting.
- **Matching** is whole-token only, so `PROJ-Epic-1` never matches inside `PROJ-Epic-17`.
- A payload with an unresolved key in a field **being sent** is refused, except for references deliberately held pending (shown as such in the review).

**5. Proposed keys must not look like Jira keys.** The Mise agent should write internal keys in a format that cannot be mistaken for a real key. The current `PROJ-Epic-NN` and `PROJ-Story-EE-NN` share the `ABC-nn` look. The tool takes the key pattern from config (one place), accepts the current format while existing files are in play, and can switch to a new format without code changes. **Decided format:** `@@Epic-03@@` and `@@Story-03-01@@` (no project-like prefix; the delimiters avoid Jira wiki markup and partial matches). Adopting it requires updating both agent prompts and regenerating `epics.yaml`.

**6. The in-memory Epic list is the record, and it is exportable.** As each Epic is created, the list gains `jira_key` and `jira_id`. After creation, the app exports the list as:
- **separate files**, one Epic each (the input the Mise agent takes, one chat per Epic), and/or
- **one combined file** (historical archive).

- **Per-Epic file:** the **bare Epic block** (decided), the same fields as one entry of the `epics:` list, with no wrapper, named by the real Jira key (for example `TRASH-12.epic.yaml`). The real key is stated explicitly in `key` inside the file. The combined file keeps the `epics:` list. Epic-level ingest therefore accepts either an `epics:` list or a single bare Epic block; Story-level still requires `jira_fields:`.
- The exported Epic keeps its original proposed key in `proposed_key` and carries the real key in `key`. Epic text in the export has real keys swapped in wherever they are known.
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
| Mise: dependencies between stories | cite sibling temporary keys | unchanged apart from the new format |
| Mise: a leftover `@@Epic-NN@@` token in Epic text | not applicable | an Epic that has not been created yet; cite it as written and never treat it as a real key |
| `relative_complexity_note` | ignore | unchanged; ignored, though now also pushed to Jira |

**Decided:** the Mise agent must see the real Jira key, stated explicitly in the exported Epic file. It writes `parent` as that real key, so each story file is self-describing and the tool only has to verify in Jira that the Epic exists. The alternative (leave `key` proposed, add a separate `jira_key`, map `parent` at push time) was rejected.

**7. Epics first, Stories second.** The UI asks for Epic or Story level, and the file's root key must match (`epics:` or `jira_fields:`). Pushing a story checks with Jira that `parent` exists and is an Epic.

**9. The writer moves to the gateway and the service-account credentials.** (Confirmed: the Checker has been tested this way, and the connection was also validated with Postman.) Service-account tokens work only through `https://api.atlassian.com/ex/jira/{cloudId}/...`, not on the site URL. The writer's current `JIRA_BASE_URL` + `JIRA_USER` + token in `.env` therefore changes to `JIRA_EMAIL` + `JIRA_API_TOKEN` + `JIRA_CLOUD_ID` in `.env.writer`, with Basic auth, as `SETUP-service-accounts.md` describes. The writer token's scopes (`read:jira-work`, `write:jira-work`, optional `read:jira-user`) cover everything this design needs: reading create metadata and issues, creating and editing issues, and creating issue links. They do not include any configuration scopes, which is intended. Scopes cannot be edited on an existing token, so if a call is refused with a scope error the fix is a new token.

**8. Field IDs are rebuilt from Jira with GET calls, not hand-maintained.** The app can regenerate `field_ids.json` at any time: it lists fields (`GET /field`), matches each declared field by name and type, then confirms readiness per issue type with `GET /issue/createmeta/...`. These are read-only calls that work on the writer credential, as the Checker's writer-only verification run showed, so no administrator is needed to refresh the file.
- `field_ids.json` is therefore a **by-product**, not a source of truth. It is git-ignored (site-specific) and rewritten by every passing check. **The pass/fail answer always comes from Jira**: no screen shows a saved report as a status, and deleting or corrupting the file changes nothing. The Field check page runs the check automatically each time it opens; it is read-only for Jira.
- Where an id is needed (for example to build a payload) and `field_ids.json` is missing, it is rebuilt by running the check; if the check fails the reason is shown and no id is guessed.
- If the check finds a field missing, ambiguous, or of the wrong type, the UI says so and points to the Setup page and the instructions page; it never falls back to RTFD IDs.
- `field_map.json` holds no custom fields at all, only the built-ins (`summary` and `description`) and the dependencies mapping; the list of custom fields, their YAML keys and their formats is `config.json`, and their ids come from this check. `fieldmap.fields_for(config, cache, project, issue_type, field_map)` combines the three for one issue type.
- The declared field list stays in `config.json` (see decision 10).

**11. The app uses Jira REST API v3 and Atlassian Document Format (ADF), not v2 and wiki markup.** (Decided after the Phase 2 live checks.) In v3 the description and the multi-line custom fields must be ADF objects; single-line custom fields stay plain strings.
- ADF text nodes are literal, so the snake_case names, asterisks and braces in Epic text need no escaping. This removes the wiki-markup risk listed below.
- A small converter (`adf.py`) turns YAML text into ADF. Each multi-line custom field declares a `format` in `config.json` (validated by `settings.py`; allowed only on textarea fields; default `text`):

  | `format` | Stored in Jira as | Used for |
  |---|---|---|
  | `text` | paragraphs (blank line = new paragraph, newline = line break) | Relative Complexity Note, descriptions |
  | `gherkin` | one code block tagged `gherkin`, whitespace exact | Acceptance Criteria |
  | `markdown` | one code block tagged `markdown`, source kept character for character | Implementation Prompt, Technical & Architectural Guardrails |
  | `markdown-rendered` | Markdown pipe tables become real Jira tables; other text becomes paragraphs; `` `code` `` and `**bold**` become marks | Unit & Integration Test Specifications |

  **Decided:** the Implementation Prompt stays raw Markdown so it can be copied into an IDE agent exactly, even though it embeds the test-spec table verbatim; the same table in its own field renders as a grid. `markdown-rendered` deliberately covers only tables, inline code and bold; headings, lists and underscores stay literal text. The old `{noformat}` and `{{...}}` wrappers go away. The system fields (`summary`, `description`) are not in `config.json`; their layout stays in `field_map.json`.
- Reading back, Jira returns ADF. See decision 12 for how the app uses that to detect edits made in Jira.
- Live check (TRASH): a plain-string description is refused with 400 ("not valid Atlassian Document Format"); creating an Epic and Stories with ADF, editing an Epic description to swap a proposed key for a real one, linking, and reading everything back all succeed with the writer's scopes. The 2,565-character Epic-01 description round-trips exactly.
- JQL search (`/search/jql`) works on the writer credential, which the duplicate pre-check needs.

**12. Edits made in Jira are detected from Jira's own JSON, field by field, not from XML.** README v5 planned to hash the issue's XML export. That view lives only on the site domain (`/si/jira.issueviews:issue-xml/...`); through the gateway, where service-account tokens work, it answers 401. `GET /rest/api/3/issue/{key}` works on the gateway, so the record of what we wrote is built from that JSON.
- **What is stored: one record per write, and one record per managed field in it.**

  ```
  snapshot         uid (GUID, primary key) | issue_id | issue_key | entry_date | event
  snapshot_field   uid (-> snapshot)       | field_id | field_value | value_hash      (primary key: uid + field_id)
  ```

  `issue_id` is Jira's numeric id, which never changes; `issue_key` (TRASH-12) is kept as it was at the time. `entry_date` is a UTC timestamp with sub-second precision, and (`issue_id`, `entry_date`) is unique. Two additions to the first sketch (proposed): the field rows point at their snapshot by `uid` instead of repeating the issue id and date, so two snapshots can never be confused if their timestamps collide; and `event` says why the snapshot was taken (`created`, `updated`, or `observed`, see below).
- **The managed fields** are the ones configured for the issue type: `summary`, `description`, the custom fields in `config.json`, and `parent`. `field_value` is exactly what Jira returned for that field (a string, a parent key, or the ADF JSON, written as canonical JSON text), and `value_hash` is its SHA-256. A configured field that is empty in Jira is stored as `null`, not skipped.
- **The baseline comes from Jira, not from what we sent.** After every write (create, or a fix-up `PUT`) the app reads the issue back with `GET` and records the managed fields as Jira returned them. Later reads are compared to that record, Jira to Jira, so it does not matter whether Jira would have reshaped what we sent.
- **Comparison is field by field, on the fields that matter.** Anything that is not a managed field is never recorded and never compared: comments, labels, status, assignee, and any field added to Jira that is out of scope. A managed field with no earlier record (for example one added to `config.json` later) is "not tracked yet", not drift.
- **The overwrite guard looks only at the fields it is about to overwrite.** A key-swap fix-up rewrites a description, so only the description is compared; someone changing the Phase field in Jira does not block it, while someone editing the description does. When the guard finds a difference it first records an `observed` snapshot of what Jira holds now, so the history shows the person's edit instead of quietly absorbing it, then shows what Jira says against what we last wrote, and asks.
- **Updates by key add records, they do not replace them.** Each write is a new snapshot (a new `uid`), and the earlier ones are the history. **The baseline is the latest snapshot of our own writes (`created` or `updated`), never an `observed` one** (found while building Phase 9): an `observed` snapshot records what a person did, and if it became the baseline, a retry after a blocked update would compare Jira with that very edit, see no difference and overwrite it. Observing the same unchanged edit twice does not record it twice. This covers the fix-up edits of Epics and the existing Story edit flow.
- **Adopted Epics (Phase 9b).** Snapshot events are `created`, `updated`, `observed` and `adopted`; the baseline is the latest of `created`, `updated` or `adopted`. An `adopted` snapshot records what Jira held when a person (or a matching check) registered an existing Epic, with no write to Jira. Two small tables support this: `adopted_field` (per-field policy `formatting` or `diverged`, so later key swaps keep a person's version) and `declined_match` (permanent "never this issue for this Epic", set only after an explicit confirmation).
- **Format-sensitive, with a readable label.** Values are compared exactly, so a change of formatting counts. When two values differ, the report flattens both ADF values to text on the spot to say "words changed" or "formatting only"; no separate text fingerprint is stored.
- **Also available on demand:** a "check Jira against what we pushed" view over every issue we created. That delivers README v5's "is Jira current?" cross-check, which was a roadmap item.
- **Measured on TRASH (writer account, real Jira):** stored ADF was identical to the ADF sent for every field we use, including the table, and repeated reads are byte-stable. Adding a comment or a label left every managed field unchanged (a whole-issue hash changed, which is why that is not used). A reworded summary, one changed word in the description, a changed cell in a table, a changed custom field, and the app's own key-swap edit were each seen as a change to exactly that field; making words bold changed only the stored ADF, not the flattened text.
- **Known limits:** a link added by a person is not an edit of what we wrote and is ignored (links the app created are tracked separately); someone opening a field in Jira's editor and saving without changing it might make Jira rewrite the ADF, which would show as "formatting only", never as changed words.

**10. `config.json` has two jobs and one name.** README v5 plans a `config.json` for the Jira domain, project name and project key (git-ignored). The Checker's `config.json` (copied into this repo) declares the custom fields and which issue types use them. These are merged into one file, with the field declarations as a section of it. The cloud ID and credentials stay in the `.env.*` files, never in `config.json`. **Decided:** `config.json` is git-ignored, because it is local to one tenant and not needed to replicate the repo. A tracked `config.example.json` is the template for new users (copy it to `config.json` and set the project key), as README v5 already describes. When the domain, project name and project key sections are added, they go into the example too. `field_map.json` keeps only YAML-key to field mapping and wiki `format`; IDs are looked up per project and issue type. If the gate cannot find a required field, the UI points to the instructions page and does not fall back to RTFD IDs.

## Consequences
- The old RTFD field IDs go away. Targeting another project needs the fields to exist there first, created through the Setup page.
- The existing `.env` format (`JIRA_USER`, `JIRA_BASE_URL`) is replaced. Anyone with the old file must follow the instructions page.
- Existing `Test_1/2/3.bat` map onto the Setup page: check (admin, read-only), apply (admin, with approval), and verify the writer (read-only).
- Epics get edited by the tool after creation (decision 4). The fingerprint check is what keeps a human's Jira edits from being silently lost.
- `relative_complexity_note` is visible in Jira. The Mise agent still ignores it per its spec, even though the exported per-Epic file carries it.
- README v5, both agent prompts, and the existing `epics.yaml` need changes if decisions 5 and 6 are accepted.
- The Checker's `jira_trace_*.jsonl` and `.env.*` files contain site data and credentials. They must not move into this repo's history.

## Risks
- **Duplicate issues** from a repeated or retried create. Mitigated by the persisted key map, a Jira-side check before create, and no automatic retry of a failed POST.
- **Overwriting human edits** during the fix-up `PUT`s. Mitigated by the fingerprint comparison.
- **Wiki markup** in Epic descriptions (snake_case identifiers, braces, asterisks). The Epic `description` format needs testing against TRASH.
- **Required fields beyond the custom ones.** The gate reports them before the first create.
- **Admin token left live.** Between setups the admin token still exists, with no administrator rights. Its expiry (at most 365 days) is the backstop. The instructions page should say to revoke it if the account is no longer needed.
- **API version through the gateway.** Resolved: the writer's scopes work for create, edit, link and search on `/rest/api/3` (decision 11). The same calls also worked on `/rest/api/2` in an earlier check, which is no longer used.

### Known limits (accepted)
Reviewed and accepted by the project owner; listed so they are not rediscovered as bugs.
1. **Links added by a person** are not edits of what we wrote and are ignored by the overwrite guard (links the app created are tracked separately).
2. **Saving a field unchanged in Jira's editor** may make Jira rewrite the ADF. That shows as "formatting only", never as changed words.
3. **Mixed "references only" and formatting changes (adoption).** If a field differs from the file only by proposed-vs-real keys but a person also changed its formatting, a later key swap re-renders it from the file and the person's formatting is lost.
4. **"Never match" has no undo.** It is deliberate: the confirmation is the safeguard, and removing the Epic from the file is the easier, safer way to stop seeing it.
5. **Adoption finds Epics by summary.** An Epic whose summary was changed in Jira is not offered automatically; it can be chosen from the "already in Jira under a different summary?" picker or by the exported Epic's `jira_key`.
6. **"Create a new Epic anyway"** stays available after a duplicate warning, behind a confirmation.
7. **Fields missing from the Epics file are treated as intentionally empty** (for example `relative_complexity_note`); the preview warns but does not block.

## Open questions
Decided since the last draft: key format (`@@Epic-NN@@`), per-Epic export as a bare block, top-level module layout, instructions page based on `SETUP-service-accounts.md`, and `epics.yaml` to be corrected by the author (Epic-02 is missing `relative_complexity_note`; Epic-level review should still warn when it is absent).

Also decided: the Mise spec change (real key in `key`, number in `proposed_key`) and export files named by real key.

1. **Before deleting the Checker folder:** the folder lives inside the same git repository as this one (root `COMP-SCI_5540`), so its tracked code stays recoverable from history. Three things do not: `check_jira_fields.py` has an uncommitted modification, and `.env.*`, `field_ids*.json` and the trace logs are git-ignored there. `.env.admin`, `.env.writer` and `config.json` have been copied here. Commit or review the `check_jira_fields.py` change before deleting. A copy of `field_ids.json` is being kept, but the acceptance test is that the app can **rebuild** it with GET calls (decision 8), so the copy is a reference to compare against, not an input. Trace logs, if kept, contain site data and must stay out of git.
2. **`SETUP-service-accounts.md`:** now in `docs/support/`. Still to decide: the in-app instructions page renders from that file (single source), or is a separate adaptation that can drift?
