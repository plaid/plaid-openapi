import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { PlaidClient } from "plaid";
import legacy from "plaid/legacy";

const require = createRequire(import.meta.url);
assert.equal(typeof require("plaid").PlaidClient, "function");
assert.equal(typeof require("plaid/legacy").PlaidApi, "function");
const seen = [];
let status = 200;
const server = createServer(async (req, res) => {
  let body = "";
  for await (const chunk of req) body += chunk;
  seen.push([req.method, req.url, JSON.parse(body)]);
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ accounts: [], request_id: "example" }));
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
try {
  const url = `http://127.0.0.1:${server.address().port}`;
  const request = { access_token: "example" };
  const fern = new PlaidClient({ baseUrl: url, secret: "example", clientId: "example" });
  const previous = new legacy.PlaidApi(new legacy.Configuration({ basePath: url }));
  assert.equal((await fern.accounts.get(request)).request_id, "example");
  assert.equal((await previous.accountsGet(request)).data.request_id, "example");
  status = 500;
  await assert.rejects(fern.accounts.get(request));
  assert.deepEqual(seen, Array(3).fill(["POST", "/accounts/get", request]));
} finally {
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
}
