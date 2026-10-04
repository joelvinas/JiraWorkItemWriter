"""A stateful fake of a company-managed Jira project, for Setup and field-check tests.

Unlike FakeJira's scripted rules, this keeps state: creating a field makes it appear in the field
list, adding it to a screen makes it creatable, and so on. Admin-only endpoints answer 403 unless the
caller is an administrator right now, which is decided from the account in the Authorization header,
so the same fake serves both the writer (never admin) and the interim admin (admin only when enabled).

Model (like TRASH): project TRASH (id 10003); issue types Epic (10000), Story (10017) and Bug (10018);
Epic uses screen 21 and Story and Bug share screen 19. The two screens use one tab each.
"""

from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta, timezone

from adf import adf_to_text
from fake_jira import FakeJira

CF = "com.atlassian.jira.plugin.system.customfieldtypes"
ADMIN_EMAIL = "interim-site-admin@serviceaccount.atlassian.com"
WRITER_EMAIL = "story-writer-bot@serviceaccount.atlassian.com"
SYSTEM = [("summary", "Summary"), ("issuetype", "Issue Type"), ("project", "Project"), ("reporter", "Reporter")]


class JiraSite:
    def __init__(self, auto_context=True, admin_enabled=True, list_hides_new_fields=False):
        self.fake = FakeJira()
        self.auto_context = auto_context
        self.admin_enabled = admin_enabled  # is the admin account in the administrators group right now?
        # What was seen on TRASH: GET /field does not list a new custom field until it is on a screen,
        # while GET /field/search (admin only) lists it at once.
        self.list_hides_new_fields = list_hides_new_fields
        self.hidden_from_list: set[str] = set()
        self.disabled_accounts: set[str] = set()  # accounts that are switched off entirely
        self.issues: dict[str, dict] = {}  # TRASH-1... as created through the API
        self.next_issue = 1
        self.fail_next_create: tuple | None = None  # (status, body) for the next POST /issue
        self.fail_next_put: tuple | None = None  # (status, body) for the next PUT /issue/{key}
        self.clock = datetime(2026, 10, 2, 9, 0, 0, tzinfo=timezone.utc)  # advances one minute per event
        self.fail_issue_reads = False  # every GET /issue/{key} answers 500
        self.extra_required: dict[str, list[str]] = {}  # issue type id -> extra fields Jira requires on create
        self.fields = [{"id": fid, "name": name, "custom": False} for fid, name in SYSTEM]
        self.contexts: dict[str, list[dict]] = {}
        self.types = [{"id": "10000", "name": "Epic"}, {"id": "10017", "name": "Story"}, {"id": "10018", "name": "Bug"}]
        self.screens = {
            21: {"name": "TRASH: Epic Screen", "tabs": [{"id": 24, "name": "Field Tab"}], "fields": {"summary"}},
            19: {"name": "TRASH: Story Screen", "tabs": [{"id": 22, "name": "Field Tab"}], "fields": {"summary"}},
        }
        self.type_screen = {"10000": 21, "10017": 19, "10018": 19}
        self.next_field = 10050
        self.next_context = 1
        self.fail_create_for: set[str] = set()  # field names whose creation answers 500
        self.log: list[tuple[str, str]] = []  # (method, rest) of every request that reached the site
        for method in ("GET", "POST", "PUT", "DELETE"):
            self.fake.on(method, "3/", self._route)

    # ------------------------------------------------------------------ building the world
    def add_field(self, name, type_key, on_screens=(), global_context=True, fid=None):
        fid = fid or f"customfield_{self.next_field}"
        self.next_field += 1
        self.fields.append({"id": fid, "name": name, "custom": True, "schema": {"custom": type_key}})
        self.contexts[fid] = [{"id": f"c{self.next_context}", "isGlobalContext": True, "isAnyIssueType": True,
                               "projects": [], "types": []}] if global_context else []
        self.next_context += 1
        for sid in on_screens:
            self.screens[sid]["fields"].add(fid)
        return fid

    def field_id(self, name):
        return next(f["id"] for f in self.fields if f["name"] == name)

    # ------------------------------------------------------------------ who is calling
    @staticmethod
    def _caller(rec):
        return base64.b64decode((rec["auth"] or "Basic ").split(" ", 1)[1]).decode().split(":", 1)[0]

    def _is_admin(self, rec):
        return self._caller(rec) == ADMIN_EMAIL and self.admin_enabled

    @staticmethod
    def _forbidden():
        return 403, {"errorMessages": ["Only Jira administrators can do this."]}

    # ------------------------------------------------------------------ the project model
    def _covers(self, fid, tid):
        for c in self.contexts.get(fid, []):
            if c["isGlobalContext"]:
                return True
            if "10003" in c["projects"] and (c["isAnyIssueType"] or tid in c["types"]):
                return True
        return False

    def _createmeta(self, tid):
        items = [{"fieldId": fid, "name": name, "required": True} for fid, name in SYSTEM[:3]]
        screen = self.screens[self.type_screen[tid]]["fields"]
        for f in self.fields:
            if f["custom"] and f["id"] in screen and self._covers(f["id"], tid):
                items.append({"fieldId": f["id"], "name": f["name"], "required": False})
        if tid == "10017":
            items.append({"fieldId": "parent", "name": "Parent", "required": False})
        items += [{"fieldId": fid, "name": fid, "required": True} for fid in self.extra_required.get(tid, [])]
        return {"fields": items, "total": len(items)}

    def _screen_scheme_rows(self):
        return [{"id": 7, "screens": {"default": 19}}, {"id": 8, "screens": {"default": 21}}]

    # ------------------------------------------------------------------ routing
    def _route(self, rec):
        method, rest = rec["method"], rec["rest"]
        self.log.append((method, rest))
        if self._caller(rec) in self.disabled_accounts:
            # What Atlassian answers for an account that is switched off: an HTML page, not JSON.
            return 403, "<html><head><title> (null)</title></head><body><script>var contextPath = '';</script></body></html>"
        path = rest.removeprefix("3/")
        admin = self._is_admin(rec)
        m = re.fullmatch

        if (path.startswith("issue") or path.startswith("search")) and not path.startswith("issue/createmeta"):
            handled = self._issue_route(rec, method, path)
            if handled is not None:
                return handled

        if method == "GET":
            if path == "field":
                return 200, [f for f in self.fields if f["id"] not in self.hidden_from_list]
            if path == "mypermissions":
                return 200, {"permissions": {"ADMINISTER": {"havePermission": admin}}}
            if path == "myself":
                who = self._who(rec)
                return 200, {"displayName": who["displayName"], "accountId": who["accountId"], "accountType": "app"}
            if path == "project/search":
                return 200, {"values": [{"key": "TRASH"}], "total": 1}
            if path == "project/TRASH":
                return 200, {"id": "10003", "key": "TRASH", "style": "classic"}
            if path == "issuetype/project":
                return 200, self.types
            if mt := m(r"issue/createmeta/TRASH/issuetypes/(\d+)", path):
                return 200, self._createmeta(mt.group(1))
            # ---- admin only below
            admin_only = path.startswith(("field/customfield", "field/search", "issuetypescreenscheme", "screenscheme", "screens"))
            if admin_only and not admin:
                return self._forbidden()
            if path == "field/search":
                query = rec["query"].get("query", "").casefold()  # substring match on the name, like Jira
                rows = [{"id": f["id"], "name": f["name"], "schema": f.get("schema", {})}
                        for f in self.fields if f["custom"] and query in f["name"].casefold()]
                return 200, {"values": rows, "total": len(rows), "isLast": True}
            if mt := m(r"field/(customfield_\d+)/context", path):
                rows = [{k: c[k] for k in ("id", "isGlobalContext", "isAnyIssueType")} for c in self.contexts.get(mt.group(1), [])]
                return 200, {"values": rows, "isLast": True}
            if mt := m(r"field/(customfield_\d+)/context/projectmapping", path):
                return 200, {"values": [{"contextId": c["id"], "projectId": p} for c in self.contexts.get(mt.group(1), []) for p in c["projects"]], "isLast": True}
            if mt := m(r"field/(customfield_\d+)/context/issuetypemapping", path):
                return 200, {"values": [{"contextId": c["id"], "issueTypeId": t} for c in self.contexts.get(mt.group(1), []) for t in c["types"]], "isLast": True}
            if path == "issuetypescreenscheme/project":
                return 200, {"values": [{"issueTypeScreenScheme": {"id": "3"}}], "isLast": True}
            if path == "issuetypescreenscheme/mapping":
                return 200, {"values": [{"issueTypeId": "default", "screenSchemeId": "7"}, {"issueTypeId": "10000", "screenSchemeId": "8"}], "isLast": True}
            if path == "screenscheme":
                return 200, {"values": self._screen_scheme_rows(), "isLast": True}
            if path == "screens":
                wanted = rec["query"].get("id", [])
                wanted = {int(i) for i in ([wanted] if isinstance(wanted, str) else wanted)}
                return 200, {"values": [{"id": sid, "name": s["name"]} for sid, s in self.screens.items() if sid in wanted], "isLast": True}
            if mt := m(r"screens/(\d+)/tabs", path):
                return 200, self.screens[int(mt.group(1))]["tabs"]
            if mt := m(r"screens/(\d+)/tabs/(\d+)/fields", path):
                return 200, [{"id": f} for f in sorted(self.screens[int(mt.group(1))]["fields"])]

        if method == "POST":
            if not admin:
                return self._forbidden()
            body = rec["body"]
            if path == "field":
                if body["name"] in self.fail_create_for:
                    return 500, {"errorMessages": ["Internal error"]}
                fid = self.add_field(body["name"], body["type"], global_context=self.auto_context)
                if self.list_hides_new_fields:
                    self.hidden_from_list.add(fid)
                return 201, {"id": fid, "key": fid, "name": body["name"]}
            if mt := m(r"field/(customfield_\d+)/context", path):
                cid = f"c{self.next_context}"
                self.next_context += 1
                self.contexts[mt.group(1)].append({"id": cid, "isGlobalContext": False, "isAnyIssueType": not body.get("issueTypeIds"),
                                                   "projects": body.get("projectIds", []), "types": body.get("issueTypeIds", [])})
                return 201, {"id": cid}
            if mt := m(r"screens/(\d+)/tabs/(\d+)/fields", path):
                self.screens[int(mt.group(1))]["fields"].add(body["fieldId"])
                self.hidden_from_list.discard(body["fieldId"])  # once on a screen, the plain list shows it
                return 200, {"id": body["fieldId"]}

        return 404, {"errorMessages": [f"fake site: no route for {method} {rest}"]}

    # ------------------------------------------------------------------ issues
    def _field_problems(self, fields: dict, issue_type_id: str) -> dict:
        """What real Jira would say is wrong with these fields, as {field: message}."""
        allowed = {f["fieldId"] for f in self._createmeta(issue_type_id)["fields"]} | {"summary", "description", "project", "issuetype"}
        types = {f["id"]: f.get("schema", {}).get("custom", "") for f in self.fields if f["custom"]}
        problems = {}
        for name, value in fields.items():
            if name not in allowed:
                problems[name] = f"Field '{name}' cannot be set. It is not on the appropriate screen, or unknown."
            elif name == "summary":
                if not isinstance(value, str) or not value.strip():
                    problems[name] = "You must specify a summary of the issue."
                elif len(value) > 255:
                    problems[name] = "Summary must be less than 255 characters."
            elif name in ("project", "issuetype"):
                continue
            elif name == "description" or types.get(name, "").endswith(":textarea"):
                if value is not None and not (isinstance(value, dict) and value.get("type") == "doc" and value.get("version") == 1):
                    problems[name] = "The field value is not valid Atlassian Document Format (ADF) content."
            elif types.get(name, "").endswith(":textfield") and value is not None and not isinstance(value, str):
                problems[name] = "Operation value must be a string"
        return problems

    def _tick(self) -> str:
        self.clock += timedelta(minutes=1)
        return self.clock.strftime("%Y-%m-%dT%H:%M:%S.000+0000")

    @staticmethod
    def _who(rec) -> dict:
        if rec["auth"] and base64.b64decode(rec["auth"].split(" ", 1)[1]).decode().startswith(ADMIN_EMAIL):
            return {"accountId": "acc-admin", "displayName": "Interim Site Admin"}
        return {"accountId": "acc-writer", "displayName": "Story-Writer-Bot"}

    def _log_change(self, issue: dict, author: dict, changes: dict):
        """Record a changelog entry for the fields that really changed."""
        items = []
        for name, new in changes.items():
            old = issue["fields"].get(name)
            if old == new:
                continue
            show = lambda v: "" if v is None else adf_to_text(v) if isinstance(v, dict) else str(v)  # noqa: E731
            items.append({"field": name, "fieldId": name, "fromString": show(old), "toString": show(new)})
        if items:
            issue["changelog"].append({"author": author, "created": self._tick(), "items": items})
            issue["updated"] = issue["changelog"][-1]["created"]

    def _issue_view(self, issue: dict, wanted: list[str] | None) -> dict:
        fields = dict(issue["fields"])
        fields.update({"comment": {"comments": list(issue["comments"]), "total": len(issue["comments"])},
                       "labels": list(issue["labels"]), "status": {"name": "To Do"}, "updated": issue["updated"],
                       "created": issue["created"], "creator": issue["creator"]})
        if wanted:  # Jira returns a requested field as null when it has no value
            fields = {name: fields.get(name) for name in wanted}
        return {"id": issue["id"], "key": issue["key"], "fields": fields}

    def _issue_route(self, rec, method, path):
        m = re.fullmatch
        body = rec["body"] or {}
        if method == "POST" and path == "issue":
            if self.fail_next_create:
                status, payload = self.fail_next_create
                self.fail_next_create = None
                return status, payload
            fields = body.get("fields", {})
            type_id = str((fields.get("issuetype") or {}).get("id", ""))
            if (fields.get("project") or {}).get("key") != "TRASH":
                return 400, {"errorMessages": [], "errors": {"project": "Project is required."}}
            if type_id not in {t["id"] for t in self.types}:
                return 400, {"errorMessages": [], "errors": {"issuetype": "Issue type is required."}}
            problems = self._field_problems(fields, type_id)
            if problems:
                return 400, {"errorMessages": [], "errors": problems}
            n, self.next_issue = self.next_issue, self.next_issue + 1
            made_at = self._tick()
            issue = {"id": str(10100 + n), "key": f"TRASH-{n}", "fields": dict(fields), "comments": [], "labels": [], "version": 1,
                     "created": made_at, "updated": made_at, "creator": self._who(rec), "changelog": []}
            issue["fields"]["issuetype"] = {"id": type_id}
            self.issues[issue["key"]] = issue
            return 201, {"id": issue["id"], "key": issue["key"], "self": f"https://example.invalid/{issue['key']}"}
        if method == "GET" and (mt := m(r"issue/(TRASH-\d+)", path)):
            if self.fail_issue_reads:
                return 500, {"errorMessages": ["Internal error"]}
            issue = self.issues.get(mt.group(1))
            if issue is None:
                return 404, {"errorMessages": ["Issue does not exist or you do not have permission to see it."], "errors": {}}
            wanted = rec["query"].get("fields")
            return 200, self._issue_view(issue, wanted.split(",") if isinstance(wanted, str) else None)
        if method == "PUT" and (mt := m(r"issue/(TRASH-\d+)", path)):
            issue = self.issues.get(mt.group(1))
            if issue is None:
                return 404, {"errorMessages": ["Issue does not exist."], "errors": {}}
            if self.fail_next_put:
                status, payload = self.fail_next_put
                self.fail_next_put = None
                return status, payload
            fields = body.get("fields", {})
            problems = self._field_problems(fields, issue["fields"]["issuetype"]["id"])
            if problems:
                return 400, {"errorMessages": [], "errors": problems}
            self._log_change(issue, self._who(rec), fields)
            issue["fields"].update(fields)
            for op in (body.get("update") or {}).get("labels", []):
                if "add" in op and op["add"] not in issue["labels"]:
                    issue["labels"].append(op["add"])
            issue["version"] += 1
            return 204, None
        if method == "POST" and (mt := m(r"issue/(TRASH-\d+)/comment", path)):
            issue = self.issues.get(mt.group(1))
            if issue is None:
                return 404, {"errorMessages": ["Issue does not exist."], "errors": {}}
            issue["comments"].append({"body": body.get("body")})
            issue["version"] += 1
            return 201, {"id": str(len(issue["comments"]))}
        if method == "GET" and (mt := m(r"issue/(TRASH-\d+)/changelog", path)):
            issue = self.issues.get(mt.group(1))
            if issue is None:
                return 404, {"errorMessages": ["Issue does not exist."], "errors": {}}
            start = int(rec["query"].get("startAt", 0))
            size = int(rec["query"].get("maxResults", 100))
            page = issue["changelog"][start:start + size]
            return 200, {"values": page, "startAt": start, "maxResults": size, "total": len(issue["changelog"]),
                         "isLast": start + size >= len(issue["changelog"])}
        if method == "GET" and path == "search/jql":
            jql = rec["query"].get("jql", "")
            project = re.search(r'project\s*=\s*"?([A-Z][A-Z0-9]*)"?', jql)
            itype = re.search(r'issuetype\s*=\s*"?(\w+)"?', jql)
            rows = [i for i in self.issues.values()
                    if (not project or project.group(1) == "TRASH")
                    and (not itype or itype.group(1) in (i["fields"]["issuetype"]["id"], dict((t["id"], t["name"]) for t in self.types).get(i["fields"]["issuetype"]["id"])))]
            size = int(rec["query"].get("maxResults", 50))
            start = int(rec["query"].get("nextPageToken", 0))
            page = rows[start:start + size]
            out = {"issues": [{"id": i["id"], "key": i["key"], "fields": {"summary": i["fields"].get("summary")}} for i in page],
                   "isLast": start + size >= len(rows)}
            if not out["isLast"]:
                out["nextPageToken"] = str(start + size)
            return 200, out
        return None

    def person_edits(self, key: str, who: str = "A Person", **fields):
        """Change an issue the way a person in the Jira editor would: no request, no check, no snapshot.
        The changelog records the change under that person's name."""
        issue = self.issues[key]
        self._log_change(issue, {"accountId": f"acc-{who.lower().replace(' ', '-')}", "displayName": who}, fields)
        issue["fields"].update(fields)
        issue["version"] += 1

    def person_comments(self, key: str, text: str = "a comment"):
        self.issues[key]["comments"].append({"body": text})
        self.issues[key]["version"] += 1

    # ------------------------------------------------------------------ helpers for tests
    def posts(self, prefix=""):
        return [r for m, r in self.log if m == "POST" and r.removeprefix("3/").startswith(prefix)]

    def methods_used(self):
        return {m for m, _ in self.log}

    def __enter__(self):
        self.fake.__enter__()
        return self

    def __exit__(self, *exc):
        self.fake.__exit__()

    @property
    def gateway(self):
        return self.fake.gateway


