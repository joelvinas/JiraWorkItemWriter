"""Small local web app: story YAML in, Jira edit-issue JSON out, optional send."""

from __future__ import annotations

import json
from pathlib import Path

import requests
from flask import Flask, jsonify, render_template, request

from field_discovery import discover, load_cache, write_cache
from jira_client import JiraClient, JiraError
from jira_payload import ISSUE_KEY_RE, StoryFileError, build_payload, load_field_map, parse_story
from settings import Settings, SettingsError

BASE_DIR = Path(__file__).resolve().parent
# Credentials come from .env.writer (see settings.py). Tests replace this object.
settings = Settings(BASE_DIR)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # story files are small
app.json.sort_keys = False  # keep fields in the order field_map.json lists them
FIELD_MAP = load_field_map(BASE_DIR / "field_map.json")


@app.get("/")
def index():
    status = settings.status()
    return render_template(
        "index.html",
        site=settings.site(),
        writer_error=status["writer_error"],
        description_format=FIELD_MAP["fields"]["description"]["format"],
    )


@app.get("/fields")
def fields_page():
    return render_template("fields.html", writer_error=settings.status()["writer_error"])


@app.get("/api/fields/report")
def fields_report():
    """The last field check on disk, so the page can show it without calling Jira."""
    path = settings.field_ids_path.with_suffix(".report.json")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = None
    return jsonify(report=report, cache_exists=load_cache(settings.field_ids_path) is not None)


@app.post("/api/fields/rebuild")
def fields_rebuild():
    """Rebuild field_ids.json with read-only GET calls, as the writer. Nothing in Jira changes."""
    try:
        config = settings.config()
        client = JiraClient(settings.writer(), gateway=settings.gateway)
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    try:
        with client:
            result = discover(client, config)
    except JiraError as exc:
        return jsonify(ok=False, error=f"Jira refused the request: {exc}"), 502
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502
    written = write_cache(result, settings.field_ids_path)
    return jsonify(ok=True, result=result, cache_written=written)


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
        story = parse_story(text)
        result = build_payload(
            story,
            FIELD_MAP,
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
