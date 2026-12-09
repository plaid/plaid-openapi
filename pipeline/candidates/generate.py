"""Generate and pack an SDK in a job without publishing or signing credentials."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import yaml

from common import ROOT, check_index, git, policy, require, sha256, source_patch, version

SOURCE_DIR = ROOT.parents[1]


def published_version(language):
    if language == "node":
        with urllib.request.urlopen("https://registry.npmjs.org/plaid/latest", timeout=30) as response:
            return json.load(response)["version"]
    if language == "ruby":
        with urllib.request.urlopen("https://rubygems.org/api/v1/gems/plaid.json", timeout=30) as response:
            return json.load(response)["version"]
    if language == "python":
        with urllib.request.urlopen("https://pypi.org/pypi/plaid-python/json", timeout=30) as response:
            return json.load(response)["info"]["version"]
    if language == "java":
        with urllib.request.urlopen("https://repo1.maven.org/maven2/com/plaid/plaid-java/maven-metadata.xml", timeout=30) as response:
            root = ET.fromstring(response.read())
            release = root.find("./versioning/release")
            require(release is not None and release.text, "Maven Central metadata missing release version")
            return release.text.strip()
    raise ValueError(f"Unknown SDK: {language}")


def main():
    language, next_version = sys.argv[1:3]
    rules = policy(language)
    sdk = Path(os.environ["SDK_DIR"]).resolve()
    sdk_metadata = json.loads((sdk / ".fern/metadata.json").read_text())
    base_version = version(sdk_metadata["sdkVersion"])
    prev_source_commit = sdk_metadata.get("originGitCommit", "")
    require(published_version(language) == base_version, "Wait for SDK master and the published package to agree")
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
        if language in {"node", "python", "java"}:
            # Local downloadFiles mode omits tests/wire + reference.md + package identity in
            # fern-typescript-node-sdk, omits plaid.__version__ + py.typed + plaid-python in
            # fern-python-sdk, and drops JavaSdkCustomConfig in fern-java-sdk (maxRetries,
            # use-local-date-for-dates, inline-path-parameters). Switch the SHA-256-verified
            # CLI's local output mode to github+<registry> so the container writes the full
            # SDK project locally without FERN_TOKEN or GitHub access.
            cli_path = work / "fern-cli.cjs"
            cli_text = cli_path.read_text(encoding="utf-8")
            old_mode = "downloadFiles:()=>({mode:uy.FernGeneratorExec.OutputMode.downloadFiles(),path:x,snippetFilepath:A,publishingMetadata:e.publishMetadata})"
            if language == "node":
                publish_info = (
                    'uy.FernGeneratorExec.GithubPublishInfo.npm({'
                    'registryUrl:"https://registry.npmjs.org",'
                    'packageName:"plaid",'
                    'tokenEnvironmentVariable:"",shouldGeneratePublishWorkflow:!1})'
                )
            elif language == "java":
                publish_info = (
                    'uy.FernGeneratorExec.GithubPublishInfo.maven({'
                    'registryUrl:"https://central.sonatype.com/api/v1/publisher",'
                    'coordinate:"com.plaid:plaid-java",'
                    'usernameEnvironmentVariable:"",passwordEnvironmentVariable:"",signature:void 0})'
                )
            else:
                publish_info = (
                    'uy.FernGeneratorExec.GithubPublishInfo.pypi({'
                    'registryUrl:"https://upload.pypi.org/legacy/",'
                    'packageName:"plaid-python",'
                    'usernameEnvironmentVariable:"",passwordEnvironmentVariable:"",shouldGeneratePublishWorkflow:!1})'
                )
            new_mode = (
                f'downloadFiles:()=>({{mode:uy.FernGeneratorExec.OutputMode.github({{repoUrl:"https://github.com/plaid/plaid-{language}",version:i,publishInfo:{publish_info}}}),'
                'path:x,snippetFilepath:A,publishingMetadata:e.publishMetadata})'
            )
            require(cli_text.count(old_mode) == 1, f"Review pinned Fern CLI local {language} output mode")
            cli_path.write_text(cli_text.replace(old_mode, new_mode, 1), encoding="utf-8")
        home = work / "home"
        home.mkdir()
        cli_env = {"PATH": os.environ["PATH"], "HOME": str(home), "CI": "true",
                   "DOCKER_HOST": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")}
        # Detect breaking API changes against the SDK's previous OpenAPI commit using fern diff.
        # Non-breaking minor candidates are eligible for auto-merge; breaking or major candidates
        # open as drafts for human review.
        breaking = True
        base_major = int(base_version.split(".")[0])
        next_major = int(next_version.split(".")[0])
        if next_major == base_major and len(prev_source_commit) == 40:
            try:
                prev_spec = git(SOURCE_DIR, "show", f"{prev_source_commit}:2020-09-14.yml")
                head_ir = work / "head-ir.json"
                base_ir = work / "base-ir.json"
                subprocess.run(["node", str(work / "fern-cli.cjs"), "ir", str(head_ir)], cwd=work, check=True, env=cli_env)
                head_spec = (work / "2020-09-14.yml").read_bytes()
                try:
                    (work / "2020-09-14.yml").write_bytes(prev_spec)
                    subprocess.run(["node", str(work / "fern-cli.cjs"), "ir", str(base_ir)], cwd=work, check=True, env=cli_env)
                finally:
                    (work / "2020-09-14.yml").write_bytes(head_spec)
                diff_res = subprocess.run(["node", str(work / "fern-cli.cjs"), "diff", "--from", str(base_ir), "--to", str(head_ir)],
                                          cwd=work, env=cli_env, capture_output=True, text=True)
                breaking = diff_res.returncode != 0
                print(f"fern diff against {prev_source_commit[:8]}: breaking={breaking} (exit={diff_res.returncode})")
            except subprocess.CalledProcessError as exc:
                print(f"Could not run fern diff against {prev_source_commit[:8]} ({exc}); marking candidate as breaking")
                breaking = True
        fern_cmd = ["node", str(work / "fern-cli.cjs"), "generate", "--group", group, "--local", "--no-prompt",
                    "--force", "--version", next_version]
        subprocess.run(fern_cmd, cwd=work, check=True, env=cli_env)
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
                    sdk_base=sdk_base, sdk_tree=git(sdk, "write-tree").decode().strip(), patch_sha256=sha256(patch),
                    package_name=package.name, package_sha256=sha256(package), breaking=breaking)
    (output / "candidate.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
