# Additional GitHub quality checks

These are GitHub-hosted checks only, with read-only workflow permissions and no
service accounts or custom runners. Existing required checks and branch
protection are unchanged.

Dependabot version updates are restricted to the fork-owned Python scanner locks
in `locks/fork-scanners/` and Node quality tools in `checks/quality/`, including
jscpd from the committed npm lockfile. The weekly schedule retains a seven-day
release cooldown. Keep the scanner pins and hashes intact until an update passes
the existing GitHub checks; no automatic merge applies on this fork. Shared
workflows, application dependencies, release images and platform dependencies
follow upstream. Review pinned binary downloads and shared GitHub Action
references separately; Dependabot's repository-wide workflow discovery cannot
safely provide a permanent fork-only file allowlist. Vulnerability alerts remain
repository-wide; automatic security-update PRs are a separate repository
setting.

## Fork finding policy

Applicable pull requests block new individual findings, not simply increases in
total counts.
For supported quality scanners, the same installed tools scan the exact event
base and the
candidate merge checkout independently. Both reports must be valid; the retained
differential
documents new, inherited and resolved identities. Full manual audits without a
PR base
report and block all findings. The main-branch SonarCloud and workflow security
audits
remain independent of PR quality gating and synchronization. Existing findings
are not
certified clean or suppressed.

Missing, malformed or incomplete required analysis, test evidence or scanner
execution
failures block. Actual GitHub macOS or Swift test/analysis failures block; only
verified
runner unavailability may be accepted under the existing merge procedure.
Documented
Snyk test-quota and GitHub external-fork or Dependabot credential-isolation
exceptions
are explicitly NOT RUN. A missing configured Snyk credential on an ordinary
same-repository
PR fails. To enable Dependabot scanning, an owner must configure its separate
Dependabot SNYK_TOKEN secret; this change does not modify credentials.

- Code: Ruff, Pyright, ESLint and PMD block new diagnostics or violations.
  Incomplete
  analysis of affected inputs blocks regardless of the comparison. Inherited
  parser diagnostics in unchanged inputs remain visible, not PR-blocking.
- Maintenance: Skylos, jscpd, deptry, shfmt and Vulture block new findings.
  Native scanner thresholds and exclusions define source scope; the report
  records inventories and coverage. Compare new or modified code against all
  scanned repository code, including upstream. Inherited duplicate subsets,
  changed representatives and unrelated unchanged clones do not block the
  PR. New copied ranges and additional copies do. Formatting edits preserve
  the original source occurrence independently of diff context.
- Docs: new broken internal links (including target section anchors) and
  Markdown findings block. External link results
  are retained separately; timeouts and access errors are not certified clean.
- Secrets: Gitleaks scans PR-introduced commits and the exact candidate merge
  resolutions using two-parent remerge diffs; unsupported multi-parent merges
  fail verification. Only findings introduced by the PR block. Default-branch
  and manual scans audit the full tracked tree independently. Native push
  protection and fork synchronization are unchanged.
- API: oasdiff breaking compatibility findings block. This is a schema
  comparison, not full API coverage or an extra test suite.
- Android Lint: new errors, fatal issues and warnings block on the fork.
  Its standalone scanner workflow retains the necessary build setup. The
  maintainer's Android instrumentation workflows remain exactly upstream.
- Mutation analysis: Mutmut exercises the existing upstream version tests.
  New non-killed mutations block. Mutation identities use verified
  original source occurrences, independent of outcomes; outcome changes remain
  visible. The base and candidate mutation inventories are retained. These are
  narrow probes, not repository-wide performance coverage.
- Docker runs the exact maintainer workflow and standard test evidence
  helper. The separate fork evidence wrapper and changed-line coverage gate
  are retired. Source identity, test accounting and failed-test enforcement
  remain in the maintainer workflow.
- Workflow lint: Actionlint and embedded ShellCheck block new diagnostics.
  Zizmor uses
  strict collection; new findings block the PR, and main audit
  findings
  fail independently. ShellCheck and Hadolint block new findings.
