"""Check the SDK names and authentication shape of the effective Fern input."""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
import re

import yaml

from common import PipelineError, require

METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
AUTH_FIELDS = {"client_id", "secret"}
# The checked-in overlay uses member selectors and object wildcards. Stop for
# review if it adopts other JSONPath features instead of silently ignoring them.
TOKEN = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)|\['([^'\\]*)'\]|\[\*\]")
FIX_COMMAND = "python3 pipeline/generation/overlay_coverage.py --fix"
NAME_TARGET = re.compile(r"\$\.paths\['([^']+)'\]\.([a-z]+)")
SCHEMA_CREDENTIAL_TARGET = re.compile(r"\$\.components\.schemas(?:\.([A-Za-z_][A-Za-z0-9_-]*)|\['([^'\\]*)'\])\.properties\.(client_id|secret)")
SIMPLE_MEMBER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
EXAMPLE_CREDENTIAL_TARGET = re.compile(r"\$\.paths\['[^']+'\]\.[a-z]+\.requestBody\.content\['[^']+'\]\.examples\['[^']+'\]\.value\.(client_id|secret)")


class UniqueLoader(yaml.SafeLoader):
    pass


def mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        require(key not in result, f"Duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)


def load(data: bytes) -> dict:
    try:
        result = yaml.load(data, Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise PipelineError("Invalid YAML in spec or overlay") from exc
    require(isinstance(result, dict), "Spec and overlay must be YAML objects")
    return result


def targets(document: dict, expression: str) -> list[tuple[dict, str]]:
    require(isinstance(expression, str) and expression.startswith("$"), "Invalid overlay target")
    nodes = [(None, None, document)]
    position = 1
    while position < len(expression):
        match = TOKEN.match(expression, position)
        require(match is not None, f"Unsupported overlay target; review coverage check: {expression}")
        key = match[1] or match[2]
        selected = []
        for _, _, value in nodes:
            require(isinstance(value, dict), f"Overlay target traverses a non-object: {expression}")
            if key is None:
                selected.extend((value, k, v) for k, v in value.items())
            elif key in value:
                selected.append((value, key, value[key]))
        nodes = selected
        position = match.end()
    require(expression != "$", "Root overlay actions require coverage review")
    return [(parent, key) for parent, key, _ in nodes]


def merge(target: dict, update: dict) -> None:
    for key, value in update.items():
        if isinstance(target.get(key), dict) and isinstance(value, dict):
            merge(target[key], value)
        elif isinstance(target.get(key), list) and isinstance(value, list):
            target[key].extend(deepcopy(value))
        else:
            target[key] = deepcopy(value)


def apply_overlay(spec: dict, overlay: dict) -> dict:
    require(overlay.get("overlay") == "1.0.0" and isinstance(overlay.get("actions"), list), "Unsupported overlay format")
    result = deepcopy(spec)
    for action in overlay["actions"]:
        require(isinstance(action, dict), "Invalid overlay action")
        removing = action.get("remove") is True
        require(removing != ("update" in action), "Overlay action must update or remove")
        for parent, key in targets(result, action.get("target")):
            if removing:
                del parent[key]
            else:
                require(isinstance(parent[key], dict) and isinstance(action["update"], dict), "Overlay update must merge objects")
                merge(parent[key], action["update"])
    return result


def reference(document: dict, ref: str) -> dict:
    require(isinstance(ref, str) and ref.startswith("#/"), "Request references must resolve within the public spec")
    value = document
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        require(isinstance(value, dict) and key in value, f"Unresolved request reference: {ref}")
        value = value[key]
    require(isinstance(value, dict), f"Request reference is not an object: {ref}")
    return value


def resolve(document: dict, value: dict, seen: frozenset[str] = frozenset()):
    """Yield a schema/reference and its same-level composition branches only."""
    require(isinstance(value, dict), "Request definition must be an object")
    yield value
    if "$ref" in value:
        ref = value["$ref"]
        if ref not in seen:
            yield from resolve(document, reference(document, ref), seen | {ref})
    for composition in ("allOf", "anyOf", "oneOf"):
        for branch in value.get(composition, []):
            yield from resolve(document, branch, seen)


def _valid_group_name(raw) -> list[str] | None:
    names = [raw] if isinstance(raw, str) else raw
    if isinstance(names, list) and names and all(isinstance(n, str) and n.strip() for n in names):
        return names
    return None


def coverage_errors(spec: dict, overlay: dict) -> tuple[int, list[str]]:
    effective = apply_overlay(spec, overlay)
    errors = []
    seen_sdk_names: dict[tuple[tuple[str, ...], str], str] = {}
    count = 0
    for path, path_item in effective.get("paths", {}).items():
        require(isinstance(path_item, dict) and "$ref" not in path_item, "Referenced path items require coverage review")
        for method, operation in path_item.items():
            if method not in METHODS:
                continue
            count += 1
            label = f"{method.upper()} {path}"
            require(isinstance(operation, dict), f"Invalid operation: {label}")
            names = _valid_group_name(operation.get("x-fern-sdk-group-name"))
            group_ok = names is not None
            if not group_ok:
                errors.append(f"{label}: missing explicit SDK group name")
            name = operation.get("x-fern-sdk-method-name")
            name_ok = isinstance(name, str) and bool(name.strip())
            if not name_ok:
                errors.append(f"{label}: missing explicit SDK method name")
            if group_ok and name_ok:
                key = (tuple(names), name)
                if key in seen_sdk_names:
                    errors.append(f"{label}: duplicate SDK name {'.'.join(names)}.{name} (already used by {seen_sdk_names[key]})")
                else:
                    seen_sdk_names[key] = label
            for body in resolve(effective, operation.get("requestBody", {})):
                for media, definition in body.get("content", {}).items():
                    for schema in resolve(effective, definition.get("schema", {})):
                        # Nested business objects may legitimately have these names;
                        # only top-level request credentials belong in auth headers.
                        remaining = AUTH_FIELDS & set(schema.get("properties", {}))
                        if remaining:
                            errors.append(f"{label} ({media}): body credentials remain: {', '.join(sorted(remaining))}")
    require(count > 0, "No operations found in effective SDK spec")
    return count, sorted(set(errors))


def check(spec: dict, overlay: dict) -> int:
    count, errors = coverage_errors(spec, overlay)
    require(not errors, "Incomplete Fern overlay coverage:\n" + "\n".join(errors) +
            f"\n\nRun `{FIX_COMMAND}` to add the missing entries, then review the suggested names.")
    return count


def validate(spec: bytes, overlay: bytes) -> int:
    return check(load(spec), load(overlay))


def _safe_bracket_key(value: str) -> bool:
    """Return True when value can be safely embedded in a single-quoted JSONPath member."""
    return isinstance(value, str) and "'" not in value and "\\" not in value and not any(c in value for c in ("\n", "\r"))


def _format_target_line(target: str) -> str:
    """Format a YAML target scalar, quoting when whitespace or YAML indicators appear."""
    if any(ch in target for ch in (" ", "\t", ":", "#", '"')):
        escaped = target.replace('\\', '\\\\').replace('"', '\\"')
        return f'  - target: "{escaped}"\n'
    return f"  - target: {target}\n"


def credential_locations(effective: dict, path: str, method: str, operation: dict):
    """Yield (overlay target, credential) pairs a mechanical removal can fix."""
    body = operation.get("requestBody", {})
    if not isinstance(body, dict):
        return
    for media, definition in (body.get("content") or {}).items():
        if not isinstance(definition, dict):
            continue
        schema = definition.get("schema", {})
        if isinstance(schema, dict):
            ref = schema.get("$ref", "")
            if ref.startswith("#/components/schemas/") and "/" not in ref[len("#/components/schemas/"):]:
                schema_name = ref.rsplit("/", 1)[1]
                if SIMPLE_MEMBER.fullmatch(schema_name):
                    location = f"$.components.schemas.{schema_name}"
                    resolved = reference(effective, ref)
                elif _safe_bracket_key(schema_name):
                    location = f"$.components.schemas['{schema_name}']"
                    resolved = reference(effective, ref)
                else:
                    resolved = {}
            elif "$ref" not in schema and _safe_bracket_key(path) and _safe_bracket_key(media):
                location = f"$.paths['{path}'].{method}.requestBody.content['{media}'].schema"
                resolved = schema
            else:
                resolved = {}
            for field in sorted(AUTH_FIELDS & set(resolved.get("properties", {}))):
                yield f"{location}.properties.{field}", field
        for ex_name, ex_def in (definition.get("examples") or {}).items():
            val = ex_def.get("value") if isinstance(ex_def, dict) else None
            if isinstance(val, dict) and _safe_bracket_key(path) and _safe_bracket_key(media) and _safe_bracket_key(ex_name):
                for field in sorted(AUTH_FIELDS & set(val)):
                    yield f"$.paths['{path}'].{method}.requestBody.content['{media}'].examples['{ex_name}'].value.{field}", field


def words(segment: str) -> str:
    return "".join(word[:1].upper() + word[1:] for word in segment.split("_"))


def suggest_name(path: str, named: dict[str, tuple[list[str], str]]) -> tuple[list[str], str] | None:
    """Suggest a group from the closest named sibling path and a verb-first method name."""
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) < 2:
        return None
    *body, verb = segments
    shared, siblings = 0, []
    for other, name in named.items():
        prefix = [segment for segment in other.split("/") if segment][:-1]
        length = next((i for i, (a, b) in enumerate(zip(prefix, body)) if a != b), min(len(prefix), len(body)))
        if length > shared:
            shared, siblings = length, []
        if length == shared and length:
            siblings.append((prefix, name))
    if not siblings:
        return None
    groups = [name[0] for _, name in siblings]
    group = max(groups, key=groups.count)
    # A sibling whose method is only its verb shows how much of the path the group covers.
    covered = [len(prefix) for other, (g, method) in named.items()
               for prefix in [[s for s in other.split("/") if s][:-1]]
               if g == group and method == other.rsplit("/", 1)[1] and prefix == body[:len(prefix)]]
    first, *rest = verb.split("_")
    return group, first + "".join(map(words, rest)) + "".join(map(words, body[max(covered, default=shared):]))


def action_blocks(text: str) -> list[tuple[str, str]]:
    blocks = re.split(r"(?m)^(?=  - target: )", text)
    parsed = []
    for block in blocks:
        if block.startswith("  - target: "):
            raw_line = block.splitlines()[0][len("  - target: "):].strip()
            if len(raw_line) >= 2 and raw_line[0] == '"' and raw_line[-1] == '"':
                target = raw_line[1:-1].replace('\\"', '"').replace('\\\\', '\\')
            else:
                target = raw_line
            parsed.append((target, block))
        else:
            parsed.append(("", block))
    return parsed


def insert(blocks: list[tuple[str, str]], target: str, block: str, section: re.Pattern, key) -> None:
    members = [i for i, (existing, text) in enumerate(blocks) if section.fullmatch(existing) and
               (section is not NAME_TARGET or "x-fern-sdk-method-name" in text)]
    require(members, f"No existing overlay section for {target}; add it by hand")
    later = [i for i in members if key(blocks[i][0]) > key(target)]
    pos = later[0] if later else members[-1] + 1
    if pos > 0 and blocks[pos - 1][1] and not blocks[pos - 1][1].endswith("\n"):
        prev_target, prev_text = blocks[pos - 1]
        blocks[pos - 1] = (prev_target, prev_text + "\n")
    blocks.insert(pos, (target, block))


def fix(spec_data: bytes, overlay_text: str) -> tuple[str, list[str]]:
    """Return the overlay with missing names and credential removals added, plus the names to review."""
    spec, overlay = load(spec_data), load(overlay_text.encode())
    effective = apply_overlay(spec, overlay)
    named: dict[str, tuple[list[str], str]] = {}
    for path, item in sorted(effective.get("paths", {}).items()):
        if not isinstance(item, dict):
            continue
        for method, operation in sorted(item.items()):
            if method not in METHODS or not isinstance(operation, dict):
                continue
            group_names = _valid_group_name(operation.get("x-fern-sdk-group-name"))
            method_name = operation.get("x-fern-sdk-method-name")
            if group_names is not None and isinstance(method_name, str) and method_name.strip():
                named[path] = (group_names, method_name)
    blocks, suggested = action_blocks(overlay_text), []
    for path, item in sorted(effective.get("paths", {}).items()):
        for method, operation in sorted(item.items()):
            if method not in METHODS or not isinstance(operation, dict):
                continue
            if not (operation.get("x-fern-sdk-group-name") or operation.get("x-fern-sdk-method-name")):
                name = suggest_name(path, named)
                if name:
                    group, method_name = name
                    target = f"$.paths['{path}'].{method}"
                    entries = "".join(f"        - {g}\n" for g in group)
                    insert(blocks, target, f"{_format_target_line(target)}    update:\n      x-fern-sdk-group-name:\n"
                           f"{entries}      x-fern-sdk-method-name: {method_name}\n", NAME_TARGET, lambda t: t)
                    suggested.append(f"{method.upper()} {path}: {'.'.join(group)}.{method_name}")
            for target, _ in credential_locations(effective, path, method, operation):
                if target not in (existing for existing, _ in blocks):
                    if EXAMPLE_CREDENTIAL_TARGET.fullmatch(target):
                        section = EXAMPLE_CREDENTIAL_TARGET
                    elif SCHEMA_CREDENTIAL_TARGET.fullmatch(target):
                        section = SCHEMA_CREDENTIAL_TARGET
                    else:
                        section = re.compile(r".*\.properties\.(client_id|secret)")
                    insert(blocks, target, f"{_format_target_line(target)}    remove: true\n", section, lambda t: t)
    result = "".join(block for _, block in blocks)
    _, errors = coverage_errors(spec, load(result.encode()))
    require(not errors, "These overlay entries need to be added by hand:\n" + "\n".join(errors))
    return result, suggested


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=Path("2020-09-14.yml"))
    parser.add_argument("--overlay", type=Path, default=Path("fern/openapi-overlay.yml"))
    parser.add_argument("--fix", action="store_true", help="add missing names and credential removals to the overlay")
    parser.add_argument("--suggested-out", type=Path, default=None, help="optional path to write one suggested SDK name per line")
    args = parser.parse_args()
    try:
        if args.fix:
            text, suggested = fix(args.spec.read_bytes(), args.overlay.read_text())
            args.overlay.write_text(text)
            if args.suggested_out is not None:
                args.suggested_out.write_text("".join(f"{name}\n" for name in suggested))
            print("Review these suggested SDK names; they become public method names:" if suggested
                  else "No SDK names needed review.")
            if suggested:
                print("\n".join(f"  {name}" for name in suggested))
        print(f"Validated overlay coverage for {validate(args.spec.read_bytes(), args.overlay.read_bytes())} operations")
    except (PipelineError, OSError) as exc:
        parser.exit(1, str(exc) + "\n")
