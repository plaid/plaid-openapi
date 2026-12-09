"""Preserve the shipped package contract when Fern produces unpackaged TypeScript."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import yaml

from exports import update_exports
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from changelog import update_sdk_changelog

sdk = Path(os.environ["SDK_DIR"])
generated = Path(os.environ["FERN_OUTPUT"])
generated_src = generated / "src" if (generated / "src").is_dir() else generated
source = Path(os.environ["SOURCE_DIR"])
new_version = os.environ["CANDIDATE_VERSION"]
package_file = sdk / "package.json"
package = json.loads(package_file.read_text())
old_version = package["version"]
if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", old_version) or tuple(map(int, new_version.split("."))) <= tuple(map(int, old_version.split("."))):
    raise ValueError("The candidate must advance the SDK's published version")

# Local source output omits the npm identity and defaults to two retries.
# Limit normalization to the known transport changes in this generator.
for relative in ["BaseClient.ts", "core/fetcher/makePassthroughRequest.ts", "core/fetcher/requestWithRetries.ts"]:
    released = (sdk / "src" / relative).read_text()
    expected = "\n".join(line for line in released.split("\n")
                         if not line.startswith(("// Plaid: callers opt in", "// transfer or payment")))
    expected = expected.replace("Defaults to 0.", "Defaults to 2.").replace("DEFAULT_MAX_RETRIES = 0;", "DEFAULT_MAX_RETRIES = 2;")
    if relative == "BaseClient.ts":
        if (generated_src / relative).read_text().find('"X-Fern-SDK-Name": "plaid",') != -1:
            expected = expected.replace(old_version, new_version)
        else:
            for header in ['"X-Fern-SDK-Name": "plaid",', f'"X-Fern-SDK-Version": "{old_version}",',
                           f'"User-Agent": "plaid/{old_version}",']:
                line = "            " + header + "\n"
                if expected.count(line) != 1:
                    raise ValueError("Review the released SDK identity headers")
                expected = expected.replace(line, "")
    fresh = generated_src / relative
    if fresh.read_text() != expected:
        raise ValueError(f"Review generator transport changes in {relative}")
    fresh.write_text(released.replace(old_version, new_version) if relative == "BaseClient.ts" else released)

version_file = generated_src / "version.ts"
if (sdk / "src/version.ts").read_text() != f'export const SDK_VERSION = "{old_version}";\n':
    raise ValueError("Review the generated SDK version export")
if version_file.exists():
    if version_file.read_text() != f'export const SDK_VERSION = "{new_version}";\n':
        raise ValueError("Review the generated SDK version export")
version_file.write_text(f'export const SDK_VERSION = "{new_version}";\n')

def sources(directory):
    return ["src/" + p.relative_to(directory).as_posix() for p in directory.rglob("exports.ts")]

package["exports"] = update_exports(package["exports"], sources(sdk / "src"), sources(generated_src))
if any(p.is_symlink() for p in generated.rglob("*")):
    raise ValueError("Generated source contained a symlink")
shutil.rmtree(sdk / "src")
shutil.copytree(generated_src, sdk / "src")

wire_src = generated / "tests/wire"
if not wire_src.is_dir() or not (generated / "reference.md").is_file():
    raise ValueError("Expected generated Node wire tests and reference.md")
shutil.rmtree(sdk / "tests/wire")
shutil.copytree(wire_src, sdk / "tests/wire")
shutil.copyfile(generated / "reference.md", sdk / "reference.md")

# Keep npm scripts, dependencies and exports under SDK owner review.
package["version"] = new_version
package_file.write_text(json.dumps(package, indent=4) + "\n")
metadata_file = sdk / ".fern/metadata.json"
metadata = json.loads(metadata_file.read_text())
prev_source_commit = metadata.get("originGitCommit", "")
generator, = yaml.safe_load((source / "fern/generators.yml").read_text())["groups"]["ts-sdk"]["generators"]
metadata.update(generatorName=generator["name"], generatorVersion=generator["version"], generatorConfig=generator["config"],
                cliVersion=json.loads((source / "fern/fern.config.json").read_text())["version"],
                originGitCommit=os.environ["SOURCE_COMMIT"], originGitCommitIsDirty=True, invokedBy="ci",
                ciProvider="github", sdkVersion=new_version, requestedVersion=new_version)
metadata_file.write_text(json.dumps(metadata, indent=4) + "\n")
update_sdk_changelog(sdk, source, old_version, new_version, os.environ["SOURCE_COMMIT"], prev_source_commit)
