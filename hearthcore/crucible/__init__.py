"""Project Crucible: reproducible gameplay experiment contracts, runner and evidence bundles.

Crucible extends ``hearthcore.benchmark`` (it never replaces it). Synthetic runs prove the
framework and the correctness logic only. They never prove gameplay behaviour.
"""
SPEC_VERSION = 1
BUNDLE_VERSION = 1

OUTCOMES = (
    "success",
    "legitimate_gameplay_failure",
    "infrastructure_failure",
    "missing_telemetry",
    "unsupported_environment",
    "aborted",
)
SYNTHETIC_BANNER = "SYNTHETIC — no gameplay inference"
