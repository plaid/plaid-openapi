"""Update an SDK CHANGELOG.md with the new version and inline OpenAPI release notes."""

from pathlib import Path
import re
import subprocess

OAS_VERSION_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d+\.\d+\.\d+")
SPEC_VERSION_LINE_RE = re.compile(r"^  version:\s*['\"]?(\d{4}-\d{2}-\d{2}_\d+\.\d+\.\d+)['\"]?\s*$", re.MULTILINE)


def read_spec_version_from_text(text):
    match = SPEC_VERSION_LINE_RE.search(text[:4096])
    if not match:
        raise ValueError("Could not read info.version from OpenAPI spec")
    return match.group(1)


def previous_oas_version(source, prev_source_commit, sdk_changelog_text):
    if prev_source_commit and re.fullmatch(r"[0-9a-f]{40}", prev_source_commit):
        try:
            raw = subprocess.check_output(
                ["git", "-C", str(source), "show", f"{prev_source_commit}:2020-09-14.yml"],
                stderr=subprocess.DEVNULL,
            )
            return read_spec_version_from_text(raw[:4096].decode("utf-8", errors="replace"))
        except (subprocess.CalledProcessError, ValueError):
            pass
    match = OAS_VERSION_RE.search(sdk_changelog_text)
    return match.group(0) if match else None


def extract_oas_notes(openapi_changelog_text, old_oas_version, new_oas_version):
    if not old_oas_version or old_oas_version == new_oas_version:
        return ""
    lines = openapi_changelog_text.splitlines()
    new_heading = f"### {new_oas_version}"
    old_heading = f"### {old_oas_version}"
    new_idx = next((i for i, line in enumerate(lines) if line.strip() == new_heading), None)
    old_idx = next((i for i, line in enumerate(lines) if line.strip() == old_heading), None)
    if new_idx is None or old_idx is None or new_idx >= old_idx:
        return ""
    section = "\n".join(lines[new_idx:old_idx]).strip()
    return f"\n## OpenAPI Schema Changes\n{section}\n" if section else ""


def update_sdk_changelog(sdk, source, old_version, new_version, commit, prev_source_commit=""):
    changelog = Path(sdk) / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    anchor = f"\n# {old_version}\n"
    if text.count(anchor) != 1 or f"\n# {new_version}\n" in text:
        raise ValueError("Review the SDK changelog before inserting a release")
    new_oas = read_spec_version_from_text((Path(source) / "2020-09-14.yml").read_text(encoding="utf-8")[:4096])
    old_oas = previous_oas_version(source, prev_source_commit, text)
    source_changelog = Path(source) / "CHANGELOG.md"
    notes = extract_oas_notes(source_changelog.read_text(encoding="utf-8"), old_oas, new_oas) if source_changelog.is_file() else ""
    url = f"https://github.com/plaid/plaid-openapi/blob/{commit}/CHANGELOG.md"
    entry = f"\n# {new_version}\n- Update both clients to [OpenAPI {new_oas}]({url}).\n"
    if notes:
        entry += notes
    changelog.write_text(text.replace(anchor, entry + anchor), encoding="utf-8")
