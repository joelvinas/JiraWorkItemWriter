# Jira Work Item Writer

A small local web app that creates and edits Jira Cloud **Epics and Stories** from AI-generated YAML files. You review each request, then the app sends it to Jira.

It is one stage of a larger pipeline:

1. An **Epic Generation prompt** reads an architecture document and produces an Epics file (`epics.yaml`).
2. **This app** creates the Epics in Jira, one at a time, and fixes the mentions of other Epics in their text as the real Jira keys become known.
3. The app **exports one file per Epic**. A **Mise agent** reads each one and writes one YAML file per Story.
4. **This app** creates those Stories in Jira, each under its Epic, and creates the links between them.

The Epic Generation prompt and the Mise specification are separate documents and are not part of this repository. The reasons behind the design are in the [architecture decision record](docs/adr/0001-integrate-jirafieldchecker.md).

## What it does not do

- It manages **Epics and Stories only**. Task and Bug are left to people.
- It does not **adopt existing Stories**. A Story that already exists in Jira under the same Epic with the same summary stops the create. (Existing Epics can be adopted.)
- It is **not a hosted or multi-user app**. It runs on one person's computer, listens on `127.0.0.1` only, and uses Flask's development server.
- The app contains **no code that deletes anything in Jira**. Whether the writer account could delete issues has not been tested; see [the security notes](docs/security-notes.md).

## Quick start

### Requirements

- **Windows.** The scripts are `.bat` files.
- **Python 3.14**, the version recorded at the top of `requirements.txt`.
- A **Jira Cloud** site, and permission to create the service accounts described in the setup guide.

### Steps

1. **Install.** Run `install.bat`. It creates `.venv`, creates `.env.writer` and `config.json` from their examples if they are missing, installs the pinned dependencies, and ends by **starting the app in that window**. The app has no credentials yet, so there is nothing to use. **Stop it now** (press **Ctrl+C**, or close the window) before the next steps.
2. **Create the writer service account** and its API token. The [setup guide](docs/support/SETUP-service-accounts.md) walks through it, including the cloud ID and the token scopes.
3. **Fill in `.env.writer`.** It holds three values for the writer account: `JIRA_EMAIL` (`<writer-email>`), `JIRA_API_TOKEN` and `JIRA_CLOUD_ID`. `PORT` is optional; the default is 5000.
4. **Optional: fill in `.env.admin`.** Same three variables, for a second, admin service account. It is only needed if you want the **Setup** page to create the Jira custom fields for you on a company-managed project. Everything else uses the writer account only.
5. **Edit `config.json`.** Set `site` to `https://<your-site>.atlassian.net` and replace the project key with `<project-key>`. The file also declares the custom fields the app uses. **List only the project you mean**: the app can create issues in every project listed there.
6. **Start.** Run `start.bat`. It opens your browser at the app. Start by opening **Self-check** and **Field check**. `start.bat` is the way to start the app from now on; `install.bat` is only for the first install.

   The app reads `.env.writer`, `.env.admin` and `config.json` each time it needs them, so a change to those files takes effect without a restart. The one exception is `PORT`: it is read when the app starts, so after changing it, stop the app and run `start.bat` again.
7. **Use it for a session.**
   1. **Field check** and **Self-check** confirm that Jira is reachable and the project accepts the fields.
   2. On **Epics**, choose the Epics file, review one Epic's request, and create it. Repeat. Then export one file per Epic.
   3. Give each exported Epic file to the Mise agent.
   4. On **Stories**, choose the story files of one Epic, review them, and create them.
8. **Stop.** Press **Ctrl+C** in the app's window, or close the window.

> **Read before you create.** The Field check, the Self-check, the request review and the previews only read from Jira. **Create in Jira**, **Create all remaining**, **Send to Jira** (in **Edit existing** mode) and Setup's apply buttons write. Creating goes to the project or projects listed in `config.json`.

## The pages

| Page | Address | What it is for |
|---|---|---|
| **Epics** | `/epics` | Create Epics from the Epics file, adopt Epics that already exist, export one file per Epic. |
| **Stories** | `/` | **Create** mode creates the Stories of one Epic under it and makes their links. **Edit existing** mode sends a reviewed change to one existing issue. |
| **Field check** | `/fields` | Asks Jira which of the configured fields exist and are usable for each project. Read-only. |
| **Setup** | `/setup` | Creates the missing fields on a company-managed project (needs `.env.admin`). For a team-managed project it only shows a checklist. |
| **Self-check** | `/selfcheck` | Is this installation ready, and can each account sign in? Read-only. |
| **Setup guide** | `/help/setup` | The service-account guide, shown inside the app. |
| Team-managed guide | `/help/team-managed` | How to add the fields to a team-managed space. |

## Team-managed and company-managed projects

