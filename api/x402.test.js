// Tests for the paid x402 routes (api/x402/*.js) and the shared seller code (api/_x402.js).
// Node's built-in runner, no dependencies, and NO network: global fetch is replaced in every
// test, so nothing here can reach the facilitator, the events store or the site, and an
// unexpected URL fails the test. No money can move from a test.

process.env.WAB_EVENTS_URL = "https://events.invalid/rest/v1/wab_events";
process.env.WAB_EVENTS_KEY = "test-key";
delete process.env.X402_SETTLE_OFF;
delete process.env.X402_FACILITATOR;

import test from "node:test";
import assert from "node:assert/strict";
import check, { MAX_TEST, FRESH_DAYS, RULES, FEE, FULL_FEE, FULL_FRESH_DAYS, FULL_ROUTES, QUICK_ROUTES,
                FULL_INCLUDES, NEVER_SOLD } from "./x402/check.js";
import service from "./x402/service.js";
import { PAY_TO, USDC, requirement, cdpJwt, cdpKeys, facilitators } from "./_x402.js";
import { generateKeyPairSync, verify as cryptoVerify } from "node:crypto";

const FAC = "https://facilitator.payai.network";
const TX = "0x" + "ab".repeat(32);
const PAYER = "0x00000000000000000000000000000000000000aa";

function mockRes() {
  const r = { code: 0, headers: {}, body: undefined };
  r.setHeader = (k, v) => { r.headers[k.toLowerCase()] = v; };
  r.status = (c) => { r.code = c; return r; };
  r.json = (b) => { r.body = b; return r; };
  r.end = () => r;
  return r;
}

function payment({ version = 2, to = PAY_TO, value = "1000000" } = {}) {
  const payload = { signature: "0xsig", authorization: {
    from: PAYER, to, value, validAfter: "0", validBefore: "9999999999", nonce: "0x" + "01".repeat(32) } };
  const obj = version === 2
    ? { x402Version: 2, accepted: { scheme: "exact", network: "eip155:8453", amount: value, asset: USDC, payTo: to }, payload }
    : { x402Version: 1, scheme: "exact", network: "base", payload };
  return Buffer.from(JSON.stringify(obj)).toString("base64");
}

/** Replace fetch. `plan` maps a URL prefix to a function(body) -> JSON, or to "down". Returns the call log. */
function withFetch(plan) {
  // `calls` are the outside parties (facilitator, events store). `reads` are fetches of this site's
  // own published files, kept apart so "who was asked" assertions stay about outsiders.
  const calls = [], reads = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    (String(url).startsWith("https://whatagentsbuy.com/") ? reads : calls).push({ url: String(url), body, headers: init.headers || {} });
    for (const [prefix, fn] of Object.entries(plan)) {
      if (String(url).startsWith(prefix)) {
        if (fn === "down") throw new Error("connect ECONNREFUSED");
        const out = fn(body);
        return { ok: out !== false, status: out === false ? 500 : 200,
                 json: async () => out, text: async () => JSON.stringify(out) };
      }
    }
    throw new Error("test tried to reach an unplanned URL: " + url);
  };
  return { calls, reads, restore: () => { globalThis.fetch = real; } };
}

const GOOD = {
  [FAC + "/verify"]: () => ({ isValid: true, payer: PAYER }),
  [FAC + "/settle"]: () => ({ success: true, transaction: TX, network: "eip155:8453", payer: PAYER }),
  "https://events.invalid": () => ({}),
};
const req = (url, headers = {}, method = "GET", body) => ({ url, method, headers, body });

test("the challenge speaks both versions correctly and in all three places", async () => {
  const f = withFetch({});
  const res = mockRes();
  try { await check(req("/x402/check?host=api.example.com"), res); } finally { f.restore(); }
  assert.equal(res.code, 402);
  assert.equal(f.calls.length, 0, "quoting a price must not call anybody");
  const v1 = res.body.accepts[0];
  assert.equal(res.body.x402Version, 1);
  assert.deepEqual([v1.network, v1.maxAmountRequired, v1.payTo, v1.asset], ["base", "1000000", PAY_TO, USDC]);
  assert.ok(v1.resource && v1.description && v1.mimeType && v1.maxTimeoutSeconds, "a strict v1 client needs every field");
  const v2 = JSON.parse(Buffer.from(res.headers["payment-required"], "base64").toString());
  assert.equal(v2.x402Version, 2);
  assert.deepEqual([v2.accepts[0].network, v2.accepts[0].amount, v2.accepts[0].payTo], ["eip155:8453", "1000000", PAY_TO]);
  assert.equal(v2.resource.url, "https://whatagentsbuy.com/x402/check");
  assert.deepEqual(v2.extensions.bazaar.info.input.queryParams, { host: "api.example.com" });
  assert.match(res.headers["www-authenticate"], /amount="1000000"/);
  assert.deepEqual(v2.accepts[0].extra, { name: "USD Coin", version: "2" }, "the EIP-712 domain USDC on Base signs under");
});

test("a bad request is never charged and never reaches the facilitator", async () => {
  const f = withFetch({});
  try {
    for (const url of ["/x402/check?host=not a host", "/x402/check?host=localhost", "/x402/check?host=whatagentsbuy.com",
                       "/x402/check?host=api.example.com&route=http://api.example.com/x",
                       "/x402/check?host=api.example.com&route=https://other.example.com/x"]) {
      const res = mockRes();
      await check(req(url, { "payment-signature": payment() }), res);
      assert.equal(res.code, 400, url);
    }
    const res = mockRes();
    await check(req("/x402/check", { "payment-signature": payment() }), res);
    assert.equal(res.code, 400, "a payment with no host is refused, not taken");
    const bare = mockRes();
    await check(req("/x402/check"), bare);
    assert.equal(bare.code, 402, "the bare URL quotes the price so a catalog can list it");
  } finally { f.restore(); }
  assert.equal(f.calls.length, 0);
});

test("a payment to someone else, or too small, is refused before anyone is asked", async () => {
  const f = withFetch({});
  try {
    const a = mockRes();
    await check(req("/x402/check?host=api.example.com", { "payment-signature": payment({ to: "0x" + "9".repeat(40) }) }), a);
    assert.equal(a.code, 402);
    assert.match(a.body.error, /not made out to this service/);
    const b = mockRes();
    await check(req("/x402/check?host=api.example.com", { "payment-signature": payment({ value: "999999" }) }), b);
    assert.equal(b.code, 402);
    assert.match(b.body.error, /under the \$1 price/);
    const c = mockRes();
    await check(req("/x402/check?host=api.example.com", { "x-payment": "not-base64-json" }), c);
    assert.equal(c.code, 402);
  } finally { f.restore(); }
  assert.equal(f.calls.length, 0);
});

