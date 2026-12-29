"""Place the public OpenAPI Generator Java library under com.plaid.client.legacy."""

import argparse
from pathlib import Path
import re
import shutil

HEADER = "// Code generated for the legacy SDK. DO NOT EDIT.\n"
ROOT_REF = re.compile(r"\bcom\.plaid\.client\b")
ANY_REF = re.compile(r"\bcom[./]plaid[./]client\b(?:[./][A-Za-z_]\w*)?")
GENERATED_DATE = re.compile(r'(@javax\.annotation\.Generated\(value = "[^"]*"), date = "[^"]*"')
USER_AGENT = re.compile(r'"Plaid Java v[^"]*"')
COMPONENT_REF = re.compile(r"^#/components/schemas/([^/]+)$")
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
# The legacy client authenticates with API keys only. OpenAPI Generator emits
# OAuthOkHttpClient for every retrofit2 client, so it is dropped with the scheme.
OAUTH_SCHEME = "oauth2"
UNUSED_SUPPORT_FILES = {Path("auth/OAuthOkHttpClient.java")}
OLTU_REF = "org.apache.oltu"


def adapt_source(source):
    if "com.plaid.client.legacy" in source:
        raise ValueError("Existing Java SDK source already refers to com.plaid.client.legacy")
    source = ROOT_REF.sub("com.plaid.client.legacy", source)
    source = GENERATED_DATE.sub(r"\1", source)
    for match in ANY_REF.finditer(source):
        if match.group(0) != "com.plaid.client.legacy":
            raise ValueError(f"Unexpected reference to com.plaid.client: {match.group(0)}")
    return source


def strip_oauth(document):
    """Remove the OAuth scheme so the legacy client doesn't generate Apache Oltu code."""
    schemes = document.get("components", {}).get("securitySchemes")
    if isinstance(schemes, dict):
        schemes.pop(OAUTH_SCHEME, None)

    def strip_requirements(owner):
        requirements = owner.get("security")
        if not isinstance(requirements, list):
            return
        kept = []
        for requirement in requirements:
            if isinstance(requirement, dict) and OAUTH_SCHEME in requirement:
                requirement = {k: v for k, v in requirement.items() if k != OAUTH_SCHEME}
                if not requirement:
                    continue
            kept.append(requirement)
        if kept == requirements:
            return
        if kept:
            owner["security"] = kept
        else:
            del owner["security"]

    strip_requirements(document)
    for path_item in (document.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for method in HTTP_METHODS:
            if isinstance(path_item.get(method), dict):
                strip_requirements(path_item[method])


def prepare_java_spec(document):
    """Strip OAuth and unrestricted additionalProperties and derive oneOf interfaces for Java 5.1.1."""
    strip_oauth(document)

    def strip_additional(value):
        if isinstance(value, dict):
            if value.get("additionalProperties") in (True, {}):
                del value["additionalProperties"]
            for child in value.values():
                strip_additional(child)
        elif isinstance(value, list):
            for child in value:
                strip_additional(child)

    strip_additional(document)
    schemas = document.get("components", {}).get("schemas")
    has_exact_union = False
    if isinstance(schemas, dict):
        exact_unions = []
        for union_name, union in schemas.items():
            if not isinstance(union, dict) or union.get("x-plaid-sdk-one-of-interface") is not True:
                continue
            one_of = union.get("oneOf") or []
            refs = [entry["$ref"] for entry in one_of if isinstance(entry, dict) and isinstance(entry.get("$ref"), str)]
            targets = []
            for ref in refs:
                m = COMPONENT_REF.match(ref)
                if not m or not isinstance(schemas.get(m.group(1)), dict):
                    raise ValueError(f"{union_name} references invalid schema {ref}")
                if m.group(1) not in targets:
                    targets.append(m.group(1))
            if not targets:
                raise ValueError(f"{union_name} has no oneOf targets")
            exact_unions.append((union_name, union, targets))
        if exact_unions:
            has_exact_union = True
            participants = set()
            for union_name, _, targets in exact_unions:
                participants.add(union_name)
                participants.update(targets)
            for name in participants:
                schema = schemas[name]
                for ext in ("x-is-one-of-interface", "x-implements"):
                    if ext in schema:
                        raise ValueError(f"{name} must not predefine {ext}")
            for union_name, union, targets in exact_unions:
                union["x-is-one-of-interface"] = True
                for target_name in targets:
                    impls = list(schemas[target_name].get("x-implements") or [])
                    if union_name not in impls:
                        impls.append(union_name)
                    schemas[target_name]["x-implements"] = impls
    return document, has_exact_union


def assemble(generated, sdk, version):
    source = generated / "src/main/java/com/plaid/client"
    required = (source / "ApiClient.java", source / "request/PlaidApi.java")
    if not all(path.is_file() for path in required) or not any((source / "model").glob("*.java")):
        raise ValueError("Missing legacy Java client entry point, request API or models")

    legacy = sdk / "src/main/java/com/plaid/client/legacy"
    if legacy.is_symlink() or any(p.is_symlink() or (not p.is_dir() and p.suffix != ".java") for p in legacy.rglob("*")):
        raise ValueError("Cannot replace a non-Java file or symlink in the legacy library")

    prepared = {}
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in generated Java library: {path}")
        if path.is_dir():
            continue
        if path.suffix != ".java":
            raise ValueError(f"Unexpected non-Java file in generated Java library: {path.name}")
        rel = path.relative_to(source)
        if rel in UNUSED_SUPPORT_FILES:
            continue
        adapted = adapt_source(path.read_text(encoding="utf-8"))
        if OLTU_REF in adapted:
            raise ValueError(f"{rel} refers to {OLTU_REF}, which the legacy client doesn't depend on")
        if rel.as_posix() == "ApiClient.java":
            matches = USER_AGENT.findall(adapted)
            if len(matches) != 1:
                raise ValueError("Expected one User-Agent string in legacy Java ApiClient.java")
            adapted = USER_AGENT.sub(f'"Plaid Java v{version} (Legacy)"', adapted)
        prepared[rel] = HEADER + adapted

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
