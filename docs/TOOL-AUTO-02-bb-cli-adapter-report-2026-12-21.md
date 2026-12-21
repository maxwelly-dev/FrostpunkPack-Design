# TOOL-AUTO-02 — immutable implementation report

Snapshot date: 2026-12-21. This report records the implementation state at verification time and should be superseded by a new dated report rather than edited.

## Delivered

- `tools/oversee/bb_cli.py`: reusable Python adapter for documented BB 0.49.0 CLI commands. It discovers version, providers and models; validates live model and reasoning choices; spawns threads from prompt files; submits prompts to idle existing threads; inspects status; waits with a bound; reads final output and incremental log pages.
- `tools/oversee/test_bb_cli.py`: six tests using an injected subprocess runner. No test invokes the real `bb` executable.
- Commands use argument arrays, `capture_output=True`, separate stdout/stderr, and JSON parsing. Nonzero exits, malformed JSON, process and BB wait timeouts, missing executable, and unavailable providers raise typed exceptions.

## Verification

`python -m unittest tools.oversee.test_bb_cli -v` — 6 tests passed. No real BB thread was created or prompted. No pipeline engine was implemented.

SHA-256 at verification:

- `bb_cli.py`: `7A8BFDA7408B2E2F1FB7230C5777C49DB8EEBB0C53034BD90C52B6E59BC9CE64`
- `test_bb_cli.py`: `E5E4F856AB37B84A00F31991680D25F7A00117FBA9A733AC79463731DC1F6C88`

## Limits

The adapter exposes BB's `idle` status and last assistant text; it does not judge task success, resolve interactions, checkpoint dispatches, or retry uncertain sends. `submit` checks idle immediately before sending, but a separate actor can change a thread between those calls; the caller must inspect the returned delivery state. Model catalogs can change between validation and dispatch, so BB's final CLI error remains authoritative. The adapter does not read or manage authentication material.
