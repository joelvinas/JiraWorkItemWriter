"""Small local web app: story YAML in, Jira edit-issue JSON out, optional send."""

from __future__ import annotations

import os
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from jira_payload import ISSUE_KEY_RE, StoryFileError, build_payload, load_field_map, parse_story

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # story files are small
app.json.sort_keys = False  # keep fields in the order field_map.json lists them
FIELD_MAP = load_field_map(BASE_DIR / "field_map.json")


def jira_settings() -> dict:
    """Read credentials from the environment (.env). Never sent to the browser."""
    base = os.getenv("JIRA_BASE_URL", "").strip().rstrip("/")
    user = os.getenv("JIRA_USER", "").strip()
    token = os.getenv("JIRA_API_TOKEN", "").strip()
    missing = [
        name
        for name, value in (("JIRA_BASE_URL", base), ("JIRA_USER", user), ("JIRA_API_TOKEN", token))
        if not value
    ]
    return {"base": base, "user": user, "token": token, "missing": missing}


@app.get("/")
def index():
    settings = jira_settings()
    return render_template(
        "index.html",
        base_url=settings["base"],
        missing=settings["missing"],
        description_format=FIELD_MAP["fields"]["description"]["format"],
    )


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

    settings = jira_settings()
    if settings["missing"]:
        return (
            jsonify(ok=False, error="Missing in .env: " + ", ".join(settings["missing"]) + "."),
            400,
        )

    url = f"{settings['base']}/rest/api/2/issue/{issue_key}"
    try:
        resp = requests.put(
            url,
            json=payload,
            auth=(settings["user"], settings["token"]),
            headers={"Accept": "application/json"},
            timeout=30,
        )
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502

    try:
        detail = resp.json() if resp.content else None
    except ValueError:
        detail = resp.text[:2000]

    return jsonify(
        ok=resp.status_code in (200, 204),
        status=resp.status_code,
        reason=resp.reason,
        detail=detail,
        browse_url=f"{settings['base']}/browse/{issue_key}",
    )


if __name__ == "__main__":
    # Bound to localhost on purpose: the app holds your Jira credentials.
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
