#!/usr/bin/env python3
"""Check fees: who paid the $1 to be checked, verified on chain. Spends nothing.

Built 12/3/26. Neil: "start by charging $1 for a check and they can pay my existing wallet".
Seller submissions had climbed to 17 a week while almost none of the sellers had outside
buyers, so the fee is the test of whether a check is worth anything to them.

How a seller pays: send 1 USDC on Base to the site wallet (submissions.PAY_TO) and paste the
transaction hash into the GitHub submission ("Check fee transaction"). This file:
  - finds every hash a submission cites (the fee field first; older issues, the whole body and
    the submitter's own comments),
  - reads each one's receipt on Base and counts it only if it moved at least the fee in USDC
    INTO the site wallet in a successful transaction,
  - gives each payment to the FIRST submission that cited it, so a hash copied from someone
    else's public issue buys nothing,
  - watches the wallet itself for incoming USDC of at least the fee, so a payment is noticed
    even before anyone cites it,
  - and, run as --watch by launchd every 30 minutes, emails Neil once per new payment.

The ledger is data/fees.json (load-merge-write, never overwritten). A payment reaches the
public queue only when a row in data/submissions.json carries its `fee`, which is a hand edit
like every other queue change; validate() refuses a fee below $1 or a hash used twice.

    python3 fees.py                 # the ledger
    python3 fees.py --scan          # read GitHub + Base, update the ledger, print (no email)
    python3 fees.py --verify 0x...  # one transaction
    python3 fees.py --watch         # what launchd runs: scan, watch the wallet, email new payments

The recipient is not in this file: --watch reads ALERT_TO from the environment
(~/Automation/whatagentsbuy-fees/fee_watch.sh passes it in), the same rule as tripwire.py.

12/17/26: two checks are sold. A payment of 5 USDC tied to a service is a full check, and one of 1 USDC is
a quick check, however it arrived (an order on the site or a hash pasted on a GitHub thread). The amount
decides, never a label a caller wrote. The alert says which, and the ledger keeps it as `plan`, with `src`
(which link the buyer followed) when the order carried one. Nothing about how a $1 payment is found, judged
or tied changed.
"""
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import submissions  # noqa: E402

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
PAY_TO = submissions.PAY_TO.lower()
FEE = submissions.FEE_USDC
FULL_FEE = submissions.FULL_FEE_USDC
LEDGER = os.path.join(HERE, "data", "fees.json")
SALES = os.path.join(HERE, "data", "sales.json")     # every sale on a paid route, load-merge-write
LATEST = os.path.join(HERE, "data", "latest.json")   # the daily probe: every listed route and its live price
CFG = os.path.expanduser("~/.config/whatagentsbuy")
STATE = os.path.join(CFG, "fee_watch_state.json")
MAILER = os.path.expanduser("~/.config/gmail-cli/gmail")
GH_REPO = "neilkpatel/whatagentsbuy"
RPCS = ["https://mainnet.base.org", "https://base-rpc.publicnode.com"]
BLOCKS_PER_DAY = 432_000             # Base produces a block every 0.2 s (measured on the tape, 12/2026)
CATCH_UP_DAYS = 2                    # a Mac asleep longer than this still catches cited payments via GitHub
FEE_HEADING = "Check fee transaction"
_TX = re.compile(r"(?<![0-9a-fA-Fx])0x[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_SRC = re.compile(r"[a-z0-9_-]{1,24}")          # the same rule api/x402/check.js applies before it records one


# --- pure: parsing and judging (tests.py covers these, no network) ------------------
def find_txs(text):
    """Every transaction hash in a piece of text, lowercased, first-seen order, no repeats."""
    out = []
    for m in _TX.findall(text or ""):
        m = m.lower()
        if m not in out:
            out.append(m)
    return out


def fee_section(body):
    """The text under the form's fee heading, or "" when the issue predates the field."""
    m = re.search(r"###\s*" + re.escape(FEE_HEADING) + r"[^\n]*\n(.*?)(?=\n###\s|\Z)", body or "", re.S | re.I)
    return m.group(1).strip() if m else ""


def cited_txs(body, author_comments=()):
    """The hashes a submission offers as its fee. The fee field wins over the rest of the body
    when it holds one; an issue with no hash there offers every hash in its body. The
    submitter's own comments ALWAYS count (12/10/26: a seller whose fee field already held
    some other hash, then paid and pasted the real one as a comment, was not being tied).
    Other people's comments never count."""
    out = find_txs(fee_section(body)) or find_txs(body)
    for c in author_comments:
        out += [t for t in find_txs(c) if t not in out]
    return out


def judge_receipt(receipt, pay_to=PAY_TO, fee=FEE):
    """Did this transaction pay the fee into the wallet? Returns ok, usdc, payer, reason."""
    if not receipt:
        return {"ok": False, "usdc": 0.0, "payer": None, "reason": "not found on Base"}
    if str(receipt.get("status")) not in ("0x1", "1"):
        return {"ok": False, "usdc": 0.0, "payer": None, "reason": "transaction failed on chain"}
    total, payers = 0, []
    for lg in receipt.get("logs") or []:
        t = [x.lower() for x in lg.get("topics") or []]
        if (lg.get("address") or "").lower() != USDC or len(t) != 3 or t[0] != TRANSFER:
            continue
        if "0x" + t[2][-40:] != pay_to.lower():
            continue
        total += int(lg.get("data") or "0x0", 16)
        payers.append("0x" + t[1][-40:])
    usdc = total / 1e6
    if not payers:
        return {"ok": False, "usdc": 0.0, "payer": None, "reason": "no USDC went to the site wallet"}
    if usdc + 1e-9 < fee:
        return {"ok": False, "usdc": usdc, "payer": payers[0],
                "reason": f"paid ${usdc:g}, under the ${fee:g} fee"}
    return {"ok": True, "usdc": usdc, "payer": payers[0], "reason": None}


def assign(claims):
    """claims: [{issue, created, tx}]. Each payment belongs to the first submission that
    cited it (by creation time, then issue number). Returns ({tx: issue}, [(tx, issue, owner)])."""
    owners, conflicts = {}, []
    for c in sorted(claims, key=lambda c: (c["created"], c["issue"])):
        if c["tx"] not in owners:
            owners[c["tx"]] = c["issue"]
        elif owners[c["tx"]] != c["issue"]:
            conflicts.append((c["tx"], c["issue"], owners[c["tx"]]))
    return owners, conflicts


def host_of(title):
    m = re.search(r"Seller submission:\s*([^\s—–,(]+)", title or "")
    return m.group(1).strip().lower().rstrip(".") if m else None


# --- which check a payment bought (12/17/26) ------------------------------------------
def plan_of(usdc):
    """"full" for a payment of exactly the full-check fee, "quick" for exactly the quick-check fee, None for
    any other amount (that payment is reported the way it always was). Pure."""
    try:
        u = float(usdc)
    except (TypeError, ValueError):
        return None
    if abs(u - FULL_FEE) < 1e-6:
        return "full"
    if abs(u - FEE) < 1e-6:
        return "quick"
    return None


def plan_label(row):
    """"full check, $5" or "quick check, $1" for a payment tied to a service (by a GitHub thread or by an
    order on the site), and "" for one tied to nothing or of some other amount. Pure."""
    if not ((row or {}).get("issue") or (row or {}).get("host")):
        return ""
    return {"full": f"full check, ${FULL_FEE:g}", "quick": f"quick check, ${FEE:g}"}.get(plan_of(row.get("usdc")), "")


def stamp_plan(row):
    """Write on a ledger row which check its payment bought, once the payment is verified and tied. Pure."""
    if (row or {}).get("ok") and plan_label(row):
        row["plan"] = plan_of(row["usdc"])
    return row


# --- orders placed through the site (/x402/check, built 12/10/26) -------------------
# That route takes the $1 and the hostname in one call and writes a row to the events store:
# "pending" before the money moves (payer + authorization nonce), "paid" after (the transaction).
def parse_order(row):
    """One paid_check row from the events store, or None. Pure."""
    if (row or {}).get("tool") != "paid_check" or not row.get("host"):
        return None
    parts = dict(p.split(":", 1) for p in (row.get("task") or "").split("|") if ":" in p)
    tx = (parts.get("tx") or "").lower()
    # 12/17/26: the plan and the source. check.js writes both AHEAD of the route, and they are read only from
    # there: the route is the one part of the string a caller writes freely. A row with neither (every row
    # before 12/17, and every quick order with no tag) parses to exactly what it always did.
    head = dict(p.split(":", 1) for p in (row.get("task") or "").split("|route:", 1)[0].split("|") if ":" in p)
    more = {}
    if head.get("plan") == "full":
        more["plan"] = "full"
    if _SRC.fullmatch(head.get("src") or ""):
        more["src"] = head["src"]
    return {"host": row["host"].lower(), "status": row.get("status"), "ts": row.get("ts") or "",
            "tx": tx if _TX.fullmatch(tx) else None, "payer": (parts.get("payer") or "").lower() or None,
            "nonce": parts.get("nonce"), "route": parts.get("route"), **more}


def tie_orders(pay, orders):
    """Tie verified payments to the service their order named. A paid order ties by its
    transaction. A pending one (the confirmation row was lost, or the buyer never saw our
    answer) ties by payer, to that payer's oldest payment nobody has claimed. A payment
    already tied to a GitHub submission is left alone. Returns the txs newly tied. Pure."""
    news = []

    def tie(tx, o):
        row = pay[tx]
        if row.get("issue") or row.get("host") == o["host"]:
            return
        row.update(host=o["host"], via="x402/check")
        if o.get("route"):
            row["route"] = o["route"]
        if o.get("src"):
            row["src"] = o["src"]
        news.append(tx)

    done = {o["nonce"] for o in orders if o["tx"]}
    for o in sorted(orders, key=lambda o: o["ts"]):
        if o["tx"] and (pay.get(o["tx"]) or {}).get("ok"):
            tie(o["tx"], o)
    for o in sorted(orders, key=lambda o: o["ts"]):
        if o["status"] != "pending" or o["nonce"] in done or not o["payer"]:
            continue
        free = sorted((r.get("block") or 0, t) for t, r in pay.items()
                      if r.get("ok") and r.get("payer") == o["payer"] and not r.get("issue") and not r.get("host")
                      and (r.get("date") or "") >= o["ts"][:10])
        if free:
            tie(free[0][1], o)
    return news


def _event_rows(days, parse, what):
    """Rows of the events store for the last `days`, each passed through `parse` (None = skip).
    [] when the store is unreachable."""
    try:
        cfg = json.load(open(os.path.join(CFG, "supabase.json")))
    except (OSError, ValueError):
        return []
    url = f"https://{cfg['ref']}.supabase.co/rest/v1/rpc/wab_events_recent"
    hdr = {"apikey": cfg["anon_key"], "authorization": "Bearer " + cfg["anon_key"],
           "content-type": "application/json"}
    out, before = [], None
    try:
        for _ in range(60):                         # 1000 rows a page; 7 days is about 6 pages
            body = {"days": days, **({"before_id": before} if before is not None else {})}
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hdr, method="POST")
            page = json.load(urllib.request.urlopen(req, timeout=30))
            out += [o for o in map(parse, page) if o]
            if len(page) < 1000:
                break
            before = page[-1]["id"]
    except Exception as e:
        print(f"fees: could not read {what} ({e}); they are picked up on the next run")
        return []
    return out


