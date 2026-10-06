# Security notes for an outside reviewer

Draft of 2026-10-05, written from the code and `docs/implementation-plan.md`. Each claim is tagged: **[code: file]** read in that file, **[live: phase]** seen against a real Jira site (sandboxes: DROP, team-managed, and TRASH, company-managed), or **[assumed: why]** not checked, with the reason. Offline tests are named where they back a code claim.

## 1. What the app is, and how it is run

A small local web app (Flask) that creates and edits Jira **Epics and Stories** from YAML files an AI agent generates, and fixes up the keys that refer to each other. It does not manage Task or Bug. [code: `app.py`]

A session: run `start.bat` (it runs `python app.py` and opens `http://127.0.0.1:5000/`), use the pages for about five minutes, then press Ctrl+C or close the window. Closing the window stopped the app, and a restart worked at once. [code: `start.bat`] [live: Phase 12, owner's check]

## 2. Trust boundaries

1. **The browser tab** the app serves: trusted only if the request came from the app's own page (section 4).
2. **The app**, a process the user runs. It holds the credentials and the local files, and listens on `127.0.0.1` only. [code: `app.py` `app.run(host=HOST, ..., debug=False, use_reloader=False)`; `tests/test_app_protection.py`]
3. **The writer credential**, a service-account token: the only thing that lets the app change Jira.
4. **Jira Cloud**, over HTTPS through `https://api.atlassian.com/ex/jira/{cloudId}/...`. TLS verification is the library default (`verify=` appears nowhere). [code: `settings.py`, `jira_client.py`]

There is no login: anyone who can run code as that user can use the app (section 9).

## 3. Credentials

| Credential | File | Read in | Used for |
|---|---|---|---|
| Writer (email, API token, cloud ID) | `.env.writer` | `settings.py` `Settings.writer()` | everything day to day |
| Admin (same shape), optional | `.env.admin` | `settings.py` `Settings.admin()` | the Setup page |

- Both files are git-ignored. [code: `.gitignore`, `tests/test_gitignore.py`]
- `Credentials` hides secrets from `repr`. The token, email and cloud ID are never in a page or JSON answer; the browser gets the account's display name and the `site` address from `config.json`. [code: `settings.py`; tests assert no secret in responses in `test_app_epics.py`, `test_app_stories.py`, `test_app_gateway.py`, `test_app_protection.py`] [live: Phases 9 to 12, no leak seen]
- **Writer scopes:** `read:jira-work`, `write:jira-work`, `read:project:jira`, optionally `read:jira-user`. It has no administrator rights: it was refused on the field-context, screen and screen-scheme endpoints. [live: Phase 10b] **The app has no code that deletes** (the Jira client has `get`, `post` and `put` only). [code: `jira_client.py`] That the account *cannot* delete was stated by the project owner and never attempted. [assumed: deleting also depends on the "Delete Issues" project permission, and `write:jira-work` is a broad scope]
- **Admin account:** `Settings.admin()` is called by `admin_client()` (Setup plan and apply) and by the Self-check's admin route (sign-in and read-only checks); the installation check only reads the file to see it is complete. Setup only adds fields, contexts and screen placements. [code: `app.py`, `selfcheck.py`, `field_setup.py`] [live: Phase 4, used once] The account is in the administrators group only while Setup runs, so a leaked token is inert otherwise. [assumed: Atlassian's behaviour, untested]
- `/api/send` uses the writer's token with a direct `requests.put`. [code: `app.py`]

## 4. Protection on every request

One hook, `protect()` in `app.py`, with 44 tests (`tests/test_app_protection.py`). [code]
- **Host** (all requests, pages and static files): only `127.0.0.1` or `localhost`, on the configured port or none; else 403.
- **Origin and Sec-Fetch-Site** (every request that is not GET or HEAD): if sent, they must be this app's page.
- **Token:** every `/api/*` route (26) needs the header `X-JWI-Token`, a per-run random value (`secrets.token_urlsafe(32)`) placed in each page's HTML. A page from an earlier run is told to reload. A test fails if a route is added that is neither guarded nor on a list of harmless GETs; the plan prints the route table.
- **Headers on every response:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'`; pages and static files are `no-cache`.
- **Debug** is forced off: `FLASK_DEBUG` has no effect, the reloader is off, and a debug server would refuse every request (a test runs a subprocess with `FLASK_DEBUG=1`).
- [live: Phase 12] The owner's browser check passed (stale-tab banner, 403 after a restart, works after Reload). A real-HTTP test gave 200 with the token and 403 for no token, a foreign Host, a foreign Origin and a stale token.

