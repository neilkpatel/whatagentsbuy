// Remote MCP server for What Agents Buy.
//
//   claude mcp add --transport http whatagentsbuy https://whatagentsbuy.com/mcp
//
// Streamable HTTP, stateless: every POST is a self-contained JSON-RPC message
// and we hold no session. That suits a serverless function, which may not be the
// same instance twice, and it means there is no session to expire or leak.
//
// Implemented directly rather than through the SDK. The stateless subset is
// small, and a dependency-free function cold-starts faster, which matters when
// an agent is waiting on a tool call.
//
// No auth and no payment. The whole point of this site is that the measurements
// are free to check; putting a paywall in front of the agent-facing surface
// would be the opposite of the argument it makes.

import { siteJson } from "./_x402.js";
import { createHash } from "crypto";

// One seller, two spellings. Our data files key a seller by the name it is filed under, which for some is
// "www.x.com", while callers (and normHost) use the bare name. Until 12/17/26 every lookup compared the two
// strings exactly, so all 82 sellers filed under www. answered "no data" to every tool.
const bareHost = (h) => String(h || "").toLowerCase().replace(/^www\./, "");
const sameHost = (a, b) => bareHost(a) === bareHost(b);
const sellerOf = (pf, host) => {
  const s = (pf && pf.sellers) || {}, b = bareHost(host);
  return s[host] || s[b] || s["www." + b] || null;
};

// Read the body ourselves. Vercel's platform parser rejects malformed JSON with
// an opaque empty 400 before our handler runs, so a client that sends slightly
// bad JSON never sees a proper JSON-RPC parse error. With the parser off we read
// the raw stream, cap its size, and emit our own -32700.
export const config = { api: { bodyParser: false } };

const SERVER = { name: "whatagentsbuy", version: "1.1.0" };
// Protocol versions this server actually implements, newest first. initialize
// used to echo whatever the client named, so a fictitious "2099-01-01" came
// back as the negotiated version (2026-09-09 evaluation, M4). Per the spec: if
// the client's version is one we speak, answer with it; otherwise answer with
// the newest we support and let the client decide whether it can proceed.
const SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const FALLBACK_PROTOCOL = SUPPORTED_PROTOCOLS[0];
export function negotiateProtocol(requested) {
  const r = typeof requested === "string" ? requested.trim() : "";
  return SUPPORTED_PROTOCOLS.includes(r) ? r : FALLBACK_PROTOCOL;
}

// JSON-RPC is tiny; even a large legal batch is a few KB. Anything past this is a
// mistake or an attempt to make us buffer, so we refuse it before allocating.
const MAX_BODY_BYTES = 1_000_000;
const MAX_BATCH = 50;

// Read and size-cap the raw request body. Honours an already-parsed req.body if a
// runtime provides one, so this stays correct even if the parser is re-enabled.
async function readRawBody(req, maxBytes = MAX_BODY_BYTES) {
  const tooLarge = () => { const e = new Error("request body too large"); e.code = "TOO_LARGE"; return e; };
  // Cap what the platform already read, not just what we stream ourselves.
  // `export const config = { api: { bodyParser: false } }` is a Next.js setting;
  // on Vercel's plain Node runtime the body still arrives pre-parsed, so the
  // stream cap below never ran in production and a 2MB body sailed through
  // (measured against the live server 2026-09-17). Check the declared length
  // first, then the parsed body, then the stream.
  const declared = Number((req.headers && req.headers["content-length"]) || 0);
  if (declared > maxBytes) throw tooLarge();
  if (req.body !== undefined && req.body !== null) {
    const s = typeof req.body === "string" ? req.body : JSON.stringify(req.body);
    if (s && Buffer.byteLength(s) > maxBytes) throw tooLarge();
    return req.body;
  }
  const chunks = [];
  let n = 0;
  for await (const chunk of req) {
    n += chunk.length;
    if (n > maxBytes) throw tooLarge();
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

const TOOLS = [
  {
    name: "find_api",
    title: "Find a payable API for a task",
    description:
      "USE WHEN you need an API that does something and want payable options. Searches the whole x402 market " +
      "for what you describe and returns a ranked, pre-vetted shortlist, proven-accurate sellers first, then " +
      "payment-safety, then price. Covers every reachable endpoint, not just ones we have bought from. Next " +
      "step: check_before_paying on your pick, then read the payTo from the live 402 and sign against it.",
    inputSchema: {
      type: "object",
      properties: {
        task: { type: "string", description: "What you need, in words or keywords, e.g. 'validate an email address', 'BTC price', 'geocode an address'" },
        max_price_usdc: { type: "number", description: "Optional ceiling on the per-call price in USDC" },
        min_reliability: { type: "integer", description: "Optional floor on the reliability score 0-100 (default 0 = no floor; the whole reachable market)" },
        limit: { type: "integer", description: "How many results (default 8, max 25)" },
        allowed_verdicts: {
          type: "array", items: { type: "string", enum: ["CLEAR", "HOLD", "ABORT", "UNRATED"] },
          description: "Optional policy filter: only return sellers whose current preflight verdict is in this list, e.g. [\"CLEAR\"]. Default: no filter, every result carries its verdict so you can decide.",
        },
      },
      required: ["task"],
    },
  },
  {
    name: "check_before_paying",
    title: "The one check before your agent pays",
    description:
      "USE WHEN your agent is about to pay an x402 API and you want to know if it is safe and worth it. " +
      "Returns one verdict for a URL or host in the `verdict` field (gate on that; `light` is the same decision " +
      "as a colour, for display): CLEAR (nothing alarming), HOLD (pay " +
      "but resolve the reasons), ABORT (do not pay without checking the live 402), UNRATED (no data). Also " +
      "returns a confidence tier (verified = a payment to this seller settled AND produced a gradeable result, checked = free probe measured) and its " +
      "payment history. Folds live price and payTo honesty, phantom paywalls, delivery receipts, and the " +
      "wash/real-demand read into that one light. Pass detail:true for the full read. Whatever it says, still " +
      "read the payTo and amount out of the live 402 and sign against those. (Formerly named preflight.)",
    inputSchema: {
      type: "object",
      properties: {
        url: { type: "string", description: "Full URL or bare hostname, e.g. https://blockrun.ai/api/v1/exa/search or blockrun.ai" },
        detail: { type: "boolean", description: "Include the full payment-safety detail (live-402 honesty, demand shape, grades). Default false." },
      },
      required: ["url"],
    },
  },
  {
    name: "look_up_seller",
    title: "Everything known about one seller",
    description:
      "USE WHEN you have a specific seller host and want its full track record. Returns every grade earned by " +
      "actually paying it, what was quoted versus charged, whether goods arrived, its settlement volume, and " +
      "its Organic Demand Score with the demand-shape read (is the volume real independent demand, or one " +
      "wallet supplying almost all of it). The deep dossier on one seller; for a quick go/no-go before paying, " +
      "use check_before_paying instead. (Formerly named get_service.)",
    inputSchema: {
      type: "object",
      properties: {
        host: { type: "string", description: "Hostname, e.g. blockrun.ai or api.bitrefill.com" },
      },
      required: ["host"],
    },
  },
  {
    name: "rank_sellers",
    title: "The leaderboard: biggest, or most real",
    description:
      "USE WHEN you want a ranked list of sellers across the market. by='revenue' ranks by raw USDC received " +
      "(who is busy); by='real_demand' ranks by Organic Demand Score (whose money comes from many independent " +
      "wallets rather than one wallet supplying almost all of it). The two disagree often, and the disagreement is the point. " +
      "For accuracy ranking within an objective category, use rank_by_accuracy. (Formerly named top_services.)",
    inputSchema: {
      type: "object",
      properties: {
        by: { type: "string", enum: ["revenue", "real_demand"], default: "revenue" },
        limit: { type: "integer", default: 10, minimum: 1, maximum: 50 },
      },
    },
  },
  {
    name: "rank_by_accuracy",
    title: "Who returns the most accurate value in a category",
    description:
      "USE WHEN a category has an objective right answer (crypto-price, fx-rate, gas-price, " +
      "wallet-balance, weather) and you want the sellers we PAID ranked by how close their returned value was " +
      "to a primary source that cannot be a reseller (exchange median, chain balanceOf, ECB rates). " +
      "Top rows are the cheapest accurate sellers. Every row carries the day it was measured: this is a dated " +
      "sample, not a live reading. Call with no category to list the available ones. (Formerly " +
      "named most_accurate.)",
    inputSchema: {
      type: "object",
      properties: {
        category: { type: "string", description: "One of: crypto-price, fx-rate, gas-price, wallet-balance, weather. Omit to list categories." },
        limit: { type: "integer", description: "How many results (default 10, max 50)" },
      },
    },
  },
  {
    name: "market_size",
    title: "How big is the x402 market",
    description:
      "USE WHEN asked how big x402 is, whether it is growing, or what settled recently. Returns both what " +
      "actually settled on Base over the last day (from chain logs, per tracked seller) and the live market " +
      "pulse (24h volume and payments with day-over-day change, a 7-day series, and stablecoin circulation). " +
      "All measured from chain, not registry counters, which are not demand and can be bought. (Merges the " +
      "former market_summary and market_pulse.)",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "known_payment_traps",
    title: "How agents lose money paying APIs",
    description:
      "USE WHEN writing payment code, or before trusting an unfamiliar seller. The field notes: each is a " +
      "specific way an agent paying an API loses money or is misled, what it cost to learn, and what to do " +
      "instead. (Formerly named list_traps.)",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "Optional filter, e.g. 'price', 'delivery'" },
      },
    },
  },
];

