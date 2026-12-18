// GET /x402/<name>: every paid route in api/_routes.js that does not have its own file.
//
// THE SWITCH. This file starts with an underscore, so the platform does not turn it into a
// function and nothing here is reachable on its own. The routes go live only when the entry
// file api/x402/[fn].js exists (three lines: import this handler, export it, set maxDuration).
// build.py advertises the routes in /.well-known/x402 and /openapi.json only when that entry
// file exists, so the menu and the handler cannot disagree. Delete the entry file to switch
// every route here off again.
//
// One handler, one order of work, the same for every route (see api/_x402.js for why):
//   1. Read the request. A wrong method is a 405, an unknown route a 404, a bad parameter a 400.
//      None of those can be charged.
//   2. VERIFY the payment. No money moves.
//   3. Do the work. A question we cannot answer is a 404 and is not charged.
//   4. Only with the answer in hand, SETTLE.
//
// Every route here is a one-call join or view over data the site already publishes free in bulk,
// and its 402 names that file. /x402/menu lists them all and is free.

import { challenge, readPayment, verify, settle, receipt, cors, siteJson, methodGuard,
         canSettle, storeEvent, SITE, NETWORK, PAY_TO } from "../_x402.js";
import { runTool, InputError, rank } from "../mcp.js";
import { ROUTES, BY_NAME, exampleParams, requiredParams, exampleUrl } from "../_routes.js";

// One seller, two spellings. Our data files key a seller by the name it is filed under, which for some is
// "www.x.com", while callers (and normHost) use the bare name. Until 12/17/26 every lookup compared the two
// strings exactly, so all 82 sellers filed under www. answered "no data" to every tool.
const bareHost = (h) => String(h || "").toLowerCase().replace(/^www\./, "");
const sameHost = (a, b) => bareHost(a) === bareHost(b);
const sellerOf = (pf, host) => {
  const s = (pf && pf.sellers) || {}, b = bareHost(host);
  return s[host] || s[b] || s["www." + b] || null;
};

export const config = { maxDuration: 30 };

const VERDICT = { green: "CLEAR", yellow: "HOLD", red: "ABORT", gray: "UNRATED" };
const HOST = /^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$/;
const NOT_CHARGED = "Not charged.";

// ---------------------------------------------------------------- request reading

export function routeName(req) {
  const q = req.query && req.query.fn;
  if (q) return String(Array.isArray(q) ? q[0] : q).toLowerCase();
  const path = String(req.url || "").split("?")[0].replace(/\/+$/, "");
  return path.slice(path.lastIndexOf("/") + 1).toLowerCase();
}

class BadParam extends Error {
  constructor(field, why) { super(`${field}: ${why}`); this.field = field; }
}

