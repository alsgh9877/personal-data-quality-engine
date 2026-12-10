"""Read-only input adapters and output formats.

- Input: hub status (compatible with personal-api-hub `status()`), daily-summary payloads.
- Output: daily briefing block, dashboard quality card, control-snapshot patch.
All are optional formats around the generic engine; none performs I/O or network calls."""
from __future__ import annotations

from typing import Any

from .models import FreshnessState, Severity


class PersonalApiHubReadOnlyAdapter:
    """Converts a hub status payload (e.g. personal-api-hub `status()` / cache freshness) into engine source_statuses."""

    @staticmethod
    def from_hub_status(hub_status: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for tool in hub_status.get("tools") or []:
            out.append({
                "source_id": str(tool.get("tool_id") or "unknown"),
                "source_name": str(tool.get("source_name") or tool.get("name") or tool.get("tool_id")),
                "last_synced_at": tool.get("last_success_at"),
                "connection": tool.get("connection") or "NEVER",
            })
        return out

    @staticmethod
    def from_cache_freshness(source_id: str, source_name: str, freshness: dict[str, Any]) -> dict[str, Any]:
        state = str(freshness.get("state") or "EMPTY_CACHE")
        conn = "OK" if state in ("FRESH", "STALE") else "NEVER"
        return {
            "source_id": source_id,
            "source_name": source_name,
            "last_synced_at": freshness.get("source_last_full_success") or freshness.get("synced_at"),
            "connection": conn,
            "fresh_threshold_hours": freshness.get("stale_after_hours") or 26.0,
        }


class LifeAnalyticsReadOnlyAdapter:
    """Read-only handling of daily-summary payloads (`daily` or `timeline` arrays) and the daily briefing block."""

    @staticmethod
    def extract_daily_records(life_analytics_payload: dict[str, Any]) -> list[dict[str, Any]]:
        if isinstance(life_analytics_payload.get("daily"), list):
            return list(life_analytics_payload["daily"])
        if isinstance(life_analytics_payload.get("timeline"), list):
            return list(life_analytics_payload["timeline"])
        return []

    @staticmethod
    def build_briefing_quality_block(report: dict[str, Any]) -> dict[str, Any]:
        summary = report["summary"]
        counts = summary["severity_counts"]
        obs_counts = summary["observation_state_counts"]
        lines = [
            f"[데이터 품질 점검 · {report['as_of_kst']}]",
            (
                f"- 품질 점수: {summary['quality_score']}/100 ({summary['overall_badge'].upper()}) · "
                f"검토 후보 {summary['total_issues']}건 "
                f"(high {counts['high']} / mid {counts['mid']} / low {counts['low']})"
            ),
            (
                f"- 관측 상태: 정상 {obs_counts.get('VALID', 0)} · 실제0 {obs_counts.get('ACTUAL_ZERO', 0)} · "
                f"미수집 {obs_counts.get('UNCOLLECTED', 0)} · 누락 {obs_counts.get('MISSING', 0)} · "
                f"오류 {obs_counts.get('ERROR', 0)}"
            ),
        ]
        top_issues = report.get("issues", [])[:3]
        for iss in top_issues:
            lines.append(f"- [{iss['severity'].upper()}] {iss['title']} (원문 근거 {len(iss['raw_evidence'])}건)")
        if not top_issues:
            lines.append("- 특이 정합성 오류 후보 없음")
        lines.append("- 원칙: 원장은 자동 수정하지 않으며, 모든 후보는 원문 근거 확인 후 수동 반영합니다.")
        return {
            "schema_version": "life_analytics_quality_briefing.v1",
            "read_only": True,
            "lines": lines,
            "markdown": "\n".join(lines),
        }


class UnifiedDashboardV2Adapter:
    """Generates read-only quality status card & Control Snapshot v2.0 compatible fragments."""

    @staticmethod
    def to_quality_status_card(report: dict[str, Any]) -> dict[str, Any]:
        summary = report["summary"]
        freshness_items = report.get("source_freshness", [])
        stale_sources = [f["source_id"] for f in freshness_items if f["state"] in ("STALE", "NEVER_SYNCED")]
        delayed_sources = [f["source_id"] for f in freshness_items if f["state"] == "DELAYED"]

        return {
            "schema_version": "unified_dashboard.quality_card.v1",
            "card_id": "life_data_quality_status",
            "page": "PERSONAL LIFE",
            "title": "생활 데이터 품질 · 정합성",
            "read_only": True,
            "auto_mutate_ledger": False,
            "generated_at_kst": report["as_of_kst"],
            "badge": summary["overall_badge"],
            "quality_score": summary["quality_score"],
            "headline": f"품질 {summary['quality_score']}점 · 후보 {summary['total_issues']}건",
            "subline": (
                f"high {summary['severity_counts']['high']} · "
                f"지연/STALE {len(delayed_sources) + len(stale_sources)}개 출처"
            ),
            "severity_counts": summary["severity_counts"],
            "observation_states": summary["observation_state_counts"],
            "source_freshness": [
                {
                    "source_id": f["source_id"],
                    "source_name": f["source_name"],
                    "state": f["state"],
                    "badge": (
                        "ok" if f["state"] == FreshnessState.FRESH.value
                        else ("stale" if f["state"] in ("DELAYED", "STALE") else "unknown")
                    ),
                    "last_synced_kst": f["last_synced_kst"],
                    "lag_hours": f["lag_hours"],
                }
                for f in freshness_items
            ],
            "top_candidates": [
                {
                    "issue_id": iss["issue_id"],
                    "category": iss["category"],
                    "severity": iss["severity"],
                    "title": iss["title"],
                    "affected_date": iss["affected_date"],
                    "recommended_action": iss["recommended_action"],
                    "raw_evidence": iss["raw_evidence"],
                }
                for iss in report.get("issues", [])[:10]
            ],
        }

    @staticmethod
    def to_control_snapshot_patch(
        report: dict[str, Any],
        *,
        source_url: str = "https://example.invalid/data-quality-engine",  # 호출 측이 자기 대시보드 주소로 지정
    ) -> dict[str, Any]:
        """Produces hero, services, and alerts entries matching control-dashboard-snapshot.v2.schema.json."""
        summary = report["summary"]
        badge = summary["overall_badge"]  # guaranteed in {"ok", "fail", "unknown", "stale"}
        as_of = report["as_of_kst"]
        counts = summary["severity_counts"]

        hero_card = {
            "icon": "🛡️",
            "n": "생활 데이터 품질",
            "b": badge,
            "big": f"{summary['quality_score']}점",
            "sub": f"검토 후보 {summary['total_issues']}건 (high {counts['high']})",
            "at": as_of,
            "tab": "alerts",
            "focus": "생활 데이터 품질",
        }

        service_entry = {
            "n": "Data Quality Engine",
            "k": "일일 요약·허브 상태 읽기 전용 정합성 점검",
            "b": badge,
            "t": as_of,
            "tl": f"점수 {summary['quality_score']} / 후보 {summary['total_issues']}건",
            "note": "자동 수정 금지 · 원문 근거 기반 후보 제시",
            "ai": ["daily-summary input", "hub-status input", "dashboard-card output"],
            "src": ["Data Quality Engine", source_url],
        }

        alert_entries = []
        for iss in report.get("issues", [])[:5]:
            sv = iss["severity"] if iss["severity"] in ("high", "mid", "low") else "mid"
            ev_summary = "; ".join(e.get("summary") or str(e.get("record_id")) for e in iss.get("raw_evidence", [])[:2])
            alert_entries.append({
                "sv": sv,
                "b": "fail" if sv == Severity.HIGH.value else ("stale" if "SYNC" in iss["category"] else "unknown"),
                "t": iss["title"],
                "d": iss["description"],
                "ev": ev_summary or iss["issue_id"],
                "src": ["Data Quality Engine", source_url],
            })

        return {
            "schema_target": "control-dashboard-snapshot.v2.schema.json",
            "hero_card": hero_card,
            "service_entry": service_entry,
            "alert_entries": alert_entries,
        }