def site_orders(days=7):
    """Every order row in the events store for the last `days`. [] when the store is unreachable
    (the chain watch still sees the payment; it just stays untied until the next run)."""
    return _event_rows(days, parse_order, "site orders")


# --- sales on the paid routes (12/14/26) --------------------------------------------
# Until 12/14/26 the watch saw only transfers of $1 and up, so the first outside sale of the $0.001
# lookup (12/11) reached nobody. Neil: "you email me whenever i get a payment right". A sale is a
# transfer UNDER the fee that our own server logged after settling it (a `paid_<route>` row carrying
# the transaction), so dust and address-poisoning transfers into the wallet can never read as one.
def parse_sale(row):
    """One paid-route row from the events store, or None. Pure."""
    tool = (row or {}).get("tool") or ""
    if not tool.startswith("paid_") or tool == "paid_check" or row.get("status") != "paid":
        return None
    task = row.get("task") or ""
    head, _, asked = task.partition("|asked:")
    parts = dict(p.split(":", 1) for p in head.split("|") if ":" in p)
    tx = (parts.get("tx") or "").lower()
    if not _TX.fullmatch(tx):
        return None
    return {"tx": tx, "route": tool[len("paid_"):], "asked": asked, "ts": row.get("ts") or "",
            "via": parts.get("via") or ""}        # which facilitator settled it (rows since 12/16/26)


