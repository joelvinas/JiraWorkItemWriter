"""Small local web app: story YAML in, Jira edit-issue JSON out, optional send."""

from __future__ import annotations

import re
from pathlib import Path

import markdown
import requests
from flask import Flask, jsonify, render_template, request

import selfcheck
from field_discovery import discover, ids_for, load_cache, write_cache
from field_setup import apply as setup_apply
from field_setup import plan as setup_plan
from jira_client import JiraClient, JiraError
from jira_payload import (
    ISSUE_KEY_RE,
    StoryFileError,
    build_payload,
    load_field_map,
    parse_story,
    resolve_field_ids,
)
from settings import Settings, SettingsError

BASE_DIR = Path(__file__).resolve().parent
# Credentials come from .env.writer (see settings.py). Tests replace this object.
settings = Settings(BASE_DIR)
FIELD_MAP_PATH = BASE_DIR / "field_map.json"
GUIDE_PATH = BASE_DIR / "docs" / "support" / "SETUP-service-accounts.md"
STORY_ISSUE_TYPE = "Story"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # story files are small
app.json.sort_keys = False  # keep fields in the order field_map.json lists them


def field_map() -> dict:
    """field_map.json, read on use, so a missing or broken file is a readable message and not a crash."""
    try:
        return load_field_map(FIELD_MAP_PATH)
    except FileNotFoundError:
        raise StoryFileError("field_map.json is missing. Restore it from the repository (git checkout field_map.json).")
    except ValueError as exc:
        raise StoryFileError(f"field_map.json is not valid JSON: {exc}")


def run_field_check() -> tuple[dict, bool]:
    """Ask Jira which declared fields exist and are usable (GET calls only, as the writer).

    The answer always comes from Jira, never from a saved file. Refreshes field_ids.json and
    the report as a by-product. Returns (result, cache_written).
    Raises SettingsError, JiraError or requests.RequestException.
    """
    config = settings.config()
    with JiraClient(settings.writer(), gateway=settings.gateway) as client:
        result = discover(client, config)
    return result, write_cache(result, settings.field_ids_path)


def story_field_ids(issue_key: str) -> dict[str, str]:
    """{yaml_key: customfield_id} for Story fields in the key's project.

    Uses field_ids.json when it exists. When it does not, the ids are rebuilt by running the
    field check against Jira; if that fails the reason is given and nothing is guessed.
    """
    project = issue_key.rsplit("-", 1)[0]
    cache = load_cache(settings.field_ids_path)
    if cache is None:
        try:
            result, _ = run_field_check()
        except SettingsError as exc:
            raise StoryFileError(str(exc))
        except JiraError as exc:
            raise StoryFileError(f"field_ids.json does not exist and Jira could not be asked to rebuild it: {exc}")
        except requests.RequestException as exc:
            raise StoryFileError(f"field_ids.json does not exist and Jira could not be reached to rebuild it ({exc.__class__.__name__}).")
        cache = load_cache(settings.field_ids_path)
        if cache is None:
            first = result["problems"][0] if result["problems"] else "unknown problem"
            raise StoryFileError(
                f"field_ids.json does not exist and the field check failed, so the Jira field ids are unknown: {first}. "
                "Open the Field check page."
            )
    try:
        return ids_for(cache, project, STORY_ISSUE_TYPE)
    except KeyError:
        raise StoryFileError(f"{project} / {STORY_ISSUE_TYPE} is not in field_ids.json. Check that config.json lists project {project}.")


@app.get("/")
def index():
    status = settings.status()
    try:
        description_format = field_map()["fields"]["description"]["format"]
        map_error = ""
    except StoryFileError as exc:
        description_format, map_error = "monospace", str(exc)
    return render_template(
        "index.html",
        site=settings.site(),
        writer_error=status["writer_error"],
        map_error=map_error,
        description_format=description_format,
    )


@app.get("/fields")
def fields_page():
    return render_template("fields.html", writer_error=settings.status()["writer_error"])


@app.post("/api/fields/check")
def fields_check():
    """Run the field check now. Read-only for Jira; the page calls this every time it opens."""
    try:
        result, written = run_field_check()
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except JiraError as exc:
        return jsonify(ok=False, error=f"Jira refused the request: {exc}"), 502
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502
    return jsonify(ok=True, result=result, cache_written=written)


