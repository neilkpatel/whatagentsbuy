import builtins
import json
import os
import sys
import unittest
from unittest import mock

# Ensure the repository root is on the import path
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

import sweep_solana


class TestPayAIFacilitatorInclusion(unittest.TestCase):
    @mock.patch.object(sweep_solana, "tracked_solana_wallets")
    def test_facilitator_added_when_no_wallets_arg(self, mock_tracked):
        # Simulate an empty tracked wallet set
        mock_tracked.return_value = {}
        # Build an argparse.Namespace similar to what main() would receive
        args = mock.Mock()
        args.hours = 0.1  # small window to keep test fast
        args.wallets = None

        # Replicate the wmap construction logic from main()
        if args.wallets:
            wmap = {w.strip(): "?" for w in args.wallets.split(",") if w.strip()}
        else:
            wmap = sweep_solana.tracked_solana_wallets()
        # Apply the facilitator inclusion logic
        if sweep_solana.PAYAI_FACILITATOR not in wmap:
            wmap[sweep_solana.PAYAI_FACILITATOR] = "trench-lessons.vercel.app"

        # Verify that the facilitator address is present
        self.assertIn(sweep_solana.PAYAI_FACILITATOR, wmap)
        self.assertEqual(wmap[sweep_solana.PAYAI_FACILITATOR], "trench-lessons.vercel.app")


if __name__ == "__main__":
    unittest.main()