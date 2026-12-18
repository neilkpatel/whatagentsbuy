// Tests for the paid route table (api/_routes.js) and the one handler that serves it
// (api/x402/_paid.js). Node's built-in runner, no dependencies, and NO network: global fetch is
// replaced in every test, an unplanned URL fails the test, and no money can move.
//
// One fixture set for the whole file, on purpose: siteJson() caches each published file for five
// minutes, so two tests that disagreed about a file would read each other's data.

process.env.WAB_EVENTS_URL = "https://events.invalid/rest/v1/wab_events";
process.env.WAB_EVENTS_KEY = "test-key";
process.env.WAB_EVENTS_OFF = "1";            // the MCP module's own telemetry; storeEvent ignores it
delete process.env.X402_SETTLE_OFF;
delete process.env.X402_FACILITATOR;

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import handler, { WORK, routeName, readParams, optsFor, menu } from "./x402/_paid.js";
import { ROUTES, BY_NAME, exampleUrl, exampleParams, requiredParams } from "./_routes.js";
import { PAY_TO, USDC } from "./_x402.js";

const FAC = "https://facilitator.payai.network";
const SITE = "https://whatagentsbuy.com";
const TX = "0x" + "cd".repeat(32);
const PAYER = "0x00000000000000000000000000000000000000bb";
const NEW = ROUTES.filter((r) => !r.own_file);
const atomic = (usd) => String(Math.round(usd * 1e6));

function mockRes() {
  const r = { code: 0, headers: {}, body: undefined };
  r.setHeader = (k, v) => { r.headers[k.toLowerCase()] = v; };
  r.status = (c) => { r.code = c; return r; };
  r.json = (b) => { r.body = b; return r; };
  r.end = () => r;
  return r;
}
function payment(value, { to = PAY_TO } = {}) {
  const payload = { signature: "0xsig", authorization: {
    from: PAYER, to, value, validAfter: "0", validBefore: "9999999999", nonce: "0x" + "02".repeat(32) } };
  return Buffer.from(JSON.stringify({ x402Version: 2,
    accepted: { scheme: "exact", network: "eip155:8453", amount: value, asset: USDC, payTo: to }, payload })).toString("base64");
}
function withFetch(plan) {
  const calls = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push({ url: String(url), body });
    for (const [prefix, fn] of Object.entries(plan)) {
      if (String(url).startsWith(prefix)) {
        if (fn === "down") throw new Error("connect ECONNREFUSED");
        const out = fn(body);
        return { ok: out !== false, status: out === false ? 500 : 200, json: async () => out, text: async () => JSON.stringify(out) };
      }
    }
    throw new Error("test tried to reach an unplanned URL: " + url);
  };
  return { calls, restore: () => { globalThis.fetch = real; } };
}
const PAYS = {
  [FAC + "/verify"]: () => ({ isValid: true, payer: PAYER }),
  [FAC + "/settle"]: () => ({ success: true, transaction: TX, network: "eip155:8453", payer: PAYER }),
  "https://events.invalid": () => ({}),
};

// ---- the published files, as small as they can be and still exercise every route
const seller = (host, light, confidence, extra = {}) => ({ host, light, confidence, score: light === "green" ? 100 : 55,
  confidence_basis: "fixture", reasons: [], settled_payments: 0, receipts: 0, delivered: 0, accurate: 0, disputes: 0,
  history: null, page: false, ...extra });
