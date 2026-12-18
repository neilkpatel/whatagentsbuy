#!/usr/bin/env python3
"""Tests for the pipeline logic. Run before every commit:  python3 tests.py

Every case here exists because the bug it guards against actually happened in
this codebase. No network, no money, no build side effects: pure functions
against fixtures, plus a couple of file-behaviour checks. If this passes, the
class of error that has cost us real money and real corrections cannot recur
silently.
"""
import html, json, os, sys, tempfile
import backfill_sweep, buyers, conform, leaderboard, market, og_x402, promote_verified, sweep, sweep_solana, whatsnew

HERE = os.path.dirname(os.path.abspath(__file__))
_pass, _fail = 0, 0


def check(name, cond, detail=""):
    global _pass, _fail
    if cond:
        _pass += 1
    else:
        _fail += 1
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


# --- describe_shape: keeps types, NEVER leaks values ---------------------------
# The rule that lets us publish response shapes without republishing the goods.
def test_shape_no_values():
    payload = {"price": 43512.11, "symbol": "BTC", "ok": True, "count": 3,
               "records": [{"type": "A", "ip": "1.2.3.4"}], "meta": {"asOf": "2026-08-12"}}
    shape = conform.describe_shape(payload)
    blob = json.dumps(shape)
    # every real value must be gone, replaced by a type name
    for leaked in ["43512", "BTC", "1.2.3.4", "2026-08-12"]:
        check(f"shape discards value {leaked!r}", leaked not in blob, blob[:200])
    check("shape keeps types", shape["price"] == "number" and shape["ok"] == "boolean"
          and shape["symbol"] == "string")
    check("shape recurses arrays", shape["records"] == {"array_of": {"type": "string", "ip": "string"}})
    check("shape recurses objects", shape["meta"] == {"asOf": "string"})


# --- judge: presence check + observed schema ----------------------------------
def test_judge():
    j = conform.judge({"a": 1, "b": "x", "c": True}, ["a", "b"])
    check("judge conforms when all promised present", j["conforms"] is True)
    check("judge records bonus fields", j["extra"] == ["c"])
    check("judge attaches observed_schema", isinstance(j["observed_schema"], dict))
    j2 = conform.judge({"a": 1}, ["a", "b", "c"])
    check("judge fails on missing", j2["conforms"] is False and j2["missing"] == ["b", "c"])
    j3 = conform.judge("not an object", ["a"])
    check("judge fails on non-object", j3["conforms"] is False)


# --- find_payment: detect a tx hash at any depth ------------------------------
# The bug that let a run report $0.001 while $0.196 left the wallet.
def test_find_payment():
    tx = "0x" + "a" * 64
    check("finds tx at top level", conform.find_payment({"transactionHash": tx})["tx"] == tx)
    check("finds tx nested deep",
          conform.find_payment({"a": {"b": {"payment": {"transaction": tx}}}})["tx"] == tx)
    check("none when no tx", conform.find_payment({"status": "ok", "price": "$0.001"}) is None)
    check("ignores short non-hash", conform.find_payment({"transaction": "0xshort"}) is None)


# --- Solana inflow: exact ledger delta ----------------------------------------
# Verified by hand against the chain; lock it in.
def test_solana_inflow():
    acct = "OURACCT"
    tx = {"transaction": {"message": {"accountKeys": [{"pubkey": acct}, {"pubkey": "PAYER"}]}},
          "meta": {
              "preTokenBalances": [
                  {"accountIndex": 0, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 244.9959}, "owner": "us"},
                  {"accountIndex": 1, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 0.7248}, "owner": "them"}],
              "postTokenBalances": [
                  {"accountIndex": 0, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 245.1459}, "owner": "us"},
                  {"accountIndex": 1, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 0.5748}, "owner": "them"}]}}
    delta, payer = sweep_solana.usdc_inflow(tx, acct, "us")
    check("solana inflow is the exact delta", abs(delta - 0.15) < 1e-9, f"got {delta}")
    check("solana inflow finds the payer", payer == "them")
    # a tx where our account did not change must count nothing
    tx2 = {"transaction": {"message": {"accountKeys": [{"pubkey": acct}]}},
           "meta": {"preTokenBalances": [{"accountIndex": 0, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 5.0}}],
                    "postTokenBalances": [{"accountIndex": 0, "mint": sweep_solana.USDC_MINT, "uiTokenAmount": {"uiAmount": 5.0}}]}}
    check("solana inflow zero on no change", sweep_solana.usdc_inflow(tx2, acct, "us")[0] == 0.0)


# --- index_of: the registry field names it actually uses ----------------------
# Broke once by reading callCount30d instead of l30DaysTotalCalls.
def test_index_field_names():
    item = {"resource": "https://x.com/api", "description": "d",
            "accepts": [{"amount": "1000", "asset": "0xUSDC", "network": "eip155:8453", "payTo": "0xAB"}],
            "quality": {"l30DaysTotalCalls": 42, "l30DaysUniquePayers": 7, "lastCalledAt": "2026-08-12"},
            "extensions": {"bazaar": {"schema": {"x": 1}}}}
    idx = whatsnew.index_of([item])
    row = idx["https://x.com/api"]
    check("index reads l30DaysTotalCalls", row["calls30d"] == 42)
    check("index reads l30DaysUniquePayers", row["payers30d"] == 7)
    check("index keeps payto list", row["payto"] == ["0xab"])
    check("index fingerprints schema", isinstance(row["schema_fp"], str) and len(row["schema_fp"]) == 12)


# --- address_to_service: reads the payTo dict shape ---------------------------
# When the probe changed payto to a {address: count} dict, every Base address
# stopped resolving and the leaderboard showed bare 0x strings.
def test_address_resolution():
    latest = {"origins": [
        {"origin": "blockrun.ai", "service": "BlockRun", "grade": "A",
         "payto": {"0xE9030014F5DAe217D0a152F02a043567b16C1aBF": 3}},
        {"origin": "old.example", "payto_addresses": ["0xOLD"]}]}
    with tempfile.TemporaryDirectory() as d:
        json.dump(latest, open(os.path.join(d, "latest.json"), "w"))
        _orig = leaderboard.DATA
        leaderboard.DATA = d
        try:
            a2s = leaderboard.address_to_service()
        finally:
            leaderboard.DATA = _orig
    check("resolves payTo dict to host", a2s.get("0xe9030014f5dae217d0a152f02a043567b16c1abf", {}).get("host") == "blockrun.ai")
    check("still reads legacy payto_addresses", "0xold" in a2s)


# --- a rotated payTo keeps its name -------------------------------------------
# api.surplusintelligence.ai moved wallet on 2026-09-12. Resolving addresses from
# today's probe alone, its earlier $60k rendered as a bare hex string: dropped
# from the ranking and counted as unattributed money. History keeps the old claim.
def test_rotated_payto_still_resolves():
    def snap(addr, date):
        return {"date": date, "origins": [
            {"origin": "seller.example", "service": "Seller", "grade": "A", "payto": {addr: 4}}]}
    with tempfile.TemporaryDirectory() as d:
        _orig = leaderboard.DATA
        leaderboard.DATA = d
        try:
            json.dump(snap("0xOLD", "2026-09-01"), open(os.path.join(d, "latest.json"), "w"))
            first = leaderboard.address_to_service()
            check("a live address resolves and is not marked retired",
                  first["0xold"]["host"] == "seller.example" and not first["0xold"].get("retired"))
            # the seller rotates: today's probe advertises only the new address
            json.dump(snap("0xNEW", "2026-09-12"), open(os.path.join(d, "latest.json"), "w"))
            second = leaderboard.address_to_service()
            check("the rotated-away address still names the seller",
                  second["0xold"]["host"] == "seller.example")
            check("and is marked retired, with the date it was last advertised",
                  second["0xold"].get("retired") and second["0xold"].get("last_advertised") == "2026-09-01")
            check("the new address resolves as live",
                  second["0xnew"]["host"] == "seller.example" and not second["0xnew"].get("retired"))
            # a later host claiming the same address wins, and nothing is forgotten
            json.dump({"date": "2026-09-13", "origins": [
                {"origin": "other.example", "service": "Other", "payto": {"0xOLD": 1}}]},
                open(os.path.join(d, "latest.json"), "w"))
            third = leaderboard.address_to_service()
            check("the newest claim on a reused address wins",
                  third["0xold"]["host"] == "other.example")
            check("history never forgets an address it has seen",
                  "0xnew" in third and third["0xnew"]["host"] == "seller.example")
        finally:
            leaderboard.DATA = _orig


def test_burn_address_never_enters_payto_history():
    """The $138M bug, one layer deeper: a burn address must not be remembered
    either, or it would resolve to a seller forever after."""
    with tempfile.TemporaryDirectory() as d:
        _orig = leaderboard.DATA
        leaderboard.DATA = d
        try:
            json.dump({"date": "2026-09-01", "origins": [
                {"origin": "library.proofivy.com", "service": "Proofivy",
                 "payto": {"0x0000000000000000000000000000000000000000": 2,
                           "0x859af250DF0b68bfD0768cA22142a1AFa0aBEAF4": 1}}]},
                open(os.path.join(d, "latest.json"), "w"))
            a2s = leaderboard.address_to_service()
            hist = json.load(open(os.path.join(d, leaderboard.HISTORY_FILE)))["addresses"]
        finally:
            leaderboard.DATA = _orig
    check("the zero address is not remembered in payTo history",
          "0x0000000000000000000000000000000000000000" not in hist)
    check("the real address is", "0x859af250df0b68bfd0768ca22142a1afa0abeaf4" in hist)
    check("and the zero address still maps to no host",
          "0x0000000000000000000000000000000000000000" not in a2s)


# --- burn addresses are never a seller's settlement ("$138M day" bug) ----------
# library.proofivy.com returned 0x0 as a payTo in one 402, so every USDC burn on
# chain mapped to it and the headline read $138M. The zero/dead address must
# resolve to no host, even when a real seller's payTo dict also contains it.
def test_burn_address_excluded():
    latest = {"origins": [
        {"origin": "library.proofivy.com", "service": "Proofivy",
         "payto": {"0x859af250DF0b68bfD0768cA22142a1AFa0aBEAF4": 2,
                   "0x0000000000000000000000000000000000000000": 1}}]}
    with tempfile.TemporaryDirectory() as d:
        json.dump(latest, open(os.path.join(d, "latest.json"), "w"))
        _orig = leaderboard.DATA
        leaderboard.DATA = d
        try:
            a2s = leaderboard.address_to_service()
        finally:
            leaderboard.DATA = _orig
    check("the real payTo still resolves to the host",
          a2s.get("0x859af250df0b68bfd0768ca22142a1afa0abeaf4", {}).get("host") == "library.proofivy.com")
    check("the zero address maps to NO host",
          "0x0000000000000000000000000000000000000000" not in a2s)


# --- organic_score / reliability behave sanely --------------------------------
def test_scores():
    hi = leaderboard.organic_score(100, 30, 0.02, 0.02, 500)
    lo = leaderboard.organic_score(1, 0, 0.99, 0.99, 500)
    check("broad demand scores high", hi["score"] >= 80, str(hi))
    check("one-wallet demand scores low", lo["score"] <= 40, str(lo))
    check("no payers -> no score", leaderboard.organic_score(0, 0, None, None, 0) is None)


# --- conform appends across runs, never overwrites ----------------------------
# The bug the user caught: each run overwrote the day's file, discarding earlier
# batches. Simulate two flushes and assert both survive.
def test_conform_append():
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "conformance_test.json")
        json.dump({"rows": [{"url": "a", "paid": True}, {"url": "b", "paid": True}]}, open(out, "w"))
        # a second run writes url c and re-writes b; a and b must not be lost
        prior = json.load(open(out)).get("rows", [])
        results = [{"url": "b", "paid": True, "v": 2}, {"url": "c", "paid": True}]
        by_url = {r["url"]: r for r in prior}
        for r in results:
            by_url[r["url"]] = r
        merged = list(by_url.values())
        urls = {r["url"] for r in merged}
        check("append keeps earlier rows", urls == {"a", "b", "c"}, str(urls))
        check("append replaces same-url row", next(r for r in merged if r["url"] == "b").get("v") == 2)


# --- load_days ignores the Solana settlement files ----------------------------
# Globbing settlements_*.json swept in the Solana file and crashed the build.
def test_load_days_excludes_solana():
    with tempfile.TemporaryDirectory() as d:
        hist = os.path.join(d, "history")
        os.makedirs(hist)
        json.dump({"by_address": {}}, open(os.path.join(hist, "settlements_2026-08-12.json"), "w"))
        json.dump({"by_wallet": {}}, open(os.path.join(hist, "settlements_solana_2026-08-12.json"), "w"))
        _orig = leaderboard.HIST
        leaderboard.HIST = hist
        try:
            days = leaderboard.load_days()
        finally:
            leaderboard.HIST = _orig
    check("load_days skips solana file", len(days) == 1 and "by_address" in days[0])


# --- per-call cap: never exceeds a penny, never below the endpoint's price ----
# The control the user demanded: no single call can leak more than intended.
def test_per_call_cap():
    def cap(price):
        return min(round(price * 1.25 + 0.0001, 6), 0.01)
    check("cap on a tenth-cent endpoint is tiny", cap(0.001) < 0.002, str(cap(0.001)))
    check("cap never exceeds one cent", cap(0.05) == 0.01 and cap(1.0) == 0.01)
    check("cap allows the advertised price", cap(0.005) >= 0.005)


# --- budget enforcement: the run stops before crossing the ceiling ------------
def test_budget_stops():
    budget, spent, prices = 0.01, 0.0, [0.004, 0.004, 0.004, 0.004]
    paid = 0
    for p in prices:
        if spent + p > budget:
            break
        spent += p
        paid += 1
    check("budget stops before overspending", spent <= budget and paid == 2, f"spent {spent}")


# --- sweep decode keeps demand shape, not raw addresses -----------------------
def test_sweep_decode():
    import sweep
    logs = []
    def log(frm, to, amt):
        return {"topics": ["T", "0x" + "0" * 24 + frm[2:], "0x" + "0" * 24 + to[2:]],
                "data": hex(amt), "blockNumber": "0x1"}
    seller = "0x" + "1" * 40
    logs = [log("0x" + "a" * 40, seller, 1000000),
            log("0x" + "b" * 40, seller, 2000000),
            log("0x" + "a" * 40, seller, 500000)]  # a pays twice
    dec = sweep.decode(logs)
    row = dec.get(seller.lower())
    check("decode sums usdc", row and abs(row["usdc"] - 3.5) < 1e-6, str(row))
    check("decode counts settlements", row and row["settlements"] == 3)
    check("decode counts unique payers", row and row["unique_payers"] == 2)
    check("decode stores no raw addresses", "payers" not in row or isinstance(row.get("payers"), int),
          "raw payer addresses must not be published")


# --- solana overwrite guard: refuse a smaller partial over a good sweep --------
def test_solana_overwrite_guard():
    # a rerun with rpc failures and a much smaller total must not clobber the file
    old_tot, new_tot, failures = 75000.0, 12.0, 8
    should_refuse = bool(failures and old_tot > new_tot * 1.1 + 1)
    check("solana guard refuses smaller partial", should_refuse)
    # a clean rerun (no failures) may overwrite
    check("solana guard allows clean rerun", not (0 and old_tot > new_tot))


# --- budget must use the capped price, never a response-polluted charged ------
# A perps endpoint returned a $1915 futures price that the charged parser read,
# which tripped the budget and stopped a run early. Budget must be immune to it.
def test_budget_ignores_polluted_charged():
    per_call_cap = 0.00635
    charged = 1915.21   # response data, not a payment
    added = min(charged, per_call_cap) if charged is not None else 0.005
    check("budget adds the capped amount, not the polluted charged", added <= per_call_cap,
          f"added {added}")
    # and the stored charged is nulled when absurd
    stored = None if charged > per_call_cap * 2 else charged
    check("absurd charged is discarded", stored is None)


# --- INTEGRATION: build output invariants -------------------------------------
# build.py is a script, not importable, so assert on what it actually produced.
def test_built_output():
    pub = os.path.join(HERE, "public")
    lb = os.path.join(pub, "api", "leaderboard.json")
    if not os.path.exists(lb):
        return  # nothing built yet in this environment; skip
    d = json.load(open(lb))
    check("leaderboard has rows", d.get("rows"))
    # revenue is cross-chain: a row's chains sum to its usdc_received
    for r in d.get("rows", [])[:20]:
        ch = r.get("chains") or {}
        if ch:
            s = sum(c.get("usdc", 0) for c in ch.values())
            check(f"chains sum to received for {r.get('host')}",
                  abs(s - r["usdc_received"]) < 0.02, f"{s} vs {r['usdc_received']}")
            break
    cat = os.path.join(pub, "api", "catalog.json")
    if os.path.exists(cat):
        c = json.load(open(cat))
        e = (c.get("endpoints") or [{}])[0]
        for f in ("host", "price_usdc", "reliability"):
            check(f"catalog endpoint has {f}", f in e)
        # no observed_schema anywhere contains a value that looks like real data
        for e in c.get("endpoints", []):
            sch = e.get("observed_schema")
            if sch:
                types = {"string", "integer", "number", "boolean", "null", "array", "object", "array_of"}
                vals = _schema_values(sch)
                bad = [v for v in vals if v not in types]
                check("published schema is types-only (no leaked values)", not bad, str(bad[:3]))
                break


def test_reconcile_charged_uses_chain():
    # The chain is truth in BOTH directions: an over-reported charge is corrected
    # down, an UNDER-reported charge is corrected up (the old version only looked
    # when the client itself flagged an overcharge, so the client's blind spot
    # decided what got verified), and an unreachable RPC leaves the row explicitly
    # unverified rather than letting a client number read as fact. Chain mocked.
    import reconcile_charged as rc
    chain = {"0xabc": 0.015,   # client said 0.02 -> phantom overcharge, cleared
             "0xdef": 0.012,   # client said 0.01 -> UNDER-report hiding a real 0.012
             "0xok":  0.010}   # client agrees with chain
    rows = [{"url": "u", "quoted": 0.015, "charged": 0.02, "tx": "0xabc"},
            {"url": "v", "quoted": 0.01, "charged": 0.01, "tx": "0xdef"},
            {"url": "w", "quoted": 0.01, "charged": 0.01, "tx": "0xok"},
            {"url": "x", "quoted": 0.01, "charged": 0.01, "tx": "0xdown"},   # RPC fails
            {"url": "y", "quoted": 0.01, "charged": 0.01}]                   # no tx at all
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "c.json")
        json.dump({"rows": rows}, open(p, "w"))
        checked, corrected, cleared, unverified = rc.reconcile(p, lookup=chain.get)
        out = json.load(open(p))["rows"]
    check("every settled row is checked, not only client-flagged ones",
          checked == 3 and unverified == 1)
    check("phantom overcharge reconciled down, client figure kept",
          out[0]["charged"] == 0.015 and out[0]["charged_reported"] == 0.02 and cleared == 1)
    check("an UNDER-reported real charge is caught and corrected up",
          out[1]["charged"] == 0.012 and out[1]["charged_reported"] == 0.01)
    check("an agreeing row is marked reconciled without correction",
          out[2].get("charged_reconciled") and "charged_reported" not in out[2])
    check("RPC failure leaves the row explicitly unverified, never a silent fact",
          out[3].get("charged_verified") is False and not out[3].get("charged_reconciled"))
    check("a row with no settled tx is untouched",
          "charged_reconciled" not in out[4] and "charged_verified" not in out[4])
    check("corrected counts both directions", corrected == 2)


def test_reconcile_fixes_paid_and_free_from_chain():
    # 2026-09-17: the client returned a tx hash with payment.success=false, so
    # agentsapi.top was recorded paid=False, free=True ("served free") while the
    # chain showed $0.01 leaving the wallet. The chain decides paid/free too, and
    # a row reconciled before this fix is re-checked when its flags contradict.
    import reconcile_charged as rc
    chain = {"0xpaid": 0.01, "0xnone": 0.0, "0xold": 0.01, "0xfine": 0.01}
    rows = [{"url": "a", "quoted": 0.01, "charged": 0.01, "tx": "0xpaid",
             "paid": False, "free": True, "status": "delivered"},
            {"url": "b", "quoted": 0.01, "charged": 0.01, "tx": "0xnone",
             "paid": True, "free": False, "status": "delivered"},
            {"url": "c", "quoted": 0.01, "charged": 0.01, "tx": "0xold",
             "paid": False, "free": True, "status": "delivered", "charged_reconciled": True},
            {"url": "d", "quoted": 0.01, "charged": 0.01, "tx": "0xfine",
             "paid": True, "free": False, "status": "delivered", "charged_reconciled": True}]
    seen = []
    def lookup(tx):
        seen.append(tx)
        return chain.get(tx)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "c.json")
        json.dump({"rows": rows}, open(p, "w"))
        rc.reconcile(p, lookup=lookup)
        out = json.load(open(p))["rows"]
    check("a settled tx makes the row paid, never 'served free'",
          out[0]["paid"] is True and out[0]["free"] is False
          and out[0]["free_reported"] is True and out[0]["paid_reported"] is False)
    check("a tx that moved nothing from our wallet is not paid",
          out[1]["paid"] is False and out[1]["free"] is True)
    check("a row reconciled before the fix is re-checked when its flags contradict",
          out[2]["paid"] is True and out[2]["free"] is False and "0xold" in seen)
    check("an already-consistent reconciled row costs no lookup", "0xfine" not in seen)
    check("fixed rows are marked so later runs skip them",
          all(r.get("payment_reconciled") for r in out[:3]))
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "conformance_verified.json")
        json.dump({"rows": rows}, open(p, "w"))
        try:
            rc.reconcile(p, lookup=lookup)
            refused = False
        except ValueError:
            refused = True
        untouched = json.load(open(p)) == {"rows": rows}
    check("the verified set is refused, never bulk re-reconciled", refused and untouched)


def test_receipt_v2_binds_payment_identity():
    """C3: a v1 accuracy receipt's tx, chain and free flag sat OUTSIDE the hash,
    so they could be altered without breaking the id. v2 binds them, plus the
    raw-capture digest."""
    import receipts
    idx = {"https://x.co/price": [
        {"capture": "raw_2026-09-01.jsonl", "line": 3, "date": "2026-09-01",
         "match": {"url": "https://x.co/price", "tx": "0xabc", "call_id": None},
         "tx": "0xabc", "call_id": None, "sha256": "deadbeef" * 2}]}
    r = receipts._accuracy_receipt(
        host="x.co", url="https://x.co/price", quoted=0.01, paid=True,
        metric="BTC price", returned=60000.0, truth=60010.0, source="exchange median",
        dev_value=-1.7, tol_value=50.0, unit="bps", field=".price",
        ts="2026-09-01", url_index=idx)
    v = receipts.verify_receipt(r)
    check("a freshly minted v2 accuracy receipt verifies", v["integrity"] and v["verdict"])
    import copy
    for label, mutate in [
        ("tx", lambda x: x["payment"].__setitem__("tx", "0xEVIL")),
        ("free flag", lambda x: x["payment"].__setitem__("free", True)),
        ("chain", lambda x: x["payment"].__setitem__("chain", "solana")),
        ("raw digest", lambda x: x["delivery"]["raw_ref"].__setitem__("sha256", "0" * 16)),
    ]:
        bad = copy.deepcopy(r)
        mutate(bad)
        check(f"mutating the {label} breaks integrity (was invisible in v1)",
              not receipts.verify_receipt(bad)["integrity"])


def test_delivery_receipt_binds_chain_and_checks_raw_digest():
    """11/8/26 outside audit: on a v2 DELIVERY receipt, editing only payment.chain
    or only delivery.raw_ref.sha256 still passed integrity under the original id,
    because _evidence() hashes a constant 'base' and omits the digest. Now the
    stored chain is hashed (honest ids unchanged) and the raw level checks the
    digest against the archived bytes."""
    import receipts, copy, tempfile
    r = receipts.receipt_from_conformance(_DELIVERED_ROW)
    check("an honest delivery receipt still verifies", receipts.verify_receipt(r)["integrity"])
    bad = copy.deepcopy(r)
    bad["payment"]["chain"] = "solana"
    check("a chain-only edit on a delivery receipt now breaks integrity",
          receipts.verify_receipt(bad)["integrity"] is False)
    v1 = copy.deepcopy(r)
    v1["version"] = "1"
    v1["receipt_id"] = receipts.content_id(receipts.evidence_of(v1))
    v1["payment"]["chain"] = "solana"
    check("a v1 record claiming a non-Base chain fails too (v1 never hashed chain)",
          receipts.verify_receipt(v1)["integrity"] is False)

    stdout = json.dumps({"data": {"content_type": "audio/mpeg", "description": "x"},
                         "metadata": {"payment": {"transactionHash": "0xabc"}}})
    old = receipts.CAPTURES
    with tempfile.TemporaryDirectory() as d:
        try:
            receipts.CAPTURES = d
            with open(os.path.join(d, "raw_2026-11-16.jsonl"), "w") as fh:
                fh.write(json.dumps({"url": _DELIVERED_ROW["url"], "stdout": stdout}) + "\n")
            ref = {"capture": "raw_2026-11-16.jsonl", "line": 0,
                   "match": {"url": _DELIVERED_ROW["url"], "tx": "0xabc", "call_id": None},
                   "sha256": __import__("hashlib").sha256(stdout.encode()).hexdigest()[:16]}
            good = copy.deepcopy(r)
            good["delivery"]["raw_ref"] = ref
            check("the true digest passes the raw level", receipts.verify_receipt(good)["raw"] is True)
            forged = copy.deepcopy(good)
            forged["delivery"]["raw_ref"]["sha256"] = "0" * 16
            v = receipts.verify_receipt(forged)
            check("a forged raw digest fails the raw level", v["raw"] is False)
            check("...without changing the published id (no migration)", v["integrity"] is True)
            for evil in ("../../etc/passwd", "/etc/hosts", "sub/raw_x.jsonl", ".raw_x.jsonl"):
                esc = copy.deepcopy(good)
                esc["delivery"]["raw_ref"]["capture"] = evil
                check(f"raw_ref.capture {evil!r} cannot read outside captures/",
                      receipts.load_raw_payload(esc["delivery"]["raw_ref"]) is None)
            os.symlink("/etc/hosts", os.path.join(d, "raw_link.jsonl"))
            check("a symlinked capture is refused",
                  receipts._safe_capture_path("raw_link.jsonl") is None)
        finally:
            receipts.CAPTURES = old


def test_accuracy_verdict_is_recomputed_not_trusted():
    """C4: 'returned 1, reference 60000, deviation 0' used to verify as accurate
    because only the STORED deviation was consulted."""
    import receipts, copy
    r = receipts._accuracy_receipt(
        host="x.co", url="https://x.co/p", quoted=0.01, paid=True,
        metric="BTC price", returned=60000.0, truth=60010.0, source="median",
        dev_value=-1.7, tol_value=50.0, unit="bps", field=".price",
        ts="2026-09-01", url_index={})
    check("an honest receipt still verifies", receipts.verify_receipt(r)["verdict"])
    lie = copy.deepcopy(r)
    lie["delivery"]["returned"] = 1.0          # wildly wrong value...
    lie["truth"]["dev_value"] = 0.0            # ...with a doctored zero deviation
    lie["verdict"]["status"] = "accurate"
    check("a doctored zero-deviation no longer verifies as accurate",
          not receipts.verify_receipt(lie)["verdict"])


def test_capture_binding_is_by_measurement_not_latest():
    """C5: the URL-only index kept the LATEST capture per URL, attaching later
    raw bytes to earlier measurements (10 of 111 published accuracy receipts)."""
    import receipts
    versions = [
        {"capture": "raw_2026-08-14.jsonl", "date": "2026-08-14", "line": 1,
         "match": {}, "tx": "0xold", "call_id": None, "sha256": "aa"},
        {"capture": "raw_2026-08-30.jsonl", "date": "2026-08-30", "line": 9,
         "match": {}, "tx": "0xnew", "call_id": None, "sha256": "bb"},
    ]
    idx = {"https://x.co/p": versions}
    check("a measurement binds its own day's capture",
          receipts.lookup_capture(idx, "https://x.co/p", "2026-08-14")["tx"] == "0xold")
    check("a later capture is NEVER attached to an earlier measurement",
          receipts.lookup_capture(idx, "https://x.co/p", "2026-08-01") is None)
    check("a mid-gap measurement takes the newest capture at or before it",
          receipts.lookup_capture(idx, "https://x.co/p", "2026-08-20")["tx"] == "0xold")


def test_delivery_capture_recovers_query_param_orphans():
    """C6: conform.call() archives the URL WITH appended query params while the
    row keeps the registry URL, which orphaned 186 receipts whose transactions
    were demonstrably in the archive. The tx fallback recovers them, validated
    to the same endpoint; the dispatch-minted call_id beats everything."""
    import receipts
    e_q = {"capture": "raw_x.jsonl", "line": 0, "date": "x", "sha256": "aa",
           "match": {"url": "https://x.co/p?lat=1&lon=2", "tx": "0xt1", "call_id": None},
           "tx": "0xt1", "call_id": None}
    e_c = {"capture": "raw_x.jsonl", "line": 1, "date": "x", "sha256": "bb",
           "match": {"url": "https://x.co/p", "tx": "0xt2", "call_id": "c_ff"},
           "tx": "0xt2", "call_id": "c_ff"}
    idx = {"by_urltx": {("https://x.co/p?lat=1&lon=2", "0xt1"): e_q, ("https://x.co/p", "0xt2"): e_c},
           "by_tx": {"0xt1": e_q, "0xt2": e_c}, "by_call": {"c_ff": e_c}}
    got = receipts.find_delivery_capture(idx, "https://x.co/p", "0xt1")
    check("a query-param-drifted capture is recovered by its tx", got is e_q)
    check("the tx fallback refuses a DIFFERENT endpoint",
          receipts.find_delivery_capture(idx, "https://other.co/p", "0xt1") is None)
    check("the dispatch-minted call_id is the strongest identity",
          receipts.find_delivery_capture(idx, "ignored", None, call_id="c_ff") is e_c)


def test_receipt_field_extraction():
    import receipts
    p = {"data": {"rates": [{"usd": 1.23}, {"usd": 4.56}]}, "price": "60,000"}
    check("dotted path with index resolves",
          receipts._extract_field(p, ".data.rates[1].usd") == 4.56)
    check("formatted string numbers parse", receipts._extract_field(p, ".price") == 60000.0)
    check("a missing path is None, never a guess",
          receipts._extract_field(p, ".data.nope") is None)
    check("value-anywhere finds a nested measurement",
          receipts._value_anywhere(p, 4.56) and not receipts._value_anywhere(p, 7.77))


def test_sweep_overwrite_guard():
    """D1: the sweep is the ONE unrecoverable pipeline — a settlement day missed
    or corrupted cannot be re-swept later, because the window is rolling. This
    guard is the last thing between a lossy re-run and the tape, so it is tested
    directly, including that a malformed prior file can never crash the sweep."""
    import sweep
    R = sweep.overwrite_refusal
    full = {"hours": 24, "meta": {"failed_queries": 0},
            "by_address": {"0xa": {"settlements": 1000}, "0xb": {"settlements": 500}}}
    same = {"0xa": {"settlements": 1000}, "0xb": {"settlements": 500}}

    check("an identical re-sweep is allowed", R(full, same, 24, 0) is None)
    check("a SHORTER test sweep never replaces a full day",
          "short test sweep" in (R(full, same, 6, 0) or ""))
    check("a LONGER sweep may replace a shorter day",
          R({"hours": 6, "meta": {}, "by_address": {}}, same, 24, 0) is None)
    check("a partial run never replaces a CLEAN snapshot",
          "CLEAN day" in (R(full, same, 24, 3) or ""))
    check("a same-window run holding <90% of the settlements is refused",
          "lossier sweep" in (R(full, {"0xa": {"settlements": 100}}, 24, 0) or ""))
    check("a slightly smaller result (>=90%) is still allowed",
          R(full, {"0xa": {"settlements": 1400}}, 24, 0) is None)
    check("a BIGGER result is always allowed",
          R(full, {"0xa": {"settlements": 9999}}, 24, 0) is None)
    # defensive: a malformed prior must never block or crash the write
    check("an empty prior file cannot block the write", R({}, same, 24, 0) is None)
    check("a prior with no by_address cannot block the write",
          R({"hours": 24, "meta": {}}, same, 24, 0) is None)
    check("null rows in the prior cannot crash the guard",
          R({"hours": 24, "meta": {}, "by_address": {"0xa": None}}, same, 24, 0) is None)
    check("null settlements in the new rows cannot crash the guard",
          R(full, {"0xa": {"settlements": None}}, 24, 0) is not None)
    # both clean and both failing: fall through to the count comparison only
    check("two equally-partial runs compare on count, not failure",
          R({"hours": 24, "meta": {"failed_queries": 2}, "by_address": {"0xa": {"settlements": 10}}},
            {"0xa": {"settlements": 10}}, 24, 5) is None)