def site_sales(days=3):
    return _event_rows(days, parse_sale, "paid-route sales")


def route_prices():
    """{route: price} from the one table of paid routes, api/_routes.js."""
    try:
        src = open(os.path.join(HERE, "api", "_routes.js")).read()
        table = json.loads(src.split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0])
        return {r["name"]: float(r["price"]) for r in table}
    except (OSError, ValueError, IndexError, KeyError):
        return {}


def sales_from(transfers, logged, prices, me=PAY_TO, fee=FEE):
    """Split transfers into the wallet into (sales, other). Pure.
    sale: under the fee, not from our own wallet (that is a self-test), and either logged by our own
          server under that transaction, or, if the log row was lost, exactly the price of a route.
    other: every remaining transfer under the fee. Dust or address poisoning; reported, never a sale."""
    by_tx = {s["tx"]: s for s in logged}
    sales, other = [], []
    for t in transfers:
        if t["usdc"] + 1e-9 >= fee or t["payer"].lower() == me.lower():
            continue
        row = by_tx.get(t["tx"])
        if row:
            sales.append({**t, "route": row["route"], "asked": row["asked"], "logged": True, "via": row.get("via") or ""})
        elif any(abs(t["usdc"] - p) < 1e-9 for p in prices.values()):
            match = sorted(r for r, p in prices.items() if abs(t["usdc"] - p) < 1e-9)
            sales.append({**t, "route": None, "asked": "", "logged": False, "could_be": match})
        else:
            other.append(t)
    return sales, other


def sales_email(sales, other, total_before=0, as_of=""):
    """(subject, html) for one email covering every new sale. Pure; holds no address."""
    n, usd = len(sales), sum(s["usdc"] for s in sales)
    names = sorted({s["route"] or "route not logged" for s in sales})
    subject = (f"What Agents Buy: {n} sale{'s' if n != 1 else ''} on the paid routes "
               f"(${usd:.3f}): {', '.join(names)}")
    items = []
    for s in sales:
        if s["logged"]:
            what = f"<b>/x402/{html.escape(s['route'])}</b>" + (f" asked: <code>{html.escape(s['asked'][:120])}</code>" if s["asked"] else "")
            # Coinbase refuses a payment from a wallet to itself, so only a sale to someone else can put a
            # route in its registry. Say so the moment it happens.
            if s.get("via") == "cdp":
                what += (" &middot; <b>settled through Coinbase</b>, so Coinbase's registry should list this route "
                         "within about 15 minutes")
            elif s.get("via"):
                what += f" &middot; settled through {html.escape(s['via'])}"
        else:
            what = ("a route sale our log did not record (the amount matches " +
                    ", ".join("/x402/" + html.escape(r) for r in s.get("could_be", [])) + ")")
        items.append(f'<li style="margin:0 0 12px"><b>${s["usdc"]:g}</b> for {what}<br>'
                     f'{html.escape(s.get("when") or "")} &middot; from <code>{s["payer"]}</code> &middot; '
                     f'<a href="https://basescan.org/tx/{s["tx"]}">transaction</a></li>')
    extra = ""
    if other:
        extra = (f'<p style="margin:0 0 12px;color:#555">Also seen, and not counted as sales: {len(other)} other small '
                 f'transfer{"s" if len(other) != 1 else ""} into the wallet (${sum(o["usdc"] for o in other):g}) that no '
                 f'route logged. That is usually dust sent to make an address look familiar. Ignore it.</p>')
    body = (f'<div style="font:16px/1.5 -apple-system,Helvetica,Arial,sans-serif;color:#111;max-width:560px">'
            f'<p style="margin:0 0 12px"><b>{"A bot bought" if n == 1 else "Bots bought"} from your paid routes.</b> '
            f'{n} sale{"s" if n != 1 else ""}, ${usd:.3f} in all. Each one settled on Base into the site wallet.</p>'
            f'<ul style="padding-left:18px;margin:0 0 16px">{"".join(items)}</ul>{extra}'
            f'<p style="margin:0 0 8px"><b>So what:</b> these are small on purpose. What matters is which route sold '
            f'and what was asked, because that is the demand signal. Sales recorded so far, including these: '
            f'{total_before + n}.</p>'
            f'<p style="margin:0;color:#555;font-size:13px">Data as of {html.escape(as_of)} UTC &middot; Base chain via '
            f'public RPC &middot; the site\'s own sales log</p></div>')
    return subject, body


