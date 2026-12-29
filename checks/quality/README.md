# Additional GitHub quality checks

These are GitHub-hosted checks only, with read-only workflow permissions and no service accounts or custom runners. Existing required checks and branch protection are unchanged.

The fork groups validation into six independent checks: Code / Ruff + Pyright + ESLint + PMD; Maintenance / Skylos + jscpd + deptry + shfmt + Vulture; Docs / Links + Markdown; Secrets / Gitleaks; API / Schemathesis + oasdiff; Performance / pytest-benchmark + Mutmut. The Code group runs all four tools when any of their original path filters matches. Android Lint remains in the existing Android workflow.

- Vulture reports unused Python code candidates at 80% minimum confidence; findings are advisory.
- Pyright checks ROMarr Python in basic mode; JSON findings are advisory.
- ESLint checks standalone browser extension and OpenRabbit JavaScript for correctness; JSON findings are advisory. Embedded UI JavaScript still uses the existing browser and UI tests.
- Schemathesis generates bounded cases against the real app on a temporary loopback server for the allowlisted GET game and queue routes only. The schema currently documents many responses without body schemas; this does not claim full API coverage.
- oasdiff compares the generated OpenAPI base commit to the PR candidate locally; compatibility findings are advisory, no external API upload.
- Android Lint uses the existing Android build job. Findings are advisory; a missing or malformed report fails the step.
- Performance / pytest-benchmark + Mutmut: manually run from Actions after the workflow is on the default branch; changes to the focused test/config also trigger PR qualification. pytest-benchmark measures version sorting without a hard timing gate; Mutmut exercises existing version tests. Surviving mutants are findings, not proof of failure in the application. These are narrow initial probes, not whole-repository benchmarks or mutation coverage.

Use the report artifacts and compare like-for-like runs. Do not add required checks or suppress findings to obtain a green result. Regenerate the Python lock using `uv pip compile --generate-hashes --python-version 3.13 locks/additional-checks.in -o locks/additional-checks.txt` and the Node lock with `npm install --prefix checks/quality --package-lock-only --ignore-scripts`.
