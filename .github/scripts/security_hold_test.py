"""Verify the evidence required for a first-attempt Gitleaks run."""
import unittest
from unittest.mock import Mock, patch

import security_hold as hold


class ScanEvidenceTest(unittest.TestCase):
    def check(self, event, step_conclusion):
        timestamp = "2027-01-01T00:01:00Z"
        revision = "a" * 40
        run = {
            "id": 123, "workflow_id": hold.WORKFLOW_ID, "path": hold.WORKFLOW_PATH,
            "name": "Secrets", "event": event, "head_sha": revision, "run_attempt": 1,
            "status": "completed", "conclusion": "success", "updated_at": timestamp,
            "repository": {"id": hold.REPO_ID}, "head_repository": {"id": hold.REPO_ID},
        }
        steps = [] if step_conclusion is None else [{
            "name": hold.SCAN_STEPS[event], "status": "completed", "conclusion": step_conclusion,
        }]
        job = {
            "name": "Gitleaks", "workflow_name": "Secrets", "run_id": 123, "run_attempt": 1,
            "head_sha": revision, "status": "completed", "conclusion": "success",
            "completed_at": timestamp, "steps": steps,
        }
        read = Mock(return_value={"jobs": [job], "total_count": 1})
        with patch.object(hold, "workflow_runs", return_value=[run]):
            if step_conclusion == "success":
                hold.check_recent_scans(read, {"created_at": timestamp}, hold.time_value(timestamp))
            else:
                with self.assertRaises(hold.Hold):
                    hold.check_recent_scans(read, {"created_at": timestamp}, hold.time_value(timestamp))
        read.assert_called_once_with(f"repos/{hold.REPO}/actions/runs/123/attempts/1/jobs?per_page=100")

    def test_pass_only_with_a_completed_scan(self):
        for event in ("pull_request", "workflow_dispatch"):
            for conclusion in ("success", "skipped", None):
                with self.subTest(event=event, conclusion=conclusion):
                    self.check(event, conclusion)


if __name__ == "__main__":
    unittest.main()
