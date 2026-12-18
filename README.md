# What Agents Buy

Independent, measured reviews of the x402 APIs that AI agents pay for.

Live at **[whatagentsbuy.com](https://whatagentsbuy.com)** · MCP server at `https://whatagentsbuy.com/mcp` · listed in the [official MCP Registry](https://registry.modelcontextprotocol.io) as `com.whatagentsbuy/whatagentsbuy`.

Most numbers quoted about agentic payments come from registries and press releases, and they are wrong by orders of magnitude. This project measures the market directly. It pays x402 endpoints with a real wallet and publishes the receipt (what was quoted, what was actually charged, whether the goods arrived), sweeps every USDC payment agents make on Base straight off the chain, and grades the number a seller returns against a primary source that cannot be a reseller. Nothing is sponsored. No service pays to appear or to be graded.

This repository is the **open methodology**: the measurement pipeline and the agent-facing MCP server. The accumulated settlement history and the archive of paid responses stay private; everything they produce is published on the site.

## What it measures

- **Settlement.** USDC `Transfer` logs on Base, addressed to the payment wallet each service declares in its own x402 challenge. Measured from the chain, not from a registry's self-reported counters, which have been wrong by 30x. (`sweep.py`, `leaderboard.py`)
- **Delivery.** Every graded call is a paid call. A field counts as delivered only if it is actually present in the response, checked against the seller's own schema, and every short verdict is re-verified with a second independent call before it is recorded. (`conform.py`, `receipts.py`)
- **Accuracy.** For categories with an objective ground truth (crypto price, stock quote, FX rate, gas, wallet balance, weather), the number a seller returns is graded against a primary source that cannot be a reseller: an exchange median, a professional feed, the ECB, the chain itself. (`lab.py`, `categorize.py`)
- **Preflight.** One CLEAR / HOLD / ABORT verdict per seller, folding live price and payTo honesty versus the listing, phantom paywalls, and delivery receipts into a single signal an agent can gate a payment on. A red light fires only from hard evidence. (`preflight.py`)

Every harsh finding is verified before it is published. Several early accusations turned out to be measurement bugs in this code, so the pipeline runs known-good canaries before it grades anyone, treats "we could not measure it" as inconclusive rather than a negative verdict, and re-verifies every shortfall twice.

## The MCP server

`api/mcp.js` is a stateless, dependency-free MCP server (streamable HTTP, no auth, no payment) that exposes the measurements as tools an agent calls before it pays:

- `check_before_paying(url)`: the one pre-payment verdict (CLEAR / HOLD / ABORT / UNRATED, with a confidence tier).
- `find_api(task)`: discover a payable API for a task; every result carries its verdict.
- `look_up_seller(host)`: everything measured about one seller, including any published check.
- `rank_by_accuracy(category)`: rank an objective category by how close each seller's value is to a primary source.
- `rank_sellers`, `market_size`, `known_payment_traps`.

Older tool names (`preflight`, `get_service`, `top_services`, `most_accurate`, `list_traps`, `market_summary`) still work.

Add it with:

```
claude mcp add --transport http whatagentsbuy https://whatagentsbuy.com/mcp
```

## Pipeline

```
fetch_registry.py    # discover the payable endpoints
sweep.py             # Base USDC settlement tape (sweep_solana.py for Solana)
whatsnew.py          # registry diff, first-seen tracking
probe.py             # free directory probe: who answers, price/payTo honesty
conform.py           # the paid-call chokepoint: archive raw, judge, reconcile
lab.py               # daily accuracy corpus vs primary sources
receipts.py          # content-hashed, self-verifying dispute receipts
leaderboard.py       # settlement to a leaderboard + Organic Demand Score
preflight.py         # the pre-payment verdict engine
build.py             # everything to a static site
```

The `*_shootout.py` scripts buy the same thing from every seller in a category (email validation, gas, WHOIS, price, weather) and publish the contrast.

## Getting a service checked

Sellers file the [submission form](https://github.com/neilkpatel/whatagentsbuy/issues/new?template=seller-submission.yml) or order in one call:

```
GET https://whatagentsbuy.com/x402/check?host=your.host              # quick check, $1: up to 3 routes
GET https://whatagentsbuy.com/x402/check?host=your.host&plan=full    # full check, $5: up to 10 routes, a re-test after a fix
```

Free submissions go on the free list at [whatagentsbuy.com/submit](https://whatagentsbuy.com/submit) and are bought in order. Paid checks are bought first. Only test calls of $0.10 or less are bought, the result is published whatever it is, and the fee pays for the check, never for the grade.

**How the issues here are handled.** Every submission gets a reply within hours. Labels show where each one stands: `free list`, `paid check`, `checked`, `discussion`. A thread closes when its result is posted, or after 14 quiet days on the free list, with a note; its place on the list does not change, and it can be reopened any time.

## Tests

```
python3 tests.py            # pipeline invariants, fixture-based, no network
node --test api/*.test.js   # the MCP server
```

Both run in CI on every push, and `tests.py` runs at three gates locally: before every build, in the pre-commit hook, and before any script spends money.

## Author

Neil K. Patel · [neilkpatel.com](https://www.neilkpatel.com/) · [LinkedIn](https://www.linkedin.com/in/neilkiranpatel/)

Feedback and corrections are welcome as an issue here, or through the form at [whatagentsbuy.com/contact](https://whatagentsbuy.com/contact).

## License

The measurements published on the site are CC BY 4.0 (attribute What Agents Buy). This code is shared for transparency and independent review of the methodology.
