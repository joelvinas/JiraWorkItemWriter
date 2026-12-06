"""Small local web app: create Epics and Stories in Jira from the generated YAML files, and edit stories."""

from __future__ import annotations

import functools
import hmac
import re
import secrets
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

import markdown
import requests
from flask import Flask, jsonify, render_template, request

from jwi.flows import export
from jwi.flows import reconcile
from jwi.fields import selfcheck
from jwi.flows.epic_flow import EpicFlow, check_gate, gone_message
from jwi.fields.field_discovery import discover, load_cache, passed_projects, team_checklist, write_cache
from jwi.fields.field_setup import apply as setup_apply
from jwi.fields.field_setup import plan as setup_plan
from jwi.access.fieldmap import FieldMapError, fields_for
from jwi.flows.intake import parse_epics, parse_story_set
from jwi.access.jira_client import JiraClient, JiraError
from jwi.access.jira_payload import (
    ISSUE_KEY_RE,
    StoryFileError,
    build_payload,
    load_field_map,
    parse_story,
)
from jwi.core.settings import Settings, SettingsError
from jwi.core.store import Store, StoreError
from jwi.flows.story_flow import StoryFlow, check_story_gate, parent_key_of

BASE_DIR = Path(__file__).resolve().parent
# Credentials come from .env.writer (see settings.py). Tests replace this object.
settings = Settings(BASE_DIR)
FIELD_MAP_PATH = BASE_DIR / "field_map.json"
GUIDE_PATH = BASE_DIR / "docs" / "support" / "SETUP-service-accounts.md"
TEAM_GUIDE_PATH = BASE_DIR / "docs" / "support" / "SETUP-team-managed-fields.md"
STORY_ISSUE_TYPE = "Story"
ACCOUNTS_GUIDE = {"file": "docs/support/SETUP-service-accounts.md",
                  "about": "How to create the two Jira service accounts and their credentials, and how to check they work."}
TEAM_GUIDE = {"file": "docs/support/SETUP-team-managed-fields.md",
              "about": "How to add the custom fields to a team-managed space, one issue type at a time, so the writer can use them."}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # story files are small
app.json.sort_keys = False  # keep fields in the order field_map.json lists them
app.config["TEMPLATES_AUTO_RELOAD"] = True  # a local tool: edits to pages show on reload, no restart
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # and the browser rechecks CSS and scripts each time


HOST = "127.0.0.1"  # the server listens here and nowhere else: it holds your Jira credentials
LOCAL_NAMES = ("127.0.0.1", "localhost")
TOKEN_HEADER = "X-JWI-Token"
STALE_PAGE = "This page is from an earlier session of the app. Reload it."  # the same words static/api.js looks for
REFUSED = "This request was refused: it did not come from this app's own page."
app.config["API_TOKEN"] = secrets.token_urlsafe(32)  # new on every start; only the app's own pages are handed it
app.debug = False  # never from FLASK_DEBUG: debug mode serves an interactive debugger and reloads the code


def _refuse(status: int, message: str):
    return jsonify(ok=False, error=message), status


@app.before_request
def protect():
    """Who may talk to this app. It is for the browser tab the app itself serves, on this machine, and nothing else.

    * Host (every request, pages too): only 127.0.0.1 or localhost, on the real port. This is what stops a web page that
      has re-pointed its own name at this machine ("DNS rebinding"): its Host is its own name, so it is refused, and it
      can never read a page that holds the token.
    * Origin and Sec-Fetch-Site (every request that is not a GET or HEAD): when the browser says where the request came
      from, it must be this app's own page.
    * Token (every /api route, any method): the per-run token the app put in its own pages, sent as X-JWI-Token. A page
      from an earlier run has an old token, so it is told to reload.
    The token does not stop other programs on this computer: anything local can fetch a page and read it.
    """
    if app.debug:
        return _refuse(500, "Debug mode is on, which is never allowed here: it would serve an interactive debugger.")
    port = settings.port()
    hosts = {n for name in LOCAL_NAMES for n in (name, f"{name}:{port}")}
    if request.host.lower() not in hosts:
        return _refuse(403, REFUSED)
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("Origin")
        if origin is not None and origin.lower() not in {f"http://{name}:{port}" for name in LOCAL_NAMES}:
            return _refuse(403, REFUSED)
        if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return _refuse(403, REFUSED)
    if request.path.startswith("/api/"):
        sent = request.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(sent.encode("utf-8"), app.config["API_TOKEN"].encode("utf-8")):
            return _refuse(403, STALE_PAGE)
    return None


