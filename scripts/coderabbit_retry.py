#!/usr/bin/env python3
"""Schedule one guarded CodeRabbit request on the persistent user timer."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from time import sleep

SCRIPT = Path(__file__).resolve()
if (SCRIPT.parent / "github_metadata.py").is_file():
    import github_metadata as metadata
else:
    sys.path.insert(0, str(SCRIPT.parents[1]))
    from romarr import github_metadata as metadata

REPO = "TenchiMisaki/romarr"
REPO_ID = 1486459831
HOME = Path.home()
GH = os.environ.get("ROMARR_RETRY_GH") or shutil.which("gh")
STATE = HOME / ".local/state/romarr-coderabbit-retry"
UNITS = HOME / ".config/systemd/user"


def command(*args):
    """Capture subprocess output without including it in errors."""
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=45).stdout.strip()


def gh_command(*args):
    """Use the same CLI credentials in the interactive and scheduled environments."""
    environment = {"HOME": str(HOME), "PATH": "/usr/local/bin:/usr/bin:/bin",
                   "GH_PROMPT_DISABLED": "1"}
    result = subprocess.run([GH, *args], check=True, capture_output=True,
                            text=True, timeout=20, env=environment)
    return result.stdout


def read_api(path, headers):
    """Use the shared bounded metadata transport and retry transient reads only."""
    for attempt in range(1, 4):
        try:
            return metadata.read_json(f"{metadata.API}/{path}", headers=headers)
        except metadata.GitHubMetadataError as error:
            transient = (error.status_code in (500, 502, 503, 504)
                         or error.reason in {"deadline_exceeded", "transport_failed",
                                             "ConnectionError", "ConnectTimeout", "ReadTimeout",
                                             "socket_timeout", "dns_failed"})
            if attempt == 3 or not transient:
                raise
        print(f"GitHub metadata temporarily unavailable. Attempt {attempt}/3. Retrying in 5s.",
              flush=True)
        sleep(5)


def post_comment(pr):
    """Send the authorized review request once through the CLI write path."""
    return json.loads(gh_command("api", f"repos/{REPO}/issues/{pr}/comments", "-X", "POST",
                                 "-f", "body=@coderabbitai review"))


def verify_machine():
    """Require a user-owned Linux home and a GitHub CLI before continuing."""
    if (os.getuid() == 0 or HOME.stat().st_uid != os.getuid() or not GH
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(HOME))
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", GH)
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", sys.executable)
            or not os.access(sys.executable, os.X_OK)):
        raise ValueError("unsupported local account or GitHub CLI")
    return Path("/etc/machine-id").read_text(encoding="ascii").strip()


def current(args):
    """Require the authorized fork, open PR, base, head, and rate-limited check."""
    token = gh_command("auth", "token", "--hostname", "github.com").strip()
    if not token:
        raise ValueError("GitHub CLI has no stored credential")
    headers = {"Authorization": f"Bearer {token}"}
    if read_api("user", headers)["login"] != "TenchiMisaki":
        raise ValueError("GitHub account mismatch")
    if not matching_pr(args, headers):
        return False
    checks = read_api(
        f"repos/{REPO}/commits/{args.head}/check-runs?check_name=CodeRabbit&per_page=100", headers)
    check = next((check for check in checks["check_runs"] if check["name"] == "CodeRabbit"), None)
    return bool(check and check["status"] == "completed" and check["conclusion"] == "neutral"
                and check["output"]["title"] == "Review rate limited"
                and matching_pr(args, headers))


def matching_pr(args, headers):
    """Read the exact PR and current fork base immediately before use."""
    pr = read_api(f"repos/{REPO}/pulls/{args.pr}", headers)
    if (pr["base"]["repo"]["id"] != REPO_ID or pr["base"]["ref"] != "main"
            or pr["head"]["repo"]["id"] != REPO_ID or pr["number"] != args.pr
            or pr["state"] != "open" or pr["draft"]
            or pr["base"]["sha"] != args.base or pr["head"]["sha"] != args.head):
        return False
    if read_api(f"repos/{REPO}/git/ref/heads/main", headers)["object"]["sha"] != args.base:
        return False
    return True


def receipt(path, message):
    """Create and durably flush a receipt before allowing a write to GitHub."""
    with path.open("x", encoding="utf-8") as output:
        output.write(message + "\n")
        output.flush()
        os.fsync(output.fileno())
    sync_receipt_directory(path.parent)


def sync_receipt_directory(path):
    """Durably persist the directory entry on the Linux retry host."""
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def send(args, folder):
    """Attempt one comment at most, leaving ambiguous writes for readback."""
    if datetime.now(timezone.utc).timestamp() < args.epoch:
        raise ValueError("retry deadline has not elapsed")
    intent = folder / "attempted"
    if intent.exists():
        print("Existing attempt receipt. Check GitHub before any manual retry.")
        return
    if not current(args):
        print("PR identity or review status changed. No request sent.")
        return
    try:
        receipt(intent, f"{datetime.now(timezone.utc).isoformat()} {REPO} #{args.pr} {args.head}")
    except FileExistsError:
        return
    result = post_comment(args.pr)
    receipt(folder / "sent", result["html_url"])
    print(result["html_url"])


def schedule(args, folder):
    """Install and enable a disk-backed one-shot calendar timer."""
    deadline = datetime.fromtimestamp(args.epoch, timezone.utc)
    if not 15 <= (deadline - datetime.now(timezone.utc)).total_seconds() <= 86400:
        raise ValueError("deadline must be 15 seconds to 24 hours in the future")
    if command("loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value") != "yes":
        raise ValueError("user manager is not configured to start on boot")
    if not current(args):
        raise ValueError("PR identity or rate-limit status does not match")
    install_timer(args, folder, deadline)


def install_timer(args, folder, deadline):
    """Write persistent unit files and enable the timer after preflight."""
    folder.mkdir(parents=True, mode=0o700)
    unit = f"romarr-coderabbit-retry-{args.pr}-{args.head}"
    service = UNITS / f"{unit}.service"
    timer = UNITS / f"{unit}.timer"
    created = []
    try:
        script = folder / "retry.py"
        shutil.copyfile(SCRIPT, script)
        transport = folder / "github_metadata.py"
        shutil.copyfile(Path(metadata.__file__), transport)
        script.chmod(0o600)
        transport.chmod(0o600)
        UNITS.mkdir(parents=True, exist_ok=True)
        with service.open("x", encoding="utf-8") as output:
            created.append(service)
            output.write("[Service]\nType=oneshot\nUMask=0077\nTimeoutStartSec=10min\n"
                         f"Environment=ROMARR_RETRY_GH={GH}\n"
                         f"Environment=ROMARR_RETRY_MACHINE={verify_machine()}\n"
                         f"ExecStart={sys.executable} {script} send {args.pr} {args.base} "
                         f"{args.head} {args.epoch}\n")
        with timer.open("x", encoding="utf-8") as output:
            created.append(timer)
            output.write(f"[Timer]\nOnCalendar={deadline:%Y-%m-%d %H:%M:%S} UTC\n"
                         "AccuracySec=1s\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n")
        command("systemctl", "--user", "daemon-reload")
        if (deadline - datetime.now(timezone.utc)).total_seconds() < 5:
            raise ValueError("retry deadline is too close to enable the timer")
    except (OSError, ValueError, subprocess.SubprocessError):
        for path in reversed(created):
            path.unlink()
        shutil.rmtree(folder)
        raise
    # An ambiguous enable may have started the unit. Keep state for readback.
    command("systemctl", "--user", "enable", "--now", timer.name)
    print(command("systemctl", "--user", "show", timer.name, "-p", "UnitFileState",
                  "-p", "ActiveState", "-p", "NextElapseUSecRealtime"))


def main():
    """Validate immutable source arguments before scheduling or sending."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("schedule", "send"))
    parser.add_argument("pr", type=int)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("epoch", type=int, help="UTC Unix time after the CodeRabbit cooldown")
    args = parser.parse_args()
    if (not 1 <= args.pr <= 9999999 or args.base == args.head
            or any(not re.fullmatch(r"[0-9a-f]{40}", value) for value in (args.base, args.head))):
        parser.error("expected a PR number and distinct full base and head SHAs")
    try:
        machine = verify_machine()
        if args.action == "send" and os.environ.get("ROMARR_RETRY_MACHINE") != machine:
            raise ValueError("scheduled host does not match")
        folder = STATE / f"{args.pr}-{args.head}"
        if args.action == "schedule":
            schedule(args, folder)
        else:
            send(args, folder)
    except ValueError as error:
        parser.exit(1, f"Retry blocked: {error}\n")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError):
        parser.exit(1, "Retry blocked. Check local receipts and GitHub before retrying.\n")


if __name__ == "__main__":
    main()