const DATA = {
  "/api/preflight.json": { generated: "2026-12-14T00:00:00Z", counts: { green: 2, yellow: 1, red: 1, gray: 1 }, sellers: {
    "good.example.com": seller("good.example.com", "green", "verified", { settled_payments: 2, receipts: 1, accurate: 1, page: true,
      history: { last_paid: "2026-12-04" },
      reasons: [{ level: "good", text: "Paid twice." }, { level: "info", text: "One wallet supplies most of its revenue." }] }),
    "cheap.example.com": seller("cheap.example.com", "green", "checked"),
    "hold.example.com": seller("hold.example.com", "yellow", "checked", { reasons: [{ level: "warn", text: "Its live quote differs from its listing." }] }),
    "bad.example.com": seller("bad.example.com", "red", "checked", { reasons: [
      { level: "red", text: "Phantom paywall: a priced 402 for routes that cannot exist." }, { level: "good", text: "It answers quickly." }] }),
    "listed.example.com": seller("listed.example.com", "gray", "unproven", { score: null }),
  } },
  "/api/ratings.json": { ratings: [
    { service: "good.example.com", grade: "B", graded_on: "data accuracy", verdict: "Honest", quoted: "$0.01", charged: "$0.01", delivered: true, date: "2026-12-04", title: "t", url: SITE + "/p/x" },
    { service: "good.example.com", grade: "A", graded_on: "price honesty", verdict: "Honest", quoted: "$0.01", charged: "$0.01", delivered: true, date: "2026-12-04", title: "t", url: SITE + "/p/x" }] },
  "/api/leaderboard.json": { as_of: "2026-12-14", window: "24h", total_usdc: 100, total_settlements: 50, tape_from: "2026-08-04", tape_to: "2026-12-14",
    scope: { chains: ["base"] }, rows: [
      { rank: 1, host: "good.example.com", service: "Good", usdc_received: 40, settlements: 30, paying_wallets: 12, repeat_buyers: 4,
        top_buyer_share: 0.2, avg_ticket: 1.33, demand: "broad", organic_demand_score: 80, organic_demand_parts: { breadth: 30, dispersion: 30, repeat: 20 }, grades: ["A"] }] },
  "/api/organic.json": { windows: { "30d": { ranking: [
    { demand_rank: 1, money_rank: 2, rank_gap: 1, host: "good.example.com", service: "Good", organic_demand_score: 80,
      organic_demand_parts: { breadth: 30, dispersion: 30, repeat: 20 }, usdc_received: 900, paying_wallets: 60, repeat_buyers: 20,
      top_buyer_share: 0.2, inflated: false, demand_measured_on: "base", note: null }] } } },
  "/api/probe.json": { origins: [{ host: "good.example.com", answered: true, reliability: 100, endpoints_checked: 2, returns_402_unpaid: 2,
    price_matches_listing: true, payto_matches_listing: true, phantom_paywall: false, median_ms: 120, free_tier: false }] },
  "/api/delivery.json": { endpoints: [{ host: "good.example.com", url: "https://good.example.com/a", status: "delivered", conforms: true,
    promised: ["price"], missing: [], observed_schema: { price: "number" }, latency_ms: 200 }] },
  "/api/receipts.json": { generated: "2026-12-14T00:00:00Z", verify: { how: "python3 receipts.py --verify <receipt_id>" }, receipts: [
    { receipt_id: "wab_fixture1", kind: "accuracy", ts: "2026-12-04", seller: { host: "good.example.com", url: "https://good.example.com/a" },
      promise: { price_usdc: "0.01" }, payment: { charged_usdc: "0.01", paid: true, free: false, chain: "base", tx: "0x" + "11".repeat(32) },
      verdict: { status: "accurate", why: "within tolerance", reverified: false }, truth: { source: "exchange median", deviation: "1 bps", tolerance: "100 bps" },
      delivery: { missing: [], observed_schema: { secret_goods: "string" } }, checks: { integrity: true }, verify: { cmd: "python3 receipts.py --verify wab_fixture1" } }] },
  "/api/categories.json": { generated: "x", measured_at: "2026-08-17", categories: { "crypto-price": { metric: "BTC/USD spot price",
    source: "Coinbase/Kraken median", reference: 60000, unit: "bps", sellers: [
      { host: "good.example.com", value: 60001, deviation: 0.2, price_usdc: 0.01, verdict: "accurate", measured_at: "2026-08-17" },
      { host: "hold.example.com", value: 61000, deviation: 166, price_usdc: 0.001, verdict: "off", measured_at: "2026-08-16" }] } } },
  "/api/field-notes.json": { notes: [
    { trap: "A price that changes after you pay", what_happens: "good.example.com once did this", what_to_do: "read the live 402", evidence: "e", url: SITE + "/notes/a" },
    { trap: "A wrong method that is still charged", what_happens: "w", what_to_do: "use the schema", evidence: "e", url: SITE + "/notes/b" }] },
  "/api/submissions.json": { queue: [{ hosts: ["good.example.com"], status: "checked", submitted: "2026-12-01", bought: "2026-12-04",
    result: SITE + "/p/x", thread: "https://github.com/neilkpatel/whatagentsbuy/issues/1" }] },
  "/api/search-index.json": { items: [
    { t: "host", label: "good.example.com", price: 0.01, rel: 100, n: 4, desc: "BTC price", status: "graded" },
    { t: "host", label: "cheap.example.com", price: 0.0001, rel: 90, n: 1, desc: "BTC price, cheaper", status: "listed" },
    { t: "host", label: "bad.example.com", price: 0.00001, rel: 40, n: 1, desc: "BTC price, cheapest", status: "listed" }] },
  "/api/catalog.json": { generated: "x", endpoints: [
    { host: "good.example.com", url: "https://good.example.com/a", description: "btc price bitcoin spot", price_usdc: 0.01, reliability: 100 }] },
  "/api/dashboard": { generated: "2026-12-14T00:00:00Z", hero: { vol24: 15000, tx24: 200000, daily7: [] }, circ: {}, baseSeq: {} },
};
const SITE_DATA = Object.fromEntries(Object.entries(DATA).map(([p, v]) => [SITE + p, () => v]));
const ALL = { ...PAYS, ...SITE_DATA };
const req = (url, pay, method = "GET") => ({ url, method, headers: pay ? { "payment-signature": pay } : {} });
const settles = (f) => f.calls.filter((c) => c.url.endsWith("/settle")).length;
const verifies = (f) => f.calls.filter((c) => c.url.endsWith("/verify")).length;
async function run(url, { pay, plan = ALL, method } = {}) {
  const f = withFetch(plan); const res = mockRes();
  try { await handler(req(url, pay, method), res); } finally { f.restore(); }
  return { res, f };
}
const paidFor = (name) => payment(atomic(BY_NAME[name].price));

