import unittest
from unittest.mock import patch

import gh_ci


class GitHubActionsCITests(unittest.TestCase):
    HEAD = "a" * 40
    REPO = "plaid/plaid-ruby"
    BRANCH = "sdk-candidate/ruby/123"

    def _check_run(self, *, run_id=999, cr_id=10, app_id=gh_ci.ACTIONS_APP_ID, status="completed", conclusion="success"):
        return {
            "id": cr_id,
            "name": "build",
            "status": status,
            "conclusion": conclusion,
            "app": {"id": app_id},
            "details_url": f"https://github.com/{self.REPO}/actions/runs/{run_id}/job/555",
        }

    def _wf_run(self, *, run_id=999, path=".github/workflows/ci.yml", event="pull_request", status="completed", conclusion="success", head=None, branch=None):
        return {
            "id": run_id,
            "path": path,
            "event": event,
            "status": status,
            "conclusion": conclusion,
            "head_sha": head or self.HEAD,
            "head_branch": branch or self.BRANCH,
            "repository": {"full_name": self.REPO},
            "head_repository": {"full_name": self.REPO},
        }

    def test_accepts_passing_ci_yml_check_run_bound_to_github_actions(self):
        with patch.object(gh_ci, "api", side_effect=[[{"check_runs": [self._check_run()]}], self._wf_run()]):
            gh_ci.verify_build(self.REPO, self.BRANCH, self.HEAD)

    def test_rejects_spoofed_app_or_wrong_workflow_or_failed_rerun(self):
        with patch.object(gh_ci, "api", return_value=[{"check_runs": [self._check_run(app_id=99999)]}]):
            with self.assertRaisesRegex(ValueError, "No confirmed GitHub Actions"):
                gh_ci.verify_build(self.REPO, self.BRANCH, self.HEAD)

        with patch.object(gh_ci, "api", side_effect=[[{"check_runs": [self._check_run()]}], self._wf_run(path=".github/workflows/other.yml")]):
            with self.assertRaisesRegex(ValueError, "No confirmed GitHub Actions ci\.yml"):
                gh_ci.verify_build(self.REPO, self.BRANCH, self.HEAD)

        # Newer failed ci.yml check run supersedes an older green one
        runs = [self._check_run(cr_id=10, run_id=100, conclusion="success"), self._check_run(cr_id=20, run_id=200, conclusion="failure")]
        with patch.object(gh_ci, "api", side_effect=[
            [{"check_runs": runs}],
            self._wf_run(run_id=100, conclusion="success"),
            self._wf_run(run_id=200, conclusion="failure"),
        ]):
            with self.assertRaisesRegex(ValueError, "has not succeeded"):
                gh_ci.verify_build(self.REPO, self.BRANCH, self.HEAD)

    def test_ignores_other_workflow_build_jobs_when_selecting_newest_ci_yml_run(self):
        runs = [
            self._check_run(cr_id=10, run_id=100, conclusion="success"),
            self._check_run(cr_id=20, run_id=200, conclusion="failure"),
        ]
        with patch.object(gh_ci, "api", side_effect=[
            [{"check_runs": runs}],
            self._wf_run(run_id=100, path=".github/workflows/ci.yml", conclusion="success"),
            self._wf_run(run_id=200, path=".github/workflows/publish.yml", conclusion="failure"),
        ]):
            gh_ci.verify_build(self.REPO, self.BRANCH, self.HEAD)

    def test_check_status_reports_pending_success_and_failure(self):
        with patch.object(gh_ci, "api", return_value=[{"check_runs": []}]):
            self.assertEqual(gh_ci.check_status(self.REPO, self.HEAD), "pending")
        with patch.object(gh_ci, "api", side_effect=[[{"check_runs": [self._check_run(status="in_progress", conclusion=None)]}], self._wf_run(status="in_progress", conclusion=None)]):
            self.assertEqual(gh_ci.check_status(self.REPO, self.HEAD), "pending")
        with patch.object(gh_ci, "api", side_effect=[[{"check_runs": [self._check_run(conclusion="success")]}], self._wf_run(conclusion="success")]):
            self.assertEqual(gh_ci.check_status(self.REPO, self.HEAD), "success")
        with patch.object(gh_ci, "api", side_effect=[[{"check_runs": [self._check_run(conclusion="failure")]}], self._wf_run(conclusion="failure")]):
            self.assertEqual(gh_ci.check_status(self.REPO, self.HEAD), "failure")


if __name__ == "__main__":
    unittest.main()
