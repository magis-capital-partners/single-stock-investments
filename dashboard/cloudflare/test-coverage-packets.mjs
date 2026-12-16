import test from "node:test";
import assert from "node:assert/strict";
import { onRequest } from "../functions/data/shorts_coverage_packets/[file].js";

const file = "a2" + "0".repeat(22) + ".json";
const original = '{"example":"\\u00e9", "value": 1.00}\r\n';
function context(name = file, role = "owner", method = "GET") {
  return {
    request: new Request("https://test.invalid/data/shorts_coverage_packets/" + name + "?v=digest", { method }),
    data: { humanViewer: { role } }, params: { file: name },
    env: { ASSETS: { async fetch(url) {
      assert.equal(String(url), "https://test.invalid/data/shorts_coverage_bundles/a2.json");
      return Response.json({ [file]: original });
    } } },
  };
}

test("the packet response preserves exact input bytes and strips the query from the asset lookup", async () => {
  const r = await onRequest(context());
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("cache-control"), "private, no-store");
  assert.equal(await r.text(), original);
  assert.equal(await (await onRequest(context(file, "owner", "HEAD"))).text(), "");
});

test("denied, malformed and write requests cannot read any packet or group", async () => {
  for (const [ctx, status] of [
    [context(file, "reader"), 403], [context("../foo.json"), 404], [context("a2.json"), 404],
    [context(file, "owner", "POST"), 405],
  ]) {
    ctx.env.ASSETS.fetch = () => assert.fail("unexpected asset read");
    assert.equal((await onRequest(ctx)).status, status);
  }
});

test("missing packets and corrupt bundles never return the SPA or sibling data", async () => {
  assert.equal((await onRequest(context(file.replace("0", "1")))).status, 404);
  const ctx = context();
  ctx.env.ASSETS.fetch = async () => new Response("<html></html>");
  assert.equal((await onRequest(ctx)).status, 502);
});