Jira has two kinds of project, and the app handles both. On a **company-managed** project the Setup page can create the custom fields and put them on the screens. A **team-managed** project has no screens or schemes to change, so Setup never changes anything there. You add the fields to the Epic and Story layouts in the space's own layout editor, and the Setup page shows a live checklist. Each project passes or fails the Field check on its own. Follow [the team-managed guide](docs/support/SETUP-team-managed-fields.md).

## Before you use a real site

The app has been exercised only against two disposable test projects, and it is **not ready for a real site** yet. When it is, the checklist for the first real run is in [the setup guide](docs/support/SETUP-service-accounts.md#before-the-first-real-run). Follow it in order.

## Backup and reset

`workitems.db` is the only record of which proposed key became which Jira key. Back it up before each real session, and start from a clean one on a new site. The steps are in [the setup guide](docs/support/SETUP-service-accounts.md#back-up-workitemsdb-before-each-real-session).

## Troubleshooting

- **"This page is from an earlier session of the app. Reload it."** The app was restarted after the page was opened. Press **Reload**.
- **"Could not reach the app."** The app has stopped, for example because its window was closed. Run `start.bat` again, then reload the page.
- **The port is already in use.** Another program (or another copy of this app) holds the port. Close it, or set a different `PORT` in `.env.writer` and start again.
- **Pages look old or behave oddly.** An earlier copy of the app may still be running. Close the old window, then start the app again.

Other problems, such as a credentials error or a missing field, are in [the setup guide's troubleshooting table](docs/support/SETUP-service-accounts.md#troubleshooting).

## Safety

The app only answers requests that come from its own pages in your browser, so other websites open in the same browser cannot drive it, and DNS rebinding is blocked. It **cannot stop any other program running on your computer**: such a program can use the app, and can read `.env.writer` directly. There is no login. `workitems.db` holds the full Epic and Story text, **unencrypted**, so keep it and its backups out of Git and out of synced folders. The details, with what was checked and what was not, are in [the security notes](docs/security-notes.md). The decisions behind them (decisions 17 and 18) are in [the decision record](docs/adr/0001-integrate-jirafieldchecker.md).

## State of the project

Not ready for a real site. What is built, what was checked, and what remains are in [the implementation plan](docs/implementation-plan.md).

## Repository layout

| Path | What is in it |
|---|---|
| `app.py` | The web app: the pages, the routes and the local protection. |
| `jwi/access/jira_client.py`, `jwi/access/jira_payload.py`, `jwi/core/adf.py` | Talking to Jira: the client, the request bodies, and the conversion of text to Jira's document format. |
| `jwi/flows/epic_flow.py`, `jwi/flows/story_flow.py`, `jwi/flows/reconcile.py`, `jwi/flows/snapshots.py`, `jwi/flows/export.py` | The Epic and Story work: creating, key swaps, adoption, edit detection and export. |
| `jwi/fields/field_discovery.py`, `jwi/fields/field_setup.py`, `jwi/access/fieldmap.py`, `jwi/fields/selfcheck.py` | The field check, Setup and the Self-check. |
| `jwi/flows/intake.py`, `jwi/core/keys.py`, `jwi/core/settings.py`, `jwi/core/store.py` | Reading input files, key formats, settings, and the SQLite database. |
| `templates/`, `static/` | The pages and their scripts and styles. |
| `docs/` | The decision record, the plan, the security notes and the guides. |
| `samples/` | Example input files. |
| `tests/` | The test suite. |

## Running the tests

From this folder, with the virtual environment:

```
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

The suite runs offline against a fake Jira. The live checks in `tests/test_live.py` are skipped unless `RUN_LIVE` is set to `1`; they need real credentials, and the ones that write also need `RUN_LIVE_WRITE=1` and a disposable project.

## Further reading

- [Decision record](docs/adr/0001-integrate-jirafieldchecker.md)
- [Implementation plan](docs/implementation-plan.md)
- [Security notes](docs/security-notes.md)
- [Setup guide](docs/support/SETUP-service-accounts.md)
- [Team-managed fields guide](docs/support/SETUP-team-managed-fields.md)

## License

Released under the [MIT License](LICENSE).

### Third-party licenses

This project is not bundled with its dependencies. They are installed from PyPI via `requirements.txt` and remain under their own licenses (checked against the pinned versions):

| License | Packages |
|---|---|
| MIT | blinker, charset-normalizer, PyYAML, urllib3 |
| BSD-3-Clause | click, Flask, idna, itsdangerous, Jinja2, Markdown, MarkupSafe, python-dotenv, Werkzeug |
| Apache-2.0 | requests |
| MPL-2.0 | certifi |

All are compatible with distributing this project under MIT. If you redistribute the dependencies themselves (for example in a frozen executable or a container image), include their license notices; for certifi (MPL-2.0) that also means keeping its source available. Re-check this table when you change a pin in `requirements.txt`.
