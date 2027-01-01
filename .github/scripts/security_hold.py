"""Fail-closed ROMarr incident latch, separate from sync scheduling."""
import argparse
import http.client
import json
import os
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
