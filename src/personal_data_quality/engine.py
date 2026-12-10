"""Main orchestrator for Personal Data Quality & Reconciliation Engine."""
from __future__ import annotations

from collections import Counter
from typing import Any

from .adapters import (
    LifeAnalyticsReadOnlyAdapter,
    PersonalApiHubReadOnlyAdapter,
    UnifiedDashboardV2Adapter,
)
from .freshness import evaluate_source_freshness
from .life_boundary_checks import (
    check_activitywatch_boundaries,
    check_location_boundaries,
    check_sleep_boundaries,
    classify_observation,
)
from .models import FreshnessState, IssueCandidate, ObservationState, Severity
from .reconciliation import reconcile_ledgers
from .spending_checks import check_spending_quality
from .timezone_kst import check_timestamp_normalization, normalize_to_kst

CORE_METRICS = ("sleep_hours", "steps", "activity_minutes", "spending_krw", "focus_minutes")


class PersonalDataQualityEngine:
    """Read-only quality inspection and cross-ledger reconciliation engine."""

    SCHEMA_VERSION = "1.0.0"

    def run(self, bundle: dict[str, Any], *, as_of_kst: str | None = None) -> dict[str, Any]:
        raw_as_of = as_of_kst or bundle.get("as_of_kst") or "2026-12-10T02:16:17+09:00"
        as_of_norm = normalize_to_kst(raw_as_of)
        if as_of_norm.parse_error or not as_of_norm.kst_iso:
            raise ValueError(f"유효하지 않은 기준 시각: {raw_as_of!r}")
        ref_kst = as_of_norm.kst_iso

        all_issues: list[IssueCandidate] = []

        # 1. Source freshness (including optional Personal API Hub status)
        source_statuses = list(bundle.get("source_statuses") or [])
        if isinstance(bundle.get("api_hub_status"), dict):
            source_statuses.extend(PersonalApiHubReadOnlyAdapter.from_hub_status(bundle["api_hub_status"]))
        freshness_list, fresh_issues = evaluate_source_freshness(source_statuses, as_of_kst=ref_kst)
        all_issues.extend(fresh_issues)

        freshness_by_id = {f.source_id: f for f in freshness_list}

        # 2. Timestamp normalization checks on raw records (preserving raw_timestamp & raw_timezone)
        transactions = list(bundle.get("transactions") or [])
        _, tx_tz_issues = check_timestamp_normalization(
            transactions,
            source_name="spending_ledger",
            id_field="tx_id",
            ts_field="timestamp",
            tz_field="timezone",
            date_field="reported_date",
        )
        all_issues.extend(tx_tz_issues)

        # 3. Spending duplicate, cancel/refund, installment, 0-KRW, and card-bill double-counting checks
        spend_res = check_spending_quality(transactions)
        all_issues.extend(spend_res["issues"])

        # 4. Sleep, ActivityWatch, and OwnTracks location date-boundary checks
        raw_sleep, sleep_issues = check_sleep_boundaries(list(bundle.get("sleep_sessions") or []))
        all_issues.extend(sleep_issues)

        raw_aw, aw_issues = check_activitywatch_boundaries(list(bundle.get("activitywatch_events") or []))
        all_issues.extend(aw_issues)

        raw_dist, loc_issues = check_location_boundaries(list(bundle.get("location_pings") or []))
        all_issues.extend(loc_issues)

        # 5. Semantic state classification (ACTUAL_ZERO vs UNCOLLECTED vs MISSING vs ERROR vs COLLECTION_FAILED)
        life_daily = LifeAnalyticsReadOnlyAdapter.extract_daily_records(bundle.get("life_analytics") or {})
        observations = []
        source_metric_map = {
            "sleep_hours": "health_sleep",
            "steps": "health_steps",
            "activity_minutes": "activitywatch",
            "spending_krw": "card_ledger",
            "focus_minutes": "deepwork_log",
        }

        for row in life_daily:
            d = str(row.get("date") or "")
            if not d:
                continue
            confirmed_zeros = set(row.get("confirmed_zero_metrics") or [])
            uncollected_metrics = set(row.get("uncollected_metrics") or [])
            failed_metrics = set(row.get("failed_metrics") or [])
            for metric in CORE_METRICS:
                src_id = source_metric_map[metric]
                src_fresh = freshness_by_id.get(src_id)
                src_synced = metric not in uncollected_metrics
                src_stale = bool(src_fresh and src_fresh.state == FreshnessState.STALE)
                collect_failed = (metric in failed_metrics) or bool(
                    src_fresh and src_fresh.state == FreshnessState.COLLECTION_FAILED
                )
                if src_fresh and src_fresh.state.value in ("NEVER_SYNCED", "AUTH_OR_CONFIG_PENDING"):
                    if row.get(metric) is None:
                        src_synced = False
                obs, obs_issue = classify_observation(
                    d,
                    metric,
                    row.get(metric),
                    source=src_id,
                    source_synced=src_synced,
                    source_stale=src_stale,
                    collection_failed=collect_failed,
                    explicit_zero_confirmed=(metric in confirmed_zeros),
                )
                observations.append(obs)
                if obs_issue is not None:
                    all_issues.append(obs_issue)

        # 6. Cross-ledger reconciliation
        recon_issues = reconcile_ledgers(
            life_daily=life_daily,
            raw_daily_spending=spend_res["daily_net_spending_krw"],
            raw_daily_sleep=raw_sleep,
            raw_daily_aw_minutes=raw_aw,
            raw_daily_distance_km=raw_dist,
        )
        all_issues.extend(recon_issues)

        # Deduplicate issues by issue_id preserving order
        deduped: list[IssueCandidate] = []
        seen_ids: set[str] = set()
        for iss in all_issues:
            if iss.issue_id not in seen_ids:
                seen_ids.add(iss.issue_id)
                deduped.append(iss)

        sev_order = {Severity.HIGH.value: 0, Severity.MID.value: 1, Severity.LOW.value: 2}
        deduped.sort(key=lambda x: (sev_order.get(x.severity.value, 9), x.affected_date or "", x.issue_id))

        sev_counts = Counter(x.severity.value for x in deduped)
        obs_counts = Counter(o.state.value for o in observations)

        # 7. Transparent quality score calculation & false-OK prevention
        issue_penalty = sev_counts["high"] * 12 + sev_counts["mid"] * 5 + sev_counts["low"] * 2
        total_obs = len(observations)
        valid_obs = (
            obs_counts.get(ObservationState.VALID.value, 0)
            + obs_counts.get(ObservationState.ACTUAL_ZERO.value, 0)
            + obs_counts.get(ObservationState.PARTIAL_WEAR.value, 0)
        )
        gap_obs = (
            obs_counts.get(ObservationState.MISSING.value, 0)
            + obs_counts.get(ObservationState.UNCOLLECTED.value, 0)
            + obs_counts.get(ObservationState.COLLECTION_FAILED.value, 0)
            + obs_counts.get(ObservationState.ERROR.value, 0)
        )
        coverage_ratio = round(valid_obs / total_obs, 4) if total_obs > 0 else 0.0
        completeness_penalty = round((1.0 - coverage_ratio) * 35) if total_obs > 0 and gap_obs > 0 else 0

        raw_score = max(0, min(100, 100 - issue_penalty - completeness_penalty))
        caps_applied: list[str] = []

        fresh_sources = [f for f in freshness_list if f.state == FreshnessState.FRESH]
        has_stale = any(f.state.value in ("STALE", "NEVER_SYNCED") for f in freshness_list)
        has_failed_source = any(
            f.state in (FreshnessState.COLLECTION_FAILED, FreshnessState.FUTURE_TIMESTAMP_ANOMALY)
            for f in freshness_list
        )
        all_sources_inactive = bool(freshness_list) and all(
            f.state in (FreshnessState.AUTH_OR_CONFIG_PENDING, FreshnessState.NEVER_SYNCED, FreshnessState.COLLECTION_FAILED)
            for f in freshness_list
        )
        total_verifiable_items = (
            total_obs
            + len(transactions)
            + len(bundle.get("sleep_sessions") or [])
            + len(bundle.get("activitywatch_events") or [])
            + len(bundle.get("location_pings") or [])
            + len(fresh_sources)
        )

        quality_score = raw_score
        if total_verifiable_items == 0:
            quality_score = 0
            caps_applied.append("empty_bundle_no_verifiable_data:score=0")
        elif total_obs > 0 and valid_obs == 0:
            quality_score = min(quality_score, 40)
            caps_applied.append("zero_valid_observations:cap<=40")
        elif all_sources_inactive:
            quality_score = min(quality_score, 50)
            caps_applied.append("all_sources_inactive:cap<=50")

        if sev_counts["high"] > 0 or has_failed_source or obs_counts.get(ObservationState.COLLECTION_FAILED.value, 0) > 0:
            overall_badge = "fail"
            badge_reason = "HIGH 심각도 이슈 또는 수집 실패/미래 시각 이상이 존재합니다."
        elif total_verifiable_items == 0:
            overall_badge = "unknown"
            badge_reason = "검증 가능한 관측·거래·신선 출처 데이터가 없어 정상(ok)으로 판정할 수 없습니다."
        elif (total_obs > 0 and valid_obs == 0) or all_sources_inactive:
            overall_badge = "unknown"
            badge_reason = "유효 관측치가 없거나 모든 출처가 비활성/미수집 상태여서 정상(ok)으로 판정할 수 없습니다."
        elif has_stale or sev_counts["mid"] > 0 or gap_obs > 0:
            overall_badge = "stale"
            badge_reason = "미갱신(STALE)·MID 이슈 또는 누락/미수집 관측치가 존재합니다."
        else:
            overall_badge = "ok"
            badge_reason = "검증 대상 데이터가 존재하며 심각한 정합성/수집 결함이 발견되지 않았습니다."

        score_breakdown = {
            "base_score": 100,
            "issue_penalty": issue_penalty,
            "issue_penalty_formula": f"high({sev_counts['high']})*12 + mid({sev_counts['mid']})*5 + low({sev_counts['low']})*2",
            "completeness_penalty": completeness_penalty,
            "total_observations": total_obs,
            "valid_observations": valid_obs,
            "gap_observations": gap_obs,
            "coverage_ratio": coverage_ratio,
            "caps_applied": caps_applied,
            "final_score": quality_score,
            "badge_reason": badge_reason,
        }

        report: dict[str, Any] = {
            "schema_version": self.SCHEMA_VERSION,
            "read_only": True,
            "auto_mutate_ledger": False,
            "synthetic": bool(bundle.get("synthetic", False)),
            "as_of_kst": ref_kst,
            "summary": {
                "quality_score": quality_score,
                "overall_badge": overall_badge,
                "quality_score_breakdown": score_breakdown,
                "total_issues": len(deduped),
                "severity_counts": {
                    "high": sev_counts["high"],
                    "mid": sev_counts["mid"],
                    "low": sev_counts["low"],
                },
                "observation_state_counts": dict(obs_counts),
                "spending_summary": spend_res["summary"],
            },
            "source_freshness": [f.to_dict() for f in freshness_list],
            "observations": [o.to_dict() for o in observations],
            "issues": [i.to_dict() for i in deduped],
            "reconciled_daily_aggregates": {
                "net_spending_krw": spend_res["daily_net_spending_krw"],
                "sleep_hours_by_wake_date": raw_sleep,
                "activity_minutes_kst_split": raw_aw,
                "location_distance_km": raw_dist,
            },
        }

        report["integrations"] = {
            "life_analytics_briefing": LifeAnalyticsReadOnlyAdapter.build_briefing_quality_block(report),
            "unified_dashboard_v2_card": UnifiedDashboardV2Adapter.to_quality_status_card(report),
            "control_snapshot_v2_patch": UnifiedDashboardV2Adapter.to_control_snapshot_patch(report),
        }
        return report