- Snyk uses the maintainer's root Python Open Source (medium and higher)
  and Snyk Code (high and higher) scan commands, retaining their SARIF reports.
  The fork runs once per opened or updated PR revision, not on push or a
  schedule. Extra dependency projects run only for changed contribution
  resolver inputs. High, critical and unclassified findings gate changed
  ROMarr contribution lines against both the PR base and its common official
  maintainer revision. Fork CI/tooling findings and restored maintainer code
  remain report-only; other security scanners retain their existing gates.
  Related locations and code-flow locations are checked. A native SARIF
  error is severe regardless of the numeric score. Severe findings whose
  contribution scope cannot be verified require triage, not a false clean
  result. Snyk does not repeat scans of either baseline; location scope is
  not proof of an exact finding baseline. Maintainer-owned
  Trivy image and OSV dependency workflow behavior is preserved at the fork
  base: OSV already compares PR vulnerabilities with the base. CodeQL and
  dependency review retain their existing gates. Raw CodeQL SARIF finding
  totals are not an independent PR gate; the native code-scanning check
  evaluates PR alerts. Full fork audits still block reported findings.
- Production platform testing uses official upstream workflows and test
  sources without fork-specific overrides or duplicate test-only workflows.
  Proposed platform-test changes belong upstream and arrive through normal
  fork synchronization. Independent code/security scanners and review tools
  remain intact. Release-only operations are not test evidence.
- No new fork-specific test files, fixtures or test-only suites belong on
  this production fork. Experimental tests belong on authorized test forks.
- Actual maintainer platform failures are not accepted as passes. Audit
  cancelled, skipped and unexecuted checks directly from GitHub records;
  only confirmed hosted runner unavailability may be accepted under the
  existing merge procedure. No separate fork macOS test-verification job
  remains.

The Code and Maintenance jobs inventory committed source paths from both exact
checkouts on PRs, using the same scanner versions and workflow options. Ruff
uses the declared minimum Python version, preserves native discovery (including
stubs/notebooks) and previous default rules plus broader rules; Skylos and
Vulture receive all tracked Python files. PMD receives all tracked Java files
with Quickstart and security rules. jscpd includes prior roots and tracked
source/config formats, preserves existing duplication thresholds and the 10 MB
cap, and retains the reported source count and clone JSON. shfmt includes
extensionless shell scripts and its mksh/zsh discovery separately from
ShellCheck; deptry checks the combined declared requirements (not per-profile
resolution). Collection errors fail. Configured scope is distinct from
analyzer-reported coverage and does not certify hosted/private scanner parity.

SonarCloud automatic analysis continues with the existing hosted profile and
quality gate. Its independent read-only report gate waits for the exact public
fork revision and blocks reported open issues or a nonpassing quality gate. Main
analysis reports overall code; automatic PR analysis reports new code only, not
inherited candidate findings. No second scanner is started. Scorecard retains
its existing publication attempt and checks all SARIF findings in a separate
job. Completion is verified using the exact producing job's native JSON record,
not an external publication that could be missing or replaced by another run.

Synchronization retains the exact-candidate Gitleaks gate before publication and
automatic PR closeout still depends only on successful sync. The independent
fork-main workflow-security check audits all tracked workflow definitions with
the existing pinned Zizmor when the exact main push changes workflow files;
findings fail that check, not synchronization or automatic closeout. A main push
without workflow changes explicitly reports Zizmor NOT RUN. No additional
synchronization scanner is introduced.

Service-side settings, alert dispositions and branch protection remain
unchanged. A skipped scoped job is not proof of whole-repository or all-platform
validation. No autonomous runner or local CI is introduced.

Use the report artifacts and compare like-for-like runs. Do not add required
checks or suppress findings to obtain a green result. Full manual audits retain
the existing inherited findings gate; routine upstream synchronization still
runs only its existing security checks. Regenerate the Python lock using `uv pip
compile --generate-hashes --python-version 3.13 locks/additional-checks.in -o
locks/additional-checks.txt` and the Node lock with `npm install --prefix
checks/quality --package-lock-only --ignore-scripts`.
