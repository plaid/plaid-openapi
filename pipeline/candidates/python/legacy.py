"""Place the public OpenAPI Generator Python library under plaid.legacy."""

import argparse
from pathlib import Path
import re
import shutil

HEADER = "# Code generated for the legacy SDK. DO NOT EDIT.\n"
DOTTED = re.compile(r"(?m)(^|[^\w.@/-])plaid\.(\w+)")
FROM_IMPORT = re.compile(r"(?m)^([ \t]*from[ \t]+)plaid([ \t]+import\b)")
PLAIN_IMPORT = re.compile(r"(?m)^([ \t]*import[ \t]+)plaid[ \t]*$")
BARE_IMPORT = re.compile(r"(?m)^[ \t]*(?:from|import)[ \t]+(?:[\w.]+[ \t]*,[ \t]*)*plaid\b[^.]")
USER_AGENT = re.compile(r"self\.user_agent\s*=\s*'Plaid Python v[^']*'")


def _keep_reference(name):
    return name in {"com", "legacy"}


def adapt_source(source):
    def replace_dotted(match):
        if _keep_reference(match.group(2)):
            return match.group(0)
        return match.group(1) + "plaid.legacy." + match.group(2)

    source = DOTTED.sub(replace_dotted, source)
    source = FROM_IMPORT.sub(r"\1plaid.legacy\2", source)
    source = PLAIN_IMPORT.sub(r"\1plaid.legacy", source)
    for match in DOTTED.finditer(source):
        if not _keep_reference(match.group(2)):
            raise ValueError(f"Unexpected reference to plaid package: {match.group(0).strip()}")
    bare = BARE_IMPORT.search(source + "\n")
    if bare:
        raise ValueError(f"Unexpected import of plaid package: {bare.group(0).strip()}")
    return source


def prepare_python_spec(document):
    """Inline nullable single-$ref allOf properties for OpenAPI Generator Python 6.1.0."""
    annotation_keys = {"allOf", "nullable", "description", "title", "deprecated", "readOnly", "writeOnly", "externalDocs"}
    example_keys = {"example", "examples"}
    component_ref = re.compile(r"^#/components/schemas/([^/]+)$")
    schemas = document.get("components", {}).get("schemas")
    if not isinstance(schemas, dict):
        return document

    targets = []

    def target_of(schema):
        if not isinstance(schema, dict) or schema.get("nullable") is not True:
            return None
        all_of = schema.get("allOf")
        if not isinstance(all_of, list) or len(all_of) != 1:
            return None
        entry = all_of[0]
        if not isinstance(entry, dict) or list(entry.keys()) != ["$ref"]:
            return None
        if not all(k in annotation_keys or k.startswith("x-") for k in schema):
            return None
        match = component_ref.match(str(entry["$ref"]))
        return match.group(1) if match else None

    def rewrite(value, property_map=False):
        if isinstance(value, dict):
            keys = [k for k in value if property_map or k not in example_keys]
            for key in keys:
                child = value[key]
                target = target_of(child)
                if target is None:
                    rewrite(child, property_map=(key == "properties"))
                    continue
                if not isinstance(schemas.get(target), dict):
                    raise ValueError(f"nullable allOf references missing schema {target}")
                value[key] = {"$ref": child["allOf"][0]["$ref"]}
                targets.append(target)
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                target = target_of(child)
                if target is None:
                    rewrite(child, property_map=False)
                    continue
                if not isinstance(schemas.get(target), dict):
                    raise ValueError(f"nullable allOf references missing schema {target}")
                value[idx] = {"$ref": child["allOf"][0]["$ref"]}
                targets.append(target)

    rewrite(document)
    for name in dict.fromkeys(targets):
        schemas[name]["nullable"] = True
    return document


def assemble(generated, sdk, version):
    source = generated / "plaid"
    required = (source / "__init__.py", source / "api_client.py", source / "api/plaid_api.py", source / "configuration.py")
    if not all(path.is_file() for path in required) or not any((source / "model").glob("*.py")):
        raise ValueError("Missing legacy Python library entry point, client, configuration or models")

    legacy = sdk / "src/plaid/legacy"
    if legacy.is_symlink() or any(p.is_symlink() or (not p.is_dir() and p.suffix != ".py") for p in legacy.rglob("*")):
        raise ValueError("Cannot replace a non-Python file or symlink in the legacy library")

    prepared = {}
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in generated Python library: {path}")
        if path.is_dir() or path.suffix != ".py":
            continue
        rel = path.relative_to(source)
        adapted = adapt_source(path.read_text(encoding="utf-8"))
        if rel.as_posix() == "api_client.py":
            matches = USER_AGENT.findall(adapted)
            if len(matches) != 1:
                raise ValueError("Expected one User-Agent assignment in legacy Python api_client.py")
            adapted = USER_AGENT.sub(f"self.user_agent = 'Plaid Python v{version} (Legacy)'", adapted)
        prepared[rel] = HEADER + adapted

    if Path("__init__.py") not in prepared:
        raise ValueError("Python generation produced no package sources")

    shutil.rmtree(legacy)
    for rel, content in prepared.items():
        dest = legacy / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generated", type=Path)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    assemble(args.generated, args.sdk, args.version)
