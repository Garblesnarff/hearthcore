"""Unit tests for updated Sonnet/Haiku 5.5 pricing and auto-rolling billing-period windows."""
from __future__ import annotations

import datetime
import unittest

from hearthcore.budget import (
    HAIKU_LONG_CONTEXT_THRESHOLD,
    MODEL_PRICING,
    MOST_EXPENSIVE_PRICING,
    billing_period_window,
    estimate_cost_usd,
    pricing_for_model,
)


class TestApiPricingAndBillingCycle(unittest.TestCase):
    def test_sonnet_5_5_pricing(self) -> None:
        # $2/1M input, $10/1M output
        self.assertEqual(pricing_for_model("claude-sonnet-5-5"), (2.0, 10.0, 2.50, 0.20))
        # Dec 2 real check: 121,130 in, 11,647 out -> $0.3587 (~$0.36)
        cost = estimate_cost_usd("claude-sonnet-5-5", 121_130, 11_647)
        self.assertAlmostEqual(cost, 0.35873, places=5)

    def test_haiku_5_5_standard_and_long_context_pricing(self) -> None:
        # Under 100k tokens: $0.10/1M in, $0.50/1M out
        self.assertEqual(pricing_for_model("claude-haiku-5-5", input_tokens=50_000), (0.10, 0.50, 0.125, 0.01))
        # Dec 2 real check: 479,254 in (many small calls), 137,496 out -> $0.1167 (~$0.12)
        # Single call under 100k:
        cost_small = estimate_cost_usd("claude-haiku-5-5", 10_000, 2_000)
        self.assertAlmostEqual(cost_small, 0.002, places=6)

        # Over 100k tokens per request: $0.50/1M in, $2.50/1M out
        self.assertEqual(
            pricing_for_model("claude-haiku-5-5", input_tokens=HAIKU_LONG_CONTEXT_THRESHOLD + 1),
            MODEL_PRICING["haiku_long"],
        )
        cost_long = estimate_cost_usd("claude-haiku-5-5", 150_000, 10_000)
        self.assertAlmostEqual(cost_long, 0.10, places=6)

    def test_unknown_model_still_conservative(self) -> None:
        self.assertEqual(pricing_for_model("claude-future-9-9"), MOST_EXPENSIVE_PRICING)

    def test_billing_period_window_auto_rolls(self) -> None:
        ts_dec13 = int(datetime.datetime(2026, 12, 13, 4, 0, tzinfo=datetime.timezone.utc).timestamp())
        start, nxt, days_left = billing_period_window(ts_dec13, credit_reset="2026-12-30")
        self.assertEqual((start, nxt, days_left), ("2026-11-30", "2026-12-30", 17))

        # On reset day itself, rolls forward to next month
        ts_dec30 = int(datetime.datetime(2026, 12, 30, 0, 1, tzinfo=datetime.timezone.utc).timestamp())
        start2, nxt2, days_left2 = billing_period_window(ts_dec30, credit_reset="2026-12-30")
        self.assertEqual((start2, nxt2, days_left2), ("2026-12-30", "2027-01-30", 31))

        # February clamp (day 30 -> Feb 28)
        ts_feb15 = int(datetime.datetime(2027, 2, 15, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
        start3, nxt3, days_left3 = billing_period_window(ts_feb15, credit_reset="2026-12-30")
        self.assertEqual((start3, nxt3, days_left3), ("2027-01-30", "2027-02-28", 13))


if __name__ == "__main__":
    unittest.main()
