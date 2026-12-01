from pathlib import Path
import tempfile
import unittest

from legacy import assemble


class LegacyAssembly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.generated, self.sdk = root / "generated", root / "sdk"
        self.raw = self.generated / "lib/plaid"
        self.target = self.sdk / "lib/plaid/legacy"
        self.target.mkdir(parents=True)
        banner = "# rubocop:disable all\n# Code generated for the legacy SDK. DO NOT EDIT."
        (self.target / "version.rb").write_text(banner + "\n\nmodule Plaid::Legacy\nend\n")
        (self.target / "retired.rb").write_text("# retired\n")
        self.raw.mkdir(parents=True)
        for name in ("api_client.rb", "configuration.rb", "version.rb", "api/plaid_api.rb", "models/new_model.rb"):
            f = self.raw / name
            f.parent.mkdir(exist_ok=True)
            f.write_text("module Plaid\n  class NewModel\n    TYPE = Plaid::Value\n  end\nend\n")
        (self.generated / "lib/plaid.rb").write_text("require 'plaid/api_client'\nPlaid.autoload :NewModel, 'plaid/models/new_model'\n")

    def test_complete_replacement_updates_namespace_and_removes_retired_models(self):
        assemble(self.generated, self.sdk)
        self.assertFalse((self.target / "retired.rb").exists())
        self.assertIn("TYPE = Plaid::Legacy::Value", (self.target / "models/new_model.rb").read_text())
        entry = (self.sdk / "lib/plaid/legacy.rb").read_text()
        self.assertIn("require 'plaid/legacy/api_client'", entry)
        self.assertIn("Plaid::Legacy.autoload :NewModel, 'plaid/legacy/models/new_model'", entry)

    def test_generated_symlink_aborts_before_replacing_legacy_files(self):
        (self.raw / "linked.rb").symlink_to(self.sdk / "absent")
        with self.assertRaisesRegex(ValueError, "Unexpected entry"):
            assemble(self.generated, self.sdk)
        self.assertTrue((self.target / "retired.rb").exists())


if __name__ == "__main__":
    unittest.main()
