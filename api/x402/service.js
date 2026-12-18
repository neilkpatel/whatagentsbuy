// GET /x402/service?host=blockrun.ai
//
// One question, answered in one call: what do we know about this seller? Joins
// the grade we earned by paying, the demand shape from the settlement tape, and
// the Organic Demand Score, which otherwise means fetching three files and
// matching them up yourself.
//
// The free bulk files stay free and the 402 challenge names them, because this
// site has a field note about sellers who charge for what they publish for
// nothing on another path, and it would be absurd to commit that here.
//
// Order of work (12/10/26, when payment-taking was switched on): validate, VERIFY the
// payment (no money moves), read the data, and only then SETTLE. A host we know nothing
// about, or a failure on our side, is never charged.

import { challenge, readPayment, verify, settle, receipt, cors, siteJson, methodGuard,
         canSettle, storeEvent } from "../_x402.js";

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
const PRICE = 0.01;      // must equal the `service` row of api/_routes.js (tests.py checks)
const VERDICT = { green: "CLEAR", yellow: "HOLD", red: "ABORT", gray: "UNRATED" };
const RESOURCE = "https://whatagentsbuy.com/x402/service";
const OPTS = {
  priceUsdc: PRICE,
  resource: RESOURCE,
  description: "Grade, pre-payment verdict, demand shape and Organic Demand Score for one x402 seller, by host. " +
    "Send ?host=<hostname>. The same data is free in bulk at /api/ratings.json and /api/leaderboard.json.",
  discovery: { method: "GET", queryParams: { host: "blockrun.ai" }, required: ["host"],
               output: { host: "blockrun.ai", grades: [], settlement: { demand: "broad", organic_demand_score: 80 } } },
};

export default async function handler(req, res) {
  if (methodGuard(req, res, ["GET", "HEAD"])) return;
  cors(res);

  const url = new URL(req.url, "https://whatagentsbuy.com");
  const host = (url.searchParams.get("host") || "").trim().toLowerCase();
  const payment = readPayment(req);

  // No host and no payment: say what this costs and what to send, so a catalog can list it.
  // No host WITH a payment: a bad request, refused before any money moves.
  if (!host) {
    if (!payment && canSettle()) return challenge(res, OPTS);
    return res.status(400).json({
      error: "missing host",
      usage: `${RESOURCE}?host=blockrun.ai`,
      note: "Bad requests return 400 and are never charged.",
    });
  }

  let paid = { ok: false };
  if (canSettle() || url.searchParams.get("preview402") === "1") {
    const v = await verify(payment, OPTS);
    if (!v.ok) return challenge(res, OPTS, payment ? v.reason : undefined);
  }

  let ratings, board, verdicts;
  try {
    [ratings, board, verdicts] = await Promise.all([
      siteJson("/api/ratings.json"),
      siteJson("/api/leaderboard.json"),
      // Every seller we have paid or probed. Tolerant: the lookup still answers from the other two.
      siteJson("/api/preflight.json").catch(() => ({ sellers: {} })),
    ]);
  } catch (e) {
    return res.status(502).json({
      error: "could not read our own published data",
      detail: e.message,
      charged: "no",
    });
  }

  // ratings.json keys the host as `service`; leaderboard.json calls it `host`.
  const rows = (ratings.ratings || []).filter(
    (r) => sameHost(r.service, host)
  );
  const lb = (board.rows || []).find((r) => sameHost(r.host, host)) || null;

  // A seller we checked through the queue has receipts and a page but no letter grade and often no
  // settlement row. On 12/10/26 this lookup told a paying caller "not found" for one we had bought
  // from six days earlier. "unproven" means listed and never checked: that is not an answer to sell.
  const seen = sellerOf(verdicts, host);
  const pf = seen && seen.confidence !== "unproven" ? seen : null;

  if (!rows.length && !lb && !pf) {
    return res.status(404).json({
      error: "not found",
      host,
      note: "We hold no grade, no settlement measurement and no check of this host. Not charged.",
      free: "https://whatagentsbuy.com/api/ratings.json",
    });
  }

  // The answer is ready, so now, and only now, the money moves.
  if (canSettle()) {
    paid = await settle(payment, OPTS);
    if (!paid.ok) return challenge(res, OPTS, paid.reason);
    receipt(res, paid);
    // Which seller a buyer paid to look up is the best demand signal this site has, and until
    // 12/14/26 a paid lookup recorded nothing. Best effort: the transfer on chain is the record
    // of the money, so a lost row loses only the question.
    await storeEvent({ surface: "x402", method: "paid_route", tool: "paid_service", host,
                       client: "x402-route", client_kind: "payer",
                       ua: String((req.headers || {})["user-agent"] || "").slice(0, 220),
                       status: "paid", ok: true,
                       task: `tx:${paid.txHash}|payer:${String(paid.payer || "").toLowerCase()}|via:${paid.via || ""}|asked:${host}` });
  }

  res.setHeader("cache-control", paid.ok ? "no-store" : "public, max-age=300");
  return res.status(200).json({
    host,
    grades: rows.map((r) => ({
      grade: r.grade, behaviour: r.graded_on, verdict: r.verdict || null,
      quoted: r.quoted || null, charged: r.charged || null,
      delivered: r.delivered, free_to_call: r.free_to_call,
      date: r.date, title: r.title, url: r.url || null,
    })),
    settlement: lb && {
      usdc_received: lb.usdc_received, settlements: lb.settlements,
      paying_wallets: lb.paying_wallets, repeat_buyers: lb.repeat_buyers,
      top_buyer_share: lb.top_buyer_share,
      demand: lb.demand,
      seller_funded: lb.seller_funded || null,
      organic_demand_score: lb.organic_demand_score,
      organic_demand_parts: lb.organic_demand_parts,
      organic_demand_confidence: lb.organic_demand_confidence,
    },
    preflight: pf && {
      verdict: VERDICT[pf.light] || "UNRATED", light: pf.light,
      confidence: pf.confidence, confidence_basis: pf.confidence_basis, score: pf.score,
      paid_calls: pf.settled_payments || 0, receipts: pf.receipts || 0,
      delivered: pf.delivered || 0, disputes: pf.disputes || 0,
      last_paid: (pf.history || {}).last_paid || null,
      reasons: pf.reasons || [],
      page: pf.page ? `https://whatagentsbuy.com/s/${host}` : null,
    },
    caveats: [
      "Grades describe one named behaviour, not a vendor. A service can hold two.",
      "Organic Demand Score measures shape, not honesty. A seller-funded label is a chain fact: the seller sent USDC to its buyers first.",
      "Settlement is USDC landing on Base at the payTo the seller advertises, swept daily.",
    ],
    as_of: board.as_of || null,
    paid: paid.ok ? { settled: true, tx: paid.txHash, payer: paid.payer, price_usdc: PRICE, facilitator: paid.via || null, ...(paid.listing ? { listing: paid.listing } : {}), ...(paid.tried ? { tried: paid.tried } : {}) }
                  : { settled: false, price_usdc: PRICE, note: "payment-taking is switched off; served free" },
    license: "CC BY 4.0, attribute What Agents Buy",
    free_bulk: "https://whatagentsbuy.com/api/ratings.json",
  });
}
