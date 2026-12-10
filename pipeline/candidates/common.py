"""Artifact and patch contract shared by generation and the receiving repository."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parent
SOURCE = "plaid/plaid-openapi"
BRANCH = "master"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def policy(language):
    require(language in {"go", "node", "ruby", "python", "java"}, "Unknown SDK")
    return json.loads((ROOT / language / "policy.json").read_text())


def version(value):
    require(isinstance(value, str) and re.fullmatch(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", value),
            "Choose an explicit stable x.y.z version")
    return value


def git(repo, *args, env=None):
    return subprocess.check_output(["git", "-C", str(repo), *args], env=env)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_patch(sdk, base="HEAD", env=None):
    return git(sdk, "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "--diff-algorithm=myers",
               "--unified=3", "--no-indent-heuristic", "--src-prefix=a/", "--dst-prefix=b/", "--full-index",
               "--binary", "--no-renames", base, env=env)


def check_index(sdk, rules, base="HEAD", env=None):
    # Read NUL-delimited names so quoted or unusual paths cannot change the policy.
    raw = git(sdk, "diff", "--cached", "--raw", "-z", "--no-renames", base, env=env).split(b"\0")
    require(raw.pop() == b"" and raw and len(raw) % 2 == 0, "Expected a nonempty staged patch")
    if rules["group"] == "go-sdk":
        _check_go_index(sdk, raw, base, env)
        return
    for header, name in zip(raw[::2], raw[1::2]):
        old, new, _, _, change = header.decode("ascii").lstrip(":").split()
        name = name.decode("utf-8")
        require(change in {"A", "M", "D"} and {old, new} <= {"100644", "000000"}, "Only regular source files may change")
        require(name in rules["generated_files"] or any(name.startswith(prefix) for prefix in rules["generated_trees"]),
                f"Review change outside generated files: {name}")
        require(not any(part in {"", ".", "..", ".git", ".github"} for part in name.split("/")), "Invalid generated path")
    if rules["group"] == "ts-sdk":
        before = json.loads(git(sdk, "show", base + ":package.json", env=env))
        after = json.loads(git(sdk, "show", ":package.json", env=env))
        from node.exports import update_exports
        old = git(sdk, "ls-tree", "-z", "-r", "--name-only", base, "--", "src/api/resources", env=env).decode().split("\0")
        new = git(sdk, "ls-files", "-z", "--", "src/api/resources", env=env).decode().split("\0")
        expected = update_exports(before["exports"], old, new)
        require(before | {"version": version(after["version"]), "exports": expected} == after, "Generated diff changed Node package controls")
    elif rules["group"] == "python-sdk":
        before = git(sdk, "show", base + ":pyproject.toml", env=env).decode("utf-8")
        after = git(sdk, "show", ":pyproject.toml", env=env).decode("utf-8")
        if before != after:
            old_v = re.findall(r'(?m)^version\s*=\s*"([^"]+)"$', before)
            new_v = re.findall(r'(?m)^version\s*=\s*"([^"]+)"$', after)
            require(len(old_v) == 1 and len(new_v) == 1, "Expected a single Poetry version in pyproject.toml")
            version(new_v[0])
            from python.metadata import update_pyproject_version
            require(update_pyproject_version(before, old_v[0], new_v[0]) == after, "Generated diff changed Python package controls")
    elif rules["group"] == "java-sdk":
        before = git(sdk, "show", base + ":build.gradle", env=env).decode("utf-8")
        after = git(sdk, "show", ":build.gradle", env=env).decode("utf-8")
        if before != after:
            old_v = re.findall(r"(?m)^version = '([^']+)'$", before)
            new_v = re.findall(r"(?m)^version = '([^']+)'$", after)
            require(len(old_v) == 1 and len(new_v) == 1, "Expected a single Gradle version in build.gradle")
            version(new_v[0])
            from java.metadata import update_build_gradle_version
            require(update_build_gradle_version(before, old_v[0], new_v[0]) == after, "Generated diff changed Java package controls")


GO_PRESERVED_PREFIXES = (".github/", "scripts/release/", ".circleci/", "legacy/tests/")
GO_PRESERVED_FILES = {
    ".fernignore", "README.md", "LICENSE",
    "internal/caller.go", "internal/destination.go", "internal/destination_test.go",
    "credential_destination_test.go", "core/custom_endpoint.go", "option/custom_endpoint.go",
    "retry_default_test.go", "wire_test_security_test.go", "transfer_diligence_upload_test.go",
}
GO_GENERATED_PATH = re.compile(r"(?:[a-z][a-z0-9_]*/)*[a-z][a-z0-9_]*\.go")
GO_GENERATED_DATA_FILES = {
    "go.mod", "go.sum", ".fern/metadata.json", "CHANGELOG.md",
    "reference.md", "wiremock/wiremock-mappings.json",
}


def _go_module_rewrite(data, previous, target):
    return re.sub(
        rb"github\.com/plaid/plaid-go/v" + str(previous).encode() + rb"(?![0-9A-Za-z_.-])",
        f"github.com/plaid/plaid-go/v{target}".encode(),
        data,
    )


def _check_go_index(sdk, raw, base, env):
    base_mod = git(sdk, "show", base + ":go.mod", env=env)
    next_mod = git(sdk, "show", ":go.mod", env=env)
    prev_matches = re.findall(rb"^module\s+github\.com/plaid/plaid-go/v([1-9][0-9]*)\s*$", base_mod, re.MULTILINE)
    next_matches = re.findall(rb"^module\s+github\.com/plaid/plaid-go/v([1-9][0-9]*)\s*$", next_mod, re.MULTILINE)
    require(len(prev_matches) == 1 and int(prev_matches[0]) >= 49, "Unexpected Go SDK base module")
    require(len(next_matches) == 1, "Unexpected Go SDK candidate module")
    previous, target = int(prev_matches[0]), int(next_matches[0])
    require(target in {previous, previous + 1}, "Go SDK major must stay current or advance by one")
    for header, name in zip(raw[::2], raw[1::2]):
        old, new, _, _, change = header.decode("ascii").lstrip(":").split()
        name = name.decode("utf-8")
        require(change in {"A", "M", "D"} and {old, new} <= {"100644", "000000"}, "Only regular source files may change")
        require(not any(part in {"", ".", "..", ".git", ".github"} for part in name.split("/")), "Invalid generated path")
        if name in GO_PRESERVED_FILES or name.startswith(GO_PRESERVED_PREFIXES):
            rewritable = (name.endswith(".go") or name == "README.md") and not name.startswith((".github/", "scripts/release/", ".circleci/"))
            require(
                previous != target and change == "M" and rewritable
                and git(sdk, "show", ":" + name, env=env) == _go_module_rewrite(git(sdk, "show", base + ":" + name, env=env), previous, target),
                f"Review change outside generated files: {name}",
            )
            continue
        require(
            name in GO_GENERATED_DATA_FILES or (not name.startswith("scripts/") and GO_GENERATED_PATH.fullmatch(name) is not None),
            f"Review change outside generated files: {name}",
        )
