from pathlib import Path
import subprocess
import tempfile
import unittest

from changelog import extract_oas_notes, update_sdk_changelog


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.source = root / "source"
        self.sdk = root / "sdk"
        self.source.mkdir()
        self.sdk.mkdir()
        git(self.source, "init", "-q", "-b", "master")
        git(self.source, "config", "user.name", "Test")
        git(self.source, "config", "user.email", "test@example.invalid")
        (self.source / "2020-09-14.yml").write_text("openapi: 3.0.0\ninfo:\n  version: 2020-09-14_1.822.2\n")
        (self.source / "CHANGELOG.md").write_text("### 2020-09-14_1.822.2\n\n- Old change.\n")
        git(self.source, "add", ".")
        git(self.source, "commit", "-qm", "old spec")
        self.old_sha = git(self.source, "rev-parse", "HEAD")
        (self.sdk / "CHANGELOG.md").write_text("Intro.\n\n# 48.0.0\n- Updating to OAS 2020-09-14_1.822.2\n")

    def test_inlines_openapi_notes_when_spec_version_advances(self):
        (self.source / "2020-09-14.yml").write_text("openapi: 3.0.0\ninfo:\n  version: 2020-09-14_1.824.0\n")
        (self.source / "CHANGELOG.md").write_text(
            "### 2020-09-14_1.824.0\n\n- Add field B.\n\n"
            "### 2020-09-14_1.823.0\n\n- Add field A.\n\n"
            "### 2020-09-14_1.822.2\n\n- Old change.\n"
        )
        git(self.source, "add", ".")
        git(self.source, "commit", "-qm", "new spec")
        new_sha = git(self.source, "rev-parse", "HEAD")

        update_sdk_changelog(self.sdk, self.source, "48.0.0", "48.1.0", new_sha, self.old_sha)
        updated = (self.sdk / "CHANGELOG.md").read_text()
        self.assertIn("# 48.1.0\n- Update both clients to [OpenAPI 2020-09-14_1.824.0]", updated)
        self.assertIn("## OpenAPI Schema Changes\n### 2020-09-14_1.824.0\n\n- Add field B.\n\n### 2020-09-14_1.823.0\n\n- Add field A.\n\n# 48.0.0\n", updated)
        self.assertNotIn("- Old change.", updated)

    def test_omits_schema_section_when_spec_version_is_unchanged(self):
        update_sdk_changelog(self.sdk, self.source, "48.0.0", "48.1.0", self.old_sha, self.old_sha)
        updated = (self.sdk / "CHANGELOG.md").read_text()
        self.assertIn("# 48.1.0\n- Update both clients to [OpenAPI 2020-09-14_1.822.2]", updated)
        self.assertNotIn("## OpenAPI Schema Changes", updated)

    def test_extract_handles_missing_headings_safely(self):
        self.assertEqual(extract_oas_notes("### 2020-09-14_1.824.0\n- x\n", "2020-09-14_1.999.0", "2020-09-14_1.824.0"), "")


if __name__ == "__main__":
    unittest.main()