def render_guide() -> tuple[str, list[dict]]:
    """The setup guide as HTML plus a list of its sections. The source is the one fixed, trusted file in the repo."""
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc"])
    body = md.convert(GUIDE_PATH.read_text(encoding="utf-8"))

    def sections(tokens):
        for token in tokens:
            if token["level"] == 2:
                yield {"id": token["id"], "name": token["name"]}
            yield from sections(token.get("children", []))

    body = re.sub(r'<a href="(https?://[^"]+)"', r'<a href="\1" target="_blank" rel="noopener noreferrer"', body)
    body = body.replace("<table>", '<div class="doc-table"><table>').replace("</table>", "</table></div>")
    return body, list(sections(md.toc_tokens))


@app.get("/help/setup")
def help_setup():
    try:
        body, toc = render_guide()
    except OSError:
        return render_template("help.html", missing=True), 404
    return render_template("help.html", missing=False, body=body, toc=toc)


@app.get("/selfcheck")
def selfcheck_page():
    return render_template("selfcheck.html", admin_present=settings.status()["admin_present"])


@app.post("/api/selfcheck/installation")
def selfcheck_installation():
    checks = selfcheck.installation(settings, FIELD_MAP_PATH, GUIDE_PATH)
    return jsonify(ok=True, status=selfcheck.overall(checks), checks=checks)


@app.post("/api/selfcheck/writer")
def selfcheck_writer():
    """Can the writer sign in, and is every configured field ready for it? Read-only."""
    try:
        config = settings.config()
        creds = settings.writer()
    except SettingsError as exc:
        return jsonify(ok=True, checks=selfcheck.failure("writer-file", "Writer credentials", str(exc)))
    try:
        with JiraClient(creds, gateway=settings.gateway) as client:
            identity = client.whoami()
            result = discover(client, config)
        write_cache(result, settings.field_ids_path)  # the same by-product as the Field check
    except JiraError as exc:
        if exc.forbidden:
            return jsonify(ok=True, checks=selfcheck.refused("writer", exc))
        return jsonify(ok=True, checks=selfcheck.failure("writer-signin", "Writer signs in", f"Jira refused the request: {exc}"))
    except requests.RequestException as exc:
        return jsonify(ok=True, checks=selfcheck.failure("writer-signin", "Writer signs in", f"Could not reach Jira ({exc.__class__.__name__})."))
    checks = selfcheck.writer_result(identity, result)
    return jsonify(ok=True, status=selfcheck.overall(checks), checks=checks)


@app.post("/api/selfcheck/admin")
def selfcheck_admin():
    """Can the admin account sign in, is it an administrator right now, and what could Setup add? Read-only."""
    try:
        creds = settings.admin()
        config = settings.config()
    except SettingsError as exc:
        return jsonify(ok=True, checks=selfcheck.failure("admin-file", "Admin credentials", str(exc)))
    if creds is None:
        return jsonify(ok=True, checks=selfcheck.skipped_admin())
    try:
        with JiraClient(creds, gateway=settings.gateway) as client:
            identity = client.whoami()
            plan = setup_plan(client, config)
    except JiraError as exc:
        if exc.forbidden:
            return jsonify(ok=True, checks=selfcheck.refused("admin", exc))
        return jsonify(ok=True, checks=selfcheck.failure("admin-signin", "Admin signs in", f"Jira refused the request: {exc}"))
    except requests.RequestException as exc:
        return jsonify(ok=True, checks=selfcheck.failure("admin-signin", "Admin signs in", f"Could not reach Jira ({exc.__class__.__name__})."))
    checks = selfcheck.admin_result(identity, plan)
    return jsonify(ok=True, status=selfcheck.overall(checks), checks=checks)


def admin_refusal(exc: JiraError) -> str:
    """What to tell the operator when Jira refuses the admin account."""
    if exc.forbidden:
        return (
            f"Jira refused the admin account ({exc.status}). If Interim-Site-Admin is switched off or not in the "
            "Jira administrators group, switch it on for Setup (see the Setup guide), then press Read Jira again."
        )
    return f"Jira refused the request: {exc}"


def admin_client() -> JiraClient:
    """The interim admin service account. Used only by the Setup page, never by upload."""
    creds = settings.admin()
    if creds is None:
        raise SettingsError(
            "Setup needs .env.admin, the Interim-Site-Admin service account. "
            "See docs/support/SETUP-service-accounts.md."
        )
    return JiraClient(creds, gateway=settings.gateway)


