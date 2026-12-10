"""Verify the signed SDK source manifest and retain its proof in the candidate PR."""
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import BRANCH, SOURCE, git, policy, require, version

PROOF = ".github/sdk-candidate/"
FILES = {"manifest.json": ("candidate.json", 8192), "manifest.sigstore.json": ("candidate.sigstore.json", 1_000_000)}
SIGNER = SOURCE + "/.github/workflows/sdk-candidate.yml"


def verify_manifest(language, run_id, directory, *, attempt=None, expected_source=None):
    rules = policy(language)
    require(isinstance(run_id, int) and run_id > 0, "Invalid source run ID")
    manifest = directory / "candidate.json"
    m = json.loads(manifest.read_text())
    required_keys = {"schema_version", "language", "version", "source_commit", "sdk_base", "sdk_tree", "patch_sha256",
                     "package_name", "package_sha256"}
    require(required_keys <= set(m) <= (required_keys | {"breaking"})
            and type(m["schema_version"]) is int and m["schema_version"] == 2
            and m["language"] == language
            and ("breaking" not in m or type(m["breaking"]) is bool), "Unexpected signed manifest")
    require(all(re.fullmatch("[a-f0-9]{40}", m[key]) for key in ("source_commit", "sdk_base", "sdk_tree"))
            and all(re.fullmatch("[a-f0-9]{64}", m[key]) for key in ("patch_sha256", "package_sha256")),
            "Invalid candidate commit, tree or content digest")
    commit = m["source_commit"]
    require(expected_source is None or expected_source == commit, "Different source commit")
    require(m["package_name"] == rules["package_name"].format(version=version(m["version"])), "Unexpected package name")
    ref = "refs/heads/" + BRANCH
    bundle = directory / "candidate.sigstore.json"
    results = json.loads(subprocess.check_output([
        "gh", "attestation", "verify", str(manifest), "--bundle", str(bundle), "--repo", SOURCE,
        "--source-ref", ref, "--source-digest", commit, "--signer-workflow", SIGNER, "--signer-digest", commit,
        "--deny-self-hosted-runners", "--format", "json",
    ]))
    run_uri = f"https://github.com/{SOURCE}/actions/runs/{run_id}"
    caller = dict(repository="https://github.com/" + SOURCE, path=f".github/workflows/generate-{language}-candidate.yml", ref=ref)
    for result in results:
        proof = result["verificationResult"]
        cert = proof["signature"]["certificate"]
        predicate = proof["statement"]["predicate"]
        build = predicate["buildDefinition"]
        invocation = predicate["runDetails"]["metadata"]["invocationId"]
        match = re.fullmatch(re.escape(run_uri) + "/attempts/([1-9][0-9]*)", invocation)
        if (not match or attempt is not None and int(match[1]) != attempt
                or cert["runInvocationURI"] not in {run_uri, invocation} or cert["sourceRepositoryVisibilityAtSigning"] != "public"):
            continue
        if (build["externalParameters"]["workflow"] == caller and
                build["internalParameters"]["github"]["event_name"] in {"push", "workflow_dispatch"}):
            return m
    raise ValueError("The signed provenance does not identify the expected caller and source run attempt")


def evidence_files(sdk, revision, *, allow_empty=False):
    entries = git(sdk, "ls-tree", "-r", "-z", revision, "--", PROOF.rstrip("/")).split(b"\0")
    found = {}
    for entry in filter(None, entries):
        header, encoded_name = entry.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        name = encoded_name.decode()
        require(mode == "100644" and kind == "blob" and name in {PROOF + f for f in FILES},
                "Unexpected path or mode in candidate evidence")
        found[name.removeprefix(PROOF)] = oid
    require(set(found) == set(FILES) or allow_empty and not found, "Incomplete candidate evidence")
    return found


def stage_evidence(sdk, directory):
    # Only these two files are added outside the policy-checked source patch.
    evidence_files(sdk, "HEAD", allow_empty=True)
    for filename, (downloaded, _) in FILES.items():
        oid = git(sdk, "hash-object", "-w", str(directory / downloaded)).decode().strip()
        git(sdk, "update-index", "--add", "--cacheinfo", "100644", oid, PROOF + filename)
