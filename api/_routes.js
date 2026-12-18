// Every paid x402 route this site sells, in one table.
//
// build.py reads the JSON between the two markers below to write /.well-known/x402 and
// /openapi.json (only once api/x402/[fn].js exists: see the switch note in api/x402/_paid.js), so the block MUST stay strict JSON (double quotes, no comments, no trailing
// commas). api/x402.routes.test.js fails if it does not parse.
//
// Rules a route here keeps (see api/_x402.js for why each one exists):
//  - It is a one-call join or view over data this site already publishes free in bulk, and its
//    402 names the free file. We do not sell what we hide.
//  - A bad request is a 400 and a question we cannot answer is a 404. Neither is charged.
//  - `own_file: true` means the route has its own handler file (service.js, check.js); it is
//    listed here only so the menu and the discovery files come from one place.
//
// Param types: string, number, integer, enum, list (comma separated), host, hosts (comma separated).

export const ROUTES = /*ROUTES-JSON-START*/[
 {"name": "service", "price": 0.01, "own_file": true,
  "title": "What we know about one seller",
  "description": "Grade, pre-payment verdict, demand shape and Organic Demand Score for one x402 seller, by host.",
  "params": {"host": {"type": "host", "required": true, "example": "blockrun.ai", "description": "The seller's hostname"}},
  "free": "/api/ratings.json"},

 {"name": "preflight", "price": 0.01, "tool": "check_before_paying",
  "title": "The full check before paying one seller",
  "description": "One verdict for a seller before your agent pays it: CLEAR, HOLD or ABORT, with the confidence tier, every reason, our payment history with it, and our latest check of its live price and payment address against its listing.",
  "params": {"url": {"type": "string", "required": true, "example": "blockrun.ai", "max": 300, "description": "A full URL or a bare hostname"}},
  "free": "/api/preflight.json"},

 {"name": "find", "price": 0.05, "tool": "find_api",
  "title": "Find a payable API for a task",
  "description": "Search every reachable x402 endpoint for what you describe. Returns a ranked shortlist, proven-accurate sellers first, then payment safety, then price. Every result carries its pre-payment verdict.",
  "params": {"task": {"type": "string", "required": true, "example": "BTC price", "max": 200, "description": "What you need, in words"},
             "max_price_usdc": {"type": "number", "min": 0, "description": "Ceiling on the per-call price"},
             "min_reliability": {"type": "integer", "min": 0, "max": 100, "description": "Floor on the reliability score"},
             "limit": {"type": "integer", "min": 1, "max": 25, "description": "How many results (default 8)"},
             "allowed_verdicts": {"type": "list", "items": ["CLEAR", "HOLD", "ABORT", "UNRATED"], "description": "Only sellers with one of these verdicts, e.g. CLEAR"}},
  "free": "/api/catalog.json"},

 {"name": "top", "price": 0.05, "tool": "rank_sellers", "bare": true,
  "title": "Who gets paid: the leaderboard",
  "description": "The x402 sellers ranked by USDC received over the last day, or by Organic Demand Score (money from many independent wallets rather than one). Measured from chain, not registry counters.",
  "params": {"by": {"type": "enum", "values": ["revenue", "real_demand"], "example": "real_demand", "description": "revenue (default) or real_demand"},
             "limit": {"type": "integer", "min": 1, "max": 50, "description": "How many rows (default 10)"}},
  "free": "/api/leaderboard.json"},

 {"name": "market", "price": 0.05, "tool": "market_size", "bare": true,
  "title": "How big the x402 market is today",
  "description": "What settled on chain over the last day across tracked sellers, the 24 hour volume and payment count with the change on the day before, a 7 day series, and what the totals do and do not include.",
  "params": {},
  "free": "/api/market.json"},

 {"name": "traps", "price": 0.05, "tool": "known_payment_traps", "bare": true,
  "title": "How agents lose money paying APIs",
  "description": "Our field notes: each one a specific way an agent paying an API loses money or is misled, what it cost to learn, and what to do instead. Optional ?query= filters them.",
  "params": {"query": {"type": "string", "max": 80, "example": "price", "description": "Optional filter word"}},
  "free": "/api/field-notes.json"},

 {"name": "accuracy", "price": 0.05, "tool": "rank_by_accuracy",
  "title": "Who returns the most accurate value in a category",
  "description": "Sellers we paid, ranked by how close their answer was to a primary source that cannot be a reseller (exchange median, chain balance, ECB rate), cheapest accurate first. A dated sample: every answer says when it was measured.",
  "params": {"category": {"type": "string", "required": true, "max": 40, "example": "crypto-price", "description": "crypto-price, fx-rate, gas-price, wallet-balance or weather"},
             "limit": {"type": "integer", "min": 1, "max": 50, "description": "How many rows (default 10)"}},
  "free": "/api/categories.json"},

 {"name": "receipts", "price": 0.05,
  "title": "Our paid receipts for one seller",
  "description": "Every receipt we hold from paying one seller: what it promised, what we were charged and the transaction, the verdict, and how to verify each receipt yourself.",
  "params": {"host": {"type": "host", "required": true, "example": "blockrun.ai", "description": "The seller's hostname"}},
  "free": "/api/receipts.json"},

 {"name": "flagged", "price": 0.1, "bare": true,
  "title": "Sellers to stop and check before paying",
  "description": "The sellers our pre-payment check currently marks ABORT (and HOLD on request), each with the reason: a live payment address that does not match the listing, a paywall on routes that do not exist, or a confirmed failure to deliver.",
  "params": {"level": {"type": "enum", "values": ["ABORT", "HOLD", "ALL"], "example": "ABORT", "description": "ABORT (default), HOLD or ALL"},
             "limit": {"type": "integer", "min": 1, "max": 600, "description": "How many rows (default 100)"}},
  "free": "/api/preflight.json"},

 {"name": "bulk", "price": 0.1,
  "title": "Check up to 25 sellers in one call",
  "description": "The pre-payment verdict, confidence, best grade and demand read for up to 25 sellers at once. One flat price. Not charged unless we hold data on at least one of them.",
  "params": {"hosts": {"type": "hosts", "required": true, "min": 1, "max": 25, "example": "blockrun.ai,api.exa.ai", "description": "Hostnames, comma separated"}},
  "free": "/api/preflight.json"},

 {"name": "compare", "price": 0.05,
  "title": "Compare 2 to 5 sellers and name the pick",
  "description": "Side by side: verdict, confidence, grades, accuracy against a primary source, demand and the cheapest listed price, plus the one we would pay and the rule that picked it.",
  "params": {"hosts": {"type": "hosts", "required": true, "min": 2, "max": 5, "example": "blockrun.ai,api.exa.ai", "description": "Two to five hostnames, comma separated"}},
  "free": "/api/catalog.json"},

 {"name": "file", "price": 0.25,
  "title": "The whole file on one seller",
  "description": "Everything we hold on one seller in one answer: verdict and reasons, grades, settlement and demand over 1, 7 and 30 days, the live probe, delivery checks, receipts, accuracy results, field notes that name it and its place in the check queue.",
  "params": {"host": {"type": "host", "required": true, "example": "blockrun.ai", "description": "The seller's hostname"}},
  "free": "/api/index.json"},

 {"name": "check", "price": 1, "own_file": true,
  "title": "Order an independent paid check of one service",
  "description": "We buy from the service with our own money, compare what it charged and returned with what it quoted, and publish the result whatever it is. The fee pays for the check, never for the grade. Only test calls that cost 10 cents or less are bought.",
  "params": {"host": {"type": "host", "required": true, "example": "api.example.com", "description": "The hostname of the service to check"},
             "route": {"type": "string", "max": 300, "description": "Optional: the cheapest real paid URL on that host"}},
  "free": "/submit"}
]/*ROUTES-JSON-END*/;

export const BY_NAME = Object.fromEntries(ROUTES.map((r) => [r.name, r]));

/** The example query for a route, e.g. {host: "blockrun.ai"}: what a catalog can send as is. */
export const exampleParams = (route) => Object.fromEntries(
  Object.entries(route.params || {}).filter(([, p]) => p.example !== undefined).map(([k, p]) => [k, p.example]));

export const requiredParams = (route) =>
  Object.entries(route.params || {}).filter(([, p]) => p.required).map(([k]) => k);

/** One concrete, working URL for a route. */
export function exampleUrl(route, site = "https://whatagentsbuy.com") {
  const q = new URLSearchParams(exampleParams(route)).toString();
  return `${site}/x402/${route.name}${q ? "?" + q : ""}`;
}
