"""The admin credential (.env.admin) is read only where the notes and guides say: the Setup page's plan and apply routes,
and the Self-check page's read-only admin check. The Epic and Story flows and their routes never reference it."""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Routes of the Epic and Story flows, and the helpers they use. None of them may touch the admin credential.
FLOW_PREFIXES = ("/api/epics/", "/api/stories/")
FLOW_ROUTES = ("/api/generate", "/api/send", "/api/forget", "/api/fields/check")
FLOW_HELPERS = {"epic_session", "story_session", "pick_epic", "pick_story", "gate_error", "registered_issue", "not_found_note",
                "field_cache", "specs_for", "run_field_check", "field_map", "protect", "safe_responses", "hand_out_the_token"}
FLOW_MODULES = ("epic_flow", "story_flow", "reconcile", "export", "snapshots", "intake", "keys", "store", "adf", "jira_payload",
                "fieldmap", "field_discovery", "jira_client")
# Where the admin credential IS read, as the notes and guides say.
ADMIN_USERS = {"admin_client", "selfcheck_admin", "setup_plan_route", "setup_apply_route"}


def source_path(name: str) -> Path:
    """The one file that holds module `name`: jwi/<group>/<name>.py."""
    found = sorted((ROOT / "jwi").glob(f"*/{name}.py"))
    assert len(found) == 1, (name, found)
    return found[0]


def imports_setup_or_selfcheck(tree) -> list[str]:
    """Imports of the Setup or Self-check code, by the last dotted component, so `from jwi.fields.field_setup import x` counts."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            found += [n for n in names if n.split(".")[-1] in ("field_setup", "selfcheck")]
    return found


def uses_admin(node) -> list[str]:
    found = []
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and n.attr in ("admin", "admin_creds", "admin_credentials"):
            found.append(f"attribute .{n.attr}")
        elif isinstance(n, ast.Name) and n.id in ("admin", "admin_client", "ADMIN_FILE"):
            found.append(f"name {n.id}")
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and ".env.admin" in n.value:
            found.append("the string .env.admin")
    return found


def route_paths(fn: ast.FunctionDef) -> list[str]:
    paths = []
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ("get", "post") and d.args \
                and isinstance(d.args[0], ast.Constant):
            paths.append(d.args[0].value)
    return paths


class WhoReadsTheAdminCredential(unittest.TestCase):
    def setUp(self):
        self.tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
        self.functions = [n for n in self.tree.body if isinstance(n, ast.FunctionDef)]

    def test_the_epic_and_story_routes_and_their_helpers_never_reference_the_admin_credential(self):
        checked = []
        for fn in self.functions:
            paths = route_paths(fn)
            is_flow = fn.name in FLOW_HELPERS or any(p.startswith(FLOW_PREFIXES) or p in FLOW_ROUTES for p in paths)
            if is_flow:
                checked.append(fn.name)
                self.assertEqual(uses_admin(fn), [], f"{fn.name} references the admin credential")
        for name in ("epics_create", "epics_update", "stories_create", "stories_create_all", "stories_links", "stories_update", "send", "generate"):
            self.assertIn(name, checked, f"{name} was not checked: the test no longer finds it")
        self.assertGreaterEqual(len(checked), 25)

    def test_the_flow_modules_never_reference_it_either(self):
        for name in FLOW_MODULES:
            tree = ast.parse(source_path(name).read_text(encoding="utf-8"))
            self.assertEqual(uses_admin(tree), [], f"{name}.py references the admin credential")
            self.assertEqual(imports_setup_or_selfcheck(tree), [], f"{name}.py imports the Setup or Self-check code")

    def test_the_import_check_is_not_vacuous(self):
        for source in ("import jwi.fields.field_setup", "from jwi.fields.field_setup import apply", "from jwi.fields import field_setup",
                       "from jwi.fields.selfcheck import installation", "import field_setup"):
            self.assertNotEqual(imports_setup_or_selfcheck(ast.parse(source)), [], source)
        for source in ("from jwi.fields.field_discovery import discover", "import jwi.core.store"):
            self.assertEqual(imports_setup_or_selfcheck(ast.parse(source)), [], source)

    def test_in_app_py_only_the_setup_routes_and_the_self_check_admin_route_use_it(self):
        users = {fn.name for fn in self.functions if uses_admin(fn)}
        self.assertEqual(users, ADMIN_USERS)

    def test_the_setup_routes_reach_it_only_through_admin_client(self):
        for fn in self.functions:
            if fn.name in ("setup_plan_route", "setup_apply_route"):
                self.assertEqual(sorted(set(uses_admin(fn))), ["name admin_client"], fn.name)

    def test_settings_admin_is_called_in_exactly_two_functions_of_app_py(self):
        callers = {fn.name for fn in self.functions if any(isinstance(n, ast.Attribute) and n.attr == "admin" for n in ast.walk(fn))}
        self.assertEqual(callers, {"admin_client", "selfcheck_admin"})


if __name__ == "__main__":
    unittest.main()
