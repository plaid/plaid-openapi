"""Bind an approved SDK pull request to its attested source tree and signed tag."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

REPOSITORIES = {
    "go": "plaid/plaid-go",
    "node": "plaid/plaid-node",
    "ruby": "plaid/plaid-ruby",
    "python": "plaid/plaid-python",
    "java": "plaid/plaid-java",
}
TAG_PREFIXES = {"go": "v", "node": "", "ruby": "v", "python": "", "java": "plaid-java-"}
VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def git(sdk, *args, **kwargs):
    return run("git", "-C", str(sdk), "-c", "core.hooksPath=/dev/null", *args, **kwargs)


def api(path, pages=False):
    if pages:
        return [item for page in json.loads(run("gh", "api", "--paginate", "--slurp", path)) for item in page]
    return json.loads(run("gh", "api", path))


def oid(value):
    require(re.fullmatch(r"[0-9a-f]{40}", value) is not None, "Expected a Git object ID")
    return value


def _is_maintainer_review(repo, review, cache):
    if review["user"]["type"] != "User":
        return False
    if review.get("author_association") in {"MEMBER", "OWNER", "COLLABORATOR"}:
        return True
    login = review["user"].get("login", "")
    if not login or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login):
        return False
    if login not in cache:
        perm = api(f"repos/{repo}/collaborators/{login}/permission")
        cache[login] = perm.get("permission") in {"write", "maintain", "admin"}
    return cache[login]


def approved(reviews, head, *, repo=None):
    # GitHub returns reviews chronologically. A later COMMENTED review does not
    # supersede a reviewer's last decision.
    latest = {}
    cache = {}
    for review in reviews:
        if review["state"] not in {"APPROVED", "DISMISSED", "CHANGES_REQUESTED"}:
            continue
        if repo is None:
            is_maint = review["user"]["type"] == "User" and review.get("author_association") in {"MEMBER", "OWNER", "COLLABORATOR"}
        else:
            is_maint = _is_maintainer_review(repo, review, cache)
        if is_maint:
            latest[review["user"]["id"]] = review
    return (any(r["state"] == "APPROVED" and r["commit_id"] == head for r in latest.values())
            and all(r["state"] != "CHANGES_REQUESTED" for r in latest.values()))


def merged_candidate(language, pr_number):
    repo = REPOSITORIES[language]
    require(os.environ["GITHUB_REPOSITORY"] == repo and os.environ["GITHUB_REF"] == "refs/heads/master",
            "Release verification requires the destination repository's master branch")
    if not pr_number:
        push_sha = oid(os.environ.get("GITHUB_SHA", ""))
        associated = api(f"repos/{repo}/commits/{push_sha}/pulls?per_page=100", pages=True)
        matches = [
            p for p in associated
            if p.get("merged_at")
            and p.get("merge_commit_sha") == push_sha
            and p.get("base", {}).get("repo", {}).get("full_name") == repo
            and p.get("base", {}).get("ref") == "master"
            and p.get("head", {}).get("repo", {}).get("full_name") == repo
            and re.fullmatch(rf"sdk-candidate/{language}/([1-9][0-9]*)", p.get("head", {}).get("ref", ""))
        ]
        require(len(matches) == 1, f"Expected one merged {language} candidate PR for commit {push_sha}")
        pr_number = str(matches[0]["number"])
    require(re.fullmatch(r"[1-9][0-9]*", pr_number) is not None, "Expected a pull request number")
    pr = api(f"repos/{repo}/pulls/{pr_number}")
    require(pr["merged"] and pr["base"]["repo"]["full_name"] == repo and pr["base"]["ref"] == "master"
            and pr["head"]["repo"]["full_name"] == repo, "Expected a merged destination-repository candidate PR")
    source_run = re.fullmatch(rf"sdk-candidate/{language}/([1-9][0-9]*)", pr["head"]["ref"])
    require(source_run, "Unexpected candidate branch")
    app_slug = os.environ["SDK_CANDIDATE_APP_SLUG"]
    require(re.fullmatch(r"[a-z0-9-]+", app_slug) is not None, "Configure the candidate creator App")
    bot = api(f"users/{app_slug}%5Bbot%5D")
    require(pr["user"]["type"] == bot["type"] == "Bot" and pr["user"]["id"] == bot["id"],
            "Candidate PR author differs from the configured App")
    commit, head = oid(pr["merge_commit_sha"]), oid(pr["head"]["sha"])
    reviews = api(f"repos/{repo}/pulls/{pr_number}/reviews?per_page=100", pages=True)
    merge_slug = os.environ.get("SDK_MERGE_APP_SLUG", "")
    auto_merged = False
    if merge_slug and re.fullmatch(r"[a-z0-9-]+", merge_slug) and merge_slug != app_slug:
        merge_bot = api(f"users/{merge_slug}%5Bbot%5D")
        merged_by = pr.get("merged_by") or {}
        auto_merged = (merged_by.get("type") == merge_bot["type"] == "Bot" and merged_by.get("id") == merge_bot["id"])
    if auto_merged:
        latest = {}
        cache = {}
        for review in reviews:
            if review["state"] not in {"APPROVED", "DISMISSED", "CHANGES_REQUESTED"}:
                continue
            if _is_maintainer_review(repo, review, cache):
                latest[review["user"]["id"]] = review
        require(all(r["state"] != "CHANGES_REQUESTED" for r in latest.values()),
                "Human changes-requested review blocks tagging")
    else:
        require(approved(reviews, head, repo=repo), "A human maintainer must approve the exact candidate head")
    statuses = api(f"repos/{repo}/commits/{head}/statuses?per_page=100", pages=True)
    status = next((s for s in statuses if s["context"] == "ci/circleci: build"), None)
    require(status and status["state"] == "success", "Expected the required passing CircleCI status on the approved head")
    return pr_number, source_run[1], commit, head, auto_merged


def retained_manifest(sdk, language, source_run, commit):
    with tempfile.TemporaryDirectory() as temporary:
        out = Path(temporary) / "verified"
        verifier = Path(__file__).resolve().parents[1] / "receive/verify_merged.py"
        subprocess.run(["python3", str(verifier), "--language", language, "--run-id", source_run,
                        "--sdk", str(sdk.resolve()), "--commit", commit, "--output", str(out)], check=True)
        return (out / "candidate.json").read_bytes()


def verify(args):
    pr_number, source_run, commit, head, auto_merged = merged_candidate(args.language, args.pr)
    remote = "https://github.com/" + REPOSITORIES[args.language] + ".git"
    master = oid(api(f"repos/{REPOSITORIES[args.language]}/git/ref/heads/master")["object"]["sha"])
    git(args.sdk, "fetch", "--no-tags", remote, master, commit, head)
    require(subprocess.run(["git", "-C", str(args.sdk), "merge-base", "--is-ancestor", commit, master]).returncode == 0,
            "Merged candidate commit is not an ancestor of master")
    base = oid(git(args.sdk, "rev-parse", commit + "^1"))
    tree = oid(git(args.sdk, "rev-parse", commit + "^{tree}"))
    require(tree == git(args.sdk, "rev-parse", head + "^{tree}"), "The approved tree differs from the merged tree")
    manifest_bytes = retained_manifest(args.sdk, args.language, source_run, commit)
    manifest = json.loads(manifest_bytes)
    require(manifest["sdk_base"] == base, "The signed base must be the merged commit's first parent")
    if auto_merged:
        require(manifest.get("breaking") is False, "Auto-merged candidate must be marked non-breaking")
    version = manifest["version"]
    require(re.fullmatch(VERSION, version) is not None, "Only stable versions can be auto-tagged")
    if args.language == "go":
        metadata = json.loads(git(args.sdk, "show", commit + ":.fern/metadata.json"))
        raw_version = metadata.get("sdkVersion", "")
        require(isinstance(raw_version, str) and raw_version.startswith("v"), "Expected Go SDK version with leading v")
        packaged_version = raw_version.removeprefix("v")
        go_mod = git(args.sdk, "show", commit + ":go.mod")
        mod_majors = re.findall(r"^module github\.com/plaid/plaid-go/v([1-9][0-9]*)$", go_mod, re.MULTILINE)
        require(len(mod_majors) == 1 and mod_majors[0] == packaged_version.split(".")[0],
                "Go module major differs from packaged SDK version")
    elif args.language == "node":
        packaged_version = json.loads(git(args.sdk, "show", commit + ":package.json"))["version"]
    elif args.language == "ruby":
        # Read the gem's literal version without evaluating code from the release.
        source = git(args.sdk, "show", commit + ":lib/plaid/version.rb")
        versions = re.findall(r'^  VERSION = "([0-9.]+)"$', source, re.MULTILINE)
        require(len(versions) == 1, "Expected a single literal Ruby SDK version")
        packaged_version = versions[0]
    elif args.language == "python":
        source = git(args.sdk, "show", commit + ":pyproject.toml")
        versions = re.findall(r'^version = "([0-9.]+)"$', source, re.MULTILINE)
        require(len(versions) == 1, "Expected a single literal Python SDK version")
        packaged_version = versions[0]
    elif args.language == "java":
        source = git(args.sdk, "show", commit + ":build.gradle")
        top_versions = re.findall(r"^version = '([0-9.]+)'$", source, re.MULTILINE)
        pub_versions = re.findall(r"^            version = '([0-9.]+)'$", source, re.MULTILINE)
        require(len(top_versions) == 1 and pub_versions == top_versions, "Expected a single literal Java SDK version")
        packaged_version = top_versions[0]
    else:
        raise ValueError(f"Unknown SDK language: {args.language}")
    require(version == packaged_version, "Packaged SDK version differs from the signed candidate version")
    outputs = dict(pr=pr_number, commit=commit, head=head, tree=tree, version=version, source_run=source_run,
                   manifest=hashlib.sha256(manifest_bytes).hexdigest())
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as target:
        for key, value in outputs.items():
            print(f"{key}={value}", file=target)
    print(f"Verified {args.language} {version} (PR #{pr_number}) at merged commit {commit}, source run {source_run}")


def release_tag(language, version):
    require(re.fullmatch(VERSION, version) is not None, "Invalid stable release version")
    return TAG_PREFIXES[language] + version


def sign(args):
    require(os.environ.get("SDK_SIGNED_TAGS_ENABLED") == "true", "Signed tag publication is disabled")
    expected_publisher = os.environ["SDK_RELEASE_APP_SLUG"]
    require(expected_publisher and os.environ["ACTUAL_RELEASE_APP_SLUG"] == expected_publisher
            and expected_publisher != os.environ["SDK_CANDIDATE_APP_SLUG"], "Expected the dedicated publisher App")
    _, source_run, commit, head, _ = merged_candidate(args.language, args.pr)
    require(commit == oid(args.commit) and head == oid(args.head) and source_run == args.source_run, "Verified candidate changed")
    require(re.fullmatch(r"[0-9a-f]{64}", args.manifest), "Expected the verified manifest digest")
    repo = REPOSITORIES[args.language]
    remote = f"https://github.com/{repo}.git"
    master = oid(api(f"repos/{repo}/git/ref/heads/master")["object"]["sha"])
    git(args.sdk, "fetch", "--no-tags", remote, master, commit)
    require(subprocess.run(["git", "-C", str(args.sdk), "merge-base", "--is-ancestor", commit, master]).returncode == 0,
            "Merged candidate commit is not an ancestor of master")
    require(git(args.sdk, "rev-parse", commit + "^{tree}") == oid(args.tree), "Verified tree changed")
    tag = release_tag(args.language, args.version)
    message = f"Release {repo} {tag}\n\nCandidate-Run: {source_run}\nCandidate-SHA256: {args.manifest}"
    with tempfile.TemporaryDirectory() as tmp:
        private = Path(tmp) / "key"
        private.write_text(os.environ["SDK_SIGNING_PRIVATE_KEY"].strip() + "\n")
        private.chmod(0o600)
        public = os.environ["SDK_SIGNING_PUBLIC_KEY"].strip().split()[:2]
        require(len(public) == 2 and public[0] == "ssh-ed25519" and
                run("ssh-keygen", "-y", "-P", "", "-f", str(private)).split()[:2] == public,
                "Signing key differs from the configured public key")
        signers = Path(tmp) / "allowed-signers"
        signers.write_text("sdk-release@plaid.com " + " ".join(public) + "\n")
        for k, v in {"user.name": "Plaid SDK release", "user.email": "sdk-release@plaid.com",
                     "gpg.format": "ssh", "gpg.ssh.allowedSignersFile": str(signers), "user.signingkey": str(private)}.items():
            git(args.sdk, "config", "--local", k, v)
        remote_tags = [line.split()[1].removeprefix("refs/tags/") for line in git(args.sdk, "ls-remote", "--refs", "--tags", remote).splitlines()]
        if tag in remote_tags:
            git(args.sdk, "fetch", "--no-tags", remote, f"refs/tags/{tag}:refs/tags/{tag}")
        else:
            prefix = TAG_PREFIXES[args.language]
            versions = [tuple(map(int, s.removeprefix(prefix).split("."))) for s in remote_tags
                        if re.fullmatch(prefix + VERSION, s)]
            require(versions and tuple(map(int, args.version.split("."))) > max(versions), "Version must advance the latest stable tag")
            git(args.sdk, "tag", "-s", tag, commit, "-m", message)
        require(git(args.sdk, "rev-parse", tag + "^{commit}") == commit, "Release tag targets another commit")
        git(args.sdk, "verify-tag", tag)
        require(git(args.sdk, "cat-file", "tag", tag).split("\n\n", 1)[1].split("-----BEGIN SSH SIGNATURE-----")[0].strip() == message,
                "Unexpected release tag evidence")
        if tag not in remote_tags:
            current_master = oid(api(f"repos/{repo}/git/ref/heads/master")["object"]["sha"])
            git(args.sdk, "fetch", "--no-tags", remote, current_master)
            require(subprocess.run(["git", "-C", str(args.sdk), "merge-base", "--is-ancestor", commit, current_master]).returncode == 0,
                    "Merged candidate commit is no longer on master")
            auth = base64.b64encode(("x-access-token:" + os.environ["SDK_RELEASE_TOKEN"]).encode()).decode()
            env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                       GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + auth)
            git(args.sdk, "push", remote, f"refs/tags/{tag}:refs/tags/{tag}", env=env)
        peeled = git(args.sdk, "ls-remote", remote, f"refs/tags/{tag}^{{}}").split()
        require(peeled and peeled[0] == commit, "Remote signed tag readback failed")
        print(f"Verified signed tag {repo}@{tag} at {commit}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("verify", "sign"))
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--language", choices=list(REPOSITORIES), required=True)
    parser.add_argument("--pr", default="")
    for arg in ("commit", "head", "tree", "version", "manifest", "source-run"):
        parser.add_argument("--" + arg)
    options = parser.parse_args()
    (verify if options.mode == "verify" else sign)(options)
