"""Run both test suites the way GitHub runs them: on a clean export of a commit, not on this working folder.

Why (12/16/26): this folder holds data files that are rebuilt every day and committed only now and then, so a test
that reads one can pass here and fail on GitHub. That happened twice (built pages, 11/26 to 12/5; the market
series, 12/16), each time one failure email per push. Run this BEFORE pushing:

    python3 tools_clean_test.py            # the last commit
    python3 tools_clean_test.py <commit>   # any commit, for example the merge commit about to be pushed

The export goes to a temporary folder that is removed afterwards. Nothing here is changed. No network is needed
by the Python suite; one JavaScript file (api/dashboard.test.js) reads a live page. Exit code 0 only if both pass.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    rev = sys.argv[1] if len(sys.argv) > 1 else "HEAD"
    sha = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", rev], capture_output=True, text=True).stdout.strip()
    if not sha:
        print(f"not a commit: {rev}")
        return 2
    env = dict(os.environ, GITHUB_ACTIONS="true")     # the suite skips built-page tests there; do the same here
    ok = True
    with tempfile.TemporaryDirectory(prefix="wab-clean-") as d:
        ar = subprocess.Popen(["git", "-C", HERE, "archive", rev], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-x", "-C", d], stdin=ar.stdout, check=True)
        if ar.wait() != 0:
            print("git archive failed")
            return 2
        py = subprocess.run([sys.executable, "tests.py"], cwd=d, env=env, capture_output=True, text=True)
        lines = (py.stdout + py.stderr).splitlines()
        for ln in [x for x in lines if "FAIL" in x or "Traceback" in x][:20] + lines[-1:]:
            print("python:", ln.strip()[:200])
        ok = ok and py.returncode == 0
        names = sorted(f for f in os.listdir(os.path.join(d, "api")) if f.endswith(".test.js"))
        js = subprocess.run(["node", "--test"] + [os.path.join("api", f) for f in names], cwd=d, env=env, capture_output=True, text=True)
        out = (js.stdout + js.stderr).splitlines()
        for ln in [x for x in out if x.startswith(("\u2716", "\u2139 pass", "\u2139 fail"))][:12]:
            print("node:", ln.strip()[:200])
        ok = ok and js.returncode == 0
    print(f"clean export of {sha}: {'PASS, safe to push' if ok else 'FAIL, do not push'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
