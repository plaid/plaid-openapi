import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from common import check_index, git, policy, sha256, source_patch
import generate as candidate_generate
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

    def test_go_index_allows_generated_files_and_rejects_maintained_edits(self):
        go_sdk = self.work / "go-sdk"
        go_sdk.mkdir()
        git(go_sdk, "init", "-q", "-b", "master")
        git(go_sdk, "config", "user.name", "test")
        git(go_sdk, "config", "user.email", "test@example.invalid")
        (go_sdk / "go.mod").write_text("module github.com/plaid/plaid-go/v51\n\ngo 1.21\n")
        (go_sdk / "internal").mkdir()
        (go_sdk / "internal/caller.go").write_text("package internal\n// github.com/plaid/plaid-go/v51/core\n")
        (go_sdk / "accounts.go").write_text("package plaid\n")
        (go_sdk / "CHANGELOG.md").write_text("# 51.0.0\n")
        git(go_sdk, "add", "-A")
        git(go_sdk, "commit", "-qm", "base")

        (go_sdk / "accounts.go").write_text("package plaid\n// updated\n")
        (go_sdk / "CHANGELOG.md").write_text("# 51.1.0\n# 51.0.0\n")
        git(go_sdk, "add", "-A")
        check_index(go_sdk, policy("go"))

        (go_sdk / "internal/caller.go").write_text("package internal\n// tampered\n")
        git(go_sdk, "add", "-A")
        with self.assertRaisesRegex(ValueError, "outside generated files"):
            check_index(go_sdk, policy("go"))
        git(go_sdk, "restore", "--source=HEAD", "--staged", "--worktree", "internal/caller.go")

        # Major namespace rewrite of maintained Go file is allowed when go.mod advances by 1
        (go_sdk / "go.mod").write_text("module github.com/plaid/plaid-go/v52\n\ngo 1.21\n")
        (go_sdk / "internal/caller.go").write_text("package internal\n// github.com/plaid/plaid-go/v52/core\n")
        git(go_sdk, "add", "-A")
        check_index(go_sdk, policy("go"))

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


class BreakingDetectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.source = self.work / "source"
        self.source.mkdir()
        git(self.source, "init", "-q", "-b", "master")
        git(self.source, "config", "user.name", "test")
        git(self.source, "config", "user.email", "test@example.invalid")

        (self.source / "2020-09-14.yml").write_text("openapi: 3.0.0\ninfo:\n  version: 1.0.0\n")
        (self.source / "fern").mkdir()
        (self.source / "fern/fern.config.json").write_text(json.dumps({"organization": "plaid", "version": "5.134.0"}))
        (self.source / "fern/openapi-overlay.yml").write_text("overlay: 1.0.0\nactions: []\n")
        (self.source / "fern/generators.yml").write_text(
            "api:\n  specs:\n    - openapi: ../2020-09-14.yml\n"
            "groups:\n"
            "  ruby-sdk:\n"
            "    generators:\n"
            "      - name: fernapi/fern-ruby-sdk\n"
            "        version: 1.45.3\n"
            "        config:\n"
            "          maxRetries: 0\n"
            "  ts-sdk:\n"
            "    generators:\n"
            "      - name: fernapi/fern-typescript-node-sdk\n"
            "        version: 3.104.5\n"
        )
        self.rules = {
            "group": "ruby-sdk",
            "generator": "fernapi/fern-ruby-sdk",
            "generator_version": "1.45.3",
            "generator_digest": "sha256:" + "a" * 64,
        }
        policy_path = self.source / "pipeline/candidates/ruby/policy.json"
        policy_path.parent.mkdir(parents=True)
        policy_path.write_text(json.dumps(self.rules))
        git(self.source, "add", "-A")
        git(self.source, "commit", "-qm", "initial")
        self.prev_commit = git(self.source, "rev-parse", "HEAD").decode().strip()

        self.sdk_metadata = {
            "cliVersion": "5.134.0",
            "generatorName": "fernapi/fern-ruby-sdk",
            "generatorVersion": "1.45.3",
            "originGitCommit": self.prev_commit,
        }
        self.gen_work = self.work / "gen"
        self.gen_work.mkdir()
        (self.gen_work / "2020-09-14.yml").write_text("openapi: 3.0.0\ninfo:\n  version: 1.0.1\n")
        (self.gen_work / "fern").mkdir()
        (self.gen_work / "fern/openapi-overlay.yml").write_text("overlay: 1.0.0\nactions: []\n")

    def run_is_breaking(self, *, base_version="54.0.0", next_version="54.1.0", diff_rc=0, rules=None, cli="5.134.0"):
        calls = []
        real_run = subprocess.run

        def fake_run(cmd, *args, **kwargs):
            calls.append(cmd)
            if len(cmd) >= 3 and cmd[2] == "diff":
                return subprocess.CompletedProcess(cmd, diff_rc, "", "")
            if len(cmd) >= 3 and cmd[2] == "ir":
                Path(cmd[3]).write_text("{}")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run(cmd, *args, **kwargs)

        with patch.object(candidate_generate.subprocess, "run", side_effect=fake_run):
            result = candidate_generate.is_breaking_candidate(
                self.source, self.gen_work, "ruby", "ruby-sdk", base_version, next_version,
                self.prev_commit, cli, rules or self.rules, self.sdk_metadata, {},
            )
        return result, calls

    def test_spec_only_non_breaking_change_returns_false(self):
        (self.source / "2020-09-14.yml").write_text("openapi: 3.0.0\ninfo:\n  version: 1.0.1\n")
        git(self.source, "add", "2020-09-14.yml")
        git(self.source, "commit", "-qm", "spec update")
        breaking, calls = self.run_is_breaking(diff_rc=0)
        self.assertFalse(breaking)
        self.assertTrue(any(len(c) >= 3 and c[2] == "diff" for c in calls))

    def test_fern_diff_nonzero_marks_breaking(self):
        breaking, _ = self.run_is_breaking(diff_rc=1)
        self.assertTrue(breaking)

    def test_other_language_group_change_does_not_force_breaking(self):
        text = (self.source / "fern/generators.yml").read_text().replace("3.104.5", "3.105.0")
        (self.source / "fern/generators.yml").write_text(text)
        git(self.source, "add", "fern/generators.yml")
        git(self.source, "commit", "-qm", "bump node generator only")
        breaking, _ = self.run_is_breaking(diff_rc=0)
        self.assertFalse(breaking)

    def test_overlay_change_is_evaluated_by_fern_diff_with_prev_overlay(self):
        new_overlay = "overlay: 1.0.0\nactions: [{target: '$.paths[\"/new\"].post'}]\n"
        (self.source / "fern/openapi-overlay.yml").write_text(new_overlay)
        (self.gen_work / "fern/openapi-overlay.yml").write_text(new_overlay)
        git(self.source, "add", "fern/openapi-overlay.yml")
        git(self.source, "commit", "-qm", "overlay edit")
        seen_overlays = []
        real_run = subprocess.run

        def fake_run(cmd, *args, **kwargs):
            if len(cmd) >= 3 and cmd[2] == "ir":
                seen_overlays.append((self.gen_work / "fern/openapi-overlay.yml").read_text())
                Path(cmd[3]).write_text("{}")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if len(cmd) >= 3 and cmd[2] == "diff":
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run(cmd, *args, **kwargs)

        with patch.object(candidate_generate.subprocess, "run", side_effect=fake_run):
            breaking = candidate_generate.is_breaking_candidate(
                self.source, self.gen_work, "ruby", "ruby-sdk", "54.0.0", "54.1.0",
                self.prev_commit, "5.134.0", self.rules, self.sdk_metadata, {},
            )
        self.assertFalse(breaking)
        self.assertEqual(seen_overlays, [new_overlay, "overlay: 1.0.0\nactions: []\n"])
        self.assertEqual((self.gen_work / "fern/openapi-overlay.yml").read_text(), new_overlay)

    def test_detect_breaking_api_change_distinguishes_api_break_from_input_change(self):
        # Non-spec generation input change sets breaking=True (requires review) but api_breaking=False (does not auto-bump major).
        text = (self.source / "fern/generators.yml").read_text().replace("maxRetries: 0", "maxRetries: 2")
        (self.source / "fern/generators.yml").write_text(text)
        git(self.source, "add", "fern/generators.yml")
        git(self.source, "commit", "-qm", "ruby config edit")
        breaking, api_breaking = candidate_generate.detect_breaking_api_change(
            self.source, self.gen_work, "ruby", "ruby-sdk",
            self.prev_commit, "5.134.0", self.rules, self.sdk_metadata, {},
        )
        self.assertTrue(breaking)
        self.assertFalse(api_breaking)

    def test_detect_breaking_api_change_marks_fern_diff_failure_as_api_breaking(self):
        real_run = subprocess.run

        def fake_run(cmd, *args, **kwargs):
            if len(cmd) >= 3 and cmd[2] == "ir":
                Path(cmd[3]).write_text("{}")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if len(cmd) >= 3 and cmd[2] == "diff":
                return subprocess.CompletedProcess(cmd, 1, "", 'Object property "foo" was removed.\n')
            return real_run(cmd, *args, **kwargs)

        with patch.object(candidate_generate.subprocess, "run", side_effect=fake_run):
            breaking, api_breaking = candidate_generate.detect_breaking_api_change(
                self.source, self.gen_work, "ruby", "ruby-sdk",
                self.prev_commit, "5.134.0", self.rules, self.sdk_metadata, {},
            )
        self.assertTrue(breaking)
        self.assertTrue(api_breaking)

    def test_cli_version_change_forces_breaking(self):
        (self.source / "fern/fern.config.json").write_text(json.dumps({"organization": "plaid", "version": "5.135.0"}))
        git(self.source, "add", "fern/fern.config.json")
        git(self.source, "commit", "-qm", "cli bump")
        breaking, _ = self.run_is_breaking(diff_rc=0, cli="5.135.0")
        self.assertTrue(breaking)

    def test_generator_digest_change_in_policy_forces_breaking(self):
        updated = dict(self.rules, generator_digest="sha256:" + "b" * 64)
        (self.source / "pipeline/candidates/ruby/policy.json").write_text(json.dumps(updated))
        git(self.source, "add", "pipeline/candidates/ruby/policy.json")
        git(self.source, "commit", "-qm", "digest bump")
        breaking, _ = self.run_is_breaking(diff_rc=0, rules=updated)
        self.assertTrue(breaking)

    def test_language_generator_config_change_forces_breaking(self):
        text = (self.source / "fern/generators.yml").read_text().replace("maxRetries: 0", "maxRetries: 2")
        (self.source / "fern/generators.yml").write_text(text)
        git(self.source, "add", "fern/generators.yml")
        git(self.source, "commit", "-qm", "ruby config edit")
        breaking, _ = self.run_is_breaking(diff_rc=0)
        self.assertTrue(breaking)

    def test_go_settings_change_forces_breaking(self):
        settings_path = self.source / "pipeline/generation/settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(json.dumps({"cli_version": "5.193.2", "go_floor": "1.21.13"}))
        go_policy = {
            "group": "go-sdk",
            "generator": "fernapi/fern-go-sdk",
            "generator_version": "1.70.3",
            "generator_digest": "sha256:" + "a" * 64,
        }
        go_policy_path = self.source / "pipeline/candidates/go/policy.json"
        go_policy_path.parent.mkdir(parents=True)
        go_policy_path.write_text(json.dumps(go_policy))
        gen_yml = (self.source / "fern/generators.yml").read_text() + (
            "  go-sdk:\n    generators:\n      - name: fernapi/fern-go-sdk\n        version: 1.70.3\n"
        )
        (self.source / "fern/generators.yml").write_text(gen_yml)
        git(self.source, "add", "-A")
        git(self.source, "commit", "-qm", "add go settings")
        prev = git(self.source, "rev-parse", "HEAD").decode().strip()
        meta = {"cliVersion": "5.193.2", "generatorName": "fernapi/fern-go-sdk", "generatorVersion": "1.70.3"}
        self.assertFalse(candidate_generate.generation_inputs_changed(
            self.source, prev, "go", "go-sdk", "5.193.2", go_policy, meta,
        ))
        settings_path.write_text(json.dumps({"cli_version": "5.193.2", "go_floor": "1.22.0"}))
        git(self.source, "add", str(settings_path))
        git(self.source, "commit", "-qm", "bump go_floor")
        self.assertTrue(candidate_generate.generation_inputs_changed(
            self.source, prev, "go", "go-sdk", "5.193.2", go_policy, meta,
        ))
        # Reset settings and verify Go still treats overlay edits as breaking (apidiff checks signatures only).
        settings_path.write_text(json.dumps({"cli_version": "5.193.2", "go_floor": "1.21.13"}))
        (self.source / "fern/openapi-overlay.yml").write_text("overlay: 1.0.0\nactions: [changed]\n")
        git(self.source, "add", str(settings_path), "fern/openapi-overlay.yml")
        git(self.source, "commit", "-qm", "edit overlay for go")
        self.assertTrue(candidate_generate.generation_inputs_changed(
            self.source, prev, "go", "go-sdk", "5.193.2", go_policy, meta,
        ))

    def _enum_ir(self, values, *, name="WebhookCode", type_id="type_sandbox:WebhookCode",
                 default=None, availability=None, forward_compatible=None, value_availability=None):
        return {
            "types": {
                type_id: {
                    "name": {"name": name, "typeId": type_id},
                    "availability": availability,
                    "shape": {
                        "_type": "enum",
                        "default": default,
                        "forwardCompatible": forward_compatible,
                        "values": [{"name": v, "availability": value_availability, "docs": None} for v in values],
                    },
                }
            }
        }

    def test_additive_enum_only_is_non_breaking(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        base_ir.write_text(json.dumps(self._enum_ir(["A", "B"])))
        head_ir.write_text(json.dumps(self._enum_ir(["A", "B", "C"])))
        output = (
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
            '╭──────────────────────────────────╮\n'
            '│        Upgrades available        │\n'
            '╰──────────────────────────────────╯\n'
        )
        self.assertTrue(candidate_generate.fern_diff_only_additive_enums(output, base_ir, head_ir))

    def test_removed_or_renamed_enum_value_remains_breaking(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        base_ir.write_text(json.dumps(self._enum_ir(["A", "B"])))
        head_ir.write_text(json.dumps(self._enum_ir(["A", "C", "D"])))
        output = 'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(output, base_ir, head_ir))

    def test_non_enum_or_mixed_fern_diff_errors_remain_breaking(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        base_ir.write_text(json.dumps(self._enum_ir(["A", "B"])))
        head_ir.write_text(json.dumps(self._enum_ir(["A", "B", "C"])))
        mixed = (
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
            'Object property "foo" was removed.\n'
        )
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(mixed, base_ir, head_ir))
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums("", base_ir, head_ir))
        # Non-enum shape fails closed even if message matches
        non_enum = {"types": {"type_sandbox:WebhookCode": {"name": {"name": "WebhookCode"}, "shape": {"_type": "object"}}}}
        base_ir.write_text(json.dumps(non_enum))
        head_ir.write_text(json.dumps(non_enum))
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n', base_ir, head_ir
        ))

    def test_dict_shaped_enum_names_and_wire_value_collisions(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        a = {"wireValue": "not-started", "name": "NotStarted"}
        b = {"wireValue": "in-progress", "name": "InProgress"}
        c = {"wireValue": "completed", "name": "Completed"}
        base_ir.write_text(json.dumps(self._enum_ir([a, b])))
        head_ir.write_text(json.dumps(self._enum_ir([a, b, c])))
        err = 'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
        self.assertTrue(candidate_generate.fern_diff_only_additive_enums(err, base_ir, head_ir))

        # Renaming name while keeping wireValue fails closed
        b_renamed = {"wireValue": "in-progress", "name": "Running"}
        head_ir.write_text(json.dumps(self._enum_ir([a, b_renamed, c])))
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(err, base_ir, head_ir))

        # Duplicate wireValue with distinct name fails closed
        dup_wire = {"wireValue": "not-started", "name": "NotStartedAlias"}
        head_ir.write_text(json.dumps(self._enum_ir([a, b, dup_wire])))
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(err, base_ir, head_ir))

    def test_ansi_upgrade_box_passes_and_unclosed_or_non_upgrade_box_fails_closed(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        base_ir.write_text(json.dumps(self._enum_ir(["A", "B"])))
        head_ir.write_text(json.dumps(self._enum_ir(["A", "B", "C"])))

        ansi_box = (
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
            '\x1b[33m                      ╭──────────────────────────────────╮\x1b[39m\n'
            '\x1b[33m                      │        Upgrades available        │\x1b[39m\n'
            '\x1b[33m                      ╰──────────────────────────────────╯\x1b[39m\n'
        )
        self.assertTrue(candidate_generate.fern_diff_only_additive_enums(ansi_box, base_ir, head_ir))

        unclosed = (
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
            '╭──────────────────────────────────╮\n'
            '│        Upgrades available        │\n'
            'Endpoint "foo" was removed.\n'
        )
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(unclosed, base_ir, head_ir))

        non_upgrade_box = (
            'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
            '╭──────────────────────────────────╮\n'
            '│   Some other CLI error message   │\n'
            '╰──────────────────────────────────╯\n'
        )
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(non_upgrade_box, base_ir, head_ir))

    def test_enum_metadata_mutations_fail_closed(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        err = 'Type "type_sandbox:WebhookCode" has an incompatible change.\n'
        base_ir.write_text(json.dumps(self._enum_ir(["A", "B"], default="A", forward_compatible=False)))

        for kwargs in (
            {"default": "B", "forward_compatible": False},
            {"default": "A", "forward_compatible": True},
            {"default": "A", "forward_compatible": False, "availability": {"status": "DEPRECATED"}},
            {"default": "A", "forward_compatible": False, "name": "OtherWebhookCode"},
            {"default": "A", "forward_compatible": False, "value_availability": {"status": "DEPRECATED"}},
        ):
            head_ir.write_text(json.dumps(self._enum_ir(["A", "B", "C"], **kwargs)))
            self.assertFalse(candidate_generate.fern_diff_only_additive_enums(err, base_ir, head_ir))

    def test_multiple_enums_and_non_one_exit_code(self):
        base_ir = self.work / "base.json"
        head_ir = self.work / "head.json"
        b1 = self._enum_ir(["A"], type_id="type_a:One", name="One")["types"]
        b2 = self._enum_ir(["X"], type_id="type_b:Two", name="Two")["types"]
        h1 = self._enum_ir(["A", "B"], type_id="type_a:One", name="One")["types"]
        h2 = self._enum_ir(["X", "Y"], type_id="type_b:Two", name="Two")["types"]
        base_ir.write_text(json.dumps({"types": {**b1, **b2}}))
        head_ir.write_text(json.dumps({"types": {**h1, **h2}}))
        both = (
            'Type "type_a:One" has an incompatible change.\n'
            'Type "type_b:Two" has an incompatible change.\n'
        )
        self.assertTrue(candidate_generate.fern_diff_only_additive_enums(both, base_ir, head_ir))

        h2_removed = self._enum_ir(["Y", "Z"], type_id="type_b:Two", name="Two")["types"]
        head_ir.write_text(json.dumps({"types": {**h1, **h2_removed}}))
        self.assertFalse(candidate_generate.fern_diff_only_additive_enums(both, base_ir, head_ir))

        # Non-1 exit code (e.g. crash/OOM 137) never waives breaking even with additive-enum stderr
        real_run = subprocess.run
        def fake_crash(cmd, *args, **kwargs):
            if len(cmd) >= 3 and cmd[2] == "diff":
                return subprocess.CompletedProcess(cmd, 137, "", 'Type "type_sandbox:WebhookCode" has an incompatible change.\n')
            if len(cmd) >= 3 and cmd[2] == "ir":
                ir = self._enum_ir(["A", "B"] if "base-ir" in cmd[3] else ["A", "B", "C"])
                Path(cmd[3]).write_text(json.dumps(ir))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run(cmd, *args, **kwargs)

        with patch.object(candidate_generate.subprocess, "run", side_effect=fake_crash):
            self.assertTrue(candidate_generate.is_breaking_candidate(
                self.source, self.gen_work, "ruby", "ruby-sdk", "54.0.0", "54.1.0",
                self.prev_commit, "5.134.0", self.rules, self.sdk_metadata, {},
            ))
