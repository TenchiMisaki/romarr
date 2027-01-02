import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request

FORK = "TenchiMisaki/romarr"
UPSTREAM = "BlizzHacker/romarr"
FORK_URL = f"https://github.com/{FORK}.git"
LINK = re.compile(r"Upstream: https://github\.com/BlizzHacker/romarr/pull/([1-9][0-9]*)")
APPLY = os.environ["APPLY"] == "true"


def github(*args):
    return json.loads(subprocess.check_output(["/usr/bin/gh", "api", *args]))


def git(*args, check=True):
    return subprocess.run(["/usr/bin/git", *args], check=check, stdout=subprocess.PIPE)


def has_no_unique_changes(main, head):
    result = git("merge-tree", "--write-tree", main, head, check=False)
    if result.returncode == 1:
        return False
    result.check_returncode()
    current_tree = git("rev-parse", f"{main}^{{tree}}").stdout.strip()
    return result.stdout.strip() == current_tree


def linked_pr(pull):
    if (
        pull["draft"]
        or pull["base"]["ref"] != "main"
        or (pull["head"]["repo"] or {}).get("full_name") != FORK
    ):
        return None
    links = [
        line.strip() for line in (pull["body"] or "").splitlines()
        if line.strip().lower().startswith("upstream:")
    ]
    match = LINK.fullmatch(links[0]) if len(links) == 1 else None
    return int(match[1]) if match else None


def read_upstream_pr(number):
    url = f"https://api.github.com/repos/{UPSTREAM}/pulls/{number}"
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code not in (403, 404):
            raise
    # The fork token can be restricted to the fork. The upstream PR is public.
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def official_merge(number):
    pull = read_upstream_pr(number)
    if pull is None:
        return None
    sha = pull["merge_commit_sha"]
    if (
        pull["merged"] and pull["merged_at"]
        and pull["base"]["ref"] == "main"
        and pull["base"]["repo"]["full_name"] == UPSTREAM
        and (pull["head"]["repo"] or {}).get("full_name") == FORK
        and sha and re.fullmatch(r"[a-f0-9]{40}", sha)
    ):
        return sha
    return None


def verify_and_close(pull, upstream_number, merge_sha):
    number = pull["number"]
    endpoint = f"repos/{FORK}/pulls/{number}"
    head = pull["head"]["sha"]
    git(
        "fetch", "--quiet", "--no-tags", FORK_URL,
        "refs/heads/main:refs/heads/main", f"refs/pull/{number}/head:refs/verify/pull",
    )
    main = git("rev-parse", "refs/heads/main").stdout.decode().strip()
    fetched_head = git("rev-parse", "refs/verify/pull").stdout.decode().strip()
    git("update-ref", "-d", "refs/verify/pull")
    if head != fetched_head:
        print(f"#{number}: fork PR head changed. Recheck on the next run.")
        return
    if (git("cat-file", "-e", f"{merge_sha}^{{commit}}", check=False).returncode
            or git("merge-base", "--is-ancestor", merge_sha, main, check=False).returncode):
        print(f"#{number}: upstream #{upstream_number} merge has not reached fork main.")
        return
    if not has_no_unique_changes(main, head):
        print(f"#{number}: fork branch would change main or conflict. Leave open for review.")
        return
    fresh = github(endpoint)
    if (
        fresh["state"] != "open"
        or linked_pr(fresh) != upstream_number
        or fresh["head"]["sha"] != head
        or github(f"repos/{FORK}/git/ref/heads/main")["object"]["sha"] != main
    ):
        print(f"#{number}: fork PR or main changed. Recheck on the next run.")
        return
    if not APPLY:
        print(f"#{number}: eligible after upstream #{upstream_number}. Dry run.")
        return
    close_after_verification(pull, upstream_number, main)


def reopen(endpoint, number):
    reopened = github("--method", "PATCH", endpoint, "-f", "state=open")
    if reopened["state"] != "open":
        raise RuntimeError(f"#{number}: could not confirm recovery after closeout.")


def close_after_verification(pull, upstream_number, main):
    number = pull["number"]
    endpoint = f"repos/{FORK}/pulls/{number}"
    try:
        result = github("--method", "PATCH", endpoint, "-f", "state=closed")
        if result["merged"]:
            raise RuntimeError(f"#{number}: GitHub reports a concurrent merge.")
        verified = (
            result["state"] == "closed"
            and result["head"]["sha"] == pull["head"]["sha"]
            and linked_pr(result) == upstream_number
            and github(f"repos/{FORK}/git/ref/heads/main")["object"]["sha"] == main
        )
    except (subprocess.CalledProcessError, ValueError, KeyError):
        # A failed response can still follow a successful write.
        reopen(endpoint, number)
        raise
    if not verified:
        reopen(endpoint, number)
        print(f"#{number}: reopened after a concurrent change. Recheck on the next run.")
        return
    print(f"#{number}: closed without merging after upstream #{upstream_number} synced.")


def run():
    pages = github("--paginate", "--slurp", f"repos/{FORK}/pulls?state=open&base=main&per_page=100")
    for page in pages:
        for pull in page:
            number = linked_pr(pull)
            if number is None:
                continue
            merge_sha = official_merge(number)
            if merge_sha:
                verify_and_close(pull, number, merge_sha)
            else:
                print(f"#{pull['number']}: upstream #{number} has no verified merge.")


with tempfile.TemporaryDirectory() as scratch:
    os.chdir(scratch)
    git("init", "--quiet", "--bare", ".")
    run()