// This one runs FIRST: nothing is cached yet, so the site really is unreachable to the handler.
test("when our own data cannot be read, the buyer gets a 502 and keeps the money", async () => {
  const { res, f } = await run("/x402/receipts?host=good.example.com", { pay: paidFor("receipts"), plan: { ...PAYS, [SITE]: "down" } });
  assert.equal(res.code, 502);
  assert.match(res.body.note, /Not charged/);
  assert.equal(verifies(f), 1);
  assert.equal(settles(f), 0, "no answer, no settlement");
});

test("the route table is strict JSON between its markers, and every route is complete", () => {
  const src = readFileSync(new URL("./_routes.js", import.meta.url), "utf8");
  const block = src.split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0];
  assert.deepEqual(JSON.parse(block), ROUTES, "build.py reads this block with a JSON parser");
  assert.equal(new Set(ROUTES.map((r) => r.name)).size, ROUTES.length, "names are unique");
  for (const r of ROUTES) {
    assert.match(r.name, /^[a-z]+$/, r.name);
    // Neil, 12/16/26: "the minimum should be 1 cent IMO ... we have to reflect quality".
    assert.ok(r.price >= 0.01 && r.price <= 1, `${r.name}: a price between a cent and a dollar`);
    assert.ok(r.title && r.description.length > 40, `${r.name}: says what the buyer gets`);
    assert.ok(!/[—–]/.test(r.title + r.description), `${r.name}: no dashes in copy`);
    assert.match(r.free, /^\//, `${r.name}: names the free bulk file`);
    for (const k of requiredParams(r)) assert.ok(k in exampleParams(r), `${r.name}: required param ${k} needs a working example`);
    if (!r.own_file) assert.equal(typeof WORK[r.name], "function", `${r.name}: has a worker`);
    if (r.bare) assert.equal(requiredParams(r).length, 0, `${r.name}: a bare route needs nothing`);
  }
  assert.deepEqual(Object.keys(WORK).sort(), NEW.map((r) => r.name).sort(), "no worker without a table row");
});

test("the route name is read from the platform's query or from the path", () => {
  assert.equal(routeName({ url: "/api/x402/find?task=x", query: { fn: "find" } }), "find");
  assert.equal(routeName({ url: "/x402/Top?by=revenue" }), "top");
  assert.equal(routeName({ url: "/api/x402/file/" }), "file");
});

