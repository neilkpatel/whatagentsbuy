#!/usr/bin/env python3
"""The seller submissions queue: who asked for a paid check, and where each one stands.

Built 11/19/26. By then seven sellers had asked for a paid check as GitHub issues and five
more people had written through LinkedIn connection notes, which nobody reads. The site
had no page saying how to ask, what to send, or what happens next, and no public list of
who was waiting. data/submissions.json is that list. It is edited by hand (a submission is
a human decision, not a measurement) and validated here so a typo cannot ship.

Pure functions only: build.py renders with them and tests.py checks them, no network.

RULE: a row reaches the public page only if the seller asked in public (a GitHub issue),
or the row is marked "public_ok": true after Neil said so. A private message asking for a
review is not permission to name the sender on the site.
"""
import datetime
import html
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "data", "submissions.json")
REPO = "https://github.com/neilkpatel/whatagentsbuy"
FORM = REPO + "/issues/new?template=seller-submission.yml"

# The check fee (Neil, 12/3/26: "start by charging $1 for a check ... pay my existing wallet").
# Sellers had been asking at 17 a week while almost none had outside buyers, so the fee is the
# test of whether a check is worth anything to them. It pays for the check, never for the grade:
# the result is published whatever it is. Paid submissions go to the front of the line. A row's
# `fee` is written only after fees.py has found the payment on chain.
FEE_USDC = 1.0
PAY_TO = "0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A"      # the site wallet, same as api/_x402.js
FEE_NETWORK = "Base"
# The dearest test call the check will buy. Neil, 12/14/26: "we should also say we dont check on sellers
# >$.1 or something right now", "so they dont just use us to make money": a seller could pay the $1 fee and
# have us buy a $5 call from it. api/x402/check.js holds the same number (a test compares them) and refuses,
# before any money moves, a host whose cheapest listed call costs more.
MAX_TEST_USDC = 0.10
LIMIT_NOTE = (f"Only test calls that cost ${MAX_TEST_USDC:.2f} or less are bought. A service whose cheapest paid call "
              "costs more is not checked for now, so do not send the fee for one. The check exists to test a "
              "service, not to be a customer for it.")
_TX = re.compile(r"^0x[0-9a-f]{64}$")

# 12/16/26, the day the first check was ordered on the site itself. Neil: "1-4 sound great to implement".
# The four: (1) a result worth showing, with a line and a badge the seller can put on its own site;
# (2) same-day turnaround; (3) renewal, because a check is a snapshot of one day; (4) the fee buys the
# check and never the grade. Everything below this line of constants serves one of those.
FRESH_DAYS = 30                 # a check older than this is shown as out of date, never removed
OVERDUE_HOURS = 12              # fees.py reminds Neil once when a paid order is still unbought after this long
RECHECK = "/x402/check?host="   # the one-call route orders a re-check the same way it orders a first check
TURNAROUND_NOTE = ("Paid checks are bought first, and the aim is the same day. A person runs every purchase, "
                   "so that is an aim and not a guarantee.")
RENEW_NOTE = (f"A check is a snapshot of one day. After {FRESH_DAYS} days it is marked out of date, and it is "
              f"never removed. Anyone can order a fresh one for ${FEE_USDC:g}; the earlier results stay on the record.")
# What the fee can and cannot do. Printed on /submit, in the queue API and in the paid route's answer, and
# held by tests: nothing that grades or ranks reads who paid.
INDEPENDENCE = [
    "The fee pays for the check, never for the grade.",
    "A result that finds a fault is published in the same place and the same form as one that finds none.",
    "Nobody sees a result before it is published, and nobody can pay to change it, hide it or take it down.",
    "Paying moves a check to the front of the line and marks it in gold as a commissioned check. "
    "It changes nothing else: not the test, not the rubric, not the ranking, not the result.",
]
# Neil, 12/16/26: "can we have a gold box or something around the ones that paid. something cool / with cachet".
# Gold says a check was ordered and paid for. It is never a verdict: the same frame goes round a bad result.
GOLD_NOTE = ("A check someone paid for is marked in gold as a commissioned check: in the queue, on the service page, "
             "on its post and on its badge. Gold says the check was ordered and paid for. It says nothing about how "
             "the check went, and a result that finds a fault wears it too.")

