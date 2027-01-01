"""Admission check for a main revision whose live validation must finish."""

import argparse
import json
import re
import subprocess
from urllib.parse import urlencode

REPO = "TenchiMisaki/romarr"
REPO_ID = 1486459831
WORKFLOWS = {
    "docker.yml": 443646698,
    "fork-sonarcloud-findings.yml": 475908260,
}
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}
TERMINAL = {"success", "failure", "cancelled", "skipped", "neutral",
            "action_required", "timed_out", "stale", "startup_failure"}
DEFER = 75


class Unverified(RuntimeError):
    """GitHub evidence is missing, malformed or inconsistent."""


def require(condition, message):
    """Reject invalid evidence without admitting a ref update."""
    if not condition:
        raise Unverified(message)


def verify_ref(api, base):
    """Bind all run evidence to the still-current fork main."""
    ref = api(f"repos/{REPO}/git/ref/heads/main")
    require(ref["ref"] == "refs/heads/main" and ref["object"]["type"] == "commit"
            and ref["object"]["sha"] == base, "Fork main changed during admission.")


def check_main(api, base):
    """Return exact-main terminal run records and any reasons to defer.

    Both workflows run on every main push. A missing event may still be
    registering; a failed terminal run remains a failed run, not a pass.
    """
    require(isinstance(base, str) and re.fullmatch(r"[0-9a-f]{40}", base),
            "Expected a full main SHA.")
    repo = api(f"repos/{REPO}")
    require(repo["id"] == REPO_ID and repo["full_name"] == REPO
            and repo["default_branch"] == "main" and not repo["archived"],
            "Unexpected fork identity.")
    verify_ref(api, base)
    query = urlencode({"branch": "main", "head_sha": base, "per_page": 100})
    finished, deferred = [], []
    for filename, workflow_id in WORKFLOWS.items():
        path = f".github/workflows/{filename}"
        workflow = api(f"repos/{REPO}/actions/workflows/{filename}")
        require(workflow["id"] == workflow_id and workflow["path"] == path
                and workflow["state"] == "active", f"Unexpected workflow: {filename}.")
        listing = api(f"repos/{REPO}/actions/workflows/{workflow_id}/runs?{query}")
        rows = listing["workflow_runs"]
        require(isinstance(rows, list) and type(listing["total_count"]) is int
                and listing["total_count"] == len(rows) <= 100,
                f"Incomplete run inventory: {filename}.")
        seen = set()
        push = False
        for row in rows:
            run_id = row["id"]
            require(type(run_id) is int and run_id > 0 and run_id not in seen
                    and row["workflow_id"] == workflow_id and row["path"] == path
                    and row["head_sha"] == base and row["head_branch"] == "main"
                    and row["repository"]["id"] == REPO_ID
                    and row["head_repository"]["id"] == REPO_ID
                    and row["event"] in {"push", "workflow_dispatch"}
                    and type(row["run_attempt"]) is int and row["run_attempt"] > 0,
                    f"Unexpected run identity: {filename}.")
            seen.add(run_id)
            push |= row["event"] == "push"
            status, conclusion = row["status"], row["conclusion"]
            label = f"{filename} run {run_id} attempt {row['run_attempt']}"
            if status == "completed":
                require(conclusion in TERMINAL, f"Invalid completed run: {label}.")
                finished.append(f"{label}: {conclusion}")
            else:
                require(status in ACTIVE and conclusion is None,
                        f"Invalid active run: {label}.")
                deferred.append(f"{label}: {status}")
        if not push:
            deferred.append(f"{filename}: exact-main push run not registered")
    verify_ref(api, base)
    return finished, deferred


def github(endpoint):
    """Read GitHub using the current restricted authenticated CLI context."""
    try:
        raw = subprocess.check_output(
            ["gh", "api", "--hostname", "github.com", endpoint],
            timeout=20, stderr=subprocess.DEVNULL,
        )
        return json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise Unverified(f"GitHub read failed: {endpoint.split('?')[0]}.") from error


def main():
    """Distinguish deliberate deferral from failed evidence and readiness."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    args = parser.parse_args()
    try:
        finished, deferred = check_main(github, args.base)
    except (Unverified, KeyError, TypeError, ValueError) as error:
        print(f"UNVERIFIED: {error}")
        return 1
    for item in finished:
        print(f"TERMINAL (original conclusion retained): {item}")
    for item in deferred:
        print(f"DEFERRED: {item}")
    if deferred:
        return DEFER
    print("READY: exact-main validation is terminal; no existing conclusion changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