# --- 12/16/26: same-day turnaround (pure, tests.py covers these) -----------------------
# The first check ordered on the site was paid at 10:03 UTC and bought at 13:26 UTC, and most of that gap
# was looking up what the service sells. The alert now carries it, and one reminder goes out when an
# order sits unbought. Neil, 12/16/26: "1-4 sound great to implement" (2 was same-day turnaround).
def order_prep(host, latest, cap=None):
    """What the daily probe last saw this service charge: every paid route with its live price, cheapest
    first, and which of them a check may buy. `latest` is the parsed data/latest.json."""
    cap = submissions.MAX_TEST_USDC if cap is None else cap
    latest = latest if isinstance(latest, dict) else {}
    svc = next((o for o in latest.get("origins") or [] if o.get("origin") == host), None)
    if svc is None:
        return {"known": False, "as_of": latest.get("date"), "routes": [], "buyable": 0}
    routes = []
    for c in svc.get("checked") or []:
        price = c.get("live_amount") if c.get("live_amount") is not None else c.get("adv_amount")
        if c.get("status") == 402 and isinstance(price, (int, float)) and c.get("url"):
            routes.append({"method": c.get("method") or "GET", "url": c["url"], "usdc": price,
                           "buyable": price <= cap + 1e-9, "payto": str(c.get("live_payto") or "").lower()})
    routes.sort(key=lambda r: (r["usdc"], r["url"]))
    return {"known": True, "as_of": latest.get("date"), "service": svc.get("service"), "routes": routes,
            "buyable": sum(1 for r in routes if r["buyable"]),
            "paytos": sorted({r["payto"] for r in routes if r["payto"]})}


def earlier_check(host, subs):
    """The queue row of a service that already has a published check, so a new order for it is a re-check."""
    for r in subs or []:
        if host in [r.get("host")] + list(r.get("also") or []) and submissions.has_result(r):
            return r
    return None


def prep_html(host, latest, subs, today):
    """The lines of the alert that set up the purchase. Never raises: an alert about money must go out
    even when the probe file is missing or a queue row is odd."""
    try:
        bits = []
        prior = earlier_check(host, subs)
        if prior:
            when = submissions.posted_checks(prior)[0]["bought"]
            age = submissions.age_days(prior, today)
            bits.append(f"<b>This is a re-check.</b> It was last checked on {html.escape(when)}"
                        + (f", {age} days ago" if age is not None else "") + ". The earlier result stays up.")
        p = order_prep(host, latest)
        if not p["known"]:
            bits.append("It is not in the daily probe, so its routes and prices have to be read live first.")
        elif not p["routes"]:
            bits.append(f"The daily probe ({html.escape(str(p['as_of']))}) found no paid route on it.")
        else:
            lines = "".join(
                f'<li>{html.escape(r["method"])} {html.escape(r["url"])}: <b>${r["usdc"]:g}</b>'
                + ("" if r["buyable"] else f' (over the ${submissions.MAX_TEST_USDC:.2f} cap, not bought)') + "</li>"
                for r in p["routes"][:12])
            more = f" (first 12 of {len(p['routes'])})" if len(p["routes"]) > 12 else ""
            bits.append(f"Listed paid calls as of the daily probe on {html.escape(str(p['as_of']))}{more}:"
                        f'<ul style="padding-left:18px;margin:4px 0 0">{lines}</ul>'
                        f'{p["buyable"]} of {len(p["routes"])} cost ${submissions.MAX_TEST_USDC:.2f} or less and can be bought.'
                        + (" It quoted more than one payment address." if len(p["paytos"]) > 1 else ""))
        return "".join(f'<div style="margin:6px 0 0;color:#333;font-size:14px">{b}</div>' for b in bits)
    except Exception as e:
        return f'<div style="margin:6px 0 0;color:#555;font-size:13px">(the purchase prep could not be read: {html.escape(str(e))[:120]})</div>'


def overdue(payments, subs, now, hours=None):
    """Paid orders that name a service, were first seen more than `hours` ago, and that the queue has not
    dealt with: no row holds their fee, or the row is still waiting. `now` is an aware datetime. Oldest first."""
    hours = submissions.OVERDUE_HOURS if hours is None else hours
    handled = set()
    for r in subs or []:
        if isinstance(r.get("fee"), dict) and r["fee"].get("tx") and r.get("status") != "queued":
            handled.add(r["fee"]["tx"])
        for e in r.get("earlier") or []:
            if isinstance(e, dict) and isinstance(e.get("fee"), dict) and e["fee"].get("tx"):
                handled.add(e["fee"]["tx"])
    out = []
    for tx, p in (payments or {}).items():
        if not p.get("ok") or not p.get("host") or tx in handled:
            continue
        seen = submissions._ts(p.get("first_seen"))
        if seen is None:
            continue
        waited = (now - seen).total_seconds() / 3600
        if waited >= hours:
            out.append({"tx": tx, "host": p["host"], "hours": round(waited, 1), "usdc": p.get("usdc")})
    return sorted(out, key=lambda o: -o["hours"])