# 12/17/26: a second, dearer check beside the $1 one. Neil: "yes this is great actually i like the TIER",
# "and the $5 tier go". The quick check is the $1 check exactly as it was. The full check costs $5 and is a
# wider test under the same rubric. What it buys is said once, in FULL_INCLUDES, and what no amount buys is
# said once, in NEVER_SOLD. Every page, the queue file and the paid route's answer print these same lines
# (api/x402/check.js holds them word for word, and a test compares them). A queue row is a full check when it
# carries "plan": "full"; a row with no plan is a quick check.
FULL_FEE_USDC = 5.0
QUICK_ROUTES = 3                # the most routes a quick check tests
FULL_ROUTES = 10                # the most routes a full check tests
FULL_FRESH_DAYS = 60            # a full check is checked again at day FRESH_DAYS, so it counts as current this long
PLANS = ("quick", "full")
FULL_INCLUDES = [
    f"Up to {FULL_ROUTES} routes are tested. A quick check tests up to {QUICK_ROUTES}.",
    "Two calls on each route: one with a normal input and one that is wrong on purpose.",
    "One free re-test after the seller fixes a fault the check found. Both results stay on the page.",
    f"A second check at day {FRESH_DAYS}, so the result counts as current for {FULL_FRESH_DAYS} days. "
    f"A quick check counts for {FRESH_DAYS}.",
    "A demand report on the seller page: who is paying this seller as the chain shows it. It covers the paying "
    "wallets, the repeat buyers, the share from the top buyer, the share that looks self-funded and where the "
    "seller ranks.",
    f"It is bought ahead of ${FEE_USDC:g} orders.",
    f"The same cap applies: only test calls of ${MAX_TEST_USDC:.2f} or less are bought.",
]
NEVER_SOLD = [
    "A look at the result before it is published.",
    "A delay in publishing a result.",
    "The removal of a result.",
    "Any say over the wording.",
]
NEVER_SOLD_LEAD = "Never sold, at any price:"
# The two checks side by side: (what, quick check, full check). Three columns, built from the numbers above so
# the table can never say something the list does not.
PLAN_ROWS = [
    ("Price", f"${FEE_USDC:g}", f"${FULL_FEE_USDC:g}"),
    ("Routes tested", f"up to {QUICK_ROUTES}", f"up to {FULL_ROUTES}"),
    ("A second call on each route, wrong on purpose", "no", "yes"),
    ("Free re-test after a fix", "no", "one, and both results stay on the page"),
    ("Counts as current for", f"{FRESH_DAYS} days", f"{FULL_FRESH_DAYS} days, with a second check at day {FRESH_DAYS}"),
    ("Demand report on the seller page", "no",
     "yes: who is paying the seller as the chain shows it. Paying wallets, repeat buyers, the share from the top "
     "buyer, the share that looks self-funded and where it ranks"),
    ("Place in line", "ahead of free submissions", f"ahead of ${FEE_USDC:g} orders"),
    ("Dearest test call bought", f"${MAX_TEST_USDC:.2f}", f"${MAX_TEST_USDC:.2f}"),
]
QUEUE_ORDER_NOTE = (f"Paid checks still waiting are bought first: full checks, then quick checks, each in the order "
                    f"they paid. Everything else is oldest first.")

# status -> what the reader sees. Order here is the order of the legend on the page.
STATUSES = {
    "queued": "In the queue",
    "bought": "Bought, write-up pending",
    "checked": "Checked, result posted",
    "graded": "Graded",
    "blocked": "Could not buy yet",
    "withdrawn": "Withdrawn by the seller",
}
NETWORKS = {"base": "Base", "solana": "Solana"}
# Channels where the ask was public. "site" is an order through /x402/check: the payment names the service
# in the same call, the published terms say the result is posted, and the row names only the service.
PUBLIC_VIA = {"github", "site"}
PAID_STATUSES = ("bought", "checked", "graded")      # a real payment happened; needs its date
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,80}$")
_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")


def load(path=PATH):
    with open(path) as fh:
        return json.load(fh)


def _date(s):
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _ts(s):
    """An ISO timestamp such as 2026-12-16T10:03:49Z as an aware UTC datetime, or None."""
    try:
        d = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d.astimezone(datetime.timezone.utc) if d.tzinfo else None


def turnaround_hours(r):
    """Hours from the fee landing to the first test purchase. None unless both times are on the row."""
    a, b = _ts(r.get("ordered_at")), _ts(r.get("bought_at"))
    return round((b - a).total_seconds() / 3600, 2) if a and b and b >= a else None


def span(hours):
    """3.4 -> '3 h 24 min'. For a sentence, so no decimals."""
    if hours is None:
        return ""
    m = int(round(hours * 60))
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"
    return f"{round(m / 1440)} days"


def plan_of(r):
    """"full" for a row (or an earlier check) that carries "plan": "full"; anything else is a quick check."""
    return "full" if isinstance(r, dict) and r.get("plan") == "full" else "quick"


def is_full(r):
    return plan_of(r) == "full"


def order_url(site, host="your.host", plan="quick", src=None):
    """The one call that orders a check. `plan=full` is added for a full check, and `src` says which of the
    site's own surfaces showed the link (the paid route records it; it changes nothing about the order)."""
    return (f"{site}{RECHECK}{host}" + ("&plan=full" if plan == "full" else "")
            + (f"&src={src}" if src else ""))


