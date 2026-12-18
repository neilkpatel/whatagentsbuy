// GET or POST /x402/check?host=api.example.com
//
// Order an independent paid check of one x402 service: $1 USDC, the service named in the same
// call as the payment. Built 12/10/26, the day the first $1 check fee arrived as a bare transfer
// from an agent wallet that never said which service it was for. A payment that carries its own
// hostname cannot be orphaned like that.
//
// The rules this route keeps:
//  - The order is written to the durable store BEFORE the money moves. If it cannot be written,
//    nothing is charged (503). We never hold a dollar we cannot tie to a service.
//  - A bad hostname is a 400 and is never charged.
//  - Anyone may order a check of any service. The fee pays for the check, never for the grade,
//    and the result is published whatever it is.
//
// 12/17/26: two checks. Neil: "yes this is great actually i like the TIER", "and the $5 tier go".
//  - `plan=quick` (or no plan at all) is the $1 check, exactly as it was: the same quote, the same order
//    rows, the same answer. A caller that sends no `plan` and no `src` cannot tell this file changed, apart
//    from three added answer fields (`plan`, `current_for_days`, `queue_order`).
//  - `plan=full` is the $5 check. It has its own quote and its own description, and the order rows carry
//    `|plan:full` in `task`, which is how fees.py reads the plan back.
//  - Any other plan is a 400 and is never charged.
//  - `src` says which link the caller followed (the site tags its own links: llms, mcp, submit, ...). It is
//    recorded in `task` as `|src:<value>` and changes nothing else. A value that is not 1 to 24 lowercase
//    letters, digits, dashes or underscores is dropped without a word: a tracking tag must never cost
//    anyone their order.

import { challenge, readPayment, verify, settle, receipt, cors, storeEvent, methodGuard,
         canSettle, siteJson, SITE, NETWORK } from "../_x402.js";

export const config = { maxDuration: 30 };
export const FEE = 1.0;
// The dearest test call a check will buy (submissions.MAX_TEST_USDC holds the same number). Neil,
// 12/14/26: "so they dont just use us to make money". Without it a seller could pay the $1 fee
// and have us buy a $5 call from it.
export const MAX_TEST = 0.10;
const CAP = "$" + MAX_TEST.toFixed(2);
// A check is a snapshot of one day (submissions.FRESH_DAYS holds the same number; a test compares them).
// After this many days the result is marked out of date. It is never removed, and anyone can order a new one.
export const FRESH_DAYS = 30;
const RENEWAL = "A check is a snapshot of one day. After " + FRESH_DAYS + " days it is marked out of date, and it is " +
  "never removed. Order a fresh one with this same call; the earlier results stay on the record.";
// The full check (submissions.py holds the same numbers and the same lines; tests compare them).
export const FULL_FEE = 5.0;
export const FULL_FRESH_DAYS = 60;
export const FULL_ROUTES = 10;
export const QUICK_ROUTES = 3;
// What the full check includes. The same seven lines as submissions.FULL_INCLUDES, word for word (tested).
export const FULL_INCLUDES = [
  "Up to 10 routes are tested. A quick check tests up to 3.",
  "Two calls on each route: one with a normal input and one that is wrong on purpose.",
  "One free re-test after the seller fixes a fault the check found. Both results stay on the page.",
  "A second check at day 30, so the result counts as current for 60 days. A quick check counts for 30.",
  "A demand report on the seller page: who is paying this seller as the chain shows it. It covers the paying wallets, the repeat buyers, the share from the top buyer, the share that looks self-funded and where the seller ranks.",
  "It is bought ahead of $1 orders.",
  "The same cap applies: only test calls of $0.10 or less are bought.",
];
// What no amount buys. The same four lines as submissions.NEVER_SOLD, word for word (tested).
export const NEVER_SOLD = [
  "A look at the result before it is published.",
  "A delay in publishing a result.",
  "The removal of a result.",
  "Any say over the wording.",
];
const FULL_RENEWAL = "A check is a snapshot of one day. A full check is checked a second time at day " + FRESH_DAYS +
  " and counts as current for " + FULL_FRESH_DAYS + " days. After that it is marked out of date, and it is never " +
  "removed. Order a fresh one with this same call; the earlier results stay on the record.";
