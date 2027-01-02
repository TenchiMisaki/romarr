"""Fail-closed ROMarr incident latch, separate from sync scheduling."""
import argparse
import http.client
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

REPO = "TenchiMisaki/romarr"
REPO_ID = 1486459831
ANCHOR = "9e28d3e8b7b674328c287e7ce4b0fd8922f286b0"
CONTEXT = "romarr/security-hold"
OWNER = ("TenchiMisaki", 71314201)
REASONS = {
    "outgoing-secret": "HOLD: unpublished outgoing secret finding",
    "sync-secret": "HOLD: incoming sync secret scan rejected",
    "pr-secret": "HOLD: PR secret scan rejected",
    "github-secret": "HOLD: GitHub secret scan rejected or incomplete",
}

class Hold(RuntimeError):
    pass

def api(endpoint, fields=None):
    """Bounded authenticated request to the fixed GitHub REST origin."""
    prefix = f"repos/{REPO}"
    if endpoint != prefix and not endpoint.startswith(prefix + "/"):
        raise Hold("Unexpected GitHub endpoint")
    if fields is not None and (
        endpoint != f"{prefix}/statuses/{ANCHOR}"
        or fields.get("state") != "failure"
        or fields.get("context") != CONTEXT
        or fields.get("description") not in REASONS.values()
        or set(fields) != {"state", "context", "description"}
    ):
        raise Hold("Unexpected hold write")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise Hold("GitHub authorization unavailable")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "ROMarr-fork-admission",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if fields is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        body = json.dumps(fields).encode() if fields is not None else None
        connection.request("POST" if fields is not None else "GET", "/" + endpoint,
                           body=body, headers=headers)
        response = connection.getresponse()
        if response.status != (201 if fields is not None else 200):
            raise Hold("GitHub hold evidence or write unavailable")
        limit = 8 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise Hold("GitHub response exceeds evidence limit")
        return json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise Hold("GitHub hold state unavailable") from error
    finally:
        connection.close()


def state(read):
    repo = read(f"repos/{REPO}")
    if (repo["id"], repo["full_name"], repo["archived"]) != (REPO_ID, REPO, False):
        raise Hold("Unexpected repository identity")
    result = read(f"repos/{REPO}/commits/{ANCHOR}/status?per_page=100")
    rows = result["statuses"]
    if result["sha"] != ANCHOR or not isinstance(rows, list) or result["total_count"] != len(rows):
        raise Hold("Incomplete hold evidence")
    matching = [row for row in rows if row["context"].lower() == CONTEXT]
    if len(matching) != 1:
        raise Hold("Missing or ambiguous security hold")
    latest = matching[0]
    # The combined endpoint omits creator. Bind the immutable status ID
    # to the history endpoint rather than trusting a previous clear.
    history = read(f"repos/{REPO}/commits/{ANCHOR}/statuses?per_page=100")
    if not isinstance(history, list):
        raise Hold("Invalid status history")
    context_records = [row for row in history if row["context"].lower() == CONTEXT]
    if not context_records or context_records[0]["id"] != latest["id"]:
        raise Hold("Hold changed during verification")
    records = [row for row in history if row["id"] == latest["id"]]
    if len(records) != 1 or records[0]["state"] != latest["state"] or records[0]["context"].lower() != CONTEXT:
        raise Hold("Latest hold status could not be verified")
    return records[0]


WORKFLOW_ID = 471710948
WORKFLOW_PATH = ".github/workflows/repository-secret-patterns.yml"
SCAN_STEPS = {
    "pull_request": "Scan only secrets introduced by the exact pull request",
    "push": "Scan only secrets introduced by the exact main push",
    "workflow_dispatch": "Check working tree for generic secret patterns (redacted)",
}


class ScanRejected(Hold):
    pass