def checks_of(r):
    """Every dated check of this service, newest first: the current one and any kept under `earlier`."""
    out = []
    if r.get("status") in PAID_STATUSES and _date(r.get("bought")):
        out.append({"bought": r["bought"], "post": r.get("post"), "paid": bool(r.get("fee") or r.get("covered_by_fee")),
                    "posted": r["status"] in ("checked", "graded"), "plan": plan_of(r)})
    for e in r.get("earlier") or []:
        if isinstance(e, dict) and _date(e.get("bought")):
            out.append({"bought": e["bought"], "post": e.get("post"), "paid": bool(e.get("fee")), "posted": True,
                        "plan": plan_of(e)})
    return sorted(out, key=lambda c: c["bought"], reverse=True)


def posted_checks(r):
    """The checks whose result is published. A purchase still waiting on its write-up is not one yet."""
    return [c for c in checks_of(r) if c["posted"]]


def has_result(r):
    return bool(posted_checks(r))


def age_days(r, today):
    """Days since the newest published check of this service was bought, or None when it has none."""
    c, t = posted_checks(r), _date(today)
    return (t - _date(c[0]["bought"])).days if c and t else None


def fresh_days(r):
    """How many days the newest published check of this service counts as current: FULL_FRESH_DAYS when that
    check was a full check, FRESH_DAYS otherwise. The plan read is the plan of that check, so a quick check
    does not gain days because a full one has since been ordered and is still waiting."""
    c = posted_checks(r)
    return FULL_FRESH_DAYS if c and c[0].get("plan") == "full" else FRESH_DAYS


def is_current(r, today):
    a = age_days(r, today)
    return a is not None and a <= fresh_days(r)


def current_until(r):
    c = posted_checks(r)
    return (_date(c[0]["bought"]) + datetime.timedelta(days=fresh_days(r))).isoformat() if c else None


def turnaround_stats(rows):
    """What the paid checks actually took, newest first: the measured figure behind the same-day aim."""
    took = sorted(((r.get("bought_at"), turnaround_hours(r)) for r in rows if turnaround_hours(r) is not None),
                  reverse=True)
    hours = [h for _, h in took]
    return {"measured": len(hours), "last_hours": hours[0] if hours else None,
            "longest_hours": max(hours) if hours else None}


