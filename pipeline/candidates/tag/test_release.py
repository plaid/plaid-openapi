import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import release


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class ReviewedHeads(unittest.TestCase):
    def test_review_requires_current_head_and_latest_maintainer_decision(self):
        def review(state, head="abc", association="MEMBER"):
            return dict(user={"type": "User", "id": 1}, author_association=association, state=state, commit_id=head)
        self.assertTrue(release.approved([review("APPROVED"), review("COMMENTED")], "abc"))
        self.assertFalse(release.approved([review("APPROVED"), review("DISMISSED")], "abc"))
        self.assertFalse(release.approved([review("APPROVED", association="NONE")], "abc"))
        self.assertFalse(release.approved([review("APPROVED")], "different"))

    def test_approved_accepts_private_org_member_with_write_permission(self):
        rev = dict(
            user={"type": "User", "id": 42, "login": "ngyna"},
            author_association="CONTRIBUTOR",
            state="APPROVED",
            commit_id="abc",
        )
        with patch.object(release, "api", return_value={"permission": "admin"}):
            self.assertTrue(release.approved([rev], "abc", repo="plaid/plaid-go"))
        with patch.object(release, "api", return_value={"permission": "read"}):
            self.assertFalse(release.approved([rev], "abc", repo="plaid/plaid-go"))

    def test_tag_conventions(self):
        self.assertEqual(release.release_tag("go", "51.1.0"), "v51.1.0")
        self.assertEqual(release.release_tag("node", "54.0.1"), "54.0.1")
        self.assertEqual(release.release_tag("ruby", "54.0.1"), "v54.0.1")
        self.assertEqual(release.release_tag("python", "48.1.0"), "48.1.0")
        self.assertEqual(release.release_tag("java", "49.1.0"), "plaid-java-49.1.0")
        with self.assertRaisesRegex(ValueError, "stable release version"):
            release.release_tag("ruby", "54.0.1-rc.1")

    def test_merged_candidate_discovers_pr_from_push_sha_when_pr_omitted(self):
        push_sha = "a" * 40
        head_sha = "b" * 40
        associated = [
            {
                "number": 731,
                "merged_at": "2026-12-10T23:41:12Z",
                "merge_commit_sha": push_sha,
                "base": {"repo": {"full_name": "plaid/plaid-node"}, "ref": "master"},
                "head": {"repo": {"full_name": "plaid/plaid-node"}, "ref": "sdk-candidate/node/48671710579"},
            }
        ]
        pr = {
            "merged": True,
            "base": {"repo": {"full_name": "plaid/plaid-node"}, "ref": "master"},
            "head": {"repo": {"full_name": "plaid/plaid-node"}, "ref": "sdk-candidate/node/48671710579", "sha": head_sha},
            "user": {"type": "Bot", "id": 10},
            "merge_commit_sha": push_sha,
            "merged_by": {"type": "Bot", "id": 20},
        }
        env = {
            "GITHUB_REPOSITORY": "plaid/plaid-node",
            "GITHUB_REF": "refs/heads/master",
            "GITHUB_SHA": push_sha,
            "SDK_CANDIDATE_APP_SLUG": "creator",
            "SDK_MERGE_APP_SLUG": "merger",
        }
        with patch.dict(os.environ, env), patch.object(
            release,
            "api",
            side_effect=[
                associated,
                pr,
                {"type": "Bot", "id": 10},
                [],
                {"type": "Bot", "id": 20},
            ],
        ), patch("gh_ci.verify_build") as verify_ci:
            pr_num, run_id, commit, head, auto_merged = release.merged_candidate("node", "")
        verify_ci.assert_called_once_with("plaid/plaid-node", "sdk-candidate/node/48671710579", head_sha)
        self.assertEqual((pr_num, run_id, commit, head, auto_merged), ("731", "48671710579", push_sha, head_sha, True))


