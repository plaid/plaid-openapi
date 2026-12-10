#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
controls="$SOURCE_DIR/pipeline/candidates/java"
spec="$SOURCE_DIR/2020-09-14.yml"

git -c advice.detachedHead=false clone --quiet --depth 1 https://github.com/plaid/plaid-java.git "$work/templates"
git -C "$work/templates" fetch --quiet --depth 1 origin ee1fe2512da7da87583b9e4d7efa4b9f32ed7055
git -C "$work/templates" checkout --quiet ee1fe2512da7da87583b9e4d7efa4b9f32ed7055
test "$(git -C "$work/templates" rev-parse HEAD)" = ee1fe2512da7da87583b9e4d7efa4b9f32ed7055

curl -fsSL --retry 3 -o "$work/generator.jar" \
  https://repo.maven.apache.org/maven2/org/openapitools/openapi-generator-cli/5.1.1/openapi-generator-cli-5.1.1.jar
(cd "$work" && echo 'ed354fe3130c9c0d2a4f4e2bd25a60d7f439a58e66dcfcc907dc2a834840619f  generator.jar' | sha256sum -c -)

has_exact_union=$(PYTHONPATH="$SOURCE_DIR/pipeline/legacy:$controls" "${PYTHON:-python3}" - "$spec" "$work/spec.yml" <<'PY'
from pathlib import Path
import sys
import yaml
from generate import prepare_spec
from legacy import prepare_java_spec

doc = prepare_spec(Path(sys.argv[1]).read_bytes())
doc, exact = prepare_java_spec(doc)
Path(sys.argv[2]).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
print("true" if exact else "false")
PY
)

extra_props=""
if [[ "$has_exact_union" == "true" ]]; then
  extra_props=",plaidExactOneOfSupport=true"
fi

java -Xmx3g -jar "$work/generator.jar" generate -g java -i "$work/spec.yml" -o "$work/generated" \
  --library retrofit2 --template-dir "$work/templates/templates/java" \
  --global-property apiTests=false,modelTests=false,apiDocs=false,modelDocs=false \
  --additional-properties "artifactId=plaid,apiPackage=com.plaid.client.request,modelPackage=com.plaid.client.model,artifactVersion=$CANDIDATE_VERSION,dateLibrary=java8,plaidApiVersion=2020-09-14,legacyDiscriminatorBehavior=true${extra_props}" \
  --type-mappings=BigDecimal=Double \
  > "$work/legacy.log" 2>&1 || { tail -60 "$work/legacy.log"; exit 1; }

"${PYTHON:-python3}" "$controls/legacy.py" "$work/generated" "$SDK_DIR" "$CANDIDATE_VERSION"

test -f "$FERN_OUTPUT/src/main/java/com/plaid/client/PlaidClient.java"
test -f "$FERN_OUTPUT/src/main/java/com/plaid/client/core/ClientOptions.java"
test -f "$FERN_OUTPUT/src/test/java/com/plaid/client/AccountsWireTest.java"
test -d "$FERN_OUTPUT/src/test/resources/wire-tests"
test -f "$FERN_OUTPUT/reference.md"
test -z "$(find "$FERN_OUTPUT" "$SDK_DIR/src/main/java/com/plaid/client" "$SDK_DIR/src/test/java/com/plaid/client" "$SDK_DIR/src/test/resources/wire-tests" -type l -print -quit)"

rsync -a --delete --exclude='/legacy/' "$FERN_OUTPUT/src/main/java/com/plaid/client/" "$SDK_DIR/src/main/java/com/plaid/client/"
rsync -a --delete --exclude='/legacy/' --exclude='/custom/' "$FERN_OUTPUT/src/test/java/com/plaid/client/" "$SDK_DIR/src/test/java/com/plaid/client/"
rsync -a --delete "$FERN_OUTPUT/src/test/resources/wire-tests/" "$SDK_DIR/src/test/resources/wire-tests/"
cp "$FERN_OUTPUT/reference.md" "$SDK_DIR/reference.md"

"${PYTHON:-python3}" "$controls/metadata.py"