def validate(rows):
    """Every problem with the file, as a list of strings. Empty list = safe to publish."""
    errs, seen = [], set()
    if not isinstance(rows, list):
        return ["submissions.json must be a list"]
    fee_txs = {}
    for i, r in enumerate(rows):
        tag = f"row {i} ({r.get('host', '?') if isinstance(r, dict) else '?'})"
        if isinstance(r, dict):
            # one payment, one check: the current fee and every earlier one are counted together
            earlier = r.get("earlier") if isinstance(r.get("earlier"), list) else []
            for f in [r.get("fee")] + [e.get("fee") for e in earlier if isinstance(e, dict)]:
                if isinstance(f, dict) and f.get("tx"):
                    if f["tx"] in fee_txs:
                        errs.append(f"{tag}: fee tx already pays for {fee_txs[f['tx']]}; one payment, one check")
                    fee_txs.setdefault(f["tx"], r.get("host"))
        if not isinstance(r, dict):
            errs.append(f"row {i}: not an object")
            continue
        hosts = [r.get("host")] + list(r.get("also") or [])
        for h in hosts:
            if not isinstance(h, str) or not _HOST.match(h):
                errs.append(f"{tag}: {h!r} is not a bare lowercase hostname")
            elif h in seen:
                errs.append(f"{tag}: {h} is listed twice")
            else:
                seen.add(h)
        if r.get("status") not in STATUSES:
            errs.append(f"{tag}: status {r.get('status')!r} is not one of {sorted(STATUSES)}")
        if r.get("network") not in NETWORKS:
            errs.append(f"{tag}: network {r.get('network')!r} is not one of {sorted(NETWORKS)}")
        if _date(r.get("submitted")) is None:
            errs.append(f"{tag}: submitted {r.get('submitted')!r} is not a YYYY-MM-DD date")
        if r.get("status") in PAID_STATUSES and _date(r.get("bought")) is None:
            errs.append(f"{tag}: status {r.get('status')} needs a 'bought' date (a real payment happened)")
        if r.get("bought") and _date(r.get("submitted")) and _date(r.get("bought")) \
                and _date(r["bought"]) < _date(r["submitted"]):
            errs.append(f"{tag}: bought before it was submitted")
        if r.get("post") is not None and not (isinstance(r["post"], str) and _SLUG.match(r["post"])):
            errs.append(f"{tag}: post {r.get('post')!r} is not a post id")
        if r.get("status") == "checked" and not r.get("post"):
            errs.append(f"{tag}: status checked needs the id of the post that carries the result")
        if r.get("via") == "github" and not isinstance(r.get("issue"), int):
            errs.append(f"{tag}: a GitHub submission needs its issue number")
        fee = r.get("fee")
        if fee is not None:
            if not isinstance(fee, dict):
                errs.append(f"{tag}: fee must be an object with tx, usdc and paid")
            else:
                if not (isinstance(fee.get("tx"), str) and _TX.match(fee["tx"])):
                    errs.append(f"{tag}: fee tx {fee.get('tx')!r} is not a lowercase 0x transaction hash")
                if not isinstance(fee.get("usdc"), (int, float)) or fee["usdc"] < FEE_USDC - 1e-9:
                    errs.append(f"{tag}: fee usdc {fee.get('usdc')!r} is below the ${FEE_USDC:g} check fee")
                if _date(fee.get("paid")) is None:
                    errs.append(f"{tag}: fee paid {fee.get('paid')!r} is not a YYYY-MM-DD date")
        if r.get("via") == "site" and not isinstance(fee, dict):
            errs.append(f"{tag}: an order placed on the site is a payment, so the row needs its fee")
        # the plan: a full check is a $5 order, so the row that claims one must hold a fee of at least that
        for where, c in [("", r)] + [("an earlier check: ", e) for e in (r.get("earlier") or []) if isinstance(e, dict)]:
            if c.get("plan") is None:
                continue
            if c["plan"] not in PLANS:
                errs.append(f"{tag}: {where}plan {c['plan']!r} is not one of {list(PLANS)}")
            elif c["plan"] == "full":
                f = c.get("fee")
                if not (isinstance(f, dict) and isinstance(f.get("usdc"), (int, float))
                        and f["usdc"] >= FULL_FEE_USDC - 1e-9):
                    errs.append(f"{tag}: {where}a full check costs ${FULL_FEE_USDC:g}, and the row's fee is "
                                f"{(f or {}).get('usdc') if isinstance(f, dict) else None!r}")
        for k in ("ordered_at", "bought_at"):
            if r.get(k) is not None and _ts(r[k]) is None:
                errs.append(f"{tag}: {k} {r[k]!r} is not a UTC timestamp like 2026-12-16T10:03:49Z")
        if _ts(r.get("ordered_at")) and _ts(r.get("bought_at")) and _ts(r["bought_at"]) < _ts(r["ordered_at"]):
            errs.append(f"{tag}: bought_at is before ordered_at")
        if r.get("covered_by_fee") is not None:
            # 12/18/26: a re-check after the seller's fix is paid for by the fee of the check it follows up.
            _prior = [e.get("fee", {}).get("tx") for e in (r.get("earlier") or []) if isinstance(e, dict) and isinstance(e.get("fee"), dict)]
            if r.get("fee"):
                errs.append(f"{tag}: a re-check covered by an earlier fee carries no fee of its own")
            elif r["covered_by_fee"] not in _prior:
                errs.append(f"{tag}: covered_by_fee must be the fee of one of its own earlier checks")
        if r.get("earlier") is not None:
            if not isinstance(r["earlier"], list):
                errs.append(f"{tag}: earlier must be a list of past checks")
            else:
                if r["earlier"] and r.get("status") not in PAID_STATUSES and r.get("status") != "queued":
                    errs.append(f"{tag}: a row with earlier checks is either queued for a re-check or bought")
                for e in r["earlier"]:
                    if not isinstance(e, dict) or _date(e.get("bought")) is None:
                        errs.append(f"{tag}: every earlier check needs its 'bought' date")
                    elif not (isinstance(e.get("post"), str) and _SLUG.match(e["post"])):
                        errs.append(f"{tag}: every earlier check needs the post that carries its result")
                    elif _date(r.get("bought")) and _date(e["bought"]) >= _date(r["bought"]):
                        errs.append(f"{tag}: an earlier check must be dated before the current one")
        if r.get("via") not in PUBLIC_VIA and r.get("public_ok") is not True:
            errs.append(f"{tag}: came in by {r.get('via')!r}, a private channel, and is not marked "
                        f"public_ok. Do not name a private sender on the site without Neil's yes.")
    return errs


def paid_waiting(r):
    return bool(r.get("fee")) and r["status"] == "queued"


def public_rows(rows):
    """The order is the promise. Paid checks still waiting go first: full checks, then quick checks, each
    group in the order they paid. Everything else is oldest first. Same-day arrivals keep the order they
    came in (the issue number), not alphabetical order."""
    # "In the order they paid" means the minute, not the day: on 12/17/26 two orders shared a date and the
    # later one (no issue number) sorted ahead of the one that had paid 13 hours earlier.
    # The plan only ever moves a row that is paid and still waiting. A row that is bought, checked or free
    # sorts exactly as it did before there was a second plan.
    return sorted(rows, key=lambda r: (0 if paid_waiting(r) else 1,
                                       (0 if is_full(r) else 1) if paid_waiting(r) else 0,
                                       (r.get("ordered_at") or r["fee"]["paid"]) if paid_waiting(r) else r["submitted"],
                                       r.get("issue") or 0, r["host"]))


def waiting(rows):
    return [r for r in rows if r["status"] == "queued"]


