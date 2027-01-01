"""Fail-closed ROMarr incident latch, separate from sync scheduling."""
import argparse
import json
import os
import subprocess
import sys

REPO = "TenchiMisaki/romarr"
REPO_ID = 1486459831
ANCHOR = "9e28d3e8b7b674328c287e7ce4b0fd8922f286b0"
CONTEXT = "romarr/security-hold"
OWNER = ("TenchiMisaki", 71314201)
REASONS = {
    "outgoing-secret": "HOLD: unpublished outgoing secret finding",
    "sync-secret": "HOLD: incoming sync secret scan rejected",
    "pr-secret": "HOLD: PR secret scan rejected",
}

class Hold(RuntimeError):
    pass

def api(endpoint, fields=None):
    cmd = ["gh", "api", "--hostname", "github.com", "--method",
           "POST" if fields else "GET", endpoint]
    for key, value in (fields or {}).items():
        cmd += ["-f", f"{key}={value}"]
    try:
        return json.loads(subprocess.check_output(cmd, timeout=30, stderr=subprocess.DEVNULL))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise Hold("GitHub hold state unavailable") from error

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

def require_clear(read=api):
    try:
        row = state(read)
        if (row["state"], row["creator"]["login"], row["creator"]["id"]) != ("success", *OWNER):
            raise Hold("Security hold ACTIVE; explicit owner release required")
    except (KeyError, TypeError, ValueError) as error:
        raise Hold("Malformed hold evidence") from error

def trip(reason, read=api):
    if reason not in REASONS:
        raise Hold("Invalid hold reason")
    # Never write a success/clear state from automated code.
    try:
        require_clear(read)
    except Hold:
        # Still try to write a failure when state is unverified, but avoid
        # repeated writes when it is already known to be latched.
        current = state(read)
        if current["state"] in {"failure", "error", "pending"}:
            return
    row = read(f"repos/{REPO}/statuses/{ANCHOR}",
               {"state": "failure", "context": CONTEXT, "description": REASONS[reason]})
    if row["state"] != "failure" or row["context"] != CONTEXT:
        raise Hold("Hold write not verified")
    if state(read)["state"] != "failure":
        raise Hold("Hold readback not verified")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trip", choices=REASONS)
    args = parser.parse_args()
    try:
        if args.trip:
            trip(args.trip)
            print("ROMarr security hold ACTIVE; owner release required")
        else:
            require_clear()
            print("ROMarr security hold CLEAR")
        return 0
    except (Hold, KeyError, TypeError, ValueError) as error:
        print(f"ROMarr SECURITY HOLD: BLOCKED: {error}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
