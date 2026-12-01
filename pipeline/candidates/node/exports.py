"""Derive npm subpath exports from the TypeScript resource entrypoints."""
from pathlib import PurePosixPath


def targets(paths):
    result = {}
    for filename in paths:
        path = PurePosixPath(filename)
        if not path.is_relative_to("src/api/resources") or path.name != "exports.ts":
            continue
        parts = path.relative_to("src/api/resources").parts[:-1]
        if not parts or any(part != "resources" for part in parts[1::2]):
            raise ValueError(f"Review new resource export layout: {path}")
        label = "./" + "/".join(parts[::2])
        prefix = str(path.relative_to("src").with_suffix(""))
        if label in result:
            raise ValueError(f"Duplicate resource export: {label}")
        result[label] = {
            "import": {"types": "./dist/esm/" + prefix + ".d.mts", "default": "./dist/esm/" + prefix + ".mjs"},
            "require": {"types": "./dist/cjs/" + prefix + ".d.ts", "default": "./dist/cjs/" + prefix + ".js"},
            "default": "./dist/cjs/" + prefix + ".js",
        }
    return result


def update_exports(current, old_sources, new_sources):
    previous, new = targets(old_sources), targets(new_sources)
    if any(current.get(label) != paths for label, paths in previous.items()):
        raise ValueError("Review the changed public npm export layout")
    maintained = {label for label in current if label not in previous}
    if maintained.intersection(new):
        raise ValueError("Generated resource conflicts with a maintained npm export")
    updated = {label: paths for label, paths in current.items() if label in maintained or label in new}
    updated.update(sorted(new.items()))
    return updated