def _nice(d):
    x = _date(d)
    return f"{x.strftime('%b')}&nbsp;{x.day}, {x.year}" if x else ""


# The mark a full check wears next to the gold commissioned tag. Like gold, it says what was ordered and
# nothing about how it went.
FULL_MARK = '<span class="fulltag">Full check</span>'


def plans_table_html():
    """The two checks side by side. Three columns."""
    head = ["", "Quick check", "Full check"]
    return ('<div class="scroll"><table class="tbl plantbl"><thead><tr>'
            + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>"
            + "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(b)}</td><td>{html.escape(c)}</td></tr>"
                      for a, b, c in PLAN_ROWS)
            + "</tbody></table></div>")


def never_sold_html():
    """The list of what no amount buys, with the fee line under it. Printed beside the offer."""
    return (f'<p><b>{html.escape(NEVER_SOLD_LEAD)}</b></p><ul class="gtraps">'
            + "".join(f"<li>{html.escape(x)}</li>" for x in NEVER_SOLD)
            + f"</ul><p>{html.escape(INDEPENDENCE[0])}</p>")


def rows_html(rows, page_hosts=(), today=None):
    """Table rows. A host links to its service page only when that page was built this run,
    so the queue can never point at a 404. With `today`, a check past FRESH_DAYS says so."""
    page_hosts = set(page_hosts)
    out = []
    for r in public_rows(rows):
        hosts = [r["host"]] + list(r.get("also") or [])
        cells = []
        for h in hosts:
            e = html.escape(h)
            cells.append(f'<a href="/s/{e}">{e}</a>' if h in page_hosts else e)
        name = f'<b>{html.escape(r["name"])}</b> ' if r.get("name") else ""
        status = html.escape(STATUSES[r["status"]])
        if r.get("post") and r["status"] in ("checked", "graded"):
            status = f'<a href="/p/{html.escape(r["post"])}">{status}</a>'
        if r.get("bought") and r["status"] in PAID_STATUSES:
            status += f' <span class="when">({_nice(r["bought"])})</span>'
        if r.get("fee"):
            status += (f'<br><span class="goldtag">Commissioned</span>'
                       + (FULL_MARK if is_full(r) else "")
                       + f'<small>Paid ${r["fee"]["usdc"]:g} check fee</small>')
        took = turnaround_hours(r)
        if took is not None:
            status += f'<br><small>Bought {span(took)} after the order</small>'
        if today and has_result(r) and not is_current(r, today):
            status += f'<br><small>More than {fresh_days(r)} days old</small>'
        if r["status"] == "queued" and r.get("earlier"):
            status += '<br><small>Re-check</small>'
        thread = (f'<a href="{REPO}/issues/{int(r["issue"])}" rel="noopener">#{int(r["issue"])}</a>'
                  if r.get("via") == "github" else "ordered on the site" if r.get("via") == "site"
                  else "by message")
        # Four columns, not five: on a phone the fifth pushed Status off the screen, and
        # Status is the one thing a waiting seller came to read. Network rides under the host.
        out.append(('<tr class="goldrow">' if r.get("fee") else "<tr>")
                   + f"<td>{name}{'<br>'.join(cells)}"
                   f'<br><small>{html.escape(NETWORKS[r["network"]])}</small></td>'
                   f"<td>{_nice(r['submitted'])}</td>"
                   f"<td>{status}</td>"
                   f"<td>{thread}</td></tr>")
    return out


def table_html(rows, page_hosts=(), today=None):
    head = ["Service", "Asked", "Status", "Thread"]
    return ('<div class="scroll"><table class="tbl"><thead><tr>'
            + "".join(f"<th>{h}</th>" for h in head)
            + "</tr></thead><tbody>" + "".join(rows_html(rows, page_hosts, today)) + "</tbody></table></div>")


# --- the demand report a full check adds to the seller's page (12/17/26) ------------------------------------
# Who is paying this seller, as the chain shows it. Pure: build.py passes in the leaderboard file it already
# loads, and nothing here reads the chain or a file. The leaderboard lists only the sellers that received the
# most USDC in each window, so a seller that is not on it has NO figures here. That is said in those words. It
# is never turned into "nobody is paying it": on 12/17/26 one paying seller had a real customer and still sat
# below the last row of the list.
DEMAND_WINDOWS = (("30d", "the last 30 days"), ("7d", "the last 7 days"), ("1d", "the last day"))
ALL_SELF_FUNDED = 0.995         # a day's share at or above this is written as every dollar


def has_full_result(r):
    """True when the newest published check of this row was a full check."""
    c = posted_checks(r) if isinstance(r, dict) else []
    return bool(c) and c[0].get("plan") == "full"