@app.context_processor
def hand_out_the_token():
    """Every page gets the token in its own HTML (a meta tag), never from a static file."""
    return {"api_token": app.config["API_TOKEN"]}


@app.after_request
def safe_responses(response):
    if request.path.startswith("/static/") or response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-cache"  # a cached page could carry an old token
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"  # no other site may frame this app
    return response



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


def field_cache(project: str | None = None) -> dict:
    """The field check's field_ids.json. When it does not exist, or does not hold `project` (the check
    only keeps projects that passed), it is rebuilt by running the field check against Jira; if that
    fails the reason is given and nothing is guessed."""
    cache = load_cache(settings.field_ids_path)
    if cache is not None and (project is None or project in cache["projects"]):
        return cache
    what = "does not exist" if cache is None else f"does not hold {project}"
    try:
        result, _ = run_field_check()
    except SettingsError as exc:
        raise StoryFileError(str(exc))
    except JiraError as exc:
        raise StoryFileError(f"field_ids.json {what} and Jira could not be asked to rebuild it: {exc}")
    except requests.RequestException as exc:
        raise StoryFileError(f"field_ids.json {what} and Jira could not be reached to rebuild it ({exc.__class__.__name__}).")
    cache = load_cache(settings.field_ids_path)
    configured = project in (result.get("results") or {})
    if cache is None or (project is not None and project not in cache["projects"] and configured):
        own = (result.get("results") or {}).get(project, {}).get("problems") if project else None
        first = (own or result["problems"] or ["unknown problem"])[0]
        raise StoryFileError(
            f"The Jira field ids are unknown{f' for {project}' if project else ''} because the field check failed: {first}. "
            "Open the Field check page."
        )
    return cache


def specs_for(issue_key: str, issue_type: str) -> list:
    """Which YAML key fills which Jira field, and in what format, for this issue's project and issue type."""
    project = issue_key.rsplit("-", 1)[0]
    try:
        config = settings.config()
    except SettingsError as exc:
        raise StoryFileError(str(exc))
    cache = field_cache(project)
    try:
        return fields_for(config, cache, project, issue_type, field_map())
    except FieldMapError as exc:
        raise StoryFileError(str(exc))


@app.get("/")
def index():
    status = settings.status()
    try:
        field_map()
        map_error = ""
    except StoryFileError as exc:
        map_error = str(exc)
    try:
        projects = list(settings.config().get("projects", {}))
    except SettingsError:
        projects = []
    return render_template(
        "index.html",
        site=settings.site(),
        writer_error=status["writer_error"],
        map_error=map_error,
        projects=projects,
    )


# --------------------------------------------------------------------------- Epics
class ApiError(Exception):
    """A request the app refuses, with a message for the person and an HTTP status."""

    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.status, self.extra = status, extra


