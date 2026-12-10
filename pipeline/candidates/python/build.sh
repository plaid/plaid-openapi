#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
controls="$SOURCE_DIR/pipeline/candidates/python"
spec="$SOURCE_DIR/2020-09-14.yml"

git -c advice.detachedHead=false clone --quiet --depth 1 https://github.com/plaid/plaid-python.git "$work/templates"
git -C "$work/templates" fetch --quiet --depth 1 origin a7deb7b5298a4154c17cef39769450a68eb14351
git -C "$work/templates" checkout --quiet a7deb7b5298a4154c17cef39769450a68eb14351
test "$(git -C "$work/templates" rev-parse HEAD)" = a7deb7b5298a4154c17cef39769450a68eb14351

curl -fsSL --retry 3 -o "$work/generator.jar" \
  https://repo.maven.apache.org/maven2/org/openapitools/openapi-generator-cli/6.1.0/openapi-generator-cli-6.1.0.jar
(cd "$work" && echo '3bcbff776072e4e5161307f837d34ab4713a13ed9edc20e4983c2321791ea037  generator.jar' | sha256sum -c -)

PYTHONPATH="$SOURCE_DIR/pipeline/legacy:$controls" "${PYTHON:-python3}" - "$spec" "$work/spec.json" <<'PY'
import json
from pathlib import Path
import sys
from generate import prepare_spec
from legacy import prepare_python_spec

doc = prepare_spec(Path(sys.argv[1]).read_bytes())
doc = prepare_python_spec(doc)
Path(sys.argv[2]).write_text(json.dumps(doc), encoding="utf-8")
PY

java -Xmx3g -jar "$work/generator.jar" generate -g python -i "$work/spec.json" -o "$work/generated" \
  --template-dir "$work/templates/templates/python" \
  --global-property apiTests=false,modelTests=false,apiDocs=false,modelDocs=false \
  --additional-properties "packageName=plaid,packageVersion=$CANDIDATE_VERSION,plaidApiVersion=2020-09-14,legacyDiscriminatorBehavior=true" \
  > "$work/legacy.log" 2>&1 || { tail -60 "$work/legacy.log"; exit 1; }

"${PYTHON:-python3}" "$controls/legacy.py" "$work/generated" "$SDK_DIR" "$CANDIDATE_VERSION"

test -f "$FERN_OUTPUT/src/plaid/client.py"
test -f "$FERN_OUTPUT/src/plaid/core/client_wrapper.py"
test -f "$FERN_OUTPUT/src/plaid/py.typed"
test -f "$FERN_OUTPUT/tests/wire/test_accounts.py"
test -f "$FERN_OUTPUT/wiremock/wiremock-mappings.json"
test -f "$FERN_OUTPUT/reference.md"
test -z "$(find "$FERN_OUTPUT" "$SDK_DIR/src/plaid" "$SDK_DIR/tests/wire" "$SDK_DIR/wiremock" -type l -print -quit)"

rsync -a --delete --exclude='/legacy/' "$FERN_OUTPUT/src/plaid/" "$SDK_DIR/src/plaid/"
rsync -a --delete "$FERN_OUTPUT/tests/wire/" "$SDK_DIR/tests/wire/"
cp "$FERN_OUTPUT/wiremock/wiremock-mappings.json" "$SDK_DIR/wiremock/"
cp "$FERN_OUTPUT/reference.md" "$SDK_DIR/reference.md"

"${PYTHON:-python3}" "$controls/metadata.py"

