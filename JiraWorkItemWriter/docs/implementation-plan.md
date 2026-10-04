# Implementation plan: JiraWorkItemWriter

Implements [ADR 0001](adr/0001-integrate-jirafieldchecker.md). Read the ADR first; this plan only says what to build, in what order, and how to know each step is done.

Ground rules for every phase:
- No live Jira calls in automated tests. The test Jira is a local fake server, extended from `FakeJira` in `tests/test_app.py` to handle GET, POST and PUT.
- Live checks against TRASH are manual and listed under "Live check" in each phase. Do them with the writer credential unless the phase says otherwise.
- Each phase leaves the app runnable. The current story-edit flow keeps working until Phase 9 replaces it.

## Phase 0: Baseline and housekeeping (done)

- **Baseline test result:** `python -m unittest discover -s tests -v` runs 2 tests and both error at import. `test_app.py` and `test_payload.py` read `samples/RTFD-12_YAML.md` and `samples/RTFD-12.xml`, which do not exist (`samples/` holds only `proj-epic-01.yaml`). The old story tests are therefore not a usable safety net yet. Decision: leave them untouched for now and restore them against real data when the XML is exported from the new front end (Phase 8 / 11), rather than invent fixtures.
- **Epic sample shape:** `samples/proj-epic-01.yaml` is a **one-item YAML list** with no `epics:` wrapper (it parses to a list of one mapping). Phase 6's Epic parser therefore accepts three shapes: an `epics:` mapping, a list of Epic mappings, and a single bare Epic mapping. The sample is also a good first test case: its text cites `PROJ-Epic-02` to `-07`, `-17` and `-18`, none of which exist yet, so every reference must stay pending.
- **Checker folder:** commit or review the uncommitted change in `JiraFieldChecker/check_jira_fields.py` before deleting. Delete the folder **after Phase 4**, when its logic has been ported and compared. Its tracked code stays in git history.
- **Done in this phase:**
  - `Markdown>=3.5` added to `requirements.txt` and installed in `.venv`.
  - `.env.example` now describes the writer variables (`JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_CLOUD_ID`) and mentions `.env.admin`.
  - `install.bat` creates `.env.writer` and `config.json` from their examples, instead of `.env`.
  - `.gitignore` covers `.env.*`, `config.json`, `field_ids*.json` and trace logs.
- **Known gap until Phase 1:** `app.py` still reads the old `.env` (`JIRA_BASE_URL`, `JIRA_USER`). The existing `.env` keeps working until `settings.py` replaces it.

**Done when:** baseline known, sample read, housekeeping applied. All three are true.

## Phase 1: Settings and credentials (done)

Built: `settings.py` (`Settings`, `Credentials`, `read_credentials`, `read_config`, `SettingsError`), `tests/test_settings.py` (23 tests) and `tests/test_app_gateway.py` (10 tests). `app.py` now sends through the gateway as the writer service account, reading `.env.writer`. Additions beyond the original plan: an optional `site` key in `config.json` (used only for the "Open TRASH-12" link, since the gateway URL has no site address), and `PORT` read from `.env.writer` because `.env` is no longer loaded into the environment. The old `.env` is no longer read.

New `settings.py`. Reads `config.json` and the two credential files.
- Use `dotenv_values(path)` to read each `.env.*` into its own dict. Do **not** use `load_dotenv(override=True)` into `os.environ` as the Checker did; two credential files in one process would overwrite each other.
- Expose `writer_credentials()` and `admin_credentials()` (the latter returns `None` when `.env.admin` is absent) and `config()` (fields, projects).
- Validate like the Checker's `auth_mode()`, but raise a typed `SettingsError` with the operator-readable message instead of `sys.exit`. Messages for each missing variable, and a note if OAuth variables are present.
- Never expose credential values to templates or JSON responses.

