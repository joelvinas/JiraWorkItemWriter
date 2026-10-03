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

        if method == "GET":
            if path == "field":
                return 200, [f for f in self.fields if f["id"] not in self.hidden_from_list]
            if path == "mypermissions":
                return 200, {"permissions": {"ADMINISTER": {"havePermission": admin}}}
            if path == "myself":
                name = "Interim Site Admin" if self._caller(rec) == ADMIN_EMAIL else "Story-Writer-Bot"
                return 200, {"displayName": name, "accountType": "app"}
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
