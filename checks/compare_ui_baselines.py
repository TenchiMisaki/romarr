"""Report changed screenshots and new axe targets for fixture pages."""

import json
from pathlib import Path
import sys

from ui_layout_fixtures import CAPTURE_VIEWS


def findings(path):
    return {(rule["id"], json.dumps(target)) for rule in json.loads(path.read_text(encoding="utf-8"))
            for target in rule["targets"]}


def main(directory):
    base, head = directory / "base", directory / "head"
    print("## Browser layout comparison\n")
    print("| View | Screenshot | New axe findings |\n|---|---|---|")
    new_findings = []
    all_findings = []
    for slug in CAPTURE_VIEWS:
        for engine in ("chromium", "webkit"):
            name = f"{slug}-{engine}"
            image = f"{name}.png"
            audit = f"{name}.json"
            changed = (base / image).read_bytes() != (head / image).read_bytes()
            current = findings(head / audit)
            new = sorted(current - findings(base / audit))
            all_findings.extend((name, rule, target) for rule, target in sorted(current))
            print(f"| {name} | {'Changed · review artifact' if changed else 'Matches base'} | {len(new)} |")
            new_findings.extend((name, rule, target) for rule, target in new)
    if new_findings:
        print("\nNew axe findings by view, rule, and target:\n")
        for name, rule, target in new_findings:
            print("    " + json.dumps([name, rule, json.loads(target)]))
    print(f"\nTotal candidate axe findings (including inherited): {len(all_findings)}")
    return bool(all_findings)


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
