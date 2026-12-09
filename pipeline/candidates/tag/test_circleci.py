import json
import unittest
from unittest.mock import patch

import circleci


class CircleBuild(unittest.TestCase):
    def setUp(self):
        self.repo, self.branch, self.head = "plaid/plaid-ruby", "sdk-candidate/ruby/15", "a" * 40
        self.job = dict(vcs_url="https://github.com/" + self.repo, branch=self.branch, vcs_revision=self.head,
                        workflows={"workflow_name": "build", "job_name": "build"}, why="github", vcs_tag=None,
                        build_parameters={}, ssh_users=[], lifecycle="finished", status="success", outcome="success")
        self.https = patch.object(circleci, "HTTPSConnection").start()
        self.addCleanup(patch.stopall)
        self.response = self.https.return_value.getresponse.return_value
        self.response.status = 200

    def verify(self, fields):
        self.response.read.return_value = json.dumps([self.job | fields]).encode()
        circleci.verify_build(self.repo, self.branch, self.head, "fixture")

    def test_reads_the_latest_branch_job_from_fixed_origin(self):
        self.verify({})
        self.https.assert_called_once_with("circleci.com", timeout=15)
        self.https.return_value.request.assert_called_once_with(
            "GET", "/api/v1.1/project/github/plaid/plaid-ruby/tree/sdk-candidate%2Fruby%2F15?limit=1",
            headers={"Accept": "application/json", "Cache-Control": "no-cache", "Circle-Token": "fixture"})

    def test_rejects_mismatched_or_failed_run(self):
        for fields in ({"vcs_revision": "b" * 40}, {"branch": "master"}, {"vcs_url": "https://github.com/plaid/plaid-node"},
                       {"workflows": {"workflow_name": "release", "job_name": "build"}}, {"status": "failed"},
                       {"why": "retry"}, {"vcs_tag": "v1.0.0"}, {"build_parameters": {"test": "skip"}}, {"ssh_users": ["x"]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.verify(fields)

    def test_api_failure_cannot_authorize_a_tag(self):
        for status in (302, 404, 503):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, f"HTTP {status}"):
                self.response.status = status
                self.verify({})


if __name__ == "__main__":
    unittest.main()
