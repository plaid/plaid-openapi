"""Check the latest job on the upstream candidate branch directly with CircleCI."""
import argparse
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
import re
from urllib.parse import quote


def verify_build(repo, branch, head, token=None):
    if repo not in {"plaid/plaid-go", "plaid/plaid-node", "plaid/plaid-ruby", "plaid/plaid-python", "plaid/plaid-java"} or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid SDK repository or revision")
    if branch in {"", ".", ".."}:
        raise ValueError("Expected an SDK branch")
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    if token:
        headers["Circle-Token"] = token
    def fetch_json(path):
        # Keep the origin fixed and do not follow redirects carrying the project token.
        with closing(HTTPSConnection("circleci.com", timeout=15)) as connection:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"CircleCI returned HTTP {response.status}; cannot confirm the project build")
            data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError("CircleCI response too large")
        return json.loads(data)

    def matches_required_build(entry):
        if not isinstance(entry, dict):
            return False
        workflow = entry.get("workflows")
        return isinstance(workflow, dict) and (workflow.get("workflow_name"), workflow.get("job_name")) == ("build", "build")

    def check_clean_build(entry):
        if (entry.get("vcs_url"), entry.get("branch"), entry.get("vcs_revision")) != ("https://github.com/" + repo, branch, head):
            raise ValueError("Latest CircleCI job does not match the repository, branch and commit")
        if (entry.get("vcs_tag"), entry.get("build_parameters"), entry.get("ssh_users")) != (None, {}, []):
            raise ValueError("Expected a normal VCS-triggered branch build")

    # Fetch recent branch jobs so adding another job (e.g. lint) doesn't hide build/build,
    # while still taking the newest build/build so a newer failure supersedes an older success.
    jobs = fetch_json(f"/api/v1.1/project/github/{repo}/tree/{quote(branch, safe='')}?limit=20")
    if not isinstance(jobs, list) or not jobs or not all(isinstance(j, dict) for j in jobs):
        raise ValueError("No confirmed latest CircleCI job")
    job = next((j for j in jobs if matches_required_build(j)), None)
    if job is None:
        raise ValueError("Latest CircleCI job is not the required build")
    check_clean_build(job)
    why = job.get("why")
    if why == "retry":
        # Accept a UI rerun only when its retry_of chain traces back to a VCS-triggered github build
        # of the exact same repository, branch, commit, and clean build parameters.
        by_num = {j.get("build_num"): j for j in jobs if isinstance(j.get("build_num"), int)}
        cur, seen = job, set()
        while cur.get("why") == "retry":
            parent_num = cur.get("retry_of")
            if not isinstance(parent_num, int) or parent_num <= 0 or parent_num in seen or len(seen) >= 10:
                raise ValueError("Expected a normal VCS-triggered branch build")
            seen.add(parent_num)
            cur = by_num.get(parent_num)
            if cur is None:
                cur = fetch_json(f"/api/v1.1/project/github/{repo}/{parent_num}")
            if not matches_required_build(cur):
                raise ValueError("Rerun parent is not the required build")
            check_clean_build(cur)
        if cur.get("why") != "github":
            raise ValueError("Expected a normal VCS-triggered branch build")
    elif why != "github":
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
