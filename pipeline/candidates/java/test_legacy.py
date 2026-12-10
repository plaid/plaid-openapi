from pathlib import Path
import tempfile
import unittest

from legacy import assemble, prepare_java_spec


class JavaLegacyAssembly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.generated, self.sdk = root / "generated", root / "sdk"
        self.raw = self.generated / "src/main/java/com/plaid/client"
        self.target = self.sdk / "src/main/java/com/plaid/client/legacy"
        self.target.mkdir(parents=True)
        (self.target / "Retired.java").write_text("// retired\n")
        (self.raw / "request").mkdir(parents=True)
        (self.raw / "model").mkdir(parents=True)
        (self.raw / "ApiClient.java").write_text(
            'package com.plaid.client;\n'
            '@javax.annotation.Generated(value = "org.openapitools.codegen.languages.JavaClientCodegen", date = "2026-01-01")\n'
            'public class ApiClient { String ua = "Plaid Java v48.0.0"; }\n'
        )
        (self.raw / "request/PlaidApi.java").write_text("package com.plaid.client.request;\nimport com.plaid.client.model.Item;\n")
        (self.raw / "model/Item.java").write_text("package com.plaid.client.model;\npublic class Item {}\n")

    def test_rewrites_package_user_agent_strips_date_and_removes_retired(self):
        assemble(self.generated, self.sdk, "49.1.0")
        self.assertFalse((self.target / "Retired.java").exists())
        api_client = (self.target / "ApiClient.java").read_text()
        self.assertIn("package com.plaid.client.legacy;", api_client)
        self.assertIn('"Plaid Java v49.1.0 (Legacy)"', api_client)
        self.assertNotIn("date =", api_client)
        self.assertIn("import com.plaid.client.legacy.model.Item;", (self.target / "request/PlaidApi.java").read_text())

    def test_prepares_open_objects_and_one_of_interfaces(self):
        doc = {
            "components": {
                "schemas": {
                    "Branch": {"type": "object", "additionalProperties": True},
                    "Union": {"x-plaid-sdk-one-of-interface": True, "oneOf": [{"$ref": "#/components/schemas/Branch"}]},
                }
            }
        }
        prepared, exact = prepare_java_spec(doc)
        self.assertTrue(exact)
        self.assertNotIn("additionalProperties", prepared["components"]["schemas"]["Branch"])
        self.assertTrue(prepared["components"]["schemas"]["Union"]["x-is-one-of-interface"])
        self.assertEqual(prepared["components"]["schemas"]["Branch"]["x-implements"], ["Union"])

    def test_rejects_symlinks(self):
        (self.raw / "Link.java").symlink_to(self.sdk / "absent")
        with self.assertRaisesRegex(ValueError, "symlink"):
            assemble(self.generated, self.sdk, "49.1.0")
        self.assertTrue((self.target / "Retired.java").exists())


if __name__ == "__main__":
    unittest.main()
