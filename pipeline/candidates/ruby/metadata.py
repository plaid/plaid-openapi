"""Record the reviewed public input revision and version in the Ruby SDK."""

import json
import os
from pathlib import Path
import re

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
generator, = yaml.safe_load((source / "fern/generators.yml").read_text())["groups"]["ruby-sdk"]["generators"]
metadata.update(generatorName=generator["name"], generatorVersion=generator["version"], generatorConfig=generator["config"],
                cliVersion=json.loads((source / "fern/fern.config.json").read_text())["version"],
                sdkVersion=version, requestedVersion=version, originGitCommit=commit,
                originGitCommitIsDirty=True, invokedBy="ci", ciProvider="github")
metadata_file.write_text(json.dumps(metadata, indent=2) + "\n")

changelog = sdk / "CHANGELOG.md"
text = changelog.read_text()
heading = f"\n# {previous}\n"
if text.count(heading) != 1 or f"\n# {version}\n" in text:
    raise ValueError("Review the Ruby SDK changelog before inserting a release")
oas_version = yaml.safe_load((source / "2020-09-14.yml").read_bytes())["info"]["version"]
url = f"https://github.com/plaid/plaid-openapi/blob/{commit}/CHANGELOG.md"
changelog.write_text(text.replace(heading, f"\n# {version}\n- Update both clients to [OpenAPI {oas_version}]({url}).\n" + heading))