function oneHost(raw, field) {
  let h = String(raw || "").trim().toLowerCase();
  // People paste URLs. Take the hostname out of one rather than refusing it.
  if (/^https?:\/\//.test(h)) { try { h = new URL(h).hostname.toLowerCase(); } catch { /* judged below */ } }
  h = h.replace(/^www\./, "");
  if (!HOST.test(h)) throw new BadParam(field, `"${h.slice(0, 80)}" is not a hostname (example: blockrun.ai)`);
  return h;
}

/** {args, missing: [required names not sent]}. Throws BadParam on a value that is present and wrong. */
export function readParams(route, req) {
  const url = new URL(req.url || "/", SITE);
  let body = req.body;
  if (typeof body === "string") { try { body = JSON.parse(body); } catch { body = null; } }
  const sent = (k) => {
    const b = body && typeof body === "object" && !Array.isArray(body) ? body[k] : undefined;
    const v = b !== undefined && b !== null ? b : url.searchParams.get(k);
    if (v === undefined || v === null) return "";
    return Array.isArray(v) ? v.join(",") : String(v).trim();
  };
  const args = {}, missing = [];
  for (const [k, p] of Object.entries(route.params || {})) {
    const raw = sent(k);
    if (raw === "") { if (p.required) missing.push(k); continue; }
    if (p.type === "string") {
      if (raw.length > (p.max || 300)) throw new BadParam(k, `at most ${p.max || 300} characters`);
      args[k] = raw;
    } else if (p.type === "number" || p.type === "integer") {
      const n = Number(raw);
      if (!Number.isFinite(n) || (p.type === "integer" && !/^-?\d+$/.test(raw))) {
        throw new BadParam(k, `expected ${p.type === "integer" ? "a whole number" : "a number"}, got "${raw.slice(0, 40)}"`);
      }
      if (p.min !== undefined && n < p.min) throw new BadParam(k, `must be at least ${p.min}`);
      if (p.max !== undefined && n > p.max) throw new BadParam(k, `must be at most ${p.max}`);
      args[k] = n;
    } else if (p.type === "enum") {
      const hit = p.values.find((v) => v.toLowerCase() === raw.toLowerCase());
      if (!hit) throw new BadParam(k, `expected one of ${p.values.join(", ")}`);
      args[k] = hit;
    } else if (p.type === "list") {
      const items = raw.split(",").map((x) => x.trim()).filter(Boolean);
      for (const it of items) {
        if (p.items && !p.items.includes(it.toUpperCase())) throw new BadParam(k, `every item must be one of ${p.items.join(", ")}`);
      }
      args[k] = p.items ? items.map((x) => x.toUpperCase()) : items;
    } else if (p.type === "host") {
      args[k] = oneHost(raw, k);
    } else if (p.type === "hosts") {
      const hosts = [...new Set(raw.split(",").map((x) => x.trim()).filter(Boolean).map((x) => oneHost(x, k)))];
      if (hosts.length < (p.min || 1)) throw new BadParam(k, `send at least ${p.min || 1} hostname${(p.min || 1) > 1 ? "s" : ""}, comma separated`);
      if (hosts.length > p.max) throw new BadParam(k, `at most ${p.max} hostnames in one call`);
      args[k] = hosts;
    }
  }
  return { args, missing };
}

export function optsFor(route) {
  return {
    priceUsdc: route.price,
    resource: `${SITE}/x402/${route.name}`,
    description: `${route.description} The data behind it is free in bulk at ${route.free}.`,
    free: `${SITE}${route.free}`,
    discovery: { method: "GET", queryParams: exampleParams(route), required: requiredParams(route),
                 output: { route: route.name, price_usdc: route.price } },
  };
}

// ---------------------------------------------------------------- the work, one function per route
// Each returns {status: 200, body} or {status: 4xx/5xx, body}. Only a 200 is ever charged.

const ok = (body) => ({ status: 200, body });
const no = (status, body) => ({ status, body: { ...body, note: [body.note, NOT_CHARGED].filter(Boolean).join(" ") } });
const byHost = (rows, key = "host") => {
  const m = new Map();
  for (const r of rows || []) { const h = String(r[key] || "").toLowerCase(); if (h && !m.has(h)) m.set(h, r); }
  return m;
};
const known = (pf) => !!pf && pf.confidence !== "unproven";   // "unproven" = listed, never checked: not an answer to sell

function verdictBlock(pf) {
  if (!pf) return null;
  return { verdict: VERDICT[pf.light] || "UNRATED", light: pf.light, confidence: pf.confidence,
           confidence_basis: pf.confidence_basis, score: pf.score,
           paid_calls: pf.settled_payments || 0, receipts: pf.receipts || 0, delivered: pf.delivered || 0,
           accurate: pf.accurate || 0, disputes: pf.disputes || 0,
           last_paid: (pf.history || {}).last_paid || null, reasons: pf.reasons || [] };
}

const gradeRows = (ratings, host) => (ratings.ratings || [])
  .filter((r) => sameHost(r.service, host))
  .sort((a, b) => rank(a.grade) - rank(b.grade))
  .map((r) => ({ grade: r.grade, behaviour: r.graded_on, verdict: r.verdict || null, quoted: r.quoted || null,
                 charged: r.charged || null, delivered: r.delivered, date: r.date, title: r.title, url: r.url || null }));

function settlementBlock(lb) {
  if (!lb) return null;
  return { window: "24h", usdc_received: lb.usdc_received, payments: lb.settlements, paying_wallets: lb.paying_wallets,
           repeat_buyers: lb.repeat_buyers, top_buyer_share: lb.top_buyer_share, avg_ticket: lb.avg_ticket,
           demand: lb.demand, seller_funded: lb.seller_funded || null,
           organic_demand_score: lb.organic_demand_score, organic_demand_parts: lb.organic_demand_parts,
           address_shared_by_hosts: lb.address_shared_by_hosts || null };
}

function receiptRows(receipts, host) {
  return (receipts.receipts || []).filter((r) => sameHost((r.seller || {}).host, host)).map((r) => ({
    receipt_id: r.receipt_id, kind: r.kind, date: r.ts, url: (r.seller || {}).url || null,
    promised: r.promise || null,
    payment: r.payment ? { charged_usdc: r.payment.charged_usdc, paid: r.payment.paid, free: r.payment.free,
                           chain: r.payment.chain, tx: r.payment.tx || null } : null,
    verdict: r.verdict ? { status: r.verdict.status, why: r.verdict.why, reverified: r.verdict.reverified } : null,
    truth: r.truth ? { source: r.truth.source, deviation: r.truth.deviation, tolerance: r.truth.tolerance } : null,
    missing_fields: (r.delivery || {}).missing || [],
    checks: r.checks || null,
    verify: (r.verify || {}).cmd || null,
  }));
}

function accuracyRows(cats, host) {
  const out = [];
  for (const [category, c] of Object.entries(cats.categories || {})) {
    for (const s of c.sellers || []) {
      if ((s.host || "").toLowerCase() !== host) continue;
      out.push({ category, metric: c.metric, graded_against: c.source, verdict: s.verdict,
                 off_by: s.deviation, unit: c.unit, price_usdc: s.price_usdc, measured_at: s.measured_at || cats.measured_at || null });
    }
  }
  return out;
}

async function viaTool(tool, args) { return runTool(tool, args, siteJson); }

export const WORK = {
  async preflight(a) {
    const out = await viaTool("check_before_paying", { url: a.url, detail: true });
    if (!out || out.confidence === "unproven") {
      return no(404, { error: "not found", host: out?.host || a.url,
                       note: "We have not checked this host, so there is no verdict to sell." });
    }
    return ok(out);
  },

  async find(a) {
    const out = await viaTool("find_api", a);
    if (!out?.results?.length) return no(404, { error: "nothing matched", task: a.task, searched: out?.searched || 0 });
    return ok(out);
  },

  async top(a) {
    const out = await viaTool("rank_sellers", { by: a.by || "revenue", limit: a.limit || 10 });
    if (!out?.results?.length) return no(502, { error: "the leaderboard is empty right now" });
    return ok(out);
  },

  async market() {
    const out = await viaTool("market_size", {});
    if (!out?.settled_last_day && !out?.live_pulse) return no(502, { error: "the market numbers could not be read right now" });
    return ok(out);
  },

  async traps(a) {
    const out = await viaTool("known_payment_traps", a.query ? { query: a.query } : {});
    if (!out?.traps?.length) return no(404, { error: "no field note matches", query: a.query || null });
    return ok(out);
  },

  async accuracy(a) {
    const category = a.category.toLowerCase();
    const [out, cats] = await Promise.all([
      viaTool("rank_by_accuracy", { category, ...(a.limit ? { limit: a.limit } : {}) }),
      siteJson("/api/categories.json"),
    ]);
    const cat = (cats.categories || {})[category];
    if (!out?.ranked?.length || !cat) {
      return no(400, { error: "unknown category", got: category, available_categories: Object.keys(cats.categories || {}) });
    }
    // The ranking is a dated sample. Say when, in the answer itself, rather than letting today's
    // build date stand in for the day we paid.
    const when = (cat.sellers || []).map((s) => s.measured_at).filter(Boolean).sort();
    const dateOf = new Map((cat.sellers || []).map((s) => [`${s.host}|${s.value}`, s.measured_at]));
    return ok({ ...out,
      ranked: out.ranked.map((r) => ({ ...r, measured_at: dateOf.get(`${r.host}|${r.returned}`) || cats.measured_at || null })),
      measured_from: when[0] || cats.measured_at || null, measured_to: when[when.length - 1] || cats.measured_at || null,
      sample_note: "A dated sample, not a live feed: each row was measured by one paid call on the date shown." });
  },

  async receipts(a) {
    const receipts = await siteJson("/api/receipts.json");
    const rows = receiptRows(receipts, a.host);
    if (!rows.length) return no(404, { error: "not found", host: a.host, note: "We hold no paid receipt for this host." });
    return ok({ host: a.host, count: rows.length, receipts: rows, how_to_verify: receipts.verify || null,
                page: `${SITE}/s/${a.host}`, as_of: receipts.generated || null });
  },

  async flagged(a) {
    const pf = await siteJson("/api/preflight.json");
    const level = a.level || "ABORT";
    const want = level === "ALL" ? ["red", "yellow"] : level === "HOLD" ? ["yellow"] : ["red"];
    const conf = { verified: 0, checked: 1 };
    const rows = Object.values(pf.sellers || {}).filter((s) => want.includes(s.light))
      .sort((x, y) => (x.light === y.light ? 0 : x.light === "red" ? -1 : 1)
        || (conf[x.confidence] ?? 2) - (conf[y.confidence] ?? 2) || String(x.host).localeCompare(String(y.host)));
    if (!rows.length) return no(502, { error: "the verdict file could not be read right now" });
    const limit = a.limit || 100;
    return ok({
      level, total: rows.length, returned: Math.min(limit, rows.length), counts: pf.counts || null,
      sellers: rows.slice(0, limit).map((s) => ({
        host: s.host, verdict: VERDICT[s.light], confidence: s.confidence, score: s.score,
        reasons: (s.reasons || []).filter((r) => r.level !== "good"),
        paid_calls: s.settled_payments || 0, page: s.page ? `${SITE}/s/${s.host}` : null })),
      how_to_read: "ABORT means do not pay without reading the live 402 yourself. It fires only from a payment address that " +
        "differs from the listing, a paywall on routes that cannot exist, or a failure to deliver that we confirmed twice. " +
        "A flag describes what we measured on the date shown, not the seller's intent.",
      as_of: pf.generated || null });
  },

  async bulk(a) {
    const [pf, ratings, board] = await Promise.all([
      siteJson("/api/preflight.json"), siteJson("/api/ratings.json"), siteJson("/api/leaderboard.json")]);
    const lbBy = byHost(board.rows);
    const rows = a.hosts.map((host) => {
      const p = sellerOf(pf, host), grades = gradeRows(ratings, host), lb = (lbBy.get(host) || lbBy.get("www." + bareHost(host)) || lbBy.get(bareHost(host)) || null);
      if (!known(p) && !grades.length && !lb) return { host, known: false };
      const v = verdictBlock(p) || {};
      return { host, known: true, verdict: v.verdict || "UNRATED", light: v.light || "gray",
               confidence: v.confidence || "unproven", score: v.score ?? null,
               paid_calls: v.paid_calls || 0, last_paid: v.last_paid || null,
               best_grade: grades[0]?.grade || null, grades: grades.length,
               demand: lb?.demand || null, organic_demand_score: lb?.organic_demand_score ?? null,
               top_reason: (p?.reasons || []).find((r) => r.level !== "good" && r.level !== "info")?.text || null,
               page: p?.page ? `${SITE}/s/${host}` : null };
    });
    const hits = rows.filter((r) => r.known).length;
    if (!hits) return no(404, { error: "not found", hosts: a.hosts, note: "We hold no data on any of these hosts." });
    return ok({ asked: a.hosts.length, known: hits, unknown: a.hosts.length - hits, sellers: rows,
                gate_on: "verdict, then confidence: a CLEAR you can lean on is a verified one.",
                as_of: pf.generated || null });
  },

  async compare(a) {
    const [pf, ratings, board, index, cats] = await Promise.all([
      siteJson("/api/preflight.json"), siteJson("/api/ratings.json"), siteJson("/api/leaderboard.json"),
      siteJson("/api/search-index.json"), siteJson("/api/categories.json")]);
    const lbBy = byHost(board.rows);
    const idx = byHost((index.items || []).filter((i) => i.t === "host"), "label");
    const rows = a.hosts.map((host) => {
      const p = sellerOf(pf, host), grades = gradeRows(ratings, host), lb = (lbBy.get(host) || lbBy.get("www." + bareHost(host)) || lbBy.get(bareHost(host)) || null);
      const acc = accuracyRows(cats, host), it = idx.get(host) || null;
      const isKnown = known(p) || grades.length > 0 || !!lb || acc.length > 0;
      const v = verdictBlock(p) || {};
      return { host, known: isKnown, verdict: v.verdict || "UNRATED", confidence: v.confidence || "unproven",
               score: v.score ?? null, paid_calls: v.paid_calls || 0, last_paid: v.last_paid || null,
               grades: grades.map((g) => ({ grade: g.grade, behaviour: g.behaviour })),
               accuracy: acc, demand: lb?.demand || null, organic_demand_score: lb?.organic_demand_score ?? null,
               usdc_received_24h: lb?.usdc_received ?? null,
               cheapest_listed_price_usdc: it?.price ?? null, endpoints_listed: it?.n ?? null,
               what_it_sells: it?.desc || null,
               concerns: (p?.reasons || []).filter((r) => r.level !== "good" && r.level !== "info").map((r) => r.text),
               page: p?.page ? `${SITE}/s/${host}` : null };
    });
    if (rows.filter((r) => r.known).length < 2) {
      return no(404, { error: "not enough to compare", hosts: a.hosts,
                       note: "A comparison needs at least two hosts we hold data on." });
    }
    // The pick. Verdict first, because a cheap seller you should not pay is not a bargain.
    const tier = (r) => !r.known ? 9 : r.verdict === "ABORT" ? 8 : r.verdict === "CLEAR" && r.confidence === "verified" ? 0
      : r.verdict === "CLEAR" ? 1 : r.verdict === "HOLD" ? 2 : 3;
    const accurate = (r) => r.accuracy.some((x) => x.verdict === "accurate") ? 0 : 1;
    const price = (r) => r.cheapest_listed_price_usdc ?? Infinity;
    const order = [...rows].sort((x, y) => tier(x) - tier(y) || accurate(x) - accurate(y) || price(x) - price(y));
    const best = order[0];
    const pick = tier(best) >= 3 ? null : best.host;
    return ok({ compared: rows.length, sellers: rows, pick,
      pick_rule: "Verified CLEAR beats CLEAR beats HOLD. Ties go to a seller we graded accurate against a primary source, then to the cheaper listed price. An ABORT or a seller we know nothing about is never picked.",
      pick_note: pick ? null : "None of these has a CLEAR or HOLD verdict from us, so we name no pick.",
      always: "Read the payment address and the amount from the live 402 and sign against those, not against any listing.",
      as_of: pf.generated || null });
  },

  async file(a) {
    const host = a.host;
    const [pf, ratings, board, organic, probe, delivery, receipts, cats, notes, subs, index] = await Promise.all([
      siteJson("/api/preflight.json"), siteJson("/api/ratings.json"), siteJson("/api/leaderboard.json"),
      siteJson("/api/organic.json"), siteJson("/api/probe.json"), siteJson("/api/delivery.json"),
      siteJson("/api/receipts.json"), siteJson("/api/categories.json"), siteJson("/api/field-notes.json"),
      siteJson("/api/submissions.json"), siteJson("/api/search-index.json")]);
    const p = sellerOf(pf, host);
    const grades = gradeRows(ratings, host);
    const lb = byHost(board.rows).get(host) || null;
    const windows = {};
    for (const [w, v] of Object.entries(organic.windows || {})) {
      const r = (v.ranking || []).find((x) => sameHost(x.host, host));
      if (r) windows[w] = { usdc_received: r.usdc_received, paying_wallets: r.paying_wallets, repeat_buyers: r.repeat_buyers,
                            top_buyer_share: r.top_buyer_share, organic_demand_score: r.organic_demand_score,
                            organic_demand_parts: r.organic_demand_parts, demand_rank: r.demand_rank,
                            money_rank: r.money_rank, rank_gap: r.rank_gap, flagged_inflated: r.inflated,
                            measured_on: r.demand_measured_on, note: r.note || null };
    }
    const live = (probe.origins || []).find((o) => sameHost(o.host, host)) || null;
    const checks = (delivery.endpoints || []).filter((e) => sameHost(e.host, host))
      .map((e) => ({ url: e.url, status: e.status, conforms: e.conforms, promised: e.promised || [],
                     missing: e.missing || [], latency_ms: e.latency_ms ?? null }));
    const rcpts = receiptRows(receipts, host);
    const acc = accuracyRows(cats, host);
    const it = (index.items || []).find((i) => i.t === "host" && sameHost(i.label, host)) || null;
    const named = (notes.notes || []).filter((n) => JSON.stringify(n).toLowerCase().includes(host))
      .map((n) => ({ trap: n.trap, what_to_do: n.what_to_do || null, url: n.url || null }));
    const queue = (subs.queue || []).find((q) => (q.hosts || []).map((h) => String(h).toLowerCase()).includes(host)) || null;

    const holds = known(p) || grades.length || lb || Object.keys(windows).length || checks.length || rcpts.length || acc.length;
    if (!holds) {
      return no(404, { error: "not found", host,
                       note: "We hold no grade, no payment, no check and no settlement measurement for this host." });
    }
    return ok({
      host, page: p?.page ? `${SITE}/s/${host}` : null,
      preflight: verdictBlock(p),
      grades,
      settlement_last_day: settlementBlock(lb),
      demand_by_window: Object.keys(windows).length ? windows : null,
      live_probe: live,
      delivery_checks: checks,
      receipts: rcpts,
      accuracy: acc,
      listing: it ? { cheapest_listed_price_usdc: it.price, endpoints_listed: it.n, reliability: it.rel,
                      what_it_sells: it.desc, status: it.status } : null,
      field_notes_naming_it: named,
      check_queue: queue ? { status: queue.status, submitted: queue.submitted || null, bought: queue.bought || null,
                             result: queue.result || null, thread: queue.thread || null } : null,
      how_to_read: [
        "A grade covers one named behaviour, not a vendor, so one service can hold two.",
        "Settlement is USDC landing at the address the seller advertises. A payment address can also receive ordinary transfers, so dollars are not all agent payments.",
        "Organic Demand Score measures the shape of demand, not honesty.",
        "Whatever this says, read the payment address and amount from the live 402 and sign against those.",
      ],
      built_from: ["/api/preflight.json", "/api/ratings.json", "/api/leaderboard.json", "/api/organic.json", "/api/probe.json",
                   "/api/delivery.json", "/api/receipts.json", "/api/categories.json", "/api/field-notes.json",
                   "/api/submissions.json"].map((x) => SITE + x),
      as_of: pf.generated || null });
  },
};

// ---------------------------------------------------------------- the free menu

export function menu() {
  return {
    what: "Every paid route on What Agents Buy. USDC on Base over x402. This menu is free.",
    how_to_pay: "GET a route with no payment to read its 402. It carries x402 v2 in the PAYMENT-REQUIRED header (pay with " +
      "PAYMENT-SIGNATURE) and x402 v1 in the body (pay with X-PAYMENT). A bad request, an unknown route and a question " +
      "we cannot answer are never charged: the payment is verified, the answer is built, and only then is it settled.",
    pay_to: PAY_TO, network: NETWORK,
    routes: ROUTES.map((r) => ({
      route: `${SITE}/x402/${r.name}`, price_usdc: r.price, title: r.title, description: r.description,
      example: exampleUrl(r, SITE),
      params: Object.fromEntries(Object.entries(r.params || {}).map(([k, p]) => [k, {
        type: p.type, required: !!p.required, ...(p.values ? { one_of: p.values } : {}), ...(p.items ? { items: p.items } : {}),
        ...(p.example !== undefined ? { example: p.example } : {}), ...(p.description ? { description: p.description } : {}) }])),
      free_in_bulk: `${SITE}${r.free}`,
    })),
    free_tools: `${SITE}/mcp`,
    license: "CC BY 4.0, attribute What Agents Buy",
  };
}

// ---------------------------------------------------------------- the handler

export default async function handler(req, res) {
  const name = routeName(req);

  if (name === "menu") {
    if (methodGuard(req, res, ["GET", "HEAD"])) return;
    cors(res);
    res.setHeader("cache-control", "public, max-age=300");
    return res.status(200).json(menu());
  }

  const route = BY_NAME[name];
  if (!route || route.own_file || !WORK[name]) {
    cors(res);
    return res.status(404).json({ error: "no such route", got: name.slice(0, 60),
      routes: ROUTES.map((r) => `${SITE}/x402/${r.name}`), menu: `${SITE}/x402/menu`,
      note: "An unknown route returns 404 and is never charged." });
  }
  if (methodGuard(req, res, ["GET", "POST", "HEAD"])) return;
  cors(res);

  const opts = optsFor(route);
  const payment = readPayment(req);
  const usage = { usage: exampleUrl(route, SITE), menu: `${SITE}/x402/menu`, note: "Bad requests return 400 and are never charged." };

  let args, missing;
  try { ({ args, missing } = readParams(route, req)); }
  catch (e) {
    if (e instanceof BadParam) return res.status(400).json({ error: "bad parameter", field: e.field, detail: e.message, ...usage });
    throw e;
  }
  if (missing.length) {
    // No payment and nothing asked: say what this costs and what to send, so a catalog can list it.
    if (!payment && canSettle()) return challenge(res, opts);
    return res.status(400).json({ error: "missing parameter", field: missing[0], ...usage });
  }

  if (canSettle()) {
    const v = await verify(payment, opts);
    if (!v.ok) return challenge(res, opts, payment ? v.reason : undefined);
  }

  let out;
  try { out = await WORK[name](args); }
  catch (e) {
    if (e instanceof InputError || e?.input_error) {
      return res.status(400).json({ error: "bad parameter", field: e.field || null, detail: e.message, ...usage });
    }
    return res.status(502).json({ error: "could not read our own published data", detail: String(e.message || e).slice(0, 200),
                                  note: NOT_CHARGED });
  }
  if (out.status !== 200) return res.status(out.status).json(out.body);

  // The answer is ready, so now, and only now, the money moves.
  let paid = { ok: false };
  if (canSettle()) {
    paid = await settle(payment, opts);
    if (!paid.ok) return challenge(res, opts, paid.reason);
    receipt(res, paid);
    // What a buyer asked for is the best demand signal this site has. Best effort: the money is
    // already tied to this route by the transaction, so a lost row loses nothing but the question.
    // Every parameter, as the buyer sent it. The first live sale (12/14/26, /x402/top?by=real_demand)
    // logged an empty question because only host-like parameters were kept.
    const asked = Object.entries(args).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join(",") : v}`).join("&");
    await storeEvent({ surface: "x402", method: "paid_route", tool: `paid_${name}`,
                       host: args.host || (args.hosts || [])[0] || null,
                       client: "x402-route", client_kind: "payer",
                       ua: String((req.headers || {})["user-agent"] || "").slice(0, 220),
                       status: "paid", ok: true,
                       task: `tx:${paid.txHash}|payer:${String(paid.payer || "").toLowerCase()}|via:${paid.via || ""}|asked:${String(asked).slice(0, 200)}` });
    console.log(`[paid-route] route=${name} tx=${paid.txHash} payer=${paid.payer}`);
  }

  res.setHeader("cache-control", paid.ok ? "no-store" : "public, max-age=300");
  return res.status(200).json({
    ...out.body,
    route: `${SITE}/x402/${name}`,
    paid: paid.ok ? { settled: true, tx: paid.txHash, payer: paid.payer, price_usdc: route.price, network: NETWORK, facilitator: paid.via || null, ...(paid.listing ? { listing: paid.listing } : {}), ...(paid.tried ? { tried: paid.tried } : {}) }
                  : { settled: false, price_usdc: route.price, note: "payment-taking is switched off; served free" },
    free_in_bulk: `${SITE}${route.free}`,
    license: "CC BY 4.0, attribute What Agents Buy",
  });
}