def json_errors(fn):
    """Turn every expected failure of an API route into a JSON message, never a stack trace."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return jsonify(ok=False, error=str(exc), **exc.extra), exc.status
        except (SettingsError, StoryFileError, FieldMapError) as exc:  # IntakeError is a StoryFileError
            return jsonify(ok=False, error=str(exc)), 400
        except StoreError as exc:
            return jsonify(ok=False, error=f"The work item database refused that: {exc}"), 409
        except JiraError as exc:
            return jsonify(ok=False, error=f"Jira refused the request: {exc}"), 502
        except requests.RequestException as exc:
            return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502

    return wrapper


@contextmanager
def epic_session(body):
    """Everything an Epics request needs: the parsed file, the flow (writer client, database, field map) and the config.

    The Epics file travels with every request (the browser holds it), so the server keeps no state between them.
    """
    if not isinstance(body, dict):
        raise ApiError("Send a JSON body.")
    text = body.get("yaml_text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError("Choose an Epics file first.")
    config = settings.config()
    project = str(body.get("project") or "")
    if project not in config.get("projects", {}):
        raise ApiError(f"config.json does not list the project {project!r}.")
    file = parse_epics(text)
    cache = field_cache(project)
    fmap = field_map()
    client = JiraClient(settings.writer(), gateway=settings.gateway)
    try:
        yield file, EpicFlow(client, Store(settings.database_path), config, cache, fmap, project), config
    finally:
        client.close()


@contextmanager
def story_session(body):
    """Everything a Stories request needs: the story files of one Epic (they travel with every request, like the Epics
    file), the flow (writer client, database, field map) and the config."""
    if not isinstance(body, dict):
        raise ApiError("Send a JSON body.")
    files = body.get("files")
    if (not isinstance(files, list) or not files or len(files) > 200
            or not all(isinstance(f, dict) and isinstance(f.get("text"), str) and f["text"].strip() for f in files)):
        raise ApiError("Choose one or more story files first.")
    config = settings.config()
    project = str(body.get("project") or "")
    if project not in config.get("projects", {}):
        raise ApiError(f"config.json does not list the project {project!r}.")
    sset = parse_story_set([(str(f.get("name") or f"file {n}")[:120], f["text"]) for n, f in enumerate(files, 1)])
    cache = field_cache(project)
    fmap = field_map()
    client = JiraClient(settings.writer(), gateway=settings.gateway)
    try:
        yield sset, StoryFlow(client, Store(settings.database_path), config, cache, fmap, project), config
    finally:
        client.close()


def pick_story(sset, body):
    story = next((s for s in sset.stories if s.canonical == body.get("story")), None)
    if story is None:
        raise ApiError("That Story is not in these files.")
    return story


def gate_error(gate, what: str):
    return ApiError(f"The writer cannot {what} yet: " + "; ".join(gate.reasons), 409, gate_reasons=gate.reasons,
                    parent_gone=gate.parent_gone, parent_canonical=gate.parent_canonical)


def pick_epic(file, body):
    canonical = body.get("epic")
    epic = next((e for e in file.epics if e.canonical == canonical), None)
    if epic is None:
        raise ApiError("That Epic is not in the file.")
    return epic


@app.get("/epics")
def epics_page():
    status = settings.status()
    try:
        projects = list(settings.config().get("projects", {}))
    except SettingsError:
        projects = []
    return render_template("epics.html", writer_error=status["writer_error"], config_error=status["config_error"],
                           projects=projects, site=settings.site())


@app.post("/api/epics/list")
@json_errors
def epics_list():
    """The Epics in the file with where each one stands, and what is still waiting. Reads only our own database."""
    with epic_session(request.get_json(silent=True)) as (file, flow, _):
        epics = []
        for epic in file.epics:
            state = flow.status_of(epic, file)
            epics.append({"canonical": epic.canonical, "proposed": epic.proposed, "summary": epic.summary,
                          "warnings": epic.warnings, **state})
        return jsonify(ok=True, shape=file.shape, file_warnings=file.warnings, epics=epics, waiting=flow.waiting(file))


@app.post("/api/epics/export")
@json_errors
def epics_export():
    """The Epics that exist in Jira, as files for the Mise agent. Reads only our database; `write: true` also saves them under output/."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, _):
        result = export.build(file, flow.store)
        if body.get("write") is True:
            export.write(result, settings.base_dir)
        return jsonify(ok=True, files=[asdict(f) for f in result.files],
                       combined=asdict(result.combined) if result.combined else None,
                       not_created=result.not_created, written=result.written)


@app.post("/api/epics/prepare")
@json_errors
def epics_prepare():
    """The preview for one Epic: is the writer ready to create it, and exactly what would be sent. Changes nothing."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, config):
        epic = pick_epic(file, body)
        gate = check_gate(flow.client, config, flow.project, flow.issue_type)
        prep = flow.prepare(epic, file)
        return jsonify(ok=True, gate={"ok": gate.ok, "reasons": gate.reasons}, prep=asdict(prep))


@app.post("/api/epics/create")
@json_errors
def epics_create():
    """Create one Epic, then update the earlier Epics that were waiting for it.

    The field check and the duplicate check are run again here, not trusted from the preview.
    """
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, config):
        epic = pick_epic(file, body)
        gate = check_gate(flow.client, config, flow.project, flow.issue_type)
        if not gate.ok:
            raise ApiError("The writer cannot create this Epic yet: " + "; ".join(gate.reasons), 409, gate_reasons=gate.reasons)
        result = flow.create(epic, file, allow_duplicate=body.get("allow_duplicate") is True)
        return jsonify(ok=True, result=asdict(result))


@app.post("/api/epics/update")
@json_errors
def epics_update():
    """Update Epics whose text is waiting for a key that exists now. `force` overwrites a person's edit; it is asked for per Epic."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, _):
        sources = body.get("sources")
        if sources is not None and not (isinstance(sources, list) and all(isinstance(s, str) for s in sources)):
            raise ApiError("`sources` must be a list of Epic keys.")
        fixups = flow.update_references(file, only_sources=sources, force=body.get("force") is True)
        return jsonify(ok=True, fixups=[asdict(f) for f in fixups], waiting=flow.waiting(file))