// Said to every buyer, because it is the order the queue keeps.
const QUEUE_ORDER = "A full check ($" + FULL_FEE + ") is bought ahead of a quick check ($" + FEE + "). Within each, " +
  "orders are bought in the order they paid.";
// What the fee can and cannot do. The same four lines as submissions.INDEPENDENCE, word for word (tested).
export const RULES = [
  "The fee pays for the check, never for the grade.",
  "A result that finds a fault is published in the same place and the same form as one that finds none.",
  "Nobody sees a result before it is published, and nobody can pay to change it, hide it or take it down.",
  "Paying moves a check to the front of the line and marks it in gold as a commissioned check. It changes nothing else: not the test, not the rubric, not the ranking, not the result.",
];
const RESOURCE = `${SITE}/x402/check`;
const HOST = /^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$/;
const OPTS = {
  priceUsdc: FEE,
  resource: RESOURCE,
  // Kept under 500 characters: Coinbase's facilitator rejects a longer description (its validator said so
  // on 12/16/26, when this ran to 584), and a rejected description means a rejected payment.
  description: "Order an independent paid check of one x402 service: send ?host=<its hostname> " +
    "(optional &route=<its cheapest paid URL>). We buy from it with our own money, compare what it charged " +
    "and returned with its quote, and publish the result whatever it is. The fee pays for the check, never " +
    "for the grade. Only test calls that cost " + CAP + " or less are bought; a dearer service is refused, not " +
    "charged. A check is dated: order again any time for a fresh one.",
  discovery: { method: "GET", queryParams: { host: "api.example.com" }, required: ["host"],
               output: { ordered: true, host: "api.example.com", fee_usdc: 1,
                         result: `${SITE}/s/api.example.com`, status: `${SITE}/submit` } },
};
// The full check has its own quote. Its resource carries ?plan=full so a directory that lists routes by
// address keeps two listings, one for each price, and the $1 listing is never overwritten by a $5 one.
// Under 500 characters, like the one above (tested).
const FULL_OPTS = {
  priceUsdc: FULL_FEE,
  resource: `${RESOURCE}?plan=full`,
  description: "Order a full check of one x402 service for $" + FULL_FEE + ": send ?host=<its hostname>&plan=full. We test " +
    "up to " + FULL_ROUTES + " routes with our own money, two calls each: a normal input and one wrong on purpose. " +
    "One free re-test after a fix, a second check at day " + FRESH_DAYS + " so it counts as current for " +
    FULL_FRESH_DAYS + " days, and a demand report. Bought ahead of $" + FEE + " orders. The result is published whatever " +
    "it is. The fee pays for the check, never for the grade. Only test calls that cost " + CAP + " or less are bought.",
  discovery: { method: "GET", queryParams: { host: "api.example.com", plan: "full" }, required: ["host", "plan"],
               output: { ordered: true, host: "api.example.com", plan: "full", fee_usdc: FULL_FEE,
                         current_for_days: FULL_FRESH_DAYS,
                         result: `${SITE}/s/api.example.com`, status: `${SITE}/submit` } },
};
const PLANS = { quick: OPTS, full: FULL_OPTS };
const SRC = /^[a-z0-9_-]{1,24}$/;

