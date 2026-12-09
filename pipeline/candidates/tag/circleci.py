"""Check the latest job on the upstream candidate branch directly with CircleCI."""
import argparse
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
import re
from urllib.parse import quote


def verify_build(repo, branch, head, token=None):
    if repo not in {"plaid/plaid-node", "plaid/plaid-ruby", "plaid/plaid-python", "plaid/plaid-java"} or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid SDK repository or revision")
    if branch in {"", ".", ".."}:
        raise ValueError("Expected an SDK branch")
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    if token:
        headers["Circle-Token"] = token
    # Keep the origin fixed and do not follow redirects carrying the project token.
    with closing(HTTPSConnection("circleci.com", timeout=15)) as connection:
        connection.request("GET", f"/api/v1.1/project/github/{repo}/tree/{quote(branch, safe='')}?limit=1", headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"CircleCI returned HTTP {response.status}; cannot confirm the project build")
        data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("CircleCI response too large")
    jobs = json.loads(data)
    if not isinstance(jobs, list) or len(jobs) != 1 or not isinstance(jobs[0], dict):
        raise ValueError("No confirmed latest CircleCI job")
    job = jobs[0]
    if (job.get("vcs_url"), job.get("branch"), job.get("vcs_revision")) != ("https://github.com/" + repo, branch, head):
        raise ValueError("Latest CircleCI job does not match the repository, branch and commit")
    workflow = job.get("workflows", {})
    if (workflow.get("workflow_name"), workflow.get("job_name")) != ("build", "build"):
        raise ValueError("Latest CircleCI job is not the required build")
    if (job.get("why"), job.get("vcs_tag"), job.get("build_parameters"), job.get("ssh_users")) != ("github", None, {}, []):
        raise ValueError("Expected a normal VCS-triggered branch build")
    if (job.get("lifecycle"), job.get("status"), job.get("outcome")) != ("finished", "success", "success"):
        raise ValueError("The latest CircleCI job has not succeeded")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("branch")
    parser.add_argument("head")
    args = parser.parse_args()
    verify_build(args.repo, args.branch, args.head, os.environ.get("SDK_CIRCLECI_READ_TOKEN"))