**It stops:** other websites open in the same browser from driving the app, and DNS rebinding (the page's Host is its own name, so it is refused and never sees a page with the token).
**It cannot stop:** any program on the computer. A local program can fetch a page, read the token, and call every route; it can also read `.env.writer` directly.

## 5. What is written to disk (the app's folder)

| File | Holds | Notes |
|---|---|---|
| `workitems.db` | which proposed key became which Jira key, pending references and links, and **snapshots of every managed field as Jira returned it: the full Epic and Story text** | unencrypted, SQLite [code: `store.py`] |
| `output/*.yaml` | exported Epics with real keys (full text) | only `POST /api/epics/export` with `write: true` [code: `export.py`] |
| `field_ids.json`, `field_ids.report.json` | field and issue-type ids per project; the check's findings | rebuilt by the Field check [code: `field_discovery.py`] |
| `config.json`, `.env.*` | project keys, field list, `site`; credentials | only read by the app [code: `settings.py`] |

The database, its backups and `output/` hold full text and must stay **out of Git and out of synced folders**; all these names are git-ignored. [code: `.gitignore`] The app writes no log or trace file: a Jira trace exists in `jira_client.py` but no code turns it on. [code] Flask prints its usual request lines (path and status, no bodies) to the console. [assumed: Werkzeug's default; not inspected during real use]

## 6. Input handling

- **YAML:** `yaml.safe_load` only (`jira_payload.load_yaml`); the one other YAML call is `yaml.dump` with a `SafeDumper` subclass, for output. No `eval`, `exec`, `pickle` or `subprocess` in the application code. [code: searched]
- **Limits:** bodies up to 2 MB; at most 200 story files per request. [code: `app.py`]
- **Validated before use:** Jira issue keys, the keys given to `/api/forget`, project names (must be in `config.json`), export file names, and the project key put into JQL (`jql_quote`). [code: `jira_payload.py`, `app.py`, `export.py`, `epic_flow.py`]
- **Text to Jira:** it becomes ADF JSON in `adf.py`. ADF text nodes are literal, so nothing in the YAML is read as markup, except in the one field format that turns Markdown pipe tables, `` `code` `` and `**bold**` into table, code and bold nodes. [code: `adf.py`] [live: Phases 8, 10b; stored ADF identical to what was sent]
- **Text to the browser:** Jinja autoescape; the scripts use `textContent`, never `innerHTML`. The only `|safe` renders the app's own two guide files. [code: searched]

## 7. Writes to Jira

Writing routes (full table in the plan): Epics `create`, `update`; Stories `create`, `create-all`, `links`, `update`; Edit mode's `send` (a PUT to any issue key the writer may edit); Setup's `apply` (admin account). [code: `app.py`]
- **Gate before each create:** a live check of project, issue type, fields, `parent` and link types (`check_gate`, `check_story_gate`); a Story's parent is read before the duplicate search; pages ask for confirmation; "create all" stops at the first problem. [code: `epic_flow.py`, `story_flow.py`] [live: Phases 9b to 11]
- **No automatic retry of a create:** the client retries only HTTP 429 (any method) and 5xx for GET. A failed or unclear create is reported ("may have been created") and the next attempt's duplicate check finds it. [code: `jira_client.py`; offline tests] [assumed: a 429 means "not processed", per Atlassian; never seen on a POST]
- **Duplicate checks:** an Epic with the same summary in the project; a Story with the same summary under the same parent. Creating anyway needs `allow_duplicate: true`. [code] [live: Phases 9, 11; a stopped re-run made no write]
- **Overwrite guard:** before a fix-up edit, the fields about to change are compared with the last snapshot the app wrote; a difference stops it. [code: `snapshots.py`] [live: Phase 9; a person's edit blocked an update]
- **Edit mode (`/api/send`) has no gate and no overwrite guard**: it sends the reviewed JSON for the key given (pattern-checked) after a confirmation. [code: `app.py`]
- A link is made once (existing links are read first); its direction was confirmed in the browser. [live: Phase 11, Blocks only]

## 8. Dependencies and runtime

Exact pins for 15 packages in `requirements.txt` (Flask 3.1.3, Werkzeug 3.1.9, Jinja2 3.1.6, PyYAML 6.0.3, requests 2.34.2, python-dotenv 1.2.4, Markdown 3.11 and their requirements), Python 3.14.7; a test checks the pins equal what the tests run against. `pip-audit` on 2026-10-05, on the installed packages and on a fresh install of the pins: **no known vulnerabilities**. The audit tool's version was not recorded. **Re-run the audit when a version changes and before the real run.** [code: `requirements.txt`] [live: Phase 12]

**The app runs on Flask's development server, which is not for hosting.** It must not be exposed beyond `127.0.0.1`.

## 9. Known limits and accepted risks

1. Any local program can use the app; there is no user login.
2. Plain HTTP on `127.0.0.1`, no TLS.
3. `workitems.db`, its backups and `output/` are unencrypted full text; `.env.*` are plain files.
4. `/api/send` can edit any issue the writer may edit; the protection is the token and a confirmation, not a gate.
5. Jira's error text is shown to the user as received.
6. The Content-Security-Policy is `frame-ancestors` only; a stricter one looks feasible but is untried.
7. The database is the only key map; Story adoption is not built, so it is backed up by hand.
8. A link removed, or an issue deleted, in Jira is noticed only where the app reads it (see the plan).

## 10. What I could not verify

- That the writer **cannot delete** issues (never attempted), and its project permissions in the real space.
- **Why the writer can create and edit in DROP**, and what the space's Access setting holds (a marked placeholder remains in the setup guide).
- File permissions on `.env.*`, `workitems.db` and `output/` on the user's computer.
- What the console shows during real use, and that nothing sensitive is in it.
- A stricter Content-Security-Policy in a browser; other browsers; the Origin and Sec-Fetch-Site checks beyond synthetic requests and one browser.
- Restoring a backup of `workitems.db` (steps written, never run), and two app copies on one database.
- Behaviour under hostile input or load: no fuzzing or penetration test; large inputs only up to the 2 MB limit.
- Atlassian's side: 429 on a POST, and that an admin token is inert outside the administrators group.
- `pip-audit` finds known vulnerabilities only; no supply-chain or licence check.
- Anything on a **real company site**: only the DROP and TRASH sandboxes were used.
