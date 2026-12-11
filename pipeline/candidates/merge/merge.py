"""Verify and optionally auto-merge a non-breaking attested SDK candidate PR."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from receive.evidence import FILES, evidence_files, verify_manifest
from receive.verify_merged import verify_merged
from tag.circleci import verify_build
from common import check_index, git, policy, require, source_patch

REPOSITORIES = {
    "go": "plaid/plaid-go",
    "node": "plaid/plaid-node",
    "ruby": "plaid/plaid-ruby",
    "python": "plaid/plaid-python",
    "java": "plaid/plaid-java",
}
CI_CONTEXT = "ci/circleci: build"
VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"


def run(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def api(path, *, pages=False, token=None, method=None, payload=None):
    env = {**os.environ, "GH_TOKEN": token} if token else None
    cmd = ["gh", "api"]
    if pages:
        cmd += ["--paginate", "--slurp"]
    if method:
        cmd += ["-X", method]
    cmd.append(path)
    if payload is not None:
        cmd += ["--input", "-"]
        raw = run(*cmd, input=json.dumps(payload), env=env)
    else:
        raw = run(*cmd, env=env)
    data = json.loads(raw)
    return [item for page in data for item in page] if pages else data


def oid(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None, "Expected a Git object ID")
    return value


def discover(repo, language, creator_bot_id):
    pulls = api(f"repos/{repo}/pulls?state=open&base=master&per_page=100", pages=True)
    matches = []
    for pr in pulls:
        if (pr.get("draft") is False
                and pr.get("user", {}).get("type") == "Bot"
                and pr.get("user", {}).get("id") == creator_bot_id
                and pr.get("head", {}).get("repo", {}).get("full_name") == repo
                and re.fullmatch(rf"sdk-candidate/{language}/[1-9][0-9]*", pr.get("head", {}).get("ref", ""))):
            matches.append(pr["number"])
    require(len(matches) <= 1, "Multiple open candidate PRs require human reconciliation")
    return matches[0] if matches else None


def check_branch_controls(repo, ruleset_id, token=None):
    protection = api(f"repos/{repo}/branches/master/protection", token=token)
    checks = protection.get("required_status_checks") or {}
    contexts = set(checks.get("contexts") or [])
    contexts.update(item.get("context") for item in (checks.get("checks") or []))
    require(checks.get("strict") is True and CI_CONTEXT in contexts,
            "Auto-merge requires strict branch protection with ci/circleci: build")
    require(not protection.get("required_pull_request_reviews"),
            "Move PR approval into a repository ruleset with PR-only bypass for the merger App")
    require(re.fullmatch(r"[1-9][0-9]*", str(ruleset_id)) is not None, "Configure SDK_REVIEW_RULESET_ID")
    effective = api(f"repos/{repo}/rules/branches/master?per_page=100", pages=True, token=token)
    require(any(r.get("type") == "pull_request" and r.get("ruleset_id") == int(ruleset_id) for r in effective),
            "Configured review ruleset is not active on master")
    ruleset = api(f"repos/{repo}/rulesets/{ruleset_id}", token=token)
    require(ruleset.get("id") == int(ruleset_id) and ruleset.get("source_type") == "Repository"
            and ruleset.get("source") == repo and ruleset.get("target") == "branch"
            and ruleset.get("enforcement") == "active", "Unexpected review ruleset identity or enforcement")
    refs = (ruleset.get("conditions") or {}).get("ref_name") or {}
    require("refs/heads/master" in refs.get("include", []) and refs.get("exclude") == [],
            "Review ruleset must protect refs/heads/master without exclusions")
    rules = ruleset.get("rules") or []
    require(len(rules) == 1 and rules[0].get("type") == "pull_request",
            "Review bypass ruleset must contain only the pull-request rule")
    params = rules[0].get("parameters") or {}
    require(type(params.get("required_approving_review_count")) is int and params["required_approving_review_count"] >= 1
            and params.get("dismiss_stale_reviews_on_push") is True,
            "Review ruleset must require human approval and dismiss stale reviews")
    if token is not None:
        require(ruleset.get("current_user_can_bypass") == "pull_requests_only",
                "Merger App token must have pull_requests_only bypass on the review ruleset")


def no_human_block(repo, pr_number):
    reviews = api(f"repos/{repo}/pulls/{pr_number}/reviews?per_page=100", pages=True)
    latest = {}
    cache = {}
    for review in reviews:
        if review["user"]["type"] != "User" or review["state"] not in {"APPROVED", "DISMISSED", "CHANGES_REQUESTED"}:
            continue
        is_maint = review.get("author_association") in {"MEMBER", "OWNER", "COLLABORATOR"}
        if not is_maint:
            login = review["user"].get("login", "")
            if login and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login):
                if login not in cache:
                    perm = api(f"repos/{repo}/collaborators/{login}/permission")
                    cache[login] = perm.get("permission") in {"write", "maintain", "admin"}
                is_maint = cache[login]
        if is_maint:
            latest[review["user"]["id"]] = review
    require(all(r["state"] != "CHANGES_REQUESTED" for r in latest.values()),
            "Human changes-requested review blocks auto-merge")


def verify_pr_tree(sdk, language, source_run, base, head):
    # Inspect the PR head as Git objects only; verify the retained signed manifest and exact patch.
    previous = evidence_files(sdk, base, allow_empty=True)
    retained = evidence_files(sdk, head)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / 'proof'
        out.mkdir()
        for filename, (name, limit) in FILES.items():
            blob_oid = retained[filename]
            require(0 < int(git(sdk, "cat-file", "-s", blob_oid)) <= limit, "Invalid evidence blob size")
            (out / name).write_bytes(git(sdk, "cat-file", "blob", blob_oid))
        m = verify_manifest(language, int(source_run), out)
        require(m["sdk_base"] == base, "Candidate base differs from PR base")
        require(m.get("breaking") is False, "Breaking SDK candidates require human review and merge")
        env = {**os.environ, 'GIT_INDEX_FILE': str(Path(tmp) / 'index')}
        git(sdk, "read-tree", head, env=env)
        for filename in FILES:
            if filename in previous:
                git(sdk, "update-index", "--cacheinfo", "100644", previous[filename], ".github/sdk-candidate/" + filename, env=env)
            else:
                git(sdk, "update-index", "--force-remove", ".github/sdk-candidate/" + filename, env=env)
        require(git(sdk, "write-tree", env=env).decode().strip() == m["sdk_tree"], "PR tree differs from signed candidate")
        check_index(sdk, policy(language), base, env)
        import hashlib
        require(hashlib.sha256(source_patch(sdk, base, env)).hexdigest() == m["patch_sha256"],
                "PR diff differs from signed candidate patch")
        return m


def verify(args):
    repo = REPOSITORIES[args.language]
    require(os.environ["GITHUB_REPOSITORY"] == repo and os.environ["GITHUB_REF"] == "refs/heads/master",
            "Auto-merge verification requires the destination master branch")
    creator_slug = os.environ["SDK_CANDIDATE_APP_SLUG"]
    merger_slug = os.environ["SDK_MERGE_APP_SLUG"]
    require(re.fullmatch(r"[a-z0-9-]+", creator_slug) and re.fullmatch(r"[a-z0-9-]+", merger_slug)
            and creator_slug != merger_slug, "Candidate and merge Apps must be distinct")
    creator_bot = api(f"users/{creator_slug}%5Bbot%5D")
    pr_number = int(args.pr) if args.pr else discover(repo, args.language, creator_bot["id"])
    if pr_number is None:
        print("No ready non-breaking candidate PR to verify")
        return
    pr = api(f"repos/{repo}/pulls/{pr_number}")
    require(pr["state"] == "open" and pr["draft"] is False and pr["merged"] is not True
            and pr["commits"] == 1 and pr["base"]["repo"]["full_name"] == repo and pr["base"]["ref"] == "master"
            and pr["head"]["repo"]["full_name"] == repo, "Expected a ready single-commit candidate PR")
    match = re.fullmatch(rf"sdk-candidate/{args.language}/([1-9][0-9]*)", pr["head"]["ref"])
    require(match is not None, "Unexpected candidate branch")
    source_run = match.group(1)
    require(pr["user"]["type"] == "Bot" and pr["user"]["id"] == creator_bot["id"],
            "Candidate PR author differs from the configured creator App")
    base, head = oid(pr["base"]["sha"]), oid(pr["head"]["sha"])
    master_sha = oid(api(f"repos/{repo}/git/ref/heads/master")["object"]["sha"])
    require(master_sha == base, "SDK master advanced beyond candidate PR base")
    no_human_block(repo, pr_number)
    statuses = api(f"repos/{repo}/commits/{head}/statuses?per_page=100", pages=True)
    ci = next((s for s in statuses if s["context"] == CI_CONTEXT), None)
    if ci is None or ci['state'] == 'pending':
        print(f"Candidate PR #{pr_number} is still waiting on {CI_CONTEXT}")
        return
    require(ci["state"] == "success", f"Required status {CI_CONTEXT} failed on candidate PR #{pr_number}")
    verify_build(repo, pr["head"]["ref"], head, os.environ.get("SDK_CIRCLECI_READ_TOKEN"))
    remote = f"https://github.com/{repo}.git"
    git(args.sdk, "fetch", "--no-tags", remote, base, head)
    require(git(args.sdk, "rev-parse", head + "^1").decode().strip() == base, "PR head parent differs from master")
    m = verify_pr_tree(args.sdk, args.language, source_run, base, head)
    outputs = dict(ready="true", pr=str(pr_number), base=base, head=head, version=m["version"], source_run=source_run)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
        for k, v in outputs.items():
            print(f"{k}={v}", file=out)
    print(f"Verified {args.language} candidate PR #{pr_number} ({m['version']}) ready for auto-merge")


def merge(args):
    require(os.environ.get("SDK_AUTOMERGE_ENABLED") == "true", "SDK auto-merge is disabled")
    repo = REPOSITORIES[args.language]
    expected_merger = os.environ["SDK_MERGE_APP_SLUG"]
    actual_merger = os.environ["ACTUAL_MERGE_APP_SLUG"]
    require(expected_merger and actual_merger == expected_merger
            and expected_merger != os.environ["SDK_CANDIDATE_APP_SLUG"]
            and expected_merger != os.environ["SDK_RELEASE_APP_SLUG"],
            "Auto-merge requires the dedicated merger App")
    token = os.environ["SDK_MERGE_TOKEN"]
    require(bool(token), "Missing merger App token")
    check_branch_controls(repo, os.environ["SDK_REVIEW_RULESET_ID"], token=token)
    pr = api(f"repos/{repo}/pulls/{args.pr}", token=token)
    require(pr["state"] == "open" and pr["draft"] is False and oid(pr["base"]["sha"]) == oid(args.base)
            and oid(pr["head"]["sha"]) == oid(args.head), "Candidate PR changed before merge")
    no_human_block(repo, int(args.pr))
    result = api(f"repos/{repo}/pulls/{args.pr}/merge", token=token, method="PUT",
                 payload={"sha": args.head, "merge_method": "merge"})
    require(result.get("merged") is True, f"Failed to merge candidate PR #{args.pr}")
    print(f"Auto-merged {repo}#{args.pr} at {result.get('sha')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("verify", "merge"))
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--language", choices=list(REPOSITORIES), required=True)
    parser.add_argument("--pr", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    opts = parser.parse_args()
    (verify if opts.mode == 'verify' else merge)(opts)
