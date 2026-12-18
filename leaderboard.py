#!/usr/bin/env python3
"""Revenue leaderboard: who actually got paid, over 1, 7 and 30 days.

Built from the daily settlement tape in data/history/. Each file is one 24-hour
sweep of USDC transfers on Base to the payment address a service asks us to pay.

Windows are only as deep as the tape. With one day collected, the 24-hour column
is real and the 7 and 30-day columns say so rather than quietly reporting a
one-day number under a seven-day heading. They fill in as the daily job runs.

Writes data/leaderboard.json for the site.
"""
import glob, gzip, json, math, os, re, time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
HIST = os.path.join(DATA, "history")

# The zero and dead addresses are USDC burns/redemptions, never a seller's revenue.
# One seller once returned 0x0 as a payTo in a 402, so every burn on the chain got
# mapped to it and the headline read $138M. Transfers to these are excluded from
# settlement everywhere: the total, the rows, and the address->host map.
BURN_ADDRS = {"0x0000000000000000000000000000000000000000",
              "0x000000000000000000000000000000000000dead"}


def _brandiness(r):
    """Prefer the most brand-like domain among listings that share a wallet."""
    d = r["origin"].lower()
    noise = sum(t in d for t in ("vercel.app", "run.app", "onrender.com",
                                 "railway.app", "workers.dev", "-git-"))
    return (noise, d.count("-"), len(d))


def _owners_from_origins(origins):
    """{payTo address: the service that advertised it} for one probe snapshot."""
    owners = defaultdict(list)
    for r in origins or []:
        # The probe records payTo as a {address: count} dict; older runs used a
        # payto_addresses list. Read both, or every Base address silently stops
        # resolving and the leaderboard shows bare 0x strings.
        addrs = r.get("payto")
        if isinstance(addrs, dict):
            addrs = list(addrs.keys())
        elif not isinstance(addrs, list):
            addrs = r.get("payto_addresses") or []
        for a in addrs:
            if a and a.lower() not in BURN_ADDRS:
                owners[a.lower()].append(r)
    out = {}
    for addr, rows in owners.items():
        head = sorted(rows, key=_brandiness)[0]
        hosts = sorted({r["origin"] for r in rows})
        out[addr] = {"service": head.get("service") or head["origin"], "host": head["origin"],
                     "grade": head.get("grade"), "shares": len(rows),
                     # Who else advertises this address. The row is named after ONE host, but the
                     # dollars are everything paid to the address; without this list nobody can
                     # tell a single seller from several hosts pooled behind one wallet.
                     "hosts": [h for h in hosts if h != head["origin"]],
                     "names": len(name_families(hosts)) if len(hosts) > 1 else 1}
    return out


# --- who shares a payment address ------------------------------------------------
# 11/20/26. Money is counted by address, and 392 of the 2,175 advertised addresses were
# advertised by more than one host. Most are one site under two hostnames (a brand domain
# plus its deploy URL), but 180 carried two or more different-looking names. Some sellers
# settle through a facilitator and say so in their own docs (SafeGate's reads: payTo is
# "the facilitator's treasury, not SafeGate"), so volume at such an address belongs to
# every seller behind it. The old flag was a bare "shared wallet" chip. These helpers say
# how many hosts and how many names.
#
# This counts NAMES, not owners. Two names can be one operator with two brands; one name
# family can, rarely, be two unrelated sites that happen to share a word. So the site only
# ever states what is checkable: which hostnames advertise the address.
_PLATFORM_SUFFIXES = ("vercel.app", "onrender.com", "workers.dev", "run.app", "railway.app", "github.io",
                      "netlify.app", "fly.dev", "pages.dev", "herokuapp.com", "zeabur.app", "replit.app",
                      "web.app", "azurewebsites.net", "amazonaws.com", "cloudfront.net", "ngrok-free.app",
                      "ngrok.app", "deno.dev", "supabase.co", "hf.space", "trycloudflare.com", "zuplo.dev",
                      "sslip.io")
_TWO_PART_TLDS = ("co.uk", "com.br", "com.au", "co.jp", "co.in", "com.cn", "co.kr", "com.tr", "com.mx")
_GENERIC_WORDS = {"www", "api", "app", "apps", "mcp", "x402", "402", "pay", "agent", "agents", "staging",
                  "preview", "prod", "production", "dev", "git", "new", "main", "test", "demo", "beta",
                  "the", "web", "site", "server", "service", "services", "gateway", "proxy"}
