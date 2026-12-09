"""Record the reviewed public input revision and version in the Ruby SDK."""

import json
import os
from pathlib import Path
import re
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from changelog import update_sdk_changelog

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
generator, = yaml.safe_load((source / "fern/generators.yml").read_text())["groups"]["ruby-sdk"]["generators"]
metadata.update(generatorName=generator["name"], generatorVersion=generator["version"], generatorConfig=generator["config"],
                cliVersion=json.loads((source / "fern/fern.config.json").read_text())["version"],
                sdkVersion=version, requestedVersion=version, originGitCommit=commit,
                originGitCommitIsDirty=True, invokedBy="ci", ciProvider="github")
metadata_file.write_text(json.dumps(metadata, indent=2) + "\n")

update_sdk_changelog(sdk, source, previous, version, commit, prev_source_commit)
