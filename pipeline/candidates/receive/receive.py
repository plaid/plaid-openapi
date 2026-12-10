"""Open only the attested source on an App-owned candidate branch."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from verify import SOURCE, git, latest, policy, require, verify

REPO_IDS = {"go": 31613394, "node": 9018691, "ruby": 16990413, "python": 17010581, "java": 18169577}


def outputs(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for name, value in values.items():
            print(name.replace("_", "-") + "=" + str(value), file=out)


def gh_api(path, env=None):
    return json.loads(subprocess.check_output(["gh", "api", path], env=env))


def open_draft(sdk, language, run_id, m):
    repo = "plaid/plaid-" + language
    base = m["sdk_base"]
    branch = f"sdk-candidate/{language}/{run_id}"
    slug = os.environ["APP_SLUG"]
    require(slug and slug == os.environ["EXPECTED_APP_SLUG"] and re.fullmatch("[a-z0-9-]+", slug), "Unexpected candidate App")
    token = os.environ["APP_TOKEN"]
    auth = {**os.environ, "GH_TOKEN": token}
    access = gh_api("installation/repositories?per_page=100", auth)
    require(access["total_count"] == 1 and len(access["repositories"]) == 1 and
            access["repositories"][0]["id"] == REPO_IDS[language], "Installation token must be scoped to the destination")
    bot_id = gh_api("users/" + slug + "%5Bbot%5D")["id"]
    remote = f"https://github.com/{repo}.git"
    head = gh_api(f"repos/{repo}/git/ref/heads/master")["object"]["sha"]
    require(head == base, "SDK master changed after candidate verification")
    tree = git(sdk, "write-tree").decode().strip()
    prs = gh_api(f"repos/{repo}/pulls?head=plaid%3A{branch}&base=master&state=all&per_page=2")
    require(len(prs) <= 1, "Multiple PRs already reference the candidate branch")
    refs = git(sdk, "ls-remote", "--refs", remote, "refs/heads/" + branch).decode().split()
    if refs:
        candidate = refs[0]
        git(sdk, "fetch", "--no-tags", remote, candidate)
        require(git(sdk, "show", "-s", "--format=%P %T", candidate).decode().split() == [base, tree],
                "Existing candidate branch has different contents or ancestry")
    else:
        require(not prs, "The prior candidate PR was closed or its branch was deleted")
        identity = {"GIT_AUTHOR_NAME": slug + "[bot]", "GIT_COMMITTER_NAME": slug + "[bot]",
                    "GIT_AUTHOR_EMAIL": f"{bot_id}+{slug}[bot]@users.noreply.github.com",
                    "GIT_COMMITTER_EMAIL": f"{bot_id}+{slug}[bot]@users.noreply.github.com"}
        candidate = subprocess.check_output(["git", "commit-tree", tree, "-p", base, "-m",
                                             f"Generate the {language} SDK candidate {m['version']}"],
                                            cwd=sdk, env={**os.environ, **identity}, text=True).strip()
        credential = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
               "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + credential, "GIT_TERMINAL_PROMPT": "0"}
        subprocess.run(["git", "push", remote, candidate + ":refs/heads/" + branch], cwd=sdk, env=env, check=True)
    if prs:
        pr = prs[0]
        require(pr["user"]["id"] == bot_id and pr["head"]["sha"] == candidate and pr["head"]["repo"]["id"] == REPO_IDS[language]
                and pr["base"]["repo"]["id"] == REPO_IDS[language], "Different candidate PR already uses this branch")
    else:
        is_breaking = m.get("breaking", True) is not False
        draft = is_breaking or os.environ.get("AUTO_MERGE_READY") != "true"
        checker = "`apidiff`" if language == "go" else "`fern diff`"
        compat_note = ("Marked as breaking (or major bump) — kept as draft for human review."
                       if is_breaking else f"Verified non-breaking by {checker} against the previous release.")
        body = (f"Review the generated {language} SDK for {m['version']} against the "
                f"[OpenAPI change](https://github.com/{SOURCE}/commit/{m['source_commit']}). "
                f"The [candidate build](https://github.com/{SOURCE}/actions/runs/{run_id}) records the tested package and source patch. "
                f"{compat_note}")
        data = json.dumps(dict(title=f"Update the {language} SDK to {m['version']}", head=branch, base="master", body=body, draft=draft))
        pr = json.loads(subprocess.check_output(["gh", "api", "-X", "POST", "repos/" + repo + "/pulls", "--input", "-"],
                                                input=data, text=True, env=auth))
    require(pr["user"]["id"] == bot_id and pr["head"]["sha"] == candidate, "Unexpected candidate PR author or commit")
    return pr["html_url"]


def main():
    lang = os.environ["CANDIDATE_LANGUAGE"]
    policy(lang)
    mode = os.environ["CANDIDATE_MODE"]
    require(mode in {"verify", "open"}, "Unknown candidate operation")
    require(os.environ["GITHUB_REPOSITORY"] == "plaid/plaid-" + lang and
            os.environ["GITHUB_REF"] == "refs/heads/master" and
            os.environ["GITHUB_EVENT_NAME"] in {"schedule", "workflow_dispatch"} and
            int(os.environ["GITHUB_REPOSITORY_ID"]) == REPO_IDS[lang], "Only the public SDK default branch may receive candidates")
    raw = os.environ.get("SOURCE_RUN_ID", "")
    require(not raw or re.fullmatch("[1-9][0-9]{0,18}", raw), "Invalid source run ID")
    run_id = int(raw) if raw else latest(lang)
    if run_id is None:
        print("No successful candidate with an available artifact")
        return
    if not raw and os.environ["GITHUB_EVENT_NAME"] == "schedule":
        prior = gh_api(f"repos/plaid/plaid-{lang}/pulls?head=plaid%3Asdk-candidate/{lang}/{run_id}&base=master&state=closed&per_page=2")
        if prior:
            print("This SDK candidate has already been reviewed or closed")
            return
    sdk = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        m = verify(lang, run_id, sdk, Path(tmp))
        outputs(run_id=run_id, sdk_base=m["sdk_base"], source_commit=m["source_commit"], version=m["version"])
        if mode == "open":
            outputs(pr_url=open_draft(sdk, lang, run_id, m))


if __name__ == "__main__":
    main()
