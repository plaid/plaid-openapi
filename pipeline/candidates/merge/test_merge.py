import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import merge


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class AutoMergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sdk = Path(self.tmp.name) / 'sdk'
        self.sdk.mkdir()
        git(self.sdk, "init", "-q", "-b", "master")
        git(self.sdk, "config", "user.name", "Test")
        git(self.sdk, "config", "user.email", "test@example.invalid")
        (self.sdk / 'pyproject.toml').write_text('[tool.poetry]\nname = "plaid-python"\nversion = "48.0.0"\n')
        git(self.sdk, "add", ".")
        git(self.sdk, "commit", "-qm", "base")
        self.base = git(self.sdk, "rev-parse", "HEAD")

    def test_branch_controls_require_strict_ci_and_pr_only_bypass_ruleset(self):
        protection = {
            "required_status_checks": {
                "strict": True,
                "contexts": ["build"],
                "checks": [{"context": "build", "app_id": 15368}],
            },
            "required_pull_request_reviews": None,
        }
        effective = [{"type": "pull_request", "ruleset_id": 42}]
        ruleset = {
            "id": 42, "source_type": "Repository", "source": "plaid/plaid-python",
            "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": ["refs/heads/master"], "exclude": []}},
            "rules": [{"type": "pull_request", "parameters": {"required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True}}],
            "current_user_can_bypass": "pull_requests_only",
        }
        with patch.object(merge, "api", side_effect=[protection, effective, ruleset]):
            merge.check_branch_controls("plaid/plaid-python", "42", token="tok")

        bad_ruleset = dict(ruleset, current_user_can_bypass='always')
        with patch.object(merge, "api", side_effect=[protection, effective, bad_ruleset]):
            with self.assertRaisesRegex(ValueError, "pull_requests_only"):
                merge.check_branch_controls("plaid/plaid-python", "42", token="tok")

        classic_review = dict(protection, required_pull_request_reviews={'required_approving_review_count': 1})
        with patch.object(merge, "api", return_value=classic_review):
            with self.assertRaisesRegex(ValueError, "repository ruleset"):
                merge.check_branch_controls("plaid/plaid-python", "42", token="tok")

    def test_verify_pr_tree_rejects_breaking_manifest(self):
        (self.sdk / 'pyproject.toml').write_text('[tool.poetry]\nname = "plaid-python"\nversion = "48.1.0"\n')
        git(self.sdk, "add", "pyproject.toml")
        tree = git(self.sdk, "write-tree")
        from common import sha256, source_patch
        patch_path = Path(self.tmp.name) / 'cand.patch'
        patch_path.write_bytes(source_patch(self.sdk))
        manifest = {
            "schema_version": 2, "language": "python", "version": "48.1.0",
            "source_commit": "a" * 40, "sdk_base": self.base, "sdk_tree": tree,
            "patch_sha256": sha256(patch_path), "package_name": "plaid_python-48.1.0-py3-none-any.whl",
            "package_sha256": "b" * 64, "breaking": True,
        }
        proof_dir = self.sdk / '.github/sdk-candidate'
        proof_dir.mkdir(parents=True)
        (proof_dir / 'manifest.json').write_text(json.dumps(manifest))
        (proof_dir / 'manifest.sigstore.json').write_text('{}')
        git(self.sdk, "add", ".")
        git(self.sdk, "commit", "-qm", "candidate")
        head = git(self.sdk, "rev-parse", "HEAD")

        with patch.object(merge, "verify_manifest", return_value=manifest):
            with self.assertRaisesRegex(ValueError, "Breaking SDK candidates"):
                merge.verify_pr_tree(self.sdk, "python", "99", self.base, head)

        non_breaking = dict(manifest, breaking=False)
        with patch.object(merge, "verify_manifest", return_value=non_breaking):
            res = merge.verify_pr_tree(self.sdk, "python", "99", self.base, head)
            self.assertFalse(res["breaking"])

    def test_merge_requires_distinct_app_and_enabled_switch(self):
        args = SimpleNamespace(language='python', sdk=self.sdk, pr='10', base=self.base, head='c' * 40)
        env = {
            "SDK_AUTOMERGE_ENABLED": "false", "SDK_MERGE_APP_SLUG": "plaid-go-sdk-merge",
            "ACTUAL_MERGE_APP_SLUG": "plaid-go-sdk-merge", "SDK_CANDIDATE_APP_SLUG": "plaid-go-sdk-pr",
            "SDK_RELEASE_APP_SLUG": "plaid-go-sdk-release", "SDK_MERGE_TOKEN": "tok", "SDK_REVIEW_RULESET_ID": "42",
        }
        with patch.dict(os.environ, env), self.assertRaisesRegex(ValueError, "disabled"):
            merge.merge(args)
        with patch.dict(os.environ, env | {"SDK_AUTOMERGE_ENABLED": "true", "SDK_MERGE_APP_SLUG": "plaid-go-sdk-pr", "ACTUAL_MERGE_APP_SLUG": "plaid-go-sdk-pr"}), \
                self.assertRaisesRegex(ValueError, "dedicated merger App"):
            merge.merge(args)


if __name__ == "__main__":
    unittest.main()
