#!/usr/bin/env python3
"""Preflight verdict logic, pure and testable.

The pre-payment oracle collapses payment-safety, delivery receipts and demand
into one light: green / yellow / red / gray = CLEAR / HOLD / ABORT / UNRATED.
This module holds the DECISION rules as pure functions so the most public-facing
logic on the site, a verdict that can tell an agent "do not pay this named
seller", is locked by tests instead of trusting build.py to read correctly.
build.py looks up the per-host inputs and calls verdict(); the tests call it with
fixtures.

THE INVARIANT THAT MATTERS MOST: a red (ABORT) fires ONLY from evidence that
money or goods actually went wrong, a payTo that disagrees with the listing AND
that nothing explains, a phantom paywall, or a reverified severe underdeliver. A
soft signal (weak demand, reselling free data, a price mismatch on its own) never
turns a light red. That is verify-before-accusing, and
test_preflight_red_only_from_hard_evidence enforces it.

Two rules Neil set on 12/17/26, after a re-test of every red light:
  - A payTo that differs from the directory is YELLOW when the seller's own
    catalogue names the live address, or its other routes still match their
    listings. That is what a wallet change looks like (api.paxiom.org: one route
    of four, moved to a wallet the seller demonstrably controls, read ABORT beside
    "delivered 3 of 3"). A mismatch with no such backing stays red.
  - A seller this site has graded D or F is at least YELLOW, with the grade
    linked. Before, the grades were not an input at all: api.jarvisclaw.ai, graded
    F for charging twice and delivering nothing, read CLEAR.
"""

SHAPE_TYPES = {"string", "number", "integer", "boolean", "null", "array", "object", "unknown"}


def shape_is_clean(s):
    """The publish-boundary guard: a response SHAPE (type names only) is safe to
    publish, a real value is not. Every leaf must be a type name or null, so no
    receipt can leak the goods we paid for onto the site."""
    if isinstance(s, dict):
        return all(shape_is_clean(v) for v in s.values())
    if isinstance(s, list):
        return all(shape_is_clean(v) for v in s)
    return s is None or s in SHAPE_TYPES


# Free-data flag: the site's signature finding as a per-verdict signal. Specific
# phrases only (not bare words) to keep false positives low; phrased as "looks
# like" and kept at info level, because paying for free data is a business call,
# not a safety failure, so it never moves the light.
FREE_RULES = [
    (("weather", "forecast", "temperature", "open-meteo", "meteo"), "weather", "NWS and Open-Meteo, both free"),
    (("gas price", "gas fee", "gwei", "base fee", "basefee", "gas oracle"), "gas price", "the chain's own base fee, a free read"),
    (("wallet balance", "token balance", "erc20 balance", "erc-20 balance", "balanceof", "address balance"), "wallet balance", "the chain via balanceOf, a free read"),
    (("btc price", "eth price", "crypto price", "token price", "coin price", "spot price", "price feed", "coingecko"), "crypto price", "Coinbase or the chain, free"),
    (("web search", "search the web", "google search", "serp ", "duckduckgo"), "web search", "an agent's own web search, free"),
    (("whois", "domain lookup", "domain whois"), "WHOIS", "public WHOIS, free"),
    (("latest block", "chain height", "block height", "gas estimate"), "chain data", "any public RPC, free"),
]


def free_category(text):
    t = (text or "").lower()
    for kws, label, src in FREE_RULES:
        if any(k in t for k in kws):
            return {"label": label, "source": src}
    return None


