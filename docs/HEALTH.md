# Health and diagnostics

The **Health** page (System → Health) answers "what is wrong with this ROMarr, and what do I do about it?" in plain language. It reads the answers ROMarr already computes (service status, library reasons, download client tests, scheduler task state, plugin status, queue rows, update state) and adds an explanation and a recommended fix to each problem.

## What it detects

| Area | Examples |
|---|---|
| Services | A download client, library (RomM, Gaseous, Retrom), Prowlarr or indexer that does not answer; GG Requestz or the ClamAV scanner not answering |
| Credentials | A service that answers but refuses the sign-in (401/403, bad API key); a metadata provider that is switched on with no key |
| Upstream versions | A connected service older than ROMarr can work with (today: qBittorrent below 4.1) |
| Tools | No libarchive `bsdtar` (some 7z and RAR imports may fail; standalone RAR can use a compatible 7-Zip or unar reader), failed queued RAR imports that need a compatible reader, no `chdman` |
| Plugins | Plugins that are not confined, a broken installed plugin, an unreadable plugin list or catalogue |
| Background jobs | A scheduled task whose last run failed, a task that stopped running on schedule, a dead scheduler thread |
| Queue | Downloads stalled longer than the stalled-download timeout; many failed downloads |
| Disk | Low free space under the data, library, download and decompress folders |
| Permissions | A folder ROMarr cannot read and write |
| Configuration | A service address that is not an `http(s)` URL, duplicate ids, invalid remote path mappings, a negative stall timeout, a missing library folder |
| Update path | A stuck update lock, a failed update that needs recovery, missing update tools, an install that cannot update itself |
| Library folders | Unmapped library folders and completed staging leftovers |
| RomM compatibility | Unsupported or unrecognized RomM versions |

The report shares a 25-second budget across potentially slow checks, including storage, plugin, update, backup and service probes. A concurrent request reports that an earlier probe is still running rather than using its potentially stale result; a timed-out or failed check is a warning, not a healthy result. The configured playback and download capabilities, enabled malware scanner configuration, and configured DAT loading state are checked conditionally. Reachability is not a test of end-to-end request delivery, and scanner configuration checks do not submit files.

Health performs an actual temporary-file create/write/delete probe for writable storage. Health never automatically deletes stale import stages: neither release-like names nor native deletion handles prove that their payloads were published. It reports possible release residue separately from interrupted imports. The importer still cleans up its own stage normally. A chat-initiated Library Doctor scan waits at most 30 seconds (or the remaining reply deadline); only one such scan can remain in flight until storage responds. A completed timed-out scan can be retrieved once using its explicit recovery ID for five minutes by the same chat identity with the same library configuration and scan limit. Up to 16 unretrieved results are retained; a new scan cannot displace one of them.

7-Zip and other optional RAR readers do not produce a finding just because they are absent. An active failed queue row with an explicit missing-reader diagnosis produces a warning while the required reader is unavailable. Restart ROMarr after installing a compatible reader, then retry the import.

Each finding has a severity (`error`, `warning`, `info`), a title, an explanation, a recommended fix and zero or more one-click fixes.

## API

* `GET /api/v1/health/report`: the report as JSON. All three Health routes require authentication. `/api/health` is unchanged: it keeps its minimal unauthenticated answer for container health checks (it is one of the few open paths listed in `SECURITY.md`, alongside the sign-in pages).
* `POST /api/v1/health/fix` with `{"id": "<fix id>", "confirm": false, "request_id": "<issued id>"}`: run one fix. Obtain the optional 32-character hexadecimal `request_id` from `GET /api/v1/health/attempt` **before** the original POST and reuse it after an uncertain response. Without an ID, the request is not replay-protected. After a definitive refusal (for example, a backup is needed), correct the cause and obtain a fresh ID for a new attempt. Unused IDs expire after five minutes and the running server remembers completed attempts for one hour. Unknown, expired or previous-server IDs cannot start a repair. An expired receipt reports request_expired; the browser requires Check Again and an explicit new attempt.
* `GET /api/v1/health/support-bundle`: download the redacted support bundle (zip).

## Independent library scans

* `GET /api/v1/doctor/scan`: read-only audit of the distinct configured library roots (or the default root if no library is configured), with a shared file budget, including broken CUE sets, empty files, possible duplicate groups and estimated CHD/RVZ compression savings. Unreadable files, directory errors, skipped linked directories and the file cap make a score partial. The result lists roots, checked and skipped file counts, coverage errors and bounded examples. Duplicate counts and estimated savings are independent of display caps. Duplicate estimates are unavailable until descriptor coverage across all configured roots is complete. For bounded memory, the scan processes up to 200,000 descriptor references across roots and rejects individual descriptors larger than 8 MiB; hitting either limit is recorded as partial, not a zero duplicate count. Copies in separate configured libraries are not grouped together, but descriptors can own tracks in another root. Estimates are not instructions to delete files.
* `GET /api/v1/upgrades/revisions`: classify owned games in the cached catalogue by release tags and report non-retail candidates (up to 500 returned, 25 displayed). It reports cache freshness, completeness, a replaced snapshot, and unclassified items without filenames. It does not search indexers or verify whether a replacement exists; the separate compare endpoint compares supplied filenames. A failed scan or a scan with no games is not proof that all owned releases are retail.

