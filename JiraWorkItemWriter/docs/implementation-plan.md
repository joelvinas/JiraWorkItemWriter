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
- **Known gap until Phase 1:** `app.py` still reads the old `.env` (`JIRA_BASE_URL`, `JIRA_USER`). The existing `.env` keeps working until `jwi/core/settings.py` replaces it.

**Done when:** baseline known, sample read, housekeeping applied. All three are true.

## Phase 1: Settings and credentials (done)

Built: `jwi/core/settings.py` (`Settings`, `Credentials`, `read_credentials`, `read_config`, `SettingsError`), `tests/test_settings.py` (23 tests) and `tests/test_app_gateway.py` (10 tests). `app.py` now sends through the gateway as the writer service account, reading `.env.writer`. Additions beyond the original plan: an optional `site` key in `config.json` (used only for the "Open TRASH-12" link, since the gateway URL has no site address), and `PORT` read from `.env.writer` because `.env` is no longer loaded into the environment. The old `.env` is no longer read.

New `jwi/core/settings.py`. Reads `config.json` and the two credential files.
- Use `dotenv_values(path)` to read each `.env.*` into its own dict. Do **not** use `load_dotenv(override=True)` into `os.environ` as the Checker did; two credential files in one process would overwrite each other.
- Expose `writer_credentials()` and `admin_credentials()` (the latter returns `None` when `.env.admin` is absent) and `config()` (fields, projects).
- Validate like the Checker's `auth_mode()`, but raise a typed `SettingsError` with the operator-readable message instead of `sys.exit`. Messages for each missing variable, and a note if OAuth variables are present.
- Never expose credential values to templates or JSON responses.