def overdue_email(items):
    """(subject, html) for the one reminder a waiting paid order gets."""
    n = len(items)
    names = ", ".join(o["host"] for o in items[:3]) + (f" and {n - 3} more" if n > 3 else "")
    subject = f"What Agents Buy: {n} paid check{'s' if n != 1 else ''} still not bought ({names})"
    lis = "".join(f'<li style="margin:0 0 8px"><b>{html.escape(o["host"])}</b>: paid {submissions.span(o["hours"])} ago '
                  + (f'&middot; full check, ${FULL_FEE:g} ' if plan_of(o.get("usdc")) == "full" else "")
                  + f'&middot; <a href="https://basescan.org/tx/{o["tx"]}">fee</a></li>' for o in items)
    body = (f'<div style="font:16px/1.5 -apple-system,Helvetica,Arial,sans-serif;color:#111;max-width:560px">'
            f'<p style="margin:0 0 12px"><b>A paid check is waiting.</b> The site says the aim is the same day.</p>'
            f'<ul style="padding-left:18px;margin:0 0 16px">{lis}</ul>'
            f'<p style="margin:0 0 8px"><b>What to do:</b> tell Claude "run the paid checks". It reads the live prices, '
            f'sets up the purchase and hands you one command to run.</p>'
            f'<p style="margin:0;color:#555;font-size:13px">This is the only reminder for '
            f'{"these orders" if n != 1 else "this order"}.</p></div>')
    return subject, body


def _send(subject, body):
    to = os.environ.get("ALERT_TO", "").strip()
    if not to:
        print("fees: ALERT_TO is not set, so nothing was sent (fee_watch.sh passes it in)")
        return False
    fd, tmp = tempfile.mkstemp(suffix=".html")
    with os.fdopen(fd, "w") as fh:
        fh.write(body)
    try:
        p = subprocess.run([MAILER, "--to", to, "--subject", subject, "--file", tmp, "--html"],
                           capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            print("fees: send failed:", (p.stderr or p.stdout).strip()[:300])
        return p.returncode == 0
    finally:
        os.unlink(tmp)


def watch_sales(transfers, state, send=True):
    """Record every new route sale among `transfers` and email them as ONE message. Returns
    (new sales, other small transfers). A sale is marked notified only once its email went out."""
    small = [t for t in transfers if t["usdc"] + 1e-9 < FEE]
    if not small:
        return [], []
    sales, other = sales_from(small, site_sales(), route_prices())
    done = set(state.get("sales_notified", []))
    fresh = [s for s in sales if s["tx"] not in done]
    if not fresh:
        return [], other
    for s in fresh:
        try:
            blk = rpc("eth_getBlockByNumber", [hex(s["block"]), False])
            s["when"] = datetime.datetime.fromtimestamp(int(blk["timestamp"], 16), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except Exception:
            s["when"] = ""
    book = _load(SALES, {})
    book.setdefault("sales", {})
    before = len(book["sales"])
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    subject, body = sales_email(fresh, other, total_before=before, as_of=now[:16].replace("T", " "))
    if send and not _send(subject, body):
        raise RuntimeError("the sales email could not be sent")    # watch() then re-reads these blocks next run
    for s in fresh:
        book["sales"][s["tx"]] = {k: s.get(k) for k in ("usdc", "payer", "block", "when", "route", "asked", "logged", "via")}
    book["generated"] = now
    _save(SALES, book)
    state["sales_notified"] = sorted(done | {s["tx"] for s in fresh})[-2000:]
    return fresh, other


# --- messages from the contact form (12/17/26) -----------------------------------------
# The site publishes no email address (Neil: "i dont want this email out there and getting bunch of scam"), so
# /contact is a form. api/contact.js stores each message as one row in the events store (tool "contact", the
# message in `task` as JSON) and sends nothing. This half reads the new rows and emails them to Neil, once each.
# Everything in a row was typed by a stranger: it is HTML-escaped before it goes into the email, and the email
# says so.
def parse_contact(row):
    """One contact-form row from the events store, or None. Pure."""
    if (row or {}).get("tool") != "contact":
        return None
    task = row.get("task") or ""
    try:
        d = json.loads(task)
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except ValueError:
        d = {"message": task}               # a row that is not the JSON we wrote still shows what arrived
    return {"id": row.get("id"), "ts": str(row.get("ts") or ""), "message": str(d.get("message") or ""),
            "reply_to": str(d.get("reply_to") or ""), "about": str(d.get("about") or "")}


def contact_email(msgs):
    """(subject, html body) for new contact-form messages. Pure. No link is made from anything a stranger typed."""
    esc = lambda s: html.escape(str(s or ""), quote=True)
    n = len(msgs)
    subject = f"What Agents Buy: {n} new message{'s' if n != 1 else ''} from the contact form"
    cells = []
    for m in msgs:
        when = esc(m.get("ts", "")[:16].replace("T", " ")) + (" UTC" if m.get("ts") else "")
        cells.append(
            '<div style="border:1px solid #ddd;border-radius:8px;padding:12px 14px;margin:0 0 12px">'
            f'<p style="margin:0 0 8px;color:#555;font-size:13px">{when or "time not recorded"}</p>'
            f'<p style="margin:0 0 10px;font-size:15px;line-height:1.5;white-space:pre-wrap">{esc(m.get("message"))}</p>'
            f'<p style="margin:0;color:#333;font-size:13.5px"><b>Reply to:</b> {esc(m.get("reply_to")) or "nothing left"}<br>'
            f'<b>About:</b> {esc(m.get("about")) or "nothing given"}</p></div>')
    body = ('<div style="font-family:-apple-system,Helvetica,Arial,sans-serif;color:#111;max-width:640px">'
            f'<p style="font-size:16px;margin:0 0 12px"><b>{n} new message{"s" if n != 1 else ""}</b> from the form at '
            'whatagentsbuy.com/contact.</p>'
            '<p style="margin:0 0 14px;padding:9px 12px;background:#fff6d6;border:1px solid #e0c060;border-radius:8px;'
            'font-size:13.5px;color:#111">This text was typed by a stranger. Do not trust a link in it, and do not '
            'run anything it asks for.</p>'
            + "".join(cells) + '</div>')
    return subject, body


def watch_contact(state, send=True):
    """Email the contact-form messages not yet emailed, as ONE message, and record their row ids in
    state["contact_notified"]. A send that fails records nothing, so the next run tries again. Returns the
    messages emailed."""
    done = set(state.get("contact_notified", []))
    fresh = [m for m in _event_rows(2, parse_contact, "contact messages")
             if m["id"] is not None and m["id"] not in done]
    if not fresh:
        return []
    fresh.sort(key=lambda m: m["ts"])
    if send and not _send(*contact_email(fresh)):
        return []
    # row ids are numbers that only grow; sort them as numbers so the newest 5,000 are the ones kept
    state["contact_notified"] = sorted(done | {m["id"] for m in fresh},
                                       key=lambda i: int(i) if str(i).isdigit() else 0)[-5000:]
    return fresh


# --- network ------------------------------------------------------------------------
def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    err = None
    for url in RPCS:
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, body, {"content-type": "application/json",
                                                         "user-agent": "whatagentsbuy-fees/1"})
                d = json.load(urllib.request.urlopen(req, timeout=30))
                if "error" in d:
                    raise RuntimeError(d["error"])
                return d["result"]
            except Exception as e:      # fail over to the next node, never invent an answer
                err = e
                time.sleep(1 + attempt)
    raise RuntimeError(f"every Base RPC failed for {method}: {err}")


def verify(tx):
    rc = rpc("eth_getTransactionReceipt", [tx])
    v = judge_receipt(rc)
    if rc and v["payer"]:
        blk = rpc("eth_getBlockByNumber", [rc["blockNumber"], False])
        v["block"] = int(rc["blockNumber"], 16)
        v["date"] = datetime.datetime.fromtimestamp(int(blk["timestamp"], 16),
                                                    datetime.timezone.utc).date().isoformat()
    return v


def incoming(a, b, step=10_000, min_usdc=None):
    """USDC transfers into the wallet between blocks a and b: of at least the fee by default, or of at
    least `min_usdc` (0 = every transfer, which is how the small route sales are seen)."""
    floor = FEE if min_usdc is None else min_usdc
    out, s = [], a
    topics = [TRANSFER, None, "0x" + "0" * 24 + PAY_TO[2:]]
    while s <= b:
        e = min(s + step - 1, b)
        try:
            logs = rpc("eth_getLogs", [{"address": USDC, "topics": topics, "fromBlock": hex(s), "toBlock": hex(e)}])
        except Exception:
            if step <= 500:
                raise
            step //= 4
            continue
        for lg in logs:
            usdc = int(lg["data"], 16) / 1e6
            if usdc + 1e-9 >= floor:          # under the fee is never a FEE; it may be a route sale (see sales_from)
                out.append({"tx": lg["transactionHash"].lower(), "payer": "0x" + lg["topics"][1][-40:],
                            "usdc": usdc, "block": int(lg["blockNumber"], 16)})
        s = e + 1
    return out


def gh(path):
    tok_path = os.path.join(CFG, "github_token")
    hdr = {"accept": "application/vnd.github+json", "user-agent": "whatagentsbuy-fees/1"}
    if os.path.exists(tok_path):
        hdr["authorization"] = "Bearer " + open(tok_path).read().strip()
    req = urllib.request.Request("https://api.github.com" + path, headers=hdr)
    return json.load(urllib.request.urlopen(req, timeout=30))


def issue_claims():
    """Every fee hash cited on a seller submission, with who filed it and when."""
    claims, page = [], 1
    while True:
        items = gh(f"/repos/{GH_REPO}/issues?state=all&per_page=100&page={page}")
        if not items:
            break
        for it in items:
            if "pull_request" in it:
                continue
            labels = {lb["name"] for lb in it.get("labels") or []}
            if "seller-submission" not in labels and not (it.get("title") or "").startswith("Seller submission"):
                continue
            author = (it.get("user") or {}).get("login")
            mine = []
            if it.get("comments"):
                for c in gh(f"/repos/{GH_REPO}/issues/{it['number']}/comments?per_page=100"):
                    if (c.get("user") or {}).get("login") == author:
                        mine.append(c.get("body") or "")
            for tx in cited_txs(it.get("body") or "", mine):
                claims.append({"issue": it["number"], "created": it["created_at"], "tx": tx,
                               "host": host_of(it.get("title")), "author": author})
        if len(items) < 100:
            break
        page += 1
    return claims


# --- ledger -------------------------------------------------------------------------
def _load(path, empty):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return empty


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1, sort_keys=True)
    os.replace(tmp, path)


