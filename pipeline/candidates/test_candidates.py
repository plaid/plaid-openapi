import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from common import check_index, git, policy, sha256, source_patch
from receive import evidence
from receive.verify_merged import verify_merged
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

    def test_python_and_java_package_controls_only_allow_version_bumps(self):
        pyproject = self.sdk / "pyproject.toml"
        pyproject.write_text('[tool.poetry]\nname = "plaid-python"\nversion = "48.0.0"\n')
        build_gradle = self.sdk / "build.gradle"
        build_gradle.write_text("group = 'com.plaid'\n\nversion = '49.0.0'\n\npublishing {\n    publications {\n        maven(MavenPublication) {\n            version = '49.0.0'\n        }\n    }\n}\n")
        git(self.sdk, "add", "pyproject.toml", "build.gradle")
        git(self.sdk, "commit", "-qm", "py and java manifests")

        pyproject.write_text('[tool.poetry]\nname = "plaid-python"\nversion = "48.1.0"\n')
        git(self.sdk, "add", "pyproject.toml")
        check_index(self.sdk, policy("python"))
        pyproject.write_text('[tool.poetry]\nname = "other"\nversion = "48.1.0"\n')
        git(self.sdk, "add", "pyproject.toml")
        with self.assertRaisesRegex(ValueError, "Python package controls"):
            check_index(self.sdk, policy("python"))
        git(self.sdk, "restore", "--source=HEAD", "--staged", "--worktree", "pyproject.toml")

        build_gradle.write_text("group = 'com.plaid'\n\nversion = '49.1.0'\n\npublishing {\n    publications {\n        maven(MavenPublication) {\n            version = '49.1.0'\n        }\n    }\n}\n")
        git(self.sdk, "add", "build.gradle")
        check_index(self.sdk, policy("java"))
        build_gradle.write_text("group = 'com.evil'\n\nversion = '49.1.0'\n\npublishing {\n    publications {\n        maven(MavenPublication) {\n            version = '49.1.0'\n        }\n    }\n}\n")
        git(self.sdk, "add", "build.gradle")
        with self.assertRaisesRegex(ValueError, "Java package controls"):
            check_index(self.sdk, policy("java"))

    def signed_input(self, wrong_run=False, damaged=False):
        head = git(self.sdk, "rev-parse", "HEAD").decode().strip()
        self.package.write_text(json.dumps({"version": "1.1.0", "exports": {}}))
        git(self.sdk, "add", "package.json")
        patch_bytes = source_patch(self.sdk)
        tree = git(self.sdk, "write-tree").decode().strip()
        git(self.sdk, "restore", "--source=HEAD", "--staged", "--worktree", "package.json")
        out = self.work / "output"
        def download(artifact, directory, kind):
            if kind == "signature":
                (directory / "candidate.sigstore.json").write_text("{}")
                return
            package = directory / "plaid-1.1.0.tgz"
            package.write_bytes(b"tested package")
            change = directory / "candidate.patch"
            change.write_bytes(patch_bytes)
            manifest = dict(schema_version=2, version="1.1.0", language="node", source_commit="a" * 40,
                            sdk_base=head, sdk_tree=tree, package_name=package.name, package_sha256=sha256(package),
                            patch_sha256=sha256(change))
            (directory / "candidate.json").write_text(json.dumps(manifest))
            if damaged:
                package.write_bytes(b"different package")
        run = dict(id=5, run_attempt=1, conclusion="success", event="push", head_branch="master", head_sha="a" * 40,
                   repository={"id": receiving.SOURCE_ID}, head_repository={"id": receiving.SOURCE_ID},
                   path=".github/workflows/generate-node-candidate.yml")
        artifacts = {"artifacts": [{"name": p + "-node", "expired": False} for p in ("candidate", "signature")]}
        with patch.object(receiving, "api", side_effect=[run, artifacts]), patch.object(receiving, "download", download), \
             patch("subprocess.check_output", self.signed_proof(wrong_run)):
            return receiving.verify("node", 5, self.sdk, out)

    def signed_proof(self, wrong_run=False):
        uri = "https://github.com/plaid/plaid-openapi/actions/runs/" + ("6" if wrong_run else "5") + "/attempts/1"
        cert = dict(sourceRepositoryVisibilityAtSigning="public", runInvocationURI=uri)
        predicate = {"buildDefinition": {
            "externalParameters": {"workflow": dict(repository="https://github.com/plaid/plaid-openapi",
                                                   path=".github/workflows/generate-node-candidate.yml", ref="refs/heads/master")},
            "internalParameters": {"github": {"event_name": "push"}}},
            "runDetails": {"metadata": {"invocationId": uri}}}
        command = subprocess.check_output
        def run_tool(args, *other, **kwargs):
            if args[0] == "gh":
                self.assertEqual(args[:3], ["gh", "attestation", "verify"])
                self.assertIn("--bundle", args)
                self.assertIn(evidence.SIGNER, args)
                return json.dumps([{"verificationResult": {"signature": {"certificate": cert},
                                                           "statement": {"predicate": predicate}}}]).encode()
            return command(args, *other, **kwargs)
        return run_tool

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

    def commit_candidate(self):
        self.signed_input()
        git(self.sdk, "commit", "-qm", "approved candidate")
        return git(self.sdk, "rev-parse", "HEAD").decode().strip()

    def test_merged_candidate_survives_expiry_on_first_and_later_releases(self):
        # A previous release's receipt is part of the new signed base, and must
        # be restored exactly when reconstructing the tested tree.
        prior = self.sdk / evidence.PROOF
        prior.mkdir(parents=True)
        for filename in evidence.FILES:
            (prior / filename).write_text("previous release proof")
        git(self.sdk, "add", "-A")
        git(self.sdk, "commit", "-qm", "previous release")
        merged = self.commit_candidate()
        with patch.object(receiving, "api", side_effect=AssertionError("Actions runs and artifacts have expired")), \
             patch("subprocess.check_output", self.signed_proof()):
            m = verify_merged("node", 5, self.sdk, merged, self.work / "after-expiry")
        self.assertEqual(m["sdk_base"], git(self.sdk, "rev-parse", "HEAD^").decode().strip())

    def test_first_release_reconstructs_without_proof_directory_in_the_base(self):
        merged = self.commit_candidate()
        with patch("subprocess.check_output", self.signed_proof()):
            verify_merged("node", 5, self.sdk, merged, self.work / "first-release")

    def test_unattested_merged_change_is_rejected_after_expiry(self):
        self.commit_candidate()
        git(self.sdk, "restore", "--worktree", ".")
        self.package.write_text('{"version":"2.0.0","exports":{}}')
        git(self.sdk, "add", "package.json")
        git(self.sdk, "commit", "--amend", "--no-edit", "-q")
        merged = git(self.sdk, "rev-parse", "HEAD").decode().strip()
        with patch("subprocess.check_output", self.signed_proof()), self.assertRaisesRegex(ValueError, "source tree differs"):
            verify_merged("node", 5, self.sdk, merged, self.work / "modified")

    def test_extra_evidence_file_cannot_bypass_the_source_allowlist(self):
        self.commit_candidate()
        git(self.sdk, "restore", "--worktree", ".")
        (self.sdk / evidence.PROOF / "extra").write_text("unexpected")
        git(self.sdk, "add", str(self.sdk / evidence.PROOF))
        git(self.sdk, "commit", "--amend", "--no-edit", "-q")
        merged = git(self.sdk, "rev-parse", "HEAD").decode().strip()
        with self.assertRaisesRegex(ValueError, "Unexpected path"):
            verify_merged("node", 5, self.sdk, merged, self.work / "extra")