export const GRADE_ORDER = ["A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-", "F"];
export const rank = (g) => {
  const i = GRADE_ORDER.indexOf((g || "").toUpperCase());
  return i === -1 ? 99 : i;
};

// Which accuracy category (if any) a find_api task is asking for. Accuracy is
// graded per category, so a crypto-price grade must not boost or badge an
// email-validation result. Returns null for tasks with no ground truth, so no
// accuracy claim is attached there. Keywords mirror the graded categories.
const ACCURACY_CATEGORY_RULES = [
  ["crypto-price", ["btc", "eth", "bitcoin", "ethereum", "crypto price", "token price", "coin price", "spot price", "price feed", "coingecko"]],
  ["stock-price", ["stock", "aapl", "ticker", "equity", "share price", "stock quote"]],
  ["fx-rate", ["fx rate", "exchange rate", "forex", "eur/usd", "currency rate", "fiat rate"]],
  ["gas-price", ["gas price", "gas fee", "gwei", "base fee", "basefee", "gas oracle"]],
  ["wallet-balance", ["wallet balance", "token balance", "erc20 balance", "erc-20 balance", "balanceof", "address balance"]],
  ["weather", ["weather", "forecast", "temperature", "open-meteo", "meteo"]],
];
export function accuracyCategoryOf(task) {
  const t = String(task || "").toLowerCase();
  for (const [cat, kws] of ACCURACY_CATEGORY_RULES) {
    if (kws.some((k) => t.includes(k))) return cat;
  }
  return null;
}

// Normalize a URL or bare hostname to the host key our data is keyed by.
// Exported for unit tests: a bug here silently looks up the wrong seller.
export function normHost(raw) {
  // Normalize BEFORE testing for a scheme. " https://evil.example" used to skip
  // URL parsing entirely (the scheme regex saw the leading space in the RAW
  // string while the trim only touched a copy), come back as host "https:", and
  // silently turn a known ABORT into UNRATED. Parse the trimmed string, and let
  // the URL parser strip credentials and ports so every equivalent spelling of
  // a seller resolves to the same host. Only www. is folded; distinct
  // subdomains stay distinct on purpose.
  const s = String(raw || "").trim();
  try {
    return new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(s) ? s : "https://" + s)
      .hostname.toLowerCase().replace(/^www\./, "");
  } catch {
    return s.toLowerCase().replace(/^www\./, "").split("/")[0].split(":")[0];
  }
}

// The client FAMILY from the User-Agent (e.g. "cline", "claude-code", "python",
// "node", "curl"), lowercased and stripped to a short token. This is software
// identity, not a person or an IP, and it is the only per-call signal a stateless
// server has for "which agents actually call this". Deliberately coarse: the token
// before the first "/" or space, so no versions, no full header, nothing to track a
// caller by. Exported so a bug that logs the wrong thing is caught by a test.
export function clientToken(ua) {
  const first = String(ua || "").trim().split(/[\s/]/)[0].toLowerCase();
  return first.replace(/[^a-z0-9._-]/g, "").slice(0, 24) || "unknown";
}