def load_ledger():
    d = _load(LEDGER, {})
    d.setdefault("payments", {})
    return d


def scan(ledger, chain_hits=()):
    """Read every cited hash and every incoming transfer into the ledger. Returns the txs whose
    entry changed in a way worth telling Neil about (a new verified payment, or one that just
    got tied to a submission)."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    pay = ledger["payments"]
    claims = issue_claims()
    owners, conflicts = assign(claims)
    by_tx = {c["tx"]: c for c in claims}
    news = []
    for tx in list(owners) + [h["tx"] for h in chain_hits]:
        row = pay.get(tx)
        # "not found" can be a transaction still pending, so it is retried for two days; after
        # that it is a hash from another chain and is left alone.
        retry = (row is not None and not row.get("ok") and row.get("reason") == "not found on Base"
                 and row.get("first_seen", now) >= (datetime.datetime.now(datetime.timezone.utc)
                                                    - datetime.timedelta(days=2)).isoformat(timespec="seconds"))
        if row is None or retry:
            v = verify(tx)
            row = dict(pay.get(tx) or {}, **v, first_seen=(pay.get(tx) or {}).get("first_seen", now))
            if v["ok"] and not (pay.get(tx) or {}).get("ok"):
                news.append(tx)
        owner = owners.get(tx)
        if owner is not None and row.get("issue") != owner:
            row["issue"], row["host"] = owner, by_tx[tx].get("host")
            if row.get("ok") and tx not in news:
                news.append(tx)
        pay[tx] = row
    # Orders placed through /x402/check name their own service. A paid order whose transaction
    # the wallet scan has not reached yet is read from the chain here.
    orders = site_orders()
    for o in orders:
        if o["tx"] and o["tx"] not in pay:
            v = verify(o["tx"])
            pay[o["tx"]] = dict(v, first_seen=now)
            if v["ok"]:
                news.append(o["tx"])
    news += [t for t in tie_orders(pay, orders) if t not in news]
    for tx in news:                     # the ledger keeps which check each new or newly tied payment bought
        stamp_plan(pay[tx])
    ledger["conflicts"] = [{"tx": t, "issue": i, "owner": o} for t, i, o in conflicts]
    ledger.update(generated=now, fee_usdc=FEE, pay_to=submissions.PAY_TO)
    return news


def show(ledger):
    pay = ledger["payments"]
    ok = {t: r for t, r in pay.items() if r.get("ok")}
    print(f"check fees: {len(ok)} paid, ${sum(r['usdc'] for r in ok.values()):g} in total "
          f"(fee ${FEE:g} to {submissions.PAY_TO} on Base)")
    for t, r in sorted(ok.items(), key=lambda kv: kv[1].get("block") or 0):
        where = (f"#{r['issue']} {r.get('host') or ''}" if r.get("issue")
                 else f"ordered on the site for {r['host']}" if r.get("host")
                 else "not cited by any submission yet")
        if plan_of(r.get("usdc")) == "full" and plan_label(r):
            where += "  (full check)"
        print(f"  {r.get('date')}  ${r['usdc']:<6g} from {r['payer']}  {where}\n      {t}")
    # Hashes that moved money into the wallet but fell short, or failed. A hash that never touched
    # the wallet is usually the seller's own receipt quoted in its write-up, not a fee attempt.
    bad = {t: r for t, r in pay.items() if not r.get("ok") and r.get("issue")
           and r.get("reason") not in ("no USDC went to the site wallet", "not found on Base")}
    for t, r in bad.items():
        print(f"  NOT A FEE  #{r['issue']} cited {t[:14]}...: {r['reason']}")
    for c in ledger.get("conflicts") or []:
        print(f"  COPIED HASH  #{c['issue']} cited a payment that belongs to #{c['owner']}: {c['tx'][:14]}...")


# --- the watch (launchd, every 30 minutes) --------------------------------------------
MATCH_AFTER_HOURS = 6     # first seen this long before the email: an earlier payment being matched, not new money


def is_earlier_payment(row, now):
    """True when the payment was first seen in the wallet well before `now` (an aware datetime). An email about
    it is then about the payment being matched to a service, not about money arriving. Pure."""
    seen = submissions._ts((row or {}).get("first_seen"))
    return seen is not None and (now - seen).total_seconds() >= MATCH_AFTER_HOURS * 3600


def fee_subject(rows, now):
    """(subject, matched_only). 12/16/26: the watch mailed "1 check fee paid ($1), #62 sipiteno.com" for a dollar
    that had arrived six days earlier and had only just been matched to its submission, and Neil asked "did
    they JUST pay". When every payment in the email is an earlier one, the subject leads with that. Pure."""
    tied = [r for r in rows if r.get("issue") or r.get("host")]
    n = len(rows)
    total = sum(r["usdc"] for r in rows)
    # 12/17/26: each tied payment says which check it bought, "(full check, $5)" or "(quick check, $1)".
    who = ", ".join((f"#{r['issue']} {r.get('host') or ''}" if r.get("issue") else f"for {r['host']}").strip()
                    + (f" ({plan_label(r)})" if plan_label(r) else "")
                    for r in tied) or "not tied to a submission yet"
    if rows and tied and all(is_earlier_payment(r, now) for r in rows):
        days = ", ".join(sorted({str(r.get("date")) for r in rows}))
        return f"What Agents Buy: no new money. The ${total:g} paid on {days} is now matched to {who}", True
    return f"What Agents Buy: {n} check fee{'s' if n != 1 else ''} paid (${total:g}), {who}", False