def probe_signals(checks, phantom, rotates_payto=None):
    """Collapse a host's live 402 checks into tri-state payment-safety signals.

    True = measured and matching. False = measured and MISmatching. None = not
    measurable: no check captured both the advertised and the live value. The
    old form scored "no detected mismatch" as a match, so a host whose probe
    timed out or never yielded a comparable pair read identically to one whose
    live 402 was actually read and compared; 1,533 of 3,290 origins in the
    2026-09-07 snapshot had no measurable pair at all. Comparisons use
    `is not None`, never truthiness, so an advertised price of zero against a
    real live charge is a measured mismatch, not a silent skip.

    rotates_payto: the probe's own two-quote test (probe.py asks twice; a
    different payTo each time means fresh addresses are minted by design). A
    rotating seller's live payTo is EXPECTED to differ from its listing, so a
    mismatch there is not evidence of misdirection; the signal becomes None
    (unverifiable against a listing) and the rotation travels with the dict.
    Dropping this evidence once made four named sellers, Tavily, Bytemine,
    Allium and Browserbase, wear a false ABORT.
    """
    cs = [c for c in (checks or []) if not c.get("inconclusive")]
    price_pairs = [r for r in (price_agrees(c) for c in cs) if r is not None]
    price_mism = any(r is False for r in price_pairs)
    payto_reads = [payto_agrees(c) for c in cs]
    payto_pairs = [p for p in payto_reads if p is not None]
    payto_mism = any(p is False for p in payto_pairs)
    if rotates_payto:
        payto = None                      # listing comparison does not apply
    else:
        payto = False if payto_mism else (True if payto_pairs else None)
    out = {
        "price_ok": False if price_mism else (True if price_pairs else None),
        "payto_ok": payto,
        "phantom": bool(phantom),
        "rotates_payto": bool(rotates_payto),
    }
    # Is the mismatch backed by anything? (12/17/26.) Either some other route of the same seller still
    # matches its listing, or the seller's own catalogue names the live address on every route that
    # differs (`own_names_live`, written by the probe). The key is present only when it applies.
    if payto is False:
        mism = [c for c, p in zip(cs, payto_reads) if p is False]
        routes = any(p is True for p in payto_reads)
        catalogue = bool(mism) and all(c.get("own_names_live") is True for c in mism)
        if routes or catalogue:
            out["payto_explained"] = ("both" if routes and catalogue else "routes" if routes else "catalogue")
    return out


# Network names the same chain goes by. A listing may say "base" where the live quote says "eip155:8453".
NETWORK_ALIASES = {
    "base": "eip155:8453", "base-mainnet": "eip155:8453", "base-sepolia": "eip155:84532",
    "ethereum": "eip155:1", "mainnet": "eip155:1", "optimism": "eip155:10", "bsc": "eip155:56",
    "polygon": "eip155:137", "arbitrum": "eip155:42161", "avalanche": "eip155:43114", "sei": "eip155:1329",
    "solana": "solana:5eykt4usfv8p8njdtrepy1vzqkqzkvdp", "solana-mainnet": "solana:5eykt4usfv8p8njdtrepy1vzqkqzkvdp",
}


def _accept_pairs(c, side):
    """Every (network, address) one side names for a checked route. New probe rows carry the whole list
    (`adv_accepts` / `live_accepts`); rows written before 12/17/26 carry one address and no network."""
    full = c.get(side + "_accepts")
    if full:
        out = []
        for row in full:
            try:
                net, addr = row[0], row[1]
            except Exception:
                continue
            if addr:
                n = str(net or "").strip().lower()
                out.append((NETWORK_ALIASES.get(n, n), str(addr).strip().lower()))
        if out:
            return out
    one = c.get(side + "_payto")
    return [("", str(one).strip().lower())] if one else []


def _prices(c, side):
    """Every (network, price in dollars) one side names for a checked route. Rows since 12/17/26 carry the
    price of each accept as the third item of `adv_accepts` / `live_accepts`; older rows carry one price."""
    out = []
    for row in c.get(side + "_accepts") or []:
        try:
            if len(row) > 2 and row[2] is not None:
                n = str(row[0] or "").strip().lower()
                out.append((NETWORK_ALIASES.get(n, n), float(row[2])))
        except (TypeError, ValueError):
            continue
    if not out and c.get(side + "_amount") is not None:
        out = [("", c[side + "_amount"])]
    return out


