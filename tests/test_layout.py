"""The layout of the code: app.py in the root, the 16 modules in the jwi package (core, access, fields, flows), layered so that
a module only imports from its own group or from a group below it. Paths are compared, never read: no credential is opened."""

import ast
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402

# Lowest layer first: a module may import its own group or any group before it in this list.
GROUPS = {
    "core": ("adf", "keys", "settings", "store"),
    "access": ("jira_client", "jira_payload", "fieldmap"),
    "fields": ("field_discovery", "field_setup", "selfcheck"),
    "flows": ("intake", "epic_flow", "story_flow", "reconcile", "snapshots", "export"),
}
RANK = {group: rank for rank, group in enumerate(GROUPS)}
OLD_NAMES = [name for names in GROUPS.values() for name in names]


def module_files() -> dict:
    """{(group, module): path} for every .py file under jwi except the empty __init__.py files."""
    return {(p.parent.name, p.stem): p for p in sorted((ROOT / "jwi").rglob("*.py")) if p.name != "__init__.py"}


def jwi_imports(path: Path) -> list[tuple[str, str]]:
    return imports_in(path.read_text(encoding="utf-8"), path.name)


def imports_in(source: str, name: str = "source") -> list[tuple[str, str]]:
    """(group, module) of every import of a jwi module in the source; a bare `import jwi.x.y` counts as well."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{name}: relative import"
            parts = (node.module or "").split(".")
            if parts[0] == "jwi" and len(parts) >= 3:
                found.append((parts[1], parts[2]))
            elif parts[0] == "jwi" and len(parts) == 2:
                found += [(parts[1], a.name) for a in node.names]
        elif isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                if parts[0] == "jwi" and len(parts) >= 3:
                    found.append((parts[1], parts[2]))
    return found


class TheTree(unittest.TestCase):
    def test_the_sixteen_modules_are_in_their_groups_and_nowhere_else(self):
        self.assertEqual(sorted(module_files()), sorted((g, m) for g, names in GROUPS.items() for m in names))
        self.assertEqual(len(OLD_NAMES), 16)

    def test_every_package_folder_has_an_init_file(self):
        for folder in [ROOT / "jwi"] + [ROOT / "jwi" / g for g in GROUPS]:
            self.assertTrue((folder / "__init__.py").is_file(), folder.name)

    def test_the_old_module_names_are_gone_from_the_root(self):
        for name in OLD_NAMES:
            self.assertFalse((ROOT / f"{name}.py").exists(), f"{name}.py is still in the root")
            self.assertIsNone(importlib.util.find_spec(name), f"{name} can still be imported by its old name")

    def test_the_root_holds_app_py_and_no_other_python_file(self):
        self.assertEqual(sorted(p.name for p in ROOT.glob("*.py")), ["app.py"])


class TheLayers(unittest.TestCase):
    def test_no_module_imports_a_higher_layer_and_none_imports_app(self):
        checked = 0
        for (group, name), path in module_files().items():
            for target_group, target in jwi_imports(path):
                checked += 1
                self.assertIn(target_group, RANK, f"{name} imports jwi.{target_group}")
                self.assertLessEqual(RANK[target_group], RANK[group], f"{group}/{name} imports upward: {target_group}/{target}")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("import app\n", text.replace("\r\n", "\n"), name)
        self.assertGreaterEqual(checked, 40)  # the real graph has 46 internal import lines: a scan that finds none has broken

    def test_no_import_goes_to_a_module_in_the_wrong_group(self):
        where = {m: g for g, names in GROUPS.items() for m in names}
        for (group, name), path in module_files().items():
            for target_group, target in jwi_imports(path):
                self.assertEqual(where.get(target), target_group, f"{name} imports jwi.{target_group}.{target}")

    def test_the_layer_check_catches_an_upward_import(self):
        # Prove the check is not vacuous: a core module importing a flows module must be seen as upward.
        for source in ("from jwi.flows.export import write", "import jwi.flows.export", "from jwi.flows import export"):
            (target_group, _), = imports_in(source)
            self.assertGreater(RANK[target_group], RANK["core"], source)


class NoPathFromTheModuleLocation(unittest.TestCase):
    def test_no_module_under_jwi_uses___file__or_the_working_folder(self):
        for (group, name), path in module_files().items():
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Name):
                    self.assertNotIn(node.id, ("__file__", "getcwd"), f"{group}/{name} uses {node.id}")
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("getcwd", "cwd", "__file__"), f"{group}/{name} uses .{node.attr}")


class PathsResolveAsBefore(unittest.TestCase):
    def test_the_base_folder_is_the_repository_root(self):
        self.assertEqual(app_module.BASE_DIR, ROOT)
        self.assertEqual(Path(app_module.__file__).resolve(), ROOT / "app.py")
        self.assertEqual(app_module.settings.base_dir, ROOT)

    def test_the_credential_config_database_cache_and_output_paths(self):
        s = Settings(app_module.BASE_DIR)
        self.assertEqual(s.base_dir / ".env.writer", ROOT / ".env.writer")
        self.assertEqual(s.base_dir / ".env.admin", ROOT / ".env.admin")
        self.assertEqual(s.base_dir / "config.json", ROOT / "config.json")
        self.assertEqual(s.database_path, ROOT / "workitems.db")
        self.assertEqual(s.field_ids_path, ROOT / "field_ids.json")
        from jwi.core import settings as settings_module
        from jwi.flows import export
        self.assertEqual((settings_module.WRITER_FILE, settings_module.ADMIN_FILE, settings_module.CONFIG_FILE,
                          settings_module.FIELD_IDS_FILE, settings_module.DATABASE_FILE, export.OUTPUT_DIR),
                         (".env.writer", ".env.admin", "config.json", "field_ids.json", "workitems.db", "output"))
        self.assertEqual(ROOT / export.OUTPUT_DIR, ROOT / "output")

    def test_the_field_map_and_the_guides_are_found_beside_app_py(self):
        self.assertEqual(app_module.FIELD_MAP_PATH, ROOT / "field_map.json")
        self.assertTrue(app_module.FIELD_MAP_PATH.is_file())
        self.assertTrue(app_module.GUIDE_PATH.is_file())
        self.assertTrue(app_module.TEAM_GUIDE_PATH.is_file())

    def test_templates_and_static_are_found_beside_app_py(self):
        flask_app = app_module.app
        self.assertEqual(Path(flask_app.root_path).resolve(), ROOT)
        self.assertEqual((Path(flask_app.root_path) / flask_app.template_folder).resolve(), ROOT / "templates")
        self.assertEqual(Path(flask_app.static_folder).resolve(), ROOT / "static")
        self.assertTrue((ROOT / "templates" / "index.html").is_file())
        self.assertTrue((ROOT / "static" / "api.js").is_file())


class TheAppStillBuilds(unittest.TestCase):
    def test_app_py_builds_the_flask_app_object_and_its_routes(self):
        from flask import Flask
        self.assertIsInstance(app_module.app, Flask)
        self.assertGreaterEqual(len(list(app_module.app.url_map.iter_rules())), 30)


if __name__ == "__main__":
    unittest.main()
