"""Verify a merged candidate using its retained proof and Git objects."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from receive.evidence import FILES, PROOF, evidence_files, verify_manifest
from common import check_index, git, policy, require, source_patch


def verify_merged(language, run_id, sdk, commit, output):
    require(re.fullmatch("[0-9a-f]{40}", commit), "Expected a full merged commit ID")
    base = git(sdk, "rev-parse", commit + "^1").decode().strip()
    previous = evidence_files(sdk, base, allow_empty=True)
    retained = evidence_files(sdk, commit)
    output.mkdir(exist_ok=True, parents=True)
    require(not any(output.iterdir()), "Expected an empty verification directory")
    for filename, (name, limit) in FILES.items():
        oid = retained[filename]
        require(0 < int(git(sdk, "cat-file", "-s", oid)) <= limit, "Invalid evidence blob size")
        (output / name).write_bytes(git(sdk, "cat-file", "blob", oid))
    m = verify_manifest(language, run_id, output)
    require(m["sdk_base"] == base, "Merged parent differs from the signed SDK base")

    # Reconstruct what generation tested before the receiver attached this
    # release's evidence. On subsequent releases the base includes older proof.
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(sdk, "read-tree", commit, env=env)
        for filename in FILES:
            if filename in previous:
                git(sdk, "update-index", "--cacheinfo", "100644", previous[filename], PROOF + filename, env=env)
            else:
                git(sdk, "update-index", "--force-remove", PROOF + filename, env=env)
        require(git(sdk, "write-tree", env=env).decode().strip() == m["sdk_tree"], "Merged source tree differs from the signed candidate")
        check_index(sdk, policy(language), base, env)
        require(hashlib.sha256(source_patch(sdk, base, env)).hexdigest() == m["patch_sha256"],
                "Merged diff differs from the signed candidate patch")
    return m


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", choices=["go", "node", "ruby", "python", "java"], required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    verify_merged(args.language, args.run_id, args.sdk, args.commit, args.output)
