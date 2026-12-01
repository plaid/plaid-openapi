"""Generate and pack an SDK in a job without publishing or signing credentials."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import yaml

from common import ROOT, check_index, git, policy, require, sha256, source_patch, version

SOURCE_DIR = ROOT.parents[1]


def main():
    language, next_version = sys.argv[1:3]
    rules = policy(language)
    sdk = Path(os.environ["SDK_DIR"]).resolve()
    base_version = version(json.loads((sdk / ".fern/metadata.json").read_text())["sdkVersion"])
    registry = {"node": "https://registry.npmjs.org/plaid/latest", "ruby": "https://rubygems.org/api/v1/gems/plaid.json"}[language]
    with urllib.request.urlopen(registry, timeout=30) as response:
        require(json.load(response)["version"] == base_version, "Wait for SDK master and the published package to agree")
    if not next_version:
        major, minor, _ = map(int, base_version.split("."))
        next_version = f"{major}.{minor + 1}.0"
    version(next_version)
    require(tuple(map(int, next_version.split("."))) > tuple(map(int, base_version.split("."))), "Candidate version must advance")
    output = Path(os.environ["OUTPUT_DIR"]).resolve()
    output.mkdir()
    source_sha = git(SOURCE_DIR, "rev-parse", "HEAD").decode().strip()
    sdk_base = git(sdk, "rev-parse", "HEAD").decode().strip()
    require(not git(SOURCE_DIR, "status", "--porcelain", "--untracked-files=no") and not git(sdk, "status", "--porcelain"),
            "Generation must start from clean source and SDK revisions")
    with tempfile.TemporaryDirectory() as name:
        work = Path(name)
        shutil.copytree(SOURCE_DIR / "fern", work / "fern")
        shutil.copyfile(SOURCE_DIR / "2020-09-14.yml", work / "2020-09-14.yml")
        config_file = work / "fern/generators.yml"
        config = yaml.safe_load(config_file.read_text())
        group = rules["group"]
        selected = config["groups"][group]
        generator, = selected["generators"]
        require((generator["name"], generator["version"], generator.get("github"), generator["output"]) ==
                (rules["generator"], rules["generator_version"], None,
                 {"location": "local-file-system", "path": "../generated/" + group}),
                "Review the generator version and local output settings")
        generator["name"] += "@" + rules["generator_digest"]
        config.update(groups={group: selected}, **{"default-group": group})
        config_file.write_text(yaml.safe_dump(config, sort_keys=False))
        cli = json.loads((work / "fern/fern.config.json").read_text())["version"]
        require(cli == "5.134.0", "Review the new Fern CLI digest")
        subprocess.run([sys.executable, "-c", """from generate import install_cli
from pathlib import Path
import sys
install_cli(Path(sys.argv[1]), {"cli_version": sys.argv[2], "cli_sha256":
    "5b6b775d00d53a2d4a0494f322f790afbea09fd72c85e1c9dbe96c59a226af37"})
""", str(work), cli], cwd=SOURCE_DIR / "pipeline/generation", check=True)
        home = work / "home"
        home.mkdir()
        subprocess.run(["node", str(work / "fern-cli.cjs"), "generate", "--group", group, "--local", "--no-prompt",
                        "--force", "--version", next_version], cwd=work, check=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(home), "CI": "true",
                            "DOCKER_HOST": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")})
        subprocess.run(["bash", str(ROOT / language / "build.sh")], cwd=SOURCE_DIR, check=True,
                       env={**os.environ, "PYTHON": sys.executable, "SDK_DIR": str(sdk), "SOURCE_DIR": str(SOURCE_DIR),
                            "SOURCE_COMMIT": source_sha, "OUTPUT_DIR": str(output), "CANDIDATE_VERSION": next_version,
                            "FERN_OUTPUT": str(work / "generated" / group)})
    package = output / rules["package_name"].format(version=next_version)
    require(package.is_file() and not package.is_symlink() and list(output.iterdir()) == [package],
            "Expected exactly the release package")
    git(sdk, "add", "-A")
    check_index(sdk, rules)
    patch = output / "candidate.patch"
    patch.write_bytes(source_patch(sdk))
    manifest = dict(schema_version=2, language=language, version=next_version, source_commit=source_sha,
                    sdk_base=sdk_base, sdk_tree=git(sdk, "write-tree").decode().strip(), patch_sha256=sha256(patch), package_name=package.name, package_sha256=sha256(package))
    (output / "candidate.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