test("every route quotes its own price, in both versions, with an example a catalog can send", async () => {
  for (const r of NEW) {
    const { res, f } = await run(`/x402/${r.name}`);            // bare GET, no payment
    assert.equal(res.code, 402, r.name);
    assert.equal(f.calls.length, 0, `${r.name}: quoting a price calls nobody`);
    const v1 = res.body.accepts[0];
    assert.deepEqual([v1.network, v1.maxAmountRequired, v1.payTo, v1.asset], ["base", atomic(r.price), PAY_TO, USDC], r.name);
    assert.equal(v1.resource, `${SITE}/x402/${r.name}`);
    const v2 = JSON.parse(Buffer.from(res.headers["payment-required"], "base64").toString());
    assert.deepEqual([v2.x402Version, v2.accepts[0].amount, v2.resource.url], [2, atomic(r.price), `${SITE}/x402/${r.name}`], r.name);
    assert.deepEqual(v2.extensions.bazaar.info.input.queryParams, exampleParams(r), r.name);
    assert.equal(res.body.terms.freeAlternative, SITE + r.free, `${r.name}: the 402 names the free file`);
    assert.match(res.headers["www-authenticate"], new RegExp(`amount="${atomic(r.price)}"`));
  }
});

test("a bad request is a 400 and never reaches the facilitator, even with a good payment", async () => {
  const many = Array.from({ length: 26 }, (_, i) => `h${i}.example.com`).join(",");
  for (const [name, q, field] of [["file", "host=not a host", "host"], ["file", "host=localhost", "host"],
    ["compare", "hosts=good.example.com", "hosts"], ["bulk", `hosts=${many}`, "hosts"], ["find", "task=btc&limit=abc", "limit"],
    ["find", "task=btc&limit=99", "limit"], ["find", "task=btc&max_price_usdc=oops", "max_price_usdc"],
    ["find", "task=btc&allowed_verdicts=MAYBE", "allowed_verdicts"], ["top", "by=bananas", "by"],
    ["flagged", "level=nope", "level"], ["receipts", "", "host"], ["traps", "query=" + "x".repeat(81), "query"]]) {
    const { res, f } = await run(`/x402/${name}?${q}`, { pay: paidFor(name) });
    assert.equal(res.code, 400, `${name}?${q.slice(0, 40)}`);
    assert.equal(res.body.field, field, `${name}?${q.slice(0, 40)}`);
    assert.equal(f.calls.length, 0, `${name}: refused before anyone was called`);
  }
});

test("a question we cannot answer is not charged", async () => {
  for (const [url, code] of [["/x402/file?host=nobody.example.com", 404], ["/x402/file?host=listed.example.com", 404],
    ["/x402/preflight?url=listed.example.com", 404], ["/x402/preflight?url=nobody.example.com", 404],
    ["/x402/receipts?host=hold.example.com", 404], ["/x402/bulk?hosts=nobody.example.com,listed.example.com", 404],
    ["/x402/compare?hosts=good.example.com,nobody.example.com", 404], ["/x402/find?task=zzzzqqqq", 404],
    ["/x402/traps?query=zzzzqqqq", 404], ["/x402/accuracy?category=nope", 400]]) {
    const name = url.split("/x402/")[1].split("?")[0];
    const { res, f } = await run(url, { pay: paidFor(name) });
    assert.equal(res.code, code, url);
    assert.match(res.body.note, /Not charged/, url);
    assert.equal(settles(f), 0, `${url}: nothing settled`);
  }
});