def price_agrees(c, tol=0.02):
    """Is the live price one the listing names? True, False, or None when a side has no price.

    The twin of payto_agrees, for the same reason: a quote lists several ways to pay and the probe kept only
    the first. On a network both sides name, some listed price there must be within `tol` of some live price
    there, on every such network. With no network in common, any listed price near any live price agrees."""
    listed, live = _prices(c, "adv"), _prices(c, "live")
    if not listed or not live:
        return None
    near = lambda a, b: abs(a - b) / max(a, b, 1e-12) <= tol
    nets = {n for n, _ in listed if n} & {n for n, _ in live if n}
    if nets:
        return all(any(near(a, b) for n1, a in listed if n1 == net for n2, b in live if n2 == net) for net in nets)
    return any(near(a, b) for _, a in listed for _, b in live)


def _address_kind(addr):
    return "evm" if addr.startswith("0x") and len(addr) == 42 else "other"


def payto_agrees(c):
    """Does the live quote pay an address the listing names? True, False, or None when nothing is comparable.

    A quote is a LIST of ways to pay (`accepts`): the same seller on Base and on Solana names two addresses, and
    the order is the seller's to choose. Until 12/17/26 the probe kept the first priceable accept on each side
    and compared those two strings. A re-test of all 236 red lights that day found 50 sellers wearing an ABORT
    for it: listed under their Solana address, quoting Base first, the listed address sitting in the same quote.

    The rule now. Where the listing and the live quote both name a network, the addresses on THAT network must
    overlap, on every such network (a Base address that changed is not excused by a Solana one that did not).
    Where they share no network label, compare by kind of address (EVM against EVM, anything else against
    anything else): a shared kind with no address in common is a mismatch. No shared kind means the listing does
    not cover the rail the quote offers, which is not measurable and is never a mismatch."""
    listed, live = _accept_pairs(c, "adv"), _accept_pairs(c, "live")
    if not listed or not live:
        return None
    nets = ({n for n, _ in listed if n} & {n for n, _ in live if n})
    if nets:
        return all({a for n, a in listed if n == net} & {a for n, a in live if n == net} for net in nets)
    reads = []
    for kind in ("evm", "other"):
        l = {a for _, a in listed if _address_kind(a) == kind}
        v = {a for _, a in live if _address_kind(a) == kind}
        if l and v:
            reads.append(bool(l & v))
    return all(reads) if reads else None


def _settled(r):
    """Did money actually move for this receipt? payment.paid is a bool on
    delivery receipts and an amount on accuracy receipts; both count only when
    truthy, so a free-tier or failed call is never 'paid' evidence."""
    try:
        return bool((r.get("payment") or {}).get("paid"))
    except Exception:
        return False


