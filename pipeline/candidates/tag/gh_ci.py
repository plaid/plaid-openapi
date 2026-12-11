"""Verify the required GitHub Actions CI check directly against GitHub."""
import argparse
import json
import os
import re
import subprocess

REPOSITORIES = {
    "plaid/plaid-go",
    "plaid/plaid-node",
    "plaid/plaid-ruby",
    "plaid/plaid-python",
    "plaid/plaid-java",
}
ACTIONS_APP_ID = 15368
CI_CHECK_NAME = "build"
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"


def api(path, *, pages=False, token=None):
    env = {**os.environ, "GH_TOKEN": token} if token else None
    cmd = ["gh", "api"]
    if pages:
        cmd += ["--paginate", "--slurp"]
    cmd.append(path)
    raw = subprocess.check_output(cmd, text=True, env=env).strip()
    data = json.loads(raw)
    if not pages:
        return data
    if data and isinstance(data[0], dict):
        return data
    return [item for page in data for item in page]


def _check_runs(repo, head, token=None):
    pages = api(f"repos/{repo}/commits/{head}/check-runs?check_name={CI_CHECK_NAME}&per_page=100", pages=True, token=token)
    runs = []
    for page in pages:
        if isinstance(page, dict):
            runs.extend(page.get("check_runs") or [])
    return runs


def _ci_check_runs(repo, head, *, branch=None, token=None):
    """Return (check_run, workflow_run) pairs strictly from .github/workflows/ci.yml."""
    runs = [
        cr for cr in _check_runs(repo, head, token=token)
        if cr.get("name") == CI_CHECK_NAME
        and (cr.get("app") or {}).get("id") == ACTIONS_APP_ID
    ]
    wf_cache = {}
    matched = []
    for cr in runs:
        details_url = cr.get("details_url") or ""
        match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)/job/[1-9][0-9]*", details_url)
        if not match:
            continue
        run_id = int(match.group(1))
        if run_id not in wf_cache:
            wf_cache[run_id] = api(f"repos/{repo}/actions/runs/{run_id}", token=token)
        wf_run = wf_cache[run_id]
        if wf_run.get("id") != run_id or wf_run.get("path") != CI_WORKFLOW_PATH:
            continue
        if wf_run.get("head_sha") != head:
            continue
        if branch is not None and wf_run.get("head_branch") != branch:
            continue
        if (wf_run.get("repository") or {}).get("full_name") != repo or (wf_run.get("head_repository") or {}).get("full_name") != repo:
            continue
        if wf_run.get("event") not in {"pull_request", "push"}:
            continue
        matched.append((cr, wf_run))
    return matched


def check_status(repo, head, *, branch=None, token=None):
    """Return 'pending', 'success', or 'failure' for the newest ci.yml build check run."""
    if repo not in REPOSITORIES or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid SDK repository or revision")
    matched = _ci_check_runs(repo, head, branch=branch, token=token)
    if not matched:
        return "pending"
    newest, wf_run = max(matched, key=lambda pair: pair[0].get("id", 0))
    if newest.get("status") != "completed":
        return "pending"
    if wf_run.get("status") != "completed":
        return "pending"
    return "success" if newest.get("conclusion") == "success" else "failure"


def verify_build(repo, branch, head, token=None):
    """Verify that the newest GitHub Actions ci.yml run for branch@head succeeded."""
    if repo not in REPOSITORIES or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid SDK repository or revision")
    if branch in {"", ".", ".."}:
        raise ValueError("Expected an SDK branch")
    matched = _ci_check_runs(repo, head, branch=branch, token=token)
    if not matched:
        raise ValueError("No confirmed GitHub Actions ci.yml build check run on candidate head")
    newest, wf_run = max(matched, key=lambda pair: pair[0].get("id", 0))
    if newest.get("status") != "completed" or newest.get("conclusion") != "success":
        raise ValueError("The latest GitHub Actions ci.yml build check run has not succeeded")
    if wf_run.get("status") != "completed" or wf_run.get("conclusion") != "success":
        raise ValueError("GitHub Actions ci.yml workflow run has not succeeded")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("branch")
    parser.add_argument("head")
    args = parser.parse_args()
    verify_build(args.repo, args.branch, args.head)
