"""Update Java SDK build.gradle version, Fern metadata, and changelog."""

import json
import os
from pathlib import Path
import re
import sys


def update_build_gradle_version(text, old_version, new_version):
    top_re = re.compile(r"(?m)^(version = ')([^']+)(')$")
    pub_re = re.compile(r"(?m)^(            version = ')([^']+)(')$")
    top_matches = list(top_re.finditer(text))
    pub_matches = list(pub_re.finditer(text))
    if len(top_matches) != 1 or top_matches[0].group(2) != old_version:
        raise ValueError("Review build.gradle top-level version before updating")
    if len(pub_matches) != 1 or pub_matches[0].group(2) != old_version:
        raise ValueError("Review build.gradle MavenPublication version before updating")
    text = top_re.sub(lambda m: f"{m.group(1)}{new_version}{m.group(3)}", text, count=1)
    text = pub_re.sub(lambda m: f"{m.group(1)}{new_version}{m.group(3)}", text, count=1)
    return text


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
    generator, = yaml.safe_load((source / "fern/generators.yml").read_text())["groups"]["java-sdk"]["generators"]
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

    build_gradle = sdk / "build.gradle"
    build_gradle.write_text(update_build_gradle_version(build_gradle.read_text(), previous, version))

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from changelog import update_sdk_changelog
    update_sdk_changelog(sdk, source, previous, version, commit, prev_source_commit)


if __name__ == "__main__":
    main()
