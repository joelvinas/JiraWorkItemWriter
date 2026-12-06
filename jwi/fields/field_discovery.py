"""Find out, with GET calls only, which Jira fields the app can use, and cache the answer.

Ported from the retired JiraFieldChecker (its read half). Nothing here changes Jira,
so it runs on the writer credential. Setup (creating fields) is a separate module.

What "ok" means
  A field is ok for a project and issue type when Jira's create metadata
  (GET /issue/createmeta/{project}/issuetypes/{id}) lists it: creating an issue with
  that field will be accepted for the account running the check. Contexts and screens
  are read only to explain a failure; they need Administer Jira, so for the writer
  they come back as "unknown" (None) and the create metadata stays the authority.

  Team-managed projects have no screens, schemes or contexts to read, so the create metadata is
  the only authority there: a field is create-ready when it is on that issue type's layout, and
  its id is read from the create metadata of that project and issue type, nothing carried over from
  another project. Each project passes or fails on its own.

Outputs
  field_ids.json         the cache the rest of the app reads: only the projects that passed this
                         run, replaced atomically (and removed when none passed, so nothing stale
                         is left to be trusted)
  field_ids.report.json  the full detail, always written
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from jwi.access.jira_client import JiraClient, JiraError

CLASSIC, NEXT_GEN = "classic", "next-gen"  # Jira's names for company-managed and team-managed projects
STYLE_WORDS = {CLASSIC: "company-managed", NEXT_GEN: "team-managed"}
PURPOSES = ("create", "edit", "view")
# Required on create but supplied by the app or by Jira itself, so not worth listing.
AUTO_FIELDS = {"summary", "issuetype", "project", "reporter"}


# --------------------------------------------------------------------------- fields
def referenced_fields(config: dict) -> list[str]:
    """Field names the config uses, in the order they first appear."""
    names = (n for p in config.get("projects", {}).values() for ns in p.get("issue_types", {}).values() for n in ns)
    return list(dict.fromkeys(names))


def resolve_field(name: str, spec: dict, all_fields: list[dict]) -> dict:
    """Find a custom field by its exact name and type. Never creates anything.

    The name must match character for character: no case folding, no trimming, no handling of
    renamed fields. A field with any other name is not this field.
    """
    wanted = spec["type"]
    same_name = [f for f in all_fields if f.get("custom") and f["name"] == name]
    typed = [f for f in same_name if f.get("schema", {}).get("custom") == wanted]
    if len(typed) == 1:
        return {"id": typed[0]["id"], "type": wanted, "status": "found"}
    if len(typed) > 1:
        return {"status": "ambiguous", "detail": [f["id"] for f in typed]}
    if same_name:
        return {"status": "type_mismatch", "detail": [[f["id"], f.get("schema", {}).get("custom")] for f in same_name]}
    return {"status": "missing"}


def problem_text(name: str, res: dict) -> str:
    status = res["status"]
    if status == "missing":
        return f"field '{name}' does not exist in Jira (create it on the Setup page, or see the instructions page)"
    if status == "ambiguous":
        return f"field '{name}': several custom fields share this name and type ({', '.join(res['detail'])})"
    if status == "type_mismatch":
        found = "; ".join(f"{fid} is {ftype}" for fid, ftype in res["detail"])
        return f"field '{name}' exists with a different type than config.json expects ({found})"
    return f"field '{name}': {status}"


# --------------------------------------------------------------------------- contexts and screens (reads)
def context_covers(client: JiraClient, field_id: str, project_id: str, issue_type_ids) -> tuple[dict | None, int | None]:
    """({issue_type_id: bool}, number_of_contexts), or (None, None) when Jira refuses the read."""
    try:
        contexts = list(client.paged(f"/field/{field_id}/context"))
        project_ctx = {str(c["id"]) for c in contexts if c.get("isGlobalContext")}
        scoped = [c["id"] for c in contexts if not c.get("isGlobalContext")]
        if scoped:
            for m in client.paged(f"/field/{field_id}/context/projectmapping", contextId=scoped):
                if str(m.get("projectId")) == str(project_id):
                    project_ctx.add(str(m["contextId"]))
        any_type = {str(c["id"]) for c in contexts if c.get("isAnyIssueType")}
        by_ctx: dict[str, set] = {}
        need = [c for c in project_ctx if c not in any_type]
        if need:
            for m in client.paged(f"/field/{field_id}/context/issuetypemapping", contextId=need):
                by_ctx.setdefault(str(m["contextId"]), set()).add(str(m.get("issueTypeId")))
        has_any = bool(project_ctx & any_type)
        covered = {t: has_any or any(t in by_ctx.get(c, ()) for c in project_ctx) for t in issue_type_ids}
        return covered, len(contexts)
    except JiraError as exc:
        if exc.forbidden:
            return None, None
        raise


def project_screens(client: JiraClient, project_id: str, issue_type_ids) -> dict | None:
    """{issue_type_id: {'create': screenId, 'edit': ..., 'view': ...}}, or None when unavailable or refused."""
    try:
        link = next(iter(client.paged("/issuetypescreenscheme/project", projectId=project_id)), None)
        if not link:
            return None
        scheme_id = link["issueTypeScreenScheme"]["id"]
        mapping = {str(m["issueTypeId"]): str(m["screenSchemeId"])
                   for m in client.paged("/issuetypescreenscheme/mapping", issueTypeScreenSchemeId=scheme_id)}
        schemes = {str(s["id"]): s["screens"]
                   for s in client.paged("/screenscheme", id=list(set(mapping.values())))}
        out = {}
        for tid in issue_type_ids:
            screens = schemes.get(mapping.get(tid) or mapping.get("default"), {})
            out[tid] = {p: screens.get(p) or screens.get("default") for p in PURPOSES}
        return out
    except JiraError as exc:
        if exc.forbidden:
            return None
        raise


def screen_contents(client: JiraClient, screen_id) -> tuple[set, list]:
    tabs = client.get(f"/screens/{screen_id}/tabs")
    ids = {f["id"] for t in tabs for f in client.get(f"/screens/{screen_id}/tabs/{t['id']}/fields")}
    return ids, tabs


def create_meta(client: JiraClient, project_key: str, issue_type_id: str) -> dict:
    """{fieldId: metadata} for what Jira will accept when creating this issue type."""
    return {f["fieldId"]: f for f in client.paged(
        f"/issue/createmeta/{project_key}/issuetypes/{issue_type_id}", keys=("fields", "values"))}


# --------------------------------------------------------------------------- one project
def project_style(project: dict | None, configured: str | None) -> tuple[str | None, str]:
    """(style, where it came from): Jira's `style`, else its `simplified` flag, else the style written in
    config.json (for when Jira would not let the writer read the project). (None, "") when nothing says."""
    if project:
        if project.get("style") in (CLASSIC, NEXT_GEN):
            return project["style"], "Jira"
        if isinstance(project.get("simplified"), bool):
            return (NEXT_GEN if project["simplified"] else CLASSIC), "Jira (simplified flag)"
    if configured in (CLASSIC, NEXT_GEN):
        return configured, "config.json"
    return None, ""


def _resolve_types(listing: list[dict], proj: dict, pkey: str, failures: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """({configured name: issue type id}, {id: name}) from a list of this project's own issue types.

    Issue types match case-insensitively (a case-only difference cannot point at another type), but
    nothing else is tolerated. Fields are different: their names must match exactly.
    """
    types_by_name: dict[str, list[str]] = {}
    for t in listing:
        types_by_name.setdefault(t["name"].casefold(), []).append(str(t["id"]))
    name_by_id = {str(t["id"]): t["name"] for t in listing}
    type_ids: dict[str, str] = {}
    for issue_type in proj["issue_types"]:
        matches = types_by_name.get(issue_type.casefold(), [])
        if len(matches) == 1:
            type_ids[issue_type] = matches[0]
        elif matches:
            failures.append(f"{pkey}: issue type '{issue_type}' is ambiguous: several issue types differ only by case")
        else:
            failures.append(f"{pkey}: issue type '{issue_type}' is not in this project")
    return type_ids, name_by_id


def _read_create_meta(client, pkey, type_ids, failures) -> dict[str, dict | None]:
    meta: dict[str, dict | None] = {}
    for issue_type, tid in type_ids.items():
        try:
            meta[tid] = create_meta(client, pkey, tid)
        except JiraError as exc:
            meta[tid] = None
            failures.append(f"{pkey}/{issue_type}: cannot read create metadata, so readiness is unverified ({exc})")
    return meta


def _visible_project_keys(client: JiraClient) -> list[str] | None:
    try:
        return sorted(p["key"] for p in client.paged("/project/search"))
    except JiraError:
        return None


def _check_project(client, pkey, proj, config, fields, all_fields, failures, warnings, diagnose, team_found):
    """Check one project. Returns (report or None, style or None, where the style came from).

    `failures` and `warnings` are this project's own lists. `team_found` collects the fields a team-managed
    project's layout supplied, keyed by name, for the overall field list.
    """
    project = None
    try:
        project = client.get(f"/project/{pkey}")
    except JiraError as exc:
        if exc.forbidden and proj.get("style") in (CLASSIC, NEXT_GEN):
            warnings.append(f"{pkey}: Jira would not let the writer read the project, so the style written in config.json "
                            f"({proj['style']}) is used. The project id is unknown.")
        else:
            hint = ""
            if exc.status == 404:  # Jira also answers 404 when the account simply cannot see the project
                keys = _visible_project_keys(client)
                if keys is not None:
                    hint = f" Projects this account can see: {', '.join(keys) if keys else 'none'}."
            failures.append(f"{pkey}: cannot read project ({exc}).{hint}")
            return None, None, ""
    style, source = project_style(project, proj.get("style"))
    if style is None:
        failures.append(f"{pkey}: Jira did not say whether this project is company-managed or team-managed; "
                        'set "style" for it in config.json ("classic" or "next-gen")')
        return None, None, ""
    pid = str(project["id"]) if project else None
    if style == NEXT_GEN:
        return _check_team_project(client, pkey, proj, pid, config, all_fields, failures, team_found), style, source
    if pid is None:  # the style came from config.json, so there is no project id to read contexts and screens with
        diagnose = "none"
        listing = list(client.paged(f"/issue/createmeta/{pkey}/issuetypes", keys=("issueTypes", "values")))
    else:
        listing = client.get("/issuetype/project", projectId=pid)
    type_ids, name_by_id = _resolve_types(listing, proj, pkey, failures)
    all_ids = set(name_by_id)
    for name in dict.fromkeys(n for ns in proj["issue_types"].values() for n in ns):
        if "id" not in fields[name]:
            failures.append(problem_text(name, fields[name]))

    # The create metadata is the authority.
    meta = _read_create_meta(client, pkey, type_ids, failures)

    # Contexts and screens only explain failures (or everything, when asked); the writer cannot read them.
    ctx_cache: dict[str, tuple] = {}
    screens = None
    screens_loaded = False
    screen_cache: dict[Any, tuple] = {}

    def context_for(field_id):
        if field_id not in ctx_cache:
            ctx_cache[field_id] = context_covers(client, field_id, pid, all_ids)
        return ctx_cache[field_id]

    def screens_for_project():
        nonlocal screens, screens_loaded
        if not screens_loaded:
            screens, screens_loaded = project_screens(client, pid, all_ids), True
        return screens

    def on_screen(tid, purpose, field_id):
        """(is the field on that screen?, the screen id); (None, None) when the screens cannot be read."""
        table = screens_for_project()
        sid = table[tid][purpose] if table is not None else None
        if sid is None:
            return None, None
        if sid not in screen_cache:
            screen_cache[sid] = screen_contents(client, sid)
        return field_id in screen_cache[sid][0], sid

    report: dict = {"id": pid, "style": style, "issue_types": {}}
    for issue_type, tid in type_ids.items():
        m = meta[tid]
        configured_ids = {fields[n]["id"] for n in proj["issue_types"][issue_type] if "id" in fields[n]}
        entry: dict = {
            "id": tid,
            "parent_available": None if m is None else "parent" in m,
            "other_required_on_create": [] if m is None else sorted(
                f"{v.get('name', k)} ({k})" for k, v in m.items()
                if v.get("required") and not v.get("hasDefaultValue")
                and k not in configured_ids and k not in AUTO_FIELDS),
            "fields": {},
        }
        for name in proj["issue_types"][issue_type]:
            f = fields[name]
            if "id" not in f:
                entry["fields"][name] = {"id": None, "ok": False, "status": f["status"]}
                continue
            creatable = None if m is None else f["id"] in m
            context, count = None, None
            screen_flags = {p: None for p in PURPOSES}
            screen_ids: dict[str, Any] = {p: None for p in PURPOSES}
            also: list[str] = []
            if diagnose == "all" or (diagnose == "failures" and creatable is False):
                covered, count = context_for(f["id"])
                if covered is not None:
                    context = covered[tid]
                    expected = {type_ids[it] for it, names in proj["issue_types"].items() if name in names and it in type_ids}
                    also = sorted(name_by_id[t] for t, v in covered.items() if v and t not in expected)
                for p in PURPOSES:
                    screen_flags[p], screen_ids[p] = on_screen(tid, p, f["id"])
            if creatable is False:
                reasons = []
                if context is False:
                    reasons.append("no field contexts" if count == 0
                                   else "contexts exist but none cover this project and issue type")
                if screen_flags["create"] is False:
                    reasons.append("not on the create screen")
                if not reasons:
                    reasons.append("hidden by field configuration, or the account lacks permission")
                failures.append(f"{pkey}/{issue_type}: '{name}' is not creatable ({'; '.join(reasons)})")
            for purpose in ("edit", "view"):
                if screen_flags[purpose] is False:
                    warnings.append(f"{pkey}/{issue_type}: '{name}' is not on the {purpose} screen")
            entry["fields"][name] = {"id": f["id"], "ok": creatable is True, "status": f["status"],
                                     "creatable": creatable, "context": context, "screens": screen_flags,
                                     "context_also_covers": also,
                                     "context_count": count, "screen_ids": screen_ids}
        report["issue_types"][issue_type] = entry
    # Which issue types share each screen (Setup warns before touching a shared one).
    report["screen_usage"] = {} if not screens else {
        str(sid): {t: name_by_id[t] for t in sorted(all_ids) if sid in screens[t].values()}
        for sid in {s for row in screens.values() for s in row.values() if s is not None}
    }
    return report, style, source


# --------------------------------------------------------------------------- one team-managed project
def _from_layout(name: str, spec: dict, meta: dict | None, all_fields: list[dict]) -> dict:
    """Find one configured field on an issue type's layout, by exact name and type, in that type's create metadata."""
    if meta is None:
        return {"status": "unverified"}
    same_name = [f for f in meta.values() if f.get("name") == name and str(f["fieldId"]).startswith("customfield_")]
    typed = [f for f in same_name if (f.get("schema") or {}).get("custom") == spec["type"]]
    if len(typed) == 1:
        return {"id": typed[0]["fieldId"], "status": "found"}
    if len(typed) > 1:
        return {"status": "ambiguous", "detail": [f["fieldId"] for f in typed]}
    if same_name:
        return {"status": "type_mismatch", "detail": [[f["fieldId"], (f.get("schema") or {}).get("custom")] for f in same_name]}
    site_wide = [f for f in all_fields if f.get("custom") and f["name"] == name and f.get("schema", {}).get("custom") == spec["type"]]
    if len(site_wide) == 1:
        return {"id": site_wide[0]["id"], "status": "not_on_layout"}
    return {"status": "missing"}


def _layout_problem(pkey: str, issue_type: str, name: str, res: dict) -> str:
    where = f"{pkey}/{issue_type}: '{name}'"
    status = res["status"]
    if status == "not_on_layout":
        return (f"{where} is not on the {issue_type} layout of this team-managed project. Add it in Space settings > Work items > "
                f"{issue_type} > Add fields, then Save changes (see the team-managed setup guide)")
    if status == "missing":
        return (f"{where} is not on the {issue_type} layout and the site's field list does not show it either. "
                "A Jira administrator has to create the field first (see the team-managed setup guide)")
    if status == "ambiguous":
        return f"{where}: several custom fields on the layout share this name and type ({', '.join(res['detail'])})"
    if status == "type_mismatch":
        found = "; ".join(f"{fid} is {ftype}" for fid, ftype in res["detail"])
        return f"{where} is on the layout with a different type than config.json expects ({found})"
    return f"{where}: {status}"


def _check_team_project(client, pkey, proj, pid, config, all_fields, failures, team_found):
    """A team-managed project: no contexts or screens. Its create metadata decides what is create-ready,
    and supplies every id (issue types and fields), read from this project alone."""
    try:
        listing = list(client.paged(f"/issue/createmeta/{pkey}/issuetypes", keys=("issueTypes", "values")))
    except JiraError as exc:
        failures.append(f"{pkey}: cannot read the project's issue types ({exc})")
        return None
    type_ids, _ = _resolve_types(listing, proj, pkey, failures)
    meta = _read_create_meta(client, pkey, type_ids, failures)
    no_screens = {p: None for p in PURPOSES}
    report: dict = {"id": pid, "style": NEXT_GEN, "issue_types": {}, "screen_usage": {}}
    for issue_type, tid in type_ids.items():
        m = meta[tid]
        found = {n: _from_layout(n, config["fields"][n], m, all_fields) for n in proj["issue_types"][issue_type]}
        configured_ids = {r["id"] for r in found.values() if r["status"] == "found"}
        entry: dict = {
            "id": tid,
            "parent_available": None if m is None else "parent" in m,
            "other_required_on_create": [] if m is None else sorted(
                f"{v.get('name', k)} ({k})" for k, v in m.items()
                if v.get("required") and not v.get("hasDefaultValue")
                and k not in configured_ids and k not in AUTO_FIELDS),
            "fields": {},
        }
        for name, res in found.items():
            if res["status"] == "found":
                declared = config["fields"][name]
                team_found.setdefault(name, {"id": res["id"], "type": declared["type"], "status": "found",
                                             "jql": f"cf[{res['id'].split('_')[-1]}]",
                                             **({"yaml_key": declared["yaml_key"]} if declared.get("yaml_key") else {})})
                entry["fields"][name] = {"id": res["id"], "ok": True, "status": "found", "creatable": True, "context": None,
                                         "screens": dict(no_screens), "context_also_covers": [], "context_count": None,
                                         "screen_ids": dict(no_screens)}
                continue
            if res["status"] != "unverified":  # an unverified type already has its own failure
                failures.append(_layout_problem(pkey, issue_type, name, res))
            entry["fields"][name] = {"id": res.get("id"), "ok": False, "status": res["status"],
                                     **({"creatable": False} if res.get("id") else {})}
        report["issue_types"][issue_type] = entry
    return report


# --------------------------------------------------------------------------- everything
def discover(client: JiraClient, config: dict, diagnose: str = "failures", all_fields: list[dict] | None = None) -> dict:
    """Check every declared field in every configured project.

    diagnose: 'failures' reads contexts and screens only to explain a field that is not creatable;
              'all' reads them for every field (needs Administer Jira, used by Setup); 'none' never does.
    all_fields: the field list to look names up in. Defaults to GET /field, which is what the writer
              can see; Setup passes a fuller list (see field_setup.known_fields).
    Raises JiraError only if the field list itself cannot be read.
    """
    if diagnose not in ("none", "failures", "all"):
        raise ValueError("diagnose must be 'none', 'failures' or 'all'")
    if all_fields is None:
        all_fields = client.get("/field")
    fields: dict[str, dict] = {}
    for name in referenced_fields(config):
        spec = config["fields"][name]
        res = resolve_field(name, spec, all_fields)
        if "id" in res:
            res["jql"] = f"cf[{res['id'].split('_')[-1]}]"
            if spec.get("yaml_key"):
                res["yaml_key"] = spec["yaml_key"]
        fields[name] = res

    # Each project passes or fails on its own: one that fails never stops the others being checked.
    projects, results = {}, {}
    team_found: dict[str, dict] = {}
    for pkey, proj in config.get("projects", {}).items():
        failures: list[str] = []
        warnings: list[str] = []
        report, style, source = _check_project(client, pkey, proj, config, fields, all_fields, failures, warnings, diagnose, team_found)
        if report:
            projects[pkey] = report
        results[pkey] = {"ok": not failures, "style": style, "style_source": source,
                         "problems": failures, "warnings": warnings}

    # The overall field list: what the site-wide list found, plus what a team-managed layout supplied.
    found = {n: (f if "id" in f else team_found[n]) for n, f in fields.items() if "id" in f or n in team_found}
    return {
        "ok": all(r["ok"] for r in results.values()),
        "fields": found,
        "unresolved": {n: f for n, f in fields.items() if n not in found},
        "projects": projects,
        "results": results,
        "problems": list(dict.fromkeys(m for r in results.values() for m in r["problems"])),
        "warnings": list(dict.fromkeys(m for r in results.values() for m in r["warnings"])),
        "denied": [{"call": f"{method} {path}", "reason": reason} for (method, path), reason in sorted(client.denied.items())],
    }


def team_checklist(result: dict, config: dict) -> list[dict]:
    """For each team-managed project: every configured field per issue type and whether it is create-ready,
    from the live check. `ready` is None when it could not be checked (the project or issue type was unreadable)."""
    out = []
    for pkey, proj in config.get("projects", {}).items():
        res = (result.get("results") or {}).get(pkey) or {}
        if res.get("style") != NEXT_GEN and not (proj.get("style") == NEXT_GEN and not res.get("style")):
            continue
        report = result["projects"].get(pkey) or {"issue_types": {}}
        types = []
        for issue_type, names in proj["issue_types"].items():
            entry = report["issue_types"].get(issue_type)
            fields = []
            for name in names:
                f = (entry or {}).get("fields", {}).get(name)
                fields.append({"name": name, "type": config["fields"][name]["type"].split(":")[-1],
                               "ready": None if f is None else f["ok"], "status": "unchecked" if f is None else f["status"]})
            types.append({"issue_type": issue_type, "fields": fields})
        out.append({"project": pkey, "ok": bool(res.get("ok")), "problems": res.get("problems", []), "issue_types": types})
    return out


# --------------------------------------------------------------------------- the cache
def passed_projects(result: dict) -> list[str]:
    """The projects whose every check passed in this run."""
    results = result.get("results")
    return [pk for pk in result["projects"] if results is None or results.get(pk, {}).get("ok")]


def cache_from(result: dict) -> dict:
    """The compact structure the rest of the app reads: only the projects that passed this run."""
    keep = passed_projects(result)
    return {
        "fields": {n: {k: v for k, v in f.items() if k in ("id", "jql", "type", "yaml_key")}
                   for n, f in result["fields"].items()},
        "projects": {pk: {"id": result["projects"][pk]["id"], "style": result["projects"][pk].get("style"), "issue_types": {
            it: {"id": e["id"], "fields": {n: f["id"] for n, f in e["fields"].items()}}
            for it, e in result["projects"][pk]["issue_types"].items()}} for pk in keep},
    }


def write_cache(result: dict, path: str | Path) -> bool:
    """Always write the full report. Write the cache with the projects that passed (replaced atomically);
    when none passed, remove the old cache so nothing stale can be trusted. Returns whether a cache was written."""
    out = Path(path)
    out.with_suffix(".report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if not passed_projects(result):
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        return False
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(cache_from(result), indent=2), encoding="utf-8")
    os.replace(tmp, out)  # atomic: a reader never sees a partial file
    return True


def load_cache(path: str | Path) -> dict | None:
    """The cached field IDs, or None when there is no usable cache."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "fields" in data and "projects" in data else None


def ids_for(cache: dict, project: str, issue_type: str) -> dict[str, str]:
    """{yaml_key: customfield_id} for one issue type; fields without a yaml_key are left out."""
    entry = cache["projects"][project]["issue_types"][issue_type]
    out = {}
    for name, field_id in entry["fields"].items():
        yaml_key = cache["fields"].get(name, {}).get("yaml_key")
        if yaml_key:
            out[yaml_key] = field_id
    return out
