// The seller half of x402, written the way this site keeps telling other people
// to write it. Every rule here exists because we watched somebody break it and
// wrote a field note about it.
//
//  - The challenge goes in all three places. Measured 2026-08-08: 63% of sellers
//    put it only in a header, so a client parsing the body alone sees nothing and
//    reports the endpoint as broken. We publish body, `payment-required` header
//    and `WWW-Authenticate`, so any of the three parsers works.
//  - Both protocol versions are spoken properly, not blended. The header carries
//    an x402 v2 PaymentRequired (network eip155:8453, `amount`); the body carries
//    an x402 v1 one (network base, `maxAmountRequired`). Until 12/10/26 this file
//    sent one hybrid object in both places, which a strict client of either
//    version rejects. A payment is accepted in `PAYMENT-SIGNATURE` (v2) or
//    `X-PAYMENT` (v1).
//  - The quote says what it will actually charge. No surprise multiplier, no
//    minimum that only appears after payment.
//  - A wrong method gets a 405, never a 402. One seller charged $0.003 for a
//    GET to a POST-only route and returned its own homepage.
//  - Nothing is charged for an error. A payment is VERIFIED first (no money
//    moves), the work is done, and only then is it SETTLED. If we cannot serve
//    the goods we do not take the money, and we say so in the challenge.

import { createPrivateKey, randomBytes, sign as cryptoSign } from "node:crypto";

export const NETWORK = "eip155:8453";                                    // Base, x402 v2 name
export const NETWORK_V1 = "base";                                        // Base, x402 v1 name
export const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";        // 6 decimals
export const PAY_TO = "0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A";
export const SITE = "https://whatagentsbuy.com";

// A facilitator verifies a signed EIP-3009 authorization and submits it. Turned on
// 12/10/26 (Neil: "lets do it build") after the first seller paid the $1 check fee by
// plain transfer and never said which service it was for. PayAI's facilitator settles
// Base mainnet with no account; X402_FACILITATOR (+ optional X402_FACILITATOR_KEY)
// swaps in another one, and X402_SETTLE_OFF=1 turns payment-taking off again.
const DEFAULT_FACILITATOR = "https://facilitator.payai.network";

// 12/16/26: Coinbase's facilitator, first in line once its key exists. Coinbase's registry indexes a route
// the first time a payment for it settles through Coinbase, and that registry is the list most x402 clients
// (and our own crawler) read. The key is two Vercel environment values, CDP_API_KEY_ID and
// CDP_API_KEY_SECRET; each request is signed with a JWT that lives two minutes. Without them this file
// behaves exactly as it did: PayAI only. X402_CDP_OFF=1 switches Coinbase off without removing the key.
// The JWT follows Coinbase's own samples (docs.cdp.coinbase.com, read 12/16/26): header alg/typ/kid/nonce,
// claims sub/iss "cdp"/aud ["cdp_service"]/nbf/exp +120/uri "METHOD host/path". An Ed25519 secret is base64
// of 64 bytes, seed first; a legacy ECDSA secret is a PEM.
const CDP_HOST = "api.cdp.coinbase.com";
const CDP_BASE = "/platform/v2/x402";
const ED25519_PKCS8 = Buffer.from("302e020100300506032b657004220420", "hex");
const b64url = (x) => Buffer.from(x).toString("base64url");

export function cdpKeys() {
  const id = (process.env.CDP_API_KEY_ID || "").trim();
  const secret = (process.env.CDP_API_KEY_SECRET || "").replace(/\\n/g, "\n").trim();
  return id && secret && process.env.X402_CDP_OFF !== "1" ? { id, secret } : null;
}

