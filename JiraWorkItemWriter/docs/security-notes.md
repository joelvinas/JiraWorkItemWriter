# Security notes for an outside reviewer

Draft of 2026-10-05, written from the code and `docs/implementation-plan.md`. Each claim is tagged: **[code: file]** read in that file, **[live: phase]** seen against a real Jira site (sandboxes: DROP, team-managed, and TRASH, company-managed), or **[assumed: why]** not checked, with the reason. Offline tests are named where they back a code claim.

## 1. What the app is, and how it is run

A small local web app (Flask) that creates and edits Jira **Epics and Stories** from YAML files an AI agent generates, and fixes up the keys that refer to each other. It does not manage Task or Bug. [code: `app.py`]

A session: run `start.bat` (it runs `python app.py` and opens `http://127.0.0.1:5000/`), use the pages for about five minutes, then press Ctrl+C or close the window. Closing the window stopped the app, and a restart worked at once. [code: `start.bat`] [live: Phase 12, owner's check]

## 2. Trust boundaries

1. **The browser tab** the app serves: trusted only if the request came from the app's own page (section 4).
2. **The app**, a process the user runs. It holds the credentials and the local files, and listens on `127.0.0.1` only. [code: `app.py`, `tests/test_app_protection.py`]
3. **The writer credential**, a service-account token: the only thing that lets the app change Jira.
4. **Jira Cloud**, over HTTPS through `https://api.atlassian.com/ex/jira/{cloudId}/...`. TLS verification is the library default (`verify=` appears nowhere). [code: `jwi/core/settings.py`, `jwi/access/jira_client.py`]

There is no login: anyone who can run code as that user can use the app (section 9).

## 3. Credentials

| Credential | File | Read in | Used for |
|---|---|---|---|
| Writer (email, API token, cloud ID) | `.env.writer` | `jwi/core/settings.py` `Settings.writer()` | everything day to day |
| Admin (same shape), optional | `.env.admin` | `jwi/core/settings.py` `Settings.admin()` | the Setup page; the Self-check's admin check |

- Both files are git-ignored. [code: `.gitignore`, `tests/test_gitignore.py`]
- `Credentials` hides secrets from `repr`. The token, email and cloud ID are never in a page or JSON answer; the browser gets the account's display name and the `site` address from `config.json`. [code: `jwi/core/settings.py`, `tests/test_app_epics.py`, `tests/test_app_stories.py`, `tests/test_app_gateway.py`, `tests/test_app_protection.py` assert no secret in responses] [live: Phases 9 to 12, no leak seen]
- **Writer rights at site level:** the token has no `manage:*` scopes, and the calls that need them (field contexts, screens, screen schemes) were refused with 401 "scope does not match". [live: Phase 10b] The account is not meant to be in the Jira administrators group. [assumed: its group membership was not inspected]
- **Writer rights in DROP:** the writer works there because the space's Access setting is "Everyone's an admin", so it is effectively a space administrator there. It is not listed in the space's People. [live: Phase 12, owner's screenshot]
- **Scopes:** `read:jira-work`, `write:jira-work`, `read:project:jira`, optionally `read:jira-user`. The token also carries `write:attachment:jira`, reserved for a planned feature (attaching the source YAML of an Epic or Story to its issue); nothing uses it today. [assumed: the owner's plan] `write:jira-work` may already cover adding attachments, making that scope redundant: Atlassian's scope list describes `write:jira-work` as "Create and edit issues in Jira, post comments as the user, create worklogs, and delete issues" ([scopes](https://developer.atlassian.com/cloud/jira/platform/scopes-for-oauth-2-3LO-and-forge-apps/)), and an attachment also needs the Browse Projects and Create attachments permissions ([Atlassian](https://support.atlassian.com/jira/kb/how-to-add-an-attachment-to-a-jira-cloud-issue-using-rest-api/)). This is not advice to omit it.
- **Delete:** the app has no delete code (the Jira client has `get`, `post` and `put` only). [code: `jwi/access/jira_client.py`] Whether the writer account can delete issues is **unverified**: it was never attempted. The same scope list includes "delete issues" in the description of `write:jira-work`, and in DROP the account has admin rights through the Access setting. [assumed: deletion also depends on the "Delete Issues" project permission, which was not checked]
- **Admin account:** `Settings.admin()` is called by `admin_client()` (the Setup plan and apply routes) and by the Self-check's admin route, which signs in and makes read-only calls and changes nothing. The installation check only reads the file to see it is complete. The Epic and Story flows and routes never reference it (a test asserts this). Setup only adds fields, contexts and screen placements. [code: `app.py`, `jwi/fields/selfcheck.py`, `jwi/fields/field_setup.py`, `tests/test_admin_credential.py`] [live: Phase 4, Setup used once] The account is in the administrators group only while Setup runs, so a leaked token is inert otherwise. [assumed: Atlassian's behaviour, untested]
- `/api/send` uses the writer's token with a direct `requests.put`. [code: `app.py`]

## 4. Protection on every request

One hook, `protect()`, with 44 tests. [code: `app.py`, `tests/test_app_protection.py`]
- **Host** (all requests, pages and static files): only `127.0.0.1` or `localhost`, on the configured port or none; else 403.
- **Origin and Sec-Fetch-Site** (every request that is not GET or HEAD): if sent, they must be this app's page.
- **Token:** every `/api/*` route (26) needs the header `X-JWI-Token`, a per-run random value (`secrets.token_urlsafe(32)`) placed in each page's HTML. A page from an earlier run is told to reload. A test fails if a route is added that is neither guarded nor on a list of harmless GETs; the plan prints the route table.
- **Every response** has `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`; pages and static files are `no-cache`. **Debug** is forced off (`FLASK_DEBUG` has no effect, no reloader, and a debug server would refuse every request).
- [live: Phase 12] The owner's browser check passed (stale-tab banner, 403 after a restart, works after Reload). A real-HTTP test gave 200 with the token and 403 for no token, a foreign Host, a foreign Origin and a stale token.

**It stops:** other websites open in the same browser from driving the app, and DNS rebinding (the page's Host is its own name, so it is refused and never sees a page with the token).
**It cannot stop:** any program on the computer. A local program can fetch a page, read the token, and call every route; it can also read `.env.writer` directly.

## 5. What is written to disk (the app's folder)

| File | Holds | Notes |
|---|---|---|
| `workitems.db` | which proposed key became which Jira key, pending references and links, and **snapshots of every managed field as Jira returned it: the full Epic and Story text** | unencrypted, SQLite [code: `jwi/core/store.py`] |
| `output/*.yaml` | exported Epics with real keys (full text) | only `POST /api/epics/export` with `write: true` [code: `jwi/flows/export.py`] |
| `field_ids.json`, `field_ids.report.json` | field and issue-type ids per project; the check's findings | rebuilt by the Field check [code: `jwi/fields/field_discovery.py`] |
| `config.json`, `.env.*` | project keys, field list, `site`; credentials | only read by the app [code: `jwi/core/settings.py`] |

The database, its backups and `output/` hold full text and must stay **out of Git and out of synced folders**; all these names are git-ignored. [code: `.gitignore`] The app writes no log or trace file: a Jira trace exists in `jwi/access/jira_client.py` but no code turns it on. [code: `jwi/access/jira_client.py`, `app.py`] **The console** shows Flask's request lines: method, path and status, with no request bodies and no tokens. [live: Phase 12, a three-line excerpt of the owner's server log of 2026-10-05, for example `"POST /api/fields/check HTTP/1.1" 403 -`, `"GET /fields HTTP/1.1" 200 -`, `"POST /api/fields/check HTTP/1.1" 200 -`]

## 6. Input handling

- **YAML:** `yaml.safe_load` only (`jira_payload.load_yaml`); the one other YAML call is `yaml.dump` with a `SafeDumper` subclass, for output. No `eval`, `exec`, `pickle` or `subprocess` in the application code. [code: `jwi/access/jira_payload.py`, `jwi/flows/export.py`; searched `app.py` and `jwi/**/*.py`]
- **Limits and validation:** bodies up to 2 MB; at most 200 story files per request; Jira issue keys, `/api/forget` keys, project names (must be in `config.json`), export file names and the project key in JQL (`jql_quote`) are checked before use. [code: `app.py`, `jwi/access/jira_payload.py`, `jwi/flows/export.py`, `jwi/flows/epic_flow.py`]
- **Text to Jira:** it becomes ADF JSON in `jwi/core/adf.py`. ADF text nodes are literal, so nothing in the YAML is read as markup, except in the one field format that turns Markdown pipe tables, `` `code` `` and `**bold**` into table, code and bold nodes. [code: `jwi/core/adf.py`] [live: Phases 8, 10b; stored ADF identical to what was sent]
- **Text to the browser:** Jinja autoescape; the scripts use `textContent`, never `innerHTML`. The only `|safe` renders the app's own two guide files. [code: `templates/help.html`; searched `static/*.js`]

## 7. Writes to Jira

Writing routes (full table in the plan): Epics `create`, `update`; Stories `create`, `create-all`, `links`, `update`; Edit mode's `send` (a PUT to any issue key the writer may edit); Setup's `apply` (admin account). [code: `app.py`]
- **Gate before each create:** a live check of project, issue type, fields, `parent` and link types (`check_gate`, `check_story_gate`); a Story's parent is read before the duplicate search; pages ask for confirmation; "create all" stops at the first problem. [code: `jwi/flows/epic_flow.py`, `jwi/flows/story_flow.py`] [live: Phases 9b to 11]
- **No automatic retry of a create:** the client retries only HTTP 429 (any method) and 5xx for GET. A failed or unclear create is reported ("may have been created") and the next attempt's duplicate check finds it. [code: `jwi/access/jira_client.py`; offline tests] [assumed: a 429 means "not processed", per Atlassian; never seen on a POST]
- **Duplicate checks:** an Epic with the same summary in the project; a Story with the same summary under the same parent. Creating anyway needs `allow_duplicate: true`. [code: `jwi/flows/epic_flow.py`, `jwi/flows/story_flow.py`] [live: Phases 9, 11; a stopped re-run made no write]
- **Overwrite guard:** before a fix-up edit, the fields about to change are compared with the last snapshot the app wrote; a difference stops it. [code: `jwi/flows/snapshots.py`] [live: Phase 9; a person's edit blocked an update]
- **Edit mode (`/api/send`) has no gate and no overwrite guard**: it sends the reviewed JSON for the key given (pattern-checked) after a confirmation. [code: `app.py`]
- A link is made once (existing links are read first); its direction was confirmed in the browser. [live: Phase 11, Blocks only]

## 8. Dependencies and runtime

Exact pins for 15 packages in `requirements.txt` (Flask 3.1.3, Werkzeug 3.1.9, Jinja2 3.1.6, PyYAML 6.0.3, requests 2.34.2, python-dotenv 1.2.4, Markdown 3.11 and their requirements), Python 3.14.7; a test checks the pins equal what the tests run against. **`pip-audit` 2.10.1, run on 2026-10-05 at 21:17 local time** from a throwaway virtual environment outside the repo (Python 3.14.7, since deleted), on the project's installed packages: **no known vulnerabilities found**. **Re-run the audit when a version changes and before the real run.** [code: `requirements.txt`] [live: Phase 12]

**The app runs on Flask's development server, which is not for hosting.** It must not be exposed beyond `127.0.0.1`.

## 9. Known limits and accepted risks

1. Any local program can use the app; there is no user login.
2. Plain HTTP on `127.0.0.1`, no TLS.
3. `workitems.db`, its backups and `output/` are unencrypted full text; `.env.*` are plain files.
4. `/api/send` can edit any issue the writer may edit; the protection is the token and a confirmation, not a gate.
5. **A leaked writer token can edit, and possibly delete, issues in every space the account can edit, not only the target space.**
6. Jira's error text is shown as received. The Content-Security-Policy is `frame-ancestors` only (a stricter one is untried).
7. The database is the only key map; Story adoption is not built, so it is backed up by hand. A link removed, or an issue deleted, in Jira is noticed only where the app reads it (see the plan).

## 10. What I could not verify

- Whether the writer **can delete** issues (never attempted), and its project permissions in the real space.
- **What Access setting a real space needs for the writer is untested.** DROP works because of "Everyone's an admin"; Open, Limited and Private were not tried.
- The writer account's group membership (whether it is in any administrators group).
- File permissions on `.env.*`, `workitems.db` and `output/` on the user's computer.
- The whole console log of a long session (only a three-line excerpt was seen).
- A stricter Content-Security-Policy in a browser; other browsers; the Origin and Sec-Fetch-Site checks beyond synthetic requests and one browser.
- Restoring a backup of `workitems.db` (steps written, never run), and two app copies on one database.
- Behaviour under hostile input or load: no fuzzing or penetration test; large inputs only up to the 2 MB limit.
- Atlassian's side: 429 on a POST, whether `write:jira-work` already covers adding attachments, and that an admin token is inert outside the administrators group.
- `pip-audit` finds known vulnerabilities only; no supply-chain or licence check.
- Anything on a **real company site**: only the DROP and TRASH sandboxes were used.
