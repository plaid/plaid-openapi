from pathlib import Path
import tempfile
import unittest

from legacy import assemble, prepare_python_spec


class PythonLegacyAssembly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.generated, self.sdk = root / "generated", root / "sdk"
        self.raw = self.generated / "plaid"
        self.target = self.sdk / "src/plaid/legacy"
        self.target.mkdir(parents=True)
        (self.target / "retired.py").write_text("# retired\n")
        self.raw.mkdir(parents=True)
        (self.raw / "__init__.py").write_text("from plaid.api_client import ApiClient\n")
        (self.raw / "configuration.py").write_text("import plaid\n")
        (self.raw / "api_client.py").write_text(
            "class ApiClient:\n    def __init__(self):\n        self.user_agent = 'Plaid Python v47.0.0'\n"
        )
        (self.raw / "api").mkdir()
        (self.raw / "api/plaid_api.py").write_text(
            "from plaid.model.item import Item\nURL = 'https://plaid.com/docs'\n"
        )
        (self.raw / "model").mkdir()
        (self.raw / "model/item.py").write_text("class Item: pass\n")

    def test_rewrites_namespace_user_agent_and_removes_retired_files(self):
        assemble(self.generated, self.sdk, "48.1.0")
        self.assertFalse((self.target / "retired.py").exists())
        self.assertIn("from plaid.legacy.api_client import ApiClient", (self.target / "__init__.py").read_text())
        self.assertIn("import plaid.legacy", (self.target / "configuration.py").read_text())
        self.assertIn("https://plaid.com/docs", (self.target / "api/plaid_api.py").read_text())
        self.assertIn("Plaid Python v48.1.0 (Legacy)", (self.target / "api_client.py").read_text())

    def test_prepares_nullable_single_ref_all_of(self):
        doc = {
            "components": {
                "schemas": {
                    "Target": {"type": "object"},
                    "Holder": {
                        "type": "object",
                        "properties": {
                            "field": {"allOf": [{"$ref": "#/components/schemas/Target"}], "nullable": True}
                        },
                    },
                }
            }
        }
        prepared = prepare_python_spec(doc)
        self.assertEqual(
            prepared["components"]["schemas"]["Holder"]["properties"]["field"],
            {"$ref": "#/components/schemas/Target"},
        )
        self.assertTrue(prepared["components"]["schemas"]["Target"]["nullable"])

    def test_rejects_symlinks(self):
        (self.raw / "linked.py").symlink_to(self.sdk / "absent")
        with self.assertRaisesRegex(ValueError, "symlink"):
            assemble(self.generated, self.sdk, "48.1.0")
        self.assertTrue((self.target / "retired.py").exists())


if __name__ == "__main__":
    unittest.main()