(
  cd "$SDK_DIR"
  ./gradlew --no-daemon compileJava compileTestJava test
  ./gradlew --no-daemon jar sourcesJar javadocJar \
    generatePomFileForMavenPublication generateMetadataFileForMavenPublication

  VERSION="$CANDIDATE_VERSION" python3 - <<'PY'
import os, sys, zipfile
import xml.etree.ElementTree as ET

version = os.environ["VERSION"]
problems = []
with zipfile.ZipFile(f"build/libs/plaid-java-{version}.jar") as jar:
    names = set(jar.namelist())
for required in ("com/plaid/client/PlaidClient.class", "com/plaid/client/legacy/request/PlaidApi.class"):
    if required not in names:
        problems.append(f"jar is missing {required}")
if any("Test" in n.rsplit("/", 1)[-1] and n.endswith("Test.class") for n in names):
    problems.append("jar contains test classes")
with zipfile.ZipFile(f"build/libs/plaid-java-{version}-sources.jar") as sjar:
    sources = set(sjar.namelist())
for required in ("com/plaid/client/PlaidClient.java", "com/plaid/client/legacy/request/PlaidApi.java"):
    if required not in sources:
        problems.append(f"sources jar is missing {required}")
with zipfile.ZipFile(f"build/libs/plaid-java-{version}-javadoc.jar") as jjar:
    if jjar.testzip() is not None:
        problems.append("javadoc jar is corrupt")

ns = {"m": "http://maven.apache.org/POM/4.0.0"}
pom = ET.parse("build/publications/maven/pom-default.xml").getroot()
def text(path):
    el = pom.find(path, ns)
    return el.text.strip() if el is not None and el.text else ""
expected = {
    "m:groupId": "com.plaid",
    "m:artifactId": "plaid-java",
    "m:version": version,
    "m:url": "https://github.com/plaid/plaid-java",
    "m:scm/m:url": "https://github.com/plaid/plaid-java",
    "m:licenses/m:license/m:name": "MIT",
}
for path, value in expected.items():
    if text(path) != value:
        problems.append(f"POM {path} is {text(path)!r}, expected {value!r}")
for path in ("m:name", "m:description", "m:licenses/m:license/m:url", "m:developers/m:developer/m:name",
             "m:scm/m:connection", "m:scm/m:developerConnection"):
    if not text(path):
        problems.append(f"POM has no {path}")
deps = {(d.find("m:groupId", ns).text, d.find("m:artifactId", ns).text)
        for d in pom.findall("m:dependencies/m:dependency", ns)}
for dep in (("com.squareup.okhttp3", "okhttp"), ("com.squareup.retrofit2", "retrofit")):
    if dep not in deps:
        problems.append(f"POM does not declare {':'.join(dep)}")
if problems:
    sys.exit("\n".join(problems))
print(f"plaid-java {version}: {len(names)} jar entries, {len(sources)} source entries, POM checked")
PY
)

if [[ -n "${JAVA8_HOME:-}" ]]; then
  repo="$work/m2"
  consumer="$work/consumer"
  mkdir -p "$consumer/src" "$consumer/classes"
  mvn -B -q -Dmaven.repo.local="$repo" install:install-file \
    -Dfile="$SDK_DIR/build/libs/plaid-java-$CANDIDATE_VERSION.jar" \
    -DpomFile="$SDK_DIR/build/publications/maven/pom-default.xml"
  cat > "$consumer/pom.xml" <<EOF
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId>
  <artifactId>consumer</artifactId>
  <version>1</version>
  <dependencies>
    <dependency>
      <groupId>com.plaid</groupId>
      <artifactId>plaid-java</artifactId>
      <version>$CANDIDATE_VERSION</version>
    </dependency>
  </dependencies>
</project>
EOF
  cat > "$consumer/src/LoadBoth.java" <<'EOF'
import com.sun.net.httpserver.HttpServer;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;