SHARED_HOSTS_CAP = 12      # hosts listed per row; the count is always the full number


def _site_key(host):
    """The part of a hostname that names the site: the tenant label on a hosting platform
    (alpha-omega.vercel.app -> alpha-omega), otherwise the registrable name (api.exa.ai -> exa)."""
    h = (host or "").lower().split(":")[0]
    if h.startswith("www."):
        h = h[4:]
    for p in _PLATFORM_SUFFIXES:
        if h.endswith("." + p):
            labels = h[: -len(p) - 1].split(".")
            # the tenant sits next to the platform; skip a short region label (name.d2.zuplo.dev)
            return next((x for x in reversed(labels) if len(x) >= 3), labels[-1])
    parts = h.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_TLDS:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else h


def _name_tokens(key):
    """Words in a site key that could identify it. Generic words and deploy hashes are dropped."""
    toks = {t for t in re.split(r"[^a-z0-9]+", key)
            if len(t) >= 3 and t not in _GENERIC_WORDS and not re.fullmatch(r"[0-9a-f]{6,}", t)}
    return toks or {key}


def name_families(hosts):
    """Group hostnames that plainly carry the same name: ax1.vc with ax1-new.vercel.app,
    blockrun.ai with blockrun-staging-67f24c9.vercel.app. Returns a list of sorted groups."""
    hosts = sorted(set(hosts))
    parent = {h: h for h in hosts}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    toks = {h: _name_tokens(_site_key(h)) for h in hosts}
    for i, a in enumerate(hosts):
        for b in hosts[i + 1:]:
            same = bool(toks[a] & toks[b]) or any(
                min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x))
                for x in toks[a] for y in toks[b])
            if same:
                parent[find(a)] = find(b)
    fam = defaultdict(list)
    for h in hosts:
        fam[find(h)].append(h)
    return sorted(fam.values())


def shared_fields(meta):
    """The row fields that say who else is paid at this address. All None when it is not shared."""
    others = (meta or {}).get("hosts") or []
    if not others:
        return {"shared_host_count": None, "shared_names": None, "shared_hosts": None}
    return {"shared_host_count": len(others) + 1,          # this host included
            "shared_names": (meta or {}).get("names") or 1,
            "shared_hosts": others[:SHARED_HOSTS_CAP]}


HISTORY_FILE = "payto_history.json"