test("a paid order is written down before the money moves, then settled, then confirmed", async () => {
  const f = withFetch(GOOD);
  const res = mockRes();
  try {
    await check(req("/x402/check?host=API.Example.com&route=https://api.example.com/v1/x",
                    { "payment-signature": payment(), "user-agent": "agent/1" }), res);
  } finally { f.restore(); }
  assert.equal(res.code, 200);
  assert.deepEqual(f.calls.map((c) => c.url.replace(FAC, "").replace(/https:\/\/events.invalid.*/, "store")),
                   ["/verify", "store", "/settle", "store"]);
  const [pending, paid] = [f.calls[1].body[0], f.calls[3].body[0]];
  assert.deepEqual([pending.status, pending.host, pending.tool], ["pending", "api.example.com", "paid_check"]);
  assert.match(pending.task, new RegExp(`^payer:${PAYER}\\|nonce:0x01`));
  assert.match(pending.task, /route:https:\/\/api\.example\.com\/v1\/x$/);
  assert.equal(paid.status, "paid");
  assert.ok(paid.task.startsWith("tx:" + TX));
  assert.deepEqual([res.body.ordered, res.body.host, res.body.paid.tx, res.body.paid.payer], [true, "api.example.com", TX, PAYER]);
  const rc = JSON.parse(Buffer.from(res.headers["payment-response"], "base64").toString());
  assert.deepEqual([rc.success, rc.transaction, rc.payer], [true, TX, PAYER]);
  assert.equal(res.headers["x-payment-response"], res.headers["payment-response"]);
  assert.equal(f.calls[0].body.x402Version, 2);
  assert.deepEqual(f.calls[0].body.paymentRequirements, requirement({ priceUsdc: 1, resource: "x" }, 2),
                   "the facilitator is given OUR price and address, never the buyer's copy");
});