class SignedTags(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.remote = self.root / "remote.git"
        self.sdk = self.root / "sdk"
        self.remote.mkdir()
        self.sdk.mkdir()
        git(self.remote, "init", "-q", "--bare")
        git(self.sdk, "init", "-q", "-b", "master")
        git(self.sdk, "config", "user.name", "Test")
        git(self.sdk, "config", "user.email", "test@example.invalid")
        env = patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig")})
        env.start()
        self.addCleanup(env.stop)
        git(self.sdk, "config", "--global", f"url.{self.remote.as_uri()}.insteadOf", "https://github.com/plaid/plaid-ruby.git")
        git(self.sdk, "commit", "--allow-empty", "-qm", "first")
        git(self.sdk, "tag", "v54.0.0")
        git(self.sdk, "commit", "--allow-empty", "-qm", "merged")
        git(self.sdk, "push", "-q", str(self.remote), "master", "v54.0.0")
        self.commit = git(self.sdk, "rev-parse", "HEAD")
        key = self.root / "signing-key"
        subprocess.run(["ssh-keygen", "-qt", "ed25519", "-N", "", "-f", str(key)], check=True)
        self.args = SimpleNamespace(sdk=self.sdk, head=self.commit, commit=self.commit, source_run="15", language="ruby", pr="12",
                                    tree=git(self.sdk, "rev-parse", "HEAD^{tree}"), version="54.0.1", manifest="a" * 64)
        env = patch.dict(os.environ, {"SDK_SIGNED_TAGS_ENABLED": "true", "SDK_RELEASE_APP_SLUG": "publisher",
                                      "ACTUAL_RELEASE_APP_SLUG": "publisher", "SDK_CANDIDATE_APP_SLUG": "creator", "SDK_SIGNING_PRIVATE_KEY": key.read_text(),
                                      "SDK_SIGNING_PUBLIC_KEY": key.with_suffix(".pub").read_text(), "SDK_RELEASE_TOKEN": "test"})
        env.start()
        self.addCleanup(env.stop)

    def run_sign(self):
        with patch.object(release, "merged_candidate", return_value=("12", "15", self.commit, self.commit, False)), \
             patch.object(release, "api", return_value={"object": {"sha": self.commit}}):
            release.sign(self.args)

    def test_tag_uses_the_retained_manifest_and_full_reviewed_tree(self):
        version = self.sdk / "lib/plaid/version.rb"
        version.parent.mkdir(parents=True)
        version.write_text('module Plaid\n  VERSION = "54.0.1"\nend\n')
        git(self.sdk, "add", ".")
        git(self.sdk, "commit", "-qm", "approved candidate")
        git(self.sdk, "push", "-q", str(self.remote), "master")
        merged = git(self.sdk, "rev-parse", "HEAD")
        tree = git(self.sdk, "rev-parse", "HEAD^{tree}")
        output = self.root / "output"
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            for head, base, sdk_version, error in [
                (merged, self.commit, "54.0.1", None),
                (self.commit, self.commit, "54.0.1", "approved tree"),
                (merged, "b" * 40, "54.0.1", "signed base"),
                (merged, self.commit, "54.0.2", "Packaged SDK version"),
            ]:
                proof = json.dumps({"sdk_base": base, "version": sdk_version}).encode()
                with self.subTest(head=head, base=base, sdk_version=sdk_version), \
                        patch.object(release, "merged_candidate", return_value=("12", "15", merged, head, False)), \
                        patch.object(release, "api", return_value={"object": {"sha": merged}}), \
                        patch.object(release, "retained_manifest", return_value=proof) as retained:
                    if error:
                        with self.assertRaisesRegex(ValueError, error):
                            release.verify(self.args)
                    else:
                        release.verify(self.args)
                        retained.assert_called_once_with(self.sdk, "ruby", "15", merged)
                        self.assertIn(f"tree={tree}\n", output.read_text())

    def test_auto_merged_candidate_requires_non_breaking_manifest(self):
        version = self.sdk / "lib/plaid/version.rb"
        version.parent.mkdir(parents=True)
        version.write_text('module Plaid\n  VERSION = "54.0.1"\nend\n')
        git(self.sdk, "add", ".")
        git(self.sdk, "commit", "-qm", "auto-merged candidate")
        git(self.sdk, "push", "-q", str(self.remote), "master")
        merged = git(self.sdk, "rev-parse", "HEAD")
        output = self.root / "output"
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            breaking_proof = json.dumps({"sdk_base": self.commit, "version": "54.0.1", "breaking": True}).encode()
            with patch.object(release, "merged_candidate", return_value=("12", "15", merged, merged, True)), \
                    patch.object(release, "api", return_value={"object": {"sha": merged}}), \
                    patch.object(release, "retained_manifest", return_value=breaking_proof):
                with self.assertRaisesRegex(ValueError, "non-breaking"):
                    release.verify(self.args)
            safe_proof = json.dumps({"sdk_base": self.commit, "version": "54.0.1", "breaking": False}).encode()
            with patch.object(release, "merged_candidate", return_value=("12", "15", merged, merged, True)), \
                    patch.object(release, "api", return_value={"object": {"sha": merged}}), \
                    patch.object(release, "retained_manifest", return_value=safe_proof):
                release.verify(self.args)

    def test_retry_tag_succeeds_after_master_advances(self):
        # Simulate another commit (e.g. README fix) landing on master before retrying tag creation.
        git(self.sdk, "commit", "--allow-empty", "-qm", "later readme fix")
        git(self.sdk, "push", "-q", str(self.remote), "master")
        later_master = git(self.sdk, "rev-parse", "HEAD")
        with patch.object(release, "merged_candidate", return_value=("12", "15", self.commit, self.commit, False)), \
             patch.object(release, "api", return_value={"object": {"sha": later_master}}):
            release.sign(self.args)
        self.assertEqual(git(self.remote, "rev-parse", "v54.0.1^{}"), self.commit)

    def test_sign_and_retry_verify_same_immutable_tag(self):
        self.run_sign()
        first = git(self.remote, "rev-parse", "v54.0.1")
        self.run_sign()
        self.assertEqual(git(self.remote, "rev-parse", "v54.0.1"), first)
        self.assertEqual(git(self.remote, "rev-parse", "v54.0.1^{}"), self.commit)
        self.args.manifest = "b" * 64
        with self.assertRaisesRegex(ValueError, "tag evidence"):
            self.run_sign()
        self.assertEqual(git(self.remote, "rev-parse", "v54.0.1"), first)

    def test_refuse_old_version_or_wrong_tree(self):
        self.args.version = "53.0.0"
        with self.assertRaisesRegex(ValueError, "advance"):
            self.run_sign()
        self.args.tree = "0" * 40
        with self.assertRaisesRegex(ValueError, "tree changed"):
            self.run_sign()

    def test_disabled_or_unsigned_existing_tag(self):
        with patch.dict(os.environ, {"SDK_SIGNED_TAGS_ENABLED": "false"}), self.assertRaisesRegex(ValueError, "disabled"):
            self.run_sign()
        git(self.sdk, "tag", "v54.0.1", self.commit)
        git(self.sdk, "push", "-q", str(self.remote), "v54.0.1")
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_sign()


if __name__ == "__main__":
    unittest.main()
