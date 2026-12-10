"""Per-source freshness and sync lag detection (KST +09:00)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import FreshnessState, IssueCandidate, RawEvidence, Severity, SourceFreshness
from .timezone_kst import KST, normalize_to_kst

DEFAULT_SOURCE_SLAS: dict[str, tuple[float, float]] = {
    "card_ledger": (24.0, 48.0),
    "bank_transfer": (24.0, 48.0),
    "cash_ledger": (48.0, 96.0),
    "health_sleep": (24.0, 48.0),
    "health_steps": (24.0, 48.0),
    "activitywatch": (12.0, 36.0),
    "location_owntracks": (12.0, 36.0),
    "life_analytics_daily": (26.0, 52.0),
}


def evaluate_source_freshness(
    source_statuses: list[dict[str, Any]],
    *,
    as_of_kst: str,
) -> tuple[list[SourceFreshness], list[IssueCandidate]]:
    """Evaluate per-source sync lag against as_of_kst."""
    as_of_norm = normalize_to_kst(as_of_kst)
    if as_of_norm.parse_error or not as_of_norm.kst_iso:
        raise ValueError(f"유효하지 않은 기준 시각(as_of_kst): {as_of_kst!r}")
    as_of_dt = datetime.fromisoformat(as_of_norm.kst_iso)

    results: list[SourceFreshness] = []
    issues: list[IssueCandidate] = []

    for src in source_statuses:
        sid = str(src.get("source_id") or "unknown")
        sname = str(src.get("source_name") or sid)
        default_fresh, default_stale = DEFAULT_SOURCE_SLAS.get(sid, (24.0, 48.0))
        fresh_h = float(src.get("fresh_threshold_hours") or default_fresh)
        stale_h = float(src.get("stale_threshold_hours") or default_stale)
        raw_last = src.get("last_synced_at")
        hub_conn = str(src.get("connection") or "").upper()
        last_error = src.get("last_error") or src.get("error")

        if hub_conn in ("ERROR", "FAILED", "AUTH_ERROR", "TIMEOUT") or bool(src.get("collection_failed")):
            sf = SourceFreshness(
                source_id=sid,
                source_name=sname,
                state=FreshnessState.COLLECTION_FAILED,
                last_synced_kst=None,
                raw_last_synced=raw_last,
                lag_hours=None,
                fresh_threshold_hours=fresh_h,
                stale_threshold_hours=stale_h,
                note=f"수집 실패({hub_conn or 'FAILED'}): {last_error or '원인 미상'}",
            )
            results.append(sf)
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-failed-{sid}",
                    category="SOURCE_COLLECTION_FAILED",
                    severity=Severity.HIGH,
                    title=f"[{sname}] 데이터 수집 실패 ({hub_conn or 'FAILED'})",
                    description=(
                        f"{sname}({sid}) 수집이 실패했습니다({last_error or '상세 오류 없음'}). "
                        "해당 출처의 미수집/0 값을 정상 또는 실제 0으로 간주하면 안 됩니다."
                    ),
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.98,
                    recommended_action="수집기 오류 로그·권한·네트워크 상태를 확인하고 재수집하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source=sid,
                            record_id="sync_status",
                            raw_timestamp=raw_last,
                            summary=f"connection={hub_conn}, error={last_error!r}",
                        )
                    ],
                )
            )
            continue

        if hub_conn in ("NO_KEY", "OFF"):
            sf = SourceFreshness(
                source_id=sid,
                source_name=sname,
                state=FreshnessState.AUTH_OR_CONFIG_PENDING,
                last_synced_kst=None,
                raw_last_synced=raw_last,
                lag_hours=None,
                fresh_threshold_hours=fresh_h,
                stale_threshold_hours=stale_h,
                note=f"연결 상태={hub_conn} (인증/설정 보류 또는 비활성)",
            )
            results.append(sf)
            continue

        if not raw_last:
            sf = SourceFreshness(
                source_id=sid,
                source_name=sname,
                state=FreshnessState.NEVER_SYNCED,
                last_synced_kst=None,
                raw_last_synced=None,
                lag_hours=None,
                fresh_threshold_hours=fresh_h,
                stale_threshold_hours=stale_h,
                note="수집 이력 없음",
            )
            results.append(sf)
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-never-{sid}",
                    category="SOURCE_NEVER_SYNCED",
                    severity=Severity.MID,
                    title=f"[{sname}] 수집 이력 없음",
                    description=f"{sname}({sid})의 마지막 동기화 시각이 비어 있습니다.",
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.95,
                    recommended_action="수집기 활성화 여부 및 마지막 내보내기 경로를 확인하세요.",
                    raw_evidence=[RawEvidence(source=sid, record_id="sync_status", summary="last_synced_at=None")],
                )
            )
            continue

        norm = normalize_to_kst(raw_last, src.get("timezone"))
        if norm.parse_error or not norm.kst_iso:
            sf = SourceFreshness(
                source_id=sid,
                source_name=sname,
                state=FreshnessState.STALE,
                last_synced_kst=None,
                raw_last_synced=raw_last,
                lag_hours=None,
                fresh_threshold_hours=fresh_h,
                stale_threshold_hours=stale_h,
                note="동기화 시각 파싱 실패",
            )
            results.append(sf)
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-parse-err-{sid}",
                    category="SYNC_TIMESTAMP_PARSE_ERROR",
                    severity=Severity.HIGH,
                    title=f"[{sname}] 동기화 시각 파싱 실패 ({raw_last!r})",
                    description=f"{sname}({sid})의 마지막 동기화 시각({raw_last!r})을 KST로 해석할 수 없습니다.",
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.98,
                    recommended_action="수집 상태 메타데이터의 ISO-8601 시각 형식을 점검하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source=sid,
                            record_id="sync_status",
                            raw_timestamp=raw_last,
                            summary=norm.error_reason or "동기화 시각 파싱 실패",
                        )
                    ],
                )
            )
            continue

        sync_dt = datetime.fromisoformat(norm.kst_iso)
        lag_hours = round((as_of_dt - sync_dt).total_seconds() / 3600.0, 2)

        if lag_hours < -0.1:
            state = FreshnessState.FUTURE_TIMESTAMP_ANOMALY
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-future-{sid}",
                    category="FUTURE_SYNC_TIMESTAMP",
                    severity=Severity.HIGH,
                    title=f"[{sname}] 미래 동기화 시각 이상 ({norm.kst_iso})",
                    description=f"{sname}의 동기화 시각({norm.kst_iso})이 기준 시각({as_of_norm.kst_iso})보다 미래입니다.",
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.98,
                    recommended_action="기기 시스템 시계 또는 UTC/KST 시간대 오프셋 오류를 점검하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source=sid,
                            record_id="sync_status",
                            raw_timestamp=raw_last,
                            raw_timezone=norm.raw_timezone,
                            kst_iso=norm.kst_iso,
                            summary=f"lag_hours={lag_hours}",
                        )
                    ],
                )
            )
        elif lag_hours <= fresh_h:
            state = FreshnessState.FRESH
        elif lag_hours <= stale_h:
            state = FreshnessState.DELAYED
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-delayed-{sid}",
                    category="SOURCE_SYNC_DELAYED",
                    severity=Severity.LOW,
                    title=f"[{sname}] 갱신 지연 ({lag_hours:.1f}시간 경과)",
                    description=(
                        f"{sname}의 마지막 동기화({norm.kst_iso}) 이후 {lag_hours:.1f}시간이 경과해 "
                        f"권장 주기({fresh_h}h)를 초과했습니다."
                    ),
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.95,
                    recommended_action="다음 예약 수집이 정상 실행되는지 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source=sid,
                            record_id="sync_status",
                            raw_timestamp=raw_last,
                            kst_iso=norm.kst_iso,
                            summary=f"lag={lag_hours}h > fresh={fresh_h}h",
                        )
                    ],
                )
            )
        else:
            state = FreshnessState.STALE
            issues.append(
                IssueCandidate(
                    issue_id=f"fresh-stale-{sid}",
                    category="SOURCE_SYNC_STALE",
                    severity=Severity.HIGH,
                    title=f"[{sname}] 장기 미갱신(STALE: {lag_hours:.1f}시간 경과)",
                    description=(
                        f"{sname}의 마지막 동기화({norm.kst_iso}) 이후 {lag_hours:.1f}시간이 지나 "
                        f"임계치({stale_h}h)를 초과했습니다. 당일 지표가 누락되었을 수 있습니다."
                    ),
                    affected_date=as_of_dt.date().isoformat(),
                    sources=[sid],
                    confidence=0.97,
                    recommended_action="수집기 중단 또는 내보내기 실패 여부를 확인하세요(누락을 0으로 간주 금지).",
                    raw_evidence=[
                        RawEvidence(
                            source=sid,
                            record_id="sync_status",
                            raw_timestamp=raw_last,
                            kst_iso=norm.kst_iso,
                            summary=f"lag={lag_hours}h > stale={stale_h}h",
                        )
                    ],
                )
            )

        results.append(
            SourceFreshness(
                source_id=sid,
                source_name=sname,
                state=state,
                last_synced_kst=norm.kst_iso,
                raw_last_synced=raw_last,
                lag_hours=lag_hours,
                fresh_threshold_hours=fresh_h,
                stale_threshold_hours=stale_h,
                note=f"지연 {lag_hours:.1f}h" if lag_hours >= 0 else f"미래 시각 {lag_hours:.1f}h",
            )
        )

    return results, issues
