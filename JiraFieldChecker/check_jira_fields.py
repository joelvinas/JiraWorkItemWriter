#!/usr/bin/env python3
"""
Verify (and optionally create) the custom fields described in config.json for
company-managed Jira Cloud projects, then write their IDs to field_ids.json.

POLICY: additive only
  * This tool never removes or hides anything. It does not delete fields, contexts or screen
    placements, and it does not narrow existing contexts. If a human made a field visible on
    more issue types than config.json lists, that is reported as information only.
  * Where a field is actually VISIBLE is also controlled by Jira's field schemes ("Available on" in a
    space's Fields settings) and by screens. This tool reads contexts and screens and judges readiness
    by create metadata; it does not read or change field schemes. The "field context also covers"
    lines in the report describe contexts only.
  * Anything it adds is scoped to the issue types config.json lists for that field: a new
    context covers only those issue types, and screen additions go only on screens used by
    those issue types. Screens are often shared between issue types; whether the field then
    shows on another issue type is decided by the field's context, which this tool never widens.

WHAT "OK" MEANS
  A field is OK for a project + issue type when Jira's create metadata
  (GET /issue/createmeta/{project}/issuetypes/{id}) lists it, i.e. creating an issue with
  that field will be accepted for the API user running this tool. Contexts and screens are
  read (with Administer Jira) to explain failures and to propose fixes.

CHANGES (each needs approval)
  --yes           approves creating fields and field contexts
  --yes-screens   approves adding fields to screens (separate, because screens can be shared)
  --check-only    never changes Jira, never prompts

Auth comes from .env, in one of two forms:
  * Atlassian service account (OAuth 2.0 client credentials):
        JIRA_BASE_URL, JIRA_CLIENT_ID, JIRA_CLIENT_SECRET   (JIRA_CLOUD_ID optional)
    Calls go through https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3 with a bearer
    token that is fetched automatically (valid 60 minutes; refreshed on demand).
  * Email + API token (basic auth): JIRA_EMAIL, JIRA_API_TOKEN, plus
      - JIRA_CLOUD_ID  -> calls go through the api.atlassian.com gateway. REQUIRED for scoped API
                          tokens (including service-account tokens), which do not work on the site URL.
      - JIRA_BASE_URL  -> (when no cloud ID is set) calls go to the site URL; classic personal tokens only.
If both OAuth and API-token settings are present, OAuth is used.
Outputs: field_ids.json (only written when every check passes, replaced atomically) and
field_ids.report.json (always written, full detail).
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

CF = "com.atlassian.jira.plugin.system.customfieldtypes"
TEXTFIELD = f"{CF}:textfield"
TEXTAREA = f"{CF}:textarea"
# Searcher required when creating a field; override per field with "searcher" in config.json.
DEFAULT_SEARCHERS = {TEXTFIELD: f"{CF}:textsearcher", TEXTAREA: f"{CF}:textsearcher"}
PURPOSES = ("create", "edit", "view")
# Required on create but supplied by the writer / Jira itself, so not worth listing.
AUTO_FIELDS = {"summary", "issuetype", "project", "reporter"}
TOKEN_URL = "https://auth.atlassian.com/oauth/token"
GATEWAY = "https://api.atlassian.com/ex/jira"


# --------------------------------------------------------------------------- client
class JiraError(Exception):
    def __init__(self, method, path, resp):
        self.status = resp.status_code
        try:
            body = resp.json()
            if isinstance(body, dict):
                parts = list(body.get("errorMessages", [])) + [
                    f"{k}: {v}" for k, v in body.get("errors", {}).items()]
                if body.get("message"):  # api.atlassian.com gateway style
                    parts.append(str(body["message"]))
                detail = "; ".join(parts)
            else:
                detail = str(body)[:200]
        except ValueError:
            detail = resp.text[:200]
        self.detail = detail
        super().__init__(f"{method} {path} -> {resp.status_code} {detail}")


def auth_mode():
    """'oauth' (service account) or 'basic' (personal account); exits with help if incomplete."""
    env = os.environ
    if env.get("JIRA_CLIENT_ID") or env.get("JIRA_CLIENT_SECRET"):
        missing = [v for v in ("JIRA_CLIENT_ID", "JIRA_CLIENT_SECRET") if not env.get(v)]
        if missing:
            sys.exit(f"Service-account auth needs both client ID and secret; missing: {', '.join(missing)}")
        if not env.get("JIRA_CLOUD_ID") and not env.get("JIRA_BASE_URL"):
            sys.exit("Set JIRA_BASE_URL (so the cloud ID can be looked up) or JIRA_CLOUD_ID in .env")
        return "oauth"
    needed = ["JIRA_EMAIL", "JIRA_API_TOKEN"] + ([] if env.get("JIRA_CLOUD_ID") else ["JIRA_BASE_URL"])
    missing = [v for v in needed if not env.get(v)]
    if missing:
        sys.exit(f"Missing from .env: {', '.join(missing)}\n"
                 "Use JIRA_EMAIL + JIRA_API_TOKEN (+ JIRA_CLOUD_ID for scoped/service-account tokens, "
                 "or JIRA_BASE_URL for a classic token), or JIRA_CLIENT_ID + JIRA_CLIENT_SECRET for OAuth.")
    return "basic"


class Jira:
    def __init__(self, trace_path=None):
        self.mode = auth_mode()
        self.session = requests.Session()
        self.session.headers["Accept"] = "application/json"
        self.trace = open(trace_path, "a", encoding="utf-8") if trace_path else None
        self.denied = {}  # (method, path pattern) -> 'status message' for calls refused with 401/403
        site = os.environ.get("JIRA_BASE_URL", "").rstrip("/")
        if self.mode == "oauth":
            self.token, self.token_expiry = None, 0.0
            self._fetch_token()
            cloud_id = os.environ.get("JIRA_CLOUD_ID") or self._lookup_cloud_id(site)
            self.base = f"{GATEWAY}/{cloud_id}/rest/api/3"
        else:
            self.session.auth = (os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"])
            cloud_id = os.environ.get("JIRA_CLOUD_ID")
            self.base = f"{GATEWAY}/{cloud_id}/rest/api/3" if cloud_id else site + "/rest/api/3"
        self.via_gateway = self.base.startswith(GATEWAY)

    def _fetch_token(self):
        r = requests.post(TOKEN_URL, data={
            "grant_type": "client_credentials",
            "client_id": os.environ["JIRA_CLIENT_ID"],
            "client_secret": os.environ["JIRA_CLIENT_SECRET"],
        }, timeout=30)
        if not r.ok:
            sys.exit(f"Could not get an access token from Atlassian ({r.status_code}): {r.text[:300]}\n"
                     "Check JIRA_CLIENT_ID / JIRA_CLIENT_SECRET (the service account's OAuth 2.0 credential).")
        data = r.json()
        self.token = data["access_token"]
        self.token_expiry = time.time() + int(data.get("expires_in", 3600)) - 120
        if self.trace:  # log the granted scopes, never the token or secret
            self.trace.write(json.dumps({"event": "token", "scope": data.get("scope"),
                                         "expires_in": data.get("expires_in")}) + "\n")
            self.trace.flush()

    def _lookup_cloud_id(self, site):
        for headers in ({}, {"Authorization": f"Bearer {self.token}"}):
            try:
                r = requests.get(f"{site}/_edge/tenant_info", headers=headers, timeout=30)
                if r.ok and r.json().get("cloudId"):
                    return r.json()["cloudId"]
            except (requests.RequestException, ValueError):
                pass
        sys.exit(f"Could not look up the cloud ID from {site}/_edge/tenant_info. "
                 "Set JIRA_CLOUD_ID in .env instead.")

    def _auth_headers(self):
        if self.mode != "oauth":
            return {}
        if time.time() >= self.token_expiry:
            self._fetch_token()
        return {"Authorization": f"Bearer {self.token}"}

    def _log(self, method, path, kw, resp):
        if not self.trace:
            return
        try:
            body = resp.json() if resp.content else None
        except ValueError:
            body = resp.text[:500]
        self.trace.write(json.dumps({"method": method, "path": path, "params": kw.get("params"),
                                     "body": kw.get("json"), "status": resp.status_code,
                                     "response": body}) + "\n")
        self.trace.flush()  # credentials are never logged

    def _request(self, method, path, **kw):
        refreshed = False
        for attempt in range(4):
            r = self.session.request(method, self.base + path, headers=self._auth_headers(),
                                     timeout=30, **kw)
            self._log(method, path, kw, r)
            if r.status_code == 401 and self.mode == "oauth" and not refreshed:
                refreshed, self.token_expiry = True, 0.0  # token may have expired: fetch a new one, retry once
                continue
            # 429 means "not processed", so it is safe for any method; 5xx only for GET,
            # because retrying a POST after a 5xx could create a duplicate.
            retryable = r.status_code == 429 or (method == "GET" and r.status_code >= 500)
            if retryable and attempt < 3:
                try:
                    delay = float(r.headers.get("Retry-After") or 2 ** attempt)
                except ValueError:
                    delay = 2 ** attempt
                time.sleep(min(delay, 60))
                continue
            break
        if not r.ok:
            err = JiraError(method, path, r)
            if r.status_code in (401, 403):
                self.denied[(method, re.sub(r"\d+", "{n}", path))] = f"{r.status_code} {err.detail}".strip()
            raise err
        return r.json() if r.content else None

    def get(self, path, **params):
        return self._request("GET", path, params=params)

    def post(self, path, body):
        return self._request("POST", path, json=body)

    def paged(self, path, keys=("values",), **params):
        start = 0
        while True:
            data = self.get(path, startAt=start, maxResults=50, **params)
            items = next((data[k] for k in keys if k in data), [])
            yield from items
            start += len(items)
            if not items or data.get("isLast") is True:
                return
            if "isLast" not in data:
                if "total" in data and start >= data["total"]:
                    return
                if len(items) < data.get("maxResults", 50):
                    return


class Approver:
    """--check-only never changes anything; --yes / --yes-screens auto-approve; else ask."""

    def __init__(self, check_only=False, yes=False, yes_screens=False):
        self.check_only, self.yes, self.yes_screens = check_only, yes, yes_screens

    def ask(self, question, kind):  # kind: "field" | "context" | "screen"
        if self.check_only:
            return False
        if self.yes_screens if kind == "screen" else self.yes:
            print(f"{question}\n  -> yes (auto-approved)")
            return True
        if not sys.stdin.isatty():
            flag = "--yes-screens" if kind == "screen" else "--yes"
            print(f"{question}\n  -> skipped (non-interactive; use {flag})")
            return False
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def forbidden(e):
    return e.status in (401, 403)


def describe_identity(jira):
    try:
        me = jira.get("/myself")
        return f"{me.get('displayName', '?')} ({me.get('accountType', 'unknown account type')})"
    except JiraError as e:
        return f"unknown (GET /myself -> {e.status}; the credential may lack the read:jira-user scope)"


def visible_project_keys(jira):
    try:
        return sorted(p["key"] for p in jira.paged("/project/search"))
    except JiraError:
        return None


# --------------------------------------------------------------------------- config
def load_config(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))  # tolerates a Windows BOM
    catalog, problems, keys = cfg.get("fields", {}), [], {}
    for name, spec in catalog.items():
        if not spec.get("type"):
            problems.append(f"field '{name}': missing 'type' (Jira field type key)")
        elif spec["type"] not in DEFAULT_SEARCHERS and not spec.get("searcher"):
            problems.append(f"field '{name}': unknown type, add a 'searcher' key to create it")
        if not spec.get("description"):
            problems.append(f"field '{name}': missing 'description'")
        yk = spec.get("yaml_key")
        if yk is not None:
            if not isinstance(yk, str) or not yk:
                problems.append(f"field '{name}': 'yaml_key' must be a non-empty string")
            elif yk in keys:
                problems.append(f"field '{name}': yaml_key '{yk}' already used by '{keys[yk]}'")
            else:
                keys[yk] = name
    for pkey, proj in cfg.get("projects", {}).items():
        for it, names in proj.get("issue_types", {}).items():
            problems += [f"{pkey}/{it}: '{n}' is not defined under 'fields'" for n in names if n not in catalog]
    if problems:
        sys.exit("config.json problems:\n  - " + "\n  - ".join(problems))
    return cfg


# --------------------------------------------------------------------------- fields
def resolve_field(jira, name, spec, all_fields, approver):
    """Find the field by name + type, or offer to create it. Returns a status dict."""
    wanted = spec["type"]
    same_name = [f for f in all_fields if f.get("custom") and f["name"].strip().lower() == name.strip().lower()]
    typed = [f for f in same_name if f.get("schema", {}).get("custom") == wanted]
    if len(typed) == 1:
        return {"id": typed[0]["id"], "type": wanted, "status": "found"}
    if len(typed) > 1:
        return {"status": "ambiguous", "detail": [f["id"] for f in typed]}
    if same_name:
        return {"status": "type_mismatch",
                "detail": [(f["id"], f.get("schema", {}).get("custom")) for f in same_name]}

    question = (f"Field '{name}' does not exist. Create it?\n"
                f"    type:        {wanted}\n    description: {spec['description']}")
    if approver.ask(question, "field"):
        try:
            created = jira.post("/field", {
                "name": name,
                "description": spec["description"],
                "type": wanted,
                "searcherKey": spec.get("searcher") or DEFAULT_SEARCHERS[wanted],
            })
        except JiraError as e:
            return {"status": "create_failed", "detail": f"{e.status} {e.detail}"}
        return {"id": created["id"], "type": wanted, "status": "created"}
    return {"status": "missing"}


def context_covers(jira, field_id, project_id, issue_type_ids):
    """Returns ({issue_type_id: bool}, number_of_contexts), or (None, None) if not permitted."""
    try:
        contexts = list(jira.paged(f"/field/{field_id}/context"))
        project_ctx = {str(c["id"]) for c in contexts if c.get("isGlobalContext")}
        scoped = [c["id"] for c in contexts if not c.get("isGlobalContext")]
        if scoped:
            for m in jira.paged(f"/field/{field_id}/context/projectmapping", contextId=scoped):
                if str(m.get("projectId")) == str(project_id):
                    project_ctx.add(str(m["contextId"]))
        any_type = {str(c["id"]) for c in contexts if c.get("isAnyIssueType")}
        by_ctx = {}
        need = [c for c in project_ctx if c not in any_type]
        if need:
            for m in jira.paged(f"/field/{field_id}/context/issuetypemapping", contextId=need):
                by_ctx.setdefault(str(m["contextId"]), set()).add(str(m.get("issueTypeId")))
        has_any = bool(project_ctx & any_type)
        return ({t: has_any or any(t in by_ctx.get(c, ()) for c in project_ctx) for t in issue_type_ids},
                len(contexts))
    except JiraError as e:
        if forbidden(e):
            return None, None
        raise


# --------------------------------------------------------------------------- screens
def project_screens(jira, project_id, issue_type_ids):
    """{issue_type_id: {'create': screenId, 'edit': ..., 'view': ...}} or None if not permitted."""
    try:
        link = next(iter(jira.paged("/issuetypescreenscheme/project", projectId=project_id)), None)
        if not link:
            return None
        scheme_id = link["issueTypeScreenScheme"]["id"]
        mapping = {str(m["issueTypeId"]): str(m["screenSchemeId"])
                   for m in jira.paged("/issuetypescreenscheme/mapping", issueTypeScreenSchemeId=scheme_id)}
        schemes = {str(s["id"]): s["screens"]
                   for s in jira.paged("/screenscheme", id=list(set(mapping.values())))}
        out = {}
        for tid in issue_type_ids:
            screens = schemes.get(mapping.get(tid) or mapping.get("default"), {})
            out[tid] = {p: screens.get(p) or screens.get("default") for p in PURPOSES}
        return out
    except JiraError as e:
        if forbidden(e):
            return None
        raise


def screen_contents(jira, screen_id):
    tabs = jira.get(f"/screens/{screen_id}/tabs")
    ids = {f["id"] for t in tabs for f in jira.get(f"/screens/{screen_id}/tabs/{t['id']}/fields")}
    return ids, tabs


def create_meta(jira, project_key, issue_type_id):
    """{fieldId: metadata} for what Jira will accept when creating this issue type."""
    return {f["fieldId"]: f for f in jira.paged(
        f"/issue/createmeta/{project_key}/issuetypes/{issue_type_id}", keys=("fields", "values"))}


# --------------------------------------------------------------------------- project
def process_project(jira, pkey, proj, fields, approver, failures, warnings):
    try:
        project = jira.get(f"/project/{pkey}")
    except JiraError as e:
        hint = ""
        if e.status == 404:  # Jira also answers 404 when the account simply cannot see the project
            keys = visible_project_keys(jira)
            if keys is not None:
                hint = f" Projects this account can see: {', '.join(keys) if keys else 'none'}."
        failures.append(f"{pkey}: cannot read project ({e}).{hint}")
        return None
    if project.get("style") != "classic":
        failures.append(f"{pkey}: team-managed project; only company-managed projects are supported")
        return None
    pid = str(project["id"])
    project_types = jira.get("/issuetype/project", projectId=pid)
    type_by_name = {t["name"].lower(): str(t["id"]) for t in project_types}
    name_by_id = {str(t["id"]): t["name"] for t in project_types}
    all_ids = set(name_by_id)

    type_ids, wanted = {}, {}  # issue type -> id ; field name -> {issue type: id}
    for it, names in proj["issue_types"].items():
        tid = type_by_name.get(it.lower())
        if not tid:
            failures.append(f"{pkey}: issue type '{it}' is not in this project")
            continue
        type_ids[it] = tid
        for n in names:
            wanted.setdefault(n, {})[it] = tid
    resolved = {n: its for n, its in wanted.items() if "id" in fields[n]}

    # --- contexts: read; only ever ADD one (scoped to the expected issue types) when a field has none
    ctx, also = {}, {}
    for name, its in resolved.items():
        fid, expected = fields[name]["id"], set(its.values())
        covered, count = context_covers(jira, fid, pid, all_ids)
        if covered is not None and count == 0 and approver.ask(
            f"Field '{name}' ({fid}) has no contexts. Create one limited to {pkey} / {', '.join(its)}?",
            "context",
        ):
            try:
                jira.post(f"/field/{fid}/context", {"name": f"{name} ({pkey})", "projectIds": [pid],
                                                     "issueTypeIds": sorted(expected)})
                covered, count = {t: t in expected for t in all_ids}, 1
            except JiraError as e:
                failures.append(f"{pkey}: could not create a context for '{name}' ({e.status} {e.detail})")
        for it, tid in its.items():
            ctx[(name, it)] = (None if covered is None else covered[tid], count)
        if covered is not None:  # informational only: visible beyond what config lists
            also[name] = sorted(name_by_id[t] for t, v in covered.items() if v and t not in expected)

    # --- screens: read; only ever ADD, and only to screens used by the expected issue types
    screens = project_screens(jira, pid, all_ids)
    cache, present, to_add = {}, {}, {}

    def contents(sid):
        if sid not in cache:
            cache[sid] = screen_contents(jira, sid)
        return cache[sid]

    for name, its in resolved.items():
        fid = fields[name]["id"]
        for it, tid in its.items():
            row = {p: None for p in PURPOSES}
            if screens is not None:
                for p in PURPOSES:
                    sid = screens[tid][p]
                    if sid is None:
                        continue
                    row[p] = fid in contents(sid)[0]
                    if not row[p]:
                        to_add.setdefault(sid, set()).add(name)
            present[(name, it)] = row

    for sid, names in to_add.items():
        ids, tabs = contents(sid)
        if not tabs:
            continue
        label = next(iter(jira.paged("/screens", id=[sid])), {}).get("name", sid)
        others = sorted({name_by_id[t] for n in names for t in all_ids
                         if sid in screens[t].values() and t not in set(wanted[n].values())})
        note = (f"\n    This screen is also used by: {', '.join(others)}. Whether the field shows there is "
                f"decided by its context, which this tool will not change." if others else "")
        if approver.ask(f"Add {', '.join(sorted(names))} to screen '{label}' (tab '{tabs[0]['name']}')?{note}",
                        "screen"):
            try:
                for n in sorted(names):
                    jira.post(f"/screens/{sid}/tabs/{tabs[0]['id']}/fields", {"fieldId": fields[n]["id"]})
                    ids.add(fields[n]["id"])
            except JiraError as e:
                failures.append(f"{pkey}: could not add fields to screen '{label}' ({e.status} {e.detail})")
                continue
            for (n, it), row in present.items():
                for p in PURPOSES:
                    if n in names and screens[type_ids[it]][p] == sid:
                        row[p] = True

    # --- authority: create metadata, fetched AFTER any fixes so it reflects the final state
    meta = {}
    for it, tid in type_ids.items():
        try:
            meta[tid] = create_meta(jira, pkey, tid)
        except JiraError as e:
            meta[tid] = None
            failures.append(f"{pkey}/{it}: cannot read create metadata, so readiness is unverified ({e})")

    report = {"id": pid, "issue_types": {}}
    for it, tid in type_ids.items():
        m = meta[tid]
        configured_ids = {fields[n]["id"] for n in proj["issue_types"][it] if "id" in fields[n]}
        entry = {
            "id": tid,
            "parent_available": None if m is None else "parent" in m,
            "other_required_on_create": [] if m is None else sorted(
                f"{v.get('name', k)} ({k})" for k, v in m.items()
                if v.get("required") and not v.get("hasDefaultValue")
                and k not in configured_ids and k not in AUTO_FIELDS),
            "fields": {},
        }
        for name in proj["issue_types"][it]:
            f = fields[name]
            if "id" not in f:
                entry["fields"][name] = {"id": None, "ok": False, "status": f["status"]}
                continue
            c, count = ctx.get((name, it), (None, None))
            sc = present.get((name, it), {p: None for p in PURPOSES})
            creatable = None if m is None else f["id"] in m
            if creatable is False:
                reasons = []
                if c is False:
                    reasons.append("no field contexts" if count == 0
                                   else "contexts exist but none cover this project and issue type")
                if sc["create"] is False:
                    reasons.append("not on the create screen")
                if not reasons:
                    reasons.append("hidden by field configuration, or the API user lacks permission")
                failures.append(f"{pkey}/{it}: '{name}' is not creatable ({'; '.join(reasons)})")
            for p in ("edit", "view"):
                if sc[p] is False:
                    warnings.append(f"{pkey}/{it}: '{name}' is not on the {p} screen")
            entry["fields"][name] = {"id": f["id"], "ok": creatable is True, "status": f["status"],
                                     "creatable": creatable, "context": c, "screens": sc,
                                     "context_also_covers": also.get(name, [])}
        report["issue_types"][it] = entry
    return report


# --------------------------------------------------------------------------- main
def run(jira, cfg, approver):
    all_fields = jira.get("/field")
    failures, warnings, fields = [], [], {}
    referenced = list(dict.fromkeys(n for p in cfg["projects"].values()
                                    for names in p["issue_types"].values() for n in names))
    for name in referenced:
        spec = cfg["fields"][name]
        res = resolve_field(jira, name, spec, all_fields, approver)
        if "id" in res:
            res["jql"] = f"cf[{res['id'].split('_')[-1]}]"
            if spec.get("yaml_key"):
                res["yaml_key"] = spec["yaml_key"]
        else:
            failures.append(f"field '{name}': {res['status']} {res.get('detail', '')}".strip())
        fields[name] = res

    projects = {}
    for pkey, proj in cfg["projects"].items():
        rep = process_project(jira, pkey, proj, fields, approver, failures, warnings)
        if rep:
            projects[pkey] = rep

    return {"ok": not failures, "fields": {n: f for n, f in fields.items() if "id" in f},
            "projects": projects, "problems": failures, "warnings": warnings}


def write_outputs(result, output):
    """Always write the full report; write the writer-facing file only if everything passed."""
    out = Path(output)
    out.with_suffix(".report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not result["ok"]:
        return False
    ids = {
        "fields": {n: {k: v for k, v in f.items() if k in ("id", "jql", "type", "yaml_key")}
                   for n, f in result["fields"].items()},
        "projects": {pk: {"id": p["id"], "issue_types": {
            it: {"id": e["id"], "fields": {n: f["id"] for n, f in e["fields"].items()}}
            for it, e in p["issue_types"].items()}} for pk, p in result["projects"].items()},
    }
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(ids, indent=2), encoding="utf-8")
    os.replace(tmp, out)  # atomic: a reader never sees a partial file
    return True


def mark(v):
    return {True: "yes", False: "NO", None: "?"}[v]


def print_report(result):
    for pkey, proj in result["projects"].items():
        for it, e in proj["issue_types"].items():
            print(f"\n{pkey} / {it}   (parent field on create: {mark(e['parent_available'])})")
            for name, f in e["fields"].items():
                if not f["id"]:
                    print(f"  {name:<42} {f['status'].upper()}")
                    continue
                s = f["screens"]
                print(f"  {name:<42} {f['id']:<20} [{f['status']}]  create-ready: {mark(f['creatable'])}  "
                      f"context: {mark(f['context'])}  screens c/e/v: "
                      f"{mark(s['create'])}/{mark(s['edit'])}/{mark(s['view'])}")
                if f["context_also_covers"]:
                    print(f"      field context also covers (left as is): {', '.join(f['context_also_covers'])}")
            if e["other_required_on_create"]:
                print(f"  Other required fields the writer must supply: {', '.join(e['other_required_on_create'])}")
    for title, items in (("Problems", result["problems"]), ("Notes", result["warnings"])):
        if items:
            print(f"\n{title}:")
            for i in items:
                print(f"  - {i}")
    print("\nAll good." if result["ok"] else "\nSome checks failed.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--output", default="field_ids.json")
    ap.add_argument("--check-only", action="store_true", help="never prompt, never change Jira")
    ap.add_argument("--yes", action="store_true", help="approve creating fields and contexts")
    ap.add_argument("--yes-screens", action="store_true", help="approve adding fields to screens")
    ap.add_argument("--trace", metavar="FILE", help="log every request/response (JSONL; contains site data)")
    ap.add_argument("--env-file", default=".env", metavar="FILE",
                    help="credentials file (default .env); e.g. .env.admin for setup, .env.writer to verify")
    args = ap.parse_args()

    if not Path(args.env_file).is_file():
        sys.exit(f"Credentials file not found: {args.env_file}")
    load_dotenv(args.env_file, override=True)  # the file wins over variables already in the shell
    cfg = load_config(args.config)
    jira = Jira(args.trace)
    label = ("service account (OAuth client credentials)" if jira.mode == "oauth"
             else "API token via api.atlassian.com gateway" if jira.via_gateway else "API token via site URL")
    if jira.mode == "basic":
        label += f", as {os.environ['JIRA_EMAIL']}"
    print(f"Auth: {label}")
    if jira.mode == "oauth" and os.environ.get("JIRA_API_TOKEN"):
        print("Note: JIRA_API_TOKEN is also set but ignored, because JIRA_CLIENT_ID/SECRET are present.")
    print(f"Authenticated as: {describe_identity(jira)}\n")
    try:
        result = run(jira, cfg, Approver(args.check_only, args.yes, args.yes_screens))
    except JiraError as e:  # e.g. wrong token, expired token, wrong cloud ID
        sys.exit(f"\nJira rejected a request: {e}\n"
                 f"Check {args.env_file}: email, API token (not expired or revoked), cloud ID, and token scopes.")
    wrote = write_outputs(result, args.output)
    print_report(result)
    if jira.denied:
        print("\nCalls Jira refused (401/403); checks that depend on them show '?':")
        for (method, path), detail in sorted(jira.denied.items()):
            print(f"  - {method} {path}  ->  {detail}")
        print("Via api.atlassian.com, a 401 usually means the token lacks a scope for that endpoint; "
              "a 403 usually means the account lacks a Jira permission (e.g. Administer Jira).")
    report = Path(args.output).with_suffix(".report.json")
    print(f"\nWrote {report}" + (f" and {args.output}" if wrote
                                 else f"; {args.output} NOT written/updated because checks failed"))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