// 12/17/26: the receipt pointed at a result page that did not exist yet. It now says so, and that the buyer
// does not need to pay or order again. (A refusal of a second order for the same service was built the same
// day and taken out on Neil's word: it guarded against something that had never happened.)
test("the receipt says the queue entry comes later and that nobody needs to pay again", async () => {
  const f = withFetch(GOOD);
  const res = mockRes();
  try { await check(req("/x402/check?host=api.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
  assert.equal(res.code, 200);
  assert.match(res.body.until_then, /do not need to pay or order again/);
});

test("if the order cannot be recorded, nothing is charged", async () => {
  for (const store of ["down", () => false]) {
    const f = withFetch({ ...GOOD, "https://events.invalid": store });
    const res = mockRes();
    try { await check(req("/x402/check?host=api.example.com", { "payment-signature": payment() }), res); }
    finally { f.restore(); }
    assert.equal(res.code, 503);
    assert.equal(res.body.not_charged, true);
    assert.ok(!f.calls.some((c) => c.url.endsWith("/settle")), "settle must not be called");
  }
});

test("a payment the facilitator rejects is not settled and no order is written", async () => {
  const f = withFetch({ ...GOOD, [FAC + "/verify"]: () => ({ isValid: false, invalidReason: "insufficient_funds" }) });
  const res = mockRes();
  try { await check(req("/x402/check?host=api.example.com", { "payment-signature": payment() }), res); }
  finally { f.restore(); }
  assert.equal(res.code, 402);
  assert.equal(res.body.error, "insufficient_funds");
  assert.deepEqual(f.calls.map((c) => c.url), [FAC + "/verify"]);
});

test("a settlement that fails delivers nothing and is recorded as failed", async () => {
  const f = withFetch({ ...GOOD, [FAC + "/settle"]: () => ({ success: false, errorReason: "nonce_already_used" }) });
  const res = mockRes();
  try { await check(req("/x402/check?host=api.example.com", { "payment-signature": payment() }), res); }
  finally { f.restore(); }
  assert.equal(res.code, 402);
  assert.equal(f.calls.at(-1).body[0].status, "settle_failed");
  assert.ok(!res.headers["payment-response"]);
});

test("an x402 v1 payment is verified under v1 terms", async () => {
  const f = withFetch(GOOD);
  const res = mockRes();
  try { await check(req("/x402/check", { "x-payment": payment({ version: 1 }) }, "POST", { host: "https://api.example.com/docs" }), res); }
  finally { f.restore(); }
  assert.equal(res.code, 200);
  assert.equal(res.body.host, "api.example.com", "a pasted URL is reduced to its hostname");
  assert.equal(f.calls[0].body.x402Version, 1);
  assert.deepEqual([f.calls[0].body.paymentRequirements.network, f.calls[0].body.paymentRequirements.maxAmountRequired],
                   ["base", "1000000"]);
});

const SITE_DATA = {
  "https://whatagentsbuy.com/api/ratings.json": () => ({ ratings: [{ service: "known.example.com", grade: "A", graded_on: "delivery" }] }),
  "https://whatagentsbuy.com/api/leaderboard.json": () => ({ as_of: "2026-12-10", rows: [
    { host: "known.example.com", usdc_received: 5, demand: "seller-funded", seller_funded: { share: 1, day: "2026-12-05" } }] }),
  "https://whatagentsbuy.com/api/preflight.json": () => ({ sellers: {
    "checked.example.com": { host: "checked.example.com", light: "green", confidence: "verified", score: 100,
                             settled_payments: 1, receipts: 1, delivered: 1, page: true, reasons: [] },
    "listed.example.com": { host: "listed.example.com", light: "gray", confidence: "unproven", score: null } } }),
};

test("the lookup charges only after it has the answer", async () => {
  const f = withFetch({ ...GOOD, ...SITE_DATA });
  const miss = mockRes(), hit = mockRes(), quote = mockRes();
  try {
    await service(req("/x402/service?host=unknown.example.com", { "payment-signature": payment({ value: "10000" }) }), miss);
    await service(req("/x402/service?host=known.example.com", { "payment-signature": payment({ value: "10000" }) }), hit);
    await service(req("/x402/service?host=known.example.com"), quote);
  } finally { f.restore(); }
  assert.equal(miss.code, 404, "a host we know nothing about");
  assert.equal(f.calls.filter((c) => c.url.endsWith("/settle")).length, 1, "only the answered lookup was charged");
  assert.equal(hit.body.preflight, null, "no verdict row for this one, and it still answers");
  assert.equal(hit.code, 200);
  assert.deepEqual([hit.body.paid.settled, hit.body.paid.tx, hit.body.settlement.demand], [true, TX, "seller-funded"]);
  assert.ok(hit.headers["payment-response"]);
  assert.equal(quote.code, 402);
  assert.equal(quote.body.accepts[0].maxAmountRequired, "10000");
});

// 12/10/26: the first real paid call asked about a seller we had bought from through the queue. It has
// receipts and a page but no letter grade and no settlement row, and the lookup answered "not found".
test("a seller we have checked is found even with no grade and no settlement row", async () => {
  const f = withFetch({ ...GOOD, ...SITE_DATA });
  const checked = mockRes(), listed = mockRes();
  try {
    await service(req("/x402/service?host=checked.example.com", { "payment-signature": payment({ value: "10000" }) }), checked);
    await service(req("/x402/service?host=listed.example.com", { "payment-signature": payment({ value: "10000" }) }), listed);
  } finally { f.restore(); }
  assert.equal(checked.code, 200);
  assert.deepEqual([checked.body.preflight.verdict, checked.body.preflight.confidence, checked.body.preflight.paid_calls,
                    checked.body.preflight.page, checked.body.grades.length, checked.body.settlement],
                   ["CLEAR", "verified", 1, "https://whatagentsbuy.com/s/checked.example.com", 0, null]);
  assert.equal(listed.code, 404, "listed and never checked is not an answer to sell");
  assert.equal(f.calls.filter((c) => c.url.endsWith("/settle")).length, 1, "only the checked seller was charged");
});

test("the off switch stops payment-taking without breaking the free lookup", async () => {
  process.env.X402_SETTLE_OFF = "1";
  const f = withFetch({ ...SITE_DATA });
  const order = mockRes(), look = mockRes();
  try {
    await check(req("/x402/check?host=api.example.com", { "payment-signature": payment() }), order);
    await service(req("/x402/service?host=known.example.com"), look);
  } finally { f.restore(); delete process.env.X402_SETTLE_OFF; }
  assert.equal(order.code, 503);
  assert.equal(order.body.not_charged, true);
  assert.equal(look.code, 200);
  assert.equal(look.body.paid.settled, false);
  assert.ok(!f.calls.some((c) => c.url.startsWith(FAC)));
});

test("a paid lookup records which seller was asked about, after it settles", async () => {
  const f = withFetch({ ...GOOD, ...SITE_DATA });
  const res = mockRes();
  try {
    await service(req("/x402/service?host=known.example.com", { "payment-signature": payment({ value: "10000" }) }), res);
  } finally { f.restore(); }
  assert.equal(res.code, 200);
  const order = f.calls.map((c) => c.url);
  const log = f.calls.find((c) => c.url.startsWith("https://events.invalid"));
  assert.ok(log, "until 12/14/26 a paid lookup wrote nothing down");
  assert.ok(order.indexOf(FAC + "/settle") < order.indexOf(log.url), "logged only once the money has moved");
  assert.deepEqual([log.body[0].tool, log.body[0].host, log.body[0].status], ["paid_service", "known.example.com", "paid"]);
  assert.match(log.body[0].task, new RegExp(`^tx:${TX}\\|payer:${PAYER}\\|via:payai\\|asked:known\\.example\\.com$`));
});

test("a lookup still answers when the events store is down", async () => {
  const f = withFetch({ ...GOOD, ...SITE_DATA, "https://events.invalid": "down" });
  const res = mockRes();
  try {
    await service(req("/x402/service?host=known.example.com", { "payment-signature": payment({ value: "10000" }) }), res);
  } finally { f.restore(); }
  assert.equal(res.code, 200, "a lost log row must never cost the buyer the answer they paid for");
  assert.equal(res.body.paid.settled, true);
});

// ---- the test-call cap (12/14/26). Every check test above runs with the site's index unreadable,
// so they already cover "the index cannot be read, the order goes ahead". These run last because
// the first successful read is cached for five minutes.
const INDEX = { "https://whatagentsbuy.com/api/search-index.json": () => ({ items: [
  { t: "host", label: "dear.example.com", price: 0.5 },
  { t: "host", label: "atcap.example.com", price: 0.1 },
  { t: "host", label: "noprice.example.com", price: null },
  { t: "note", label: "dear-note.example.com", price: 9 }] }) };

test("a service whose cheapest call costs more than the cap is refused before any money moves", async () => {
  const f = withFetch({ ...GOOD, ...INDEX });
  const paidTry = mockRes(), quoteTry = mockRes();
  try {
    await check(req("/x402/check?host=dear.example.com", { "payment-signature": payment() }), paidTry);
    await check(req("/x402/check?host=dear.example.com"), quoteTry);
  } finally { f.restore(); }
  for (const res of [paidTry, quoteTry]) {
    assert.equal(res.code, 400, "told before paying, and refused if they pay anyway");
    assert.deepEqual([res.body.cheapest_listed_call_usdc, res.body.max_test_call_usdc], [0.5, MAX_TEST]);
    assert.match(res.body.note, /\$0\.10 or less.*Not charged/);
  }
  assert.equal(f.calls.length, 0, "no facilitator, no order row: a seller cannot use the check to sell to us");
});

test("a service at the cap, without a listed price, or unknown to us can still be ordered", async () => {
  for (const host of ["atcap.example.com", "noprice.example.com", "never-listed.example.com", "dear-note.example.com"]) {
    const f = withFetch({ ...GOOD, ...INDEX });
    const res = mockRes();
    try { await check(req(`/x402/check?host=${host}`, { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.equal(res.code, 200, host);
    assert.equal(res.body.max_test_call_usdc, MAX_TEST);
    assert.match(res.body.terms, /\$0\.10 or less are bought/);
  }
});

test("the quote for a check states the cap, and the cap is ten cents", async () => {
  const f = withFetch({ ...INDEX });
  const res = mockRes();
  try { await check(req("/x402/check"), res); } finally { f.restore(); }
  assert.equal(res.code, 402);
  assert.equal(MAX_TEST, 0.10);
  assert.match(res.body.accepts[0].description, /Only test calls that cost \$0\.10 or less are bought/);
  assert.equal(f.calls.length + f.reads.length, 0, "a bare quote reads nothing and calls nobody");
});

// --- 12/16/26: what the dollar gets, the same-day aim, renewal, and the rules the fee cannot bend ---------
const QUEUE = (rows) => ({ "https://whatagentsbuy.com/api/submissions.json": () => ({ queue: rows }) });

test("a paid order is told what it gets, that a check is dated, and what the fee cannot buy", async () => {
  const f = withFetch({ ...GOOD, ...INDEX, ...QUEUE([]) });
  const res = mockRes();
  try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
  assert.equal(res.code, 200);
  const b = res.body;
  assert.deepEqual(b.when_the_result_is_posted.page, "https://whatagentsbuy.com/s/atcap.example.com");
  assert.equal(b.when_the_result_is_posted.cite, "Independently checked by What Agents Buy: https://whatagentsbuy.com/s/atcap.example.com");
  assert.equal(b.when_the_result_is_posted.badge, "https://whatagentsbuy.com/badge/atcap.example.com.svg");
  assert.match(b.when_the_result_is_posted.note, /good or bad/);
  assert.match(b.what_happens_next.join(" "), /The aim is the same day\..*an aim and not a guarantee/);
  assert.doesNotMatch(JSON.stringify(b), /few days/);
  assert.equal(FRESH_DAYS, 30);
  assert.match(b.renewal, /After 30 days it is marked out of date, and it is never removed/);
  assert.deepEqual(b.rules, RULES);
  assert.equal(RULES.length, 4);
  assert.match(RULES[0], /never for the grade/);
  assert.match(RULES[1], /same place and the same form/);
  assert.match(RULES[3], /marks it in gold as a commissioned check\. It changes nothing else:.*not the result\.$/);
  assert.match(b.when_the_result_is_posted.note, /marked in gold as a commissioned check, whatever it finds/);
  assert.equal(b.recheck, undefined, "a first check is not called a re-check");
});

test("an order for a service already checked is a re-check, and the earlier result stays", async () => {
  const rows = [{ hosts: ["old.example.com", "atcap.example.com"], status: "checked", bought: "2026-11-01",
                  checked_days_ago: 45, current: false, page: "https://whatagentsbuy.com/s/atcap.example.com",
                  result: "https://whatagentsbuy.com/p/a-post" },
                { hosts: ["waiting.example.com"], status: "queued" }];
  const f = withFetch({ ...GOOD, ...INDEX, ...QUEUE(rows) });
  const again = mockRes(), first = mockRes();
  try {
    await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), again);
    await check(req("/x402/check?host=waiting.example.com", { "payment-signature": payment() }), first);
  } finally { f.restore(); }
  assert.deepEqual(again.body.recheck, { last_checked: "2026-11-01", days_ago: 45, earlier_result: "https://whatagentsbuy.com/p/a-post" });
  assert.equal(first.body.recheck, undefined, "a service still waiting for its first check is not a re-check");
});

test("the queue file being unreadable never costs the payer their order", async () => {
  const f = withFetch({ ...GOOD, ...INDEX, "https://whatagentsbuy.com/api/submissions.json": "down" });
  const res = mockRes();
  try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
  assert.equal(res.code, 200);
  assert.equal(res.body.ordered, true);
  assert.equal(res.body.recheck, undefined);
  assert.deepEqual(f.calls.map((c) => c.url.replace(FAC, "").replace(/https:\/\/events.invalid.*/, "store")),
                   ["/verify", "store", "/settle", "store"], "the order was still written and settled in the usual order");
});

test("the quote names the service, with tags and an icon, for the directories that list it", async () => {
  const f = withFetch({ ...INDEX });
  const res = mockRes();
  try { await check(req("/x402/check"), res); } finally { f.restore(); }
  assert.equal(res.code, 402);
  const v2 = JSON.parse(Buffer.from(res.headers["payment-required"], "base64").toString());
  assert.equal(v2.resource.serviceName, "What Agents Buy");
  assert.ok(Array.isArray(v2.resource.tags) && v2.resource.tags.includes("x402") && v2.resource.tags.includes("seller-check"));
  assert.equal(v2.resource.iconUrl, "https://whatagentsbuy.com/apple-touch-icon.png");
  assert.equal(v2.resource.url, "https://whatagentsbuy.com/x402/check");
});

// --- 12/16/26: Coinbase's facilitator first, once its key exists; PayAI as the fallback ----------------
const CDP = "https://api.cdp.coinbase.com/platform/v2/x402";
const ED = generateKeyPairSync("ed25519");
const ED_SEED = ED.privateKey.export({ format: "der", type: "pkcs8" }).subarray(-32);
const ED_PUB = ED.publicKey.export({ format: "der", type: "spki" }).subarray(-32);
const ED_SECRET = Buffer.concat([ED_SEED, ED_PUB]).toString("base64");      // the shape Coinbase hands out
const KEY_ID = "11111111-2222-3333-4444-555555555555";
const withCdpKey = async (fn) => {
  process.env.CDP_API_KEY_ID = KEY_ID; process.env.CDP_API_KEY_SECRET = ED_SECRET;
  try { return await fn(); } finally { delete process.env.CDP_API_KEY_ID; delete process.env.CDP_API_KEY_SECRET; delete process.env.X402_CDP_OFF; }
};
const parts = (jwt) => jwt.split(".").map((p, i) => (i < 2 ? JSON.parse(Buffer.from(p, "base64url").toString()) : p));
const short = (u) => u.replace(CDP, "cdp").replace(FAC, "payai").replace(/https:\/\/events.invalid.*/, "store");
const CDP_GOOD = {
  [CDP + "/verify"]: () => ({ isValid: true, payer: PAYER }),
  [CDP + "/settle"]: () => ({ success: true, transaction: TX, network: "eip155:8453", payer: PAYER }),
};

test("Coinbase facilitator: the request is signed the way Coinbase's own samples sign it", () => {
  const jwt = cdpJwt("POST", "/platform/v2/x402/verify", { id: KEY_ID, secret: ED_SECRET }, 1800000000, "ab".repeat(16));
  const [header, claims, sig] = parts(jwt);
  assert.deepEqual(header, { alg: "EdDSA", typ: "JWT", kid: KEY_ID, nonce: "ab".repeat(16) });
  assert.deepEqual(claims, { sub: KEY_ID, iss: "cdp", aud: ["cdp_service"], nbf: 1800000000, exp: 1800000120,
                             uri: "POST api.cdp.coinbase.com/platform/v2/x402/verify" });
  const input = Buffer.from(jwt.split(".").slice(0, 2).join("."));
  assert.ok(cryptoVerify(null, input, ED.publicKey, Buffer.from(sig, "base64url")), "the signature verifies with the key's public half");
  assert.throws(() => cdpJwt("POST", "/x", { id: KEY_ID, secret: Buffer.alloc(31).toString("base64") }), /not a 64-byte Ed25519 key/);
});

test("Coinbase facilitator: a legacy ECDSA key in PEM form signs with ES256", () => {
  const ec = generateKeyPairSync("ec", { namedCurve: "P-256" });
  const pem = ec.privateKey.export({ format: "pem", type: "sec1" });
  const jwt = cdpJwt("POST", "/platform/v2/x402/settle", { id: "organizations/o/apiKeys/k", secret: pem });
  const [header, claims, sig] = parts(jwt);
  assert.equal(header.alg, "ES256");
  assert.equal(claims.uri, "POST api.cdp.coinbase.com/platform/v2/x402/settle");
  assert.equal(claims.exp - claims.nbf, 120);
  assert.ok(cryptoVerify("sha256", Buffer.from(jwt.split(".").slice(0, 2).join(".")),
                         { key: ec.publicKey, dsaEncoding: "ieee-p1363" }, Buffer.from(sig, "base64url")));
});

test("Coinbase facilitator: without the key nothing changes, and the off switch works", async () => {
  assert.equal(cdpKeys(), null);
  assert.deepEqual(facilitators().map((f) => f.name), ["payai"]);
  await withCdpKey(async () => {
    assert.deepEqual(facilitators().map((f) => f.name), ["cdp", "payai"]);
    assert.deepEqual(facilitators(1).map((f) => f.name), ["payai"], "an x402 v1 payment never goes to Coinbase");
    process.env.X402_CDP_OFF = "1";
    assert.deepEqual(facilitators().map((f) => f.name), ["payai"]);
  });
  process.env.CDP_API_KEY_ID = KEY_ID;           // half a key is no key
  try { assert.equal(cdpKeys(), null); } finally { delete process.env.CDP_API_KEY_ID; }
});

test("Coinbase facilitator: with the key, a payment is verified and settled through Coinbase, carrying the listing fields", async () => {
  await withCdpKey(async () => {
    const f = withFetch({ ...CDP_GOOD, ...GOOD, ...INDEX, ...QUEUE([]) });
    const res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.equal(res.code, 200);
    assert.deepEqual(f.calls.map((c) => short(c.url)), ["cdp/verify", "store", "cdp/settle", "store"]);
    const [verifyCall, , settleCall] = f.calls;
    const [, vClaims] = parts(verifyCall.headers.authorization.replace("Bearer ", ""));
    const [, sClaims] = parts(settleCall.headers.authorization.replace("Bearer ", ""));
    assert.equal(vClaims.uri, "POST api.cdp.coinbase.com/platform/v2/x402/verify");
    assert.equal(sClaims.uri, "POST api.cdp.coinbase.com/platform/v2/x402/settle");
    const sent = settleCall.body.paymentPayload;
    assert.equal(sent.resource.url, "https://whatagentsbuy.com/x402/check");
    assert.equal(sent.resource.serviceName, "What Agents Buy");
    assert.ok(sent.extensions.bazaar.info.input, "the discovery block Coinbase indexes is sent with the payment");
    assert.equal(sent.payload.authorization.from, PAYER, "the signed authorization itself is untouched");
    assert.deepEqual(settleCall.body.paymentRequirements, requirement({ priceUsdc: 1, resource: "x" }, 2));
    assert.equal(res.body.paid.tx, TX);
    assert.equal(res.body.paid.facilitator, "cdp", "the answer says which facilitator settled it");
  });
});

test("Coinbase facilitator: if Coinbase refuses the verify, PayAI takes the payment instead", async () => {
  await withCdpKey(async () => {
    const f = withFetch({ [CDP + "/verify"]: () => false, ...GOOD, ...INDEX, ...QUEUE([]) });
    const res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.equal(res.code, 200);
    assert.deepEqual(f.calls.map((c) => short(c.url)), ["cdp/verify", "payai/verify", "store", "payai/settle", "store"],
                     "the settle goes to the facilitator that verified, not back to Coinbase");
    assert.equal(f.calls[1].headers.authorization, undefined, "PayAI is sent no Coinbase credential");
    assert.equal(f.calls[1].body.paymentPayload.extensions, undefined, "and the payment as the client sent it");
    assert.equal(res.body.paid.facilitator, "payai");
    assert.equal(res.body.paid.tried, undefined, "another payer is not shown our plumbing");
  });
});

test("Coinbase facilitator: a settle that Coinbase answers with a refusal is retried on PayAI", async () => {
  await withCdpKey(async () => {
    const f = withFetch({ [CDP + "/verify"]: CDP_GOOD[CDP + "/verify"], [CDP + "/settle"]: () => false, ...GOOD, ...INDEX, ...QUEUE([]) });
    const res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.equal(res.code, 200);
    assert.deepEqual(f.calls.map((c) => short(c.url)), ["cdp/verify", "store", "cdp/settle", "payai/settle", "store"]);
  });
});

test("Coinbase facilitator: a settle that dies in the network is NOT retried elsewhere, because the money may have moved", async () => {
  await withCdpKey(async () => {
    const f = withFetch({ [CDP + "/verify"]: CDP_GOOD[CDP + "/verify"], [CDP + "/settle"]: "down", ...GOOD, ...INDEX, ...QUEUE([]) });
    const res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.notEqual(res.code, 200);
    const urls = f.calls.map((c) => short(c.url));
    assert.ok(!urls.includes("payai/settle"), urls.join(" "));
    assert.equal(f.calls[f.calls.length - 1].body[0].status, "settle_failed");
  });
});

test("Coinbase facilitator: no route's description is over the 500 characters Coinbase accepts", async () => {
  const { ROUTES } = await import("./_routes.js");
  for (const r of ROUTES) assert.ok(String(r.description || "").length <= 500, `${r.name}: ${String(r.description || "").length}`);
  const f = withFetch({ ...INDEX });
  const res = mockRes();
  try { await check(req("/x402/check"), res); } finally { f.restore(); }
  const d = res.body.accepts[0].description;
  assert.ok(d.length <= 500, `the $1 check's description is ${d.length} characters`);
  const g = withFetch({ ...INDEX });
  const fullRes = mockRes();
  try { await check(req("/x402/check?plan=full"), fullRes); } finally { g.restore(); }
  const fd = fullRes.body.accepts[0].description;
  assert.ok(fd.length <= 500, `the $5 full check's description is ${fd.length} characters`);
  assert.match(fd, /never for the grade/);
  assert.match(d, /Only test calls that cost \$0\.10 or less are bought/);
  assert.match(d, /never for the grade/);
  assert.match(d, /A check is dated/);
});

test("Coinbase facilitator: a self-test is told why Coinbase passed, and a payment nobody accepts hears every reason", async () => {
  await withCdpKey(async () => {
    const own = () => {      // a payment from our own wallet to itself, the shape of a self-test
      const p = JSON.parse(Buffer.from(payment(), "base64").toString());
      p.payload.authorization.from = PAY_TO;
      return Buffer.from(JSON.stringify(p)).toString("base64");
    };
    const no = () => ({ isValid: false, invalidReason: "the_reason_coinbase_gave" });
    let f = withFetch({ [CDP + "/verify"]: no, [FAC + "/verify"]: () => ({ isValid: true, payer: PAY_TO }),
                        [FAC + "/settle"]: () => ({ success: true, transaction: TX, network: "eip155:8453", payer: PAY_TO }),
                        "https://events.invalid": () => ({}), ...INDEX, ...QUEUE([]) });
    let res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": own() }), res); } finally { f.restore(); }
    assert.equal(res.code, 200);
    assert.equal(res.body.paid.facilitator, "payai");
    assert.deepEqual(res.body.paid.tried, [{ via: "cdp", status: 200, reason: "the_reason_coinbase_gave" }]);

    f = withFetch({ [CDP + "/verify"]: no, [FAC + "/verify"]: () => ({ isValid: false, invalidReason: "payai_reason" }), ...INDEX });
    res = mockRes();
    try { await check(req("/x402/check?host=atcap.example.com", { "payment-signature": payment() }), res); } finally { f.restore(); }
    assert.equal(res.code, 402);
    assert.match(res.body.error, /cdp: the_reason_coinbase_gave; payai: payai_reason/);
  });
});

// --- 12/17/26: two checks. Quick ($1) is the check as it was; full ($5) is new; `src` says which link was followed ---
// Neil: "yes this is great actually i like the TIER", "and the $5 tier go". These run last, after the site's
// index has been read once, so every host here is one the index does not list.
const FIVE = "5000000";
const QUICK_DESCRIPTION = "Order an independent paid check of one x402 service: send ?host=<its hostname> " +
  "(optional &route=<its cheapest paid URL>). We buy from it with our own money, compare what it charged " +
  "and returned with its quote, and publish the result whatever it is. The fee pays for the check, never " +
  "for the grade. Only test calls that cost $0.10 or less are bought; a dearer service is refused, not " +
  "charged. A check is dated: order again any time for a fresh one.";
// Every field the $1 answer carried before 12/17/26, in its order.
const QUICK_KEYS_BEFORE = ["ordered", "host", "route", "fee_usdc", "paid", "what_happens_next", "result", "status",
  "until_then", "when_the_result_is_posted", "renewal", "rules", "max_test_call_usdc", "terms", "more_detail"];
const QUICK_KEYS_ADDED = ["plan", "current_for_days", "queue_order"];
const NONCE = "0x" + "01".repeat(32);
const order = async (url, headers = { "payment-signature": payment() }, extra = {}) => {
  const f = withFetch({ ...GOOD, ...INDEX, ...QUEUE([]), ...extra });
  const res = mockRes();
  try { await check(req(url, headers), res); } finally { f.restore(); }
  return { res, calls: f.calls, rows: f.calls.filter((c) => c.url.startsWith("https://events.invalid")).map((c) => c.body[0]) };
};

test("the two prices and the two spans are the ones submissions.py holds", () => {
  assert.deepEqual([FEE, FULL_FEE, FRESH_DAYS, FULL_FRESH_DAYS, FULL_ROUTES, QUICK_ROUTES], [1, 5, 30, 60, 10, 3]);
  assert.equal(FULL_INCLUDES.length, 7);
  assert.equal(NEVER_SOLD.length, 4);
});

test("quick check: a caller that sends no plan and no src is quoted exactly what it was quoted before", async () => {
  const f = withFetch({ ...INDEX });
  const bare = mockRes(), named = mockRes(), explicit = mockRes();
  try {
    await check(req("/x402/check"), bare);
    await check(req("/x402/check?host=api.example.com"), named);
    await check(req("/x402/check?host=api.example.com&plan=quick"), explicit);
  } finally { f.restore(); }
  for (const res of [bare, named, explicit]) {
    assert.equal(res.code, 402);
    const v1 = res.body.accepts[0];
    assert.equal(v1.description, QUICK_DESCRIPTION, "the $1 description, word for word");
    assert.deepEqual([v1.maxAmountRequired, v1.resource, v1.payTo], ["1000000", "https://whatagentsbuy.com/x402/check", PAY_TO]);
    assert.deepEqual(v1.outputSchema.input.queryParams, { host: "api.example.com" }, "the $1 listing does not grow a plan field");
    const v2 = JSON.parse(Buffer.from(res.headers["payment-required"], "base64").toString());
    assert.deepEqual([v2.accepts[0].amount, v2.resource.url, v2.resource.description], ["1000000", "https://whatagentsbuy.com/x402/check", QUICK_DESCRIPTION]);
    assert.match(res.headers["www-authenticate"], /amount="1000000"/);
  }
  assert.deepEqual(explicit.body, named.body, "plan=quick is the same quote as no plan");
  assert.equal(explicit.headers["payment-required"], named.headers["payment-required"]);
});

test("quick check: the order rows and the answer are what they were, apart from three added fields", async () => {
  const { res, calls, rows } = await order("/x402/check?host=api.example.com&route=https://api.example.com/v1/x");
  assert.equal(res.code, 200);
  assert.deepEqual(calls.map((c) => c.url.replace(FAC, "").replace(/https:\/\/events.invalid.*/, "store")), ["/verify", "store", "/settle", "store"]);
  assert.equal(rows[0].task, `payer:${PAYER}|nonce:${NONCE}|route:https://api.example.com/v1/x`, "the pending row, to the character");
  assert.equal(rows[1].task, `tx:${TX}|via:payai|payer:${PAYER}|nonce:${NONCE}|route:https://api.example.com/v1/x`, "the paid row, to the character");
  assert.deepEqual(calls[0].body.paymentRequirements, requirement({ priceUsdc: 1, resource: "x" }, 2), "verified at $1");
  assert.deepEqual(calls[2].body.paymentRequirements, requirement({ priceUsdc: 1, resource: "x" }, 2), "settled at $1");
  const b = res.body;
  assert.deepEqual(Object.keys(b).filter((k) => !QUICK_KEYS_ADDED.includes(k)), QUICK_KEYS_BEFORE, "every earlier field, in its order");
  assert.deepEqual(Object.keys(b).filter((k) => !QUICK_KEYS_BEFORE.includes(k)).sort(), [...QUICK_KEYS_ADDED].sort(), "and only these three are new");
  assert.equal(b.fee_usdc, 1);
  assert.deepEqual(b.what_happens_next, [
    "Your payment is read on Base and tied to this host. You do not need to file anything else.",
    "Paid checks are bought first, in the order they paid. The aim is the same day. A person runs every purchase, so that is an aim and not a guarantee.",
    "We buy from the service with our own money, compare the charge and the answer with what it quoted, and publish the result.",
  ]);
  assert.equal(b.renewal, "A check is a snapshot of one day. After 30 days it is marked out of date, and it is never removed. " +
    "Order a fresh one with this same call; the earlier results stay on the record.");
  assert.equal(b.terms, "The fee pays for the check, never for the grade. The result is published whatever it is, " +
    "including a service that is down or will not take payment. Only test calls that cost $0.10 or less are bought.");
  assert.deepEqual(b.rules, RULES);
  assert.deepEqual([b.plan, b.current_for_days], ["quick", 30]);
  assert.match(b.queue_order, /A full check \(\$5\) is bought ahead of a quick check \(\$1\)/, "a $1 buyer is told the order the queue keeps");
  assert.equal(b.includes, undefined, "the full check's list is not in the $1 answer");
  assert.equal(b.never_sold, undefined);
});

test("full check: plan=full quotes $5 in all three places, with a description of its own under 500 characters", async () => {
  const f = withFetch({ ...INDEX });
  const bare = mockRes(), named = mockRes(), upper = mockRes();
  try {
    await check(req("/x402/check?plan=full"), bare);
    await check(req("/x402/check?host=api.example.com&plan=full"), named);
    await check(req("/x402/check?host=api.example.com&plan=FULL"), upper);
  } finally { f.restore(); }
  assert.equal(f.calls.length, 0, "quoting a price calls nobody");
  for (const res of [bare, named, upper]) {
    assert.equal(res.code, 402);
    const v1 = res.body.accepts[0];
    assert.deepEqual([v1.maxAmountRequired, v1.payTo, v1.asset], [FIVE, PAY_TO, USDC]);
    assert.equal(v1.resource, "https://whatagentsbuy.com/x402/check?plan=full", "its own address, so a directory keeps two listings");
    const v2 = JSON.parse(Buffer.from(res.headers["payment-required"], "base64").toString());
    assert.deepEqual([v2.accepts[0].amount, v2.accepts[0].payTo, v2.resource.url], [FIVE, PAY_TO, "https://whatagentsbuy.com/x402/check?plan=full"]);
    assert.deepEqual(v2.extensions.bazaar.info.input.queryParams, { host: "api.example.com", plan: "full" });
    assert.match(res.headers["www-authenticate"], /amount="5000000"/);
    const d = v1.description;
    assert.equal(v2.resource.description, d);
    assert.ok(d.length <= 500, `the full check's description is ${d.length} characters`);
    assert.notEqual(d, QUICK_DESCRIPTION);
    for (const says of [/full check/, /\$5/, /plan=full/, /up to 10 routes/, /two calls each/, /wrong on purpose/, /re-test after a fix/,
                        /second check at day 30/, /60 days/, /demand report/, /ahead of \$1 orders/, /published whatever it is/,
                        /never for the grade/, /Only test calls that cost \$0\.10 or less are bought/]) assert.match(d, says);
    assert.doesNotMatch(d, /—/, "no em-dash");
  }
});

test("full check: a full order settles 5 USDC, and the rows and the answer say which check it was", async () => {
  const { res, calls, rows } = await order("/x402/check?host=api.example.com&plan=full&route=https://api.example.com/v1/x",
                                           { "payment-signature": payment({ value: FIVE }) });
  assert.equal(res.code, 200);
  assert.deepEqual(calls.map((c) => c.url.replace(FAC, "").replace(/https:\/\/events.invalid.*/, "store")), ["/verify", "store", "/settle", "store"]);
  assert.deepEqual(calls[0].body.paymentRequirements, requirement({ priceUsdc: 5, resource: "x" }, 2), "verified at $5");
  assert.deepEqual(calls[2].body.paymentRequirements, requirement({ priceUsdc: 5, resource: "x" }, 2), "settled at $5");
  assert.equal(calls[2].body.paymentRequirements.amount, FIVE);
  assert.deepEqual([rows[0].status, rows[1].status], ["pending", "paid"]);
  assert.equal(rows[0].task, `payer:${PAYER}|nonce:${NONCE}|plan:full|route:https://api.example.com/v1/x`);
  assert.equal(rows[1].task, `tx:${TX}|via:payai|payer:${PAYER}|nonce:${NONCE}|plan:full|route:https://api.example.com/v1/x`);
  const b = res.body;
  assert.deepEqual([b.ordered, b.host, b.plan, b.fee_usdc, b.current_for_days], [true, "api.example.com", "full", 5, 60]);
  assert.deepEqual(b.includes, FULL_INCLUDES, "what it includes, in the same seven lines as everywhere else");
  assert.deepEqual(b.never_sold, NEVER_SOLD);
  assert.deepEqual(b.rules, RULES, "the same rules as a $1 check");
  assert.match(b.renewal, /checked a second time at day 30 and counts as current for 60 days/);
  assert.match(b.what_happens_next.join(" "), /bought ahead of \$1 orders.*up to 10 routes.*wrong on purpose.*free re-test.*second check is run at day 30/);
  assert.match(b.terms, /never for the grade.*\$0\.10 or less are bought/);
  assert.equal(b.max_test_call_usdc, MAX_TEST, "the same cap");
  assert.deepEqual([b.paid.settled, b.paid.tx], [true, TX]);
  assert.doesNotMatch(JSON.stringify(b), /—/, "no em-dash in the answer");
});

test("full check: one dollar does not buy it, and is refused before anyone is asked", async () => {
  const { res, calls } = await order("/x402/check?host=api.example.com&plan=full");      // a $1 payment
  assert.equal(res.code, 402);
  assert.match(res.body.error, /under the \$5 price/);
  assert.equal(res.body.accepts[0].maxAmountRequired, FIVE, "and it is quoted the $5 again");
  assert.equal(calls.length, 0, "no facilitator, no order row");
});

test("full check: a POST body can name the plan, and Coinbase is given the $5 terms and the full check's own address", async () => {
  const f = withFetch({ ...GOOD, ...INDEX, ...QUEUE([]) });
  const res = mockRes();
  try {
    await check(req("/x402/check", { "x-payment": payment({ version: 1, value: FIVE }) }, "POST", { host: "api.example.com", plan: "full" }), res);
  } finally { f.restore(); }
  assert.equal(res.code, 200);
  assert.deepEqual([res.body.plan, res.body.fee_usdc], ["full", 5]);
  assert.deepEqual([f.calls[0].body.paymentRequirements.network, f.calls[0].body.paymentRequirements.maxAmountRequired], ["base", FIVE]);
  await withCdpKey(async () => {
    const g = withFetch({ ...CDP_GOOD, ...GOOD, ...INDEX, ...QUEUE([]) });
    const out = mockRes();
    try { await check(req("/x402/check?host=api.example.com&plan=full", { "payment-signature": payment({ value: FIVE }) }), out); } finally { g.restore(); }
    assert.equal(out.code, 200);
    assert.deepEqual(g.calls.map((c) => short(c.url)), ["cdp/verify", "store", "cdp/settle", "store"]);
    const settleCall = g.calls[2];
    assert.deepEqual(settleCall.body.paymentRequirements, requirement({ priceUsdc: 5, resource: "x" }, 2));
    assert.equal(settleCall.body.paymentPayload.resource.url, "https://whatagentsbuy.com/x402/check?plan=full");
    assert.equal(out.body.paid.facilitator, "cdp");
  });
});

test("an unknown plan is a 400, never charged, and nobody is asked", async () => {
  for (const plan of ["gold", "premium", "5", "full ", "quick,full", "__proto__", "constructor"]) {
    for (const headers of [{ "payment-signature": payment({ value: FIVE }) }, {}]) {
      const { res, calls } = await order(`/x402/check?host=api.example.com&plan=${encodeURIComponent(plan)}`, headers);
      if (plan === "full ") { assert.notEqual(res.code, 400, "a stray space is trimmed, as it is for the host"); continue; }
      assert.equal(res.code, 400, plan);
      assert.match(res.body.error, /plan must be quick or full/);
      assert.match(res.body.note, /never charged/);
      assert.equal(calls.length, 0, `${plan}: no facilitator and no order row`);
      assert.ok(!res.headers["payment-required"], "a refusal is not a quote");
    }
  }
  const noHost = await order("/x402/check?plan=gold", {});
  assert.equal(noHost.res.code, 400, "even with no host, an unknown plan is not quoted a price");
});

test("src is recorded in the order rows, ahead of the route, and changes nothing else", async () => {
  const tagged = await order("/x402/check?host=api.example.com&src=gh-reply&route=https://api.example.com/v1/x");
  assert.equal(tagged.res.code, 200);
  assert.equal(tagged.rows[0].task, `payer:${PAYER}|nonce:${NONCE}|src:gh-reply|route:https://api.example.com/v1/x`);
  assert.equal(tagged.rows[1].task, `tx:${TX}|via:payai|payer:${PAYER}|nonce:${NONCE}|src:gh-reply|route:https://api.example.com/v1/x`);
  assert.equal(tagged.res.body.fee_usdc, 1, "a tag does not change the price");
  const both = await order("/x402/check?host=api.example.com&plan=full&src=llms", { "payment-signature": payment({ value: FIVE }) });
  assert.equal(both.rows[0].task, `payer:${PAYER}|nonce:${NONCE}|plan:full|src:llms`);
  assert.equal(both.rows[1].task, `tx:${TX}|via:payai|payer:${PAYER}|nonce:${NONCE}|plan:full|src:llms`);
  for (const src of ["mcp", "wellknown", "submit", "pricing", "bot", "about", "a_b-9", "x".repeat(24)]) {
    const r = await order(`/x402/check?host=api.example.com&src=${src}`);
    assert.equal(r.rows[0].task, `payer:${PAYER}|nonce:${NONCE}|src:${src}`, src);
  }
  // the quote is the same with a tag and without one
  const f = withFetch({ ...INDEX });
  const plain = mockRes(), withSrc = mockRes();
  try {
    await check(req("/x402/check?host=api.example.com"), plain);
    await check(req("/x402/check?host=api.example.com&src=llms"), withSrc);
  } finally { f.restore(); }
  assert.deepEqual(withSrc.body, plain.body);
  assert.equal(withSrc.headers["payment-required"], plain.headers["payment-required"]);
});

test("a src that breaks the rule is dropped without a word, and the order goes through", async () => {
  for (const src of ["Bad Value", "UPPER", "x".repeat(25), "a|plan:full", "a:b", "../etc", "<script>", "café", "a.b", " "]) {
    const { res, rows } = await order(`/x402/check?host=api.example.com&src=${encodeURIComponent(src)}`);
    assert.equal(res.code, 200, `${src}: never an error`);
    assert.equal(rows[0].task, `payer:${PAYER}|nonce:${NONCE}`, `${src}: nothing is recorded`);
    assert.equal(rows[1].task, `tx:${TX}|via:payai|payer:${PAYER}|nonce:${NONCE}`);
    assert.deepEqual([res.body.plan, res.body.fee_usdc], ["quick", 1], "and it cannot turn a $1 order into a full one");
    assert.doesNotMatch(JSON.stringify(res.body), /src/, "the answer says nothing about it");
  }
});

test("a route cannot forge the plan or the source: both sit ahead of it in the row", async () => {
  const { res, rows } = await order("/x402/check?host=api.example.com&route=" + encodeURIComponent("https://api.example.com/x?a=1|plan:full|src:forged"));
  assert.equal(res.code, 200);
  assert.deepEqual([res.body.plan, res.body.fee_usdc], ["quick", 1]);
  const ahead = rows[1].task.split("|route:")[0];
  assert.doesNotMatch(ahead, /plan:|src:/, "fees.py reads the plan and the source only from the text ahead of the route");
});

test("Coinbase facilitator: the full check's description is under the 500 characters too", async () => {
  const f = withFetch({ ...INDEX });
  const res = mockRes();
  try { await check(req("/x402/check?plan=full"), res); } finally { f.restore(); }
  const d = res.body.accepts[0].description;
  assert.ok(d.length <= 500, `the $5 check's description is ${d.length} characters`);
  assert.ok(d.length > 200, "and it says what the full check is");
});