@app.get("/setup")
def setup_page():
    status = settings.status()
    return render_template(
        "setup.html",
        admin_present=status["admin_present"],
        admin_error=status["admin_error"],
        config_error=status["config_error"],
    )


@app.post("/api/setup/plan")
def setup_plan_route():
    """Read Jira as the admin account (GET calls only) and list what Setup could add. Changes nothing."""
    try:
        config = settings.config()
        client = admin_client()
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    try:
        with client:
            result = setup_plan(client, config)
    except JiraError as exc:
        return jsonify(ok=False, error=admin_refusal(exc)), 502
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502
    return jsonify(ok=True, plan=result)


@app.post("/api/setup/apply")
def setup_apply_route():
    """Perform the approved items that are still needed (additive only), then check as the writer."""
    body = request.get_json(silent=True)
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, str) and 0 < len(i) <= 300 for i in ids) or len(ids) > 200:
        return jsonify(ok=False, error="Send a JSON body with an 'ids' list of the items to apply."), 400
    try:
        config = settings.config()
        client = admin_client()
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    try:
        with client:
            out = setup_apply(client, config, ids)
    except JiraError as exc:
        return jsonify(ok=False, error=admin_refusal(exc)), 502
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502
    # What the real question is: can the writer account use the fields now? (The old Test_3.)
    try:
        checked, _ = run_field_check()
        writer_check = {"ok": checked["ok"], "problems": checked["problems"]}
    except (SettingsError, JiraError, requests.RequestException) as exc:
        writer_check = {"error": str(exc) if not isinstance(exc, requests.RequestException) else exc.__class__.__name__}
    return jsonify(ok=True, results=out["results"], plan=out["plan"], writer_check=writer_check)


@app.post("/api/generate")
def generate():
    body = request.get_json(silent=True) or {}
    text = body.get("yaml_text")
    if not isinstance(text, str) or not text.strip():
        return jsonify(ok=False, error="Choose a YAML file first."), 400

    overrides = {}
    if body.get("description_plain"):
        overrides["description"] = "plain"

    try:
        fmap = field_map()
        key = str(body.get("issue_key", "")).strip().upper()
        if ISSUE_KEY_RE.match(key):  # a bad key is reported by build_payload below
            fmap = resolve_field_ids(fmap, story_field_ids(key))
        story = parse_story(text)
        result = build_payload(
            story,
            fmap,
            issue_key=str(body.get("issue_key", "")),
            placeholder=str(body.get("placeholder", "")),
            include_links=bool(body.get("include_links", True)),
            format_overrides=overrides,
        )
    except StoryFileError as exc:
        return jsonify(ok=False, error=str(exc)), 400

    issue_key = str(body.get("issue_key", "")).strip().upper()
    return jsonify(
        ok=True,
        issue_key=issue_key,
        endpoint=f"/rest/api/2/issue/{issue_key}",
        payload=result["payload"],
        fields=result["fields"],
        warnings=result["warnings"],
        placeholder=result["placeholder"],
    )


@app.post("/api/send")
def send():
    body = request.get_json(silent=True) or {}
    issue_key = str(body.get("issue_key", "")).strip().upper()
    payload = body.get("payload")

    if not ISSUE_KEY_RE.match(issue_key):
        return jsonify(ok=False, error="Enter an issue key such as RTFD-12."), 400
    if not isinstance(payload, dict) or not payload or not set(payload) <= {"fields", "update"}:
        return jsonify(ok=False, error="The request body must be JSON with a fields and/or update section."), 400

    try:
        creds = settings.writer()
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400

    url = f"{creds.api_base(settings.gateway, 2)}/issue/{issue_key}"
    try:
        resp = requests.put(
            url,
            json=payload,
            auth=creds.auth,
            headers={"Accept": "application/json"},
            timeout=30,
        )
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502

    try:
        detail = resp.json() if resp.content else None
    except ValueError:
        detail = resp.text[:2000]

    site = settings.site()
    return jsonify(
        ok=resp.status_code in (200, 204),
        status=resp.status_code,
        reason=resp.reason,
        detail=detail,
        browse_url=f"{site}/browse/{issue_key}" if site else None,
    )


if __name__ == "__main__":
    # Bound to localhost on purpose: the app holds your Jira credentials.
    app.run(host="127.0.0.1", port=settings.port(), debug=False)
