"""Regression tests for the actual Health renderer and its independent API calls."""
from pathlib import Path
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@pytest.mark.parametrize("case", [
    "shared Advanced control",
    "minimum health check display and timestamps",
    "health report timeout releases controls and permits retry",
    "unknown repair outcome requires a fresh report before retry",
    "server unknown repair outcome preserves the request ID",
    "settled refusal is shown after navigation",
    "backup age remains correct with a skewed browser clock",
    "Doctor has a separate longer deadline",
    "malformed repair and navigation retain repair guard",
    "ordinary repairs and backups have independent guards",
    "connection retest remains available during blocked task",
    "inline backup retains separate visible result during ordinary repair",
    "repair finishing during navigation queues a second report",
    "backup age includes report probe time",
    "Doctor distinguishes file cap from access problems",
    "uncertain repair reuses attempt ID after a fresh report",
    "refused backup during navigation does not restore old timestamp",
    "invalid report duration is rejected",
    "report severity and escaping",
    "healthy report and failed report recovery retain tools",
    "backup updates header and blocks duplicate clicks",
    "failed repair retains server refusal and backup age",
    "canceled destructive action sends no request",
    "confirmed repair refreshes only report while scan is running",
    "revision failure, malformed response, empty and healthy scans distinguished",
    "revision display cap and localized count",
    "Doctor score and estimates distinguish incomplete and unhealthy scans",
    "Doctor root errors use plain language and preserve original diagnostics",
    "navigation prevents late scan write",
    "malformed Doctor data recovers and scan error retains server reason",
    "empty Doctor and fresh backup age are explicit",
    "rejected action retains HTTP detail",
    "finding status and optional context preserve actionability",
    "unknown and credential findings preserve meaning and escape contents",
    "rate limited retry preserves the original attempt ID",
    "resolved finding retires its retained repair ID before recurrence",
    "unknown repair ID survives temporarily missing finding",
    "repair failure visible after another lane redraws findings",
    "overlapping report keeps the in-flight repair request ID",
    "advanced backup timeout clears only after a successful recheck",
    "another tab repair activity does not display an unknown outcome",
    "replayed backup uses the saved timestamp",
    "backup publication orders absence observations independently of mtime",
    "failed recheck cannot restore a previously deleted backup receipt",
    "busy and unavailable scan guidance is visible",
    "busy repair guidance and retained refusal survive Check Again",
    "unresolved repair survives browser reload without a new request ID",
    "reopening Health preserves an acknowledged backup when report fails",
    "reopening Health cannot revive a legacy deleted backup",
    "duplicate repair buttons are all bound and disabled in flight",
    "backup ordering survives clock rollback and unknown probes",
    "new backup after server restart is not historical",
    "unavailable session storage requires explicit repair confirmation",
    "partial duplicate counts are scoped to scanned folders",
])
def test_health_renderer_behaviour(case):
    """Run one controlled report, repair, scan or navigation regression."""
    tests = Path(__file__).resolve().parent
    result = subprocess.run(
        ["node", str(tests / "fixtures" / "health_ui_harness.cjs"), case],
        encoding="utf-8", capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS " + case in result.stdout