// Shared: the detailed payment-safety read for one host (probe honesty,
// warnings, grades, demand). Used by preflight(detail:true) and the
// check_before_paying alias, so there is one source of truth.
async function paymentSafetyDetail(host, fetchJson) {
  const [probe, ratings, board] = await Promise.all([
    fetchJson("/api/probe.json"),
    fetchJson("/api/ratings.json"),
    fetchJson("/api/leaderboard.json"),
  ]);
  const p = (probe.origins || []).find((o) => sameHost(o.host, host)) || null;
  const grades = (ratings.ratings || []).filter((r) => sameHost(r.service, host));
  const lb = (board.rows || []).find((r) => sameHost(r.host, host)) || null;
  const warnings = [];
  if (!p) {
    warnings.push(
      "We have no live check for this host. It was either silent when we last swept the whole " +
      "directory, or it is not listed in it. Absence is not a bad sign by itself, but nothing here " +
      "has been verified.");
  } else {
    // Tri-state fields: false is a MEASURED mismatch, true a measured match,
    // null means the probe never captured a comparable pair. A null must not
    // read as a mismatch (that would be an accusation nobody measured) and
    // must not read as a match either.
    if (p.payto_matches_listing === false) {
      // Name the route and both addresses. A seller reading this about itself has to be able to act on it:
      // on 12/17/26 one ran the check on itself six times and could not tell which of its routes was meant.
      const mm = Array.isArray(p.payto_mismatches) ? p.payto_mismatches.slice(0, 3) : [];
      const where = mm.length
        ? " Routes: " + mm.map((x) => `${x.url} quotes ${(x.live || []).join(" or ")}, the directory lists ` +
            `${(x.listed || []).join(" or ")}`).join("; ") + "." +
          (p.payto_routes_compared != null
            ? ` ${p.payto_routes_matching} of ${p.payto_routes_compared} compared routes agree with the directory.`
            : "")
        : "";
      if (p.payto_explained) {
        // Backed by the seller's own catalogue or by its other routes: a wallet change, not an alarm (12/17/26).
        warnings.push(
          "Its live payment address differs from its directory listing on at least one route, but " +
          ({ routes: "its other routes still match their listings",
             catalogue: "its own published catalogue names the live address",
             both: "its own published catalogue names the live address and its other routes still match" }[p.payto_explained] ||
            "the difference is backed by its own data") +
          ". That is what a wallet change looks like. Read the payTo out of the live 402 and confirm it before " +
          "signing anything." + where);
      } else warnings.push(
        "CRITICAL: its live payment address does not match the address the directory lists for it. " +
        "Money would go somewhere the catalogue does not name. Read the payTo out of the live 402 " +
        "and confirm it before signing anything." + where +
        " The two directories we read (Coinbase's and PayAI's) refresh a listing only when a payment settles " +
        "there, so a seller that has changed wallets reads this way until one settles at the new address. " +
        "This check cannot tell that from a redirected payment, which is why it stops you.");
    }
    if (p.price_matches_listing === false)
      warnings.push(
        `Its live quote disagrees with its listing: ${JSON.stringify(p.price_mismatches?.slice(0, 2) || [])}. ` +
        "Budget from the live 402, never from the listing.");
    if (p.payto_matches_listing == null || p.price_matches_listing == null)
      warnings.push(
        "Not every safety signal could be measured on the free probe" +
        (p.payto_matches_listing == null ? " (live payment address unverified vs the listing)" : "") +
        (p.price_matches_listing == null ? " (live price unverified vs the listing)" : "") +
        ". Unmeasured is unknown, not clean: read the payTo and amount from the live 402.");
    if (p.phantom_paywall)
      warnings.push(
        "It quotes a price for a route that cannot exist, so a price alone is not evidence the " +
        "endpoint is real.");
    if (p.endpoints_checked && p.returns_402_unpaid < p.endpoints_checked)
      warnings.push(
        `${p.endpoints_checked - p.returns_402_unpaid} of ${p.endpoints_checked} checked endpoints ` +
        "did not return a 402 when called unpaid.");
  }
  if (lb?.demand === "one wallet")
    warnings.push("Almost all of its revenue comes from a single wallet, so its volume is not evidence of broad demand.");
  if (lb?.demand === "seller-funded")
    warnings.push("Most of its revenue came from wallets it sent USDC to before they paid it, so its volume " +
      "is not evidence of demand.");
  return {
    checked_live: Boolean(p),
    warnings,
    live_check: p && {
      answered: p.answered, endpoints_checked: p.endpoints_checked,
      returns_402_unpaid: p.returns_402_unpaid, price_matches_listing: p.price_matches_listing,
      payto_matches_listing: p.payto_matches_listing, phantom_paywall: p.phantom_paywall,
      payto_routes_compared: p.payto_routes_compared ?? null, payto_routes_matching: p.payto_routes_matching ?? null,
      payto_mismatches: p.payto_mismatches || [], payto_explained: p.payto_explained || null,
      median_ms: p.median_ms, free_tier: p.free_tier,
    },
    grades_we_earned_by_paying: grades.map((g) => ({
      grade: g.grade, behaviour: g.graded_on, verdict: g.verdict,
      quoted: g.quoted, charged: g.charged, delivered: g.delivered, url: g.url,
    })),
    demand: lb && {
      usdc_received_24h: lb.usdc_received, paying_wallets: lb.paying_wallets,
      demand_shape: lb.demand, organic_demand_score: lb.organic_demand_score,
      top_buyer_share: lb.top_buyer_share, repeat_buyers: lb.repeat_buyers,
    },
    as_of: probe.generated,
  };
}


// fetchJson is injectable so tests can drive runTool with fixtures, no network.
// Advertised outcome-named tools -> the existing handler that does the work.
// The menu (TOOLS) shows the clean, outcome-named set; every old name still
// resolves here, so nothing that indexed the old names breaks. See the tool guide
// at /mcp for which tool does which job.
const TOOL_ALIASES = {
  check_before_paying: "preflight",   // "is it safe to pay this?"
  look_up_seller: "get_service",      // "what do you know about this seller?"
  rank_sellers: "top_services",       // "who's best, by revenue or real demand?"
  rank_by_accuracy: "most_accurate",  // "who returns the most accurate value in a category?"
  known_payment_traps: "list_traps",  // "how do agents lose money here?"
  is_volume_real: "is_organic",       // folded into look_up_seller; alias kept callable
};

// A caller mistake used to be silently repaired into a valid request:
// max_price_usdc:"oops" became "no ceiling", by:"bananas" became revenue, url:123
// became host 0.0.0.123 (2026-09-09 evaluation, M3). Removing a budget
// constraint by accident is the worst of these. Validate against the schema we
// publish and say which field is wrong. Keyed by advertised name AND internal
// name so every alias is covered; tools without a schema are not validated.
const SCHEMA_BY_TOOL = {};
for (const t of TOOLS) {
  SCHEMA_BY_TOOL[t.name] = t.inputSchema;
  SCHEMA_BY_TOOL[TOOL_ALIASES[t.name] || t.name] = t.inputSchema;
}
export class InputError extends Error {
  constructor(field, why) {
    super(`invalid argument ${field}: ${why}`);
    this.field = field;
    this.input_error = true;
  }
}
const describeVal = (v) => Array.isArray(v) ? "an array" : v === null ? "null"
  : typeof v === "string" ? `string ${JSON.stringify(v.slice(0, 40))}` : `${typeof v} ${JSON.stringify(v)}`;
export function validateArgs(name, args) {
  const schema = SCHEMA_BY_TOOL[TOOL_ALIASES[name] || name];
  if (!schema) return;
  if (args !== undefined && args !== null && (typeof args !== "object" || Array.isArray(args)))
    throw new InputError("arguments", `expected an object, got ${describeVal(args)}`);
  const a = args || {};
  for (const req of schema.required || [])
    if (a[req] === undefined || a[req] === null || a[req] === "") throw new InputError(req, "is required");
  for (const [k, spec] of Object.entries(schema.properties || {})) {
    const v = a[k];
    if (v === undefined || v === null) continue;
    const bad = (why) => { throw new InputError(k, `${why}, got ${describeVal(v)}`); };
    const t = spec.type;
    if (t === "number" && !(typeof v === "number" && Number.isFinite(v))) bad("expected a number");
    if (t === "integer" && !Number.isInteger(v)) bad("expected an integer");
    if (t === "string" && typeof v !== "string") bad("expected a string");
    if (t === "boolean" && typeof v !== "boolean") bad("expected a boolean");
    if (t === "array" && !Array.isArray(v)) bad("expected an array");
    if (spec.enum && !spec.enum.includes(v)) bad(`expected one of ${spec.enum.join(", ")}`);
    if (spec.minimum !== undefined && v < spec.minimum) bad(`must be at least ${spec.minimum}`);
    if (spec.maximum !== undefined && v > spec.maximum) bad(`must be at most ${spec.maximum}`);
    if (spec.items?.enum && Array.isArray(v))
      for (const x of v) if (!spec.items.enum.includes(x)) bad(`every item must be one of ${spec.items.enum.join(", ")}`);
  }
}

const PF_LABEL = { green: "CLEAR", yellow: "HOLD", red: "ABORT", gray: "UNRATED" };

