# Story to Jira

A small local web app. Upload a story YAML file (like `samples/RTFD-12_YAML.md`), and it builds the JSON body for Jira's edit-issue call. You review and edit the JSON on screen, then send it with one button or copy it into your own tooling.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # then fill in .env
python app.py
```

Open http://127.0.0.1:5000. The server only listens on localhost because it holds your credentials.

## .env

| Variable | Value |
|---|---|
| `JIRA_BASE_URL` | `https://rooting-for-data.atlassian.net` |
| `JIRA_USER` | The email address of your Atlassian account |
| `JIRA_API_TOKEN` | An API token. Jira Cloud no longer accepts account passwords for Basic Auth. |

Credentials stay on the server and are never sent to the browser. Without them the app still generates JSON; only the send button is disabled.

## How the YAML maps to Jira

`field_map.json` holds the mapping, read from the `RTFD-12.xml` export.

| YAML key | Jira field | Stored as |
|---|---|---|
| `summary` | `summary` | plain text |
| `description` | `description` | `{{ ... }}` (monospace) |
| `acceptance_criteria` | `customfield_10074` | `{noformat}` |
| `implementation_prompt` | `customfield_10075` | `{noformat}` |
| `technical_architectural_guardrails` | `customfield_10140` | `{noformat}` |
| `unit_integration_test_specifications` | `customfield_10141` | `{noformat}` |
| `dependencies` | `issuelinks` (via `update`) | one `add` entry per link |

Things worth knowing:

- **Placeholder replacement.** The YAML refers to the story as `ICE-TBD-4`. The app swaps it for the issue key you enter everywhere it appears. Other placeholders, such as a different `ICE-TBD-9`, are left alone and flagged.
- **API v2.** Version 2 accepts wiki markup strings, which is how these fields are stored. Version 3 would need Atlassian Document Format.
- **Links.** The other issue goes under `inwardIssue` when your issue is the inward end (for example "is blocked by"), and under `outwardIssue` when it is the outward end. Untick the links option when the issue already has them, or Jira may reject a duplicate.
- **Blank fields.** A key that is missing or empty in the file is left out of the request, so Jira's current value is untouched.
- **Adding a field.** Add an entry to `field_map.json` with its `customfield_` id and a format of `plain`, `noformat` or `monospace`.

## Tests

```bash
python -m unittest discover -s tests -v
```

The main test rebuilds the payload from `samples/RTFD-12_YAML.md` and compares it with the text Jira rendered in `samples/RTFD-12.xml`.