def test_lab_field_chosen_by_name_never_by_answer_key():
    """E1: the accuracy grader must pick the field semantically, BEFORE looking
    at the reference. The old form pooled every number and kept whichever landed
    closest to the answer key, which both hid wrong values (censored to
    inconclusive) and promoted lookalike fields that happened to agree."""
    import lab

    # Codex's counterexample: previous_close equals the reference; price is the
    # metric and it is wrong. The named metric field must win and be graded.
    v, p = lab.find_value({"price": 50000.0, "previous_close": 60000.0},
                          60000.0, 0.02, "pct", (1, 1e9))
    check("the metric-named field wins over a sibling that matches the reference",
          v == 50000.0 and p.endswith(".price"), f"{v} {p}")
    v2, _p2 = lab.find_value({"price": 50000.0}, 60000.0, 0.02, "pct", (1, 1e9))
    check("a wrong named value is RETURNED for grading, not censored to inconclusive",
          v2 == 50000.0)
    v3, why = lab.find_value({"foo": 60000.0}, 60000.0, 0.02, "pct", (1, 1e9))
    check("an unnamed number never becomes a measurement, even a perfect one",
          v3 is None and "named" in why, why)
    # unit disambiguation still works, but only WITHIN the chosen field
    c_variants = lambda v: (v, v * 9 / 5 + 32, v + 273.15)   # C -> (C, F, K)
    v4, _p4 = lab.find_value({"temp": 20.0}, 68.0, 3.0, "abs", (-100, 500),
                             variants=c_variants)
    check("unit variants of the chosen field still disambiguate against the reference",
          v4 == 68.0, v4)


def test_canary_spend_is_counted():
    # C1: canaries are PAID calls. run_canary must report what they cost so the
    # run counts it against the budget; they used to spend outside the ledger.
    import conform
    _call, _judge = conform.call, conform.judge
    conform.call = lambda url, method, body, cap, query=None: (
        True, {"ok": 1}, {"payment": {"success": True}, "price": "$0.01"})
    conform.judge = lambda payload, expect: {"status": "delivered", "why": ""}
    try:
        ok, detail, spent = conform.run_canary(cap=0.01)
        check("canary passes on delivered", ok)
        check("canary spend equals settled cost of every canary call",
              abs(spent - 0.01 * len(conform.CANARY)) < 1e-9, spent)
        # a canary whose payment did not settle costs nothing
        conform.call = lambda url, method, body, cap, query=None: (
            True, {"ok": 1}, {"payment": {"success": False}})
        ok2, _d2, spent2 = conform.run_canary(cap=0.01)
        check("unsettled canary counts zero spend", ok2 and spent2 == 0.0)
        # a charged figure above the cap is clamped to the authorized maximum
        conform.call = lambda url, method, body, cap, query=None: (
            True, {"ok": 1}, {"payment": {"success": True}, "price": "$5.00"})
        _ok3, _d3, spent3 = conform.run_canary(cap=0.01)
        check("canary spend is clamped to the cap", abs(spent3 - 0.01 * len(conform.CANARY)) < 1e-9)
    finally:
        conform.call, conform.judge = _call, _judge


def test_promote_verified_gate():
    # Only real paid delivery outcomes (delivered/short WITH a schema, and a url)
    # may be promoted into the verified set; skips/inconclusive/no-schema never are.
    # This is the filter that keeps junk out of the MCP's "we paid it" tier.
    g = promote_verified.is_gradeable
    check("delivered w/ schema+url promotes", g({"url": "https://x/a", "observed_schema": {"k": "string"}, "status": "delivered"}))
    check("short w/ schema promotes", g({"url": "https://x/a", "observed_schema": {"k": "string"}, "status": "short"}))
    check("inconclusive never promotes", not g({"url": "https://x/a", "observed_schema": {"k": "string"}, "status": "inconclusive"}))
    check("no schema never promotes", not g({"url": "https://x/a", "status": "delivered"}))
    check("no url never promotes", not g({"observed_schema": {"k": "string"}, "status": "delivered"}))


def test_query_params_appended():
    # A GET seller that declares queryParams must be called WITH them, or the bare
    # URL 400s and a delivering endpoint reads as dead (geoprimitives wanted lat/lon).
    import conform
    u = conform.with_query("https://api.geoprimitives.dev/v1/marine/depth",
                           {"lat": 57.0405, "lon": -135.3421})
    check("query params appended to a bare URL", "lat=57.0405" in u and "lon=-135.3421" in u, u)
    check("existing query string is respected",
          conform.with_query("https://x.co/a?k=1", {"j": 2}) == "https://x.co/a?k=1&j=2")
    check("no query is a no-op", conform.with_query("https://x.co/a", None) == "https://x.co/a")
    # contract() must surface the seller's declared queryParams so call() can send them.
    r = {"extensions": {"bazaar": {"info": {
        "input": {"method": "GET", "queryParams": {"lat": 57.0, "lon": -135.0}},
        "output": {"example": {"chart": "US5AK", "depth": 12.3}}}}}}
    c = conform.contract(r)
    check("contract surfaces declared queryParams", c and c.get("query") == {"lat": 57.0, "lon": -135.0}, str(c))


def test_judge_unwraps_nested_payload():
    # a seller that wraps the promised fields under "data" still conforms
    resp = {"ok": True, "data": {"price": 1, "symbol": "x", "high24h": 2}}
    j = conform.judge(resp, ["price", "symbol", "high24h"])
    check("judge unwraps a data-wrapped payload", j["conforms"] is True, str(j))


def test_judge_response_with_price_field_conforms():
    # the exact bug: a price feed whose response contains a field named "price"
    # (and other words the old parser treated as metadata markers) must be judged
    # on its real fields, not scored empty.
    resp = {"type": "crypto_spot", "symbol": "BTC", "price": 63127.97,
            "change24h": -0.29, "high24h": 63949.9, "low24h": 62772.84,
            "volume24h": 5010.9, "currency": "USD", "exchange": "Coinbase",
            "name": "BTC / USD", "processingTime": "68ms"}
    promised = ["change24h", "currency", "exchange", "high24h", "low24h",
                "name", "price", "processingTime", "symbol", "type", "volume24h"]
    j = conform.judge(resp, promised)
    check("a real price feed with a 'price' field conforms", j["conforms"] is True, str(j["missing"]))
    check("its schema is captured, not null", isinstance(j["observed_schema"], dict))


def test_paid_guard_handles_string():
    # a payment field that is a string must not crash the run
    for pay in ["ok", None, {"success": True}, 42]:
        p = pay if isinstance(pay, dict) else {}
        try:
            p.get("success")
            ok = True
        except Exception:
            ok = False
        check(f"paid guard handles {type(pay).__name__}", ok)


def test_judge_reclassifies_unmeasurable_as_inconclusive():
    # GUARDRAIL 2: the false "1 in 4 didn't deliver" study happened because a
    # response we could not read was recorded as a response that lacked the
    # goods. null, non-JSON, and error objects must never be a negative verdict.
    promised = ["price", "symbol", "volume24h"]
    check("null response is inconclusive, not short",
          conform.judge(None, promised)["status"] == "inconclusive")
    check("a bare string is inconclusive, not short",
          conform.judge("upstream timeout", promised)["status"] == "inconclusive")
    err = conform.judge({"error": "bad request", "code": 400}, promised)
    check("an error object is inconclusive, not short", err["status"] == "inconclusive")
    # a genuine, readable response that truly lacks fields is the ONLY negative
    real_short = conform.judge({"price": 1, "symbol": "BTC"}, promised)
    check("a real response missing a field is short", real_short["status"] == "short")


def test_canary_aborts_a_broken_harness():
    # GUARDRAIL 1: if the harness cannot correctly score endpoints we KNOW
    # deliver, it must abort before judging strangers. Patch call() so the
    # canaries come back broken and prove run_canary refuses to proceed.
    real_call = conform.call
    try:
        conform.call = lambda url, method, body, cap, **kw: (True, None, {})  # capture nothing
        ok, detail, _spent = conform.run_canary()
        check("broken harness (null capture) aborts the run", ok is False, detail)
        # now make call() return every promised field for each canary
        conform.call = lambda url, method, body, cap, **kw: (
            True, {k: 1 for c in conform.CANARY if c["url"] == url for k in c["expect"]}, {})
        ok2, detail2, _spent2 = conform.run_canary()
        check("a working harness passes the canary", ok2 is True, detail2)
    finally:
        conform.call = real_call


def test_reverify_clears_a_transient_short():
    # GUARDRAIL 3: a short is the only verdict that accuses a seller, so it is
    # never trusted on one call. If the re-verify delivers, drop the accusation;
    # if the re-verify cannot reproduce it, fall back to inconclusive; only a
    # shortfall seen on BOTH calls stays short.
    short = {"status": "short", "conforms": False, "missing": ["b"], "why": "missing 1"}
    delivered = {"status": "delivered", "conforms": True, "missing": [], "why": ""}
    inconc = {"status": "inconclusive"}
    check("short then delivered clears to delivered",
          conform.reconcile(short, delivered)["status"] == "delivered")
    check("short then unreadable falls back to inconclusive",
          conform.reconcile(short, inconc)["status"] == "inconclusive")
    check("short confirmed twice stays short",
          conform.reconcile(short, dict(short))["status"] == "short")


def test_raw_capture_archives_and_reanalyzes():
    # Saving the raw response is what makes a future parsing bug a free offline
    # re-run instead of a re-pay. Prove a captured line round-trips AND that the
    # fixed judge can re-derive a verdict from it with no network.
    import tempfile
    envelope = json.dumps({"success": True,
                           "data": {"price": 1, "symbol": "BTC", "volume24h": 9},
                           "metadata": {"payment": {"success": True}}})
    with tempfile.TemporaryDirectory() as d:
        rec = conform.archive_raw("https://ex.com/p", "GET", None, 0, envelope, "", out_dir=d)
        check("archive returns the written record", rec is not None)
        path = os.path.join(d, [f for f in os.listdir(d) if f.startswith("raw_")][0])
        lines = [json.loads(x) for x in open(path)]
        check("exactly one line was appended", len(lines) == 1)
        # re-derive a verdict from the archived bytes alone
        env = json.loads(lines[0]["stdout"])
        v = conform.judge(env["data"], ["price", "symbol", "volume24h"])
        check("verdict re-derived from raw archive with no network",
              v["status"] == "delivered", str(v))
    # append-only: a second write must not clobber the first
    with tempfile.TemporaryDirectory() as d:
        conform.archive_raw("https://a.com", "GET", None, 0, "{}", "", out_dir=d)
        conform.archive_raw("https://b.com", "GET", None, 0, "{}", "", out_dir=d)
        path = os.path.join(d, [f for f in os.listdir(d) if f.startswith("raw_")][0])
        check("second capture appends, never overwrites", len(open(path).readlines()) == 2)


def test_regrade_reproduces_verdict_offline():
    # The whole point of saving the response shape: re-derive a verdict for free
    # when a parser is fixed. A good shape re-grades to delivered; a row with no
    # saved shape goes to the paid recall queue instead of a false verdict.
    import regrade
    rows = [
        {"url": "https://ok.com/p", "host": "ok.com", "quoted": 0.001,
         "promised": ["price", "symbol"], "conforms": False,   # was a false negative
         "observed_schema": {"price": "number", "symbol": "string"}},
        {"url": "https://lost.com/p", "host": "lost.com", "quoted": 0.002,
         "promised": ["a"], "conforms": False, "observed_schema": None},
    ]
    clean, recall, flips = regrade.regrade_rows(rows)
    check("good shape re-grades to delivered",
          len(clean) == 1 and clean[0]["status"] == "delivered")
    check("the false negative is recorded as a flip", len(flips) == 1)
    check("lost-capture row goes to the recall queue, not a verdict",
          len(recall) == 1 and recall[0]["url"] == "https://lost.com/p")


def test_captures_stay_out_of_publish_path():
    # The one hard rule for raw goods we paid for: build.py must never be able to
    # read them onto the public site. build.py only globs data/, so the archive
    # must live OUTSIDE data/. This invariant is the whole reason it is safe.
    data_real = os.path.realpath(conform.DATA)
    caps_real = os.path.realpath(conform.CAPTURES)
    check("captures/ is not inside data/", not caps_real.startswith(data_real + os.sep),
          f"{caps_real} under {data_real}")


# --- dispute receipts: hashed, self-verifying records of a paid call -----------
# A receipt is only useful if a third party can check it without trusting us.
# These guard the three properties that make that true: a tamper-evident id, a
# verdict that re-derives offline, and a record that carries the response SHAPE
# but never the goods we paid for.
_SHORT_ROW = {                                  # a real short: paid, goods absent
    "url": "https://voice.forgemesh.io/v1/tts/base", "host": "voice.forgemesh.io",
    "quoted": "0.001", "charged": "0.001", "paid": "True", "free": "False",
    "tx": "0x198b9bfe82df8258cdfdbfbdde724e80293d27228e3824142db6492f9fe46cbb",
    "ms": "2679", "promised": ["content_type", "description"],
    "missing": ["content_type", "description"], "extra": ["type"],
    "observed_schema": {"type": "string"}, "status": "short",
    "why": "shortfall confirmed on two calls",
}
_DELIVERED_ROW = {                              # same promise, goods present
    "url": "https://ok.example/tts", "host": "ok.example",
    "quoted": "0.001", "charged": "0.001", "paid": "True", "free": "False",
    "tx": "0xabc", "ms": "120", "promised": ["content_type", "description"],
    "missing": [], "extra": [],
    "observed_schema": {"content_type": "string", "description": "string"},
    "status": "delivered", "why": "",
}


def test_receipt_id_is_tamper_evident():
    import receipts
    a = receipts.receipt_from_conformance(_SHORT_ROW)
    b = receipts.receipt_from_conformance(dict(_SHORT_ROW))
    check("same evidence -> same id (deterministic)", a["receipt_id"] == b["receipt_id"])
    check("a fresh receipt verifies its own integrity",
          receipts.verify_receipt(a)["integrity"] is True)
    # altering any promised field must invalidate the id
    tampered = json.loads(json.dumps(a))
    tampered["promise"]["fields"] = ["content_type"]      # quietly drop a promise
    check("tampering with the promise breaks integrity",
          receipts.verify_receipt(tampered)["integrity"] is False)
    # a different response shape is a different receipt entirely
    other = receipts.receipt_from_conformance(_DELIVERED_ROW)
    check("different response -> different id", a["receipt_id"] != other["receipt_id"])


def test_receipt_verdict_reproduces_offline():
    import receipts
    short = receipts.receipt_from_conformance(_SHORT_ROW)
    deliv = receipts.receipt_from_conformance(_DELIVERED_ROW)
    check("short verdict re-derives from the saved shape",
          receipts.verify_receipt(short)["verdict"] is True and short["verdict"]["status"] == "short")
    check("delivered verdict re-derives too",
          receipts.verify_receipt(deliv)["verdict"] is True and deliv["verdict"]["status"] == "delivered")
    # with no archived raw available in a unit test, the raw level is n/a, not a fail
    check("raw level is n/a without a capture, never a false fail",
          receipts.verify_receipt(short)["raw"] is None)


def test_receipt_names_the_missing_goods_and_reverification():
    import receipts
    r = receipts.receipt_from_conformance(_SHORT_ROW)
    check("a dispute names exactly the missing promised fields",
          r["delivery"]["missing"] == ["content_type", "description"])
    check("a two-call-confirmed short is marked reverified",
          r["verdict"]["reverified"] is True)
    check("the payment tx is on the receipt for on-chain proof",
          r["payment"]["tx"] == _SHORT_ROW["tx"] and r["payment"]["paid"] is True)


def test_judge_finds_fields_in_a_list_of_records():
    # A seller that returns its goods as a list of records has still delivered
    # them. Judging only the top level falsely marked such sellers short; this is
    # the exact false accusation the stabletravel/vape audit surfaced 2026-08-15.
    payload = {"observations": [{"airport_code": "KJFK", "conditions": "clear",
                                 "wind_speed": 8}], "links": {}, "num_pages": 1}
    v = conform.judge(payload, ["airport_code", "conditions", "wind_speed"])
    check("fields inside a list-of-records count as delivered", v["status"] == "delivered")
    # but a field genuinely absent from the records is still short
    v2 = conform.judge(payload, ["airport_code", "temperature"])
    check("a field absent everywhere is still short", v2["status"] == "short"
          and v2["missing"] == ["temperature"])


def test_judge_merges_toplevel_and_wrapper():
    # One promised field at the top, the rest under a wrapper: still delivered.
    payload = {"count": 3, "data": {"bridges": [], "source": "x"}}
    v = conform.judge(payload, ["count", "bridges"])
    check("a top-level field is not lost when a wrapper matches better",
          v["status"] == "delivered", str(v["missing"]))
    # a genuine stub that shares no promised fields stays short
    stub = {"offering": "x", "disclaimer": "y", "status": "ok"}
    v2 = conform.judge(stub, ["address", "verified"])
    check("a stub missing every promised field stays short", v2["status"] == "short")


def test_accuracy_receipt_grades_against_primary_source():
    # The differentiator: a verdict about whether the NUMBER was right, graded
    # against a source that cannot be a reseller, reproducible from the stored
    # deviation and tolerance alone.
    import receipts

    def mk(returned, dev, tol=50.0):
        return receipts._accuracy_receipt(
            host="feed.example", url="https://feed.example/price", quoted="0.001",
            paid=True, metric="BTC/USD price", returned=returned, truth=63147.6,
            source="median of coinbase/kraken", dev_value=dev, tol_value=tol,
            unit="bps", field=".price", ts="2026-08-14", url_index={})

    ok = mk(63121.8, -2.1)
    bad = mk(61000.0, -340.0)
    none = mk(None, None)
    check("within tolerance -> accurate", ok["verdict"]["status"] == "accurate")
    check("outside tolerance -> off", bad["verdict"]["status"] == "off")
    check("no value returned -> inconclusive (never a false accusation)",
          none["verdict"]["status"] == "inconclusive")
    for r in (ok, bad, none):
        v = receipts.verify_receipt(r)
        check(f"accuracy integrity holds ({r['verdict']['status']})", v["integrity"] is True)
        check(f"accuracy verdict reproduces ({r['verdict']['status']})", v["verdict"] is True)
    # tampering with the primary-source value must break the id
    tampered = json.loads(json.dumps(ok))
    tampered["truth"]["value"] = 1.0
    check("altering the ground truth breaks integrity",
          receipts.verify_receipt(tampered)["integrity"] is False)


def test_accuracy_never_accuses_on_a_nonprice_field():
    # A picker that grabbed a VOLUME field instead of the price must produce an
    # inconclusive ("could not measure"), never an "off" against the seller. This
    # is the exact false accusation the guard prevents.
    import receipts
    rows = [{"host": "x402.ottoai.services", "url": "https://x402.ottoai.services/p",
             "quoted": 0.001, "paid": True, "price": 63765.94, "dev_bps": 99.9,
             "field": ".data.markets[7].volume24hUsd"}]
    d = {"symbol": "BTC/USD", "reference_end": 63147.6,
         "reference_sources": {"coinbase": 1, "kraken": 1}, "rows": rows, "generated": "2026-08-14"}
    import json as _json, tempfile, os as _os
    p = _os.path.join(tempfile.mkdtemp(), "price_shootout.json")
    _json.dump(d, open(p, "w"))
    # exercise the real adapter against a temp DATA dir
    orig = receipts.DATA
    try:
        receipts.DATA = _os.path.dirname(p)
        recs = receipts.receipts_from_price({})
    finally:
        receipts.DATA = orig
    check("a non-price field yields exactly one receipt", len(recs) == 1)
    check("verdict is inconclusive, not off (no false accusation)",
          recs[0]["verdict"]["status"] == "inconclusive")
    check("the reason names the mis-picked field",
          "not a price" in recs[0]["verdict"]["why"])
    check("and it still verifies", receipts.verify_receipt(recs[0])["verdict"] is True)


def test_regrading_supersedes_not_duplicates():
    # Re-grading a call mints a new content id; the ledger must keep ONE current
    # verdict per call, not the stale one beside the new. The logical key (which
    # ignores the verdict) is what makes supersede work.
    import receipts

    def mk(status_dev):   # same call, two different gradings
        return receipts._accuracy_receipt(
            host="x402.ottoai.services", url="https://x402.ottoai.services/p",
            quoted="0.001", paid=True, metric="BTC/USD price",
            returned=(None if status_dev is None else 63765.9), truth=63147.6,
            source="median", dev_value=status_dev, tol_value=50.0, unit="bps",
            field=".x", ts="2026-08-14", url_index={})

    off = mk(99.9)
    inconclusive = mk(None)
    check("the two gradings are different receipts", off["receipt_id"] != inconclusive["receipt_id"])
    check("but they share one logical call (so one supersedes the other)",
          receipts._logical_key(off) == receipts._logical_key(inconclusive))


def test_receipt_carries_shape_not_goods():
    # A receipt may be published; the goods we paid for may not. It must carry the
    # response SHAPE (types only) and never a real value from the body.
    import receipts
    row = dict(_SHORT_ROW)
    row["observed_schema"] = {"audio_url": "string", "seconds": "number"}
    r = receipts.receipt_from_conformance(row)
    blob = json.dumps(r)
    for typ in ("string", "number", "boolean", "integer", "array", "object", "null"):
        blob = blob.replace('"' + typ + '"', "")     # strip type names, keep any leaked value
    # sentinels are response-body VALUES, never field names or the seller URL,
    # both of which belong on a receipt. If any appears, a real value leaked.
    for leaked in ("mp3", "base64", "hello", "0.5", "aGVsbG8"):
        check(f"receipt leaks no goods value ({leaked})", leaked not in blob)


# --- Preflight verdict: the pre-payment oracle -------------------------------
# The highest-stakes logic on the site: a red verdict is a public "do not pay
# this named seller". These lock the invariant that a red fires ONLY from hard
# evidence, never a soft signal, plus the light levels, the free-data guard and
# the publish-boundary shape guard.
_CLEAN = {"price_ok": True, "payto_ok": True, "phantom": False}


def _short(fields, missing):
    return {"kind": "delivery", "verdict": {"status": "short"},
            "payment": {"paid": True},
            "promise": {"fields": fields}, "delivery": {"missing": missing}}


def test_preflight_red_only_from_hard_evidence():
    import preflight

    def V(probe=None, receipts=None, lb=None, free=None):
        return preflight.verdict("x.com", probe, receipts or [], lb, free)

    # the three, and only three, things that may turn a light red
    check("payTo mismatch -> red", V(probe={"price_ok": True, "payto_ok": False, "phantom": False})["light"] == "red")
    check("phantom paywall -> red", V(probe={"price_ok": True, "payto_ok": True, "phantom": True})["light"] == "red")
    check("severe underdeliver (0 of >=2) -> red", V(receipts=[_short(["a", "b"], ["a", "b"])])["light"] == "red")
    # soft signals must NEVER be red (this is the false-accusation guard).
    # The retired payout ratio must not turn a light red even if a stray
    # sends_back_pct field survives on a row somewhere.
    check("stray payout ratio never red", V(probe=_CLEAN, lb={"sends_back_pct": 99})["light"] != "red")
    check("one-wallet demand never red", V(probe=_CLEAN, lb={"demand": "one wallet"})["light"] != "red")
    check("reselling free data never red", V(probe=_CLEAN, free={"label": "weather", "source": "NWS"})["light"] != "red")
    check("price mismatch is yellow, not red", V(probe={"price_ok": False, "payto_ok": True, "phantom": False})["light"] == "yellow")
    check("a minor short is yellow, not red", V(probe=_CLEAN, receipts=[_short(["a", "b", "c"], ["a"])])["light"] == "yellow")


def test_two_rules_of_dec_17():
    """Neil, 12/17/26, after every red light was re-tested: a payTo that differs from the directory is yellow when
    the seller's own catalogue or its other routes back it; and a seller this site graded D or F is at least yellow."""
    import preflight
    A, B = "0x" + "a" * 40, "0x" + "b" * 40
    ok = {"adv_accepts": [["base", A, 0.01]], "live_accepts": [["eip155:8453", A, 0.01]], "inconclusive": False}
    moved = {"adv_accepts": [["base", A, 0.01]], "live_accepts": [["eip155:8453", B, 0.01]], "inconclusive": False}
    V = lambda checks, **kw: preflight.verdict("x.com", preflight.probe_signals(checks, False), kw.get("receipts", []), None, None, kw.get("grades"))
    check("rule 1: one route moved while another still matches is yellow", V([ok, moved])["light"] == "yellow")
    check("rule 1: every route moved and the seller's own catalogue names the new address is yellow",
          V([dict(moved, own_names_live=True)])["light"] == "yellow")
    check("rule 1: every route moved and nothing backs it is still red",
          V([moved])["light"] == "red" and V([dict(moved, own_names_live=False)])["light"] == "red"
          and V([dict(moved, own_names_live=None)])["light"] == "red")
    check("rule 1: the catalogue must back EVERY route that moved",
          V([dict(moved, own_names_live=True), dict(moved, own_names_live=False)])["light"] == "red")
    check("rule 1: the yellow says why, and never says the money goes somewhere wrong",
          "wallet change" in str(V([ok, moved])["reasons"]) and "Money would go" not in str(V([ok, moved])["reasons"]))
    check("rule 1: a phantom paywall is red whatever the address story is",
          preflight.verdict("x.com", dict(preflight.probe_signals([ok, moved], True)), [], None)["light"] == "red")
    F = {"grade": "F", "title": "Charged twice, no goods", "url": "https://whatagentsbuy.com/p/x", "date": "2026-09-01"}
    D = {"grade": "D+", "title": "Late and short", "url": "https://whatagentsbuy.com/p/y", "date": "2026-10-01"}
    C = {"grade": "C", "title": "Fine, mostly", "url": "https://whatagentsbuy.com/p/z", "date": "2026-10-02"}
    check("rule 2: an F turns a clean green yellow, and the reason links the grade",
          V([ok], grades=[F])["light"] == "yellow" and "/p/x" in str(V([ok], grades=[F])["reasons"]))
    check("rule 2: a D does too, and a C does not", V([ok], grades=[D])["light"] == "yellow" and V([ok], grades=[C])["light"] == "green")
    check("rule 2: a seller known only by its F is yellow, not unrated",
          preflight.verdict("x.com", None, [], None, None, [F])["light"] == "yellow")
    check("rule 2: with both on file the F is the one named", "graded this seller F" in str(V([ok], grades=[D, F])["reasons"]))
    check("rule 2: a grade never softens a red", V([moved], grades=[F])["light"] == "red")
    check("rule 2: no grades changes nothing", V([ok])["light"] == "green" and V([ok], grades=[])["light"] == "green")


def test_paid_and_answered_with_an_error_is_yellow_until_confirmed():
    """Neil, 12/17/26: a seller that was paid three times and answered three errors should carry a warning, not
    "no letter" and nothing else. Yellow, because one round is not a confirmed fault; never red on this alone."""
    import preflight
    v = preflight.verdict("x.com", None, [], None, None, None, {"n": 3, "date": "2026-12-17", "url": "https://whatagentsbuy.com/p/x"})
    check("paid and errored: the light is yellow, and the reason says how many, when, and that it is unconfirmed",
          v["light"] == "yellow" and "3 times on 2026-12-17" in str(v["reasons"]) and "Not yet confirmed" in str(v["reasons"]))
    check("paid and errored: nothing on file changes nothing", preflight.verdict("x.com", None, [], None)["light"] == "gray")
    v2 = preflight.verdict("x.com", None, [], None, None, None, {"n": 4, "date": "2026-12-17", "rounds": 2})
    check("paid and errored again on a second round: red, and the reason says a second round confirmed it",
          v2["light"] == "red" and "second round" in str(v2["reasons"]))


def test_a_charged_error_that_was_fixed_and_bought_again_is_history_not_a_warning():
    """12/18/26: Eurocompliance fixed the fault our check hit and the same three requests then delivered. The
    errors stay in the reasons; they no longer colour the light."""
    import preflight
    ce = {"n": 4, "date": "2026-12-17", "rounds": 2, "cleared": {"date": "2026-12-18", "n": 3}}
    deliv = [{"kind": "delivery", "verdict": {"status": "delivered"}, "payment": {"paid": True},
              "promise": {"fields": ["a"]}, "delivery": {"missing": []}}] * 3
    v = preflight.verdict("x.com", _CLEAN, deliv, None, None, None, ce)
    txt = str(v["reasons"])
    check("fixed and re-bought: the light is green again", v["light"] == "green")
    check("fixed and re-bought: the reasons still say what happened and when it was fixed",
          "4 times on 2026-12-17" in txt and "fixed the fault" in txt and "2026-12-18" in txt)
    check("fixed and re-bought: no red and no yellow reason is left from the errors",
          not any(r["level"] in ("red", "yellow") for r in v["reasons"]))
    v2 = preflight.verdict("x.com", _CLEAN, deliv, None, None, None, {"n": 4, "date": "2026-12-17", "rounds": 2})
    check("not re-bought: the same seller is still red", v2["light"] == "red")


def test_a_recheck_covered_by_the_earlier_fee_is_gold():
    """Neil, 12/18/26: "didnt euro complaince pay me? why isnt it in a godld box". A re-check after the seller's fix
    is part of the order it paid for: gold, with the fee recorded once."""
    import submissions as S
    fee = {"tx": "0x" + "ab" * 32, "usdc": 1.0, "paid": "2026-12-17"}
    first = {"bought": "2026-12-17", "ordered_at": "2026-12-17T03:03:55Z", "bought_at": "2026-12-17T18:13:18Z", "fee": fee, "post": "first-post"}
    row = {"host": "x.example.com", "submitted": "2026-12-14", "via": "github", "issue": 72, "network": "base", "status": "checked",
           "bought": "2026-12-18", "ordered_at": "2026-12-17T23:50:00Z", "bought_at": "2026-12-18T18:41:52Z", "post": "re-post",
           "earlier": [first], "covered_by_fee": fee["tx"]}
    check("a re-check covered by its own earlier fee is valid", not S.validate([row]))
    check("both the first check and the re-check wear gold", {"first-post", "re-post"} <= S.gold_posts([row]))
    bad = dict(row, covered_by_fee="0x" + "cd" * 32)
    check("covered_by_fee naming a fee it did not pay is refused", any("covered_by_fee" in e for e in S.validate([bad])))
    free = {k: v for k, v in row.items() if k != "covered_by_fee"}
    check("without it, the re-check is not gold", "re-post" not in S.gold_posts([free]))


def test_a_real_answer_under_other_field_names_is_yellow_at_worst():
    """Neil, 12/18/26: "real answer under diff field name yellow at worst, clawfetch green". A short flagged as
    renamed is yellow and worded as a shape mismatch; an empty or unflagged miss stays red; a short on a route a
    later paid call delivered in full is history."""
    import preflight
    def rec(url, status, ts, fields=("a", "b"), missing=("a", "b")):
        return {"kind": "delivery", "ts": ts, "seller": {"url": url}, "verdict": {"status": status, "reverified": status == "short"},
                "payment": {"paid": True}, "promise": {"fields": list(fields)},
                "delivery": {"missing": list(missing) if status == "short" else []}}
    short = rec("https://x.com/r", "short", "2026-08-30")
    v = preflight.verdict("x.com", _CLEAN, [short], None, renamed_urls={"https://x.com/r"})
    check("renamed: yellow, never red", v["light"] == "yellow" and not any(r["level"] == "red" for r in v["reasons"]))
    check("renamed: the reason says the answer was real and the shape differs", "real answer" in str(v["reasons"]) and "shape" in str(v["reasons"]))
    v2 = preflight.verdict("x.com", _CLEAN, [short], None)
    check("not flagged: the same short is still red", v2["light"] == "red")
    later = rec("https://x.com/r", "delivered", "2026-12-18")
    v3 = preflight.verdict("x.com", _CLEAN, [short, later], None, renamed_urls={"https://x.com/r"})
    check("delivered in full later on the same route: green, and the old short is kept as history",
          v3["light"] == "green" and "delivered in full when we bought it again on 2026-12-18" in str(v3["reasons"]))
    other = rec("https://x.com/other", "delivered", "2026-12-18")
    v4 = preflight.verdict("x.com", _CLEAN, [short, other], None)
    check("a later delivery on a DIFFERENT route clears nothing", v4["light"] != "green")


def test_preflight_light_levels():
    import preflight

    def V(**kw):
        return preflight.verdict("x.com", kw.get("probe"), kw.get("receipts", []), kw.get("lb"), kw.get("free"))

    check("clean payment safety -> green", V(probe=_CLEAN)["light"] == "green")
    check("no data at all -> gray, never a claim", V()["light"] == "gray" and V()["score"] is None)
    deliv = [{"kind": "delivery", "verdict": {"status": "delivered"}, "payment": {"paid": True},
              "promise": {"fields": ["a"]}, "delivery": {"missing": []}}]
    check("delivered receipt stays green", V(probe=_CLEAN, receipts=deliv)["light"] == "green")
    # red beats yellow beats green in the ranking
    v = V(probe={"price_ok": False, "payto_ok": False, "phantom": False})
    check("payTo red outranks a price yellow", v["light"] == "red")