**Tests:** missing file, missing variable, BOM-prefixed file (the guide's troubleshooting case), absent admin file, values never in rendered pages.
**Done when:** `app.py` reads settings through this module and `/` renders without leaking credentials.

## Phase 2: Jira client (done)

Built: `jwi/access/jira_client.py` (`JiraClient`, `JiraError`), `tests/fake_jira.py` (scriptable fake gateway for later phases), `tests/test_jira_client.py` (25 tests) and `tests/test_live.py` (live checks, skipped unless `RUN_LIVE=1`; writes also need `RUN_LIVE_WRITE=1`).

Differences from the plan:
- OAuth and the classic site-URL mode were **not** ported. The app uses the service-account token through the gateway only.
- A bug in the ported paging logic was fixed: when Jira reports `total`, a short page no longer ends paging early.
- `JiraClient` is also a context manager.

**Live results (writer service account, TRASH, run 2026-10-02):**
- Authenticates as `Story-Writer-Bot (app)`. `GET /myself` works, so `read:jira-user` is present.
- `GET /field`: 93 fields, all 7 configured fields found.
- TRASH is company-managed (`classic`), project id 10003; issue types Bug, Epic, Story, Sub-task, Task; link types Blocks, Cloners, Duplicate, Relates.
- Create metadata: Epic and Story are create-ready for all configured fields, no other required fields. `parent` is available on Story and not on Epic, as expected.
- **Decision: the app uses API v3 with ADF** (ADR decision 11). `jwi/core/adf.py` and `tests/test_adf.py` (17 tests) were added to support it; the Phase 8 field mapping will use them.
- **Write chain on `/rest/api/3` works with the writer's scopes** (second run): created an Epic (TRASH-4, issue id 10005) with its three custom fields and a 2,565-character ADF description; created two Stories under it with `parent`, ADF description and code-block custom fields; rewrote the Epic description with `PUT` swapping a proposed key for a real one; linked the Stories with `POST /issueLink` (Blocks); read everything back and compared flattened text: all matched. A plain-string description is refused with 400. JQL search (`/search/jql`) works.
- An earlier run did the same chain on `/rest/api/2` and also succeeded (TRASH-1 to -3). v2 is no longer used.
- Note for later phases: the key (`TRASH-4`) and the issue id (`10005`) differ, as the ADR assumed.
- **Field formats verified live** (TRASH-7 to -9): Jira kept the `gherkin` and `markdown` code-block language tags; `markdown-rendered` came back as a real table (header row plus 3 body rows, inline code and bold intact); the Implementation Prompt stayed raw text with its embedded table untouched.
- The test issues (TRASH-1 to -9, titled "[phase-2 live check] ..." and "[v3 live check] ...") remain in TRASH; the app has no code that deletes them, and whether the writer account could is unverified. Live write tests are for development and are to be dropped once the working version is accepted.

New `jwi/access/jira_client.py`, ported from the Checker's `Jira` and `JiraError`.
- Constructor takes a credentials dict. Builds `https://api.atlassian.com/ex/jira/{cloudId}` + `/rest/api/N` with Basic auth. Supports the base-URL fallback only if you want classic tokens; otherwise drop it (ask in review).
- Keep: retry rules (429 any method, 5xx GET only), the `denied` map of 401/403 calls for the "Calls Jira refused" report, `paged()`, optional request tracing (trace file git-ignored; never logs credentials).
- Make the API version an argument per call (default 3). v2 is no longer used; remove the argument once nothing needs it.
- Replace every `sys.exit` with a typed exception. Remove `print` and `input`.

**Tests:** retry on 429, no retry of POST on 500, 401/403 recorded in `denied`, paging, error message formatting.
**Live check (spike):** done on v3; see the results above.
**Done when:** a script can list TRASH fields through the client as the writer.

## Phase 3: Field discovery (check Jira, refresh `field_ids.json` with GET) (done)

Built: `jwi/fields/field_discovery.py` (`discover`, `write_cache`, `load_cache`, `ids_for`, plus the ported read helpers `context_covers`, `project_screens`, `screen_contents`, `create_meta`), the **Field check** page (`/fields`, `templates/fields.html`, `static/fields.js`), route `POST /api/fields/check`, `Settings.field_ids_path`, the reference file `tests/fixtures/field_ids.trash.json` (copied from the Checker), and tests: `tests/test_field_discovery.py` (35), `tests/test_app_fields.py` and `tests/test_app_generate.py`, and one live test.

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

New `jwi/fields/field_discovery.py`, ported from `resolve_field`, `create_meta` and the read half of `process_project`. Read-only, writer credential.
- `discover(client, config)` returns `{fields: {name: {id, type, status}}, projects: {key: {id, issue_types: {name: {id, fields, parent_available, other_required_on_create}}}}, problems, warnings}`.
- Statuses as in the Checker: `found`, `missing`, `ambiguous`, `type_mismatch`. `createmeta` stays the authority for "ok".
- `write_cache(result, path)` writes `field_ids.json` atomically, only when every check passes; always writes the full report next to it.
- Contexts and screens are read only if the credential can; otherwise show `?` (the Checker's behaviour).
- Route `POST /api/fields/rebuild` and a "Field check" panel in the UI showing the same table the Checker printed.

**Tests:** each status, a missing field, `other_required_on_create`, atomic write, no cache file on failure.
**Live check:** run Rebuild against TRASH. The resulting `field_ids.json` must match your saved copy (IDs 10043 to 10049, project 10003, Epic 10000, Story 10017). This is the acceptance test you described.
**Done when:** the live rebuild reproduces the saved file exactly.

## Phase 4: Setup page (admin, additive only) (done)

Built: `jwi/fields/field_setup.py` (`plan`, `apply`, `known_fields`, `admin_status`), the **Setup** page (`/setup`, `templates/setup.html`, `static/setup.js`), routes `POST /api/setup/plan` and `POST /api/setup/apply`, `admin_client()` in `app.py` (where the Setup routes read `.env.admin`; the Self-check's admin route and installation check, added in Phase 5, also read it), a stateful fake of a TRASH-like site (`tests/fake_site.py`), and tests: `tests/test_field_setup.py` (29), `tests/test_app_setup.py` (19).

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

New `jwi/fields/field_setup.py`, ported from the Checker's create logic.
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

Built: the **Setup guide** page (`/help/setup`, `templates/help.html`) rendered from `docs/support/SETUP-service-accounts.md` with the `Markdown` library (tables, code blocks, a contents list from its section headings, external links open in a new tab with `rel="noopener noreferrer"`); the **Self-check** page (`/selfcheck`, `templates/selfcheck.html`, `static/selfcheck.js`) backed by `jwi/fields/selfcheck.py` and three endpoints (`/api/selfcheck/installation`, `/writer`, `/admin`); a shared navigation bar (`templates/_nav.html`) on every page; tests: `tests/test_selfcheck.py` (25), `tests/test_app_help.py` (28).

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

Built: `jwi/core/keys.py` (what a proposed key is, and swapping real keys in), `jwi/flows/intake.py` (reading Epic and Story files into records, with every check that needs no Jira), `load_yaml` split out of `jira_payload.parse_story` so all parsers share the BOM, code-fence and error-position handling, and tests: `tests/test_keys.py` (32), `tests/test_intake.py` (46).

- **Formats live in one place** (`keys.FORMATS`): `@@Epic-NN@@` / `@@Story-EE-NN@@` and the legacy `PROJ-Epic-NN` / `PROJ-Story-EE-NN`. A test proves that changing that one tuple changes what every function recognises.
- **A key means one thing however it is spelled:** `@@Epic-3@@`, `@@Epic-03@@` and `PROJ-Epic-03` are the same Epic, so a key map built from one file resolves references in another. Matching is on whole tokens: Epic 1 is never found in Epic 17, Story 3-1 never in 3-10, and a key inside a longer word or hyphenated name is left alone. Real Jira keys in the text are never touched.
- **`render` / `render_value`** swap known keys for real ones (through nested values, without changing the input) and leave unknown keys exactly as written; `references` lists the keys a text mentions (this feeds Phase 7's pending references); `unresolved` lists the keys that still have no real key (this feeds the "never send an unresolved key" rule).
- **Epic files, three shapes:** an `epics:` mapping, a list of Epics (the shape of `samples/proj-epic-01.yaml`) and a single bare Epic. The exported form is understood too: `key` holds the real Jira key, and `proposed_key` / `jira_id` are read, so an export can be re-read. Errors are collected and reported together (no key, a key that is not a proposed key, a real key with no `proposed_key`, duplicates in any spelling, missing summary, non-text fields). Missing `phase`, `document_section_reference`, `description` and `relative_complexity_note` are warnings that name the field; unknown keys are warned about and kept. In a file with several Epics it also warns when keys are not numbered 01..NN in order, and when an Epic's text cites an Epic that is not in the file (a typo guard). A single Epic is never warned about references it cannot resolve.
- **Story files** need everything under `jira_fields:`. `key` must be a Story key; `parent` may be a real Jira key (what the Mise agent will now be given) or a proposed Epic key, and when it is a proposed key its number must match the story's Epic number. `dependencies` entries must name Stories of the same Epic by proposed keys (cross-Epic is refused, a real Jira key is refused). Summaries over 30 characters, missing expected fields and unknown keys are warnings. `check_story_set` checks a whole Epic's stories together: duplicate keys, mixed Epics or parents are errors; a link to a story outside the set is a warning (the link waits until it exists).
- **The level check:** an Epic file given at Story level and a story file given at Epic level are each refused with a message telling you to switch levels; `detect_level` tells them apart (a flat story with a Story key counts as a story).
- **`X-TBD-n` placeholder logic is not removed yet** (the old Story-edit flow still uses it); it goes when the Story flow in Phase 11 replaces that flow.

**Live data:** your real `epics.yaml` parses: `epics:` shape, **20 Epics**, all in the legacy `PROJ-Epic-NN` format, numbered 01 to 20 in order, with **75 cross-references across the 20 Epics, all of which point at an Epic in the file**. It reports **9 Epics with no `relative_complexity_note`**: 02, 05, 07, 08, 09, 10, 14, 17 and 20 (not only Epic-02). They would be created with that field empty.

New `jwi/core/keys.py` and changes to `jwi/access/jira_payload.py`.
- One place for the patterns: `@@Epic-NN@@`, `@@Story-EE-NN@@`, plus the legacy `PROJ-Epic-NN` / `PROJ-Story-EE-NN` while old files exist.
- `parse_epics(text)` accepts an `epics:` mapping, a list of Epic mappings (the shape of `samples/proj-epic-01.yaml`), or a single bare Epic mapping. `parse_story(text)` keeps requiring `jira_fields`. Level check: reject the wrong root with a clear message.
- Validate: Epic `key` present and unique per file; Epic-level warns when `relative_complexity_note` is absent; Story `parent` present.
- `render(text, key_map)`: whole-token replacement of every known proposed key, leaving unknown ones; `unresolved(text)`: list of tokens still present. Reuse the lookaround approach already in `_replace`.
- Retire `X-TBD-n` detection and the "Placeholder to replace" field once Phase 10 lands.

**Tests:** `Epic-1` never matches inside `Epic-17`; both formats; bare vs list Epic input; wrong-level files rejected.
**Done when:** the unit tests pass for both formats and `epics.yaml` (after you update it) parses.

## Phase 7: Persistence (done)

Built: `jwi/core/store.py` (SQLite, no ORM; one file, `workitems.db`, git-ignored), `jwi/flows/snapshots.py` (take a snapshot from Jira's JSON, compare field by field, the overwrite guard), `Settings.database_path`, a **Database** row in the self-check's installation list, and tests: `tests/test_store.py` (48), `tests/test_snapshots.py` (38), 5 more in `tests/test_selfcheck.py`, and two live tests.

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

New `jwi/core/store.py` (SQLite, git-ignored file).
- `issue_map`: proposed_key (PK), jira_key, jira_id, issue_type, project, created_at, upload_id (GUID).
- `snapshot` (uid GUID primary key, issue_id, issue_key, entry_date, event; unique on issue_id + entry_date) and `snapshot_field` (uid, field_id, field_value, value_hash; primary key uid + field_id): one parent row per write, one child row per managed field, never replaced, so the history is kept. See ADR decision 12.
- `pending_refs`: source_proposed_key, target_proposed_key (an Epic whose text mentions one not created yet).
- `pending_links`: link type, inward and outward proposed keys, status.
- Methods are small and transactional. No ORM.
- A new `jwi/flows/snapshots.py` takes a `GET /rest/api/3/issue/{key}` response and records the managed fields (`summary`, `description`, the configured custom fields for the issue type, `parent`) as one snapshot with one row per field; compares the latest snapshot with Jira's current state field by field, optionally only for the fields about to be overwritten; and labels a difference "words changed" or "formatting only" by flattening both values on the spot. It replaces the XML fingerprint from README v5: the XML view is not available through the gateway (401), and the approach was measured on TRASH (ADR decision 12).

**Tests:** round trip, uniqueness, pending queries both directions, survives restart.
**Done when:** the Phase 8 flow can run against it.

## Phase 8: Field mapping per issue type (done)

Built: `jwi/access/fieldmap.py` (`FieldSpec`, `fields_for`, `builtin_specs`), a rewritten `jwi/access/jira_payload.py` (ADF only; `fields_from` makes the `fields` for any issue type, `build_payload` makes the edit call), `field_map.json` reduced to the built-ins, the Upload flow moved to **v3**, and tests: `tests/test_fieldmap.py` (25), `tests/test_payload.py` (45, rewritten), 8 more in `tests/test_app_generate.py`, 2 in `tests/test_app_gateway.py`.

- **`fields_for(config, cache, project, issue_type, field_map)`** returns the fields a project and issue type can be filled from: summary and description first, then the custom fields `config.json` lists for that issue type, in order. Each has its YAML key, Jira field id (from the field check's `field_ids.json`), human name and format. One-line custom fields (textfield) are plain strings; multi-line ones (textarea) take the format `config.json` declares (default `text`). Nothing in the code knows a `customfield` id, and changing a format in `config.json` changes the next request with no code change (tested). Problems say what to fix: a project or issue type missing from the cache or config, a field with no `yaml_key`, a field with no id in the cache, a field type the app cannot fill, two fields sharing a YAML key.
- **`field_map.json`** now lists only `summary` (plain) and `description` (text), plus the dependencies mapping. The wiki formats, the `format_text` function, `resolve_field_ids`, the monospace checkbox and the `description_plain` option are removed.
- **Payloads** are Jira v3: one-line fields are strings (line breaks become spaces; a summary over 255 characters is refused with its length); everything else is ADF in its declared format. The readable summary shown beside the JSON now lists, per field, its Jira name and id, its format, its length and what it starts with (a table previews as its header row). The Mise agent's `key` and `parent` are accepted in a story file and not sent as fields. A proposed key still in the text (`@@Story-03-02@@`) is warned about, as is a leftover `X-TBD-n` placeholder.
- **The Upload flow sends to `/rest/api/3/issue/{key}`**; `Credentials.api_base` now defaults to v3.
- **Old tests retired, deliberately.** `tests/test_app.py` is deleted and `tests/test_payload.py` is rewritten: both depended on `samples/RTFD-12_YAML.md` and `RTFD-12.xml` (never in the repo) and checked wiki markup that no longer exists. What `test_app.py` covered is now covered elsewhere (page leaks, send path, error pass-through, odd payloads, content type, generate errors). The plan's earlier idea of keeping them alive with a fixture no longer applies.

**Live (TRASH), through the app's own Upload flow** (`/api/generate` then `/api/send`): a story file with all six fields and a dependency produced no warnings; Jira answered 204; reading it back, **every field was stored exactly as sent**, the gherkin field is a `gherkin` code block, the implementation prompt is a `markdown` code block with its embedded table left as raw text and its text identical to the YAML, the test specifications are one real table, snake_case names and asterisks survived literally, and the link landed on the right issue.

*Original design notes follow.*

- `field_map.json` no longer holds custom-field ids (done in Phase 3); what remains is replacing its wiki `format` values with the `format` each field declares in `config.json`, and keying everything by issue type. IDs already come from the field check via `yaml_key` and issue type. Add a `fields_for(issue_type)` helper.
- Epic fields: `summary`, `description`, `phase`, `document_section_reference`, `relative_complexity_note` (all pushed). Story fields: the four custom fields plus `summary`, `description`.
- Use `adf.field_to_adf(text, format)` for every multi-line field, with the `format` each field declares in `config.json` (`text`, `gherkin`, `markdown`, `markdown-rendered`; see ADR decision 11). Descriptions use `text`. Single-line fields (`summary`, `phase`, `document_section_reference`) are plain strings. The wiki wrappers (`{noformat}`, `{{...}}`) are removed from `jwi/access/jira_payload.py`.
- Already built and live-verified: `jwi/core/adf.py` (all four formats), `format` validation in `jwi/core/settings.py`, and the formats in `config.example.json`. Phase 8 only has to call them.
- The request preview in the UI shows the ADF JSON plus a readable summary of each field.
- Keep the old tests alive by feeding them a fixture mapping of `acceptance_criteria` etc. to `customfield_10074`... so the RTFD-12 ground-truth comparison still runs.

**Done when:** `build_payload` takes an issue type and a field-ID mapping, and the RTFD tests pass with the fixture.

## Phase 9: Epic create flow (done)

Built: `jwi/flows/epic_flow.py` (the engine, no Flask), the **Epics** page (`/epics`, `templates/epics.html`, `static/epics.js`), four endpoints (`/api/epics/list`, `prepare`, `create`, `update`), a stateful fake Jira that holds issues (`tests/fake_site.py`), and tests: `tests/test_epic_flow.py` (65), `tests/test_app_epics.py` (41), 5 more in `tests/test_snapshots.py`.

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
- **Found while building:** the baseline for the guard must be our last write (`created`/`updated`), never an `observed` snapshot, or a retry waves a person's edit through. Fixed in `jwi/flows/snapshots.py` and `jwi/core/store.py` (ADR decision 12 updated), with tests.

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
**Built:** `jwi/flows/export.py`, `POST /api/epics/export`, and a "Files for the Mise agent" section on the Epics page (per-Epic download, one combined download, and "Save to the output folder", which writes `output/epics/KEY.epic.yaml` and `output/epics.resolved.yaml`). The text comes from the Epics file with known keys swapped, not from Jira, so a person's edit in Jira is not exported; the database is the only thing read. Epics without a Jira issue are listed, not exported; an exported file that still mentions an uncreated Epic says so. Tests: `tests/test_export.py` (14).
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

## Phase 11: Story create flow (done)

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

**Design decisions (approved):**
- The page is **Stories** (nav, guides and their drift tests renamed from "Upload"), with modes **Create** (default) and **Edit existing**. `/api/generate` and `/api/send` are unchanged apart from what is retired below.
- **Parent gate, live, per target project** (`story_flow.check_story_gate`): the Story type accepts every configured field and offers `parent` (create metadata); the parent exists, is in the same project, and is **this project's Epic: its issue type id must equal the Epic type id read from that project's own create metadata**. `hierarchyLevel` (1) is only a cross-check: a mismatch refuses the parent; when Jira omits it the check rests on the type id alone and the gate says so. Link types are checked against `GET /issueLinkType` (Phase 2's live notes show the writer reading link types Blocks, Cloners, Duplicate, Relates and creating a link, so this read is confirmed; if it is ever refused the gate notes it and each link is tried). Jira's own refusal of a create is shown as it is and never retried.
- **Create all remaining:** one confirmation that states the project, the parent Epic and the number of Stories, with every exact request body available to expand; it stops at the first Story that is not created for any reason, including an ambiguous 5xx, never continues past it, and resuming relies on the duplicate check.
- **Duplicates:** same summary under the same parent (`parent = "KEY"` JQL, key quoted). If the search cannot run, the create is blocked until the operator insists. Adopting existing Stories (the Epic-only Phase 9b) is **deferred**.
- **Links:** queued in `pending_link` when a Story is created and created with `POST /issueLink` as soon as both ends exist, after a read of the inward Story's `issuelinks` so a link is never made twice; a refused link is recorded as failed with Jira's words and tried again only when a person asks. Anything still waiting is reported.
- **Edit mode no longer carries links.** If the edit file has `dependencies`, a visible warning says they are ignored in Edit mode and that links are created in Create mode.
- **Retired (done last, suite green between steps):** the `X-TBD-n` detection and replacement, the "Placeholder to replace" input, and the "Add dependencies as issue links" option, with their tests.
- **Deleted in Jira:** built as recorded above, for Epics and Stories (`gone` fix-up status, parent-gone gate message, a confirmed `/api/forget` that only changes this database; `Store.unregister_issue` keeps the snapshot history).

**Live results so far (Step 3, DROP; writer only, a throwaway database in a temp directory outside the repo):**
- **Read-only checks (3a):** the `parent = "KEY"` JQL (key quoted) is accepted for the writer in both styles; `GET /issueLinkType` works (Blocks, Cloners, Duplicate, Relates); `hierarchyLevel` is present for Epic (1) and Story (0) in create metadata and `/issuetype/project` in both projects, and on a Story's own issue data; the Story gate passes on both projects (`parent` offered, four fields create-ready). A search under a `parent` key that does not exist returns an empty result, not an error, which is why the gate reads the parent before the duplicate search runs (a test at the flow level and at the route level keeps that order).
- **Epic (DROP-4):** created through the Epics page's endpoints; the five fields read back identical, including the "§" characters; its own issue data shows issue type id 10052, name Epic, `hierarchyLevel` 1.
- **Story (DROP-5) under DROP-4:** created through the Stories page's endpoints. The summary, description, the four custom fields and the parent read back identical; the gherkin and markdown language tags survived; the test-specifications field came back as a table of 3 rows with both `code` and `strong` marks. **The raw HTTP status, the pre-send non-GET count and the pre-send body check were NOT captured for DROP-5**: a shell chaining slip ran the approved send before the pre-send checks were in place and its output was discarded, so no status is recorded here. The evidence that one write happened is the duplicate search for parent DROP-4, which returned exactly one child (DROP-5) on its first attempt, and DROP showing no issue after it. The local database holds the key map for the Story and one `created` snapshot.
- **Two linked Stories (DROP-6, DROP-7) and the link (3b(c)):** sent as prepared, by a send step that checked both body hashes first; raw statuses `201` (DROP-6), `201` (DROP-7) and `201` for `POST /issueLink`, three writes in all. Both Stories read back identical in every field (summary, description, the four custom fields, parent DROP-4; gherkin and markdown tags kept; a 3-row table). The end-of-set report was right: two created, the one `Blocks` link created once, none ready, waiting or failed. **FINDING: the link direction is the reverse of the Mise spec's claim.** The file (as the spec describes it: the story that "is blocked by" its dependency is the `inward_issue`, the dependency the `outward_issue`) had inward `@@Story-01-03@@` and outward `@@Story-01-02@@`, so the app sent `inwardIssue` DROP-7 and `outwardIssue` DROP-6. Jira shows **DROP-6 "is blocked by" DROP-7** and **DROP-7 "blocks" DROP-6**: the story sent as `inwardIssue` is the blocker. The spec expects the inward story to display "is blocked by"; Jira displays it on the *outward* story. The link was left as created (to be removed by hand) and the app was not changed: whether the fix belongs in the spec or in the payload (swapping the two ends when posting) is for the project owner to decide.
- **Link direction fixed in the payload (decided after that finding; offline, tested, not yet re-checked live):** the Mise spec's meaning is kept (the story that "is blocked by" its dependency is the file's `inward_issue`, the dependency the `outward_issue`; `pending_link` keeps that meaning). The two ends are swapped in one place only, `story_flow.link_body`, when the `POST /issueLink` body is built: `inwardIssue` is the dependency and `outwardIssue` the dependent, with one comment citing the 3b(c) finding (DROP-6, DROP-7). It applies to every link type; **only Blocks has been observed live**, so Cloners, Duplicate and Relates are assumed to follow the same convention until one is tried. The duplicate-link guard reads the dependent's `issuelinks` and accepts an existing link of the same type to the other Story in either direction (tested with a link present each way, and a link of another type not counting). Wherever a link is shown to a person (the prepare preview, each create result, the end-of-set report and the page) it is in plain words, "DROP-7 is blocked by DROP-6", from Jira's own wording when it has been asked and from Jira's standard wording otherwise (the page's list reads only our database). Tests assert that the body for a Blocks dependency has the dependency as `inwardIssue`, in both project styles, and that the fake Jira, which follows the observed convention, then shows the dependent as "is blocked by" and the dependency as "blocks".
- **Link re-check, live (DROP-6 and DROP-7):** after the full offline suite was green (974 passed, 11 skipped, `RUN_LIVE` unset), the separate send step (it refuses on a hash mismatch or if the link row is not still queued) matched the prepared body hash `c45dbbcc...7637` and called the app's own link route once: `POST /issueLink` returned `201` with `inwardIssue` DROP-6 and `outwardIssue` DROP-7. Jira now shows **DROP-7 "is blocked by" DROP-6** and **DROP-6 "blocks" DROP-7**, which matches the spec. The fix is confirmed live for Blocks only.
- **TRASH (company-managed), same sequence with the corrected direction, one write at a time, each with its body hash checked by a separate send step:** Epic TRASH-2 (`201`; five fields identical; its own issue data: type id 10000, `hierarchyLevel` 1); Story TRASH-3 under it (`201`; all fields and the parent identical, gherkin and markdown tags kept, a 3-row table with `code` and `strong` marks); then one create-all of two Stories with a dependency: TRASH-4 (`201`) and TRASH-5 (`201`), then the link `POST /issueLink` (`201`, `inwardIssue` TRASH-4 = the dependency, `outwardIssue` TRASH-5 = the dependent). Both Stories read back identical in every field. **Jira shows TRASH-5 "is blocked by" TRASH-4 and TRASH-4 "blocks" TRASH-5, as the spec says**, so the corrected direction is confirmed live on both project styles (DROP and TRASH), for Blocks only. TRASH write total: 5. **The link direction was also confirmed by the project owner in the Jira browser view on both DROP and TRASH** (DROP-7 "is blocked by" DROP-6; TRASH-4 "blocks" TRASH-5 and TRASH-5 "is blocked by" TRASH-4), for Blocks only. The TRASH temp directory, its database and its copied `.env.writer` were then deleted (the owner cannot delete issues in TRASH, so the "Deleted in Jira" test runs on DROP).
- **The `mark_link` re-queue was a test-only measure**, done on a throwaway database to let the app's own link code run again for a link a person had removed by hand. It is not an app feature and nothing in the app calls it for that purpose.
- **Directional types and the duplicate-link guard:** the guard now tells apart a link in the file's direction (recorded as already there, nothing created) from one in the REVERSE direction. For the directional types (Blocks, Cloners, Duplicate: those whose inward and outward wording differ) a reverse link is a **conflict**: the result is "DROP-6 already blocks DROP-7; this file says the opposite (DROP-7 is blocked by DROP-6). Nothing was created and nothing was removed.", the link is recorded as failed (so it is not retried by itself) and shown that way in the end-of-set report. Relates, which has no direction, keeps the either-direction rule. Tested for each type. **Only Blocks has been observed live**; the others rest on the fake Jira and the assumption that Jira treats all types alike.
- **Re-creating a link a person removed in Jira:** the database's `created` status stops the app trying on its own (it only creates `pending` links), and the guard would let the re-create through once Jira shows no link. The app has no action to queue a created link again, so a re-check on the same two Stories re-queues that one row in the throwaway database with the store's own `mark_link` (a local change, no Jira write) and then calls the app's own link route; a new pair of Stories is the alternative (three writes instead of one).
- **"Deleted in Jira", live on DROP (a fresh temp directory and database; the owner deleted each issue by hand; writer only, GET only after the deletes, POST and PUT patched out as a safeguard):** Epic DROP-8 and Story DROP-9 under it were created through the pages' endpoints (both `201`, every field identical).
  - **Control:** the Edit flow's `/api/generate` on the live Story made one `GET /issue/DROP-9` (200) and returned a normal payload.
  - **Story deleted:** the same call returned HTTP `409` with "@@Story-01-01@@ is registered here as DROP-9, but Jira no longer has DROP-9 (not found, or not visible to the writer account). Nothing was retried or recreated. If it was deleted on purpose, you can forget this mapping." after exactly one `GET` returning `404`; no PUT, no POST, no retry. For a key the app did not create (DROP-9999) generate makes no Jira call and returns a normal payload; Jira's own answer to a raw GET of it is `404` "Issue does not exist or you do not have permission to see it", and the app's own wording for a 404 on it is "DROP-9999 was not found, or is not visible to the writer account." (`/api/send` was never called, so this does not exercise the send path.) The database file was byte-identical before and after those reads.
  - **Epic deleted:** a new, unregistered Story-01-02 under DROP-8 was refused by the parent gate on all three routes with the "registered here as DROP-8, no longer in Jira" message naming both keys (prepare: gate not ok; create and create-all: `409`), each response offering "forget this mapping" for the Epic (`parent_gone` true, `parent_canonical` epic:1). With a parent that is neither registered nor existing (DROP-9999) the same routes said "was not found, or is not visible to the writer account" and did not offer forget. The request log (38 calls, all `GET`) held no POST, no PUT and no `/search/jql`, and the database hash was unchanged.
  - **Order of checks, as the code has it:** the routes run the live gate first (the field check, then the parent read, then the link types) and refuse before anything else; inside the flow the order is already-created, the parent mapping, a second parent read, and only then the duplicate search, so the search can never run before the parent is confirmed (an empty search under a missing parent cannot be told from "no duplicates").
  - **Forget, once, on `story:1:1` via `/api/forget` with `confirm: true`:** no Jira call; the `issue_map` row for the Story is gone (the Epic's row untouched); its snapshot history kept (1 before, 1 after); no pending references or links existed, so none changed (the code drops references the Story's own text was waiting on, re-queues text of other issues that had been rewritten with its key, and leaves pending links waiting). Story-01-01 is no longer stopped at "already created"; it was not created again, and it would still be refused today because its parent DROP-8 is gone.
- **Prepare fix (found in that test):** while the live gate refuses, `/api/stories/prepare` used to return the gate's refusal but also a preview with status `ready` and a request body (the page kept Create disabled, so nothing could be sent). It now returns the gate's refusal and a `blocked` status with no body and nothing else, still says "created" for a Story the app already made, and the page no longer repeats the gate's reasons. Tested for a gone parent, a parent that does not exist, a parent that is not an Epic and `parent` missing from the create metadata, on both project styles.
- **Not verified:**
  - Link direction for **Cloners, Duplicate and Relates**: only Blocks was seen live (DROP and TRASH, also in the browser view); the others are assumed to follow the same convention, and the directional guard's behaviour for them rests on the fake Jira.
  - **Epic as the Story's parent** was seen live on DROP (team-managed) and TRASH (company-managed) only.
  - **Story adoption** (matching Stories already in Jira after a lost database) is not built; a same-summary duplicate under the parent stops the create instead.
  - The **send path's 404 handling** (the note on `/api/send`) is covered by offline tests only; it was never exercised live.
  - A link a person removes in Jira is not noticed, and the pages show no "forget" button for a deleted Story outside the places that notice it (see Phase 12).
  - ~~The Stories page has not yet been reviewed in a browser by the project owner.~~ Reviewed since (Create and Edit modes, without clicking Create or Create all) and accepted; the full offline suite was run after the last code was committed locally. Phase 11 is done.
- **The 20-Epic run on DROP (after Phase 11's code was committed; no code changes were needed):** the project owner created all 20 Epics from the generated Epics file through the Epics page into DROP, one at a time, watching each load: **DROP-10 to DROP-29** (Epic N became DROP-(N+9)). All 20 exist, all are To Do, and there are no duplicates. Cross-references were fixed up as later Epics were created. Example: Epic 9 (DROP-18) cites Epic 3 (now DROP-12) and Epics 10, 11 and 12 (now DROP-19, DROP-20 and DROP-21); all four came out right, in the Jira description and in the exported file (`key`, `proposed_key`, `jira_id`, and the `§` characters intact). This was the first run of the shared Epic flow code (`jwi/flows/epic_flow.py` and `jwi/core/store.py`, both changed in Phase 11) on a team-managed project with real cross-references, and no problems were seen. Read-only check afterwards: the real `workitems.db` (opened with SQLite `mode=ro`, nothing written) holds 20 `issue_map` rows, **all of them mapped to DROP keys** (see the Phase 12 item on resetting local state), plus 50 pending-reference rows, 0 pending links, 70 snapshots and 420 snapshot fields.
- **The 12-Story run on DROP:** the project owner created 12 Stories from Mise-generated story files through the Stories page into DROP, under Epic 1 (DROP-10). The Stories are **DROP-30 to DROP-41**. Each was created with parent DROP-10, and every proposed key in their text, including each Story's own key, was replaced with the real Jira key. Every dependency used the Blocks link type, 11 links in all. Jira shows them in the corrected direction: for example, DROP-32 (Story 01-03) is listed "is blocked by" DROP-31 (Story 01-02), as the file says. No warnings or problems were seen. Cloners, Duplicate and Relates did not occur, so their direction is still unverified. This was the first run of the Story flow on real Mise-generated files.
- **Protocol for every remaining write (from here):** a separate prepare step prints the exact bodies, project, issue type id and parent, the non-GET count so far and the SHA-256 of each body, then stops; after approval a separate send step takes those hashes and refuses to send if any body differs. No send is chained behind an edit.

**Built (offline, Step 2):** `jwi/flows/story_flow.py` (gate, `StoryFlow` on top of the Epic flow), `intake.parse_story_set`, the Stories page (`templates/index.html`, `static/stories.js`), routes `/api/stories/{list,prepare,preview-all,create,create-all,links,update}` and `/api/forget`, and a stateful fake Jira with a team-managed DROP, `parent` on create, issue links and deletes. Tests: `tests/test_story_flow.py` (both styles: gate, create, links, batch, deleted-in-Jira) and `tests/test_app_stories.py` (routes, page, Edit mode). **Live checks are still to do** (Step 3): each project needs a fresh Epic created through the Epics page; one write at a time, each approved with its exact body. Still to verify live: the Story duplicate search `parent = "KEY"` in both styles (read-only, before any write), and the direction of a link as Jira shows it on both issues.

## Phase 12: Documentation and clean-up

- ~~Rewrite `README` to match the ADR (README v5 is provisional). Fix the disagreement table items.~~ **Done (awaiting commit):** `README.md` is written, with `tests/test_readme.py` (links and anchors, names that exist, no volatile facts, no real addresses or secrets, no copy of the setup guide, and "not ready" only while the status line below says so). It links to the setup guide's first-run checklist, backup section and troubleshooting, and to the security notes and the ADR, and does not repeat them.
- Update the Epic Generation and Mise prompts (outside this repo) per the ADR table: key format, `proposed_key`, real-key `parent`, the removed ask-the-human rule.
- ~~Regenerate `epics.yaml` with the new key format and Epic-02's missing note.~~ **Closed:** the 20 Epics were created from the regenerated file in the new key format (the missing notes are intentionally null).
- Final pass: confirm `.gitignore` covers every local file and run the whole test suite. (`X-TBD-n` and the old placeholder input were removed in Phase 11.)
- **Refresh `docs/adr/0001-integrate-jirafieldchecker.md` to match what was built: done (edit pass, awaiting the project owner's review of the diff).** Status and Date are unchanged until the owner accepts it. **Decisions were not renumbered**: they were put in ascending order physically (8 before 9, 10 before 11) with every number kept, so "ADR decision 11/12" references in this plan still resolve; the adoption material moved to the new decision 13, and decisions 14 to 18 are new (team-managed, link direction, deleted in Jira, local protection, runtime and dependencies). The list below is what was asked for:
  - Remove "team-managed projects" from Out of scope, and record the support added in Phase 10b: per-project style detection, create metadata as the authority for team-managed projects, per-project pass/fail with a cache of only the passing projects, Setup never applying to a team-managed project, and the layout-editor guide.
  - Decision 9: add `read:project:jira` to the writer's scopes, and note that `write:attachment:jira` is unused.
  - **Correct the admin-credential wording**: the ADR says `.env.admin` is for "the Setup page only" (the table of changes) and "read **only** by the Setup page" (decision 3). It is read by the Setup page's plan and apply routes and by the Self-check's admin route (a read-only sign-in check; the installation check only reads the file to see it is complete). The Epic and Story flows never reference it (`tests/test_admin_credential.py`). The accounts guide and the `admin_client` docstring were corrected already; the ADR text is corrected in the refresh.
  - Fix the contradiction between decision 10 ("wiki format" in `field_map.json`) and decisions 8 and 11 (`field_map.json` holds only the built-ins and the dependencies mapping; formats are ADF formats declared in `config.json`).
  - Strike the wiki-markup risk (ADF removed it).
  - Add the Phase 10b and Phase 11 verified and unverified items to Known limits, and note DROP as the team-managed sandbox (TRASH is the company-managed one).
  - ~~Renumber the decisions in order~~ **Changed:** not renumbered; reordered physically with numbers kept (see above).
  - Also fold in the Phase 11 parenthetical already added to decision 4 (link checks, per-project parent check, deleted-in-Jira).
- **The Mise spec's link type table lists "Depends", which does not exist on this site** (live types: Blocks, Cloners, Duplicate, Relates). Either remove it from the spec or add the type in Jira. The app already refuses it before any write: the Story gate checks every dependency's link type against `GET /issueLinkType` for the whole set, so a set with a "Depends" dependency creates nothing (tests in `tests/test_story_flow.py` and `tests/test_app_stories.py`).
- **Link direction** (Phase 11 finding): decided; the fix is in the payload (`story_flow.link_body`), the Mise spec's meaning is unchanged. Re-check the swap live for a type other than Blocks when convenient.
- **A link a person removes in Jira is not noticed** while the database says "created", and the app has no action to create it again (it only creates links that are queued). Not built; found in the Phase 11 re-check, where the one row was re-queued by hand in a throwaway database (test only). Related to "Deleted in Jira" for issues: a later phase could check created links against Jira and offer an explicit, confirmed "create this link again".
- **Deleted-in-Jira gaps in the pages (not built):** Edit mode now shows "registered here, no longer in Jira" (naming both keys) for an issue this app made that Jira no longer has, but with **no "forget this mapping" button**; and the Stories list does **not flag a deleted Story** (a registered Story that Jira no longer has shows as "created as KEY" until something reads it, such as a fix-up, the parent gate or Edit mode's read). A later phase could check registered issues against Jira and offer the button where the message appears. In the Phase 11 live test the `/api/forget` route is called directly.
- **Epic description line breaks.** The Epic text is wrapped at about 100 columns in the source file, and in Jira each source newline shows as a line break, so descriptions look ragged in a wide pane. **Checked read-only on DROP-18's stored description:** it has 4 paragraphs, 12 text nodes and **8 `hardBreak` nodes**: the first paragraph is 2 source lines joined by one `hardBreak`, the second is 8 source lines joined by 7, and the others are single lines. So each source newline inside a paragraph becomes a `hardBreak` (the `text` format's documented rule: a blank line starts a paragraph, a newline is a line break). Options: (a) change the Epic Generation prompt so each paragraph is one line; (b) reflow in the converter (`jwi/core/adf.py`), joining single newlines inside a paragraph while leaving intentional breaks alone (list items, indented lines), with tests, so existing text is not changed without a decision. Not built.
- **Reset local state before any real site.** The real `workitems.db` now maps all 20 Epics to DROP keys (DROP-10 to DROP-29), and the exported files in `output/` may carry those keys. Before the tool is pointed at a real site, use a fresh database (or forget those mappings with the confirmed "forget this mapping" action, one by one) and move the old exports aside. Add this as a documented step in the setup guide. Not built.
- **"Unsaved changes" label on TRASH-2 (unresolved; likely Jira editor behaviour).** In the Jira browser view of the company-managed project, the Epic TRASH-2 shows an "Unsaved changes" label on its description, and the Story TRASH-3 does not. Checked read-only (GET only): DROP-4 no longer exists (it returns 404), so the stored ADF of TRASH-2's description was compared with the ADF the app sent, and they are **exactly equal**. TRASH-2's Created and Updated times differ by 79 milliseconds (21:19:03.793 and 21:19:03.872), which is Jira's own update right after the create, not an edit by the app (the app made one write to it). The app changed nothing after creating it, and the stored content is what was sent, so this is noted as Jira editor behaviour for a description saved this way. Unresolved: to be confirmed only if it is seen on another Epic.
- **Stale server indicator (optional).** Show the server start time on the Self-check page, so an old process is easy to spot. Not built.
- **Task and Bug are created by people and are not managed by this tool.** The app creates and edits only Epics and Stories. Record this so Task and Bug are not added to `config.json`, the Field check, the Setup checklist, the guides, the tests or any flow later.
- **Real-site run status: not ready.** Change this line to `Real-site run status: ready` only when the real-site run is declared ready; `tests/test_app_help.py` then fails if the setup guide (or the security notes) still holds the marker "(to be filled in)" (today: the DROP Access-setting facts in checklist step 3).
- **Real-site first-run checklist** (for the README and the setup guide), in this order:
  1. The writer service account exists on the real site, with an API token whose scopes include `read:jira-work`, `write:jira-work` and `read:project:jira` (and optionally `read:jira-user`). `write:attachment:jira` is optional and unused today (reserved for the attachment feature below); use only the scopes the app uses unless that feature is being built.
  2. The writer is allowed to create and edit in the target team-managed space: check what the writer can do there. On DROP the space's Access setting is "Everyone's an admin" and the writer is not listed in the space's People (a service account cannot be added from the People page); it works because of that site-wide access. **Do not copy this to a real space.** The Access options are Everyone's an admin, Private, Limited and Open; Limited and Private need the writer to be added, which may not be possible for a service account, and Open looks like the least privilege that works, but this is untested. Check with the Field check and one test Epic.
  3. The seven custom fields are added to the Epic and Story layouts as the team-managed guide describes (both issue types, each saved).
  4. Run the Field check and the Self-check.
  5. Use a `config.json` that lists **only** the target project, so no write can land in another one.
- **Back up `workitems.db` before each real session** (a documented step in the README and the setup guide). It is the only record of the key map, and Story adoption is not built, so a lost database cannot be recovered by matching what is already in Jira.
- **External review** is a gate after the hardening, the security notes and the **ADR refresh**, and before any real site (arranged by the project owner). **The review package is the security notes (`docs/security-notes.md`), the refreshed ADR, the setup guide (`docs/support/SETUP-service-accounts.md`) and the README.**
- **Order of work (chosen by the project owner, revised):**
  1. Hardening: the write-route protection first, then an audit of the bind address, YAML loading, logs and trace contents, dependencies and the batch file. *(done)*
  2. Reset local state before any real site; the final `.gitignore` and whole-suite pass; the first-run checklist, the backup step and the external review gate. *(done)*
  3. `docs/security-notes.md`. *(drafted; corrections of the project owner applied)*
  4. **The ADR refresh (#10)**, before the review. *(done; awaiting the owner's review)*
  5. **The README.** *(done; awaiting commit)* It comes before the review so the reviewer reads it first.
  6. External review (package: the security notes, the refreshed ADR, the setup guide and the README).
  7. Epic description line breaks, decided before the real run.
  8. The app-side Mise spec items, before the first real Story run.
  9. Later: capture the port once at startup (the Host check reads `PORT` on every request while the server keeps listening on the port it started with, so editing `PORT` while the app runs makes every request fail the Host check; the README already says to restart after changing it), route `/api/send` through the Jira client (it uses a direct `requests.put` today, so the client's retry rules do not apply; decision 1), the other three link types, a link removed by a person, the forget button and Stories-list flag, the "Unsaved changes" label, the stale-server indicator, and the attachment feature if it goes ahead.
- **Write-route protection (built, Phase 12 step 1).** The app is only for the browser tab it serves itself, on this machine:
  - **Host** (every request, pages and static files too): only `127.0.0.1` or `localhost`, with the real port (`PORT` in `.env.writer`, default 5000) or none; anything else is refused with 403. This is what stops DNS rebinding (a web page that re-points its own name at this machine): its Host is its own name, so it is refused and can never read a page that holds the token.
  - **Origin and Sec-Fetch-Site** (every request that is not a GET or HEAD): when the browser says where the request came from, it must be this app's own page (`Origin` of `http://127.0.0.1:PORT` or `http://localhost:PORT`; `Sec-Fetch-Site` of `same-origin` or `none`).
  - **Token** (every `/api/*` route, whatever the method): a per-run random token (`secrets.token_urlsafe(32)`, new on every start) sent as the header `X-JWI-Token`. The server puts it in each page's HTML as `<meta name="api-token">` (never in a static file), and `static/api.js`, loaded first on every page that calls the API, adds it to every same-origin `/api/` call. A page left open from an earlier run gets 403 with "This page is from an earlier session of the app. Reload it.", which the script shows as a banner at the top of the page. Every HTML page and static file is served with `Cache-Control: no-cache`, so a cached page cannot carry an old token.
  - **Every response** has `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`.
  - **Debug mode** cannot be on: `app.debug` is forced off at import (so `FLASK_DEBUG` does nothing), `app.run(..., debug=False, use_reloader=False)`, the server binds `127.0.0.1` only, and if debug were ever turned on (for example by `flask run --debug`) every request is refused with a message.
  - **Limits:** the token does not stop other programs on this computer: anything local can fetch a page and read it. It stops other websites open in the browser from driving the app. The app runs on Flask's development server, which is not for hosting (see the security notes input below).
  - **Route table, printed from `app.url_map`** (26 `/api` routes, 7 pages and the static route; `tests/test_app_protection.py` fails if a route is added that is neither under `/api` nor in its explicit list of GETs that change nothing, and if a route is missing from this table):

| Route | Methods | Protection | What it does |
|---|---|---|---|
| `/api/epics/adopt` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | writes the database only |
| `/api/epics/create` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (creates an Epic) and the database |
| `/api/epics/decline` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | writes the database only |
| `/api/epics/export` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | preview by default; **writes `output/*.yaml` only with `write: true`** |
| `/api/epics/list` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads the local database |
| `/api/epics/merge` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | writes the database only |
| `/api/epics/prepare` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira |
| `/api/epics/reconcile` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira |
| `/api/epics/update` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (edits earlier Epics) and the database |
| `/api/fields/check` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira; rewrites `field_ids.json` and its report |
| `/api/forget` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | writes the database only |
| `/api/generate` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira (one read for an issue this app made); builds an edit, sends nothing |
| `/api/selfcheck/admin` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira as the admin account |
| `/api/selfcheck/installation` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads local files and the database |
| `/api/selfcheck/writer` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira; rewrites `field_ids.json` |
| `/api/send` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (edits any issue key the writer may edit) |
| `/api/setup/apply` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira configuration** as the admin account (fields, contexts, screens) |
| `/api/setup/plan` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira as the admin account |
| `/api/setup/team-managed` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira |
| `/api/stories/create` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (a Story, then its ready links) and the database |
| `/api/stories/create-all` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (Stories, then links) and the database |
| `/api/stories/links` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (links) and the database |
| `/api/stories/list` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads the local database |
| `/api/stories/prepare` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira |
| `/api/stories/preview-all` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | reads Jira |
| `/api/stories/update` | POST | **guarded**: token, Host, Origin and Sec-Fetch-Site | **writes Jira** (edits earlier Stories) and the database |
| `/` | GET | Host check only (a GET that changes nothing) | a page |
| `/epics` | GET | Host check only (a GET that changes nothing) | a page |
| `/fields` | GET | Host check only (a GET that changes nothing) | a page |
| `/help/setup` | GET | Host check only (a GET that changes nothing) | a page |
| `/help/team-managed` | GET | Host check only (a GET that changes nothing) | a page |
| `/selfcheck` | GET | Host check only (a GET that changes nothing) | a page |
| `/setup` | GET | Host check only (a GET that changes nothing) | a page |
| `/static/<path:filename>` | GET | Host check only (a GET that changes nothing) | static files |

  - **Which export calls write to disk:** only `POST /api/epics/export` with `write` exactly `true` (the "Save to the output folder" button) writes, under `output/`. The call the page makes automatically after every list is the **preview** (no `write`): it returns the file contents for the page's own download buttons and writes nothing. The Epic and Story download buttons are **not** GET links: the browser builds each file from the preview's text and saves it itself (an object URL), so there is no download route. The write needs the token like every other route (tested).
  - **A stricter CSP** (for example `default-src 'self'`) looks feasible in principle: there are no inline scripts, no inline `style=` attributes or event-handler attributes, no external resources or fonts, and no `innerHTML`; the downloads use object URLs, which a `default-src 'self'` policy does not block. It has not been tried in a browser, so it is not required: it could first be sent as `Content-Security-Policy-Report-Only` while the pages are used, then enforced.
- **Browser check of the protection: checked by the project owner, passed.** The stale-tab flow shows "This page is from an earlier session of the app. Reload it." with a **Reload** button, one 403 in the log, and the page works after Reload. **Cosmetic, optional:** on the Field check page the message appears twice (the banner at the top and the page's own error line); showing it once would be tidier. Not built.
- **Dependencies are pinned** in `requirements.txt` to the exact versions that were installed and audited (Python 3.14.7): Flask 3.1.3, PyYAML 6.0.3, requests 2.34.2, python-dotenv 1.2.4, Markdown 3.11 and what they pull in. A test checks that every line is an exact pin and equals the installed version. `pip-audit` found no known vulnerabilities in these versions; **re-run the audit (`pip-audit`) whenever a version changes, and again before the real run**, because the vulnerability database moves.
- **Server stops when the window closes: checked by the project owner, passed (item #6).** Closing `start.bat`'s window with the X made the app stop answering (the page showed "Could not reach the app"), and `start.bat` then started again on port 5000 with no "address already in use" error. Ctrl+C also stops it cleanly. So **no "Stop the app" button is needed** (it is removed from the list). The setup guide now has a "Starting and stopping the app" section: press Ctrl+C or close the window, with the optional check `Get-NetTCPConnection -LocalPort 5000`.
- **Input for `docs/security-notes.md`:** the app runs on **Flask's development server, which is not for hosting**; it is meant to run on one person's computer, bound to `127.0.0.1`. `workitems.db` and any backup of it hold the **full Epic and Story text, unencrypted**, so they must stay out of Git and out of synced folders (cloud-sync folders, shared drives); the same goes for `output/` and `field_ids.json`. **The notes must say plainly what the guard stops and what it cannot stop.** It **stops** other websites open in the same browser from driving the app, and DNS rebinding (a web page that re-points its own name at this computer). It **cannot stop any program running on the machine**: a local program can fetch a page and read the token, so anything that can run code as the user can use the app (and read `.env.writer` directly).
- **Done after step 1 (for review, before the security notes):**
  - **#8 Reset local state:** written as the first step of "Before the first real run" in the setup guide (`docs/support/SETUP-service-accounts.md`, shown at `/help/setup`): with the app stopped, move `workitems.db` (and its `-journal`, `-wal` and `-shm` files), the exported files in `output/`, and `field_ids.json` with its report out of the app's folder, to a folder that is not in Git and not synced; the app creates a fresh, empty database on the next start. It says plainly that "forget this mapping" is not a reset (it is for an issue deleted in Jira, and there is no button for existing issues). The real `workitems.db` was not touched. A section "Back up `workitems.db` before each real session" says when, how, where, and how to restore.
  - **#9 Final `.gitignore` pass:** added `field_ids.json.tmp` (the transient file of the atomic cache write), `workitems.db.*`, `workitems-*.db`, `*.bak` and `backups/` (backups kept by mistake in the folder); `tests/test_gitignore.py` checks that every local file the app makes or reads is ignored, that nothing that belongs in the repository is, and that no secret-looking file in the working folder is left uncovered (git is not run: a small matcher reads the file).
  - **Real-site first-run checklist:** the seven steps (clean local state; writer account with the scopes including `read:project:jira`; the writer allowed in the space, checking its Access setting and saying we never established why it worked in DROP; the seven fields on the Epic and Story layouts; a `config.json` listing only the target project; the Field check and Self-check; a backup) are in the setup guide, with drift tests. **The README does not exist yet** (a later item); it should link to or reuse this checklist.
- **Attach source YAML to Jira issues (not built; not designed yet).** The project owner wants the source YAML of an Epic or Story attached to its Jira issue. Design points recorded so far:
  - Attachments **do not overwrite**: a second upload with the same name adds another copy, so use versioned or dated names.
  - **Deleting an old attachment** depends on delete rights, which are unverified.
  - **Anyone who can view the issue can open the attachment**, so the security notes must say so.
  - It needs a **multipart POST to `/rest/api/3/issue/{key}/attachments`** with the header `X-Atlassian-Token: no-check` (and the file in a multipart field named `file`), which the JSON-only Jira client (`jwi/access/jira_client.py`) does not do today. It also needs: a gate, a duplicate guard, snapshot handling, an entry in the route table and an entry in the security notes. Atlassian lists the project permissions Browse Projects and Create attachments for it; the token scope is untested (`write:jira-work` may already cover it; `write:attachment:jira` is the granular scope).
  - **Open question for the project owner before any design: which tickets, Epic, Story or both?**
- **Security notes (#7) drafted, then corrected by the project owner's review (done):** the admin-credential wording is accurate everywhere outside the ADR (the accounts guide table, the `admin_client` docstring) with `tests/test_admin_credential.py` asserting that the Epic and Story flows, their routes and their helper modules never reference `admin()` or `admin_client()`; writer rights are separated (no site-level admin scopes, seen in Phase 10b; effectively a space administrator in DROP through its Access setting, seen in Phase 12); deleting is **unverified** (not presented as a control) with Atlassian's scope list cited; `write:attachment:jira` is recorded as reserved for a planned feature and not advised away; a leaked token reaches every space the account can edit; the console log is cited from the owner's three-line excerpt; `pip-audit` 2.10.1 was re-run on 2026-10-05 at 21:17 in a throwaway virtual environment (deleted) with no known vulnerabilities; and `tests/test_security_notes.py` checks that every `[code: file]` tag names a file that exists. Final count of `[assumed]` claims: **5**.
- **Pre-real-site review** (before the tool is pointed at the target site). **Every item below is done** (Phase 12 step 1 and the security notes); where each is recorded:
  - ~~Bind to `127.0.0.1` only, and confirm it in the start script and in `app.run`.~~ **Done.** `app.run(host=HOST, ...)` with `HOST` fixed to `127.0.0.1`, and `start.bat` runs `app.py`. Recorded in "Write-route protection" above and in the security notes, sections 2 and 4 (`tests/test_app_protection.py`).
  - ~~Add a `Host` or `Origin` check, or a per-run token, on every route that writes to Jira or to disk.~~ **Done, and stronger:** Host on every request, Origin and Sec-Fetch-Site on every non-GET, and the token on every `/api` route. Recorded in "Write-route protection" above and in the security notes, section 4.
  - ~~Use `yaml.safe_load` everywhere YAML is read, and check no other loader is used.~~ **Done.** Security notes, section 6.
  - ~~Review what the logs and `jira_trace*.jsonl` contain.~~ **Done.** The app writes no log or trace file; the trace is a development option, git-ignored. Security notes, section 5; the console log was seen only as a three-line excerpt (section 10).
  - ~~Pin the dependencies in `requirements.txt` and run a dependency audit.~~ **Done.** "Dependencies are pinned" above, and the security notes, section 8 (versions and the audit result are kept there only).
  - ~~Confirm the batch file really stops the server.~~ **Done, checked by the project owner** ("Server stops when the window closes" above; the setup guide's "Starting and stopping the app").
  - ~~Write `docs/security-notes.md` for the reviewer.~~ **Done.** `docs/security-notes.md`, with `tests/test_security_notes.py`.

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
