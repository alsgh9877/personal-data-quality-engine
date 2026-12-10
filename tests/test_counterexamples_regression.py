"""Independent counterexample regression tests for Personal Data Quality Engine."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from personal_data_quality import FreshnessState, ObservationState, PersonalDataQualityEngine
from personal_data_quality.__main__ import main as cli_main
from personal_data_quality.spending_checks import check_spending_quality


def test_legitimate_repeat_payments_not_falsely_flagged_as_duplicate():
    # Distinct approval_no within 5 minutes at same merchant & amount -> NOT duplicate
    txs = [
        {
            "tx_id": "R-1",
            "source": "card",
            "tx_type": "approval",
            "status": "approved",
            "amount_krw": 4500,
            "merchant": "스타벅스 강남점",
            "approval_no": "APP-101",
            "timestamp": "2026-12-09T09:00:00+09:00",
        },
        {
            "tx_id": "R-2",
            "source": "card",
            "tx_type": "approval",
            "status": "approved",
            "amount_krw": 4500,
            "merchant": "스타벅스 강남점",
            "approval_no": "APP-102",
            "timestamp": "2026-12-09T09:05:00+09:00",
        },
        # Same channel without approval_no, 4 minutes apart -> advisory REPEAT_PAYMENT_REVIEW only, NOT dropped
        {
            "tx_id": "R-3",
            "source": "cash",
            "tx_type": "cash_spend",
            "status": "approved",
            "amount_krw": 1500,
            "merchant": "편의점",
            "timestamp": "2026-12-09T10:00:00+09:00",
        },
        {
            "tx_id": "R-4",
            "source": "cash",
            "tx_type": "cash_spend",
            "status": "approved",
            "amount_krw": 1500,
            "merchant": "편의점",
            "timestamp": "2026-12-09T10:04:00+09:00",
        },
    ]
    res = check_spending_quality(txs)
    cats = [i.category for i in res["issues"]]
    assert "DUPLICATE_TRANSACTION" not in cats
    assert "REPEAT_PAYMENT_REVIEW" in cats
    assert res["summary"]["duplicate_candidate_count"] == 0
    # All 4 legitimate payments preserved: 4500*2 + 1500*2 = 12000
    assert res["daily_net_spending_krw"]["2026-12-09"] == 12000.0


def test_installment_partial_refund_negative_cancel_and_card_ledger_bill_double_count():
    txs = [
        # Full 3-month installment approval
        {
            "tx_id": "I-1",
            "source": "card_ledger",
            "tx_type": "approval",
            "status": "approved",
            "amount_krw": 300000,
            "merchant": "애플스토어",
            "installment_months": 3,
            "approval_no": "INST-1",
            "timestamp": "2026-12-01T12:00:00+09:00",
        },
        # Monthly installment bill for same purchase -> double count
        {
            "tx_id": "I-2",
            "source": "card_ledger",
            "tx_type": "installment_bill",
            "status": "approved",
            "amount_krw": 100000,
            "merchant": "애플스토어",
            "installment_months": 3,
            "installment_seq": 1,
            "linked_tx_id": "I-1",
            "timestamp": "2026-12-05T12:00:00+09:00",
        },
        # Approval + unlinked partial refund (fallback match)
        {
            "tx_id": "P-1",
            "source": "card_ledger",
            "tx_type": "approval",
            "status": "approved",
            "amount_krw": 50000,
            "merchant": "온라인몰",
            "timestamp": "2026-12-06T10:00:00+09:00",
        },
        {
            "tx_id": "P-2",
            "source": "card_ledger",
            "tx_type": "approval",  # negative approval = implicit cancel/refund
            "status": "settled",
            "amount_krw": -15000,
            "merchant": "온라인몰",
            "timestamp": "2026-12-06T12:00:00+09:00",
        },
        # Card bill payment against card_ledger purchases -> double count
        {
            "tx_id": "B-1",
            "source": "bank_transfer",
            "tx_type": "transfer",
            "status": "settled",
            "amount_krw": 335000,
            "merchant": "삼성카드 대금 자동이체",
            "timestamp": "2026-12-10T10:00:00+09:00",
        },
        # Foreign currency without KRW conversion -> FOREIGN_CURRENCY_UNCONVERTED (not 0 KRW)
        {
            "tx_id": "FX-1",
            "source": "card_ledger",
            "tx_type": "approval",
            "status": "approved",
            "currency": "USD",
            "amount": 12.50,
            "amount_krw": None,
            "merchant": "Overseas SaaS",
            "timestamp": "2026-12-07T08:00:00+09:00",
        },
    ]
    res = check_spending_quality(txs)
    cats = {i.category for i in res["issues"]}
    assert "INSTALLMENT_DOUBLE_COUNT" in cats
    assert "PARTIAL_REFUND_DETECTED" in cats
    assert "CARD_BILL_DOUBLE_COUNT" in cats
    assert "FOREIGN_CURRENCY_UNCONVERTED" in cats
    assert "ZERO_OR_DECLINED_TX" not in cats
    # Net spending: 2026-12-01=300000 (installment bill excluded), 2026-12-06=35000 (50000-15000)
    assert res["daily_net_spending_krw"]["2026-12-01"] == 300000.0
    assert "2026-12-05" not in res["daily_net_spending_krw"]
    assert res["daily_net_spending_krw"]["2026-12-06"] == 35000.0


def test_zero_empty_null_uncollected_and_collection_failed_distinction():
    bundle = {
        "as_of_kst": "2026-12-10T02:00:00+09:00",
        "source_statuses": [
            {"source_id": "card_ledger", "source_name": "카드", "last_synced_at": "2026-12-05T00:00:00+09:00"},  # STALE
            {"source_id": "health_sleep", "source_name": "수면", "connection": "ERROR", "last_error": "HTTP 503"},  # COLLECTION_FAILED
            {"source_id": "health_steps", "source_name": "걸음", "last_synced_at": "2026-12-10T01:00:00+09:00"},  # FRESH
            {"source_id": "activitywatch", "source_name": "AW", "last_synced_at": "2026-12-10T01:00:00+09:00"},  # FRESH
        ],
        "life_analytics": {
            "daily": [
                {
                    "date": "2026-12-09",
                    "sleep_hours": None,        # COLLECTION_FAILED (from source)
                    "steps": "   ",             # MISSING (whitespace empty string, not ERROR)
                    "activity_minutes": None,   # MISSING (NULL)
                    "spending_krw": 0,          # STALE source -> AMBIGUOUS_ZERO (MISSING), not auto ACTUAL_ZERO
                    "focus_minutes": 0,         # confirmed -> ACTUAL_ZERO
                    "confirmed_zero_metrics": ["focus_minutes"],
                }
            ]
        },
    }
    report = PersonalDataQualityEngine().run(bundle)
    obs = {o["metric"]: o for o in report["observations"]}
    assert obs["sleep_hours"]["state"] == ObservationState.COLLECTION_FAILED.value
    assert obs["steps"]["state"] == ObservationState.MISSING.value
    assert "빈 문자열" in obs["steps"]["reason"]
    assert obs["activity_minutes"]["state"] == ObservationState.MISSING.value
    assert "NULL" in obs["activity_minutes"]["reason"]
    assert obs["spending_krw"]["state"] == ObservationState.MISSING.value
    assert obs["focus_minutes"]["state"] == ObservationState.ACTUAL_ZERO.value

    fresh_map = {f["source_id"]: f["state"] for f in report["source_freshness"]}
    assert fresh_map["health_sleep"] == FreshnessState.COLLECTION_FAILED.value


def test_quality_score_breakdown_and_no_false_ok_verdict():
    engine = PersonalDataQualityEngine()

    # 1. Empty bundle must NEVER be 100 / ok
    empty_rep = engine.run({})
    assert empty_rep["summary"]["quality_score"] == 0
    assert empty_rep["summary"]["overall_badge"] == "unknown"
    assert "empty_bundle_no_verifiable_data:score=0" in empty_rep["summary"]["quality_score_breakdown"]["caps_applied"]

    # 2. All-missing observations must NEVER be 100 / ok
    missing_rep = engine.run({
        "life_analytics": {
            "daily": [
                {"date": "2026-12-09", "sleep_hours": None, "steps": None, "activity_minutes": None, "spending_krw": None, "focus_minutes": None}
            ]
        }
    })
    assert missing_rep["summary"]["quality_score"] <= 40
    assert missing_rep["summary"]["overall_badge"] == "unknown"
    assert missing_rep["summary"]["quality_score_breakdown"]["coverage_ratio"] == 0.0

    # 3. Corrupted sync timestamp must emit HIGH issue and fail badge
    bad_ts_rep = engine.run({
        "source_statuses": [{"source_id": "card_ledger", "source_name": "카드", "last_synced_at": "NOT-A-DATE"}]
    })
    assert bad_ts_rep["summary"]["overall_badge"] == "fail"
    assert bad_ts_rep["summary"]["quality_score"] < 100
    assert any(i["category"] == "SYNC_TIMESTAMP_PARSE_ERROR" for i in bad_ts_rep["issues"])


def test_cli_blocks_overwriting_input_file(tmp_path: Path):
    inp = tmp_path / "bundle.json"
    inp.write_text(json.dumps({"synthetic": True, "transactions": []}), encoding="utf-8")
    before_hash = hashlib.sha256(inp.read_bytes()).hexdigest()

    rc = cli_main([str(inp), "--format", "json", "--output", str(inp)])
    assert rc == 2
    assert hashlib.sha256(inp.read_bytes()).hexdigest() == before_hash
