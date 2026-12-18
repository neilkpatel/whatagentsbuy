#!/usr/bin/env python3
"""Put the Coinbase (CDP) API key into this site's Vercel settings, from the file Coinbase lets you download.

NEIL RUNS THIS HIMSELF. Claude does not enter keys anywhere, so this exists to make his part one command:

    python3 tools_set_cdp_key.py                 # newest cdp_api_key*.json in ~/Downloads
    python3 tools_set_cdp_key.py /path/to/key.json

What it does, in order:
  1. Reads the key file and checks its shape (an id, and a secret that is a 64-byte Ed25519 key or a PEM).
  2. Asks Coinbase one free, signed question (tools_cdp_ping.mjs) so a key that does not work is caught now.
  3. Saves CDP_API_KEY_ID and CDP_API_KEY_SECRET as sensitive Production values on Vercel, replacing old ones.
It prints names, lengths and outcomes. It never prints the key, and scrubs it from anything a tool echoes back.
The values only take effect on the next deploy. To replace a key later: make a new one at Coinbase, download it,
run this again.
"""
import base64, glob, json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.expanduser("~/.config/whatagentsbuy/vercel_token")


def find_key_file(argv):
    if argv:
        return argv[0]
    found = []
    for pattern in ("~/Downloads/cdp_api_key*.json", "~/Downloads/*cdp*key*.json", "~/Downloads/*api_key*.json"):
        found += glob.glob(os.path.expanduser(pattern))
    return max(set(found), key=os.path.getmtime) if found else None


def read_key(path):
    """(id, secret, kind) from Coinbase's download, whichever of its two layouts it is."""
    d = json.load(open(path))
    kid = d.get("id") or d.get("name") or d.get("apiKeyId") or d.get("keyId")
    secret = d.get("privateKey") or d.get("secret") or d.get("apiKeySecret") or d.get("private_key")
    if not kid or not secret:
        raise SystemExit(f"That file has no id and secret I recognise. Its fields are: {sorted(d.keys())}")
    kid, secret = str(kid).strip(), str(secret).strip()
    if "BEGIN" in secret:
        return kid, secret, "legacy ECDSA key (PEM)"
    try:
        raw = base64.b64decode(secret, validate=True)
    except Exception:
        raise SystemExit("The secret is neither a PEM nor base64. Download the key again from Coinbase.")
    if len(raw) != 64:
        raise SystemExit(f"The secret decodes to {len(raw)} bytes; an Ed25519 key is 64. Download the key again.")
    return kid, secret, "Ed25519 key"


def main():
    path = find_key_file(sys.argv[1:])
    if not path or not os.path.exists(path):
        raise SystemExit("No key file found. Pass its path: python3 tools_set_cdp_key.py ~/Downloads/<file>.json")
    kid, secret, kind = read_key(path)
    scrub = lambda text: str(text).replace(secret, "[secret]").replace(kid, "[key id]")
    print(f"key file: {os.path.basename(path)} | {kind} | id {len(kid)} characters, secret {len(secret)} characters")

    env = dict(os.environ, CDP_API_KEY_ID=kid, CDP_API_KEY_SECRET=secret)
    env.pop("X402_CDP_OFF", None)
    ping = subprocess.run(["node", os.path.join(HERE, "tools_cdp_ping.mjs")], env=env, capture_output=True, text=True, timeout=60)
    print(scrub((ping.stdout or ping.stderr).strip()))
    if ping.returncode in (2, 3):
        raise SystemExit("Stopped: the key could not be used to sign. Nothing was saved.")
    if ping.returncode != 0:
        print("note: Coinbase did not answer 200 to the test question. Saving anyway, so Claude can read the answer "
              "above and fix the request; the site keeps using its current processor until this works.")

    vercel = subprocess.run(["/bin/sh", "-c", "command -v vercel"], capture_output=True, text=True).stdout.strip() \
        or os.path.expanduser("~/.local/bin/vercel")
    token = open(TOKEN_FILE).read().strip()
    ok = True
    for name, value in (("CDP_API_KEY_ID", kid), ("CDP_API_KEY_SECRET", secret)):
        p = subprocess.run([vercel, "env", "add", name, "production", "--sensitive", "--force", "--token", token],
                           input=value, capture_output=True, text=True, cwd=HERE, timeout=120)
        out = scrub((p.stdout + " " + p.stderr)).replace(token, "[token]").strip().splitlines()
        print(f"{name}: {'saved on Vercel (Production, sensitive)' if p.returncode == 0 else 'NOT saved'}"
              + ("" if p.returncode == 0 else f" | {out[-1][:200] if out else ''}"))
        ok &= p.returncode == 0
    print("DONE: tell Claude the keys are in." if ok else "NOT DONE: show Claude the lines above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
