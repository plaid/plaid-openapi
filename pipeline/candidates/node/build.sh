#!/usr/bin/env bash
set -euo pipefail
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
templates=5e751dd688e54757bf241e7a5cebf2308e61b120
mkdir "$temporary/templates"
# These are the public templates that produced the released legacy client.
for name in configuration modelGeneric; do
  curl -fsSL --retry 3 "https://raw.githubusercontent.com/plaid/plaid-node/$templates/templates/typescript-axios/$name.mustache" \
    -o "$temporary/templates/$name.mustache"
done
curl -fsSL --retry 3 'https://repo.maven.apache.org/maven2/org/openapitools/openapi-generator-cli/5.1.1/openapi-generator-cli-5.1.1.jar' -o "$temporary/generator.jar"
(cd "$temporary" && shasum -a 256 --check <<'SUMS'
ed354fe3130c9c0d2a4f4e2bd25a60d7f439a58e66dcfcc907dc2a834840619f  generator.jar
6a9b900e8f5dd912657b7b334c517ddcb8e944bfc0b1de8a7ef3d60f2aaa66c3  templates/configuration.mustache
0d817cece2672bd44cdfe083d9ac33a119a83486316a609529abc51b4e3f9ada  templates/modelGeneric.mustache
SUMS
)
# Generate the same compact, exact-union-marked spec used by the legacy build.
ruby -rjson -ryaml -rdate - "$SOURCE_DIR/2020-09-14.yml" "$temporary/input.json" <<'RUBY'
spec = YAML.safe_load(File.read(ARGV[0]), permitted_classes: [Date, Time], aliases: true)
spec.fetch("components").fetch("schemas").each_value do |schema|
  if schema["oneOf"].is_a?(Array) && !schema["oneOf"].empty? && !schema.dig("discriminator", "mapping").to_h.empty?
    schema["x-plaid-sdk-one-of-interface"] = true
  end
end
File.write(ARGV[1], JSON.generate(spec))
RUBY
java -jar "$temporary/generator.jar" generate -g typescript-axios \
  -i "$temporary/input.json" -o "$temporary/legacy" -t "$temporary/templates" \
  --global-property apiTests=false,modelTests=false \
  --additional-properties "npmName=plaid,supportsES6=true,npmVersion=$CANDIDATE_VERSION,modelPropertyNaming=original,plaidApiVersion=2020-09-14" \
  > "$temporary/legacy-generation.log" || { tail -60 "$temporary/legacy-generation.log"; exit 1; }
for source in api base common configuration index; do
  cp "$temporary/legacy/$source.ts" "$SDK_DIR/legacy/$source.ts"
done
# Match the bundled legacy User-Agent convention: Plaid Node v<version> (Legacy).
SDK_DIR="$SDK_DIR" CANDIDATE_VERSION="$CANDIDATE_VERSION" "${PYTHON:-python3}" - <<'PY'
import os, re
from pathlib import Path
cfg = Path(os.environ["SDK_DIR"]) / "legacy/configuration.ts"
text = cfg.read_text(encoding="utf-8")
pat = re.compile(r"`Plaid Node v[^`]*`")
if len(pat.findall(text)) != 1:
    raise ValueError("Expected one User-Agent in legacy/configuration.ts")
cfg.write_text(pat.sub(f"`Plaid Node v{os.environ['CANDIDATE_VERSION']} (Legacy)`", text, count=1), encoding="utf-8")
PY


"${PYTHON:-python3}" "$SOURCE_DIR/pipeline/candidates/node/assemble.py"
cd "$SDK_DIR"
corepack enable
pnpm install --frozen-lockfile --registry=https://registry.npmjs.org/
pnpm build
pnpm test:unit --run
pnpm test:wire --run
pnpm exec vitest run --root legacy --project legacy
npm pack --ignore-scripts --pack-destination "$OUTPUT_DIR" --json > "$temporary/pack.json"
tarball="$OUTPUT_DIR/plaid-$CANDIDATE_VERSION.tgz"
mkdir "$temporary/consumer"
cd "$temporary/consumer"
printf '%s\n' '{"name":"candidate-consumer","version":"0.0.0","private":true}' > package.json
npm install --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/ "$tarball"
cp "$SOURCE_DIR/pipeline/candidates/node/consumer.mjs" .
node consumer.mjs
