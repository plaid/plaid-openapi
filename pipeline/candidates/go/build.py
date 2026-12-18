"""Build, validate, and archive a Go SDK candidate using the shared candidate pipeline."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "pipeline/candidates"))
sys.path.insert(0, str(ROOT / "pipeline/generation"))

from changelog import update_sdk_changelog
import common as gen_common
import generate as go_gen
from overlay_coverage import validate as validate_overlay


def assert_go_checkout(sdk: Path, module: str) -> None:
    gen_common.require((sdk / ".fernignore").is_file(), "Go SDK missing .fernignore")
    gen_common.require((sdk / "go.mod").read_text(encoding="utf-8").splitlines()[0] == "module " + module,
                       "Go SDK module does not match configured major")
    for name in ("internal/caller.go", "internal/destination.go", "core/custom_endpoint.go",
                 "option/custom_endpoint.go", "README.md", "CHANGELOG.md", "LICENSE", ".github/CODEOWNERS"):
        gen_common.require((sdk / name).is_file(), f"Go SDK checkout is missing {name}")
    gen_common.require(not gen_common.git(sdk, "status", "--porcelain"), "Go SDK checkout must start clean")
    gen_common.entries(sdk)


def build_go_candidate(
    sdk: Path,
    source: Path,
    output: Path,
    next_version: str,
    source_commit: str,
    *,
    breaking_from_inputs: bool,
    auto_major: bool = False,
) -> dict:
    values = go_gen.settings()
    spec_bytes = (source / "2020-09-14.yml").read_bytes()
    validate_overlay(spec_bytes, (source / "fern/openapi-overlay.yml").read_bytes())

    metadata_path = sdk / ".fern/metadata.json"
    prev_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    prev_version = prev_metadata["sdkVersion"].removeprefix("v")
    prev_source_commit = prev_metadata.get("originGitCommit", "")

    current_major = go_gen.current_major(sdk, values)
    next_major = int(next_version.split(".")[0])
    gen_common.require(
        next_major in {current_major, current_major + 1},
        "Go candidate major version must stay on the current major or advance by one",
    )
    module = f"github.com/plaid/plaid-go/v{next_major}"
    assert_go_checkout(sdk, f"github.com/plaid/plaid-go/v{current_major}")

    base_sha = gen_common.git(sdk, "rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(prefix="go-candidate-") as tmp_name:
        work = Path(tmp_name).resolve()
        baseline_dir = work / "before"
        gen_common.run(["git", "clone", "--shared", str(sdk), str(baseline_dir)])
        gen_common.git(baseline_dir, "checkout", "--detach", base_sha)

        if next_major != current_major:
            go_gen.rewrite_module(sdk, current_major, next_major)

        go_gen.generate_candidate(sdk, spec_bytes, next_version, values, work / "candidate")

        apidiff_breaking = next_major != current_major
        if next_major == current_major:
            comparison = work / "comparison"
            comparison.mkdir()
            changes = go_gen.compatibility_gate(
                baseline_dir, sdk, module, True, values, comparison, allow_breaking=True
            )
            apidiff_breaking = bool(changes.strip())
            if apidiff_breaking:
                if auto_major:
                    next_major = current_major + 1
                    next_version = f"{next_major}.0.0"
                    module = f"github.com/plaid/plaid-go/v{next_major}"
                    print(f"Go apidiff detected breaking changes; auto-selecting major version v{next_version}")
                    # Restore sdk cleanly to base_sha, rewrite module to v{next_major}, and regenerate.
                    gen_common.git(sdk, "reset", "--hard", base_sha)
                    gen_common.git(sdk, "clean", "-fdx")
                    go_gen.rewrite_module(sdk, current_major, next_major)
                    go_gen.generate_candidate(sdk, spec_bytes, next_version, values, work / "major-candidate")
                else:
                    print("Go apidiff detected breaking changes; marking candidate as breaking")
            else:
                print("Go apidiff against SDK base: breaking=False")

    # Record source provenance and update CHANGELOG.md with inline OpenAPI schema notes.
    go_gen.sanitize_metadata(sdk, next_version, module, values)
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata.update(
        originGitCommit=source_commit,
        originGitCommitIsDirty=False,
        invokedBy="ci",
        ciProvider="github",
        requestedVersion="v" + next_version,
    )
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    update_sdk_changelog(sdk, source, prev_version, next_version, source_commit, prev_source_commit)

    # Reset any intermediate local commits created during generation so the candidate patch
    # applies cleanly as a single diff against the original SDK base commit.
    gen_common.git(sdk, "reset", "--soft", base_sha)
    gen_common.git(sdk, "add", "-A")
    gen_common.approved_generated_changes(sdk, sdk, next_major, base_ref=base_sha)

    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"plaid-go-v{next_version}.tar.gz"
    gen_common.archive_sdk(sdk, archive)
    return {
        "breaking": bool(breaking_from_inputs or apidiff_breaking),
        "version": next_version,
        "package": str(archive),
    }


def main() -> None:
    sdk = Path(os.environ["SDK_DIR"]).resolve()
    source = Path(os.environ["SOURCE_DIR"]).resolve()
    output = Path(os.environ["OUTPUT_DIR"]).resolve()
    next_version = os.environ["CANDIDATE_VERSION"]
    source_commit = os.environ["SOURCE_COMMIT"]
    breaking_from_inputs = os.environ.get("GO_INPUTS_BREAKING", "true").lower() == "true"
    auto_major = os.environ.get("AUTO_MAJOR", "false").lower() == "true"
    result = build_go_candidate(
        sdk,
        source,
        output,
        next_version,
        source_commit,
        breaking_from_inputs=breaking_from_inputs,
        auto_major=auto_major,
    )
    result_path = os.environ.get("GO_RESULT_PATH")
    if result_path:
        Path(result_path).write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