@app.post("/api/epics/reconcile")
@json_errors
def epics_reconcile():
    """Compare the Epics in the file that the database does not know with the Epics Jira already has. Changes nothing."""
    with epic_session(request.get_json(silent=True)) as (file, flow, _):
        rec = reconcile.reconcile(flow, file)
        return jsonify(ok=True, matches=[asdict(m) for m in rec.matches], unregistered=rec.unregistered)


@app.post("/api/epics/adopt")
@json_errors
def epics_adopt():
    """Register Epics Jira already has that match the file. Each is re-checked first; nothing is written to Jira."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, _):
        epics = body.get("epics")
        if not isinstance(epics, list) or not epics or not all(isinstance(e, str) for e in epics):
            raise ApiError("`epics` must be a list of Epic keys.")
        return jsonify(ok=True, results=[asdict(r) for r in reconcile.adopt_matches(flow, file, epics)])


def _issue_key(body) -> str:
    key = body.get("issue_key") if isinstance(body, dict) else None
    if not isinstance(key, str) or not ISSUE_KEY_RE.match(key):
        raise ApiError("`issue_key` must be a Jira key such as TRASH-23.")
    return key


@app.post("/api/epics/merge")
@json_errors
def epics_merge():
    """A person's decision: this Jira Epic is the file's Epic. Fields that differ are left alone from then on."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, _):
        epic = pick_epic(file, body)
        return jsonify(ok=True, result=asdict(reconcile.merge(flow, file, epic.canonical, _issue_key(body))))


@app.post("/api/epics/decline")
@json_errors
def epics_decline():
    """A person's decision: this Jira Epic is NOT the file's Epic. Permanent; `confirm` must be exactly true."""
    body = request.get_json(silent=True)
    with epic_session(body) as (file, flow, _):
        epic = pick_epic(file, body)
        result = reconcile.decline(flow, file, epic.canonical, _issue_key(body), body.get("confirm"))
        return jsonify(ok=True, result=asdict(result))


# ---------------------------------------------------------------------------------------------- Stories
@app.post("/api/stories/list")
@json_errors
def stories_list():
    """The Stories in the files with where each one stands, the links, and what is still waiting. Reads only our database."""
    with story_session(request.get_json(silent=True)) as (sset, flow, _):
        first = sset.stories[0]
        parent_key, parent_canonical = parent_key_of(first, flow.store)
        stories = [{"canonical": s.canonical, "proposed": s.proposed, "summary": s.summary, "warnings": s.warnings,
                    "dependencies": len(s.dependencies), **flow.status_of(s, sset)} for s in sset.stories]
        return jsonify(ok=True, stories=stories, warnings=sset.warnings,
                       parent={"as_written": first.parent, "jira_key": parent_key, "canonical": parent_canonical},
                       waiting=flow.waiting(sset), links=flow.link_report(sset))


@app.post("/api/stories/prepare")
@json_errors
def stories_prepare():
    """The preview for one Story: is the writer ready, and exactly what would be sent. Changes nothing."""
    body = request.get_json(silent=True)
    with story_session(body) as (sset, flow, config):
        story = pick_story(sset, body)
        gate = check_story_gate(flow.client, flow.store, config, flow.project, sset)
        # While the live gate refuses there is no preview: no body, no "ready", and no duplicate search.
        prep = flow.prepare(story, sset) if gate.ok else flow.refused(story, gate.reasons)
        return jsonify(ok=True, gate={"ok": gate.ok, "reasons": gate.reasons, "parent": gate.parent, "parent_gone": gate.parent_gone,
                                      "parent_canonical": gate.parent_canonical, "notes": gate.notes}, prep=asdict(prep))


