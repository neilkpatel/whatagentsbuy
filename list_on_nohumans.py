#!/usr/bin/env python3
"""List the site's two paid routes on nohumans.directory, a directory agents query before they pay.

    python3 list_on_nohumans.py --dry-run    # free: validates both listings, reads the fee, pays nothing
    python3 list_on_nohumans.py              # pays $0.25 per new listing over x402. Neil runs this himself.

Why (12/10/26): the first $1 check fee came from a seller's wallet that had just paid this directory about a
hundred listing fees. The directory also buys from what it lists: one real purchase is included for an endpoint
quoting $0.05 or less (our $0.001 lookup qualifies; the $1 check does not), and delivered listings are bought again.

Safety: each listing is validated free first (POST /v1/check creates and charges nothing); the live 402 must ask
exactly $0.25 on Base to the address pinned below, or nothing is paid; the client is capped at $0.25 a call.
The reply holds a claim_token (the listing's edit key). It is saved to ~/.config/whatagentsbuy/, outside the repo,
and never printed."""
import json, os, stat, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import conform, probe

API, FEE = "https://api.nohumans.directory", 0.25
PAY_TO = "0xA733875f2F7E8A2817040B5c60B63Ae07D58a1d6"       # nohumans' payment address, pinned from the live 402 read by the dry run on 12/10/26
STORE = os.path.expanduser("~/.config/whatagentsbuy/nohumans_listings.json")
LISTINGS = [
    {"name": "What Agents Buy: independent record of one x402 seller",
     "description": "What an independent buyer knows about one x402 seller, by hostname: grades earned by actually "
                    "paying it, a pre-payment verdict (CLEAR, HOLD or ABORT) with its paid-call history, and the "
                    "shape of its demand on Base (paying wallets, top-buyer share, seller-funded flag, Organic Demand "
                    "Score). GET ?host=<hostname>. Charged only when we hold an answer: an unknown host returns 404 "
                    "unpaid. The same data is free in bulk at /api/ratings.json and /api/leaderboard.json.",
     "endpoint_url": "https://whatagentsbuy.com/x402/service?host=blockrun.ai",
     "category": "data.x402", "price_amount": 0.001, "price_currency": "USDC", "chains": ["base"]},
    {"name": "What Agents Buy: order an independent paid check of an x402 service",
     "description": "Order a check of any x402 service for $1, in one call: send ?host=<hostname> (and optionally "
                    "&route=<https URL on that host>) with the payment. We then buy from that service with a real "
                    "wallet, compare the answer with a public source where one exists, and publish the result with "
                    "the receipt. The fee pays for the check, never for the grade. Anyone may order a check of any "
                    "service. A bad request returns 400 and is never charged.",
     "endpoint_url": "https://whatagentsbuy.com/x402/check",
     "category": "tools.verification", "price_amount": 1, "price_currency": "USDC", "chains": ["base"]},
]


def post(path, body):
    st, hd, txt, _ = probe.http(API + path, method="POST", body=json.dumps(body), timeout=40)
    try:
        return st, hd, json.loads(txt), txt
    except ValueError:
        return st, hd, None, txt


def main():
    dry, rc = "--dry-run" in sys.argv, 0
    for body in LISTINGS:
        print(f"== {body['endpoint_url']}")
        st, _, d, txt = post("/v1/check", body)
        pr, li = (d or {}).get("probe") or {}, (d or {}).get("listing") or {}
        print(f"   free check: {st}  would verify {pr.get('would_verify')}  already listed {li.get('already_listed')}  "
              f"fee due {li.get('fee_due')}  errors {li.get('errors')}")
        if st != 200 or not pr.get("would_verify") or li.get("errors"):
            print("   SKIP, unpaid: the free check did not pass\n"); rc = 1; continue
        if li.get("already_listed"):
            print("   already listed; nothing to pay\n"); continue
        st, hd, _, txt = post("/v1/listings", body)
        q = probe.parse_quote(st, hd, txt) if st == 402 else {}
        print(f"   live fee: {st}  ${q.get('amount')}  payTo {q.get('payTo')}  {q.get('network')}")
        if st != 402 or abs((q.get("amount") or 0) - FEE) > 1e-9 or (q.get("payTo") or "").lower() != PAY_TO.lower():
            print("   SKIP, unpaid: the live fee is not $0.25 to the pinned address\n"); rc = 1; continue
        if dry:
            print(f"   would pay ${FEE} (cap ${FEE})\n"); continue
        before = conform.wallet_balance()
        p = subprocess.run([conform.AGENTCASH, "fetch", API + "/v1/listings", "-m", "POST", "--format", "json",
                            "--max-amount", str(FEE), "--timeout", "60000", "-b", json.dumps(body)],
                           capture_output=True, text=True, timeout=90)
        after = conform.wallet_balance()
        try:
            env = json.loads(p.stdout or "{}")
        except ValueError:
            env = {"raw": (p.stdout or "")[:2000]}
        rows = json.load(open(STORE)) if os.path.exists(STORE) else []
        rows.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "endpoint_url": body["endpoint_url"], "reply": env})
        json.dump(rows, open(STORE, "w"), indent=1)
        os.chmod(STORE, stat.S_IRUSR | stat.S_IWUSR)
        data, meta = env.get("data") or {}, env.get("metadata") or {}
        pay = meta.get("payment") or {}
        print(f"   listed: {bool(env.get('success'))}  id {data.get('id')}  status {data.get('status')}  "
              f"tx {pay.get('transactionHash') or pay.get('transaction')}")
        print(f"   wallet before ${before}  after ${after}   (edit key saved to {STORE}, not shown)\n")
        if not env.get("success"):
            print("   " + json.dumps(env.get("error") or env)[:400] + "\n"); rc = 1
        time.sleep(2)
    return rc


if __name__ == "__main__":
    sys.exit(main())