def verdict(host, probe, receipts, lb, free_cat=None, grades=None, charged_errors=None, renamed_urls=None):
    """The pure Preflight verdict. All inputs already looked up:
      probe:    {price_ok, payto_ok, phantom} or None  (free 402 checks)
      receipts: list of this host's receipt dicts       (paid delivery/accuracy)
      lb:       this host's leaderboard row or None      (on-chain demand)
      free_cat: free_category(text) result or None
      grades:   this site's published letter grades of the host, each
                {grade, title, url, date}, or None
    Returns the verdict dict rendered to /api/preflight.json and the seller badge.
    """
    host = (host or "").lower().replace("www.", "").split("/")[0]
    recs = receipts or []
    reasons = []
    # Evidence is split BEFORE any claim is made from it. A conclusive result is
    # one where the paid call produced something gradeable; inconclusive is our
    # failure to measure and supports no claim in either direction. Only
    # receipts whose payment actually settled back a "we paid this seller"
    # statement: a free-tier response is information, never verification.
    CONCLUSIVE = {"delivered", "short", "accurate", "off"}
    paid_recs = [r for r in recs if _settled(r)]
    conclusive_paid = [r for r in paid_recs if r["verdict"]["status"] in CONCLUSIVE]
    inconclusive = [r for r in recs if r["verdict"]["status"] not in CONCLUSIVE]
    free_concl = [r for r in recs if not _settled(r) and r["verdict"]["status"] in CONCLUSIVE]
    shorts = [r for r in paid_recs if r["verdict"]["status"] == "short"]
    delivered = [r for r in paid_recs if r["verdict"]["status"] == "delivered"]
    # 12/18/26 (Neil: "real answer under diff field name yellow at worst"): a short on a route that a LATER paid
    # call delivered in full is history; a short whose raw answer was read by hand as real data under other field
    # names (renamed_urls) is a yellow shape mismatch, never the red "returned none of its promised fields".
    _url = lambda r: (r.get("seller") or {}).get("url")
    superseded = [r for r in shorts if any(_url(d) == _url(r) and str(d.get("ts") or "") > str(r.get("ts") or "")
                                           for d in delivered)]
    live_shorts = [r for r in shorts if r not in superseded]
    renamed = [r for r in live_shorts if _url(r) in (renamed_urls or ())]
    severe = [r for r in live_shorts if r not in renamed and r["kind"] == "delivery"
              and len(r["promise"].get("fields") or []) >= 2
              and len(r["delivery"].get("missing") or []) == len(r["promise"]["fields"])]
    accurate = [r for r in paid_recs if r["kind"] == "accuracy" and r["verdict"]["status"] == "accurate"]
    offs = [r for r in paid_recs if r["kind"] == "accuracy" and r["verdict"]["status"] == "off"]
    # Probe signals are tri-state (see probe_signals): True and False are
    # measurements, None is "could not be measured" and never becomes a claim.
    probe_measured = bool(probe) and (probe.get("price_ok") is not None
                                      or probe.get("payto_ok") is not None
                                      or probe.get("phantom")
                                      or probe.get("rotates_payto"))

    # RED: money would go somewhere wrong, or paid-for goods did not arrive at all
    if probe and probe.get("payto_ok") is False:
        _why = {"routes": "its other routes still match their listings",
                "catalogue": "its own published catalogue names the live address",
                "both": "its own published catalogue names the live address and its other routes still match their listings",
                }.get(probe.get("payto_explained"))
        if _why:
            reasons.append(("yellow", "Its live payment address differs from its directory listing on at least one "
                                      f"route, but {_why}. That is what a wallet change looks like, and a directory "
                                      "updates a listing only when a payment settles there. Read the payTo from the "
                                      "live 402 and confirm it before paying."))
        else:
            reasons.append(("red", "Its live payment address does not match its listing. Money would go to an address the directory does not name."))
    if probe and probe["phantom"]:
        reasons.append(("red", "Phantom paywall: it returns a priced 402 for routes that cannot exist, which "
                               "means its payment middleware runs before route validation. A quote is not "
                               "evidence of a real endpoint, and a paid call to a wrong route may settle and "
                               "return nothing."))
    if severe:
        reasons.append(("red", f"Paid in full and returned none of its {len(severe[0]['promise']['fields'])} promised fields, confirmed on two calls."))
    # YELLOW: pay, but verify
    # Our own published grade, when it is a D or an F. The worst one, and the newest of those.
    low_grades = sorted((g for g in (grades or []) if str(g.get("grade") or "").strip().upper()[:1] in ("D", "F")),
                        key=lambda g: (0 if str(g["grade"]).strip().upper().startswith("F") else 1, str(g.get("date") or "")),
                        reverse=False)
    if low_grades:
        _fs = [g for g in low_grades if str(g["grade"]).strip().upper().startswith("F")] or low_grades
        _g = max(_fs, key=lambda g: str(g.get("date") or ""))
        reasons.append(("yellow", f'We graded this seller {str(_g["grade"]).strip()}'
                                  + (f' on {_g["date"]}' if _g.get("date") else "")
                                  + f' after paying it: "{_g.get("title", "")}" {_g.get("url", "")}'.rstrip()))
    # Paid, and answered with an error and no data, while the payment settled on chain (12/17/26). Not a
    # confirmed fault yet, so yellow and not red: a second round decides. charged_errors = {"n", "date", "url"}.
    if charged_errors and charged_errors.get("n") and charged_errors.get("cleared"):
        # 12/18/26: fixed and bought again. The errors stay on the record; they are no longer a warning.
        _n, _c = charged_errors["n"], charged_errors["cleared"]
        reasons.append(("info", (f'We paid this seller {_n} time{"s" if _n != 1 else ""}'
                                 + (f' on {charged_errors["date"]}' if charged_errors.get("date") else "")
                                 + " and each call answered an error with no data, while each payment settled on chain. "
                                 + f'It has since fixed the fault: the same request{"s" if _c.get("n", 1) != 1 else ""} '
                                 + f'delivered when we bought {"them" if _c.get("n", 1) != 1 else "it"} again on {_c.get("date")}. '
                                 + (charged_errors.get("url") or "")).rstrip()))
    elif charged_errors and charged_errors.get("n"):
        _n = charged_errors["n"]
        _head = (f'We paid this seller {_n} time{"s" if _n != 1 else ""}'
                 + (f' on {charged_errors["date"]}' if charged_errors.get("date") else "")
                 + " and each call answered an error with no data, while each payment settled on chain. ")
        if (charged_errors.get("rounds") or 1) >= 2:
            # A second purchase, made later, failed the same way: confirmed, so red (12/17/26).
            reasons.append(("red", (_head + "A second round, made later, was charged and failed the same way. "
                                    + (charged_errors.get("url") or "")).rstrip()))
        else:
            reasons.append(("yellow", (_head + "Not yet confirmed by a second round. "
                                       + (charged_errors.get("url") or "")).rstrip()))
    if probe and probe.get("price_ok") is False:
        reasons.append(("yellow", "Its live quote disagrees with its listing. Budget from the live 402, never from the listing."))
    _plain = [r for r in live_shorts if r not in renamed and r not in severe]
    if _plain and not severe:
        reasons.append(("yellow", f"Underdelivered on {len(_plain)} paid call(s): a real response missing promised fields, confirmed on two calls."))
    if renamed:
        reasons.append(("yellow", f"Paid and got a real answer on {len(renamed)} call(s), but not in the shape its listing "
                                  "promises: the promised fields came back under other names or in another layout, "
                                  "confirmed on two calls. Check the response shape before relying on its listing."))
    for r in superseded:
        _when = [str(d.get("ts") or "")[:10] for d in delivered if _url(d) == _url(r) and str(d.get("ts") or "") > str(r.get("ts") or "")]
        reasons.append(("info", f"A paid call to {_url(r)} came back short on {str(r.get('ts') or '')[:10]}; the same route "
                                f"delivered in full when we bought it again on {max(_when)}."))
    if offs:
        reasons.append(("yellow", f"Returned a number outside tolerance against a primary source on {len(offs)} paid check(s)."))
    # GOOD: positive, MEASURED evidence only. An unmeasured signal never
    # produces match text; that is the whole point of the tri-state.
    if delivered:
        reasons.append(("good", f"Delivered everything its schema promised on {len(delivered)} paid call(s), each with a verifiable receipt."))
    if accurate:
        reasons.append(("good", f"Returned an accurate number against a primary source on {len(accurate)} check(s)."))
    if probe and probe.get("payto_ok") is True and not probe["phantom"]:
        reasons.append(("good", "Its live payment address matches its listing."))
    if probe and probe.get("price_ok") is True and not probe["phantom"]:
        reasons.append(("good", "Its live quote matches its listed price."))
    # INFO: context that does NOT move the light
    if probe and probe.get("rotates_payto"):
        reasons.append(("info", "It issues a fresh receiving address per request (confirmed across two live "
                                "quotes), so a listing comparison does not apply to its payTo. That is a "
                                "design choice, not misdirection. Read the payTo from the live 402, as always."))
    if probe and not probe["phantom"]:
        _unmeasured = [n for n, k in (("live price", "price_ok"), ("payment address", "payto_ok"))
                       if probe.get(k) is None and not (k == "payto_ok" and probe.get("rotates_payto"))]
        if _unmeasured:
            reasons.append(("info", f"Its {' and '.join(_unmeasured)} could not be measured against its "
                                    f"listing on the free probe, so that is unknown, not verified."))
    if free_cat:
        reasons.append(("info", f"This looks like {free_cat['label']} data, which is available free from "
                                f"{free_cat['source']}. A paid call buys packaging or convenience, not exclusive "
                                f"data, so confirm you need it before paying."))
    if lb and lb.get("demand") == "one wallet":
        reasons.append(("info", "Almost all its revenue comes from a single wallet, so volume is not broad demand."))
    if free_concl:
        reasons.append(("info", f"{len(free_concl)} conclusive result(s) came from calls with no settled "
                                f"payment (free tier or failed settlement); informative, but not paid verification."))
    if not recs:
        reasons.append(("info", "Not yet bought from, so delivery is unverified. Absence of a grade is not a bad grade."))
    elif not conclusive_paid:
        reasons.append(("info", f"{len(recs)} recorded attempt(s), but none settled a payment with a "
                                f"conclusive result, so delivery is unverified. Absence of a grade is not a bad grade."))

    # Payment history: the proof a probe-only safety checker cannot show. Every
    # receipt is one call we PAID for, so these are real spends against this exact
    # seller, not an inspection of its 402 challenge. This is the differentiator to
    # surface everywhere the verdict travels (preflight.json, MCP, preflight-x402).
    history = None
    if recs:
        dates = sorted(r.get("ts") for r in (paid_recs or recs) if r.get("ts"))
        first = dates[0] if dates else None
        last = dates[-1] if dates else None
        span = None
        if first and last and first != last:
            try:
                from datetime import date as _date
                span = (_date.fromisoformat(str(last)[:10]) - _date.fromisoformat(str(first)[:10])).days
            except Exception:
                span = None
        latest = max((r for r in (paid_recs or recs) if r.get("ts")), key=lambda r: r["ts"], default=None)
        # Freshness: how recent the newest paid check is. A verified verdict is only
        # as good as it is fresh, so the age travels with the verdict everywhere.
        age_days = None
        if last:
            try:
                # The first ten characters: a receipt's date has been written both as a day and as a day
                # with a time, and the second form made this fail silently, so the age was never shown.
                from datetime import date as _date
                age_days = (_date.today() - _date.fromisoformat(str(last)[:10])).days
            except Exception:
                age_days = None
        history = {
            "times_paid": len(paid_recs), "attempts": len(recs),
            "inconclusive": len(inconclusive),
            "first_paid": first, "last_paid": last,
            "last_paid_age_days": age_days, "span_days": span,
            "delivered": len(delivered), "accurate": len(accurate), "disputed": len(shorts),
            "last_verdict": (latest or {}).get("verdict", {}).get("status"),
        }
        # Stated in words at good level so it shows in the reasons an agent
        # reads, but ONLY when a payment actually settled: 102 hosts once wore
        # "we have paid this seller" off receipts that never settled a cent.
        # A count of real spends never moves a light on its own, so this is safe.
        if paid_recs:
            _span_txt = (f" over {span} day{'s' if span != 1 else ''}" if span else "")
            reasons.insert(0, ("good",
                f"We have paid this seller {len(paid_recs)} time{'s' if len(paid_recs) != 1 else ''}{_span_txt} with a real "
                f"wallet: {len(delivered)} delivered in full, {len(accurate)} graded accurate, {len(shorts)} "
                f"underdelivered. This verdict is built on spend, not a probe of its paywall."))

    has_data = bool(probe or recs or lb or low_grades or (charged_errors and charged_errors.get("n")))
    has_red = any(l == "red" for l, _ in reasons)
    has_yellow = any(l == "yellow" for l, _ in reasons)
    has_good = any(l == "good" for l, _ in reasons)
    # Green requires AFFIRMATIVE measured evidence, not merely the absence of a
    # detected problem: a probe that answered but measured nothing, or a host
    # known only from the settlement tape, stays UNRATED rather than wearing a
    # green it never earned. Red and yellow still fire from measurements alone.
    light = ("gray" if not has_data else "red" if has_red else "yellow" if has_yellow
             else ("green" if has_good else "gray"))
    score = None
    if light != "gray":
        score = max(0, 100 - sum(45 if l == "red" else 20 if l == "yellow" else 0 for l, _ in reasons))

    # Confidence: HOW MUCH this verdict is backed by, orthogonal to the light. The
    # site's whole claim is that it PAYS, yet 82% of green verdicts are probe-only
    # and score identically to sellers we paid dozens of times. A green a real
    # wallet has tested is not the same evidence as a green we only glanced at, so
    # the depth is made explicit: "verified" (paid this seller) outranks "checked"
    # (free live probe only) outranks "unproven" (listed, not yet checked). This is
    # the differentiator over probe-only checkers, surfaced instead of averaged away.
    # "verified" is the claim a wallet moved money AND the result was gradeable.
    # 70 hosts once wore it off receipts that were all inconclusive and 102 off
    # receipts that never settled a payment; existence of a record is not
    # evidence, its conclusiveness is.
    # "not yet paid" was written here for a seller the reasons above said we HAD paid: eight verdicts on
    # 12/17/26 read "We have paid this seller 1 time" beside "not yet paid" (agent402.tools). A payment
    # that settled without a result we could judge is a payment, and is said as one.
    _paid_note = ("not yet paid" if not paid_recs else
                  f"paid {len(paid_recs)} time{'s' if len(paid_recs) != 1 else ''}, with no result we could judge")
    if conclusive_paid:
        confidence = "verified"
        _fresh = ""
        if age_days == 0:
            _fresh = ", most recently today"
        elif age_days == 1:
            _fresh = ", most recently yesterday"
        elif age_days:
            _fresh = f", most recently {age_days} days ago"
        confidence_basis = (f"backed by {len(conclusive_paid)} settled payment"
                            f"{'s' if len(conclusive_paid) != 1 else ''} to this seller "
                            f"with a conclusive result{_fresh}")
    elif probe_measured:
        confidence = "checked"
        confidence_basis = f"free live checks only (live price and payTo vs the listing); {_paid_note}"
    elif probe:
        confidence = "unproven"
        confidence_basis = ("answered a live probe, but neither its price nor its payment address "
                            f"could be measured against the listing; {_paid_note}")
    elif recs:
        confidence = "unproven"
        confidence_basis = (f"{len(recs)} recorded attempt{'s' if len(recs) != 1 else ''}, but none "
                            f"settled a payment with a conclusive result")
    else:
        confidence = "unproven"
        confidence_basis = "listed in the directory, but not yet checked live or paid"

    return {"host": host, "light": light, "score": score, "confidence": confidence,
            "confidence_basis": confidence_basis,
            "reasons": [{"level": l, "text": t} for l, t in reasons],
            "checked_live": bool(probe), "receipts": len(recs),
            "settled_payments": len(paid_recs), "disputes": len(shorts),
            "delivered": len(delivered), "accurate": len(accurate),
            "history": history, "free_alternative": free_cat}