def demand_report(host, lb):
    """The figures for one seller from the longest leaderboard window that lists it (30 days, then 7, then
    1). `lb` is the parsed data/leaderboard.json. None when there is no leaderboard at all;
    {"listed": False, ...} when the seller is on none of the lists."""
    if not isinstance(lb, dict) or not isinstance(lb.get("windows"), dict):
        return None
    size = 0
    for lab, words in DEMAND_WINDOWS:
        rows = (lb["windows"].get(lab) or {}).get("rows") or []
        size = max(size, len(rows))
        for i, r in enumerate(rows):
            if r.get("host") != host:
                continue
            sf = r.get("seller_funded") if isinstance(r.get("seller_funded"), dict) else None
            wallets = r.get("payers") or 0
            return {"listed": True, "window": lab, "window_words": words, "as_of": lb.get("last_day"),
                    "rank": i + 1, "of": len(rows), "usdc": r.get("usdc") or 0.0,
                    "payments": r.get("settlements") or 0, "wallets": wallets,
                    "repeat": r.get("repeat_payers") or 0, "top_share": r.get("top_payer_share"),
                    "self_funded": {"share": sf.get("share") or 0.0, "day": sf.get("day")} if sf else None,
                    "shared_hosts": (r.get("shared_host_count") or 0) if r.get("shared_wallet") else 0,
                    # repeat buyers and shares are measured on Base only; a Solana-only row has neither
                    "base_measured": r.get("demand_measured_on") != "solana",
                    "no_outside_buyers": wallets == 0}
    return {"listed": False, "as_of": lb.get("last_day"), "list_size": size}


def demand_report_html(host, rep):
    """The block itself. Two columns. "" when there is no leaderboard to read."""
    if not rep:
        return ""
    he = html.escape(host)
    head = f'<h3 class="svch3" id="demand-report">Demand report{FULL_MARK.replace("fulltag", "fulltag fullh")}</h3>'
    src = (f'<p class="note dim">Demand report as of {html.escape(str(rep.get("as_of") or "the last sweep"))}, from '
           "this site's daily sweep of USDC payments on Base and Solana, the same tape as the "
           '<a href="/leaderboard">leaderboard</a>. It comes with a full check. The figures count wallets, not '
           "people, and my own test purchases are among them. Repeat buyers and the two shares are measured on "
           "Base only.</p>")
    if not rep["listed"]:
        return (head + f'<p class="svcline"><b>No buyer figures yet.</b> {he} is not on my leaderboard, which lists '
                f'the {rep["list_size"]} sellers that received the most USDC over the last 30 days, the last 7 days '
                "and the last day. Below that line I hold no count of its buyers, so this report cannot say yet "
                "whether anyone outside the seller is paying it. It fills in when the seller reaches the "
                "list.</p>" + src)
    sf = rep["self_funded"]
    if sf:
        funded = (f'{sf["share"] * 100:.0f}% on {_nice(sf["day"]) or html.escape(str(sf["day"]))}, the day in this '
                  "window when the most of its dollars came from wallets it had sent USDC to before they first paid it")
    else:
        funded = "no day found on which half or more of its dollars came from wallets it had funded first"
    top = (f'{rep["top_share"] * 100:.0f}% of the dollars, on its most concentrated day'
           if isinstance(rep["top_share"], (int, float)) else "not measured for this seller")
    rows = [("Paying wallets", f'{rep["wallets"]:,}'),
            ("Repeat buyers", f'{rep["repeat"]:,}' if rep["base_measured"] else "not measured on Solana"),
            ("Share from the top buyer", top),
            ("Share that looks self-funded", funded),
            ("Where it ranks", f'#{rep["rank"]} of the {rep["of"]} sellers on the leaderboard, by USDC received over '
                               f'{rep["window_words"]} (${rep["usdc"]:,.2f} in {rep["payments"]:,} payments)')]
    plain = ""
    if rep["no_outside_buyers"]:
        plain = (f'<p class="svcline"><b>The chain shows no outside buyers yet.</b> No wallet paid {he} over '
                 f'{rep["window_words"]}.</p>')
    elif sf and sf["share"] >= ALL_SELF_FUNDED:
        plain = (f'<p class="svcline"><b>On {_nice(sf["day"]) or html.escape(str(sf["day"]))} the chain shows no '
                 f"outside buyers.</b> Every dollar {he} received that day came from wallets it had funded first.</p>")
    shared = (f'<p class="svcline">{he} is paid at an address that {rep["shared_hosts"]} hosts share. Money is '
              "counted by address, so these figures are for all of them together.</p>" if rep["shared_hosts"] else "")
    return (head + f'<p class="svcline">Who is paying {he}, as the chain shows it over {rep["window_words"]}.</p>'
            + plain + shared
            + '<div class="scroll"><table class="tbl plantbl"><thead><tr><th>What the chain shows</th>'
              "<th>Figure</th></tr></thead><tbody>"
            + "".join(f"<tr><td>{html.escape(k)}</td><td>{v}</td></tr>" for k, v in rows)
            + "</tbody></table></div>"
            + ('<p class="note dim">For a window longer than a day, the wallets and the repeat buyers are the '
               "seller's busiest day in it.</p>" if rep["window"] != "1d" else "")
            + src)