def payto_history(update=None, as_of=None, write=True):
    """Every payTo we have ever seen a host advertise, newest claim winning.

    Sellers rotate their payment address. Resolving addresses from TODAY's probe
    alone means money that arrived at the old one stops resolving to anybody:
    api.surplusintelligence.ai moved wallet on 2026-09-12 and its earlier $20k
    week rendered as a bare hex string, dropped from the ranking and counted as
    unattributed. This keeps the old claim so the history stays named.

    Load-merge-write, never overwrite: an address seen once is never forgotten.
    Backfills from the gzipped probe archive the first time it runs.
    """
    path = os.path.join(DATA, HISTORY_FILE)
    doc = {"generated": None, "addresses": {}}
    if os.path.exists(path):
        try:
            doc = json.load(open(path))
        except Exception:
            doc = {"generated": None, "addresses": {}}
    addrs = doc.setdefault("addresses", {})
    seeds = []
    if not addrs:
        # oldest first, so the newest claim on an address wins
        for f in sorted(glob.glob(os.path.join(DATA, "probe", "probe_*.json.gz"))):
            try:
                with gzip.open(f, "rt") as fh:
                    snap = json.load(fh)
                seeds.append((snap.get("date") or os.path.basename(f)[6:16], snap.get("origins")))
            except Exception:
                continue
    if update is not None:
        seeds.append((as_of or time.strftime("%Y-%m-%d"), update))
    for day, origins in seeds:
        for a, meta in _owners_from_origins(origins).items():
            prev = addrs.get(a)
            addrs[a] = {"host": meta["host"], "service": meta["service"],
                        "first_seen": (prev or {}).get("first_seen") or day,
                        "last_seen": day}
    if write and seeds:
        doc["generated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp = path + ".tmp"
        json.dump(doc, open(tmp, "w"), indent=1)
        os.replace(tmp, path)
    return addrs


def address_to_service(write_history=True):
    """Map each payment address to the service that asked us to pay it.

    Today's probe is authoritative. An address no host advertises TODAY falls
    back to the last host that did (see payto_history), marked `retired` so a
    caller can tell a live address from one a seller has rotated away from.
    """
    latest = json.load(open(os.path.join(DATA, "latest.json")))
    out = _owners_from_origins(latest.get("origins"))
    hist = payto_history(update=latest.get("origins"), as_of=latest.get("date"),
                         write=write_history)
    for addr, h in hist.items():
        if addr not in out:
            out[addr] = {"service": h["service"], "host": h["host"], "grade": None,
                         "shares": 0, "retired": True, "last_advertised": h.get("last_seen")}
    return out


def load_days():
    """Base settlement files only. The Solana files live under the same prefix
    but a different shape, so they are matched by their own name and loaded
    separately; globbing them in here would crash the Base aggregation."""
    days = []
    for f in sorted(glob.glob(os.path.join(HIST, "settlements_*.json"))):
        if "solana" in os.path.basename(f):
            continue
        try:
            d = json.load(open(f))
        except Exception:
            continue
        days.append(d)
    return days


def load_solana(n):
    """Per-host Solana inflow over the most recent n daily sweeps.

    Kept separate from the Base tape and merged only into the headline revenue,
    because outflow and payer concentration are not swept on Solana. Folding
    Solana inflow into demand-shape metrics computed from Base alone would
    quietly corrupt them, so those stay Base-measured and labelled.
    """
    files = sorted(f for f in glob.glob(os.path.join(HIST, "settlements_solana_*.json")))
    files = files[-n:] if n <= len(files) else files
    per = defaultdict(lambda: {"usdc": 0.0, "settlements": 0, "payers": 0, "days": 0})
    dates = []
    for f in files:
        try:
            d = json.load(open(f))
        except Exception:
            continue
        dates.append(d.get("generated", "")[:10])
        for w, v in (d.get("by_wallet") or {}).items():
            host = v.get("host") or "?"
            if host == "?":
                continue
            p = per[host]
            p["usdc"] += v.get("usdc", 0.0)
            p["settlements"] += v.get("settlements", 0)
            p["payers"] = max(p["payers"], v.get("unique_payers", 0))
            p["days"] += 1
    return per, len(files)



def demand_label(payers, repeat, top1, hhi):
    """Plain-language read on whether the money looks like independent demand.

    Thresholds are stated rather than hidden in a score, because the components
    matter more than any number we could roll them into. A high concentration is
    a flag and not a verdict: one large legitimate customer looks identical to a
    wallet paying itself, and this measurement cannot tell them apart.
    """
    if not payers:
        return None
    if top1 is not None and (top1 >= ONE_WALLET_SHARE or (hhi is not None and hhi >= 0.8)):
        return "one wallet"
    if payers <= 5:
        return "thin"
    if payers >= 20 and (top1 is None or top1 <= 0.35) and (hhi is None or hhi <= 0.15):
        return "broad"
    return "mixed"


# The Organic Demand Score rubric, in one place. organic_score() applies it and
# /grading publishes it, so the page can never describe weights the score does not use.
ODS_PARTS = [
    ("breadth",    "How many different wallets paid (full marks at 100)", 40),
    ("dispersion", "How evenly the dollars are spread across those wallets", 40),
    ("repeat",     "How many buyers came back (full marks at 30%)", 20),
]
ODS_W = {k: pts for k, _, pts in ODS_PARTS}
BREADTH_FULL_AT = 100          # distinct payers for full breadth marks
REPEAT_FULL_AT = 0.30          # returning share for full repeat marks
ODS_FLAG_BELOW = 40            # /organic flags a score under this
ONE_WALLET_SHARE = 0.9         # one wallet this share of the dollars or more

# Seller-funded demand (Neil 12/5/26, "post and fix"). api-xpay.com made 1 in 5 Base x402
# payments over 30 days by sending its own USDC to fresh wallets that paid it straight back,
# and the shape score above called it "mixed", organic 65: rotating wallets pass breadth,
# spread and repeat. The payout ratio cannot catch this (retired 8/30 for conflating recyclers
# with treasuries and resellers). The specific chain fact can: the seller sent USDC to a wallet
# BEFORE that wallet first paid it. research/self_funding/order_census.py measures it per tape
# day. A seller whose dollars on a measured day came mostly from such wallets is labelled
# "seller-funded" for any window holding that day (worst day carried, like concentration), and
# its Organic Demand Score is 0. A shape on chain, not a verdict on intent.
SELLER_FUNDED_SHARE = 0.5
SELF_FUNDING_DIR = os.path.join(HERE, "research", "self_funding")


def load_seller_funded(path=SELF_FUNDING_DIR):
    """{tape day: {address: order-census row}} from every order_<day>.json written so far."""
    out = {}
    for f in sorted(glob.glob(os.path.join(path, "order_*.json"))):
        day = os.path.basename(f)[len("order_"):-len(".json")]
        try:
            rows = json.load(open(f)).get("rows", [])
        except (OSError, ValueError):
            continue
        out[day] = {r["seller"].lower(): r for r in rows if r.get("seller")}
    return out


def seller_funded_in(addr, dates, sf):
    """The worst measured day in `dates` on which `addr` took SELLER_FUNDED_SHARE or more of its
    dollars from wallets it had funded first, or None."""
    worst = None
    for d in dates:
        r = (sf.get(d) or {}).get(addr.lower())
        if not r or (r.get("prefunded_share") or 0) < SELLER_FUNDED_SHARE:
            continue
        if worst is None or r["prefunded_share"] > worst["share"]:
            worst = {"share": round(r["prefunded_share"], 4), "day": d,
                     "wallets": r.get("funded_before"), "usdc": round(r.get("usdc_from_prefunded") or 0, 4)}
    return worst


def organic_score(payers, repeat, top1, hhi, settlements):
    """Organic Demand Score, 0 to 100: how much of a service's traffic looks like
    independent buyers rather than one wallet.

    Three components, each returned alongside the total so the number can always
    be taken apart:

      breadth    40   how many distinct wallets paid, on a log scale
      dispersion 40   how evenly the dollars fell across them, from the HHI
      repeat     20   what share of payers came back

    Deliberately NOT included: revenue, and whether money flowed straight back
    out. A big number is not evidence of real demand, and outflow is as often
    cost of goods as it is recycling. The payout ratio is kept as a raw chain
    fact only; it is never turned into a wash verdict, because it cannot tell a
    recycler from an operational treasury or a reseller. Demand-realness rests on
    payer concentration and this score alone.

    This measures shape, not honesty. One large genuine customer and a wallet
    paying itself produce the same low score, and nothing on chain separates
    them.
    """
    if not payers:
        return None

    def clamp(x):
        return max(0.0, min(1.0, x))

    breadth = ODS_W["breadth"] * clamp(math.log10(payers) / math.log10(BREADTH_FULL_AT))

    conc = hhi
    if conc is None and top1 is not None:
        conc = top1 * top1                                     # crude floor from top1 alone
    dispersion = ODS_W["dispersion"] * clamp((1.0 - conc) / 0.95) if conc is not None else None

    repeat_rate = (repeat / payers) if payers else 0.0
    repeats = ODS_W["repeat"] * clamp(repeat_rate / REPEAT_FULL_AT)

    parts = {"breadth": round(breadth, 1),
             "dispersion": round(dispersion, 1) if dispersion is not None else None,
             "repeat": round(repeats, 1)}
    if dispersion is None:
        return {"score": None, "parts": parts, "confidence": "unknown",
                "note": "no concentration data for this window"}

    total = breadth + dispersion + repeats
    n = settlements or 0
    if n < 10 or payers < 3:
        conf = "low"
    elif n < 100:
        conf = "medium"
    else:
        conf = "high"
    return {"score": round(total), "parts": parts, "confidence": conf,
            "repeat_rate": round(repeat_rate, 3)}


def main():
    days = load_days()
    if not days:
        raise SystemExit("no settlement history yet; run sweep.py first")

    a2s = address_to_service()
    today = time.strftime("%Y-%m-%d")

    def window(n):
        """Aggregate the most recent n dated sweeps."""
        picked = days[-n:] if n <= len(days) else days
        agg = defaultdict(lambda: {"settlements": 0, "usdc": 0.0, "usdc_out": 0.0, "payers": 0,
                                   "repeat": 0, "top1": None, "top5": None, "hhi": None})
        for d in picked:
            for addr, v in d["by_address"].items():
                if addr.lower() in BURN_ADDRS:
                    continue  # burns/redemptions, not payments to any seller
                a = agg[addr.lower()]
                a["settlements"] += v["settlements"]
                a["usdc"] += v["usdc"]
                a["usdc_out"] += v.get("usdc_out", 0.0)
                a["payers"] = max(a["payers"], v["unique_payers"])
                a["repeat"] = max(a["repeat"], v.get("repeat_payers", 0))
                # concentration is a property of a day, so carry the worst one
                for k, src in (("top1", "top_payer_share"), ("top5", "top5_payer_share"),
                               ("hhi", "payer_hhi")):
                    x = v.get(src)
                    if x is not None:
                        a[k] = x if a[k] is None else max(a[k], x)
        return agg, len(picked), [d["date"] for d in picked]

    out = {"generated": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
           "days_collected": len(days),
           "first_day": days[0]["date"], "last_day": days[-1]["date"],
           "windows": {}}

    SF = load_seller_funded()
    for label, n in (("1d", 1), ("7d", 7), ("30d", 30)):
        agg, got, dates = window(n)
        rows = []
        for addr, v in agg.items():
            meta = a2s.get(addr, {})
            sf = seller_funded_in(addr, dates, SF) if (v.get("usdc") or 0) > 0 else None
            # Paid-demand metrics require PAID demand (D3): eleven address-days
            # of zero-dollar transfers once earned demand scores of 40-60. No
            # dollars, no demand shape; the row stays (it is real chain
            # activity) but carries no score or label.
            if (v.get("usdc") or 0) > 0:
                ods = organic_score(v["payers"], v["repeat"], v["top1"], v["hhi"],
                                    v["settlements"])
            else:
                ods = None
            rows.append({
                "address": addr,
                "service": meta.get("service") or addr[:10] + "…",
                "host": meta.get("host", ""),
                "grade": meta.get("grade"),
                # True when no host advertises this address TODAY and the name
                # comes from the last host that did (a rotated payTo).
                "payto_retired": bool(meta.get("retired")) or None,
                "shared_wallet": meta.get("shares", 1) > 1,
                **shared_fields(meta),
                "usdc": round(v["usdc"], 4),
                "usdc_out": round(v["usdc_out"], 4),
                "kept": round(v["usdc"] - v["usdc_out"], 4),
                # Outflow is kept as a raw chain fact only, never turned into a
                # wash verdict. The old `circular` flag (usdc_out/usdc >= 0.9)
                # conflated three different things: a recycler, an operational
                # treasury with unrelated outflows (blockrun sent out ~34x its
                # x402 income), and a broad reseller passing through cost of goods.
                # Demand-realness is judged by payer concentration and ODS instead,
                # the same basis market.py uses. Retired 2026-08-30.
                "payout_pct": round(100 * v["usdc_out"] / v["usdc"], 1) if v["usdc"] else None,
                "settlements": v["settlements"],
                "payers": v["payers"],
                "avg_ticket": round(v["usdc"] / v["settlements"], 6) if v["settlements"] else None,
                # The shape of demand, not just its size. A total cannot tell you
                # whether a thousand buyers or one wallet produced it.
                "repeat_payers": v["repeat"],
                "top_payer_share": v["top1"],
                "top5_payer_share": v["top5"],
                "payer_hhi": v["hhi"],
                "demand": ("seller-funded" if sf else
                           demand_label(v["payers"], v["repeat"], v["top1"], v["hhi"])
                           if (v.get("usdc") or 0) > 0 else None),
                # Organic Demand Score: the shape of the demand as one number,
                # with its components kept so it can always be taken apart.
                # Zero when the seller funded its own buyers (see SELLER_FUNDED_SHARE);
                # the parts stay, so the shape it would otherwise have scored is visible.
                "organic_score": (0 if sf and ods and ods.get("score") is not None
                                  else (ods or {}).get("score")),
                "seller_funded": sf,
                "organic_parts": (ods or {}).get("parts"),
                "organic_confidence": (ods or {}).get("confidence"),
                # Every shape metric above is measured on Base only. Revenue below
                # is made cross-chain; these stay Base-sampled and say so.
                "demand_measured_on": "base",
                "base_usdc": round(v["usdc"], 4),
                "chains": {"base": {"usdc": round(v["usdc"], 4), "settlements": v["settlements"]}},
            })

        # --- fold in Solana, the other 41% of the market -----------------------
        # Revenue and settlement counts are simply additive across chains and
        # exact. A host that settles on both now shows its true total; a host that
        # settles only on Solana appears for the first time.
        sol, _sdays = load_solana(n)
        by_host = {}
        for r in rows:
            if r.get("host"):
                by_host.setdefault(r["host"], r)
        for host, sv in sol.items():
            su = round(sv["usdc"], 4)
            if host in by_host:
                r = by_host[host]
                r["usdc"] = round(r["usdc"] + su, 4)
                r["settlements"] += sv["settlements"]
                r["kept"] = round(r["usdc"] - r["usdc_out"], 4)
                r["payout_pct"] = round(100 * r["usdc_out"] / r["usdc"], 1) if r["usdc"] else None
                r["avg_ticket"] = round(r["usdc"] / r["settlements"], 6) if r["settlements"] else None
                r["chains"]["solana"] = {"usdc": su, "settlements": sv["settlements"],
                                         "payers": sv["payers"]}
            else:
                ods = organic_score(sv["payers"], 0, None, None, sv["settlements"])
                rows.append({
                    "address": None, "service": host, "host": host,
                    "grade": (a2s.get("", {}) or {}).get("grade"),
                    "shared_wallet": False,
                    "usdc": su, "usdc_out": 0.0, "kept": su, "payout_pct": None,
                    "settlements": sv["settlements"],
                    "payers": sv["payers"],
                    "avg_ticket": round(su / sv["settlements"], 6) if sv["settlements"] else None,
                    "repeat_payers": 0, "top_payer_share": None, "top5_payer_share": None,
                    "payer_hhi": None,
                    "demand": demand_label(sv["payers"], 0, None, None),
                    "organic_score": (ods or {}).get("score"),
                    "organic_parts": (ods or {}).get("parts"),
                    "organic_confidence": (ods or {}).get("confidence"),
                    "demand_measured_on": "solana",
                    "base_usdc": 0.0,
                    "chains": {"solana": {"usdc": su, "settlements": sv["settlements"],
                                          "payers": sv["payers"]}},
                })
        rows.sort(key=lambda r: -r["usdc"])
        # The ranked list is services we can name. A payTo wallet that resolves to
        # no advertised endpoint (host is empty) is real settlement money but not a
        # reviewable service, so it is kept in the totals below and dropped from the
        # displayed ranking rather than shown as a bare hex address masquerading as
        # a service. Only fully unattributed rows are dropped; a Solana-only host
        # keeps its name.
        _ranked = [r for r in rows if r.get("host")]
        out["windows"][label] = {
            "days_wanted": n, "days_have": got, "complete": got >= n,
            "dates": dates,
            "total_usdc": round(sum(r["usdc"] for r in rows), 2),
            "total_kept": round(sum(r["kept"] for r in rows), 2),
            "total_settlements": sum(r["settlements"] for r in rows),
            "unattributed_usdc": round(sum(r["usdc"] for r in rows if not r.get("host")), 2),
            "rows": _ranked[:60],
        }

    json.dump(out, open(os.path.join(DATA, "leaderboard.json"), "w"), indent=1)

    w = out["windows"]["1d"]
    print(f"tape: {len(days)} day(s), {out['first_day']} to {out['last_day']}")
    print(f"24h: ${w['total_usdc']:,.2f} across {w['total_settlements']:,} settlements\n")
    print(f"{'':2} {'service':30s} {'received':>11s} {'payout':>8s}")
    for i, r in enumerate(w["rows"][:12], 1):
        pct = f"{r['payout_pct']:.0f}%" if r.get("payout_pct") is not None else "-"
        print(f"{i:2d} {r['service'][:30]:30s} ${r['usdc']:>10,.2f} {pct:>8}")
    for label in ("7d", "30d"):
        ww = out["windows"][label]
        if not ww["complete"]:
            print(f"\n{label}: {ww['days_have']} of {ww['days_wanted']} days collected, still filling")


if __name__ == "__main__":
    main()