export async function runTool(name, args, fetchJson = siteJson) {
  const a = args || {};
  name = TOOL_ALIASES[name] || name;
  validateArgs(name, a);

  // market_size merges the two old market tools into one call: what actually
  // settled (market_summary) plus the live market pulse (market_pulse).
  if (name === "market_size") {
    const [summary, pulse] = await Promise.all([
      runTool("market_summary", {}, fetchJson).catch(() => null),
      runTool("market_pulse", {}, fetchJson).catch(() => null),
    ]);
    return { settled_last_day: summary, live_pulse: pulse };
  }

  if (name === "get_service") {
    const host = String(a.host || "").trim().toLowerCase();
    if (!host) throw new Error("host is required");
    const [ratings, board, pf] = await Promise.all([
      fetchJson("/api/ratings.json"),
      fetchJson("/api/leaderboard.json"),
      fetchJson("/api/preflight.json").catch(() => ({ sellers: {} })),
    ]);
    const grades = (ratings.ratings || []).filter(
      (r) => sameHost(r.service, host)
    );
    const lb = (board.rows || []).find((r) => sameHost(r.host, host)) || null;
    // The same record check_before_paying answers from. Until 12/17/26 this tool read only the letter
    // grades and the leaderboard, so a seller we had paid three times and that check_before_paying
    // called "verified" came back here as "Never bought from": two tools, two answers, one seller.
    const v = sellerOf(pf, host);
    const LIGHT = { green: "CLEAR", yellow: "HOLD", red: "ABORT", gray: "UNRATED" };
    const pre = v ? {
      verdict: LIGHT[v.light] || "UNRATED",
      confidence: v.confidence || (v.receipts ? "verified" : v.checked_live ? "checked" : "unproven"),
      confidence_basis: v.confidence_basis || null,
      as_of: pf.generated || null,
      more: "check_before_paying gives the reasons behind this verdict",
    } : null;
    const paidFor = v && (v.settled_payments || 0) > 0 ? {
      times_paid: (v.history && v.history.times_paid) || v.settled_payments,
      delivered_in_full: v.delivered || 0,
      graded_accurate: v.accurate || 0,
      disputed: v.disputes || 0,
      first_paid: (v.history && v.history.first_paid) || null,
      last_paid: (v.history && v.history.last_paid) || null,
      last_result: (v.history && v.history.last_verdict) || null,
    } : null;
    const page = v && v.page ? `https://whatagentsbuy.com/s/${v.host || host}` : null;
    const writeUp = v && v.published_check ? { ...v.published_check,
      note: "Our published check of this seller. A finding in the write-up may not be reflected in a grade." } : null;
    if (!grades.length && !lb && !paidFor && !writeUp) {
      return {
        found: false,
        host,
        note: "Never bought from and no settlement measured. Absence of a grade is not a bad grade.",
        pre_payment_check: pre,
        seller_page: page,
      };
    }
    return {
      found: true,
      host,
      our_test_purchases: paidFor,
      published_check: writeUp,
      pre_payment_check: pre,
      seller_page: page,
      grades: grades.map((g) => ({
        grade: g.grade,
        behaviour_graded: g.graded_on,
        verdict: g.verdict,
        quoted: g.quoted,
        charged: g.charged,
        delivered: g.delivered,
        date: g.date,
        finding: g.title,
        url: g.url,
      })),
      settlement: lb && {
        usdc_received_24h: lb.usdc_received,
        payments: lb.settlements,
        paying_wallets: lb.paying_wallets,
        repeat_buyers: lb.repeat_buyers,
        top_buyer_share: lb.top_buyer_share,
        demand_shape: lb.demand,
        organic_demand_score: lb.organic_demand_score,
        organic_demand_parts: lb.organic_demand_parts,
      },
      how_to_read:
        "A grade covers one named behaviour, not a vendor, so one service can hold two. " +
        "Organic Demand Score measures shape and not honesty: read it beside top_buyer_share, " +
        "because a wash trader would optimise exactly the quantities it rewards. " +
        "our_test_purchases counts calls we paid for ourselves and what came back; a seller can have those " +
        "and no letter grade, because a letter grade is only issued for a named finding.",
    };
  }

  if (name === "search_services") {
    const q = String(a.query || "").trim().toLowerCase();
    const ratings = await fetchJson("/api/ratings.json");
    let rows = (ratings.ratings || []).filter((r) =>
      [r.service, r.graded_on, r.title, r.verdict].join(" ").toLowerCase().includes(q)
    );
    if (a.min_grade) rows = rows.filter((r) => rank(r.grade) <= rank(a.min_grade));
    rows.sort((x, y) => rank(x.grade) - rank(y.grade));
    return {
      query: a.query,
      count: rows.length,
      results: rows.map((r) => ({
        host: r.service, grade: r.grade, behaviour_graded: r.graded_on,
        verdict: r.verdict, quoted: r.quoted, charged: r.charged, url: r.url,
      })),
    };
  }

  if (name === "top_services") {
    const by = (a.by === "organic_demand" || a.by === "real_demand") ? "organic_demand" : "revenue";
    const limit = Math.min(Math.max(parseInt(a.limit || 10, 10), 1), 50);
    const board = await fetchJson("/api/leaderboard.json");
    let rows = (board.rows || []).slice();
    if (by === "organic_demand") {
      rows = rows.filter((r) => r.organic_demand_score != null);
      rows.sort((x, y) => y.organic_demand_score - x.organic_demand_score);
    } else {
      rows.sort((x, y) => (y.usdc_received || 0) - (x.usdc_received || 0));
    }
    return {
      ranked_by: by,
      scope: board.scope || null,
      chains_measured: board.chains_measured || null,
      chain_note: board.chain_note || null,
      as_of: board.as_of,
      window: board.window,
      caveat:
        by === "revenue"
          ? "Money received is turnover, not profit or quality. Size is not evidence anyone wanted the product."
          : "High organic demand is not a clean bill of health. Read it beside top_buyer_share and the buyer count.",
      results: rows.slice(0, limit).map((r) => ({
        host: r.host, usdc_received: r.usdc_received, payments: r.settlements,
        paying_wallets: r.paying_wallets, top_buyer_share: r.top_buyer_share,
        demand_shape: r.demand, organic_demand_score: r.organic_demand_score,
        grades: r.grades,
      })),
    };
  }

  if (name === "is_organic") {
    const host = normHost(a.host || "");
    if (!host) throw new Error("host is required");
    const win = ["1d", "7d", "30d"].includes(a.window) ? a.window : "7d";
    const org = await fetchJson("/api/organic.json");
    const w = (org.windows || {})[win] || {};
    const row = (w.ranking || []).find((r) => normHost(r.host) === host);
    if (!row) {
      return {
        host, window: win, found: false,
        note:
          "This host has no measured on-chain settlement in this window, or it settles below the tracked " +
          "set, so there is nothing to rank. Absence here is not a grade.",
        market_wash_share_pct: w.wash_share_pct,
      };
    }
    let verdict;
    if (row.rank_gap <= -5)
      verdict = "inflated: ranks much higher by money than by real demand";
    else if (row.rank_gap >= 5)
      verdict = "underrated: real demand is stronger than its money rank suggests";
    else verdict = "consistent: its money rank and its demand rank roughly agree";
    return {
      host, window: win, found: true,
      verdict,
      inflated: row.inflated,
      organic_demand_score: row.organic_demand_score,
      score_parts: row.organic_demand_parts,
      confidence: row.confidence,
      money_rank: row.money_rank,
      demand_rank: row.demand_rank,
      usdc_received: row.usdc_received,
      paying_wallets: row.paying_wallets,
      top_buyer_share: row.top_buyer_share,
      market_wash_share_pct: w.wash_share_pct,
      caveat:
        "A low score is a flag, not a verdict: one large genuine customer looks identical to a wallet " +
        "paying itself, and nothing on chain separates them. Read the score beside top_buyer_share and the buyer count.",
    };
  }

  if (name === "list_traps") {
    const notes = await fetchJson("/api/field-notes.json");
    const q = String(a.query || "").trim().toLowerCase();
    let rows = notes.notes || notes.field_notes || [];
    if (q) rows = rows.filter((n) => JSON.stringify(n).toLowerCase().includes(q));
    return { count: rows.length, traps: rows };
  }

  if (name === "find_api") {
    const task = String(a.task || "").trim().toLowerCase();
    if (!task) throw new Error("task is required");
    const maxPrice = typeof a.max_price_usdc === "number" ? a.max_price_usdc : Infinity;
    // Default to NO floor: find_api advertises "covers every reachable endpoint",
    // so it must not silently hide the long tail below an arbitrary 70. Callers
    // that want only high-reliability sellers pass min_reliability themselves.
    const minRel = Number.isInteger(a.min_reliability) ? a.min_reliability : 0;
    const limit = Math.min(Math.max(parseInt(a.limit || 8, 10), 1), 25);

    const [cat, corpus, pf] = await Promise.all([
      fetchJson("/api/catalog.json"),
      fetchJson("/api/categories.json"),
      // The shortlist used to omit the seller's own HOLD, which only surfaced on
      // the next call (2026-09-09 evaluation, M2). Every result now carries its
      // verdict. Tolerant fetch: discovery must not fail if the verdict feed does.
      fetchJson("/api/preflight.json").catch(() => ({ sellers: {} })),
    ]);
    const pfs = (pf && pf.sellers) || {};
    const verdictOf = (host) => {
      const v = pfs[host] || pfs["www." + bareHost(host)] || pfs[bareHost(host)];
      if (!v) return { verdict: "UNRATED", light: "gray", confidence: "unproven", score: null };
      return {
        verdict: PF_LABEL[v.light] || String(v.light).toUpperCase(), light: v.light,
        confidence: v.confidence || (v.receipts ? "verified" : v.checked_live ? "checked" : "unproven"),
        score: v.score ?? null,
      };
    };
    const allowed = Array.isArray(a.allowed_verdicts) && a.allowed_verdicts.length
      ? new Set(a.allowed_verdicts) : null;
    // host -> its accuracy grade from the corpus. A seller we PAID and found
    // returns the correct number (vs a primary source) is worth far more than one
    // that merely responds, so these jump to the top of any matching search.
    const accurate = {};
    for (const [catName, c] of Object.entries(corpus.categories || {})) {
      for (const s of c.sellers || []) {
        if (s.verdict === "accurate" && !(s.host in accurate)) {
          accurate[s.host] = { category: catName, off_by: s.deviation, unit: c.unit, vs: c.metric };
        }
      }
    }
    // Accuracy is graded PER CATEGORY (crypto-price, stock-price, ...), so a
    // seller proven accurate at BTC/USD tells you nothing about its email
    // validator. Only honor the grade when THIS task is the same category it was
    // graded in; otherwise a host's crypto grade wrongly stamped every unrelated
    // endpoint "proven accurate" and jumped it to the top. taskCat is null for
    // tasks we have no accuracy ground truth for, so no boost is applied there.
    const taskCat = accuracyCategoryOf(task);
    // Score by task-word matches, boost accuracy-graded sellers, and dedup hosts
    // (keep each host's best-scoring endpoint), so the same seller never repeats.
    const words = task.split(/\s+/).filter((w) => w.length > 2);
    const byHost = {};
    for (const e of cat.endpoints || []) {
      if ((e.price_usdc ?? Infinity) > maxPrice) continue;
      if ((e.reliability ?? 0) < minRel) continue;
      const desc = (e.description || "").toLowerCase();
      let rel = 0;
      for (const w of words) if (desc.includes(w)) rel++;
      if (desc.includes(task)) rel += words.length;
      if (rel === 0) continue;
      const hostAcc = accurate[e.host];
      const acc = hostAcc && hostAcc.category === taskCat ? hostAcc : null;  // same-category only
      const score = rel + (acc ? 1000 : 0);          // proven-accurate ranks first
      const prev = byHost[e.host];
      if (!prev || score > prev.score) byHost[e.host] = { e, score, acc };
    }
    const scored = Object.values(byHost).sort((x, y) =>
      y.score - x.score ||
      (y.e.reliability || 0) - (x.e.reliability || 0) ||
      (x.e.price_usdc ?? 9e9) - (y.e.price_usdc ?? 9e9));

    const eligible = allowed ? scored.filter(({ e }) => allowed.has(verdictOf(e.host).verdict)) : scored;
    const results = eligible.slice(0, limit).map(({ e, acc }) => ({
      host: e.host, url: e.url, description: e.description,
      price_usdc: e.price_usdc, method: e.method, chains: e.chains,
      reliability: e.reliability,
      graded_accurate: acc ? { category: acc.category, off_by: acc.off_by, unit: acc.unit, vs: acc.vs } : null,
      price_honest: e.price_honest, payto_honest: e.payto_honest,
      grades_we_earned_by_paying: e.grades,
      // The verdict is aggregated at the HOST: a HOLD means something at this
      // seller underdelivered or looked wrong, not that this exact endpoint did.
      preflight: { ...verdictOf(e.host), scope: "host", as_of: (pf && pf.generated) || null },
    }));
    return {
      // Echoed back so a caller can tell which query a result belongs to, capped
      // so the response can never mirror a huge argument back at the network.
      task: typeof a.task === "string" && a.task.length > 500 ? a.task.slice(0, 500) + "..." : a.task,
      searched: (cat.endpoints || []).length,
      filters: { max_price_usdc: maxPrice === Infinity ? null : maxPrice, min_reliability: minRel,
                 allowed_verdicts: allowed ? [...allowed] : null },
      ranked_by: ["graded_accurate (same category as the task only)", "reliability", "price_usdc"],
      count: results.length,
      results,
      how_to_use:
        "Ranked by whether we PAID the seller and found it returns the correct value (graded_accurate, " +
        "against a primary source), then by reliability (a free payment-safety score), then price; price is " +
        "the LAST key, so a cheaper seller can rank below a more reliable one. Each result carries " +
        "preflight.verdict (CLEAR / HOLD / ABORT / UNRATED) with its confidence and age; pass " +
        "allowed_verdicts to filter by policy. Prefer a graded_accurate seller. Then call " +
        "check_before_paying(url) on your pick for the reasons, and read the amount and payTo out of the " +
        "live 402. For a whole category ranked by accuracy, use rank_by_accuracy.",
      as_of: cat.generated,
    };
  }

  if (name === "most_accurate") {
    const catName = String(a.category || "").trim().toLowerCase();
    const limit = Math.min(Math.max(parseInt(a.limit || 10, 10), 1), 50);
    const corpus = await fetchJson("/api/categories.json");
    const cats = corpus.categories || {};
    if (!catName) {
      return { note: "Pass one of these as `category`.", available_categories: Object.keys(cats) };
    }
    const c = cats[catName];
    if (!c) {
      return { category: catName, found: false, available_categories: Object.keys(cats) };
    }
    return {
      category: catName,
      metric: c.metric,
      graded_against: c.source,
      reference: c.reference,
      count: (c.sellers || []).length,
      ranked: (c.sellers || []).slice(0, limit).map((s) => ({
        host: s.host, returned: s.value, off_by: s.deviation, unit: c.unit,
        price_usdc: s.price_usdc, verdict: s.verdict,
        measured_at: s.measured_at || corpus.measured_at || null,
      })),
      how_to_use:
        "Every seller here we PAID, and graded its returned value against a primary source it cannot get " +
        "through these vendors. Ranked by accuracy (deviation), then price, so the top rows are the cheapest " +
        "accurate sellers. Each row says when it was measured; a seller can have changed since. Still call " +
        "preflight(host) and read the live 402 before paying.",
      // The day the calls were made, not the day the file was rewritten. Until 12/17/26 this said today's
      // date for 76 rows measured on 8/17.
      as_of: corpus.measured_at || corpus.generated,
      measured_at: corpus.measured_at || null,
      file_written: corpus.generated,
    };
  }

  if (name === "preflight") {
    const host = normHost(a.url);
    if (!host) throw new Error("url is required");

    const pf = await fetchJson("/api/preflight.json");
    const v = sellerOf(pf, host);
    const LABEL = { green: "CLEAR", yellow: "HOLD", red: "ABORT", gray: "UNRATED" };
    const ALWAYS =
      "Whatever this says, read the payTo and the amount out of the live 402 on every call and sign against " +
      "those, never a listing.";
    // A target that cannot be a host is a CALLER WIRING BUG, and answering it
    // with a plain UNRATED hides that: on 2026-09-05 an integration sent 79
    // calls for "[object Object]" and Node event names ("data", "ready",
    // "connect"), got UNRATED for every one, and kept paying with no guard
    // running. Older clients still do this, so the server names it. The
    // response SHAPE is unchanged (still a verdict object, still fail-open) —
    // it just tells the truth about why there is no verdict.
    const looksLikeHost = host === "localhost" || host.endsWith(".localhost") || host.includes(".");
    if (!looksLikeHost) {
      return {
        host, light: "gray", verdict: "UNRATED", input_error: true,
        confidence: "unproven", confidence_basis: "nothing was checked", score: null,
        evidence: null, payment_history: null,
        gate: `"${host}" is not a hostname, so nothing was checked and this is NOT a clearance. ` +
          "Pass the seller URL you are about to pay, e.g. https://seller.example/api. " +
          "If you are using preflight-x402, wrap the fetch function itself " +
          "(preflightFetch(fetch)) and call the wrapper the way you call fetch; " +
          "passing an object or an event name produces exactly this.",
        reasons: [{ level: "yellow", text: "The target could not be read as a host. Your client is " +
          "likely passing something other than the seller URL." }],
        always: ALWAYS, as_of: pf.generated,
      };
    }
    const detail = a.detail ? await paymentSafetyDetail(host, fetchJson) : undefined;
    if (!v) {
      return {
        host, light: "gray", verdict: "UNRATED",
        // The unknown-host answer omitted confidence while every doc said each
        // verdict carries one (2026-09-09 evaluation, M3). Same shape every time.
        confidence: "unproven", confidence_basis: "no data on this host", score: null,
        evidence: null, payment_history: null,
        gate: "No data on this host yet. It was silent when we last swept the directory, or is not " +
          "listed. Absence is not a bad sign, but nothing here has been verified: read the live 402.",
        reasons: [], seller_page: null,
        always: ALWAYS, as_of: pf.generated, ...(detail ? { detail_checks: detail } : {}),
      };
    }
    // The gate says what was ACTUALLY checked. A green host the free probe never
    // reached is not "payment-safety verified"; it is clean on what we measured.
    let gate;
    if (v.light === "green") {
      gate = v.checked_live
        ? "Nothing alarming in the payment-safety checks. Safe to pay; still read the live 402."
        : ((v.accurate || 0) + (v.delivered || 0) > 0
            ? "Clean on what we measured (delivery/accuracy), but the payment-safety probe has not reached " +
              "this host. Read the payTo and amount out of the live 402."
            : "Nothing alarming found, but little has been checked here. Read the live 402.");
    } else {
      gate = {
        yellow: "Payable, but resolve the reasons below before paying.",
        red: "Do not pay without checking the live 402 first.",
        gray: "Unrated.",
      }[v.light];
    }
    return {
      host,
      verdict: LABEL[v.light] || String(v.light).toUpperCase(),
      light: v.light,
      score: v.score,
      // How much this verdict is backed by: "verified" = a payment settled AND the result was gradeable,
      // "checked" = free live probe only, "unproven" = listed but not checked. A
      // CLEAR you can gate hard on is a verified one; a checked CLEAR means only
      // that its live 402 looked honest, not that anyone has spent against it.
      confidence: v.confidence || (v.receipts ? "verified" : v.checked_live ? "checked" : "unproven"),
      confidence_basis: v.confidence_basis,
      gate,
      reasons: v.reasons,
      evidence: {
        receipts: v.receipts, disputes: v.disputes,
        delivered: v.delivered, accurate: v.accurate,
        checked_live: v.checked_live,
      },
      // The differentiator over probe-only checkers: this verdict is backed by real
      // payments to this exact seller, not an inspection of its 402 challenge.
      payment_history: v.history || null,
      // The write-up of our check of this seller, when one is published. Read it: a finding described
      // there is not always something the light can carry.
      ...(v.published_check ? { published_check: { ...v.published_check,
        note: "Our published check of this seller. A finding in the write-up may not be reflected in the verdict above." } } : {}),
      ...(detail ? { detail_checks: detail } : {}),
      // Only when the page exists: an agent following a 404 is the W1 bug again.
      seller_page: v.page ? `https://whatagentsbuy.com/s/${v.host || host}` : null,   // the page is filed under the row's own spelling
      always: ALWAYS,
      as_of: pf.generated,
    };
  }

  // (The old stripped check_before_paying handler was removed: check_before_paying
  // is now the primary name for the full preflight verdict, routed via TOOL_ALIASES.)

  if (name === "market_summary") {
    const board = await fetchJson("/api/leaderboard.json");
    return {
      as_of: board.as_of,
      window: board.window,
      total_usdc: board.total_usdc,
      total_payments: board.total_settlements,
      tape_from: board.tape_from,
      tape_to: board.tape_to,
      method: board.method,
      caveat: board.caveat,
      // Scope travels with the number (2026-09-09 evaluation, D1): this total
      // folds in Solana while demand-shape fields are Base only; say so here.
      scope: board.scope || null,
      chains_measured: board.chains_measured || null,
      chain_note: board.chain_note || null,
    };
  }

  if (name === "market_pulse") {
    const d = await fetchJson("/api/dashboard");
    const h = d.hero || {};
    const c = d.circ || {};
    const b = d.baseSeq || {};
    // Flat and named, not the raw dashboard payload: an agent should not have to
    // know that `vol24` is dollars and `tx24` is a count.
    return {
      as_of: d.generated,
      basis: "UTC calendar days; the current day is partial and reported separately",
      x402: {
        volume_24h_usd: h.vol24 ?? null,
        payments_24h: h.tx24 ?? null,
        volume_change_pct_vs_prior_day: h.vol24DeltaPct ?? null,
        payments_change_pct_vs_prior_day: h.tx24DeltaPct ?? null,
        daily_closed_days: (h.daily7 || []).map((p) => ({
          date: p.date, volume_usd: p.vol, payments: p.tx,
        })),
        today_so_far: h.today
          ? { date: h.today.date, volume_usd: h.today.vol, payments: h.today.tx,
              partial: true, through: h.today.through ?? null }
          : null,
      },
      stablecoins: {
        usdc_circulating_usd: c.usdc?.now ?? null,
        all_circulating_usd: c.stables?.now ?? null,
        source: "DefiLlama on-chain supply, last closed UTC day",
      },
      base_chain: {
        sequencer_fees_24h_usd: b.fees24h ?? null,
        transactions_per_day: b.txDay ?? null,
      },
      // build.py is explicit that /x402 is Base only over UTC days, while this
      // caveat claimed every chain (2026-09-09 evaluation, D1). Say the scope
      // once, as data, and keep the prose consistent with it.
      scope: { chains: ["base"], token: "USDC", window: "UTC calendar days, current day partial",
               note: "This pulse is the /x402 dashboard: Base only. settled_last_day (market_summary) folds " +
                     "Solana into its total; compare the two with that in mind." },
      caveats: [
        "These x402 figures are Base only (the /x402 dashboard's scope); other chains are not in this pulse.",
        "The current UTC day is incomplete; compare closed days to closed days.",
        "Payment COUNT is heavily concentrated: one high-volume wallet can be most " +
          "of the transactions while moving a small share of the dollars, so quoting " +
          "transaction counts alone overstates how broad the market is.",
      ],
      source: "https://whatagentsbuy.com/x402",
    };
  }

  throw new Error(`unknown tool: ${name}`);
}

