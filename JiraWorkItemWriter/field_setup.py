"""Setup: create the custom fields, field contexts and screen placements that config.json declares.

Ported from the retired JiraFieldChecker (its write half). Needs Administer Jira, so it runs as
the interim admin service account, which an operator adds to the Jira administrators group only
while setting up (see docs/support/SETUP-service-accounts.md).

Policy: additive only
  * Nothing is ever deleted, hidden, renamed or narrowed. Only POST calls are made.
  * A field is created only when no custom field has exactly that name and the field is missing.
  * A context is created only for a field that has none at all, limited to the project and the
    issue types config.json lists for it. Existing contexts are never widened.
  * A field is added to a screen only on screens used by the issue types config.json lists for it,
    and a screen shared with other issue types is flagged before anything is added.

How it works
  plan() reads Jira's live state with GET calls and lists what could be added now. apply() recomputes
  that plan, then performs only the items the operator approved, and only if they are still needed,
  so repeating an apply cannot create duplicates. Contexts and screens depend on the fields, so
  setup takes a few rounds: fields first, then whatever Jira still lacks.
"""

from __future__ import annotations

from field_discovery import discover, problem_text, referenced_fields, screen_contents
from jira_client import JiraClient, JiraError

CF = "com.atlassian.jira.plugin.system.customfieldtypes"
DEFAULT_SEARCHERS = {f"{CF}:textfield": f"{CF}:textsearcher", f"{CF}:textarea": f"{CF}:textsearcher"}

# Approval groups. Screens are separate because a screen can be shared by other issue types.
FIELDS = "fields"
SCREENS = "screens"


def admin_status(client: JiraClient) -> bool | None:
    """Does this account hold Administer Jira right now? None when Jira will not say."""
    try:
        data = client.get("/mypermissions", permissions="ADMINISTER")
        return bool(data["permissions"]["ADMINISTER"]["havePermission"])
    except (JiraError, KeyError, TypeError):
        return None


def _short(type_key: str) -> str:
    return type_key.split(":")[-1]


def known_fields(client: JiraClient, config: dict) -> list[dict]:
    """Every field Jira knows by the names config.json declares, from two sources.

    GET /field is what an ordinary account sees, but it does not always list a custom field right
    after it is created (observed on TRASH: a new field was missing from it, even a while later,
    while GET /field/search found it at once). Setup must never decide "missing" from the first
    list alone, or a repeated apply would create duplicates. /field/search needs Administer Jira, so
    when it is refused the plain list is used, and Setup is unable to change anything anyway.
    """
    fields = {f["id"]: f for f in client.get("/field")}
    for name in referenced_fields(config):
        try:
            for f in client.paged("/field/search", query=name, type=["custom"]):
                fields.setdefault(f["id"], {**f, "custom": True})
        except JiraError as exc:
            if not exc.forbidden:
                raise
            break  # not an administrator: the plain list is all there is
    return list(fields.values())