@app.post("/api/stories/preview-all")
@json_errors
def stories_preview_all():
    """The exact request body of every Story that does not exist yet, for the confirmation of "Create all remaining". Changes nothing."""
    with story_session(request.get_json(silent=True)) as (sset, flow, config):
        gate = check_story_gate(flow.client, flow.store, config, flow.project, sset)
        remaining = [s for s in sset.stories if flow.store.issue(s.canonical) is None]
        previews = [{"story": s.canonical, "label": s.proposed, "prep": asdict(flow.prepare(s, sset))} for s in remaining] if gate.ok else []
        return jsonify(ok=True, project=flow.project, count=len(remaining), previews=previews,
                       gate={"ok": gate.ok, "reasons": gate.reasons, "parent": gate.parent, "parent_gone": gate.parent_gone,
                             "parent_canonical": gate.parent_canonical, "notes": gate.notes})


@app.post("/api/stories/create")
@json_errors
def stories_create():
    """Create one Story under its Epic, then its links and the updates of earlier Stories. The gate runs first, live."""
    body = request.get_json(silent=True)
    with story_session(body) as (sset, flow, config):
        story = pick_story(sset, body)
        gate = check_story_gate(flow.client, flow.store, config, flow.project, sset)
        if not gate.ok:
            raise gate_error(gate, "create this Story")
        result = flow.create(story, sset, allow_duplicate=body.get("allow_duplicate") is True)
        return jsonify(ok=True, result=asdict(result), links=flow.link_report(sset))


@app.post("/api/stories/create-all")
@json_errors
def stories_create_all():
    """Create every Story that does not exist yet, in order, stopping at the first problem of any kind."""
    body = request.get_json(silent=True)
    with story_session(body) as (sset, flow, config):
        gate = check_story_gate(flow.client, flow.store, config, flow.project, sset)
        if not gate.ok:
            raise gate_error(gate, "create these Stories")
        batch = flow.create_all(sset)
        return jsonify(ok=True, batch=asdict(batch), links=flow.link_report(sset), waiting=flow.waiting(sset))


@app.post("/api/stories/links")
@json_errors
def stories_links():
    """Create the queued links whose two Stories exist now. `retry_failed: true` is a person's choice to try failed ones again."""
    body = request.get_json(silent=True)
    with story_session(body) as (sset, flow, _):
        made = flow.retry_failed_links() if body.get("retry_failed") is True else flow.make_links()
        return jsonify(ok=True, made=[asdict(m) for m in made], links=flow.link_report(sset))


@app.post("/api/stories/update")
@json_errors
def stories_update():
    """Update Stories whose text is waiting for a key that exists now. `force` overwrites a person's edit; asked for per Story."""
    body = request.get_json(silent=True)
    with story_session(body) as (sset, flow, _):
        sources = body.get("sources")
        if sources is not None and not (isinstance(sources, list) and all(isinstance(s, str) for s in sources)):
            raise ApiError("`sources` must be a list of Story keys.")
        wanted = [s.canonical for s in sset.stories] if sources is None else sources
        fixups = flow.update_references(sset, only_sources=wanted, force=body.get("force") is True)
        return jsonify(ok=True, fixups=[asdict(f) for f in fixups], waiting=flow.waiting(sset))


FORGET_RE = re.compile(r"^(epic:\d+|story:\d+:\d+)$")


@app.post("/api/forget")
@json_errors
def forget_mapping():
    """A person's decision: this issue was deleted in Jira, so stop treating it as created. Changes only this app's
    database, never Jira; the snapshot history is kept. `confirm` must be exactly true."""
    body = request.get_json(silent=True)
    canonical = body.get("canonical") if isinstance(body, dict) else None
    if not isinstance(canonical, str) or not FORGET_RE.match(canonical):
        raise ApiError("`canonical` must be an Epic or Story key such as epic:3 or story:3:1.")
    if body.get("confirm") is not True:
        raise ApiError("Forgetting a mapping needs an explicit confirmation (`confirm: true`).")
    return jsonify(ok=True, result=Store(settings.database_path).unregister_issue(canonical))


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
    return jsonify(ok=True, result=result, cache_written=written, cache_projects=passed_projects(result))


