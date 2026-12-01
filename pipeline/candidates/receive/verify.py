"""Verify a signed SDK candidate and stage its exact source patch in a clean checkout."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import BRANCH, SOURCE, check_index, git, policy, require, sha256, version

SOURCE_ID = 296702792
SIGNER = SOURCE + "/.github/workflows/sdk-candidate.yml"


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", "repos/" + SOURCE + "/" + path]))


def wrapper(language):
    return f"generate-{language}-candidate.yml"


def latest(language):
    runs = api(f"actions/workflows/{wrapper(language)}/runs?branch={BRANCH}&status=success&per_page=30")
    for run in runs["workflow_runs"]:
        if run["event"] in {"push", "workflow_dispatch"} and run["head_repository"]["id"] == SOURCE_ID:
            artifacts = api(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
            if any(a["name"] == "candidate-" + language and not a["expired"] for a in artifacts):
                return run["id"]
    return None


def download(artifact, output, kind):
    require(artifact["size_in_bytes"] < 100_000_000, "Candidate artifact is too large")
    archive = output / "download.zip"
    with archive.open("xb") as target:
        subprocess.run(["gh", "api", f"repos/{SOURCE}/actions/artifacts/{artifact['id']}/zip"], stdout=target, check=True)
    require(artifact["digest"] == "sha256:" + sha256(archive), "Downloaded archive differs from GitHub's artifact digest")
    with zipfile.ZipFile(archive) as z:
        files = z.infolist()
        require(len({f.filename for f in files}) == len(files) and
                all(re.fullmatch(r"[A-Za-z0-9._-]+", f.filename) and f.filename not in {".", "..", "download.zip"}
                    and 0 < f.file_size <= 100_000_000 for f in files), "Invalid candidate archive")
        if kind == "candidate":
            require(len(files) == 3 and z.getinfo("candidate.json").file_size <= 8192 and "candidate.patch" in z.namelist(),
                    "Unexpected candidate archive contents")
        else:
            require(z.namelist() == ["candidate.sigstore.json"] and files[0].file_size <= 1_000_000,
                    "Unexpected signature archive contents")
        for entry in files:
            with z.open(entry) as src, (output / entry.filename).open("xb") as dest:
                shutil.copyfileobj(src, dest)
    archive.unlink()


def verify(language, run_id, sdk, output):
    rules = policy(language)
    require(isinstance(run_id, int) and run_id > 0, "Invalid candidate run")
    run = api(f"actions/runs/{run_id}")
    require(run["id"] == run_id and run["conclusion"] == "success" and run["event"] in {"push", "workflow_dispatch"}
            and run["head_branch"] == BRANCH and run["repository"]["id"] == run["head_repository"]["id"] == SOURCE_ID
            and run["path"] == ".github/workflows/" + wrapper(language), "Expected a successful source workflow on master")
    commit = run["head_sha"]
    require(re.fullmatch("[a-f0-9]{40}", commit), "Invalid source commit")
    candidates = api(f"actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
    output.mkdir(exist_ok=True, parents=True)
    require(not any(output.iterdir()), "Expected an empty verification directory")
    for kind in ("candidate", "signature"):
        artifact, = (a for a in candidates if a["name"] == kind + "-" + language and not a["expired"])
        download(artifact, output, kind)
    manifest = output / "candidate.json"
    results = json.loads(subprocess.check_output([
        "gh", "attestation", "verify", str(manifest), "--bundle", str(output / "candidate.sigstore.json"), "--repo", SOURCE, "--source-ref", "refs/heads/" + BRANCH,
        "--source-digest", commit, "--signer-workflow", SIGNER, "--signer-digest", commit,
        "--deny-self-hosted-runners", "--format", "json",
    ]))
    run_uri = f"https://github.com/{SOURCE}/actions/runs/{run_id}/attempts/{run['run_attempt']}"
    accepted = {run_uri}
    if run["run_attempt"] == 1:
        accepted.add(f"https://github.com/{SOURCE}/actions/runs/{run_id}")
    certificates = [r["verificationResult"]["signature"]["certificate"] for r in results]
    require(any(c["runInvocationURI"] in accepted and c["sourceRepositoryVisibilityAtSigning"] == "public" for c in certificates),
            "The manifest was not signed by this public source run attempt")
    m = json.loads(manifest.read_text())
    require(set(m) == {"schema_version", "language", "version", "source_commit", "sdk_base", "patch_sha256", "package_name",
                       "package_sha256"} and type(m["schema_version"]) is int and m["schema_version"] == 1
            and m["language"] == language and m["source_commit"] == commit, "Unexpected signed manifest")
    name = rules["package_name"].format(version=version(m["version"]))
    patch = output / "candidate.patch"
    require(m["package_name"] == name and sha256(output / name) == m["package_sha256"]
            and sha256(patch) == m["patch_sha256"], "Signed content digest mismatch")
    require(not git(sdk, "status", "--porcelain") and git(sdk, "rev-parse", "HEAD").decode().strip() == m["sdk_base"],
            "Candidate was built for another SDK commit; regenerate from the current base")
    git(sdk, "apply", "--cached", "--binary", "--whitespace=nowarn", str(patch.resolve()))
    check_index(sdk, rules)
    return m


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--language", required=True, choices=["node", "ruby"])
    p.add_argument("--run-id", required=True, type=int)
    p.add_argument("--sdk", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    verify(args.language, args.run_id, args.sdk, args.output)