(
  cd "$SDK_DIR"
  python3.10 -m venv "$work/poetry-venv"
  "$work/poetry-venv/bin/pip" install --quiet poetry==2.5.1
  poetry="$work/poetry-venv/bin/poetry"
  test "$("$poetry" version --short)" = "$CANDIDATE_VERSION"

  "$poetry" env use python3.10
  "$poetry" install --no-interaction
  "$poetry" run mypy .
  "$poetry" run pytest -rP -n auto .
  "$poetry" install --no-interaction --extras aiohttp
  "$poetry" run pytest -rP -n auto -m aiohttp .

  "$poetry" build --output "$work/dist"
  "$work/poetry-venv/bin/pip" install --quiet twine==6.2.0
  "$work/poetry-venv/bin/twine" check --strict "$work/dist"/*
)

python3 - "$work/dist" "$CANDIDATE_VERSION" <<'PY'
import sys, tarfile, zipfile
from email.parser import Parser
from pathlib import Path

dist = Path(sys.argv[1])
version = sys.argv[2]
wheels = list(dist.glob("*.whl"))
sdists = list(dist.glob("*.tar.gz"))
if len(wheels) != 1 or len(sdists) != 1 or len(list(dist.iterdir())) != 2:
    sys.exit(f"Expected one wheel and one sdist, got {sorted(p.name for p in dist.iterdir())}")
expected_wheel = f"plaid_python-{version}-py3-none-any.whl"
if wheels[0].name != expected_wheel:
    sys.exit(f"Unexpected wheel name {wheels[0].name}, expected {expected_wheel}")

with zipfile.ZipFile(wheels[0]) as wheel:
    names = wheel.namelist()
    metadata = Parser().parsestr(wheel.read(f"plaid_python-{version}.dist-info/METADATA").decode())
with tarfile.open(sdists[0]) as sdist:
    sdist_names = sdist.getnames()

problems = []
for required in ("plaid/__init__.py", "plaid/py.typed", "plaid/legacy/__init__.py", "plaid/legacy/api/plaid_api.py"):
    if required not in names:
        problems.append(f"wheel is missing {required}")
root = f"plaid_python-{version}/"
for required in ("src/plaid/legacy/__init__.py", "README.md", "pyproject.toml"):
    if root + required not in sdist_names:
        problems.append(f"sdist is missing {required}")
for name in names + sdist_names:
    parts = name.split("/")
    if parts[0] in ("tests", "wiremock", ".fern") or (len(parts) > 1 and parts[1] in ("tests", "wiremock", ".fern")):
        problems.append(f"distribution includes {name}")
        break
if metadata["Name"] != "plaid-python" or metadata["Version"] != version:
    problems.append(f"metadata names {metadata['Name']} {metadata['Version']}")
if "MIT" not in (metadata.get("License-Expression") or metadata.get("License") or ""):
    problems.append("metadata does not declare the MIT license")
urls = metadata.get_all("Project-URL") or []
if not any(url.endswith("https://github.com/plaid/plaid-python") for url in urls):
    problems.append(f"no project URL is https://github.com/plaid/plaid-python: {urls}")
requires = {r.split(";")[0].split("(")[0].split("<")[0].split(">")[0].split("=")[0].split("!")[0].strip().lower()
            for r in metadata.get_all("Requires-Dist") or []}
for dep in ("urllib3", "python-dateutil", "nulltype", "httpx", "pydantic"):
    if dep not in requires:
        problems.append(f"metadata does not require {dep}")
if problems:
    sys.exit("\n".join(problems))
print(f"Checked {wheels[0].name} ({len(names)} files) and {sdists[0].name}")
PY

for pybin in python3.10 python3.14; do
  if ! command -v "$pybin" >/dev/null 2>&1; then
    continue
  fi
  venv="$work/consumer-$pybin"
  "$pybin" -m venv "$venv"
  "$venv/bin/pip" install --quiet "$work/dist"/*.whl
  (cd "$(mktemp -d)" && VERSION="$CANDIDATE_VERSION" "$venv/bin/python" - <<'PY'
import http.server, importlib, importlib.metadata, json, os, pkgutil, sys, threading

import plaid

expected = os.environ["VERSION"]
installed = importlib.metadata.version("plaid-python")
if installed != expected:
    sys.exit(f"Installed plaid-python {installed}, expected {expected}")
if plaid.__version__ != expected:
    sys.exit(f"plaid.__version__ is {plaid.__version__}, expected {expected}")
if "plaid.legacy" in sys.modules:
    sys.exit("import plaid loaded plaid.legacy")
for name in plaid.__all__:
    getattr(plaid, name)

import plaid.legacy
from plaid.legacy.api import plaid_api
from plaid.legacy.model.accounts_get_request import AccountsGetRequest

modules = [m.name for m in pkgutil.walk_packages(plaid.__path__, "plaid.")]
for name in modules:
    importlib.import_module(name)

seen = []
status_code = [200]

class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        seen.append((self.path, self.headers.get("User-Agent"), json.loads(body)))
        self.send_response(status_code[0])
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if status_code[0] == 200:
            self.wfile.write(json.dumps({"accounts": [], "item": {
                "item_id": "item", "webhook": None, "error": None,
                "available_products": [], "billed_products": [], "products": [],
                "consent_expiration_time": None, "update_type": "background"
            }, "request_id": "req-1"}).encode())
        else:
            self.wfile.write(json.dumps({
                "error_type": "API_ERROR", "error_code": "INTERNAL_SERVER_ERROR",
                "error_message": "boom", "display_message": None, "request_id": "req-err"
            }).encode())
    def log_message(self, format, *args):
        pass

server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    base_url = f"http://127.0.0.1:{server.server_port}"
    fern = plaid.Plaid(base_url=base_url, secret="secret", client_id="client_id")
    resp = fern.accounts.get(access_token="access-sandbox")
    assert resp.request_id == "req-1"
    cfg = plaid.legacy.Configuration(host=base_url, api_key={"clientId": "client_id", "secret": "secret"})
    legacy_client = plaid_api.PlaidApi(plaid.legacy.ApiClient(cfg))
    legacy_resp = legacy_client.accounts_get(AccountsGetRequest(access_token="access-sandbox"))
    assert legacy_resp["request_id"] == "req-1"
    status_code[0] = 500
    try:
        fern.accounts.get(access_token="access-sandbox")
        sys.exit("Expected 500 error from Fern client")
    except plaid.core.ApiError as exc:
        assert exc.status_code == 500
    assert len(seen) == 3, f"Expected 3 requests (no retries), got {len(seen)}"
    assert seen[0][1] == f"Plaid Python v{expected}", f"Unexpected Fern UA: {seen[0][1]}"
    assert seen[1][1] == f"Plaid Python v{expected} (Legacy)", f"Unexpected legacy UA: {seen[1][1]}"
finally:
    server.shutdown()

print(f"Python {sys.version.split()[0]}: loaded {len(modules)} modules and verified both clients (0 retries).")
PY
  )
done

mkdir -p "$OUTPUT_DIR"
cp "$work/dist/plaid_python-$CANDIDATE_VERSION-py3-none-any.whl" "$OUTPUT_DIR/"
