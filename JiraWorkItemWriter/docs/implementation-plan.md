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
- `GET /field` on v2 and v3: 93 fields, all 7 configured fields found.
- TRASH is company-managed (`classic`), project id 10003; issue types Bug, Epic, Story, Sub-task, Task; link types Blocks, Cloners, Duplicate, Relates.
- Create metadata on v2: Epic and Story are create-ready for all configured fields, no other required fields. `parent` is available on Story and not on Epic, as expected.
- **Write chain on `/rest/api/2` works with the writer's scopes:** created an Epic (TRASH-1, issue id 10002) with its three custom fields; created two Stories under it with `parent` and a custom field; edited one with `PUT`; linked them with `POST /issueLink` (Blocks); read back summary, parent, custom field and link.
- Note for later phases: the key (`TRASH-1`) and the issue id (`10002`) differ, as the ADR assumed.
- The three issues created by the test (TRASH-1, -2, -3, titled "[phase-2 live check] ...") remain in TRASH; the writer cannot delete them.

New `jira_client.py`, ported from the Checker's `Jira` and `JiraError`.
- Constructor takes a credentials dict. Builds `https://api.atlassian.com/ex/jira/{cloudId}` + `/rest/api/N` with Basic auth. Supports the base-URL fallback only if you want classic tokens; otherwise drop it (ask in review).
- Keep: retry rules (429 any method, 5xx GET only), the `denied` map of 401/403 calls for the "Calls Jira refused" report, `paged()`, optional request tracing (trace file git-ignored; never logs credentials).
- Make the API version an argument per call (`api=2` for issue create/edit/link and `api=3` for the Checker-derived reads) so the version question in the ADR is testable.
- Replace every `sys.exit` with a typed exception. Remove `print` and `input`.

**Tests:** retry on 429, no retry of POST on 500, 401/403 recorded in `denied`, paging, error message formatting.
**Live check (spike, do this early):** with `.env.writer`, call `GET /rest/api/2/field`, `GET /rest/api/2/issue/createmeta/TRASH/issuetypes`, and one harmless read. Confirms the writer's scopes work on v2 through the gateway (the open risk in the ADR).
**Done when:** a script can list TRASH fields through the client as the writer.

## Phase 3: Field discovery (rebuild `field_ids.json` with GET)