def complete_site(**kw):
    """A project where every field config.json declares exists, has a context and is on its screens."""
    site = JiraSite(**kw)
    for name, type_name, sid in [("Phase", "textfield", 21), ("Document Section Reference", "textfield", 21),
                                 ("Relative Complexity Note", "textarea", 21), ("Acceptance Criteria", "textarea", 19),
                                 ("Implementation Prompt", "textarea", 19), ("Technical & Architectural Guardrails", "textarea", 19),
                                 ("Unit & Integration Test Specifications", "textarea", 19)]:
        site.add_field(name, f"{CF}:{type_name}", on_screens=(sid,))
    return site


def the_users_site(**kw):
    """TRASH as left after the renaming walkthrough: only 'Implementation Prompt' still has its exact name."""
    site = JiraSite(**kw)
    text, area = f"{CF}:textfield", f"{CF}:textarea"
    old = [("Phase", text, 10043, 21), ("Document Section Reference", text, 10044, 21),
           ("Relative Complexity Note", area, 10045, 21), ("Acceptance Criteria", area, 10046, 19),
           ("Implementation Prompt", area, 10047, 19), ("Technical & Architectural Guardrails", area, 10048, 19),
           ("Unit & Integration Test Specifications", area, 10049, 19)]
    for name, type_key, number, sid in old:
        fid = f"customfield_{number}"
        site.add_field(name if name == "Implementation Prompt" else fid, type_key, on_screens=(sid,), fid=fid)
    site.next_field = 10050
    return site
