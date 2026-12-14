"""Unit tests for WIB -> UTC conversions and GitHub Actions cron workflows."""

from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.main import wib_slot_to_utc

ROOT = Path(__file__).resolve().parent.parent


def test_wib_slot_to_utc_conversions():
    assert wib_slot_to_utc("2026-12-14", "08:30") == datetime(2026, 12, 14, 1, 30, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "09:00") == datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "13:00") == datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "16:00") == datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def test_github_actions_cron_schedules_match_wib_to_utc():
    expected = {
        "plan.yml": "30 1 * * 1-5",
        "post-slot-1.yml": "0 2 * * 1-5",
        "post-slot-2.yml": "0 6 * * 1-5",
        "post-slot-3.yml": "0 9 * * 1-5",
    }
    workflows_dir = ROOT / ".github" / "workflows"
    for filename, expected_cron in expected.items():
        wf = yaml.safe_load((workflows_dir / filename).read_text(encoding="utf-8"))
        # PyYAML parses top-level `on:` key as boolean True
        triggers = wf.get("on") or wf.get(True)
        crons = [item["cron"] for item in triggers["schedule"]]
        assert expected_cron in crons, f"{filename} expected cron {expected_cron}, got {crons}"