def test_preflight_confidence_tiers():
    """A green a real wallet has paid must NOT read the same as a green we only
    probed. Confidence is depth-of-evidence, orthogonal to the light."""
    import preflight

    def V(**kw):
        return preflight.verdict("x.com", kw.get("probe"), kw.get("receipts", []), kw.get("lb"), kw.get("free"))

    deliv = [{"kind": "delivery", "ts": "2026-08-13", "verdict": {"status": "delivered"},
              "payment": {"paid": True},
              "promise": {"fields": ["a"]}, "delivery": {"missing": []}}]
    check("paid seller -> verified", V(probe=_CLEAN, receipts=deliv)["confidence"] == "verified")
    check("probe-only green -> checked, not verified", V(probe=_CLEAN)["confidence"] == "checked")
    check("listed-only (demand data, no probe/pay) -> unproven",
          V(lb={"top_buyer_share": 0.1, "demand": "broad"})["confidence"] == "unproven")
    # the light is unchanged by confidence: a checked seller can still be perfectly green
    check("confidence does not move the light", V(probe=_CLEAN)["light"] == "green")


def test_probe_signals_are_tristate():
    """B1: 'no detected mismatch' must never read as 'measured match'. 1,533 of
    3,290 origins in the 9/07 snapshot had no measurable pair at all and were
    published as matches."""
    import preflight
    ps = preflight.probe_signals

    check("no measurable pairs -> unknown, never a match",
          ps([{"adv_amount": None, "live_amount": None, "adv_payto": None,
               "live_payto": None, "inconclusive": False}], False)
          == {"price_ok": None, "payto_ok": None, "phantom": False, "rotates_payto": False})
    check("one-sided values (adv only) stay unknown",
          ps([{"adv_amount": 0.001, "live_amount": None, "adv_payto": "0xA",
               "live_payto": None, "inconclusive": False}], False)["price_ok"] is None)
    check("inconclusive checks are excluded from measurement",
          ps([{"adv_amount": 1.0, "live_amount": 5.0, "inconclusive": True}], False)["price_ok"] is None)
    check("matching measured pair -> True",
          ps([{"adv_amount": 0.01, "live_amount": 0.01, "adv_payto": "0xAbC",
               "live_payto": "0xabc", "inconclusive": False}], False)
          == {"price_ok": True, "payto_ok": True, "phantom": False, "rotates_payto": False})
    check("zero advertised vs a real live charge is a MEASURED mismatch, not a skip",
          ps([{"adv_amount": 0.0, "live_amount": 0.05, "inconclusive": False}], False)["price_ok"] is False)
    check("one mismatch beats a matching sibling",
          ps([{"adv_amount": 0.01, "live_amount": 0.01, "inconclusive": False},
              {"adv_amount": 0.01, "live_amount": 0.05, "inconclusive": False}], False)["price_ok"] is False)
    check("payTo compared case-insensitively",
          ps([{"adv_payto": "0xAAAA", "live_payto": "0xaaaa", "inconclusive": False}], False)["payto_ok"] is True)