export function cdpJwt(method, path, keys, nowSec = Math.floor(Date.now() / 1000), nonce = randomBytes(16).toString("hex")) {
  const pem = keys.secret.includes("BEGIN");
  const header = { alg: pem ? "ES256" : "EdDSA", typ: "JWT", kid: keys.id, nonce };
  const claims = { sub: keys.id, iss: "cdp", aud: ["cdp_service"], nbf: nowSec, exp: nowSec + 120,
                   uri: `${method} ${CDP_HOST}${path}` };
  const input = `${b64url(JSON.stringify(header))}.${b64url(JSON.stringify(claims))}`;
  let sig;
  if (pem) {
    sig = cryptoSign("sha256", Buffer.from(input), { key: keys.secret, dsaEncoding: "ieee-p1363" });
  } else {
    const raw = Buffer.from(keys.secret, "base64");
    if (raw.length !== 64) throw new Error("the Coinbase key secret is not a 64-byte Ed25519 key");
    const key = createPrivateKey({ key: Buffer.concat([ED25519_PKCS8, raw.subarray(0, 32)]), format: "der", type: "pkcs8" });
    sig = cryptoSign(null, Buffer.from(input), key);
  }
  return `${input}.${sig.toString("base64url")}`;
}

/** Who to ask, in order. An explicit X402_FACILITATOR is used alone, as before. */
export function facilitators(version = 2) {
  if (process.env.X402_FACILITATOR) {
    return [{ name: "custom", url: process.env.X402_FACILITATOR.replace(/\/+$/, ""),
              headers: () => (process.env.X402_FACILITATOR_KEY
                ? { authorization: `Bearer ${process.env.X402_FACILITATOR_KEY}` } : {}) }];
  }
  const list = [];
  const keys = cdpKeys();
  if (keys && version === 2) {          // Coinbase's endpoint speaks x402 v2; a v1 payment goes to PayAI
    list.push({ name: "cdp", url: `https://${CDP_HOST}${CDP_BASE}`,
                headers: (path) => ({ authorization: `Bearer ${cdpJwt("POST", `${CDP_BASE}${path}`, keys)}`,
                                      accept: "application/json" }) });
  }
  list.push({ name: "payai", url: DEFAULT_FACILITATOR, headers: () => ({}) });
  return list;
}
export const canSettle = () => process.env.X402_SETTLE_OFF !== "1";
export const CAN_SETTLE = canSettle();

const atomic = (priceUsdc) => String(Math.round(priceUsdc * 1e6));

/**
 * One priced option. version 2 is the x402 v2 shape, version 1 the v1 shape.
 * opts: {priceUsdc, resource, description, maxTimeoutSeconds, discovery}
 * discovery: {method, queryParams, output} tells a catalog what to send and what comes back.
 */
export function requirement(opts, version = 2) {
  const { priceUsdc, resource, description, maxTimeoutSeconds = 300, discovery } = opts;
  const extra = { name: "USD Coin", version: "2" };
  if (version === 1) {
    return {
      scheme: "exact", network: NETWORK_V1, maxAmountRequired: atomic(priceUsdc),
      resource, description, mimeType: "application/json",
      payTo: PAY_TO, maxTimeoutSeconds, asset: USDC, extra,
      ...(discovery ? { outputSchema: {
        input: { type: "http", method: discovery.method || "GET", discoverable: true,
                 queryParams: discovery.queryParams || {} },
        output: discovery.output || null } } : {}),
    };
  }
  return { scheme: "exact", network: NETWORK, amount: atomic(priceUsdc), asset: USDC,
           payTo: PAY_TO, maxTimeoutSeconds, extra };
}

export const SERVICE_NAME = "What Agents Buy";
export const SERVICE_TAGS = ["x402", "reviews", "trust", "seller-check", "agentic-commerce", "usdc", "base"];

/** Kept for callers and tests that read one option the old way. */
export const accepts = (opts) => requirement(opts, 2);

