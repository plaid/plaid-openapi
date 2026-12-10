"""Place the public OpenAPI Generator Ruby library under Plaid::Legacy."""

import argparse
from pathlib import Path
import re
import shutil


USER_AGENT = re.compile(r'"Plaid Ruby v[^"]*"')


def assemble(generated, sdk, version=None):
    target = sdk / "lib/plaid"
    existing = (target / "legacy/version.rb").read_text()
    banner, separator, _ = existing.partition("\n\n")
    if not separator or not banner.startswith("# rubocop:disable all\n# Code generated "):
        raise ValueError("Expected the released legacy library and its generated-file banner")
    entry = generated / "lib/plaid.rb"
    library = generated / "lib/plaid"
    required = (entry, library / "api_client.rb", library / "api/plaid_api.rb",
                library / "configuration.rb", library / "version.rb")
    if not all(path.is_file() for path in required) or not any((library / "models").glob("*.rb")):
        raise ValueError("Missing legacy library entry point, client, configuration, version or models")

    paths = [entry, *library.rglob("*")]
    if any(path.is_symlink() or (not path.is_dir() and path.suffix != ".rb") for path in paths):
        raise ValueError("Unexpected entry in generated Ruby library")
    legacy = target / "legacy"
    if any(path.is_symlink() or (not path.is_dir() and path.suffix != ".rb")
           for path in (legacy, target / "legacy.rb", *legacy.rglob("*"))):
        raise ValueError("Cannot replace a non-Ruby file or symlink in the legacy library")

    # Preserve the layout and namespace of the legacy gem bundled in the SDK.
    # Replace the complete subtree so removed API models disappear on regeneration.
    shutil.rmtree(legacy)
    for path in paths:
        if path.is_dir():
            continue
        text = path.read_text()
        text = re.sub(r"\bPlaid(?=::[A-Z]|\.(?:autoload|const_get|configure)\b)", "Plaid::Legacy", text)
        text = re.sub(r"^module Plaid$", "module Plaid::Legacy", text, flags=re.MULTILINE)
        text = re.sub(r"""((?:\brequire\s+|\.autoload\s+:\w+,\s*)['"])plaid/""", r"\1plaid/legacy/", text)
        text = re.sub(r"""^(\s*require\s+)(['"])plaid\2""", r"\1\2plaid/legacy\2", text, flags=re.MULTILINE)
        if version and path == library / "api_client.rb":
            if len(USER_AGENT.findall(text)) != 1:
                raise ValueError("Expected one User-Agent string in legacy Ruby api_client.rb")
            text = USER_AGENT.sub(f'"Plaid Ruby v{version} (Legacy)"', text, count=1)
        output = target / "legacy.rb" if path == entry else legacy / path.relative_to(library)
        if path == entry:
            text = "module Plaid\n  module Legacy\n  end\nend\n\n" + text
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(banner + "\n\n" + text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generated", type=Path)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("version", nargs="?", default=None)
    args = parser.parse_args()
    assemble(args.generated, args.sdk, args.version)