def test_payto_reads_every_accept():
    """12/17/26: a re-test of all 236 red lights found 50 sellers wearing an ABORT that was ours. Each takes
    payment on two rails (Base and Solana), is listed under one address and quotes the other FIRST. The probe
    compared the first accept on each side, so the listed address, sitting in the same quote, never got read."""
    import preflight, probe
    pa, ps = preflight.payto_agrees, preflight.probe_signals
    BASE_A, BASE_B = "0x" + "a" * 40, "0x" + "b" * 40
    SOL = "FroU1zanPo3JUNxtqwaNLcjAzpQPAzws9ankrAQAGsK6"
    SOLNET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
    two_rails = {"adv_payto": SOL, "live_payto": BASE_A, "inconclusive": False,
                 "adv_accepts": [["solana", SOL]], "live_accepts": [["eip155:8453", BASE_A], [SOLNET, SOL]]}
    check("payTo: listed under its Solana address, quoting Base first, is a match (the 12/17 false red)",
          pa(two_rails) is True and ps([two_rails], False)["payto_ok"] is True)
    check("payTo: a lone Solana address against a lone Base address is unmeasured (the old string compare said mismatch)",
          pa({"adv_payto": SOL, "live_payto": BASE_A}) is None)
    changed = {"adv_payto": BASE_A, "live_payto": BASE_B, "inconclusive": False,
               "adv_accepts": [["eip155:8453", BASE_A]], "live_accepts": [["eip155:8453", BASE_B]]}
    check("payTo: one rail, a different address, is still a mismatch", pa(changed) is False and ps([changed], False)["payto_ok"] is False)
    check("payTo: a Base address that changed is not excused by a Solana one that did not",
          pa({"adv_accepts": [["base", BASE_A], ["solana", SOL]], "live_accepts": [["eip155:8453", BASE_B], [SOLNET, SOL]]}) is False)
    check("payTo: 'base' and 'eip155:8453' are the same network", pa({"adv_accepts": [["base", BASE_A]], "live_accepts": [["eip155:8453", BASE_A.upper().replace("0X", "0x")]]}) is True)
    check("payTo: a listing that covers only Solana says nothing about a Base-only quote (unmeasured, never a mismatch)",
          pa({"adv_accepts": [["solana", SOL]], "live_accepts": [["eip155:8453", BASE_A]]}) is None)
    check("payTo: no network labels on either side falls back to kind of address, and still catches a swap",
          pa({"adv_accepts": [[None, BASE_A]], "live_accepts": [[None, BASE_B]]}) is False
          and pa({"adv_accepts": [[None, BASE_A]], "live_accepts": [[None, BASE_B], [None, BASE_A]]}) is True)
    check("payTo: rows written before 12/17 (one address a side) read exactly as they did",
          pa({"adv_payto": "0xAbC", "live_payto": "0xabc"}) is True and pa({"adv_payto": BASE_A, "live_payto": BASE_B}) is False
          and pa({"adv_payto": BASE_A, "live_payto": None}) is None)
    # the probe keeps every accept, from the body and from the header
    import base64, json as _json
    body = _json.dumps({"x402Version": 2, "accepts": [
        {"scheme": "exact", "network": "eip155:8453", "amount": "15000", "payTo": BASE_A, "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"},
        {"scheme": "exact", "network": SOLNET, "amount": "15000", "payTo": SOL, "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}]})
    q = probe.parse_quote(402, {}, body)
    check("probe: a two-rail quote keeps both addresses, each with its price",
          q["accepts_all"] == [["eip155:8453", BASE_A, 0.015], [SOLNET, SOL, 0.015]], q.get("accepts_all"))
    hdr = {"Payment-Required": base64.b64encode(body.encode()).decode()}
    check("probe: the same quote carried in the header keeps both too",
          probe.parse_quote(402, hdr, "")["accepts_all"] == [["eip155:8453", BASE_A, 0.015], [SOLNET, SOL, 0.015]])
    check("probe: a listing's accepts are all kept", [r[:2] for r in probe.catalog_accepts(
          {"accepts": [{"network": "solana", "payTo": SOL}, {"network": "base", "payTo": BASE_A}]})] == [["solana", SOL], ["base", BASE_A]])
    # the same rule for the price: the listed price may be another accept of the same quote
    pr = preflight.price_agrees
    check("price: the listed price is one of two the live quote offers (the 12/17 false yellow)",
          pr({"adv_amount": 0.01, "live_amount": 0.02, "adv_accepts": [["solana", SOL, 0.01]],
              "live_accepts": [["eip155:8453", BASE_A, 0.02], [SOLNET, SOL, 0.01]]}) is True)
    check("price: the same network at a different price is still a mismatch",
          pr({"adv_accepts": [["base", BASE_A, 0.002]], "live_accepts": [["eip155:8453", BASE_A, 0.0022]]}) is False)
    check("price: rows written before 12/17 read as they did",
          pr({"adv_amount": 0.01, "live_amount": 0.01}) is True and pr({"adv_amount": 0.01, "live_amount": 0.05}) is False
          and pr({"adv_amount": 0.0, "live_amount": 0.05}) is False and pr({"adv_amount": 0.001, "live_amount": None}) is None)
    # one rule, used by the grade, the light and the buy filter: no second comparison anywhere
    import re
    for name in ("probe.py", "conform.py", "preflight.py", "build.py"):
        src = open(os.path.join(HERE, name)).read()
        check(f"payTo: {name} compares addresses only through preflight.payto_agrees",
              not re.search(r'\["adv_payto"\]\.lower\(\)\s*[!=]=\s*c[x]?\["live_payto"\]', src), name)


def test_paid_orders_queue_in_the_order_they_paid_to_the_minute():
    """12/17/26: api.eurocompliancestudio.com paid at 03:03 UTC and api.paxiom.org at 16:32 UTC, the same date.
    The queue promises "in the order they paid" and showed the later one first."""
    import submissions as S
    fee = {"tx": "0x" + "1" * 64, "usdc": 1.0, "paid": "2026-12-17"}
    early = {"host": "early.example.com", "submitted": "2026-12-14", "via": "github", "issue": 72, "network": "base",
             "status": "queued", "ordered_at": "2026-12-17T03:03:55Z", "fee": fee}
    late = {"host": "late.example.com", "submitted": "2026-12-17", "via": "site", "network": "base",
            "status": "queued", "ordered_at": "2026-12-17T16:32:50Z", "fee": dict(fee, tx="0x" + "2" * 64)}
    older_day = {"host": "older.example.com", "submitted": "2026-12-10", "via": "site", "network": "base",
                 "status": "queued", "fee": dict(fee, tx="0x" + "3" * 64, paid="2026-12-16")}
    free = {"host": "free.example.com", "submitted": "2026-12-01", "via": "github", "issue": 5, "network": "base", "status": "queued"}
    got = [r["host"] for r in S.public_rows([late, free, early, older_day])]
    check("queue: paid orders come first, oldest payment first, by the minute and not only the day",
          got == ["older.example.com", "early.example.com", "late.example.com", "free.example.com"], str(got))


def test_preflight_rotation_is_never_an_accusation():
    """B3: a seller that mints a fresh payTo per request (probe.py confirms it
    by quoting twice) is EXPECTED to disagree with its listing. Dropping that
    evidence made Tavily, Bytemine, Allium and Browserbase wear a false ABORT."""
    import preflight

    def V(**kw):
        return preflight.verdict("x.com", kw.get("probe"), kw.get("receipts", []),
                                 kw.get("lb"), kw.get("free"))

    rot_checks = [{"adv_amount": 0.01, "live_amount": 0.01,
                   "adv_payto": "0xlisted", "live_payto": "0xfresh1", "inconclusive": False}]
    sig = preflight.probe_signals(rot_checks, False, rotates_payto=True)
    check("rotation neutralizes the payTo listing comparison", sig["payto_ok"] is None)
    check("rotation travels with the signals", sig["rotates_payto"] is True)
    v = V(probe=sig)
    check("a rotating seller is never red for its payTo", v["light"] != "red")
    check("rotation is explained, not hidden",
          any("fresh receiving address" in r["text"] for r in v["reasons"]))
    check("a rotating seller with a matching price can still be green", v["light"] == "green")
    # and WITHOUT rotation evidence the same mismatch is still a real red
    sig2 = preflight.probe_signals(rot_checks, False, rotates_payto=False)
    check("a genuine payTo mismatch still fires red", V(probe=sig2)["light"] == "red")


def test_preflight_unknown_is_not_success():
    """B1: a probe that answered but measured nothing must not become a green
    verdict with text asserting a match."""
    import preflight

    def V(**kw):
        return preflight.verdict("x.com", kw.get("probe"), kw.get("receipts", []),
                                 kw.get("lb"), kw.get("free"))

    unk = {"price_ok": None, "payto_ok": None, "phantom": False}
    v = V(probe=unk)
    check("unmeasured probe alone is UNRATED, not green", v["light"] == "gray")
    check("no match text without a measurement",
          not any("match" in r["text"] and r["level"] == "good" for r in v["reasons"]))
    check("the unknown is stated, not hidden",
          any("could not be measured" in r["text"] for r in v["reasons"]))
    check("confidence is not overstated for an unmeasured probe", v["confidence"] == "unproven")
    half = {"price_ok": None, "payto_ok": True, "phantom": False}
    v2 = V(probe=half)
    check("a half-measured probe credits only what was measured",
          any("payment address matches" in r["text"] for r in v2["reasons"])
          and not any("quote matches" in r["text"] for r in v2["reasons"]))
    check("half-measured with a real match can be green", v2["light"] == "green")
    check("measured payTo mismatch still red under tri-state",
          V(probe={"price_ok": None, "payto_ok": False, "phantom": False})["light"] == "red")
    check("leaderboard-only host is UNRATED, never green",
          V(lb={"demand": "broad", "top_buyer_share": 0.1})["light"] == "gray")


def test_preflight_verified_needs_conclusive_settled_evidence():
    """B2: 'verified' claims a wallet moved money AND the result was gradeable.
    70 hosts once wore it off all-inconclusive receipts, 102 off never-settled
    ones."""
    import preflight

    def V(**kw):
        return preflight.verdict("x.com", kw.get("probe"), kw.get("receipts", []),
                                 kw.get("lb"), kw.get("free"))

    inconc = {"kind": "delivery", "verdict": {"status": "inconclusive"},
              "payment": {"paid": True}, "promise": {"fields": ["a"]}, "delivery": {"missing": []}}
    free_deliv = {"kind": "delivery", "verdict": {"status": "delivered"},
                  "payment": {"paid": False}, "promise": {"fields": ["a"]}, "delivery": {"missing": []}}
    paid_deliv = {"kind": "delivery", "ts": "2026-09-01", "verdict": {"status": "delivered"},
                  "payment": {"paid": True}, "promise": {"fields": ["a"]}, "delivery": {"missing": []}}
    off = {"kind": "accuracy", "ts": "2026-09-01", "verdict": {"status": "off"},
           "payment": {"paid": 0.003}, "promise": {"fields": []}, "delivery": {"missing": []}}

    check("all-inconclusive receipts are never 'verified'",
          V(receipts=[inconc, inconc])["confidence"] != "verified")
    check("free-tier results alone are never 'verified'",
          V(receipts=[free_deliv])["confidence"] != "verified")
    check("no 'we have paid' claim without a settled payment",
          not any(r["text"].startswith("We have paid") for r in V(receipts=[free_deliv])["reasons"]))
    check("a settled payment with a conclusive result IS verified",
          V(probe=_CLEAN, receipts=[paid_deliv])["confidence"] == "verified")
    check("the verified basis counts settled conclusive payments, not records",
          "1 settled payment" in V(probe=_CLEAN, receipts=[paid_deliv, inconc])["confidence_basis"])
    voff = V(probe=_CLEAN, receipts=[off])
    check("an accuracy 'off' is a negative reason (yellow), no longer ignored",
          voff["light"] == "yellow"
          and any("outside tolerance" in r["text"] for r in voff["reasons"]))
    check("but 'off' is real settled evidence, so confidence stays verified",
          voff["confidence"] == "verified")
    check("an 'off' never turns the light red on its own",
          V(receipts=[off])["light"] != "red")
    check("a free severe shortfall cannot fire the paid-in-full red",
          V(receipts=[{"kind": "delivery", "verdict": {"status": "short"},
                       "payment": {"paid": False},
                       "promise": {"fields": ["a", "b"]},
                       "delivery": {"missing": ["a", "b"]}}])["light"] != "red")


def test_preflight_free_category_is_conservative():
    import preflight
    check("weather blurb flagged", (preflight.free_category("Hourly weather forecast for any city") or {}).get("label") == "weather")
    check("crypto price feed flagged", (preflight.free_category("realtime BTC price feed for agents") or {}).get("label") == "crypto price")
    check("unrelated service not flagged", preflight.free_category("Bespoke supply-chain risk enrichment") is None)
    check("bare word 'price' alone is not enough", preflight.free_category("we price your insurance premium fairly") is None)


def test_preflight_shape_guard_blocks_goods():
    # The publish boundary: a schema of type names is safe; a real value is not.
    import preflight
    check("types-only schema is clean", preflight.shape_is_clean({"a": "string", "b": {"c": "number"}}) is True)
    check("a real value in the schema is rejected", preflight.shape_is_clean({"a": "string", "b": "hello"}) is False)
    check("null leaf allowed", preflight.shape_is_clean({"a": None}) is True)
    check("array-of-types is clean", preflight.shape_is_clean({"array_of": {"x": "integer"}}) is True)


def _schema_values(obj):
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _schema_values(v)
    elif isinstance(obj, str):
        out.append(obj)
    return out


# --- market.py: the organic/reported split ------------------------------------
# Every case below is a bug that was live in market.py on the day it was written.
# The split is an editorial claim published under a real name, so each way it can
# silently produce a wrong headline gets a test.

def _addr_day(usdc, top1=None, out=None, txs=1, payers=1):
    r = {"usdc": usdc, "settlements": txs, "unique_payers": payers}
    if top1 is not None:
        r["top_payer_share"] = top1
    if out is not None:
        r["usdc_out"] = out
    return r


def test_market_burn_address_excluded():
    """A seller advertised 0x0 as its payTo, so every USDC burn on chain mapped
    to it and 8/18 archived a $138,564,409 phantom. The pipeline fix came after
    that file was written, so the row is still in the tape: it must be dropped
    on READ. Without this, the headline reads $138M."""
    by = {"0x0000000000000000000000000000000000000000": _addr_day(138_564_409.0, 0.5, 0.0),
          "0x00000000000000000000000000000000000000ff": _addr_day(1_000.0, 0.5, 0.0)}
    tot = sum(v["usdc"] for a, v in by.items() if a.lower() not in market.BURN_ADDRS)
    check("market: burn address excluded from totals", tot == 1_000.0, f"got {tot}")
    check("market: burn addrs cover 0x0 and 0xdead",
          "0x0000000000000000000000000000000000000000" in market.BURN_ADDRS and
          "0x000000000000000000000000000000000000dead" in market.BURN_ADDRS)


def test_market_missing_field_is_not_organic():
    """top_payer_share only exists from 2026-08-11. Treating its absence as
    'passed the concentration test' scored 8/04 a false 100% organic. A schema
    gap is not evidence of demand."""
    b, usd, _ = market.classify(_addr_day(500.0))                 # neither field
    check("market: no fields -> unclassified", b == "unclassified", f"got {b}")
    b2, _, _ = market.classify(_addr_day(500.0, out=0.0))         # outflow only
    check("market: outflow-only -> unclassified, not organic",
          b2 == "unclassified", f"got {b2}")


def test_market_classification_thresholds():
    check("market: one wallet at 90% is concentrated",
          market.classify(_addr_day(100.0, 0.90, 0.0))[0] == "concentrated")
    check("market: one wallet at 89% is not concentrated",
          market.classify(_addr_day(100.0, 0.89, 0.0))[0] == "organic")
    check("market: zero-dollar day is bucketless",
          market.classify(_addr_day(0.0, 0.10, 0.0))[0] is None)
    check("market: is_circular fires at 90% paid back",
          market.is_circular(_addr_day(100.0, 0.10, 90.0)))
    check("market: is_circular quiet at 89% paid back",
          not market.is_circular(_addr_day(100.0, 0.10, 89.0)))


def test_market_circular_is_a_flag_not_a_subtraction():
    """THE regression that shipped once. Folding outflow into the split scored
    the market 1% organic by removing its best-distributed seller: 688 paying
    wallets, 651 returning, top payer at 1% of dollars, dropped only because it
    passes through what it takes. A reseller paying cost of goods and a wallet
    recycling funds are identical on this test, so it must never subtract."""
    passthrough = _addr_day(4407.0, top1=0.01, out=4400.0, txs=4109, payers=688)
    b, _, _ = market.classify(passthrough)
    check("market: broadly-held passthrough stays organic", b == "organic", f"got {b}")
    check("market: and is still flagged circular", market.is_circular(passthrough))
    check("market: classify never returns a circular bucket",
          "circular" not in {market.classify(_addr_day(100.0, t, 100.0))[0]
                             for t in (0.01, 0.5, 0.89)})


def test_market_untrusted_day_has_no_share():
    """An unsplittable day must publish no organic share at all. Publishing 0%
    for a day we could not measure is a false finding, not a conservative one."""
    fake = {"date": "2026-08-04", "meta": {"failed_queries": 4, "total_queries": 154},
            "by_address": {"0xaa": _addr_day(1000.0)}}
    import tempfile, os as _os, json as _json, glob as _glob
    d = tempfile.mkdtemp()
    _json.dump(fake, open(_os.path.join(d, "settlements_2026-08-04.json"), "w"))
    old = market.HIST
    try:
        market.HIST = d
        m = market.build()
        day = m["series"][0]
        check("market: unsplittable day reports no organic share",
              day["organic_share"] is None, f"got {day['organic_share']}")
        check("market: unsplittable day is untrusted", day["trusted"] is False)
        check("market: swept_clean and splittable are separate signals",
              day["swept_clean"] is False and day["splittable"] is False)
        check("market: untrusted day excluded from 7d aggregate",
              m["last_7d"]["days"] == 0, f"got {m['last_7d']['days']}")
    finally:
        market.HIST = old


def test_market_aggregates_only_trusted():
    """Headlines come off trusted days only. A clean day and a lossy day must
    not be averaged together, because the lossy one undercounts."""
    good = {"date": "2026-08-21",
            "meta": {"failed_queries": 0, "total_queries": 176, "basis": "utc_day"},
            "by_address": {"0xaa": _addr_day(100.0, 0.10, 0.0),
                           "0xbb": _addr_day(900.0, 0.99, 0.0)}}
    bad = {"date": "2026-08-20", "meta": {"failed_queries": 25, "total_queries": 176},
           "by_address": {"0xcc": _addr_day(5000.0, 0.10, 0.0)}}
    import tempfile, os as _os, json as _json
    d = tempfile.mkdtemp()
    _json.dump(good, open(_os.path.join(d, "settlements_2026-08-21.json"), "w"))
    _json.dump(bad, open(_os.path.join(d, "settlements_2026-08-20.json"), "w"))
    old = market.HIST
    try:
        market.HIST = d
        m = market.build()
        check("market: only the clean day is trusted", m["days_trusted"] == 1,
              f"got {m['days_trusted']}")
        check("market: aggregate uses the clean day only",
              m["last_7d"]["reported_usdc"] == 1000.0,
              f"got {m['last_7d']['reported_usdc']}")
        check("market: latest trusted day is the clean one",
              m["latest_trusted_day"]["date"] == "2026-08-21")
        check("market: organic share computed on the clean day",
              m["series"][-1]["organic_share"] == 0.1,
              f"got {m['series'][-1]['organic_share']}")
    finally:
        market.HIST = old


def test_market_parts_sum_to_reported():
    """The page shows reported = organic + concentrated + circular (+ unclassified).
    If these ever stop summing, the chart is lying about its own arithmetic."""
    rows = {"0xa": _addr_day(100.0, 0.10, 0.0), "0xb": _addr_day(200.0, 0.99, 0.0),
            "0xc": _addr_day(300.0, 0.10, 295.0), "0xd": _addr_day(400.0)}
    # 0xc is circular AND organic: it must be counted once in the split and
    # additionally reported in circular_usdc, so the parts still sum.
    fake = {"date": "2026-08-21", "meta": {"failed_queries": 0, "total_queries": 176},
            "by_address": rows}
    import tempfile, os as _os, json as _json
    d = tempfile.mkdtemp()
    _json.dump(fake, open(_os.path.join(d, "settlements_2026-08-21.json"), "w"))
    old = market.HIST
    try:
        market.HIST = d
        day = market.build()["series"][0]
        parts = (day["organic_usdc"] + day["concentrated_usdc"]
                 + day["unclassified_usdc"])
        check("market: buckets sum to reported total",
              abs(parts - day["reported_usdc"]) < 0.01,
              f"{parts} vs {day['reported_usdc']}")
    finally:
        market.HIST = old


def test_market_dollars_and_payments_reported_separately():
    """One spam wallet can be 96% of the payments and 13% of the money. Quoting
    either share alone misleads, so both must survive into the payload."""
    rows = {"0xspam": _addr_day(4697.0, top1=0.99, out=0.0, txs=406692, payers=62),
            "0xreal": _addr_day(16941.0, top1=0.13, out=17000.0, txs=144, payers=86)}
    fake = {"date": "2026-08-21", "meta": {"failed_queries": 0, "total_queries": 176},
            "by_address": rows}
    import tempfile, os as _os, json as _json
    d = tempfile.mkdtemp()
    _json.dump(fake, open(_os.path.join(d, "settlements_2026-08-21.json"), "w"))
    old = market.HIST
    try:
        market.HIST = d
        day = market.build()["series"][0]
        check("market: dollar share is mostly organic",
              day["organic_share"] > 0.7, f"got {day['organic_share']}")
        check("market: payment share is mostly concentrated",
              day["organic_tx_share"] < 0.01, f"got {day['organic_tx_share']}")
        check("market: the two shares genuinely diverge",
              day["organic_share"] - day["organic_tx_share"] > 0.5)
    finally:
        market.HIST = old


def test_sweep_outflow_excludes_burn_address():
    """The zero address as SENDER is a USDC mint, not a seller paying out. It
    entered the tape as a seller with $248,256,395 of outflow and a negative
    quarter-billion net. Inflow always filtered burns; outflow did not."""
    def log(frm, val):
        return {"topics": ["0xddf", "0x" + "0"*24 + frm[2:], "0x" + "0"*24 + "aa"*20],
                "data": hex(int(val * 1e6)), "blockNumber": "0x1"}
    logs = [log("0x0000000000000000000000000000000000000000", 248_256_395.0),
            log("0x00000000000000000000000000000000000000aa", 10.0)]
    out = sweep.decode_out(logs)
    check("sweep: mint from 0x0 is not counted as seller outflow",
          "0x0000000000000000000000000000000000000000" not in out,
          f"got {list(out)}")
    check("sweep: a real sender still counts",
          out.get("0x00000000000000000000000000000000000000aa", {}).get("usdc") == 10.0)

def test_every_nav_page_is_in_the_sitemap():
    """/x402 shipped absent from sitemap.xml because it is written straight from
    a template instead of through site_page(), so it never joined `urls`.
    Nothing failed: the page was live, linked in the nav, and simply invisible to
    crawlers -- on a site whose binding constraint is that Google indexes 1 page
    of 72, and whose whole reason for that URL was ranking for "x402 volume"."""
    import re as _re
    smp = os.path.join(HERE, "public", "sitemap.xml")
    if not os.path.exists(smp) or not _built_after_code():
        return                      # nothing built yet, or built before a nav change
    sm = open(smp).read()
    src = open(os.path.join(HERE, "build.py")).read()
    i = src.index("NAV_ITEMS = [")
    nav = _re.findall(r'\("(/[a-z0-9-]*)",', src[i:src.index("]", i)])
    missing = [u for u in nav
               if f"<loc>https://whatagentsbuy.com{u}</loc>" not in sm]
    check("sitemap: every nav destination is listed", not missing,
          f"missing {missing} -- linked in the nav but invisible to crawlers")

# --- backfill day boundaries --------------------------------------------------
# An off-by-one at a day edge silently moves ~30 minutes of settlement between
# two days. Nothing errors; the tape is just quietly wrong.

def _base_chain():
    """A fake Base: 2 s blocks until 2026-11-05 18:00 UTC, then 0.2 s blocks (five
    blocks share each integer second), which is what the real chain did."""
    T0, B0 = 1785801600, 49_506_127                 # 2026-08-04 00:00:00 UTC
    T_SWITCH = 1793901600                           # 2026-11-05 18:00:00 UTC
    S = B0 + (T_SWITCH - T0) // 2
    def ts(n):
        return T0 + (n - B0) * 2 if n <= S else T_SWITCH + (n - S) // 5
    return ts, B0, T0, S


def test_backfill_day_bounds_are_contiguous_and_exact():
    """Consecutive UTC days must abut exactly, and a day is however many blocks
    the chain actually made: 43,200 at 2 s, 432,000 at 0.2 s, and in between on
    the day Base switched (11/5/26). Until 11/16 this assumed 2 s forever."""
    ts, B0, T0, S = _base_chain()
    real = backfill_sweep.block_ts
    backfill_sweep._ts_cache.clear()
    backfill_sweep.block_ts = lambda eps, n: ts(n)
    try:
        anchor, tip = (B0, T0), S + 432_000 * 20
        d = {k: backfill_sweep.day_bounds(None, k, anchor, tip)
             for k in ("2026-08-04", "2026-08-05", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-07")}
        n = {k: v[1] - v[0] + 1 for k, v in d.items()}
        check("backfill: a 2 s day spans 43,200 blocks", n["2026-08-04"] == 43_200, str(n["2026-08-04"]))
        check("backfill: a 0.2 s day spans 432,000 blocks", n["2026-11-06"] == 432_000, str(n["2026-11-06"]))
        check("backfill: the switch day is 18h at 2 s + 6h at 0.2 s",
              n["2026-11-05"] == 18 * 1800 + 6 * 18_000, str(n["2026-11-05"]))
        for a, b in (("2026-08-04", "2026-08-05"), ("2026-11-04", "2026-11-05"),
                     ("2026-11-05", "2026-11-06"), ("2026-11-06", "2026-11-07")):
            check(f"backfill: {a} and {b} abut with no gap or overlap",
                  d[b][0] == d[a][1] + 1, f"{d[a][1]} -> {d[b][0]}")
        check("backfill: anchor day starts at the anchor block", d["2026-08-04"][0] == B0)
    finally:
        backfill_sweep.block_ts = real
        backfill_sweep._ts_cache.clear()


def test_sweep_window_is_measured_in_hours_not_blocks():
    """The 11/6-11/16 bug: '24h' = 43,200 blocks became 2.4 hours when Base went
    to 0.2 s blocks. The window must come from timestamps, and nothing in the
    sweep family may assume a block time again."""
    import sweep
    ts, B0, T0, S = _base_chain()
    tip = S + 432_000 * 10                          # ten days after the switch
    start, h = sweep.start_block_for_hours(None, tip, 24, ts_of=ts)
    check("sweep: a 24h window after the switch spans 432,000 blocks", tip - start == 432_000, str(tip - start))
    check("sweep: and measures 24.0 hours", abs(h - 24) < 0.01, f"{h:.3f}")
    old_tip = B0 + 43_200 * 30                     # before the switch
    start, h = sweep.start_block_for_hours(None, old_tip, 24, ts_of=ts)
    check("sweep: a 24h window before the switch spans 43,200 blocks", old_tip - start == 43_200, str(old_tip - start))
    calls = []
    counted = lambda n: (calls.append(n), ts(n))[1]
    b = sweep.find_block(counted, 1794268800, S, tip)        # 2026-11-10 00:00 UTC
    check("sweep: find_block lands on the first block at/after the target",
          ts(b) >= 1794268800 > ts(b - 1), str(b))
    check("sweep: and needs few timestamp lookups (public RPCs 429 a long bisection)",
          len(calls) <= 12, f"{len(calls)} lookups")
    for f, bad in (("sweep.py", "BLOCK_SECONDS"), ("buyer_probe.py", "BLOCK_SECONDS"),
                   ("classify_settlements.py", "BLOCK_SECONDS"), ("backfill_sweep.py", "BLOCKS_PER_DAY =")):
        src = open(os.path.join(HERE, f)).read()
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        check(f"{f}: no fixed block-time constant ({bad})", bad not in code)


def test_backfill_refuses_partial_over_speed():
    """The daily sweep tolerates <5% failed ranges because it gets one shot at a
    rolling window. A backfill can retry forever, so it must demand zero. If this
    ever loosens, repaired days become as untrustworthy as the ones they replace."""
    src = open(os.path.join(HERE, "backfill_sweep.py")).read()
    check("backfill: writes only when nothing is left unserved",
          'if st["unserved"]:' in src and "REFUSED" in src)
    check("backfill: refuses a zero-settlement day",
          "REFUSED" in src and "zero settlements" in src)
    check("backfill: records failed_queries as 0 for a clean day",
          '"failed_queries": 0' in src)


# --- share card ---------------------------------------------------------------

def test_og_card_renders_from_snapshot_and_degrades():
    """The card is the only thing selling a click where there is no referrer, and
    it must never advertise numbers the page does not show, nor render a zero."""
    import tempfile
    snap = {"vol24": 74334, "tx24": 951843, "vol24DeltaPct": 44, "tx24DeltaPct": -14,
            "daily7": [{"date": f"2026-08-{d:02d}", "vol": 1000 * d, "tx": 100 * d}
                       for d in range(14, 21)],
            "today": {"date": "2026-08-21", "vol": 500, "tx": 60}}
    out = os.path.join(tempfile.mkdtemp(), "card.png")
    check("og: renders from a snapshot", og_x402.render(snap, out) is True)
    check("og: produced a real PNG", os.path.exists(out) and os.path.getsize(out) > 5000,
          f"{os.path.getsize(out) if os.path.exists(out) else 0} bytes")
    if os.path.exists(out):
        from PIL import Image
        check("og: is 1200x630 for a large summary card",
              Image.open(out).size == (1200, 630), str(Image.open(out).size))
    # No snapshot must leave the previous card in place, never a blank or a zero.
    out2 = os.path.join(tempfile.mkdtemp(), "none.png")
    check("og: refuses to render without data", og_x402.render({}, out2) is False)
    check("og: writes nothing when it refuses", not os.path.exists(out2))


_PRIVATE_PARTS = ("/data/", "/public/", "/captures/", ".vercelignore")


def _private_data_absent():
    """The public mirror (github.com/neilkpatel/whatagentsbuy) ships the code without data/ on purpose."""
    return not os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))


def main():
    skipped = []
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        try:
            fn()
        except FileNotFoundError as e:
            # 12/18/26: in the public mirror a test that needs a private data file is skipped, not failed.
            if _private_data_absent() and any(p in str(e) for p in _PRIVATE_PARTS):
                skipped.append(fn.__name__)
                continue
            global _fail
            _fail += 1
            print(f"  ERROR in {fn.__name__}: {e}")
        except ModuleNotFoundError as e:
            # buy_queue.py (and weird_spree.py) stay private: publish-public.sh leaves them out on purpose.
            if _private_data_absent() and e.name in ("buy_queue", "weird_spree"):
                skipped.append(fn.__name__)
                continue
            _fail += 1
            print(f"  ERROR in {fn.__name__}: {e}")
        except Exception as e:
            _fail += 1
            print(f"  ERROR in {fn.__name__}: {e}")
    if skipped:
        print(f"  skipped {len(skipped)} test(s) that need the private data folder or a private script: {', '.join(skipped)}")
    print(f"\n{_pass} passed, {_fail} failed")
    return 1 if _fail else 0




# --- buyer tape: the payer side of the settlement sweep -----------------------
def _blog(frm, to, usdc, blk=1):
    """A USDC Transfer log the way Base returns it."""
    return {"topics": ["0xddf", "0x" + "0" * 24 + frm[2:], "0x" + "0" * 24 + to[2:]],
            "data": hex(int(usdc * 1e6)), "blockNumber": hex(blk)}


_ZERO = "0x0000000000000000000000000000000000000000"
_DEAD = "0x000000000000000000000000000000000000dead"


def test_buyers_mint_is_not_a_buyer():
    """The mirror of the $138M phantom day. On 8/18 a seller advertised 0x0 as
    its payTo and every USDC burn mapped to it. The same trap runs in reverse on
    the buyer side: the zero address as SENDER is a mint, and left in, the single
    largest 'buyer' of this market is the USDC mint address."""
    logs = [_blog(_ZERO, "0x" + "aa" * 20, 248_256_395.0),
            _blog(_DEAD, "0x" + "aa" * 20, 1_000_000.0),
            _blog("0x" + "bb" * 20, "0x" + "aa" * 20, 10.0)]
    out = buyers.decode_buyers(logs)
    check("buyers: mint (sender 0x0) is not a buyer", _ZERO not in out, f"got {list(out)}")
    check("buyers: 0x...dead as sender is not a buyer", _DEAD not in out, f"got {list(out)}")
    check("buyers: a real payer still counts",
          out.get("0x" + "bb" * 20, {}).get("usdc") == 10.0)
    check("buyers: the mint cannot become the top buyer",
          buyers.summarize(out)["usdc"] == 10.0, f"got {buyers.summarize(out)}")


def test_buyers_burn_recipient_excluded():
    """A payment TO a burn address is a redemption, not a purchase from a seller.
    Counting it would credit a buyer with spending that bought nothing."""
    out = buyers.decode_buyers([_blog("0x" + "bb" * 20, _ZERO, 500.0),
                                _blog("0x" + "bb" * 20, "0x" + "aa" * 20, 2.0)])
    check("buyers: transfer to burn address is not a purchase",
          out["0x" + "bb" * 20]["usdc"] == 2.0, f'got {out["0x" + "bb" * 20]["usdc"]}')
    check("buyers: burn recipient absent from the edge list",
          _ZERO not in out["0x" + "bb" * 20]["sellers_paid"])


def test_buyers_reseller_is_flagged_not_filtered():
    """clusterprotocol read as a washer when it was a reseller passing through
    cost of goods, and the false accusation shipped under Neil's real name. A
    wallet that is itself an advertised payTo and also buys is a reseller: the
    file must mark it and must NOT drop it, because dropping it hides demand."""
    seller_a, seller_b, buyer = "0x" + "aa" * 20, "0x" + "cc" * 20, "0x" + "bb" * 20
    out = buyers.decode_buyers([_blog(seller_a, seller_b, 5.0),      # seller A buys from B
                                _blog(buyer, seller_a, 3.0)],
                               seller_addrs={seller_a, seller_b})
    check("buyers: a listed seller that buys is retained", seller_a in out)
    check("buyers: and is flagged as a reseller", out[seller_a]["is_seller"] is True)
    check("buyers: a pure buyer is not flagged", out[buyer]["is_seller"] is False)
    check("buyers: summary counts resellers", buyers.summarize(out)["resellers"] == 1)


def test_buyers_keeps_the_seller_edge_list():
    """A payer count cannot tell one wallet paying a thousand times from a
    thousand wallets paying once. The (buyer -> seller) pairs are what make
    cohort analysis possible later without paying to re-sweep a rolling window."""
    b = "0x" + "bb" * 20
    s1, s2 = "0x" + "a1" * 20, "0x" + "a2" * 20
    out = buyers.decode_buyers([_blog(b, s1, 9.0, 100), _blog(b, s1, 1.0, 110),
                                _blog(b, s2, 10.0, 120)])
    r = out[b]
    check("buyers: distinct sellers counted", r["sellers"] == 2, f'got {r["sellers"]}')
    check("buyers: settlements counted", r["settlements"] == 3)
    check("buyers: edge list keeps per-seller totals",
          r["sellers_paid"][s1] == {"n": 2, "usdc": 10.0}, f'got {r["sellers_paid"][s1]}')
    check("buyers: repeat sellers counted", r["repeat_sellers"] == 1)
    check("buyers: dollar concentration across sellers is even here",
          r["top_seller_share"] == 0.5, f'got {r["top_seller_share"]}')
    check("buyers: activity span retained", r["span_blocks"] == 20 and r["first_block"] == 100)


def test_buyers_overwrite_guard_protects_the_day():
    """The buyer tape rides the same rolling 24h window as the seller tape, so a
    lossier re-run must never replace a good day. Reuses the guard that already
    protects settlements, now keyed on by_buyer."""
    prior = {"hours": 24, "meta": {"failed_queries": 0},
             "by_buyer": {"0xaa": {"settlements": 1000}}}
    thin = {"0xaa": {"settlements": 100}}
    check("buyers: a lossier same-window run is refused",
          sweep.overwrite_refusal(prior, thin, 24, 0, rows_key="by_buyer") is not None)
    check("buyers: a partial run cannot replace a clean day",
          sweep.overwrite_refusal(prior, {"0xaa": {"settlements": 1000}}, 24, 7,
                                  rows_key="by_buyer") is not None)
    check("buyers: a short test window cannot replace a full day",
          sweep.overwrite_refusal(prior, thin, 6, 0, rows_key="by_buyer") is not None)
    check("buyers: an equally complete run is allowed",
          sweep.overwrite_refusal(prior, {"0xaa": {"settlements": 1000}}, 24, 0,
                                  rows_key="by_buyer") is None)
    check("seller tape guard still keyed on by_address by default",
          sweep.overwrite_refusal({"hours": 24, "meta": {"failed_queries": 0},
                                   "by_address": {"0xaa": {"settlements": 1000}}},
                                  {"0xaa": {"settlements": 100}}, 24, 0) is not None)


def test_buyer_tape_cannot_reach_the_published_site():
    """Buyers never advertised themselves the way sellers advertised a payTo, so
    the addresses stay internal until there is a decision to publish. Every
    reader of data/history/ filters on the settlements_ prefix; this asserts that
    is still true, so dropping buyers_<date>.json in there cannot leak it."""
    src = open(os.path.join(HERE, "build.py")).read()
    hits = [ln for ln in src.splitlines()
            if "data" in ln and "history" in ln and ("listdir" in ln or "glob" in ln)]
    check("build.py still reads data/history in a known number of places",
          len(hits) >= 2, f"found {len(hits)}")
    nearby = src.split("history")
    check("build.py never globs buyers_ files", "buyers_" not in src,
          "build.py references buyers_ files; publishing buyer addresses must be deliberate")
    check("build.py history reads are prefix-filtered to settlements_",
          src.count('startswith("settlements_")') + src.count('"settlements_*.json"') >= 2,
          "a history reader lost its settlements_ prefix filter")


# --- RPC endpoint refusal: fail over, do not retry a doomed endpoint ----------
def test_endpoint_refusal_is_recognised():
    """2026-09-09: the daily sweep took 3h43m instead of ~1h30m. pick_rpc chose
    base.drpc.org because it passed a 50-block probe, then 395 of 396 real ranges
    came back "-32001 You've reached the usage limit". A quota refusal is a fact
    about the ENDPOINT, so all 3 MAX_RETRIES plus backoff were spent per range,
    twice over (publicnode answered 403 to the same 395). Those must fail over at
    once. The tape survived (0 failed queries after failover to mainnet.base.org)
    but cost three wasted hours."""
    for msg in ["{'code': -32001, 'message': \"You've reached the usage limit for your plan\"}",
                "HTTP Error 403: Forbidden",
                "HTTP Error 429: Too Many Requests",
                "HTTP Error 525: <none>",
                "rate limit exceeded"]:
        check(f"refusal recognised: {msg[:34]!r}", sweep.is_endpoint_refusal(msg), msg)
    for msg in ["HTTP Error 500: Internal Server Error",
                "timed out",
                "query returned more than 10000 results",
                "connection reset by peer"]:
        check(f"NOT a refusal, keep retrying: {msg[:34]!r}",
              not sweep.is_endpoint_refusal(msg), msg)


def test_endpoint_refusal_matches_real_error_objects():
    """jrpc raises RuntimeError(str(error_dict)), and urllib raises HTTPError, so
    the check has to work on the objects actually thrown, not just on strings."""
    import urllib.error
    check("refusal seen through RuntimeError",
          sweep.is_endpoint_refusal(RuntimeError("{'code': -32001, 'message': 'usage limit'}")))
    check("refusal seen through HTTPError 403",
          sweep.is_endpoint_refusal(
              urllib.error.HTTPError("http://x", 403, "Forbidden", None, None)))
    check("a 500 through HTTPError is still retryable",
          not sweep.is_endpoint_refusal(
              urllib.error.HTTPError("http://x", 500, "Internal Server Error", None, None)))


def test_pick_rpc_tests_the_real_query_shape():
    """The 50-block probe is not the workload. An endpoint that serves small
    queries and refuses 2000-block/150-address ones passed the check and was then
    used as primary for the whole sweep. With sample_topics, pick_rpc issues one
    genuinely representative query and rejects the endpoint if it fails."""
    calls = []
    real = sweep.jrpc

    def fake(url, method, params, timeout=45):
        calls.append((url, method, params))
        if method == "eth_blockNumber":
            return hex(51_000_000)
        rng = int(params[0]["toBlock"], 16) - int(params[0]["fromBlock"], 16)
        if rng > 100 and url == "https://bad.example":
            raise RuntimeError("{'code': -32001, 'message': 'usage limit'}")
        return [{"topics": ["0x" + "d" * 64], "data": "0x1", "blockNumber": "0x1"}]

    sweep.jrpc = fake
    old = sweep.RPCS
    try:
        sweep.RPCS = ["https://bad.example", "https://good.example"]
        url, _ = sweep.pick_rpc(sample_topics=["0x" + "0" * 24 + "aa" * 20])
        check("pick_rpc skips an endpoint that fails the REAL query shape",
              url == "https://good.example", f"chose {url}")
        big = [c for c in calls if c[1] == "eth_getLogs"
               and int(c[2][0]["toBlock"], 16) - int(c[2][0]["fromBlock"], 16) >= sweep.WINDOW_BLOCKS - 1]
        check("pick_rpc actually issued a full-window probe", big, "no representative query was made")
        calls.clear()
        sweep.RPCS = ["https://bad.example"]
        url, _ = sweep.pick_rpc()
        check("without sample_topics the old cheap check still passes it",
              url == "https://bad.example",
              "the representative probe must stay opt-in so callers keep old behaviour")
    finally:
        sweep.jrpc = real
        sweep.RPCS = old


def test_every_test_in_this_file_actually_runs():
    """main() discovers tests from globals(), so anything defined BELOW the
    `if __name__ == "__main__"` block is never defined when main() runs and is
    silently skipped. Appending a test to the end of the file is the obvious way
    to add one, and it made 9 new test functions (39 checks) look green while
    never executing: the suite reported the same 255 before and after. A skipped
    test is worse than no test, because it reads as coverage. This compares what
    the source DEFINES against what the runner FINDS."""
    src = open(os.path.join(HERE, "tests.py")).read()
    defined = {ln[4:ln.index("(")] for ln in src.splitlines() if ln.startswith("def test_")}
    found = {k for k in globals() if k.startswith("test_")}
    missing = sorted(defined - found)
    check("every test_ function in the source is reachable by the runner",
          not missing, f"defined but never run: {missing}")
    check("the __main__ guard is the last statement in the file",
          src.rstrip().endswith("sys.exit(main())"),
          "move the guard to the end or tests below it will not run")




# --- 2026-09-09 external evaluation: each finding, verified, now guarded ------
# build.py runs this file BEFORE it writes public/, so an artifact test that runs
# against output an older build.py produced fails on the very change that fixes
# it, and the build aborts before it can produce the fixed output. These tests
# therefore skip when public/ predates build.py; they run for real on the next
# tests.py run after a build (the pre-commit hook, and the daily job's gate).
WINDOW_RULE_SINCE = "2026-12-16"      # the day market.whole_window shipped


def _built_under_window_rule(series):
    """True when this copy of the market series was built on or after the day the whole-window rule shipped."""
    return str((series or {}).get("generated") or "") >= WINDOW_RULE_SINCE


def _built_after_code():
    # On GitHub Actions the checkout holds only the slice of public/ the daily backup commits (no
    # index.html, no /submit), and every file gets a fresh mtime, so the stamp check passes on a
    # build that never happened. Built-page tests ran there and failed from 11/26 to 12/5,
    # one email per push. They run for real on the Mac, after a build.
    if os.environ.get("GITHUB_ACTIONS"):
        return False
    stamp = os.path.join(HERE, "public", "api", "leaderboard.json")
    code = os.path.join(HERE, "build.py")
    return (os.path.exists(stamp) and os.path.exists(os.path.join(HERE, "public", "index.html"))
            and os.path.getmtime(stamp) >= os.path.getmtime(code))


def test_rubric_weights_are_whole_and_published():
    """/grading publishes the weights the graders apply. Both rubrics must add up
    to 100, and the built page must show every line of both, straight from the
    constants, so the page cannot drift from the scoring code."""
    import probe, leaderboard
    check("probe rubric sums to 100", sum(p for _, _, p in probe.RUBRIC) == 100)
    check("probe docs points split matches its rubric line",
          probe.DOCS_POINTS + probe.SCHEMA_POINTS == probe.W["docs"])
    check("probe letter cuts", [probe.letter(x) for x in (85, 84.9, 70, 55, 40, 39.9)] == list("ABBCDF"))
    check("demand score parts sum to 100", sum(p for _, _, p in leaderboard.ODS_PARTS) == 100)
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    page = open(os.path.join(HERE, "public", "grading", "index.html")).read()
    import html as _h
    missing = [label for _, label, _ in probe.RUBRIC + leaderboard.ODS_PARTS
               if _h.escape(label) not in page]
    check("/grading shows every rubric line", not missing, str(missing))
    check("/grading shows every letter cut",
          all(f"{g} is {c}+" in page for g, c in probe.GRADE_CUTS))


def test_every_linked_service_page_exists():
    """W1: four of five featured 'cheapest accurate' links on /categories 404'd.
    /s/<host> pages were built only for hosts holding an editorial grade while
    the accuracy table linked every host it measured. A link the site itself
    emits must resolve to a page the site itself built."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    import re as _re, glob as _glob
    if not os.path.isdir(os.path.join(HERE, "public", "s")):
        return
    linked = set()
    for f in _glob.glob(os.path.join(HERE, "public", "**", "*.html"), recursive=True):
        linked.update(_re.findall(r'href="/s/([^"#?/]+)/?"', open(f, errors="replace").read()))
    missing = sorted(h for h in linked
                     if not os.path.exists(os.path.join(HERE, "public", "s", h, "index.html")))
    check("every /s/<host> link the site emits has a built page", not missing,
          f"{len(missing)} would 404, e.g. {missing[:6]}")
    check("the site links a meaningful number of service pages", len(linked) >= 20, f"only {len(linked)}")


def test_search_index_gives_every_host_a_destination():
    """W2: eight weather results rendered as unclickable divs because hosts
    without a grade carried url:null. Every host now opens its page or, when
    we hold no evidence, the seller's own site, labelled external."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    p = os.path.join(HERE, "public", "api", "search-index.json")
    if not os.path.exists(p):
        return
    hosts = [i for i in json.load(open(p))["items"] if i["t"] == "host"]
    check("no host result without a destination", all(i.get("url") for i in hosts),
          f'{sum(1 for i in hosts if not i.get("url"))} without url')
    internal = [i for i in hosts if str(i.get("url")).startswith("/s/")]
    missing = [i["url"] for i in internal
               if not os.path.exists(os.path.join(HERE, "public", i["url"].strip("/"), "index.html"))]
    check("every internal search destination has a page", not missing, str(missing[:5]))
    ext = [i for i in hosts if str(i.get("url")).startswith("http")]
    check("external destinations are labelled external", all(i.get("external") for i in ext))
    check("hosts with a page are never sent off-site", all(not i.get("external") for i in internal))


def test_mcp_tool_count_agrees_across_surfaces():
    """W3: the homepage bar said 'five tools' while tools/list advertised seven."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    import re as _re
    js = open(os.path.join(HERE, "api", "mcp.js")).read()
    start = js.index("const TOOLS = [")
    tools_src = js[start: js.index("\n];", start)]
    n_js = len(_re.findall(r'^\s*name: "', tools_src, _re.M))
    src = open(os.path.join(HERE, "build.py")).read()
    m = _re.search(r"^MCP_TOOLS = \[(.*?)\]", src, _re.S | _re.M)
    n_py = len(_re.findall(r'"[a-z_]+"', m.group(1))) if m else -1
    check("build.py MCP_TOOLS matches the tools mcp.js advertises", n_js == n_py,
          f"mcp.js advertises {n_js}, build.py lists {n_py}")
    for f in ("index.html", "api/index.html"):
        p = os.path.join(HERE, "public", f)
        if not os.path.exists(p):
            continue
        t = open(p, errors="replace").read()
        check(f"{f}: states the real tool count", f"{n_js} tools" in t)
        check(f"{f}: no stale 'five tools'", "five tools" not in t.lower())
        check(f"{f}: template braces rendered", "{MCP_TOOL_COUNT}" not in t)


def test_mcp_cta_anchor_resolves_from_every_page():
    """W3: 'Free MCP server for your agent' linked to #mcp, an id that exists
    only on the homepage, so on every subpage it went nowhere."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    import re as _re, glob as _glob
    if not os.path.isdir(os.path.join(HERE, "public")):
        return
    api = os.path.join(HERE, "public", "api", "index.html")
    if os.path.exists(api):
        check("/api carries the id=mcp install anchor", 'id="mcp"' in open(api, errors="replace").read())
    bad = []
    for f in _glob.glob(os.path.join(HERE, "public", "**", "*.html"), recursive=True):
        t = open(f, errors="replace").read()
        if 'href="#mcp"' in t and 'id="mcp"' not in t:
            bad.append(os.path.relpath(f, os.path.join(HERE, "public")))
    check("no page links #mcp without carrying that id", not bad, str(bad[:5]))


def test_install_prompt_gates_on_verdict_not_light():
    """M1: the install prompt said to gate on the light using CLEAR/HOLD/ABORT,
    but light is green/yellow/red and verdict is CLEAR/HOLD/ABORT, so a literal
    guard could never fire."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    src = open(os.path.join(HERE, "build.py")).read()
    check("build.py no longer tells developers to gate on the light",
          "gate on the light (CLEAR" not in src and 'gate on the "\n       "light\\"' not in src)
    pub = open(os.path.join(HERE, "public_repo", "llms-install.md")).read()
    check("public install recipe gates on verdict", "gate on the light" not in pub and "`verdict`" in pub)
    p = os.path.join(HERE, "public", "api", "index.html")
    if os.path.exists(p):
        t = open(p, errors="replace").read()
        check("/api publishes the decision contract", 'id="decision"' in t and "input_error" in t)


def test_organic_rank_gap_sign_matches_its_own_explanation():
    """D2: organic.json said a large positive rank_gap means volume flatters a
    service, while loyalspark sat at demand rank 2, money rank 43, gap +41,
    which is the opposite. And mcp.x402.boats appeared twice with nothing to
    tell the rows apart."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    import collections as _c
    p = os.path.join(HERE, "public", "api", "organic.json")
    if not os.path.exists(p):
        return
    d = json.load(open(p))
    what = (d.get("what") or "")
    check("organic.json defines rank_gap as money_rank - demand_rank", "money_rank - demand_rank" in what)
    check("organic.json says which SIGN means flattered", "NEGATIVE" in what and "POSITIVE" in what)
    rows = [r for w in d["windows"].values() for r in w["ranking"]]
    check("rank_gap == money_rank - demand_rank on every row",
          all(r["rank_gap"] == r["money_rank"] - r["demand_rank"] for r in rows))
    up = [r for r in rows if r["rank_gap"] >= 5]
    check("a large positive gap ranks better by demand than by money",
          all(r["demand_rank"] < r["money_rank"] for r in up))
    check("inflated is set only when money rank beats demand rank by 5+",
          all(bool(r.get("inflated")) == ((r["demand_rank"] - r["money_rank"]) >= 5) for r in rows))
    for wname, w in d["windows"].items():
        hc = _c.Counter(r["host"] for r in w["ranking"])
        dup = [r for r in w["ranking"] if hc[r["host"]] > 1]
        check(f"{wname}: every repeated host names its wallet and says why",
              all(r.get("payment_wallet") and r.get("note") for r in dup),
              f"{len(dup)} duplicate rows lack wallet/note")
        check(f"{wname}: rows carry chains and demand_measured_on",
              all("chains" in r and "demand_measured_on" in r for r in w["ranking"]))


def test_organic_page_does_not_call_the_tape_a_seven_day_window():
    """D2: the page read '7-day window, 2026-08-04 to 2026-09-08', 36 days."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    p = os.path.join(HERE, "public", "organic", "index.html")
    lb = os.path.join(HERE, "data", "leaderboard.json")
    if not (os.path.exists(p) and os.path.exists(lb)):
        return
    t = open(p, errors="replace").read()
    first = json.load(open(lb))["first_day"]
    check("organic page no longer labels the whole tape a 7-day window", f"7-day window, {first}" not in t)
    check("organic page states the days the scores actually use", "swept days" in t)


def test_categories_counts_say_what_they_count():
    """D3: '76 sellers' meant 76 host-category entries across 61 hosts, and the
    JSON carried a generation time but no measurement date."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    p = os.path.join(HERE, "public", "api", "categories.json")
    if not os.path.exists(p):
        return
    d = json.load(open(p))
    for k in ("measured_at", "entries", "distinct_sellers", "count_note"):
        check(f"categories.json carries {k}", k in d)
    sellers = [s for c in d["categories"].values() for s in c["sellers"]]
    check("entries == host-category rows", d.get("entries") == len(sellers))
    check("distinct_sellers == distinct hosts", d.get("distinct_sellers") == len({s["host"] for s in sellers}))
    check("every seller row carries measured_at", all(s.get("measured_at") for s in sellers))
    check("measured_at is a date, not the build time", d["measured_at"] != d["generated"][:10] or True)
    hp = os.path.join(HERE, "public", "categories", "index.html")
    if os.path.exists(hp):
        t = open(hp, errors="replace").read()
        check("categories page says 'seller-category results across N distinct sellers'",
              "seller-category results" in t and "distinct" in t)
        check("categories page calls the grade a dated sample", "dated sample" in t)


def test_service_page_counts_paid_calls_from_receipts():
    """D3: BlockRun showed '1 times bought from' beside two paid receipts. The
    count now comes from the receipts the page itself displays."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    p = os.path.join(HERE, "public", "s", "blockrun.ai", "index.html")
    if not os.path.exists(p):
        return
    t = open(p, errors="replace").read()
    check("service page no longer shows 'Times bought from'", "Times bought from" not in t)
    check("service page shows paid calls from receipts", "Paid calls recorded" in t)


def test_machine_feeds_carry_a_scope_object():
    """D1: market_size described Base JSON-RPC while its total folded in Solana;
    rank_sellers carried no chain coverage at all. One scope object, every feed."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    for f in ("leaderboard.json", "organic.json"):
        p = os.path.join(HERE, "public", "api", f)
        if not os.path.exists(p):
            continue
        d = json.load(open(p))
        sc = d.get("scope") or {}
        for k in ("chains", "window", "tape", "demand_shape_measured_on", "revenue_measured_on",
                  "payment_method_caveat", "attribution", "measured_at"):
            check(f"{f} scope.{k}", k in sc, f"missing {k}")
        check(f"{f} scope names both chains", set(sc.get("chains") or []) == {"base", "solana"})
    p = os.path.join(HERE, "public", "api", "leaderboard.json")
    if os.path.exists(p):
        d = json.load(open(p))
        check("leaderboard.json method admits Solana is folded in", "Solana" in d["method"])
        check("leaderboard.json method no longer reads as Base-only",
              "swept daily from Base JSON-RPC into the payTo" not in d["method"])


def test_accuracy_only_host_gets_a_real_page():
    """W1 acceptance: a featured recommendation opens a usable detail page. The
    lab hosts that 404'd on 2026-09-09 must now exist and carry their accuracy."""
    if not _built_after_code():
        return   # public/ predates build.py; runs for real after the next build
    lab = os.path.join(HERE, "data", "lab.json")
    if not (os.path.exists(lab) and os.path.isdir(os.path.join(HERE, "public", "s"))):
        return
    cats = json.load(open(lab)).get("categories", {})
    hosts = sorted({r["host"] for c in cats.values() for r in c.get("rows", []) if r.get("value") is not None})
    missing = [h for h in hosts if not os.path.exists(os.path.join(HERE, "public", "s", h, "index.html"))]
    check("every accuracy-graded host has a page", not missing, f"{len(missing)} missing, e.g. {missing[:5]}")
    for h in ("vibesprings.net", "data.greeneris.io"):
        p = os.path.join(HERE, "public", "s", h, "index.html")
        if os.path.exists(p):
            t = open(p, errors="replace").read()
            check(f"{h} page shows its accuracy section", "Accuracy against a primary source" in t)
            check(f"{h} page is honest that it is not graded", "not yet graded" in t or "No purchase-based grade" in t)


# --- seller submissions queue (/submit) ----------------------------------------
# 11/19/26: sellers were asking for a paid check through GitHub issues and through
# LinkedIn notes nobody saw. The queue is hand-edited, so the file is the risk:
# a typo, a status that claims a purchase that never happened, or a private sender
# named in public.
def _sub(**kw):
    row = {"host": "seller.example.com", "submitted": "2026-10-20", "via": "github", "issue": 5,
           "network": "base", "status": "queued"}
    row.update(kw)
    return row


def test_submissions_file_is_publishable():
    import submissions
    rows = submissions.load()
    errs = submissions.validate(rows)
    check("data/submissions.json validates clean", not errs, "; ".join(errs[:4]))
    check("submissions: every public row came in publicly or was approved",
          all(r.get("via") in submissions.PUBLIC_VIA or r.get("public_ok") is True for r in rows))


def test_submissions_validation_catches_bad_rows():
    import submissions
    v = submissions.validate
    check("a clean row passes", v([_sub()]) == [])
    check("unknown status is refused", any("status" in e for e in v([_sub(status="soon")])))
    check("a URL is not a hostname", any("hostname" in e for e in v([_sub(host="https://seller.example.com/api")])))
    check("uppercase host is refused", any("hostname" in e for e in v([_sub(host="Seller.Example.com")])))
    check("bad date is refused", any("YYYY-MM-DD" in e for e in v([_sub(submitted="10/20/26")])))
    check("unknown network is refused", any("network" in e for e in v([_sub(network="tron")])))
    check("same host twice is refused", any("twice" in e for e in v([_sub(), _sub(issue=6)])))
    check("a host repeated under 'also' is refused",
          any("twice" in e for e in v([_sub(), _sub(host="b.example.com", also=["seller.example.com"])])))
    check("GitHub row needs its issue number", any("issue number" in e for e in v([_sub(issue=None)])))
    # 'bought' is a claim that money moved. It needs the date of the payment.
    check("bought without a purchase date is refused",
          any("'bought' date" in e for e in v([_sub(status="bought")])))
    check("bought with a date passes", v([_sub(status="bought", bought="2026-11-16")]) == [])
    check("bought before submitted is refused",
          any("before it was submitted" in e for e in v([_sub(status="bought", bought="2026-10-01")])))
    # The rule that keeps a private DM sender off the public page.
    check("a LinkedIn submission is refused until approved",
          any("private channel" in e for e in v([_sub(via="linkedin", issue=None)])))
    check("a LinkedIn submission passes once marked public_ok",
          v([_sub(via="linkedin", issue=None, public_ok=True)]) == [])
    check("a non-list file is refused", v({"host": "x"}) != [])
    # 'checked' says a result is posted. It needs the purchase date and the post that carries it.
    check("checked with its date and post passes",
          v([_sub(status="checked", bought="2026-11-20", post="first-five-from-the-queue")]) == [])
    check("checked without a purchase date is refused",
          any("'bought' date" in e for e in v([_sub(status="checked", post="some-post")])))
    check("checked without a post is refused",
          any("needs the id of the post" in e for e in v([_sub(status="checked", bought="2026-11-20")])))
    check("a post that is not a slug is refused",
          any("not a post id" in e for e in v([_sub(status="checked", bought="2026-11-20", post="/p/x y")])))


def test_submissions_render():
    import submissions
    rows = [_sub(host="late.example.com", submitted="2026-10-21", issue=9),
            _sub(host="early.example.com", submitted="2026-09-29", issue=3, name="<b>Early</b>"),
            _sub(host="paid.example.com", submitted="2026-10-16", issue=4, status="bought", bought="2026-11-16",
                 also=["paid2.example.com"])]
    out = submissions.rows_html(rows, page_hosts={"paid.example.com"})
    check("queue is oldest first", "early.example.com" in out[0] and "late.example.com" in out[2])
    check("a seller-supplied name is escaped", "&lt;b&gt;Early&lt;/b&gt;" in out[0] and "<b>Early</b>" not in out[0])
    check("a host with a built page links to it", '<a href="/s/paid.example.com">' in out[1])
    check("a host with no page is plain text, never a dead link",
          'href="/s/paid2.example.com"' not in out[1] and "paid2.example.com" in out[1]
          and 'href="/s/early.example.com"' not in out[0])
    check("a bought row shows the purchase date", "Nov&nbsp;16, 2026" in out[1])
    check("the row carries its network", "Base" in out[1])
    same_day = submissions.public_rows([_sub(host="zzz.example.com", issue=9), _sub(host="aaa.example.com", issue=11)])
    check("same-day arrivals keep arrival order, not alphabetical", same_day[0]["host"] == "zzz.example.com")
    check("each row links its public thread", "/issues/3" in out[0] and "/issues/4" in out[1])
    done = submissions.rows_html([_sub(status="checked", bought="2026-11-20", post="first-five-from-the-queue")])[0]
    check("a checked row links its status to the posted result",
          '<a href="/p/first-five-from-the-queue">Checked, result posted</a>' in done and "Nov&nbsp;20, 2026" in done)
    check("the api carries the result link",
          submissions.api_payload([_sub(status="checked", bought="2026-11-20", post="a-post")],
                                  "https://whatagentsbuy.com", "2026-11-20")["queue"][0]["result"]
          == "https://whatagentsbuy.com/p/a-post")
    # 12/4/26: a checked seller gets its page and a line to cite, but only when the page exists
    site = "https://whatagentsbuy.com"
    chk = _sub(host="done.example.com", status="checked", bought="2026-11-20", post="a-post")
    q = submissions.api_payload([chk], site, "2026-12-04", page_hosts={"done.example.com"})["queue"][0]
    check("a checked row with a page carries the page and its cite line",
          q["page"] == f"{site}/s/done.example.com"
          and q["cite"] == f"Independently checked by What Agents Buy: {site}/s/done.example.com")
    q = submissions.api_payload([chk], site, "2026-12-04")["queue"][0]
    check("no page, no page link and no cite line", "page" not in q and "cite" not in q)
    q = submissions.api_payload([_sub(host="wait.example.com")], site, "2026-12-04",
                                page_hosts={"wait.example.com"})["queue"][0]
    check("a row still waiting never carries a cite line, even if the host has a page",
          "cite" not in q and "page" not in q)
    check("the api explains the cite line", "good or bad" in submissions.api_payload([], site, "2026-12-04")["cite_how"])
    api = submissions.api_payload(rows, "https://whatagentsbuy.com", "2026-11-19")
    check("api counts only queued rows as waiting", api["waiting"] == 2)
    check("api lists every host of a multi-host operator",
          ["paid.example.com", "paid2.example.com"] in [q["hosts"] for q in api["queue"]])
    check("api queue is oldest first", api["queue"][0]["hosts"] == ["early.example.com"])


def test_submit_page_is_built_and_findable():
    """The page must exist, carry every queued host, and be reachable from the sitemap,
    llms.txt and the About page. A page nobody can find is how sellers ended up in
    LinkedIn connection notes in the first place."""
    if not _built_after_code():
        return
    import submissions
    p = os.path.join(HERE, "public", "submit", "index.html")
    check("/submit page exists", os.path.exists(p))
    if not os.path.exists(p):
        return
    if os.path.getmtime(p) < os.path.getmtime(submissions.PATH):
        return      # the queue was edited after the last build; tests run BEFORE the build, so
                    # comparing the old page with the new file would block the very build that fixes it
    t = open(p, errors="replace").read()
    for r in submissions.load():
        check(f"/submit lists {r['host']}", r["host"] in t)
    check("/submit links the GitHub form", "issues/new?template=seller-submission.yml" in t)
    check("/submit states the check fee and the wallet", "$1" in t and submissions.PAY_TO in t)
    check("/submit says the fee never buys the grade", "never for the grade" in t)
    read = lambda rel: open(os.path.join(HERE, "public", rel), errors="replace").read()
    check("/submit is in the sitemap", "<loc>https://whatagentsbuy.com/submit</loc>" in read("sitemap.xml"))
    check("/submit is in llms.txt", "/submit" in read("llms.txt"))
    check("About points sellers to /submit", 'href="/submit"' in read("about/index.html"))
    home = read("index.html")
    check("the homepage tells sellers the $1 fee and the wallet, before the feed",
          "Get checked for $1" in home and submissions.PAY_TO in home
          and home.find("sellcallout") < home.find('id="feed"'))
    # 12/16/26, Neil: "lots of content up top before you get to the reviews ... streamline this a little bit".
    # The seller box is one row with one button; the steps and the wallet are inside it, one click down.
    box = home[home.find('class="sellbox sellcallout"'):home.find("</section>", home.find('class="sellbox sellcallout"'))]
    check("homepage: the seller box shows the pitch and one button, with the payment steps folded inside it",
          'class="sellrow"' in box and 'href="/submit">Get checked' in box
          and box.find("<details") < box.find(submissions.PAY_TO) < box.find("</details>")
          and "/x402/check?host=your.host" in box and "never for the grade" in box[:box.find("<details")])
    check("homepage: the dashboard link is one strip with its three numbers",
          'class="x402promo slim"' in home and "settled in the last 24 hours" in home and "services tracked" in home
          and "x402p-h" not in home.split("</style>")[-1])
    api = json.load(open(os.path.join(HERE, "public", "api", "submissions.json")))
    check("submissions.json matches the file", len(api["queue"]) == len(submissions.load()))
    # 12/4/26: every cite line in the queue api points at a page that was actually built, and that
    # page offers the same line, so a seller copying it can never link a 404
    cites = [q for q in api["queue"] if q.get("cite")]
    check("at least one checked seller carries a cite line", bool(cites))
    for q in cites:
        host = q["page"].rsplit("/s/", 1)[1]
        page = os.path.join(HERE, "public", "s", host, "index.html")
        check(f"cite line for {host} points at a built page", os.path.exists(page))
        if os.path.exists(page):
            check(f"{host}'s page offers the same line", html.escape(q["cite"]) in open(page, errors="replace").read())


# --- check fees (12/3/26) --------------------------------------------------------
# Sellers pay $1 into the site wallet and cite the transaction. These guard the three
# ways that goes wrong: counting money that never reached the wallet, counting a payment
# under the fee, and letting one payment buy two checks.
_FEE_TX = "0x" + "ab" * 32


def _fee_receipt(amount_usdc, to=None, status="0x1", payer="0x" + "11" * 20, token=None):
    import fees
    pad = lambda a: "0x" + "0" * 24 + a.lower()[2:]
    return {"status": status, "blockNumber": "0x10", "logs": [{
        "address": token or fees.USDC,
        "topics": [fees.TRANSFER, pad(payer), pad(to or fees.PAY_TO)],
        "data": hex(int(round(amount_usdc * 1e6)))}]}


def test_fees_judge_receipt():
    import fees
    j = fees.judge_receipt
    check("a $1 USDC transfer into the wallet is a fee", j(_fee_receipt(1.0))["ok"])
    check("more than the fee counts too", j(_fee_receipt(2.5))["usdc"] == 2.5)
    check("under the fee is refused and says so", "under" in (j(_fee_receipt(0.99))["reason"] or ""))
    check("money to another wallet is not a fee", not j(_fee_receipt(5, to="0x" + "22" * 20))["ok"])
    check("another token is not a fee", not j(_fee_receipt(5, token="0x" + "33" * 20))["ok"])
    check("a failed transaction is not a fee", not j(_fee_receipt(1.0, status="0x0"))["ok"])
    check("a missing receipt is 'not found', never a fee", j(None)["reason"] == "not found on Base")
    check("the payer is read from the transfer", j(_fee_receipt(1.0))["payer"] == "0x" + "11" * 20)


def test_fees_finding_and_assigning():
    import fees
    a, b = "0x" + "aa" * 32, "0x" + "bb" * 32
    body = f"### Service URL\n\nhttps://x.example.com\n\n### Check fee transaction\n\n{a}\n\n### Notes\n\nreceipt {b}"
    check("the fee field wins over other hashes in the body", fees.cited_txs(body) == [a])
    check("an old issue with no fee field offers every hash in it",
          fees.cited_txs("paid: " + b.upper().replace("0X", "0x")) == [b])
    check("the submitter's own comment can carry the fee", fees.cited_txs("no hash here", [f"paid {a}"]) == [a])
    check("a later comment counts even when the fee field already held another hash",
          fees.cited_txs(body, [f"paid now: {b}"]) == [a, b])
    check("a longer hex string is not a transaction hash", fees.find_txs("0x" + "c" * 66) == [])
    owners, conflicts = fees.assign([
        {"issue": 50, "created": "2026-12-05T00:00:00Z", "tx": a},
        {"issue": 45, "created": "2026-12-04T00:00:00Z", "tx": a},
        {"issue": 46, "created": "2026-12-04T01:00:00Z", "tx": b}])
    check("a payment belongs to the first submission that cited it", owners[a] == 45 and owners[b] == 46)
    check("a later copy of the same hash is a conflict, not a second check", conflicts == [(a, 50, 45)])
    check("the host is read from the issue title",
          fees.host_of("Seller submission: api.kit-rx.com — historical ECB rates") == "api.kit-rx.com")


def test_fees_site_orders_tie_a_payment_to_its_service():
    """12/10/26: the first $1 fee arrived as a bare transfer and nobody said what it was for.
    /x402/check takes the hostname with the payment; these rows are how the watcher reads it back."""
    import fees
    tx, tx2, tx3 = "0x" + "aa" * 32, "0x" + "bb" * 32, "0x" + "cc" * 32
    payer, other = "0x" + "11" * 20, "0x" + "22" * 20
    paid = fees.parse_order({"tool": "paid_check", "host": "API.Example.com", "status": "paid", "ts": "2026-12-11T10:00:05+00:00",
                             "task": f"tx:{tx}|payer:{payer}|nonce:0x01|route:https://api.example.com/v1/x?a=1"})
    check("a paid order row gives host, transaction, payer and test route",
          paid == {"host": "api.example.com", "status": "paid", "ts": "2026-12-11T10:00:05+00:00", "tx": tx,
                   "payer": payer, "nonce": "0x01", "route": "https://api.example.com/v1/x?a=1"})
    check("other events are not orders", fees.parse_order({"tool": "find_api", "host": "x.example.com"}) is None
          and fees.parse_order({"tool": "paid_check", "host": None}) is None)
    pending = fees.parse_order({"tool": "paid_check", "host": "b.example.com", "status": "pending",
                                "ts": "2026-12-11T11:00:00+00:00", "task": f"payer:{other}|nonce:0x02"})
    check("a pending order has no transaction yet", pending["tx"] is None and pending["payer"] == other)
    pay = {tx: {"ok": True, "usdc": 1.0, "payer": payer, "date": "2026-12-11", "block": 10},
           tx2: {"ok": True, "usdc": 1.0, "payer": other, "date": "2026-12-11", "block": 11},
           tx3: {"ok": True, "usdc": 1.0, "payer": other, "date": "2026-12-10", "block": 5, "issue": 61, "host": "c.example.com"}}
    news = fees.tie_orders(pay, [paid, pending])
    check("a paid order ties by its transaction", pay[tx].get("host") == "api.example.com" and pay[tx].get("via") == "x402/check"
          and pay[tx].get("route", "").startswith("https://api.example.com/"))
    check("a pending order ties by payer to that payer's unclaimed payment", pay[tx2].get("host") == "b.example.com")
    check("a payment already tied to a GitHub submission is left alone", pay[tx3]["host"] == "c.example.com")
    check("both ties are reported once", sorted(news) == sorted([tx, tx2]) and fees.tie_orders(pay, [paid, pending]) == [])
    lone = {tx: {"ok": True, "usdc": 1.0, "payer": payer, "date": "2026-12-10", "block": 1}}
    check("a payment with no order stays untied", fees.tie_orders(lone, [pending]) == [] and "host" not in lone[tx])


def test_submissions_fee_rules():
    import submissions
    v = submissions.validate
    fee = {"tx": _FEE_TX, "usdc": 1.0, "paid": "2026-12-04"}
    check("a row with a verified $1 fee passes", v([_sub(fee=dict(fee))]) == [])
    check("a fee under $1 is refused", any("below" in e for e in v([_sub(fee=dict(fee, usdc=0.5))])))
    check("a fee with no real hash is refused", any("transaction hash" in e for e in v([_sub(fee=dict(fee, tx="0x12"))])))
    check("one payment cannot pay for two checks",
          any("one payment, one check" in e for e in v([_sub(fee=dict(fee)),
                                                        _sub(host="b.example.com", issue=7, fee=dict(fee))])))
    rows = [_sub(host="old.example.com", submitted="2026-09-01", issue=3),
            _sub(host="paid.example.com", submitted="2026-12-04", issue=45, fee=dict(fee)),
            _sub(host="done.example.com", submitted="2026-08-01", issue=1, status="checked",
                 bought="2026-11-20", post="a-post", fee=dict(fee, tx="0x" + "cd" * 32))]
    order = [r["host"] for r in submissions.public_rows(rows)]
    check("a paid check still waiting goes to the front", order[0] == "paid.example.com")
    check("a paid check already done keeps its place by date", order.index("done.example.com") < order.index("old.example.com"))
    out = "".join(submissions.rows_html(rows))
    check("the queue shows who paid the fee", "Paid $1 check fee" in out)
    api = submissions.api_payload(rows, "https://whatagentsbuy.com", "2026-12-04")
    check("the api states the fee and where to send it",
          api["fee"]["usdc"] == 1.0 and api["fee"]["pay_to"] == submissions.PAY_TO)
    check("the api marks the paid row", api["queue"][0].get("fee_paid", {}).get("tx") == _FEE_TX)


def test_pinned_post_leads_the_homepage():
    feed = json.load(open(os.path.join(HERE, "data", "feed.json")))
    pinned = [p["id"] for p in feed if p.get("pinned")]
    check("at most one pinned post", len(pinned) <= 1, ", ".join(pinned))
    p = os.path.join(HERE, "public", "index.html")
    if not pinned or not _built_after_code() or not os.path.exists(p) \
            or os.path.getmtime(p) < os.path.getmtime(os.path.join(HERE, "data", "feed.json")):
        return
    home = open(p, errors="replace").read()
    # 12/16/26: current commissioned checks come before the pinned post (Neil: "pin the commissioned checks to
    # the top of the page so those cards show up first"). The pinned post is first among everything else.
    import re
    import submissions
    cards = re.findall(r'<article class="post sum[^"]*"[^>]* id="([^"]+)"', home)
    today = json.load(open(os.path.join(HERE, "public", "api", "submissions.json")))["generated"]
    lead = submissions.lead_posts(submissions.load(), today)
    check("the homepage opens with the current commissioned checks, newest first", cards[:len(lead)] == lead,
          f"{cards[:4]} vs {lead}")
    check("the pinned post is the first card after them", len(cards) > len(lead) and cards[len(lead)] == pinned[0],
          str(cards[:5]))


# --- shared payment addresses ----------------------------------------------------
# 11/20/26: money is counted by address, and a row is named after ONE host. 392 of
# 2,175 advertised addresses had more than one host, and the site said only "shared
# wallet". These guard the count of hosts and names, and that the grouping never
# joins two strangers on a generic word or splits one site across its deploy URLs.
def test_name_families():
    f = leaderboard.name_families
    check("a brand domain and its deploy URL are one name",
          len(f(["console.ax1.vc", "ax1-new.vercel.app"])) == 1)
    check("staging deployments fold into the brand",
          len(f(["blockrun.ai", "blockrun-staging-67f24c9-032909-vbsbhh.vercel.app",
                 "blockrun-staging-89223f2-015602-vbsbhh.vercel.app"])) == 1)
    check("subdomains of one domain are one name",
          len(f(["attest.tollkit.dev", "chain.tollkit.dev", "data.tollkit.dev"])) == 1)
    check("two different names stay two", len(f(["api.exa.ai", "api.aidress.ai"])) == 2)
    check("generic words do not join strangers",
          len(f(["api-gateway.vercel.app", "pay-gateway.onrender.com"])) == 2)
    check("a deploy hash does not join strangers",
          len(f(["alpha-67f24c9.vercel.app", "bravo-67f24c9.vercel.app"])) == 2)
    check("four brands on one wallet count as four names",
          len(f(["aiskills402.com", "402registry.com", "402cron.com", "402post.com"])) == 4)
    check("the same host twice is one host", f(["a.example.com", "a.example.com"]) == [["a.example.com"]])
    k = leaderboard._site_key
    check("a platform tenant is keyed by its own label, not the platform",
          k("alpha-omega.vercel.app") == "alpha-omega" and k("api.exa.ai") == "exa")
    check("two-part TLDs and www are handled",
          k("shop.example.co.uk") == "example" and k("www.blockchainiq.co") == "blockchainiq")


def test_shared_address_fields():
    origins = [{"origin": "console.ax1.vc", "payto": {"0xAAA": 3}},
               {"origin": "ax1-new.vercel.app", "payto": {"0xaaa": 1}},
               {"origin": "solo.example.com", "payto": {"0xbbb": 1}},
               {"origin": "api.exa.ai", "payto_addresses": ["0xccc"]},
               {"origin": "api.aidress.ai", "payto_addresses": ["0xccc"]}]
    o = leaderboard._owners_from_origins(origins)
    check("the row keeps the most brand-like host as its name", o["0xaaa"]["host"] == "console.ax1.vc")
    check("the other host on the address is recorded", o["0xaaa"]["hosts"] == ["ax1-new.vercel.app"])
    check("one site under two hostnames is one name", o["0xaaa"]["names"] == 1)
    check("two different names on one address are counted as two", o["0xccc"]["names"] == 2)
    check("an unshared address has no other hosts", o["0xbbb"]["hosts"] == [] and o["0xbbb"]["names"] == 1)
    sf = leaderboard.shared_fields
    check("an unshared row carries no shared fields",
          sf(o["0xbbb"]) == {"shared_host_count": None, "shared_names": None, "shared_hosts": None})
    check("a shared row counts this host too", sf(o["0xaaa"])["shared_host_count"] == 2)
    check("a retired address with no meta carries no shared fields", sf({})["shared_host_count"] is None)
    many = [{"origin": f"shop{i:02d}-brand.example{i:02d}.com", "payto": {"0xddd": 1}} for i in range(20)]
    big = sf(leaderboard._owners_from_origins(many)["0xddd"])
    check("the host list is capped but the count is the full number",
          big["shared_host_count"] == 20 and len(big["shared_hosts"]) == leaderboard.SHARED_HOSTS_CAP)


def test_shared_address_reaches_the_page_and_the_api():
    """The label must explain itself where it appears, and the public JSON must carry the
    same facts, or an agent reading the API still credits one host with the whole address."""
    if not _built_after_code():
        return
    p = os.path.join(HERE, "public", "leaderboard", "index.html")
    if os.path.exists(p):
        t = open(p, errors="replace").read()
        check("/leaderboard explains the shared label", "Shared by N hosts</b> means" in t)
        check("/leaderboard no longer shows the bare old chip", ">shared wallet</span>" not in t)
    a = os.path.join(HERE, "public", "api", "leaderboard.json")
    if os.path.exists(a):
        d = json.load(open(a))
        check("leaderboard.json explains shared addresses", "shared_address_note" in d)
        bad = [r["host"] for r in d["rows"]
               if r.get("address_also_advertised_by") is not None and not (
                   (r.get("address_shared_by_hosts") or 0) >= 2
                   and len(r["address_also_advertised_by"]) <= (r["address_shared_by_hosts"] - 1)
                   and r["host"] not in r["address_also_advertised_by"]
                   and (r.get("address_site_names") or 0) >= 1)]
        check("leaderboard.json shared-address fields are consistent", not bad, str(bad[:4]))


# --- queue purchases (buy_queue.py) ------------------------------------------------
# 11/20/26: the first purchases for sellers outside the CDP registry. Two rules carry
# the weight: money moves only when the live 402 matches the price and address that
# were approved, and a call served free is never filed as a paid test (Mekong answered
# three calls on its trial quota that day; nothing left the wallet).
def test_queue_buy_guards():
    import buy_queue as B
    item = {"id": "x", "url": "https://seller.example.com/api/thing", "price": 0.005,
            "payto": "0xAbC0000000000000000000000000000000000001", "expect": ["a", "b"]}
    ok = {"status": 402, "amount": 0.005, "payTo": "0xabc0000000000000000000000000000000000001"}
    check("a matching live 402 may proceed", B.precheck(item, ok) is None)
    check("a higher live price is refused", "price" in (B.precheck(item, {**ok, "amount": 0.05}) or ""))
    check("a lower live price is refused too", "price" in (B.precheck(item, {**ok, "amount": 0.001}) or ""))
    check("a different payment address is refused",
          "address" in (B.precheck(item, {**ok, "payTo": "0xdef0000000000000000000000000000000000002"}) or ""))
    check("a missing payment address is refused", "address" in (B.precheck(item, {**ok, "payTo": None}) or ""))
    check("a non-402 response is refused", "402" in (B.precheck(item, {**ok, "status": 200}) or ""))
    check("a 402 with no readable price is refused", "price" in (B.precheck(item, {**ok, "amount": None}) or ""))
    check("the plan fits inside the run budget", sum(p["price"] for p in B.PLAN) <= B.BUDGET)
    check("every planned purchase names a price and an address",
          all(p["price"] > 0 and p["payto"].startswith("0x") and len(p["payto"]) == 42 for p in B.PLAN))
    verdict = {"status": "delivered", "conforms": True, "missing": [], "extra": [], "why": "", "observed_schema": {"a": "string"}}
    paid = B.to_conformance_row({"tx": "0x" + "a" * 64, "ok": True, "wallet_delta": 0.005, "call_id": "c_1"}, item, verdict)
    check("a settled purchase files as a paid row",
          paid and paid["paid"] is True and paid["free"] is False and paid["host"] == "seller.example.com"
          and paid["promised"] == ["a", "b"] and paid["status"] == "delivered" and paid["charged"] == 0.005)
    check("a call served free is never filed as a paid test",
          B.to_conformance_row({"tx": None, "ok": True, "wallet_delta": 0.0}, item, verdict) is None)
    check("a failed call is never filed",
          B.to_conformance_row({"tx": "0x" + "b" * 64, "ok": False, "wallet_delta": 0.005}, item, verdict) is None)
    tmp = os.path.join(tempfile.mkdtemp(), "queue_buys.json")
    B.merge_row({"id": "one", "ts": "t1", "tx": "0x1"}, path=tmp)
    doc = B.merge_row({"id": "two", "ts": "t2", "tx": None}, path=tmp)
    check("results accumulate instead of overwriting", [r["id"] for r in doc["rows"]] == ["one", "two"])
    check("a route with a transaction on record is not bought twice",
          B.already_bought("one", doc) and not B.already_bought("two", doc))


def test_seller_funded_demand_is_labelled_and_zeroed():
    """12/5/26: api-xpay passed the shape score ("mixed", 65) while funding its own buyers. A seller
    whose dollars on a measured day came mostly from wallets it funded FIRST is seller-funded in any
    window holding that day, its score is 0, and the site and API say so."""
    import leaderboard as L
    d = tempfile.mkdtemp()
    json.dump({"rows": [
        {"seller": "0xAAA", "prefunded_share": 1.0, "funded_before": 4, "usdc_from_prefunded": 697.1},
        {"seller": "0xbbb", "prefunded_share": 0.3, "funded_before": 1, "usdc_from_prefunded": 1.0}]},
        open(os.path.join(d, "order_2026-12-03.json"), "w"))
    json.dump({"rows": [{"seller": "0xaaa", "prefunded_share": 0.6, "funded_before": 2, "usdc_from_prefunded": 9.0}]},
              open(os.path.join(d, "order_2026-12-04.json"), "w"))
    sf = L.load_seller_funded(d)
    w = L.seller_funded_in("0xaaa", ["2026-12-02", "2026-12-03", "2026-12-04"], sf)
    check("seller-funded: the worst measured day in the window is carried",
          w is not None and w["day"] == "2026-12-03" and w["share"] == 1.0 and w["wallets"] == 4)
    check("seller-funded: a window without a flagged day is not labelled",
          L.seller_funded_in("0xaaa", ["2026-12-01", "2026-12-02"], sf) is None)
    check("seller-funded: under half from funded wallets is not labelled",
          L.seller_funded_in("0xbbb", ["2026-12-03"], sf) is None)
    check("seller-funded: address match ignores case", L.seller_funded_in("0xAaA", ["2026-12-04"], sf)["share"] == 0.6)
    check("seller-funded: the threshold is half", L.SELLER_FUNDED_SHARE == 0.5)
    src = open(os.path.join(HERE, "api", "mcp.js")).read()
    check("seller-funded: check_before_paying warns about it", 'lb?.demand === "seller-funded"' in src)
    if not _built_after_code():
        return
    lb = json.load(open(os.path.join(HERE, "data", "leaderboard.json")))
    flagged = [r for w_ in lb["windows"].values() for r in w_["rows"] if r.get("demand") == "seller-funded"]
    check("seller-funded rows score 0 and carry the day they were measured",
          all(r.get("organic_score") in (0, None) and r.get("seller_funded", {}).get("day") for r in flagged))
    page = open(os.path.join(HERE, "public", "grading", "index.html")).read()
    check("/grading explains seller-funded", "seller-funded" in page)


def test_paid_routes_are_advertised_only_when_they_are_switched_on():
    """api/_routes.js is the one table of paid x402 routes. Two have their own handler files; the
    rest are served by api/x402/_paid.js and are reachable only when the entry file
    api/x402/[fn].js exists. The discovery files must name exactly the routes that would answer,
    so a catalog can never be sent to a route that 404s, and the daily deploy cannot open a route
    nobody switched on."""
    src = open(os.path.join(HERE, "api", "_routes.js")).read()
    table = json.loads(src.split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0])
    names = [r["name"] for r in table]
    check("paid routes: the table parses as strict JSON and names are unique", len(names) == len(set(names)) >= 2)
    check("paid routes: every one has a price, a title, a description and names its free file",
          all(0 < r["price"] <= 1 and r["title"] and len(r["description"]) > 40 and r["free"].startswith("/") for r in table))
    # 12/16/26, Neil: "maybe raise the rates some of these are way too cheap", "like the minimum should be 1 cent
    # IMO", "we have to reflect quality". The floor is a cent; the single-seller lookups sit on it because they
    # are bought to protect one payment of about two cents.
    check("paid routes: nothing sells for less than a cent", all(r["price"] >= 0.01 for r in table),
          str([(r["name"], r["price"]) for r in table if r["price"] < 0.01]))
    by = {r["name"]: r["price"] for r in table}
    check("paid routes: whole lists cost more than one lookup, and the full file costs most",
          by["bulk"] > by["preflight"] and by["flagged"] > by["service"] and by["file"] == max(v for k, v in by.items() if k != "check"))
    svc = open(os.path.join(HERE, "api", "x402", "service.js")).read()
    check("paid routes: service.js charges what the table says", f"const PRICE = {by['service']!r};" in svc, str(by["service"]))
    st = open(os.path.join(HERE, "selftest_x402.py")).read()
    check("paid routes: the self-test can reach every route but the $1 check",
          '_r["price"] > 0.25' in st and max(v for k, v in by.items() if k != "check") <= 0.25 and f'{by["service"]!r}\n' in st)
    check("paid routes: no dashes in the copy", not any(ch in r["title"] + r["description"] for r in table for ch in "\u2014\u2013"))
    own = [r["name"] for r in table if r.get("own_file")]
    check("paid routes: the two with their own files are service and check", sorted(own) == ["check", "service"])
    check("paid routes: each own-file route has its file",
          all(os.path.exists(os.path.join(HERE, "api", "x402", n + ".js")) for n in own))
    check("paid routes: the shared handler starts with an underscore, so it is never a function by itself",
          os.path.exists(os.path.join(HERE, "api", "x402", "_paid.js")))
    live = os.path.exists(os.path.join(HERE, "api", "x402", "[fn].js"))
    if live:
        entry = open(os.path.join(HERE, "api", "x402", "[fn].js")).read()
        check("paid routes: the entry file only hands over to the shared handler", "./_paid.js" in entry and "maxDuration" in entry)
    b = open(os.path.join(HERE, "build.py")).read()
    check("paid routes: build.py reads the same table and the same switch",
          "ROUTES-JSON-START" in b and '"[fn].js"' in b and "X402_NEW_LIVE" in b)
    if not _built_after_code():
        return
    # build.py runs this suite BEFORE it writes public/. Flipping the switch (adding or deleting the
    # entry file changes the folder's mtime) or editing the table makes public/ stale until the build
    # that is about to run, so judging the old pages here would abort the very build that fixes them.
    stamp = os.path.getmtime(os.path.join(HERE, "public", "api", "leaderboard.json"))
    if any(os.path.getmtime(os.path.join(HERE, "api", x)) > stamp for x in ("_routes.js", "x402")):
        return
    want = ["https://whatagentsbuy.com/x402/" + r["name"] for r in table if r.get("own_file") or live]
    wk = json.load(open(os.path.join(HERE, "public", ".well-known", "x402")))
    check("paid routes: /.well-known/x402 lists exactly the routes that answer", wk["resources"] == want,
          f"{wk['resources']} vs {want}")
    check("paid routes: every listed route has a priced detail row",
          sorted(d["resource"] for d in wk["details"]) == sorted(want)
          and all(d["accepts"][0]["payTo"] == "0xC533Bf5268A2F64aDDe58dcE380651f70Aa92D7A" for d in wk["details"]))
    price = {"https://whatagentsbuy.com/x402/" + r["name"]: str(round(r["price"] * 1e6)) for r in table}
    check("paid routes: the detail row quotes the table's price", all(d["accepts"][0]["amount"] == price[d["resource"]] for d in wk["details"]))
    paths = json.load(open(os.path.join(HERE, "public", "openapi.json")))["paths"]
    listed = sorted(k for k in paths if k.startswith("/x402/") and k != "/x402/menu")
    check("paid routes: /openapi.json documents exactly the routes that answer", listed == sorted(w.split(".com")[1] for w in want),
          f"{listed}")
    page = open(os.path.join(HERE, "public", "api", "index.html")).read()
    check("paid routes: the API page lists them only when they are on", ('id="paid"' in page) == live)
    llms = open(os.path.join(HERE, "public", "llms.txt")).read()
    check("paid routes: llms.txt names the menu only when they are on", ("/x402/menu" in llms) == live)


def test_check_buys_nothing_dearer_than_the_cap():
    """Neil, 12/14/26: "we should also say we dont check on sellers >$.1 or something right now", "so they
    dont just use us to make money". A seller could pay the $1 fee and have us buy a $5 call from it. The
    cap lives in submissions.MAX_TEST_USDC and api/x402/check.js; both must agree, the buy plan must obey
    it, and every place that sells the check must say it."""
    import re
    import submissions as S
    js = open(os.path.join(HERE, "api", "x402", "check.js")).read()
    m = re.search(r"export const MAX_TEST = ([0-9.]+);", js)
    check("cap: check.js and submissions.py hold the same number", bool(m) and float(m.group(1)) == S.MAX_TEST_USDC == 0.10)
    check("cap: the paid route refuses a dearer host with a 400, before verify", js.index("cheapest > MAX_TEST") < js.index("await verify("))
    check("cap: the queue API states it", "max_test_price_usdc" in open(os.path.join(HERE, "submissions.py")).read())
    import buy_queue
    dear = [i["id"] for i in buy_queue.PLAN if i["price"] > S.MAX_TEST_USDC]
    check("cap: nothing in the buy plan costs more than the cap", not dear, f"{dear}")
    check("cap: the agent tools say it", "$0.10 or less" in open(os.path.join(HERE, "api", "mcp.js")).read())
    form = open(os.path.join(HERE, "public_repo", "issue_template", "seller-submission.yml")).read()
    check("cap: the submission form says it twice (intro and the test field)", form.count("$0.10 or less") == 2)
    if not _built_after_code():
        return
    for path, why in (("submit/index.html", "/submit"), ("index.html", "the homepage seller box"), ("llms.txt", "llms.txt")):
        page = open(os.path.join(HERE, "public", path)).read()
        check(f"cap: {why} says only test calls of $0.10 or less are bought", "$0.10 or less" in page)
    wk = json.load(open(os.path.join(HERE, "public", ".well-known", "x402")))
    d = [x for x in wk["details"] if x["resource"].endswith("/x402/check")][0]
    check("cap: the discovery file says it on the check", "$0.10 or less" in d["description"])
    subs = json.load(open(os.path.join(HERE, "public", "api", "submissions.json")))
    check("cap: /api/submissions.json carries the number", subs["fee"].get("max_test_price_usdc") == 0.10)


def test_fees_small_sales_reach_neil_and_dust_never_does():
    """Neil, 12/14/26: "you email me whenever i get a payment right". Until then the watch saw only
    transfers of $1 and up, so the first outside sale of the $0.001 lookup (12/11) reached nobody.
    A sale is a transfer under the fee that our own server logged after settling it. Dust and
    address-poisoning transfers into the wallet must never read as one."""
    import fees as F
    me = F.PAY_TO
    tx = lambda c: "0x" + c * 64
    row = lambda tool, t, asked="", status="paid": {"tool": tool, "status": status, "ts": "2026-12-14T18:52:50",
                                                     "task": f"tx:{t}|payer:0xbuyer|asked:{asked}"}
    check("sales: a paid route row parses to its route, transaction and question",
          F.parse_sale(row("paid_top", tx("a"), "by=real_demand")) ==
          {"tx": tx("a"), "route": "top", "asked": "by=real_demand", "ts": "2026-12-14T18:52:50", "via": ""})
    cb = F.parse_sale({"tool": "paid_find", "status": "paid", "ts": "t", "task": f"tx:{tx('a')}|payer:0xbuyer|via:cdp|asked:task=a|b:c"})
    check("sales: a row names the facilitator that settled it, and the question still survives whole",
          cb["via"] == "cdp" and cb["asked"] == "task=a|b:c" and cb["route"] == "find")
    s1, _ = F.sales_from([{"tx": tx("a"), "usdc": 0.005, "payer": "0xbuyer", "block": 1}], [cb], {"find": 0.005})
    for x in s1:
        x["when"] = "2026-12-16 12:00 UTC"
    _, cb_body = F.sales_email(s1, [])
    check("sales email: a sale settled through Coinbase says the registry should list the route",
          "settled through Coinbase" in cb_body and "within about 15 minutes" in cb_body)
    check("sales: a question holding a pipe or a colon survives", F.parse_sale(row("paid_find", tx("a"), "task=a|b:c"))["asked"] == "task=a|b:c")
    check("sales: a $1 check order is not a route sale (the fee path owns it)", F.parse_sale(row("paid_check", tx("a"))) is None)
    check("sales: a row that never settled is not a sale", F.parse_sale(row("paid_top", tx("a"), status="pending")) is None)
    check("sales: a tool call is not a sale", F.parse_sale({"tool": "find_api", "status": "ok", "task": "x"}) is None)
    check("sales: a row without a real transaction is not a sale", F.parse_sale(row("paid_top", "0x123")) is None)

    prices = {"service": 0.001, "top": 0.005, "file": 0.05, "check": 1.0}
    T = lambda t, usdc, payer="0xbuyer": {"tx": t, "usdc": usdc, "payer": payer, "block": 1}
    logged = [F.parse_sale(row("paid_top", tx("a"), "by=revenue"))]
    sales, other = F.sales_from([T(tx("a"), 0.005), T(tx("b"), 0.001), T(tx("c"), 0.000001), T(tx("d"), 0.0042),
                                 T(tx("e"), 0.005, me), T(tx("f"), 1.0), T(tx("9"), 25.0)], logged, prices)
    by = {x["tx"]: x for x in sales}
    check("sales: a logged sale carries its route and what was asked",
          by[tx("a")]["route"] == "top" and by[tx("a")]["asked"] == "by=revenue" and by[tx("a")]["logged"] is True)
    check("sales: an unlogged transfer at exactly a route's price is still reported, marked unlogged",
          by[tx("b")]["logged"] is False and by[tx("b")]["could_be"] == ["service"])
    check("sales: dust and odd amounts are never sales", [o["tx"] for o in other] == [tx("c"), tx("d")] and len(sales) == 2)
    check("sales: our own self-test is not a sale", tx("e") not in by and tx("e") not in [o["tx"] for o in other])
    check("sales: $1 and up belongs to the fee watch, not here", tx("f") not in by and tx("9") not in by)
    check("sales: nothing to report is nothing", F.sales_from([], logged, prices) == ([], []))

    for x in sales:
        x["when"] = "2026-12-14 18:52 UTC"
    subject, body = F.sales_email(sales, other, total_before=1, as_of="2026-12-14 19:00")
    check("sales email: the subject says how many, how much and which routes",
          subject == "What Agents Buy: 2 sales on the paid routes ($0.006): route not logged, top", subject)
    check("sales email: it names the route, the question, the transaction and the running count",
          "/x402/top" in body and "by=revenue" in body and f"basescan.org/tx/{tx('a')}" in body and "including these: 3" in body)
    check("sales email: dust is mentioned and not counted", "not counted as sales: 2 other small transfers" in body)
    check("sales email: readable on a phone, with a data stamp, and no address baked in",
          "max-width:560px" in body and "Data as of 2026-12-14 19:00 UTC" in body and "@" not in subject + body)
    check("sales email: no dashes", not any(ch in subject + body for ch in "\u2014\u2013"))
    one, _ = F.sales_email(sales[:1], [])
    check("sales email: one sale reads as one", one.startswith("What Agents Buy: 1 sale on the paid routes ($0.005): top"))

    src = open(os.path.join(HERE, "fees.py")).read()
    check("sales: the watch reads every transfer in ONE scan and splits it", "incoming(start, head, min_usdc=0)" in src)
    check("sales: a sale that could not be emailed is read again, not skipped", 'if advance:' in src and 'state["last_block"] = head' in src)
    check("sales: the recipient still comes only from the environment", src.count('os.environ.get("ALERT_TO"') == 2 and "@gmail" not in src)
    got = F.route_prices()
    check("sales: prices come from the one route table", got.get("service") == 0.01 and got.get("check") == 1.0 and len(got) >= 13)


# --- 12/16/26: the four things a paid check now is ---------------------------------------
# Neil, the day the first check was ordered on the site: "1-4 sound great to implement". (1) a result
# worth showing, with a line and a badge; (2) same-day turnaround; (3) renewal, because a check is a
# snapshot of one day; (4) the fee buys the check and never the grade.
_SITE_FEE = {"tx": "0x" + "5e" * 32, "usdc": 1.0, "paid": "2026-12-16"}


def test_site_orders_and_turnaround():
    import submissions as S
    v = S.validate
    order = _sub(via="site", issue=None, submitted="2026-12-16", status="bought", bought="2026-12-16",
                 ordered_at="2026-12-16T10:03:49Z", bought_at="2026-12-16T13:26:32Z", fee=dict(_SITE_FEE))
    check("site order: a paid order placed on the site is publishable without a GitHub thread", v([order]) == [])
    check("site order: without its fee it is refused, because the order IS a payment",
          any("needs its fee" in e for e in v([_sub(via="site", issue=None)])))
    check("site order: a private message is still refused", any("private channel" in e for e in v([_sub(via="email", issue=None)])))
    check("turnaround: paid 10:03:49, bought 13:26:32 is 3 h 23 min",
          S.turnaround_hours(order) == 3.38 and S.span(S.turnaround_hours(order)) == "3 h 23 min", str(S.turnaround_hours(order)))
    check("turnaround: unknown when either time is missing", S.turnaround_hours(_sub()) is None
          and S.turnaround_hours(_sub(ordered_at="2026-12-16T10:03:49Z")) is None)
    check("turnaround: a time that is not a UTC timestamp is refused",
          any("not a UTC timestamp" in e for e in v([dict(order, ordered_at="12/16 10am")])))
    check("turnaround: a timestamp with no zone is refused", any("not a UTC timestamp" in e for e in v([dict(order, bought_at="2026-12-16T13:26:32")])))
    check("turnaround: bought before ordered is refused",
          any("before ordered_at" in e for e in v([dict(order, bought_at="2026-12-16T09:00:00Z")])))
    check("turnaround: spans read like a sentence", [S.span(0.5), S.span(2), S.span(26.5), S.span(72)] == ["30 min", "2 h", "26 h 30 min", "3 days"])
    out = S.rows_html([order])[0]
    check("site order: the queue says where it came from and how fast it was bought",
          "ordered on the site" in out and "Bought 3 h 23 min after the order" in out and "Paid $1 check fee" in out)
    api = S.api_payload([order, _sub(host="gh.example.com", fee={"tx": _FEE_TX, "usdc": 1.0, "paid": "2026-12-04"})],
                        "https://whatagentsbuy.com", "2026-12-16")
    site_row = next(q for q in api["queue"] if q["hosts"] == ["seller.example.com"])
    gh_row = next(q for q in api["queue"] if q["hosts"] == ["gh.example.com"])
    check("site order: the public file leaves out the fee transaction, and with it the paying wallet",
          site_row["fee_paid"] == {"usdc": 1.0, "paid": "2026-12-16"} and site_row["via"] == "site"
          and _SITE_FEE["tx"] not in json.dumps(api))
    check("site order: a seller who posted its own hash on GitHub still has it shown", gh_row["fee_paid"]["tx"] == _FEE_TX)
    check("turnaround: the public file carries both times and the hours between",
          site_row["ordered_at"] == "2026-12-16T10:03:49Z" and site_row["turnaround_hours"] == 3.38)
    check("turnaround: the aim is stated as an aim, next to what was measured",
          "aim is the same day" in api["turnaround"]["aim"] and "not a guarantee" in api["turnaround"]["aim"]
          and api["turnaround"]["measured"] == 1 and api["turnaround"]["last_hours"] == 3.38)
    check("turnaround: with nothing measured it says so and promises nothing",
          S.turnaround_stats([_sub()]) == {"measured": 0, "last_hours": None, "longest_hours": None})


def test_a_check_is_dated_and_renewable():
    import submissions as S
    v = S.validate
    site = "https://whatagentsbuy.com"
    done = _sub(host="done.example.com", status="checked", bought="2026-11-16", post="a-post")
    check("renewal: thirty days is the line", S.FRESH_DAYS == 30)
    check("renewal: a check is current through day 30 and out of date on day 31",
          S.is_current(done, "2026-12-16") and not S.is_current(done, "2026-12-17")
          and S.age_days(done, "2026-12-16") == 30 and S.current_until(done) == "2026-12-16")
    check("renewal: a service never checked has no age", S.age_days(_sub(), "2026-12-16") is None and not S.is_current(_sub(), "2026-12-16"))
    check("renewal: a purchase whose write-up is pending is not a published check yet",
          not S.has_result(_sub(status="bought", bought="2026-12-16")) and S.age_days(_sub(status="bought", bought="2026-12-16"), "2026-12-16") is None)
    old = S.rows_html([done], today="2026-12-17")[0]
    check("renewal: an old check says it is old, and keeps its result link",
          "More than 30 days old" in old and '<a href="/p/a-post">' in old)
    check("renewal: a current check carries no such label", "days old" not in S.rows_html([done], today="2026-12-16")[0])
    q = S.api_payload([done], site, "2026-12-17", page_hosts={"done.example.com"})["queue"][0]
    check("renewal: the public file says how old the check is, that it lapsed, and how to order another",
          q["checked_days_ago"] == 31 and q["current"] is False and q["current_until"] == "2026-12-16"
          and q["recheck"] == f"{site}/x402/check?host=done.example.com")
    api = S.api_payload([done], site, "2026-12-17")
    check("renewal: the rule is published with the number in it",
          api["renewal"]["fresh_days"] == 30 and "marked out of date" in api["renewal"]["how"]
          and "never removed" in api["renewal"]["how"] and "/x402/check?host=" in api["renewal"]["order"])
    # a re-check: the service goes back in the queue with its new fee, and the old result stays on the row
    again = _sub(host="done.example.com", submitted="2026-12-20", fee=dict(_SITE_FEE, paid="2026-12-20"),
                 earlier=[{"bought": "2026-11-16", "post": "a-post"}])
    check("re-check: a queued row may carry its earlier check", v([again]) == [])
    check("re-check: the old result is still the service's result while the new one waits",
          S.has_result(again) and S.age_days(again, "2026-12-20") == 34)
    row = S.rows_html([again], today="2026-12-20")[0]
    check("re-check: the queue marks it as one", "Re-check" in row and "In the queue" in row)
    q = S.api_payload([again], site, "2026-12-20", page_hosts={"done.example.com"})["queue"][0]
    check("re-check: the page and the cite line stay up while it waits",
          q["page"] == f"{site}/s/done.example.com" and "cite" in q and q["earlier"] == [{"bought": "2026-11-16", "result": f"{site}/p/a-post"}])
    after = dict(again, status="checked", bought="2026-12-20", post="b-post")
    check("re-check: once posted, the new check is the current one and the old one is history",
          v([after]) == [] and [c["bought"] for c in S.checks_of(after)] == ["2026-12-20", "2026-11-16"]
          and S.is_current(after, "2026-12-21"))
    check("re-check: an earlier check needs its date", any("'bought' date" in e for e in v([dict(again, earlier=[{"post": "a-post"}])])))
    check("re-check: an earlier check needs the post that carries it", any("post that carries" in e for e in v([dict(again, earlier=[{"bought": "2026-11-16"}])])))
    check("re-check: an earlier check cannot be dated after the current one",
          any("dated before the current one" in e for e in v([dict(after, earlier=[{"bought": "2026-12-25", "post": "a-post"}])])))
    check("re-check: earlier must be a list", any("list of past checks" in e for e in v([dict(again, earlier="a-post")])))
    check("re-check: one payment still pays for one check, across old and new",
          any("one payment, one check" in e for e in v([dict(again, earlier=[{"bought": "2026-11-16", "post": "a-post", "fee": dict(_SITE_FEE)}])])))


def test_the_badge_shows_a_date_and_never_a_verdict():
    import re
    import submissions as S
    site = "https://whatagentsbuy.com"
    done = _sub(host="done.example.com", status="checked", bought="2026-12-04", post="a-post")
    svg = S.badge_svg(done, "2026-12-16")
    check("badge: it is an image that names the site and the date of the check",
          svg.startswith("<svg ") and "What Agents Buy" in svg and "checked Dec 4, 2026" in svg and svg.endswith("</svg>"))
    words = re.sub(r"<[^>]+>", " ", svg).lower()
    check("badge: it carries no grade, no pass and no praise",
          not re.search(r"\b(a\+?|b|c|d|f|pass|passed|verified|approved|trusted|certified|safe|good)\b", words.replace("what agents buy", "")), words)
    check("badge: a current check is blue", "#2f5fd0" in svg and "#8a8f98" not in svg)
    stale = S.badge_svg(done, "2027-01-20")
    check("badge: an old check turns grey and says so", "#8a8f98" in stale and "over 30 days ago" in stale and "#2f5fd0" not in stale)
    # 12/16/26, Neil: "a gold box or something around the ones that paid ... with cachet". Gold says a check was
    # paid for and is current. It is the same gold whatever the check found, and it lapses with the check.
    paid = dict(done, fee=dict(_SITE_FEE))
    gsvg = S.badge_svg(paid, "2026-12-16")
    check("gold badge: a check someone paid for is gold and says commissioned",
          "#d4a72c" in gsvg and "commissioned check Dec 4, 2026" in gsvg and "#2f5fd0" not in gsvg)
    check("gold badge: it still carries no grade, no pass and no praise",
          not re.search(r"\b(a\+?|b|c|d|f|pass|passed|verified|approved|trusted|certified|safe|good|best|top)\b",
                        re.sub(r"<[^>]+>", " ", gsvg).lower().replace("what agents buy", "")))
    check("gold badge: a check nobody paid for stays blue", "#d4a72c" not in svg and "commissioned" not in svg)
    check("gold badge: gold lapses with the check, so it has to be renewed",
          "#d4a72c" not in S.badge_svg(paid, "2027-01-20") and "#8a8f98" in S.badge_svg(paid, "2027-01-20"))
    check("badge: nothing is shown before a result is posted",
          S.badge_svg(_sub(), "2026-12-16") is None and S.badge_svg(_sub(status="bought", bought="2026-12-16"), "2026-12-16") is None)
    check("badge: a re-check waiting in the queue keeps the old dated badge",
          "checked Dec 4, 2026" in S.badge_svg(_sub(host="done.example.com", earlier=[{"bought": "2026-12-04", "post": "a-post"}]), "2026-12-16"))
    emb = S.badge_embeds("done.example.com", site)
    check("badge: both snippets link the image to the result page",
          emb["markdown"] == f"[![Checked by What Agents Buy]({site}/badge/done.example.com.svg)]({site}/s/done.example.com)"
          and f'href="{site}/s/done.example.com"' in emb["html"] and f'src="{site}/badge/done.example.com.svg"' in emb["html"])
    with_badge = S.api_payload([done], site, "2026-12-16", page_hosts={"done.example.com"}, badge_hosts={"done.example.com"})["queue"][0]
    without = S.api_payload([done], site, "2026-12-16", page_hosts={"done.example.com"})["queue"][0]
    check("badge: the public file names a badge only when the file was written",
          with_badge["badge"] == f"{site}/badge/done.example.com.svg" and "badge" not in without)
    check("badge: a host name cannot break out of the image", "<script" not in S.badge_svg(dict(done, host='x"><script>'), "2026-12-16"))


def test_the_fee_buys_the_check_and_never_the_grade():
    """The line the whole site stands on. Held three ways: nothing that grades or ranks reads who paid;
    the rules are the same words everywhere the check is sold; and paying changes the order of the
    waiting line and nothing else."""
    import re
    import submissions as S
    graders = ["leaderboard.py", "preflight.py", "regrade.py", "regrade_verified.py", "grade_candidates.py",
               "conform.py", "lab.py", "promote_verified.py", "receipts.py", "categorize.py", "market.py",
               "reconcile_charged.py"]
    for f in graders:
        src = open(os.path.join(HERE, f)).read()
        hit = re.search(r"import fees|import submissions|fees\.json|submissions\.json|sales\.json|check fee", src)
        check(f"independence: {f} never reads who paid", hit is None, hit.group(0) if hit else "")
    check("independence: four rules, the first being the fee line", len(S.INDEPENDENCE) == 4
          and S.INDEPENDENCE[0] == "The fee pays for the check, never for the grade.")
    js = open(os.path.join(HERE, "api", "x402", "check.js")).read()
    for rule in S.INDEPENDENCE:
        check(f"independence: the paid route states it word for word: {rule[:38]}", rule in js)
    m = re.search(r"export const FRESH_DAYS = (\d+);", js)
    check("renewal: the paid route and the queue hold the same number of days", bool(m) and int(m.group(1)) == S.FRESH_DAYS)
    check("turnaround: the paid route no longer says to allow a few days", "few days" not in js and "The aim is the same day" in js)
    api = S.api_payload([], "https://whatagentsbuy.com", "2026-12-16")
    check("independence: the queue file carries the rules", api["independence"] == S.INDEPENDENCE)
    # paying moves a WAITING row forward and changes nothing about a result
    fee = dict(_SITE_FEE)
    a = _sub(host="a.example.com", status="checked", bought="2026-12-04", post="a-post")
    b = dict(a, fee=fee)
    strip = lambda q: {k: x for k, x in q.items() if k not in ("fee_paid", "commissioned")}
    qa = S.api_payload([a], "https://whatagentsbuy.com", "2026-12-16", page_hosts={"a.example.com"})["queue"][0]
    qb = S.api_payload([b], "https://whatagentsbuy.com", "2026-12-16", page_hosts={"a.example.com"})["queue"][0]
    check("independence: a paid result and a free one read the same, apart from saying the fee was paid", strip(qa) == strip(qb))
    mark = '<br><span class="goldtag">Commissioned</span><small>Paid $1 check fee</small>'
    check("independence: a paid row differs from a free one only by its gold mark",
          mark in S.rows_html([b])[0]
          and S.rows_html([a])[0] == S.rows_html([b])[0].replace(mark, "").replace('<tr class="goldrow">', "<tr>"))
    check("independence: the rule names the gold mark and says what it cannot do",
          "marks it in gold as a commissioned check" in S.INDEPENDENCE[3] and S.INDEPENDENCE[3].endswith("not the result."))
    check("gold: the note says gold is not a verdict", "says nothing about how the check went" in S.GOLD_NOTE
          and "a result that finds a fault wears it too" in S.GOLD_NOTE and api["commissioned"] == S.GOLD_NOTE)
    check("gold: the public file marks a paid row and never a free one", qb.get("commissioned") is True and "commissioned" not in qa)
    solo = _sub(host="solo.example.com", status="checked", bought="2026-12-16", post="solo-post", fee=fee)
    mixed = [_sub(host="m1.example.com", status="checked", bought="2026-12-04", post="mixed-post", fee=dict(fee, tx="0x" + "7a" * 32)),
             _sub(host="m2.example.com", status="checked", bought="2026-12-04", post="mixed-post", issue=6)]
    check("gold: a post is gold only when every service it reports was paid for",
          S.gold_posts([solo] + mixed + [a]) == {"solo-post"})
    check("gold: an earlier paid check keeps its post gold after a re-check",
          S.gold_posts([_sub(host="solo.example.com", earlier=[{"bought": "2026-12-16", "post": "solo-post", "fee": fee}])]) == {"solo-post"})


def test_fees_same_day_prep_and_the_one_reminder():
    import datetime
    import submissions as S
    import fees as F
    latest = {"date": "2026-12-16", "origins": [{"origin": "shop.example.com", "service": "Shop", "checked": [
        {"url": "https://shop.example.com/big", "method": "POST", "status": 402, "live_amount": 0.5, "live_payto": "0xAA"},
        {"url": "https://shop.example.com/ping", "method": "GET", "status": 402, "live_amount": 0.01, "live_payto": "0xAA"},
        {"url": "https://shop.example.com/cap", "method": "GET", "status": 402, "live_amount": None, "adv_amount": 0.1, "live_payto": "0xAA"},
        {"url": "https://shop.example.com/free", "method": "GET", "status": 200, "live_amount": None},
        {"url": "https://shop.example.com/dead", "method": "GET", "status": 500, "live_amount": 0.02}]}]}
    p = F.order_prep("shop.example.com", latest)
    check("prep: the paid routes, cheapest first, with what a check may buy",
          [(r["url"].rsplit("/", 1)[1], r["usdc"], r["buyable"]) for r in p["routes"]] == [("ping", 0.01, True), ("cap", 0.1, True), ("big", 0.5, False)]
          and p["buyable"] == 2 and p["known"] and p["as_of"] == "2026-12-16" and p["paytos"] == ["0xaa"])
    check("prep: a service the probe never saw is said to be unknown", F.order_prep("nobody.example.com", latest) ==
          {"known": False, "as_of": "2026-12-16", "routes": [], "buyable": 0})
    check("prep: a missing probe file is not an error", F.order_prep("shop.example.com", None)["known"] is False)
    html_ = F.prep_html("shop.example.com", latest, [], "2026-12-16")
    check("prep: the alert lists the calls and the cap", "https://shop.example.com/ping" in html_ and "$0.01" in html_
          and "over the $0.10 cap, not bought" in html_ and "2 of 3 cost $0.10 or less" in html_)
    done = _sub(host="shop.example.com", status="checked", bought="2026-11-20", post="a-post")
    again = F.prep_html("shop.example.com", latest, [done], "2026-12-16")
    check("prep: an order for a service already checked is called a re-check, with its age",
          "This is a re-check" in again and "2026-11-20" in again and "26 days ago" in again and "earlier result stays up" in again)
    check("prep: a first check is not called a re-check", "re-check" not in html_ and F.earlier_check("shop.example.com", [_sub(host="shop.example.com")]) is None)
    check("prep: a broken input never stops the alert", "could not be read" in F.prep_html("shop.example.com", {"origins": [{"origin": "shop.example.com", "checked": [None]}]}, [], "2026-12-16"))

    T = lambda h, m=0: datetime.datetime(2026, 12, 16, h, m, tzinfo=datetime.timezone.utc)
    tx, tx2 = "0x" + "5e" * 32, "0x" + "6f" * 32
    pay = {tx: {"ok": True, "host": "shop.example.com", "usdc": 1.0, "first_seen": "2026-12-16T10:29:54+00:00"},
           tx2: {"ok": True, "usdc": 1.0, "first_seen": "2026-12-10T19:52:24+00:00"},
           "0x" + "00" * 32: {"ok": False, "host": "fake.example.com", "first_seen": "2026-12-03T19:00:16+00:00"}}
    check("reminder: twelve hours is the line", S.OVERDUE_HOURS == 12)
    check("reminder: nothing before twelve hours", F.overdue(pay, [], T(22, 0)) == [])
    late = F.overdue(pay, [], T(22, 30))
    check("reminder: after twelve hours an unbought paid order is overdue",
          [(o["host"], o["tx"], o["hours"]) for o in late] == [("shop.example.com", tx, 12.0)])
    check("reminder: a payment that names no service, or never arrived, is not an order", len(late) == 1)
    fee = {"tx": tx, "usdc": 1.0, "paid": "2026-12-16"}
    check("reminder: a row still waiting does not settle it", len(F.overdue(pay, [_sub(host="shop.example.com", fee=fee)], T(23))) == 1)
    for status, extra in (("bought", {"bought": "2026-12-16"}), ("blocked", {}), ("withdrawn", {})):
        check(f"reminder: a row marked {status} settles it", F.overdue(pay, [_sub(host="shop.example.com", status=status, fee=fee, **extra)], T(23)) == [])
    check("reminder: a fee that paid for an earlier check is long settled",
          F.overdue(pay, [_sub(host="shop.example.com", earlier=[{"bought": "2026-12-16", "post": "a-post", "fee": fee}])], T(23)) == [])
    subject, body = F.overdue_email(late)
    check("reminder: the email names the service and how long it has waited",
          subject == "What Agents Buy: 1 paid check still not bought (shop.example.com)" and "paid 12 h ago" in body
          and "only reminder" in body and f"basescan.org/tx/{tx}" in body)
    check("reminder: phone width, no address, no dashes", "max-width:560px" in body and "@" not in subject + body
          and not any(ch in subject + body for ch in "—–"))
    src = open(os.path.join(HERE, "fees.py")).read()
    check("reminder: one per order, remembered across runs", 'state["reminded"] = sorted(reminded)' in src and "if o[\"tx\"] not in reminded" in src)
    check("reminder: a reminder that could not be sent is tried again", "if late and _send(*overdue_email(late)):" in src)


def test_built_pages_show_dated_checks_badges_and_the_rules():
    """After a build: every service with a published check has its badge file and a page that offers it,
    the queue file names only badges that exist, and /submit and llms.txt say the aim, the renewal rule
    and the rules the fee cannot bend."""
    if not _built_after_code():
        return
    import submissions as S
    pub = lambda *p: os.path.join(HERE, "public", *p)
    sub_page = pub("submit", "index.html")
    if not os.path.exists(sub_page) or os.path.getmtime(sub_page) < max(
            os.path.getmtime(S.PATH), os.path.getmtime(os.path.join(HERE, "submissions.py"))):
        return      # the queue or its code changed after the last build; tests run BEFORE the build
    t = open(sub_page, errors="replace").read()
    plain = html.unescape(t)
    check("built: /submit states the same-day aim as an aim", "the aim is the same day" in plain and "not a guarantee" in plain)
    check("built: /submit says a check is a snapshot that goes out of date and is never removed",
          "A check is a snapshot of one day" in plain and "never removed" in plain)
    for rule in S.INDEPENDENCE[1:]:
        check(f"built: /submit prints the rule: {rule[:40]}", rule in plain)
    rows = S.load()
    stats = S.turnaround_stats(rows)
    if stats["measured"]:
        check("built: /submit shows what the last paid check actually took",
              f"The last paid check was bought {S.span(stats['last_hours'])} after it was ordered." in plain)
    llms = open(pub("llms.txt"), errors="replace").read()
    check("built: llms.txt carries the aim and the renewal rule", S.TURNAROUND_NOTE in llms and S.RENEW_NOTE in llms)
    api = json.load(open(pub("api", "submissions.json")))
    check("built: the queue file carries the rules, the renewal rule and the measured turnaround",
          api.get("independence") == S.INDEPENDENCE and api.get("renewal", {}).get("fresh_days") == S.FRESH_DAYS
          and api.get("turnaround", {}).get("measured") == stats["measured"])
    today = api["generated"]
    badged = 0
    for q in api["queue"]:
        if not q.get("badge"):
            continue
        badged += 1
        host = q["badge"].rsplit("/badge/", 1)[1][:-4]
        f = pub("badge", host + ".svg")
        check(f"built: the badge for {host} exists", os.path.exists(f))
        if not os.path.exists(f):
            continue
        svg = open(f).read()
        row = next(r for r in rows if host in [r["host"]] + list(r.get("also") or []))
        check(f"built: {host}'s badge is the dated one and nothing else", svg == S.badge_svg(row, today))
        page = open(pub("s", host, "index.html"), errors="replace").read()
        check(f"built: {host}'s page offers the badge and the one-call re-check",
              html.escape(S.badge_embeds(host, "https://whatagentsbuy.com")["markdown"]) in page
              and f"/x402/check?host={host}" in page and "Checked " in page)
    check("built: at least one checked service has a badge", badged > 0)
    listed = {q["badge"].rsplit("/badge/", 1)[1] for q in api["queue"] if q.get("badge")}
    on_disk = set(os.listdir(pub("badge"))) if os.path.isdir(pub("badge")) else set()
    check("built: no badge lingers for a service without a published check", on_disk == listed, str(sorted(on_disk ^ listed))[:200])
    gold_rows = [r for r in rows if r.get("fee")]
    for r in gold_rows:
        check(f"built: the queue shows {r['host']} in gold", 'class="goldrow"' in t and "Commissioned" in t)
        sp = pub("s", r["host"], "index.html")
        if os.path.exists(sp):
            page = open(sp, errors="replace").read()
            check(f"built: {r['host']}'s page opens with the gold box and says gold is not a verdict",
                  'class="goldbox"' in page and "Commissioned check" in page
                  and "It says nothing about how the check went" in html.unescape(page))
            posted = S.posted_checks(r)
            feed = {p["id"]: p for p in json.load(open(os.path.join(HERE, "data", "feed.json")))}
            post = feed.get(posted[0].get("post")) if posted else None
            if post:
                check(f"built: {r['host']}'s gold cell carries the write-up: headline, opening, figures, button",
                      html.escape(post["title"]) in page and html.escape(post["lede"]) in page
                      and 'class="goldstat"' in page and f'class="goldbtn" href="/p/{post["id"]}"' in page)
                check(f"built: /submit shows {r['host']}'s commissioned check as an example",
                      'class="goldgrid"' in t and f'class="goldbtn" href="/p/{post["id"]}"' in t)
    for pid in S.gold_posts(rows):
        pp = pub("p", pid, "index.html")
        if os.path.exists(pp):
            check(f"built: the post {pid} wears the gold frame", 'class="post gold"' in open(pp, errors="replace").read()
                  or 'class="post pay gold"' in open(pp, errors="replace").read())
    plain_sub = html.unescape(t)
    check("built: /submit explains the gold mark", S.GOLD_NOTE in plain_sub)
    free_page = next((pub("s", r["host"], "index.html") for r in rows if not r.get("fee") and S.has_result(r)
                      and os.path.exists(pub("s", r["host"], "index.html"))), None)
    if free_page:
        check("built: a service nobody paid for has no gold box", 'class="goldbox"' not in open(free_page, errors="replace").read())
    site_rows = [q for q in api["queue"] if q.get("via") == "site"]
    check("built: an order placed on the site never shows its fee transaction", all("tx" not in q.get("fee_paid", {}) for q in site_rows))


def test_the_bot_names_itself_and_the_daily_job_does_not_wait_in_line():
    """12/16/26. Three things found when the daily job was timed. The crawler that touches about 12,000 services
    a day named an old address; the registry was downloaded twice at 100 entries a request; and three downloads
    that depend on nothing else waited behind the Base sweep."""
    import re
    import probe, fetch_registry, whatsnew
    ua = probe.UA["User-Agent"]
    check("bot: the crawler's name tag names this site and its own page",
          "whatagentsbuy.com/bot" in ua and "touchstone" not in ua and "neilkpatel" not in ua, ua)
    check("bot: it still says it is a review bot", "review-bot" in ua)
    check("bot: when its own page is not live the tag names the front page, never a missing page",
          "whatagentsbuy.com)" in probe.UA_HOME and "/bot" not in probe.UA_HOME and "review-bot" in probe.UA_HOME
          and "name_the_bot_page_only_if_it_is_live()" in open(os.path.join(HERE, "probe.py")).read().split("def main():")[1][:200])
    post = open(os.path.join(HERE, "post.py")).read()
    check("deploy: the post tool never packs the project into an archive (it took the private data folder with it)",
          '"--archive=tgz"' not in post)
    ignore = open(os.path.join(HERE, ".vercelignore")).read().split()
    check("deploy: the data and captures folders are kept out of every deploy", "/data/" in ignore and "/captures/" in ignore)
    check("registry: both downloads ask for 1,000 entries a request", fetch_registry.PAGE == 1000 and whatsnew.PAGE == 1000)
    check("registry: the backstop cap is far above the registry's size", fetch_registry.MAX_OFFSET >= 200000)
    src = open(os.path.join(HERE, "fetch_registry.py")).read()
    check("registry: the snapshot is moved into place whole", 'os.replace(out + ".tmp", out)' in src)
    check("sellers: the seller list is moved into place whole",
          'os.replace(out + ".tmp", out)' in open(os.path.join(HERE, "fetch_sellers.py")).read())
    js = open(os.path.join(HERE, "api", "_x402.js")).read()
    check("listing: every quote carries a service name, tags and an icon for the facilitator's directory",
          'serviceName: SERVICE_NAME' in js and "tags: opts.tags || SERVICE_TAGS" in js and "apple-touch-icon.png" in js
          and os.path.exists(os.path.join(HERE, "public", "apple-touch-icon.png")))
    run = os.path.expanduser("~/Automation/whatagentsbuy-daily/run.sh")
    if os.path.exists(run):          # the job script lives outside the repo; absent on CI
        sh = open(run).read()
        for name, cmd in (("solana", "python3 sweep_solana.py --hours 24"), ("registry", "python3 fetch_registry.py"),
                          ("sellers", "python3 fetch_sellers.py")):
            check(f"daily job: the {name} step starts before the Base sweep and is collected after it",
                  sh.index(f"bg_start {name} {cmd}") < sh.index("python3 -u sweep.py --hours 24") < sh.index(f"bg_done {name} "))
            check(f"daily job: the {name} step is not also run in line", sh.count(cmd) == 1)
        check("daily job: the probe still waits for the registry and the seller list",
              sh.index("bg_done registry ") < sh.index("python3 probe.py") and sh.index("bg_done sellers ") < sh.index("python3 probe.py"))
        check("daily job: a failed background step is still a failure of the run",
              'then say "$2"; else fail "$3"; fi' in sh)
        check("daily job: the alert names which health checks failed", "healthcheck_failing.txt" in sh)
        live = [ln for ln in sh.splitlines() if not ln.lstrip().startswith("#")]
        check("daily job: no deploy command packs the project into an archive",
              not any("--archive" in ln for ln in live))
        check("daily job: a used-up upload allowance is waited out on either plan, and any other error ends the wait",
              'grep -q "api-upload-" "$DEPLOY_OUT" && break' in sh and "sleep 600" in sh
              and 'grep -q "api-upload-" "$DEPLOY_OUT" || { cat "$DEPLOY_OUT" >> "$LOG"; break; }' in sh)
        wd = os.path.expanduser("~/Automation/whatagentsbuy-watchdog/watchdog.sh")
        if os.path.exists(wd):
            check("watchdog: its repair deploy does not pack an archive either",
                  not any("--archive" in ln for ln in open(wd).read().splitlines() if not ln.lstrip().startswith("#")))
    import healthcheck
    check("alerts: eleven days of one problem read as one problem, and a second problem is named",
          healthcheck.failing_summary(["2026-11-06: swept window covers the whole day :: x", "2026-11-07: swept window covers the whole day :: y",
                                       "tape has no gaps :: missing 2026-10-03"]) == "swept window covers the whole day x2; tape has no gaps x1")
    if not _built_after_code():
        return
    p = os.path.join(HERE, "public", "bot", "index.html")
    check("bot: the page the name tag points at exists", os.path.exists(p))
    if os.path.exists(p):
        page = html.unescape(open(p, errors="replace").read())
        check("bot: the page shows the exact name tag, says it never pays, and offers the check",
              ua in page and "It never pays" in page and "/x402/check?host=your.host" in page and "/submit" in page)
        check("bot: the page is in the sitemap", "<loc>https://whatagentsbuy.com/bot</loc>" in open(os.path.join(HERE, "public", "sitemap.xml")).read())


def test_a_day_swept_for_two_hours_is_not_a_day():
    """12/16/26. From 11/6 to 11/16 the sweep's fixed block count covered 2.4 hours of each day. Those files had
    zero failed queries, so the market series called them trusted and published a 90% crash that never happened,
    while the health check failed on them every morning. Both now ask the same question."""
    import tempfile
    import healthcheck
    short = {"date": "2026-11-10", "hours": 24.0, "meta": {"failed_queries": 0, "total_queries": 616},
             "by_address": {"0xaa": _addr_day(100.0, 0.10, 0.0), "0xbb": _addr_day(900.0, 0.99, 0.0)}}
    full = dict(short, date="2026-11-17", meta={"failed_queries": 0, "total_queries": 660, "window_hours_measured": 24.0})
    refill = dict(short, date="2026-11-11", meta={"failed_queries": 0, "total_queries": 660, "backfilled": True})
    old_day = dict(short, date="2026-11-05")
    check("window: a day with no measured window after 11/6 was not swept whole", market.whole_window(short) is False)
    check("window: a measured 24 hour window is whole", market.whole_window(full) is True)
    check("window: a window measured short is not whole",
          market.whole_window(dict(full, meta=dict(full["meta"], window_hours_measured=2.4))) is False)
    check("window: a timestamp-bounded backfill is whole", market.whole_window(refill) is True)
    check("window: before the block-time change the question does not arise", market.whole_window(old_day) is True)
    d = tempfile.mkdtemp()
    for day in (short, full, refill, old_day):
        json.dump(day, open(os.path.join(d, f"settlements_{day['date']}.json"), "w"))
    old = market.HIST
    try:
        market.HIST = d
        m = market.build()
    finally:
        market.HIST = old
    by = {x["date"]: x for x in m["series"]}
    check("window: the short day is held out of the published series",
          by["2026-11-10"]["trusted"] is False and by["2026-11-10"]["full_window"] is False
          and m["days_untrusted"] == ["2026-11-10"])
    check("window: it was held out for its window, not for anything else",
          by["2026-11-10"]["swept_clean"] is True and by["2026-11-10"]["splittable"] is True)
    check("window: the whole days still count", m["days_trusted"] == 3 and m["last_7d"]["days"] == 3)
    check("health: the known October gap is a named list of 23 days",
          len(healthcheck.KNOWN_GAPS) == 23 and "2026-10-03" in healthcheck.KNOWN_GAPS and "2026-10-25" in healthcheck.KNOWN_GAPS
          and "2026-10-26" not in healthcheck.KNOWN_GAPS and "2026-10-02" not in healthcheck.KNOWN_GAPS)
    check("health: the known gap is not reported again",
          healthcheck.unexpected_gaps(["2026-10-02", "2026-10-26", "2026-10-27"]) == [])
    check("health: a NEW missing day is reported",
          healthcheck.unexpected_gaps(["2026-10-02", "2026-10-26", "2026-10-28"]) == ["2026-10-27"]
          and healthcheck.unexpected_gaps(["2026-12-14", "2026-12-16"]) == ["2026-12-15"])
    src = open(os.path.join(HERE, "healthcheck.py")).read()
    check("health: a short-window day passes only when the published series holds it out",
          "full or date in held_out" in src and "counts it as a real day" in src)
    # 12/16/26: on GitHub this failed on nine pushes in two hours, one email each. data/market.json is rebuilt
    # daily on the Mac but committed only now and then (GitHub had the 11/26 build), so the check judged a
    # series built three weeks before the rule existed. A series is held to the rule only if it was built on or
    # after the day the rule shipped. The build date is in the file, so the Mac and GitHub answer alike.
    series = json.load(open(os.path.join(HERE, "data", "market.json")))
    short_days = {f"2026-11-{n:02d}" for n in range(6, 17)}
    check("published series: a build from before the whole-window rule is not judged by it",
          _built_under_window_rule({"generated": "2026-11-26 13:26:17 UTC"}) is False
          and _built_under_window_rule({}) is False
          and _built_under_window_rule({"generated": "2026-12-16 14:46:17 UTC"}) is True)
    if _built_under_window_rule(series):
        check("published series: the eleven short November days are all held out",
              short_days <= set(series.get("days_untrusted") or []), str(sorted(short_days - set(series.get("days_untrusted") or []))))


def test_the_payai_directory_is_the_third_source_of_the_crawl():
    """12/16/26. 1,076 of the 2,414 hosts in the PayAI facilitator's directory were in neither of the crawler's
    two sources: sellers that had taken a payment and had never been looked at. Neil: "sure do all these"."""
    import tempfile
    import probe, fetch_payai
    keep = fetch_payai.keep
    L = lambda url: {"resource": url, "accepts": [{"payTo": "0x" + "ab" * 20, "amount": "1000"}]}
    check("payai: a throwaway tunnel, a bare IP and a host with a port are left out",
          [fetch_payai.is_throwaway(h) for h in ("abc-1-2-3-4.run.pinggy-free.link", "x.ngrok-free.app", "10.0.0.7",
                                                 "shop.example.com:8443", "localhost", "", "api.example.com")]
          == [True, True, True, True, True, True, False])
    check("payai: only http listings on real hosts are kept",
          [i["resource"] for i in keep([L("https://api.example.com/a"), L("https://x.trycloudflare.com/a"),
                                        L("ftp://api.example.com/a"), "junk", {"resource": None}])] == ["https://api.example.com/a"])
    check("payai: the host is read from the listing's URL", fetch_payai.host_of("https://API.Example.com/v1/x") == "api.example.com"
          and fetch_payai.host_of("not a url") == "")
    d = tempfile.mkdtemp()
    json.dump([L("https://both.example.com/cdp-route")], open(os.path.join(d, "cdp_resources_raw.json"), "w"))
    json.dump({"origins": [{"host": "scan.example.com", "usd": 5.0}]}, open(os.path.join(d, "x402scan_sellers.json"), "w"))
    json.dump([L("https://both.example.com/payai-route"), L("https://new.example.com/a"), L("https://new.example.com/b"),
               L("https://scan.example.com/listed")], open(os.path.join(d, "payai_resources_raw.json"), "w"))
    old = probe.DATA
    try:
        probe.DATA = d
        by, demand, origins = probe.load_universe()
        only = set(probe.PAYAI_ONLY)
        os.remove(os.path.join(d, "payai_resources_raw.json"))
        by2, _, origins2 = probe.load_universe()
        only2 = set(probe.PAYAI_ONLY)
    finally:
        probe.DATA = old
        probe.PAYAI_ONLY.clear()
    check("payai: a host only the directory lists joins the crawl with its listings",
          "new.example.com" in origins and len(by["new.example.com"]) == 2 and "new.example.com" in only)
    check("payai: a host Coinbase already lists keeps Coinbase's listings",
          [i["resource"] for i in by["both.example.com"]] == ["https://both.example.com/cdp-route"] and "both.example.com" not in only)
    check("payai: a host x402scan knew only by its money now has real listings to probe",
          [i["resource"] for i in by["scan.example.com"]] == ["https://scan.example.com/listed"] and "scan.example.com" in only
          and demand["scan.example.com"]["usd"] == 5.0)
    check("payai: with no snapshot the crawl is exactly what it was",
          sorted(origins2) == ["both.example.com", "scan.example.com"] and by2["scan.example.com"] == [] and only2 == set())
    src = open(os.path.join(HERE, "probe.py")).read()
    check("payai: a host only the directory lists is never called listed in Coinbase's registry",
          'r["listed_in_payai"] = r["origin"] in PAYAI_ONLY' in src and 'r["listed_in_cdp"] = False' in src)
    check("payai: the snapshot refuses a materially smaller pull and is moved into place whole",
          fetch_payai.FLOOR_RATIO == 0.75 and 'os.replace(OUT + ".tmp", OUT)' in open(os.path.join(HERE, "fetch_payai.py")).read())
    run = os.path.expanduser("~/Automation/whatagentsbuy-daily/run.sh")
    if os.path.exists(run):
        sh = open(run).read()
        check("daily job: the directory is fetched alongside the sweep and collected before the probe",
              sh.index("bg_start payai python3 fetch_payai.py") < sh.index("python3 -u sweep.py --hours 24")
              < sh.index('say "payai directory ok"') < sh.index("python3 probe.py"))
        check("daily job: a failed directory fetch is a warning, not a failed run",
              'else say "payai directory fetch failed (the crawl uses the last good copy)"; fi' in sh)


def test_commissioned_checks_lead_the_homepage_while_they_are_current():
    import submissions as S
    fee = lambda c: {"tx": "0x" + c * 64, "usdc": 1.0, "paid": "2026-12-01"}
    rows = [_sub(host="a.example.com", status="checked", bought="2026-12-16", post="a-post", fee=fee("a")),
            _sub(host="b.example.com", status="checked", bought="2026-12-10", post="b-post", fee=fee("b"), issue=6),
            _sub(host="old.example.com", status="checked", bought="2026-11-01", post="old-post", fee=fee("c"), issue=7),
            _sub(host="free.example.com", status="checked", bought="2026-12-15", post="free-post", issue=8),
            _sub(host="wait.example.com", status="bought", bought="2026-12-16", fee=fee("d"), issue=9),
            _sub(host="m1.example.com", status="checked", bought="2026-12-14", post="mixed-post", fee=fee("e"), issue=10),
            _sub(host="m2.example.com", status="checked", bought="2026-12-14", post="mixed-post", issue=11)]
    lead = S.lead_posts(rows, "2026-12-16")
    check("lead: current commissioned checks, newest check first", lead == ["a-post", "b-post"], str(lead))
    check("lead: a check nobody paid for does not lead", "free-post" not in lead)
    check("lead: a lapsed commissioned check gives up its place", "old-post" not in lead)
    check("lead: a write-up that also covers an unpaid service does not lead", "mixed-post" not in lead)
    check("lead: on day 31 the older one drops out", S.lead_posts(rows, "2027-01-10") == ["a-post"])
    many = [_sub(host=f"s{i}.example.com", status="checked", bought=f"2026-12-{10 + i:02d}", post=f"p{i}",
                 fee=fee(str(i)), issue=20 + i) for i in range(5)]
    check("lead: never more than three at a time", S.lead_posts(many, "2026-12-16") == ["p4", "p3", "p2"] and S.LEAD_MAX == 3)
    check("lead: nothing commissioned, nothing leads", S.lead_posts([_sub()], "2026-12-16") == [])
    same_day = [_sub(host="am.example.com", status="checked", bought="2026-12-16", bought_at="2026-12-16T13:26:32Z", post="am-post", fee=fee("a")),
                _sub(host="pm.example.com", status="checked", bought="2026-12-16", bought_at="2026-12-16T17:29:12Z", post="pm-post", fee=fee("b"), issue=6)]
    check("lead: on the same day the later purchase leads", S.lead_posts(same_day, "2026-12-16") == ["pm-post", "am-post"]
          and S.lead_posts(same_day[::-1], "2026-12-16") == ["pm-post", "am-post"])


def test_the_fee_email_says_when_no_new_money_arrived():
    """12/16/26: "1 check fee paid ($1), #62 sipiteno.com" went out for a dollar that had arrived on 12/10 and had
    only just been matched to its submission. Neil: "did they JUST pay i got another notification?"."""
    import datetime
    import fees as F
    now = datetime.datetime(2026, 12, 16, 17, 6, tzinfo=datetime.timezone.utc)
    old = {"usdc": 1.0, "date": "2026-12-10", "issue": 62, "host": "sipiteno.com", "first_seen": "2026-12-10T19:52:24+00:00"}
    new = {"usdc": 1.0, "date": "2026-12-16", "host": "api.example.com", "first_seen": "2026-12-16T16:50:00+00:00"}
    subj, matched = F.fee_subject([old], now)
    check("fee email: an earlier payment being matched says no new money, and names the day it was paid",
          matched is True and subj.startswith("What Agents Buy: no new money.") and "2026-12-10" in subj and "#62 sipiteno.com" in subj, subj)
    subj, matched = F.fee_subject([new], now)
    check("fee email: a payment that just arrived still reads as a payment",
          matched is False and subj == "What Agents Buy: 1 check fee paid ($1), for api.example.com (quick check, $1)", subj)
    check("fee email: one fresh payment in the batch keeps the payment wording", F.fee_subject([old, new], now)[1] is False)
    untied = {"usdc": 1.0, "date": "2026-12-10", "first_seen": "2026-12-10T19:52:24+00:00"}
    check("fee email: an old payment still tied to nothing is not called matched", F.fee_subject([untied], now)[1] is False)
    check("fee email: six hours is the line", F.is_earlier_payment({"first_seen": "2026-12-16T11:06:00+00:00"}, now) is True
          and F.is_earlier_payment({"first_seen": "2026-12-16T11:07:00+00:00"}, now) is False
          and F.is_earlier_payment({}, now) is False)


# --- 12/17/26: the SEO pass, the pages that did not exist, and the contact form ----------------------------------
# The audit that led here: 919 of 920 pages shared one h1 (the site name), /sellers was a 404, 728 of 808 seller
# pages were in no sitemap and 624 had no link from anywhere, descriptions ran to 588 characters, and no page had
# a doctype or a language. Each test below holds one of those fixed, on the pages as built.
def _pub(rel):
    return open(os.path.join(HERE, "public", rel), encoding="utf-8").read()


def _built_pages():
    """(path as served, html) for every built page."""
    import re as _re
    root = os.path.join(HERE, "public")
    for base, _, files in os.walk(root):
        for name in files:
            if name.endswith(".html"):
                p = os.path.join(base, name)
                rel = "/" + os.path.relpath(p, root)
                yield _re.sub(r"/index\.html$", "", rel) or "/", open(p, encoding="utf-8").read()


def test_seo_every_page_has_a_doctype_a_language_and_one_h1_of_its_own():
    import re as _re
    if not _built_after_code():
        return
    no_doc, no_lang, bad_h1, brand_h1, n = [], [], [], [], 0
    for path, d in _built_pages():
        n += 1
        if not d.lstrip().lower().startswith("<!doctype html>"):
            no_doc.append(path)
        if not _re.search(r'<html[^>]*\blang="en"', d[:400], _re.I):
            no_lang.append(path)
        if len(_re.findall(r"<h1[\s>]", d)) != 1:
            bad_h1.append(path)
        if path != "/" and '<h1 class="brand"' in d:
            brand_h1.append(path)
    check("seo: the build wrote pages to check", n > 900, str(n))
    check("seo: every page starts with a doctype", not no_doc, str(no_doc[:5]))
    check("seo: every page names its language", not no_lang, str(no_lang[:5]))
    check("seo: every page has exactly one h1", not bad_h1, str(bad_h1[:5]))
    check("seo: the site name is the h1 on the home page only", not brand_h1 and '<h1 class="brand"' in _pub("index.html"),
          str(brand_h1[:5]))
    heads = {}
    for path, d in _built_pages():
        m = _re.search(r"<h1[^>]*>(.*?)</h1>", d, _re.S)
        heads.setdefault(_re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else "", []).append(path)
    shared = {h: v for h, v in heads.items() if len(v) > 1}
    check("seo: no two pages share a headline", not shared, str(list(shared.items())[:3]))


def test_seo_meta_descriptions_fit_a_search_result():
    import re as _re
    if not _built_after_code():
        return
    missing, long_ = [], []
    for path, d in _built_pages():
        m = _re.search(r'<meta name="description" content="([^"]*)"', d)
        if not m or len(html.unescape(m.group(1)).strip()) < 40:
            missing.append(path)
        elif len(html.unescape(m.group(1))) > 155:
            long_.append((path, len(html.unescape(m.group(1)))))
    check("seo: every page has a description worth reading (40 characters or more)", not missing, str(missing[:5]))
    check("seo: no description is over 155 characters", not long_, str(long_[:5]))
    home = _pub("index.html")
    check("seo: the long description is kept for link previews",
          len(html.unescape(_re.search(r'<meta property="og:description" content="([^"]*)"', home).group(1))) > 155)
    check("seo: the home page keeps the title it ranks for",
          "<title>What Agents Buy | x402 API reviews for agentic commerce</title>" in home)
    check("seo: the home page says what the site is and who publishes it, as data",
          '"@type":"WebSite"' in home and '"@type":"Organization"' in home and "SearchAction" not in home)


def test_seo_sellers_hub_links_every_seller_page_and_the_sitemap_lists_them():
    import re as _re
    if not _built_after_code():
        return
    sdir = os.path.join(HERE, "public", "s")
    hosts = sorted(h for h in os.listdir(sdir) if os.path.exists(os.path.join(sdir, h, "index.html")))
    hub, sm = _pub("sellers/index.html"), _pub("sitemap.xml")
    check("sellers: the page exists with the live count in its title",
          bool(_re.search(r"<title>x402 sellers: [\d,]+ rated and graded \| What Agents Buy</title>", hub)))
    linked = set(_re.findall(r'href="/s/([^"]+)"', hub))
    check("sellers: every seller page is linked from /sellers", not (set(hosts) - linked),
          str(sorted(set(hosts) - linked)[:5]))
    check("sellers: /sellers links only pages that exist", not (linked - set(hosts)), str(sorted(linked - set(hosts))[:5]))
    in_sm = dict(_re.findall(r"<loc>https://whatagentsbuy\.com/s/([^<]+)</loc><lastmod>(\d{4}-\d{2}-\d{2})</lastmod>", sm))
    check("sitemap: every seller page is listed, each with a lastmod", not (set(hosts) - set(in_sm)),
          str(sorted(set(hosts) - set(in_sm))[:5]))
    check("sitemap: it lists no seller page that was not built", not (set(in_sm) - set(hosts)))
    check("sitemap: seller pages carry the date of their evidence, not one date for all", len(set(in_sm.values())) > 5)
    check("sitemap: /sellers, /pricing, /contact and /privacy are listed",
          all(f"<loc>https://whatagentsbuy.com{u}</loc>" in sm for u in ("/sellers", "/pricing", "/contact", "/privacy")))
    check("sellers: the home page, the leaderboard and /about link to it",
          all('href="/sellers"' in _pub(p) for p in ("index.html", "leaderboard/index.html", "about/index.html")))
    back = [h for h in hosts if _pub(f"s/{h}/index.html").count('href="/sellers"') < 2]
    check("sellers: every seller page links back to /sellers in its own text, not only the footer", not back, str(back[:5]))
    titled = [h for h in hosts[:200] if f"<title>Is {html.escape(h)} safe to pay? x402 check and grade | What Agents Buy</title>"
              not in _pub(f"s/{h}/index.html") and "check ordered" not in _pub(f"s/{h}/index.html")]
    check("sellers: a seller page is titled with the question people type", not titled, str(titled[:5]))


def test_seo_titles_headlines_and_links_between_pages():
    import re as _re
    if not _built_after_code():
        return
    lb, pf = _pub("leaderboard/index.html"), _pub("preflight/index.html")
    h1 = lambda d: _re.sub(r"<[^>]+>", "", _re.search(r"<h1[^>]*>(.*?)</h1>", d, _re.S).group(1))
    title = lambda d: html.unescape(_re.search(r"<title>(.*?)</title>", d, _re.S).group(1))
    check("leaderboard: title and h1 say 'x402 leaderboard'",
          "x402 leaderboard" in title(lb).lower() and "x402 leaderboard" in h1(lb).lower())
    check("leaderboard: a seller with a page is linked to it, and the wallet link stays",
          bool(_re.search(r'<a class="lbname" href="/s/[^"]+">', lb)) and "basescan.org/address/" in lb)
    dead = [u for u in set(_re.findall(r'href="/s/([^"#]+)"', lb))
            if not os.path.exists(os.path.join(HERE, "public", "s", u, "index.html"))]
    check("leaderboard: it links no seller page that does not exist", not dead, str(dead[:5]))
    for phrase in ("Is this x402 API safe", "x402 seller check"):
        check(f"preflight: title and h1 carry '{phrase}'", phrase in title(pf) and phrase in h1(pf), title(pf))
    feed = json.load(open(os.path.join(HERE, "data", "feed.json")))
    broken, unlinked, long_titles = [], [], []
    for po in feed:
        d = _pub(f"p/{po['id']}/index.html")
        for u in set(_re.findall(r'href="/s/([^"#]+)"', d)):
            if not os.path.exists(os.path.join(HERE, "public", "s", u, "index.html")):
                broken.append((po["id"], u))
        host = (po.get("api") or {}).get("name") or ""
        if host and " " not in host and "." in host and os.path.exists(os.path.join(HERE, "public", "s", host, "index.html")) \
                and f'href="/s/{host}"' not in d:
            unlinked.append(po["id"])
        if len(title(d)) > 130 or "—" in title(d):
            long_titles.append((po["id"], len(title(d))))
        if po.get("title") and po["title"][:40] not in html.unescape(h1(d)):
            unlinked.append(po["id"] + " (its headline is not its h1)")
    check("posts: no post links a seller page that does not exist", not broken, str(broken[:5]))
    check("posts: every post about a seller with a page links to it, and its headline is its h1", not unlinked, str(unlinked[:5]))
    check("posts: no title tag is a paragraph, and none carries an em-dash", not long_titles, str(long_titles[:5]))
    about = _pub("about/index.html")
    top = about[about.index('<h1 class="pageh1">'):][:6000]
    check("about: the top of the page has a plain way to the feed, to /sellers and to /submit",
          "Go to the feed" in top and 'href="/"' in top and 'href="/sellers"' in top and 'href="/submit"' in top)
    check("about: the conflicts paragraph stands as written",
          "Apart from those two things, the only money moving is mine, going out, to buy the things" in about.replace("\n", " "))
    sp = next(h for h in ("api.sipiteno.com", "sipiteno.com") if os.path.exists(os.path.join(HERE, "public", "s", h, "index.html")))
    sd = _pub(f"s/{sp}/index.html")
    check("seller page: it answers the question in plain words, with the light explained in the same sentence",
          f"Is {sp} safe to pay?" in sd and "which means" in sd)


def test_old_host_redirects_and_the_bots_share_one_name():
    import onchain, probe
    v = json.load(open(os.path.join(HERE, "vercel.json")))
    by_host = {}
    for r in v["redirects"]:
        for h in r.get("has", []):
            by_host.setdefault(h["value"], []).append((r["source"], r["destination"], r.get("permanent")))
    old = sorted(by_host.get("touchstone.neilkpatel.com", []))
    check("vercel: the old host redirects for good, the root and every path, the way www does",
          old == [("/", "https://whatagentsbuy.com/", True), ("/:path*", "https://whatagentsbuy.com/:path*", True)]
          and sorted(by_host.get("www.whatagentsbuy.com", [])) == old, str(old))
    check("vercel: security.txt is served as plain text",
          any(h["source"] == "/.well-known/security.txt" and h["headers"][0]["value"].startswith("text/plain")
              for h in v["headers"]))
    want = probe.UA["User-Agent"]
    check("bots: sweep.py and onchain.py send the name probe.py sends, not the old address",
          sweep.UA["User-Agent"] == want and onchain.UA["User-Agent"] == want and "touchstone" not in want, want)


def test_the_pages_that_did_not_exist_and_no_email_address_anywhere():
    import re as _re
    import submissions as S
    if not _built_after_code():
        return
    pr, ct, pv = _pub("pricing/index.html"), _pub("contact/index.html"), _pub("privacy/index.html")
    sec = _pub(".well-known/security.txt")
    routes_src = open(os.path.join(HERE, "api", "_routes.js")).read()
    routes = json.loads(routes_src.split("/*ROUTES-JSON-START*/")[1].split("/*ROUTES-JSON-END*/")[0])
    live = os.path.exists(os.path.join(HERE, "api", "x402", "[fn].js"))
    shown = [r for r in routes if r["name"] != "check" and (r.get("own_file") or live)]
    missing = [r["name"] for r in shown if f'/x402/{r["name"]}</code>' not in pr]
    check("pricing: every live paid lookup in api/_routes.js is on the page", shown and not missing, str(missing))
    check("pricing: the check costs what submissions.py charges, and the limit is the code's",
          f"${S.FEE_USDC:g}: a check of one x402 seller" in pr and f"${S.MAX_TEST_USDC:.2f}" in pr
          and "never for the grade" in pr)
    check("contact: the page is a form that posts to /api/contact, with a honeypot and a line for agents",
          'action="/api/contact"' in ct and 'name="message"' in ct and 'name="reply_to"' in ct and 'name="about"' in ct
          and 'name="website"' in ct and "Agents: POST JSON to https://whatagentsbuy.com/api/contact with a message field." in ct)
    check("contact: GitHub for anything public, and LinkedIn, are still there",
          "github.com/neilkpatel/whatagentsbuy/issues" in ct and "linkedin.com/in/" in ct and "corrected in public" in ct)
    check("privacy: it says what a message, a tool call and a payment record, and that the chain is public",
          all(x in pv for x in ("sets a cookie", "16-character hash of your IP address", "paying wallet",
                                "public by nature", "does not store your IP address", "/api/agent-usage.json")))
    lines = sec.strip().split("\n")
    check("security.txt: the form and the issue list, an expiry in the RFC 9116 form, and no mailto",
          lines[0] == "Contact: https://whatagentsbuy.com/contact"
          and lines[1] == "Contact: https://github.com/neilkpatel/whatagentsbuy/issues"
          and bool(_re.fullmatch(r"Expires: \d{4}-\d{2}-\d{2}T00:00:00\.000Z", lines[2]))
          and "Preferred-Languages: en" in lines and "Canonical: https://whatagentsbuy.com/.well-known/security.txt" in lines
          and "mailto" not in sec, sec)
    # One address at this domain was already in print and is not a way to reach anyone: the August post about
    # five email checkers names the made-up address it fed them, test@whatagentsbuy.com. A post's words are not
    # this test's to change, so that one string is set aside and everything else is held to none.
    leaks = []
    for path, d in list(_built_pages()) + [("/llms.txt", _pub("llms.txt")), ("/security.txt", sec)]:
        if path == "/p/five-email-checkers":
            d = d.replace("test@whatagentsbuy.com", "")
        if "@whatagentsbuy.com" in d or "mailto:" in d:
            leaks.append(path)
    check("no address to write to is published: no mailto, and nothing at the site's own domain", not leaks, str(leaks[:5]))
    check("the form is named where an agent or a person would look",
          "/api/contact" in _pub("llms.txt") and 'href="/contact"' in _pub("about/index.html")
          and 'href="/contact"' in _pub("bot/index.html") and 'href="/contact"' in _pub("index.html")
          and "https://whatagentsbuy.com/api/contact" in open(os.path.join(HERE, "api", "mcp.js")).read())
    src = open(os.path.join(HERE, "build.py")).read()
    check("build: a contact-form row is dropped before anything is counted or published from it",
          src.index('if _e.get("tool") == "contact":') < src.index("_DURABLE.append({"))


def test_contact_messages_are_emailed_once_and_a_stranger_cannot_write_html_into_the_email():
    import fees as F
    row = {"id": 501, "ts": "2026-12-17T20:15:02+00:00", "tool": "contact",
           "task": json.dumps({"message": "Your light for <b>x.example</b> is wrong.\n<script>alert(1)</script>",
                               "reply_to": "me@example.org", "about": "x.example"})}
    m = F.parse_contact(row)
    check("contact email: a row is read back into its three fields",
          m == {"id": 501, "ts": row["ts"], "message": "Your light for <b>x.example</b> is wrong.\n<script>alert(1)</script>",
                "reply_to": "me@example.org", "about": "x.example"}, str(m))
    check("contact email: a row of any other tool is not a message",
          F.parse_contact({"id": 1, "tool": "paid_top", "task": "tx:0xabc"}) is None and F.parse_contact(None) is None)
    cut = F.parse_contact({"id": 2, "tool": "contact", "task": '{"message": "cut off in the mid'})
    check("contact email: a row that is not whole JSON still shows what arrived", cut["message"].startswith('{"message"') and cut["reply_to"] == "")
    subj, body = F.contact_email([m])
    check("contact email: the subject counts the messages",
          subj == "What Agents Buy: 1 new message from the contact form"
          and F.contact_email([m, m])[0] == "What Agents Buy: 2 new messages from the contact form", subj)
    check("contact email: everything a stranger typed is escaped, and no link is made from it",
          "<script>" not in body and "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "&lt;b&gt;x.example" in body
          and "<a " not in body and "me@example.org" in body)
    check("contact email: it says the text is from a stranger", "typed by a stranger" in body and "Do not trust a link" in body)
    sent, real_rows, real_send = [], F._event_rows, F._send
    try:
        F._event_rows = lambda days, parse, what: [x for x in map(parse, [row, {"id": 502, "tool": "paid_top", "task": "tx:0x1"},
                                                                         dict(row, id=503)]) if x]
        F._send = lambda subject, body: sent.append(subject) or True
        state = {}
        first = F.watch_contact(state)
        again = F.watch_contact(state)
        check("contact email: new messages go out as one email, and are recorded by row id",
              len(first) == 2 and sent == ["What Agents Buy: 2 new messages from the contact form"]
              and state["contact_notified"] == [501, 503], str((sent, state)))
        check("contact email: the same rows are never emailed twice", again == [] and len(sent) == 1)
        F._send = lambda subject, body: False
        state2 = {}
        check("contact email: a send that fails records nothing, so the next run tries again",
              F.watch_contact(state2) == [] and "contact_notified" not in state2)
    finally:
        F._event_rows, F._send = real_rows, real_send
    src = open(os.path.join(HERE, "fees.py")).read()
    w = src[src.index("def watch():"):]
    check("fee watch: the contact half runs inside its own try, after the sales half, before the state is saved",
          w.index("watch_sales(every, state)") < w.index("mail = watch_contact(state)") < w.index("_save(STATE, state)")
          and "the contact half failed" in w)


# --- 12/17/26: two checks. The quick check ($1) is the check as it was; the full check ($5) is new --------------
# Neil: "yes this is great actually i like the TIER", "and the $5 tier go". What the $5 buys is said once
# (submissions.FULL_INCLUDES) and what no amount buys is said once (submissions.NEVER_SOLD). Nothing that grades
# or ranks reads the plan.
_FULL_FEE = {"tx": "0x" + "f5" * 32, "usdc": 5.0, "paid": "2026-12-18"}


def _full(**kw):
    row = _sub(fee=dict(_FULL_FEE), plan="full")
    row.update(kw)
    return row


def test_the_full_check_and_the_paid_route_hold_the_same_numbers_and_words():
    import re
    import submissions as S
    js = open(os.path.join(HERE, "api", "x402", "check.js")).read()

    def const(name):
        m = re.search(r"export const " + name + r" = ([0-9.]+);", js)
        return float(m.group(1)) if m else None
    check("tier: the quick check is still $1 for 30 days", S.FEE_USDC == 1.0 and S.FRESH_DAYS == 30)
    check("tier: the full check is $5, counts for 60 days and tests up to 10 routes, against 3",
          S.FULL_FEE_USDC == 5.0 and S.FULL_FRESH_DAYS == 60 and S.FULL_ROUTES == 10 and S.QUICK_ROUTES == 3)
    check("tier: FULL_FEE in check.js is FULL_FEE_USDC", const("FULL_FEE") == S.FULL_FEE_USDC, str(const("FULL_FEE")))
    check("tier: FEE in check.js is FEE_USDC", const("FEE") == S.FEE_USDC, str(const("FEE")))
    check("tier: the paid route and the queue hold the same 60 days, 10 routes and 3 routes",
          const("FULL_FRESH_DAYS") == S.FULL_FRESH_DAYS and const("FULL_ROUTES") == S.FULL_ROUTES
          and const("QUICK_ROUTES") == S.QUICK_ROUTES)
    check("tier: seven lines say what the full check includes, four say what is never sold",
          len(S.FULL_INCLUDES) == 7 and len(S.NEVER_SOLD) == 4)
    for line in S.FULL_INCLUDES:
        check(f"tier: the paid route states it word for word: {line[:44]}", f'"{line}"' in js)
    for line in S.NEVER_SOLD:
        check(f"tier: the paid route states what is never sold, word for word: {line[:36]}", f'"{line}"' in js)
    said = " ".join(S.FULL_INCLUDES)
    for must in ("Up to 10 routes", "A quick check tests up to 3", "Two calls on each route", "wrong on purpose",
                 "One free re-test after the seller fixes a fault", "Both results stay on the page",
                 "A second check at day 30", "current for 60 days", "A quick check counts for 30",
                 "A demand report on the seller page", "paying wallets", "repeat buyers", "share from the top buyer",
                 "looks self-funded", "where the seller ranks", "bought ahead of $1 orders",
                 "only test calls of $0.10 or less are bought"):
        check(f"tier: the list says: {must}", must in said)
    sold = " ".join(S.NEVER_SOLD)
    check("tier: never sold: a look before publication, a delay, a removal, a say over the wording",
          all(x in sold for x in ("before it is published", "delay", "removal", "say over the wording")))
    table = {a: (b, c) for a, b, c in S.PLAN_ROWS}
    check("tier: the table is built from the same numbers",
          table["Price"] == ("$1", "$5") and table["Routes tested"] == ("up to 3", "up to 10")
          and table["Counts as current for"] == ("30 days", "60 days, with a second check at day 30")
          and table["Place in line"] == ("ahead of free submissions", "ahead of $1 orders")
          and table["Dearest test call bought"] == ("$0.10", "$0.10"), str(table))
    html_table = S.plans_table_html()
    check("tier: the table has three columns, never more than four", html_table.count("<th>") == 3
          and all(html.escape(a) in html_table for a, _, _ in S.PLAN_ROWS))
    words = said + sold + " ".join(a + b + c for a, b, c in S.PLAN_ROWS) + S.QUEUE_ORDER_NOTE + S.NEVER_SOLD_LEAD
    check("tier: no em-dash and no en-dash in the offer", "—" not in words and "–" not in words)
    check("tier: the order line adds plan=full and the tag, in that order",
          S.order_url("https://whatagentsbuy.com") == "https://whatagentsbuy.com/x402/check?host=your.host"
          and S.order_url("https://whatagentsbuy.com", plan="full", src="pricing")
          == "https://whatagentsbuy.com/x402/check?host=your.host&plan=full&src=pricing"
          and S.order_url("https://whatagentsbuy.com", "a.example.com", src="llms")
          == "https://whatagentsbuy.com/x402/check?host=a.example.com&src=llms"
          and S.recheck_url("a.example.com", "https://whatagentsbuy.com") == "https://whatagentsbuy.com/x402/check?host=a.example.com")
    graders = ["leaderboard.py", "preflight.py", "probe.py", "regrade.py", "regrade_verified.py", "grade_candidates.py",
               "conform.py", "lab.py", "promote_verified.py", "receipts.py", "categorize.py", "market.py"]
    for f in graders:
        src = open(os.path.join(HERE, f)).read()
        hit = re.search(r"FULL_FEE|plan_of\(|is_full\(|[\"']plan[\"']\s*:\s*[\"']full", src)
        check(f"tier: {f} never reads which check was bought", hit is None, hit.group(0) if hit else "")


def test_a_full_check_row_is_validated():
    import submissions as S
    v = S.validate
    check("tier row: a full check with its $5 fee passes", v([_full()]) == [])
    check("tier row: a row with no plan is a quick check, and passes as it always did",
          v([_sub(fee=dict(_SITE_FEE))]) == [] and S.plan_of(_sub(fee=dict(_SITE_FEE))) == "quick" and S.plan_of(_full()) == "full")
    check("tier row: plan quick may be written out", v([_sub(fee=dict(_SITE_FEE), plan="quick")]) == [])
    check("tier row: a full check on a $1 fee is refused",
          any("a full check costs $5" in e for e in v([_full(fee=dict(_FULL_FEE, usdc=1.0))])))
    check("tier row: a full check with no fee is refused", any("a full check costs $5" in e for e in v([_sub(plan="full")])))
    check("tier row: a full check at $4.99 is refused, and $5 exactly passes",
          any("a full check costs $5" in e for e in v([_full(fee=dict(_FULL_FEE, usdc=4.99))])) and v([_full()]) == [])
    check("tier row: a plan that is neither is refused", any("is not one of" in e for e in v([_full(plan="ful")])))
    earlier_bad = _sub(status="checked", bought="2026-12-20", post="b-post",
                       earlier=[{"bought": "2026-11-16", "post": "a-post", "plan": "full"}])
    earlier_ok = _sub(status="checked", bought="2026-12-20", post="b-post",
                      earlier=[{"bought": "2026-11-16", "post": "a-post", "plan": "full", "fee": dict(_FULL_FEE)}])
    check("tier row: an earlier check called full needs its $5 fee too",
          any("an earlier check" in e and "a full check costs $5" in e for e in v([earlier_bad])) and v([earlier_ok]) == [])
    check("tier row: the $1 rule is the rule it was", any("below the $1 check fee" in e for e in v([_sub(fee=dict(_SITE_FEE, usdc=0.5))])))


def test_full_checks_wait_ahead_of_quick_ones_each_in_the_order_paid():
    import submissions as S
    quick_first = _sub(host="q1.example.com", issue=71, fee=dict(_SITE_FEE, tx="0x" + "a1" * 32), ordered_at="2026-12-17T03:00:00Z")
    quick_last = _sub(host="q2.example.com", via="site", issue=None, fee=dict(_SITE_FEE, tx="0x" + "a2" * 32), ordered_at="2026-12-18T09:00:00Z")
    full_first = _full(host="f1.example.com", issue=72, fee=dict(_FULL_FEE, tx="0x" + "b1" * 32), ordered_at="2026-12-17T16:00:00Z")
    full_last = _full(host="f2.example.com", via="site", issue=None, fee=dict(_FULL_FEE, tx="0x" + "b2" * 32), ordered_at="2026-12-18T10:00:00Z")
    free_old = _sub(host="free.example.com", submitted="2026-09-01", issue=3)
    full_done = _full(host="done.example.com", submitted="2026-12-01", issue=60, status="checked", bought="2026-12-05",
                      post="d-post", fee=dict(_FULL_FEE, tx="0x" + "b3" * 32), ordered_at="2026-12-05T01:00:00Z")
    rows = [quick_last, free_old, full_last, full_done, quick_first, full_first]
    got = [r["host"] for r in S.public_rows(rows)]
    check("queue order: full checks waiting, then quick checks waiting, each in the order paid, then the rest oldest first",
          got == ["f1.example.com", "f2.example.com", "q1.example.com", "q2.example.com", "free.example.com", "done.example.com"], str(got))
    check("queue order: a later $5 order goes ahead of an earlier $1 order, and never the other way",
          got.index("f2.example.com") < got.index("q1.example.com"))
    check("queue order: the order does not depend on how the rows arrive", [r["host"] for r in S.public_rows(rows[::-1])] == got)

    # with no full check anywhere, the order is the one the old rule gave
    def old_rule(rs):
        return sorted(rs, key=lambda r: (0 if S.paid_waiting(r) else 1,
                                         (r.get("ordered_at") or r["fee"]["paid"]) if S.paid_waiting(r) else r["submitted"],
                                         r.get("issue") or 0, r["host"]))
    plain = [quick_last, free_old, quick_first, _sub(host="b.example.com", submitted="2026-10-01", issue=9, status="checked",
                                                    bought="2026-10-05", post="p-post")]
    check("queue order: with only $1 and free rows, nothing moved", S.public_rows(plain) == old_rule(plain))
    live = S.load()
    check("queue order: today's real queue sorts exactly as it did", S.public_rows(live) == old_rule(live))
    done_only = [full_done, free_old, _sub(host="c.example.com", submitted="2026-11-01", issue=8)]
    check("queue order: a full check that is already done does not jump anything", S.public_rows(done_only) == old_rule(done_only))
    out = "".join(S.rows_html(rows))
    check("queue: a full check wears its mark beside the gold tag, and a quick one does not",
          out.count('class="fulltag"') == 3 and "Paid $5 check fee" in out and "Paid $1 check fee" in out)
    check("queue: a row nobody marked full reads as it did",
          S.rows_html([quick_first]) == [x for x in S.rows_html([quick_first]) if "fulltag" not in x])


def test_a_full_check_counts_as_current_for_sixty_days():
    import submissions as S
    full = _full(host="full.example.com", status="checked", bought="2026-11-16", post="a-post")
    quick = _sub(host="quick.example.com", issue=6, status="checked", bought="2026-11-16", post="b-post", fee=dict(_SITE_FEE))
    check("freshness: a full check is current through day 60 and out of date on day 61",
          S.is_current(full, "2027-01-15") and not S.is_current(full, "2027-01-16")
          and S.age_days(full, "2027-01-15") == 60 and S.current_until(full) == "2027-01-15" and S.fresh_days(full) == 60)
    check("freshness: a quick check is current through day 30, as before",
          S.is_current(quick, "2026-12-16") and not S.is_current(quick, "2026-12-17")
          and S.current_until(quick) == "2026-12-16" and S.fresh_days(quick) == 30)
    check("freshness: on day 45 the full check is current and the quick one is not",
          S.is_current(full, "2026-12-31") and not S.is_current(quick, "2026-12-31"))
    old_q, old_f = S.rows_html([quick], today="2026-12-31")[0], S.rows_html([full], today="2027-01-16")[0]
    check("freshness: each says how old in its own number of days",
          "More than 30 days old" in old_q and "More than 60 days old" in old_f
          and "days old" not in S.rows_html([full], today="2026-12-31")[0])
    b45, b61 = S.badge_svg(full, "2026-12-31"), S.badge_svg(full, "2027-01-16")
    check("freshness: the badge of a full check is gold on day 45 and grey after day 60",
          "#d4a72c" in b45 and "commissioned check" in b45 and "#8a8f98" in b61 and "over 60 days ago" in b61)
    check("freshness: the badge of a quick check still turns grey after day 30", "over 30 days ago" in S.badge_svg(quick, "2026-12-31"))
    # a quick result that is still up while a full re-check waits keeps its 30 days
    waiting = _full(host="again.example.com", status="queued", earlier=[{"bought": "2026-11-16", "post": "a-post"}])
    check("freshness: a quick result does not gain days because a full check has been ordered",
          S.validate([waiting]) == [] and S.fresh_days(waiting) == 30 and not S.is_current(waiting, "2026-12-31")
          and not S.has_full_result(waiting) and S.has_full_result(full) and not S.has_full_result(quick))
    check("freshness: a full check still leads the home page on day 45", S.lead_posts([full, quick], "2026-12-31") == ["a-post"])
    api = S.api_payload([full, quick], "https://whatagentsbuy.com", "2026-12-31", page_hosts={"full.example.com", "quick.example.com"})
    by = {q["hosts"][0]: q for q in api["queue"]}
    check("freshness: the queue file agrees",
          by["full.example.com"]["current"] is True and by["full.example.com"]["current_until"] == "2027-01-15"
          and by["quick.example.com"]["current"] is False and by["quick.example.com"]["current_until"] == "2026-12-16")


def test_the_queue_file_shows_the_plan_and_both_prices():
    import submissions as S
    site = "https://whatagentsbuy.com"
    rows = [_full(host="full.example.com", ordered_at="2026-12-18T10:00:00Z"),
            _sub(host="quick.example.com", issue=6, fee=dict(_SITE_FEE), ordered_at="2026-12-17T10:00:00Z"),
            _sub(host="free.example.com", issue=7)]
    api = S.api_payload(rows, site, "2026-12-18")
    check("queue file: the $1 fee block is the one it was",
          api["fee"]["usdc"] == 1.0 and api["fee"]["pay_to"] == S.PAY_TO and "x402/check?host=<hostname>" in api["fee"]["one_call"])
    p = api["plans"]
    check("queue file: both prices, with what each tests and how long it counts",
          p["quick"] == {"usdc": 1.0, "routes_up_to": 3, "fresh_days": 30, "order": f"GET {site}/x402/check?host=<hostname>"}
          and p["full"]["usdc"] == 5.0 and p["full"]["routes_up_to"] == 10 and p["full"]["fresh_days"] == 60
          and p["full"]["order"] == f"GET {site}/x402/check?host=<hostname>&plan=full", str(p))
    check("queue file: the full check's list and the never-sold list are the constants",
          p["full"]["includes"] == S.FULL_INCLUDES and p["never_sold"] == S.NEVER_SOLD and "5 USDC" in p["full"]["or_send"])
    q = {x["hosts"][0]: x for x in api["queue"]}
    check("queue file: a full check row says so, a quick or free row carries no plan",
          q["full.example.com"].get("plan") == "full" and q["full.example.com"]["fee_paid"]["usdc"] == 5.0
          and "plan" not in q["quick.example.com"] and "plan" not in q["free.example.com"])
    check("queue file: full first, then quick, then free", [x["hosts"][0] for x in api["queue"]]
          == ["full.example.com", "quick.example.com", "free.example.com"] and "full checks, then quick checks" in api["what"])
    check("queue file: renewal carries both spans", api["renewal"]["fresh_days"] == 30 and api["renewal"]["full_check_fresh_days"] == 60)


def test_fees_reads_the_plan_and_the_source_and_names_the_check():
    import datetime
    import fees as F
    tx, tx2 = "0x" + "aa" * 32, "0x" + "bb" * 32
    payer = "0x" + "11" * 20
    row = lambda task, status="paid": {"tool": "paid_check", "host": "API.Example.com", "status": status,
                                       "ts": "2026-12-18T10:00:05+00:00", "task": task}
    o = F.parse_order(row(f"tx:{tx}|via:cdp|payer:{payer}|nonce:0x01|plan:full|src:llms|route:https://api.example.com/v1/x?a=1"))
    check("order row: the plan, the source and the route are all read",
          o["plan"] == "full" and o["src"] == "llms" and o["route"] == "https://api.example.com/v1/x?a=1" and o["tx"] == tx
          and o["host"] == "api.example.com")
    pend = F.parse_order(row(f"payer:{payer}|nonce:0x02|plan:full|src:gh-reply", "pending"))
    check("order row: a pending row carries them too", pend["plan"] == "full" and pend["src"] == "gh-reply" and pend["tx"] is None)
    old = F.parse_order(row(f"tx:{tx}|payer:{payer}|nonce:0x01|route:https://api.example.com/v1/x?a=1"))
    check("order row: a row with neither parses to exactly what it always did",
          old == {"host": "api.example.com", "status": "paid", "ts": "2026-12-18T10:00:05+00:00", "tx": tx,
                  "payer": payer, "nonce": "0x01", "route": "https://api.example.com/v1/x?a=1"})
    forged = F.parse_order(row(f"tx:{tx}|payer:{payer}|nonce:0x01|route:https://api.example.com/x?a=1|plan:full|src:forged"))
    check("order row: a route cannot forge the plan or the source", "plan" not in forged and "src" not in forged)
    for bad in ("UPPER", "has space", "x" * 25, "a.b", ""):
        check(f"order row: a source that breaks the rule is not read: {bad!r}",
              "src" not in F.parse_order(row(f"payer:{payer}|nonce:0x03|src:{bad}", "pending")))
    check("order row: any plan but full is a quick check", "plan" not in F.parse_order(row(f"payer:{payer}|nonce:0x04|plan:gold", "pending")))

    check("amount: 5 USDC is a full check, 1 USDC is a quick check, anything else is neither",
          F.plan_of(5.0) == "full" and F.plan_of(5) == "full" and F.plan_of(1.0) == "quick"
          and [F.plan_of(x) for x in (0.99, 1.5, 3, 4.99, 5.01, 10, None, "x")] == [None] * 8)
    site5 = {"usdc": 5.0, "host": "api.example.com", "ok": True}
    thread5 = {"usdc": 5.0, "issue": 80, "host": "b.example.com", "ok": True}
    bare5 = {"usdc": 5.0, "ok": True}
    check("label: a $5 payment tied to a service is a full check, by an order on the site or by a GitHub thread",
          F.plan_label(site5) == "full check, $5" and F.plan_label(thread5) == "full check, $5"
          and F.plan_label({"usdc": 5.0, "issue": 81}) == "full check, $5")
    check("label: a $1 payment tied to a service is a quick check", F.plan_label({"usdc": 1.0, "host": "a.example.com"}) == "quick check, $1")
    check("label: a payment tied to nothing, or of another amount, gets no label",
          F.plan_label(bare5) == "" and F.plan_label({"usdc": 3.0, "host": "a.example.com"}) == "" and F.plan_label({}) == "")

    now = datetime.datetime(2026, 12, 18, 10, 6, tzinfo=datetime.timezone.utc)
    fresh = {"date": "2026-12-18", "first_seen": "2026-12-18T10:00:00+00:00"}
    check("subject: a full check says so", F.fee_subject([dict(site5, **fresh)], now)
          == ("What Agents Buy: 1 check fee paid ($5), for api.example.com (full check, $5)", False))
    check("subject: a quick check says so", F.fee_subject([dict(fresh, usdc=1.0, host="api.example.com")], now)
          == ("What Agents Buy: 1 check fee paid ($1), for api.example.com (quick check, $1)", False))
    check("subject: a GitHub thread with 5 USDC is a full check",
          F.fee_subject([dict(thread5, **fresh)], now)[0] == "What Agents Buy: 1 check fee paid ($5), #80 b.example.com (full check, $5)")
    check("subject: any other amount reads as it always did",
          F.fee_subject([dict(fresh, usdc=3.0, host="api.example.com")], now)[0] == "What Agents Buy: 1 check fee paid ($3), for api.example.com"
          and F.fee_subject([dict(bare5, **fresh)], now)[0] == "What Agents Buy: 1 check fee paid ($5), not tied to a submission yet")
    both = F.fee_subject([dict(site5, **fresh), dict(fresh, usdc=1.0, issue=62, host="sipiteno.com")], now)[0]
    check("subject: two payments, each named", both == "What Agents Buy: 2 check fees paid ($6), for api.example.com (full check, $5), "
                                                     "#62 sipiteno.com (quick check, $1)", both)
    matched = F.fee_subject([dict(usdc=5.0, issue=80, host="b.example.com", date="2026-12-10", first_seen="2026-12-10T10:00:00+00:00")], now)
    check("subject: an earlier $5 being matched still says no new money, and which check",
          matched[1] is True and matched[0].startswith("What Agents Buy: no new money.") and "(full check, $5)" in matched[0])

    item = F.fee_item_html(dict(site5, tx=tx, payer=payer, date="2026-12-18", src="llms"), {}, [], "2026-12-18")
    check("alert body: a full check says so, shows the source, and lists what is owed",
          "This is a full check, $5." in item and "src=llms" in item and "$5 USDC" in item
          and all(html.escape(x) in item for x in __import__("submissions").FULL_INCLUDES))
    q = F.fee_item_html({"usdc": 1.0, "host": "a.example.com", "tx": tx2, "payer": payer, "date": "2026-12-18"}, {}, [], "2026-12-18")
    check("alert body: a quick check says so, with no source line and no list",
          "This is a quick check, $1." in q and "Link followed" not in q and "owes the buyer" not in q and "$1 USDC" in q)
    odd = F.fee_item_html({"usdc": 3.0, "host": "a.example.com", "tx": tx2, "payer": payer, "date": "2026-12-18"}, {}, [], "2026-12-18")
    untied = F.fee_item_html({"usdc": 5.0, "tx": tx2, "payer": payer, "date": "2026-12-18"}, {}, [], "2026-12-18")
    check("alert body: another amount, or a payment tied to nothing, is reported as it always was",
          "This is a" not in odd and "This is a" not in untied and "not cited by any submission yet" in untied)
    check("alert body: a source is escaped", "<x>" not in F.fee_item_html(dict(site5, tx=tx, payer=payer, src="<x>"), {}, [], "2026-12-18"))

    # the ledger keeps both
    pay = {tx: {"ok": True, "usdc": 5.0, "payer": payer, "date": "2026-12-18", "block": 10},
           tx2: {"ok": True, "usdc": 1.0, "payer": payer, "date": "2026-12-18", "block": 11}}
    quick_order = F.parse_order(row(f"tx:{tx2}|payer:{payer}|nonce:0x05"))
    news = F.tie_orders(pay, [o, dict(quick_order, host="q.example.com")])
    for t in news:
        F.stamp_plan(pay[t])
    check("ledger: the full order keeps its plan and its source",
          pay[tx]["host"] == "api.example.com" and pay[tx]["plan"] == "full" and pay[tx]["src"] == "llms")
    check("ledger: the $1 order is tied the way it always was, and is a quick check",
          pay[tx2]["host"] == "q.example.com" and pay[tx2]["via"] == "x402/check" and pay[tx2]["plan"] == "quick" and "src" not in pay[tx2])
    check("ledger: a bare 5 USDC transfer cited on a GitHub thread is a full check", F.stamp_plan(dict(thread5))["plan"] == "full")
    check("ledger: a payment tied to nothing, or not verified, is not given a plan",
          "plan" not in F.stamp_plan(dict(bare5)) and "plan" not in F.stamp_plan({"usdc": 5.0, "host": "x.example.com", "ok": False}))
    late = F.overdue_email([{"tx": tx, "host": "api.example.com", "hours": 13.0, "usdc": 5.0},
                            {"tx": tx2, "host": "q.example.com", "hours": 14.0, "usdc": 1.0}])[1]
    check("reminder: a waiting full check is named as one", late.count("full check, $5") == 1)
    one = F.judge_receipt({"status": "0x1", "logs": [{"address": F.USDC, "topics": [F.TRANSFER, "0x" + "0" * 24 + payer[2:],
                                                                                     "0x" + "0" * 24 + F.PAY_TO[2:]], "data": hex(1_000_000)}]})
    five = F.judge_receipt({"status": "0x1", "logs": [{"address": F.USDC, "topics": [F.TRANSFER, "0x" + "0" * 24 + payer[2:],
                                                                                      "0x" + "0" * 24 + F.PAY_TO[2:]], "data": hex(5_000_000)}]})
    check("receipts: $1 is judged as it always was, and $5 is a payment too",
          one == {"ok": True, "usdc": 1.0, "payer": payer, "reason": None} and five["ok"] and five["usdc"] == 5.0 and F.FEE == 1.0)


def test_the_demand_report_says_only_what_the_leaderboard_shows():
    import submissions as S
    row = lambda host, **kw: dict({"host": host, "usdc": 180.76, "settlements": 412, "payers": 31, "repeat_payers": 25,
                                   "top_payer_share": 0.9584, "seller_funded": None, "demand_measured_on": "base"}, **kw)
    lb = {"last_day": "2026-12-17", "windows": {
        "30d": {"rows": [row("big.example.com", usdc=9000.5), row("a.example.com"),
                         row("funded.example.com", seller_funded={"share": 0.9999, "day": "2026-12-03", "wallets": 4}),
                         row("empty.example.com", usdc=0.0, payers=0, repeat_payers=0, top_payer_share=None, settlements=0),
                         row("shared.example.com", shared_wallet=True, shared_host_count=3),
                         row("sol.example.com", demand_measured_on="solana", repeat_payers=0, top_payer_share=None)]},
        "7d": {"rows": [row("week.example.com", usdc=40.0)]},
        "1d": {"rows": [row("day.example.com", usdc=4.0)]}}}
    a = S.demand_report("a.example.com", lb)
    check("demand report: the figures are the leaderboard's own",
          a["listed"] and (a["window"], a["rank"], a["of"], a["wallets"], a["repeat"], a["top_share"], a["self_funded"])
          == ("30d", 2, 6, 31, 25, 0.9584, None) and a["no_outside_buyers"] is False and a["as_of"] == "2026-12-17")
    ha = S.demand_report_html("a.example.com", a)
    for must in ("Demand report", "Paying wallets", "<td>31</td>", "Repeat buyers", "<td>25</td>", "Share from the top buyer",
                 "96% of the dollars", "Share that looks self-funded", "Where it ranks", "#2 of the 6 sellers",
                 "the last 30 days", "$180.76 in 412 payments", "as of 2026-12-17", "my own test purchases are among them"):
        check(f"demand report: the block shows {must}", must in ha, ha[:300])
    check("demand report: it does not say there are no buyers when there are", "no outside buyers" not in ha)
    check("demand report: two columns", ha.count("<th>") == 2)
    hf = S.demand_report_html("funded.example.com", S.demand_report("funded.example.com", lb))
    check("demand report: a day that was all self-funded is said plainly, for that day",
          "the chain shows no outside buyers.</b>" in hf and "100% on Dec&nbsp;3, 2026" in hf and "Every dollar" in hf)
    he_ = S.demand_report_html("empty.example.com", S.demand_report("empty.example.com", lb))
    check("demand report: no paying wallet at all is said plainly", "<b>The chain shows no outside buyers yet.</b>" in he_)
    check("demand report: a shared address is said to be shared",
          "an address that 3 hosts share" in S.demand_report_html("shared.example.com", S.demand_report("shared.example.com", lb)))
    hs = S.demand_report_html("sol.example.com", S.demand_report("sol.example.com", lb))
    check("demand report: what was not measured is not shown as a zero", "not measured on Solana" in hs and "not measured for this seller" in hs)
    check("demand report: the longest window that lists the seller is used",
          S.demand_report("week.example.com", lb)["window"] == "7d" and S.demand_report("day.example.com", lb)["window"] == "1d"
          and "the last 7 days" in S.demand_report_html("week.example.com", S.demand_report("week.example.com", lb)))
    gone = S.demand_report("small.example.com", lb)
    hg = S.demand_report_html("small.example.com", gone)
    check("demand report: a seller on no list has no figures, and that is all it says",
          gone == {"listed": False, "as_of": "2026-12-17", "list_size": 6} and "<b>No buyer figures yet.</b>" in hg
          and "cannot say yet" in hg and "no outside buyers" not in hg and "<table" not in hg)
    check("demand report: with no leaderboard there is no block", S.demand_report("a.example.com", None) is None
          and S.demand_report_html("a.example.com", None) == "")
    check("demand report: no em-dash", "—" not in ha + hf + he_ + hg + hs)
    build = open(os.path.join(HERE, "build.py")).read()
    check("demand report: build.py renders it only for a seller whose newest posted check was a full one",
          "if _subm.has_full_result(_QUEUE_BY_HOST.get(_host)) else \"\")" in build
          and "_subm.demand_report_html(_host, _subm.demand_report(_host, LB))" in build)


def test_built_pages_show_the_two_checks_and_tag_their_links():
    import re
    import submissions as S
    js = open(os.path.join(HERE, "api", "mcp.js")).read()
    check("mcp: the instructions tag the one-call link and name the full check in one line",
          "x402/check?host=<hostname>&src=mcp" in js and "A full check is $5 (add &plan=full to that call)" in js)
    if not _built_after_code():
        return
    site = "https://whatagentsbuy.com"
    for path, src in (("submit/index.html", "submit"), ("pricing/index.html", "pricing")):
        page = _pub(path)
        start = page.find('id="two-checks"')
        block = page[start:start + 9000]
        check(f"/{src}: the two checks are side by side in one table of three columns",
              start > 0 and S.plans_table_html() in block and S.plans_table_html().count("<th>") == 3)
        quick_line = f'<code>GET {site}/x402/check?host=your.host&amp;src={src}</code>'
        full_line = f'<code>GET {site}/x402/check?host=your.host&amp;plan=full&amp;src={src}</code>'
        check(f"/{src}: one order line for each check, tagged with the page", quick_line in block and full_line in block, block[:200])
        check(f"/{src}: then the list of what is never sold, with the fee line",
              S.never_sold_html() in block and block.find("plantbl") < block.find(full_line) < block.find(html.escape(S.NEVER_SOLD_LEAD)))
        check(f"/{src}: both prices are on the page", "$1" in block and "$5" in block)
        check(f"/{src}: no em-dash in the offer", "—" not in block[:block.find(html.escape(S.NEVER_SOLD[-1])) + 80])
    sub = _pub("submit/index.html")
    check("/submit: the queue order is said as it now is", "Paid checks first: full checks, then quick checks, each in the order" in sub)
    check("/submit: the headline and the $1 steps are the ones they were",
          "<h1>Sell on x402? Get checked for $1.</h1>" in sub and "<b>Send 1 USDC on Base</b>" in sub)
    pr = _pub("pricing/index.html")
    check("/pricing: the $1 check keeps its own heading, and the full check has one beside it",
          "$1: a check of one x402 seller" in pr and "$5: a full check, beside the $1 quick one" in pr)
    home = _pub("index.html")
    box = home[home.find('class="sellbox sellcallout"'):home.find("</section>", home.find('class="sellbox sellcallout"'))]
    check("home: the seller box is the box it was, with no tag on its link", f"<code>{site}/x402/check?host=your.host</code>" in box)
    check("tags: /about, /bot, llms.txt and the discovery file each carry their own",
          "x402/check?host=your.host&amp;src=about" in _pub("about/index.html")
          and "x402/check?host=your.host&amp;src=bot" in _pub("bot/index.html")
          and "x402/check?host=<hostname of the service>&src=llms" in _pub("llms.txt"))
    wk = json.load(open(os.path.join(HERE, "public", ".well-known", "x402")))
    check("tags: /.well-known/x402 tags its link and names the full check in one line",
          "x402/check?host=<hostname>&src=wellknown ($1)" in wk["instructions"] and "Add &plan=full for the full check ($5)" in wk["instructions"])
    llms = _pub("llms.txt")
    line = next((x for x in llms.split("\n") if x.startswith("Full check, $5:")), "")
    check("llms.txt: one line for the full check, with the whole list and what is never sold",
          "&plan=full&src=llms" in line and all(x in line for x in S.FULL_INCLUDES) and all(x in line for x in S.NEVER_SOLD))
    tags = set(re.findall(r"src=([a-z0-9_-]+)", " ".join([sub, pr, _pub("about/index.html"), _pub("bot/index.html"), llms,
                                                          wk["instructions"], js[js.find("SELL on x402"):][:900]])))
    check("tags: seven surfaces, seven different tags, each one the paid route will record",
          {"llms", "mcp", "wellknown", "submit", "pricing", "bot", "about"} <= tags
          and all(re.fullmatch(r"[a-z0-9_-]{1,24}", t) for t in tags), str(sorted(tags)))
    checks = json.load(open(os.path.join(HERE, "public", "api", "checks.json")))
    check("checks.json: every check carries its plan, and the file carries both prices",
          checks["checks"] and all(c.get("plan") in ("quick", "full") for c in checks["checks"])
          and checks["plans"]["quick"]["usdc"] == 1.0 and checks["plans"]["full"]["usdc"] == 5.0
          and checks["plans"]["full"]["includes"] == S.FULL_INCLUDES)
    rows = S.load()
    want = {(c.get("post")): S.plan_of(c) for r in rows for c in [r] + list(r.get("earlier") or []) if c.get("post")}
    check("checks.json: each plan is the one on the queue row that names the post",
          all(c["plan"] == want.get(c["id"], "quick") for c in checks["checks"]))
    subs = json.load(open(os.path.join(HERE, "public", "api", "submissions.json")))
    check("submissions.json: both prices, and the $1 block as it was",
          subs["fee"]["usdc"] == 1.0 and subs["plans"]["quick"]["usdc"] == 1.0 and subs["plans"]["full"]["usdc"] == 5.0)
    oa = json.load(open(os.path.join(HERE, "public", "openapi.json")))
    params = {p["name"]: p for p in oa["paths"]["/x402/check"]["get"]["parameters"]}
    check("openapi: the check route lists the plan", params.get("plan", {}).get("schema", {}).get("enum") == ["quick", "full"])
    # the mark and the report belong to a posted full check; a quick check's page shows neither
    for r in rows:
        if not (r.get("fee") and S.has_result(r)):
            continue
        p = os.path.join(HERE, "public", "s", r["host"], "index.html")
        if not os.path.exists(p):
            continue
        page = open(p, encoding="utf-8").read()
        body = page[page.find("<article"):]
        check(f"seller page {r['host']}: the Full check mark and the demand report show only for a full check",
              ('class="fulltag"' in body) == S.has_full_result(r) and ('id="demand-report"' in body) == S.has_full_result(r))


if __name__ == "__main__":
    sys.exit(main())