function paymentRequiredV2(opts, error) {
  const d = opts.discovery;
  return {
    x402Version: 2,
    error: error || "PAYMENT-SIGNATURE header is required",
    // serviceName, tags and iconUrl are what a facilitator's directory shows next to a listing. Ours were
    // empty on all three listed routes (12/16/26) while more than half the directory fills them.
    resource: { url: opts.resource, description: opts.description, mimeType: "application/json",
                serviceName: SERVICE_NAME, tags: opts.tags || SERVICE_TAGS, iconUrl: `${SITE}/apple-touch-icon.png` },
    accepts: [requirement(opts, 2)],
    extensions: d ? { bazaar: {
      info: { input: { type: "http", method: d.method || "GET", queryParams: d.queryParams || {} },
              output: { type: "json", example: d.output || {} } },
      schema: {
        $schema: "https://json-schema.org/draft/2020-12/schema", type: "object",
        properties: { input: { type: "object", properties: {
          type: { type: "string", const: "http" },
          method: { type: "string", enum: [d.method || "GET"] },
          queryParams: { type: "object",
            properties: Object.fromEntries(Object.keys(d.queryParams || {}).map((k) => [k, { type: "string" }])),
            required: d.required || [] } },
          required: ["type", "method"] } },
        required: ["input"] } } } : {},
  };
}

const b64 = (obj) => Buffer.from(JSON.stringify(obj)).toString("base64");

export function cors(res) {
  res.setHeader("access-control-allow-origin", "*");
  res.setHeader("access-control-allow-methods", "GET, POST, HEAD, OPTIONS");
  res.setHeader("access-control-allow-headers", "content-type, x-payment, payment-signature");
  res.setHeader("access-control-expose-headers",
    "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE, WWW-Authenticate, X-Payment-Error");
}

/** 402 with the challenge in all three locations. `error` says why a presented payment was refused. */
export function challenge(res, opts, error) {
  const v1 = requirement(opts, 1);
  const body = {
    x402Version: 1,
    error: error || "X-PAYMENT header is required",
    accepts: [v1],
    // Said out loud because most sellers do not say it and buyers cannot tell.
    terms: {
      refund: "Nothing is charged for an error. A failed lookup returns 4xx and takes no payment.",
      // Each route names the free bulk file its answer is built from.
      freeAlternative: opts.free || `${SITE}/api/ratings.json`,
      license: "CC BY 4.0, attribute What Agents Buy",
      versions: "x402 v2 in the PAYMENT-REQUIRED header (pay with PAYMENT-SIGNATURE); x402 v1 in this body (pay with X-PAYMENT).",
    },
  };
  res.setHeader("payment-required", b64(paymentRequiredV2(opts, error)));
  res.setHeader(
    "WWW-Authenticate",
    `x402 network="${NETWORK}", asset="${USDC}", amount="${v1.maxAmountRequired}", payTo="${PAY_TO}"`
  );
  if (error) res.setHeader("x-payment-error", String(error).slice(0, 200));
  res.setHeader("content-type", "application/json");
  res.setHeader("cache-control", "no-store");
  return res.status(402).json(body);
}

/** The payment a request presents, or null. {version, payload} or {error}. */
export function readPayment(req) {
  const h = req.headers || {};
  const raw = h["payment-signature"] || h["x-payment"];
  if (!raw) return null;
  let payload;
  try {
    payload = JSON.parse(Buffer.from(String(raw), "base64").toString("utf8"));
  } catch {
    return { error: "the payment header is not valid base64 JSON" };
  }
  const version = payload?.x402Version === 2 ? 2 : payload?.x402Version === 1 ? 1 : null;
  if (!version) return { error: "the payment names no x402Version this endpoint speaks (1 or 2)" };
  const auth = payload?.payload?.authorization;
  if (!auth || !payload?.payload?.signature) {
    return { error: "the payment carries no signed EIP-3009 authorization (scheme exact)" };
  }
  return { version, payload, payer: auth.from || null, nonce: auth.nonce || null };
}

/** What we can refuse without asking anybody: wrong recipient, too little, wrong chain. */
function localProblem(payment, opts) {
  const auth = payment.payload.payload.authorization;
  if (String(auth.to || "").toLowerCase() !== PAY_TO.toLowerCase()) return "the payment is not made out to this service";
  let value;
  try { value = BigInt(auth.value); } catch { return "the payment amount is not a number"; }
  if (value < BigInt(atomic(opts.priceUsdc))) return `the payment is under the $${opts.priceUsdc} price`;
  const net = payment.version === 2 ? payment.payload.accepted?.network : payment.payload.network;
  if (net && ![NETWORK, NETWORK_V1].includes(net)) return `this endpoint is paid on Base, not ${net}`;
  return null;
}