**Tests:** missing file, missing variable, BOM-prefixed file (the guide's troubleshooting case), absent admin file, values never in rendered pages.
**Done when:** `app.py` reads settings through this module and `/` renders without leaking credentials.

## Phase 2: Jira client (done)

Built: `jira_client.py` (`JiraClient`, `JiraError`), `tests/fake_jira.py` (scriptable fake gateway for later phases), `tests/test_jira_client.py` (25 tests) and `tests/test_live.py` (live checks, skipped unless `RUN_LIVE=1`; writes also need `RUN_LIVE_WRITE=1`).

Differences from the plan:
- OAuth and the classic site-URL mode were **not** ported. The app uses the service-account token through the gateway only.
- A bug in the ported paging logic was fixed: when Jira reports `total`, a short page no longer ends paging early.
- `JiraClient` is also a context manager.

**Live results (writer service account, TRASH, run 2026-10-02):**
- Authenticates as `Story-Writer-Bot (app)`. `GET /myself` works, so `read:jira-user` is present.
- `GET /field`: 93 fields, all 7 configured fields found.
- TRASH is company-managed (`classic`), project id 10003; issue types Bug, Epic, Story, Sub-task, Task; link types Blocks, Cloners, Duplicate, Relates.
- Create metadata: Epic and Story are create-ready for all configured fields, no other required fields. `parent` is available on Story and not on Epic, as expected.
- **Decision: the app uses API v3 with ADF** (ADR decision 11). `adf.py` and `tests/test_adf.py` (17 tests) were added to support it; the Phase 8 field mapping will use them.
- **Write chain on `/rest/api/3` works with the writer's scopes** (second run): created an Epic (TRASH-4, issue id 10005) with its three custom fields and a 2,565-character ADF description; created two Stories under it with `parent`, ADF description and code-block custom fields; rewrote the Epic description with `PUT` swapping a proposed key for a real one; linked the Stories with `POST /issueLink` (Blocks); read everything back and compared flattened text: all matched. A plain-string description is refused with 400. JQL search (`/search/jql`) works.
- An earlier run did the same chain on `/rest/api/2` and also succeeded (TRASH-1 to -3). v2 is no longer used.
- Note for later phases: the key (`TRASH-4`) and the issue id (`10005`) differ, as the ADR assumed.
- **Field formats verified live** (TRASH-7 to -9): Jira kept the `gherkin` and `markdown` code-block language tags; `markdown-rendered` came back as a real table (header row plus 3 body rows, inline code and bold intact); the Implementation Prompt stayed raw text with its embedded table untouched.
- The test issues (TRASH-1 to -9, titled "[phase-2 live check] ..." and "[v3 live check] ...") remain in TRASH; the writer cannot delete them. Live write tests are for development and are to be dropped once the working version is accepted.

New `jira_client.py`, ported from the Checker's `Jira` and `JiraError`.
- Constructor takes a credentials dict. Builds `https://api.atlassian.com/ex/jira/{cloudId}` + `/rest/api/N` with Basic auth. Supports the base-URL fallback only if you want classic tokens; otherwise drop it (ask in review).
- Keep: retry rules (429 any method, 5xx GET only), the `denied` map of 401/403 calls for the "Calls Jira refused" report, `paged()`, optional request tracing (trace file git-ignored; never logs credentials).
- Make the API version an argument per call (default 3). v2 is no longer used; remove the argument once nothing needs it.
- Replace every `sys.exit` with a typed exception. Remove `print` and `input`.

**Tests:** retry on 429, no retry of POST on 500, 401/403 recorded in `denied`, paging, error message formatting.
**Live check (spike):** done on v3; see the results above.
**Done when:** a script can list TRASH fields through the client as the writer.

## Phase 3: Field discovery (check Jira, refresh `field_ids.json` with GET) (done)

Built: `field_discovery.py` (`discover`, `write_cache`, `load_cache`, `ids_for`, plus the ported read helpers `context_covers`, `project_screens`, `screen_contents`, `create_meta`), the **Field check** page (`/fields`, `templates/fields.html`, `static/fields.js`), route `POST /api/fields/check`, `Settings.field_ids_path`, the reference file `tests/fixtures/field_ids.trash.json` (copied from the Checker), and tests: `tests/test_field_discovery.py` (35), `tests/test_app_fields.py` and `tests/test_app_generate.py`, and one live test.

**Corrections after the first browser walkthrough** (the first version showed a saved report on load and needed a button labelled "Rebuild"):
- **The answer always comes from Jira, never from a saved file.** The page runs the check automatically every time it opens; the button is "Check again" and says it is read-only. There is no saved-report endpoint and the page never displays a saved report as the status. Renaming a field in Jira now fails the next check even when `field_ids.json` exists; deleting or corrupting `field_ids.json` and `field_ids.report.json` changes nothing, they are rewritten by the next check. (Covered by tests that rename fields in the fake Jira between two checks.)
- **`field_map.json` no longer holds Jira ids for custom fields.** Only the built-in fields (`summary`, `description`, `issuelinks`) name their Jira field there; custom fields get their ids from the field check by `yaml_key`, via `jira_payload.resolve_field_ids`. Generating a payload uses `field_ids.json` when present and **rebuilds it by running the check when it is missing**; if that fails it says why and guesses nothing. The old RTFD ids (`customfield_10074` etc.) are gone, so the existing Story-edit flow now targets TRASH's fields.
- **A missing or broken `field_map.json` no longer crashes the site.** It is read on use; the Upload page and generate report it as a message, and the Field check page does not depend on it at all.
- The list of fields the check looks for is `config.json` (`fields` and `projects`), not `field_map.json`.
- **Names match exactly, and nothing else is a match.** A field is found only if its name equals the name in `config.json` character for character: no case folding, no trimming, no rename handling. `[OLD] Phase`, `phase`, `Phase ` and `Jabberwocky` are all simply not `Phase`, even if they carry the same Jira id. (The type must also match; a field with the exact name but a different type is reported as a type mismatch.) **Issue-type names are the one exception: they match case-insensitively, and only case.** A case-only difference cannot point at another type, so it is harmless; `" Epic"`, `"Epics"` and the like still do not match, and two issue types that differ only by case are reported as ambiguous. Phase 9 creates issues by the issue-type **id** the check resolved, not by the name typed in `config.json`, so a case difference never reaches Jira.

Behaviour worth knowing:
- Everything is a GET and runs on the writer credential. `discover(client, config, diagnose=...)`: `failures` (default) reads contexts and screens only to explain a field that is not creatable; `all` reads them for every field (for the Setup page, needs Administer Jira); `none` never does. Reads the writer cannot make are listed as "calls Jira refused" and show as `?`.
- The cache (`field_ids.json`) is written only when every check passes, atomically; the full report (`field_ids.report.json`) is always written. A failed check leaves any existing cache untouched. Both files are git-ignored.
- The Checker's creation logic (create field, add context, add to screen) is **not** in this module; it is Phase 4.
- The "Setup page" link in messages points at the instructions page, which arrives in Phase 5; until then messages name `docs/support/SETUP-service-accounts.md`.

**Live result (writer, TRASH):** the rebuilt `field_ids.json` is byte-identical to the saved copy (identical SHA-256), with no problems, no warnings and no refused calls. This was checked both by the live test and by calling the app's own check endpoint. A second live run, after renaming six of the seven fields in Jira, found 1 of 7 and reported 6 problems without writing `field_ids.json`.

New `field_discovery.py`, ported from `resolve_field`, `create_meta` and the read half of `process_project`. Read-only, writer credential.
- `discover(client, config)` returns `{fields: {name: {id, type, status}}, projects: {key: {id, issue_types: {name: {id, fields, parent_available, other_required_on_create}}}}, problems, warnings}`.
- Statuses as in the Checker: `found`, `missing`, `ambiguous`, `type_mismatch`. `createmeta` stays the authority for "ok".
- `write_cache(result, path)` writes `field_ids.json` atomically, only when every check passes; always writes the full report next to it.
- Contexts and screens are read only if the credential can; otherwise show `?` (the Checker's behaviour).
- Route `POST /api/fields/rebuild` and a "Field check" panel in the UI showing the same table the Checker printed.

**Tests:** each status, a missing field, `other_required_on_create`, atomic write, no cache file on failure.
**Live check:** run Rebuild against TRASH. The resulting `field_ids.json` must match your saved copy (IDs 10043 to 10049, project 10003, Epic 10000, Story 10017). This is the acceptance test you described.
**Done when:** the live rebuild reproduces the saved file exactly.

## Phase 4: Setup page (admin, additive only) (done)

Built: `field_setup.py` (`plan`, `apply`, `known_fields`, `admin_status`), the **Setup** page (`/setup`, `templates/setup.html`, `static/setup.js`), routes `POST /api/setup/plan` and `POST /api/setup/apply`, `admin_client()` in `app.py` (the only place `.env.admin` is read), a stateful fake of a TRASH-like site (`tests/fake_site.py`), and tests: `tests/test_field_setup.py` (29), `tests/test_app_setup.py` (19).

How it behaves:
- Opening the page reads Jira live (GET only) as the admin account and lists what could be added. Nothing is ticked by default; two sections (**fields and contexts**, **screens**) each have their own apply button and a confirmation dialog. Nothing is ever deleted, renamed, hidden or narrowed; only `POST` is used.
- `apply` trusts only the ids ticked. It recomputes the plan from Jira first and performs an item only if it is still needed, so repeating an apply creates nothing. A failed item (for example a 500) is reported and the rest continue; a failed create is never retried automatically.
- Setup takes rounds, because contexts and screens depend on the fields: fields first (Jira normally gives a new field its own global context, so context creation is only a fallback for a field with none), then screens. A screen shared with other issue types is flagged before anything is added.
- After every apply it runs the field check **as the writer**, which answers the real question (the old `Test_3`): can the writer now create issues with these fields?
- If the admin account is not in the Jira administrators group, the plan says so and every change is refused with a pointer to the group. Without `.env.admin` the page is inert and says why. Upload, Field check and generate never use the admin credential (tested).

**A finding that changed the design:** right after creating the six fields on TRASH, `GET /field` did **not** list them (even a while later), although `GET /field/search` found them at once and they had default contexts. They appeared in `GET /field` as soon as they were on screens. (The likely cause is caching on Atlassian's side, which delays a new field showing up in that list; I did not verify the mechanism.) So "does this field exist?" cannot be decided from `GET /field` alone: a first version would have offered to create all six again, and a second apply would have made duplicates. The Setup plan now unions `GET /field` with `GET /field/search` (admin only, queried by each declared name), and tests model a site whose list hides new fields. The writer's Field check still uses `GET /field` only, which is correct from its point of view: a field the writer cannot see is not a field it can use.

**Live result (TRASH, as Interim-Site-Admin):** the plan proposed exactly the six missing fields (`Implementation Prompt` kept its exact name and was left alone). After creating them (`customfield_10050` to `10055`) the plan offered the two screens, flagged the shared one (also used by Sub-task and Task), and after applying both: nothing left to do, and the writer account found all 7 fields create-ready. Epic TRASH-10 and Stories TRASH-11 and -12 were then created with all four text formats and read back correctly. `field_ids.json` now holds the new ids. The six old fields (renamed to their ids) were not touched; they are for you to delete.

The live Phase 3 test no longer pins ids (they change when fields are recreated); it checks names, types, yaml keys and order against `tests/fixtures/field_ids.trash.json`, which stays as the offline tests' model of TRASH.

*Original design notes follow.*

New `field_setup.py`, ported from the Checker's create logic.
- `plan(client, config)` returns the list of proposed actions: create field, create context, add field to screen, each with the question text the Checker used and the shared-screen warning.
- `apply(client, config, approved_ids)` performs only the approved actions, in the Checker's order, and returns results.
- Two approval groups: fields and contexts, then screens.
- Uses `admin_credentials()`. If absent, or if calls come back 401/403, show the refused-calls list and a link to the instructions page.
- Routes `GET /setup`, `POST /api/setup/plan`, `POST /api/setup/apply`.
- After a successful apply, trigger a Phase 3 rebuild.

**Tests:** plan contains exactly the missing items; apply performs nothing unticked; failures reported without aborting the rest; never calls DELETE or narrows a context.
**Live check:** with the admin temporarily in the administrators group, plan against TRASH and confirm it reports nothing to do (the fields already exist). Then remove the admin from the group.
**Done when:** the Setup page reproduces the Checker's Test_1 output (read-only) and its Test_2 behaviour on a fake Jira.
**Then:** delete `JiraFieldChecker/`.

## Phase 5: Instructions page and self-check (done)

Built: the **Setup guide** page (`/help/setup`, `templates/help.html`) rendered from `docs/support/SETUP-service-accounts.md` with the `Markdown` library (tables, code blocks, a contents list from its section headings, external links open in a new tab with `rel="noopener noreferrer"`); the **Self-check** page (`/selfcheck`, `templates/selfcheck.html`, `static/selfcheck.js`) backed by `selfcheck.py` and three endpoints (`/api/selfcheck/installation`, `/writer`, `/admin`); a shared navigation bar (`templates/_nav.html`) on every page; tests: `tests/test_selfcheck.py` (25), `tests/test_app_help.py` (28).

- **One source for the guide.** The page renders the file as it is, so the two cannot drift. Tests guard it: the guide may not mention the retired `.bat` files, must describe the pages that exist, must say the admin account is optional, and must not contain anything shaped like an Atlassian token.
- **Guide edits made for the app** (the file is yours; these are the changes): the account table says which page uses which account; the admin account is marked optional; Step 5 mentions that `install.bat` creates `.env.writer` and that OAuth variables are ignored with a warning; Step 6 is rewritten around the Self-check; a short "Setup (optional)" section describes the Setup page and removing the admin from the group afterwards; the troubleshooting table now quotes the messages the app actually prints, with new rows for the cached field list and for renamed fields.
- **The `.bat` files became the self-check**, not a CLI: *install.bat* is the **Installation** check (Python 3.9+, packages, `config.json` valid and not still the example key, `.env.writer` complete, `.env.admin` optional, `field_map.json`, the guide), which works offline; *Test_1.bat* is the **Admin account** check (signs in, is it an administrator right now, how many items Setup could add); *Test_2.bat* is deliberately **not** a check, because writing is the Setup page; *Test_3.bat* is the **Writer account** check (signs in, and every configured field is create-ready). Everything on the page only reads. Installation and writer run on load; the admin check runs on a click because it uses the admin credential.
- **A refused sign-in is explained, not dumped.** Atlassian answers a switched-off account with an HTML page; `JiraClient` now summarises any HTML error body as "an HTML error page instead of JSON". For the writer a refusal is a failure; for the admin account it is a **warning** ("if the account is switched off, that is expected between setups"), because it is meant to be off. The Setup page gives the same guidance when the admin is refused.
- Live (TRASH): installation all OK (Python 3.14.7, the five packages, 7 fields declared, both credential files complete); writer signs in as `Story-Writer-Bot (app)` and every configured field is ready; with the admin account switched off the admin check shows the warning and no HTML.

*Original design notes follow.*

- Route `GET /help/setup` renders `docs/support/SETUP-service-accounts.md` with the `markdown` library (extensions: `tables`, `fenced_code`, `toc`). One source of truth, as decided.
- Link it from the nav, from the Setup page, and from every "field missing" or "refused" message.
- **The Checker's `.bat` files are not carried over.** They were only a series of tests (install = installation check, `Test_1` = read-only as admin, `Test_2` = write once as admin, `Test_3` = read-only as the writer). They become a **self-check** built into the app and the test suite instead:

  | Old `.bat` | New home |
  |---|---|
  | `install.bat` (installation check) | Startup check in the app (Python and dependencies importable, `config.json` valid, credential files present and complete) plus the repo's own `install.bat` launcher |
  | `Test_1.bat` (read-only, admin) | Self-check "Setup read-only": Phase 4's `plan()`, nothing applied |
  | `Test_2.bat` (write once, admin) | Self-check "Setup apply": Phase 4's `apply()`, with the same approval groups |
  | `Test_3.bat` (read, writer) | Self-check "Writer can create": Phase 3's discovery on the writer credential, success means every configured field is create-ready |

  In the test suite the same four checks run against the fake Jira by default, and against real Jira only when `RUN_LIVE=1` is set (marked live tests, skipped otherwise). Self-check results are shown on a `/selfcheck` page and each live check reports which credential it used.
- Edit the guide (your file) in three places so it matches the app: replace the `Test_1/2/3.bat` run order with the self-check page; add the line telling the operator to add `Interim-Site-Admin` to the administrators group only if they want automation, and to remove it afterwards; replace "the tool" wording that assumes a CLI.
- Page is local-only and the source file is trusted, so no HTML sanitising is needed; do not render any other user-supplied markdown this way.

**Tests:** page renders, tables and code fences present, no credential values.
**Done when:** the guide reads correctly on the web page.

## Phase 6: Keys, parsing and replacement (done)

Built: `keys.py` (what a proposed key is, and swapping real keys in), `intake.py` (reading Epic and Story files into records, with every check that needs no Jira), `load_yaml` split out of `jira_payload.parse_story` so all parsers share the BOM, code-fence and error-position handling, and tests: `tests/test_keys.py` (32), `tests/test_intake.py` (46).

- **Formats live in one place** (`keys.FORMATS`): `@@Epic-NN@@` / `@@Story-EE-NN@@` and the legacy `PROJ-Epic-NN` / `PROJ-Story-EE-NN`. A test proves that changing that one tuple changes what every function recognises.
- **A key means one thing however it is spelled:** `@@Epic-3@@`, `@@Epic-03@@` and `PROJ-Epic-03` are the same Epic, so a key map built from one file resolves references in another. Matching is on whole tokens: Epic 1 is never found in Epic 17, Story 3-1 never in 3-10, and a key inside a longer word or hyphenated name is left alone. Real Jira keys in the text are never touched.
- **`render` / `render_value`** swap known keys for real ones (through nested values, without changing the input) and leave unknown keys exactly as written; `references` lists the keys a text mentions (this feeds Phase 7's pending references); `unresolved` lists the keys that still have no real key (this feeds the "never send an unresolved key" rule).
- **Epic files, three shapes:** an `epics:` mapping, a list of Epics (the shape of `samples/proj-epic-01.yaml`) and a single bare Epic. The exported form is understood too: `key` holds the real Jira key, and `proposed_key` / `jira_id` are read, so an export can be re-read. Errors are collected and reported together (no key, a key that is not a proposed key, a real key with no `proposed_key`, duplicates in any spelling, missing summary, non-text fields). Missing `phase`, `document_section_reference`, `description` and `relative_complexity_note` are warnings that name the field; unknown keys are warned about and kept. In a file with several Epics it also warns when keys are not numbered 01..NN in order, and when an Epic's text cites an Epic that is not in the file (a typo guard). A single Epic is never warned about references it cannot resolve.
- **Story files** need everything under `jira_fields:`. `key` must be a Story key; `parent` may be a real Jira key (what the Mise agent will now be given) or a proposed Epic key, and when it is a proposed key its number must match the story's Epic number. `dependencies` entries must name Stories of the same Epic by proposed keys (cross-Epic is refused, a real Jira key is refused). Summaries over 30 characters, missing expected fields and unknown keys are warnings. `check_story_set` checks a whole Epic's stories together: duplicate keys, mixed Epics or parents are errors; a link to a story outside the set is a warning (the link waits until it exists).
- **The level check:** an Epic file given at Story level and a story file given at Epic level are each refused with a message telling you to switch levels; `detect_level` tells them apart (a flat story with a Story key counts as a story).
- **`X-TBD-n` placeholder logic is not removed yet** (the old Story-edit flow still uses it); it goes when the Story flow in Phase 11 replaces that flow.

**Live data:** your real `epics.yaml` parses: `epics:` shape, **20 Epics**, all in the legacy `PROJ-Epic-NN` format, numbered 01 to 20 in order, with **75 cross-references across the 20 Epics, all of which point at an Epic in the file**. It reports **9 Epics with no `relative_complexity_note`**: 02, 05, 07, 08, 09, 10, 14, 17 and 20 (not only Epic-02). They would be created with that field empty.

New `keys.py` and changes to `jira_payload.py`.
- One place for the patterns: `@@Epic-NN@@`, `@@Story-EE-NN@@`, plus the legacy `PROJ-Epic-NN` / `PROJ-Story-EE-NN` while old files exist.
- `parse_epics(text)` accepts an `epics:` mapping, a list of Epic mappings (the shape of `samples/proj-epic-01.yaml`), or a single bare Epic mapping. `parse_story(text)` keeps requiring `jira_fields`. Level check: reject the wrong root with a clear message.
- Validate: Epic `key` present and unique per file; Epic-level warns when `relative_complexity_note` is absent; Story `parent` present.
- `render(text, key_map)`: whole-token replacement of every known proposed key, leaving unknown ones; `unresolved(text)`: list of tokens still present. Reuse the lookaround approach already in `_replace`.
- Retire `X-TBD-n` detection and the "Placeholder to replace" field once Phase 10 lands.

**Tests:** `Epic-1` never matches inside `Epic-17`; both formats; bare vs list Epic input; wrong-level files rejected.
**Done when:** the unit tests pass for both formats and `epics.yaml` (after you update it) parses.

## Phase 7: Persistence (done)

Built: `store.py` (SQLite, no ORM; one file, `workitems.db`, git-ignored), `snapshots.py` (take a snapshot from Jira's JSON, compare field by field, the overwrite guard), `Settings.database_path`, a **Database** row in the self-check's installation list, and tests: `tests/test_store.py` (48), `tests/test_snapshots.py` (38), 5 more in `tests/test_selfcheck.py`, and two live tests.

**Tables** (schema version 1, kept in `PRAGMA user_version`; a database from a newer version is refused with a message):
- `issue_map`: canonical proposed key (primary key), the key as written, issue type, project, Jira key, Jira id (both unique), created_at, upload id (a GUID).
- `pending_ref`: source, target, status (`pending` or `resolved`), created_at, resolved_at. Answers both directions: who is waiting for this key, and what is this issue waiting for.
- `pending_link`: link type, inward, outward, status (`pending`, `created`, `failed`), message; unique per link. A link is *ready* only when both ends are in `issue_map`.
- `snapshot`: `uid` (GUID, primary key), `issue_id`, `issue_key`, `entry_date` (UTC, microseconds), `event` (`created`, `updated`, `observed`); unique on `issue_id` + `entry_date`.
- `snapshot_field`: `uid` (foreign key, cascades), `field_id`, `field_value` (exactly what Jira returned, as canonical JSON text; `null` for an empty field), `value_hash` (SHA-256 of that text); primary key `uid` + `field_id`.

**Behaviour worth knowing**
- Proposed keys are stored in canonical form, so `@@Epic-03@@` and `PROJ-Epic-03` are one row; `key_map()` returns exactly what `keys.render` takes.
- **Duplicate protection:** registering a proposed key that already has a different issue, or an issue that already belongs to another proposed key, is refused with a message. Registering the same pair again changes nothing.
- **Nothing is replaced.** Every write adds a snapshot; the latest `entry_date` per issue is the baseline. Two writes in one instant, or a clock that goes backwards, still come out strictly ordered.
- **Deleting `workitems.db` is safe, but it forgets everything.** The file is created when the app first needs it, and a missing or empty file is rebuilt the next time anything touches it, even if it was deleted while the app was running (tested; the first version failed with "no such table" in that case and was fixed). What was in it is gone, not restored: the proposed-key to Jira-key map, the pending references and links, and the snapshot history. Until Phase 9's duplicate check exists, an Epic already in Jira would not be recognised as created; that check (a JQL search before every create) is what protects against it.
- **Transactions:** every operation is atomic, and `store.tx()` groups several so all happen or none do (tested, including a refused snapshot leaving nothing behind).
- **Managed fields** are `summary`, `description`, `parent` (recorded as its key) and the configured custom fields for the issue type. Comments, labels, status, assignee, links added by people and any field out of scope are never recorded or compared.
- **Comparison is field by field and exact.** A change is labelled on the spot: for rich-text fields *words changed* or *formatting only* (both values flattened to text); for plain values *value changed*. A configured field with no earlier record is *not tracked yet*, which is not drift, and so is a missing baseline.
- **The overwrite guard** compares only the fields about to be overwritten, so a person editing Phase does not block a description fix-up. When it finds a change it records an `observed` snapshot of what Jira holds before anything is written, so the person's edit stays in the history; nothing is recorded when nothing changed.

**Live (TRASH):** on a real Story, the managed fields were recorded (7 of them, no comment data) and a second read showed no change. On a real Epic: a comment and a label did not block; a person editing Phase did not block a guard on the description; a person editing the description was caught as exactly that field, *words changed*; and the history ended `created`, `observed`, `updated`.

*Original design notes follow.*

New `store.py` (SQLite, git-ignored file).
- `issue_map`: proposed_key (PK), jira_key, jira_id, issue_type, project, created_at, upload_id (GUID).
- `snapshot` (uid GUID primary key, issue_id, issue_key, entry_date, event; unique on issue_id + entry_date) and `snapshot_field` (uid, field_id, field_value, value_hash; primary key uid + field_id): one parent row per write, one child row per managed field, never replaced, so the history is kept. See ADR decision 12.
- `pending_refs`: source_proposed_key, target_proposed_key (an Epic whose text mentions one not created yet).
- `pending_links`: link type, inward and outward proposed keys, status.
- Methods are small and transactional. No ORM.
- A new `snapshots.py` takes a `GET /rest/api/3/issue/{key}` response and records the managed fields (`summary`, `description`, the configured custom fields for the issue type, `parent`) as one snapshot with one row per field; compares the latest snapshot with Jira's current state field by field, optionally only for the fields about to be overwritten; and labels a difference "words changed" or "formatting only" by flattening both values on the spot. It replaces the XML fingerprint from README v5: the XML view is not available through the gateway (401), and the approach was measured on TRASH (ADR decision 12).

**Tests:** round trip, uniqueness, pending queries both directions, survives restart.
**Done when:** the Phase 8 flow can run against it.

## Phase 8: Field mapping per issue type (done)

Built: `fieldmap.py` (`FieldSpec`, `fields_for`, `builtin_specs`), a rewritten `jira_payload.py` (ADF only; `fields_from` makes the `fields` for any issue type, `build_payload` makes the edit call), `field_map.json` reduced to the built-ins, the Upload flow moved to **v3**, and tests: `tests/test_fieldmap.py` (25), `tests/test_payload.py` (45, rewritten), 8 more in `tests/test_app_generate.py`, 2 in `tests/test_app_gateway.py`.

- **`fields_for(config, cache, project, issue_type, field_map)`** returns the fields a project and issue type can be filled from: summary and description first, then the custom fields `config.json` lists for that issue type, in order. Each has its YAML key, Jira field id (from the field check's `field_ids.json`), human name and format. One-line custom fields (textfield) are plain strings; multi-line ones (textarea) take the format `config.json` declares (default `text`). Nothing in the code knows a `customfield` id, and changing a format in `config.json` changes the next request with no code change (tested). Problems say what to fix: a project or issue type missing from the cache or config, a field with no `yaml_key`, a field with no id in the cache, a field type the app cannot fill, two fields sharing a YAML key.
- **`field_map.json`** now lists only `summary` (plain) and `description` (text), plus the dependencies mapping. The wiki formats, the `format_text` function, `resolve_field_ids`, the monospace checkbox and the `description_plain` option are removed.
- **Payloads** are Jira v3: one-line fields are strings (line breaks become spaces; a summary over 255 characters is refused with its length); everything else is ADF in its declared format. The readable summary shown beside the JSON now lists, per field, its Jira name and id, its format, its length and what it starts with (a table previews as its header row). The Mise agent's `key` and `parent` are accepted in a story file and not sent as fields. A proposed key still in the text (`@@Story-03-02@@`) is warned about, as is a leftover `X-TBD-n` placeholder.
- **The Upload flow sends to `/rest/api/3/issue/{key}`**; `Credentials.api_base` now defaults to v3.
- **Old tests retired, deliberately.** `tests/test_app.py` is deleted and `tests/test_payload.py` is rewritten: both depended on `samples/RTFD-12_YAML.md` and `RTFD-12.xml` (never in the repo) and checked wiki markup that no longer exists. What `test_app.py` covered is now covered elsewhere (page leaks, send path, error pass-through, odd payloads, content type, generate errors). The plan's earlier idea of keeping them alive with a fixture no longer applies.

**Live (TRASH), through the app's own Upload flow** (`/api/generate` then `/api/send`): a story file with all six fields and a dependency produced no warnings; Jira answered 204; reading it back, **every field was stored exactly as sent**, the gherkin field is a `gherkin` code block, the implementation prompt is a `markdown` code block with its embedded table left as raw text and its text identical to the YAML, the test specifications are one real table, snake_case names and asterisks survived literally, and the link landed on the right issue.

*Original design notes follow.*

- `field_map.json` no longer holds custom-field ids (done in Phase 3); what remains is replacing its wiki `format` values with the `format` each field declares in `config.json`, and keying everything by issue type. IDs already come from the field check via `yaml_key` and issue type. Add a `fields_for(issue_type)` helper.
- Epic fields: `summary`, `description`, `phase`, `document_section_reference`, `relative_complexity_note` (all pushed). Story fields: the four custom fields plus `summary`, `description`.
- Use `adf.field_to_adf(text, format)` for every multi-line field, with the `format` each field declares in `config.json` (`text`, `gherkin`, `markdown`, `markdown-rendered`; see ADR decision 11). Descriptions use `text`. Single-line fields (`summary`, `phase`, `document_section_reference`) are plain strings. The wiki wrappers (`{noformat}`, `{{...}}`) are removed from `jira_payload.py`.
- Already built and live-verified: `adf.py` (all four formats), `format` validation in `settings.py`, and the formats in `config.example.json`. Phase 8 only has to call them.
- The request preview in the UI shows the ADF JSON plus a readable summary of each field.
- Keep the old tests alive by feeding them a fixture mapping of `acceptance_criteria` etc. to `customfield_10074`... so the RTFD-12 ground-truth comparison still runs.

**Done when:** `build_payload` takes an issue type and a field-ID mapping, and the RTFD tests pass with the fixture.

## Phase 9: Epic create flow (done)

Built: `epic_flow.py` (the engine, no Flask), the **Epics** page (`/epics`, `templates/epics.html`, `static/epics.js`), four endpoints (`/api/epics/list`, `prepare`, `create`, `update`), a stateful fake Jira that holds issues (`tests/fake_site.py`), and tests: `tests/test_epic_flow.py` (65), `tests/test_app_epics.py` (41), 5 more in `tests/test_snapshots.py`.

**How an Epic is created** (`EpicFlow.create`):
1. The **live field check** is the gate: only this issue type's fields count (a Story-only problem does not stop Epics), and Jira's "also required on create" fields block with their names. It is run again at create time, not trusted from the preview.
2. The Epic's text is rendered from the file with every key already known; a mention of an Epic that does not exist yet stays as the proposed key and is recorded as a pending reference.
3. **Duplicate check:** the project's Epics are fetched and compared by exact summary (JQL cannot test a summary for equality, and the Epics are few). A match that is not registered here stops the create. The operator can insist (`allow_duplicate` must be literally `true`). A deleted database therefore cannot silently produce a second copy.
4. One `POST /rest/api/3/issue` (issue type by the **id** the field check resolved). It is never retried; after an ambiguous answer (a 5xx, or no answer) the next attempt's duplicate check finds the Epic if Jira did make it (tested with a lost answer).
5. The key is registered and Jira's own read-back is recorded as the `created` snapshot (if that read fails, the Epic is still created and later updates to it ask before writing).
6. **Earlier Epics that were waiting are updated:** their text is re-rendered from the original, only the fields whose value changed are `PUT` (a key swap writes the description and nothing else), after the overwrite guard looks at just those fields. A person's edit to one of them blocks that update, shows *last written / in Jira now / ours*, records an `observed` snapshot, and leaves the reference pending. A retry is blocked again. "Overwrite with ours" (`force`, per Epic, with a confirmation) replaces it and keeps the edit in the history. A person editing a different field, or commenting, never blocks.

**Decisions that differ from the plan above**
- **A new Epics page, not a level selector on Upload.** The Upload page is still the Story edit flow; a selector with one working option would be pointless. The Epic/Story selector arrives with Story create in Phase 11.
- **The request is shown read-only, not editable.** The snapshot and key logic depend on what is sent being what was built; an edited body would break that.
- **Adopting an existing Epic is not built.** A duplicate stops the create and shows the existing Epic, but registering it as "ours" needs a design decision first: after adoption a fix-up would rewrite its text from the file, which could overwrite content that predates the app. See the open question in the summary of this phase.
- **Found while building:** the baseline for the guard must be our last write (`created`/`updated`), never an `observed` snapshot, or a retry waves a person's edit through. Fixed in `snapshots.py` and `store.py` (ADR decision 12 updated), with tests.

**Live (TRASH, a throwaway database so the test Epics are not registered in the real one):** three Epics that mention each other were created in order. Creating Epic 2 rewrote only Epic 1's description (its mention of Epic 2 became `TRASH-19`). After a person rewrote Epic 1's description and commented in Jira, creating Epic 3 updated Epic 2 but **blocked** Epic 1, showing the three texts and leaving the person's text in Jira; a retry was blocked again; forcing it wrote ours and emptied the waiting list. With the database deleted, creating Epic 1 again stopped with the duplicate `TRASH-18`.

*Original design notes follow.*

Routes and UI.
- Level selector (Epic or Story) at the top. Epic level: upload `epics.yaml` or a bare block; review one Epic at a time in a dropdown with status (not pushed, pushed as TRASH-n, text pending).
- Gate before any push: run the Phase 3 field check live against Jira (never from `field_ids.json`); block with the reasons if a field is not creatable. Surface `other_required_on_create`.
- **Create one Epic:**
  1. Render its text with known keys, keep unresolved Epic references pending (Phase 7).
  2. Pre-check Jira for a duplicate (JQL on summary in the project) and the local map; stop and ask if found.
  3. `POST /rest/api/3/issue` with project, issue type and mapped fields (ADF for multi-line text). Never retried automatically.
  4. Store key and ID; mark references pointing at this Epic's proposed key as resolvable.
  5. For each earlier Epic whose text referenced it: re-render and `PUT`, after the overwrite guard (`GET` the issue and compare only the fields about to be overwritten with the latest snapshot; if they differ, record an `observed` snapshot, show what Jira says now against what was last written, and ask). After every write, `GET` the issue again and record a new snapshot.
- Show the request body before sending, as the current app does (editable JSON and a confirm dialog).

**Tests:** forward references stay pending then resolve; earlier Epic updated once; duplicate detected; guard blocks overwrite after a manual edit; a 5xx on create is not retried.
**Live check:** push two Epics in TRASH where the second is cited by the first; confirm the first Epic's text gets the second's real key.
**Done when:** that live check passes.

## Phase 9b: Adopting Epics Jira already has (done, offline tests; live check pending)

For when the database is lost (or the Epics were made some other way) and Jira already holds Epics from the file. Nothing in this phase writes to Jira.

- **Comparison.** Candidates are found by summary (or an exported Epic's `jira_key`, or a person's choice). Each field is classified `same`, `formatting only`, `references only` (differs only by proposed key vs real key) or `different`. An Epic is a **match** when no field is `different`.
- **Adoption.** A match is recorded without writing: the issue is registered and an `adopted` snapshot of what Jira holds now becomes the baseline. Formatting-only differences count as a match; the database takes Jira's current values (a person probably fixed the formatting).
- **Differences are a person's decision**, with ours-against-Jira shown for the differing fields, the matching fields available to expand, and who changed what and when (from the changelog, managed fields only): **Merge** (use the issue; differing fields are never overwritten later), **Create new** (existing duplicate prompt), **Not now**, or **Never match**.
- **Never match** asks for a separate, strongly worded confirmation and the API only accepts `confirm: true`; there is no undo. Removing the Epic from the file is the easier, safer way to stop seeing it.
- **Field policies** (`formatting`, `diverged`) keep later key swaps from undoing a person's version: formatting-only fields are re-rendered from Jira's own text, diverged fields are left out, and the result says what was left alone.
- Mentions of Epics that are not registered yet are queued as pending references, so they are fixed up when those Epics exist.
- Schema: `adopted_field` and `declined_match` tables added; still schema version 1, since no real database exists yet.

**Tests:** `tests/test_reconcile.py` (engine, including the full recovery scenario) and `AdoptingExistingEpics` in `tests/test_app_epics.py` (routes: GET-only reconcile, adopt writes nothing, validation, exact `confirm`, no secrets).
**Live check (to do):** throwaway database against TRASH, adopt existing Epics, confirm no write calls.

## Phase 10: Epic export (done)

- After each create (and on demand), write:
  - `output/epics/TRASH-12.epic.yaml`: the bare Epic block, `key` = real Jira key, `proposed_key` = `@@Epic-03@@`, text with known keys swapped in.
  - `output/epics.resolved.yaml`: the combined `epics:` list for the archive.
- Offer both as downloads and as "write to folder". `output/` is git-ignored.
- Use PyYAML with a representer so multi-line strings are written as `|` blocks and key order is preserved (the Epic text is long and must stay readable).
- Export is allowed before all Epics exist; remaining `@@Epic-NN@@` tokens stay and a banner says which Epics are still pending.

**Tests:** round trip (export then re-ingest gives the same Epic), block scalars preserved, ordering.
**Built:** `export.py`, `POST /api/epics/export`, and a "Files for the Mise agent" section on the Epics page (per-Epic download, one combined download, and "Save to the output folder", which writes `output/epics/KEY.epic.yaml` and `output/epics.resolved.yaml`). The text comes from the Epics file with known keys swapped, not from Jira, so a person's edit in Jira is not exported; the database is the only thing read. Epics without a Jira issue are listed, not exported; an exported file that still mentions an uncreated Epic says so. Tests: `tests/test_export.py` (14).
**Done when:** a Mise agent can be given one exported file and see the real key.

## Phase 10b: Team-managed support, Epic and Story (done, live-checked on DROP)

The target site is team-managed, and the app creates and edits only Epics and Stories. This phase found out what changes there and made the field check, Setup and the guides work for both project styles. Nothing site-specific is hard-coded: every project id, issue type id and field id is resolved live, per project. Findings: `docs/support/team-managed-findings.md`.

**What was built**
- **Per-project results.** Each configured project passes or fails on its own and carries its `style`. `field_ids.json` holds only the projects that passed the latest run, written atomically, and is removed when none passed. A project missing from the cache is rebuilt live by the Upload (edit) flow and the Epics page, never read from a stale entry.
- **Style.** Read once per project: Jira's `style`, then `simplified`, then an optional `"style"` on the project in `config.json` if Jira refuses the project read (a 404 is never treated as "refused"). Carried in the discovery result, the cache, the Field check page and the self-check (one line per project).
- **Team-managed check.** No context or screen reads. The project's own create metadata decides what is create-ready and supplies the issue type ids and the field ids, matched by exact name and type. A field the site list hides is still found on the layout; a space-scoped field with the same name is resolved by what is on that layout; a field on one issue type's layout but not the other fails only that type. Company-managed discovery is unchanged.
- **Setup.** Never plans or applies anything for a team-managed project, and `apply` refuses any item belonging to one (no write is sent). The Setup page shows a live checklist per team-managed project (read with the writer account, no admin needed) and links to the new guide `docs/support/SETUP-team-managed-fields.md` (rendered at `/help/team-managed`, with the same drift tests as the accounts guide).
- **JQL.** The only builder (the Epic duplicate search) quotes the project key through `jql_quote`, tested with `DROP`, a reserved word.
- **Docs.** The accounts guide no longer says team-managed is refused; `read:project:jira` is listed for the writer. `config.example.json` is unchanged (`style` is optional).
- **Tests.** `tests/test_team_managed.py` (fake Jira scripted for both styles): style detection and fallbacks, a check where `GET /field` hides fields but create metadata shows them, a field missing on one issue type only, per-project failure and caching, Setup apply refused, the create gate, the guide drift tests, JQL quoting, and a company-managed regression. The existing suite still passes.

**Live results** (site `rooting-for-data`, writer account only, throwaway directories outside the repo, nothing deleted)
- **Field check:** DROP (`next-gen`, project 10037, Epic 10052, Story 10053) and TRASH (`classic`, project 10036, Epic 10000, Story 10017) both pass, with GET calls only. The seven custom fields are site-wide, with the same ids in both projects.
- **Epic create (DROP-2):** `201`. All five fields identical to what was sent. The gate, duplicate check, `created` snapshot and pending references behaved as designed; the 8 mentions of other Epics stayed as proposed keys and were recorded as pending.
- **Story create (DROP-3) under DROP-2:** `201`. **Jira accepted the Epic as the Story's `parent`.** The four custom fields, the description and the parent read back identical; gherkin and markdown code-block language tags survived; the markdown-rendered field came back as a real table with its `code` and `strong` marks, as on TRASH in Phase 8.
- **Upload (edit) flow against DROP-1** (`/api/generate`, then `/api/send`): `PUT` returned `204`. The four custom fields read back identical, with tags and table intact; summary, description, parent and issue type were unchanged. The `PUT` carried only the four fields.

**Decisions that differ from the plan**
- Setup never plans or applies anything for a team-managed project; a person adds the fields in the space's layout editor and the Setup page shows a live checklist instead.
- `field_ids.json` holds only the projects that passed the latest run (it was all-or-nothing before) and is removed when none passed, so a failed project is rebuilt live.
- A project's cache entry now carries its `style`, so the saved TRASH fixture gained `"style": "classic"`.
- **The app no longer caches pages or static files** (templates reload on change and static files are sent with `Cache-Control: no-cache`). Found while reviewing the UI: a running copy kept serving an old page after the code changed, so edits looked like they had not happened.
- The create gate (`check_gate`) skips the "create it on the Setup page" wording for team-managed projects and shows the layout instruction instead.

**Verified by the user**
- In Jira's UI, the rich text of DROP-2 (Epic) and DROP-3 (Story) renders correctly: the proposed keys appear as plain text, the gherkin and markdown code blocks display as code blocks, and the test-specifications table is a real table.
- Deleting an Epic in Jira (done on DROP) gives no prompt, and its child Stories simply lose their parent. See "Deleted in Jira" under Phase 11.

**Not verified**
- An Epic as a Story's parent was verified on **DROP only**. TRASH (company-managed) and any other project were not tried; the Phase 11 gate verifies `parent` against Story create metadata in the target project, and shows Jira's own error if a create is refused.
- Story **create** was run through a one-off script, not through a Phase 11 flow (which does not exist yet). Epic create ran through the app's own endpoints.
- A **space-scoped field with the same name as a site-wide one** was tested only against the fake Jira, not a real space.
- The **project-read-refused fallback** (style taken from `config.json`) was tested only against the fake; the writer could read both projects live.
- A **project that is neither readable nor styled** in `config.json` fails as designed (offline test); not tried live.
- Setup's company-managed apply was not re-run live (offline suite only); the admin account was not used at all in this phase.
- Pages in a browser: the new Setup checklist, Field check layout and the guide page were covered by route and script tests, not looked at by eye.
- Nothing about **Task or Bug** was tested or added: they are not managed by the app.

## Phase 11: Story create flow

- Story level accepts one or many `[key]_YAML.md` files for one Epic; they are processed as a set.
- Gate: `parent` exists and is an Epic (`GET issue`, issue type name), and `parent` is available on the Story create metadata **of the target project** (checked live, per project: issue type ids differ between projects and between company- and team-managed ones, so nothing is carried over). Do not assume an Epic is accepted as a parent: Jira accepted it on the team-managed DROP in Phase 10b, but a refusal on another project is shown as Jira's own error text, verbatim, and never retried or worked around.
- Team-managed projects: Story fields come from that project's own create metadata like Epic fields do (Phase 10b); a Story field missing from the Story layout stops Story creation in that project only, with the layout instruction.
- Create each Story with `parent` set, the custom fields, and its own key swapped where it appears in its text. Record the key map.
- Dependencies: queue each link; `POST /rest/api/3/issueLink` as soon as both ends exist. Report anything still pending at the end of the set.
- Replace the old edit-only screen with a mode inside Story level: "Create" or "Edit existing", so the current edit flow is preserved.
- **Deleted in Jira.** A person can delete a registered Epic or Story in Jira (verified on DROP: deleting an Epic gives no prompt, and its child Stories simply lose their parent). The app must cope, for Epics (the Phase 9 update, guard read and duplicate flows) as well as Stories:
  - When a registered issue returns **404** on `GET` or `PUT`, report it as "registered here, no longer in Jira", naming both keys (the proposed key and the Jira key). Do **not** retry and do **not** recreate it.
  - Offer an explicit, confirmed **"forget this mapping"** action. It removes the `issue_map` row, resolves or re-queues the pending references and links that involved it, and **keeps its snapshot history**. The confirmation says it changes only this app's database, never Jira.
  - The **parent gate** shows the same message when the parent (an Epic) has been deleted, instead of a generic error, and offers the same action.
  - A 404 must not be confused with "the account cannot see it" (Jira also answers 404 for that): the message says "not found, or not visible to the writer account".
  - Tests: 404 on update, 404 on the guard read, 404 on the parent check; forget removes the mapping but leaves the snapshot history intact; pending references and links are resolved or re-queued; a forgotten Epic can be created again afterwards.

**Tests:** parent missing or not an Epic is refused; links created only when both ends exist; whole-set processing.
**Live check:** push two linked Stories under an Epic, on DROP (team-managed, where `parent` at create is already shown to work) and on TRASH (company-managed).
**Done when:** that live check passes.

## Phase 12: Documentation and clean-up

- Rewrite `README` to match the ADR (README v5 is provisional). Fix the disagreement table items.
- Update the Epic Generation and Mise prompts (outside this repo) per the ADR table: key format, `proposed_key`, real-key `parent`, the removed ask-the-human rule.
- Regenerate `epics.yaml` with the new key format and Epic-02's missing note.
- Final pass: remove dead code (`X-TBD-n`, the old placeholder input), confirm `.gitignore` covers every local file, run the whole test suite.
- **Pre-real-site review** (before the tool is pointed at the target site):
  - Bind to `127.0.0.1` only, and confirm it in the start script and in `app.run`.
  - Add a `Host` or `Origin` check, or a per-run token, on every route that writes to Jira or to disk (create, update, send, setup apply, adopt/merge/decline, export with `write`).
  - Use `yaml.safe_load` everywhere YAML is read, and check no other loader is used.
  - Review what the logs and `jira_trace*.jsonl` contain: no credentials, tokens, cloud id or issue text that should not be kept.
  - Pin the dependencies in `requirements.txt` and run a dependency audit.
  - Confirm the batch file really stops the server (no orphaned process left listening).
  - Write `docs/security-notes.md` for the reviewer: what the app can do, with which scopes, what it stores, and the checks above.

## Dependencies between phases

```
0 -> 1 -> 2 -> 3 -> 4 (then delete the Checker)
          2 -> 3 -> 5   (instructions page can start any time after 1)
1 -> 6 -> 7 -> 8 -> 9 -> 10 -> 11 -> 12
3 -> 8   (field IDs are needed to map fields)
```

Phases 4 and 5 can be built alongside 6 and 7.

## Risks to confirm early

1. ~~Writer scopes on create, edit and issue-link~~ (resolved on v3 in Phase 2).
2. ~~Epic description rendering in Jira~~ (resolved by ADF: text is literal, and the real Epic-01 text round-trips). Still to eyeball once in the Jira UI that it looks right.
3. Required fields on create beyond the custom ones (reported by Phase 3).
4. Whether the `parent` field is available for Story in TRASH (Phase 3 reports `parent_available`).