def time_value(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise Hold("Missing or malformed GitHub evidence time")
    return datetime.fromisoformat(value)


def matching_run(run):
    if (run["repository"]["id"], run["workflow_id"], run["path"], run["name"]) != (
        REPO_ID, WORKFLOW_ID, WORKFLOW_PATH, "Secrets"
    ):
        raise Hold("Unexpected secret workflow identity")
    if (type(run["id"]) is not int or run["id"] <= 0
            or type(run["run_attempt"]) is not int or not 1 <= run["run_attempt"] <= 51
            or not re.fullmatch(r"[0-9a-f]{40}", run["head_sha"])):
        raise Hold("Invalid secret workflow run identity")
    return run["head_repository"]["id"] == REPO_ID and run["event"] in SCAN_STEPS


def workflow_runs(read, cleared, now):
    if now < cleared or now - cleared >= timedelta(days=58):
        raise Hold("Security hold evidence window expired; owner review required")
    workflow = read(f"repos/{REPO}/actions/workflows/{WORKFLOW_ID}")
    if (workflow["id"], workflow["path"], workflow["name"], workflow["state"]) != (
        WORKFLOW_ID, WORKFLOW_PATH, "Secrets", "active"
    ):
        raise Hold("Secret workflow unavailable or changed")
    # A workflow can be rerun for 30 days. Include pre-release runs so a
    # newer attempt cannot hide a post-release rejection.
    start = cleared - timedelta(days=31)
    created = quote(f">={start.strftime('%Y-%m-%dT%H:%M:%SZ')}", safe="")
    rows = []
    for page in range(1, 11):
        result = read(
            f"repos/{REPO}/actions/workflows/{WORKFLOW_ID}/runs"
            f"?created={created}&per_page=100&page={page}"
        )
        count = result["total_count"]
        batch = result["workflow_runs"]
        if type(count) is not int or not 0 <= count < 1000 or not isinstance(batch, list):
            raise Hold("Secret workflow inventory exceeds verified API coverage")
        if page == 1:
            expected = count
        if count != expected:
            raise Hold("Secret workflow inventory changed during verification")
        rows.extend(batch)
        if len(rows) >= expected:
            break
        if len(batch) != 100:
            raise Hold("Incomplete secret workflow inventory")
    if len(rows) != expected or len({row["id"] for row in rows}) != expected:
        raise Hold("Incomplete or duplicate secret workflow inventory")
    return rows


def inspect_attempt(read, run, attempt, cleared):
    endpoint = f"repos/{REPO}/actions/runs/{run['id']}/attempts/{attempt}"
    # A completed first PR or manual attempt is already identified by the
    # workflow inventory. Its scan step still needs separate job evidence.
    use_listed_attempt = (
        run["event"] != "push" and attempt == run["run_attempt"] == 1
        and run["status"] == "completed" and run["conclusion"] == "success"
    )
    detail = run if use_listed_attempt else read(endpoint)
    if not matching_run(detail) or any(
        detail[key] != run[key] for key in ("id", "head_sha", "event")
    ) or detail["run_attempt"] != attempt:
        raise Hold("Unexpected secret workflow attempt identity")
    if time_value(detail["updated_at"]) < cleared:
        return
    jobs = read(f"{endpoint}/jobs?per_page=100")
    entries = jobs["jobs"]
    if not isinstance(entries, list) or jobs["total_count"] != len(entries) or len(entries) > 100:
        raise Hold("Incomplete Gitleaks job inventory")
    if not entries and run["event"] == "push" and detail["status"] == "completed":
        raise ScanRejected("Main-push Gitleaks did not complete; owner release required")
    if not entries and (detail["status"] != "completed"
                        or detail["conclusion"] in {"cancelled", "skipped"}):
        return
    if len(entries) != 1:
        raise Hold("Missing or ambiguous Gitleaks job")
    job = entries[0]
    if (job["name"], job["workflow_name"], job["run_id"], job["run_attempt"], job["head_sha"]) != (
        "Gitleaks", "Secrets", run["id"], attempt, run["head_sha"]
    ):
        raise Hold("Unexpected Gitleaks job identity")
    steps = [step for step in job["steps"] if step["name"] == SCAN_STEPS[run["event"]]]
    if run["event"] == "push" and steps and any(
        step["name"] == SCAN_STEPS["workflow_dispatch"] and step["conclusion"] not in {None, "skipped"}
        for step in job["steps"]
    ):
        raise Hold("Unexpected full-tree scan in main-push workflow")
    if run["event"] == "push" and not steps:
        # Historical runs used the former full-tree step, before this workflow
        # revision. Preserve their evidence (including rejected reruns).
        steps = [step for step in job["steps"] if step["name"] == SCAN_STEPS["workflow_dispatch"]]
    if len(steps) > 1:
        raise Hold("Ambiguous Gitleaks scan step")
    rejected = bool(steps and steps[0]["status"] == "completed" and steps[0]["conclusion"] == "failure")
    if job["status"] != "completed":
        # A finished scan can reject while runner cleanup is still active.
        if rejected and time_value(steps[0]["completed_at"]) >= cleared:
            raise ScanRejected("Gitleaks rejected or could not complete; owner release required")
        if detail["status"] == "completed":
            raise Hold("Inconsistent Gitleaks job evidence")
        return
    completed = time_value(job["completed_at"])
    if completed < cleared:
        return
    if job["conclusion"] in {"failure", "timed_out", "action_required", "startup_failure"} or rejected:
        raise ScanRejected("Gitleaks rejected or could not complete; owner release required")
    if job["conclusion"] in {"cancelled", "skipped"}:
        if run["event"] == "push" and not (
            len(steps) == 1 and steps[0]["status"] == "completed"
            and steps[0]["conclusion"] == "success"
        ):
            raise ScanRejected("Main-push Gitleaks did not complete; owner release required")
        if detail["conclusion"] not in {"cancelled", "skipped", None}:
            raise Hold("Inconsistent cancelled Gitleaks scan")
        return
    if (job["conclusion"] != "success" or len(steps) != 1
            or steps[0]["status"] != "completed" or steps[0]["conclusion"] != "success"):
        raise Hold("Gitleaks scan success could not be verified")


def check_recent_scans(read, row, now=None):
    cleared = time_value(row["created_at"])
    rows = workflow_runs(read, cleared, now or datetime.now(UTC))
    for run in rows:
        # The API returns updated_at for the latest attempt, including reruns.
        if time_value(run["updated_at"]) < cleared:
            continue
        if not matching_run(run):
            continue
        for attempt in range(1, run["run_attempt"] + 1):
            inspect_attempt(read, run, attempt, cleared)


def require_clear(read=api, *, persist=True):
    try:
        row = state(read)
        if (row["state"], row["creator"]["login"], row["creator"]["id"]) != ("success", *OWNER):
            raise Hold("Security hold ACTIVE; explicit owner release required")
        try:
            check_recent_scans(read, row)
        except ScanRejected:
            if persist:
                trip("github-secret", read, expected_clear_id=row["id"])
            raise
        if state(read)["id"] != row["id"]:
            raise Hold("Security hold changed during verification")
    except (KeyError, TypeError, ValueError) as error:
        raise Hold("Malformed hold evidence") from error


def trip(reason, read=api, *, expected_clear_id=None):
    if reason not in REASONS:
        raise Hold("Invalid hold reason")
    current = state(read)
    if current["state"] in {"failure", "error", "pending"}:
        return
    if expected_clear_id is not None and current["id"] != expected_clear_id:
        raise Hold("Owner release changed during rejection verification")
    row = read(f"repos/{REPO}/statuses/{ANCHOR}",
               {"state": "failure", "context": CONTEXT, "description": REASONS[reason]})
    if row["state"] != "failure" or row["context"] != CONTEXT:
        raise Hold("Hold write not verified")
    if state(read)["state"] != "failure":
        raise Hold("Hold readback not verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trip", choices=REASONS)
    parser.add_argument("--read-only", action="store_true")
    args = parser.parse_args()
    try:
        if args.trip and args.read_only:
            raise Hold("Read-only mode cannot write a hold")
        if args.trip:
            trip(args.trip)
            print("ROMarr security hold ACTIVE; owner release required")
        else:
            require_clear(persist=not args.read_only)
            print("ROMarr security hold CLEAR")
        return 0
    except (Hold, KeyError, TypeError, ValueError) as error:
        print(f"ROMarr SECURITY HOLD: BLOCKED: {error}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
