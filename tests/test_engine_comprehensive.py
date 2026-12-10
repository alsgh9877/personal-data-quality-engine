import copy
import json
from pathlib import Path

from personal_data_quality import ObservationState, PersonalDataQualityEngine
from personal_data_quality.__main__ import main as cli_main

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic_bundle.json"


def test_full_synthetic_quality_and_reconciliation_without_mutation():
    raw_bundle = json.loads(FIXTURE.read_text(encoding="utf-8"))
    snapshot_before = copy.deepcopy(raw_bundle)

    report = PersonalDataQualityEngine().run(raw_bundle)

    # Read-only guarantee: original input dict is untouched
    assert raw_bundle == snapshot_before
    assert report["read_only"] is True
    assert report["auto_mutate_ledger"] is False

    categories = {iss["category"] for iss in report["issues"]}
    assert "KST_DATE_BOUNDARY_SHIFT" in categories
    assert "DUPLICATE_TRANSACTION" in categories
    assert "PARTIAL_REFUND_DETECTED" in categories
    assert "ZERO_OR_DECLINED_TX" in categories
    assert "CARD_BILL_DOUBLE_COUNT" in categories
    assert "SLEEP_DATE_BOUNDARY_MISMATCH" in categories
    assert "ACTIVITYWATCH_MIDNIGHT_CROSSING" in categories
    assert "LOCATION_IMPOSSIBLE_JUMP" in categories
    assert "SOURCE_SYNC_STALE" in categories
    assert "CROSS_LEDGER_SPENDING_MISMATCH" in categories

    # Verify ACTUAL_ZERO vs UNCOLLECTED vs AMBIGUOUS_ZERO distinction
    obs_map = {(o["date"], o["metric"]): o["state"] for o in report["observations"]}
    assert obs_map[("2026-12-08", "spending_krw")] == ObservationState.ACTUAL_ZERO.value
    assert obs_map[("2026-12-09", "sleep_hours")] == ObservationState.UNCOLLECTED.value
    assert obs_map[("2026-12-09", "focus_minutes")] == ObservationState.ACTUAL_ZERO.value
    assert obs_map[("2026-12-09", "steps")] == ObservationState.MISSING.value  # 0 without confirmation

    # Verify LifeAnalytics & Unified Dashboard v2 & Control Snapshot v2.0 integrations
    la_brief = report["integrations"]["life_analytics_briefing"]
    assert la_brief["read_only"] is True
    assert "품질 점수" in la_brief["markdown"]

    card = report["integrations"]["unified_dashboard_v2_card"]
    assert card["schema_version"] == "unified_dashboard.quality_card.v1"
    assert card["badge"] in ("ok", "fail", "unknown", "stale")

    patch = report["integrations"]["control_snapshot_v2_patch"]
    assert patch["hero_card"]["b"] in ("ok", "fail", "unknown", "stale")
    assert patch["hero_card"]["at"].endswith("+09:00")
    assert patch["service_entry"]["src"][1].startswith("https://")


def test_cli_outputs_dashboard_card_and_markdown(tmp_path: Path):
    out_card = tmp_path / "card.json"
    rc = cli_main([str(FIXTURE), "--format", "dashboard-card", "--output", str(out_card)])
    assert rc == 0
    data = json.loads(out_card.read_text(encoding="utf-8"))
    assert data["card_id"] == "life_data_quality_status"