test("every route answers its own example, and settles only after the answer is built", async () => {
  const sample = { preflight: "url=good.example.com", find: "task=btc+price", top: "by=real_demand", market: "", traps: "query=price",
    accuracy: "category=crypto-price", receipts: "host=good.example.com", flagged: "", bulk: "hosts=good.example.com,nobody.example.com",
    compare: "hosts=good.example.com,cheap.example.com", file: "host=good.example.com" };
  assert.deepEqual(Object.keys(sample).sort(), NEW.map((r) => r.name).sort(), "every new route is exercised");
  for (const [name, q] of Object.entries(sample)) {
    const { res, f } = await run(`/x402/${name}${q ? "?" + q : ""}`, { pay: paidFor(name) });
    assert.equal(res.code, 200, `${name}: ${JSON.stringify(res.body).slice(0, 200)}`);
    assert.deepEqual([res.body.paid.settled, res.body.paid.tx, res.body.paid.price_usdc], [true, TX, BY_NAME[name].price], name);
    assert.equal(res.body.route, `${SITE}/x402/${name}`);
    assert.equal(res.body.free_in_bulk, SITE + BY_NAME[name].free);
    assert.ok(res.headers["payment-response"], `${name}: the buyer gets a receipt header`);
    assert.equal(res.headers["cache-control"], "no-store");
    const order = f.calls.map((c) => c.url);
    assert.equal(settles(f), 1, name);
    assert.ok(order.indexOf(FAC + "/verify") < order.indexOf(FAC + "/settle"), `${name}: verify, then settle`);
    const logged = f.calls.find((c) => c.url.startsWith("https://events.invalid"));
    assert.ok(order.indexOf(FAC + "/settle") < order.indexOf(logged.url), `${name}: the sale is logged after it settles`);
    const row = logged.body[0];
    assert.deepEqual([row.tool, row.status, row.surface], [`paid_${name}`, "paid", "x402"]);
    assert.match(row.task, new RegExp(`^tx:${TX}\\|payer:${PAYER}\\|via:payai\\|asked:`), `${name}: the log says what was asked`);
    const sent = row.task.split("|asked:")[1];
    assert.equal(sent, decodeURIComponent(q.replace(/\+/g, " ")), `${name}: every parameter is recorded, choices included`);
  }
});

test("paying less than the route costs is refused before the facilitator is asked", async () => {
  const { res, f } = await run("/x402/file?host=good.example.com", { pay: payment("1000") });   // a tenth of a cent for the dearest route
  assert.equal(res.code, 402);
  assert.equal(res.body.error.includes(`under the $${BY_NAME.file.price} price`), true, res.body.error);
  assert.equal(f.calls.filter((c) => c.url.startsWith(FAC)).length, 0);
  const other = await run("/x402/top", { pay: payment(atomic(BY_NAME.top.price), { to: "0x" + "9".repeat(40) }) });
  assert.equal(other.res.code, 402);
  assert.match(other.res.body.error, /not made out to this service/);
});

test("a settlement that fails leaves the buyer with a 402, not the goods", async () => {
  const plan = { ...ALL, [FAC + "/settle"]: () => ({ success: false, errorReason: "insufficient_funds" }) };
  const { res } = await run("/x402/top", { pay: paidFor("top"), plan });
  assert.equal(res.code, 402);
  assert.equal(res.body.error, "insufficient_funds");
  assert.equal(res.body.results, undefined, "the answer is not handed over unpaid");
});

test("an unknown route is a 404, a wrong method a 405, and the menu is free", async () => {
  for (const u of ["/x402/nosuch", "/x402/service?host=good.example.com", "/x402/check?host=good.example.com"]) {
    const { res, f } = await run(u, { pay: payment("1000000") });
    assert.equal(res.code, 404, `${u}: the handler never sells a route that has its own file`);
    assert.equal(f.calls.length, 0);
  }
  const del = await run("/x402/top", { pay: paidFor("top"), method: "DELETE" });
  assert.equal(del.res.code, 405);
  assert.equal(del.f.calls.length, 0);

  const m = await run("/x402/menu");
  assert.equal(m.res.code, 200);
  assert.equal(m.f.calls.length, 0, "the menu reads nothing and charges nothing");
  assert.deepEqual(m.res.body.routes.map((r) => r.route), ROUTES.map((r) => `${SITE}/x402/${r.name}`));
  assert.deepEqual(m.res.body, menu());
  for (const r of m.res.body.routes) assert.ok(r.example.startsWith(r.route) && r.free_in_bulk && r.price_usdc > 0);
  assert.equal(m.res.body.pay_to, PAY_TO);
});

test("flagged lists only what the verdict file marks, with the reasons and none of the praise", async () => {
  const a = await run("/x402/flagged", { pay: paidFor("flagged") });
  assert.deepEqual(a.res.body.sellers.map((s) => [s.host, s.verdict]), [["bad.example.com", "ABORT"]]);
  assert.deepEqual(a.res.body.sellers[0].reasons.map((r) => r.level), ["red"], "a good-level reason is not a reason to stop");
  const all = await run("/x402/flagged?level=ALL&limit=1", { pay: paidFor("flagged") });
  assert.deepEqual([all.res.body.total, all.res.body.returned, all.res.body.sellers[0].verdict], [2, 1, "ABORT"], "ABORT sorts first");
  const hold = await run("/x402/flagged?level=hold", { pay: paidFor("flagged") });
  assert.deepEqual(hold.res.body.sellers.map((s) => s.host), ["hold.example.com"]);
});