CITE_HOW = ("A checked seller may link its result from its own llms.txt, README or x402 catalog with the "
            "'cite' line. The link always shows the current result, good or bad, and nobody pays for a grade.")


def cite_line(host, site):
    """The one line a checked seller can put in its own catalog. Points at the live service page,
    so it can never claim more than the page currently shows."""
    return f"Independently checked by What Agents Buy: {site}/s/{host}"


def badge_path(host):
    return f"/badge/{host}.svg"


def badge_svg(r, today):
    """A small image a checked seller can show. It says a check exists and when, and nothing about how
    it went: no grade, no pass, no colour that reads as one. A current check is blue, or gold when someone
    paid for it (a commissioned check). Past FRESH_DAYS every badge is grey, so gold has to be renewed."""
    c = posted_checks(r)
    d = _date(c[0]["bought"]) if c else None
    if d is None:
        return None
    fresh = is_current(r, today)
    gold = fresh and c[0]["paid"]
    when = f"{d.strftime('%b')} {d.day}, {d.year}"
    right = (f"commissioned check {when}" if gold else f"checked {when}") + ("" if fresh else f" \u00b7 over {fresh_days(r)} days ago")
    left = "What Agents Buy"
    lw, rw = 14 + int(len(left) * 6.6), 14 + int(len(right) * 6.3)
    fill = "#d4a72c" if gold else "#2f5fd0" if fresh else "#8a8f98"
    ink = "#231a00" if gold else "#fff"
    label = html.escape(f"{left}: {right}")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{lw + rw}" height="20" role="img" aria-label="{label}">'
            f'<title>{label}</title>'
            f'<clipPath id="r"><rect width="{lw + rw}" height="20" rx="3"/></clipPath>'
            f'<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#24292f"/>'
            f'<rect x="{lw}" width="{rw}" height="20" fill="{fill}"/></g>'
            f'<g fill="#fff" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11" '
            f'text-anchor="middle">'
            f'<text x="{lw / 2:g}" y="14">{html.escape(left)}</text>'
            f'<text x="{lw + rw / 2:g}" y="14" fill="{ink}">{html.escape(right)}</text></g></svg>')


def badge_embeds(host, site):
    """The two snippets a seller pastes. Both link the image to the service page, so a reader is one
    click from the result itself."""
    img, page = f"{site}{badge_path(host)}", f"{site}/s/{host}"
    return {"markdown": f"[![Checked by What Agents Buy]({img})]({page})",
            "html": f'<a href="{page}"><img src="{img}" alt="Checked by What Agents Buy" height="20"></a>'}


def gold_posts(rows):
    """The posts that carry the gold frame: every queue row that names the post as its result paid the fee.
    A write-up that also covers services nobody paid for is not gold."""
    by = {}
    for r in rows:
        for c in [r] + [e for e in (r.get("earlier") or []) if isinstance(e, dict)]:
            if c.get("post"):
                by.setdefault(c["post"], []).append(bool(c.get("fee") or c.get("covered_by_fee")))
    return {p for p, paid in by.items() if all(paid)}


LEAD_MAX = 3      # commissioned checks shown first on the homepage at one time


def lead_posts(rows, today, limit=LEAD_MAX):
    """The posts that lead the homepage: the write-ups of commissioned checks that are still current, newest
    check first, at most `limit`. Neil, 12/16/26: "pin the commissioned checks to the top of the page so those
    cards show up first". A check that has lapsed (FRESH_DAYS) gives up its place, like its gold badge does."""
    gold = gold_posts(rows)
    newest = {}
    for r in rows:
        if not r.get("fee") or not is_current(r, today):
            continue
        c = posted_checks(r)[0]
        if c.get("post") in gold:
            # Two checks bought on the same day: the time of purchase decides, so the newer one leads.
            stamp = r["bought_at"] if r.get("bought_at") and c["bought"] == r.get("bought") else c["bought"]
            newest[c["post"]] = max(newest.get(c["post"], ""), stamp)
    return [p for p, _ in sorted(newest.items(), key=lambda kv: kv[1], reverse=True)][:limit]


def recheck_url(host, site):
    return f"{site}{RECHECK}{host}"