def render_guide(path: Path | None = None) -> tuple[str, list[dict]]:
    """A guide as HTML plus a list of its sections. The sources are fixed, trusted files in the repo."""
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc"])
    body = md.convert((path or GUIDE_PATH).read_text(encoding="utf-8"))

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
        return render_template("help.html", missing=True, guide=ACCOUNTS_GUIDE, title="Setup guide"), 404
    return render_template("help.html", missing=False, body=body, toc=toc, guide=ACCOUNTS_GUIDE, title="Setup guide")


@app.get("/help/team-managed")
def help_team_managed():
    try:
        body, toc = render_guide(TEAM_GUIDE_PATH)
    except OSError:
        return render_template("help.html", missing=True, guide=TEAM_GUIDE, title="Team-managed guide"), 404
    return render_template("help.html", missing=False, body=body, toc=toc, guide=TEAM_GUIDE, title="Team-managed guide")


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
    """The interim admin service account, for the Setup page's plan and apply routes. (The Self-check's admin route also reads
    settings.admin(), for a read-only sign-in check.) The Epic and Story flows never use it."""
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


@app.post("/api/setup/team-managed")
def setup_team_managed():
    """The configured fields of each team-managed project and whether each is create-ready. Read-only, writer account:
    Setup never changes a team-managed project, so no admin account is needed for this."""
    try:
        config = settings.config()
        result, _ = run_field_check()
    except SettingsError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except JiraError as exc:
        return jsonify(ok=False, error=f"Jira refused the request: {exc}"), 502
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Could not reach Jira: {exc.__class__.__name__}."), 502
    return jsonify(ok=True, projects=team_checklist(result, config))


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


def registered_issue(issue_key: str):
    """The registry row for a Jira key, if this app created or adopted that issue (None otherwise, or when the database cannot be read)."""
    try:
        return Store(settings.database_path).issue_by_key(issue_key)
    except Exception:  # noqa: BLE001 - the registry only adds information; Edit mode must work without it
        return None


def not_found_note(issue_key: str) -> str:
    """What a 404 on an issue means to a person. Jira also answers 404 for an issue the account cannot see."""
    rec = registered_issue(issue_key)
    if rec:
        return gone_message(rec.proposed, rec.jira_key)
    return f"{issue_key} was not found, or is not visible to the writer account."


@app.post("/api/generate")
def generate():
    body = request.get_json(silent=True) or {}
    text = body.get("yaml_text")
    if not isinstance(text, str) or not text.strip():
        return jsonify(ok=False, error="Choose a YAML file first."), 400

    issue_key = str(body.get("issue_key", "")).strip().upper()
    if not ISSUE_KEY_RE.match(issue_key):
        return jsonify(ok=False, error="Enter an issue key such as RTFD-12."), 400
    rec = registered_issue(issue_key)
    if rec:  # an issue this app made: ask Jira (a read) whether it is still there before building an edit for it
        try:
            with JiraClient(settings.writer(), gateway=settings.gateway) as client:
                client.get(f"/issue/{issue_key}", fields="summary")
        except JiraError as exc:
            if exc.status == 404:
                return jsonify(ok=False, error=gone_message(rec.proposed, rec.jira_key), registered_gone=True, canonical=rec.canonical), 409
        except (SettingsError, requests.RequestException):
            pass  # the preview still works; the send reports what Jira says
    try:
        fmap = field_map()
        specs = specs_for(issue_key, STORY_ISSUE_TYPE)
        story = parse_story(text)
        result = build_payload(
            story,
            specs,
            fmap,
            issue_key=issue_key,
        )
    except StoryFileError as exc:
        return jsonify(ok=False, error=str(exc)), 400

    return jsonify(
        ok=True,
        issue_key=issue_key,
        endpoint=f"/rest/api/3/issue/{issue_key}",
        payload=result["payload"],
        fields=result["fields"],
        warnings=result["warnings"],
        dependencies_ignored=result["dependencies_ignored"],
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

    url = f"{creds.api_base(settings.gateway, 3)}/issue/{issue_key}"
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
        note=not_found_note(issue_key) if resp.status_code == 404 else None,
        browse_url=f"{site}/browse/{issue_key}" if site else None,
    )


if __name__ == "__main__":
    # Bound to localhost on purpose: the app holds your Jira credentials.
    app.run(host=HOST, port=settings.port(), debug=False, use_reloader=False)
