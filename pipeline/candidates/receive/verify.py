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
from common import BRANCH, SOURCE, check_index, git, policy, require, sha256
from receive.evidence import stage_evidence, verify_manifest

SOURCE_ID = 296702792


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
    m = verify_manifest(language, run_id, output, attempt=run["run_attempt"], expected_source=commit)
    name = m["package_name"]
    patch = output / "candidate.patch"
    require(m["package_name"] == name and sha256(output / name) == m["package_sha256"]
            and sha256(patch) == m["patch_sha256"], "Signed content digest mismatch")
    require(not git(sdk, "status", "--porcelain") and git(sdk, "rev-parse", "HEAD").decode().strip() == m["sdk_base"],
            "Candidate was built for another SDK commit; regenerate from the current base")
    git(sdk, "apply", "--cached", "--binary", "--whitespace=nowarn", str(patch.resolve()))
    check_index(sdk, rules)
    require(git(sdk, "write-tree").decode().strip() == m["sdk_tree"], "Patch does not reproduce the signed SDK tree")
    stage_evidence(sdk, output)
    return m


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--language", required=True, choices=["go", "node", "ruby", "python", "java"])
    p.add_argument("--run-id", required=True, type=int)
    p.add_argument("--sdk", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    verify(args.language, args.run_id, args.sdk, args.output)