/** The body one facilitator is sent. Coinbase's indexer reads the route's resource and discovery block
 *  from the payment itself, so they are added for it when the paying client did not echo them. */
function bodyFor(f, payment, opts) {
  let payload = payment.payload;
  if (f.name === "cdp" && payment.version === 2) {
    const quote = paymentRequiredV2(opts);
    payload = { ...payload, resource: payload.resource || quote.resource,
                extensions: { ...(quote.extensions || {}), ...(payload.extensions || {}) } };
  }
  return { x402Version: payment.version, paymentPayload: payload,
           paymentRequirements: requirement(opts, payment.version) };
}

/**
 * Ask the facilitators in order until one says yes. `good` tells a yes from anything else.
 * A facilitator that ANSWERS without a yes is passed over for the next one (a refusal can be about that
 * facilitator: its key, its rate limit, its own rules). A call that dies in the network is passed over
 * only when `retryUnknown` is true: for a settle the outcome is then unknown, and asking a second
 * facilitator to move the same money is not ours to risk.
 */
async function ask(path, payment, opts, good, retryUnknown) {
  let list = facilitators(payment.version);
  if (payment._via) list = [...list.filter((f) => f.name === payment._via), ...list.filter((f) => f.name !== payment._via)];
  let last = null;
  const tried = [];          // every facilitator that did not say yes, and why
  const why = (d, status) => String(d?.invalidMessage || d?.invalidReason || d?.errorMessage || d?.errorReason
    || d?.error?.message || d?.errorType || d?.message || (typeof d?.error === "string" ? d.error : "")
    || d?._text || (status ? `HTTP ${status}` : "no reason given")).slice(0, 220);
  for (const f of list) {
    try {
      const r = await fetch(`${f.url}${path}`, {
        method: "POST", headers: { "content-type": "application/json", ...f.headers(path) },
        signal: AbortSignal.timeout(25000), body: JSON.stringify(bodyFor(f, payment, opts)),
      });
      const text = await r.text();
      let data;
      try { data = JSON.parse(text); } catch { data = { _status: r.status, _text: text.slice(0, 200) }; }
      if (data && typeof data === "object") {
        data._via = f.name;
        const ext = r.headers && typeof r.headers.get === "function" ? r.headers.get("extension-responses") : null;
        if (ext) { try { data._extensions = JSON.parse(Buffer.from(ext, "base64").toString()); } catch { /* not ours to fix */ } }
      }
      if (good(data)) { data._tried = tried; return data; }
      last = data && typeof data === "object" ? data : { _status: r.status, _via: f.name };
      if (!last._status && !r.ok) last._status = r.status;
      tried.push({ via: f.name, status: r.status, reason: why(last, r.status) });
      console.log(`[x402] ${f.name} ${path} said no: ${r.status} ${why(last, r.status)}`);
    } catch (e) {
      if (!retryUnknown) throw e;
      last = { _error: e.message, _via: f.name };
      tried.push({ via: f.name, status: null, reason: `unreachable: ${e.message}`.slice(0, 220) });
      console.log(`[x402] ${f.name} ${path} unreachable: ${e.message}`);
    }
  }
  if (last && last._error && tried.length < 2) throw new Error(last._error);
  if (last && typeof last === "object") last._tried = tried;
  return last;
}