def api_payload(rows, site, today, page_hosts=(), badge_hosts=()):
    """/api/submissions.json: the same queue for a seller's agent to read. page_hosts = hosts with a
    built /s/<host> page; a page link or cite line is only ever emitted for one of those. badge_hosts =
    hosts whose badge file was written this build; a badge link is only ever emitted for one of those."""
    pages, badges = set(page_hosts), set(badge_hosts)

    def _page(r):
        if not has_result(r):
            return {}
        h = next((x for x in [r["host"]] + list(r.get("also") or []) if x in pages), None)
        if not h:
            return {}
        return {"page": f"{site}/s/{h}", "cite": cite_line(h, site),
                **({"badge": f"{site}{badge_path(h)}"} if h in badges else {})}

    def _dated(r):
        """When it was ordered, bought and how old the result is. Facts only; all of it is on the row."""
        out = {k: r[k] for k in ("ordered_at", "bought_at") if r.get(k)}
        if turnaround_hours(r) is not None:
            out["turnaround_hours"] = turnaround_hours(r)
        if has_result(r) and age_days(r, today) is not None:
            out.update(checked_days_ago=age_days(r, today), current=is_current(r, today),
                       current_until=current_until(r), recheck=recheck_url(r["host"], site))
        if r.get("earlier"):
            out["earlier"] = [{"bought": c["bought"], **({"result": f"{site}/p/{c['post']}"} if c.get("post") else {})}
                              for c in checks_of(r) if c["bought"] != r.get("bought")]
        return out

    def _fee(r):
        # A seller who filed on GitHub posted its own hash in public. An order placed on the site named
        # only the service, so its transaction (and with it the paying wallet) is left off the public file.
        f = {"usdc": r["fee"]["usdc"], "paid": r["fee"]["paid"]}
        return f if r.get("via") == "site" else dict(f, tx=r["fee"]["tx"])

    return {
        "generated": today,
        "source": site,
        "what": "Sellers who asked What Agents Buy for a paid check, and where each stands. Paid checks "
                "still waiting come first: full checks, then quick checks, each in the order they paid; the "
                "rest are oldest first. The fee pays "
                "for the check, never for the grade: every result is published whatever it is.",
        "how_to_submit": f"{site}/submit",
        "form": FORM,
        "fee": {"usdc": FEE_USDC, "network": FEE_NETWORK, "asset": "USDC", "pay_to": PAY_TO,
                "how": f"Send {FEE_USDC:g} USDC on {FEE_NETWORK} to {PAY_TO} and paste the transaction "
                       "hash into the submission form. It is checked on chain before the submission moves up.",
                "one_call": f"Or order and pay in one call: GET {site}/x402/check?host=<hostname>. The 402 "
                            f"quotes {FEE_USDC:g} USDC on {FEE_NETWORK} (x402); pay it and the order is tied "
                            "to that host with no form. Anyone may order a check of any service.",
                "max_test_price_usdc": MAX_TEST_USDC,
                "limit": LIMIT_NOTE,
                "optional": "Free submissions are still read, but paid ones are checked first and no date "
                            "is promised for a free one."},
        "plans": {
            "note": "Two checks are sold. A queue row with no `plan` is a quick check; a full check carries "
                    "`plan`: `full`.",
            "quick": {"usdc": FEE_USDC, "routes_up_to": QUICK_ROUTES, "fresh_days": FRESH_DAYS,
                      "order": f"GET {order_url(site, '<hostname>')}"},
            "full": {"usdc": FULL_FEE_USDC, "routes_up_to": FULL_ROUTES, "fresh_days": FULL_FRESH_DAYS,
                     "order": f"GET {order_url(site, '<hostname>', 'full')}",
                     "or_send": f"Send {FULL_FEE_USDC:g} USDC on {FEE_NETWORK} to {PAY_TO} and paste the "
                                "transaction hash into the submission form. The amount says which check was ordered.",
                     "includes": FULL_INCLUDES},
            "never_sold": NEVER_SOLD,
            "queue_order": QUEUE_ORDER_NOTE,
        },
        "turnaround": dict(turnaround_stats(rows), aim=TURNAROUND_NOTE),
        "renewal": {"fresh_days": FRESH_DAYS, "full_check_fresh_days": FULL_FRESH_DAYS, "how": RENEW_NOTE,
                    "order": f"GET {site}{RECHECK}<hostname>, the same call that orders a first check."},
        "independence": INDEPENDENCE,
        "commissioned": GOLD_NOTE,
        "statuses": STATUSES,
        "cite_how": CITE_HOW,
        "waiting": len(waiting(rows)),
        "queue": [{"hosts": [r["host"]] + list(r.get("also") or []),
                   "network": r["network"], "submitted": r["submitted"], "status": r["status"],
                   **({"bought": r["bought"]} if r.get("bought") else {}),
                   **({"result": f"{site}/p/{r['post']}"} if r.get("post") else {}),
                   **_page(r),
                   **_dated(r),
                   **({"fee_paid": _fee(r), "commissioned": True} if r.get("fee") else {}),
                   **({"plan": "full"} if is_full(r) and r.get("fee") else {}),
                   **({"via": "site"} if r.get("via") == "site" else {}),
                   **({"thread": f"{REPO}/issues/{r['issue']}"} if r.get("via") == "github" else {})}
                  for r in public_rows(rows)],
    }


if __name__ == "__main__":
    _rows = load()
    _errs = validate(_rows)
    for _e in _errs:
        print("  BAD ", _e)
    print(f"{len(_rows)} submissions, {len(waiting(_rows))} waiting, {len(_errs)} problems")
    raise SystemExit(1 if _errs else 0)