def plan(client: JiraClient, config: dict) -> dict:
    """Read Jira (GET calls only) and list what Setup could add right now."""
    result = discover(client, config, diagnose="all", all_fields=known_fields(client, config))
    actions: list[dict] = []
    manual: list[str] = []

    # --- fields that do not exist
    for name, res in result["unresolved"].items():
        spec = config["fields"][name]
        if res["status"] != "missing":
            manual.append(problem_text(name, res))  # ambiguous or wrong type: a person has to decide
            continue
        actions.append({
            "id": f"field:{name}", "kind": "field", "group": FIELDS,
            "title": f"Create field '{name}'",
            "detail": f"Type: {_short(spec['type'])}. Description: {spec['description']}",
            "params": {"name": name, "description": spec["description"], "type": spec["type"],
                       "searcherKey": spec.get("searcher") or DEFAULT_SEARCHERS[spec["type"]]},
        })

    # --- existing fields that have no context at all, and fields missing from screens
    contexts: dict[tuple[str, str], dict] = {}
    screens: dict[tuple[str, str], dict] = {}
    for pkey, project in result["projects"].items():
        for issue_type, entry in project["issue_types"].items():
            for name, f in entry["fields"].items():
                if not f["id"]:
                    continue
                if f.get("context_count") == 0:
                    ctx = contexts.setdefault((name, pkey), {"field_id": f["id"], "project_id": project["id"], "types": {}})
                    ctx["types"][issue_type] = entry["id"]
                for purpose, present in f["screens"].items():
                    if present is False:
                        sid = str(f["screen_ids"][purpose])
                        scr = screens.setdefault((pkey, sid), {"fields": {}, "type_ids": set(), "usage": project["screen_usage"].get(sid, {})})
                        scr["fields"][name] = f["id"]
                        scr["type_ids"].add(entry["id"])

    for (name, pkey), ctx in sorted(contexts.items()):
        actions.append({
            "id": f"context:{name}:{pkey}", "kind": "context", "group": FIELDS,
            "title": f"Create a context for '{name}' limited to {pkey} / {', '.join(sorted(ctx['types']))}",
            "detail": "The field has no contexts at all, so Jira would not accept it on any issue. "
                      "The new context covers only this project and these issue types.",
            "params": {"field_id": ctx["field_id"], "name": f"{name} ({pkey})",
                       "projectIds": [ctx["project_id"]], "issueTypeIds": sorted(ctx["types"].values())},
        })

    for (pkey, sid), scr in sorted(screens.items()):
        _, tabs = screen_contents(client, sid)
        label = next(iter(client.paged("/screens", id=[sid])), {}).get("name", sid)
        if not tabs:
            manual.append(f"{pkey}: screen '{label}' has no tabs, so fields cannot be added to it; add a tab in Jira first")
            continue
        others = sorted(n for t, n in scr["usage"].items() if t not in scr["type_ids"])
        note = (f"This screen is also used by: {', '.join(others)}. Whether the field then shows there is decided by "
                "its context, which Setup never widens." if others else "")
        actions.append({
            "id": f"screen:{pkey}:{sid}", "kind": "screen", "group": SCREENS,
            "title": f"Add {', '.join(sorted(scr['fields']))} to screen '{label}' (tab '{tabs[0]['name']}')",
            "detail": note,
            "params": {"screen_id": sid, "tab_id": tabs[0]["id"], "fields": dict(sorted(scr["fields"].items()))},
        })

    order = {"field": 0, "context": 1, "screen": 2}
    actions.sort(key=lambda a: order[a["kind"]])
    return {
        "is_admin": admin_status(client),
        "actions": actions,
        "manual": manual,
        "problems": result["problems"],
        "warnings": result["warnings"],
        "denied": result["denied"],
        "complete": result["ok"] and not actions and not manual,
    }


def _forbidden_hint(exc: JiraError) -> str:
    if exc.forbidden:
        return " The admin account probably is not in the Jira administrators group right now."
    return ""


def _perform(client: JiraClient, action: dict) -> dict:
    p, aid = action["params"], action["id"]
    try:
        if action["kind"] == "field":
            created = client.post("/field", {k: p[k] for k in ("name", "description", "type", "searcherKey")})
            message = f"Created '{p['name']}' as {created['id']}."
        elif action["kind"] == "context":
            client.post(f"/field/{p['field_id']}/context",
                        {"name": p["name"], "projectIds": p["projectIds"], "issueTypeIds": p["issueTypeIds"]})
            message = f"Created context '{p['name']}'."
        else:
            done = []
            for name, field_id in p["fields"].items():
                client.post(f"/screens/{p['screen_id']}/tabs/{p['tab_id']}/fields", {"fieldId": field_id})
                done.append(name)
            message = f"Added {', '.join(done)}."
        return {"id": aid, "ok": True, "message": message}
    except JiraError as exc:
        reason = f"{exc.status} {exc.detail}".rstrip(".")
        return {"id": aid, "ok": False, "message": f"{reason}.{_forbidden_hint(exc)}"}


def apply(client: JiraClient, config: dict, approved: list[str]) -> dict:
    """Perform the approved actions that are still needed, then re-read Jira.

    Only ids are trusted from the caller; what each id means is recomputed from Jira's current state.
    """
    wanted = set(approved)
    current = plan(client, config)
    available = {a["id"] for a in current["actions"]}
    results = [{"id": aid, "ok": True, "skipped": True,
                "message": "Nothing to do: already in place, or not available yet."}
               for aid in approved if aid not in available]
    for action in current["actions"]:  # plan order: fields, then contexts, then screens
        if action["id"] in wanted:
            results.append(_perform(client, action))
    return {"results": results, "plan": plan(client, config)}