test("compare picks on the verdict first and never picks an ABORT, however cheap", async () => {
  const a = await run("/x402/compare?hosts=bad.example.com,cheap.example.com,good.example.com", { pay: paidFor("compare") });
  assert.equal(a.res.body.pick, "good.example.com", "verified CLEAR beats a cheaper CLEAR and a much cheaper ABORT");
  const row = a.res.body.sellers.find((s) => s.host === "bad.example.com");
  assert.deepEqual([row.verdict, row.concerns.length], ["ABORT", 1]);
  const b = await run("/x402/compare?hosts=bad.example.com,hold.example.com", { pay: paidFor("compare") });
  assert.equal(b.res.body.pick, "hold.example.com", "a HOLD is still payable; an ABORT is not");
  const good = a.res.body.sellers.find((s) => s.host === "good.example.com");
  assert.deepEqual(good.grades.map((g) => g.grade), ["A", "B"], "best grade first");
  assert.equal(good.accuracy[0].measured_at, "2026-08-17", "an accuracy result carries the day it was measured");
});

test("bulk marks what it does not know instead of guessing, and file never leaks a paid response", async () => {
  const b = await run("/x402/bulk?hosts=https://good.example.com/path,www.cheap.example.com,nobody.example.com,listed.example.com", { pay: paidFor("bulk") });
  assert.deepEqual(b.res.body.sellers.map((s) => [s.host, s.known]),
    [["good.example.com", true], ["cheap.example.com", true], ["nobody.example.com", false], ["listed.example.com", false]]);
  assert.deepEqual([b.res.body.asked, b.res.body.known, b.res.body.unknown], [4, 2, 2]);
  assert.equal(b.res.body.sellers[0].best_grade, "A");

  const f = await run("/x402/file?host=good.example.com", { pay: paidFor("file") });
  const body = f.res.body;
  assert.deepEqual([body.preflight.verdict, body.grades.length, body.receipts.length, body.delivery_checks.length, body.accuracy.length],
    ["CLEAR", 2, 1, 1, 1]);
  assert.equal(body.demand_by_window["30d"].paying_wallets, 60);
  assert.equal(body.check_queue.status, "checked");
  assert.equal(body.field_notes_naming_it.length, 1);
  assert.ok(!JSON.stringify(body).includes("secret_goods"), "the shape of what we paid for stays in the receipts file, not in a resold answer");
  assert.ok(!/0x[0-9a-f]{40}(?![0-9a-f])/i.test(JSON.stringify({ ...body, paid: null })), "no wallet address of a buyer in a seller file");
});

test("accuracy says when it was measured, in every row", async () => {
  const { res } = await run("/x402/accuracy?category=Crypto-Price", { pay: paidFor("accuracy") });
  assert.deepEqual([res.body.measured_from, res.body.measured_to], ["2026-08-16", "2026-08-17"]);
  assert.ok(res.body.ranked.every((r) => r.measured_at), "each row is dated");
  assert.match(res.body.sample_note, /dated sample/);
});

test("parameters are read from the query or a JSON body, and typed before any tool sees them", () => {
  const find = BY_NAME.find;
  const q = readParams(find, { url: "/x402/find?task=%20btc%20&limit=3&max_price_usdc=0.01&allowed_verdicts=clear,hold&fn=find" });
  assert.deepEqual(q.args, { task: "btc", limit: 3, max_price_usdc: 0.01, allowed_verdicts: ["CLEAR", "HOLD"] });
  const b = readParams(find, { url: "/x402/find", body: JSON.stringify({ task: "eth gas", limit: 2 }) });
  assert.deepEqual(b.args, { task: "eth gas", limit: 2 });
  assert.deepEqual(readParams(find, { url: "/x402/find" }).missing, ["task"]);
  assert.equal(optsFor(find).priceUsdc, BY_NAME.find.price);
  assert.equal(exampleUrl(BY_NAME.bulk), "https://whatagentsbuy.com/x402/bulk?hosts=blockrun.ai%2Capi.exa.ai");
});
