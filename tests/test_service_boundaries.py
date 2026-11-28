import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIRECTORY = ROOT / "services"


class ServiceBoundaryTests(unittest.TestCase):
    def test_services_do_not_import_ui_or_legacy_facade(self) -> None:
        forbidden_modules = {"main", "installer", "tkinter"}
        for source_path in SERVICE_DIRECTORY.glob("*.py"):
            tree = ast.parse(source_path.read_text(encoding="utf-8"))
            imported_modules = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported_modules.update(alias.name.split(".", 1)[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_modules.add(node.module.split(".", 1)[0])

            self.assertFalse(
                forbidden_modules.intersection(imported_modules),
                f"{source_path.name} imports a UI or compatibility module",
            )

    def test_main_window_uses_service_modules_not_legacy_facade(self) -> None:
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        imported_modules = {
            node.module.split(".", 1)[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }

        self.assertIn("services", imported_modules)
        self.assertNotIn("installer", imported_modules)


if __name__ == "__main__":
    unittest.main()
