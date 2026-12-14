# WaveAlert360 verification policy

For each application change, update the relevant unit, database integration and
browser regression tests. Run the full release verification command before
deployment and report the results, including coverage and any failures.

From the repository root, run
`backend\.venv\Scripts\python.exe tools\verify.py --environment .azure\dev.json`.
CI uses `python tools/verify.py --database-container`. The publisher must run
the complete gate, use its tested build and reject changed/stale candidates.
Report CI workflow creation separately from actual pushed/hosted CI execution.

Application code must meet at least 95% line and branch coverage. Frontend
function and statement coverage must also meet 95%. Do not lower thresholds,
exclude application modules, mark required tests optional, or bypass a failing
suite to release a change.

Tests must use disposable databases and simulated identities/devices, never
production/customer records or real invitation emails. Never upload firmware,
erase flash or operate hardware as part of automated tests.

Preserve immutable audit records and existing live-control safety restrictions.
Coverage measures exercised code; it is not proof of correct hazard policy or
physical lamp operation. State external-service and hardware limitations honestly.