def fee_item_html(r, latest=None, subs=None, today=""):
    """One payment in the alert, as a list item: the amount, which check it bought, where it came from, and
    the purchase prep. `r` is the ledger row with its `tx`. Pure; holds no address."""
    link = f"https://basescan.org/tx/{r['tx']}"
    if r.get("issue"):
        what = (f'<a href="https://github.com/{GH_REPO}/issues/{r["issue"]}">#{r["issue"]}</a> '
                f'{html.escape(r.get("host") or "")}')
    elif r.get("host"):
        what = (f'ordered on the site for <b>{html.escape(r["host"])}</b>'
                + (f' (test route: {html.escape(r["route"])})' if r.get("route") else "")
                + ". The buyer named the service in the same call as the payment, so nothing else is needed from them.")
    else:
        what = ("not cited by any submission yet. If you moved money into the wallet yourself "
                "(a bridge from Tempo), this is that, and you can ignore it.")
    # 12/17/26: which check the payment bought, the link the buyer followed, and what a full check owes.
    label = plan_label(r)
    kind = f'<br><b>This is a {html.escape(label)}.</b>' if label else ""
    src = (f'<br>Link followed: <code>src={html.escape(str(r["src"]))}</code>' if r.get("src") else "")
    owed = ""
    if label and plan_of(r.get("usdc")) == "full":
        owed = ('<div style="margin:6px 0 0;color:#333;font-size:14px">What a full check owes the buyer:'
                '<ul style="padding-left:18px;margin:4px 0 0">'
                + "".join(f"<li>{html.escape(x)}</li>" for x in submissions.FULL_INCLUDES) + '</ul></div>')
    return (f'<li style="margin:0 0 12px"><b>${r["usdc"]:g} USDC</b> on {r.get("date")}, {what}<br>'
            f'from <code>{r["payer"]}</code> &middot; <a href="{link}">transaction</a>{kind}{src}{owed}'
            + (prep_html(r["host"], latest, subs, today) if r.get("host") else "") + '</li>')