/** Is this payment good? Moves no money. {ok, payer, reason} */
export async function verify(payment, opts) {
  if (!payment) return { ok: false, reason: "no payment presented" };
  if (payment.error) return { ok: false, reason: payment.error };
  if (!canSettle()) return { ok: false, reason: "payment-taking is switched off on this deployment" };
  const bad = localProblem(payment, opts);
  if (bad) return { ok: false, reason: bad };
  try {
    const v = await ask("/verify", payment, opts, (d) => !!d?.isValid, true);
    if (!v?.isValid) {
      const each = v?._tried || [];
      if (each.length > 1) return { ok: false, reason: each.map((t) => `${t.via}: ${t.reason}`).join("; ") };
      return { ok: false, reason: v?.invalidMessage || v?.invalidReason
        || (v?._status ? `the facilitator answered ${v._status}` : v?._error ? `facilitator unreachable: ${v._error}` : "verification failed") };
    }
    payment._via = v._via;          // settle with the facilitator that verified
    payment._tried = v._tried || [];
    return { ok: true, payer: v.payer || payment.payer, via: v._via };
  } catch (e) {
    return { ok: false, reason: `facilitator unreachable: ${e.message}` };
  }
}

/** Take the money. Call only after verify() and after the work is done. {ok, txHash, payer, reason} */
export async function settle(payment, opts) {
  if (!payment || payment.error) return { ok: false, reason: payment?.error || "no payment presented" };
  if (!canSettle()) return { ok: false, reason: "payment-taking is switched off on this deployment" };
  try {
    const s = await ask("/settle", payment, opts, (d) => !!d?.success, false);
    if (!s?.success) {
      return { ok: false, reason: s?.errorMessage || s?.errorReason
        || (s?._status ? `the facilitator answered ${s._status}` : "settlement failed") };
    }
    const txHash = s.transaction || s.txHash || null;
    if (!txHash) return { ok: false, reason: "the facilitator reported success with no transaction" };
    const listing = s._extensions?.bazaar?.status || null;      // Coinbase says whether it indexed the route
    console.log(`[x402] settled via ${s._via} tx=${txHash}` + (listing ? ` listing=${listing}` : ""));
    // Why another facilitator passed on this payment: shown only when the payer is our own wallet (a
    // self-test), because it is our plumbing and nobody else's business.
    const payer = s.payer || payment.payer;
    const tried = [...(payment._tried || []), ...(s._tried || [])];
    const own = String(payer || "").toLowerCase() === PAY_TO.toLowerCase();
    return { ok: true, txHash, payer, via: s._via, ...(listing ? { listing } : {}),
             ...(own && tried.length ? { tried } : {}) };
  } catch (e) {
    return { ok: false, reason: `facilitator unreachable: ${e.message}` };
  }
}

/** The receipt a paying client reads back, under both versions' header names. */
export function receipt(res, paid) {
  const r = b64({ success: true, transaction: paid.txHash, network: NETWORK, payer: paid.payer });
  res.setHeader("payment-response", r);
  res.setHeader("x-payment-response", r);
}

/**
 * One durable row in the same store the MCP server logs to (see api/mcp.js). Returns true only
 * when the store confirmed the write, so a caller can refuse to take money it could not record.
 */
export async function storeEvent(row) {
  const url = process.env.WAB_EVENTS_URL || "", key = process.env.WAB_EVENTS_KEY || "";
  if (!url || !key) return false;
  try {
    const r = await fetch(url, {
      method: "POST", signal: AbortSignal.timeout(8000),
      headers: { apikey: key, authorization: `Bearer ${key}`,
                 "content-type": "application/json", prefer: "return=minimal" },
      body: JSON.stringify([row]),
    });
    return r.ok;
  } catch {
    return false;
  }
}

/** Our own published data, read from the static site so there is one source. */
const cache = new Map();
export async function siteJson(path, ttlMs = 300000) {
  const hit = cache.get(path);
  if (hit && Date.now() - hit.at < ttlMs) return hit.data;
  const data = await fetch(`${SITE}${path}`, {
    headers: { "user-agent": "whatagentsbuy-x402/0.1" },
  }).then((r) => r.json());
  cache.set(path, { at: Date.now(), data });
  return data;
}

export function methodGuard(req, res, allowed) {
  if (req.method === "OPTIONS") { cors(res); res.status(204).end(); return true; }
  if (allowed.includes(req.method)) return false;
  res.setHeader("allow", allowed.join(", "));
  res.status(405).json({
    error: "method not allowed",
    allowed,
    note: "A wrong method returns 405 here and is never charged.",
  });
  return true;
}