New `field_discovery.py`, ported from `resolve_field`, `create_meta` and the read half of `process_project`. Read-only, writer credential.
- `discover(client, config)` returns `{fields: {name: {id, type, status}}, projects: {key: {id, issue_types: {name: {id, fields, parent_available, other_required_on_create}}}}, problems, warnings}`.
- Statuses as in the Checker: `found`, `missing`, `ambiguous`, `type_mismatch`. `createmeta` stays the authority for "ok".
- `write_cache(result, path)` writes `field_ids.json` atomically, only when every check passes; always writes the full report next to it.
- Contexts and screens are read only if the credential can; otherwise show `?` (the Checker's behaviour).
- Route `POST /api/fields/rebuild` and a "Field check" panel in the UI showing the same table the Checker printed.

**Tests:** each status, a missing field, `other_required_on_create`, atomic write, no cache file on failure.
**Live check:** run Rebuild against TRASH. The resulting `field_ids.json` must match your saved copy (IDs 10043 to 10049, project 10003, Epic 10000, Story 10017). This is the acceptance test you described.
**Done when:** the live rebuild reproduces the saved file exactly.

## Phase 4: Setup page (admin, additive only)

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

## Phase 5: Instructions page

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

## Phase 6: Keys, parsing and replacement

New `keys.py` and changes to `jira_payload.py`.
- One place for the patterns: `@@Epic-NN@@`, `@@Story-EE-NN@@`, plus the legacy `PROJ-Epic-NN` / `PROJ-Story-EE-NN` while old files exist.
- `parse_epics(text)` accepts an `epics:` mapping, a list of Epic mappings (the shape of `samples/proj-epic-01.yaml`), or a single bare Epic mapping. `parse_story(text)` keeps requiring `jira_fields`. Level check: reject the wrong root with a clear message.
- Validate: Epic `key` present and unique per file; Epic-level warns when `relative_complexity_note` is absent; Story `parent` present.
- `render(text, key_map)`: whole-token replacement of every known proposed key, leaving unknown ones; `unresolved(text)`: list of tokens still present. Reuse the lookaround approach already in `_replace`.
- Retire `X-TBD-n` detection and the "Placeholder to replace" field once Phase 10 lands.

**Tests:** `Epic-1` never matches inside `Epic-17`; both formats; bare vs list Epic input; wrong-level files rejected.
**Done when:** the unit tests pass for both formats and `epics.yaml` (after you update it) parses.

## Phase 7: Persistence

New `store.py` (SQLite, git-ignored file).
- `issue_map`: proposed_key (PK), jira_key, jira_id, issue_type, project, created_at, upload_id (GUID), last_pushed_text_hash.
- `pending_refs`: source_proposed_key, target_proposed_key (an Epic whose text mentions one not created yet).
- `pending_links`: link type, inward and outward proposed keys, status.
- Methods are small and transactional. No ORM.
- Hash is SHA-256 of the field text last written, used for the overwrite guard in Phase 8. The Jira-XML fingerprint from README v5 stays on the roadmap.

**Tests:** round trip, uniqueness, pending queries both directions, survives restart.
**Done when:** the Phase 8 flow can run against it.

## Phase 8: Field mapping per issue type

- Replace hardcoded IDs in `field_map.json` with YAML key to `{format}` only. IDs come from the Phase 3 cache via `yaml_key` and issue type. Add a `fields_for(issue_type)` helper.
- Epic fields: `summary`, `description`, `phase`, `document_section_reference`, `relative_complexity_note` (all pushed). Story fields: the four custom fields plus `summary`, `description`.
- Decide the Epic `description` format by testing against TRASH (the snake_case and punctuation risk). Default: `plain`. `noformat` for Story fields as today.
- Keep the old tests alive by feeding them a fixture mapping of `acceptance_criteria` etc. to `customfield_10074`... so the RTFD-12 ground-truth comparison still runs.

**Done when:** `build_payload` takes an issue type and a field-ID mapping, and the RTFD tests pass with the fixture.

## Phase 9: Epic create flow

Routes and UI.
- Level selector (Epic or Story) at the top. Epic level: upload `epics.yaml` or a bare block; review one Epic at a time in a dropdown with status (not pushed, pushed as TRASH-n, text pending).
- Gate before any push: run Phase 3 discovery results (cached, with a Refresh button); block with the reasons if a field is not creatable. Surface `other_required_on_create`.
- **Create one Epic:**
  1. Render its text with known keys, keep unresolved Epic references pending (Phase 7).
  2. Pre-check Jira for a duplicate (JQL on summary in the project) and the local map; stop and ask if found.
  3. `POST /rest/api/2/issue` with project, issue type and mapped fields. Never retried automatically.
  4. Store key and ID; mark references pointing at this Epic's proposed key as resolvable.
  5. For each earlier Epic whose text referenced it: re-render and `PUT`, after the overwrite guard (read the field from Jira, compare its hash with `last_pushed_text_hash`; if different, show it and ask).
- Show the request body before sending, as the current app does (editable JSON and a confirm dialog).

**Tests:** forward references stay pending then resolve; earlier Epic updated once; duplicate detected; guard blocks overwrite after a manual edit; a 5xx on create is not retried.
**Live check:** push two Epics in TRASH where the second is cited by the first; confirm the first Epic's text gets the second's real key.
**Done when:** that live check passes.

## Phase 10: Epic export

- After each create (and on demand), write:
  - `output/epics/TRASH-12.epic.yaml`: the bare Epic block, `key` = real Jira key, `proposed_key` = `@@Epic-03@@`, text with known keys swapped in.
  - `output/epics.resolved.yaml`: the combined `epics:` list for the archive.
- Offer both as downloads and as "write to folder". `output/` is git-ignored.
- Use PyYAML with a representer so multi-line strings are written as `|` blocks and key order is preserved (the Epic text is long and must stay readable).
- Export is allowed before all Epics exist; remaining `@@Epic-NN@@` tokens stay and a banner says which Epics are still pending.

**Tests:** round trip (export then re-ingest gives the same Epic), block scalars preserved, ordering.
**Done when:** a Mise agent can be given one exported file and see the real key.

## Phase 11: Story create flow

- Story level accepts one or many `[key]_YAML.md` files for one Epic; they are processed as a set.
- Gate: `parent` exists and is an Epic (`GET issue`, issue type name), and `parent` is available on Story create metadata.
- Create each Story with `parent` set, the custom fields, and its own key swapped where it appears in its text. Record the key map.
- Dependencies: queue each link; `POST /rest/api/2/issueLink` as soon as both ends exist. Report anything still pending at the end of the set.
- Replace the old edit-only screen with a mode inside Story level: "Create" or "Edit existing", so the current edit flow is preserved.

**Tests:** parent missing or not an Epic is refused; links created only when both ends exist; whole-set processing.
**Live check:** push two linked Stories under a TRASH Epic.
**Done when:** that live check passes.

## Phase 12: Documentation and clean-up

- Rewrite `README` to match the ADR (README v5 is provisional). Fix the disagreement table items.
- Update the Epic Generation and Mise prompts (outside this repo) per the ADR table: key format, `proposed_key`, real-key `parent`, the removed ask-the-human rule.
- Regenerate `epics.yaml` with the new key format and Epic-02's missing note.
- Final pass: remove dead code (`X-TBD-n`, the old placeholder input), confirm `.gitignore` covers every local file, run the whole test suite.

## Dependencies between phases

```
0 -> 1 -> 2 -> 3 -> 4 (then delete the Checker)
          2 -> 3 -> 5   (instructions page can start any time after 1)
1 -> 6 -> 7 -> 8 -> 9 -> 10 -> 11 -> 12
3 -> 8   (field IDs are needed to map fields)
```

Phases 4 and 5 can be built alongside 6 and 7.

## Risks to confirm early

1. Writer scopes on `/rest/api/2` create, edit and issue-link (Phase 2 live check).
2. Epic description rendering in Jira (Phase 8, decided by test).
3. Required fields on create beyond the custom ones (reported by Phase 3).
4. Whether the `parent` field is available for Story in TRASH (Phase 3 reports `parent_available`).
