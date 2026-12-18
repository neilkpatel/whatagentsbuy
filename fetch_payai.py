#!/usr/bin/env python3
"""Snapshot the PayAI facilitator's public directory of x402 resources: the third source of the probe's universe.

Why this exists (12/16/26). The probe visited the union of Coinbase's registry and x402scan's seller list. The
PayAI facilitator keeps its own public directory, and a resource appears in it the moment a payment for it first
settles through PayAI. On 12/16/26 it held 22,068 listings on 2,414 hosts, and 1,076 of those hosts (4,946
listings) were in neither of our two sources: sellers that had taken a real payment and that we had never looked
at, whose payment addresses were therefore missing from the settlement tape. Our own three paid routes were listed
there and nowhere else. Neil, asked whether to add them: "sure do all these".

Same rules as fetch_registry.py: it refuses to overwrite a good snapshot with a materially smaller pull, and it
writes to one side and moves the file into place, because other steps of the daily job run at the same time.

Usage:
  python3 fetch_payai.py            # -> data/payai_resources_raw.json
"""
import json, os, re, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "payai_resources_raw.json")
API = "https://facilitator.payai.network/discovery/resources"
UA = {"User-Agent": "whatagentsbuy-probe/0.2 (+https://whatagentsbuy.com/bot)"}
PAGE = 1000
MAX_OFFSET = 400000
TRIES = 3
FLOOR_RATIO = 0.75       # a directory does not shrink by a quarter overnight; less than this is a broken pull

# Throwaway addresses: developer tunnels, bare IPs and hosts with a port. They are someone's laptop for an
# afternoon, 80 of the 1,076 new hosts on 12/16/26, and probing them every day would measure nothing.
_THROWAWAY = re.compile(
    r"(pinggy(-free)?\.link|ngrok(-free)?\.(app|io|dev)|trycloudflare\.com|loca\.lt|localtunnel\.me|serveo\.net|"
    r"devtunnels\.ms|\.local|localhost)$|^\d{1,3}(\.\d{1,3}){3}$")


def host_of(url):
    """The hostname of a listing's resource URL, lowercase, or "" when it is not an http(s) URL."""
    if not isinstance(url, str) or not url.startswith("http"):
        return ""
    return url.split("/")[2].lower() if url.count("/") >= 2 else ""


def is_throwaway(host):
    return (not host) or ":" in host or bool(_THROWAWAY.search(host))


def keep(items):
    """The listings worth probing: an http(s) resource on a host that is not a throwaway address."""
    return [i for i in items if isinstance(i, dict) and not is_throwaway(host_of(i.get("resource")))]


def get_page(offset):
    last = None
    for attempt in range(TRIES):
        try:
            url = f"{API}?limit={PAGE}&offset={offset}"
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.load(r).get("items", [])
        except Exception as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"offset {offset} failed after {TRIES} tries: {last}")


def previous_count():
    try:
        return len(json.load(open(OUT)))
    except (OSError, ValueError):
        return 0


def main():
    items, offset = [], 0
    while offset <= MAX_OFFSET:
        got = get_page(offset)          # a failed page ends the run: a partial directory is never written
        items += got
        if len(got) < PAGE:
            break
        offset += PAGE
    if not items:
        raise SystemExit("the PayAI directory returned nothing; keeping the previous snapshot")
    kept = keep(items)
    prev = previous_count()
    if prev and len(kept) < prev * FLOOR_RATIO:
        raise SystemExit(f"REFUSING to overwrite snapshot: got {len(kept):,} listings vs {prev:,} previously "
                         f"({len(kept) / prev:.0%} of prior, floor is {FLOOR_RATIO:.0%}). Keeping the previous one.")
    with open(OUT + ".tmp", "w") as fh:
        json.dump(kept, fh)
    os.replace(OUT + ".tmp", OUT)
    hosts = {host_of(i.get("resource")) for i in kept}
    print(f"payai directory: {len(kept):,} listings on {len(hosts):,} hosts kept "
          f"({len(items) - len(kept):,} on throwaway addresses left out; previous {prev:,})")


if __name__ == "__main__":
    sys.exit(main())