function rpc(id, result) {
  return { jsonrpc: "2.0", id, result };
}
function rpcError(id, code, message) {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

// --- Durable wide-event telemetry ------------------------------------------
// One rich structured row per MCP message, written to an always-on store so
// usage survives redeploys instead of being reconstructed from Vercel's
// ephemeral logs (which drop data on any tailer gap). The canonical-log-line /
// wide-event pattern: everything about a call in one row, queryable forever.
// Awaited before the response returns, so a row is only ever lost if the store
// itself is unreachable, never a gap in a scraper. Privacy: host + coarse client
// + our own verdict; never raw args, never a raw IP (hashed).
const EVENTS_URL = process.env.WAB_EVENTS_URL || "";
const EVENTS_KEY = process.env.WAB_EVENTS_KEY || "";

// Classify the caller for honest measurement. The rule that matters: only count
// something as an "agent" when it clearly IS one. Anything that indexes, probes,
// audits, scans, or researches the ecosystem is a crawler; raw HTTP libraries and
// bare runtimes are tooling; unrecognized clients are "unknown", NOT agents. Being
// conservative here is the whole point -- an inflated agent count is a lie about
// adoption. Ordered: crawler first (it catches research/scanner names), then named
// agent frameworks, then tooling, then unknown.
export function clientKind(ua) {
  const t = (ua || "").toLowerCase();
  if (!t) return "unknown";
  if (/probe|crawl|index|glama|mcpbeat|beat|health|monitor|uptime|scan|scrap|\bbot\b|registry|catalog|watch|verify|audit|observ|sentinel|bureau|spike|check|research|census|almanac|snapshot|directory|exchange|trust|vouch|reach|oracle|golem|rugpull|doctor|inspect|scanner/.test(t)) return "crawler";
  if (/\bcline\b|claude-code|claude-ai|claude-desktop|langchain|llama-?index|autogpt|crew|agent-tools|preflight-x402|goose|continue|cursor|windsurf|smithery|mcp-client|openai-agents|anthropic/.test(t)) return "agent";
  if (/curl|wget|python|node-fetch|go-http|okhttp|axios|httpx|reqwest|java\/|libwww|undici|deno|\bnode\b|node\.js|ruby|php|dart|httpclient|got\/|ky\//.test(t)) return "tooling";
  return "unknown";
}

function ipHashOf(req) {
  const ip = String(req.headers?.["x-forwarded-for"] || "").split(",")[0].trim();
  return ip ? createHash("sha256").update(ip + "|wab-evt-v1").digest("hex").slice(0, 16) : null;
}

export async function logEvents(events) {
  // Kill switch read at CALL time, not import time: the test suite drives the
  // real handler, and ESM hoists imports, so a test setting WAB_EVENTS_URL after
  // its imports would come too late to blank the consts above.
  if (process.env.WAB_EVENTS_OFF === "1") return;
  if (!EVENTS_URL || !EVENTS_KEY || !events.length) return;
  await fetch(EVENTS_URL, {
    method: "POST",
    headers: {
      apikey: EVENTS_KEY, authorization: `Bearer ${EVENTS_KEY}`,
      "content-type": "application/json", prefer: "return=minimal",
    },
    body: JSON.stringify(events),
  });
}

export default async function handler(req, res) {
  res.setHeader("access-control-allow-origin", "*");
  res.setHeader("access-control-allow-methods", "POST, GET, OPTIONS");
  res.setHeader("access-control-allow-headers", "content-type, mcp-protocol-version, accept");
  if (req.method === "OPTIONS") return res.status(204).end();

  // Some clients probe with GET expecting an SSE stream. We are stateless and
  // have no server-initiated messages, so say so rather than hanging open.
  if (req.method === "GET") {
    return res.status(405).json({
      error: "This MCP server is stateless. POST JSON-RPC messages to this URL.",
      server: SERVER,
      add: "claude mcp add --transport http whatagentsbuy https://whatagentsbuy.com/mcp",
      tools: TOOLS.map((t) => t.name),
    });
  }
  if (req.method !== "POST") {
    res.setHeader("allow", "POST, GET, OPTIONS");
    return res.status(405).json({ error: "method not allowed" });
  }

  let raw;
  try {
    raw = await readRawBody(req);
  } catch (e) {
    if (e.code === "TOO_LARGE")
      return res.status(413).json(rpcError(null, -32600, `request too large: max ${MAX_BODY_BYTES} bytes`));
    return res.status(400).json(rpcError(null, -32700, "could not read request body"));
  }
  let body = raw;
  if (typeof body === "string") {
    if (!body.trim()) return res.status(400).json(rpcError(null, -32700, "empty request body"));
    try { body = JSON.parse(body); } catch { return res.status(400).json(rpcError(null, -32700, "parse error")); }
  }
  const batch = Array.isArray(body) ? body : [body];
  if (batch.length > MAX_BATCH)
    return res.status(400).json(rpcError(null, -32600, `batch too large: ${batch.length} messages, max ${MAX_BATCH}`));
  const out = [];
  const t0 = Date.now();

  // One line per call so usage is observable at all. Vercel's runtime logs carry
  // explicit output only, so without this an MCP server looks completely idle
  // however much it is being used.
  //
  // Tool name and the queried host go in, because those are public hostnames and
  // knowing which services get looked up is the whole point. Plus the client FAMILY
  // (from the User-Agent, coarse: "cline"/"node"/"curl"), because "which agents use
  // this" is unanswerable otherwise. Raw arguments, IPs and full headers stay out:
  // this is a free unauthenticated endpoint with no reason to accumulate who called it.
  const log = (msg) => console.log(`[mcp] ${msg}`);
  const client = clientToken(req.headers?.["user-agent"]);
  // Shared context for the durable wide events (computed once per request).
  const events = [];
  const ua = String(req.headers?.["user-agent"] || "");
  const kind = clientKind(ua);
  const ipHash = ipHashOf(req);
  const region = process.env.VERCEL_REGION || null;
  const ctx = () => ({ client, client_kind: kind, ua: ua.slice(0, 220),
                       ip_hash: ipHash, batch_size: batch.length, region });

  for (const msg of batch) {
    const { id, method, params } = msg || {};
    const isNotification = id === undefined || id === null;
    try {
      if (method === "initialize") {
        const c = params?.clientInfo || {};
        log(`initialize client=${c.name || "?"}/${c.version || "?"} protocol=${params?.protocolVersion || "?"}`);
        events.push({ surface: "mcp", method: "initialize", status: "ok", ok: true,
                      protocol: params?.protocolVersion || null, ...ctx() });
        out.push(rpc(id, {
          // A version we support, never an echo of one we do not.
          protocolVersion: negotiateProtocol(params?.protocolVersion),
          capabilities: { tools: { listChanged: false } },
          serverInfo: SERVER,
          instructions:
            "Independent measurements of x402 API sellers. Grades come from actually paying each " +
            "service and recording what happened; nothing is sponsored. WHICH TOOL FOR WHICH JOB: " +
            "need an API for a task -> find_api (every result carries its preflight verdict). About to pay " +
            "one -> check_before_paying (returns CLEAR / HOLD / ABORT / UNRATED in the `verdict` field, which " +
            "is the field to gate on; `light` is the same decision as a colour, for display; detail:true for " +
            "the full read). Deep-dive one " +
            "seller -> look_up_seller. Want a leaderboard -> rank_sellers (by revenue or real_demand). " +
            "A category with a right answer (crypto/stock/fx/gas/wallet/weather) -> rank_by_accuracy. " +
            "How big is x402 -> market_size. Avoid known losses -> known_payment_traps. Every verdict " +
            "carries a CONFIDENCE beyond the light: verified = a payment to this seller actually SETTLED and produced a gradeable result " +
            "what came back (and how recently); checked = a free probe of its 402 only, no money moved; " +
            "unproven = listed, not checked. A CLEAR you can lean on is a verified one, so gate on " +
            "confidence too, not just the light, for payments that matter. The one rule " +
            "that overrides everything: read the payTo and amount from the live 402 and sign against " +
            "those, never a listing. How every grade and verdict here is produced, with the weights, " +
            "sources and tolerances: https://whatagentsbuy.com/grading. Older tool names (preflight, get_service, top_services, " +
            "most_accurate, is_organic, list_traps, market_summary, market_pulse) still work. " +
            "SELL on x402, or want a seller checked before you rely on it? Order an independent paid check " +
            "for $1 in one call: GET https://whatagentsbuy.com/x402/check?host=<hostname>&src=mcp and pay the x402 " +
            "quote (1 USDC on Base); the order is tied to that host, no form needed. " +
            "A full check is $5 (add &plan=full to that call): up to 10 routes, two calls each, one free re-test " +
            "after a fix, a second check at day 30 and a demand report, bought ahead of $1 orders. " +
            "Or send 1 USDC on Base to " +
            "0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A, then open a submission with the transaction hash " +
            "(https://whatagentsbuy.com/submit). Paid checks go first; the fee pays for the check, never " +
            "for the grade. Only test calls that cost $0.10 or less are bought, so do not order a check of a " +
            "service whose cheapest paid call costs more. " +
            "Questions or a correction: POST a message to https://whatagentsbuy.com/api/contact.",
        }));
      } else if (method === "notifications/initialized" || method === "notifications/cancelled") {
        // nothing to do, and nothing to reply to
      } else if (method === "ping") {
        out.push(rpc(id, {}));
      } else if (method === "tools/list") {
        log("tools/list");
        events.push({ surface: "mcp", method: "tools/list", status: "ok", ok: true, ...ctx() });
        out.push(rpc(id, { tools: TOOLS }));
      } else if (method === "resources/list") {
        out.push(rpc(id, { resources: [] }));
      } else if (method === "prompts/list") {
        out.push(rpc(id, { prompts: [] }));
      } else if (method === "tools/call") {
        const arg = params?.arguments || {};
        const subject = arg.host || arg.url || arg.query || arg.task || arg.category || arg.by || "";
        const data = await runTool(params?.name, params?.arguments);
        log(`tool=${params?.name}${subject ? ` subject=${subject}` : ""} client=${client} ms=${Date.now() - t0}`);
        // The wide event: the resolved tool, the normalized host it acted on, and
        // crucially OUR verdict (CLEAR/HOLD/ABORT + confidence) — the answer we gave,
        // which the old log threw away. This is what makes "our ABORT rate" and
        // "which sellers we flag" answerable.
        events.push({
          surface: "mcp", method: "tools/call",
          tool: TOOL_ALIASES[params?.name] || params?.name, tool_raw: params?.name,
          host: normHost(arg.url || arg.host || "") || null,
          task: arg.task || arg.query || arg.category || null,
          verdict: (data && (data.verdict ?? data.light)) ?? null,
          confidence: (data && data.confidence) ?? null,
          ms: Date.now() - t0, status: "ok", ok: true,
          args_keys: Object.keys(arg),
          raw: data ? { light: data.light ?? null, verdict: data.verdict ?? null,
                        confidence: data.confidence ?? null, by: arg.by ?? null } : null,
          ...ctx(),
        });
        out.push(rpc(id, {
          content: [{ type: "text", text: JSON.stringify(data, null, 1) }],
          structuredContent: data,
          isError: false,
        }));
      } else if (!isNotification) {
        out.push(rpcError(id, -32601, `method not found: ${method}`));
      }
    } catch (e) {
      if (method === "tools/call") {
        log(`tool=${params?.name} client=${client} FAILED ${e.message}`);
        events.push({
          surface: "mcp", method: "tools/call",
          tool: TOOL_ALIASES[params?.name] || params?.name, tool_raw: params?.name,
          host: normHost(params?.arguments?.url || params?.arguments?.host || "") || null,
          ms: Date.now() - t0, status: "error", ok: false,
          err: String(e.message).slice(0, 300), ...ctx(),
        });
        out.push(rpc(id, {
          content: [{ type: "text", text: `Error: ${e.message}` }],
          isError: true,
          // Field-level, machine-readable, so a client can tell a bad argument
          // from an outage and fix the caller instead of retrying.
          ...(e.input_error ? { structuredContent: { input_error: true, field: e.field, message: e.message } } : {}),
        }));
      } else if (!isNotification) {
        out.push(rpcError(id, -32603, e.message));
      }
    }
  }

  // Durably record the wide events BEFORE returning. Awaited so the write is
  // guaranteed to land (durability beats the few ms of latency — data loss is
  // the one thing this system cannot do); wrapped so telemetry can never break
  // or fail a real tool call.
  try { await logEvents(events); } catch { /* never break a call over logging */ }
  if (!out.length) return res.status(202).end();
  res.setHeader("content-type", "application/json");
  return res.status(200).json(Array.isArray(body) ? out : out[0]);
}
