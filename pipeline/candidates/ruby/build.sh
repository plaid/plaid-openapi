#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
controls="$SOURCE_DIR/pipeline/candidates/ruby"
spec="$SOURCE_DIR/2020-09-14.yml"

# A canonical RubyGems version round-trips through the tag and the gemspec.
ruby -rrubygems -e '
  next_version = Gem::Version.new(ARGV[0])
  load File.join(ARGV[1], "lib/plaid/version.rb")
  abort "Expected a newer canonical gem version" unless next_version.to_s == ARGV[0] && next_version > Gem::Version.new(Plaid::VERSION)
' "$CANDIDATE_VERSION" "$SDK_DIR"
git -c advice.detachedHead=false clone --quiet --depth 1 --branch v53.0.0 https://github.com/plaid/plaid-ruby.git "$work/templates"
test "$(git -C "$work/templates" rev-parse HEAD)" = e7fd63864d3af328883ae4489776ecc190e2ef74
curl -fsSL --retry 3 -o "$work/generator.jar" \
  https://repo.maven.apache.org/maven2/org/openapitools/openapi-generator-cli/6.3.0/openapi-generator-cli-6.3.0.jar
(cd "$work" && echo 'd714d7beec500a4b024fea63e3e787c9bf1f01ce1870af539f7c488a307b3f5b  generator.jar' | sha256sum -c -)

# Keep the previous client's wire identity while regenerating all endpoints and
# models from the same public API input as the Fern client.
PYTHONPATH="$SOURCE_DIR/pipeline/legacy" "${PYTHON:-python3}" - "$spec" "$work/spec.json" <<'PY'
import json
from pathlib import Path
import sys
from generate import prepare_spec

Path(sys.argv[2]).write_text(json.dumps(prepare_spec(Path(sys.argv[1]).read_bytes())))
PY
java -Xmx3g -jar "$work/generator.jar" generate -g ruby -i "$work/spec.json" -o "$work/generated" \
  --library faraday --template-dir "$work/templates/templates/ruby" \
  --global-property apiTests=false,modelTests=false,apiDocs=false,modelDocs=false \
  --additional-properties 'gemName=plaid,gemRequiredRubyVersion=>= 3.2.0,gemVersion=53.0.0,plaidApiVersion=2020-09-14,useAutoload=true,legacyDiscriminatorBehavior=true' \
  > "$work/legacy.log" 2>&1 || { tail -60 "$work/legacy.log"; exit 1; }
python3 "$controls/legacy.py" "$work/generated" "$SDK_DIR" "$CANDIDATE_VERSION"

# Only generated SDK sources, wire tests, wire mappings, and the generated API
# reference may cross into the checkout. Preserve the gemspec and publish controls.
test -f "$FERN_OUTPUT/lib/plaid/types/accounts_get_response.rb"
test -f "$FERN_OUTPUT/test/wire/transfer_diligence_test.rb"
test -f "$FERN_OUTPUT/wiremock/wiremock-mappings.json"
test -f "$FERN_OUTPUT/reference.md"
test -z "$(find "$FERN_OUTPUT" "$SDK_DIR/lib" "$SDK_DIR/test/wire" "$SDK_DIR/wiremock" -type l -print -quit)"
rsync -a --delete --exclude='/plaid/legacy/' --exclude='/plaid/legacy.rb' "$FERN_OUTPUT/lib/" "$SDK_DIR/lib/"
rsync -a --delete "$FERN_OUTPUT/test/wire/" "$SDK_DIR/test/wire/"
cp "$FERN_OUTPUT/wiremock/wiremock-mappings.json" "$SDK_DIR/wiremock/"
cp "$FERN_OUTPUT/reference.md" "$SDK_DIR/reference.md"
"${PYTHON:-python3}" "$controls/metadata.py"
# The public SDK's multipart wire test passes an actual file to the generator's
# file-upload parameter. Preserve that fixture if a new render restores the placeholder.
ruby - "$SDK_DIR/test/wire/transfer_diligence_test.rb" <<'RB'
path = ARGV.fetch(0)
text = File.read(path)
method = text[/^  def test_transfer_diligence_upload_document_with_wiremock\n.*?^  end$/m]
if method && !method.include?("file: __FILE__,")
  fixed = method.sub('file: "/path/to/your/file",', 'file: __FILE__,')
  abort "Unknown upload fixture" if fixed == method
  File.write(path, text.sub(method) { fixed })
end
RB

(
  cd "$SDK_DIR"
  ruby -r./lib/plaid/version -e 'abort "Fern version mismatch" unless Plaid::VERSION == ARGV.fetch(0)' "$CANDIDATE_VERSION"
  git add -A -- lib test/wire wiremock/wiremock-mappings.json reference.md CHANGELOG.md .fern/metadata.json
  bundle install
  bundle exec rubocop
  RUN_WIRE_TESTS=true bundle exec rake test
  mkdir -p "$OUTPUT_DIR"
  gem build plaid.gemspec --output "$OUTPUT_DIR/plaid-$CANDIDATE_VERSION.gem"
)
mkdir "$work/consumer"
cd "$work/consumer"
gem install "$OUTPUT_DIR/plaid-$CANDIDATE_VERSION.gem" --install-dir "$work/gems" --no-document
GEM_HOME="$work/gems" GEM_PATH="$work/gems" ruby - "$CANDIDATE_VERSION" <<'RB'
require "plaid"
require "plaid/legacy"
abort "Unexpected installed gem" unless Gem.loaded_specs.fetch("plaid").version.to_s == ARGV.fetch(0)
Plaid::Legacy::PlaidApi
raw = Plaid::PlaidApi.new(secret: "test", client_id: "test").instance_variable_get(:@raw_client)
abort "Unexpected default retry count" unless raw.instance_variable_get(:@max_retries) == 0
abort "Unexpected default timeout" unless raw.instance_variable_get(:@timeout) == 60
abort "Unexpected SDK identity" unless raw.instance_variable_get(:@default_headers).fetch("User-Agent") == "Plaid Ruby v#{ARGV.fetch(0)}"
seen = {}
load_all = lambda do |mod|
  next if seen[mod]
  seen[mod] = true
  mod.constants(false).each do |name|
    value = mod.const_get(name, false)
    load_all.call(value) if value.is_a?(Module) && value.name.to_s.start_with?("Plaid::")
  end
end
load_all.call(Plaid)
puts "Loaded #{seen.size} modules from the installed Ruby gem."
RB
