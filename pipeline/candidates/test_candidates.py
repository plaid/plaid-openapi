import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from common import check_index, git, policy, sha256
from node.exports import targets, update_exports
from receive import verify as receiving


class CandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.sdk = self.work / "sdk"
        self.sdk.mkdir()
        git(self.sdk, "init", "-q", "-b", "master")
        git(self.sdk, "config", "user.name", "test")
        git(self.sdk, "config", "user.email", "test@example.invalid")
        self.package = self.sdk / "package.json"
        self.package.write_text(json.dumps({"version": "1.0.0", "exports": {}}))
        git(self.sdk, "add", "-A")
        git(self.sdk, "commit", "-qm", "base")

    def test_version_only_patch_and_protected_controls(self):
        self.package.write_text(json.dumps({"version": "1.1.0", "exports": {}}))
        git(self.sdk, "add", "-A")
        check_index(self.sdk, policy("node"))
        self.package.write_text(json.dumps({"version": "1.1.0", "exports": {}, "scripts": {"build": "different"}}))
        git(self.sdk, "add", "-A")
        with self.assertRaisesRegex(ValueError, "package controls"):
            check_index(self.sdk, policy("node"))
        control = self.sdk / ".github/workflows/change.yml"
        control.parent.mkdir(parents=True)
        control.write_text("name: workflow\n")
        git(self.sdk, "add", "-A")
        with self.assertRaisesRegex(ValueError, "outside generated files"):
            check_index(self.sdk, policy("node"))

    def test_generated_subpath_exports(self):
        before = ["src/api/resources/test/exports.ts"]
        after = before + ["src/api/resources/test/resources/one/exports.ts"]
        exports = {".": "./dist/cjs/index.js", **targets(before)}
        updated = update_exports(exports, before, after)
        self.assertEqual(updated["./test/one"]["default"], "./dist/cjs/api/resources/test/resources/one/exports.js")
        self.assertEqual(update_exports(updated, after, before), exports)
        with self.assertRaisesRegex(ValueError, "maintained npm export"):
            update_exports(exports | {"./test/one": "./maintained.js"}, before, after)

    def test_mode_and_symlink_changes(self):
        link = self.sdk / "src" / "redirect.ts"
        link.parent.mkdir()
        link.symlink_to("../package.json")
        git(self.sdk, "add", "-A")
        with self.assertRaisesRegex(ValueError, "regular source"):
            check_index(self.sdk, policy("node"))

    def signed_input(self, wrong_run=False, damaged=False):
        head = git(self.sdk, "rev-parse", "HEAD").decode().strip()
        self.package.write_text(json.dumps({"version": "1.1.0", "exports": {}}))
        patch_bytes = git(self.sdk, "diff", "--binary", "--full-index")
        git(self.sdk, "restore", "package.json")
        out = self.work / "output"
        def download(artifact, directory, kind):
            if kind == "signature":
                (directory / "candidate.sigstore.json").write_text("{}")
                return
            package = directory / "plaid-1.1.0.tgz"
            package.write_bytes(b"tested package")
            change = directory / "candidate.patch"
            change.write_bytes(patch_bytes)
            manifest = dict(schema_version=1, version="1.1.0", language="node", source_commit="a" * 40,
                            sdk_base=head, package_name=package.name, package_sha256=sha256(package),
                            patch_sha256=sha256(change))
            (directory / "candidate.json").write_text(json.dumps(manifest))
            if damaged:
                package.write_bytes(b"different package")
        run = dict(id=5, run_attempt=1, conclusion="success", event="push", head_branch="master", head_sha="a" * 40,
                   repository={"id": receiving.SOURCE_ID}, head_repository={"id": receiving.SOURCE_ID},
                   path=".github/workflows/generate-node-candidate.yml")
        artifacts = {"artifacts": [{"name": p + "-node", "expired": False} for p in ("candidate", "signature")]}
        cert = {"sourceRepositoryVisibilityAtSigning": "public", "runInvocationURI":
                "https://github.com/plaid/plaid-openapi/actions/runs/" + ("6" if wrong_run else "5") + "/attempts/1"}
        command = subprocess.check_output
        def run_tool(args, *other, **kwargs):
            if args[0] == "gh":
                self.assertEqual(args[:3], ["gh", "attestation", "verify"])
                self.assertIn("--bundle", args)
                self.assertIn(receiving.SIGNER, args)
                return json.dumps([{"verificationResult": {"signature": {"certificate": cert}}}]).encode()
            return command(args, *other, **kwargs)
        with patch.object(receiving, "api", side_effect=[run, artifacts]), patch.object(receiving, "download", download), \
             patch("subprocess.check_output", run_tool):
            return receiving.verify("node", 5, self.sdk, out)

    def test_signed_manifest_stages_patch_on_exact_base(self):
        manifest = self.signed_input()
        self.assertEqual(manifest["version"], "1.1.0")
        self.assertEqual(json.loads(git(self.sdk, "show", ":package.json"))["version"], "1.1.0")
        self.assertEqual(json.loads(self.package.read_text())["version"], "1.0.0")

    def test_other_run_cannot_supply_signature(self):
        with self.assertRaisesRegex(ValueError, "run attempt"):
            self.signed_input(wrong_run=True)

    def test_replaced_package_cannot_enter_pr(self):
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.signed_input(damaged=True)