Health report refreshes leave the independent scan results available. Library Doctor allows up to ten minutes for an explicit scan in the browser; shorter Health report and repair deadlines stay separate. Creating a settings backup updates the displayed backup age without running another full health report. The browser displays the saved file age and orders backup results using the server-side publication and observation timestamps. A report before publication cannot hide a newly published backup, and an older replay cannot replace a later observation of deletion.

## One-click fixes

Connection retests and proven stale-lock cleanup run on one click. Task retries can perform the same maintenance, imports, or download changes as the corresponding scheduled task, and settings backups write a private snapshot. These actions do not bypass authentication.

* `retest-client:<id>`, `retest-library:<id>`, `retest-indexer:<id>`, `retest-metadata:<id>`: test the connection again.
* `retry-task:<name>`: run an intended scheduled task or supported diagnostic command. `UpdateCheck` only checks, `Decompress` is a dry run, and Health refuses direct application or plugin installation commands. Use the Tasks or Update page to deliberately install updates.
* `create-backup`: write a uniquely named, privately staged and atomically published settings snapshot into `backups/` beside it (owner-only on POSIX; Windows access follows the data-folder ACL; newest 10 kept). Encrypted snapshots require the original separate key.
* `clear-update-lock`: remove the self-update lock, but only when it is **provably stale**: an empty directory older than ten minutes, which means no worker was ever started.

If a repair might have changed state before failing, the server reports an unknown outcome rather than a definitive refusal. Check again before retrying; a lost response reuses the original request ID so a replay cannot run the same repair twice. After an explicit terminal unknown result, the browser requires a fresh report and confirmation that the previous effects were checked. API clients must check those effects themselves before issuing a new ID; the API does not enforce this browser safeguard.

Destructive repairs need an explicit `confirm: true` **and** a settings backup less than a day old, otherwise they answer with `needs_confirmation` or `needs_backup` and change nothing:

* `release-update-lock`: release the lock a failed update left on purpose. Refused unless systemd positively reports the worker gone (an unanswered query is never treated as gone). The lock is renamed away atomically and re-checked before it is deleted, so a new update cannot lose its own lock to this repair. Read the update log first.

## Operation diagnostics

The Health page uses the process log, available from System → Logs (Info and up by default), and the same recent records are included in the redacted support bundle's `logs.txt`. Each server-received action queues its operation, HTTP status, duration in milliseconds, level and a sanitized reason or outcome. Successful backups, retests and scans are INFO; refused actions and incomplete scans are WARNING; failed scans and unexpected server exceptions are ERROR. Health report findings use their reported severity. Scan counts, failed paths and catalogue coverage are available in the respective API responses and UI, not in operation logs. Raw paths and counts are deliberately excluded from these logs. Unexpected Health endpoint exceptions record the exception type and source location instead of a potentially credential-bearing raw traceback.

Identical Health report outcomes and repeated authentication, permission or rate-limit responses are logged at most once per five minutes per operation/outcome; changed outcomes and manual scan/repair attempts are queued. Diagnostics are delivered by one bounded background worker; if its 128-entry queue fills, the newest diagnostic is dropped rather than delaying a response. Recent logs may lag behind operations. The ordinary HTTP access log still records each received request. A scan may return HTTP 200 and still be logged as failed or incomplete. Browser-only network failures that never reach ROMarr cannot be captured in its server log; check connectivity and browser diagnostics in that case.

The support bundle records collection failures before capturing recent logs; the completion of the requested bundle itself is logged after preparation, so it appears in live Logs and subsequent bundles, not necessarily the same download. The live log is a bounded ring (last 1,000 records), not an indefinite audit history. Use process log retention for longer history. Never log request headers, raw credentials or complete request/response bodies. Use the same redaction helpers for configured secrets and personal paths before logging and again when exporting.

## Support bundle

The bundle is a zip with `report.json`, `status.json`, `settings.json`, `tasks.json`, `queue.json`, `logs.txt`, `environment.json` and a README. Redaction is layered:

1. Any field whose **name** says it is a credential (password, API key, token, secret, cookie, authorization, passkey...) is masked.
2. Credentials **inside strings** are masked: `user:pass@host` in URLs, `?apikey=` style parameters, `Authorization:` headers, JWTs, common vendor token formats and 32-character hex keys.
3. The service's own stored secrets are removed **verbatim** wherever they appear.
4. Configured library, data and download folders become placeholders (`<library-1>`, `<data>`, `<downloads-1>`); home directories keep their shape but lose the account name (`C:\Users\<user>`, `/home/<user>`); UNC paths become `\\<host>\<share>`; e-mail addresses become `<email>`.

The settings database file itself is never included. Please read a bundle before sharing it: redaction is automatic, but you are the last check. The redaction is tested with fixtures that contain made-up secrets (`tests/test_support_bundle.py`).

Review Compression on the Health page expands or collapses Discs That Can Be Compressed from the current Library Doctor scan; it does not start a conversion or navigate. Go to Conversion within the expanded list opens the Conversion planner.
