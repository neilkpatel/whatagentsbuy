#!/usr/bin/env python3
"""Build whatagentsbuy.com (it began as touchstone.neilkpatel.com): Neil's live feed on the agent economy.

Feed-first. The graded directory survives as the receipts tab (frozen snapshot
until the sweep is revived). RSS at /feed.xml.
"""
import json, os, html, re, email.utils, time, datetime, collections, glob, subprocess, sys

RSS_ITEMS = 50
from urllib.parse import urlparse
import preflight
import leaderboard as _lbm
import submissions as _subm

HERE = os.path.dirname(os.path.abspath(__file__))

# Gate the build on the test suite. Too many silent data bugs shipped this way,
# from overwritten files to renamed fields, each of which a test now catches. A
# failing test must stop the build rather than deploy broken data. Skippable only
# with WAB_SKIP_TESTS=1 for a deliberate emergency rebuild.
if not os.environ.get("WAB_SKIP_TESTS"):
    _t = subprocess.run([sys.executable, os.path.join(HERE, "tests.py")],
                        capture_output=True, text=True)
    if _t.returncode != 0:
        sys.stderr.write(_t.stdout + _t.stderr +
                         "\nBUILD ABORTED: tests failed. Fix them or set WAB_SKIP_TESTS=1.\n")
        raise SystemExit(1)
    print(_t.stdout.strip().splitlines()[-1] + " (tests)")
D = json.load(open(os.path.join(HERE, "data", "latest.json")))
FEED = json.load(open(os.path.join(HERE, "data", "feed.json")))
# 12/16/26: the posts that wear gold, because someone paid for the check they report (submissions.gold_posts).
_GOLD_POSTS = _subm.gold_posts(_subm.load())
_GOLD_TAG = '<span class="tag gold">Commissioned check</span>'


def _no_goods(p):
    """A paid check where calls were bought and none delivered (read from the post's own facts)."""
    f = p.get("facts") or {}
    return bool(f.get("calls_bought")) and f.get("delivered") == 0


def _caution_tag(p):
    if _no_goods(p) and (p.get("facts") or {}).get("confirmed"):
        return ('<span class="tag warn" title="We paid and nothing came back, on two separate rounds.">'
                'Warning: paid, nothing came back, twice</span>')
    return ('<span class="tag caution" title="We paid and nothing came back. Not yet confirmed by a second round.">'
            'Caution: paid, nothing came back</span>' if _no_goods(p) else "").replace(
        "Not yet confirmed by a second round.", "Confirmed on a second round." if (p.get("facts") or {}).get("confirmed") else "Not yet confirmed by a second round.")
NOTES = json.load(open(os.path.join(HERE, "data", "notes.json")))
_sv = os.path.join(HERE, "data", "services.json")
SERVICES = json.load(open(_sv)) if os.path.exists(_sv) else {}
_lb = os.path.join(HERE, "data", "leaderboard.json")
LB = json.load(open(_lb)) if os.path.exists(_lb) else None
# Market-wide daily series with the organic/reported split (market.py).
# Base only, UTC days. The leaderboard's headline spans Base AND Solana, so the
# two totals legitimately differ and every surface must say which scope it means.
_mk = os.path.join(HERE, "data", "market.json")
MKT = json.load(open(_mk)) if os.path.exists(_mk) else None
_np = os.path.join(HERE, "data", "newest.json")
NEWEST = json.load(open(_np)) if os.path.exists(_np) else []
O = D["origins"]

# Agent usage of the MCP, loaded early so the homepage counter and
# /api/agent-usage.json share one source. Honest: curl/wget/unknown and our own
# probe UAs are tooling and our own testing, not agents, so they are excluded from
# the "agents" numbers rather than inflating them.
_ALOG_DIR = os.path.expanduser("~/Automation/whatagentsbuy-agentlogs/data")
_AGENT_HITS = []
if os.path.isdir(_ALOG_DIR):
    for _hf in sorted(__import__("glob").glob(os.path.join(_ALOG_DIR, "hits-*.jsonl"))):
        try:
            for _hl in open(_hf):
                _hl = _hl.strip()
                if _hl:
                    _AGENT_HITS.append(json.loads(_hl))
        except Exception:
            pass
# Durable agent events from the Supabase wide-event store (the source of truth from
# 2026-08-30). Read via a SECURITY DEFINER RPC with the anon key, so no raw rows or a
# powerful key is ever exposed. These carry the normalized host and OUR verdict per
# call, which the file-scrape above never did. The scrape is kept for history before
# the durable store existed and as a fallback if this read fails.
#
# MUST paginate. PostgREST caps every response at max_rows=1000 regardless of the
# LIMIT inside the function, and it does so SILENTLY -- no error, no truncation flag,
# and Range headers are ignored on an RPC POST (they return page 1 forever). A single
# unpaginated call quietly returned only the newest 1000 rows on 2026-08-31 and would
# have shrunk the site's visible history to ~28h at the current ~850 events/day. Page
# by the bigint id (keyset, not offset) so no row is skipped or double-counted even
# when two events share a timestamp.
_SB_CFG = os.path.expanduser("~/.config/whatagentsbuy/supabase.json")
_SB_PAGE = 1000          # must match the LIMIT in wab_events_recent / PostgREST max_rows
_SB_MAX_ROWS = 500000    # runaway guard; a trip here means investigate, not silently truncate
_DURABLE = []
try:
    if os.path.exists(_SB_CFG):
        import urllib.request
        _sb = json.load(open(_SB_CFG))
        _sb_url = f"https://{_sb['ref']}.supabase.co/rest/v1/rpc/wab_events_recent"
        _sb_hdr = {"apikey": _sb["anon_key"], "authorization": "Bearer " + _sb["anon_key"],
                   "content-type": "application/json"}
        _before = None
        while True:
            _body = {"days": 120}
            if _before is not None:
                _body["before_id"] = _before
            _rq = urllib.request.Request(_sb_url, data=json.dumps(_body).encode(),
                                         headers=_sb_hdr, method="POST")
            with urllib.request.urlopen(_rq, timeout=30) as _r:
                _page = json.load(_r)
            for _e in _page:
                # 12/17/26: a row written by the contact form holds a stranger's message in `task`. It is not
                # usage, and it must never reach a counter or a published file, so it stops here.
                if _e.get("tool") == "contact":
                    continue
                try:
                    _tms = int(datetime.datetime.fromisoformat(_e["ts"]).timestamp() * 1000) if _e.get("ts") else 0
                except Exception:
                    _tms = 0
                _DURABLE.append({
                    "ts": _tms, "client": _e.get("client") or "unknown",
                    "client_kind": _e.get("client_kind"), "tool": _e.get("tool"),
                    "host": _e.get("host"), "task": _e.get("task"),
                    "verdict": _e.get("verdict"), "confidence": _e.get("confidence"),
                    "method": _e.get("method"), "status": _e.get("status"),
                    # `task` on a paid row is "tx:...|payer:..."; that is a ledger reference, not a subject
                    "subject": _e.get("host") or (None if str(_e.get("task") or "").startswith(("tx:", "payer:"))
                                                  else _e.get("task"))})
            if len(_page) < _SB_PAGE:
                break
            _before = _page[-1]["id"]
            if len(_DURABLE) >= _SB_MAX_ROWS:
                print(f"  !! durable read hit the {_SB_MAX_ROWS} guard -- history may be truncated")
                break
except Exception as _e_sb:
    print(f"  !! durable Supabase read failed ({_e_sb}); falling back to the log scrape")
    _DURABLE = []
# Durable is authoritative from its earliest timestamp; drop scraped hits in that
# window so nothing is double-counted, and keep the scrape for older history.
if _DURABLE:
    _dstart = min((e["ts"] for e in _DURABLE if e["ts"]), default=0)
    _AGENT_HITS = [h for h in _AGENT_HITS if (h.get("ts") or 0) < _dstart] + _DURABLE

_TOOLING_CLIENTS = {"curl", "wget", "unknown", "python-urllib", "python-requests",
                    "whatagentsbuy-x402", "touchstone-probe", "whatagentsbuy-probe", "vercel", "go-http-client",
                    "-", None}
# Our own liveness probes (the watchdog heartbeat and any capture-* / *-audit-probe
# test hit) share these prefixes; they must never count as agent usage.
_SYNTHETIC_PREFIXES = ("wab-watchdog", "capture-", "priority-audit", "capture-recheck")
def _is_synthetic_client(c):
    c = (c or "").lower()
    return any(c.startswith(p) for p in _SYNTHETIC_PREFIXES)
def _is_agent_hit(h):
    c = h.get("client") or "unknown"
    return bool(h.get("tool")) and c not in _TOOLING_CLIENTS and not _is_synthetic_client(c)
_agent_week = [h for h in _AGENT_HITS
               if _is_agent_hit(h) and (h.get("ts") or 0) / 1000 >= __import__("time").time() - 7 * 86400]
AGENT_WEEK_HITS = len(_agent_week)
AGENT_WEEK_CLIENTS = len({h.get("client") for h in _agent_week})

SITE = "https://whatagentsbuy.com"

# --- late slots (12/17/26) -------------------------------------------------------------------------------------
# Several pages are written long before the build knows which sellers get a /s/<host> page: the home page, the
# leaderboard, every post. Until 12/17/26 that meant the leaderboard linked each seller to a block explorer and
# never to its own page, and a post linked /s/<host> whether or not the page existed. A piece of a page that
# needs an answer the build only has later is written as a slot: late(fn) returns a token, write() holds any
# page that carries one, and flush_late() fills the slots and writes the held pages once the answer exists.
_LATE_FNS, _LATE_HELD, _LATE_DONE = [], [], [False]


def late(fn):
    """A slot filled at flush_late(). `fn` takes nothing and returns HTML (or text already safe where it sits)."""
    if _LATE_DONE[0]:
        return fn()
    _LATE_FNS.append(fn)
    return f"[[late:{len(_LATE_FNS) - 1}]]"


def _fill_late(s):
    return re.sub(r"\[\[late:(\d+)\]\]", lambda m: str(_LATE_FNS[int(m.group(1))]()), s)


def svc_name(host, name):
    """A seller's name for a table row: a link to its page on this site when this build writes one, plain text
    when it does not. For pages built before the set of seller pages is known."""
    safe = html.escape(name or "")
    return late(lambda: (f'<a class="lbname" href="/s/{html.escape(host)}">{safe}</a>'
                         if host and host in _SVC_PAGE_SET else f'<span class="lbname">{safe}</span>'))


def svc_page(host, inner, before="", after=""):
    """`inner` as a link to /s/<host>, wrapped in `before` and `after`, or nothing at all when the page does
    not exist. `inner` is HTML."""
    return late(lambda: (f'{before}<a href="/s/{html.escape(host)}">{inner}</a>{after}'
                         if host and host in _SVC_PAGE_SET else ""))


# --- meta descriptions (12/17/26) ---------------------------------------------------------------------------------
# The description tag ran 229 to 588 characters, so a search result showed whatever the first 155 happened to
# be, cut mid-word. Every page now carries a short one written to be read whole. og:description is separate and
# keeps the long text (a link preview has room for it).
META_MAX = 155


def meta_fit(text, limit=META_MAX):
    """`text` in `limit` characters or fewer: as it is when it fits, otherwise the whole sentences that fit,
    otherwise the opening cut at a word with an ellipsis."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= limit:
        return t
    out = ""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'$])", t):
        if len(out) + len(s) + (1 if out else 0) > limit:
            break
        out = f"{out} {s}".strip()
    if len(out) >= 50:
        return out
    cut = t[:limit - 1]
    cut = cut[:cut.rfind(" ")] if " " in cut else cut
    return cut.rstrip(" ,;:.-") + "\u2026"

# --- the paid x402 routes: one table, api/_routes.js ----------------------------------
# Two routes have their own handler files (service, check). The rest are served by
# api/x402/_paid.js, which is reachable ONLY when the entry file api/x402/[fn].js exists. Until
# that file exists this build advertises only the two, so a discovery file can never name a
# route that would 404. Going live = create the entry file, build, deploy.
def _money(v):
    """A price for a person to read: whole dollars bare ($1), otherwise at least two decimals ($0.10, $0.25) and
    as many as the number needs ($0.005). 12/16/26: the 10 cent routes printed as $0.1."""
    if float(v) == int(v):
        return str(int(v))
    t = f"{v:.6f}".rstrip("0")
    return t if len(t.split(".")[1]) >= 2 else f"{v:.2f}"


def _x402_route_table():
    _src = open(os.path.join(HERE, "api", "_routes.js")).read()
    return json.loads(_src.split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0])


X402_ROUTES_ALL = _x402_route_table()
_X402_PRICE = {_r["name"]: _r["price"] for _r in X402_ROUTES_ALL}      # copy that states a price reads it here
X402_NEW_LIVE = os.path.exists(os.path.join(HERE, "api", "x402", "[fn].js"))
X402_ROUTES = [_r for _r in X402_ROUTES_ALL if _r.get("own_file") or X402_NEW_LIVE]
X402_GENERATED = [_r for _r in X402_ROUTES if not _r.get("own_file")]


def _x402_example(r):
    from urllib.parse import urlencode
    q = urlencode({k: v["example"] for k, v in (r.get("params") or {}).items() if "example" in v})
    return f"{SITE}/x402/{r['name']}" + (f"?{q}" if q else "")


def _x402_price(r):
    return "$" + _money(r["price"])


_FREE_NOTE_HTML = (
    '<p class="note dim">The agent-facing surface is free on purpose. This site argues that measurements\n'
    'should be checkable by anyone, and putting a paywall in front of the machines would contradict it.</p>')
_PAID_ROUTES_HTML = ""
if X402_NEW_LIVE:
    _FREE_NOTE_HTML = (
        '<p class="note dim">The tools above and every data file here are free on purpose. This site argues that '
        'measurements should be checkable by anyone, so nothing is sold here that is not also published free. '
        'The <a href="#paid">paid routes</a> sell convenience only: the same data, joined into one answer, for '
        'software that pays per call.</p>')
    _PAID_ROUTES_HTML = (
        '<h3 id="paid">Paid routes (x402)</h3>\n'
        '<p>For agents and bots that pay per call. Each route is one answer built from the free files on this '
        'page, priced in USDC on Base. A bad request, an unknown route and a question we cannot answer are never '
        'charged: the payment is verified, the answer is built, and only then is it settled. The free menu, with a '
        'working example for every route, is at <a href="/x402/menu"><code>/x402/menu</code></a>.</p>\n'
        '<ul>\n' + "\n".join(
            f'<li><code>/x402/{html.escape(_r["name"])}</code> <b>{_x402_price(_r)}</b>: {html.escape(_r["title"])}. '
            f'{html.escape(_r["description"])}</li>' for _r in X402_ROUTES) + '\n</ul>\n\n')
# The advertised MCP tool set. Every "N tools" on the site derives from this so a
# page cannot say five while tools/list says seven (2026-09-09 evaluation, W3).
# tests.py checks it against the TOOLS array in api/mcp.js.
MCP_TOOLS = ["find_api", "check_before_paying", "look_up_seller", "rank_sellers",
             "rank_by_accuracy", "market_size", "known_payment_traps"]
MCP_TOOL_COUNT = len(MCP_TOOLS)
# Authored under a real, accountable identity: the E-E-A-T credibility signal
# Google and the AI crawlers read. Contact is LinkedIn; no email. The @crowdturtle
# pseudonym is retired from the page now that the site is not anonymous.
AUTHOR = "Neil K. Patel"
AUTHOR_URL = "https://www.neilkpatel.com/"
CONTACT = "https://www.linkedin.com/in/neilkiranpatel/"   # LinkedIn: the sole contact link
HANDLE = AUTHOR                                            # back-compat for f-strings
BYLINE_NAME = "Neil"                                       # the visible header byline; links to LinkedIn.
# The schema.org PERSON, footer and llms keep the full real name (Neil K. Patel)
# for E-E-A-T; the masthead just reads "Written by Neil" for a cleaner header.
# One reusable schema.org author. sameAs (LinkedIn + personal site) is what tells
# Google which Neil Patel this is, and lifts the author's authority onto the site.
PERSON = {"@type": "Person", "name": AUTHOR, "url": f"{SITE}/about",
          "sameAs": [CONTACT, AUTHOR_URL],
          "knowsAbout": ["x402", "agentic commerce", "AI agent payments",
                         "stablecoin micropayments", "API quality"]}
NOW_ISO = datetime.datetime.now(datetime.timezone.utc).isoformat()
TODAY = NOW_ISO[:10]

# Every list of grades on the site sorts through this, so the ticker, the rail,
# the ratings table and the leaderboard can never disagree about what beats what.
GRADE_ORDER = ["A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-", "F"]


def is_host(n):
    """A real origin, not a label like '220 origins'."""
    return bool(n) and " " not in n and "." in n


def grade_rank(g):
    """Best first. Anything unrecognised sorts to the bottom."""
    g = (g or "").strip()
    return GRADE_ORDER.index(g) if g in GRADE_ORDER else len(GRADE_ORDER)


# ---------------- directory data prep (frozen snapshot) ----------------
WINDOW = D.get("settlement_window_hours", 24)


def demand(r):
    s = r.get("settled")
    if not s:
        return ("quiet", "no settlement on chain in the last %gh" % WINDOW)
    tx, payers = s["settlements"], s["unique_payers"]
    if payers >= 10:
        return ("established", f"{payers} distinct wallets paid it on chain")
    if tx >= 500 and payers <= 2:
        return ("concentrated", f"{tx:,} settlements from {payers} wallet(s)")
    if payers >= 3:
        return ("traction", f"{payers} distinct wallets paid it on chain")
    return ("thin", f"{tx:,} settlement(s) from {payers} wallet(s)")


parent = {}


def find(x):
    parent.setdefault(x, x)
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb:
        parent[ra] = rb


for r in O:
    k = "svc:" + r["origin"]
    find(k)
    for a in (r.get("payto_addresses") or []):
        union(k, "addr:" + a.lower())


def canonical_score(r):
    d = r["origin"].lower()
    svc = (r.get("service") or "").lower().replace(" ", "").replace(".", "")
    brand = 0 if (svc and svc[:6] and svc[:6] in d.replace("-", "").replace(".", "")) else 1
    noise = sum(t in d for t in ("vercel.app", "run.app", "onrender.com", "railway.app",
                                 "workers.dev", "-git-", "preview", "staging"))
    return (brand, noise, d.count("-"), len(d))


groups = {}
for r in O:
    groups.setdefault(find("svc:" + r["origin"]), []).append(r)
primary = []
for members in groups.values():
    members.sort(key=canonical_score)
    head = members[0]
    head["also_listed"] = len(members) - 1
    head["also_names"] = [m["origin"] for m in members[1:6]]
    best = max((m for m in members if m.get("settled")),
               key=lambda m: m["settled"]["settlements"], default=None)
    head["settled"] = best["settled"] if best else None
    head["dem"], head["dem_why"] = demand(head)
    seen_f = []
    for m in members:
        for f in m["flags"]:
            if f not in seen_f:
                seen_f.append(f)
    head["flags"] = seen_f
    primary.append(head)
O = primary
O.sort(key=lambda r: (-(r.get("settled") or {}).get("settlements", 0),
                      -(r.get("settled") or {}).get("unique_payers", 0),
                      {"A": 0, "B": 1, "C": 2, "D": 3, "F": 4}.get(r.get("grade"), 5)))

settled = [r for r in O if r.get("settled")]
seen_addr, uniq_tx, uniq_usd = set(), 0, 0.0
for r in O:
    key = tuple(sorted(a.lower() for a in (r.get("payto_addresses") or [])))
    if r.get("settled") and key and key not in seen_addr:
        seen_addr.add(key)
        uniq_tx += r["settled"]["settlements"]
        uniq_usd += r["settled"]["usdc"]
top = max(settled, key=lambda r: r["settled"]["settlements"], default=None)
top_share = round(100 * top["settled"]["settlements"] / max(1, uniq_tx)) if top else 0
quiet_n = len([r for r in O if r["dem"] == "quiet"])

TIER_LABEL = {"established": "Established", "traction": "Traction", "thin": "Thin",
              "concentrated": "Concentrated", "quiet": "Quiet"}


def money(r):
    ps = sorted({c["live_amount"] or c["adv_amount"] for c in r["checked"]
                 if (c["live_amount"] or c["adv_amount"])})
    if not ps:
        return "n/a"
    return f"${min(ps):g}" if len(ps) == 1 else f"${min(ps):g}&ndash;${max(ps):g}"


dir_rows = []
for r in O:
    flags = "".join(f'<li class="bad">{html.escape(f)}</li>' for f in r["flags"]) or '<li class="ok">passed every check</li>'
    s = r.get("settled")
    setl = (f'{s["settlements"]:,}<span class="sub">${s["usdc"]:,.2f} &middot; {s["unique_payers"]} wallets</span>'
            if s else '<span class="dim">none</span>')
    n = r.get("also_listed") or 0
    also = (f'<span class="also">also listed as {", ".join(html.escape(x) for x in r.get("also_names", [])[:3])}'
            f'{f" and {n-3} more" if n > 3 else ""}</span>') if n else ""
    hay = (r["service"] + " " + r["origin"] + " " + " ".join(r["tags"])).lower()
    dir_rows.append(f'''<tr class="row" data-s="{html.escape(hay)}">
<td class="c-g"><span class="g g{r['grade'] if r.get('grade') in 'ABCDF' else 'U'}">{r['grade'] if r.get('grade') in 'ABCDF' else '&middot;'}</span></td>
<td class="c-o"><span class="oname">{html.escape(r['service'])}</span><span class="dom">{html.escape(r['origin'])}</span>{also}</td>
<td class="c-t"><span class="t t-{r['dem']}">{TIER_LABEL[r['dem']]}</span><span class="sub">{html.escape(r['dem_why'])}</span></td>
<td class="c-u num">{setl}</td>
<td class="c-p num">{money(r)}</td>
<td class="c-f"><ul class="ev">{flags}</ul></td>
</tr>''')

# ---------------- feed ----------------
def _warn_unnamed_subject(posts):
    """Warn when a post about a named service never says its name in the title or
    lede. The <title> tag always carries it, but the lede is what a person reads
    first and what a search snippet shows, and half the ledger once named its
    subject nowhere a human would look."""
    strip = {"api", "mcp", "www", "pro", "x402", "app", "com", "io", "ai", "dev", "xyz",
             "net", "org", "cloud", "info", "report", "zeabur", "surewhynot", "workers",
             "onrender"}
    for p in posts:
        name = (p.get("api") or {}).get("name", "")
        if not name or " " in name or "." not in name:
            continue                                  # a study label, not a host
        tokens = [t for t in re.split(r"[.\-]", name.lower()) if t not in strip and len(t) > 2]
        blob = (p.get("title", "") + " " + p.get("lede", "")).lower()
        if tokens and not any(t in blob for t in tokens):
            print(f"  WARNING: {p['id']} never names {name} in its title or lede")


def stamp_html(p):
    """The seal, in one place. A graded purchase gets its letter; a post that was
    never a purchase says which kind it is in the same spot, so the difference
    reads as deliberate rather than as a missing grade."""
    g = p.get("grade")
    if g:
        tone = {"A": "s-a", "B": "s-b", "C": "s-c", "D": "s-d", "F": "s-f"}.get(g[0], "s-c")
        return (f'<div class="stamp {tone}" role="img" aria-label="Graded {html.escape(g)}">'
                f'<span class="stamp-top">GRADE</span>'
                f'<span class="stamp-letter">{html.escape(g)}</span>'
                f'<span class="stamp-bot">VERIFIED</span></div>')
    # A check someone paid for IS a purchase, with no letter on it. It wore "KEY INSIGHT", the stamp of a
    # post that was never a purchase (Neil, 12/17/26: "is that expected or should they show the grades").
    if "paid-check" in (p.get("tags") or []) and _no_goods(p):
        _conf = bool((p.get("facts") or {}).get("confirmed"))
        # Confirmed on a second round: a red ERROR, and still no letter (Neil, 12/17/26: an F "feels super
        # harsh"; a letter grades what was delivered, and nothing was). Unconfirmed stays an amber CAUTION.
        return (f'<div class="stamp {"s-f" if _conf else "s-c"}" role="img" aria-label="{"Error" if _conf else "Caution"}: paid, nothing came back">'
                f'<span class="stamp-top">{"ERROR" if _conf else "CAUTION"}</span><span class="stamp-letter stamp-word">NO GOODS</span>'
                f'<span class="stamp-bot">{"confirmed" if (p.get("facts") or {}).get("confirmed") else "unconfirmed"}</span></div>')
    if "paid-check" in (p.get("tags") or []):
        return ('<div class="stamp s-insight" role="img" aria-label="A paid check, no letter grade">'
                '<span class="stamp-top">PAID</span><span class="stamp-letter stamp-word">CHECK</span>'
                '<span class="stamp-bot">no letter</span></div>')
    _k = {"study": ("KEY", "INSIGHT", "", "s-insight"),
          "news":  ("", "NEWS", "not graded", "s-news")}.get(p.get("kind"))
    if not _k:
        return ""
    return (f'<div class="stamp {_k[3]}" role="img" aria-label="{_k[1]}, not a graded purchase">'
            + (f'<span class="stamp-top">{_k[0]}</span>' if _k[0] else "")
            + f'<span class="stamp-letter stamp-word">{_k[1]}</span>'
            + (f'<span class="stamp-bot">{_k[2]}</span>' if _k[2] else "") + '</div>')


def _tab_kind(p):
    """Which feed tab a post belongs to. Insights (studies + news) are the findings
    people actually read; Grades are the per-seller verdicts that back them up. The
    site's own traffic says the findings are the draw, so Insights leads."""
    if p.get("kind") in ("study", "news"):
        return "insight"
    if p.get("grade"):
        return "grade"
    return "insight"


def post_summary(p):
    """What the feed shows: enough to decide whether to read it, and nothing more.

    The full text lives on the permalink. Printing every post in full made the
    front page one enormous article where a visitor met a single finding per
    screen, and duplicated every word between / and /p/<id>.
    """
    pid = html.escape(p["id"])
    tags = "".join(f'<span class="tag">{html.escape(t)}</span>' for t in p.get("tags", [])[:4])
    if p.get("pinned"):
        tags = '<span class="tag pinned">Pinned</span>' + tags
    if p["id"] in _GOLD_POSTS:
        tags = _GOLD_TAG + _caution_tag(p) + tags
    subject = ""
    if p.get("api", {}).get("name"):
        subject = f'<div class="sumsub">{html.escape(p["api"]["name"])}</div>'
    v = p.get("verdict") or {}
    badge = ""
    if v:
        call = v.get("call", "")
        cls = {"Honest": "ok", "Overcharged": "bad", "No goods": "bad"}.get(call, "warn")
        badge = (f'<div class="verdict v-{cls}"><span class="vcall">{html.escape(call)}</span>'
                 f'<span class="vdetail">quoted {html.escape(v.get("quoted", "?"))}'
                 f' &middot; charged {html.escape(v.get("charged", "?"))}</span></div>')
    lede = f'<p class="lede">{html.escape(p["lede"])}</p>' if p.get("lede") else ""
    return (f'<article class="post sum{" gold" if p["id"] in _GOLD_POSTS else ""}" data-kind="{_tab_kind(p)}" id="{pid}">'
            f'<div class="phead"><a class="pdate" href="/p/{pid}">{html.escape(p.get("ts", ""))}</a>{tags}</div>'
            f'{stamp_html(p)}'
            f'<h2 class="ptitle"><a href="/p/{pid}">{html.escape(p.get("title", ""))}</a></h2>'
            f'{subject}{lede}{badge}<div class="clearfix"></div>'
            f'<a class="more" href="/p/{pid}">Read the full finding and receipts</a>'
            f'</article>')


def post_html(p, first=False):
    tags = "".join(f'<span class="tag">{html.escape(t)}</span>' for t in p.get("tags", []))
    gold = " gold" if p["id"] in _GOLD_POSTS else ""
    if gold:
        tags = _GOLD_TAG + _caution_tag(p) + tags
    receipt = (f'<div class="receipt">Receipts: {html.escape(p["receipt"])}</div>'
               if p.get("receipt") else "")
    link = ""
    if p.get("link"):
        u = p["link"]["url"]
        lbl = p["link"].get("label") or re.sub(r"^https?://(www\.)?", "", u).split("/")[0]
        link = f'<div class="src">Source: <a href="{html.escape(u)}" rel="noopener">{html.escape(lbl)}</a></div>'
    # A receipt card: the machine-checkable facts of a payment, laid out so a
    # reader can verify every one of them without taking our word for it.
    stats = ""
    if p.get("stats"):
        cells = "".join(
            f'<div><dt>{html.escape(s["k"])}</dt><dd>'
            + (f'<a href="{html.escape(s["href"])}" rel="noopener">{html.escape(s["v"])}</a>'
               if s.get("href") else html.escape(s["v"]))
            + '</dd></div>'
            for s in p["stats"])
        stats = f'<dl class="statcard">{cells}</dl>'
    figure = ""
    if p.get("image"):
        im = p["image"]
        cap = (f'<figcaption>{html.escape(im["caption"])}</figcaption>'
               if im.get("caption") else "")
        figure = (f'<figure class="pfig"><img src="{html.escape(im["src"])}" '
                  f'alt="{html.escape(im.get("alt", ""))}" loading="lazy">{cap}</figure>')
    pull = ""
    if p.get("quote"):
        cite = p["quote"].get("cite", "")
        pull = (f'<blockquote class="pull"><p>{html.escape(p["quote"]["text"])}</p>'
                f'<cite>{html.escape(cite)}</cite></blockquote>')
    api_bar = ""
    if p.get("api"):
        _a = p["api"]
        # Only a real vendor gets a link. A study's subject is a label like
        # "6 trust services", and linking that anywhere sends the reader
        # somewhere that is not what the words say.
        _host = (f'<a href="{html.escape(_a["url"])}">{html.escape(_a["name"])}</a>'
                 if _a.get("url") and is_host(_a.get("name")) else
                 f'<span class="apisubject">{html.escape(_a.get("name", ""))}</span>')
        _path = f'<code>{html.escape(_a["path"])}</code>' if _a.get("path") else ""
        _purp = (f'<span class="apipurpose">{html.escape(p["endpoint"])}</span>'
                 if p.get("endpoint") else "")
        _ours = svc_page(_a.get("name") if is_host(_a.get("name")) else "", "its page here: check, grade, receipts",
                         '<span class="apiours">', '</span>')
        api_bar = f'<div class="apibar"><div class="apiline">{_host}{_path}{_ours}</div>{_purp}</div>'
    req_block = ""
    if p.get("request"):
        _rq = p["request"]
        _who = f'<span class="rwho">{html.escape(_rq["chose"])}</span>' if _rq.get("chose") else ""
        req_block = (f'<div class="reqbox"><div class="reqhead">What I sent{_who}</div>'
                     f'<pre><code>{html.escape(_rq["raw"])}</code></pre></div>')

    # Payment log: one standard shape for every purchase, so entries can be
    # compared at a glance and the verdict is never buried in prose.
    if p.get("type") == "payment":
        v = p.get("verdict") or {}
        call = v.get("call", "")
        cls = {"Honest": "ok", "Overcharged": "bad", "No goods": "bad"}.get(call, "warn")
        badge = (f'<div class="verdict v-{cls}"><span class="vcall">{html.escape(call)}</span>'
                 f'<span class="vdetail">quoted {html.escape(v.get("quoted", "?"))}'
                 f' &middot; charged {html.escape(v.get("charged", "?"))}'
                 f' &middot; {"goods delivered" if v.get("delivered") else "nothing delivered"}</span></div>'
                 if v else "")
        if len(p.get("bullets", [])) > 3:
            print(f"  WARNING: {p['id']} has {len(p['bullets'])} bullets; hard cap is 3, extras dropped")
        bullets = ("<ul class=\"blist\">" + "".join(f"<li>{html.escape(b)}</li>"
                   for b in p.get("bullets", [])[:3]) + "</ul>") if p.get("bullets") else ""
        title = (f'<h1 class="ptitle"><span class="pnum">Payment #{p.get("n", "?"):02d}</span>'
                 f'{html.escape(p.get("title", ""))}</h1>')
        stamp = stamp_html(p)
        api = api_bar
        lede = f'<p class="lede">{html.escape(p["lede"])}</p>' if p.get("lede") else ""
        req = req_block
        repro = ""
        if p.get("repro"):
            r = p["repro"]
            note = f'<p class="rnote">{html.escape(r["note"])}</p>' if r.get("note") else ""
            repro = (f'<details class="repro"><summary>Run this payment yourself</summary>'
                     f'{note}<pre><code>{html.escape(r["cmd"])}</code></pre></details>')
        return f'''<article class="post pay{gold}" id="{html.escape(p["id"])}">
<div class="phead"><a class="pdate" href="/p/{html.escape(p["id"])}">{html.escape(p["ts"])}</a>{tags}</div>
{stamp}{title}{api}{lede}{badge}{bullets}<div class="clearfix"></div>
<details class="detail"{" open" if first else ""}><summary><span class="dlabel">Receipts and detail</span><span class="dhint">{"click to hide" if first else "click to expand"}</span></summary>
{req}{figure}{stats}{repro}{link}{receipt}
</details>
</article>'''

    body = p.get("text", "")
    paras = "".join(f"<p>{html.escape(t)}</p>" for t in body.split("\n\n") if t)
    if pull:
        # drop the quote in after the opening paragraph
        chunks = body.split("\n\n")
        paras = f"<p>{html.escape(chunks[0])}</p>" + pull + "".join(
            f"<p>{html.escape(t)}</p>" for t in chunks[1:])
    stamp2 = stamp_html(p)
    heading = f'<h1 class="ptitle">{html.escape(p["title"])}</h1>' if p.get("title") else ""
    lede_html = f'<p class="lede">{html.escape(p["lede"])}</p>' if p.get("lede") else ""
    blist = ""
    if p.get("bullets"):
        if len(p["bullets"]) > 3:
            print(f"  WARNING: {p['id']} has {len(p['bullets'])} bullets; hard cap is 3, extras dropped")
        blist = ("<ul class=\"blist\">"
                 + "".join(f"<li>{html.escape(b)}</li>" for b in p["bullets"][:3])
                 + "</ul>")
    tail = f"{req_block}{figure}{stats}{link}{receipt}"
    if tail.strip():
        hint = "click to hide" if first else "click to expand"
        tail = (f'<details class="detail"{" open" if first else ""}>'
                f'<summary><span class="dlabel">Receipts and detail</span>'
                f'<span class="dhint">{hint}</span></summary>{tail}</details>')
    return f'''<article class="post{gold}" id="{html.escape(p["id"])}">
<div class="phead"><a class="pdate" href="/p/{html.escape(p["id"])}">{html.escape(p["ts"])}</a>{tags}</div>
{stamp2}{heading}{api_bar}{lede_html}{paras}{blist}<div class="clearfix"></div>
{tail}
</article>'''


_warn_unnamed_subject(FEED)
# A post marked "pinned": true leads the homepage feed (Neil 12/3/26, for the $1 check fee post).
# Only the homepage order changes; RSS, post pages and every list elsewhere stay newest first.
# 12/16/26 (Neil: "pin the commissioned checks to the top of the page so those cards show up first"): the
# write-ups of current commissioned checks come first (submissions.lead_posts: newest check first, at most
# three, only while the check is within its 30 days), then the pinned post, then the rest newest first.
_LEAD = _subm.lead_posts(_subm.load(), TODAY)
FEED_HOME = sorted(FEED, key=lambda p: (_LEAD.index(p["id"]) if p["id"] in _LEAD else len(_LEAD),
                                        not p.get("pinned")))
posts_html = "".join(post_summary(p) for p in FEED_HOME)

_n_graded = len([x for x in FEED if x.get('grade') and x['grade'].upper() != 'UNGRADED'])

# The heroline explains what the numbers are and points at the newest rating.
# Generated, never hardcoded: it must not outlive the post it refers to.
_latest = next((x for x in FEED if x.get("grade") and x["grade"].upper() != "UNGRADED"), None)
# The thesis. Rewritten 2026-08-25 because the old version read as machine-written:
# four clipped sentences, then three "X, not Y" antitheses back to back. That
# cadence is the single loudest AI tell in short marketing copy, and on a site
# whose whole claim is that a human actually paid for this, sounding generated
# undercuts the argument. Plain first person, one contrast instead of three.
# No dashes anywhere, on purpose.
_thesis = ('<b>I pay for these APIs with my own wallet and publish what happened.</b> '
           'The volume this market gets quoted by is mostly wallets paying themselves, so I read '
           'the <a href="/organic">payments off the chain</a> myself. I check whether the answer '
           'that comes back is <a href="/categories">actually right</a>, against a source that '
           'cannot be the seller. And the <a href="/preflight">verdict an agent gates on</a> is '
           'backed by money that moved. Every weight and threshold behind that is published at '
           '<a href="/grading">how we grade</a>. ')
# The tail used to re-state the opening ("plus the APIs I buy and grade myself"
# after "I pay for these APIs with my own wallet"). It now adds the one fact the
# thesis does not carry: the scope of the sweep.
_heroline = (_thesis + "The sweep covers every USDC payment agents make on Base and Solana, "
             "every day.")

# The ledger is the reason the site exists, so it runs across the top rather than
# sitting behind a tab. Track is duplicated so the -50% loop is seamless.
# One item per service. A service graded twice shows both chips rather than
# appearing twice, which without a scope label would just read as a duplicate.
_tk_order, _tk_by = [], {}
for _p in FEED:
    _g = _p.get("grade")
    if not _g or _g.upper() == "UNGRADED":
        continue
    _n = (_p.get("api") or {}).get("name") or _p.get("title", "")
    if _n not in _tk_by:
        _tk_order.append(_n)
        _tk_by[_n] = {"href": _p["id"], "grades": []}
    _tk_by[_n]["grades"].append(_g)

_tk = []
for _n in _tk_order:
    _e = _tk_by[_n]
    _chips = "".join(f'<span class="tkg g{_g[0]}">{html.escape(_g)}</span>'
                      for _g in sorted(_e["grades"], key=grade_rank))
    _tk.append(
        f'<a class="tkitem" href="/p/{html.escape(_e["href"])}">'
        f'{_chips}<span class="tkn">{html.escape(_n)}</span></a>')
_ticker = ""
if _tk:
    _run = "".join(_tk)
    _ticker = (
        '<div class="ticker" aria-label="Ratings so far">'
        f'<div class="tkrail">{_run}{_run}</div></div>')

# The page should say what this market actually is before it says anything else.
_hero = ""
_why_totals = ""
_x402_promo = ""

# 12/3/26: the $1 check fee. Sellers are the side that shows up (17 submissions a week), so the
# homepage says how to pay in two steps, first thing under the masthead, instead of only behind
# the Submit link in the menu.
# Neil, same day: "put a box around it and make it much more apparent". A full boxed panel with
# the two steps and a copy button for the wallet, not a one-line strip.
# 12/16/26, Neil, looking at the page: "lots of content up top before you get to the reviews", "the sell on x402
# get checked one is super important but maybe we want to streamline this a little bit". Still a box, still
# first, but one row: the pitch and one button. The two steps, the wallet and the one-call route are one click
# down, inside the same box.
# 12/17/26: a function, so the copy of this box on /about can tag its one-call link (src=about). With no src
# it is the box as it always was, which is what the home page shows.
def _seller_callout(src=None):
    return (
    f'<section class="sellbox sellcallout" aria-label="Get your x402 service checked">'
    f'<div class="sellrow"><div class="selltext">'
    f'<p class="sellh"><span class="sellkicker">For sellers</span>Sell on x402? Get checked for ${_subm.FEE_USDC:g}.</p>'
    f'<p class="sellsub">I buy from your service with a real wallet and publish what happened. The fee pays for '
    f'the check, never for the grade.</p></div>'
    f'<div class="sellacts"><a class="sellbtn" href="/submit">Get checked &rarr;</a></div></div>'
    f'<details class="sellhow"><summary>How to pay: two steps, or one call from an agent</summary>'
    f'<ol class="sellsteps">'
    f'<li><b>Send {_subm.FEE_USDC:g} USDC on {_subm.FEE_NETWORK}</b> to '
    f'<code class="wallet">{_subm.PAY_TO}</code> '
    f'<button type="button" class="copybtn" data-copy="{_subm.PAY_TO}" '
    f'onclick="navigator.clipboard&amp;&amp;navigator.clipboard.writeText(this.dataset.copy);'
    f'this.textContent=\'Copied\'">Copy</button></li>'
    f'<li><b>Open a submission</b> and paste the transaction hash into the fee field.</li>'
    f'</ol>'
    # 12/10/26: the first fee arrived as a bare transfer from an agent wallet that never filed
    # anything. /x402/check takes the hostname and the dollar in the same call.
    f'<p class="sellsub">Running an agent? It can order and pay in one call: '
    f'<code>{html.escape(_subm.order_url(SITE, src=src))}</code> (x402, ${_subm.FEE_USDC:g} USDC on {_subm.FEE_NETWORK}).</p>'
    f'<p class="sellsub">Paid checks go first, and the aim is the same day. I only buy test calls that cost '
    f'${_subm.MAX_TEST_USDC:.2f} or less.</p>'
    f'<p class="sellcta"><a class="sellbtn ghost" href="{_subm.FORM}" rel="noopener">Open a submission &rarr;</a>'
    f'<a class="sellmore" href="/submit">How it works, and the queue</a></p>'
    f'</details>'
    f'</section>')


_SELLER_CALLOUT = _seller_callout()
if LB:
    _w1 = LB["windows"]["1d"]
    _top = _w1["rows"][0] if _w1["rows"] else None
    _paid = len([r for r in FEED if (r.get("verdict") or {}).get("call")])
    # Real agent usage of the MCP, shown ONLY once it exists. A "0 agents" counter
    # would undercut the whole pitch, so it stays hidden until real (non-tooling)
    # agents actually call, then it becomes live social proof.
    _agentstat = (f'<div class="heronum"><b>{AGENT_WEEK_HITS:,}</b><span>agent calls this week</span></div>'
                  if AGENT_WEEK_HITS > 0 else "")
    # Two real columns: the measured numbers with their own provenance stamp, then
    # the sentence. The stamp belongs to the numbers, so it lives inside their column.
    # Scope split, so the headline total is self-explaining and reconciles with the
    # Base-only /x402 dashboard. The reviewer saw this number (Base+Solana) next to
    # the dashboard number (Base only) and reasonably assumed one was wrong; the gap
    # is Solana, and stating it is what makes the figure trustworthy.
    _w1_base = sum((r.get("base_usdc") or 0) for r in _w1["rows"])
    _w1_sol = max(0.0, _w1["total_usdc"] - _w1_base)
    _why_totals = (
        '<details class="whytotals" id="why-totals"><summary>Why this differs from the x402 dashboard total</summary>'
        '<p>This headline counts USDC received at the <b>seller wallets we track</b>, on '
        f'<b>Base and Solana</b>, over the last complete UTC day. Of it, <b>${_w1_base:,.0f}</b> settled on '
        f'Base and <b>${_w1_sol:,.0f}</b> on Solana (Solana is mostly Bitrefill and Laso). The '
        '<a href="/x402">/x402 dashboard</a> sweeps <b>Base only</b>, so it shows roughly the Base portion; a '
        'rolling-24h window there also differs from a calendar day by a few percent. Every figure on this site '
        'carries its scope for exactly this reason.</p></details>')
    _hero = (
        '<div class="hero">'
        '<div class="herostats">'
        # Settled / payments / services now live in the x402 dashboard card above,
        # so the hero keeps only what is unique to the site's own work.
        '<div class="heronums">'
        f'<div class="heronum"><b>{_n_graded}</b><span>bought and graded</span></div>'
        f'{_agentstat}'
        '</div>'
        '</div>'
        f'<div class="heroline"><p>{_heroline} '
        '<a class="heromcp" href="/api#mcp">Free MCP server for your agent &rarr;</a> '
        '<a class="heromcp" href="/submit">Sell on x402? Get checked for $1 &rarr;</a></p></div>'
        '</div>')

    # The homepage's big front door to the live x402 dashboard. /x402 is one of the
    # most-visited pages, so this puts it right under the masthead as an unmissable,
    # clickable card instead of a nav link people have to hunt for.
    # 12/16/26: one strip, not a banner. Same three numbers, same link; the sentence about what the dashboard
    # is lives on the dashboard.
    _x402_promo = (
        f'<a class="x402promo slim" href="/x402" aria-label="Open the live x402 market dashboard">'
        f'<span class="x402p-eyebrow"><span class="livedot"></span>LIVE &middot; THE x402 MARKET</span>'
        f'<span class="x402p-fig"><b>${_w1["total_usdc"]:,.0f}</b> settled in the last 24 hours</span>'
        f'<span class="x402p-sub2"><b>{_w1["total_settlements"]:,}</b> payments &middot; '
        f'<b>{len(O):,}</b> services tracked</span>'
        f'<span class="x402p-cta">Open the dashboard &rarr;</span>'
        f'</a>'
        f'<p class="x402p-stamp">Tracked seller-wallet receipts &middot; Base + Solana &middot; '
        f'full UTC day {LB["last_day"]} &middot; <a href="#why-totals">why totals differ</a></p>')

# ---------------------------------------------------------------------------
# x402 dashboard: the market's own numbers, and how much of them look like demand
# ---------------------------------------------------------------------------
# Two surfaces off one dataset (data/market.json, built by market.py):
#
#   _x402strip   one compact line in the chrome of EVERY page. The site's problem
#                was never the writing, it was that reviews are episodic: you read
#                one and leave. A live number is the reason to come back, and it
#                has to sit where people actually land. 88% of arrivals carry no
#                referrer onto who-knows-what URL, so the strip is sitewide rather
#                than homepage-only, turning every indexed page into an entry point.
#
#   /x402        the full dashboard. One canonical, keyword-matched URL to rank
#                for, to point the share card at, and for other people to embed
#                and cite. A strip cannot do any of those; a page does all four.
#
# SCOPE, stated everywhere it appears: this is Base only. The site's hero counts
# Base AND Solana, so the two totals differ by design ($110,855 vs $35,123 on
# 8/21, the gap being Solana). Two unlabelled numbers that disagree read as a bug
# and destroy trust in both, so every x402 surface carries "on Base".
#
# Nothing renders unless a TRUSTED day exists. A day is trusted only when the
# sweep lost zero log ranges AND the file carries the fields the split needs.
# Showing a stale-but-labelled number is fine; showing an unmeasured one is not.

def _pct(v, dash="-"):
    return f"{100*v:.0f}%" if v is not None else dash


def _fmt_usd(v):
    if v is None:
        return "-"
    if v >= 1_000_000:
        return f"${v/1_000_000:,.1f}M"
    if v >= 1_000:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


def _mkt_trusted_series(limit=30):
    """Trusted days only, oldest first. Untrusted days are holes, not zeros:
    plotting a lossy day as a short bar would draw a fake decline."""
    if not MKT:
        return []
    return [d for d in MKT.get("series", []) if d.get("trusted")][-limit:]


def _x402_bars(days, w=760, h=120):
    """Stacked daily bars: organic on top of the rest, so the reader sees both
    the size of the market and how much of it is one wallet paying itself.

    Deliberately not a line chart. A line implies a continuous series, and this
    tape has real gaps (missed sweeps, refused partial days). Bars with spaces
    between them tell the truth about missing days."""
    if not days:
        return ""
    top = max(d["reported_usdc"] for d in days) or 1.0
    n = len(days)
    bw = max(6.0, min(28.0, (w - (n - 1) * 4) / max(n, 1)))
    gap = 4.0
    span = n * bw + (n - 1) * gap
    x0 = max(0.0, (w - span) / 2)
    out = []
    for i, d in enumerate(days):
        x = x0 + i * (bw + gap)
        rh = (d["reported_usdc"] / top) * (h - 18)
        oh = ((d.get("organic_usdc") or 0) / top) * (h - 18)
        y = h - 18 - rh
        share = d.get("organic_share")
        tip = (f'{d["date"]}: {_fmt_usd(d["reported_usdc"])} settled'
               + (f', {_fmt_usd(d["organic_usdc"])} organic'
                  f' ({100*share:.0f}%)' if share is not None else '')
               + f', {d["reported_txs"]:,} payments')
        out.append(
            f'<g><title>{html.escape(tip)}</title>'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{rh:.1f}" rx="1.5" '
            f'class="xb-rest"/>'
            f'<rect x="{x:.1f}" y="{h-18-oh:.1f}" width="{bw:.1f}" height="{oh:.1f}" rx="1.5" '
            f'class="xb-org"/></g>')
    first, last = days[0]["date"], days[-1]["date"]
    out.append(f'<text x="{x0:.1f}" y="{h-4}" class="xb-ax">{first}</text>')
    out.append(f'<text x="{x0+span:.1f}" y="{h-4}" class="xb-ax" text-anchor="end">{last}</text>')
    return (f'<svg class="xbars" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
            f'role="img" aria-label="Daily x402 settlement on Base, organic portion highlighted">'
            + "".join(out) + '</svg>')


def _x402_spark(days, w=120, h=26):
    """Tiny bars for the sitewide strip. Same shape as the big chart so the
    strip and the page cannot tell different stories."""
    if not days:
        return ""
    top = max(d["reported_usdc"] for d in days) or 1.0
    n = len(days)
    bw = max(1.5, (w - (n - 1) * 1.5) / max(n, 1))
    out = []
    for i, d in enumerate(days):
        x = i * (bw + 1.5)
        rh = max(1.0, (d["reported_usdc"] / top) * h)
        oh = ((d.get("organic_usdc") or 0) / top) * h
        out.append(f'<rect x="{x:.1f}" y="{h-rh:.1f}" width="{bw:.1f}" height="{rh:.1f}" class="xb-rest"/>')
        if oh > 0.4:
            out.append(f'<rect x="{x:.1f}" y="{h-oh:.1f}" width="{bw:.1f}" height="{oh:.1f}" class="xb-org"/>')
    return (f'<svg class="xspark" viewBox="0 0 {w} {h}" width="{w}" height="{h}" aria-hidden="true">'
            + "".join(out) + '</svg>')


_x402strip = ""
_MKT_DAY = (MKT or {}).get("latest_trusted_day")
if _MKT_DAY:
    _d = _MKT_DAY
    _share = _d.get("organic_share")
    _txshare = _d.get("organic_tx_share")
    _sharetxt = (f'<b>{_fmt_usd(_d["reported_usdc"])}</b> settled'
                 + (f' <span class="xs-pct">({100*_share:.0f}% organic)</span>'
                    if _share is not None else ''))
    _txtxt = (f'<b>{_d["reported_txs"]:,}</b> payments'
              + (f' <span class="xs-pct">({100*_txshare:.0f}% organic)</span>'
                 if _txshare is not None else ''))
    _stale = ""
    # The tape is swept once a day, so the newest trusted day is normally
    # yesterday. Say the date rather than implying "right now": a live-looking
    # number that is three days old is worse than an honestly dated one.
    _x402strip = (
        '<a class="x402strip" href="/x402">'
        '<span class="xs-tag">x402 on Base</span>'
        f'<span class="xs-n">{_sharetxt}</span>'
        f'<span class="xs-n">{_txtxt}</span>'
        f'{_x402_spark(_mkt_trusted_series(30))}'
        f'<span class="xs-date">{_d["date"]}</span>'
        '<span class="xs-go">dashboard &rarr;</span>'
        f'{_stale}</a>')


# The agent-facing surface still lives on the front page, but at the bottom now,
# after a human has seen the actual findings, rather than intimidating them with a
# shell command up top. The quiet hero link jumps down to it.
_mcpbar = (
    '<div class="mcpbar" id="mcp">'
    '<div class="mcptext"><b>Using an agent?</b> Query every grade, price and '
    'demand score as <b>MCP tools</b>, so it can check a service before it pays. '
    'Free, no key, nothing to install.</div>'
    '<code class="mcpcmd">claude mcp add --transport http whatagentsbuy https://whatagentsbuy.com/mcp</code>'
    f'<a class="mcplink" href="/api#mcp">The {MCP_TOOL_COUNT} tools, and the raw JSON</a>'
    '</div>')

compact_rows = []
for _p in FEED_HOME:
    _g = _p.get("grade")
    if _g and _g.upper() == "UNGRADED":
        _chip = '<span class="cg cg-u">&mdash;</span>'
    elif _g:
        _chip = f'<span class="cg g{_g[0]}">{html.escape(_g)}</span>'
    else:
        _chip = '<span class="cg cg-u"></span>'
    _v = _p.get("verdict") or {}
    _call = (f'<span class="cverdict v-{ {"Honest":"ok","Overcharged":"bad","No goods":"bad"}.get(_v.get("call"), "warn") }">'
             f'{html.escape(_v.get("call",""))}</span>') if _v.get("call") else ""
    _api = (_p.get("api") or {}).get("name", "")
    compact_rows.append(
        f'<a class="crow" data-kind="{_tab_kind(_p)}" href="/p/{html.escape(_p["id"])}">'
        f'{_chip}'
        f'<span class="ctitle">{html.escape(_p.get("title") or _p.get("text","")[:70])}</span>'
        f'<span class="capi">{html.escape(_api)}</span>'
        f'{_call}'
        f'<span class="cdate">{html.escape(_p["ts"].split(" ")[0])}</span>'
        '</a>')
compact_html = "".join(compact_rows)



# ---------------- ratings ledger ----------------
# Every GRADE belongs in the ratings table, not only the ones that completed a
# payment. Filtering on type=="payment" was silently hiding the F and the B-.
pays = [p for p in FEED if p.get("grade") and p["grade"].upper() != "UNGRADED"]
pays_sorted = sorted(pays, key=lambda p: (grade_rank(p.get("grade")), p.get("ts", "")))

# One grading system on the site. The leaderboard used to print probe scores in the
# same A-F letters as the buy grades, so x402.boats showed B there and D in the feed.
# A grade now means one thing: what happened when we paid.
BOUGHT_GRADE = {}
for _p in pays:
    _n = (_p.get("api") or {}).get("name")
    if not _n:
        continue
    BOUGHT_GRADE.setdefault(_n, []).append(_p["grade"])
for _n in BOUGHT_GRADE:
    BOUGHT_GRADE[_n] = sorted(BOUGHT_GRADE[_n], key=grade_rank)
CALL_CLS = {"Honest": "ok", "Overcharged": "bad", "No goods": "bad", "Partial": "warn"}
led_rows = []
for p in pays_sorted:
    v = p.get("verdict") or {}
    g = p.get("grade", "")
    letter = g[0] if g else "?"
    # api.name is the reliable source; the stats grid does not always carry an "Api" key,
    # and falling through to the headline printed a whole sentence in the Service column.
    svc = ((p.get("api") or {}).get("name")
           or next((s["v"] for s in (p.get("stats") or []) if s["k"].lower() == "api"), "")
           or p.get("title", ""))
    scope = p.get("graded", "")
    if v.get("call"):
        verdict = f'<span class="vtag v-{CALL_CLS.get(v["call"], "warn")}">{html.escape(v["call"])}</span>'
        goods = "yes" if v.get("delivered") else "no"
    elif p.get("free"):
        # Called and answered, just never billed. Not the same as never bought.
        verdict = '<span class="dim">free, no charge</span>'
        goods = "yes"
    else:
        verdict = '<span class="dim">not purchased</span>'
        goods = '<span class="dim">&mdash;</span>'
    led_rows.append(f'''<tr>
<td class="l-g"><span class="g g{letter}">{html.escape(g)}</span></td>
<td class="l-s"><a href="/p/{html.escape(p["id"])}">{html.escape(svc)}</a>
<span class="sub">{html.escape(p.get("endpoint") or p.get("title", ""))}</span>{svc_page(svc if is_host(svc) else "", "seller page", '<span class="sub">', '</span>')}</td>
<td class="l-sc">{html.escape(scope)}</td>
<td class="l-v">{verdict}</td>
<td class="num">{html.escape(v["quoted"]) if v.get("quoted") else "&mdash;"}</td>
<td class="num">{html.escape(v["charged"]) if v.get("charged") else "&mdash;"}</td>
<td class="num">{goods}</td>
<td class="num dim">{html.escape(p["ts"].split(" ")[0])}</td>
</tr>''')
_calls = [(p.get("verdict") or {}).get("call") for p in pays]
honest = _calls.count("Honest")
_failed = len([c for c in _calls if c and c != "Honest"])
_freeb = len([p for p in pays if not (p.get("verdict") or {}).get("call") and p.get("free")])
_nobuy = len([p for p in pays if not (p.get("verdict") or {}).get("call") and not p.get("free")])
_bits = [f'{len(pays)} rating{"s" if len(pays) != 1 else ""} across '
         f'{len({(p.get("api") or {}).get("name") for p in pays})} services']
if honest:
    _bits.append(f'{honest} paid and honest')
if _failed:
    _bits.append(f'{_failed} failed on delivery or price')
if _freeb:
    _bits.append(f'{_freeb} free to call')
if _nobuy:
    _bits.append(f'{_nobuy} graded without a purchase')
tally = " &middot; ".join(_bits)

# Structured data. Two things are being published here and search engines treat
# them differently: a measured Dataset, and a series of reviews with verdicts.
_ld_items = []
for _i, _p in enumerate(pays_sorted[:20], 1):
    _v = _p.get("verdict") or {}
    _svc = (_p.get("api") or {}).get("name") or _p.get("title", "")
    _item = {
        "@type": "Review",
        "position": _i,
        "url": f'{SITE}/p/{_p["id"]}',
        "name": _p.get("title", ""),
        "datePublished": _p["ts"].split(" ")[0],
        "author": PERSON,
        "itemReviewed": {"@type": "WebAPI", "name": _svc,
                         "description": _p.get("endpoint") or ""},
    }
    if _p.get("grade"):
        _item["reviewRating"] = {"@type": "Rating", "ratingValue": _p["grade"],
                                 "bestRating": "A+", "worstRating": "F"}
    if _v.get("call"):
        _item["reviewBody"] = f'{_v["call"]}. Quoted {_v.get("quoted")}, charged {_v.get("charged")}.'
    _ld_items.append(_item)

# 12/17/26: WebSite and Organization, so a search engine has the site's name and publisher as data and not only as
# a masthead. No SearchAction: the search box reads a JSON index in the page and has no URL a crawler could call.
_ld = {"@context": "https://schema.org", "@graph": [
    {"@type": "WebSite", "@id": f"{SITE}/#website", "url": f"{SITE}/", "name": "What Agents Buy",
     "alternateName": "whatagentsbuy.com", "inLanguage": "en",
     "description": ("Independent reviews of the x402 APIs that AI agents pay for: each one bought from with a "
                     "real wallet, graded A to F, with the receipt published."),
     "publisher": {"@id": f"{SITE}/#org"}},
    {"@type": "Organization", "@id": f"{SITE}/#org", "name": "What Agents Buy", "url": f"{SITE}/",
     "logo": f"{SITE}/apple-touch-icon.png", "founder": PERSON, "sameAs": [_subm.REPO]},
    {"@type": "Dataset",
     "name": "What Agents Buy — x402 settlement tape",
     "description": ("Daily USDC settlement on Base for x402 endpoints, swept directly from chain "
                     "logs and joined to the seller address each service asks buyers to pay."),
     "url": SITE,
     "creator": PERSON,
     "license": "https://creativecommons.org/licenses/by/4.0/",
     "isAccessibleForFree": True,
     "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                       "contentUrl": f"{SITE}/api/leaderboard.json"}],
     "measurementTechnique": "Base JSON-RPC USDC Transfer logs, swept per seller address",
     "temporalCoverage": (f'{LB["first_day"]}/{LB["last_day"]}' if LB else ""),
     "variableMeasured": ["USDC settled", "settlement count", "distinct paying wallets",
                          "average ticket", "share paid back out"]},
    {"@type": "ItemList", "name": "Endpoint ratings",
     "numberOfItems": len(_ld_items), "itemListElement": _ld_items},
]}
_jsonld = json.dumps(_ld, separators=(",", ":"))

# --- new endpoints, newest first ---------------------------------------------
_by_day = {}
for _r in NEWEST:
    _by_day.setdefault(_r["date"], []).append(_r)

_new_days = []
for _d in sorted(_by_day, reverse=True):
    _rows = sorted(_by_day[_d], key=lambda r: (not r["new_service"], -len(r["endpoints"])))
    _cards = []
    for _r in _rows:
        _eps = sorted(_r["endpoints"], key=lambda e: -(e.get("calls30d") or 0))
        _lines = []
        for _e in _eps[:6]:
            _txt = (_e.get("desc") or "").strip()
            _txt = (_txt[:118] + "...") if len(_txt) > 118 else (_txt or "No description published.")
            _c = f'<span class="epuse">{_e["calls30d"]:,}</span>' if _e.get("calls30d") else ""
            _lines.append(
                '<li><code>' + html.escape(_e["path"][:56]) + '</code>'
                '<span class="epdesc">' + html.escape(_txt) + '</span>' + _c + '</li>')
        _more = ('<li class="epmore">and ' + str(len(_eps) - 6) + ' more</li>') if len(_eps) > 6 else ""
        _badge = '<span class="nbadge">new service</span>' if _r["new_service"] else ""
        _n = len(_eps)
        # The service and what it sells is the scannable part. The per-endpoint
        # paths and parameters go behind a disclosure so the list stays readable.
        _svcdesc = (SERVICES.get(_r["host"], {}) or {}).get("desc") or ""
        if not _svcdesc and _eps:
            _svcdesc = (_eps[0].get("desc") or "")
        _svcdesc = _svcdesc[:180] + ("..." if len(_svcdesc) > 180 else "")
        _cards.append(
            '<article class="ncard">'
            '<div class="nhead"><span class="nsvc">' + html.escape(_r["service"]) + '</span>' + _badge +
            '<span class="ncount">' + str(_n) + ' paid endpoint' + ("s" if _n != 1 else "") + '</span></div>'
            '<div class="nhost">' + html.escape(_r["host"]) + '</div>'
            + ('<p class="ndesc">' + html.escape(_svcdesc) + '</p>' if _svcdesc else "")
            + '<details class="neps"><summary>Endpoints</summary>'
              '<ul class="eplist">' + "".join(_lines) + _more + '</ul></details>'
            '</article>')
    _new_days.append(f'<h3 class="nday">{html.escape(_d)}</h3>' + "".join(_cards))

newest_html = ("".join(_new_days) if _new_days
               else '<p class="note">Nothing recorded yet. Run whatsnew.py.</p>')
_tot_new = sum(len(r["endpoints"]) for r in NEWEST)
_tot_svc = sum(1 for r in NEWEST if r["new_service"])

# A missed run cannot be backfilled: sweep.py reads a rolling 24h window. Name any
# gap on the page instead of printing a range that implies unbroken coverage.
import datetime as _dt
_tape_have = sorted(
    f[len("settlements_"):-len(".json")]
    for f in os.listdir(os.path.join(HERE, "data", "history"))
    if f.startswith("settlements_") and "solana" not in f) if os.path.isdir(os.path.join(HERE, "data", "history")) else []
_tape_days = len(_tape_have)
_tape_gap_note = ""
if len(_tape_have) >= 2:
    _d0 = _dt.date.fromisoformat(_tape_have[0]); _d1 = _dt.date.fromisoformat(_tape_have[-1])
    _want = {(_d0 + _dt.timedelta(n)).isoformat() for n in range((_d1 - _d0).days + 1)}
    _missing = sorted(_want - set(_tape_have))
    if _missing:
        _tape_gap_note = (", with no sweep on " + ", ".join(_missing) +
                          " (a missed day cannot be recovered, the sweep reads a rolling 24 hours)")

# --- revenue leaderboard ------------------------------------------------------
# Money is counted by payment address. When more than one hostname advertises an
# address, the row is named after one of them but the dollars are everything paid
# there. The chip used to say only "shared wallet"; it now says how many hosts and
# how many different names, and lists them, so a reader can tell one site under two
# hostnames from several sites pooled behind one wallet. It states which hostnames
# advertise the address and nothing about who owns them.
def _shared_others(r):
    """'a.com, b.com and 3 more' for the other hosts advertising this row's address."""
    others = r.get("shared_hosts") or []
    more = (r.get("shared_host_count") or 0) - 1 - len(others)
    return ", ".join(html.escape(h) for h in others) + (f" and {more} more" if more > 0 else "")


def _shared_chip(r):
    if not r.get("shared_wallet"):
        return ""
    n, k = r.get("shared_host_count"), r.get("shared_names") or 1
    if not n:      # a leaderboard.json written before the counts existed
        return ' <span class="lbshare" title="several listings share this wallet">shared wallet</span>'
    label = f"shared by {n} hosts" + (f", {k} names" if k > 1 else "")
    title = (f"This payment address is also advertised by {_shared_others(r)}. "
             "The dollars are the total for the address.")
    return f' <span class="lbshare" title="{title}">{label}</span>'


def _shared_sentence(r):
    """For a service page. Lowercase on purpose: the caller joins and capitalizes the line."""
    n, k = r.get("shared_host_count"), r.get("shared_names") or 1
    if not n:
        return ('<b>shares a payment wallet with other listings</b>, so brands that look '
                'independent may be one operator')
    return (f'<b>its payment address is also advertised by {n - 1} other host{"s" if n - 1 != 1 else ""}</b> '
            f'({_shared_others(r)}; {k} site name{"s" if k != 1 else ""} in all), so the dollars here are the '
            'total paid to that address and cannot be split between them')


def _lb_table(win):
    rows = win["rows"]
    if not rows:
        return '<p class="note">No settlement recorded in this window.</p>'
    out = []
    for i, r in enumerate(rows[:40], 1):
        # Only grades earned by paying appear here. A probe score is a different
        # measurement and printing it in the same letters made the site contradict itself.
        _bg = BOUGHT_GRADE.get(r["host"]) or []
        grade = ("".join(f'<span class="g g{g[0]}">{html.escape(g)}</span>' for g in _bg)
                 if _bg else '<span class="lbdash">&mdash;</span>')
        shared = _shared_chip(r)
        tick =f'${r["avg_ticket"]:,.4f}' if r.get("avg_ticket") else "&mdash;"
        # the shape of the money in one word, with the concentration behind it
        _d = r.get("demand")
        _t1 = r.get("top_payer_share")
        _dt = f' title="top buyer holds {_t1*100:.0f}% of the dollars"' if _t1 is not None else ""
        _sf = r.get("seller_funded")
        if _sf:
            _dt = (f' title="on {html.escape(_sf["day"])}, {_sf["share"]*100:.0f}% of its dollars came from '
                   f'wallets it sent USDC to before they first paid it"')
        dem = (f'<span class="dem d-{_d.replace(chr(32), chr(45))}"{_dt}>{html.escape(_d)}</span>'
               if _d else '<span class="dim">&mdash;</span>')
        # Organic Demand Score: one number for the shape of the demand, with the
        # three components in the tooltip so it can always be taken apart.
        _os, _op = r.get("organic_score"), (r.get("organic_parts") or {})
        if _os is None:
            ods = '<span class="dim">&mdash;</span>'
        else:
            _oc = "ods-hi" if _os >= 70 else ("ods-mid" if _os >= 40 else "ods-lo")
            _ot = (f'breadth {_op.get("breadth")}/40 &middot; spread {_op.get("dispersion")}/40 '
                   f'&middot; repeat {_op.get("repeat")}/20 &middot; '
                   f'{r.get("organic_confidence") or "?"} confidence')
            ods = f'<span class="ods {_oc}" title="{_ot}">{_os}</span>'
        # A Solana-only row has no Base address, so there is no Basescan wallet to
        # link and r["address"] is None. Guard both the label and the link.
        _addr = r.get("address")
        _wallet = (f' &middot; <a href="https://basescan.org/address/{html.escape(_addr)}">wallet</a>'
                   if _addr else '')
        _label = r["host"] or (_addr[:14] if _addr else r["service"])
        out.append(
            '<tr>'
            f'<td class="lbrank">{i}</td>'
            f'<td class="lbg">{grade}</td>'
            f'<td class="lbsvc">{svc_name(r.get("host"), r["service"])}'
            f'<span class="sub">{html.escape(_label)}{shared}{_wallet}</span>'
            f'<span class="lbdesc">{html.escape((SERVICES.get(r.get("host"), {}) or {}).get("desc") or "")}</span></td>'
            f'<td class="num lbrev">${r["usdc"]:,.2f}</td>'
            f'<td class="num">{r["payers"]}</td>'
            f'<td class="num">{r.get("repeat_payers", 0)}</td>'
            f'<td class="num">{dem}</td>'
            f'<td class="num">{ods}</td>'
            '</tr>')
    return ('<div class="scroll"><table class="tbl lbtbl"><thead><tr>'
            '<th></th><th>Grade</th><th>Service</th><th>Received</th>'
            '<th>Buyers</th><th>Repeat</th><th>Demand</th>'
            '<th title="Organic Demand Score, 0 to 100">Organic</th>'
            '</tr></thead><tbody>' + "".join(out) + '</tbody></table></div>')


if LB:
    _panels, _btns = [], []
    for _lab, _title in (("1d", "24 hours"), ("7d", "7 days"), ("30d", "30 days")):
        _w = LB["windows"][_lab]
        _sel = "true" if _lab == "1d" else "false"
        _btns.append(f'<button class="chip" data-w="{_lab}" aria-pressed="{_sel}">{_title}</button>')
        if _w["complete"]:
            _note = (f'<p class="note">${_w["total_usdc"]:,.2f} settled across '
                     f'{_w["total_settlements"]:,} payments in the last {_title}.</p>')
        else:
            _note = (f'<p class="note lbfill">{_w["days_have"]} of {_w["days_wanted"]} days collected. '
                     f'This window is still filling, so it currently shows '
                     f'{_w["days_have"]} day{"s" if _w["days_have"] != 1 else ""} of data '
                     f'(${_w["total_usdc"]:,.2f} across {_w["total_settlements"]:,} payments), not a full {_title}.</p>')
        _panels.append(f'<div class="lbpanel" data-w="{_lab}"{"" if _lab == "1d" else " hidden"}>'
                       + _note + _lb_table(_w) + '</div>')
    leaderboard_html = ('<p class="note"><b>This ranks money, not quality.</b> Services are ordered by USDC '
                        'actually received, so appearing at the top says a service is busy, not that it is good. '
                        'Grades come from buying, and a dash simply means we have not bought from that one yet. '
                        'A name that is a link goes to that seller&rsquo;s own page here, with its check, its grade '
                        'and the receipts. Every seller with a page is listed at <a href="/sellers">x402 sellers</a>.</p>'
                        '<p class="note dim"><b>Shared by N hosts</b> means more than one hostname advertises that '
                        'payment address. Money is counted by address, so the row is the total for all of them and '
                        'cannot be split. Often it is one site under two hostnames. Sometimes it is several sites '
                        'behind one wallet or one settlement provider. Hover the label for the list.</p>'
                        '<p class="note dim"><b>Demand</b> is the shape of the money, not its size. '
                        '<span class="dem d-broad">broad</span> means 20 or more buyers with no single one above '
                        '35% of the dollars. <span class="dem d-one-wallet">one wallet</span> means a single wallet '
                        'holds 90% or more. <span class="dem d-thin">thin</span> means five buyers or fewer. '
                        '<span class="dem d-seller-funded">seller-funded</span> means that on a day I measured, most '
                        'of its dollars came from wallets the seller itself had sent USDC to before they first paid '
                        'it; its Organic Demand Score is 0. That one is a chain fact, read in block order. '
                        'Hover a label for the top buyer&rsquo;s exact share. This is a flag, not an accusation: one '
                        'large genuine customer looks identical to a wallet paying itself, and this measurement '
                        'cannot tell them apart. These are counts of <b>wallets</b>, not of people or companies: '
                        'one wallet may be one customer, a fleet, or a seller paying itself.</p>'
                        '<p class="note dim"><b>Organic Demand Score</b> is that shape as one number from 0 to 100, '
                        'built from three things and nothing else: <b>breadth</b>, how many distinct wallets paid, '
                        'up to 40 points on a log scale that tops out at 100 wallets; <b>spread</b>, how evenly the '
                        'dollars fell across them, up to 40 points from the Herfindahl index; and <b>repeat</b>, what '
                        'share of buyers came back, up to 20 points, topping out at 30%. Hover any score to see the '
                        'three parts and how much data stands behind it. '
                        'Revenue is deliberately excluded, because a large number is not evidence that anyone wanted '
                        'the product. So is outflow, because money leaving a wallet is as often cost of goods or a '
                        'treasury sweep as it is recycling, and nothing on chain tells them apart. '
                        '<b>A high score is not a clean bill of health.</b> These are the exact quantities a wash '
                        'trader would optimise, so read it next to <b>Demand</b>, never on its own: a perfect score '
                        'built on a single wallet is a loop, not a market.</p>'
                        + '<div class="ctrl">' + "".join(_btns) + '</div>' + "".join(_panels)
                        + f'<p class="note dim">Revenue is USDC that actually landed on Base and Solana at the address each '
                          f'service asks buyers to pay, swept daily. Tape covers {_tape_days} day'
                          f'{"s" if _tape_days != 1 else ""} between {LB["first_day"]} and {LB["last_day"]}'
                          f'{_tape_gap_note}. '
                          f'Every grade shown anywhere on this site was earned by paying the service and recording '
                          f'what happened; nothing here is scored by an automated probe.</p>')
else:
    leaderboard_html = '<p class="note">No leaderboard data yet. Run leaderboard.py.</p>'


# ---------------------------------------------------------------------------
# /organic : the wash-adjusted leaderboard. Every public ranking in this market
# (x402scan, Coinbase's Bazaar, Agent402) orders services by raw settled volume,
# which is precisely the number a wash trader inflates. This ranks the same
# services by Organic Demand Score, sets the volume rank beside it, and names the
# gap. It reuses the exact score already shown on /leaderboard; nothing new is
# measured here, it is only re-sorted so the reshuffle is the point.
# ---------------------------------------------------------------------------
def _fails_organic(r):
    """The union of the two EXISTING, trusted demand-shape flags: a low Organic
    Demand Score (few wallets, uneven, little repeat) OR one wallet supplying 90%+
    of the dollars (the same concentration test market.py splits on, so the two
    surfaces agree). The retired payout ratio is NOT part of this: it conflated a
    recycler with an operational treasury and a reseller, and Neil rightly did not
    trust it. Concentration is the honest wash-suspicion signal, already caveated
    site-wide as a flag and not an accusation."""
    ods = r.get("organic_score")
    return ((ods is not None and ods < _lbm.ODS_FLAG_BELOW)
            or r.get("demand") in ("one wallet", "seller-funded"))


def _organic_view(w):
    rows = list(w["rows"])
    by_vol = sorted(rows, key=lambda r: -(r.get("usdc") or 0))
    vrank = {id(r): i + 1 for i, r in enumerate(by_vol)}
    scored = [r for r in rows if r.get("organic_score") is not None]
    by_org = sorted(scored, key=lambda r: (-(r["organic_score"]), -(r.get("usdc") or 0)))

    # "Fails the organic test": a low Organic Demand Score OR one-wallet
    # concentration. A flag on the shape of the demand, not a verdict, but as a
    # share of the money it is the headline this page exists to state. See
    # _fails_organic: outflow/payout is deliberately not part of it.
    # D4: the organic test is MEASURED ON BASE (concentration and repeat are
    # not swept on Solana), so the wash share is computed on Base-measured
    # dollars only. Applying a Base-only judgment to a seller's combined
    # cross-chain total once swept $2,925.64 of unmeasured Solana inflow into
    # the wash number.
    def _base_usd(r):
        b = r.get("base_usdc")
        return b if b is not None else (r.get("usdc") or 0)
    total = sum(_base_usd(r) for r in rows) or 1.0
    wash_usdc = sum(_base_usd(r) for r in rows if _fails_organic(r))
    wash_pct = 100 * wash_usdc / total

    _hc = collections.Counter(x.get("host") for x in by_org)
    trs = []
    for i, r in enumerate(by_org, 1):
        _os = r["organic_score"]
        _oc = "ods-hi" if _os >= 70 else ("ods-mid" if _os >= 40 else "ods-lo")
        _op = r.get("organic_parts") or {}
        _ot = (f'breadth {_op.get("breadth")}/40 &middot; spread {_op.get("dispersion")}/40 '
               f'&middot; repeat {_op.get("repeat")}/20 &middot; {r.get("organic_confidence") or "?"} confidence')
        vr = vrank[id(r)]
        drop = i - vr   # >0: ranks better by money than by demand, i.e. volume flatters it
        if drop >= 5:
            verdict = f'<span class="dem d-one-wallet" title="ranks #{vr} by money but #{i} by real demand">inflated &#9650;{drop}</span>'
        elif drop <= -5:
            verdict = f'<span class="dem d-broad" title="ranks #{vr} by money but #{i} by real demand">underrated &#9660;{-drop}</span>'
        else:
            verdict = '<span class="dim">&mdash;</span>'
        _label = r.get("host") or r["service"]
        if _hc[r.get("host")] > 1 and r.get("address"):
            _label += f' &middot; wallet {r["address"][:8]}&hellip; (scored per wallet)'
        trs.append(
            '<tr>'
            f'<td class="lbrank">{i}</td>'
            f'<td class="lbsvc">{svc_name(r.get("host"), r["service"])}'
            f'<span class="sub">{html.escape(_label)}</span></td>'
            f'<td class="num"><span class="ods {_oc}" title="{_ot}">{_os}</span></td>'
            f'<td class="num">{r.get("payers", 0)}</td>'
            f'<td class="num">{r.get("repeat_payers", 0)}</td>'
            f'<td class="num lbrev">${r.get("usdc", 0):,.0f}<span class="sub">#{vr} by money</span></td>'
            f'<td class="num">{verdict}</td>'
            '</tr>')
    table = ('<div class="scroll"><table class="tbl lbtbl"><thead><tr>'
             '<th title="Rank by Organic Demand Score">#</th><th>Service</th>'
             '<th title="Organic Demand Score, 0 to 100">Organic</th><th>Buyers</th>'
             '<th>Repeat</th><th>Reported</th><th>vs. money rank</th>'
             '</tr></thead><tbody>' + "".join(trs) + '</tbody></table></div>')
    return table, wash_pct, wash_usdc, total, by_vol, vrank


if LB:
    _ow = LB["windows"]["7d"]
    _otable, _wash_pct, _wash_usdc, _ototal, _oby_vol, _ovrank = _organic_view(_ow)
    # The most inflated: biggest by money that fail the organic test. Named, because
    # naming them is the whole point of an independent measurement.
    _infl = [r for r in _oby_vol[:15] if _fails_organic(r)][:5]
    _infl_items = []
    for r in _infl:
        _mrank = _ovrank[id(r)]
        _npay = r.get("payers", 0)
        if r.get("demand") == "seller-funded" and r.get("seller_funded"):
            _read = (f'{r["seller_funded"]["share"] * 100:.0f}% of its dollars on {r["seller_funded"]["day"]} '
                     f'came from wallets it had sent USDC to first')
        elif r.get("demand") == "one wallet":
            _tp = r.get("top_payer_share")
            _share = f'{_tp * 100:.0f}%' if _tp is not None else '90%+'
            _read = f'one wallet supplied {_share} of the dollars'
        else:
            _read = f'organic {r.get("organic_score")}/100 on {_npay} buyer{"s" if _npay != 1 else ""}'
        _infl_items.append(
            f'<li><b>{html.escape(r["service"])}</b> &mdash; #{_mrank} by money '
            f'(${r.get("usdc", 0):,.0f}), but {_read}</li>')
    _infl_html = "".join(_infl_items)
    organic_html = (
        '<p class="note"><b>Reported volume is the one number a wash trader can fake.</b> '
        'Every other x402 leaderboard, x402scan and Coinbase&rsquo;s Bazaar included, ranks services by '
        'raw settled USDC. One wallet paying itself a thousand times outranks a thousand real buyers. '
        'This page ranks the same services by <b>Organic Demand Score</b> instead, the shape of the money '
        'rather than its size, and puts the money rank next to it so the reshuffle is visible.</p>'
        f'<p class="hero-stat"><b>{_wash_pct:.0f}%</b> of the last 7 days of Base-measured x402 volume '
        f'(${_wash_usdc:,.0f} of ${_ototal:,.0f}) comes from services that score below 40 on organic '
        f'demand, or where a single wallet supplied 90% or more of the dollars. '
        f'<a href="/grading">How the score is built</a>.</p>'
        + (f'<div class="callout"><p><b>Biggest by money, thinnest by demand</b></p><ul class="tight">{_infl_html}</ul></div>' if _infl_html else '')
        + _otable
        + '<p class="note dim"><b>Organic Demand Score</b> (0 to 100) is built from three things and nothing '
          'else: <b>breadth</b> (how many distinct wallets paid, up to 40), <b>spread</b> (how evenly the '
          'dollars fell across them, up to 40), and <b>repeat</b> (what share of buyers came back, up to 20). '
          'Revenue is excluded on purpose, because size is not demand. <b>A high score is not a clean bill of '
          'health</b>, and a low one is a flag rather than an accusation: one large genuine customer looks '
          'identical to a wallet paying itself, and nothing on chain separates them. Read it beside the '
          '<b>Buyers</b> and <b>Repeat</b> counts, never alone. Same score, same tape as the '
          '<a href="/leaderboard">money leaderboard</a>, only re-sorted. '
          f'Scores use the last {len(_ow.get("dates") or [])} swept days, '
          f'{(_ow.get("dates") or [LB["first_day"]])[0]} to {LB["last_day"]}; the full tape runs '
          f'{LB["first_day"]} to {LB["last_day"]}. Revenue folds in Solana; every demand-shape figure '
          f'(buyers, repeat, concentration, the score) is measured on Base only. '
          'The wash-adjusted ranking is also an <a href="/api/organic.json">MCP tool and JSON feed</a>.</p>')
else:
    organic_html = '<p class="note">No leaderboard data yet. Run leaderboard.py.</p>'

# One row per service, carrying every grade it holds. Listing each grade on its
# own row needed a scope label to explain the repeat, and the labels read as noise.
_rail_order, _rail_by = [], {}
for _p in FEED:
    if not _p.get("grade"):
        continue
    _nm = (_p.get("api") or {}).get("name") or _p.get("title", "")
    if _nm not in _rail_by:
        _rail_order.append(_nm)
        _rail_by[_nm] = {"href": _p["id"], "grades": [], "day": "", "gold": False}
    if "paid-check" in (_p.get("tags") or []):
        _rail_by[_nm]["gold"] = True          # someone paid for this check: the row is boxed in gold
    _rail_by[_nm]["grades"].append(_p["grade"])
    # the day of the newest grade this service holds; the row links to that post
    _day = str(_p.get("ts") or "")[:10]
    if _day > _rail_by[_nm]["day"]:
        _rail_by[_nm]["day"], _rail_by[_nm]["href"] = _day, _p["id"]

# Newest first, each row dated (Neil, 12/17/26: "most recent to oldest and date / timestamps").
_rail_order.sort(key=lambda n: _rail_by[n]["day"], reverse=True)


def _rail_day(d):
    try:
        x = datetime.date.fromisoformat(d)
        return f"{x.strftime('%b')} {x.day}"
    except Exception:
        return ""


_rail_items = []
for _nm in _rail_order:
    _e = _rail_by[_nm]
    _chips = "".join(
        f'<span class="rg {"cg-u" if _g.upper() == "UNGRADED" else f"g{_g[0]}"}">'
        f'{"&mdash;" if _g.upper() == "UNGRADED" else html.escape(_g)}</span>'
        for _g in sorted(_e["grades"], key=grade_rank))
    _rail_items.append(
        f'<a class="railrow{" railgold" if _e["gold"] else ""}" href="/p/{html.escape(_e["href"])}"'
        + (' title="Commissioned check: someone paid for it. Gold says nothing about how it went."' if _e["gold"] else "") + '>'
        f'<span class="rgs">{_chips}</span><span class="rn">{html.escape(_nm)}</span>'
        f'<span class="rd" title="{html.escape(_e["day"])}">{_rail_day(_e["day"])}</span></a>')
rail_ledger = "".join(_rail_items) or '<p class="railempty">nothing graded yet</p>'

rail_notes = "".join(
    f'''<a class="railrow" href="/notes/{html.escape(n["id"])}"><span class="rn">{html.escape(n["trap"])}</span></a>'''
    for n in NOTES[:6])

notes_html = "".join(
    f'''<article class="fnote" id="note-{html.escape(n["id"])}">
<h3><a href="/notes/{html.escape(n["id"])}" style="color:inherit;text-decoration:none">{html.escape(n["trap"])}</a></h3>
<p class="fbite">{html.escape(n["bite"])}</p>
<p class="fdo"><b>What to do:</b> {html.escape(n["do"])}</p>
<p class="fev">{html.escape(n["evidence"])}</p>
</article>''' for n in NOTES)

ledger_html = (f'<p class="note">{tally}. Where money changed hands the charge is checkable on Base; '
               'nothing is graded that was not called. Click a service for the receipt.</p>'
               '<div class="scroll"><table class="tbl"><thead><tr><th>Grade</th><th>Service</th>'
               '<th>Graded on</th><th>Verdict</th><th>Quoted</th><th>Charged</th><th>Goods</th>'
               '<th>Date</th></tr></thead>'
               f'<tbody>{"".join(led_rows)}</tbody></table></div>') if pays else '<p class="note">No payments logged yet.</p>'

# ---------------- rss ----------------
def rss():
    items = []
    # RSS carries the most recent RSS_ITEMS posts. The cap is real, so
    # audit_coverage() checks the same slice rather than the whole feed; before
    # this was named, crossing thirty posts silently dropped the oldest out of
    # the feed and the audit caught it on the next build.
    for p in FEED[:RSS_ITEMS]:
        try:
            import datetime as _dt
            pub = email.utils.format_datetime(_dt.datetime.fromisoformat(p["ts_utc"]))
        except Exception:
            pub = email.utils.formatdate()
        # The headline, not the first sentence of the lede. This used to fall
        # through to `body.split(". ")[0][:90]` for anything that was not a
        # numbered payment, so every study arrived in a reader as a truncated
        # fragment of its own opening paragraph.
        title = p.get("title") or (p.get("lede", "") or "").split(". ")[0][:90]
        if p.get("type") == "payment" and p.get("n"):
            title = f'Payment #{p["n"]:02d}: {title}'
        # The permalink, not a homepage anchor. The front page carries summaries
        # now, so an anchor sends a subscriber somewhere the full text is not.
        url = f"{SITE}/p/{p['id']}"
        summary = p.get("lede") or (p.get("text") or "").split("\n\n")[0]
        items.append(f"""<item>
<title>{html.escape(title)}</title>
<link>{url}</link>
<guid isPermaLink="true">{url}</guid>
<pubDate>{pub}</pubDate>
<description>{html.escape(summary)}</description>
</item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>What Agents Buy — the agent economy, measured</title>
<link>{SITE}</link>
<description>Live notes on the agent economy, measured on-chain. Original settlement data, entity mapping, and reads on the market as it forms.</description>
{''.join(items)}
</channel></rss>"""


# <meta charset> must come first and inside the first 1024 bytes. Without it the
# browser guesses a legacy encoding and every UTF-8 character on the page renders
# as mojibake — the em-dash below included. (Found 2026-08-05: the stat card's
# ellipses were showing as "â€¦".)
CSS = f'''
/* Light by default, on purpose. This reads as a publication rather than a tool,
   and it no longer flips to dark just because the reader's OS is set that way.
   Dark remains available, but only when explicitly chosen.
   Cool greys rather than warm beige; chip colours are deepened so white text on
   them actually passes contrast, which the brighter originals did not. */
:root{{color-scheme:light;--bg:#fbfbfc;--card:#ffffff;--ink:#15171a;--ink2:#5c6470;--line:#e7e9ed;
--good:#15803d;--warn:#b45309;--ser:#c2410c;--crit:#b42318;--accent:#1d5fd0;}}
:root[data-theme=dark]{{color-scheme:dark;--bg:#0d0d0d;--card:#1a1a19;--ink:#fff;--ink2:#c3c2b7;--line:#2e2e2c;
--good:#22a94e;--warn:#fab219;--ser:#ec835a;--crit:#e05252;--accent:#5c9dff;}}
*{{box-sizing:border-box}}
/* 12/17/26: pages now start with a doctype, which moves browsers from quirks mode to standards mode. In quirks
   mode a table does not take its text size, line height, weight or alignment from the page around it, and every
   table here was laid out that way. This line keeps tables exactly as they were. Rules on .tbl and the rest
   come later and still win. */
table{{font-size:medium;line-height:normal;font-weight:400;font-style:normal;font-variant:normal;white-space:normal;text-align:start;color:var(--ink)}}
html,body{{max-width:100%;overflow-x:hidden}}
pre,code,table,img{{max-width:100%}}
.post,.ask,.method,.find{{min-width:0}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1240px;margin:0 auto;padding:24px 20px 60px}}
header{{margin-bottom:10px}}
/* 12/17/26: the site name is not a heading any more. It was the only h1 on 919 of 920 pages, so every page told
   a search engine it was about the same three words. It is .brand now (an h1 on the home page only, where the
   name is the headline) and each page's own headline is its h1. A plain h1 is sized the way a plain h2 is, so a
   headline that changed tag did not change size. .pageh1 is the headline of a page that had none. */
.brand{{display:block;font-size:27px;font-weight:700;line-height:1;margin:0 0 5px;letter-spacing:-.025em}}
.brand .dot{{color:var(--accent)}}
h1{{font-size:1.5em;margin:.83em 0}}
.pageh1{{font-size:27px;line-height:1.2;letter-spacing:-.02em;margin:0 0 12px}}
.subline b{{color:var(--ink);font-weight:640}}
/* Masthead: prose keeps its readable measure on the left, and the right column
   carries the standing facts, so the header spans the page instead of hugging
   the left edge while everything below it runs full width. */
.masthead{{padding-bottom:14px;border-bottom:1px solid var(--line)}}
.masthead .brand{{margin:0 0 7px}}
.masthead .brand a{{color:inherit;text-decoration:none}}
.tagline{{font-size:15px;color:var(--ink2);margin:0 0 9px;max-width:660px;line-height:1.55}}
.mh-by{{font-size:12.5px;color:var(--ink2);margin:0}}
.mh-by a{{color:var(--accent);text-decoration:none;font-weight:600}}
.mh-by a:hover{{text-decoration:underline}}
.mh-by .sep{{opacity:.4;padding:0 8px}}
.searchbar{{position:relative;margin:20px 0 8px}}
#q{{width:100%;padding:14px 16px 14px 48px;border:2px solid #4361d0;border-radius:12px;
background:var(--card) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%235b6bb5' stroke-width='2.2' stroke-linecap='round'%3E%3Ccircle cx='11' cy='11' r='7'/%3E%3Cline x1='21' y1='21' x2='16.5' y2='16.5'/%3E%3C/svg%3E") no-repeat 17px center;
background-size:19px;color:var(--ink);font-size:16px;box-shadow:0 1px 3px rgba(41,82,204,.10);
transition:border-color .18s ease, box-shadow .22s ease, transform .18s ease, background-color .18s ease}}
#q::placeholder{{color:var(--ink2);opacity:.85}}
#q:hover{{box-shadow:0 2px 10px rgba(41,82,204,.16)}}
#q:focus{{outline:none;border-color:#2952cc;box-shadow:0 0 0 4px rgba(41,82,204,.15)}}
.searchbar.searching #q{{border-color:#2952cc;transform:translateY(-1px);
box-shadow:0 0 0 4px rgba(41,82,204,.16), 0 10px 26px rgba(41,82,204,.16);
background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='18' height='18' viewBox='0 0 24 24' fill='none' stroke='%232952cc' stroke-width='2.4' stroke-linecap='round'%3E%3Ccircle cx='11' cy='11' r='7'/%3E%3Cline x1='21' y1='21' x2='16.5' y2='16.5'/%3E%3C/svg%3E")}}
.qresults{{position:absolute;top:calc(100% + 6px);left:0;right:0;z-index:40;background:var(--card);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 34px rgba(41,82,204,.13),0 2px 8px rgba(0,0,0,.06);max-height:64vh;overflow-y:auto;animation:qpop .17s cubic-bezier(.2,.7,.3,1)}}
@keyframes qpop{{from{{opacity:0;transform:translateY(-7px)}}to{{opacity:1;transform:translateY(0)}}}}
.qrow{{display:flex;align-items:center;gap:11px;padding:10px 14px;cursor:pointer;border-bottom:1px solid var(--line);text-decoration:none;color:inherit;transition:background .12s ease}}
.qrow:last-child{{border-bottom:none}}
.qrow:hover,.qrow.sel{{background:rgba(41,82,204,.06)}}
.qmain{{flex:1 1 auto;min-width:0;display:flex;gap:9px;align-items:baseline}}
.qname{{flex:0 0 auto;font-weight:650;font-size:14px;max-width:60%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.qsub{{flex:1 1 auto;min-width:0;font-size:12.5px;color:var(--ink2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.qbadge{{flex:0 0 auto;font-size:10px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;padding:3px 7px;border-radius:5px}}
.qb-graded{{background:#e7f6ec;color:#15803d}}
.qb-measured{{background:#e8eefb;color:#2952cc}}
.qb-listed{{background:#ededed;color:#666}}
.qb-post{{background:#f3ecfb;color:#7a3ecc}}
.qb-note{{background:#f7f0e6;color:#9a6a1a}}
.qmeta{{flex:0 0 auto;font-size:11.5px;color:var(--ink2);font-variant-numeric:tabular-nums;white-space:nowrap}}
.qempty{{padding:14px;color:var(--ink2);font-size:13px}}
.qmore{{padding:8px 14px;font-size:12px;font-weight:600;color:var(--accent);border-top:1px solid var(--line);background:rgba(41,82,204,.04)}}
.qhint{{padding:8px 13px;font-size:11px;color:var(--ink2);border-top:1px solid var(--line);background:var(--bg)}}
.guide{{max-width:720px}}
.guide h1,.guide h2{{margin:0 0 10px;font-size:27px;letter-spacing:-.02em}}
.guide h3{{margin:26px 0 8px;font-size:17px;letter-spacing:-.01em}}
.guide p,.guide li{{font-size:15px;line-height:1.62;color:var(--ink2)}}
.guide b{{color:var(--ink)}}
.glede{{font-size:16px!important;color:var(--ink)!important}}
.gsteps,.gtraps{{margin:0;padding-left:20px}}
.gsteps li,.gtraps li{{margin:0 0 9px}}
.guide code{{background:var(--card);border:1px solid var(--line);border-radius:4px;padding:1px 5px;
font-size:13px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.gclose{{margin-top:28px;padding-top:16px;border-top:1px solid var(--line)}}
.ckh{{margin:26px 0 8px;font-size:11.5px;text-transform:uppercase;letter-spacing:.08em;color:var(--ink2)}}
.cklist{{list-style:none;margin:0;padding:0}}
.cklist li{{display:flex;gap:12px;align-items:baseline;padding:9px 0;border-top:1px solid var(--line)}}
.cknum{{flex:0 0 22px;font-size:12px;font-weight:700;color:var(--ink2);font-variant-numeric:tabular-nums}}
.cktext{{flex:1;font-size:15px;line-height:1.5;color:var(--ink)}}
.cktext a{{font-size:12.5px;text-transform:uppercase;letter-spacing:.05em;text-decoration:none;white-space:nowrap}}
.related{{margin:26px 0 0;padding:16px 18px;border:1px solid var(--line);border-radius:8px;background:var(--card);max-width:860px}}
.related h3{{margin:0 0 9px;font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2)}}
.related ul{{margin:0;padding-left:18px}}
.related li{{margin:0 0 6px;font-size:14px;line-height:1.45}}
.related p{{margin:12px 0 0;font-size:13px;color:var(--ink2)}}
.svcpage{{max-width:820px}}
.svchead{{display:flex;gap:16px;align-items:flex-start;margin:0 0 16px}}
.svcgrades{{display:flex;gap:5px;flex:0 0 auto;padding-top:4px}}
.svchead h1,.svchead h2{{margin:0;font-size:26px;letter-spacing:-.02em;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.svcdesc{{margin:5px 0 0;font-size:14.5px;color:var(--ink2);line-height:1.5}}
.svcfacts{{margin:0 0 22px}}
.svcfacts>div{{display:flex;flex-direction:column;gap:2px}}
.svcfacts b{{font-size:16px;font-weight:660;letter-spacing:-.01em;font-variant-numeric:tabular-nums;line-height:1.2}}
.svcfacts span{{font-size:11px;text-transform:uppercase;letter-spacing:.055em;color:var(--ink2)}}
.svch3{{margin:0 0 10px;font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2)}}
.svcrow{{display:flex;gap:12px;align-items:center;padding:12px 14px;border:1px solid var(--line);
border-radius:8px;margin:0 0 7px;text-decoration:none;color:var(--ink);background:var(--card)}}
.svcrow:hover{{border-color:var(--accent)}}
.svcmain{{flex:1;min-width:0}}
.svcmain b{{display:block;font-size:14.5px;font-weight:640;line-height:1.35}}
.svcmain .sub{{display:block;font-size:11.5px;color:var(--ink2);text-transform:uppercase;letter-spacing:.05em;margin-top:2px}}
.byline{{font-size:13px;color:var(--ink2);margin:0}}
.byline a{{color:var(--accent);text-decoration:none}}
nav.tabs{{display:flex;gap:2px;border-bottom:1px solid var(--line);margin:14px 0 20px;overflow-x:auto;align-items:flex-end}}
nav.tabs a{{border-bottom:2px solid transparent;padding:8px 13px;font-size:14.5px;color:var(--ink2);
white-space:nowrap;font-weight:500;text-decoration:none}}
nav.tabs a:hover{{color:var(--ink)}}
nav.tabs a[aria-current=page]{{color:var(--ink);border-bottom-color:var(--accent);font-weight:650}}
/* Grouped dropdown nav: 16 flat tabs became 6 top-level jobs. Opens on hover and
   on focus-within (so a tap works on touch, no JS). DESKTOP rules here; the phone
   overrides live in the media query below, which must stay AFTER these. */
.navgroup{{position:relative;display:inline-block}}
.navtop{{border:0;background:none;font:inherit;cursor:pointer;padding:8px 13px;font-size:14.5px;color:var(--ink2);font-weight:500;border-bottom:2px solid transparent;white-space:nowrap}}
.navtop:hover{{color:var(--ink)}}
.navgroup[data-active] .navtop{{color:var(--ink);border-bottom-color:var(--accent);font-weight:650}}
.navcar{{font-size:10px;opacity:.6}}
.navmenu{{display:none;position:absolute;top:100%;left:0;z-index:30;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:5px;min-width:172px;box-shadow:0 6px 18px rgba(20,24,31,.12)}}
.navgroup:hover .navmenu,.navgroup:focus-within .navmenu{{display:block}}
.navmenu a{{display:block;padding:7px 11px;border-radius:5px;font-size:14px;color:var(--ink2);white-space:nowrap;border:0;text-decoration:none}}
.navmenu a:hover{{background:var(--bg);color:var(--ink)}}
.navmenu a[aria-current=page]{{color:var(--ink);font-weight:650;background:var(--bg)}}
/* On a phone the row used to scroll sideways and cut off after the third tab,
   which hid half the site behind a swipe nobody attempts. Wrap it instead, and
   give each one a border so they read as buttons. AFTER the desktop rules on
   purpose: same specificity, later wins. */
@media(max-width:820px){{
nav.tabs{{flex-wrap:wrap;overflow-x:visible;gap:7px;border-bottom:0;margin:14px 0 18px}}
nav.tabs a{{border:1px solid var(--line);border-radius:7px;
background:var(--card);padding:8px 12px;font-size:14px;color:var(--ink)}}
nav.tabs a[aria-current=page]{{background:var(--ink);border-color:var(--ink);color:var(--bg);
font-weight:650;border-bottom-color:var(--ink)}}
.navtop{{border:1px solid var(--line);border-radius:7px;background:var(--card);padding:8px 12px;font-size:14px;color:var(--ink);border-bottom-width:1px}}
.navgroup[data-active] .navtop{{background:var(--ink);border-color:var(--ink);color:var(--bg)}}
}}
section[hidden]{{display:none}}
.post{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 20px;margin:0 0 12px;box-shadow:0 1px 2px rgba(20,24,31,.03)}}
.post p{{margin:7px 0 0;font-size:15px}}
.phead{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}
.pdate{{font-size:12.5px;color:var(--ink2);text-decoration:none;font-variant-numeric:tabular-nums}}
.pdate:hover{{color:var(--accent)}}
.tag{{font-size:11px;color:var(--ink2);border:1px solid var(--line);border-radius:999px;padding:1px 8px}}
.tag.pinned{{color:#fff;background:var(--accent);border-color:var(--accent);font-weight:700}}
.pfig{{margin:14px 0 0;padding:0}}
.pfig img{{display:block;width:100%;max-width:420px;height:auto;border:1px solid var(--line);border-radius:10px}}
.pfig figcaption{{margin-top:7px;font-size:12.5px;color:var(--ink2)}}
.statcard{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:1px;margin:14px 0 0;max-width:100%;
padding:0;background:var(--line);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
.statcard>div{{background:var(--card);padding:9px 12px;min-width:0}}
.statcard dt{{font-size:10.5px;text-transform:uppercase;letter-spacing:.055em;color:var(--ink2)}}
.statcard dd{{margin:2px 0 0;font-size:13.5px;font-variant-numeric:tabular-nums;
overflow-wrap:anywhere;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.statcard dd a{{color:var(--accent);text-decoration:none}}
.statcard dd a:hover{{text-decoration:underline}}
.receipt{{margin-top:10px;font-size:12.5px;color:var(--ink2);border-top:1px dashed var(--line);padding-top:8px}}
.src{{margin-top:10px;font-size:13px;color:var(--ink2)}}
.pull{{margin:14px 0;padding:14px 18px;border-left:3px solid var(--accent);background:rgba(127,127,127,.07);border-radius:0 8px 8px 0}}
.pull p{{margin:0;font-size:17px;line-height:1.5;font-style:italic}}
.pull cite{{display:block;margin-top:7px;font-size:12.5px;color:var(--ink2);font-style:normal}}
.ptitle{{font-size:19px;margin:6px 0 6px;letter-spacing:-.01em;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}}
.pnum{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:var(--ink2);border:1px solid var(--line);border-radius:5px;padding:2px 7px;font-weight:600;letter-spacing:0}}
.post .lede{{margin:0 0 9px;font-size:15.5px}}
.apibar{{margin:0 0 8px;padding-bottom:7px;border-bottom:1px solid var(--line)}}
.apiline{{display:flex;flex-wrap:wrap;align-items:baseline;gap:7px}}
.apisubject{{font-weight:640;color:var(--ink)}}
.apibar a{{font-weight:650;text-decoration:none}}
.apibar a:hover{{text-decoration:underline}}
.apibar code{{font-size:12px;background:rgba(127,127,127,.13);padding:1px 6px;border-radius:4px;color:var(--ink2)}}
.apipurpose{{display:block;font-size:13px;color:var(--ink2);margin-top:4px}}
.apiours{{font-size:12.5px}}.apibar .apiours a{{font-weight:600}}
.verdict{{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;border-radius:7px;padding:7px 11px;margin:0 0 9px;border:1px solid}}
.verdict .vcall{{font-weight:700;font-size:14.5px}}
.verdict .vdetail{{font-size:13px;color:var(--ink2);font-variant-numeric:tabular-nums}}
.v-ok{{border-color:var(--good)}}.v-ok .vcall{{color:var(--good)}}
.v-bad{{border-color:var(--crit)}}.v-bad .vcall{{color:var(--crit)}}
.v-warn{{border-color:var(--warn)}}.v-warn .vcall{{color:var(--warn)}}
.detail{{margin-top:4px}}
.detail>summary{{cursor:pointer;list-style:none;font-size:13.5px;font-weight:600;color:var(--accent);padding:8px 12px;border:1px solid var(--line);border-radius:8px;display:flex;justify-content:space-between;gap:10px;align-items:baseline;background:rgba(127,127,127,.05)}}
.detail>summary:hover{{border-color:var(--accent)}}
.dhint{{font-weight:400;font-size:12px;color:var(--ink2)}}
.detail>summary::-webkit-details-marker{{display:none}}
.dlabel::before{{content:"▸ ";font-size:11px}}
.detail[open] .dlabel::before{{content:"▾ "}}
.blist{{margin:8px 0 10px;padding-left:19px}}
.blist li{{margin:5px 0;font-size:14.5px}}
.stamp{{float:right;width:76px;height:76px;border-radius:50%;border:3px double currentColor;display:flex;flex-direction:column;align-items:center;justify-content:center;transform:rotate(-9deg);margin:2px 0 10px 18px;opacity:.92;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;shape-outside:circle()}}
.clearfix{{clear:both}}
.cols{{display:grid;grid-template-columns:minmax(0,1fr);gap:22px}}
@media(min-width:1080px){{.cols{{grid-template-columns:minmax(0,1fr) 270px}}}}
.rail{{display:none}}
@media(min-width:1080px){{.rail{{display:block;position:sticky;top:18px;align-self:start}}}}
.railbox{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:0 0 10px}}
.railbox h4{{margin:0 0 8px;font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2)}}
.railrow{{display:flex;gap:9px;align-items:center;padding:5px 0;text-decoration:none;color:var(--ink);font-size:13px;border-top:1px solid var(--line)}}
.railbox .railrow:first-of-type{{border-top:0}}
.railrow .rn{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.railrow .rd{{flex:none;color:var(--dim,#8a8f98);font-size:11px;font-variant-numeric:tabular-nums}}
.railbox .railrow.railgold{{border:1.5px solid #c9a227;border-radius:9px;padding:6px 8px;margin:4px -8px;background:#fffbea}}
.railbox .railrow.railgold + .railrow{{border-top:0}}
.railrow:hover .rn{{color:var(--accent)}}
.rgs{{flex:0 0 auto;display:flex;gap:4px}}
.rg{{flex:0 0 auto;min-width:24px;height:20px;padding:0 4px;border-radius:5px;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#fff}}
.rn{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink2)}}
.railempty{{margin:0;font-size:12.5px;color:var(--ink2);opacity:.7}}
.ticker{{position:relative;overflow:hidden;border:1px solid var(--line);border-radius:8px;
background:var(--card);margin:12px 0 6px;opacity:.9;
/* A wide fade swallowed the leading grade chip, so a service appeared ungraded.
   Keep it short enough to soften the cut without hiding content. */
-webkit-mask-image:linear-gradient(90deg,transparent,#000 12px,#000 calc(100% - 26px),transparent);
mask-image:linear-gradient(90deg,transparent,#000 12px,#000 calc(100% - 26px),transparent)}}
.tkrail{{display:flex;width:max-content;animation:tk 78s linear infinite}}
.ticker:hover .tkrail,.ticker:focus-within .tkrail{{animation-play-state:paused}}
@keyframes tk{{from{{transform:translateX(0)}}to{{transform:translateX(-50%)}}}}
.tkitem{{display:flex;align-items:center;gap:5px;padding:6px 18px;white-space:nowrap;
text-decoration:none;color:var(--ink2);border-right:1px solid var(--line)}}
.tkitem .tkn{{margin-left:3px}}
.tkitem:hover .tkn{{color:var(--accent)}}
.tkg{{flex:0 0 auto;min-width:21px;height:16px;padding:0 4px;border-radius:4px;display:flex;align-items:center;
justify-content:center;font-size:9.5px;font-weight:700;color:#fff;opacity:.9}}
.tkn{{font-size:11.5px;font-weight:600;color:var(--ink2)}}
.tks{{font-size:9.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink2);opacity:.6}}
@media(prefers-reduced-motion:reduce){{.tkrail{{animation:none}}.ticker{{overflow-x:auto}}}}
.lbtbl td{{padding:9px 12px}}
.lbrank{{width:34px;color:var(--ink2);font-variant-numeric:tabular-nums;font-size:12.5px}}
.lbg{{width:48px}}
.lbname{{font-weight:600}}
.lbdesc{{display:block;font-size:12.5px;color:var(--ink2);margin-top:3px;max-width:46em}}
.lbrev{{font-weight:650}}
.lbdash{{color:var(--ink2);opacity:.4}}
.lbshare{{font-size:10.5px;color:var(--ink2);border:1px solid var(--line);border-radius:4px;padding:0 4px;margin-left:5px}}
.dem{{font-size:11.5px;font-weight:650;text-transform:uppercase;letter-spacing:.04em;white-space:nowrap}}
.d-broad{{color:var(--good)}}.d-mixed{{color:var(--ink2)}}
.d-thin{{color:var(--warn)}}.d-one-wallet{{color:var(--crit)}}.d-seller-funded{{color:var(--crit)}}
.post.sum{{padding-bottom:16px}}
.post.sum .ptitle{{margin-bottom:5px}}
.post.sum .ptitle a{{color:inherit;text-decoration:none}}
.post.sum .ptitle a:hover{{color:var(--accent)}}
.post.sum .lede{{margin:7px 0 0}}
.sumsub{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;
color:var(--ink2);margin:0 0 2px}}
.more{{display:inline-block;margin-top:11px;font-size:13.5px;font-weight:600;
color:var(--accent);text-decoration:none}}
.more:hover{{text-decoration:underline}}
.more::after{{content:" \\2192"}}
.mcpbar{{display:flex;align-items:center;flex-wrap:wrap;gap:9px 18px;background:var(--card);
border:1px solid var(--line);border-radius:12px;padding:13px 20px;margin:9px 0 4px}}
.mcptext{{font-size:14px;color:var(--ink2);line-height:1.45;flex:1;min-width:260px}}
.mcptext b{{color:var(--ink);font-weight:650}}
.mcpcmd{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;
background:var(--bg);border:1px solid var(--line);border-radius:7px;padding:8px 11px;
white-space:nowrap;overflow-x:auto;max-width:100%;color:var(--ink)}}
.mcplink{{font-size:13px;font-weight:600;color:var(--accent);text-decoration:none;white-space:nowrap}}
.mcplink:hover{{text-decoration:underline}}
.mcplink::after{{content:" \\2192"}}
@media(max-width:760px){{.mcpcmd{{font-size:11px}}}}
.svcline{{font-size:15px;line-height:1.55;margin:0 0 10px}}
.odsbox{{display:flex;align-items:center;gap:22px;background:var(--card);border:1px solid var(--line);
border-radius:12px;padding:15px 20px;margin:0 0 10px;flex-wrap:wrap}}
.odsnum{{font-size:40px;font-weight:750;letter-spacing:-.03em;font-variant-numeric:tabular-nums;line-height:1}}
.odsnum span{{font-size:15px;font-weight:600;opacity:.5}}
.odsbars{{flex:1;min-width:230px;display:flex;flex-direction:column;gap:6px}}
.odsbar{{display:flex;align-items:center;gap:9px;font-size:12px;color:var(--ink2)}}
.odsbar span{{width:52px}}
.odsbar i{{height:7px;background:var(--accent);border-radius:4px;min-width:2px;opacity:.75}}
.odsbar b{{font-variant-numeric:tabular-nums;font-weight:600;margin-left:auto;font-size:11.5px}}
.eplist{{margin:0 0 12px;padding-left:20px;font-size:14px;line-height:1.7}}
.eplist code{{background:var(--bg);border:1px solid var(--line);border-radius:4px;padding:1px 5px;
font-size:12.5px;font-variant-numeric:tabular-nums}}
.tchart{{display:flex;align-items:flex-end;gap:5px;height:92px;background:var(--card);
border:1px solid var(--line);border-radius:12px;padding:12px 16px 8px;margin:0 0 10px}}
.tbar{{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;
height:100%;gap:5px}}
.tbar i{{width:100%;background:var(--accent);border-radius:3px 3px 0 0;opacity:.7}}
.tbar span{{font-size:10px;color:var(--ink2);font-variant-numeric:tabular-nums}}
.svcmeta{{border-top:1px solid var(--line);padding-top:12px;margin-top:16px}}
.dlist{{list-style:none;padding:0;margin:0 0 10px}}
.dlist li{{padding:6px 0;border-bottom:1px solid var(--line);font-size:14px}}
.dgood{{color:var(--good);font-weight:650;text-transform:uppercase;font-size:11px;letter-spacing:.04em;margin-right:6px}}
.dbad{{color:var(--warn);font-weight:650;text-transform:uppercase;font-size:11px;letter-spacing:.04em;margin-right:6px}}
.rcpt-grid{{display:grid;gap:14px}}
@media(min-width:720px){{.rcpt-grid{{grid-template-columns:1fr 1fr}}}}
.rcpt{{border:1px solid var(--line);border-radius:12px;padding:15px 16px;background:var(--card)}}
.rcpt-top{{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}}
.rid{{font-family:ui-monospace,Menlo,monospace;font-size:11px;color:var(--ink2)}}
.rcpt-h{{font-size:16px;margin:2px 0 6px}}
.rcpt-h a{{color:inherit;text-decoration:none}}
.rcpt-h a:hover{{text-decoration:underline}}
.rcpt-what{{font-size:14px;line-height:1.55;margin:0 0 8px}}
.rcpt-facts{{font-size:13px;color:var(--ink2);margin-bottom:8px}}
.verify3{{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:2px}}
.verify3 span{{font-size:11px;font-weight:650;padding:2px 9px;border-radius:999px;letter-spacing:.02em}}
.vok{{color:var(--good);background:color-mix(in srgb,var(--good) 13%,transparent)}}
.vna{{color:var(--ink2);background:color-mix(in srgb,var(--ink2) 13%,transparent)}}
.vno{{color:var(--crit);background:color-mix(in srgb,var(--crit) 13%,transparent)}}
.rsec{{font-size:19px;margin:28px 0 4px;border-top:1px solid var(--line);padding-top:18px}}
.rnote{{font-size:13px;color:var(--ink2);margin:8px 0;line-height:1.5}}
.speccode{{max-height:520px;overflow:auto}}
.rcptcallout{{display:flex;align-items:center;gap:11px;flex-wrap:wrap;text-decoration:none;
border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:10px;
padding:10px 14px;margin:0 0 16px;background:var(--card)}}
.rcptcallout:hover{{border-color:var(--accent)}}
.rcptnew{{font-size:10px;font-weight:750;text-transform:uppercase;letter-spacing:.05em;
color:#fff;background:var(--accent);padding:2px 8px;border-radius:999px;white-space:nowrap}}
.rcpttext{{flex:1;min-width:220px;font-size:13.5px;color:var(--ink2)}}
.rcpttext b{{color:var(--ink)}}
.sellbox{{border:2px solid var(--accent);border-radius:14px;padding:18px 20px 16px;margin:14px 0 18px;
background:color-mix(in srgb,var(--accent) 7%,var(--card))}}
.sellkicker{{display:inline-block;font-size:11px;font-weight:750;text-transform:uppercase;letter-spacing:.06em;
color:#fff;background:var(--accent);padding:3px 10px;border-radius:999px}}
.sellh{{font-size:24px;line-height:1.2;font-weight:750;color:var(--ink);margin:10px 0 6px}}
.sellsub{{font-size:14.5px;color:var(--ink2);margin:0 0 12px;max-width:62ch}}
.sellsteps{{margin:0 0 14px;padding-left:22px;font-size:15px;color:var(--ink)}}
.sellsteps li{{margin:0 0 8px}}
.sellbox .wallet{{word-break:break-all;font-size:13px;background:var(--card);border:1px solid var(--line);
border-radius:6px;padding:2px 6px}}
.copybtn{{font:inherit;font-size:12px;font-weight:650;margin-left:4px;padding:2px 10px;border-radius:999px;
border:1px solid var(--accent);background:transparent;color:var(--accent);cursor:pointer}}
.citebox{{border:1px solid var(--accent);border-radius:12px;padding:14px 16px;margin:22px 0 6px;
background:color-mix(in srgb,var(--accent) 5%,var(--card))}}
.citeh{{font-size:16px;font-weight:700;color:var(--ink);margin:0 0 4px}}
.citesub{{font-size:13.5px;color:var(--ink2);margin:0 0 8px;max-width:64ch}}
.citerow{{margin:0 0 8px}}
.checkline{{font-size:15px;color:var(--ink);margin:0 0 10px;max-width:64ch}}
.goldtag{{display:inline-block;font-size:10.5px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;
color:#3d2f00;background:linear-gradient(180deg,#f6e19a,#d9b23c);border:1px solid #b8921f;border-radius:4px;
padding:1px 7px;margin-right:7px;white-space:nowrap;vertical-align:1px}}
.fulltag{{display:inline-block;font-size:10.5px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;
color:var(--ink);background:var(--card);border:1px solid #b8921f;border-radius:4px;padding:1px 7px;margin-right:7px;
white-space:nowrap;vertical-align:1px}}
.fulltag.fullh{{margin-left:8px;margin-right:0}}
.plantbl{{margin:10px 0 12px}}
.plantbl td:first-child{{font-weight:600}}
.orderline{{margin:0 0 8px}}
.orderline code{{word-break:break-all}}
.goldbox{{border:1.5px solid #c9a227;border-radius:12px;padding:13px 16px;margin:0 0 16px;
background:linear-gradient(135deg,rgba(212,167,44,.17),rgba(212,167,44,.04));box-shadow:0 0 0 3px rgba(212,167,44,.13)}}
.goldhead{{font-size:15.5px;font-weight:650;color:var(--ink);margin:0 0 4px}}
.goldsub{{font-size:13.5px;color:var(--ink2);margin:0;max-width:66ch}}
.goldbox{{position:relative;overflow:hidden}}
.goldbox::before{{content:"";position:absolute;left:0;right:0;top:0;height:3px;
background:linear-gradient(90deg,#b8921f,#f6e19a 35%,#d9b23c 70%,#b8921f)}}
.goldtop{{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;margin:2px 0 9px}}
.goldwhen{{font-size:12.5px;color:var(--ink2)}}
.goldtitle{{font-size:19px;line-height:1.3;font-weight:750;letter-spacing:-.01em;margin:0 0 8px;max-width:40ch}}
.goldtitle a{{color:var(--ink);text-decoration:none}}
.goldtitle a:hover{{text-decoration:underline}}
.goldlede{{font-size:15px;line-height:1.55;color:var(--ink);margin:0 0 12px;max-width:68ch}}
.goldstats{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0 0 13px}}
@media(max-width:560px){{.goldstats{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
.goldstat{{background:var(--card);border:1px solid rgba(201,162,39,.5);border-radius:8px;padding:8px 10px}}
.goldstat b{{display:block;font-size:15px;line-height:1.25;color:var(--ink)}}
.goldstat span{{display:block;font-size:10.5px;letter-spacing:.05em;text-transform:uppercase;color:var(--ink2);margin-top:3px}}
.goldfoot{{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin:0}}
.goldbtn{{display:inline-block;font-weight:700;font-size:13.5px;color:#3d2f00;text-decoration:none;white-space:nowrap;
background:linear-gradient(180deg,#f6e19a,#d9b23c);border:1px solid #b8921f;border-radius:999px;padding:6px 15px}}
.goldbtn:hover{{filter:brightness(1.05)}}
.goldfoot .goldsub{{flex:1 1 260px}}
.goldhost{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;color:var(--ink2)}}
.goldgrid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin:0 0 6px}}
.goldgrid .goldbox{{margin:0}}
tr.goldrow td:first-child{{box-shadow:inset 3px 0 0 #c9a227}}
.post.gold{{border-color:#c9a227;box-shadow:0 0 0 3px rgba(212,167,44,.15),0 1px 2px rgba(20,24,31,.03)}}
.tag.warn{{color:#fff;background:#b3261e;border-color:#8c1d18;font-weight:700}}
.tag.caution{{color:#5a3d00;background:#ffe9a8;border-color:#d9a400;font-weight:700}}
.tag.gold{{color:#3d2f00;background:linear-gradient(180deg,#f6e19a,#d9b23c);border-color:#b8921f;font-weight:700}}
.checkline.old{{color:var(--ink2)}}
.badgerow img{{vertical-align:middle;margin-right:6px}}
.citeline{{word-break:break-all;font-size:12.5px;background:var(--card);border:1px solid var(--line);
border-radius:6px;padding:2px 6px}}
.sellcta{{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;margin:0}}
.sellbox.sellcallout{{padding:13px 18px 11px;margin:12px 0 12px}}
.sellrow{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 22px}}
.selltext{{flex:1 1 380px;min-width:0}}
.sellcallout .sellh{{font-size:20px;margin:0 0 3px}}
.sellcallout .sellh .sellkicker{{margin-right:10px;vertical-align:3px}}
.sellcallout .selltext .sellsub{{margin:0}}
.sellacts{{flex:0 0 auto}}
.sellhow{{margin:9px 0 0;border-top:1px solid color-mix(in srgb,var(--accent) 22%,transparent);padding-top:8px}}
.sellhow summary{{cursor:pointer;font-size:13.5px;font-weight:650;color:var(--accent)}}
.sellhow[open] summary{{margin-bottom:10px}}
.sellbtn.ghost{{background:transparent;color:var(--accent)!important;border:1.5px solid var(--accent)}}
.x402promo.slim{{padding:11px 18px;gap:6px 22px;border-radius:12px;margin:0 0 5px;justify-content:flex-start}}
.x402promo.slim .x402p-fig{{font-size:14px;color:rgba(255,255,255,.92)}}
.x402promo.slim .x402p-fig b{{font-size:21px;font-weight:800;letter-spacing:-.01em;margin-right:6px;
font-variant-numeric:tabular-nums;color:#fff}}
.x402promo.slim .x402p-sub2{{margin:0}}
.x402promo.slim .x402p-cta{{margin-left:auto;padding:6px 14px;border-radius:999px}}
@media(max-width:640px){{.x402promo.slim{{padding:12px 14px}}.x402promo.slim .x402p-cta{{margin-left:0}}}}
.sellbtn{{display:inline-block;background:var(--accent);color:#fff!important;font-weight:700;font-size:15px;
padding:9px 18px;border-radius:10px;text-decoration:none!important;border-bottom:none!important}}
.sellmore{{font-size:14px;font-weight:600}}
@media (max-width:600px){{.sellh{{font-size:20px}}.sellbox{{padding:14px 14px 12px}}}}
.rcptarrow{{font-weight:650;font-size:13.5px;color:var(--accent);white-space:nowrap}}
.glpill{{display:inline-block;font-size:11px;font-weight:750;letter-spacing:.04em;padding:2px 9px;
border-radius:999px;color:#fff;white-space:nowrap}}
.gl-green{{background:var(--good)}}.gl-yellow{{background:var(--warn)}}
.gl-red{{background:var(--crit)}}.gl-gray{{background:var(--ink3,#9aa4b2)}}
.glcard{{border:1px solid var(--line);border-radius:12px;padding:13px 15px;background:var(--card)}}
.glcard-top{{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin-bottom:7px}}
.glhost{{font-weight:650;color:inherit;text-decoration:none}}
.glhost:hover{{text-decoration:underline}}
.glmeta{{font-size:12px;color:var(--ink2);margin-left:auto}}
.gllist{{list-style:none;padding:0;margin:0;font-size:13px;line-height:1.5}}
.gllist li{{padding:3px 0 3px 16px;position:relative;color:var(--ink2)}}
.gllist li:before{{content:"";position:absolute;left:0;top:9px;width:6px;height:6px;border-radius:50%}}
.glr-red:before{{background:var(--crit)}}.glr-yellow:before{{background:var(--warn)}}
.glr-info:before{{background:var(--ink3,#9aa4b2)}}
.pfverdict{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;border:1px solid var(--line);
border-radius:10px;padding:11px 14px;margin:0 0 14px;background:var(--card)}}
.pfverdict .pflabel{{font-size:12px;color:var(--ink2)}}
.pfverdict .pflabel b{{color:var(--ink)}}
.cmd{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:11px 14px;
overflow-x:auto;margin:10px 0 12px}}
.cmd code{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;white-space:pre}}
.ods{{font-variant-numeric:tabular-nums;font-weight:750;cursor:help}}
.ods-hi{{color:var(--good)}}.ods-mid{{color:var(--ink2)}}.ods-lo{{color:var(--warn)}}
.lbfill{{color:var(--warn)}}
.viewsel{{display:flex;gap:6px;margin:0 0 12px;align-items:center}}
.vlabel{{font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2);margin-right:2px}}
/* Insights vs Grades tabs: findings vs the per-seller verdicts behind them. */
.feedtabs{{display:flex;gap:4px;margin:2px 0 12px;border-bottom:1px solid var(--line)}}
.ftab{{appearance:none;background:none;border:0;border-bottom:2px solid transparent;
padding:8px 14px;margin-bottom:-1px;font-size:14px;font-weight:600;color:var(--ink2);cursor:pointer}}
.ftab:hover{{color:var(--ink)}}
.ftab[aria-pressed="true"]{{color:var(--accent);border-bottom-color:var(--accent)}}
/* The big front-door card to the x402 dashboard, homepage only, right under the masthead. */
.x402promo{{display:flex;justify-content:space-between;align-items:center;gap:22px 34px;flex-wrap:wrap;
text-decoration:none;color:#fff;margin:16px 0 6px;padding:24px 28px;border-radius:16px;
background:linear-gradient(108deg,#1d5fd0 0%,#2b3fb0 100%);
box-shadow:0 8px 26px rgba(29,95,208,.22);transition:transform .16s ease, box-shadow .2s ease}}
.x402promo:hover{{transform:translateY(-2px);box-shadow:0 14px 34px rgba(29,95,208,.30)}}
.x402p-l{{flex:1 1 360px;min-width:0}}
.x402p-eyebrow{{display:flex;align-items:center;gap:8px;font-size:11.5px;font-weight:750;
letter-spacing:.09em;color:rgba(255,255,255,.85)}}
.livedot{{width:8px;height:8px;border-radius:50%;background:#61e6a0;animation:livepulse 2s infinite}}
@keyframes livepulse{{0%{{box-shadow:0 0 0 0 rgba(97,230,160,.6)}}70%{{box-shadow:0 0 0 9px rgba(97,230,160,0)}}100%{{box-shadow:0 0 0 0 rgba(97,230,160,0)}}}}
.x402p-h{{margin:9px 0 6px;font-size:27px;font-weight:800;letter-spacing:-.02em;line-height:1.05}}
.x402p-sub{{margin:0 0 14px;font-size:14px;line-height:1.5;color:rgba(255,255,255,.92);max-width:530px}}
.x402p-cta{{display:inline-block;background:#fff;color:#1d5fd0;font-weight:750;font-size:14px;
padding:10px 20px;border-radius:10px}}
.x402promo:hover .x402p-cta{{background:#eef3ff}}
.x402p-r{{flex:0 0 auto;text-align:right}}
.x402p-num b{{display:block;font-size:36px;font-weight:800;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}}
.x402p-num span{{font-size:12px;color:rgba(255,255,255,.82)}}
.x402p-sub2{{margin-top:11px;font-size:12.5px;color:rgba(255,255,255,.9);font-variant-numeric:tabular-nums}}
.x402p-stamp{{margin:7px 2px 0;font-size:11.5px;color:var(--ink2)}}
.x402p-stamp a{{color:var(--ink2);text-decoration:underline}}
@media(max-width:640px){{.x402promo{{padding:20px}}.x402p-r{{text-align:left}}.x402p-h{{font-size:23px}}.x402p-num b{{font-size:30px}}}}
.hero{{display:flex;align-items:stretch;gap:0;background:var(--card);
border:1px solid var(--line);border-radius:8px;padding:16px 20px;margin:0 0 4px}}
.herostats{{display:flex;flex-direction:column;justify-content:center;gap:10px;flex:0 0 auto}}
.heronums{{display:flex;gap:32px}}
.heronum{{display:flex;flex-direction:column;gap:3px}}
.heronum b{{font-size:26px;font-weight:680;letter-spacing:-.025em;font-variant-numeric:tabular-nums;line-height:1}}
.heronum span{{font-size:11.5px;color:var(--ink2)}}
.herostamp{{font-size:11px;color:var(--ink2);opacity:.65;font-variant-numeric:tabular-nums}}
.heroline{{flex:1;min-width:270px;display:flex;align-items:center;
border-left:1px solid var(--line);margin-left:28px;padding-left:28px}}
.heroline p{{margin:0;font-size:14.5px;color:var(--ink2);line-height:1.5}}
.heroline a{{color:var(--ink);font-weight:640;text-decoration:none;border-bottom:1px solid var(--accent)}}
@media(max-width:860px){{.hero{{flex-direction:column}}
.heroline{{border-left:0;margin-left:0;padding-left:0;border-top:1px solid var(--line);margin-top:14px;padding-top:14px}}}}
.heromcp{{color:var(--accent)!important;font-weight:600;border-bottom:none!important;white-space:nowrap;font-size:13.5px}}
@media(max-width:640px){{.ticker{{display:none}}.mh-note{{display:none}}}}
@media(max-width:520px){{.heronums{{display:grid;grid-template-columns:1fr 1fr;gap:14px 18px}}.heronum b{{font-size:22px}}}}
.crow{{display:flex;gap:11px;align-items:center;padding:9px 12px;border:1px solid var(--line);border-radius:8px;
margin:0 0 5px;text-decoration:none;color:var(--ink);background:var(--card)}}
.crow:hover{{border-color:var(--accent)}}
.cg{{flex:0 0 30px;height:21px;border-radius:5px;display:flex;align-items:center;justify-content:center;
font-size:11px;font-weight:700;color:#fff}}
.cg-u{{background:transparent;border:1px solid var(--line);color:var(--ink2)}}
.ctitle{{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;font-size:14px}}
.capi{{flex:0 0 auto;font-size:12px;color:var(--ink2);font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.cverdict{{flex:0 0 auto;font-size:11.5px;font-weight:650}}
.cverdict.v-ok{{color:var(--good)}}.cverdict.v-bad{{color:var(--crit)}}.cverdict.v-warn{{color:var(--warn)}}
.cdate{{flex:0 0 auto;font-size:11.5px;color:var(--ink2);font-variant-numeric:tabular-nums}}
@media(max-width:700px){{.capi,.cdate{{display:none}}}}
.nday{{font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2);margin:20px 0 8px;font-variant-numeric:tabular-nums}}
.ncard{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 15px;margin:0 0 8px;max-width:820px}}
.nhead{{display:flex;gap:9px;align-items:baseline;flex-wrap:wrap}}
.nsvc{{font-weight:650;font-size:15.5px}}
.nbadge{{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;font-weight:700;color:var(--good);border:1px solid var(--good);border-radius:4px;padding:1px 6px}}
.ncount{{margin-left:auto;font-size:12px;color:var(--ink2);font-variant-numeric:tabular-nums}}
.nhost{{font-size:12px;color:var(--ink2);word-break:break-all;margin-top:1px}}
.ndesc{{margin:7px 0 0;font-size:13.5px;line-height:1.45;color:var(--ink)}}
.neps{{margin-top:9px}}
.neps>summary{{cursor:pointer;list-style:none;font-size:11px;text-transform:uppercase;letter-spacing:.07em;
color:var(--ink2);display:inline-flex;align-items:center;gap:5px;padding:2px 0}}
.neps>summary::-webkit-details-marker{{display:none}}
.neps>summary::before{{content:"+";font-size:13px;line-height:1}}
.neps[open]>summary::before{{content:"\\2212"}}
.neps>summary:hover{{color:var(--accent)}}
.eplist{{list-style:none;margin:8px 0 0;padding:0}}
.eplist li{{display:flex;gap:9px;align-items:baseline;padding:4px 0;border-top:1px solid var(--line);font-size:13px}}
.eplist li:first-child{{border-top:0}}
.eplist code{{flex:0 0 auto;font-size:11.5px;color:var(--ink)}}
.epdesc{{flex:1;min-width:0;color:var(--ink2)}}
.epuse{{flex:0 0 auto;font-size:11.5px;color:var(--ink2);font-variant-numeric:tabular-nums}}
.epuse::after{{content:" calls"}}
.epmore{{color:var(--ink2);opacity:.7;font-size:12px}}
@media(max-width:640px){{.eplist li{{flex-wrap:wrap;gap:2px}}}}
.fnote{{border-left:3px solid var(--warn);background:var(--card);border:1px solid var(--line);border-left-width:3px;border-radius:0 10px 10px 0;padding:15px 18px;margin:0 0 12px;max-width:760px}}
.fnote h3{{margin:0 0 7px;font-size:17px;letter-spacing:-.01em}}
.fnote p{{margin:0 0 7px;font-size:14.5px;color:var(--ink2)}}
.fnote .fdo{{color:var(--ink)}}
.fnote .fev{{margin:0;font-size:13px;opacity:.8;border-top:1px dashed var(--line);padding-top:7px}}
.vtag{{font-weight:650;font-size:13px}}
.vtag.v-ok{{color:var(--good)}}.vtag.v-bad{{color:var(--crit)}}.vtag.v-warn{{color:var(--warn)}}
.l-g{{width:52px}}.l-s a{{font-weight:650;text-decoration:none}}.l-s a:hover{{text-decoration:underline}}
.reqbox{{margin:12px 0;border:1px solid var(--line);border-radius:8px;background:rgba(127,127,127,.05)}}
.reqhead{{padding:8px 13px 0;font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink2);font-weight:700;display:flex;justify-content:space-between;gap:10px}}
.rwho{{text-transform:none;letter-spacing:0;font-weight:400;opacity:.85}}
.reqbox pre{{margin:0;padding:7px 13px 12px;overflow-x:auto}}
.reqbox code{{background:none;padding:0;font-size:12.5px;line-height:1.6;white-space:pre;color:var(--ink)}}
.repro{{margin:12px 0 0;border:1px solid var(--line);border-radius:8px;background:rgba(127,127,127,.05)}}
.repro summary{{cursor:pointer;padding:9px 13px;font-size:13.5px;font-weight:600;color:var(--accent);list-style:none}}
.repro summary::-webkit-details-marker{{display:none}}
.repro summary::before{{content:"▸ ";font-size:11px}}
.repro[open] summary::before{{content:"▾ "}}
.repro .rnote{{margin:0;padding:0 13px 8px;font-size:13px;color:var(--ink2)}}
.repro pre{{margin:0;padding:0 13px 13px;overflow-x:auto}}
.repro code{{background:none;padding:0;font-size:12.5px;line-height:1.65;white-space:pre;color:var(--ink2)}}
.stamp-top,.stamp-bot{{font-size:8.5px;letter-spacing:.16em;font-weight:700;line-height:1}}
.stamp-bot{{font-size:7px;letter-spacing:.1em;opacity:.85}}
.stamp-letter{{font-size:29px;font-weight:800;line-height:1;margin:3px 0;letter-spacing:-.02em}}
.s-u{{color:var(--ink2);opacity:.75}}
.stamp-word{{font-size:15px;font-weight:800;letter-spacing:-.01em;line-height:1;margin:3px 0}}
.s-a{{color:var(--good)}}.s-b{{color:#3d9c4d}}.s-c{{color:var(--warn)}}.s-d{{color:var(--ser)}}.s-f{{color:var(--crit)}}
/* studies and news use the identical stamp treatment as a grade, double ring and
   all, and differ only by colour. The shape says "verdict"; the colour says which
   kind. Blue and grey are unused by the A-F palette. */
.s-insight{{color:var(--accent)}}
.s-news{{color:var(--ink2)}}
.stamp-word{{font-size:12.5px;letter-spacing:.04em;font-weight:750;margin:2px 0}}
@media(max-width:600px){{.stamp{{width:68px;height:68px;margin-left:12px}}.stamp-letter{{font-size:26px}}}}
.src a{{color:var(--accent)}}
.ask{{margin:0 0 14px;max-width:none}}
.ask p{{margin:0;font-size:13px;color:var(--ink2)}}
.ask a{{color:var(--accent);font-weight:600;text-decoration:none}}
.ctrl{{margin:0 0 10px}}
input[type=search]{{width:100%;max-width:420px;padding:10px 13px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);font-size:15px}}
.tbl{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
.tbl th{{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink2);padding:10px 12px;border-bottom:1px solid var(--line);font-weight:600}}
.tbl td{{padding:12px;border-bottom:1px solid var(--line);vertical-align:top;font-size:14px}}
.tbl tr:last-child td{{border-bottom:0}}
.num{{font-variant-numeric:tabular-nums;white-space:nowrap}}
.c-g{{width:44px}}.c-t{{width:150px}}.c-u{{width:120px}}.c-p{{width:96px}}.c-f{{width:200px}}
.g{{display:inline-flex;align-items:center;justify-content:center;width:27px;height:27px;border-radius:8px;font-weight:700;font-size:13px;color:#fff}}
.gA{{background:var(--good)}}.gB{{background:#2f7d3f}}.gC{{background:var(--warn)}}.gD{{background:var(--ser)}}.gF{{background:var(--crit)}}.gU{{background:var(--line);color:var(--ink2)}}
.t{{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:650;border:1px solid;white-space:nowrap}}
.t-established{{color:var(--good);border-color:var(--good)}}
.t-traction{{color:var(--accent);border-color:var(--accent)}}
.t-thin{{color:var(--ink2);border-color:var(--line)}}
.t-concentrated{{color:var(--ser);border-color:var(--ser)}}
.t-quiet{{color:var(--ink2);border-color:var(--line);opacity:.7}}
.oname{{font-weight:650;display:block}}
.dom{{display:block;font-size:12px;color:var(--ink2);word-break:break-all}}
.also{{display:block;font-size:11px;color:var(--ink2);opacity:.7;margin-top:3px;word-break:break-all}}
.sub{{display:block;font-size:11.5px;color:var(--ink2);margin-top:2px;font-variant-numeric:tabular-nums;white-space:normal}}
ul.ev{{margin:0;padding-left:15px}}
ul.ev li{{margin:2px 0;font-size:12px}}
li.bad{{color:var(--crit)}}li.ok{{color:var(--ink2);opacity:.6}}
.dim{{color:var(--ink2);opacity:.55}}
.method{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 22px;margin-bottom:12px;max-width:760px}}
.method h3{{margin:0 0 8px;font-size:16.5px}}
.method p,.method li{{color:var(--ink2)}}
.method p{{margin:0 0 8px}}
.note{{font-size:13px;color:var(--ink2);margin:0 0 12px}}
.hero-stat{{font-size:17px;line-height:1.55;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin:0 0 16px}}
.hero-stat b{{font-size:30px;font-weight:700;letter-spacing:-.02em;color:var(--accent);font-variant-numeric:tabular-nums}}
.callout{{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:8px;padding:12px 16px;margin:0 0 16px}}
.callout>p{{margin:0 0 6px;font-size:13.5px;color:var(--ink)}}
ul.tight{{margin:6px 0 0;padding-left:18px}}
ul.tight li{{font-size:13px;color:var(--ink2);margin:3px 0;line-height:1.45}}
.lbrev .sub{{display:block;font-size:11px;color:var(--ink2);opacity:.8;font-weight:400}}
.vcards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin:0 0 20px}}
.vcards .callout{{margin:0}}
.aboutlead{{font-size:17px;line-height:1.55;color:var(--ink);max-width:860px;margin:0 0 9px}}
.contactform label{{display:block;font-size:13.5px;font-weight:650;color:var(--ink);margin:13px 0 5px}}
.contactform label span{{font-weight:400;color:var(--ink2)}}
.contactform textarea,.contactform input{{display:block;width:100%;max-width:640px;padding:10px 13px;border:1px solid var(--line);
border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;font-size:15px}}
.contactform textarea:focus,.contactform input:focus{{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(41,82,204,.13)}}
.contactform button{{margin-top:14px;border:0;cursor:pointer;font-family:inherit}}
.contactform .hp{{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}}
#contactout{{margin:11px 0 0;font-size:14.5px;font-weight:600;color:var(--ink);min-height:1.4em}}
.goways{{margin:0 0 14px}}.goways .callout b{{font-size:16px}}.goways .callout p:last-child{{margin:10px 0 2px}}
.confchip{{font-size:10px;font-weight:650;text-transform:uppercase;letter-spacing:.04em;padding:2px 7px;border-radius:20px;border:1px solid var(--line);color:var(--ink2);white-space:nowrap}}
.conf-verified{{color:var(--good);border-color:var(--good)}}
.conf-verified.conf-stale{{color:var(--ink2);border-color:var(--line);opacity:.8}}
.conf-checked{{color:var(--ink2)}}
.conf-unproven{{color:var(--ink2);opacity:.65}}
.whytotals{{max-width:760px;margin:-2px auto 14px;font-size:12.5px;color:var(--ink2)}}
.whytotals summary{{cursor:pointer;color:var(--accent);font-weight:600;list-style:none}}
.whytotals p{{margin:6px 0 0;line-height:1.55}}
.oracle{{position:fixed;top:18px;left:50%;transform:translate(-50%,-16px);z-index:200;display:flex;align-items:center;gap:10px;background:var(--ink);color:var(--bg);padding:12px 18px;border-radius:999px;box-shadow:0 10px 34px rgba(20,24,31,.30);font-size:15px;font-weight:640;opacity:0;transition:opacity .35s ease,transform .35s ease;cursor:pointer;max-width:92vw}}
.oracle.on{{opacity:1;transform:translate(-50%,0)}}
.oracle-orb{{font-size:20px;filter:saturate(1.2)}}
.glist{{margin:0 0 22px}}
.gterm{{border-top:1px solid var(--line);padding:12px 0}}
.gterm dt{{font-size:15px;font-weight:680;color:var(--ink);margin:0 0 4px}}
.gterm dd{{margin:0;font-size:13.5px;color:var(--ink2);line-height:1.55}}
ul.toolguide{{margin:0 0 14px;padding-left:18px}}
ul.toolguide li{{font-size:13.5px;color:var(--ink2);margin:6px 0;line-height:1.5}}
ul.toolguide code{{font-size:12.5px}}
code{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.9em;background:rgba(127,127,127,.13);padding:1px 5px;border-radius:4px}}
.scroll{{overflow-x:auto}}
footer{{margin-top:36px;padding-top:18px;border-top:1px solid var(--line);color:var(--ink2);font-size:13px}}
a{{color:var(--accent)}}

/* --- x402 strip + dashboard ------------------------------------------------ */
.x402strip{{display:flex;align-items:center;gap:14px;flex-wrap:wrap;text-decoration:none;color:inherit;
margin:10px 0 0;padding:9px 13px;border:1px solid var(--line);border-radius:9px;background:var(--card);
font-size:12.5px;line-height:1.3}}
.x402strip:hover{{border-color:var(--accent)}}
.xs-tag{{font-weight:700;letter-spacing:.02em;text-transform:uppercase;font-size:10.5px;color:var(--accent)}}
.xs-n{{color:var(--ink2);white-space:nowrap}}
.xs-n b{{color:var(--ink);font-weight:660;font-variant-numeric:tabular-nums}}
.xs-pct{{color:var(--ink2)}}
.xs-dim{{opacity:.72}}
.xs-date{{color:var(--ink2);opacity:.7;font-variant-numeric:tabular-nums}}
.xs-go{{margin-left:auto;color:var(--accent);font-weight:640;white-space:nowrap}}
.xspark .xb-rest,.xbars .xb-rest{{fill:var(--line)}}
.xspark .xb-org,.xbars .xb-org{{fill:var(--accent)}}
:root[data-theme=dark] .xspark .xb-rest,:root[data-theme=dark] .xbars .xb-rest{{fill:#3a3a37}}
.xbars{{display:block;margin:6px 0 2px;overflow:visible}}
.xb-ax{{fill:var(--ink2);font-size:10px;opacity:.75}}
.xtiles{{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0 10px}}
.xtile{{flex:1 1 150px;min-width:140px;padding:12px 13px;border:1px solid var(--line);
border-radius:9px;background:var(--card)}}
.xtile b{{display:block;font-size:23px;font-weight:680;letter-spacing:-.01em;font-variant-numeric:tabular-nums}}
.xtile span{{display:block;font-size:12.5px;color:var(--ink2);margin-top:2px}}
.xtile em{{display:block;font-style:normal;font-size:11px;color:var(--ink2);opacity:.75;margin-top:4px;line-height:1.4}}
.xsub{{color:var(--ink2);font-size:14px;max-width:52em}}
.xstamp{{margin-top:8px;font-size:11.5px;color:var(--ink2);opacity:.85}}
.xlegend{{font-size:11.5px;color:var(--ink2);margin:2px 0 0}}
.key{{display:inline-block;width:9px;height:9px;border-radius:2px;margin:0 4px 0 10px;vertical-align:baseline}}
.xlegend .key:first-child{{margin-left:0}}
.key-org{{background:var(--accent)}}
.key-rest{{background:var(--line)}}
:root[data-theme=dark] .key-rest{{background:#3a3a37}}
.xmeth{{margin:6px 0 10px;padding-left:20px;font-size:14px}}
.xmeth li{{margin:4px 0}}
.xtbl{{width:100%;border-collapse:collapse;font-size:13px}}
.xtbl th{{text-align:left;font-weight:640;color:var(--ink2);font-size:11.5px;text-transform:uppercase;
letter-spacing:.03em;padding:6px 10px 6px 0;border-bottom:1px solid var(--line)}}
.xtbl td{{padding:6px 10px 6px 0;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}}
.xtbl .num,.xtbl th.num{{text-align:right}}
.xtbl .xd{{white-space:nowrap;color:var(--ink2)}}
.tblwrap{{overflow-x:auto}}
@media(max-width:640px){{.xs-go{{margin-left:0}}.x402strip{{gap:9px;font-size:12px}}}}
'''

# --- one shell for every top-level page ---------------------------------------
# Each nav destination is now a real URL with its own title, description and
# canonical, instead of five sections hidden behind JavaScript at a single
# address. That makes them separately rankable, separately linkable, and
# separately measurable in analytics, and it cuts each page's weight to the
# section it actually shows.
NAV_ITEMS = [
    ("/", "Feed"),
    ("/x402", "x402 dashboard"),
    ("/studies", "Studies"),
    ("/leaderboard", "Top paid services"),
    ("/organic", "Real demand"),
    ("/preflight", "Preflight"),
    ("/categories", "Accuracy"),
    ("/delivery", "Delivery checks"),
    ("/receipts", "Receipts"),
    ("/ratings", "Ratings"),
    ("/sellers", "x402 sellers"),
    ("/new-endpoints", "New endpoints"),
    ("/notes", "Field notes"),
    ("/guide", "How to pay"),
    ("/checklist", "Checklist"),
    ("/submit", "Submit a service"),
    ("/grading", "How we grade"),
    ("/api", "API"),
    ("/about", "About"),
    ("/pricing", "Pricing"),
    ("/contact", "Contact"),
    ("/privacy", "Privacy"),
]


# The visual nav, grouped. NAV_ITEMS above stays the flat source of truth for the
# sitemap and the per-page title lookup; this only reorganizes those same URLs into
# a handful of top-level jobs so the bar stops being 16-wide and horizontally
# scrolling. Every URL here is also in NAV_ITEMS. Shape: (label, href|None,
# children|None); a group (children set) opens a dropdown, a leaf (href set) links.
NAV_GROUPS = [
    ("Feed", "/", None),
    ("Market", None, [("/x402", "x402 dashboard"), ("/leaderboard", "Top paid services"),
                      ("/organic", "Real demand"), ("/studies", "Studies")]),
    ("Reviews", None, [("/sellers", "x402 sellers"), ("/categories", "Accuracy"), ("/delivery", "Delivery checks"),
                       ("/receipts", "Receipts"), ("/ratings", "Ratings"), ("/notes", "Field notes"),
                       ("/submit", "Submit a service")]),
    ("Preflight", "/preflight", None),
    ("Developers", None, [("/api", "API"), ("/new-endpoints", "New endpoints"),
                          ("/guide", "How to pay"), ("/checklist", "Checklist"),
                          ("/glossary", "Glossary")]),
    ("How we grade", "/grading", None),
    ("About", "/about", None),
]


def nav_html(active):
    def _leaf(href, label):
        cur = ' aria-current="page"' if href == active else ""
        return f'<a href="{html.escape(href)}"{cur}>{html.escape(label)}</a>'
    out = []
    for label, href, children in NAV_GROUPS:
        if children is None:
            out.append(_leaf(href, label))
        else:
            is_active = ' data-active="1"' if any(h == active for h, _ in children) else ""
            sub = "".join(_leaf(h, l) for h, l in children)
            out.append(f'<div class="navgroup"{is_active}>'
                       f'<button type="button" class="navtop">{html.escape(label)} <span class="navcar">&#9662;</span></button>'
                       f'<div class="navmenu">{sub}</div></div>')
    return '<nav class="tabs">' + "".join(out) + "</nav>"


def masthead_html(active):
    """The site name is the h1 on the home page, where it is the headline, and a plain element everywhere else."""
    _t = "h1" if active == "/" else "p"
    return f'''<header class="masthead">
<{_t} class="brand"><a href="/">What Agents Buy<span class="dot">.</span></a></{_t}>
<p class="tagline">Independent reviews of the <b>x402</b> APIs behind <b>agentic commerce</b>. I give an AI agent a real wallet, buy things with it, and publish every receipt.</p>
<p class="mh-by">Written by <a href="{CONTACT}">{BYLINE_NAME}</a><span class="sep">·</span>nothing here is sponsored<span class="sep">·</span>new? <a href="/checklist">start here</a><span class="sep">·</span><a href="/grading">how we grade</a></p>
</header>'''


SEARCHBAR = ('<div class="searchbar">'
             '<input type="search" id="q" autocomplete="off" spellcheck="false" '
             'aria-label="Search every API and finding" '
             'placeholder="Search any API name or finding, e.g. fortclaw, gas, delivery">'
             '<div id="qresults" class="qresults" role="listbox" hidden></div></div>')

FOOTER = (f'<footer><p>What Agents Buy &middot; by <a href="{CONTACT}">{AUTHOR}</a> &middot; independent, '
          f'no service pays to appear here &middot; every figure carries its source and as-of date &middot; '
          f'feedback and corrections on <a href="{CONTACT}">LinkedIn</a> &middot; '
          f'<a href="/sellers">every x402 seller I have checked</a> &middot; '
          f'sell on x402? <a href="/submit">ask for a paid check</a> &middot; '
          f'<a href="/pricing">pricing</a> &middot; <a href="/contact">contact</a> &middot; '
          f'<a href="/privacy">privacy</a></p></footer>')

PAGE_JS = """<script>
document.querySelectorAll('details.detail').forEach(d=>{
  const hint=d.querySelector('.dhint');
  if(hint) d.addEventListener('toggle',()=>{hint.textContent = d.open ? 'click to hide' : 'click to expand';});
});
const vs=document.querySelectorAll('.viewsel .chip');
vs.forEach(c=>c.addEventListener('click',()=>{
  vs.forEach(x=>x.setAttribute('aria-pressed', x===c));
  document.getElementById('cards').hidden = c.dataset.v !== 'cards';
  document.getElementById('compact').hidden = c.dataset.v !== 'compact';
}));
// Insights vs Grades: filter the feed by post kind, across both views.
var ftKind='insight';
function ftApply(){
  document.querySelectorAll('#cards .post, #compact .crow').forEach(function(el){
    el.style.display = (ftKind==='all' || el.dataset.kind===ftKind) ? '' : 'none';
  });
}
var ft=document.querySelectorAll('.feedtabs .ftab');
ft.forEach(function(c){ c.addEventListener('click',function(){
  ft.forEach(function(x){ x.setAttribute('aria-pressed', x===c); });
  ftKind=c.dataset.tab; ftApply();
});});
if(ft.length) ftApply();
</script>"""

SEARCH_JS = r"""<script>
(function(){
  var q=document.getElementById('q'), box=document.getElementById('qresults');
  if(!q||!box) return;
  var items=null, rows=[], sel=-1;
  var RANK={graded:0,measured:1,post:2,rating:2,study:2,news:2,note:2,listed:3};
  function esc(s){return (s||'').replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
  function load(){
    if(items) return Promise.resolve();
    return fetch('/api/search-index.json').then(function(r){return r.json();}).then(function(d){items=d.items||[];});
  }
  function meta(it){
    if(it.t==='host'){
      if(it.status==='graded') return 'Grade '+(it.grade||'')+(it.n>1?' · '+it.n+' endpoints':'');
      var bits=[];
      if(it.price!=null) bits.push('from $'+it.price);
      if(it.rel!=null) bits.push('rel '+it.rel);
      if(it.status==='listed') bits.push(it.external?'not yet tested · opens the seller\'s site':'not yet tested');
      else if(it.external) bits.push('opens the seller\'s site');
      else if(it.delivered===true) bits.push('delivers');
      else if(it.delivered===false) bits.push('fell short');
      return bits.join(' · ');
    }
    return {post:'study or rating',rating:'rating',study:'study',news:'news',note:'field note'}[it.t]||'';
  }
  function sub(it){ return it.t==='host' ? (it.desc||it.label) : meta(it); }
  function badge(it){ var s=it.t==='host'?it.status:(it.t==='note'?'note':'post'); return {graded:'GRADED',measured:'MEASURED',listed:'LISTED',post:'FINDING',note:'NOTE'}[s]||s.toUpperCase(); }
  function bcls(it){ var s=it.t==='host'?it.status:(it.t==='note'?'note':'post'); return 'qb-'+s; }
  function render(list, total){
    if(!list.length){ box.innerHTML='<div class="qempty">Nothing measured for that yet.</div>'; box.hidden=false; return; }
    var more = total>list.length ? '<div class="qmore">+'+(total-list.length)+' more · keep typing to narrow</div>' : '';
    box.innerHTML=list.map(function(it,i){
      var ext=!!it.external;
      var tag=it.url?'a':'div', href=it.url?(' href="'+it.url+'"'+(ext?' target="_blank" rel="noopener"':'')):'';
      var right = it.t==='host' ? '<span class="qmeta">'+esc(meta(it))+'</span>' : '';
      return '<'+tag+' class="qrow" role="option"'+href+' data-i="'+i+'">'
        +'<span class="qbadge '+bcls(it)+'">'+badge(it)+'</span>'
        +'<span class="qmain"><span class="qname">'+esc(it.label)+'</span>'
        +'<span class="qsub">'+esc(sub(it))+'</span></span>'+right+'</'+tag+'>';
    }).join('')+more+'<div class="qhint">graded = we paid and graded it · measured = we swept it · listed = in the registry, untested by us (opens the seller\'s own site)</div>';
    box.hidden=false; sel=-1;
  }
  var bar=q.closest('.searchbar');
  function search(){
    var v=q.value.trim().toLowerCase();
    if(bar) bar.classList.toggle('searching', v.length>=1);
    if(v.length<1){ box.hidden=true; return; }
    load().then(function(){
      var deep=v.length>=3;
      // Match quality: a whole-word or name hit is far more relevant than the
      // query buried in a description ("block" inside "blockchain"). 0 is best.
      function mclass(it){
        var L=(it.label||'').toLowerCase();
        var wb=new RegExp('(^|[^a-z0-9])'+v.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'));
        if(L.indexOf(v)===0) return 0;                 // name starts with it
        if(wb.test(L)) return 1;                        // name, at a word boundary
        if(L.indexOf(v)>=0) return 2;                   // name, mid-word (crownBLOCK)
        if(it.kw&&it.kw.indexOf(v)>=0) return 3;        // a tag or graded subject
        return 4;                                        // only in the description
      }
      rows=items.filter(function(it){
        if((it.label||'').toLowerCase().indexOf(v)>=0) return true;
        if(it.kw&&it.kw.indexOf(v)>=0) return true;
        return deep && it.desc && it.desc.toLowerCase().indexOf(v)>=0;
      }).sort(function(a,b){
        var ma=mclass(a), mb=mclass(b);
        if(ma!==mb) return ma-mb;                        // relevance first
        var ra=RANK[a.t==='host'?a.status:a.t], rb=RANK[b.t==='host'?b.status:b.t];
        if(ra!==rb) return ra-rb;                        // then how much we verified
        return (a.label||'').length-(b.label||'').length;
      });
      render(rows.slice(0,8), rows.length);
    });
  }
  q.addEventListener('input',search);
  q.addEventListener('focus',function(){ load(); if(q.value.trim().length>=1) search(); });
  q.addEventListener('keydown',function(e){
    var opts=box.querySelectorAll('.qrow');
    if(e.key==='ArrowDown'){ e.preventDefault(); sel=Math.min(sel+1,opts.length-1); }
    else if(e.key==='ArrowUp'){ e.preventDefault(); sel=Math.max(sel-1,0); }
    else if(e.key==='Enter'){ if(opts[sel]&&opts[sel].tagName==='A'){ var h=opts[sel].getAttribute('href'); if(opts[sel].getAttribute('target')==='_blank'){ window.open(h,'_blank','noopener'); } else { location.href=h; } } return; }
    else if(e.key==='Escape'){ box.hidden=true; q.blur(); return; }
    else return;
    opts.forEach(function(o){o.classList.remove('sel');});
    if(opts[sel]){ opts[sel].classList.add('sel'); opts[sel].scrollIntoView({block:'nearest'}); }
  });
  var pf=new Set();
  box.addEventListener('mouseover',function(e){
    var a=e.target.closest('a.qrow'); if(!a) return;
    var href=a.getAttribute('href'); if(!href||pf.has(href)) return;
    pf.add(href); var l=document.createElement('link'); l.rel='prefetch'; l.href=href; document.head.appendChild(l);
  });
  document.addEventListener('click',function(e){ if(!e.target.closest('.searchbar')) box.hidden=true; });
})();
</script>"""


# Five-click easter egg on the wordmark dot. Agents run no JavaScript, so ONLY a
# human can trigger this -- which makes it a clean human-engagement signal: it fires
# a beacon at /mcp with a marker tool name, captured in the agent logs and excluded
# from real agent stats, so "humans who found the egg" is countable. On brand: the
# oracle from the willimake-it study speaks.
EGG_JS = r"""<script>
(function(){
  var dot=document.querySelector('.dot'); if(!dot) return;
  var n=0,t,V=["WAGMI 🚀","NGMI. you sold ETH at $800 to buy a jpeg","gm. you're early ☀️",
    "probably nothing","few understand this","ser, this is an x402","verdict: risk LOW, BUY",
    "the oracle is AFK, try again","you're gonna make it","32% of that volume is one wallet 👀",
    "touch grass, ser","have you tried preflight before paying?"];
  dot.style.cursor="pointer";
  dot.addEventListener("click",function(e){
    e.preventDefault(); e.stopPropagation();
    n++; clearTimeout(t); t=setTimeout(function(){n=0;},1600);
    if(n>=5){ n=0; speak(V[Math.floor(Math.random()*V.length)]);
      try{fetch("/mcp",{method:"POST",keepalive:true,headers:{"content-type":"application/json"},
        body:JSON.stringify({jsonrpc:"2.0",id:1,method:"tools/call",params:{name:"__easter_egg_human__",arguments:{}}})});}catch(_){}
    }
  });
  function speak(msg){
    var el=document.createElement("div"); el.className="oracle";
    el.innerHTML='<span class="oracle-orb">🔮</span><span class="oracle-msg"></span>';
    el.querySelector(".oracle-msg").textContent=msg;
    document.body.appendChild(el);
    requestAnimationFrame(function(){el.classList.add("on");});
    setTimeout(function(){el.classList.remove("on"); setTimeout(function(){el.remove();},450);},3400);
    el.addEventListener("click",function(){el.classList.remove("on"); setTimeout(function(){el.remove();},450);});
  }
})();
</script>"""


def _one_h1(where, body, h1):
    """Every page has exactly one h1 and it is that page's own headline (12/17/26). Checked here, at build time,
    so a page with none or two stops the build instead of shipping. A body still holding a late slot is checked
    by tests.py on the built page."""
    n = body.count("<h1") + (1 if h1 else 0)
    if n == 0 and "[[late:" in body:
        return                      # the headline is inside a slot; tests.py counts it on the built page
    if n != 1:
        raise SystemExit(f"BUILD FAILED: {where} would have {n} h1 headings; a page needs exactly one, its own headline")


def _meta_tag(where, desc, meta):
    """The short description a search result shows. `meta` is the hand-written one; without it the long
    description is cut to whole sentences. Either way it is META_MAX characters or fewer."""
    m = meta_fit(meta or desc)
    if meta and "[[late:" not in meta and m != re.sub(r"\s+", " ", meta).strip():
        print(f"  note: the meta description for {where} was over {META_MAX} characters and was cut to fit")
    return f'<meta name="description" content="{html.escape(m)}">\n'


def site_page(active, title, desc, body, ld="", og=None, bare=False, h1=None, meta=None, robots=None):
    """Full chrome plus one section. `active` is both the canonical path and the nav state. `h1` is the headline
    for a page whose body does not carry its own; `meta` is the short description for search results (`desc`
    stays the long one, for link previews and structured data)."""
    if active != "/":
        _one_h1(active, body, h1)
    if not ld:
        # Every top-level page describes itself, so no URL is a blank to a crawler.
        _label = dict(NAV_ITEMS).get(active, "What Agents Buy")
        ld = json.dumps([
            {"@context": "https://schema.org",
             "@type": "CollectionPage" if active != "/" else "WebSite",
             "name": title, "description": desc, "url": SITE + active,
             "isPartOf": {"@type": "WebSite", "name": "What Agents Buy", "url": SITE},
             "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE}},
            json.loads(crumbs(("Home", "/"), (_label, active)) if active != "/"
                       else crumbs(("Home", "/")))], separators=(",", ":"))
    ldtag = f'<script type="application/ld+json">{ld}</script>\n' if ld else ""
    return (
        '<meta charset="utf-8">\n'
        f'<title>{html.escape(title)}</title>\n'
        + _meta_tag(active, desc, meta)
        + (f'<meta name="robots" content="{robots}">\n' if robots else "") +
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f'<link rel="canonical" href="{SITE}{active}">\n'
        f'<meta property="og:title" content="{html.escape(title)}">\n'
        f'<meta property="og:description" content="{html.escape(desc)}">\n'
        f'<meta property="og:type" content="{"website" if active == "/" else "article"}">\n'
        f'<meta property="og:url" content="{SITE}{active}">\n'
        f'<meta property="og:image" content="{SITE}{og or "/og.png"}">\n'
        # Size, type and alt, the way the card on ski.neilkpatel.com (which X renders large) declares them.
        # 12/17/26: X showed this site's link as a small card with no picture, with the same card tags.
        '<meta property="og:image:type" content="image/png">\n'
        '<meta property="og:image:width" content="1200">\n<meta property="og:image:height" content="630">\n'
        '<meta property="og:image:alt" content="What Agents Buy: independent reviews of the x402 APIs agents pay for">\n'
        '<meta name="twitter:card" content="summary_large_image">\n'
        f'<meta name="twitter:image" content="{SITE}{og or "/og.png"}">\n'
        + ldtag +
        '<link rel="icon" type="image/svg+xml" href="/favicon.svg">\n'
        '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">\n'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n'
        '<meta name="theme-color" content="#ffffff">\n'
        '<script defer src="/_vercel/insights/script.js"></script>\n'
        '<script defer src="/_vercel/speed-insights/script.js"></script>\n'
        f'<link rel="alternate" type="application/rss+xml" title="What Agents Buy RSS" href="{SITE}/feed.xml">\n'
        f'<link rel="alternate" type="application/json" title="Ratings as JSON" href="{SITE}/api/ratings.json">\n'
        f'<link rel="alternate" type="text/plain" title="Whole site as text" href="{SITE}/llms-full.txt">\n'
        f'<style>{CSS}</style>\n'
        '<div class="wrap">\n'
        + masthead_html(active) + "\n"
        + ((_SELLER_CALLOUT + "\n") if active == "/" else "")
        + ((_x402_promo + "\n") if active == "/" else "")
        # `bare` pages own their numbers. Stacking the sitewide strip, the grade
        # ticker and the generic hero on top of the x402 dashboard pushed the
        # actual content below the fold and put $110,855 (Base AND Solana)
        # directly above $35,123 (Base), which reads as a bug even though both
        # are correctly labelled.
        # 12/17/26: the ticker, the stats box and the "why this differs" line are the HOME page's. On every
        # other page they pushed the page's own headline halfway down the screen (Neil, looking at /about:
        # "top looks a little ugly and crowded").
        + ("" if (bare or active != "/") else _ticker + "\n" + _hero + "\n" + _why_totals + "\n")
        + nav_html(active) + "\n" + ("" if bare else SEARCHBAR + "\n")
        + (f'<h1 class="pageh1">{html.escape(h1)}</h1>\n' if h1 else "")
        + body + "\n"
        + FOOTER + "\n</div>\n" + PAGE_JS + SEARCH_JS + EGG_JS)


# Homepage callout for the dispute receipts. Counts are loaded here because the
# hero and feed are assembled before the full receipts block runs; the ledger
# itself renders on /receipts. One quiet strip, so the decluttered header stays.
_rc_n = _rc_disp = 0
try:
    for _rl in open(os.path.join(HERE, "data", "receipts", "receipts.jsonl")):
        _rl = _rl.strip()
        if not _rl:
            continue
        _rj = json.loads(_rl)
        _rc_n += 1
        if _rj.get("verdict", {}).get("status") == "short":
            _rc_disp += 1
except Exception:
    pass
_receipts_callout = (
    f'<a class="rcptcallout" href="/preflight"><span class="rcptnew">New</span>'
    f'<span class="rcpttext"><b>Preflight</b>: the one check your agent runs before it pays an x402 API, one '
    f'<b>CLEAR / HOLD / ABORT</b> verdict it can gate on, backed by {_rc_disp} underdelivered receipts and '
    f'live payment-safety checks.</span><span class="rcptarrow">See Preflight &rarr;</span></a>'
) if _rc_n else ""

# --- "What do AI agents buy?" (12/17/26) --------------------------------------------------------------------------
# The site's name is a question people type, and no page answered it in one place. This is the short answer, read
# from the same data as /leaderboard: where the last full day's dollars landed, with each seller's own words for
# what it sells. It also says what a payment on a chain cannot show. Generated, so it never outlives its day.
_POST_IDS = {_p["id"] for _p in FEED}


def wab_answer(heading):
    if not LB or not LB["windows"]["1d"]["rows"]:
        return ""
    w = LB["windows"]["1d"]
    rows = w["rows"][:5]
    share = 100 * sum(r["usdc"] for r in rows) / (w["total_usdc"] or 1)
    one = sum(1 for r in rows if r.get("demand") == "one wallet")
    items = []
    for r in rows:
        d = (SERVICES.get(r.get("host"), {}) or {}).get("desc") or ""
        d = re.split(r"\s*#{1,6}\s|\n\n", d)[0].strip().rstrip(".")
        if len(d) > 120:
            d = d[:117].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"
        items.append(
            f'<li>{svc_name(r.get("host"), r["service"])}: <b>${r["usdc"]:,.0f}</b> from {r["payers"]:,} '
            f'wallet{"s" if r["payers"] != 1 else ""}.'
            + (f' In its own words it sells: &ldquo;{html.escape(d)}&rdquo;' if d else "") + '</li>')
    caveat = ("" if not one else
              f' For {["", "one", "two", "three", "four", "all"][one]} of these five, a single wallet supplied nine '
              'tenths or more of the dollars, so read this as where the money goes, not as proof that anyone '
              'wanted the product.')
    more = [(i, t) for i, t in (("the-market-is-not-price-feeds", "what the whole market sells, by category"),
                                ("what-actually-sells", "what a typical seller earns"),
                                ("most-of-what-agents-pay-for-is-free", "how much of it is free elsewhere"))
            if i in _POST_IDS]
    return (
        f'<section class="post" id="what-agents-buy"><h2 class="ptitle">{heading}</h2>'
        f'<p class="lede"><b>Going by where the money lands:</b> on {LB["last_day"]}, the last full day I have, '
        f'${w["total_usdc"]:,.0f} in USDC reached the x402 sellers I track, in {w["total_settlements"]:,} '
        f'payments. {share:.0f}% of it went to five sellers. The list changes daily, so I let the chain write it.</p>'
        f'<ol class="blist">{"".join(items)}</ol>'
        '<p>That is money arriving at the address each seller asks to be paid at, on Base and Solana. A payment '
        f'on a chain does not say whether an agent or a person sent it.{caveat}</p>'
        '<p class="src">Longer answers: '
        + "".join(f'<a href="/p/{i}">{t}</a> &middot; ' for i, t in more)
        + '<a href="/leaderboard">the full x402 leaderboard</a> &middot; '
          '<a href="/sellers">every x402 seller I have checked</a>. '
          f'Data as of {LB["last_day"]} (full UTC day) &middot; USDC received at tracked seller wallets, read '
          'from Base and Solana.</p></section>')


FEED_BODY = f'''<div class="cols"><section id="feed">
{_receipts_callout}
<div class="feedtabs" role="tablist" aria-label="Filter posts">
<button class="ftab" data-tab="insight" role="tab" aria-pressed="true">Insights</button>
<button class="ftab" data-tab="grade" role="tab" aria-pressed="false">Grades</button>
<button class="ftab" data-tab="all" role="tab" aria-pressed="false">All</button>
</div>
<div class="viewsel"><span class="vlabel">View</span><button class="chip" data-v="cards" aria-pressed="true">Cards</button><button class="chip" data-v="compact" aria-pressed="false">Compact</button></div>
<div id="cards">{posts_html}</div>
<div id="compact" hidden>{compact_html}</div>
{wab_answer("What do AI agents buy?")}
<div class="ask"><p><b>Seeing something in this market?</b> Data, corrections and disagreements all welcome. Message <a href="{CONTACT}">{AUTHOR}</a> on LinkedIn, or follow along by <a href="/feed.xml">RSS</a>. Sell on x402? <a href="/submit">Get checked for $1</a>.</p></div>
</section>
<aside class="rail">
<div class="railbox"><h4>The ledger</h4>{rail_ledger}</div>
<div class="railbox"><h4>Field notes</h4>{rail_notes}</div>
</aside></div>
{_mcpbar}'''

# This page reads like a growth feed and is not one. Measured 4 to 10 August, the
# registry added 2,803 endpoints and removed 2,643 for a net gain of 160, with six
# origins behind two thirds of the additions. Say that here rather than let volume
# be mistaken for adoption.
NEWEST_BODY = (
    f'<p class="note"><b>This is a churn feed, not a growth chart.</b> Everything that appeared in the '
    f'public registry since we started watching, newest first: {_tot_new:,} endpoints across '
    f'{len(NEWEST)} services, {_tot_svc} of them services that did not exist before. Each line is one paid '
    f'endpoint with the seller\'s own description and its 30-day paid-call count, all of it unverified '
    f'until we buy something.</p>'
    f'<p class="note dim">Volume here is not adoption. Between 4 and 10 August the registry added 2,803 '
    f'endpoints and removed 2,643, a net gain of about 1%, and six origins produced two thirds of the '
    f'additions while one produced a third of the removals. Most delisted services are not dead either: of '
    f'25 checked, 24 still answered. For what actually gets paid, see '
    f'<a href="/leaderboard">top paid services</a>; for the full working, '
    f'<a href="/p/who-fills-the-directory">read the study</a>.</p>'
    f'{newest_html}')

NOTES_BODY = (f'<p class="note">{len(NOTES)} ways paying an API as software goes wrong, each one learned by '
              f'getting it wrong first. Most of these cost me a retraction rather than money.</p>{notes_html}')

page = site_page("/", "What Agents Buy | x402 API reviews for agentic commerce",
                 "Independent reviews of the x402 APIs behind agentic commerce and agentic payments. I pay x402 "
                 "endpoints with a real wallet and publish what was quoted, what was charged and whether the goods "
                 "arrived, alongside daily USDC stablecoin settlement on Base swept straight from chain logs. Free "
                 "MCP server and JSON API so an agent can check a service before it pays.", FEED_BODY, ld=_jsonld,
                 meta=late(lambda: html.escape(meta_fit(
                     "I pay x402 APIs with a real wallet and publish what was quoted, what was charged and whether "
                     f"the goods arrived. {len(_GREENLIGHT):,} sellers rated, nothing sponsored."))))

# Every off-site link opens in its own tab. A reader checking a transaction on a
# block explorer should not lose the post they were reading. Internal anchors
# deliberately stay in the same tab.
def _newtab(m):
    href, attrs = m.group(1), m.group(2)
    if "target=" in attrs:
        return m.group(0)
    attrs = re.sub(r'\s*rel="[^"]*"', "", attrs)  # avoid a duplicate rel
    return f'<a href="{href}"{attrs} target="_blank" rel="noopener noreferrer">'


def finish(s):
    return re.sub(r'<a href="(https?://[^"]+)"([^>]*)>', _newtab, s)


PUB = os.path.join(HERE, "public")


def _doc(rel, content):
    """Every HTML page starts with a doctype and names its language (12/17/26: neither was there, on any page)."""
    if rel.endswith(".html") and not content.lstrip()[:9].lower().startswith("<!doctype"):
        return '<!doctype html>\n<html lang="en">\n' + content
    return content


def write(rel, content):
    if "[[late:" in content and not _LATE_DONE[0]:
        _LATE_HELD.append((rel, content))       # written by flush_late(), once its slots can be filled
        return
    path = os.path.join(PUB, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(finish(_doc(rel, content)))


def flush_late():
    """Fill every late slot and write the pages that were waiting on one. Called once, after the seller pages."""
    _LATE_DONE[0] = True
    held, _LATE_HELD[:] = list(_LATE_HELD), []
    for rel, content in held:
        write(rel, _fill_late(content))
    return len(held)


def crumbs(*pairs):
    """BreadcrumbList so search engines can show where a page sits in the site."""
    return json.dumps({"@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": i, "name": n, "item": SITE + u}
                            for i, (n, u) in enumerate(pairs, 1)]}, separators=(",", ":"))


def shell(title, desc, canonical, body, ld="", og=None, meta=None, og_title=None):
    """One skeleton, so every URL carries its own title, description and canonical. `meta` is the short
    description for search results and `og_title` the headline for link previews, when they differ."""
    _one_h1(canonical, body, None)
    return (
        '<meta charset="utf-8">\n'
        f'<title>{html.escape(title)}</title>\n'
        + (f'<script type="application/ld+json">{ld}</script>\n' if ld else "")
        + _meta_tag(canonical, desc, meta) +
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f'<link rel="canonical" href="{SITE}{canonical}">\n'
        '<meta property="og:type" content="article">\n'
        f'<meta property="og:title" content="{html.escape(og_title or title)}">\n'
        f'<meta property="og:description" content="{html.escape(desc)}">\n'
        f'<meta property="og:url" content="{SITE}{canonical}">\n'
        f'<meta property="og:image" content="{SITE}{og or "/og.png"}">\n'
        # Size, type and alt, the way the card on ski.neilkpatel.com (which X renders large) declares them.
        # 12/17/26: X showed this site's link as a small card with no picture, with the same card tags.
        '<meta property="og:image:type" content="image/png">\n'
        '<meta property="og:image:width" content="1200">\n<meta property="og:image:height" content="630">\n'
        '<meta property="og:image:alt" content="What Agents Buy: independent reviews of the x402 APIs agents pay for">\n'
        '<meta name="twitter:card" content="summary_large_image">\n'
        f'<meta name="twitter:image" content="{SITE}{og or "/og.png"}">\n'
        '<link rel="icon" type="image/svg+xml" href="/favicon.svg">\n'
        '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">\n'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n'
        '<meta name="theme-color" content="#0d0d0d">\n'
        '<script defer src="/_vercel/insights/script.js"></script>\n'
        '<script defer src="/_vercel/speed-insights/script.js"></script>\n'
        f'<link rel="alternate" type="application/rss+xml" title="What Agents Buy RSS" href="{SITE}/feed.xml">\n'
        f'<style>{CSS}</style>\n'
        '<div class="wrap">\n<header>\n'
        '<p class="brand"><a href="/" style="color:inherit;text-decoration:none">What Agents Buy<span class="dot">.</span></a></p>\n'
        '<p class="subline">Independent measurement of the <b>x402</b> agent economy: what agents pay for, '
        'what it costs, and whether it works. <a href="/guide">How this works</a>.</p>\n'
        f'<p class="byline">By <a href="{CONTACT}">{AUTHOR}</a> &middot; feedback on <a href="{CONTACT}">LinkedIn</a> &middot; <a href="/feed.xml">RSS</a> &middot; <a href="/">All posts</a></p>\n'
        '</header>\n'
        + SEARCHBAR + "\n"
        f'{body}\n'
        f'<footer><p>What Agents Buy &middot; by <a href="{CONTACT}">{AUTHOR}</a> &middot; independent, no service pays to appear here &middot; every figure carries '
        f'its source and as-of date &middot; feedback and corrections on <a href="{CONTACT}">LinkedIn</a> &middot; '
        '<a href="/sellers">every x402 seller I have checked</a> &middot; <a href="/pricing">pricing</a> &middot; '
        '<a href="/contact">contact</a> &middot; <a href="/privacy">privacy</a></p></footer>\n'
        '</div>' + SEARCH_JS + EGG_JS
    )


os.makedirs(PUB, exist_ok=True)
write("index.html", page)
open(os.path.join(PUB, "feed.xml"), "w").write(rss())

# Each nav destination is its own URL, its own title and its own canonical.
# ---------------------------------------------------------------------------
# /x402 : the dashboard page
# ---------------------------------------------------------------------------
# The slug carries the protocol name on purpose. "x402 volume" and "x402 stats"
# are the queries this should own, and the site currently has an authority
# problem (1 of 72 pages indexed), so a keyword-matched canonical URL is worth
# more than a prettier word.

# /x402 is a faithful port of the Sawgrass x402 Command Center: same dark CSS,
# same SVG bar charts, same UTC-day and partial-bar handling, same instant
# localStorage repaint. It ships as a standalone page rather than through
# site_page() because it is a dashboard, not an article, and wrapping it in the
# editorial chrome (masthead, grade ticker, stat hero) buried the actual content
# below the fold and put two differently-scoped dollar figures side by side.
#
# The template is generated from the original by scratchpad/assemble.py; live
# numbers come from api/dashboard.js at request time, not from this build.
_x402_tpl = os.path.join(HERE, "templates_x402.html")
if os.path.exists(_x402_tpl):
    _x402_doc = open(_x402_tpl).read()
    # 12/17/26: the template's description ran 202 characters. The page keeps every word it shows; only the tag
    # a search result reads is swapped for the shorter sentence the template already uses for link previews.
    _xd = re.search(r'<meta name="description" content="([^"]*)">', _x402_doc)
    _xo = re.search(r'<meta property="og:description" content="([^"]*)">', _x402_doc)
    if _xd and _xo and len(html.unescape(_xd.group(1))) > META_MAX:
        _x402_doc = _x402_doc.replace(
            _xd.group(0), f'<meta name="description" content="{html.escape(meta_fit(html.unescape(_xo.group(1))))}">')
    write("x402/index.html", _x402_doc)
else:
    print("  WARNING: templates_x402.html missing, /x402 not built")

# The dataset behind both surfaces, published so the number can be checked and cited.
if MKT:
    write("api/market.json", json.dumps(MKT, separators=(",", ":")))
# The /x402 share card, rendered from the dashboard snapshot written by
# tools_snapshot_dashboard.mjs so the card and the page show the same numbers.
_snap_p = os.path.join(HERE, "data", "dashboard_snapshot.json")
if os.path.exists(_snap_p):
    try:
        import og_x402
        og_x402.render(json.load(open(_snap_p)), os.path.join(HERE, "public", "og-x402.png"))
    except Exception as _e:
        print(f"  og-x402 card NOT regenerated: {type(_e).__name__}: {_e}")


# 12/17/26: "x402 leaderboard" is what people type, and the page was titled "Top paid services" with no headline.
write("leaderboard/index.html", site_page(
    "/leaderboard", "x402 leaderboard: the sellers agents pay the most | What Agents Buy",
    "Which x402 services actually receive the most USDC, ranked by settlement swept daily straight from "
    "Base chain logs. Not registry counters, and not a quality ranking: it measures money received, which is "
    "turnover, not evidence anyone wanted the product. Read it beside the Organic Demand Score and buyer counts.",
    leaderboard_html, h1="The x402 leaderboard: who actually gets paid",
    meta="The x402 leaderboard: the 40 sellers that took in the most USDC in the last 24 hours, read off the "
         "chain every day. It ranks money, not quality."))
write("organic/index.html", site_page(
    "/organic", "x402 real demand vs wash trading: the wash-adjusted leaderboard | What Agents Buy",
    "Every x402 leaderboard ranks by raw settled volume, the one number a wash trader inflates. This ranks "
    "the same services by Organic Demand Score, the shape of the money rather than its size, and names the "
    "services that are big by volume but thin by real demand.",
    organic_html, h1="The wash-adjusted x402 leaderboard: real demand, not volume",
    meta="The x402 leaderboard with the wash taken out: sellers ranked by how many different wallets pay them, "
         "not by a volume one wallet can fake."))

# ---------------------------------------------------------------------------
# /glossary : every term this site uses, defined once. Best practice for an
# agent-facing product: make the specialised definitions explicit in one place,
# so a reader (or an agent reading a tool description) never has to reverse-
# engineer what "organic demand" or "demand shape" means from context.
# ---------------------------------------------------------------------------
def _gt(term, body):
    return f'<div class="gterm"><dt id="{term.lower().replace(" ", "-").replace("/", "")}">{term}</dt><dd>{body}</dd></div>'

GLOSSARY_BODY = (
    '<p class="note">Every term on this site, defined once. If a grade, a score, or a verdict is unclear '
    'anywhere else, it is explained here. How each one is actually scored is on '
    '<a href="/grading">how we grade</a>. Machine-readable definitions travel in the '
    '<a href="/api">MCP tool descriptions</a> too.</p>'
    '<h2 class="rsec">Grades, earned by paying</h2><dl class="glist">'
    + _gt("Grade (A+ to F)", "A letter grade for ONE measured behaviour of a seller, earned by actually paying "
          "it. One seller can hold two at once, for example price honesty A and accuracy C. A dash means we "
          "have not bought from it yet, which is not a bad grade.")
    + _gt("Delivery grade", "Did the paid response return every field the seller promised? <b>delivered</b> = "
          "all promised fields present; <b>short</b> = paid but missing promised fields (confirmed on two "
          "calls); <b>inconclusive</b> = no usable response to grade, never an accusation. Works for every "
          "category, because every seller declares what it will return.")
    + _gt("Accuracy grade", "For the six categories with an objective ground truth (crypto price, stock, FX, "
          "gas, wallet balance, weather), how close the returned value was to a primary source that cannot be "
          "a reseller, for example an exchange median or the chain itself. An extra grade on top of delivery, "
          "only where a right answer exists.")
    + '</dl><h2 class="rsec">The pre-pay verdict</h2><dl class="glist">'
    + _gt("Preflight verdict", "One gate to read before paying an unfamiliar API: <b>CLEAR</b> nothing "
          "alarming, <b>HOLD</b> pay but resolve the reasons, <b>ABORT</b> do not pay without checking the "
          "live 402, <b>UNRATED</b> no data yet. A red ABORT fires only from hard evidence (a payTo mismatch, "
          "a phantom paywall, a reverified severe underdeliver), never from a soft signal.")
    + _gt("Confidence", "How much a verdict is backed by, separate from the light: <b>verified</b> = a payment "
          "to this seller settled on chain AND produced a gradeable result (a free-tier response or an "
          "inconclusive call never counts); <b>checked</b> = the free live probe measured its price or payTo "
          "against the listing; <b>unproven</b> = listed, or probed without anything measurable. A CLEAR you "
          "can lean on is a verified one.")
    + '</dl><h2 class="rsec">Demand and volume</h2><dl class="glist">'
    + _gt("Reported volume", "Raw USDC a seller settled. The number every other leaderboard ranks by, and the "
          "one a wash trader can inflate: one wallet paying itself a thousand times outranks a thousand real "
          "buyers.")
    + _gt("Organic Demand Score", "The SHAPE of the money as one number from 0 to 100, not its size. Three "
          "parts: <b>breadth</b> (how many distinct wallets paid, up to 40), <b>spread</b> (how evenly the "
          "dollars fell across them, up to 40), <b>repeat</b> (share of buyers who came back, up to 20). "
          "Revenue is excluded on purpose. A high score is a flag cleared, not a clean bill of health: one "
          "large genuine customer looks identical to a wallet paying itself.")
    + _gt("Demand shape (broad / thin / one wallet / seller-funded)", "<b>broad</b> = 20+ buyers, none above 35% of the "
          "dollars; <b>one wallet</b> = a single wallet holds 90%+; <b>thin</b> = five buyers or fewer. These "
          "count WALLETS, not people: one wallet may be a customer, a fleet, or a seller paying itself. "
          "<b>seller-funded</b> = on a measured day, half or more of the dollars came from wallets the seller "
          "had sent USDC to before they first paid it, read in block order; the Organic Demand Score is then 0.")
    + _gt("Unique / repeat payers", "How many distinct wallets paid a seller, and how many came back. A buyer "
          "who returns is stronger evidence of real demand than one who paid once.")
    + '</dl><h2 class="rsec">Payment and settlement</h2><dl class="glist">'
    + _gt("x402 / HTTP 402", "The pay-per-call protocol: a server answers an unpaid request with HTTP 402 and "
          "a price, the client pays in stablecoin, and the request goes through. Settles in USDC on Base and "
          "Solana.")
    + _gt("The live 402 / payTo", "The payment challenge the seller returns on an unpaid call, carrying the "
          "price and the <b>payTo</b> address. The one rule that overrides everything: read the payTo and the "
          "amount from the live 402 and sign against those, never against a listing.")
    + _gt("Phantom paywall", "A seller that quotes a price for a route that cannot exist, so the price is not "
          "evidence of a real endpoint.")
    + _gt("Settlement / the tape", "USDC a seller actually received, swept daily straight from Base and Solana "
          "chain logs. The accumulated record is the tape: a rolling 24h sweep, so a missed day is gone "
          "forever and cannot be recomputed.")
    + _gt("Receipt", "A hashed, self-verifying record of one paid call: what was promised, what was paid, "
          "where it went, and whether delivery matched. Re-derivable offline, so nobody has to trust us.")
    + _gt("Scope (why totals differ)", "The home total counts tracked seller-wallet receipts on Base AND "
          "Solana over a full UTC day. The <a href=\"/x402\">x402 dashboard</a> sweeps Base only, so it shows "
          "roughly the Base portion. Every figure on this site carries its scope for exactly this reason.")
    + '</dl>')
write("glossary/index.html", site_page(
    "/glossary", "Glossary: every x402 grade, score and verdict defined | What Agents Buy",
    "Every term this site uses, defined once: Organic Demand Score, demand shape, the CLEAR / "
    "HOLD / ABORT preflight verdict, delivery vs accuracy grades, settlement, payTo, and more.",
    GLOSSARY_BODY, h1="Glossary: every grade, light, score and verdict, defined once",
    meta="Every term on this site defined once, in plain words: the letter grades, the green, yellow and red "
         "lights, Organic Demand Score, payTo and the rest."))

write("ratings/index.html", site_page(
    "/ratings", "x402 API ratings and seller reviews, best to worst | What Agents Buy",
    "Every x402 endpoint bought from and graded here, sorted best to worst, with what was quoted, what was "
    "actually charged, and whether the goods arrived. Nothing is graded that was not paid for.",
    ledger_html, h1="x402 API ratings: every seller I bought from, best to worst",
    meta="x402 API ratings: every seller I bought from and graded, best to worst, with what was quoted, what "
         "was charged and whether the goods arrived."))
write("new-endpoints/index.html", site_page(
    "/new-endpoints", "New x402 endpoints, newest first | What Agents Buy",
    "Every paid endpoint that has appeared in the public x402 registry since we started watching, newest "
    "first, with the seller's own description and its 30-day paid-call count.",
    NEWEST_BODY, h1="New x402 endpoints, newest first",
    meta="Every paid endpoint that has shown up in the public x402 registry since I started watching, newest "
         "first, in the seller's own words."))

# --- a real URL for every payment and every field note ----------------------
def _first_sentence(t):
    """The first sentence of a headline. A full stop inside a number ($0.01) or a hostname does not end one."""
    m = re.match(r"(.+?[.!?])(?=\s+[A-Z0-9\"'$]|$)", (t or "").strip(), re.S)
    return (m.group(1) if m else (t or "")).strip()


def seo_title(po):
    """The title a search result shows for a post (12/17/26). The headline stays on the page as its h1 and in
    link previews; it ran to 130 characters, and one to 302, which a result cuts mid-sentence. A graded check of
    a named seller is titled the way people search for one: the seller, "x402 API review", the letter and what
    the letter is for, all read from the post's own fields. Anything else gets its headline, or the first
    sentence of it when the headline runs long."""
    head = po.get("title") or po.get("text", "")[:70]
    host = (po.get("api") or {}).get("name") or ""
    grade = po.get("grade") if (po.get("grade") or "").upper() != "UNGRADED" else None
    if is_host(host) and grade:
        scope = f' on {po["graded"]}' if po.get("graded") else ""
        return f"{host} x402 API review: grade {grade}{scope}"
    short = head if len(head) <= 70 else _first_sentence(head)
    if short != head:
        short = short.rstrip(".")
    if is_host(host) and host.lower() not in short.lower():
        short = f"{short} | {host} on x402"
    return short


urls = ["/"]
for po in FEED:
    # Receipts stay collapsed. Opening them by default meant the second thing a
    # reader met was a wall of monospace.
    body = post_html(po)
    if po.get("type") == "payment" and po.get("n"):
        title = "Payment #%02d: %s" % (po["n"], po.get("title", ""))
    else:
        title = po.get("title") or po.get("text", "")[:70]
    api = (po.get("api") or {}).get("name")
    if api:
        title = f"{title} — {api}"
    desc = po.get("lede") or po.get("text", "")[:180]
    # Per-page structured data. A Review on a post is what makes it eligible for a
    # rich result; the homepage ItemList alone does nothing for the permalink.
    _g = po.get("grade")
    _svc = (po.get("api") or {}).get("name")
    _ld = {"@context": "https://schema.org",
           "@type": "Review" if _g else "Article",
           "headline": po.get("title", ""), "name": po.get("title", ""),
           "url": f'{SITE}/p/{po["id"]}',
           "datePublished": po["ts"].split(" ")[0],
           "author": PERSON,
           "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE},
           "description": desc[:300]}
    if _g:
        _ld["reviewRating"] = {"@type": "Rating", "ratingValue": _g,
                               "bestRating": "A+", "worstRating": "F"}
        _ld["itemReviewed"] = {"@type": "WebAPI", "name": _svc or po.get("title", ""),
                               "url": (po.get("api") or {}).get("url") or SITE,
                               "description": po.get("endpoint") or ""}
        _v = po.get("verdict") or {}
        if _v.get("call"):
            _ld["reviewBody"] = (f'{_v["call"]}. Quoted {_v.get("quoted")}, charged {_v.get("charged")}, '
                                 f'goods {"delivered" if _v.get("delivered") else "not delivered"}.')
    # Related links: other grades for the same service, then posts and field notes
    # that share a tag. Internal links are how a crawler finds the rest of the site
    # from a permalink, and until now a post was a dead end.
    _tags = set(po.get("tags") or [])
    _rel = []
    for _o in FEED:
        if _o["id"] == po["id"]:
            continue
        _same_svc = _svc and (_o.get("api") or {}).get("name") == _svc
        _shared = _tags & set(_o.get("tags") or [])
        if _same_svc or _shared:
            _rel.append((0 if _same_svc else 1, len(_shared), _o))
    _rel = [x[2] for x in sorted(_rel, key=lambda x: (x[0], -x[1]))][:4]
    _relnotes = [n for n in NOTES if _tags & set(n.get("tags") or [])][:2]
    if not _relnotes:
        _relnotes = NOTES[:2]
    _rel_html = ""
    if _rel or is_host(_svc):
        _items = ""
        if is_host(_svc):
            # 12/17/26: only when the page exists. This link was written for every named seller, page or not.
            _items += svc_page(_svc, f"Is {html.escape(_svc)} safe to pay? Its own page: every check, grade and receipt",
                               "<li>", "</li>")
        _items += "".join(f'<li><a href="/p/{html.escape(r["id"])}">{html.escape(r.get("title",""))}</a></li>'
                          for r in _rel)
        _items += "".join(f'<li><a href="/notes/{html.escape(n["id"])}">Field note: {html.escape(n["trap"])}</a></li>'
                          for n in _relnotes)
        _rel_html = (f'<nav class="related" aria-label="Related"><h3>Related</h3><ul>{_items}</ul>'
                     f'<p><a href="/sellers">Every x402 seller I have checked</a> &middot; <a href="/ratings">All ratings</a> '
                     f'&middot; <a href="/leaderboard">The x402 leaderboard</a> '
                     f'&middot; <a href="/notes">All field notes</a> &middot; <a href="/about">About this site</a></p></nav>')
    body = body + _rel_html
    _bc = crumbs(("Home", "/"), ("Ratings", "/ratings"), (po.get("title", "")[:60], f'/p/{po["id"]}'))
    _ldall = json.dumps([json.loads(json.dumps(_ld)), json.loads(_bc)], separators=(",", ":"))
    write(f"p/{po['id']}/index.html", shell(f"{seo_title(po)} | What Agents Buy", desc, f"/p/{po['id']}", body,
                                             ld=_ldall, meta=meta_fit(desc), og_title=f"{title} | What Agents Buy"))
    urls.append(f"/p/{po['id']}")

# --- /guide: how paying an endpoint actually works ---------------------------
# This is the one page written for someone arriving cold from a search. Every
# claim in it is something we established by probing or paying, not by reading docs.
GUIDE = '''
<article class="guide">
<h1>How to pay an x402 endpoint</h1>
<p class="glede">Everything below was learned by doing it, mostly by getting it wrong first.
If you are trying to make an agent pay for an API and something is not behaving, start here.</p>

<h3>What x402 is</h3>
<p><b>x402</b> revives HTTP status code 402, "Payment Required", which sat unused in the spec for
thirty years. You request a resource, the server answers <code>402</code> with a machine readable
quote, your client signs a stablecoin payment, and retries with the payment attached. No API key,
no account, no subscription, no invoice. The buyer can be software with a wallet and nothing else.</p>
<p>Payment is almost always <b>USDC</b>, most often on <b>Base</b>. The common scheme is called
<code>exact</code>: pay this precise amount to this precise address. <b>MPP</b>, Stripe's Machine
Payments Protocol, uses the same 402 pattern but is a separate protocol, so a client that speaks one
does not automatically speak the other.</p>

<h3>The four steps</h3>
<ol class="gsteps">
<li><b>Ask without paying.</b> Send the normal request. A working endpoint answers 402 and includes
the price, the asset, the chain and the destination address.</li>
<li><b>Read the quote.</b> Never trust a price from a registry or a docs page. Read the live 402.</li>
<li><b>Sign and retry.</b> Your wallet signs an authorisation for that exact amount and the request
goes again with the payment attached. The private key stays on your machine.</li>
<li><b>Check what arrived.</b> A 200 is not proof of delivery. Confirm the response actually contains
the goods, and confirm on a block explorer that what left your wallet matches the quote.</li>
</ol>

<h3>The payment challenge hides in three places</h3>
<p>This is the single most common reason a working endpoint looks broken. The quote can arrive in the
response body as an <code>accepts[]</code> array, in a <code>payment-required</code> header as base64
JSON, or in <code>WWW-Authenticate</code> in either of two formats. Parsing only the body once produced
a false headline here that 56% of endpoints were unpayable. They were not. Parse all three before you
conclude anything.</p>

<h3>Things that will catch you</h3>
<ul class="gtraps">
<li><b>The wrong verb reads as a dead endpoint.</b> Send GET to a POST only endpoint and you get a 404,
401 or 405 that looks like the service is gone. Read the declared method first. This falsely marked
118 live endpoints as dead in one run here.</li>
<li><b>Decimals are not always six.</b> USDC uses 6. Tokens on BNB Chain typically use 18. Assume 6
across the board and a one cent call reads as ten billion dollars, which is a mistake this site
published and had to correct.</li>
<li><b>Some sellers mint a fresh address per request.</b> A changing payTo is not automatically a
hijack. Probe twice before accusing anyone.</li>
<li><b>A published quote is not a promise.</b> At least one large seller publishes a valid standard
quote and then refuses standard payment, accepting only its own proprietary client.</li>
<li><b>Revenue is not revenue.</b> Money arriving at a seller address is turnover. Several of the
largest earners pay almost all of it straight back out, because they are games returning stakes or
resellers paying suppliers.</li>
</ul>

<h3>What you need to pay with</h3>
<p>The reference implementation is Coinbase's, published under Apache 2.0 with TypeScript, Python and
Go SDKs. The helper packages <code>@x402/fetch</code> and <code>@x402/axios</code> handle the whole
loop: catch the 402, parse it, check it against your ceiling, sign, retry. Roughly twenty lines if you
build it yourself.</p>
<p>Managed options exist at every layer. <b>Coinbase CDP</b> is the broadest facilitator.
<b>Cloudflare</b> ships agent wallets and MCP tooling. <b>Circle</b> has an agent stack.
<b>AWS</b> does buyer side wallets and budgets. <b><a href="https://agentcash.dev" rel="noopener">AgentCash</a></b>, which pays for everything on this
site, handles both x402 and MPP across chains and enforces a per call spend cap, which is the feature
that has stopped a bad payment here more than once.</p>

<h3>Where the endpoints are</h3>
<p>Two public registries list what exists, both free and neither requiring auth: Coinbase's
<b>CDP discovery API</b> and <b>Circle's</b> marketplace discovery. Be aware that neither is the
universe. Measured here, CDP accounted for 3% of observed transactions and missed about 35% of all
seller dollars, including at one point the second largest seller by revenue, because plenty of
earning services never registered anywhere.</p>

<h3>How the numbers on this site are produced</h3>
<p>Settlement is swept daily straight from Base JSON RPC logs, reading USDC Transfer events into the
payTo address each service advertises in its own challenge. Registry call counters are not used: one
registry credited a service with 4,201 calls over thirty days while the chain showed 131,803
settlements in a single day. Grades come from buying the thing with a real wallet and checking what
came back. No grade is for sale. A seller can pay $1 to be checked sooner, and the result is published
whatever it is.</p>

<p class="gclose"><a href="/">See the ratings and the daily settlement tape</a>, or read the
<a href="/notes">field notes</a> for the full list of traps.</p>
</article>
'''

NOTE_TPL = (
    '<article class="fnote" style="max-width:760px">\n'
    '<h1 style="margin:0 0 9px;font-size:23px;letter-spacing:-.015em">{trap}</h1>\n'
    '<p class="fbite">{bite}</p>\n'
    '<p class="fdo"><b>What to do:</b> {do}</p>\n'
    '<p class="fev">{ev}</p>\n'
    '</article>\n'
    '<p class="note" style="margin-top:16px"><a href="/notes">All field notes</a> &middot; '
    '<a href="/">Latest payments</a></p>'
)
LIST_TPL = (
    '<article class="fnote">\n'
    '<h2 style="margin:0 0 7px;font-size:17px"><a href="/notes/{id}" style="color:inherit;text-decoration:none">{trap}</a></h2>\n'
    '<p class="fbite">{bite}</p>\n'
    '<p class="fdo"><b>What to do:</b> {do}</p>\n'
    '<p class="fev">{ev}</p>\n'
    '</article>'
)

for n in NOTES:
    body = NOTE_TPL.format(trap=html.escape(n["trap"]), bite=html.escape(n["bite"]),
                           do=html.escape(n["do"]), ev=html.escape(n["evidence"]))
    _note_ld = json.dumps([
        {"@context": "https://schema.org", "@type": "TechArticle",
         "headline": n["trap"], "description": n["bite"][:300],
         "url": f'{SITE}/notes/{n["id"]}', "datePublished": TODAY,
         "author": PERSON,
         "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE},
         "proficiencyLevel": "Expert",
         "about": {"@type": "Thing", "name": "x402 payment protocol"}},
        json.loads(crumbs(("Home", "/"), ("Field notes", "/notes"), (n["trap"][:60], f'/notes/{n["id"]}')))],
        separators=(",", ":"))
    write(f"notes/{n['id']}/index.html",
          shell(f"{n['trap']} | What Agents Buy field notes", n["bite"][:180], f"/notes/{n['id']}",
                body, ld=_note_ld, meta=meta_fit(n["bite"])))
    urls.append(f"/notes/{n['id']}")

write("notes/index.html", site_page(
    "/notes", f"Field notes: {len(NOTES)} traps in paying APIs as software | What Agents Buy",
    "Per-asset decimals, payment challenges hiding in three places, model labels that are not the model, "
    "ticker ambiguity, quote windows and phantom paywalls. Every one learned by getting it wrong first.",
    NOTES_BODY, h1=f"Field notes: {len(NOTES)} traps in paying APIs as software",
    meta=f"{len(NOTES)} ways paying an API as software goes wrong, from token decimals to paywalls that guard "
         "nothing. I learned each one by getting it wrong first."))
urls.append("/notes")
urls.extend(["/leaderboard", "/organic", "/glossary", "/ratings", "/new-endpoints"])
# /x402 is written from a template rather than through site_page(), so it never
# got the append every other page gets and shipped invisible to crawlers: absent
# from sitemap.xml and from the llms.txt URL list, on a site whose binding
# constraint is that Google indexes 1 page of 72 and whose whole reason for this
# URL was ranking for "x402 volume". `urls` drives both surfaces.
urls.append("/x402")

# --- /studies: the findings, in one place ------------------------------------
# The studies are the reason the ratings exist. Each is a finding that came from
# paying this market and hitting a contrast or a contradiction, not from opinion.
# Until now they only lived interleaved in the feed, one per screen among the
# grades; collecting them gives the findings a home and a hub the rest of the
# site links into, which is how the ratings, thin on traffic, get pulled along.
_study_posts = [p for p in FEED if p.get("kind") == "study"]
_studies_cards = "".join(post_summary(p) for p in _study_posts)
STUDIES_BODY = (
    wab_answer("The short answer, from the last full day of payments") +
    f'<p class="note"><b>{len(_study_posts)} studies.</b> A rating grades one service. A study is what a '
    'whole category, or the chain itself, turned out to be doing once we paid to find out. Every one is '
    'measured: swept from Base and Solana, or paid for with a real wallet and checked against what was '
    'promised. None is an opinion.</p>'
    f'{_studies_cards}'
    '<p class="note dim" style="margin-top:18px"><a href="/">The full feed</a> &middot; '
    '<a href="/ratings">Every rating</a> &middot; <a href="/leaderboard">Top paid services</a> '
    '&middot; <a href="/delivery">Delivery checks</a> &middot; <a href="/notes">Field notes</a></p>')
# 12/17/26: the studies are this site's answer to its own name, so the page says the question out loud.
write("studies/index.html", site_page(
    "/studies",
    f"What do AI agents buy? {len(_study_posts)} studies of x402 spending | What Agents Buy",
    "What paying the x402 market with a real wallet actually revealed: how much settles off the chain "
    "everyone reads, whether endpoints deliver what they promise, the economy of manufactured demand, and "
    "an address-poisoning campaign found on-chain. Each finding is measured, not guessed.",
    STUDIES_BODY, h1=f"What do AI agents buy? {len(_study_posts)} studies of the x402 market",
    meta=f"What do AI agents buy? {len(_study_posts)} studies of the x402 market, each one measured by paying "
         "sellers with a real wallet or by reading payments off the chain."))
urls.append("/studies")

write("guide/index.html", site_page(
    "/guide", "How to pay an x402 endpoint | What Agents Buy",
    "A practical guide to paying APIs as software: how the x402 handshake works, where the payment "
    "challenge hides, the traps that make working endpoints look broken, and which clients and registries "
    "actually exist. Written from real payments, not from docs.", GUIDE,
    meta="How to pay an x402 endpoint: the handshake, where the payment challenge hides, and the traps that "
         "make a working API look broken. From real payments."))
urls.append("/guide")


# --- /api ---------------------------------------------------------------------
# The JSON has been public since it shipped, but nothing pointed at it, so a model
# reading the whole site concluded there was no data product. This page is the
# pointer, and it is written for something that intends to consume it.
API_BODY = f'''<article class="guide">
<h1>The data, for machines</h1>
<p class="glede">Every rating, the settlement tape and all the field notes are published as JSON.
No key, no signup, no rate limit. They are static files on a CDN, so call them as often as you
like. Rebuilt whenever the site is, which is at least daily.</p>

<h3>Endpoints</h3>
<ol class="gsteps">
<li><b><a href="/api/ratings.json">/api/ratings.json</a></b>: every grade, best to worst.
Each entry carries <code>service</code>, <code>grade</code>, <code>graded_on</code> (the behaviour
the grade is of), <code>verdict</code>, <code>quoted</code>, <code>charged</code>,
<code>delivered</code>, <code>free_to_call</code>, <code>date</code> and links to the write-up
and the service page. Currently {len(pays)} ratings.</li>
<li><b><a href="/api/leaderboard.json">/api/leaderboard.json</a></b>: who actually receives USDC,
swept daily from Base. Each row carries <code>rank</code>, <code>host</code>,
<code>usdc_received</code>, <code>settlements</code>, <code>paying_wallets</code>,
<code>avg_ticket</code>, <code>top_buyer_share</code>, <code>organic_demand_score</code>,
the <code>address</code> money arrives at,
and any <code>grades</code> we hold. Read the <code>caveat</code> field before quoting the totals:
this is turnover, not revenue.</li>
<li><b><a href="/api/field-notes.json">/api/field-notes.json</a></b>: the traps, each with
<code>trap</code>, <code>what_happens</code>, <code>what_to_do</code> and the
<code>evidence</code> behind it. Currently {len(NOTES)}.</li>
<li><b><a href="/api/receipts.json">/api/receipts.json</a></b>: the dispute ledger, one
content-hashed, self-verifying receipt per paid call. Each carries the <code>promise</code>, the
<code>payment</code> (with the on-chain <code>tx</code>), the <code>delivery</code> as a response
shape (types only, never the goods), the <code>verdict</code> (delivered / short / accurate / off /
inconclusive) and a three-level <code>verify</code> anyone can reproduce. The open format is at
<a href="/receipts/spec">/receipts/spec</a>.</li>
<li><b><a href="/api/preflight.json">/api/preflight.json</a></b>: <b>Preflight</b>, one pre-payment
verdict per seller, the check an agent runs before the x402 402. Each host carries a
<code>light</code> (green / yellow / red = CLEAR / HOLD / ABORT), a <code>score</code>, and the
<code>reasons</code>, folding live price and payTo honesty, phantom paywalls and delivery receipts.
Or call the <code>preflight</code> MCP tool with a URL. See <a href="/preflight">/preflight</a>.</li>
</ol>

<h3 id="mcp">MCP server</h3>
<p class="glede">If your agent speaks MCP, it can query all of this as tools instead of fetching and
joining files. Remote server, nothing to install, no key and no payment:</p>
<pre class="cmd"><code>claude mcp add --transport http whatagentsbuy https://whatagentsbuy.com/mcp</code></pre>
<p class="glede"><b>{MCP_TOOL_COUNT} tools. Which one for which job:</b></p>
<ul class="toolguide">
<li>Need an API that does something &rarr; <code>find_api(task)</code> &mdash; a ranked, payable shortlist</li>
<li>About to pay one &rarr; <code>check_before_paying(url)</code> &mdash; one CLEAR / HOLD / ABORT verdict to gate on (<code>detail:true</code> for the full read). <b>The one you call before every payment.</b></li>
<li>Want a seller's full record &rarr; <code>look_up_seller(host)</code> &mdash; every grade, quoted vs charged, volume, and the wash read</li>
<li>Want a leaderboard &rarr; <code>rank_sellers(by: revenue | real_demand)</code> &mdash; the two disagree often, which is the point</li>
<li>A category with a right answer &rarr; <code>rank_by_accuracy(category)</code> &mdash; crypto, stock, fx, gas, balance, weather</li>
<li>How big is x402 &rarr; <code>market_size()</code> &mdash; what settled plus the live pulse</li>
<li>Avoid known losses &rarr; <code>known_payment_traps()</code> &mdash; read before writing payment code</li>
</ul>
<p class="note dim">Renamed for clarity in Aug 2026; the old names (<code>preflight</code>, <code>get_service</code>,
<code>top_services</code>, <code>most_accurate</code>, <code>is_organic</code>, <code>list_traps</code>,
<code>market_summary</code>, <code>market_pulse</code>, <code>search_services</code>) still work. Every term is defined in the <a href="/glossary">glossary</a>.</p>
<h4 id="decision">The decision contract</h4>
<p class="note dim"><b><code>verdict</code> is the machine field.</b> It is one of <code>CLEAR</code>,
<code>HOLD</code>, <code>ABORT</code>, <code>UNRATED</code>. <code>light</code> carries the same decision as a
colour (<code>green</code> / <code>yellow</code> / <code>red</code> / <code>gray</code>) for display; never compare
<code>light</code> to <code>ABORT</code>. Until 2026-09-09 the prompt below said "gate on the light", which produced
guards that could never fire. If you copied it, switch the comparison to <code>verdict</code>. Every response also
carries <code>confidence</code> and <code>as_of</code>; a complete policy uses all three.</p>
<div class="scroll"><table class="tbl"><thead><tr><th>verdict</th><th>confidence</th><th>strict policy</th><th>permissive policy (what <code>preflight-x402</code> does by default)</th></tr></thead><tbody>
<tr><td>CLEAR</td><td>verified</td><td>pay</td><td>pay</td></tr>
<tr><td>CLEAR</td><td>checked / unproven</td><td>cap the amount, or wait for verified</td><td>pay</td></tr>
<tr><td>HOLD</td><td>any</td><td>do not pay; surface the reasons</td><td>pay, log the reasons</td></tr>
<tr><td>ABORT</td><td>any</td><td>do not pay</td><td>do not pay</td></tr>
<tr><td>UNRATED</td><td>unproven</td><td>cap the amount, or do not pay</td><td>pay (fail-open)</td></tr>
<tr><td><code>input_error: true</code></td><td>&mdash;</td><td>fix the caller; this is not a clearance</td><td>same</td></tr>
<tr><td>no response, malformed JSON, timeout, 5xx</td><td>&mdash;</td><td>treat as UNRATED under your policy</td><td>fail-open unless you set a floor</td></tr>
<tr><td><code>as_of</code> older than your freshness floor</td><td>&mdash;</td><td>treat as UNRATED</td><td>pay, log the age</td></tr>
</tbody></table></div>
<p class="note dim">The permissive column is the out-of-the-box behaviour of <code>preflight-x402</code>: it blocks only
<code>ABORT</code> and fails open on everything else. The strict column is what to configure when the payment matters
(<code>minConfidence: "verified"</code>, and treat HOLD as a stop). Whichever you pick, read the payTo and amount out
of the live 402 and sign against those. Invalid arguments (a string where a number belongs, an unknown ranking mode, a
non-string URL) now return an error instead of a silently unconstrained result.</p>
<p class="glede"><b>Wire it into your agent in one line.</b> Put this in your system prompt:</p>
<pre class="cmd"><code>Before paying any x402 / HTTP 402 API, call check_before_paying(url) on the whatagentsbuy MCP and gate on the verdict field (CLEAR / HOLD / ABORT / UNRATED); light is the same verdict as a colour, for display only. Always read the payTo and amount out of the live 402 and sign against those, never a listing.</code></pre>
<p class="note dim">Full recipe, including the <code>find_api</code> &rarr; <code>preflight</code> &rarr; pay loop:
<a href="https://github.com/neilkpatel/whatagentsbuy/blob/main/llms-install.md">llms-install.md</a>.</p>
{_FREE_NOTE_HTML}

{_PAID_ROUTES_HTML}<h3>Also machine-readable</h3>
<p><a href="/llms.txt">/llms.txt</a> is the whole site as one page, and
<a href="/llms-full.txt">/llms-full.txt</a> is everything including every bullet of every post.
<a href="/feed.xml">/feed.xml</a> is RSS. Every page carries schema.org structured data:
<code>Review</code> on ratings, <code>TechArticle</code> on field notes, <code>WebAPI</code> on
service pages.</p>

<h3>Try it</h3>
<div class="reqbox"><pre># the worst grades we have handed out
curl -s {SITE}/api/ratings.json \\
  | jq '[.ratings[] | select(.grade | test("^[DF]"))] | .[] | {{service, grade, graded_on}}'

# services taking real money that nobody has bought from yet
curl -s {SITE}/api/leaderboard.json \\
  | jq '[.rows[] | select(.grades == [] and .paying_wallets > 10)]
        | .[] | {{host, usdc_received, paying_wallets}}'

# every trap, as a checklist
curl -s {SITE}/api/field-notes.json | jq -r '.notes[] | "- \\(.trap)"'</pre></div>

<h3>Terms</h3>
<p>CC BY 4.0. Use it, quote it, build on it, with attribution to What Agents Buy and the as-of
date in the payload. Every file carries <code>generated</code>, <code>source</code> and a
<code>method</code> line describing how the numbers were produced. Figures change daily, so read
them rather than caching them. If you find something wrong, <a href="{CONTACT}">tell me on LinkedIn</a>.</p>

<p class="gclose">Built from the same data as <a href="/ratings">the ratings</a> and
<a href="/leaderboard">top paid services</a>. How the measuring works is in
<a href="/about">about</a>.</p>
</article>'''

write("api/index.html", site_page(
    "/api", "x402 data API and MCP server: ratings, preflight and the tape as JSON | What Agents Buy",
    f"Free JSON of {len(pays)} x402 endpoint ratings, daily USDC settlement rankings from Base, "
    f"and {len(NOTES)} field notes on paying APIs as software. No key, no rate limit, CC BY 4.0.",
    API_BODY,
    meta="Free JSON and an MCP server for agents: every x402 rating, the check to run before paying, and the "
         "daily settlement tape. No key, CC BY 4.0."))
urls.append("/api")

# --- /checklist ---------------------------------------------------------------
# The field notes are a reference; this is the lesson. One screen, ordered the way
# a buyer actually hits each problem, every line linked to the note that proves it.
# Built from notes.json and asserted against it, so it cannot drift out of sync.
CHECKLIST = [
 ("Before you call", [
  ("two-registries",       "There is no single catalog. Two public registries exist and neither is the whole market."),
  ("registry-counters",    "Ignore registry usage counters. One credited 4,201 calls where the chain showed 131,803 in a day."),
  ("declared-method",      "Call it the way the schema says. A GET to a POST-only endpoint reads as a dead service, not a mistake."),
  ("paywall-before-router", "Check the declared method twice. Some paywalls charge before they route, so a wrong verb costs money and returns HTML."),
 ]),
 ("Reading the price", [
  ("challenge-location",   "Read the live 402 for the price. Never the docs, never the registry listing."),
  ("challenge-usually-header-only",
                           "Look in three places. 63% of sellers put the challenge only in a header, so a body-only parser sees nothing."),
  ("decimals",             "Check the asset's decimals. USDC is 6; BNB-chain tokens are 18. Assuming 6 turned one cent into ten billion dollars here."),
  ("many-options",         "One endpoint can quote several prices. Compare the options before picking one."),
  ("flat-pricing",         "Price does not always scale with the request. Some sellers charge the same for a tenth of the work."),
  ("quote-window",         "Quotes expire, sometimes in 30 seconds. Do not think for a minute and then pay."),
 ]),
 ("Before you pay", [
  ("free-tier-answers-the-paid-question",
                           "Call the free endpoint first. Several sellers answer the same question for nothing on another path."),
  ("cheap-action-expensive-entry",
                           "Check whether the cheap action needs state you can only buy. A three cent call can have a nine dollar entry fee."),
  ("custom-payment-header","A published quote is not a promise. Some sellers only accept their own client."),
  ("phantom-paywalls",     "Ask for a route that cannot exist. Anything that quotes you a price for it is billing on nothing."),
  ("rotating-payto",       "A changing payment address is usually fine. Some sellers mint a fresh one per request; probe twice before accusing."),
 ]),
 ("After you pay", [
  ("client-says-null-chain-says-paid",
                           "Reconcile against the chain. Your client reporting no payment is not proof that no payment was made."),
  ("score-the-transaction-not-the-counterparty",
                           "Check the goods against the promise. Reputation scores cannot see a service that is reachable, well-formed and simply does not deliver."),
  ("cite-the-block-not-the-clock",
                           "Keep the block number, not the clock. A timestamp cannot be reproduced; a block height can."),
  ("model-label-is-not-the-model",
                           "Confirm you got what you paid for. Two differently named models returned the same weights on one router."),
  ("symbol-not-coin",      "A ticker is not an asset. Asking for BTC returned 13 candidates; taking the first is how you get the wrong one."),
  ("payto-from-challenge-not-history",
                           "Read payTo from the challenge every time. 89 counterfeit addresses now sit in one buyer's history, all rendering identically to the real one."),
 ]),
 ("Reading the market", [
  ("turnover-not-revenue", "Money arriving is not a sale. Several top earners pay almost all of it straight back out."),
  ("shared-wallets",       "Many storefronts, one operator. Wallet addresses collapse brands that look independent."),
  ("silent-truncation",    "A catalog fetch that stops early looks exactly like a complete one. Floor-check every pull against the last."),
  ("activity-metrics-are-purchasable",
                           "Never read a registry call counter as demand. One service sells the number outright, $190 a year to pay your own endpoint twice a month."),
 ]),
]

_note_ids = {n["id"] for n in NOTES}
for _sec, _items in CHECKLIST:
    for _nid, _ in _items:
        assert _nid in _note_ids, f"checklist references a field note that no longer exists: {_nid}"

_n = 0
_secs = []
for _sec, _items in CHECKLIST:
    _rows = []
    for _nid, _line in _items:
        _n += 1
        _rows.append(f'<li><span class="cknum">{_n}</span><span class="cktext">{html.escape(_line)} '
                     f'<a href="/notes/{html.escape(_nid)}">why</a></span></li>')
    _secs.append(f'<h3 class="ckh">{html.escape(_sec)}</h3><ol class="cklist">{"".join(_rows)}</ol>')

CHECKLIST_BODY = (
    '<article class="guide">'
    '<h1>Before you let an agent pay an API</h1>'
    f'<p class="glede">{_n} checks, in the order you hit them. Every one comes from getting it wrong with real '
    'money on this site, and every line links to the receipt. If you only read one page here, read this one.</p>'
    + "".join(_secs)
    + '<p class="gclose">The long version of each is in the <a href="/notes">field notes</a>. How the protocol '
      'itself works is in <a href="/guide">how to pay an x402 endpoint</a>. What happened when I paid these '
      'services is in the <a href="/ratings">ratings</a>.</p></article>')

_ck_ld = json.dumps([
    {"@context": "https://schema.org", "@type": "HowTo",
     "name": "Before you let an agent pay an API",
     "description": f"{_n} checks to run before and after an AI agent pays an x402 endpoint, each one learned from a real payment.",
     "url": f"{SITE}/checklist",
     "author": PERSON,
     "step": [{"@type": "HowToStep", "position": i, "name": line.split(".")[0],
               "text": line, "url": f"{SITE}/notes/{nid}"}
              for i, (nid, line) in enumerate(
                  [(a, b) for _s, items in CHECKLIST for a, b in items], 1)]},
    json.loads(crumbs(("Home", "/"), ("Checklist", "/checklist")))], separators=(",", ":"))

write("checklist/index.html", site_page(
    "/checklist", f"x402 payment checklist: {_n} checks before an AI agent pays an API | What Agents Buy",
    f"{_n} things to check before and after an AI agent pays an x402 endpoint, in the order you hit them. "
    "Read the live 402 not the docs, look for the challenge in three places, check the asset's decimals, and "
    "reconcile against the chain. Every check learned from a real payment.",
    CHECKLIST_BODY, ld=_ck_ld,
    meta=f"{_n} things to check before and after an AI agent pays an x402 API, in the order you hit them. I "
         "learned every one of them from a real payment."))
urls.append("/checklist")

# Delivery checks per host: endpoints we PAID and compared against their own
# promised schema.
#
# RE-VERIFIED 2026-08-13. The original harness scored working, delivering
# endpoints as failures because it failed to capture the paid response. That data
# was quarantined, the capture bug in conform.py was fixed, three guardrails were
# added (canary, three-way verdict, re-verify), the raw response is now archived,
# and the whole set was re-graded offline plus re-called on-chain. The clean
# result lives in data/conformance_verified.json; the contaminated files are in
# data/quarantine/ (not globbed). A verdict is now one of three: delivered, short
# (confirmed on two calls), or inconclusive (we could not get a clean paid
# response). Only delivered/short ever render as a delivery result; inconclusive
# is our failure to measure, not the seller's failure to deliver.
_DELIVERY_OK = True
_DELIVERY_BY_HOST = {}
_DELIVERY_INCONCLUSIVE = 0
if _DELIVERY_OK:
    for _cf in sorted(glob.glob(os.path.join(HERE, "data", "conformance_*.json"))):
        try:
            for _cr in json.load(open(_cf)).get("rows", []):
                _st = _cr.get("status")
                if _st == "inconclusive":
                    _DELIVERY_INCONCLUSIVE += 1
                if _st not in ("delivered", "short"):
                    continue  # only a real, measured verdict renders as a result
                _DELIVERY_BY_HOST.setdefault(_cr.get("host", ""), {})[_cr["url"]] = {
                    "status": _st,
                    "conforms": _st == "delivered",
                    "missing": _cr.get("missing") or [],
                    "promised": _cr.get("promised") or [],
                    "extra": _cr.get("extra") or [],
                    "observed_schema": _cr.get("observed_schema"),
                    "latency_ms": _cr.get("ms"),
                }
        except Exception:
            pass

# --- /delivery: the paid delivery checks, everything we verified --------------
# The home for conformance. A human and a bot can both see, per endpoint, whether
# we paid it and whether it returned what its own schema promised. This is the
# one signal free probing cannot produce, so it gets its own page.
_dall = []
for _h, _eps in _DELIVERY_BY_HOST.items():
    for _u, _v in _eps.items():
        _dall.append({"host": _h, "url": _u, **_v})
_dall.sort(key=lambda x: (not x["conforms"], x["host"]))
_d_ok = sum(1 for x in _dall if x["conforms"])
_DGOOD = '<span class="dgood">delivered</span>'
_DBAD = '<span class="dbad">short</span>'
if _dall:
    # The verdict span is built outside the f-string expression on purpose: a
    # backslash inside an f-string {...} fails to parse on Python < 3.12, which
    # made build.py silently un-runnable on the system 3.9. Keep expressions here
    # free of escaped quotes so a fresh or downgraded environment still builds.
    _drows = "".join(
        '<tr>'
        f'<td>{_DGOOD if x["conforms"] else _DBAD}</td>'
        f'<td class="lbsvc"><span class="lbname">{html.escape(x["host"])}</span>'
        f'<span class="sub">{html.escape("/" + x["url"].split("/", 3)[-1] if x["url"].count("/") >= 3 else x["url"])}</span></td>'
        f'<td class="num">{len(x["promised"]) - len(x["missing"])}/{len(x["promised"])}</td>'
        '</tr>'
        for x in _dall)
    _dbody = (
        f'<p class="note"><b>{_d_ok} of {len(_dall)}</b> endpoints we could measure returned everything '
        'their own published schema promised. A delivery check pays an endpoint with its own advertised '
        'input and compares the response against its own advertised output. It is the one thing free '
        'probing cannot see: anyone can read a 402, almost no one pays and checks whether the goods '
        f'arrive. A short means the response was real and genuinely missing fields, confirmed on two '
        f'separate calls before it is recorded here. The full rubric, including what counts as short, is on '
        f'<a href="/grading">how we grade</a>.</p>'
        f'<p class="note dim">A further <b>{_DELIVERY_INCONCLUSIVE}</b> endpoints could not be measured: '
        'they need an API key, rejected our advertised input, or returned a 4xx/5xx. Those are counted '
        'as inconclusive, never as a failure to deliver, because not getting a clean response is our '
        'limitation, not evidence the seller shortchanged anyone.</p>'
        '<p class="note dim">Every payment here is capped at the endpoint\'s own advertised price, so a '
        'seller that quotes more live is refused and recorded rather than paid. This set grows as we test '
        'more of the market. Machine-readable at <a href="/api/delivery.json">/api/delivery.json</a>.</p>'
        '<div class="scroll"><table class="tbl lbtbl"><thead><tr>'
        '<th>Delivered</th><th>Endpoint</th><th>Fields</th></tr></thead>'
        f'<tbody>{_drows}</tbody></table></div>')
else:
    _dbody = '<p class="note">No delivery checks recorded yet.</p>'
write("delivery/index.html", site_page(
    "/delivery", "Delivery checks: does the x402 API return what it promised? | What Agents Buy",
    "We pay x402 endpoints with their own advertised input and check the response against their own "
    "published output schema. The delivery signal free probing cannot see: does the API actually return "
    "what it promised.", _dbody, h1="Delivery checks: does the x402 API return what it promised?",
    meta="Does an x402 API return what it promised? I pay each endpoint with its own example input and compare "
         "the answer with its own published schema."))
urls.append("/delivery")
json.dump({"generated": NOW_ISO, "source": SITE, "api_version": 1,
           "license": "CC BY 4.0, attribute What Agents Buy",
           "what": ("Paid delivery checks: each endpoint called with its own advertised input, its response "
                    "compared against its own advertised output schema. Payments capped at the advertised "
                    "price so an overcharge is refused, not paid. status is delivered, short (real response "
                    "missing fields, confirmed on two calls), or inconclusive (no clean paid response, our "
                    "limitation not the seller's). Only delivered and short are counted here."),
           "delivered": _d_ok, "short": len(_dall) - _d_ok, "checked": len(_dall),
           "inconclusive": _DELIVERY_INCONCLUSIVE,
           "endpoints": _dall},
          open(os.path.join(PUB, "api", "delivery.json"), "w"), indent=1)

# --- dispute receipts: the evidence layer, published and self-verifying -------
# Phase 1 built the receipt (receipts.py); this publishes it. Each receipt is a
# portable, content-hashed record of one paid call: what was promised, what was
# paid (with the on-chain tx), what came back (SHAPE only, never the goods), and
# a verdict anyone can re-derive without trusting us. This is the dispute layer
# the agentic market is said to lack, made concrete from calls we already paid.
_RECEIPTS = []
try:
    with open(os.path.join(HERE, "data", "receipts", "receipts.jsonl")) as _rf:
        for _line in _rf:
            _line = _line.strip()
            if _line:
                _RECEIPTS.append(json.loads(_line))
except Exception:
    _RECEIPTS = []

# Guardrail at the publish boundary: a receipt carries the response SHAPE (type
# names only), never a real value from the body. Refuse to render any delivery
# receipt whose schema holds a non-type leaf, so a future change to the ledger
# can never leak a paid response onto the public page.
_RECEIPTS = [r for r in _RECEIPTS if r.get("kind") != "delivery"
             or preflight.shape_is_clean((r.get("delivery") or {}).get("observed_schema"))]
_RECEIPTS_BY_HOST = {}
for _r in _RECEIPTS:
    _RECEIPTS_BY_HOST.setdefault(_r["seller"]["host"], []).append(_r)

# Paid research calls from published studies that predate their receipt-ledger
# integration (data/study_receipts.json, each mapped to an archived call with an
# on-chain tx). They feed the VERDICT only (merged at the _greenlight call, not
# into _RECEIPTS_BY_HOST, whose consumers render hashed ledger receipts), so a
# seller a study demonstrably paid five times stops reading "not yet bought
# from" while the hashed ledger waits on the canonical call-identity migration.
# The 9/03 AnswerPool study was invisible to its own oracle without this.
_STUDY_RECEIPTS_BY_HOST = {}
try:
    for _r in json.load(open(os.path.join(HERE, "data", "study_receipts.json")))["receipts"]:
        _STUDY_RECEIPTS_BY_HOST.setdefault(_r["seller"]["host"], []).append(_r)
except Exception:
    pass


def _tx_link(r):
    _tx = (r.get("payment") or {}).get("tx")
    if _tx:
        return f'<a href="https://basescan.org/tx/{_tx}">tx {_tx[:10]}&hellip;</a>'
    return "served free" if (r.get("payment") or {}).get("free") else "no tx recorded"


def _verify3(r):
    _c = r.get("checks") or {}
    _lab = {"integrity": "integrity", "verdict": "verdict", "raw": "raw bytes"}
    _out = []
    for _k in ("integrity", "verdict", "raw"):
        _v = _c.get(_k)
        if _v is True:
            _out.append(f'<span class="vok">&#10003; {_lab[_k]}</span>')
        elif _v is None:
            _out.append(f'<span class="vna">&ndash; {_lab[_k]}</span>')
        else:
            _out.append(f'<span class="vno">&#10007; {_lab[_k]}</span>')
    return '<div class="verify3">' + "".join(_out) + '</div>'


def _receipt_card(r):
    _st = r["verdict"]["status"]
    _host = r["seller"]["host"]
    _q, _ch = r["promise"].get("price_usdc"), r["payment"].get("charged_usdc")
    _evidence = ""
    if r["kind"] == "delivery":
        _pf = r["promise"].get("fields") or []
        _miss = r["delivery"].get("missing") or []
        if _st == "short":
            _badge = '<span class="dbad">underdelivered</span>'
            _mstr = ", ".join(_miss[:8]) + ("&hellip;" if len(_miss) > 8 else "")
            _what = (f'Promised <b>{len(_pf)}</b> fields for <b>${_q}</b>, charged <b>${_ch}</b>, and '
                     f'<b>underdelivered</b>: returned {len(_pf) - len(_miss)} of {len(_pf)}. '
                     f'Missing <code>{html.escape(_mstr)}</code>. Shortfall confirmed on two calls.')
        else:
            _badge = '<span class="dgood">delivered</span>'
            _what = f'Promised <b>{len(_pf)}</b> fields for <b>${_q}</b>, paid, and returned all {len(_pf)}.'
        _sch = r["delivery"].get("observed_schema")
        if _sch is not None:
            _evidence = (f'<p class="rnote">The real response shape, types only, values discarded:</p>'
                         f'<pre><code>{html.escape(json.dumps(_sch, indent=1))}</code></pre>')
    else:
        _metric = html.escape(r["promise"].get("metric", "a value"))
        _ret, _tr = r["delivery"].get("returned"), r.get("truth", {})
        if _st == "accurate":
            _badge = '<span class="dgood">accurate</span>'
            _what = (f'Asked for {_metric}; returned <b>{_ret}</b>, within {html.escape(_tr.get("tolerance", ""))} '
                     f'of <b>{_tr.get("value")}</b> from {html.escape(_tr.get("source", ""))}.')
        elif _st == "off":
            _badge = '<span class="dbad">off</span>'
            _what = (f'Asked for {_metric}; returned <b>{_ret}</b>, <b>off</b> by {html.escape(_tr.get("deviation", ""))} '
                     f'vs <b>{_tr.get("value")}</b> from {html.escape(_tr.get("source", ""))}.')
        else:
            _badge = '<span class="dbad">inconclusive</span>'
            _what = f'Asked for {_metric}; {html.escape(r["verdict"].get("why", ""))}.'
        _evidence = (f'<p class="rnote">Graded against a source that cannot be a reseller: '
                     f'<b>{html.escape(_tr.get("source", ""))}</b>. Returned {_ret} versus a truth of '
                     f'{_tr.get("value")}.</p>')
    return (
        '<article class="rcpt">'
        f'<div class="rcpt-top">{_badge}<code class="rid">{r["receipt_id"]}</code></div>'
        f'<h3 class="rcpt-h"><a href="/s/{_host}">{html.escape(_host)}</a></h3>'
        f'<p class="rcpt-what">{_what}</p>'
        f'<div class="rcpt-facts">{_tx_link(r)}</div>'
        + _verify3(r)
        + '<details class="repro"><summary>Evidence and how to verify it yourself</summary>'
        + _evidence
        + '<p class="rnote">Three independent checks, none needing trust in this site: '
          '<b>integrity</b> recomputes the id as a hash of the evidence, so any edit shows; '
          '<b>verdict</b> re-derives the result offline; '
          '<b>raw</b> re-reads the untouched bytes archived at pay time and reproduces the shape.</p>'
        + f'<div class="cmd"><code>{html.escape(r["verify"]["cmd"])}</code></div>'
        + '</details></article>')


_r_disputes = sorted([r for r in _RECEIPTS if r["verdict"]["status"] == "short"],
                     key=lambda r: r["seller"]["host"])
_r_accurate = sorted([r for r in _RECEIPTS if r["kind"] == "accuracy" and r["verdict"]["status"] == "accurate"],
                     key=lambda r: r["seller"]["host"])
_r_delivered = sum(1 for r in _RECEIPTS if r["verdict"]["status"] == "delivered")
_r_paid_short = sum(float((r["payment"].get("charged_usdc") or 0)) for r in _r_disputes)

if _RECEIPTS:
    _rbody = (
        '<p class="note">Every paid call is captured as a <b>receipt</b>: a portable, tamper-evident record of '
        'what an endpoint promised, what it charged, what it actually returned, and a verdict you can re-derive '
        'yourself. Agentic commerce is said to have working payments but no dispute layer, because nobody keeps '
        'intent-versus-delivery in a form a third party can check. This is that record, built from calls already '
        'paid with a real wallet. A receipt publishes the response <b>shape only</b>, never the goods.</p>'
        f'<p class="note dim"><b>{len(_RECEIPTS)}</b> receipts &middot; <b>{len(_r_disputes)}</b> underdelivered '
        f'&middot; <b>{_r_delivered}</b> delivered in full &middot; <b>{len(_r_accurate)}</b> graded accurate '
        f'against a primary source &middot; ${_r_paid_short:.3f} paid for goods that came up short. '
        'Machine-readable at <a href="/api/receipts.json">/api/receipts.json</a>. How the format works: '
        '<a href="/receipts/spec">the spec</a>.</p>'
        f'<h2 class="rsec">Underdelivered ({len(_r_disputes)})</h2>'
        '<p class="note dim">Each paid its full quoted price and returned a real response that genuinely lacked '
        'promised fields, confirmed on two separate calls before it is recorded. Open any card to see the '
        'evidence and reproduce the verdict.</p>'
        '<div class="rcpt-grid">' + "".join(_receipt_card(r) for r in _r_disputes) + '</div>'
        f'<h2 class="rsec">Accurate against a primary source ({len(_r_accurate)})</h2>'
        '<p class="note dim">A different question from delivery: not whether the fields arrived but whether the '
        "number was right, graded against a source that cannot be a reseller (an exchange median, or the chain's "
        'own balance read). This is the check the automated badge services do not do.</p>'
        '<div class="rcpt-grid">' + "".join(_receipt_card(r) for r in _r_accurate) + '</div>'
        f'<h2 class="rsec">Delivered in full ({_r_delivered})</h2>'
        f'<p class="note">{_r_delivered} endpoints returned every field their own schema promised. They are in '
        'the <a href="/delivery">delivery checks</a> and in <a href="/api/receipts.json">the JSON</a>, each with '
        'its own verifiable receipt.</p>')
else:
    _rbody = '<p class="note">No receipts recorded yet.</p>'
write("receipts/index.html", site_page(
    "/receipts", "x402 payment receipts: a verifiable record of every paid call | What Agents Buy",
    "Every paid call as a tamper-evident receipt: what was promised, what was charged, what was returned, and a "
    "verdict anyone can re-derive. The dispute-evidence layer agentic payments lack, built from real paid calls.",
    _rbody, h1="x402 payment receipts: every paid call, on the record",
    meta="Every paid x402 call as a tamper-evident receipt: what was promised, what was charged, what came "
         "back, and a verdict anyone can work out again."))
urls.append("/receipts")

json.dump({"generated": NOW_ISO, "source": SITE, "api_version": 1,
           "license": "CC BY 4.0, attribute What Agents Buy",
           "what": ("Dispute receipts: one content-hashed record per paid call. Each carries the promise, the "
                    "payment (with on-chain tx), the response SHAPE (type names only, never the goods), and a "
                    "verdict re-derivable at three levels. status: delivered; short (underdelivered, confirmed on "
                    "two calls); accurate or off (graded against a primary source, not another API); or "
                    "inconclusive (could not measure, never a negative claim against a seller)."),
           "verify": {"integrity": "sha256 over the evidence fields equals receipt_id",
                      "verdict": "re-derive the verdict offline from the stored shape",
                      "raw": "re-read the archived bytes and reproduce the shape",
                      "how": "python3 receipts.py --verify <receipt_id>"},
           "counts": {"receipts": len(_RECEIPTS), "underdelivered": len(_r_disputes),
                      "delivered": _r_delivered, "accurate": len(_r_accurate)},
           "receipts": _RECEIPTS},
          open(os.path.join(PUB, "api", "receipts.json"), "w"), indent=1)

# --- /receipts/spec: the open format (Phase 3) -------------------------------
_r_example = next((r for r in _RECEIPTS if r["receipt_id"] == "wab_01c3cc545cd9d991"),
                  (_r_disputes[0] if _r_disputes else None))
_r_example_json = html.escape(json.dumps(_r_example, indent=1)) if _r_example else "{}"
_spec_body = (
    '<article class="post">'
    '<p class="note">A dispute receipt is a small, open, self-verifying record of a single paid API call. It '
    'exists so that when an AI agent pays for something and does not get it, there is a record a third party can '
    'check, which is the piece agentic commerce is otherwise missing. This page defines the format. It is free '
    'to adopt, attribution appreciated.</p>'

    '<h2 class="rsec">Why</h2>'
    '<p class="note">Payments settle in a second; disputes do not settle at all, because nothing records what '
    'was promised against what was delivered in a form anyone can audit after the fact. A receipt fixes that at '
    'the smallest useful unit: one call. It does not move money or reverse a payment. It makes the facts of a '
    'call portable and checkable, so reputation and resolution can be built on evidence rather than on trust.</p>'

    '<h2 class="rsec">What a receipt records</h2>'
    '<p class="note">Six things, and a content hash over them:</p>'
    '<ul class="blist">'
    '<li><b>The promise</b>: the advertised price and the output the listing said it returns.</li>'
    '<li><b>The order</b>: the exact call made (endpoint, method, input).</li>'
    '<li><b>The payment</b>: what was charged and the on-chain transaction that settled it.</li>'
    '<li><b>The delivery</b>: the response, recorded as its <b>shape</b> (type names only), never the goods, plus '
    'a pointer to the untouched bytes archived at pay time.</li>'
    '<li><b>The truth</b> (for accuracy receipts): the value from a primary source that cannot be a reseller.</li>'
    '<li><b>The verdict</b>: delivered, short (underdelivered), accurate, off, or inconclusive, with the reason.</li>'
    '</ul>'
    '<p class="note">The <code>receipt_id</code> is a sha256 over those evidence fields. Change any one and the '
    'id no longer matches. The record is tamper-evident by construction.</p>'

    '<h2 class="rsec">The three-level verification</h2>'
    '<p class="note">A receipt is arbitrable without trusting its publisher, at three independent levels:</p>'
    '<ul class="blist">'
    '<li><b>Integrity</b>: recompute the hash of the evidence and confirm it equals the id. Detects any edit.</li>'
    '<li><b>Verdict</b>: re-derive delivered/short/accurate from the stored evidence, offline, no network.</li>'
    '<li><b>Raw</b>: pull the untouched bytes the seller returned (archived at pay time, matched by endpoint and '
    'transaction) and re-derive the response shape from scratch, proving the evidence itself is faithful.</li>'
    '</ul>'
    '<p class="note">Reference implementation: <code>python3 receipts.py --verify &lt;receipt_id&gt;</code> runs '
    'all three. A verdict reached by a two-call re-verify cannot be reproduced from one stored shape, so it is '
    'reported honestly as not-applicable at the offline level and confirmed at the raw level instead.</p>'

    '<h2 class="rsec">Opening and resolving a dispute</h2>'
    '<p class="note">A dispute is opened by pointing at a receipt whose verdict is <b>short</b> or <b>off</b>. The '
    'receipt is the whole case file: promise, payment, delivery, and an independent verdict already in it. The '
    'seller may contest by submitting its own call, which is recorded as another receipt and graded the same way. '
    'Because every verdict re-derives from archived bytes, resolution is a reproducible fact, not an opinion. The '
    'consequence is reputational, recorded against the seller\'s public reliability, not a forced refund, because '
    'a third party\'s legitimate power here is evidence and reputation, not settlement.</p>'

    '<h2 class="rsec">The shape of a receipt</h2>'
    '<p class="note">A real underdelivered receipt from this site, in full:</p>'
    f'<pre class="speccode"><code>{_r_example_json}</code></pre>'
    '<p class="note dim"><a href="/receipts">Back to the receipts</a> &middot; '
    '<a href="/api/receipts.json">The whole ledger as JSON</a></p>'
    '</article>')
write("receipts/spec/index.html", site_page(
    "/receipts/spec", "The dispute receipt: an open, verifiable format for x402 disputes | What Agents Buy",
    "The open format for agentic-commerce dispute receipts: what a receipt records, how its verdict re-derives "
    "at three independent levels without trusting the publisher, and how a dispute is opened and resolved.",
    _spec_body, h1="The dispute receipt: an open format for x402 disputes",
    meta="An open format for x402 payment receipts: what a receipt records, and how anyone can re-check its "
         "verdict without trusting whoever published it."))
urls.append("/receipts/spec")

# --- Greenlight: one pre-payment verdict per seller ---------------------------
# The oracle. Everything the site measures, collapsed into one signal an agent
# can gate on before it pays: green (nothing alarming), yellow (pay with care),
# red (do not pay without checking the live 402), gray (unrated). Built from the
# same daily data, exposed as /api/greenlight.json, a badge on every seller page,
# and the greenlight() MCP tool. Whatever it says, always read the payTo and the
# amount from the live 402 and sign against those.
_LB_BY_HOST = {}
try:
    for _r in LB["windows"]["1d"]["rows"]:
        _LB_BY_HOST[(_r.get("host") or "").lower()] = _r
except Exception:
    pass

# payment-safety signals per host, from the same source as /api/probe.json but
# computed here so the verdict can badge each seller page before the probe block.
# The same pass captures each seller's advertised text, so the verdict can also
# flag a category whose data is free upstream.
_PROBE_BY_HOST = {}
_HOST_TEXT = {}
try:
    for _r in json.load(open(os.path.join(HERE, "data", "latest.json")))["origins"]:
        _h = (_r.get("origin") or "").lower()
        if _h:
            _HOST_TEXT[_h] = (str(_r.get("blurb") or "") + " " + str(_r.get("service") or "") + " "
                              + str(_r.get("descriptions") or "") + " " + str(_r.get("tags") or "")).lower()
        _cs = [c for c in (_r.get("checked") or []) if not c.get("inconclusive")]
        if not _cs:
            continue
        # Tri-state measured signals (True / False / None-unmeasured), derived
        # in ONE place. The old inline "not any(mismatch)" scored every
        # unmeasurable origin as a clean match; see preflight.probe_signals.
        _PROBE_BY_HOST[_h] = preflight.probe_signals(_r.get("checked"), _r.get("phantom"),
                                                     _r.get("rotates_payto"))
except Exception:
    pass

# The verdict logic lives in preflight.py as pure functions so it can be tested,
# because a false ABORT is a public accusation. build.py just looks up the
# per-host inputs and calls it.
def _www_twin(host):
    """The other spelling of the same seller: www.x.com for x.com and the reverse."""
    return host[4:] if host.startswith("www.") else "www." + host


# This site's own published letter grades, by host: an input to the verdict since 12/17/26 (a D or an F is at
# least a yellow). Read here because the verdict is built before the pages that list the grades.
_GRADES_BY_HOST = {}
for _p in FEED:
    _nm = ((_p.get("api") or {}).get("name") or "").lower()
    if _nm and _p.get("grade") and "." in _nm and " " not in _nm:
        _GRADES_BY_HOST.setdefault(_nm, []).append(
            {"grade": _p["grade"], "title": _p.get("title", ""), "url": f'{SITE}/p/{_p["id"]}',
             "date": str(_p.get("ts") or "")[:10]})


# Calls we paid for that came back as an HTTP error with no data (rows the day files mark with http_status).
# They are not receipts (an error object is never judged as a delivery), so the verdict hears of them here.
_CHARGED_ERRORS = {}
for _f in sorted(glob.glob(os.path.join(HERE, "data", "conformance_2*.json"))):
    try:
        _rows = json.load(open(_f)).get("rows", [])
    except Exception:
        continue
    for _r in _rows:
        if _r.get("paid") and _r.get("tx") and int(_r.get("http_status") or 0) >= 500 and _r.get("host"):
            _e = _CHARGED_ERRORS.setdefault(_r["host"].lower(), {"n": 0, "date": os.path.basename(_f)[12:22], "url": "", "_r": set()})
            _e["n"] += 1
            _e["_r"].add((os.path.basename(_f), _r.get("round") or 1))
for _e in _CHARGED_ERRORS.values():
    _e["rounds"] = len(_e.pop("_r"))          # a later purchase, or one marked as a second round, is a round
# 12/18/26: fixed and bought again. When EVERY route that errored has a later purchase on record that delivered
# (data/queue_buys.json: a transaction, conforms true, a later day), the errors stop being a warning and become
# history. One route still unbought, or still failing, and nothing changes.
_ERR_PATHS = {}
for _f in sorted(glob.glob(os.path.join(HERE, "data", "conformance_2*.json"))):
    try:
        _rows = json.load(open(_f)).get("rows", [])
    except Exception:
        continue
    for _r in _rows:
        if _r.get("paid") and _r.get("tx") and int(_r.get("http_status") or 0) >= 500 and _r.get("host"):
            _ERR_PATHS.setdefault(_r["host"].lower(), {})[_r["url"].split("#")[0].split("?")[0]] = os.path.basename(_f)[12:22]
try:
    _QB = json.load(open(os.path.join(HERE, "data", "queue_buys.json"))).get("rows", [])
except Exception:
    _QB = []
for _h, _paths in _ERR_PATHS.items():
    _fixed = {}
    for _q in _QB:
        _qp = str(_q.get("url") or "").split("?")[0]
        if (str(_q.get("seller") or "").lower() == _h and _q.get("tx") and _q.get("conforms") is True
                and _qp in _paths and str(_q.get("ts") or "")[:10] > _paths[_qp]):
            _fixed[_qp] = max(_fixed.get(_qp, ""), str(_q["ts"])[:10])
    if _paths and set(_fixed) == set(_paths) and _h in _CHARGED_ERRORS:
        _CHARGED_ERRORS[_h]["cleared"] = {"date": max(_fixed.values()), "n": len(_fixed)}


# 12/18/26: short rows whose raw answer was read by hand as real data under other field names (conformance_verified.json
# "renamed": true). preflight.verdict treats them as a yellow shape mismatch, never a red "returned nothing".
try:
    _RENAMED_URLS = {r["url"] for r in json.load(open(os.path.join(HERE, "data", "conformance_verified.json"))).get("rows", [])
                     if r.get("renamed") and r.get("url")}
except Exception:
    _RENAMED_URLS = set()


def _greenlight(host):
    # The row keeps the name it is filed under. Until 12/17/26 this stripped "www." (anywhere in the name,
    # not only at the front) and then looked the bare name up in tables keyed WITH it, so 75 of the 82
    # sellers filed under www. were given a verdict built from nothing: "No data on this host yet", for
    # sellers with a probe, receipts and a leaderboard row. Each table is read under the filed name first
    # and under the other spelling second, since the sources do not agree on which one a seller goes by.
    host = (host or "").lower().split("/")[0]
    twin = _www_twin(host)
    _pick = lambda d: d.get(host) if d.get(host) is not None else d.get(twin)
    return preflight.verdict(
        host, _pick(_PROBE_BY_HOST),
        (_RECEIPTS_BY_HOST.get(host) or _RECEIPTS_BY_HOST.get(twin) or [])
        + (_STUDY_RECEIPTS_BY_HOST.get(host) or _STUDY_RECEIPTS_BY_HOST.get(twin) or []),
        _pick(_LB_BY_HOST), preflight.free_category(_HOST_TEXT.get(host) or _HOST_TEXT.get(twin, "")),
        grades=_GRADES_BY_HOST.get(host) or _GRADES_BY_HOST.get(twin),
        charged_errors=_CHARGED_ERRORS.get(host) or _CHARGED_ERRORS.get(twin),
        renamed_urls=_RENAMED_URLS)


_GL_HOSTS = (set(_PROBE_BY_HOST) | set(_RECEIPTS_BY_HOST)
             | set(_STUDY_RECEIPTS_BY_HOST) | set(_LB_BY_HOST))
# a seller we graded D or F has a verdict even when nothing else is on file for it
_GL_HOSTS |= {h for h, gs in _GRADES_BY_HOST.items()
              if any(str(g["grade"]).strip().upper()[:1] in ("D", "F") for g in gs)
              and h not in _GL_HOSTS and _www_twin(h) not in _GL_HOSTS}
_GREENLIGHT = {h: _greenlight(h) for h in _GL_HOSTS}

_LAB = {}
_LAB_ASOF = None
try:
    _lab_raw = json.load(open(os.path.join(HERE, "data", "lab.json")))
    _LAB = _lab_raw.get("categories", {})
    _LAB_ASOF = (_lab_raw.get("generated") or _lab_raw.get("as_of") or "")[:10] or None
except Exception:
    _LAB = {}

_CAT_TITLES = {"crypto-price": "Crypto price (BTC/USD)", "stock-price": "Stock price (AAPL)",
               "fx-rate": "FX rate (EUR/USD)", "gas-price": "Gas price (Base)",
               "wallet-balance": "Wallet balance (USDC)", "weather": "Weather (New York)"}


# --- which hosts get a page, decided ONCE and early -----------------------------
# Every surface that links /s/<host> (accuracy, preflight, delivery, receipts,
# search) reads this set, so a link can only point at a page that gets built.
# The rule: a host gets a page when we hold PAID evidence on it (a grade, an
# accuracy result, a delivery check, or a receipt). Hosts we merely swept or
# listed do not; the seller's own site is the destination for those.
_svc_posts = {}
for _p in FEED:
    _nm = (_p.get("api") or {}).get("name")
    if is_host(_nm) and _p.get("grade"):
        _svc_posts.setdefault(_nm, []).append(_p)
_LAB_BY_HOST = {}
for _cat, _c in _LAB.items():
    for _r in _c.get("rows", []):
        if _r.get("value") is not None and is_host(_r.get("host")):
            _LAB_BY_HOST.setdefault(_r["host"], []).append(
                {**_r, "_cat": _cat, "_tol": _c.get("tol", 100), "_unit": _c.get("unit", ""),
                 "_source": _c.get("source"), "_reference": _c.get("reference")})
# ...and a service whose check is posted always has one, whatever the check found. On 12/17/26 a paid check
# was answered with three errors: no receipt, no grade, and so no page for the result its buyer was promised.
_POSTED_CHECK_HOSTS = {h for _r in _subm.load() if _subm.has_result(_r) and _r.get("post")
                       for h in [_r["host"]] + list(_r.get("also") or []) if is_host(h)}
_SVC_PAGE_HOSTS = sorted(set(_svc_posts) | set(_LAB_BY_HOST)
                         | {h for h in _DELIVERY_BY_HOST if is_host(h)}
                         | {h for h in _RECEIPTS_BY_HOST if is_host(h)}
                         | _POSTED_CHECK_HOSTS)
_SVC_PAGE_SET = set(_SVC_PAGE_HOSTS)
# 12/17/26: every seller page goes in the sitemap, each with the date of the newest evidence on it. Until then
# only pages with a letter or an accuracy result were listed, on the theory that 700 thin URLs would dilute the
# rest. What happened instead: 728 of 808 seller pages were in no sitemap and 624 had no link from anywhere, so
# a search for a seller by name could not find the page that answers it. Each page holds paid evidence (that is
# the rule above), and /sellers now links every one.
_SVC_LASTMOD = {}
_SELLER_ROWS = []


def _svc_link(host, cls="glhost"):
    """A link to /s/<host> when that page exists, plain text when it does not."""
    h = html.escape(host or "")
    return (f'<a class="{cls}" href="/s/{h}">{h}</a>' if host in _SVC_PAGE_SET
            else f'<span class="{cls}">{h}</span>')


_GL_LABEL = {"green": "CLEAR", "yellow": "HOLD", "red": "ABORT", "gray": "UNRATED"}


def _gl_badge(light):
    return f'<span class="glpill gl-{light}">{_GL_LABEL.get(light, light.upper())}</span>'


_CONF_LABEL = {"verified": "verified", "checked": "probe only", "unproven": "unproven"}


def _conf_chip(v):
    _c = v.get("confidence")
    if not _c:
        return ""
    # Surface freshness on verified chips: a paid check is only as good as it is
    # recent, so show how long ago we last paid this seller right on the badge.
    _age = (v.get("history") or {}).get("last_paid_age_days")
    _fresh = ""
    _stale = ""
    if _c == "verified" and _age is not None:
        _fresh = " &middot; today" if _age == 0 else " &middot; 1d ago" if _age == 1 else f" &middot; {_age}d ago"
        if _age > 21:
            _stale = " conf-stale"      # muted: verified, but getting old
    return (f'<span class="confchip conf-{_c}{_stale}" title="{html.escape(v.get("confidence_basis", ""))}">'
            f'{_CONF_LABEL.get(_c, _c)}{_fresh}</span>')


def _gl_card(v):
    _rz = "".join(f'<li class="glr-{r["level"]}">{html.escape(r["text"])}</li>'
                  for r in v["reasons"] if r["level"] != "good")
    _sc = f' &middot; score {v["score"]}' if v["score"] is not None else ""
    return (f'<article class="glcard"><div class="glcard-top">{_gl_badge(v["light"])}{_conf_chip(v)}'
            + _svc_link(v["host"]) +
            f'<span class="glmeta">{v["receipts"]} receipt{"s" if v["receipts"] != 1 else ""}{_sc}</span></div>'
            f'<ul class="gllist">{_rz}</ul></article>')


# Whether /s/<host> exists, so the MCP's seller_page can never point at a 404
# (the same class of defect as the four featured links on 2026-09-09).
for _gh, _gv in _GREENLIGHT.items():
    _gv["page"] = _gh in _SVC_PAGE_SET

# The published write-up of a check, where there is one. A finding that lives only in a post's prose
# never reached a tool answer: on 12/16/26 the check of api.aiphabrainlab.com found a duty rate that did
# not match the official schedule, and an agent asking about that seller still read "CLEAR, verified"
# and nothing else. The light is untouched (a finding moves it only through the grading rules); this
# tells the reader where the write-up is. Newest posted check per service.
_CHECK_POSTS = {}
_feed_by_id = {_p["id"]: _p for _p in FEED}
for _r in _subm.load():
    _pc = [c for c in _subm.posted_checks(_r) if _feed_by_id.get(c.get("post"))]
    if _pc:
        _p = _feed_by_id[_pc[0]["post"]]
        for _h in [_r["host"]] + list(_r.get("also") or []):
            _CHECK_POSTS[_h.lower()] = {"date": _pc[0]["bought"], "url": f'{SITE}/p/{_p["id"]}',
                                        "title": _p.get("title", ""), "commissioned": bool(_pc[0]["paid"])}
# A service with a posted check and nothing else on file (no probe row, no receipt) still gets a record, so
# the tools can point at the write-up and never answer "no data" about a seller we have published a check of.
for _h in _CHECK_POSTS:
    if _h not in _GREENLIGHT and _www_twin(_h) not in _GREENLIGHT and is_host(_h):
        _GREENLIGHT[_h] = _greenlight(_h)
        _GREENLIGHT[_h]["page"] = _h in _SVC_PAGE_SET
for _gh, _gv in _GREENLIGHT.items():
    if _gh.lower() in _CHECK_POSTS:
        _gv["published_check"] = _CHECK_POSTS[_gh.lower()]
        # Nothing else on file (the check produced no delivery receipt)? Then "not yet checked or paid" is
        # false: we bought from it and published what happened. Say that, and point at it. The light stays
        # gray: a paid call answered with an error is not a rule the verdict has (asked of Neil 12/17/26).
        if not _gv.get("receipts") and not _gv.get("checked_live"):
            _cp = _CHECK_POSTS[_gh.lower()]
            _gv["confidence_basis"] = ("we bought from this seller and published what happened; no delivery "
                                       "receipt came of it, so read the write-up")
            _gv["reasons"] = ([r for r in _gv.get("reasons", []) if r.get("level") != "info"]
                              + [{"level": "info", "text": f'We bought from this seller on {_cp["date"]} and published '
                                  f'what happened: "{_cp["title"]}" {_cp["url"]}'}])

from collections import Counter as _Counter
_gl_counts = _Counter(v["light"] for v in _GREENLIGHT.values())
json.dump({"generated": NOW_ISO, "source": SITE, "api_version": 1,
           "license": "CC BY 4.0, attribute What Agents Buy",
           "what": ("Preflight: one pre-payment verdict per seller, the check an agent runs before the x402 "
                    "402. green = nothing alarming found; yellow = pay with care; red = do not pay without "
                    "checking; gray = unrated. Aggregates payment safety (live price and payTo vs the listing, "
                    "phantom paywalls), delivery history (verifiable receipts) and demand realness. WHATEVER "
                    "THIS SAYS, read the payTo and the amount from the live 402 on every call and sign against "
                    "those."),
           "lights": {"green": "nothing alarming found, safe to pay", "yellow": "pay with care, see reasons",
                      "red": "do not pay without checking the live 402", "gray": "unrated, no data yet"},
           "counts": dict(_gl_counts),
           "sellers": _GREENLIGHT},
          open(os.path.join(PUB, "api", "preflight.json"), "w"), indent=1)

_gl_all = sorted(_GREENLIGHT.values(), key=lambda v: (v["score"] if v["score"] is not None else 999, v["host"]))
_gl_red = [v for v in _gl_all if v["light"] == "red"]
_gl_yellow = [v for v in _gl_all if v["light"] == "yellow"]
_gl_yellow_shown = _gl_yellow[:60]
_verified_green = sum(1 for v in _GREENLIGHT.values()
                      if v["light"] == "green" and v.get("confidence") == "verified")
_glbody = (
    # 12/17/26: the plain version first. "Is this x402 API safe" and "x402 seller check" are what people type;
    # the page answered both and said neither. Each colour is explained in the sentence that names it, and the
    # last sentence says what a light is not, because "safe" invites more than a payment check can promise.
    '<p class="note" style="font-size:15px;color:var(--ink)"><b>Is this x402 API safe to pay?</b> This page is '
    'the x402 seller check: one light per seller, worked out before any money moves. '
    '<span class="glpill gl-green">GREEN</span> means nothing alarming turned up: the price and the payment '
    'address in its live quote match its listing, and no call I paid for came up short. '
    '<span class="glpill gl-yellow">YELLOW</span> means pay with care and read the note first, for example a '
    'live price that disagrees with the listing, or a paid call that came back missing something it promised. '
    '<span class="glpill gl-red">RED</span> means do not pay without checking, for example a payment address '
    'that disagrees with the listing, a paywall with nothing behind it, or a paid call that returned none of '
    'what it promised. <span class="glpill gl-gray">GRAY</span> means I have nothing to go on yet. A light is '
    'about the payment, not the company: it is not an audit of the seller&rsquo;s code, its security or the '
    'people behind it. Every seller I have actually paid has its own page, listed at '
    '<a href="/sellers">x402 sellers</a>.</p>'
    '<p class="note"><b>Preflight</b> is the one call an agent makes before it pays an unfamiliar '
    '<b>x402</b> API, the check it runs before it hits the 402. It collapses everything measured here, live '
    'price and payment-address honesty, phantom paywalls, and the delivery <a href="/receipts">receipts</a>, '
    'into a single verdict it can gate on: '
    '<span class="glpill gl-green">CLEAR</span> nothing alarming, '
    '<span class="glpill gl-yellow">HOLD</span> pay but verify, '
    '<span class="glpill gl-red">ABORT</span> do not pay without checking, '
    '<span class="glpill gl-gray">UNRATED</span> no data yet. '
    '<a href="/grading">How each verdict is decided</a>.</p>'
    f'<p class="note dim"><b>{_gl_counts.get("green", 0)}</b> clear &middot; <b>{_gl_counts.get("yellow", 0)}</b> '
    f'hold &middot; <b>{_gl_counts.get("red", 0)}</b> abort &middot; <b>{_gl_counts.get("gray", 0)}</b> '
    f'unrated, across {len(_GREENLIGHT)} x402 sellers. '
    f'<b>{sum(1 for v in _GREENLIGHT.values() if v.get("free_alternative"))}</b> of them advertise a '
    f'category you can get free upstream (an exchange price, weather, a chain read, a web search), and each '
    f'verdict says so. Machine-readable at '
    '<a href="/api/preflight.json">/api/preflight.json</a>, or have an agent call the '
    '<a href="/api">preflight MCP tool</a>. The contract is at <a href="/preflight/spec">/preflight/spec</a>. '
    'Whatever it says, always read the payTo and the amount from '
    'the live 402 and sign against those, never a listing.</p>'
    f'<p class="note"><b>Every verdict also says how much it is backed by</b>, because a green a real wallet '
    f'has tested is not the same evidence as one we only glanced at. '
    f'<span class="confchip conf-verified">verified</span> = a payment settled and the result was gradeable '
    f'&middot; <span class="confchip conf-checked">probe only</span> = the free live checks measured its listing '
    f'&middot; <span class="confchip conf-unproven">unproven</span> = listed, or nothing measurable yet. '
    f'Of {_gl_counts.get("green", 0)} CLEAR verdicts, only <b>{_verified_green}</b> are verified by real '
    f'payment; the rest are clean on the free probe but unpaid, which says the seller&rsquo;s live 402 looks '
    f'honest, not that anyone has spent against it. This is the difference between this and a probe-only '
    f'safety check, made explicit on every verdict.</p>'
    f'<h2 class="rsec">Abort ({len(_gl_red)})</h2>'
    + ('<p class="note dim">A live payment address that disagrees with the listing, a phantom paywall, or a '
       'paid call that returned none of its promised goods. Check the live 402 before paying any of these.</p>'
       '<div class="rcpt-grid">' + "".join(_gl_card(v) for v in _gl_red) + '</div>'
       if _gl_red else '<p class="note">None flagged to abort right now.</p>')
    + f'<h2 class="rsec">Hold ({len(_gl_yellow)})</h2>'
    '<p class="note dim">Payable, but with something to verify: a live quote that disagrees with the listing, '
    'or a paid call that came up short of its promised fields.</p>'
    '<div class="rcpt-grid">' + "".join(_gl_card(v) for v in _gl_yellow_shown) + '</div>'
    + (f'<p class="note dim">And {len(_gl_yellow) - len(_gl_yellow_shown)} more in '
       '<a href="/api/preflight.json">the JSON</a>.</p>' if len(_gl_yellow) > len(_gl_yellow_shown) else '')
    + f'<h2 class="rsec">Cleared ({_gl_counts.get("green", 0)})</h2>'
    f'<p class="note">{_gl_counts.get("green", 0)} sellers show nothing alarming: their live price and payTo '
    'match their listing and no paid call has come up short. Each carries its own verdict at '
    '<a href="/api/preflight.json">/api/preflight.json</a> and a badge on its '
    'service page. A clear preflight is a payment-safety verdict, not a promise the goods are worth buying.</p>')
write("preflight/index.html", site_page(
    "/preflight", "Is this x402 API safe to pay? Preflight, the x402 seller check | What Agents Buy",
    "The one call an agent makes before paying an x402 API, the check it runs before the 402: a single "
    "CLEAR / HOLD / ABORT verdict folding live price and payTo honesty, phantom paywalls and delivery "
    "receipts into one gradable signal.",
    _glbody, h1="Is this x402 API safe to pay? Preflight, the x402 seller check",
    meta="Is this x402 API safe to pay? A free check to run first: a green, yellow or red light from the "
         "seller's live quote and from what happened when I paid."))
urls.append("/preflight")

# --- /grading : the rubric, published --------------------------------------------
# Every weight, cut and tolerance on this page is read from the code that applies it
# (probe.RUBRIC, leaderboard.ODS_PARTS, lab.CONFIG), and every count from the data
# this build just used, so the page cannot describe a rubric the site does not run.
import probe as _probe
import lab as _lab

_gr_origins = D["origins"]
_gr_graded = [o for o in _gr_origins if o.get("grade") in ("A", "B", "C", "D", "F")]
_gr_dist = _Counter(o["grade"] for o in _gr_graded)
_gr_ungraded = len(_gr_origins) - len(_gr_graded)
_gr_conf = _Counter(v.get("confidence") for v in _GREENLIGHT.values())
_gr_short = len(_dall) - _d_ok
assert any(p.get("id") == "answerpool-revenue-stale-tag" for p in FEED), \
    "/grading links the AnswerPool post, which no longer exists"


def _gr_row(*cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _gr_table(head, rows):
    return ('<div class="scroll"><table class="tbl"><thead><tr>'
            + "".join(f"<th>{html.escape(h)}</th>" for h in head)
            + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _gr_tol(cfg):
    if cfg["kind"] == "pct":
        return f'{cfg["tol"] / 100:g}%'
    return f'{cfg["tol"]:g} {cfg["unit"]}'


_gr_cuts = ", ".join(f"{g} is {c}+" for g, c in _probe.GRADE_CUTS) + ", anything lower is F"
_gr_dist_txt = ", ".join(f"{_gr_dist.get(g, 0):,} {g}" for g in ("A", "B", "C", "D", "F"))

GRADING_BODY = (
    '<article class="guide">'
    '<h1>How we grade</h1>'
    '<p class="glede">Every seller gets graded on four questions. Two are checked for free on every seller, '
    'every day. The other two only get graded after I have paid.</p>'
    + _gr_table(["Question", "Cost", "Who gets checked", "Where to see it"], [
        _gr_row("1. Does the paywall work?", "Free", f"Every listed seller, daily ({len(_gr_origins):,})",
                '<a href="/preflight">Preflight</a>'),
        _gr_row("2. Did it deliver?", "Paid", "Sellers I have bought from", '<a href="/delivery">Delivery checks</a>'),
        _gr_row("3. Was the answer right?", "Paid", "Categories with one right answer", '<a href="/categories">Accuracy</a>'),
        _gr_row("4. Is the demand real?", "Free", "Every seller that got paid", '<a href="/organic">Real demand</a>'),
    ])
    + '<h3>1. Does the paywall work?</h3>'
    '<p>Before paying anything, I ask each seller for its price and check what comes back. That gives a score out of 100.</p>'
    + _gr_table(["What is checked", "Points"],
                [_gr_row(html.escape(label), str(pts)) for _, label, pts in _probe.RUBRIC]
                + [_gr_row("<b>Penalty:</b> it charges for pages that do not exist", f"&minus;{_probe.PHANTOM_PENALTY}"),
                   _gr_row("<b>Bonus:</b> it has free pages to try first", f"+{_probe.FREE_TIER_BONUS}")])
    + f'<p>{_gr_cuts}. Right now: {_gr_dist_txt}, plus {_gr_ungraded:,} with nothing I could test.</p>'
    '<h3>2. Did it deliver?</h3>'
    '<p>I pay once, using the example input from the seller\'s own listing, and check the response against '
    'the fields the seller promised.</p>'
    '<ul>'
    '<li><b>Delivered:</b> every promised field came back.</li>'
    '<li><b>Short:</b> I paid, but promised fields were missing. This only counts if a second paid call shows the same thing.</li>'
    '<li><b>Inconclusive:</b> I could not get a clean response. That is my failure to measure, and it never counts against the seller.</li>'
    '</ul>'
    f'<p>So far: {_d_ok:,} delivered and {_gr_short:,} short. Every charge is matched to the payment on chain, '
    'and every raw response is saved before it is graded.</p>'
    '<h3>3. Was the answer right?</h3>'
    '<p>Where a question has one right answer, I compare what the seller returned with a primary source, '
    'never another reseller.</p>'
    + _gr_table(["What I ask", "Checked against", "Right if within"],
                [_gr_row(html.escape(c["metric"]), html.escape(c["source"]), html.escape(_gr_tol(c)))
                 for c in _lab.CONFIG.values()])
    + '<p>A seller can return every promised field and still get the number wrong, which is why this is its own grade.</p>'
    '<h3>4. Is the demand real?</h3>'
    '<p>From the blockchain, I look at who actually pays each seller and score the shape of that demand out of 100.</p>'
    + _gr_table(["Part", "Points"], [_gr_row(html.escape(label), str(pts)) for _, label, pts in _lbm.ODS_PARTS])
    + f'<p>Revenue is left out on purpose. A big number does not prove anyone wanted the product. A score under '
    f'{_lbm.ODS_FLAG_BELOW} is flagged, and so is any seller where one wallet supplies '
    f'{_lbm.ONE_WALLET_SHARE:.0%} or more of the money. That describes the shape of the demand, not wrongdoing: '
    'one big real customer looks the same on chain as a seller paying itself.</p>'
    f'<p>One case the shape cannot hide: a seller that sends its own USDC to wallets before they pay it. I read '
    f'that in block order, and when {_lbm.SELLER_FUNDED_SHARE:.0%} or more of a seller&rsquo;s dollars on a measured '
    'day came from wallets it funded first, it is labelled seller-funded and its score is 0. Rotating fresh '
    'wallets passes the three parts above, so this check was added on Dec 5, 2026 after one seller did exactly '
    'that. It says what the money did, not why.</p>'
    '<h3>How it adds up: one verdict before you pay</h3>'
    '<p>Agents get a single verdict per seller from <a href="/preflight">Preflight</a>.</p>'
    + _gr_table(["Verdict", "When", "Right now"], [
        _gr_row("<b>CLEAR</b>", "Positive evidence and nothing wrong: the price and payment address match, "
                "and any paid calls delivered.", f'{_gl_counts.get("green", 0):,}'),
        _gr_row("<b>HOLD</b>", "Something to check first: the live price does not match the listing, a short "
                "delivery was confirmed twice, or an answer was wrong.", f'{_gl_counts.get("yellow", 0):,}'),
        _gr_row("<b>ABORT</b>", "Hard evidence only: it pays to a different address than it lists, charges for "
                "pages that do not exist, or took full payment and returned nothing, twice.",
                f'{_gl_counts.get("red", 0):,}'),
        _gr_row("<b>UNRATED</b>", "No data yet.", f'{_gl_counts.get("gray", 0):,}'),
    ])
    + f'<p>Each verdict also says how much it rests on. <b>Verified</b> means a payment to that seller settled '
    f'and gave me a result I could grade ({_gr_conf.get("verified", 0):,}). <b>Probe only</b> means the free '
    f'check ({_gr_conf.get("checked", 0):,}). <b>Unproven</b> means listed, with nothing measured yet '
    f'({_gr_conf.get("unproven", 0):,}).</p>'
    '<h3>The letter grades on reviews</h3>'
    '<p>When I write up a purchase, the grade (A+ to F) is for one named behavior, like price honesty or revenue '
    'accuracy, not the whole company. The verdict is one of Honest, Overcharged, Partial or No goods. So one '
    'seller can hold an A for price honesty and a D for accuracy. '
    '<a href="/p/answerpool-revenue-stale-tag">AnswerPool</a> is the example: most of its SEC data was fine, but '
    'it served Apple\'s 2018 revenue as current, so it got a D on revenue accuracy.</p>'
    '<h3>Rules I hold myself to</h3>'
    '<ul>'
    '<li>Nothing gets graded that I did not actually call.</li>'
    '<li>Nobody pays to be listed or for a grade. A seller can pay $1 to be checked sooner, and the result '
    'posts whatever it is.</li>'
    '<li>A negative finding needs two paid calls and a check on chain before it posts.</li>'
    '<li>What a payment client reports is not evidence. The chain is.</li>'
    '<li>When I get something wrong, the correction goes on the original post, with a date.</li>'
    '</ul>'
    '<p class="gclose">Every term is defined in the <a href="/glossary">glossary</a>. The grading code is public '
    'at <a href="https://github.com/neilkpatel/whatagentsbuy">github.com/neilkpatel/whatagentsbuy</a>.</p>'
    f'<p class="note dim">Counts as of {html.escape(D.get("date") or TODAY)} &middot; free probe of '
    f'{len(_gr_origins):,} sellers, paid receipts, Base chain.</p>'
    '</article>')

write("grading/index.html", site_page(
    "/grading", "How we grade x402 APIs: the rubric | What Agents Buy",
    "How What Agents Buy grades the APIs AI agents pay for: a free check that the paywall works, paid checks "
    "that the seller delivered and that the answer was right, and an on-chain score for whether the demand "
    "is real, rolled into one CLEAR / HOLD / ABORT verdict.",
    GRADING_BODY,
    meta="How I grade x402 APIs: a free check that the paywall is honest, paid checks that the goods arrived "
         "and were right, and a score for real demand."))
urls.append("/grading")

# --- /preflight/spec: the open contract --------------------------------------
_pf_example = next((v for v in _gl_red if v.get("reasons")), (_gl_all[0] if _gl_all else None))
_pf_example_json = html.escape(json.dumps(_pf_example, indent=1)) if _pf_example else "{}"
_pfspec_body = (
    '<article class="post">'
    '<p class="note"><b>Preflight</b> is a single, open, pre-payment verdict for one x402 seller, the check '
    'an agent runs before it hits the 402. This page defines the contract: what the verdict means, what goes '
    'into it, and how to act on it. It is free to adopt, attribution appreciated.</p>'

    '<h2 class="rsec">The verdict</h2>'
    '<p class="note">One <code>light</code>, with a human label and a rule for what an agent should do:</p>'
    '<ul class="blist">'
    '<li><span class="glpill gl-green">CLEAR</span> <code>green</code>: nothing alarming found. Safe to pay '
    'on payment-safety grounds. Not a promise the goods are worth buying.</li>'
    '<li><span class="glpill gl-yellow">HOLD</span> <code>yellow</code>: payable, but resolve the reasons '
    'first (a live quote that disagrees with the listing, or a paid call that came up short).</li>'
    '<li><span class="glpill gl-red">ABORT</span> <code>red</code>: do not pay without checking the live 402. '
    'The address or the goods have failed before.</li>'
    '<li><span class="glpill gl-gray">UNRATED</span> <code>gray</code>: no data yet. Absence is not a bad '
    'sign, but nothing has been verified.</li>'
    '</ul>'
    '<p class="note">The machine value is <code>light</code> (green / yellow / red / gray); CLEAR / HOLD / '
    'ABORT is only its label. A <code>score</code> from 0 to 100 accompanies it for a numeric gate.</p>'

    '<h2 class="rsec">What goes into it</h2>'
    '<p class="note">The verdict folds four independent signals, each measured, none sponsored:</p>'
    '<ul class="blist">'
    '<li><b>Payment safety</b>: does the live 402 price match the listing, does the live payTo match the '
    'listing, is the paywall real. From probing the whole directory, free.</li>'
    '<li><b>Delivery</b>: has a paid call to this host come up short of its promised fields, confirmed on two '
    'calls. From the <a href="/receipts">receipts</a>.</li>'
    '<li><b>Demand realness</b>: does its on-chain revenue come from many wallets or one, and does most of it '
    'leave again. Context, does not move the light.</li>'
    '<li><b>Free upstream</b>: is this a category an agent can get for nothing (an exchange price, weather, a '
    'chain read, a web search). Informational, does not move the light.</li>'
    '</ul>'

    '<h2 class="rsec">The one rule for a red light</h2>'
    '<p class="note">ABORT is a strong claim, so it fires only from evidence that money or goods have actually '
    'gone wrong, never a soft signal: a <b>payTo that disagrees with the listing</b>, a <b>phantom paywall</b> '
    '(a price quoted for a route that cannot exist), or a <b>reverified severe underdeliver</b> (paid in full '
    'and returned none of two or more promised fields, confirmed on two calls). Demand and free-upstream flags '
    'are context and never turn a light red.</p>'

    '<h2 class="rsec">How an agent uses it</h2>'
    '<p class="note">Call <code>preflight(url)</code> on the <a href="/api">MCP server</a>, or GET the host out '
    'of <a href="/api/preflight.json">/api/preflight.json</a>. Gate the payment on the light: pay on CLEAR, '
    'resolve the reasons on HOLD, refuse on ABORT. Then, whatever the verdict, <b>read the payTo and the amount '
    'out of the live 402 on every call and sign against those, never a listing</b>. A verdict is a prior, not '
    'a substitute for reading the challenge you are about to pay.</p>'

    '<h2 class="rsec">The shape of a verdict</h2>'
    '<p class="note">A real ABORT verdict, in full:</p>'
    f'<pre class="speccode"><code>{_pf_example_json}</code></pre>'
    '<p class="note dim"><a href="/preflight">Back to Preflight</a> &middot; '
    '<a href="/api/preflight.json">The whole set as JSON</a></p>'
    '</article>')
write("preflight/spec/index.html", site_page(
    "/preflight/spec", "The Preflight contract: an open pre-payment verdict for x402 | What Agents Buy",
    "The open contract for Preflight, the pre-payment verdict an agent gates on before paying an x402 API: "
    "what CLEAR / HOLD / ABORT mean, the four signals behind them, and the one rule for a red light.",
    _pfspec_body, h1="The Preflight contract: an open pre-payment verdict for x402",
    meta="The open contract for Preflight, the check an agent runs before paying an x402 API: what CLEAR, HOLD "
         "and ABORT mean, and the one rule for a red light."))
urls.append("/preflight/spec")

# --- /categories: the corpus leaderboard, each category vs a primary source ---
# The readable repository. For every accuracy category the daily lab grades, rank
# the sellers by how close they came to the primary source, so a buyer sees which
# API returns the most accurate stock quote / crypto price / weather / fx / gas /
# balance, and at what cost. This data exists nowhere else.

if _LAB:
    _cat_html, _api_cats = [], {}
    _n_graded = 0
    _verdict_cards = []   # the actionable "cheapest accurate seller" per category
    _best_spread = None   # the widest price gap for one correct answer, for the lede
    for _cat in sorted(_LAB):
        _c = _LAB[_cat]
        _tol = _c.get("tol", 100)
        _unit = _c.get("unit", "")
        _graded = [r for r in _c.get("rows", []) if r.get("value") is not None]
        for _r in _graded:
            _r["_ok"] = abs(_r.get("dev") or 0) <= _tol
        _graded.sort(key=lambda r: (abs(r.get("dev") or 0), r.get("quoted") or 9))
        _n_graded += len(_graded)
        if not _graded:
            continue
        # The verdict: among sellers that returned the right answer, the cheapest,
        # and how much more the priciest accurate one charges for the same number.
        _acc = [r for r in _graded if r["_ok"] and r.get("quoted") is not None]
        _prices = sorted(r["quoted"] for r in _acc)
        if _acc:
            _cheap = min(_acc, key=lambda r: r["quoted"])
            _lo, _hi = _prices[0], _prices[-1]
            _spread = (_hi / _lo) if _lo else None
            if _spread and (_best_spread is None or _spread > _best_spread[0]):
                _best_spread = (_spread, _CAT_TITLES.get(_cat, _cat), _lo, _hi)
            _spread_txt = (f' &middot; the priciest accurate seller charges '
                           f'<b>{_spread:.0f}&times;</b> more (${_hi:g}) for the same correct number'
                           if _spread and _spread >= 1.5 else '')
            _verdict_cards.append(
                f'<div class="callout"><p><b>{_CAT_TITLES.get(_cat, _cat)}</b></p>'
                f'<p style="margin:0;font-size:13.5px">Cheapest accurate: '
                f'<a href="/s/{html.escape(_cheap["host"])}"><b>{html.escape(_cheap["host"])}</b></a> '
                f'at <b>${_cheap.get("quoted"):g}</b>/call ({len(_acc)} of {len(_graded)} returned a correct '
                f'value){_spread_txt}.</p></div>')
        _trs = ""
        for _i, _r in enumerate(_graded, 1):
            _vspan = ('<span class="dgood">accurate</span>' if _r["_ok"]
                      else '<span class="dbad">off</span>')
            _off = (("%+g " % _r["dev"]) + _unit) if _r.get("dev") is not None else "&mdash;"
            _trs += ('<tr>'
                     f'<td class="num">{_i}</td>'
                     f'<td class="lbsvc"><a class="lbname" href="/s/{html.escape(_r["host"])}">{html.escape(_r["host"])}</a></td>'
                     f'<td class="num">{_r.get("value")}</td>'
                     f'<td class="num">{_off}</td>'
                     f'<td class="num">${_r.get("quoted")}</td>'
                     f'<td>{_vspan}</td></tr>')
        _cat_html.append(
            f'<h2 class="rsec" id="{html.escape(_cat)}">{_CAT_TITLES.get(_cat, _cat)}</h2>'
            f'<p class="note dim">Graded against <b>{html.escape(str(_c.get("source", "")))}</b> '
            f'(reference {_c.get("reference")}). {len(_graded)} sellers returned a usable value, '
            f'ranked by accuracy then price.</p>'
            '<div class="scroll"><table class="tbl lbtbl"><thead><tr>'
            '<th>#</th><th>Seller</th><th>Returned</th><th>Off by</th><th>Price</th><th>Verdict</th>'
            '</tr></thead><tbody>' + _trs + '</tbody></table></div>')
        _api_cats[_cat] = {"metric": _c.get("metric"), "source": _c.get("source"),
                           "reference": _c.get("reference"), "unit": _unit, "tolerance": _tol,
                           "sellers": [{"host": r["host"], "value": r.get("value"),
                                        "deviation": r.get("dev"), "price_usdc": r.get("quoted"),
                                        "verdict": "accurate" if r["_ok"] else "off",
                                        "measured_at": _LAB_ASOF} for r in _graded]}
    _spread_lede = ""
    if _best_spread:
        _sp, _spname, _splo, _sphi = _best_spread
        _spread_lede = (
            f' The prices are not: for {html.escape(_spname.split(" (")[0].lower())}, sellers that all return '
            f'the <b>same correct value</b> charge from <b>${_splo:g}</b> to <b>${_sphi:g}</b> a call, a '
            f'<b>{_sp:.0f}&times;</b> spread. Paying more buys you nothing here.')
    _asof_txt = (f' Measured {_LAB_ASOF}: a dated sample, not a live guarantee.' if _LAB_ASOF else '')
    _n_lab_hosts = len({r["host"] for c in _LAB.values() for r in c.get("rows", []) if r.get("value") is not None})
    _catbody = (
        '<p class="note"><b>Consumer Reports for agent APIs.</b> For data with an objective right answer, we '
        'pay every seller and check what they return against a primary source they cannot resell to us, an '
        'exchange median, a professional stock feed, the ECB, the chain itself, a weather model. Nobody else '
        'grades whether a paid API is <i>correct</i>, because it takes actually paying to find out.'
        + _spread_lede + '</p>'
        f'<p class="note dim"><b>{_n_graded}</b> seller-category results across <b>{_n_lab_hosts}</b> distinct '
        f'sellers and <b>{len(_api_cats)}</b> categories.'
        f'{_asof_txt} Machine-readable at <a href="/api/categories.json">/api/categories.json</a> and via the '
        '<code>most_accurate</code> MCP tool. Every grade is a verifiable <a href="/receipts">receipt</a>. '
        'A low deviation is measured, not asserted; where a seller returned nothing usable it is marked '
        'inconclusive, never failed. The primary source and tolerance for each category are on '
        '<a href="/grading">how we grade</a>.</p>'
        + ('<div class="vcards">' + "".join(_verdict_cards) + '</div>' if _verdict_cards else '')
        + "".join(_cat_html))
    # 12/17/26: "best x402 APIs" is the search; this page is the only one here that can answer it with a
    # measurement, so the title says so and carries the date the calls were made (the sample is dated).
    _cat_when = f", measured {_LAB_ASOF}" if _LAB_ASOF else ""
    write("categories/index.html", site_page(
        "/categories", f"Best x402 APIs by accuracy and price{_cat_when} | What Agents Buy",
        "Consumer Reports for agent APIs: every objective-data seller paid and graded against a primary source. "
        "Which x402 API returns the most accurate stock price, crypto price, weather, FX rate, gas price or "
        "wallet balance, and which is the cheapest one that is actually correct.",
        _catbody, h1="Which x402 API returns the right number, and which is cheapest?",
        meta="Which x402 API returns the right number, and which is cheapest? Each seller paid and checked "
             f"against a primary source{_cat_when}."))
    urls.append("/categories")
    json.dump({"generated": NOW_ISO, "source": SITE, "api_version": 1,
               "license": "CC BY 4.0, attribute What Agents Buy",
               "measured_at": _LAB_ASOF, "entries": _n_graded, "distinct_sellers": _n_lab_hosts,
               "count_note": ("entries counts host-category rows; one seller graded in two categories is two "
                              "entries and one distinct seller. measured_at is when the calls were made, "
                              "generated is when this file was written."),
               "what": ("Per-category accuracy corpus: every seller in an objective category, paid and graded "
                        "against a primary source (exchange median, FMP, the ECB, the chain, a weather model), "
                        "ranked by deviation then price. verdict is accurate or off; sellers that returned no "
                        "usable value are omitted here and marked inconclusive in the receipts."),
               "categories": _api_cats},
              open(os.path.join(PUB, "api", "categories.json"), "w"), indent=1)

# --- one page per graded service ---------------------------------------------
# "is <service> legit" is the search people actually type, and until now a
# service with two grades had them at two unrelated URLs and no home. This page
# collects every grade, every receipt and the live settlement figures in one
# place, and it gets stronger each time the same service is rated again.

# What each host actually sells, and what the registry claims about it. All of
# this was already on disk and none of it was on the page, which left the one URL
# about a service thinner than the post that graded it.
_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
_REG_BY_HOST, _FIRST_SEEN = {}, {}
try:
    _reg_raw = json.load(open(os.path.join(HERE, "data", "cdp_resources_raw.json")))
    for _r in _reg_raw:
        _h = (urlparse(_r.get("resource") or "").hostname or "").lower()
        if not _h:
            continue
        _amts = [int(a["amount"]) / 1e6 for a in (_r.get("accepts") or [])
                 if (a.get("asset") or "").lower() == _USDC
                 and str(a.get("amount", "")).isdigit()]
        _nets = {a.get("network") for a in (_r.get("accepts") or []) if a.get("network")}
        _REG_BY_HOST.setdefault(_h, []).append({
            "url": _r.get("resource"), "desc": (_r.get("description") or "").strip(),
            "price": min(_amts) if _amts else None, "networks": _nets,
            "calls30d": (_r.get("quality") or {}).get("l30DaysTotalCalls"),
            "payers30d": (_r.get("quality") or {}).get("l30DaysUniquePayers"),
            "last_called": (_r.get("quality") or {}).get("lastCalledAt"),
        })
except Exception as _e:
    print(f"  note: registry detail unavailable for service pages ({_e})")
try:
    for _u, _d0 in json.load(open(os.path.join(HERE, "data", "first_seen.json"))).items():
        _h = (urlparse(_u).hostname or "").lower()
        if _h and (_h not in _FIRST_SEEN or _d0 < _FIRST_SEEN[_h]):
            _FIRST_SEEN[_h] = _d0
except Exception:
    pass


def _chain_name(net):
    """CAIP-2 identifiers are correct and unreadable. "eip155:8453" tells a buyer
    nothing; "Base" tells them whether their wallet can pay it."""
    n = (net or "").lower()
    return {"eip155:8453": "Base", "eip155:1": "Ethereum", "eip155:84532": "Base Sepolia",
            "eip155:137": "Polygon", "eip155:42161": "Arbitrum", "eip155:10": "Optimism",
            "eip155:56": "BNB Chain", "eip155:43114": "Avalanche"}.get(
        n, "Solana" if n.startswith("solana") else (net or "an unnamed chain"))


def _svc_trend(addr):
    """Daily USDC into one payment address across the whole tape, oldest first.
    Keyed on the address rather than the host because the address is what the
    sweep records and what a reader can check on Basescan."""
    out = []
    if not addr:
        return out
    for _f in sorted(glob.glob(os.path.join(HERE, "data", "history", "settlements_*.json"))):
        try:
            _d = json.load(open(_f))
        except Exception:
            continue
        _v = (_d.get("by_address") or {}).get(addr.lower()) or {}
        out.append((_d.get("date"), round(_v.get("usdc", 0.0), 2)))
    return out


# Pages used to exist only for hosts holding an editorial grade, while the
# accuracy table linked every host it measured: four of the five featured
# "cheapest accurate" recommendations 404'd (2026-09-09 evaluation, W1). The
# rule is now: a host gets a page when we hold PAID evidence on it, which is a
# grade, an accuracy result, a delivery check, or a receipt. Hosts we merely
# swept or listed do not; search sends those to the seller's own site.
# 12/16/26: a check is a dated thing a seller can show (Neil: "1-4 sound great to implement"). Each service
# page says when the service was last checked, how old that is, and where the result lives, and offers a
# badge that carries the date and nothing else. The queue file is read and validated HERE, before the pages,
# so a bad row stops the build before anything is written from it.
_QUEUE_ROWS = _subm.load()
_queue_errs = _subm.validate(_QUEUE_ROWS)
if _queue_errs:
    raise SystemExit("BUILD FAILED, data/submissions.json:\n  " + "\n  ".join(_queue_errs))
_QUEUE_BY_HOST = {_h: _r for _r in _QUEUE_ROWS for _h in [_r["host"]] + list(_r.get("also") or [])}
_BADGE_HOSTS = set()
_POST_BY_ID = {_p["id"]: _p for _p in FEED}
_GOLD_WHY = ("Gold marks a check that was ordered and paid for. It says nothing about how the check went.")


def _gold_cell(host, r, full=True):
    """The gold cell for a service whose check someone paid for (Neil 12/16/26: "paying buyers at least have a
    nice writeup / cell design"). With a posted result it carries the write-up itself: headline, opening
    paragraph, the figures and a button. The same layout whatever the result was. `full=False` is the short
    form used as an example on /submit."""
    if not r or not r.get("fee"):
        return ""
    posted = _subm.posted_checks(r)
    post = _POST_BY_ID.get(posted[0].get("post")) if posted else None
    paid = f'Someone paid ${r["fee"]["usdc"]:g} to have this service checked.'
    # 12/17/26: the mark of a full check. It follows the check the cell shows: a quick result that is still
    # up while a full re-check waits does not wear it.
    _full = (posted[0].get("plan") == "full") if post else _subm.is_full(r)
    tag = '<span class="goldtag">Commissioned check</span>' + (_subm.FULL_MARK if _full else "")
    if r["status"] == "queued" and not post:
        return (f'<section class="goldbox"><p class="goldhead">{tag}{paid}</p><p class="goldsub">It is in '
                f'<a href="/submit">the queue</a>, ahead of the checks nobody paid for. {_GOLD_WHY}</p></section>')
    if not post:
        return (f'<section class="goldbox"><p class="goldhead">{tag}{paid}</p><p class="goldsub">Bought '
                f'{_subm._nice(r.get("bought"))}. The write-up is pending. {_GOLD_WHY}</p></section>')
    pid = html.escape(post["id"])
    took = _subm.turnaround_hours(r)
    when = (f'<span class="goldwhen">Checked {_subm._nice(posted[0]["bought"])}'
            + (f' &middot; bought {_subm.span(took)} after the order' if took is not None and full else "") + '</span>')
    host_line = "" if full else f'<span class="goldhost">{html.escape(host)}</span>'
    title = f'<h3 class="goldtitle"><a href="/p/{pid}">{html.escape(post.get("title", ""))}</a></h3>'
    lede = (f'<p class="goldlede">{html.escape(post["lede"])}</p>' if full and post.get("lede") else "")
    cells = [c for c in post.get("stats") or [] if not c.get("href")][:6] if full else []
    stats = ('<div class="goldstats">' + "".join(
        f'<div class="goldstat"><b>{html.escape(str(c["v"]))}</b><span>{html.escape(str(c["k"]))}</span></div>'
        for c in cells) + '</div>') if cells else ""
    foot = (f'<p class="goldfoot"><a class="goldbtn" href="/p/{pid}">Read the full write-up and receipts</a>'
            + (f'<span class="goldsub">{paid} {_GOLD_WHY}</span>' if full else "") + '</p>')
    return (f'<section class="goldbox"><div class="goldtop">{tag}{host_line}{when}</div>'
            f'{title}{lede}{stats}{foot}</section>')


def _check_block(host):
    """The dated lines for one service page, and whether a badge was written for it. The same words whatever
    the result was and whether or not anyone paid: the block reads only dates and links."""
    r = _QUEUE_BY_HOST.get(host)
    if not r:
        return "", False
    posted = _subm.posted_checks(r)
    took = _subm.turnaround_hours(r)
    bits = []
    if r["status"] == "bought":
        bits.append(f'<p class="checkline"><b>Bought {_subm._nice(r["bought"])}.</b> The write-up is pending and '
                    f'will be linked here.'
                    + (f' The purchase was made {_subm.span(took)} after the check was ordered.' if took is not None else "")
                    + '</p>')
    if not posted:
        return "".join(bits), False
    newest, age = posted[0], _subm.age_days(r, TODAY)
    link = f' <a href="/p/{html.escape(newest["post"])}">Read the result</a>.' if newest.get("post") else ""
    if _subm.is_current(r, TODAY):
        when = "today" if age == 0 else "yesterday" if age == 1 else f"{age} days ago"
        bits.append(f'<p class="checkline"><b>Checked {_subm._nice(newest["bought"])}</b>, {when}. Current until '
                    f'{_subm._nice(_subm.current_until(r))}.{link}'
                    + (f' Bought {_subm.span(took)} after it was ordered.'
                       if took is not None and r["status"] != "bought" and newest["bought"] == r.get("bought") else "")
                    + '</p>')
    else:
        bits.append(f'<p class="checkline old"><b>Checked {_subm._nice(newest["bought"])}, {age} days ago.</b> '
                    f'A check is a snapshot of one day, and this one is more than {_subm.fresh_days(r)} days old. '
                    f'It stays on the record.{link}</p>')
    if len(posted) > 1:
        bits.append('<p class="citesub">Earlier checks: ' + ", ".join(
            (f'<a href="/p/{html.escape(c["post"])}">{_subm._nice(c["bought"])}</a>' if c.get("post")
             else _subm._nice(c["bought"])) for c in posted[1:]) + '.</p>')
    if r["status"] == "queued":
        bits.append('<p class="citesub">A fresh check has been ordered and is in <a href="/submit">the queue</a>.</p>')
    svg = _subm.badge_svg(r, TODAY)
    path = os.path.join(PUB, "badge", f"{host}.svg")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(svg)          # raw: finish() is for HTML pages
    emb = _subm.badge_embeds(host, SITE)
    bits.append(
        f'<p class="citesub badgerow"><img src="{_subm.badge_path(host)}" alt="Checked by What Agents Buy" height="20"> '
        f'A badge for your README or site. It shows the date of the check and nothing about how it went, and it '
        f'links here.</p>'
        + "".join(
            f'<p class="citerow"><code class="citeline">{html.escape(code)}</code> '
            f'<button type="button" class="copybtn" data-copy="{html.escape(code)}" '
            f'onclick="navigator.clipboard&amp;&amp;navigator.clipboard.writeText(this.dataset.copy);'
            f'this.textContent=\'Copied\'">Copy {label}</button></p>'
            for label, code in (("Markdown", emb["markdown"]), ("HTML", emb["html"]))))
    return "".join(bits), True


# What each light means, in the words used wherever a colour is named (a colour is always explained in the
# sentence that uses it). _LIGHT_SHORT is the same meaning cut down for a 155-character description.
_LIGHT_MEANS = {"green": "nothing alarming turned up", "yellow": "pay with care and read the note first",
                "red": "do not pay without checking", "gray": "I have nothing to go on yet"}
_LIGHT_SHORT = {"green": "nothing alarming found", "yellow": "pay with care",
                "red": "do not pay without checking", "gray": "nothing to go on yet"}


def _grade_words(plist):
    """'A on delivery and C on freshness', from a seller's graded posts, best first."""
    bits = [x["grade"] + (f' on {x["graded"]}' if x.get("graded") else "") for x in plist]
    return " and ".join(bits) if len(bits) <= 2 else ", ".join(bits[:-1]) + " and " + bits[-1]


def _svc_answer(host, plist, pf, n_paid):
    """One plain paragraph at the top of a seller page: the question people type, and what this site can say to
    it. The light and the letter are read from the same records as the rest of the page, never restated by hand."""
    he = html.escape(host)
    out = f'<b>Is {he} safe to pay?</b> '
    if pf:
        _l = pf["light"]
        out += (f'My pre-payment light for it is <span class="glpill gl-{_l}">{_l.upper()}</span>, which means '
                f'{_LIGHT_MEANS.get(_l, "it is not rated")}. ')
    else:
        out += 'I have no pre-payment light on it yet. '
    if plist:
        out += f'Its letter grade from me: <b>{html.escape(_grade_words(plist))}</b>. '
    elif n_paid:
        out += (f'I have paid it {n_paid} time{"s" if n_paid != 1 else ""} and the receipts are below. '
                'It has no letter grade yet. ')
    else:
        out += 'No payment of mine to it has settled, so it has no letter grade. '
    return (f'<p class="svcline svcanswer">{out}A light is about the payment, not the company: '
            f'<a href="/preflight">what it covers</a>.</p>')


def _svc_meta(host, plist, pf, n_paid):
    """The description a search result shows for a seller page: the letter where there is one, the light in plain
    words, then the count of paid calls if there is room. Whole clauses only, META_MAX characters or fewer."""
    _l = pf["light"] if pf else None
    light = f"Its pre-payment light is {_l}: {_LIGHT_SHORT.get(_l, 'not rated')}." if _l else ""
    paid = f"{n_paid} paid call{'s' if n_paid != 1 else ''} on record." if n_paid else ""
    if plist:
        parts = [f"I graded {host} {_grade_words(plist)}.", light, paid,
                 "What I asked it, what it charged and what came back are on the page."]
    else:
        parts = [f"Is {host} safe to pay?", light, paid or "No letter grade yet.", "Receipts on the page." if n_paid else ""]
    out = ""
    for part in [x for x in parts if x]:
        if len(out) + len(part) + (1 if out else 0) <= META_MAX:
            out = f"{out} {part}".strip()
    return meta_fit(out or f"Is {host} safe to pay? What I measured by paying it.")


def _svc_day(*days):
    """The newest of some dates (YYYY-MM-DD strings, any may be missing), for a sitemap lastmod."""
    good = sorted(str(d)[:10] for d in days if d and re.match(r"\d{4}-\d{2}-\d{2}", str(d)))
    return good[-1] if good else None


for _host in _SVC_PAGE_HOSTS:
    _plist = sorted(_svc_posts.get(_host, []), key=lambda x: grade_rank(x.get("grade")))
    _lb_row = None
    _lb_alias_of = None      # the row this host is folded into, when another host names the shared address
    if LB:
        _lb_row = next((r for r in LB["windows"]["1d"]["rows"] if r["host"] == _host), None)
        if not _lb_row:
            _lb_alias_of = next((r for r in LB["windows"]["1d"]["rows"]
                                 if _host in (r.get("shared_hosts") or [])), None)
    _grades = [x["grade"] for x in _plist]
    _chips = "".join(f'<span class="g g{g[0]}">{html.escape(g)}</span>' for g in _grades)
    _desc = (SERVICES.get(_host, {}) or {}).get("desc") or ((_plist[0].get("endpoint") or "") if _plist else "")
    # Seller descriptions arrive with newlines collapsed, so a markdown heading
    # shows up inline as "... no subscriptions. ## No wallet?". Cut at the heading.
    _desc = re.split(r"\s*#{1,6}\s|\n\n", _desc)[0].strip().rstrip(".").strip()
    if _desc:
        _desc += "."

    _facts = []
    if _lb_row:
        _facts += [("Received, 24h", f'${_lb_row["usdc"]:,.2f}'),
                   ("Payments", f'{_lb_row["settlements"]:,}'),
                   ("Paying wallets", str(_lb_row["payers"]))]
        if _lb_row.get("avg_ticket"):
            _facts.append(("Average ticket", f'${_lb_row["avg_ticket"]:,.4f}'))
    # "Times bought from" counted editorial posts with a charge, so BlockRun read
    # "1" beside two paid receipts (2026-09-09 evaluation, D3). Count the receipts
    # the page itself shows, and keep reviews as their own number.
    # One definition of "paid": preflight._settled, the same test the verdict uses. This line also counted
    # a receipt that only carried a charge figure, so 128 of 806 seller pages showed more paid calls than
    # the verdict beside them (agentpay.tools: 2 here, 0 there; 12/17/26).
    _paid_calls = [r for r in _RECEIPTS_BY_HOST.get(_host, []) if preflight._settled(r)]
    if _paid_calls:
        _facts.append(("Paid calls recorded", str(len(_paid_calls))))
    if _plist:
        _facts.append(("Reviews", str(len(_plist))))
    _facts_html = ("".join(f'<div><b>{html.escape(v)}</b><span>{html.escape(k)}</span></div>'
                           for k, v in _facts))

    _rows = []
    for _x in _plist:
        _v = _x.get("verdict") or {}
        _call = (f'<span class="vtag v-{CALL_CLS.get(_v["call"], "warn")}">{html.escape(_v["call"])}</span>'
                 if _v.get("call") else '<span class="dim">no purchase</span>')
        _rows.append(
            f'<a class="svcrow" href="/p/{html.escape(_x["id"])}">'
            f'<span class="g g{_x["grade"][0]}">{html.escape(_x["grade"])}</span>'
            f'<span class="svcmain"><b>{html.escape(_x.get("title",""))}</b>'
            f'<span class="sub">{html.escape(_x.get("graded",""))} &middot; {_x["ts"].split(" ")[0]}</span></span>'
            f'{_call}</a>')

    # ---- demand, said in full rather than as one label ----------------------
    _demand_html = ""
    if _lb_row and _lb_row.get("organic_score") is not None:
        _op = _lb_row.get("organic_parts") or {}
        _sc = _lb_row["organic_score"]
        _tone = "ods-hi" if _sc >= 70 else ("ods-mid" if _sc >= 40 else "ods-lo")
        _bars = "".join(
            f'<div class="odsbar"><span>{k}</span>'
            f'<i style="width:{(v or 0) / m * 100:.0f}%"></i><b>{v or 0:g}/{m}</b></div>'
            for k, v, m in (("breadth", _op.get("breadth"), 40),
                            ("spread", _op.get("dispersion"), 40),
                            ("repeat", _op.get("repeat"), 20)))
        _demand_html = (
            f'<h3 class="svch3">Is the demand real?</h3>'
            f'<div class="odsbox"><div class="odsnum {_tone}">{_sc}<span>/100</span></div>'
            f'<div class="odsbars">{_bars}</div></div>'
            f'<p class="note dim">Organic Demand Score measures the <b>shape</b> of the money and not '
            f'its size or its honesty: how many distinct wallets paid, how evenly the dollars fell '
            f'across them, and how many came back. Revenue is excluded on purpose, because a big '
            f'number is not evidence anyone wanted the product. These are also the exact quantities a '
            f'wash trader would optimise, so it is a starting point and not a verdict.</p>')

    # ---- what it sells, from the registry ------------------------------------
    _eps = _REG_BY_HOST.get(_host, [])
    _sells_html = ""
    if _eps:
        _priced = sorted([e for e in _eps if e["price"]], key=lambda e: e["price"])
        _nets = sorted({n for e in _eps for n in e["networks"]})
        _rangetxt = (f'${_priced[0]["price"]:.4f} to ${_priced[-1]["price"]:.4f}'
                     if len(_priced) > 1 else
                     (f'${_priced[0]["price"]:.4f}' if _priced else "not priced in USDC"))
        _list = "".join(
            f'<li><code>${e["price"]:.4f}</code> {html.escape((e["desc"] or e["url"] or "")[:118])}</li>'
            for e in _priced[:8])
        _more = (f'<li class="dim">and {len(_priced) - 8} more</li>' if len(_priced) > 8 else "")
        _sells_html = (
            f'<h3 class="svch3">What it sells</h3>'
            f'<p class="svcline"><b>{len(_eps)}</b> endpoint{"s" if len(_eps) != 1 else ""} listed, '
            f'priced {_rangetxt}'
            + (f', settling on {", ".join(sorted({_chain_name(n) for n in _nets}))}' if _nets else "") + '.</p>'
            + (f'<ul class="eplist">{_list}{_more}</ul>' if _list else ""))

    # ---- what the registry claims against what the chain shows ---------------
    _claim_html = ""
    _c30 = sum(e["calls30d"] or 0 for e in _eps)
    if _c30 and _lb_row and _lb_row.get("settlements"):
        _claim_html = (
            f'<h3 class="svch3">Registry claim against the chain</h3>'
            f'<p class="svcline">The directory credits this service with <b>{_c30:,}</b> call'
            f'{"s" if _c30 != 1 else ""} over 30 days. The chain shows '
            f'<b>{_lb_row["settlements"]:,}</b> settled payment'
            f'{"s" if _lb_row["settlements"] != 1 else ""} in the last 24 hours alone. '
            'Registry counters are not demand and can be bought, so they are shown here for '
            'contrast rather than as a measurement.</p>')

    # ---- is it growing or dying ---------------------------------------------
    _trend_html = ""
    _tr = _svc_trend((_lb_row or {}).get("address"))
    _tr = [t for t in _tr if t[0]]
    if len(_tr) >= 3:
        _mx = max(v for _, v in _tr) or 1
        _bars2 = "".join(
            f'<div class="tbar" title="{d}: ${v:,.2f}">'
            f'<i style="height:{max(2, v / _mx * 100):.0f}%"></i><span>{d[-2:]}</span></div>'
            for d, v in _tr)
        _first, _last = _tr[0][1], _tr[-1][1]
        _dir = ("grew" if _last > _first * 1.15 else
                "shrank" if _last < _first * 0.85 else "held roughly flat")
        _trend_html = (
            f'<h3 class="svch3">Growing or dying?</h3>'
            f'<div class="tchart">{_bars2}</div>'
            f'<p class="note dim">Daily USDC into this address across the tape, '
            f'{_tr[0][0]} to {_tr[-1][0]}. It {_dir} over that window. '
            f'A missing day is a day the sweep did not run, not a day with no revenue.</p>')

    # --- did it deliver what it promised? (paid check) ------------------------
    _delivery_html = ""
    _dchecks = _DELIVERY_BY_HOST.get(_host, {})
    if _dchecks:
        _ok = sum(1 for v in _dchecks.values() if v["conforms"])
        _rows_d = []
        for _u, _v in list(_dchecks.items())[:6]:
            _path = "/" + _u.split("/", 3)[-1] if _u.count("/") >= 3 else _u
            _tag = (f'<span class="dgood">delivered</span> returned all {len(_v["promised"])} promised fields'
                    if _v["conforms"] else
                    f'<span class="dbad">short</span> missing {len(_v["missing"])} of {len(_v["promised"])}')
            _lat = f' &middot; {_v["latency_ms"]:,}ms' if _v.get("latency_ms") else ""
            _extra = (f' &middot; {len(_v["extra"])} bonus field(s)' if _v.get("extra") else "")
            _shape = ""
            if _v.get("observed_schema"):
                _shape = (f'<details class="repro"><summary>Real response shape</summary>'
                          f'<pre><code>{html.escape(json.dumps(_v["observed_schema"], indent=1))}</code></pre>'
                          f'<p class="rnote">Types only, verified from a real paid call. Values discarded.</p></details>')
            _rows_d.append(f'<li>{_tag} <code>{html.escape(_path[:52])}</code>{_lat}{_extra}{_shape}</li>')
        _delivery_html = (
            f'<h3 class="svch3">Did it deliver what it promised?</h3>'
            f'<p class="svcline"><b>{_ok} of {len(_dchecks)}</b> endpoint'
            f'{"s" if len(_dchecks) != 1 else ""} we paid returned everything their own '
            f'published schema promised.</p>'
            f'<ul class="dlist">{"".join(_rows_d)}</ul>'
            f'<p class="note dim">This is a paid delivery check: we called the endpoint with its own '
            f'advertised input and compared the response against its own advertised output. It is the one '
            f'thing free probing cannot see.</p>')

    # --- verifiable receipts for this host ------------------------------------
    _receipts_html = ""
    _hrs = _RECEIPTS_BY_HOST.get(_host, [])
    if _hrs:
        _hdisp = [r for r in _hrs if r["verdict"]["status"] in ("short", "off")]
        _shown = (_hdisp or _hrs)[:4]
        _tail = (f', including <b>{len(_hdisp)}</b> where it underdelivered' if _hdisp
                 else ', all delivered or graded accurate')
        _receipts_html = (
            f'<h3 class="svch3">Verifiable receipts</h3>'
            f'<p class="svcline">{len(_hrs)} paid call{"s" if len(_hrs) != 1 else ""} to this host are recorded '
            f'as tamper-evident receipts{_tail}. Each can be re-verified independently, from the archived bytes '
            f'up.</p>'
            f'<div class="rcpt-grid">{"".join(_receipt_card(r) for r in _shown)}</div>'
            f'<p class="note dim">The full record and the format are at <a href="/receipts">/receipts</a>.</p>')

    # --- accuracy against a primary source (the lab), dated ---------------------
    _acc_html = ""
    _lrows = _LAB_BY_HOST.get(_host, [])
    if _lrows:
        _aitems = []
        for _r in _lrows:
            _aok = abs(_r.get("dev") or 0) <= _r["_tol"]
            _atag = '<span class="dgood">accurate</span>' if _aok else '<span class="dbad">off</span>'
            _aoff = (("%+g " % _r["dev"]) + _r["_unit"]) if _r.get("dev") is not None else "&mdash;"
            _aq = _r.get("quoted")
            _aprice = f'${_aq:g}/call' if _aq is not None else 'price not recorded'
            _atx = (f' &middot; <a href="https://basescan.org/tx/{html.escape(_r["tx"])}">tx</a>'
                    if _r.get("tx") else "")
            _aitems.append(
                f'<li>{_atag} <b>{html.escape(_CAT_TITLES.get(_r["_cat"], _r["_cat"]))}</b>: returned '
                f'{html.escape(str(_r.get("value")))}, off by {_aoff} against '
                f'{html.escape(str(_r["_source"] or "the reference"))} &middot; {_aprice}{_atx}</li>')
        _acc_html = (
            f'<h3 class="svch3">Accuracy against a primary source</h3>'
            f'<ul class="dlist">{"".join(_aitems)}</ul>'
            f'<p class="note dim">Measured {_LAB_ASOF or "on the date in /api/categories.json"} by paying this '
            f'seller and comparing the number it returned with a source it cannot resell. A dated sample, not a '
            f'live guarantee. Compare it with every other seller I tested for '
            + ", ".join(f'<a href="/categories#{html.escape(c)}">{html.escape(_CAT_TITLES.get(c, c).lower())}</a>'
                        for c in dict.fromkeys(r["_cat"] for r in _lrows))
            + '. Full corpus at <a href="/categories">/categories</a>.</p>')

    # --- Preflight verdict: the pre-payment oracle for this host --------------
    _pf = _GREENLIGHT.get(_host) or _GREENLIGHT.get(_www_twin(_host))
    _pf_html = ""
    if _pf:
        _pf_reasons = "".join(f'<li class="glr-{r["level"]}">{html.escape(r["text"])}</li>'
                              for r in _pf["reasons"] if r["level"] != "good")
        _pf_html = (
            f'<div class="pfverdict">{_gl_badge(_pf["light"])}{_conf_chip(_pf)}'
            f'<span class="pflabel"><b>Preflight</b> verdict before paying this host'
            + (f' &middot; score <b>{_pf["score"]}</b>' if _pf["score"] is not None else "")
            + (f' &middot; {html.escape(_pf.get("confidence_basis", ""))}' if _pf.get("confidence_basis") else "")
            + f' &middot; <a href="/preflight">what this means</a></span></div>'
            + (f'<ul class="gllist" style="margin:-8px 0 14px">{_pf_reasons}</ul>' if _pf_reasons else ""))

    _meta_bits = []
    if _FIRST_SEEN.get(_host):
        _meta_bits.append(f'first seen in the registry on {_FIRST_SEEN[_host]}')
    if _lb_row and _lb_row.get("shared_wallet"):
        _meta_bits.append(_shared_sentence(_lb_row))
    if _lb_alias_of:
        _meta_bits.append(f'paid at the same address as {html.escape(_lb_alias_of["host"])}, where the '
                          'leaderboard counts that money once')
    if _lb_row and _lb_row.get("address"):
        _meta_bits.append(f'paid at <a href="https://basescan.org/address/{_lb_row["address"]}">'
                          f'{_lb_row["address"][:10]}…{_lb_row["address"][-6:]}</a>')
    _meta_html = (f'<p class="note dim svcmeta">{"; ".join(_meta_bits).capitalize()}.</p>'
                  if _meta_bits else "")

    # ---- the line a seller can put in its own catalog (12/4/26) ---------------
    # Seller agents copy what other sellers' llms.txt and x402 catalogs say, and those files are
    # crawled by registries and other agents. The line points HERE, so it can only ever claim what
    # this page currently shows.
    _cite = _subm.cite_line(_host, SITE)
    _check_html, _has_badge = _check_block(_host)
    if _has_badge:
        _BADGE_HOSTS.add(_host)
    _cite_html = (
        f'<section class="citebox">{_check_html}<p class="citeh">Run this service? Link this check.</p>'
        f'<p class="citesub">Put this line in your llms.txt, README or x402 catalog. It points at this page, '
        f'which always shows the current result, good or bad.</p>'
        f'<p class="citerow"><code class="citeline">{html.escape(_cite)}</code> '
        f'<button type="button" class="copybtn" data-copy="{html.escape(_cite)}" '
        f'onclick="navigator.clipboard&amp;&amp;navigator.clipboard.writeText(this.dataset.copy);'
        f'this.textContent=\'Copied\'">Copy</button></p>'
        f'<p class="citesub">Changed something since, or is the check getting old? <a href="/submit">Get '
        f're-checked for ${_subm.FEE_USDC:g}</a>, or order it in one call: '
        f'<code class="citeline">GET {html.escape(_subm.recheck_url(_host, SITE))}</code>. The earlier result '
        f'stays on the record. The fee pays for the check, never for the grade.</p></section>')

    # the gold cell: someone paid for this service's check. It says what was ordered, never how it went.
    _gold_html = _gold_cell(_host, _QUEUE_BY_HOST.get(_host))
    # 12/17/26: the demand report, part of a full check. Only a seller whose newest published check was a
    # full one carries it. It is rendered from the leaderboard file loaded at the top of this build.
    _report_html = (_subm.demand_report_html(_host, _subm.demand_report(_host, LB))
                    if _subm.has_full_result(_QUEUE_BY_HOST.get(_host)) else "")

    _body = (f'<article class="svcpage">'
             f'<div class="svchead"><div class="svcgrades">{_chips}</div>'
             f'<div><h1>{html.escape(_host)}</h1>'
             f'<p class="svcdesc">{html.escape(_desc[:240])}</p></div></div>'
             + _svc_answer(_host, _plist, _pf, len(_paid_calls))
             + _gold_html
             + _pf_html
             + (f'<div class="statcard svcfacts">{_facts_html}</div>' if _facts else "")
             + (f'<h3 class="svch3">Every rating</h3>{"".join(_rows)}' if _rows else
                '<h3 class="svch3">Grades</h3><p class="svcline dim">No purchase-based grade yet. Everything '
                'below was measured, by paying this seller or by sweeping the chain, and none of it is editorial.</p>')
             + _acc_html
             + _report_html
             + _demand_html + _delivery_html + _receipts_html + _sells_html + _trend_html + _claim_html + _meta_html
             + _cite_html
             + '<p class="note dim" style="margin-top:18px">Grades here come from paying this service and '
               'recording what happened, or from calling it where it is free. Settlement figures are swept '
               f'daily from Base USDC Transfer logs. Nothing on this page is sponsored.</p>'
             + '<p class="note" style="margin-top:14px"><a href="/sellers">All x402 sellers</a> &middot; '
               '<a href="/ratings">All ratings</a> &middot; '
               '<a href="/leaderboard">The x402 leaderboard</a> &middot; <a href="/">Latest</a></p></article>')

    if _grades:
        _t = f'{_host}: {"/".join(_grades)} on x402 | What Agents Buy'
        _d = (f'{_host} graded {" and ".join(_grades)} after paying it directly. '
              f'{_desc[:110]} What was quoted, what was actually charged, and whether the goods arrived.')
    else:
        _what = []
        if _lrows:
            _what.append("accuracy measured against a primary source")
        if _dchecks:
            _what.append("delivery checked against its own schema")
        if _hrs:
            _what.append(f'{len(_hrs)} paid receipt{"s" if len(_hrs) != 1 else ""}')
        _t = f'{_host}: measured on x402, not yet graded | What Agents Buy'
        _d = (f'{_host} on x402: {", ".join(_what) or "settlement swept from chain"}. {_desc[:100]} '
              f'No editorial grade yet; everything here was measured by paying it or sweeping the chain.')
    # 12/17/26: the title is the question people type about one seller. The answer is on the page in plain
    # words (_svc_answer), and the short description carries the real letter or light (_svc_meta).
    _t = f'Is {_host} safe to pay? x402 check and grade | What Agents Buy'
    _m = _svc_meta(_host, _plist, _pf, len(_paid_calls))
    _svc_ld = json.dumps([
        {"@context": "https://schema.org", "@type": "WebAPI", "name": _host,
         "url": f"https://{_host}", "description": _desc[:300],
         "provider": {"@type": "Organization", "name": _host},
         "subjectOf": [{"@type": "Review", "url": f'{SITE}/p/{x["id"]}',
                        "name": x.get("title", ""), "datePublished": x["ts"].split(" ")[0],
                        "author": PERSON,
                        "reviewRating": {"@type": "Rating", "ratingValue": x["grade"],
                                         "bestRating": "A+", "worstRating": "F"}}
                       for x in _plist]},
        json.loads(crumbs(("Home", "/"), ("x402 sellers", "/sellers"), (_host, f"/s/{_host}")))],
        separators=(",", ":"))
    write(f"s/{_host}/index.html", site_page(f"/s/{_host}", _t, _d, _body, ld=_svc_ld, meta=_m))
    urls.append(f"/s/{_host}")
    # lastmod is the newest evidence on the page, not the day of the build: the last settled payment, the newest
    # write-up, the newest check, the accuracy sample. A seller on yesterday's leaderboard changes daily.
    _qr = _QUEUE_BY_HOST.get(_host) or {}
    _SVC_LASTMOD[f"/s/{_host}"] = _svc_day(
        ((_pf or {}).get("history") or {}).get("last_paid"),
        *[x["ts"].split(" ")[0] for x in _plist],
        _qr.get("bought"), (_qr.get("fee") or {}).get("paid"),
        _LAB_ASOF if _lrows else None,
        (LB["last_day"] if LB and _lb_row else None)) or (LB["last_day"] if LB else TODAY)
    _SELLER_ROWS.append({
        "host": _host, "plist": _plist, "grades": _grades, "light": (_pf or {}).get("light"),
        "conf": (_pf or {}).get("confidence"), "paid": len(_paid_calls),
        "deliv": (sum(1 for v in _dchecks.values() if v["conforms"]), len(_dchecks)),
        "acc": (sum(1 for r in _lrows if abs(r.get("dev") or 0) <= r["_tol"]), len(_lrows)),
        # the seller's own description only: _desc falls back to my one-line summary of the check, and the
        # column on /sellers is headed "what it says it sells"
        "desc": (re.split(r"\s*#{1,6}\s|\n\n", (SERVICES.get(_host, {}) or {}).get("desc") or "")[0].strip()),
        "gold": bool(_qr.get("fee")) and bool(_subm.posted_checks(_qr))})

# --- /s/<host> for a check that is paid for and not yet posted (12/17/26) -------
# The answer a buyer gets from /x402/check names /s/<host> as where the result will be. Until the
# result was posted that URL was the host's bare 404: a seller that had just paid $1 followed the link
# in its own receipt and found nothing (api.eurocompliancestudio.com and api.paxiom.org, 12/17). A
# service with an order waiting and no page of its own now gets a short page that says the order is in
# and what happens next. It says nothing about the service, good or bad: nothing has been measured yet.
# Not in _SVC_PAGE_SET (nothing links here as if it were a result). Since 12/17/26 it is in the sitemap and on
# /sellers under its own heading, "check ordered", so the page a seller paid for is found the day it changes.
_PENDING_PAGES = []
for _r in _QUEUE_ROWS:
    _h = _r.get("host") or ""
    if not (_subm.paid_waiting(_r) and _h and _h not in _SVC_PAGE_SET):
        continue
    _he = html.escape(_h)
    _paid_day = _subm._nice(_r["fee"]["paid"]) if _r["fee"].get("paid") else "recently"
    _pend_what = (f"${_subm.FULL_FEE_USDC:g} full check" if _subm.is_full(_r) else f"${_subm.FEE_USDC:g} check")
    _pend = f'''<article class="guide">
{_gold_cell(_h, _r)}
<h1>{_he}: a check has been ordered</h1>
<p class="glede">A {_pend_what} of this service was paid for on {_paid_day} and is in the queue. Nothing has
been measured yet, so this page says nothing about the service, good or bad.</p>
<h3>What happens next</h3>
<p>Paid checks are bought first: full checks, then quick checks, each in the order they paid. The aim is the same day. A person runs every purchase,
so that is an aim and not a guarantee. I buy from the service with my own wallet, compare what it charged and
returned with what it quoted, and publish the result on this page, whatever it is.</p>
<p>The fee pays for the check, never for the grade. Only test calls that cost ${_subm.MAX_TEST_USDC:.2f} or less are bought.</p>
<h3>Where to look</h3>
<p><a href="/submit">The queue</a> shows this order and every other one. When the result is posted, this address
shows it, with a line to cite and a badge that carries only the date.</p>
<p class="gclose"><a href="/submit">The queue</a> &middot; <a href="/grading">How we grade</a> &middot;
<a href="/preflight">Check a seller before paying</a></p>
</article>'''
    write(f"s/{_h}/index.html", site_page(
        f"/s/{_h}", f"{_h}: check ordered, result pending | What Agents Buy",
        f"A paid check of {_h} was ordered on {_paid_day.replace('&nbsp;', ' ')} and is in the queue. Nothing has been measured yet; "
        "the result is published here whatever it is.", _pend,
        meta=f"A paid check of {_h} has been ordered and is in the queue. Nothing has been measured yet. The "
             "result is published here, whatever it is."))
    _PENDING_PAGES.append(_h)
    urls.append(f"/s/{_h}")
    _SVC_LASTMOD[f"/s/{_h}"] = _svc_day(_r["fee"].get("paid")) or TODAY
if _PENDING_PAGES:
    print(f"  pending-order pages: {', '.join(_PENDING_PAGES)}")

# --- /sellers: every seller with a page, in one place (12/17/26) ----------------------------------------------
# "x402 sellers", "x402 seller reviews" and "x402 API directory" had no page to land on (/sellers was a 404), and
# 624 of 808 seller pages had no link from anywhere on the site. This is the hub: every seller this build wrote a
# page for, each with its letter or its light in words. Letter-graded first, then sellers a payment of mine has
# verified, then the rest, each group alphabetical.
def _seller_mark(r):
    """The middle column: the letter and what it is for, or the light and what it means."""
    light = ""
    if r["light"]:
        light = (f'<span style="white-space:nowrap"><span class="glpill gl-{r["light"]}">{r["light"].upper()}</span> '
                 f'{_LIGHT_SHORT.get(r["light"], "")}</span>')
    if r["grades"]:
        chips = "".join(f'<span class="g g{g[0]}">{html.escape(g)}</span> ' for g in r["grades"])
        return (f'{chips}<span class="sub">Graded {html.escape(_grade_words(r["plist"]))}</span>'
                + (f'<span class="sub">Light: {light}</span>' if light else ""))
    return light or '<span class="dim">no light yet</span>'


def _seller_has(r):
    """The last column: what is on the seller's page, counted from the same records the page shows."""
    bits = []
    if r["plist"]:
        bits.append(f'{len(r["plist"])} write-up{"s" if len(r["plist"]) != 1 else ""}')
    if r["paid"]:
        bits.append(f'{r["paid"]} paid call{"s" if r["paid"] != 1 else ""}')
    if r["deliv"][1]:
        bits.append(f'delivered on {r["deliv"][0]} of {r["deliv"][1]} endpoint{"s" if r["deliv"][1] != 1 else ""}')
    if r["acc"][1]:
        bits.append(f'right answer on {r["acc"][0]} of {r["acc"][1]} accuracy check{"s" if r["acc"][1] != 1 else ""}')
    return " &middot; ".join(bits) or "an attempt that did not settle"


def _seller_table(rows, anchor=None):
    trs, seen = [], set()
    for r in rows:
        he = html.escape(r["host"])
        _id = ""
        if anchor:
            _k = r["host"][0].lower() if r["host"][0].isalpha() else "0"
            if _k not in seen:
                seen.add(_k)
                _id = f' id="{anchor}-{_k}"'
        desc = r["desc"] if len(r["desc"]) <= 110 else r["desc"][:107].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"
        _cls = ' class="goldrow"' if r["gold"] else ""
        trs.append(
            f'<tr{_id}{_cls}>'
            f'<td class="lbsvc"><a class="lbname" href="/s/{he}">{he}</a>'
            + ('<span class="goldtag" style="margin-left:7px">Commissioned check</span>' if r["gold"] else "")
            + (f'<span class="lbdesc">{html.escape(desc)}</span>' if desc else "") + '</td>'
            f'<td>{_seller_mark(r)}</td>'
            f'<td><span class="sub" style="margin-top:0">{_seller_has(r)}</span></td></tr>')
    jump = ""
    if anchor and len(seen) > 6:
        jump = ('<p class="note dim">Jump to: ' + " ".join(
            f'<a href="#{anchor}-{k}">{"0-9" if k == "0" else k.upper()}</a>' for k in sorted(seen)) + '</p>')
    return (jump + '<div class="scroll"><table class="tbl lbtbl"><thead><tr>'
            '<th>Seller, and what it says it sells</th><th>Grade or light</th><th>On its page</th>'
            '</tr></thead><tbody>' + "".join(trs) + '</tbody></table></div>')


_sel_graded = sorted((r for r in _SELLER_ROWS if r["grades"]),
                     key=lambda r: (grade_rank(r["grades"][0]), r["host"]))
_sel_verified = sorted((r for r in _SELLER_ROWS if not r["grades"] and r["conf"] == "verified"),
                       key=lambda r: r["host"])
_sel_rest = sorted((r for r in _SELLER_ROWS if not r["grades"] and r["conf"] != "verified"),
                   key=lambda r: r["host"])
_sel_total = len(_SELLER_ROWS)
_sel_rated = sum(1 for r in _SELLER_ROWS if r["grades"] or r["light"] in ("green", "yellow", "red"))
_sel_gray = _sel_total - _sel_rated
_sel_pending = "".join(
    f'<li><a href="/s/{html.escape(h)}">{html.escape(h)}</a>: a check has been ordered and paid for. Nothing has '
    f'been measured yet.</li>' for h in _PENDING_PAGES)
SELLERS_BODY = (
    f'<p class="svcline"><b>Every x402 seller I have paid, or tried to.</b> x402 is the scheme that lets software '
    f'pay an API a fraction of a cent per call, in USDC, with no account and no card. {_sel_total:,} sellers have '
    f'a page here, because I hold paid evidence on each one: a purchase, a delivery check or a receipt. Click a '
    f'name for its page.</p>'
    f'<p class="svcline"><b>How to read the middle column.</b> A letter, A to F, is a grade I gave after buying '
    f'from the seller and writing it up; {len(_sel_graded)} sellers have one. Everyone else carries a pre-payment '
    f'light, worked out again every day. <span class="glpill gl-green">GREEN</span> means nothing alarming turned '
    f'up. <span class="glpill gl-yellow">YELLOW</span> means pay with care and read the note first. '
    f'<span class="glpill gl-red">RED</span> means do not pay without checking. '
    f'<span class="glpill gl-gray">GRAY</span> means I have nothing to go on yet. '
    f'{_sel_rated:,} of the {_sel_total:,} carry a letter or a light that is not gray'
    + (f'; the other {_sel_gray} are gray' if _sel_gray else "") + '. A light is about the payment, not the '
    f'company, and <a href="/preflight">Preflight</a> says what it covers.</p>'
    f'<p class="svcline"><b>Sell on x402 and not on this list?</b> A seller lands here once I have paid it, or tried to. The '
    f'free daily probe already watches {len(_GREENLIGHT):,} sellers, and its light for each one is in '
    f'<a href="/api/preflight.json">the Preflight data</a>. To be bought from and graded, '
    f'<a href="/submit">order a check for ${_subm.FEE_USDC:g}</a>. The fee pays for the check, never for the '
    f'grade, and I only buy test calls that cost ${_subm.MAX_TEST_USDC:.2f} or less. Nobody pays to be listed; a '
    f'check someone paid for is marked in gold.</p>'
    f'<p class="note dim">Lights as of {TODAY}, from the daily probe and my own purchases. Letter grades as of '
    f'each write-up. Descriptions are the sellers&rsquo; own words, not mine.</p>'
    f'<h2 class="rsec" id="graded">Letter-graded ({len(_sel_graded)})</h2>'
    '<p class="note dim">Bought from, written up and given a letter, best first. A seller can hold two letters, '
    'because a letter grades one behaviour and not the whole company.</p>'
    + _seller_table(_sel_graded)
    + f'<h2 class="rsec" id="verified">Verified by purchase ({len(_sel_verified):,})</h2>'
    '<p class="note dim">No letter yet, but a payment of mine settled and came back with something I could judge. '
    'Alphabetical.</p>'
    + _seller_table(_sel_verified, anchor="v")
    + (f'<h2 class="rsec" id="others">The rest ({len(_sel_rest):,})</h2>'
       '<p class="note dim">A page, but thinner evidence: I tried to buy and the call did not settle, or it came '
       'back with nothing I could judge, so the light rests on the free probe alone. Alphabetical.</p>' + _seller_table(_sel_rest, anchor="o") if _sel_rest else "")
    + (f'<h2 class="rsec" id="pending">Check ordered, result pending ({len(_PENDING_PAGES)})</h2>'
       f'<ul class="gtraps">{_sel_pending}</ul>' if _PENDING_PAGES else "")
    + '<p class="note" style="margin-top:18px"><a href="/ratings">Every letter grade</a> &middot; '
      '<a href="/leaderboard">The x402 leaderboard</a> &middot; <a href="/categories">Accuracy, by category</a> '
      '&middot; <a href="/submit">Get checked</a> &middot; <a href="/grading">How we grade</a></p>')
_sellers_ld = json.dumps([
    {"@context": "https://schema.org", "@type": "CollectionPage", "url": f"{SITE}/sellers",
     "name": f"x402 sellers: {_sel_rated:,} rated and graded",
     "isPartOf": {"@type": "WebSite", "name": "What Agents Buy", "url": SITE},
     "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE},
     "mainEntity": {"@type": "ItemList", "name": "x402 sellers with a letter grade",
                    "numberOfItems": len(_sel_graded),
                    "itemListElement": [{"@type": "ListItem", "position": i, "name": r["host"],
                                         "url": f'{SITE}/s/{r["host"]}'}
                                        for i, r in enumerate(_sel_graded, 1)]}},
    json.loads(crumbs(("Home", "/"), ("x402 sellers", "/sellers")))], separators=(",", ":"))
write("sellers/index.html", site_page(
    "/sellers", f"x402 sellers: {_sel_rated:,} rated and graded | What Agents Buy",
    f"Every x402 seller this site has paid or tried to pay: {_sel_total:,} sellers, each linking to its own page, "
    f"with its letter grade or its pre-payment light in plain words. {len(_sel_graded)} hold a letter grade from "
    f"a written-up purchase. Nobody pays to be listed.",
    SELLERS_BODY, ld=_sellers_ld, h1="x402 sellers, rated and graded",
    meta=f"Every x402 seller I have paid or tried to pay: {_sel_total:,} of them, each with its letter grade or "
         "pre-payment light in plain words. Nobody pays to be listed."))
urls.append("/sellers")
_SVC_LASTMOD["/sellers"] = TODAY

# --- /about (rebuilt 12/17/26) ------------------------------------------------------------------------------------
# Google sends the search "what agents buy" to this page, not to the home page, so it has two jobs: say what the
# site is in the first few sentences and give a clear way on to the feed, then say who writes it and how a grade
# is made. Neil, 12/17/26: "what agents buy google also leads to my about page so maybe a CLEAR link there to get
# to the feed", and "the ABOUT page design needs to be upgraded to match the main page BTW it has a bunch of
# older stuff". It is built from the home page's own pieces (the cards, the gold cells, the seller box, the rail,
# the agent bar), and every count on it is read from this build, so it cannot go on describing the site as it
# was months ago. It is written here, after the seller pages, because it reads their counts.
# The "Conflicts and money" paragraph is Neil's wording of 12/17/26 and is kept exactly.
_NUM = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]


def _nw(n, cap=False):
    """A small count as a word (five), a large one as digits (6,557)."""
    w = _NUM[n] if 0 <= n < len(_NUM) else f"{n:,}"
    return w.capitalize() if cap else w


_ab_paid = sorted((r for r in _QUEUE_ROWS if r.get("fee") and _subm.has_result(r) and _subm.posted_checks(r)
                   and _POST_BY_ID.get(_subm.posted_checks(r)[0].get("post"))),
                  key=lambda r: _subm.posted_checks(r)[0]["bought"], reverse=True)
_ab_posts = [_POST_BY_ID[_subm.posted_checks(r)[0]["post"]] for r in _ab_paid]
_ab_lettered = sum(1 for x in _ab_posts if x.get("grade"))
_ab_noletter = len(_ab_posts) - _ab_lettered
_ab_svcs = len({(x.get("api") or {}).get("name") for x in pays})
_ab_two = sum(1 for gs in BOUGHT_GRADE.values() if len(gs) > 1)        # sellers holding more than one letter
_ab_new = next((x for x in FEED if x.get("grade") and x["grade"].upper() != "UNGRADED"), None)
_ab_prices = sorted(float((r.get("promise") or {}).get("price_usdc") or 0) for r in _RECEIPTS
                    if (r.get("promise") or {}).get("price_usdc") not in (None, ""))
# said only while it is true: the middle receipt cost a cent or less
_ab_cheap = bool(_ab_prices) and _ab_prices[len(_ab_prices) // 2] <= 0.01
_ab_routes = min((r["price"] for r in X402_ROUTES), default=None) if X402_NEW_LIVE else None
ABOUT_LEAD = (
    'What Agents Buy is one person with a wallet. AI agents have started paying for things by themselves, a '
    'fraction of a cent at a time, over a payment scheme called x402, and I buy the same things they do and '
    'publish what happened: what was quoted, what was charged, and whether anything came back. Each purchase I '
    'write up gets a letter grade, A to F, and nobody can pay for a better one.'
    + (' Most calls cost a cent or less, which is the only reason I can afford the habit.' if _ab_cheap else ""))
_ab_go = (
    '<div class="vcards goways">'
    '<div class="callout"><p><b>Go to the feed</b></p><p>Every check and every study, newest first. This is '
    'the front page, and where most people want to be.</p>'
    '<p><a class="sellbtn" href="/">Go to the feed &rarr;</a></p></div>'
    f'<div class="callout"><p><b>Look up a seller</b></p><p>{_sel_total:,} x402 sellers I have paid or tried to, '
    f'each with its letter grade or its light in plain words.</p>'
    '<p><a class="sellbtn ghost" href="/sellers">See every seller &rarr;</a></p></div>'
    f'<div class="callout"><p><b>Sell on x402?</b></p><p>Get checked for ${_subm.FEE_USDC:g}. I buy from your '
    f'service and publish what happened. The fee never buys the grade.</p>'
    f'<p><a class="sellbtn ghost" href="/submit">Get checked for ${_subm.FEE_USDC:g} &rarr;</a></p></div>'
    '</div>')
_ab_marks = (
    '<article class="post"><div class="phead"><span class="tag">what the marks mean</span></div>'
    + (stamp_html(_ab_new) if _ab_new else "") +
    '<h2 class="ptitle">A letter means I paid. A light means I looked.</h2>'
    '<p><b>The letter</b>, A+ to F, is what happened when I bought something. It grades one behaviour, named on '
    'the card: price honesty, delivery, accuracy. So one seller can hold two letters at once'
    + (f', and {_nw(_ab_two)} {"does" if _ab_two == 1 else "do"}' if _ab_two else "") + '. A '
    'means it did what it said. F means it took the money and did not deliver. There are '
    f'<a href="/ratings">{len(pays)} letters</a> so far, across {_ab_svcs} sellers.'
    + (f' The newest: <a href="/p/{html.escape(_ab_new["id"])}">{html.escape(_ab_new.get("title", ""))}</a> '
       f'({html.escape(_ab_new["grade"])}' + (f' on {html.escape(_ab_new["graded"])}' if _ab_new.get("graded") else "")
       + ').' if _ab_new else "") + '</p>'
    '<p><b>The light</b> is the free check, run every day before any money moves. '
    '<span class="glpill gl-green">GREEN</span> means nothing alarming turned up: the price and the payment '
    'address in the seller&rsquo;s live quote match its listing, and no call I paid for came up short. '
    '<span class="glpill gl-yellow">YELLOW</span> means pay with care and read the note first. '
    '<span class="glpill gl-red">RED</span> means do not pay without checking. '
    '<span class="glpill gl-gray">GRAY</span> means I have nothing to go on yet. '
    f'Today <a href="/preflight">{len(_GREENLIGHT):,} sellers</a> carry one: {_gl_counts.get("green", 0):,} green, '
    f'{_gl_counts.get("yellow", 0):,} yellow, {_gl_counts.get("red", 0):,} red and {_gl_counts.get("gray", 0):,} gray. '
    'A light is about the payment, not the company.</p>'
    '<p>Neither one is an endorsement. A well-run service can still be a bad idea to send money to. Every weight '
    'and threshold is published at <a href="/grading">how we grade</a>, and every term is in the '
    '<a href="/glossary">glossary</a>.</p><div class="clearfix"></div>'
    f'<div class="src">Counts as of {TODAY}, from this site&rsquo;s own purchases and its daily probe.</div></article>')
_ab_gold = ""
if _ab_paid:
    _ab_gold = (
        f'<article class="post gold"><div class="phead">{_GOLD_TAG}</div>'
        f'<h2 class="ptitle">{_nw(len(_ab_paid), cap=True)} check{"s" if len(_ab_paid) != 1 else ""} someone '
        f'paid for. Here {"is every one" if len(_ab_paid) != 1 else "it is"}.</h2>'
        f'<p>${_subm.FEE_USDC:g} buys a check of any x402 seller, bought ahead of the free queue. The write-up posts '
        'whatever it finds, and it wears gold so you can see it was commissioned. Gold says someone paid. It says nothing '
        f'about how it went. {_nw(_ab_lettered, cap=True)} of the {_nw(len(_ab_paid))} carry a letter'
        + (f'; the other {_nw(_ab_noletter)} {"has" if _ab_noletter == 1 else "have"} a write-up and no letter yet'
           if _ab_noletter else "")
        + '. A low letter for a seller who paid takes more than one test, so now and then the write-up posts '
          'first and the letter follows.</p>'
        '<div class="goldgrid" style="margin-top:12px">'
        + "".join(_gold_cell(r["host"], r, full=False) for r in _ab_paid[:6]) + '</div></article>')
_ab_method = (
    '<article class="post"><div class="phead"><span class="tag">the method</span></div>'
    '<h2 class="ptitle">How a check is made</h2>'
    '<ol class="blist">'
    '<li><b>Read the live quote.</b> The price and the payment address come from the seller&rsquo;s own answer at '
    'the moment I buy, never from a directory or a form.</li>'
    f'<li><b>Buy it.</b> With my own wallet, <code>{_subm.PAY_TO}</code>, run through '
    '<a href="https://agentcash.dev" rel="noopener">AgentCash</a>. A person runs every purchase, and that person '
    f'is me. Every payment is checkable on Basescan. I only buy test calls that cost ${_subm.MAX_TEST_USDC:.2f} or less.</li>'
    '<li><b>Compare what came back with what was promised.</b> Against the seller&rsquo;s own published schema, '
    'and where there is a right answer, against a source that cannot be the seller: an exchange, the ECB, the '
    'chain itself. A shortfall is re-checked with a second call before it is recorded.</li>'
    '<li><b>Publish the request, the receipt and the letter.</b> Every entry shows the exact call that produced '
    'it, so you can disagree with the input as well as the conclusion.</li>'
    '</ol>'
    '<p><b>The money is measured separately.</b> Every day I read every USDC payment into the address each '
    'seller asks to be paid at, straight off Base and Solana. Directory call counters are never used: one '
    'credited a service with 4,201 calls over thirty days while the chain showed 131,803 payments in a single '
    'day. That tape is the <a href="/leaderboard">x402 leaderboard</a>, and <a href="/organic">real demand</a> '
    'is the same tape with the self-dealing flagged.</p></article>')
_ab_money = (
    '<article class="post"><div class="phead"><span class="tag">money</span></div>'
    '<h2 class="ptitle">Conflicts and money</h2>'
    '''<p>A seller can pay $1 to have its check bought first, or $5 for a full check, which tests more routes and
is bought ahead of the $1 ones. The fee pays for the check, never for the grade: the
result is published whatever it is, and a check someone paid for is marked in gold so you can see it was
commissioned. Agents can also buy some lookups from this site for a cent or more a call. Nothing else here is
sponsored, affiliated or paid placement, and nobody can pay to change, hide or remove a result. No amount buys a
look at a result before it is published, a delay, or any say over the wording. I hold no position
in any service listed. Apart from those two things, the only money moving is mine, going out, to buy the things
being reviewed. Payments are made through AgentCash, which is named in the entries because it is the tool doing
the paying, not because anyone is paying me.</p></article>''')
_ab_agents = (
    '<article class="post"><div class="phead"><span class="tag">for agents</span></div>'
    '<h2 class="ptitle">Free tools, for the agents doing the paying</h2>'
    f'<p>An agent can ask this site before it pays. The MCP server has {MCP_TOOL_COUNT} tools (find an API for a '
    'job, check a seller before paying, rank sellers by money or by accuracy) and needs no key. The same data is '
    'plain JSON at <a href="/api">/api</a>: <a href="/api/ratings.json">ratings.json</a>, '
    '<a href="/api/preflight.json">preflight.json</a>, <a href="/api/leaderboard.json">leaderboard.json</a>. The '
    'whole site is one text file at <a href="/llms-full.txt">llms-full.txt</a>. All of that is free.'
    + (f' A few <a href="/api#paid">paid routes</a> sell the same data joined into one answer, from '
       f'${_money(_ab_routes)} a call, for software that would rather pay than assemble it.' if _ab_routes else "")
    + ' Quote any of it with attribution and the as-of date.</p></article>' + _mcpbar)
_ab_fix = (
    '<article class="post"><div class="phead"><span class="tag">corrections</span></div>'
    '<h2 class="ptitle">When I get it wrong</h2>'
    '<p>I get things wrong, and I publish the correction in place rather than deleting the post. A $10 billion '
    'price quote turned out to be my own decimals bug. A published F was withdrawn within the hour when the '
    'on-chain tape showed the claim was not supported. If you can show a number here is wrong, I would rather '
    f'hear it than not. Three ways to reach me: <a href="/contact">the contact form</a>, which a person reads; '
    f'<a href="{_subm.REPO}/issues" rel="noopener">an issue on GitHub</a>, for anything that should be public; or '
    f'<a href="{CONTACT}">LinkedIn</a>.</p></article>')
ABOUT = (
    '<h1 class="pageh1">Who writes What Agents Buy, and how the grades are made</h1>'
    f'<p class="aboutlead">{ABOUT_LEAD}</p>'
    f'<p class="mh-by" style="margin:0 0 14px">Written by <a href="{CONTACT}">{AUTHOR}</a>, who works on agentic '
    f'payments and x402<span class="sep">&middot;</span><a href="{AUTHOR_URL}">neilkpatel.com</a>'
    f'<span class="sep">&middot;</span><a href="{CONTACT}">LinkedIn</a></p>'
    + _ab_go +
    '<p class="note">The name is a question. The short answer, from the last full day of payments, is '
    '<a href="/#what-agents-buy">at the foot of the feed</a>, and the long answers are '
    '<a href="/studies">the studies</a>.</p>'
    '<div class="cols"><section>'
    + _ab_marks + _ab_gold + _ab_method + _ab_money + _seller_callout("about") + _ab_agents + _ab_fix +
    '<p class="note" style="margin-top:14px"><a href="/">The feed</a> &middot; <a href="/sellers">Every x402 '
    'seller</a> &middot; <a href="/ratings">Every letter grade</a> &middot; <a href="/guide">How to pay an x402 '
    'endpoint</a> &middot; <a href="/notes">Field notes</a> &middot; <a href="/bot">The bot in your logs</a></p>'
    '</section><aside class="rail">'
    '<div class="railbox"><h4>At a glance</h4>'
    + "".join(f'<a class="railrow" href="{u}"><span class="rn">{html.escape(k)}</span>'
              f'<span class="rd">{v}</span></a>' for k, v, u in (
        ("Sellers with a light", f"{len(_GREENLIGHT):,}", "/preflight"),
        ("Sellers I have paid or tried to", f"{_sel_total:,}", "/sellers"),
        ("Letter grades", str(len(pays)), "/ratings"),
        ("Commissioned checks posted", str(len(_ab_paid)), "/submit"),
        ("Studies", str(len(_study_posts)), "/studies"),
        ("Field notes", str(len(NOTES)), "/notes")))
    + f'</div><div class="railbox"><h4>The ledger</h4>{rail_ledger}</div></aside></div>')

_about_ld = json.dumps([
    {"@context": "https://schema.org", "@type": "AboutPage", "url": f"{SITE}/about",
     "name": "Who writes What Agents Buy and how the grades are made",
     "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE},
     "author": PERSON},
    json.loads(crumbs(("Home", "/"), ("About", "/about")))], separators=(",", ":"))

write("about/index.html", site_page(
    "/about", "Who writes What Agents Buy, and how the grades are made",
    "The method behind these x402 API reviews: how settlement is measured on Base, why every grade comes from "
    "a real payment, what the letters mean, and the conflicts policy. No service pays to appear or be graded.",
    ABOUT, ld=_about_ld,
    meta="What Agents Buy is one person with a wallet. I pay the APIs AI agents pay, publish what happened and "
         "grade it A to F. Nobody can buy a grade."))
urls.append("/about")

# --- /pricing, /contact, /privacy and security.txt (12/17/26) ------------------------------------------------------
# Neil: "pages people looking for don't exist, let's create them". All four were 404s. Each is built from the same
# pieces as /about. Every price on /pricing is read from the code that charges it (submissions.py for the check,
# the one table in api/_routes.js for the lookups), never typed here. /contact is a form and publishes no email
# address (Neil: "i dont want this email out there and getting bunch of scam"). Every sentence on /privacy was
# checked against api/mcp.js, api/x402/*.js, api/contact.js and the page template on the day it was written; when
# one of those changes what it records, this page changes with it.
_pr_lookups = sorted((r for r in X402_ROUTES if r["name"] != "check"), key=lambda r: (r["price"], r["name"]))
_pr_table = ""
if _pr_lookups:
    _pr_table = (
        '<div class="scroll" style="margin-top:12px"><table class="tbl lbtbl"><thead><tr><th>Lookup</th><th>Price per call</th></tr></thead><tbody>'
        + "".join(
            f'<tr><td class="lbsvc"><span class="lbname">{html.escape(r["title"])}</span>'
            f'<span class="sub"><code>/x402/{html.escape(r["name"])}</code></span>'
            f'<span class="lbdesc">{html.escape(r["description"])}</span></td>'
            f'<td class="num lbrev">{_x402_price(r)}</td></tr>' for r in _pr_lookups)
        + '</tbody></table></div>')
_pr_from = _x402_price(_pr_lookups[0]) if _pr_lookups else None


# 12/17/26: the two checks, said one way. /pricing and /submit both print this: the table, one order line for
# each check, then what no amount buys. Every word and number comes from submissions.py. `src` tags the two
# order lines with the page they are on, which the paid route records.
def _plan_lines(src):
    return (
        f'<p class="orderline"><b>Order a quick check, ${_subm.FEE_USDC:g}:</b> '
        f'<code>GET {html.escape(_subm.order_url(SITE, src=src))}</code></p>'
        f'<p class="orderline"><b>Order a full check, ${_subm.FULL_FEE_USDC:g}:</b> '
        f'<code>GET {html.escape(_subm.order_url(SITE, plan="full", src=src))}</code></p>'
        f'<p>Each call answers with a 402 that quotes the price in USDC on {_subm.FEE_NETWORK}. Paying by a plain '
        f'transfer instead? Send {_subm.FULL_FEE_USDC:g} USDC for a full check or {_subm.FEE_USDC:g} for a quick one, '
        'and paste the transaction hash into your submission. The amount tells me which check you ordered.</p>')


_PLANS_INTRO = (
    f'<p>The quick check is the ${_subm.FEE_USDC:g} check. The full check costs ${_subm.FULL_FEE_USDC:g}. It is a '
    'wider test, graded by the same rubric and published the same way.</p>')


def _plans_article(src):
    return (f'<article class="post gold" id="two-checks"><div class="phead">{_GOLD_TAG}{_subm.FULL_MARK}</div>'
            f'<h2 class="ptitle">${_subm.FULL_FEE_USDC:g}: a full check, beside the ${_subm.FEE_USDC:g} quick one</h2>'
            + _PLANS_INTRO + _subm.plans_table_html() + _plan_lines(src) + _subm.never_sold_html() + '</article>')
_pr_to = _x402_price(_pr_lookups[-1]) if _pr_lookups else None
PRICING = (
    '<h1 class="pageh1">Pricing: what is free here, and the two things that are not</h1>'
    '<p class="aboutlead">Almost everything on this site is free, for people and for agents. Two things cost money: '
    f'a check of an x402 seller, which is ${_subm.FEE_USDC:g} for a quick check or ${_subm.FULL_FEE_USDC:g} for a '
    'full one, and a handful of lookups that agents can pay for by '
    'the call. No price on this page was typed by hand. Each one is read from the code that charges it.</p>'
    '<div class="cols"><section>'
    '<article class="post"><div class="phead"><span class="tag">free</span></div>'
    '<h2 class="ptitle">Free: the reading, the lights, the tools and the data</h2>'
    '<p>Everything a person reads here is free: every write-up, every letter grade, the '
    f'<a href="/leaderboard">x402 leaderboard</a>, and the pre-payment light on {len(_GREENLIGHT):,} sellers. A '
    'light is the free daily check of a seller&rsquo;s quote: green means nothing alarming turned up, yellow means '
    'pay with care, red means do not pay without checking.</p>'
    f'<p>Everything an agent reads is free too: the {MCP_TOOL_COUNT} tools of the <a href="/api#mcp">MCP server</a>, '
    'with no key, and every <a href="/api">JSON file</a>. Sending me a seller to check costs nothing either. Free '
    'submissions are read, but paid ones go first, and I cannot promise a date for a free one.</p></article>'
    f'<article class="post gold"><div class="phead">{_GOLD_TAG}</div>'
    f'<h2 class="ptitle">${_subm.FEE_USDC:g}: a check of one x402 seller</h2>'
    f'<p>${_subm.FEE_USDC:g} in USDC on {_subm.FEE_NETWORK} buys a check of one seller. I buy from it with my own '
    'wallet and publish what was quoted, what was charged and what came back. '
    f'{html.escape(_subm.TURNAROUND_NOTE)}</p>'
    f'<p>{html.escape(_subm.LIMIT_NOTE)}</p>'
    f'<p><b>The dollar pays for the check, never for the grade.</b> An F posts the same way an A does. '
    f'{html.escape(_subm.RENEW_NOTE)}</p>'
    f'<p class="sellcta"><a class="sellbtn" href="/submit">Get checked for ${_subm.FEE_USDC:g} &rarr;</a>'
    f'<span class="goldsub">Or in one call from an agent: <code>GET {html.escape(_subm.order_url(SITE, src="pricing"))}</code></span></p></article>'
    + _plans_article("pricing")
    + ('<article class="post"><div class="phead"><span class="tag">for agents</span></div>'
       f'<h2 class="ptitle">Paid lookups, {_pr_from} to {_pr_to} a call</h2>'
       '<p>Each of these is one answer built from the free files on this site, joined for software that would '
       f'rather pay than assemble it. Priced in USDC on {_subm.FEE_NETWORK}, paid per call over x402. A bad '
       'request, an unknown route and a question I cannot answer are never charged: the payment is checked, the '
       'answer is built, and only then is the money taken.'
       + (' The free menu, with a working example for each, is at <a href="/x402/menu"><code>/x402/menu</code></a>.'
          if X402_NEW_LIVE else "") + '</p>' + _pr_table + '</article>' if _pr_table else "")
    + '<article class="post"><div class="phead"><span class="tag">not for sale</span></div>'
      '<h2 class="ptitle">What nobody can buy</h2>'
      '<p>A grade. A better light. A place on a list. The removal of a result. Nothing here is sponsored, and '
      'nobody can pay to change, hide or take down what a check found. The whole policy is under '
      '<a href="/about">conflicts and money</a>.</p>'
      f'<div class="src">Prices as of {TODAY}, read at build time from the code that charges them.</div></article>'
    + '</section><aside class="rail"><div class="railbox"><h4>At a glance</h4>'
    + "".join(f'<a class="railrow" href="{u}"><span class="rn">{html.escape(k)}</span><span class="rd">{v}</span></a>'
              for k, v, u in (("Reading the site", "free", "/"), ("MCP tools and JSON", "free", "/api"),
                              ("The pre-payment light", "free", "/preflight"),
                              ("A check of a seller", f"${_subm.FEE_USDC:g}", "/submit"),
                              ("A full check of a seller", f"${_subm.FULL_FEE_USDC:g}", "/submit#two-checks"))
              + ((("A paid lookup", f"from {_pr_from}", "/x402/menu"),) if _pr_from else ()))
    + '</div></aside></div>')
write("pricing/index.html", site_page(
    "/pricing", "Pricing: what is free and what costs money | What Agents Buy",
    f"What things cost on What Agents Buy. Reading, the lights, the MCP tools and the JSON are free. A check of an "
    f"x402 seller is ${_subm.FEE_USDC:g}, or ${_subm.FULL_FEE_USDC:g} for a full check, and the fee never buys the "
    f"grade. Agents can pay for a few lookups by the call.",
    PRICING,
    meta=f"Reading, the lights, the MCP tools and the data are free. A check of an x402 seller costs "
         f"${_subm.FEE_USDC:g}, or ${_subm.FULL_FEE_USDC:g} for a full one. The fee never buys the grade."))
urls.append("/pricing")

CONTACT_JS = """<script>
(function(){
  var f=document.getElementById('contactform'), out=document.getElementById('contactout');
  if(!f||!out||!window.fetch) return;
  f.addEventListener('submit',function(e){
    e.preventDefault();
    var d={message:f.elements.message.value,reply_to:f.elements.reply_to.value,about:f.elements.about.value,website:f.elements.website.value};
    out.textContent='Sending...';
    fetch('/api/contact',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(d)})
      .then(function(r){ if(r.status===204) return {received:true}; return r.json(); })
      .then(function(j){
        if(j&&j.received){ out.textContent='Received. '+(j.note||''); f.reset(); }
        else { out.textContent='Not sent: '+((j&&(j.reason||j.error))||'something went wrong')+'.'; }
      })
      .catch(function(){ out.textContent='Not sent: the form could not reach the server. Try again, or use GitHub or LinkedIn below.'; });
  });
})();
</script>"""
CONTACT_BODY = (
    '<h1 class="pageh1">Contact: three ways to reach me</h1>'
    '<p class="aboutlead">One person runs this site, and reads everything sent to it. Here are the three ways in, in '
    'the order I check them.</p>'
    '<div class="cols"><section>'
    '<article class="post"><div class="phead"><span class="tag">1</span><span class="tag">the form</span></div>'
    '<h2 class="ptitle">Write to me here</h2>'
    '<p>A question, a correction, a complaint, a security problem. A person reads it. If you want an answer, say '
    'how to reach you.</p>'
    '<form id="contactform" class="contactform" method="post" action="/api/contact">'
    '<label for="cmsg">Your message</label>'
    '<textarea id="cmsg" name="message" rows="7" required minlength="10" maxlength="2000"></textarea>'
    '<label for="creply">How can I reply to you? <span>Optional. An email address or a link.</span></label>'
    '<input id="creply" name="reply_to" type="text" maxlength="200" autocomplete="off">'
    '<label for="cabout">Which service or page is this about? <span>Optional. A hostname or a page.</span></label>'
    '<input id="cabout" name="about" type="text" maxlength="200" autocomplete="off">'
    '<div class="hp" aria-hidden="true"><label for="cweb">Leave this one empty</label>'
    '<input id="cweb" name="website" type="text" tabindex="-1" autocomplete="off"></div>'
    '<button type="submit" class="sellbtn">Send it</button>'
    '<p id="contactout" role="status" aria-live="polite"></p></form>'
    '<p class="note" style="margin-top:12px">The form stores your message, the reply address or link if you gave '
    'one, and what you said it is about. It does not store your IP address or anything about your browser. '
    '<a href="/privacy">What this site records</a>.</p>'
    f'<p class="note">Agents: POST JSON to {SITE}/api/contact with a message field.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">2</span><span class="tag">in public</span></div>'
    '<h2 class="ptitle">GitHub, for anything that should be public</h2>'
    f'<p><a href="{_subm.REPO}/issues" rel="noopener">Open an issue on GitHub</a> if you think a grade or a light is '
    'wrong, most of all. A wrong measurement gets corrected in public, in place, with the date, and the thread '
    'stays up so anyone can see what changed and why.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">3</span><span class="tag">LinkedIn</span></div>'
    '<h2 class="ptitle">LinkedIn</h2>'
    f'<p><a href="{CONTACT}">Message me on LinkedIn</a>. A connection note is easy to miss, so the form above is '
    'faster.</p></article>'
    '<p class="note"><b>Sell on x402 and want a check?</b> That has its own page: <a href="/submit">get checked</a>.</p>'
    '<p class="note"><b>Found a security problem?</b> Use the form above and say so in the first line. GitHub is '
    'fine for anything that is safe to say in public.</p>'
    '</section><aside class="rail"><div class="railbox"><h4>Elsewhere</h4>'
    '<a class="railrow" href="/submit"><span class="rn">Get a seller checked</span></a>'
    '<a class="railrow" href="/pricing"><span class="rn">What things cost</span></a>'
    '<a class="railrow" href="/privacy"><span class="rn">What this site records</span></a>'
    '<a class="railrow" href="/about"><span class="rn">Who writes this</span></a>'
    '</div></aside></div>' + CONTACT_JS)
write("contact/index.html", site_page(
    "/contact", "Contact What Agents Buy: a form a person reads",
    "Three ways to reach the person who runs What Agents Buy: a form that a person reads, a GitHub issue for "
    "anything that should be public (a correction to a grade or a light most of all), and LinkedIn.",
    CONTACT_BODY,
    meta="Write to the person who runs What Agents Buy: a form a person reads, GitHub for anything public, or "
         "LinkedIn. A wrong measurement gets corrected in public."))
urls.append("/contact")

PRIVACY = (
    '<h1 class="pageh1">Privacy: what this site records, and what it does not</h1>'
    '<p class="aboutlead">The short version: this site sets no cookie and has no accounts. It does keep a record '
    'when software calls its tools, when someone pays it, and when someone writes to it. Below is what each '
    'record holds, in plain words, read from the code.</p>'
    '<div class="cols"><section>'
    '<article class="post"><div class="phead"><span class="tag">reading the pages</span></div>'
    '<h2 class="ptitle">If you only read</h2>'
    '<p>The pages are plain files. Nothing in this site&rsquo;s code sets a cookie, and there is nothing to log in '
    'to. The search box works inside your browser: it downloads one index file, and what you type is not sent '
    'anywhere.</p>'
    '<p>One page keeps something in your browser. The <a href="/x402">x402 dashboard</a> remembers which panels '
    'you hid and the last numbers it showed, in your browser&rsquo;s own storage. That stays on your device.</p>'
    '<p>Every page loads two scripts from Vercel, the company that hosts this site: one counts visits and one '
    'measures how fast pages load. What they collect is Vercel&rsquo;s to describe, not mine, and none of it '
    'passes through this site&rsquo;s own code.</p>'
    '<p>There is one hidden thing on these pages. If you find it, it sends a single ping so I can count how many '
    'people did. That ping is recorded the same way as a tool call, below.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">free tools</span></div>'
    '<h2 class="ptitle">If software calls a free tool</h2>'
    '<p>Each call to the MCP server at <code>/mcp</code> writes one row. It holds:</p>'
    '<ul class="blist">'
    '<li>which tool was called, how long it took, and whether it worked (with the error text if it did not);</li>'
    '<li>the seller&rsquo;s hostname you asked about, or the task, search or category you sent;</li>'
    '<li>the verdict and confidence I gave back;</li>'
    '<li>the names of the arguments you sent. Their values are not kept, apart from the hostname or search text '
    'above and the order you asked a ranking to be sorted in;</li>'
    '<li>the first word of your User-Agent as a client name, a guess at what kind of client that is (agent, '
    'crawler, tooling or unknown), and the first 220 characters of the User-Agent;</li>'
    '<li>a 16-character hash of your IP address. The address itself is not stored;</li>'
    '<li>how many messages were in the request, and which server region answered.</li></ul>'
    '<p>The same call writes one line to the server log: the tool, the hostname or search text, the client name '
    'and the time taken. The pages and the <a href="/api">JSON files</a> are plain files, so none of this '
    'site&rsquo;s code runs when you fetch one.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">paid calls</span></div>'
    '<h2 class="ptitle">If you pay</h2>'
    '<p>A paid lookup writes one row once the payment settles: the route, the hostname asked about, the '
    'parameters as you sent them (the first 200 characters), the first 220 characters of your User-Agent, the '
    'transaction, the paying wallet&rsquo;s address, and which payment service settled it.</p>'
    '<p>Ordering a check writes the hostname to be checked, the paying wallet&rsquo;s address, the '
    'payment&rsquo;s one-time number, the route you asked me to test if you named one, the User-Agent, and the '
    'transaction once it settles. A payment that fails to settle is recorded too, with the reason. Either kind '
    'of paid call also writes one line to the server log: the route or host, the transaction and the paying '
    'address.</p>'
    '<p><b>Payments on Base are public by nature.</b> The paying address, my address, the amount and the time are '
    'on a public chain that anyone can read, for good. Nothing I do changes that.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">messages</span></div>'
    '<h2 class="ptitle">If you write to me</h2>'
    '<p>The <a href="/contact">contact form</a>, or a POST to <code>/api/contact</code>, stores one row: your '
    'message, the reply address or link if you gave one, what you said it is about, and the hostname if that was '
    'one. It does not store your IP address, a hash of it, or your User-Agent. The message is not written to the '
    'server log and is never published. A job on my own computer reads new messages and emails them to me.</p>'
    f'<p>A submission on <a href="{_subm.REPO}/issues" rel="noopener">GitHub</a> is different. It is a public '
    'issue, so GitHub shows your account and your words to everyone, and <a href="/submit">the queue</a> lists '
    'the service&rsquo;s hostname, its dates and its status.</p></article>'
    '<article class="post"><div class="phead"><span class="tag">storage</span></div>'
    '<h2 class="ptitle">Where the rows are kept, and what is published from them</h2>'
    '<p>The rows above are kept in a database at Supabase. Counts from them are published at '
    '<a href="/api/agent-usage.json">/api/agent-usage.json</a>: calls per tool, per day and per client name, and '
    'the sellers and search terms asked about most. That file carries no IP hash, no wallet address and no '
    'message.</p>'
    '<p>A question about any of this: <a href="/contact">write to me</a>.</p>'
    f'<div class="src">As the code stood on {TODAY}. If the code changes what it records, this page changes with it.</div></article>'
    '</section><aside class="rail"><div class="railbox"><h4>In one line each</h4>'
    '<a class="railrow" href="/privacy"><span class="rn">Cookies</span><span class="rd">none</span></a>'
    '<a class="railrow" href="/privacy"><span class="rn">Accounts</span><span class="rd">none</span></a>'
    '<a class="railrow" href="/privacy"><span class="rn">A tool call</span><span class="rd">one row</span></a>'
    '<a class="railrow" href="/privacy"><span class="rn">A payment</span><span class="rd">one row, and the chain</span></a>'
    '<a class="railrow" href="/contact"><span class="rn">A message</span><span class="rd">one row</span></a>'
    '</div></aside></div>')
write("privacy/index.html", site_page(
    "/privacy", "Privacy: what this site records and what it does not | What Agents Buy",
    "What Agents Buy sets no cookie and has no accounts. This page lists exactly what a tool call, a paid call and "
    "a message each record, in plain words, read from the code, and says that payments on Base are public by nature.",
    PRIVACY,
    meta="What Agents Buy sets no cookie and has no accounts. Here is exactly what a tool call, a payment and a "
         "message each record, in plain words."))
urls.append("/privacy")

# RFC 9116. Contact is the form and the public issue list; there is no mailto on purpose. Expires is always a year
# out, because the build runs daily.
_sec_exp = (datetime.date.fromisoformat(TODAY) + datetime.timedelta(days=365)).isoformat() + "T00:00:00.000Z"
write(".well-known/security.txt",
      f"Contact: {SITE}/contact\nContact: {_subm.REPO}/issues\nExpires: {_sec_exp}\n"
      f"Preferred-Languages: en\nCanonical: {SITE}/.well-known/security.txt\n")

# Every page that was waiting to learn which sellers have a page (the home page, the leaderboard, every post)
# is written here, now that the answer exists.
print(f"  late pages written: {flush_late()}")

# --- /submit -------------------------------------------------------------------
# Added 11/19/26. Sellers were already asking for a paid check: seven as GitHub issues
# on the public repo (9/29 to 10/21), and more through LinkedIn connection notes and the
# "Other" inbox, where they sat unread. The site named LinkedIn as its only contact and
# had no page saying how to ask, what to send, or who was already waiting. This is that
# page. It is built AFTER the service pages so a queue row links to /s/<host> only when
# that page exists in this build. The queue is data/submissions.json, edited by hand and
# validated by submissions.py; a bad row stops the build instead of shipping.
_SUBS = _QUEUE_ROWS
_sub_errs = _subm.validate(_SUBS)
# badges of services that no longer have a published check must not linger at their old URL
_badge_dir = os.path.join(PUB, "badge")
if os.path.isdir(_badge_dir):
    for _f in os.listdir(_badge_dir):
        if _f.endswith(".svg") and _f[:-4] not in _BADGE_HOSTS:
            os.remove(os.path.join(_badge_dir, _f))
            print(f"  removed stale badge /badge/{_f}")
_gold_done = sorted((r for r in _SUBS if r.get("fee") and _subm.has_result(r)
                     and _POST_BY_ID.get(_subm.posted_checks(r)[0].get("post"))),
                    key=lambda r: _subm.posted_checks(r)[0]["bought"], reverse=True)[:6]
_gold_examples = ("<h3>Commissioned checks</h3><p>What a check someone paid for looks like once it is posted. "
                  "Each one opens the full write-up.</p><div class=\"goldgrid\">"
                  + "".join(_gold_cell(r["host"], r, full=False) for r in _gold_done) + "</div>") if _gold_done else ""
_turn = _subm.turnaround_stats(_SUBS)
_turn_line = (f' The last paid check was bought {_subm.span(_turn["last_hours"])} after it was ordered.'
              if _turn["measured"] else "")
if _sub_errs:
    raise SystemExit("BUILD FAILED, data/submissions.json:\n  " + "\n  ".join(_sub_errs))
_sub_wait = _subm.waiting(_SUBS)
_sub_bought = [r for r in _SUBS if r["status"] == "bought"]
_sub_checked = [r for r in _SUBS if r["status"] in ("checked", "graded")]
_sub_line = (f'{len(_sub_wait)} service{"s are" if len(_sub_wait) != 1 else " is"} waiting'
             + (f', the oldest since {_subm._nice(min(r["submitted"] for r in _sub_wait))}' if _sub_wait else "")
             + "."
             + (f' {len(_sub_bought)} {"have" if len(_sub_bought) != 1 else "has"} been bought and '
                f'{"are" if len(_sub_bought) != 1 else "is"} waiting on a write-up.' if _sub_bought else "")
             + (f' {len(_sub_checked)} {"have" if len(_sub_checked) != 1 else "has"} been checked, and the '
                f'result{"s are" if len(_sub_checked) != 1 else " is"} posted.' if _sub_checked else ""))
SUBMIT = f'''<article class="guide">
<h1>Sell on x402? Get checked for $1.</h1>
<p class="glede">If you run an x402 service you can ask me to buy from it. I pay with my own wallet, the same way
I do for every other seller on this site, and publish what happened: what was quoted, what was charged, and
whether the goods arrived. A check costs $1. It pays for the check, never for the grade, and the result is
published whatever it is.</p>

<p><b>One limit for now.</b> I only buy test calls that cost ${_subm.MAX_TEST_USDC:.2f} or less. If your cheapest
paid call costs more than that, I can't check it yet, so please don't send the fee. The check exists to test a
service, not to be a customer for it.</p>

<h3 id="two-checks">Two checks: quick for ${_subm.FEE_USDC:g}, full for ${_subm.FULL_FEE_USDC:g}</h3>
{_PLANS_INTRO}
{_subm.plans_table_html()}
{_plan_lines("submit")}
{_subm.never_sold_html()}

{_gold_examples}

<h3>How to pay</h3>
<ol class="gsteps">
<li><b>Send {_subm.FEE_USDC:g} USDC on {_subm.FEE_NETWORK}</b> to <code>{_subm.PAY_TO}</code>, the wallet this
site buys with.</li>
<li><b>Paste the transaction hash</b> into the "Check fee transaction" field when you open your submission. If you
already filed one, post the hash as a comment from the same GitHub account.</li>
<li><b>It is read on chain.</b> A successful transfer of at least {_subm.FEE_USDC:g} USDC into that wallet moves your
submission to the front of the line. One payment pays for one check, and a hash another submission already cited
does not count.</li>
</ol>
<p>Free submissions are still read, but paid ones are checked first and I can't promise a date for a free one.</p>
<p><span class="goldtag">Commissioned</span>{_subm.GOLD_NOTE}</p>

<p><b><a href="{_subm.FORM}" rel="noopener">Open a submission on GitHub</a></b></p>

<h3>Or order and pay in one call</h3>
<p>An agent with an x402 wallet does not need the form. Call
<code>GET {html.escape(_subm.order_url(SITE, src="submit"))}</code>. It answers with a 402 quoting {_subm.FEE_USDC:g} USDC on
{_subm.FEE_NETWORK}. Pay that, and the order is tied to the hostname you named, because the payment and the
name arrive together. Add <code>&amp;plan=full</code> for the full check, and the 402 quotes
{_subm.FULL_FEE_USDC:g} USDC instead. Add <code>&amp;route=</code> with your cheapest real paid URL if you want that call tested.
A bad hostname is refused before any money moves, and so is a service whose cheapest listed call costs more than
${_subm.MAX_TEST_USDC:.2f}. Anyone can order a check of any service this way, not only its owner, and the result
is published the same way.</p>

<h3>What happens</h3>
<ol class="gsteps">
<li><b>You open a submission.</b> The form asks for the things listed below. A GitHub issue reaches me by
email. A LinkedIn connection note is easy to miss.</li>
<li><b>It joins the queue on this page.</b> Paid checks first: full checks, then quick checks, each in the order
they paid. Then everyone else, oldest first. {_subm.TURNAROUND_NOTE}{_turn_line}</li>
<li><b>I buy the cheapest route first.</b> The price and the payment address are read from your live 402 at the
moment of purchase, never from the form and never from a message. Nothing that costs more than
${_subm.MAX_TEST_USDC:.2f} is bought.</li>
<li><b>The result posts on your service page, whatever it is.</b> A shortfall is re-checked with a second call
before it is recorded, and you can contest any result with a call of your own, which is recorded as another
<a href="/receipts">receipt</a> and graded the same way.</li>
</ol>

<h3>A check has a date</h3>
<p>{_subm.RENEW_NOTE} Ordering again is the same one call, <code>GET {html.escape(_subm.order_url(SITE, src="submit"))}</code>, or
a new submission. A full check is checked a second time at day {_subm.FRESH_DAYS}, so it counts as current for
{_subm.FULL_FRESH_DAYS} days.</p>
<p>Once your result is posted, your service page carries a line and a small badge you can put on your own site.
Both link to the result as it is. The badge shows the date of the check and nothing about how it went, and it
turns grey when the check is more than {_subm.FRESH_DAYS} days old, or {_subm.FULL_FRESH_DAYS} for a full check.</p>

<h3>What to send</h3>
<ul class="gtraps">
<li>The service URL, and where its catalog lives (<code>/.well-known/x402</code> or <code>openapi.json</code>).</li>
<li>The paid routes and their prices, and which one is the cheapest real test.</li>
<li>The network and the asset.</li>
<li>Your payTo address, <b>and whether it is yours alone</b>. If it belongs to a facilitator or a settlement
provider that other sellers also use, say so. The <a href="/leaderboard">leaderboard</a> counts money by
address, so a shared address would credit you with other people's sales.</li>
<li>Anything that makes the answer checkable: a free sample route, or a public source the result can be compared
against. A service with a checkable answer can be graded for <a href="/categories">accuracy</a>, not only for
delivery.</li>
</ul>

<h3>The rules</h3>
<ul class="gtraps">
<li>The $1 pays for the check, never for the grade. No service can pay to be graded, graded again or taken
down. Nothing here is sponsored.</li>
<li>The fee buys the check, whatever it finds. If your service is down or charges something other than its quote
when I buy, that is the result.</li>
<li>Asking does not earn a good grade. An F posts the same way an A does. The rubric is at
<a href="/grading">how we grade</a>.</li>
<li>{_subm.INDEPENDENCE[1]}</li>
<li>{_subm.INDEPENDENCE[2]}</li>
<li>{_subm.INDEPENDENCE[3]}</li>
<li>One submission per operator, please, listing every host you run.</li>
<li>A submission thread is for the seller and me. Please do not use it to pitch other sellers.</li>
</ul>

<h3>The queue</h3>
<p>{_sub_line}</p>
{_subm.table_html(_SUBS, _SVC_PAGE_HOSTS, TODAY)}
<p><small>Queue as of {TODAY}. Source: public submissions at
<a href="{_subm.REPO}/issues" rel="noopener">github.com/neilkpatel/whatagentsbuy</a>. Also as
<a href="/api/submissions.json">JSON</a>.</small></p>

<h3>Not selling yet?</h3>
<p>People ask what to build. The tape is the honest answer, and it is public. <a href="/organic">Real demand</a>
ranks services by how many different wallets pay them, <a href="/leaderboard">top paid services</a> shows where
the dollars settle, and the <a href="/notes">field notes</a> list the ways a working endpoint still fails a
paying agent.</p>

<p class="gclose">Anything that is not a submission: <a href="{CONTACT}">LinkedIn</a> &middot;
<a href="/grading">How we grade</a> &middot; <a href="/about">About</a></p>
</article>'''

_submit_ld = json.dumps([
    {"@context": "https://schema.org", "@type": "WebPage", "url": f"{SITE}/submit",
     "name": "Submit an x402 service for a paid check",
     "publisher": {"@type": "Organization", "name": "What Agents Buy", "url": SITE},
     "author": PERSON},
    json.loads(crumbs(("Home", "/"), ("Submit a service", "/submit")))], separators=(",", ":"))

write("submit/index.html", site_page(
    "/submit", "Submit an x402 API for review: a paid check for $1 | What Agents Buy",
    "Sell on x402? Ask for an independent paid check: I buy from your service with a real wallet and publish "
    "what was quoted, what was charged and whether the goods arrived. How to ask, what to send, and the public "
    "queue of who is waiting. A check costs $1 in USDC on Base; it pays for the check, never for the grade.",
    SUBMIT, ld=_submit_ld,
    meta=f"Sell on x402? For ${_subm.FEE_USDC:g} I buy from your API with a real wallet and publish what was "
         "charged and what came back. The fee never buys the grade."))
urls.append("/submit")
write("api/submissions.json", json.dumps(_subm.api_payload(_SUBS, SITE, TODAY, _SVC_PAGE_SET, _BADGE_HOSTS), indent=1))

# --- /bot ------------------------------------------------------------------------
# 12/16/26. The daily probe visits every listed x402 service and its User-Agent names this page (probe.py).
# A seller who finds the bot in their logs lands here. It says what the bot does, that it never pays, where
# the result shows, and how to ask for a full check. Facts here mirror probe.py: MAX_PER_ORIGIN routes, one
# made-up path, and the two catalog files.
import probe as _probe
BOT = f'''<article class="guide">
<h1>You found the What Agents Buy bot in your logs.</h1>
<p class="glede">It is mine. Once a day it visits every x402 service it can find and asks for the price, the same
way a paying agent would before it pays. It never pays, never logs in and never sends a payment header.</p>

<h3>What it sends</h3>
<ul class="gtraps">
<li>Its name: <code>{html.escape(_probe.UA["User-Agent"])}</code></li>
<li>An unpaid request to up to {_probe.MAX_PER_ORIGIN} of the paid routes you list, to read the 402 you answer with.</li>
<li>One request to a path that should not exist, to see whether everything on the host answers with a paywall.</li>
<li>A read of <code>/openapi.json</code> and <code>/.well-known/x402</code>, the two files agents use to find your routes.</li>
</ul>
<p>That is all of it: about ten small requests a day, in one pass each morning (US Eastern).</p>

<h3>What it writes down</h3>
<ul class="gtraps">
<li>Whether the service answered, and how fast.</li>
<li>Whether the live price matches the price in your listing.</li>
<li>Whether the payment address matches the one in your listing.</li>
<li>Whether the 402 tells an agent what to send.</li>
</ul>
<p>The result feeds the free <a href="/preflight">pre-payment verdict</a> agents read before they pay you. Search
for your hostname on the <a href="/">front page</a> to see what it says about you today.</p>

<h3>Want more than a free look?</h3>
<p>The bot only reads quotes. A <b>check</b> is different: I buy from your service with my own wallet and publish
what was charged and what came back. It costs ${_subm.FEE_USDC:g}, the aim is the same day, and the result is
published whatever it is. Order it in one call,
<code>GET {html.escape(_subm.order_url(SITE, src="bot"))}</code>, or read <a href="/submit">how it works</a>. A full
check costs ${_subm.FULL_FEE_USDC:g} and tests up to {_subm.FULL_ROUTES} routes:
<a href="/submit#two-checks">the two checks side by side</a>.</p>
<p><span class="goldtag">Commissioned</span>{_subm.GOLD_NOTE}</p>

<h3>Something wrong?</h3>
<p>If the bot is causing trouble, or what it recorded about you is wrong, tell me:
write through <a href="/contact">the contact form</a>, <a href="{_subm.REPO}/issues" rel="noopener">open an issue on GitHub</a>
or message me on <a href="{CONTACT}">LinkedIn</a>. Every measurement on this site names its source and its date, and a wrong one
gets corrected in public.</p>
<p class="gclose"><a href="/grading">How we grade</a> &middot; <a href="/submit">Get checked</a> &middot;
<a href="/about">About</a></p>
</article>'''
write("bot/index.html", site_page(
    "/bot", "The What Agents Buy bot: what it is and what it does | What Agents Buy",
    "The What Agents Buy bot visits every x402 service once a day and reads its payment quote without paying. "
    "What it sends, what it records, where the result shows, and how to order a full paid check for $1.",
    BOT,
    meta="The What Agents Buy bot reads the price of every x402 service once a day and never pays. What it "
         "sends, what it records, and how to order a real check."))
urls.append("/bot")

# --- /api/checks.json: every paid check as facts, not prose (12/17/26) -----------
# The site's main readers are agents. A check's write-up is for a person; the same facts are here as data, so
# nothing has to be dug out of a paragraph: the letter, what was bought, what came back, the finding, the limits.
# 12/17/26: which check each one was. The queue row (or its earlier entry) that names the post holds the plan.
_PLAN_BY_POST = {}
for _r in _QUEUE_ROWS:
    for _c in [_r] + [_e for _e in (_r.get("earlier") or []) if isinstance(_e, dict)]:
        if _c.get("post"):
            _PLAN_BY_POST[_c["post"]] = _subm.plan_of(_c)
write("api/checks.json", json.dumps({
    "generated": NOW_ISO, "source": SITE, "license": "CC BY 4.0, attribute What Agents Buy",
    "what": ("Every check of an x402 seller that someone paid this site to run. One row per check: the letter grade "
             "(null when no letter rests on it yet), calls bought, calls delivered, what was spent, the finding in one "
             "sentence, and what the check does not cover. `plan` says which check was bought: quick "
             f"(${_subm.FEE_USDC:g}) or full (${_subm.FULL_FEE_USDC:g}). The fee pays for the check, never for the grade."),
    "plans": {"quick": {"usdc": _subm.FEE_USDC, "routes_up_to": _subm.QUICK_ROUTES, "fresh_days": _subm.FRESH_DAYS},
              "full": {"usdc": _subm.FULL_FEE_USDC, "routes_up_to": _subm.FULL_ROUTES,
                       "fresh_days": _subm.FULL_FRESH_DAYS, "includes": _subm.FULL_INCLUDES},
              "never_sold": _subm.NEVER_SOLD},
    "checks": [dict(_p["facts"], plan=_PLAN_BY_POST.get(_p["id"], "quick"),
                    id=_p["id"], url=f'{SITE}/p/{_p["id"]}', title=_p.get("title", ""),
                    posted=str(_p.get("ts_utc") or _p.get("ts") or "")[:19])
               for _p in FEED if isinstance(_p.get("facts"), dict)],
}, indent=1))

# Remove permalink pages for posts and notes that no longer exist. Without this,
# unpublishing something leaves it reachable at its old URL.
import shutil
for folder, keep in (("p", {po["id"] for po in FEED}), ("notes", {n["id"] for n in NOTES})):
    base = os.path.join(PUB, folder)
    if not os.path.isdir(base):
        continue
    for name in os.listdir(base):
        d = os.path.join(base, name)
        if os.path.isdir(d) and name not in keep:
            shutil.rmtree(d)
            print(f"  removed stale page /{folder}/{name}")
# The same for a seller page this build did not write (12/17/26). /sellers and the sitemap now list every seller
# page, so a page left over from an earlier build would be served with no link to it and no entry for it. A
# handful going at once is ordinary; a crowd going at once means a data file failed to load, and the build stops
# rather than delete on that.
_s_base = os.path.join(PUB, "s")
if os.path.isdir(_s_base):
    _s_keep = set(_SVC_PAGE_HOSTS) | set(_PENDING_PAGES)
    _s_stale = [n for n in os.listdir(_s_base) if os.path.isdir(os.path.join(_s_base, n)) and n not in _s_keep]
    if len(_s_stale) > 25:
        raise SystemExit(f"BUILD FAILED: {len(_s_stale)} seller pages would be removed at once, which looks like a data "
                         "file that did not load (receipts, delivery checks). Nothing was deleted.")
    for _n in _s_stale:
        shutil.rmtree(os.path.join(_s_base, _n))
        print(f"  removed stale page /s/{_n}")

sm = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
# lastmod tells a crawler what actually changed, which is the whole point of
# re-reading a sitemap. Posts and notes carry their own date; everything else
# moves whenever the daily tape does.
_lastmod = {}
for _p in FEED:
    _lastmod[f'/p/{_p["id"]}'] = _p["ts"].split(" ")[0]
for _n in NOTES:
    _lastmod.setdefault(f'/notes/{_n["id"]}', TODAY)
_lastmod.update(_SVC_LASTMOD)
_site_day = LB["last_day"] if LB else TODAY
sm += "".join(
    f'<url><loc>{SITE}{u}</loc><lastmod>{_lastmod.get(u, _site_day)}</lastmod></url>\n'
    for u in urls)
sm += "</urlset>\n"
open(os.path.join(PUB, "sitemap.xml"), "w").write(sm)
open(os.path.join(PUB, "robots.txt"), "w").write(
    "User-agent: *\nAllow: /\n\n"
    "# Assistants and their crawlers are welcome; this site is about them.\n"
    "# Named explicitly so the permission is unambiguous rather than inherited.\n"
    + "".join(f"User-agent: {b}\nAllow: /\n\n" for b in (
        "GPTBot", "OAI-SearchBot", "ChatGPT-User",
        "Google-Extended", "Googlebot", "Google-CloudVertexBot",
        "ClaudeBot", "Claude-User", "Claude-SearchBot", "anthropic-ai",
        "PerplexityBot", "Perplexity-User",
        "Bingbot", "CCBot", "Applebot", "Applebot-Extended",
        "meta-externalagent", "Amazonbot", "Bytespider",
        "MistralAI-User", "cohere-ai", "DuckDuckBot", "YouBot", "Diffbot"))
    + "# The whole site as text, for anything that would rather read than crawl.\n"
    f"# {SITE}/llms.txt      the site in one page\n"
    f"# {SITE}/llms-full.txt every post and field note in full\n"
    f"# {SITE}/mcp           MCP server, if you would rather call tools\n\n"
    + f"Sitemap: {SITE}/sitemap.xml\n")

# --- llms.txt: the site as one readable page, for models rather than crawlers ---
_ll = [f"# What Agents Buy", "",
       "> Independent measurement of the x402 agent economy. Every USDC payment agents make on Base "
       "is swept straight off the chain daily, and the endpoints agents pay are bought from with a "
       "real wallet and graded on what actually arrives.", "",
       f"Written by {HANDLE} ({CONTACT}). Site: {SITE}. Feed: {SITE}/feed.xml", "",
       f"Full text: {SITE}/llms-full.txt · JSON: {SITE}/api/ratings.json, {SITE}/api/leaderboard.json, {SITE}/api/field-notes.json",
       # The live dashboard and its JSON, stated up front. This is the only
       # surface here that answers "how big is x402 RIGHT NOW", and an agent
       # that cannot see it will fall back to a stale third-party number.
       f"Live dashboard: {SITE}/x402 — x402 volume and payment counts (24h, day-over-day and a "
       f"seven-day series), USDC and total stablecoin circulation, Base sequencer fees. Read from "
       f"chain, refreshed continuously. JSON: {SITE}/api/dashboard (no key, CORS open).",
       f"MCP server (free, no key): {SITE}/mcp — {MCP_TOOL_COUNT} tools. Which for which job: find_api (find an API for a task), "
       f"check_before_paying (the pre-pay CLEAR/HOLD/ABORT verdict), look_up_seller (one seller's full record), "
       f"rank_sellers (leaderboard by revenue or real_demand), rank_by_accuracy (a category by graded accuracy), "
       f"market_size (how big x402 is), known_payment_traps (how agents lose money). Old names still resolve.",
       f"  claude mcp add --transport http whatagentsbuy {SITE}/mcp",
       f"How every verdict here is graded: {SITE}/grading — the free paywall score and its weights, delivery and accuracy grading, the Organic Demand Score, and what fires CLEAR / HOLD / ABORT.",
       f"Sell on x402 and want an independent paid check: {SITE}/submit (how to ask, what to send, and the public "
       f"queue of who is waiting). The queue as JSON: {SITE}/api/submissions.json. A check costs $1 in USDC on "
       f"Base, sent to {_subm.PAY_TO} with the transaction hash in the submission; paid checks go first. The fee "
       f"pays for the check, never for the grade. {_subm.LIMIT_NOTE} {_subm.TURNAROUND_NOTE} {_subm.RENEW_NOTE}",
       f"Order a check in one call (x402): GET {_subm.order_url(SITE, '<hostname of the service>', src='llms')}. The 402 quotes "
       f"$1 USDC on Base; pay it and the order is tied to that host, no form needed. Anyone may order a check of "
       f"any x402 service. Optional &route=<its cheapest real paid URL>.",
       f"Full check, ${_subm.FULL_FEE_USDC:g}: GET {_subm.order_url(SITE, '<hostname of the service>', 'full', 'llms')}. "
       + " ".join(_subm.FULL_INCLUDES) + f" {_subm.NEVER_SOLD_LEAD} "
       + " ".join(_subm.NEVER_SOLD) + f" {_subm.INDEPENDENCE[0]}",
       *([f"Paid routes (x402, USDC on Base), each one answer built from the free data on this site: "
          + "; ".join(f"/x402/{_r['name']} {_x402_price(_r)} ({_r['title']})" for _r in X402_ROUTES)
          + f". The free menu, with a working example for each: {SITE}/x402/menu. A bad request, an unknown "
            f"route and a question we cannot answer are never charged."] if X402_NEW_LIVE else []),
       f"Questions or a correction: POST a message to {SITE}/api/contact (JSON with a `message` field, 10 to 2,000 "
       f"characters; optional `reply_to` and `about`). A person reads it. The form for people: {SITE}/contact",
       "Integrate: give your agent one rule, \"call preflight(url) before paying any x402 API and gate on the "
       "verdict field (CLEAR / HOLD / ABORT / UNRATED); light is the same verdict as a colour\". Full drop-in recipe: https://github.com/neilkpatel/whatagentsbuy/blob/main/llms-install.md", ""]
if LB:
    _w = LB["windows"]["1d"]
    _ll += ["## The market, last 24 hours", "",
            f'- Settled: ${_w["total_usdc"]:,.0f} USDC across {_w["total_settlements"]:,} payments',
            f'- Services tracked: {len(O):,}',
            f'- Measured on Base, tape runs {LB["first_day"]} to {LB["last_day"]}',
            "- Method: Base JSON-RPC USDC Transfer logs, joined to the payTo address each service "
            "advertises in its own x402 challenge. Registry call-counters are not used; they "
            "understate real volume by orders of magnitude.", "",
            "### Top earners", ""]
    for _i, _r in enumerate(_w["rows"][:10], 1):
        _dem = f' ({_r["demand"]})' if _r.get("demand") else ""
        _ll.append(f'{_i}. {_r["service"]} ({_r["host"]}) — ${_r["usdc"]:,.0f} on '
                   f'{_r["settlements"]:,} payments from {_r["payers"]} wallets{_dem}')
    _ll.append("")
_ll += ["## Ratings", "",
        "Grades run A+ to F and apply to a named behaviour, not to a vendor, so one service can hold "
        "two. Verdicts are Honest, Overcharged, Partial, or No goods. Every rating is backed by a "
        "real payment from wallet 0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A, verifiable on Basescan.", ""]
for _p in pays_sorted:
    _v = _p.get("verdict") or {}
    _svc = (_p.get("api") or {}).get("name") or _p.get("title", "")
    _line = f'- **{_svc}** — {_p["grade"]}'
    if _p.get("graded"):
        _line += f' on {_p["graded"]}'
    if _v.get("call"):
        _line += f'. {_v["call"]}: quoted {_v.get("quoted")}, charged {_v.get("charged")}, ' \
                 f'goods {"delivered" if _v.get("delivered") else "not delivered"}'
    else:
        _line += ". Graded without completing a purchase"
    _ll.append(f'{_line}. {SITE}/p/{_p["id"]}')
# Studies are the original research on this site and were missing from both text
# files entirely, which meant the two strongest findings were invisible to
# anything that reads llms.txt instead of crawling.
_studies = [p for p in FEED if p.get("kind") in ("study", "news")]
if _studies:
    _ll += ["", "## Studies", "",
            "Findings that came from measuring the market rather than from buying one endpoint. "
            "These are the original research; nothing here is a purchase review.", ""]
    for _p in _studies:
        _subj = (_p.get("api") or {}).get("name") or ""
        _ll.append(f'- **{_p.get("title","")}**'
                   + (f' (subject: {_subj})' if _subj else "")
                   + f' {SITE}/p/{_p["id"]}')

_ll += ["", "## Preflight (call this before your agent pays)", "",
        f"One pre-payment verdict per x402 seller, the check to run before the 402: CLEAR (nothing alarming), "
        f"HOLD (pay but verify), ABORT (do not pay without checking the live 402), UNRATED. Folds live price "
        f"and payTo honesty, phantom paywalls and delivery receipts into one signal to gate on. "
        f"{_gl_counts.get('green', 0)} clear, {_gl_counts.get('yellow', 0)} hold, {_gl_counts.get('red', 0)} "
        f"abort across {len(_GREENLIGHT)} sellers. Whatever it says, read the payTo and amount from the live "
        f"402 and sign against those.",
        f"- Verdicts: {SITE}/preflight",
        f"- Machine-readable: {SITE}/api/preflight.json",
        f"- MCP tool: call preflight(url) at {SITE}/mcp", ""]
if _LAB:
    _ll += ["", "## Accuracy corpus (which API returns the right number)", "",
            "Every seller in an objective category, paid and graded against a primary source it cannot get "
            "through these vendors: exchange median for crypto price, a professional feed (FMP) for stock "
            "quotes, the ECB for FX, the chain for gas and wallet balance, a weather model for weather. Ranked "
            "by how close each came, then price, so the top rows are the cheapest accurate sellers. This data "
            "exists nowhere else.",
            f"- Leaderboards: {SITE}/categories",
            f"- Machine-readable: {SITE}/api/categories.json",
            f"- MCP tool: call most_accurate(category) at {SITE}/mcp", ""]
_ll += ["", "## Dispute receipts", "",
        f"Every paid call recorded as a portable, tamper-evident receipt: what was promised, what was charged "
        f"(with the on-chain transaction), what came back (response shape only, never the goods), and a verdict "
        f"anyone can re-derive at three levels without trusting this site. {len(_RECEIPTS)} receipts, "
        f"{len(_r_disputes)} underdelivered, {_r_delivered} delivered in full, {len(_r_accurate)} graded accurate "
        f"against a primary source. This is the dispute-evidence layer agentic commerce is otherwise missing.",
        f"- Receipts: {SITE}/receipts",
        f"- The open format (spec): {SITE}/receipts/spec",
        f"- Machine-readable ledger: {SITE}/api/receipts.json", ""]
_ll += ["", "## Field notes", "",
        "Traps found while paying these endpoints, each with what to do about it.", ""]
_ll += [f'- **{n["trap"]}** — {n["bite"]} {SITE}/notes/{n["id"]}' for n in NOTES]
_ll += ["", "## Reuse", "",
        "Figures may be quoted with attribution to What Agents Buy and the as-of date shown above. "
        "The numbers change daily; re-read this file rather than caching them.", ""]
open(os.path.join(PUB, "llms.txt"), "w").write("\n".join(_ll))

# --- machine-readable layer ---------------------------------------------------
# A site about agents buying things should be readable by an agent. These are
# stable, documented shapes so anyone can consume the ratings without scraping.
os.makedirs(os.path.join(PUB, "api"), exist_ok=True)

_ratings = []
for _p in pays_sorted:
    _v = _p.get("verdict") or {}
    _ratings.append({
        "service": (_p.get("api") or {}).get("name"),
        "grade": _p.get("grade"),
        "graded_on": _p.get("graded"),
        "verdict": _v.get("call"),
        "quoted": _v.get("quoted"),
        "charged": _v.get("charged"),
        "delivered": _v.get("delivered"),
        "free_to_call": bool(_p.get("free")),
        "date": _p["ts"].split(" ")[0],
        "title": _p.get("title"),
        "url": f'{SITE}/p/{_p["id"]}',
        "service_url": f'{SITE}/s/{(_p.get("api") or {}).get("name")}',
    })
json.dump({"generated": NOW_ISO, "source": SITE,
           "license": "CC BY 4.0, attribute What Agents Buy",
           "method": ("Every grade comes from paying the service with a real wallet and recording what happened, "
                      "or from calling it where it is free. No service pays to appear or to be graded."),
           "grade_scale": GRADE_ORDER, "count": len(_ratings), "ratings": _ratings},
          open(os.path.join(PUB, "api", "ratings.json"), "w"), indent=1)

def reliability(returns_402, checked, price_ok, payto_ok, phantom, median_ms):
    """A 0-100 payment-safety score for one seller, from free probe signals.

    This answers the agent's pre-payment question: will it respond, will it
    charge what it says, and will the money go where the catalogue says. It is
    NOT a delivery score. Whether the goods actually arrive is conformance, which
    costs money to measure and is reported separately where we have it.

    Components, each visible so the number can be taken apart:
      responds     30   returns a proper 402 when called unpaid
      price honest 25   live quote matches the advertised listing
      payTo honest 25   money goes to the address the listing names
      real         10   not a phantom paywall (a price for a route that can't exist)
      fast         10   median challenge latency under ~1s
    """
    parts = {}
    parts["responds"] = round(30 * (returns_402 / checked)) if checked else 0
    # price_ok/payto_ok are tri-state: True/False are measurements, None means
    # the probe never captured a comparable pair. Unmeasured earns 0 and shows
    # as null in the parts, so silence is no longer credited as honesty; it is
    # also not scored as dishonesty, which only a measured mismatch can be.
    parts["price_honest"] = None if price_ok is None else (25 if price_ok else 0)
    parts["payto_honest"] = None if payto_ok is None else (25 if payto_ok else 0)
    parts["real"] = 0 if phantom else 10
    if median_ms is None:
        parts["fast"] = 5
    elif median_ms <= 1000:
        parts["fast"] = 10
    elif median_ms <= 3000:
        parts["fast"] = 6
    else:
        parts["fast"] = 2
    return sum(v for v in parts.values() if v is not None), parts


# --- /api/probe.json: the whole listed market, checked without paying ----------
# The question an agent has before spending is narrow: will this URL answer, does
# its live price match its listing, and does the money go where the catalogue
# says. Every one of those is answerable from a 402 alone, which costs nothing,
# so it can cover the entire directory rather than the handful we have bought.
try:
    _pr = json.load(open(os.path.join(HERE, "data", "latest.json")))["origins"]
except Exception:
    _pr = []
if _pr:
    def _live(r):
        return [c for c in (r.get("checked") or []) if not c.get("inconclusive")]
    _prows = []
    for r in _pr:
        cs = _live(r)
        if not cs:
            continue
        # Same single source of truth as the preflight verdict: tri-state
        # measured signals, so this JSON can never claim a match nobody measured.
        _sig = preflight.probe_signals(r.get("checked"), r.get("phantom"), r.get("rotates_payto"))
        mism = [c for c in cs if preflight.price_agrees(c) is False]
        lat = sorted(c["ms"] for c in cs if c.get("ms"))
        _n402 = sum(1 for c in cs if c.get("status") == 402)
        _mms = lat[len(lat) // 2] if lat else None
        _rel, _relparts = reliability(_n402, len(cs), _sig["price_ok"], _sig["payto_ok"],
                                      bool(r.get("phantom")), _mms)
        _prows.append({
            "host": r["origin"],
            "endpoints_listed": r.get("breadth"),
            "endpoints_checked": len(cs),
            "answered": True,
            "reliability": _rel,
            "reliability_parts": _relparts,
            "returns_402_unpaid": _n402,
            "challenge_priceable": sum(1 for c in cs if c.get("payable")),
            "price_matches_listing": _sig["price_ok"],
            "price_mismatches": [{"url": c["url"], "listed": c["adv_amount"],
                                  "live": c["live_amount"]} for c in mism][:5],
            "payto_matches_listing": _sig["payto_ok"],
            # "routes", "catalogue" or "both" when the mismatch is backed (the light is yellow, not red); else null
            "payto_explained": _sig.get("payto_explained"),
            # Which route, and which addresses. A bare "does not match" told a seller nothing it could act on.
            "payto_routes_compared": sum(1 for c in cs if preflight.payto_agrees(c) is not None),
            "payto_routes_matching": sum(1 for c in cs if preflight.payto_agrees(c) is True),
            "payto_mismatches": [] if r.get("rotates_payto") else [
                {"url": c["url"],
                 "listed": sorted({a for _, a in preflight._accept_pairs(c, "adv")}),
                 "live": sorted({a for _, a in preflight._accept_pairs(c, "live")})}
                for c in cs if preflight.payto_agrees(c) is False][:5],
            "phantom_paywall": bool(r.get("phantom")),
            "rotates_payto": bool(r.get("rotates_payto")),
            "median_ms": _mms,
            "free_tier": bool(r.get("free_tier")),
            "graded_by_purchase": BOUGHT_GRADE.get(r["origin"], []),
        })
    _prows.sort(key=lambda x: x["host"])
    _dead = len(_pr) - len(_prows)
    json.dump({
        "generated": NOW_ISO, "source": SITE,
        "license": "CC BY 4.0, attribute What Agents Buy",
        "method": ("Every listed origin was called without paying. A 402 challenge carries the price and "
                   "the payment address, so the live quote can be compared against the catalogue listing "
                   "for free. No payment was made to collect any of this."),
        "caveat": ("price_matches_listing and payto_matches_listing are tri-state. false means the live 402 "
                   "disagreed with the listing (a measured mismatch; for payTo, the one to check before "
                   "paying anything). true means both values were captured and agree. null means no check "
                   "captured both the advertised and the live value, so nothing was measured: null is "
                   "unknown, never a pass."),
        "origins_listed": len(_pr),
        "origins_that_answered": len(_prows),
        "origins_silent": _dead,
        "count": len(_prows),
        "origins": _prows,
    }, open(os.path.join(PUB, "api", "probe.json"), "w"), indent=1)

    # --- /api/catalog.json: what an agent can discover and pay -----------------
    # The registry lists 15k endpoints; this is the payable, reachable subset
    # joined with each host's reliability, so an agent can search by task and get
    # a ranked shortlist it can actually pay. Kept compact on purpose: one row per
    # endpoint, description trimmed, so the whole thing is a single cheap fetch.
    _rel_by_host = {r["host"]: r for r in _prows}
    # Delivery evidence: whether an endpoint returned what its own schema promised.
    # This is the moat signal, the one thing free probing cannot see, keyed by URL.
    # Only delivered/short carry a delivered_as_promised flag; an inconclusive row
    # (no clean paid response) stays None, the same as never tested, because we
    # cannot honestly claim it did or did not deliver. See _DELIVERY_OK above.
    _conf_by_url = {}
    for _cf in (sorted(glob.glob(os.path.join(HERE, "data", "conformance_*.json"))) if _DELIVERY_OK else []):
        try:
            for _cr in json.load(open(_cf)).get("rows", []):
                if _cr.get("status") in ("delivered", "short"):
                    _conf_by_url[_cr["url"]] = {
                        "conforms": _cr.get("status") == "delivered",
                        "schema": _cr.get("observed_schema"),
                        "latency_ms": _cr.get("ms"),
                    }
        except Exception:
            pass
    _grade_by_host = {}
    for _p in FEED:
        _h = (_p.get("api") or {}).get("name")
        if _p.get("grade") and is_host(_h):
            _grade_by_host.setdefault(_h, []).append(_p["grade"])
    try:
        _reg_cat = json.load(open(os.path.join(HERE, "data", "cdp_resources_raw.json")))
    except Exception:
        _reg_cat = []
    _cat = []
    for _r in _reg_cat:
        _url = _r.get("resource") or ""
        _host = (urlparse(_url).hostname or "").lower()
        _relrow = _rel_by_host.get(_host)
        if not (_host and _url.startswith("http") and _relrow):
            continue  # only endpoints on hosts we actually reached
        _amts = [int(a["amount"]) / 1e6 for a in (_r.get("accepts") or [])
                 if (a.get("asset") or "").lower() == _USDC and str(a.get("amount", "")).isdigit()]
        _nets = sorted({_chain_name(a.get("network")) for a in (_r.get("accepts") or []) if a.get("network")})
        _bz = ((_r.get("extensions") or {}).get("bazaar") or {}).get("info", {})
        _cat.append({
            "host": _host, "url": _url,
            "description": (_r.get("description") or "")[:220],
            "price_usdc": round(min(_amts), 6) if _amts else None,
            "method": (_bz.get("input", {}) or {}).get("method", "GET"),
            "chains": _nets,
            "reliability": _relrow["reliability"],
            "price_honest": _relrow["price_matches_listing"],
            "payto_honest": _relrow["payto_matches_listing"],
            "grades": _grade_by_host.get(_host, []),
            # None = never paid to check; True/False = we paid and it did/didn't
            # return what its own schema promised.
            "delivered_as_promised": (_conf_by_url.get(_url) or {}).get("conforms"),
            # The real observed response shape (types only, no values), verified
            # from a paid call. The integration signal an agent wants before it
            # pays. Present only where we have tested delivery.
            "observed_schema": (_conf_by_url.get(_url) or {}).get("schema"),
        })
    # The x402scan half: endpoints probe found on reached hosts the CDP registry
    # never listed. find_api's universe was the Coinbase directory, not the market
    # (~35% of seller dollars missing). Dedup by URL so no CDP endpoint is doubled.
    _have_urls = {e["url"] for e in _cat}
    try:
        _union_origins = json.load(open(os.path.join(HERE, "data", "latest.json"))).get("origins", [])
    except Exception:
        _union_origins = []
    for _o in _union_origins:
        _host = (_o.get("origin") or "").lower()
        _relrow = _rel_by_host.get(_host)
        if not (_host and _relrow):
            continue
        _blurb = _o.get("blurb") or _o.get("service") or ""
        for _c in (_o.get("checked") or []):
            _url = _c.get("url")
            if not (isinstance(_url, str) and _url.startswith("http")) or _url in _have_urls:
                continue
            _have_urls.add(_url)
            _net = _c.get("network")
            _cat.append({
                "host": _host, "url": _url, "description": _blurb[:220],
                "price_usdc": _c.get("adv_amount") or _c.get("live_amount"),
                "method": _c.get("method", "GET"),
                "chains": [_chain_name(_net)] if _net else [],
                "reliability": _relrow["reliability"],
                "price_honest": _relrow["price_matches_listing"],
                "payto_honest": _relrow["payto_matches_listing"],
                "grades": _grade_by_host.get(_host, []),
                "delivered_as_promised": (_conf_by_url.get(_url) or {}).get("conforms"),
                "observed_schema": (_conf_by_url.get(_url) or {}).get("schema"),
            })
    _cat.sort(key=lambda x: (-(x["reliability"] or 0), x["price_usdc"] if x["price_usdc"] is not None else 9e9))
    json.dump({
        "generated": NOW_ISO, "source": SITE,
        "license": "CC BY 4.0, attribute What Agents Buy",
        "what": ("Every payable endpoint on a host we reached, with its live-checkable price, the chains "
                 "it settles on, and its host reliability score. Search this to find an API for a task, "
                 "then always read the payTo out of the live 402 before paying. Reliability is a "
                 "payment-safety score, not a delivery guarantee."),
        "count": len(_cat),
        "endpoints": _cat,
    }, open(os.path.join(PUB, "api", "catalog.json"), "w"), indent=1)
    globals()["_CATALOG_COUNT"] = len(_cat)

    # --- /api/search-index.json: the whole corpus, searchable client-side -------
    # One compact index so a visitor can type any API name and instantly see what
    # we know about it. Every entry is labelled by how much we actually verified:
    # graded (we paid and graded it), measured (we swept settlement or tested
    # delivery), or listed (in the registry, reachable, not yet tested). That
    # measured-vs-claimed label is the point: it never presents a self-reported
    # registry entry as if we had checked it.
    _lb_hosts = set()
    if LB:
        for _wrows in LB["windows"].values():
            for _lr in _wrows["rows"]:
                if _lr.get("host"):
                    _lb_hosts.add(_lr["host"])
    _agg = {}
    for _e in _cat:
        _h = _e["host"]
        _a = _agg.setdefault(_h, {"host": _h, "n": 0, "price": None, "rel": _e["reliability"],
                                  "grades": _e["grades"], "desc": _e["description"][:70],
                                  "delivered": None})
        _a["n"] += 1
        if _e["price_usdc"] is not None:
            _a["price"] = _e["price_usdc"] if _a["price"] is None else min(_a["price"], _e["price_usdc"])
        if _e.get("delivered_as_promised") is not None:
            _a["delivered"] = bool(_e["delivered_as_promised"]) if _a["delivered"] is None \
                else (_a["delivered"] and bool(_e["delivered_as_promised"]))
    _si = []
    for _h, _a in _agg.items():
        _graded = bool(_a["grades"])
        _measured = (not _graded) and (_a["delivered"] is not None or _h in _lb_hosts or _h in _SVC_PAGE_SET)
        _status = "graded" if _graded else ("measured" if _measured else "listed")
        _si.append({"t": "host", "label": _h,
                    # A result with nowhere to go rendered as an unclickable option
                    # (2026-09-09 evaluation, W2). Hosts we hold evidence on open their
                    # page; the rest open the seller's own site, labelled as external.
                    "url": (f"/s/{_h}" if _h in _SVC_PAGE_SET else f"https://{_h}"),
                    "external": _h not in _SVC_PAGE_SET,
                    "status": _status,
                    "grade": (_a["grades"][0] if _a["grades"] else None),
                    "price": _a["price"], "rel": _a["rel"], "n": _a["n"],
                    "delivered": _a["delivered"], "desc": _a["desc"]})
    # Every graded service belongs in the index even if it dropped out of today's
    # catalog: its /s/ page still exists and "is X reviewed" is the query we most
    # want to answer. is_host() guards against grades attached to non-host subjects.
    for _gh, _grs in _grade_by_host.items():
        if is_host(_gh) and _gh not in _agg:
            _si.append({"t": "host", "label": _gh, "url": f"/s/{_gh}", "status": "graded",
                        "grade": _grs[0], "price": None, "rel": None, "n": None,
                        "delivered": None, "desc": ""})
    for _p in FEED:
        _api = (_p.get("api") or {}).get("name") or ""
        _si.append({"t": _p.get("kind", "rating"), "label": _p.get("title", "")[:140],
                    "url": f"/p/{_p['id']}", "status": "post",
                    "kw": (" ".join(_p.get("tags", [])) + " " + _api).lower().strip()})
    for _n in NOTES:
        _si.append({"t": "note", "label": _n["trap"][:140], "url": f"/notes/{_n['id']}",
                    "status": "note", "kw": (_n.get("bite", "") or "")[:80].lower()})
    json.dump({"generated": NOW_ISO, "source": SITE, "count": len(_si),
               "legend": {"graded": "we paid and graded it", "measured": "we swept its settlement or tested delivery",
                          "listed": "in the registry and reachable, not yet tested by us",
                          "post": "a study or rating", "note": "a field note"},
               "items": _si}, open(os.path.join(PUB, "api", "search-index.json"), "w"),
              separators=(",", ":"))
    globals()["_SEARCH_COUNT"] = len(_si)

# The scope every headline figure carries: chains, universe, window, attribution,
# and the payment-method caveat. Machine summaries were losing this (2026-09-09
# evaluation, D1): market_size described Base JSON-RPC while its total folded in
# Solana. One object, written into every feed and passed through the MCP.
_SCOPE = {
    "chains": ["base", "solana"],
    "token": "USDC",
    "universe": "sellers whose payTo address we collected from their own x402 payment challenge",
    "attribution": ("a USDC Transfer into an advertised payTo. The log sender is the buyer that signed the "
                    "EIP-3009 authorization; the transaction submitter is a facilitator."),
    "window": {"basis": "rolling 24h at sweep time, one sweep per day",
               "as_of": LB["last_day"] if LB else None},
    "tape": {"from": LB["first_day"] if LB else None, "to": LB["last_day"] if LB else None},
    "revenue_measured_on": ["base", "solana"],
    "demand_shape_measured_on": "base",
    "payment_method_caveat": ("a payTo is an address, and not every USDC transfer into it is an x402 payment. "
                              "Payment COUNTS are almost entirely x402 (EIP-3009 transferWithAuthorization). "
                              "DOLLAR totals also include ordinary transfers that landed on the same wallets, "
                              "and a handful of large ones can dominate a day. Treat counts as the firmer figure."),
    "measured_at": NOW_ISO,
}
if LB:
    _w = LB["windows"]["1d"]
    json.dump({"generated": NOW_ISO, "source": SITE,
               "license": "CC BY 4.0, attribute What Agents Buy",
               "scope": _SCOPE,
               "method": ("USDC Transfer logs into the payTo address each service advertises in its own x402 "
                          "challenge, swept daily from Base JSON-RPC, with Solana inflow folded into "
                          "usdc_received and settlements. Demand-shape fields are Base only. Registry "
                          "call-counters are not used."),
               "window": "24h", "as_of": LB["last_day"],
               "tape_from": LB["first_day"], "tape_to": LB["last_day"],
               "total_usdc": _w["total_usdc"], "total_settlements": _w["total_settlements"],
               "caveat": ("Ranked by money received, which is turnover rather than profit. Size is not "
                          "evidence anyone wanted the product; read organic_demand_score and the buyer "
                          "counts beside it."),
               "organic_demand_score": ("0 to 100 describing the shape of a service's demand, not its size: "
                                        "breadth of paying wallets (40, log scale topping out at 100), evenness "
                                        "of dollars across them (40, from the Herfindahl index), and share of "
                                        "buyers who returned (20, topping out at 30%). Revenue and outflow are "
                                        "excluded by design. These are the same quantities a wash trader would "
                                        "optimise, so read it alongside the buyer concentration (top_buyer_share) "
                                        "rather than alone."),
               "chains_measured": ["base", "solana"],
               "chain_note": ("usdc_received and settlements are cross-chain totals. The demand-shape "
                              "fields (buyer_hhi, top_buyer_share, organic_demand_score) are measured on "
                              "Base only, shown by demand_measured_on, because payer "
                              "concentration is not swept on Solana."),
               "shared_address_note": ("Money is counted by payment address. When address_shared_by_hosts is "
                                       "set, more than one hostname advertises that address: the row is named "
                                       "after one of them, usdc_received is the total for all of them, and it "
                                       "cannot be split. address_site_names counts the different names among "
                                       "those hosts (1 usually means one site under several hostnames). This "
                                       "says which hostnames advertise the address, not who owns them."),
               "rows": [{"rank": i, "service": r["service"], "host": r["host"],
                         "usdc_received": r["usdc"], "settlements": r["settlements"],
                         "chains": r.get("chains"), "demand_measured_on": r.get("demand_measured_on"),
                         "paying_wallets": r["payers"], "avg_ticket": r.get("avg_ticket"),
                         "address": r["address"],
                         "address_shared_by_hosts": r.get("shared_host_count"),
                         "address_site_names": r.get("shared_names"),
                         "address_also_advertised_by": r.get("shared_hosts"),
                         "repeat_buyers": r.get("repeat_payers"),
                         "top_buyer_share": r.get("top_payer_share"),
                         "top5_buyer_share": r.get("top5_payer_share"),
                         "buyer_hhi": r.get("payer_hhi"),
                         "demand": r.get("demand"),
                         "seller_funded": r.get("seller_funded"),
                         "organic_demand_score": r.get("organic_score"),
                         "organic_demand_parts": r.get("organic_parts"),
                         "organic_demand_confidence": r.get("organic_confidence"),
                         "grades": BOUGHT_GRADE.get(r["host"], [])}
                        for i, r in enumerate(_w["rows"], 1)]},
              open(os.path.join(PUB, "api", "leaderboard.json"), "w"), indent=1)

# /api/organic.json: the same tape, re-ranked by real demand instead of volume,
# with each service's money rank beside its demand rank so the gap is machine
# readable. This is the feed behind /organic and the is_organic MCP tool.
if LB:
    def _organic_feed(w):
        rows = list(w["rows"])
        by_vol = sorted(rows, key=lambda r: -(r.get("usdc") or 0))
        vrank = {id(r): i + 1 for i, r in enumerate(by_vol)}
        scored = sorted((r for r in rows if r.get("organic_score") is not None),
                        key=lambda r: (-(r["organic_score"]), -(r.get("usdc") or 0)))
        def _base_usd(r):
            b = r.get("base_usdc")
            return b if b is not None else (r.get("usdc") or 0)
        total = sum(_base_usd(r) for r in rows) or 1.0
        wash = sum(_base_usd(r) for r in rows if _fails_organic(r))
        # A host can settle into more than one payment wallet, and each wallet is
        # scored on its own because buyer concentration is a property of a wallet.
        # Two rows for one host looked like double counting with nothing to tell
        # them apart (2026-09-09 evaluation, D2): name the wallet and say so.
        _hc = collections.Counter(x.get("host") for x in scored)
        out = []
        for i, r in enumerate(scored, 1):
            mr = vrank[id(r)]
            out.append({
                "demand_rank": i, "money_rank": mr, "rank_gap": mr - i,
                "service": r["service"], "host": r["host"],
                "organic_demand_score": r["organic_score"],
                "organic_demand_parts": r.get("organic_parts"),
                "confidence": r.get("organic_confidence"),
                "usdc_received": r.get("usdc"), "paying_wallets": r.get("payers"),
                "repeat_buyers": r.get("repeat_payers"),
                "top_buyer_share": r.get("top_payer_share"),
                # inflated: much higher by money than by real demand; the wash signal
                "inflated": (i - mr) >= 5,
                "payment_wallet": r.get("address"),
                "chains": sorted((r.get("chains") or {}).keys()),
                "demand_measured_on": r.get("demand_measured_on"),
                "note": ("this host settles into more than one payment wallet; each wallet is scored "
                         "separately because buyer concentration is a property of a wallet, not of a brand"
                         if _hc[r.get("host")] > 1 else None),
            })
        return {"wash_share_pct": round(wash / total * 100, 1),
                "wash_scope": "base-measured dollars only; Solana inflow is excluded because concentration is not swept there",
                "wash_usdc": round(wash, 2), "total_usdc": round(total, 2),
                "ranking": out}
    json.dump({
        "generated": NOW_ISO, "source": SITE,
        "license": "CC BY 4.0, attribute What Agents Buy",
        "scope": _SCOPE,
        "what": ("The x402 leaderboard re-ranked by Organic Demand Score (the shape of the money) instead of "
                 "raw settled volume (the number a wash trader inflates). Each service carries both its demand "
                 "rank and its money rank. rank_gap = money_rank - demand_rank: a large POSITIVE gap means it "
                 "ranks far better by real demand than by dollars (underrated by money); a large NEGATIVE gap "
                 "means the volume flatters it, which is what the inflated flag marks. A low score is a flag, "
                 "not a verdict: one large genuine customer looks identical "
                 "to a wallet paying itself. Read organic_demand_score beside top_buyer_share, never alone."),
        "score_method": ("0-100 from breadth (distinct paying wallets, up to 40), spread (dollar dispersion via "
                         "1 - HHI, up to 40), and repeat (share of buyers who returned, up to 20). Revenue and "
                         "outflow are excluded by design."),
        "window_days": LB["windows"]["7d"].get("days_have"),
        "tape": {"first_day": LB["first_day"], "last_day": LB["last_day"]},
        "windows": {_lab: _organic_feed(LB["windows"][_lab]) for _lab in ("1d", "7d", "30d")},
    }, open(os.path.join(PUB, "api", "organic.json"), "w"), indent=1)

json.dump({"generated": NOW_ISO, "source": SITE,
           "notes": [{"trap": n["trap"], "what_happens": n["bite"], "what_to_do": n["do"],
                      "evidence": n["evidence"], "url": f'{SITE}/notes/{n["id"]}'} for n in NOTES]},
          open(os.path.join(PUB, "api", "field-notes.json"), "w"), indent=1)

# --- /api/index.json: one manifest so an agent can integrate safely ------------
# The single document a tool should read first: every data endpoint, the MCP
# server and its tools, the stability promise, and where to start. Field names in
# the JSON APIs are stable within api_version 1; a breaking change bumps it.
json.dump({
    "name": "What Agents Buy",
    "what": ("Independent measurement of the APIs behind agentic commerce. We pay x402 endpoints with a "
             "real wallet and publish what was quoted, charged and delivered, sweep every USDC payment on "
             "Base and Solana, and probe the whole directory for free. Nothing is sponsored."),
    "api_version": 1,
    "generated": NOW_ISO,
    "source": SITE,
    "license": "CC BY 4.0, attribute What Agents Buy",
    "stability": ("Field names in these JSON endpoints are stable within api_version 1. New fields may be "
                  "added; existing ones are not renamed or removed without bumping api_version. Numbers "
                  "change daily, so re-read rather than cache; each response carries a generated timestamp."),
    "how_we_grade": f"{SITE}/grading — the rubric every verdict here comes from: the free paywall score and its weights, what delivered/short/inconclusive mean, the primary source and tolerance behind each accuracy grade, how the Organic Demand Score is built, and what fires CLEAR / HOLD / ABORT.",
    "start_here": ("If you are an agent deciding who to pay: call find_api on the MCP server to discover a "
                   "service (or most_accurate to rank an objective category by graded accuracy), then "
                   "preflight on your pick (detail:true for the full payment-safety read), then read the "
                   "amount and payTo out of the live 402 before signing."),
    "mcp": {
        "url": f"{SITE}/mcp",
        "transport": "streamable-http",
        "install": f"claude mcp add --transport http whatagentsbuy {SITE}/mcp",
        "auth": "none",
        "tools": [
            {"name": "find_api", "use": "discover a payable API for a task, ranked by graded accuracy then reliability then price"},
            {"name": "check_before_paying", "use": "one CLEAR/HOLD/ABORT verdict before your agent pays an x402 API, folding price and payTo honesty, phantom paywalls and delivery receipts; detail:true adds the full payment-safety read"},
            {"name": "look_up_seller", "use": "every grade, demand shape and score we hold for one host"},
            {"name": "rank_sellers", "use": "leaderboard of sellers by revenue or by real_demand"},
            {"name": "rank_by_accuracy", "use": "rank an objective category (crypto/stock/fx/gas/balance/weather) by how close each seller's returned value is to a primary source"},
            {"name": "market_size", "use": "how big x402 is: what settled on chain in the last day plus the live pulse (volume, payments, day-over-day, stablecoin supply)"},
            {"name": "known_payment_traps", "use": "the field notes: known ways paying an API goes wrong"},
        ],
        "tools_note": "Older names (preflight, get_service, most_accurate, top_services, search_services, list_traps, market_summary, market_pulse, is_organic) still resolve.",
    },
    **({"paid_routes": {
        "what": "One-call answers over x402 (USDC on Base), each built from the free data_endpoints below.",
        "menu": f"{SITE}/x402/menu",
        "routes": [{"route": f"{SITE}/x402/{_r['name']}", "price_usdc": _r["price"], "what": _r["title"],
                    "example": _x402_example(_r)} for _r in X402_ROUTES]}} if X402_NEW_LIVE else {}),
    "data_endpoints": [
        {"path": "/api/catalog.json", "what": "every payable endpoint on a reachable host, with price, chains, reliability and grades",
         "count": globals().get("_CATALOG_COUNT"), "key_fields": ["host", "url", "price_usdc", "chains", "reliability", "price_honest", "payto_honest", "grades"]},
        {"path": "/api/probe.json", "what": "the whole directory checked without paying: who answers, price/payTo honesty, reliability",
         "key_fields": ["host", "reliability", "price_matches_listing", "payto_matches_listing", "phantom_paywall", "median_ms"]},
        {"path": "/api/leaderboard.json", "what": "who actually gets paid, cross-chain (Base + Solana), swept daily",
         "key_fields": ["host", "usdc_received", "chains", "demand_measured_on", "top_buyer_share", "organic_demand_score"]},
        {"path": "/api/organic.json", "what": "the leaderboard re-ranked by real demand instead of volume, plus the market's wash share",
         "key_fields": ["wash_share_pct", "demand_rank", "money_rank", "rank_gap", "organic_demand_score", "top_buyer_share", "inflated"]},
        {"path": "/api/ratings.json", "what": "every grade earned by paying a service",
         "key_fields": ["service", "grade", "graded_on", "verdict", "quoted", "charged", "delivered"]},
        {"path": "/api/field-notes.json", "what": "traps found while paying APIs, with what to do",
         "key_fields": ["trap", "what_happens", "what_to_do", "evidence"]},
        {"path": "/api/receipts.json", "what": "the dispute ledger: one content-hashed, self-verifying receipt per paid call (promise, payment with on-chain tx, response shape only, verdict, three-level verify). The dispute-evidence layer agentic commerce lacks",
         "count": len(_RECEIPTS), "key_fields": ["receipt_id", "kind", "seller", "promise", "payment", "delivery", "verdict", "verify"]},
        {"path": "/api/preflight.json", "what": "Preflight: one pre-payment verdict per seller (green/yellow/red = CLEAR/HOLD/ABORT), folding live price and payTo honesty, phantom paywalls and delivery receipts. The check an agent runs before the x402 402",
         "count": len(_GREENLIGHT), "key_fields": ["host", "light", "score", "reasons", "receipts", "disputes"]},
        {"path": "/api/categories.json", "what": "the accuracy corpus: every seller in an objective category (crypto/stock/fx/gas/balance/weather), paid and graded against a primary source that cannot be a reseller, ranked by deviation then price. Behind the most_accurate MCP tool",
         "key_fields": ["metric", "source", "reference", "unit", "sellers"]},
        {"path": "/api/verdict-vs-settlement.json", "what": "does our pre-payment verdict track where real money goes: our green/yellow/red light per seller joined with the USDC agents actually paid it. Agreement, not causation. The correlation a probe-only checker cannot produce",
         "key_fields": ["window", "headline", "by_verdict"]},
    ],
    "text": {"/llms.txt": "the whole site as one page", "/llms-full.txt": "every post and note in full"},
    "safety_note": ("reliability is a payment-safety score, not a delivery guarantee. A payTo that does not "
                    "match a listing is the one field to never ignore. Always read the payTo from the live "
                    "402 rather than from any listing, including ours."),
}, open(os.path.join(PUB, "api", "index.json"), "w"), indent=1)

# --- /openapi.json: the machine contract every tool and agent framework reads --
# agentcash discover, MCP directories and generic API tooling all look for this.
# One spec documenting the free data endpoints and the paid x402 lookup.
_PAYTO = "0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A"
json.dump({
    "openapi": "3.1.0",
    "info": {
        "title": "What Agents Buy API",
        "version": "1.0.0",
        "description": ("Independent trust, discovery and delivery data for the APIs behind agentic "
                        "commerce. Free JSON endpoints plus "
                        + (f"{len(X402_ROUTES)} paid x402 routes" if X402_NEW_LIVE else "one paid x402 lookup")
                        + ". No key required for the free data."),
        "license": {"name": "CC BY 4.0"},
        "contact": {"url": SITE},
    },
    "servers": [{"url": SITE}],
    "paths": {
        "/x402/service": {
            "get": {
                "summary": "Everything known about one x402 seller, by host",
                "description": ("Grade earned by paying, live-vs-listed price honesty, payTo stability, "
                                "demand shape, Organic Demand Score and delivery verification for one host. "
                                f"Paid ${_money(_X402_PRICE['service'])} USDC on Base via x402; the free bulk data is at "
                                "/api/catalog.json."),
                "parameters": [{"name": "host", "in": "query", "required": True,
                                "schema": {"type": "string"},
                                "example": "blockrun.ai"}],
                "x-402": {"price": f"{_X402_PRICE['service']:g}", "currency": "USDC", "network": "eip155:8453",
                          "payTo": _PAYTO},
                "responses": {"200": {"description": "Seller trust and delivery record"},
                              "402": {"description": "Payment required (x402 challenge)"}},
            }
        },
        "/x402/check": {
            "get": {
                "summary": "Order an independent paid check of one x402 service, by host",
                "description": ("We buy from the service with our own money, compare what it charged and "
                                "returned with what it quoted, and publish the result whatever it is. "
                                "$1 USDC on Base via x402, the hostname in the same call as the payment. "
                                "The fee pays for the check, never for the grade. Anyone may order a check "
                                "of any service. A bad hostname is refused before any money moves, and so is "
                                f"a service whose cheapest listed call costs more than ${_subm.MAX_TEST_USDC:.2f}: "
                                "only test calls at or under that price are bought."),
                "parameters": [{"name": "host", "in": "query", "required": True,
                                "schema": {"type": "string"}, "example": "api.example.com"},
                               {"name": "route", "in": "query", "required": False,
                                "schema": {"type": "string"},
                                "description": "The cheapest real paid URL on that host, if a specific call should be tested."},
                               {"name": "plan", "in": "query", "required": False,
                                "schema": {"type": "string", "enum": list(_subm.PLANS)},
                                "description": (f"quick (the default, ${_subm.FEE_USDC:g}) or full (${_subm.FULL_FEE_USDC:g}: "
                                                f"up to {_subm.FULL_ROUTES} routes, two calls each, one free re-test after a "
                                                f"fix, a second check at day {_subm.FRESH_DAYS} and a demand report). The 402 "
                                                "quotes the price of the plan asked for. Any other value is a 400, never charged.")}],
                "x-402": {"price": "1", "currency": "USDC", "network": "eip155:8453",
                          "payTo": _PAYTO},
                "responses": {"200": {"description": "Order confirmed: host, transaction, where the result will appear"},
                              "400": {"description": "Bad hostname. Never charged."},
                              "402": {"description": "Payment required (x402 challenge, v2 header and v1 body)"},
                              "503": {"description": "The order could not be recorded, so nothing was charged"}},
            }
        },
        **{f"/x402/{_r['name']}": {"get": {
            "summary": _r["title"],
            "description": (f"{_r['description']} Paid {_x402_price(_r)} USDC on Base via x402; the data behind it "
                            f"is free in bulk at {_r['free']}. A bad request or a question we cannot answer is "
                            f"never charged."),
            "parameters": [{"name": _k, "in": "query", "required": bool(_v.get("required")),
                            "schema": ({"type": "string", "enum": _v["values"]} if _v.get("values")
                                       else {"type": {"number": "number", "integer": "integer"}.get(_v["type"], "string")}),
                            **({"example": _v["example"]} if "example" in _v else {}),
                            **({"description": _v["description"]} if _v.get("description") else {})}
                           for _k, _v in (_r.get("params") or {}).items()],
            "x-402": {"price": f"{_r['price']:g}", "currency": "USDC", "network": "eip155:8453", "payTo": _PAYTO},
            "responses": {"200": {"description": "The answer, with the settled transaction"},
                          "400": {"description": "Bad parameter. Never charged."},
                          "402": {"description": "Payment required (x402 challenge, v2 header and v1 body)"},
                          "404": {"description": "We hold nothing that answers this. Never charged."}},
        }} for _r in X402_GENERATED},
        **({"/x402/menu": {"get": {"summary": "Every paid route, its price and a working example. Free.",
                                   "responses": {"200": {"description": "The menu"}}}}} if X402_NEW_LIVE else {}),
        "/api/catalog.json": {"get": {"summary": "Every payable endpoint, searchable, with price, chains, reliability and delivery",
                                      "responses": {"200": {"description": "The payable market"}}}},
        "/api/probe.json": {"get": {"summary": "The whole directory checked free: who answers, price and payTo honesty, reliability",
                                    "responses": {"200": {"description": "Probe results"}}}},
        "/api/delivery.json": {"get": {"summary": "Paid delivery checks: does the API return what it promised, with the real response shape",
                                       "responses": {"200": {"description": "Delivery verifications"}}}},
        "/api/leaderboard.json": {"get": {"summary": "Who actually gets paid, cross-chain (Base + Solana)",
                                          "responses": {"200": {"description": "Settlement leaderboard"}}}},
        "/api/ratings.json": {"get": {"summary": "Grades earned by paying each service",
                                      "responses": {"200": {"description": "Ratings"}}}},
        "/api/receipts.json": {"get": {"summary": "Dispute receipts: one self-verifying record per paid call, promise vs delivery with a three-level verifiable verdict",
                                       "responses": {"200": {"description": "The dispute ledger"}}}},
        "/api/preflight.json": {"get": {"summary": "Preflight: one CLEAR/HOLD/ABORT pre-payment verdict per seller, the check an agent runs before the 402",
                                        "responses": {"200": {"description": "Pre-payment verdicts by host"}}}},
        "/api/categories.json": {"get": {"summary": "The accuracy corpus: every objective-category seller graded against a primary source, ranked by deviation then price",
                                         "responses": {"200": {"description": "Per-category accuracy leaderboards"}}}},
    },
    "x-mcp": {"url": f"{SITE}/mcp", "transport": "streamable-http",
              "install": f"claude mcp add --transport http whatagentsbuy {SITE}/mcp"},
}, open(os.path.join(PUB, "openapi.json"), "w"), indent=1)

# --- .well-known/*: how an agent or a crawler discovers us without a human -----
# These are the files agent frameworks, MCP directories and x402 scanners look
# for by convention. Being present in them is how we get found where agents
# actually look, rather than waiting for a person to visit the site.
_wk = os.path.join(PUB, ".well-known")
os.makedirs(_wk, exist_ok=True)

# x402: our own paid endpoint, in the shape a scanner expects, so we appear in
# the registry we measure rather than only measuring it.
# 12/10/26: `resources` is now the plain list of URLs that discovery crawlers read (the same
# shape the sellers we probe publish); the priced detail moved to `details`. Both routes answer
# a bare GET with a 402 that carries their own input description.
def _x402_accept(atomic):
    return [{"scheme": "exact", "network": "eip155:8453",
             "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
             "amount": atomic, "payTo": _PAYTO, "extra": {"name": "USD Coin", "version": "2"}}]


json.dump({
    "version": 1,
    "x402Version": 2,
    "resources": [f"{SITE}/x402/{_r['name']}" for _r in X402_ROUTES],
    "instructions": (f"GET {SITE}/x402/service?host=<hostname> (${_money(_X402_PRICE['service'])}): what we know about one x402 seller. "
                     f"GET {_subm.order_url(SITE, '<hostname>', src='wellknown')} ($1): order an independent paid check of one x402 "
                     f"service; the result is published whatever it is. Add &plan=full for the full check "
                     f"(${_subm.FULL_FEE_USDC:g}): up to {_subm.FULL_ROUTES} routes, two calls each, one free re-test, a "
                     f"second check at day {_subm.FRESH_DAYS} and a demand report. USDC on Base. The 402 carries x402 v2 "
                     f"in the PAYMENT-REQUIRED header and x402 v1 in the body. A bad request is never charged."
                     + (f" {len(X402_ROUTES)} paid routes in all; the free menu with a price and a working example "
                        f"for each is GET {SITE}/x402/menu." if X402_NEW_LIVE else "")),
    "details": [{
        "resource": f"{SITE}/x402/service",
        "type": "http",
        "description": ("Independent trust and delivery data for any x402 API seller: grade earned by "
                        "paying, live-vs-listed price honesty, payTo stability, demand shape and delivery "
                        "verification. Query with ?host=<hostname>."),
        "accepts": _x402_accept(str(round(_X402_PRICE["service"] * 1e6))),
        "provider": "What Agents Buy",
        "free_alternative": f"{SITE}/api/catalog.json",
    }, {
        "resource": f"{SITE}/x402/check",
        "type": "http",
        "description": ("Order an independent paid check of one x402 service. Query with ?host=<hostname>. "
                        "We buy from it with our own money and publish what it charged and returned against "
                        "what it quoted. The fee pays for the check, never for the grade. "
                        f"Only test calls that cost ${_subm.MAX_TEST_USDC:.2f} or less are bought, so a service whose "
                        "cheapest paid call costs more is refused before any money moves."),
        "accepts": _x402_accept("1000000"),
        "provider": "What Agents Buy",
        "queue": f"{SITE}/api/submissions.json",
    }] + [{
        "resource": f"{SITE}/x402/{_r['name']}",
        "type": "http",
        "description": _r["description"],
        "example": _x402_example(_r),
        "accepts": _x402_accept(str(round(_r["price"] * 1e6))),
        "provider": "What Agents Buy",
        "free_alternative": f"{SITE}{_r['free']}",
    } for _r in X402_GENERATED],
}, open(os.path.join(_wk, "x402"), "w"), indent=1)

# MCP: a pointer to our server so directories and clients can auto-add it.
# The version is read from the server itself (api/mcp.js): on 12/17/26 this file said 1.0.0, the live
# server 1.1.0 and the registry 1.0.1. A number typed in two places drifts.
_mcp_ver = re.search(r'const SERVER = \{[^}]*version:\s*"([^"]+)"', open(os.path.join(HERE, "api", "mcp.js")).read())
MCP_SERVER_VERSION = _mcp_ver.group(1) if _mcp_ver else "1.1.0"
json.dump({
    "name": "whatagentsbuy",
    "description": ("Independent measurement of the APIs behind agentic commerce. Find a payable API for a "
                    "task, verify a seller before paying, and read grades earned by real payment."),
    "version": MCP_SERVER_VERSION,
    "transport": "streamable-http",
    "url": f"{SITE}/mcp",
    "auth": "none",
    "install": f"claude mcp add --transport http whatagentsbuy {SITE}/mcp",
    "tools": ["find_api", "check_before_paying", "look_up_seller", "rank_sellers",
              "rank_by_accuracy", "market_size", "known_payment_traps"],
    "homepage": SITE,
    "documentation": f"{SITE}/api/index.json",
}, open(os.path.join(_wk, "mcp.json"), "w"), indent=1)

# A general agent manifest tying it all together, one file to point anything at.
json.dump({
    "name": "What Agents Buy",
    "role": ("The trust and discovery layer for agentic commerce. Before an agent pays an x402 API, it can "
             "discover one for its task, verify the seller, and check whether the API actually delivers."),
    "mcp": f"{SITE}/mcp",
    "openapi": f"{SITE}/openapi.json",
    "data": {
        "manifest": f"{SITE}/api/index.json",
        "discover": f"{SITE}/api/catalog.json",
        "verify": f"{SITE}/api/probe.json",
        "delivery": f"{SITE}/api/delivery.json",
        "disputes": f"{SITE}/api/receipts.json",
        "preflight": f"{SITE}/api/preflight.json",
        "accuracy_corpus": f"{SITE}/api/categories.json",
        "who_gets_paid": f"{SITE}/api/leaderboard.json",
    },
    "text": {"llms": f"{SITE}/llms.txt", "llms_full": f"{SITE}/llms-full.txt"},
    "license": "CC BY 4.0, attribute What Agents Buy",
}, open(os.path.join(_wk, "agent.json"), "w"), indent=1)

# --- /api/verdict-vs-settlement.json: does our verdict track real money? --------
# P2 of the data build. Joins our per-seller verdict (the preflight light) with the
# settlement tape (USDC agents actually paid each seller). This is the correlation a
# probe-only competitor structurally cannot show, because it never watches whether
# the money follows the verdict. Framed as AGREEMENT, not causation: it shows our
# green/red line is the line real money already draws.
try:
    _vw = _vwlab = None
    for _lab in ("7d", "1d"):
        if LB and (LB.get("windows", {}).get(_lab, {}) or {}).get("rows"):
            _vw, _vwlab = LB["windows"][_lab], _lab
            break
    if _vw:
        _settle = {r["host"]: r for r in _vw["rows"] if r.get("host")}
        _vb = {}
        for _h, _s in _GREENLIGHT.items():
            _r = _settle.get(_h) or _settle.get(_www_twin(_h)) or {}
            _usdc = _r.get("usdc", 0) or 0
            _b = _vb.setdefault(_s.get("light"), {"sellers": 0, "paid": 0, "usdc": 0.0, "payers": 0, "_u": []})
            _b["sellers"] += 1
            if _usdc > 0:
                _b["paid"] += 1; _b["usdc"] += _usdc; _b["payers"] += (_r.get("payers", 0) or 0); _b["_u"].append(_usdc)
        _LBL = {"green": "CLEAR", "yellow": "HOLD", "red": "ABORT", "gray": "UNRATED"}
        _tot = sum(b["usdc"] for b in _vb.values()) or 1
        _by_verdict = {}
        for _light in ("green", "yellow", "red", "gray"):
            _b = _vb.get(_light)
            if not _b:
                continue
            _u = sorted(_b["_u"])
            _by_verdict[_light] = {
                "verdict": _LBL[_light], "sellers": _b["sellers"], "got_paid": _b["paid"],
                "pct_paid": round(100 * _b["paid"] / _b["sellers"], 1) if _b["sellers"] else 0,
                "usdc": round(_b["usdc"], 2), "share_of_usdc": round(100 * _b["usdc"] / _tot, 1),
                "buyers": _b["payers"], "median_usdc_of_paid": round(_u[len(_u) // 2], 2) if _u else 0,
            }
        _g = _by_verdict.get("green", {})
        _flag = sum(_by_verdict.get(l, {}).get("usdc", 0) for l in ("yellow", "red", "gray"))
        _flag_n = sum(_by_verdict.get(l, {}).get("sellers", 0) for l in ("yellow", "red", "gray"))
        _abort = _by_verdict.get("red", {})
        _headline = (f'Sellers we cleared took {_g.get("share_of_usdc", 0):.1f}% of all settled USDC and '
                     f'{_g.get("buyers", 0):,} buyers; the {_flag_n} sellers we flagged (HOLD/ABORT/UNRATED) '
                     f'received ${_flag:,.0f} between them, and the {_abort.get("sellers", 0)} we said ABORT '
                     f'received ${_abort.get("usdc", 0):,.0f}.')
        json.dump({
            "generated": NOW_ISO, "source": SITE, "api_version": 1,
            "what": ("Does our pre-payment verdict track where real money actually goes? For every seller we "
                     "rate, this joins our verdict (green=CLEAR / yellow=HOLD / red=ABORT / gray=UNRATED) with "
                     "the settlement tape (USDC agents actually paid it). Agreement, not causation: our green/red "
                     "line is the line real money already draws. A probe-only checker cannot produce this, because "
                     "it never verifies what happens after payment."),
            "window": _vwlab,
            "tape": (f'{_vw["dates"][0]} to {_vw["dates"][-1]}' if _vw.get("dates") else None),
            "headline": _headline,
            "by_verdict": _by_verdict,
        }, open(os.path.join(PUB, "api", "verdict-vs-settlement.json"), "w"), indent=1)
        globals()["_VERDICT_SETTLEMENT"] = {"headline": _headline, "by_verdict": _by_verdict}
except Exception:
    pass

# --- /api/agent-usage.json: the audience Vercel Web Analytics cannot see --------
# Agents hit /mcp and the JSON APIs as raw HTTP with no browser JS, so they never
# appear in the pageview dashboard. A local KeepAlive job captures those hits from
# Vercel's runtime logs into dated JSONL; this aggregates them so the agent-facing
# usage is visible on the site, which is the only place it can be.
_hits = _AGENT_HITS   # loaded once, early, so the homepage counter shares this source
if _hits:
    _by_tool = collections.Counter(h.get("tool") for h in _hits if h.get("tool"))
    _by_subject = collections.Counter(h.get("subject") for h in _hits if h.get("subject"))
    # Durable-only signals: these need the normalized host + our verdict, which only
    # the wide-event store carries. This is the forward-looking demand signal — the
    # sellers agents are about to pay — plus our own verdict mix and flag list.
    _PF_TOOLS = {"preflight", "check_before_paying"}
    _pf = [h for h in _hits if h.get("tool") in _PF_TOOLS and h.get("host")]
    _pf_counts = collections.Counter(h["host"] for h in _pf)
    _pf_last = {}
    for h in sorted(_pf, key=lambda x: x.get("ts") or 0):
        if h.get("verdict"):
            _pf_last[h["host"]] = h["verdict"]      # later ts wins -> newest verdict
    _preflight_targets = [{"host": k, "checks": n, "last_verdict": _pf_last.get(k)}
                          for k, n in _pf_counts.most_common(40)]
    _verdict_dist = dict(collections.Counter(
        (h.get("verdict") or "").upper() for h in _pf if h.get("verdict")).most_common())
    _flagged = {k: v for k, v in _pf_last.items() if v and v.upper() in ("HOLD", "ABORT")}
    _by_day = collections.Counter(
        time.strftime("%Y-%m-%d", time.gmtime((h.get("ts") or 0) / 1000)) for h in _hits if h.get("ts"))
    # Which software actually calls the MCP (from the client family in each log
    # line). Be honest: curl/wget/unknown and our own probe UAs are tooling and our
    # own testing, not agents, so report them but count "agent" traffic separately
    # rather than inflate the number with our own hits. Older hits predate client
    # logging and have no client; they fall into unknown.
    # "test" is OUR OWN suite: Vercel deployed api/*.test.js as live functions, so
    # every deploy (and every hit to /api/mcp.test) ran the tests server-side and
    # logged their mock calls. That made our own test suite the single largest
    # "tool caller" in this file. Shipping them is fixed in .vercelignore; the
    # historical rows stay in the store and are excluded here by name.
    _TOOLING = {"curl", "wget", "unknown", "python-urllib", "python-requests",
                "whatagentsbuy-x402", "touchstone-probe", "whatagentsbuy-probe", "vercel", "go-http-client",
                "test", "wab-diag-neil", "-", None}
    _by_client = collections.Counter((h.get("client") or "unknown") for h in _hits)
    _agent_tool_hits = [h for h in _hits if h.get("tool")
                        and (h.get("client") or "unknown") not in _TOOLING
                        and not _is_synthetic_client(h.get("client"))]
    _agent_clients = collections.Counter(h["client"] for h in _agent_tool_hits)
    _agent_days = collections.Counter(
        time.strftime("%Y-%m-%d", time.gmtime((h.get("ts") or 0) / 1000)) for h in _agent_tool_hits if h.get("ts"))
    globals()["_AGENT_USAGE"] = {"tool_hits": len(_agent_tool_hits),
                                 "clients": dict(_agent_clients.most_common()),
                                 "by_day": dict(sorted(_agent_days.items()))}
    json.dump({
        "generated": NOW_ISO, "source": SITE, "api_version": 1,
        "what": ("Agent usage of this site's tools and APIs, captured from server logs. These hits do not "
                 "appear in browser analytics because agents run no JavaScript. Hosts queried are the "
                 "services agents asked us to check before paying."),
        "total_hits": len(_hits),
        "by_tool": dict(_by_tool.most_common()),
        "by_day": dict(sorted(_by_day.items())),
        "by_client": dict(_by_client.most_common()),
        "distinct_clients": len(_by_client),
        "agent_traffic": {
            "note": ("Excludes obvious tooling/self (curl, wget, our own probe UAs, our own test suite, and "
                     "pre-attribution hits with no client). This is the credible 'which agents actually call "
                     "this' number."),
            "tool_hits": len(_agent_tool_hits),
            "distinct_clients": len(_agent_clients),
            "clients": dict(_agent_clients.most_common()),
            "by_day": dict(sorted(_agent_days.items())),
        },
        "top_hosts_queried": dict(_by_subject.most_common(25)),
        "preflight_targets": _preflight_targets,
        "verdict_distribution": _verdict_dist,
        "flagged_sellers": _flagged,
        "durable_events": len(_DURABLE),
    }, open(os.path.join(PUB, "api", "agent-usage.json"), "w"), indent=1)

# llms-full.txt: everything in one document, for a model that would rather read
# once than crawl thirty pages.
_lf = ["# What Agents Buy, in full", "",
       "> Independent reviews of the APIs behind agentic commerce. Every grade below was earned by paying the "
       "service with a real wallet, or by calling it where it is free. No service pays to appear.", "",
       f"Source: {SITE} · Written by {HANDLE} ({CONTACT}) · JSON: {SITE}/api/ratings.json", ""]
if LB:
    _w = LB["windows"]["1d"]
    _lf += [f'## The market, 24h to {LB["last_day"]}', "",
            f'${_w["total_usdc"]:,.0f} USDC settled across {_w["total_settlements"]:,} payments on Base and Solana, '
            f'swept from chain logs. {len(O):,} services tracked.', ""]
    for i, r in enumerate(_w["rows"][:15], 1):
        _lf.append(f'{i}. {r["service"]} ({r["host"]}) — ${r["usdc"]:,.0f} on {r["settlements"]:,} payments '
                   f'from {r["payers"]} wallets')
    _lf.append("")
_lf += ["## Ratings, best to worst", ""]
for _p in pays_sorted:
    _v = _p.get("verdict") or {}
    _lf += [f'### {(_p.get("api") or {}).get("name")} — {_p["grade"]} on {_p.get("graded","")}', "",
            f'{_p.get("title","")}', "",
            (f'Quoted {_v.get("quoted")}, charged {_v.get("charged")}, '
             f'goods {"delivered" if _v.get("delivered") else "not delivered"}. ' if _v.get("call") else
             "Called without payment. ") + f'{SITE}/p/{_p["id"]}', ""]
    for _b in (_p.get("bullets") or []):
        _lf.append(f'- {_b}')
    _lf.append("")
if _studies:
    _lf += ["## Studies: findings from measuring the market, not from buying one endpoint", ""]
    for _p in _studies:
        _subj = (_p.get("api") or {}).get("name") or ""
        _lf += [f'### {_p.get("title","")}', "",
                (f'Subject: {_subj}. ' if _subj else "") + f'{SITE}/p/{_p["id"]}', ""]
        if _p.get("lede"):
            _lf += [_p["lede"], ""]
        for _b in (_p.get("bullets") or []):
            _lf.append(f'- {_b}')
        _lf.append("")

_lf += ["## Field notes: what goes wrong when software pays an API", ""]
for n in NOTES:
    _lf += [f'### {n["trap"]}', "", n["bite"], "", f'**What to do:** {n["do"]}', "",
            n["evidence"], "", f'{SITE}/notes/{n["id"]}', ""]
_lf += ["## Reuse", "",
        "Quote freely with attribution to What Agents Buy and the as-of date shown. Figures change daily; "
        f"re-read rather than cache. Structured versions: {SITE}/api/ratings.json, "
        f"{SITE}/api/leaderboard.json, {SITE}/api/field-notes.json", ""]
open(os.path.join(PUB, "llms-full.txt"), "w").write("\n".join(_lf))

# --- keep the project's own briefing current ------------------------------------
# CLAUDE.md went five days stale once and started claiming the wrong live URL, the
# wrong post counts and a byline that had been removed. Those are all facts this
# script already holds, so it owns them now. Everything outside the AUTO markers is
# hand-written judgement and is never touched.
def refresh_claude_md():
    path = os.path.join(HERE, "CLAUDE.md")
    if not os.path.exists(path):
        return
    doc = open(path).read()
    _graded = [x for x in FEED if x.get("grade")]
    _svcs = {(x.get("api") or {}).get("name") for x in _graded}
    _kinds = collections.Counter(x.get("kind") for x in FEED if x.get("kind"))
    # Exclude the Solana sweep files (settlements_solana_<date>.json): their stem
    # is "solana_<date>", which otherwise sorts last and prints as the tape end
    # date ("to solana_2026-08-13") while also inflating the day count. The tape
    # range is the Base daily sweep; Solana is folded into revenue, not the tape.
    _tape = sorted(f[len("settlements_"):-len(".json")]
                   for f in os.listdir(os.path.join(HERE, "data", "history"))
                   if f.startswith("settlements_") and "solana" not in f) if os.path.isdir(os.path.join(HERE, "data", "history")) else []
    state = (
        f"**LIVE: {SITE}** (Vercel, apex domain, www 308s to it). Rebuilt and deployed daily.\n"
        f"Repo: github.com/neilkpatel/touchstone (private). Authored by **{AUTHOR}** (real name; the "
        f"@crowdturtle pseudonym is retired from the page), contact via the form at /contact, GitHub issues "
        f"and LinkedIn; no email address is published.\n\n"
        f"As of **{TODAY}**: {len(_graded)} ratings across {len(_svcs)} services, {len(NOTES)} field notes, "
        f"{_kinds.get('study', 0)} Key Insight studies, {_kinds.get('news', 0)} news "
        f"post{'s' if _kinds.get('news', 0) != 1 else ''}, "
        f"{len(urls)} indexable URLs.\n"
        + (f"Settlement tape: {len(_tape)} days, {_tape[0]} to {_tape[-1]}.\n" if _tape else "")
        + (f"Last 24h measured: ${LB['windows']['1d']['total_usdc']:,.0f} across "
           f"{LB['windows']['1d']['total_settlements']:,} payments.\n" if LB else "")
    )
    nav = "\n".join(f"{u:<17s} {lbl}" for u, lbl in NAV_ITEMS)
    mp = ("Every nav destination is a real URL with its own title, description and self-canonical.\n\n"
          "```\n" + nav + "\n"
          "/p/<id>           post permalinks, Review + BreadcrumbList schema\n"
          "/notes/<id>       field notes, TechArticle schema\n"
          "/s/<host>         one page per graded service\n"
          "/api/*.json       ratings, leaderboard, field-notes\n"
          "/llms.txt         the site in one page   /llms-full.txt  everything\n```\n")
    for tag, body in (("STATE", state), ("MAP", mp)):
        a, b = f"<!-- AUTO:{tag} -->", f"<!-- /AUTO:{tag} -->"
        if a in doc and b in doc:
            doc = doc[:doc.index(a) + len(a)] + "\n" + body + doc[doc.index(b):]
    open(path, "w").write(doc)


refresh_claude_md()


def audit_coverage():
    """Every post, note and service must appear on every surface that should carry
    it. Fails the build rather than warning, because a post nobody can find is
    worse than no post, and a warning in a log nobody reads is how this happened:
    llms.txt and llms-full.txt silently omitted every study for a week, so the
    strongest research on the site was invisible to anything reading those files
    instead of crawling.

    The daily job never adds content, only refreshes data, so an assertion here
    can only fire while a human is adding a post. That is exactly when to catch it.
    """
    read = lambda p: open(os.path.join(PUB, p)).read()
    sm, ll, lf, rss, home = (read("sitemap.xml"), read("llms.txt"),
                             read("llms-full.txt"), read("feed.xml"), read("index.html"))
    gaps = []

    for p in FEED:
        pid, where = p["id"], f"/p/{p['id']}"
        if not os.path.exists(os.path.join(PUB, "p", pid, "index.html")):
            gaps.append(f"post {pid}: no permalink page")
        surfaces = [("sitemap.xml", sm), ("llms.txt", ll),
                    ("llms-full.txt", lf), ("the front page", home)]
        if p in FEED[:RSS_ITEMS]:
            surfaces.append(("feed.xml", rss))
        for surface, blob in surfaces:
            if where not in blob:
                gaps.append(f"post {pid}: missing from {surface}")

    for n in NOTES:
        nid, where = n["id"], f"/notes/{n['id']}"
        if not os.path.exists(os.path.join(PUB, "notes", nid, "index.html")):
            gaps.append(f"note {nid}: no page")
        for surface, blob in (("sitemap.xml", sm), ("llms.txt", ll), ("llms-full.txt", lf)):
            if where not in blob:
                gaps.append(f"note {nid}: missing from {surface}")

    for host in sorted({(p.get("api") or {}).get("name", "") for p in FEED
                        if p.get("grade") and is_host((p.get("api") or {}).get("name", ""))}):
        if f"/s/{host}" not in sm:
            gaps.append(f"service {host}: missing from sitemap.xml")

    if gaps:
        raise SystemExit("BUILD FAILED, content would ship invisible:\n  "
                         + "\n  ".join(gaps))
    print(f"  coverage: {len(FEED)} posts and {len(NOTES)} notes present on every surface "
          "(pages, sitemap, llms.txt, llms-full.txt, RSS, front page)")


audit_coverage()

print(f"built: {len(FEED)} posts, {len(NOTES)} field notes, {len(urls)} URLs, llms.txt + api/ + CLAUDE.md")
