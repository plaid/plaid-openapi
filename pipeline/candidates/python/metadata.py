"""Update Python SDK version, Fern metadata, and changelog."""

import json
import os
from pathlib import Path
import re
import sys


def update_pyproject_version(text, old_version, new_version):
    pattern = re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")$')
    matches = list(pattern.finditer(text))
    if len(matches) != 1 or matches[0].group(2) != old_version:
        raise ValueError("Review pyproject.toml version before updating")
    return pattern.sub(lambda m: f"{m.group(1)}{new_version}{m.group(3)}", text, count=1)


def main():
    import yaml

    sdk = Path(os.environ["SDK_DIR"])
    source = Path(os.environ["SOURCE_DIR"])
    version = os.environ["CANDIDATE_VERSION"]
    commit = os.environ["SOURCE_COMMIT"]
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("Expected the exact public OpenAPI commit")

    metadata_file = sdk / ".fern/metadata.json"
    metadata = json.loads(metadata_file.read_text())
    previous = metadata["sdkVersion"]
    prev_source_commit = metadata.get("originGitCommit", "")
    generator, = yaml.safe_load((source / "fern/generators.yml").read_text())["groups"]["python-sdk"]["generators"]
    metadata.update(
        generatorName=generator["name"],
        generatorVersion=generator["version"],
        generatorConfig=generator["config"],
        cliVersion=json.loads((source / "fern/fern.config.json").read_text())["version"],
        sdkVersion=version,
        requestedVersion=version,
        originGitCommit=commit,
        originGitCommitIsDirty=True,
        invokedBy="ci",
        ciProvider="github",
    )
    metadata_file.write_text(json.dumps(metadata, indent=2) + "\n")

    pyproject = sdk / "pyproject.toml"
    pyproject.write_text(update_pyproject_version(pyproject.read_text(), previous, version))

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from changelog import update_sdk_changelog
    update_sdk_changelog(sdk, source, previous, version, commit, prev_source_commit)


if __name__ == "__main__":
    main()