public class LoadBoth {
  public static void main(String[] args) throws Exception {
    String expectedVersion = args[1];
    List<String> userAgents = new ArrayList<>();
    AtomicInteger statusCode = new AtomicInteger(200);
    HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    server.createContext("/", exchange -> {
      userAgents.add(exchange.getRequestHeaders().getFirst("User-Agent"));
      int code = statusCode.get();
      byte[] body = (code == 200
          ? "{\"accounts\":[],\"item\":{\"item_id\":\"item\",\"available_products\":[],\"billed_products\":[],\"update_type\":\"background\"},\"request_id\":\"req-1\"}"
          : "{\"error_type\":\"API_ERROR\",\"error_code\":\"INTERNAL_SERVER_ERROR\",\"error_message\":\"boom\",\"display_message\":null,\"request_id\":\"req-err\"}")
          .getBytes(StandardCharsets.UTF_8);
      exchange.getResponseHeaders().add("Content-Type", "application/json");
      exchange.sendResponseHeaders(code, body.length);
      try (OutputStream out = exchange.getResponseBody()) {
        out.write(body);
      }
    });
    server.start();
    try {
      String baseUrl = "http://127.0.0.1:" + server.getAddress().getPort();
      com.plaid.client.PlaidClient client = com.plaid.client.PlaidClient.builder()
          .environment(com.plaid.client.core.Environment.custom(baseUrl))
          .clientId("id")
          .secret("secret")
          .build();
      com.plaid.client.types.AccountsGetResponse fernResp = client.accounts().get(
          com.plaid.client.resources.accounts.requests.AccountsGetRequest.builder()
              .accessToken("access-sandbox")
              .build());
      if (!"req-1".equals(fernResp.getRequestId())) {
        throw new AssertionError("Unexpected Fern request_id: " + fernResp.getRequestId());
      }
      HashMap<String, String> keys = new HashMap<>();
      keys.put("clientId", "id");
      keys.put("secret", "secret");
      com.plaid.client.legacy.ApiClient apiClient = new com.plaid.client.legacy.ApiClient(keys);
      apiClient.setPlaidAdapter(baseUrl);
      com.plaid.client.legacy.request.PlaidApi legacyApi =
          apiClient.createService(com.plaid.client.legacy.request.PlaidApi.class);
      retrofit2.Response<com.plaid.client.legacy.model.AccountsGetResponse> legacyResp =
          legacyApi.accountsGet(new com.plaid.client.legacy.model.AccountsGetRequest().accessToken("access-sandbox")).execute();
      if (!legacyResp.isSuccessful() || legacyResp.body() == null || !"req-1".equals(legacyResp.body().getRequestId())) {
        throw new AssertionError("Legacy accountsGet failed");
      }
      statusCode.set(500);
      try {
        client.accounts().get(
            com.plaid.client.resources.accounts.requests.AccountsGetRequest.builder()
                .accessToken("access-sandbox")
                .build());
        throw new AssertionError("Expected 500 error from Fern client");
      } catch (com.plaid.client.core.PlaidClientApiException expectedErr) {
        if (expectedErr.statusCode() != 500) {
          throw new AssertionError("Unexpected status: " + expectedErr.statusCode());
        }
      }
      if (userAgents.size() != 3) {
        throw new AssertionError("Expected 3 requests (0 retries), got " + userAgents.size());
      }
      String expectedUa = "Plaid Java v" + expectedVersion;
      String expectedLegacyUa = expectedUa + " (Legacy)";
      if (!expectedUa.equals(userAgents.get(0)) || !expectedLegacyUa.equals(userAgents.get(1))) {
        throw new AssertionError("Unexpected User-Agents: " + userAgents);
      }
    } finally {
      server.stop(0);
    }

    int loaded = 0;
    try (JarFile jar = new JarFile(args[0])) {
      for (Enumeration<JarEntry> entries = jar.entries(); entries.hasMoreElements(); ) {
        String name = entries.nextElement().getName();
        if (name.endsWith(".class") && !name.equals("module-info.class")) {
          Class.forName(name.substring(0, name.length() - 6).replace('/', '.'), true, LoadBoth.class.getClassLoader());
          loaded++;
        }
      }
    }
    System.out.println("Loaded " + loaded + " classes and verified both clients (0 retries) on Java " + System.getProperty("java.version"));
  }
}
EOF
  (
    cd "$consumer"
    mvn -B -q -Dmaven.repo.local="$repo" dependency:build-classpath -Dmdep.outputFile=classpath.txt
    classpath="$(cat classpath.txt)"
    "$JAVA8_HOME/bin/javac" -cp "$classpath" -d classes src/LoadBoth.java
    "$JAVA8_HOME/bin/java" -cp "classes:$classpath" LoadBoth "$repo/com/plaid/plaid-java/$CANDIDATE_VERSION/plaid-java-$CANDIDATE_VERSION.jar" "$CANDIDATE_VERSION"
  )
fi

mkdir -p "$OUTPUT_DIR"
cp "$SDK_DIR/build/libs/plaid-java-$CANDIDATE_VERSION.jar" "$OUTPUT_DIR/"
rm -rf "$SDK_DIR/build" "$SDK_DIR/.gradle"