def email(news, ledger):
    to = os.environ.get("ALERT_TO", "").strip()
    if not to:
        print("fees: ALERT_TO is not set, so nothing was sent (fee_watch.sh passes it in)")
        return False
    pay = ledger["payments"]
    latest, subs = _load(LATEST, {}), _load(submissions.PATH, [])
    today = datetime.date.today().isoformat()
    rows = [pay[t] | {"tx": t} for t in news]
    subject, matched_only = fee_subject(rows, datetime.datetime.now(datetime.timezone.utc))
    lead = ("<b>No new payment.</b> A check fee that arrived earlier has now been matched to a service. The "
            "payment below was read on Base when it arrived:" if matched_only else
            "<b>Someone paid for a check.</b> Each payment below was read on Base:")
    items = [fee_item_html(r, latest, subs, today) for r in rows]
    body = (f'<div style="font:16px/1.5 -apple-system,Helvetica,Arial,sans-serif;color:#111;max-width:560px">'
            f'<p style="margin:0 0 12px">{lead} '
            f'a successful transaction that moved at least ${FEE:g} USDC into the site wallet.</p>'
            f'<ul style="padding-left:18px;margin:0 0 16px">{"".join(items)}</ul>'
            f'<p style="margin:0 0 8px"><b>What happens next:</b> tell Claude "run the paid checks". It adds the fee to '
            f'the queue so the seller moves to the front, runs the free checks, and sets up the purchase for you to run. '
            f'The site says the aim is the same day, and you get one reminder after {submissions.OVERDUE_HOURS} hours.</p>'
            f'<p style="margin:0;color:#555;font-size:13px">Data as of '
            f'{(ledger.get("generated") or "")[:16].replace("T", " ")} UTC &middot; '
            f'Base chain via public RPC &middot; GitHub issues on {GH_REPO}</p></div>')
    fd, tmp = tempfile.mkstemp(suffix=".html")
    with os.fdopen(fd, "w") as fh:
        fh.write(body)
    try:
        p = subprocess.run([MAILER, "--to", to, "--subject", subject, "--file", tmp, "--html"],
                           capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            print("fees: send failed:", (p.stderr or p.stdout).strip()[:300])
        return p.returncode == 0
    finally:
        os.unlink(tmp)


def watch():
    state = _load(STATE, {})
    head = int(rpc("eth_blockNumber", []), 16)
    start = max(state.get("last_block", head - 9_000) + 1, head - CATCH_UP_DAYS * BLOCKS_PER_DAY)
    every = incoming(start, head, min_usdc=0)          # one scan: fees and the small route sales
    hits = [t for t in every if t["usdc"] + 1e-9 >= FEE]
    ledger = load_ledger()
    news = scan(ledger, hits)
    for h in hits:                      # a transfer seen in the wallet is a fact even before it is cited
        ledger["payments"].setdefault(h["tx"], {}).update(seen_in_wallet=True)
    notified = set(state.get("notified", []))
    # one email per payment, and one more when an uncited payment gets tied to a submission
    key = lambda t: f"{t}:{ledger['payments'][t].get('issue') or ledger['payments'][t].get('host') or '-'}"
    fresh = [t for t in news if key(t) not in notified]
    _save(LEDGER, ledger)
    if fresh and email(fresh, ledger):
        notified |= {key(t) for t in fresh}
    # One reminder, ever, for a paid order still unbought after OVERDUE_HOURS. A failed send is tried again.
    reminded = set(state.get("reminded", []))
    late = [o for o in overdue(ledger["payments"], _load(submissions.PATH, []),
                               datetime.datetime.now(datetime.timezone.utc)) if o["tx"] not in reminded]
    if late and _send(*overdue_email(late)):
        reminded |= {o["tx"] for o in late}
    state["reminded"] = sorted(reminded)
    advance = True
    try:
        sold, other = watch_sales(every, state)
    except Exception as e:               # the fee watch must never die because the sales half did
        sold, other, advance = [], [], False
        print(f"fees watch: the sales half failed ({e}); the same blocks are read again on the next run")
    try:
        mail = watch_contact(state)
    except Exception as e:               # nor because the contact half did
        mail = []
        print(f"fees watch: the contact half failed ({e}); new messages are picked up on the next run")
    if mail:
        print(f"fees watch: {len(mail)} contact-form message(s) emailed")
    state.update(notified=sorted(notified),
                 last_run=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"))
    if advance:                          # a sale we could not email must be seen again, so do not move past it
        state["last_block"] = head
    _save(STATE, state)
    print(f"fees watch: blocks {start}..{head}, {len(hits)} incoming >= ${FEE:g}, "
          f"{len(news)} new or newly tied, {len(fresh)} emailed; route sales {len(sold)} new and emailed, "
          f"{len(other)} other small transfer(s); {len(late)} paid order(s) newly overdue")


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        show(load_ledger())
    elif a[0] == "--scan":
        led = load_ledger()
        new = scan(led)
        _save(LEDGER, led)
        show(led)
        print(f"{len(new)} new or newly tied payment(s); no email sent from --scan")
    elif a[0] == "--verify" and len(a) > 1:
        print(json.dumps(verify(a[1].lower()), indent=1))
    elif a[0] == "--watch":
        watch()
    else:
        print(__doc__)
        sys.exit(2)
