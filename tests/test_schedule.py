"""Unit tests for WIB -> UTC conversions and GitHub Actions off-peak cron workflows."""

from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.main import wib_slot_to_utc

ROOT = Path(__file__).resolve().parent.parent


def test_wib_slot_to_utc_conversions():
    assert wib_slot_to_utc("2026-12-14", "08:17") == datetime(2026, 12, 14, 1, 17, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "09:00") == datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "13:00") == datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)
    assert wib_slot_to_utc("2026-12-14", "16:00") == datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def test_github_actions_plan_workflow_has_offpeak_and_backup_crons():
    workflows_dir = ROOT / ".github" / "workflows"
    wf = yaml.safe_load((workflows_dir / "plan.yml").read_text(encoding="utf-8"))
    # PyYAML parses top-level `on:` key as boolean True
    triggers = wf.get("on") or wf.get(True)
    crons = [item["cron"] for item in triggers["schedule"]]
    assert "17 1 * * 1-5" in crons  # 08:17 WIB primary
    assert "43 1 * * 1-5" in crons  # 08:43 WIB backup 1
    assert "17 2 * * 1-5" in crons  # 09:17 WIB backup 2


def test_manual_slot_workflows_have_workflow_dispatch():
    workflows_dir = ROOT / ".github" / "workflows"
    for filename in ("post-slot-1.yml", "post-slot-2.yml", "post-slot-3.yml"):
        wf = yaml.safe_load((workflows_dir / filename).read_text(encoding="utf-8"))
        triggers = wf.get("on") or wf.get(True)
        assert "workflow_dispatch" in triggers
