// node --test deploy/worker.test.mjs  (test credentials only; the real ones exist solely as Worker secrets)
import assert from "node:assert/strict";
import test from "node:test";
import { authorized } from "./auth.mjs";
import worker from "./worker.mjs";

const USER = "tester";
const PASS = "t3st:pass:with:colons";
const basic = (u, p) => `Basic ${Buffer.from(`${u}:${p}`, "utf8").toString("base64")}`;
const env = (seen) => ({
  AUTH_USER: USER,
  AUTH_PASSWORD: PASS,
  ASSETS: { fetch: async (req) => (seen.push(new URL(req.url).pathname), new Response("ok", { status: 200 })) },
});
const get = (path, auth) =>
  new Request(`https://thierrylam.fr${path}`, { headers: auth ? { Authorization: auth } : {} });

test("authorized accepts only the exact pair, colons in the password included", async () => {
  assert.equal(await authorized(basic(USER, PASS), USER, PASS), true);
  assert.equal(await authorized(basic(USER, "wrong"), USER, PASS), false);
  assert.equal(await authorized(basic("other", PASS), USER, PASS), false);
  assert.equal(await authorized(null, USER, PASS), false);
  assert.equal(await authorized("Bearer abc", USER, PASS), false);
  assert.equal(await authorized("Basic !!!not-base64", USER, PASS), false);
});

test("no secrets: everything is refused (fail closed)", async () => {
  const res = await worker.fetch(get("/real_estate/", basic(USER, PASS)), { ASSETS: env([]).ASSETS });
  assert.equal(res.status, 503);
});

test("no or wrong login: 401 with a Basic challenge, no asset served", async () => {
  const seen = [];
  for (const auth of [undefined, basic(USER, "nope")]) {
    const res = await worker.fetch(get("/real_estate/data/manifest.json", auth), env(seen));
    assert.equal(res.status, 401);
    assert.match(res.headers.get("WWW-Authenticate"), /^Basic realm=/);
  }
  assert.deepEqual(seen, []);
});

test("logged in: the prefix is stripped before the asset lookup", async () => {
  const seen = [];
  const res = await worker.fetch(get("/real_estate/data/manifest.json", basic(USER, PASS)), env(seen));
  assert.equal(res.status, 200);
  assert.deepEqual(seen, ["/data/manifest.json"]);
  assert.equal(res.headers.get("X-Robots-Tag"), "noindex, nofollow");
  const bare = await worker.fetch(get("/real_estate", basic(USER, PASS)), env(seen));
  assert.equal(bare.status, 301);
  assert.equal(bare.headers.get("Location"), "https://thierrylam.fr/real_estate/");
});
