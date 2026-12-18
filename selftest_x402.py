#!/usr/bin/env python3
"""One real payment through the site's own paid lookup, to prove payment-taking works end to end.

    python3 selftest_x402.py --dry-run    # free: reads the live quote, pays nothing
    python3 selftest_x402.py              # pays one cent, to ourselves. Neil runs this himself.
    python3 selftest_x402.py --route top  # the same proof for another paid route, at that route's price

It buys https://whatagentsbuy.com/x402/service?host=blockrun.ai with the site wallet. The payment
goes FROM the site wallet TO the site wallet, so the balance does not change; the point is that a
real signed payment is verified, settled on Base and answered. Built 12/10/26, the day settlement
was switched on.

Safety: the live 402 is read first and the call is refused unless it quotes exactly the route's price to our own
address; the client is capped at that price; one call. Nothing is filed as a seller check (this is our own
endpoint, not a purchase from someone else)."""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import conform, probe, fees, submissions

URL, QUERY, PRICE = "https://whatagentsbuy.com/x402/service", {"host": "blockrun.ai"}, 0.01
ME = submissions.PAY_TO.lower()
ROUTE = "service"
if "--route" in sys.argv:
    # Any route in api/_routes.js, called with the example the route itself publishes. Added 12/14/26 when
    # eleven more routes went live behind one shared handler: one real payment proves that handler too.
    ROUTE = sys.argv[sys.argv.index("--route") + 1]
    _table = json.loads(open(os.path.join(HERE, "api", "_routes.js")).read()
                        .split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0])
    _r = {r["name"]: r for r in _table}.get(ROUTE)
    if not _r or ROUTE == "check" or _r["price"] > 0.25:      # 12/16/26: prices went up; the dearest is 25 cents
        sys.exit(f"--route must be a route in api/_routes.js priced at 25 cents or less, not {ROUTE!r}")
    URL, PRICE = f"https://whatagentsbuy.com/x402/{ROUTE}", _r["price"]
    QUERY = {k: v["example"] for k, v in (_r.get("params") or {}).items() if "example" in v}


def main():
    full = conform.with_query(URL, QUERY) if QUERY else URL
    st, hd, txt, ms = probe.http(full, timeout=25)
    q = probe.parse_quote(st, hd, txt) if st == 402 else {}
    print(f"live quote: {st}  ${q.get('amount')}  payTo {q.get('payTo')}  {q.get('network')}")
    if st != 402 or abs((q.get("amount") or 0) - PRICE) > 1e-9 or (q.get("payTo") or "").lower() != ME:
        print(f"REFUSING: the live quote is not ${PRICE:g} to our own wallet.")
        return 1
    # The lookup answers (and charges) only for a host in its two data files. The first real run, 12/10/26,
    # asked for a host in neither: the payment was accepted, the answer was 404 and nothing was charged.
    # So prove for free that the answer exists before paying for it.
    host, known = QUERY.get("host"), []
    for path, key, field in ((("/api/ratings.json", "ratings", "service"), ("/api/leaderboard.json", "rows", "host"))
                             if ROUTE == "service" else ()):
        s2, _, t2, _ = probe.http("https://whatagentsbuy.com" + path, timeout=25)
        rows = (json.loads(t2).get(key) or []) if s2 == 200 else []
        if any((r.get(field) or "").lower() == host for r in rows):
            known.append(path)
    if ROUTE == "service":
        print(f"lookup knows {host}: {', '.join(known) or 'NO'}")
        if not known:
            print("REFUSING: the lookup would answer 404 for this host, so there is nothing to pay for.")
            return 1
    else:
        print(f"route {ROUTE}: {full}  (a question it cannot answer is a 404 and is not charged)")
    if "--dry-run" in sys.argv:
        print(f"would pay ${PRICE} (cap ${PRICE}), from the site wallet to itself")
        return 0
    before = conform.wallet_balance()
    ok, payload, meta = conform.call(URL, "GET", None, PRICE, query=QUERY or None)
    after = conform.wallet_balance()
    pay = (meta or {}).get("payment") or {}
    tx = pay.get("transactionHash") or pay.get("transaction") or ((payload or {}).get("paid") or {}).get("tx")
    print(f"delivered: {ok}   error: {(meta or {}).get('error')}")
    print(f"our answer says: paid = {json.dumps((payload or {}).get('paid'))}")
    print(f"transaction: {tx}")
    print(f"wallet before ${before}  after ${after}  (unchanged is correct: we paid ourselves)")
    if not (ok and tx):
        print("NOT SETTLED. Nothing to reconcile.")
        return 1
    rc = fees.rpc("eth_getTransactionReceipt", [tx])
    moved = [("0x" + lg["topics"][1][-40:], "0x" + lg["topics"][2][-40:], int(lg["data"], 16) / 1e6)
             for lg in (rc or {}).get("logs", [])
             if lg["address"].lower() == fees.USDC and lg["topics"][0] == fees.TRANSFER]
    good = bool(rc) and rc.get("status") == "0x1" and moved == [(ME, ME, PRICE)]
    print(f"on chain: status {rc and rc.get('status')}  transfers {moved}")
    print("END TO END: PASS" if good else "END TO END: CHECK THE LINES ABOVE")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