function wanted(req) {
  const url = new URL(req.url, SITE);
  let body = req.body;
  if (typeof body === "string") { try { body = JSON.parse(body); } catch { body = null; } }
  const pick = (k) => String((body && typeof body === "object" && body[k]) || url.searchParams.get(k) || "").trim();
  let host = pick("host").toLowerCase();
  // People paste URLs. Take the hostname out of one rather than refusing it.
  if (/^https?:\/\//.test(host)) { try { host = new URL(host).hostname.toLowerCase(); } catch { /* judged below */ } }
  const src = pick("src");
  return { host, route: pick("route"), plan: pick("plan").toLowerCase(), src: SRC.test(src) ? src : "" };
}

export default async function handler(req, res) {
  if (methodGuard(req, res, ["GET", "POST", "HEAD"])) return;
  cors(res);
  const payment = readPayment(req);
  const { host, route, plan: asked, src } = wanted(req);

  // A plan we do not sell is refused before anything else is read, and never charged.
  if (asked && !Object.hasOwn(PLANS, asked)) {
    return res.status(400).json({ error: "plan must be quick or full", got: asked.slice(0, 40),
                                  plans: { quick: `$${FEE}, the default`, full: `$${FULL_FEE}` },
                                  note: "Bad requests return 400 and are never charged." });
  }
  const plan = asked || "quick";
  const full = plan === "full";
  const opts = PLANS[plan];          // the quote, the verify and the settle all use the same one

  if (!host) {
    if (!payment && canSettle()) return challenge(res, opts);
    return res.status(400).json({ error: "missing host", usage: `${RESOURCE}?host=api.example.com`,
                                  note: "Bad requests return 400 and are never charged." });
  }
  if (!HOST.test(host) || host === "whatagentsbuy.com" || host.endsWith(".whatagentsbuy.com")) {
    return res.status(400).json({ error: "host must be the bare hostname of the service to check",
                                  got: host.slice(0, 120), example: "api.example.com",
                                  note: "Bad requests return 400 and are never charged." });
  }
  let routeUrl = null;
  if (route) {
    try {
      const u = new URL(route);
      if (u.protocol !== "https:" || u.hostname.toLowerCase() !== host || route.length > 300) throw new Error("x");
      routeUrl = u.toString();
    } catch {
      return res.status(400).json({ error: "route must be an https URL on that host, 300 characters or fewer",
                                    note: "Bad requests return 400 and are never charged." });
    }
  }
  if (!canSettle()) {
    return res.status(503).json({ error: "paid orders are switched off right now", not_charged: true,
                                  instead: `${SITE}/submit` });
  }

  // Refuse, before any money moves, a service we would not buy from: one whose cheapest listed
  // call costs more than the cap. Tolerant on purpose: if our own index cannot be read, or the
  // host is not in it, the order goes ahead and the cap is applied when the call is bought.
  let cheapest = null;
  try {
    const index = await siteJson("/api/search-index.json");
    const item = (index.items || []).find((i) => i.t === "host" && String(i.label || "").toLowerCase() === host);
    if (item && typeof item.price === "number") cheapest = item.price;
  } catch { /* judged at purchase time instead */ }
  if (cheapest !== null && cheapest > MAX_TEST) {
    return res.status(400).json({
      error: "its cheapest listed call costs more than we buy",
      host, cheapest_listed_call_usdc: cheapest, max_test_call_usdc: MAX_TEST,
      note: "We only buy test calls that cost " + CAP + " or less, so this service is not checked for now. Not charged.",
    });
  }

  const v = await verify(payment, opts);
  if (!v.ok) return challenge(res, opts, payment ? v.reason : undefined);

  // Write the order down first. `task` carries what ties it to the chain: the authorization's
  // nonce now, the transaction once it settles. fees.py reads these rows back.
  const base = { surface: "x402", method: "paid_check", tool: "paid_check", host,
                 client: "x402-check", client_kind: "payer",
                 ua: String(req.headers["user-agent"] || "").slice(0, 220) };
  // The plan and the source sit BEFORE the route, which is the one part of this string a caller writes
  // freely: fees.py reads them only from the text ahead of `|route:`, so a route cannot forge either.
  const ref = `payer:${String(v.payer || "").toLowerCase()}|nonce:${payment.nonce}` + (full ? "|plan:full" : "")
    + (src ? `|src:${src}` : "") + (routeUrl ? `|route:${routeUrl}` : "");
  if (!(await storeEvent({ ...base, status: "pending", ok: true, task: ref }))) {
    return res.status(503).json({ error: "could not record the order, so nothing was charged",
                                  not_charged: true, retry: "in a minute, or use " + `${SITE}/submit` });
  }

  const paid = await settle(payment, opts);
  if (!paid.ok) {
    await storeEvent({ ...base, status: "settle_failed", ok: false, task: ref, err: String(paid.reason).slice(0, 300) });
    return challenge(res, opts, paid.reason);
  }
  // Best effort: the pending row plus the transfer on chain already tie this payer to this host.
  await storeEvent({ ...base, status: "paid", ok: true, task: `tx:${paid.txHash}|via:${paid.via || ""}|${ref}` });
  console.log(`[check-order] host=${host} tx=${paid.txHash} payer=${paid.payer}` + (full ? " plan=full" : "") + (src ? ` src=${src}` : ""));

  // Has this service been checked before? Then this order is a re-check, and the payer is told the
  // earlier result stays up. Read after the money has settled and never allowed to change the answer:
  // if our own queue file cannot be read, the order simply does not say.
  let last = null;
  try {
    const queue = (await siteJson("/api/submissions.json", 0)).queue || [];   // a paid order is rare: always read the current queue
    const row = queue.find((q) => (q.hosts || []).includes(host) && typeof q.checked_days_ago === "number");
    if (row) last = { last_checked: row.bought, days_ago: row.checked_days_ago, earlier_result: row.result || row.page };
  } catch { /* not knowing is fine */ }

  receipt(res, paid);
  res.setHeader("cache-control", "no-store");
  return res.status(200).json({
    ordered: true,
    host,
    route: routeUrl,
    fee_usdc: full ? FULL_FEE : FEE,
    plan,
    ...(full ? { includes: FULL_INCLUDES } : {}),
    current_for_days: full ? FULL_FRESH_DAYS : FRESH_DAYS,
    paid: { settled: true, tx: paid.txHash, payer: paid.payer, network: NETWORK, facilitator: paid.via || null, ...(paid.listing ? { listing: paid.listing } : {}), ...(paid.tried ? { tried: paid.tried } : {}) },
    what_happens_next: full ? [
      "Your payment is read on Base and tied to this host. You do not need to file anything else.",
      "Full checks are bought ahead of $" + FEE + " orders, in the order they paid. The aim is the same day for the first purchase. A person runs every purchase, so that is an aim and not a guarantee.",
      "We buy from up to " + FULL_ROUTES + " routes of the service with our own money, two calls on each: one with a normal input and one that is wrong on purpose. We compare each charge and each answer with what was quoted, and publish the result.",
      "If the check finds a fault and you fix it, ask for the free re-test at " + SITE + "/contact (agents: POST to " + SITE + "/api/contact) and name this host. Both results stay on the page.",
      "A second check is run at day " + FRESH_DAYS + ", and the result counts as current for " + FULL_FRESH_DAYS + " days.",
    ] : [
      "Your payment is read on Base and tied to this host. You do not need to file anything else.",
      "Paid checks are bought first, in the order they paid. The aim is the same day. A person runs every purchase, so that is an aim and not a guarantee.",
      "We buy from the service with our own money, compare the charge and the answer with what it quoted, and publish the result.",
    ],
    queue_order: QUEUE_ORDER,
    result: `${SITE}/s/${host}`,
    status: `${SITE}/submit`,
    until_then: "A person enters each order in the public queue, usually the same day. Until that is done the " +
      "queue does not show it and the result address may not exist yet. Your transaction hash is the proof of " +
      "this order in the meantime, and you do not need to pay or order again.",
    ...(last ? { recheck: last } : {}),
    when_the_result_is_posted: {
      page: `${SITE}/s/${host}`,
      cite: `Independently checked by What Agents Buy: ${SITE}/s/${host}`,
      badge: `${SITE}/badge/${host}.svg`,
      note: "The page shows the result as it is, good or bad. The line and the badge link to it, and the badge " +
        "shows only the date of the check. All three exist once the result is posted. Because this check was " +
        "paid for, it is marked in gold as a commissioned check, whatever it finds.",
    },
    renewal: full ? FULL_RENEWAL : RENEWAL,
    rules: RULES,
    ...(full ? { never_sold: NEVER_SOLD } : {}),
    max_test_call_usdc: MAX_TEST,
    terms: "The fee pays for the check, never for the grade. The result is published whatever it is, " +
      "including a service that is down or will not take payment. " +
      "Only test calls that cost " + CAP + " or less are bought.",
    more_detail: "Optional: add the cheapest real test call and what makes the answer checkable at " +
      "https://github.com/neilkpatel/whatagentsbuy/issues/new?template=seller-submission.yml and paste " +
      `this transaction hash (${paid.txHash}) in the fee field.`,
  });
}
