"""Date-boundary verification and semantic state classification for life data.

Covers:
- Sleep, steps, ActivityWatch, and OwnTracks location date boundaries (KST +09:00)
- Distinguishing ACTUAL_ZERO vs UNCOLLECTED vs MISSING vs ERROR vs PARTIAL_WEAR vs COLLECTION_FAILED
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
from typing import Any

from .models import (
    IssueCandidate,
    MetricObservation,
    ObservationState,
    RawEvidence,
    Severity,
)
from .timezone_kst import normalize_to_kst

LOW_WEAR_STEP_THRESHOLD = 500

METRIC_BOUNDS: dict[str, tuple[float, float]] = {
    "sleep_hours": (0.0, 24.0),
    "steps": (0.0, 150000.0),
    "activity_minutes": (0.0, 1440.0),
    "spending_krw": (0.0, 100_000_000.0),
    "focus_minutes": (0.0, 1440.0),
}


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def classify_observation(
    date_str: str,
    metric: str,
    raw_value: Any,
    *,
    source: str,
    source_synced: bool = True,
    source_stale: bool = False,
    collection_failed: bool = False,
    explicit_zero_confirmed: bool = False,
    raw_timestamp: Any = None,
    kst_iso: str | None = None,
) -> tuple[MetricObservation, IssueCandidate | None]:
    """Classify a single daily metric value into ACTUAL_ZERO / UNCOLLECTED / MISSING / ERROR / PARTIAL_WEAR / COLLECTION_FAILED / VALID."""
    if collection_failed:
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.COLLECTION_FAILED,
            value=None,
            source=source,
            reason="출처 수집 실패(COLLECTION_FAILED) — 0 또는 정상으로 간주 불가",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        issue = IssueCandidate(
            issue_id=f"obs-collect-fail-{date_str}-{metric}",
            category="OBSERVATION_COLLECTION_FAILED",
            severity=Severity.HIGH,
            title=f"[{date_str}] {metric} 수집 실패 상태",
            description=f"{source} 출처 수집 실패로 {metric} 관측값을 신뢰할 수 없습니다(raw={raw_value!r}).",
            affected_date=date_str,
            sources=[source],
            confidence=0.98,
            recommended_action="수집 실패 원인을 복구한 뒤 해당 일자 지표를 재수집하세요.",
            raw_evidence=[
                RawEvidence(
                    source=source,
                    record_id=f"{date_str}:{metric}",
                    raw_timestamp=raw_timestamp,
                    kst_iso=kst_iso,
                    summary=f"collection_failed=True, raw_value={raw_value!r}",
                )
            ],
        )
        return obs, issue

    if not source_synced:
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.UNCOLLECTED,
            value=None,
            source=source,
            reason="출처 미수집/동기화 미실행",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        return obs, None

    if raw_value is None:
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.MISSING,
            value=None,
            source=source,
            reason="수집은 실행되었으나 해당 지표 값이 NULL(None)으로 누락됨",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        return obs, None

    if isinstance(raw_value, str) and raw_value.strip() == "":
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.MISSING,
            value=None,
            source=source,
            reason="수집은 실행되었으나 해당 지표 값이 빈 문자열(empty)로 누락됨",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        return obs, None

    if not _is_finite_num(raw_value):
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.ERROR,
            value=None,
            source=source,
            reason=f"숫자가 아닌 오류 값: {raw_value!r}",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        issue = IssueCandidate(
            issue_id=f"obs-type-err-{date_str}-{metric}",
            category="INVALID_METRIC_VALUE",
            severity=Severity.HIGH,
            title=f"[{date_str}] {metric} 비정상 값 오류",
            description=f"{metric} 값({raw_value!r})이 유효한 숫자가 아닙니다.",
            affected_date=date_str,
            sources=[source],
            confidence=0.99,
            recommended_action="원본 내보내기 파일의 파싱 오류 여부를 확인하세요.",
            raw_evidence=[
                RawEvidence(
                    source=source,
                    record_id=f"{date_str}:{metric}",
                    raw_timestamp=raw_timestamp,
                    kst_iso=kst_iso,
                    summary=f"invalid value={raw_value!r}",
                )
            ],
        )
        return obs, issue

    val = float(raw_value)
    lo, hi = METRIC_BOUNDS.get(metric, (0.0, float("inf")))
    if val < lo or val > hi:
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.ERROR,
            value=val,
            source=source,
            reason=f"물리적/도메인 허용 범위({lo}~{hi}) 초과: {val}",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        issue = IssueCandidate(
            issue_id=f"obs-range-err-{date_str}-{metric}",
            category="IMPOSSIBLE_METRIC_VALUE",
            severity=Severity.HIGH,
            title=f"[{date_str}] {metric} 물리적 범위 이탈 오류 ({val})",
            description=f"{metric} 값({val})이 일일 허용 범위({lo}~{hi})를 벗어났습니다(날짜 경계 미분할 또는 센서 오류 가능).",
            affected_date=date_str,
            sources=[source],
            confidence=0.98,
            recommended_action="자정 경계 미분할 합산 또는 단위/센서 오류 여부를 원본에서 확인하세요.",
            raw_evidence=[
                RawEvidence(
                    source=source,
                    record_id=f"{date_str}:{metric}",
                    raw_timestamp=raw_timestamp,
                    kst_iso=kst_iso,
                    summary=f"value={val}, bounds=[{lo}, {hi}]",
                )
            ],
        )
        return obs, issue

    if val == 0.0:
        if explicit_zero_confirmed or (metric == "spending_krw" and not source_stale):
            obs = MetricObservation(
                date=date_str,
                metric=metric,
                state=ObservationState.ACTUAL_ZERO,
                value=0.0,
                source=source,
                reason="수집 정상 + 실제 0 확인(무지출/활동 0 확정)",
                raw_timestamp=raw_timestamp,
                kst_iso=kst_iso,
            )
            return obs, None
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.MISSING,
            value=0.0,
            source=source,
            reason="값이 0이나 실제 0 확정 메타데이터가 없거나 출처가 STALE 상태여서 미착용/미수집 0 의심",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        issue = IssueCandidate(
            issue_id=f"obs-ambiguous-zero-{date_str}-{metric}",
            category="AMBIGUOUS_ZERO_VALUE",
            severity=Severity.MID,
            title=f"[{date_str}] {metric}=0 실제 0 vs 누락 구분 필요",
            description=f"{metric} 값이 0으로 기록되었으나 실제 0인지 센서 미착용/수집 누락인지 확인 메타데이터가 없습니다.",
            affected_date=date_str,
            sources=[source],
            confidence=0.80,
            recommended_action="기기 착용/수집 하트비트 로그를 확인해 실제 0과 결측을 구분하세요.",
            raw_evidence=[
                RawEvidence(
                    source=source,
                    record_id=f"{date_str}:{metric}",
                    raw_timestamp=raw_timestamp,
                    kst_iso=kst_iso,
                    summary=f"{metric}=0, explicit_zero_confirmed={explicit_zero_confirmed}, source_stale={source_stale}",
                )
            ],
        )
        return obs, issue

    if metric == "steps" and 0 < val < LOW_WEAR_STEP_THRESHOLD:
        obs = MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.PARTIAL_WEAR,
            value=val,
            source=source,
            reason=f"500보 미만({int(val)}보) — 부분 착용/실내 체류 가능성",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        )
        return obs, None

    return (
        MetricObservation(
            date=date_str,
            metric=metric,
            state=ObservationState.VALID,
            value=val,
            source=source,
            reason="정상 관측",
            raw_timestamp=raw_timestamp,
            kst_iso=kst_iso,
        ),
        None,
    )


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def check_sleep_boundaries(sleep_sessions: list[dict[str, Any]]) -> tuple[dict[str, float], list[IssueCandidate]]:
    """Verify cross-midnight sleep sessions against KST wake-up date attribution."""
    issues: list[IssueCandidate] = []
    daily_hours: dict[str, float] = {}

    for idx, sess in enumerate(sleep_sessions):
        sid = str(sess.get("session_id") or f"sleep-{idx}")
        start_n = normalize_to_kst(sess.get("start_ts"), sess.get("timezone"))
        end_n = normalize_to_kst(sess.get("end_ts"), sess.get("timezone"))
        if start_n.parse_error or end_n.parse_error or not start_n.kst_iso or not end_n.kst_iso:
            issues.append(
                IssueCandidate(
                    issue_id=f"sleep-ts-err-{sid}",
                    category="SLEEP_TIMESTAMP_ERROR",
                    severity=Severity.HIGH,
                    title=f"수면 세션 시각 파싱 오류 ({sid})",
                    description="수면 시작/종료 시각을 KST로 해석할 수 없습니다.",
                    affected_date=sess.get("reported_date"),
                    sources=["health_sleep"],
                    confidence=0.98,
                    recommended_action="원본 수면 내보내기의 시작/종료 시각을 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="health_sleep",
                            record_id=sid,
                            raw_timestamp={"start": sess.get("start_ts"), "end": sess.get("end_ts")},
                            raw_timezone=sess.get("timezone"),
                            summary="수면 시각 파싱 실패",
                        )
                    ],
                )
            )
            continue

        s_dt = datetime.fromisoformat(start_n.kst_iso)
        e_dt = datetime.fromisoformat(end_n.kst_iso)
        dur_hours = round((e_dt - s_dt).total_seconds() / 3600.0, 2)
        if dur_hours <= 0 or dur_hours > 24.0:
            issues.append(
                IssueCandidate(
                    issue_id=f"sleep-dur-err-{sid}",
                    category="SLEEP_DURATION_ANOMALY",
                    severity=Severity.HIGH,
                    title=f"수면 시간 이상 ({sid}: {dur_hours}h)",
                    description=f"수면 시간({dur_hours}h)이 0 이하이거나 24시간을 초과했습니다.",
                    affected_date=end_n.kst_date,
                    sources=["health_sleep"],
                    confidence=0.97,
                    recommended_action="시작/종료 시각 역전 또는 미종료 세션 여부를 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="health_sleep",
                            record_id=sid,
                            raw_timestamp=f"{sess.get('start_ts')} ~ {sess.get('end_ts')}",
                            kst_iso=f"{start_n.kst_iso} ~ {end_n.kst_iso}",
                            summary=f"duration={dur_hours}h",
                        )
                    ],
                )
            )
            continue

        wake_date = end_n.kst_date or ""
        reported_date = sess.get("reported_date")
        if reported_date and str(reported_date)[:10] != wake_date:
            issues.append(
                IssueCandidate(
                    issue_id=f"sleep-boundary-{sid}",
                    category="SLEEP_DATE_BOUNDARY_MISMATCH",
                    severity=Severity.MID,
                    title=f"수면 자정 경계 귀속 불일치 ({sid})",
                    description=(
                        f"KST 취침({start_n.kst_iso})→기상({end_n.kst_iso}) 기준 기상일은 {wake_date}이나, "
                        f"원장에는 {reported_date}로 귀속되어 있습니다."
                    ),
                    affected_date=wake_date,
                    sources=["health_sleep"],
                    confidence=0.92,
                    recommended_action="기상일 기준 귀속 원칙과 원장 일자 매핑을 대조하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="health_sleep",
                            record_id=sid,
                            raw_timestamp=f"{sess.get('start_ts')} ~ {sess.get('end_ts')}",
                            raw_timezone=sess.get("timezone"),
                            kst_iso=f"{start_n.kst_iso} ~ {end_n.kst_iso}",
                            summary=f"reported_date={reported_date}, expected_wake_date={wake_date}",
                        )
                    ],
                )
            )
        daily_hours[wake_date] = round(daily_hours.get(wake_date, 0.0) + dur_hours, 2)

    return daily_hours, issues


def check_activitywatch_boundaries(events: list[dict[str, Any]]) -> tuple[dict[str, float], list[IssueCandidate]]:
    """Split ActivityWatch events cleanly at KST midnight for comparison, flagging cross-midnight unsplit records."""
    issues: list[IssueCandidate] = []
    daily_minutes: dict[str, float] = {}

    for idx, ev in enumerate(events):
        eid = str(ev.get("event_id") or f"aw-{idx}")
        start_n = normalize_to_kst(ev.get("start_ts"), ev.get("timezone"))
        if start_n.parse_error or not start_n.kst_iso:
            continue
        dur_min = float(ev.get("duration_minutes") or 0.0)
        if dur_min < 0 or dur_min > 1440:
            issues.append(
                IssueCandidate(
                    issue_id=f"aw-dur-err-{eid}",
                    category="ACTIVITYWATCH_DURATION_ERROR",
                    severity=Severity.HIGH,
                    title=f"ActivityWatch 단일 이벤트 시간 오류 ({eid}: {dur_min}분)",
                    description=f"단일 이벤트 지속 시간이 {dur_min}분으로 0~1440분 범위를 벗어났습니다.",
                    affected_date=start_n.kst_date,
                    sources=["activitywatch"],
                    confidence=0.96,
                    recommended_action="잠자기/절전 미감지 세션이 누적되었는지 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="activitywatch",
                            record_id=eid,
                            raw_timestamp=ev.get("start_ts"),
                            kst_iso=start_n.kst_iso,
                            summary=f"duration_minutes={dur_min}",
                        )
                    ],
                )
            )
            continue

        s_dt = datetime.fromisoformat(start_n.kst_iso)
        e_dt = s_dt + timedelta(minutes=dur_min)
        if s_dt.date() != e_dt.date():
            midnight = datetime.combine(e_dt.date(), datetime.min.time(), tzinfo=s_dt.tzinfo)
            part1 = round((midnight - s_dt).total_seconds() / 60.0, 2)
            part2 = round((e_dt - midnight).total_seconds() / 60.0, 2)
            d1, d2 = s_dt.date().isoformat(), e_dt.date().isoformat()
            daily_minutes[d1] = round(daily_minutes.get(d1, 0.0) + part1, 2)
            daily_minutes[d2] = round(daily_minutes.get(d2, 0.0) + part2, 2)
            issues.append(
                IssueCandidate(
                    issue_id=f"aw-cross-midnight-{eid}",
                    category="ACTIVITYWATCH_MIDNIGHT_CROSSING",
                    severity=Severity.LOW,
                    title=f"ActivityWatch 자정 경계 세션 감지 ({eid})",
                    description=(
                        f"{start_n.kst_iso} 시작({dur_min}분) 세션이 KST 자정을 넘어 "
                        f"{d1}({part1}분) / {d2}({part2}분)로 분할 대조되었습니다."
                    ),
                    affected_date=d1,
                    sources=["activitywatch"],
                    confidence=0.90,
                    recommended_action="일일 요약 어댑터가 자정 분할 합산을 적용했는지 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="activitywatch",
                            record_id=eid,
                            raw_timestamp=ev.get("start_ts"),
                            raw_timezone=ev.get("timezone"),
                            kst_iso=start_n.kst_iso,
                            summary=f"{d1}:{part1}m + {d2}:{part2}m",
                        )
                    ],
                )
            )
        else:
            d = s_dt.date().isoformat()
            daily_minutes[d] = round(daily_minutes.get(d, 0.0) + dur_min, 2)

    return daily_minutes, issues


def check_location_boundaries(pings: list[dict[str, Any]]) -> tuple[dict[str, float], list[IssueCandidate]]:
    """Verify OwnTracks/location pings for KST boundary shifts and impossible speed jumps."""
    issues: list[IssueCandidate] = []
    daily_distance_km: dict[str, float] = {}
    parsed: list[tuple[dict[str, Any], datetime, str]] = []

    for idx, p in enumerate(pings):
        pid = str(p.get("ping_id") or f"loc-{idx}")
        norm = normalize_to_kst(p.get("timestamp"), p.get("timezone"))
        if norm.parse_error or not norm.kst_iso or not norm.kst_date:
            continue
        dt_kst = datetime.fromisoformat(norm.kst_iso)
        if norm.offset_shifted_date:
            issues.append(
                IssueCandidate(
                    issue_id=f"loc-tz-shift-{pid}",
                    category="LOCATION_KST_BOUNDARY_SHIFT",
                    severity=Severity.LOW,
                    title=f"위치 기록 UTC→KST 일자 경계 이동 ({pid})",
                    description=f"원시 시각({p.get('timestamp')})이 KST 정규화 시 {norm.kst_date}로 날짜가 변경됩니다.",
                    affected_date=norm.kst_date,
                    sources=["location_owntracks"],
                    confidence=0.90,
                    recommended_action="위치 일일 요약 시 KST 기준 일자 버킷을 사용하는지 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source="location_owntracks",
                            record_id=pid,
                            raw_timestamp=p.get("timestamp"),
                            raw_timezone=norm.raw_timezone,
                            kst_iso=norm.kst_iso,
                            summary="UTC/로컬 오프셋 날짜 경계 이동",
                        )
                    ],
                )
            )
        parsed.append((p, dt_kst, pid))

    parsed.sort(key=lambda x: x[1])
    for i in range(1, len(parsed)):
        p1, t1, id1 = parsed[i - 1]
        p2, t2, id2 = parsed[i]
        if None in (p1.get("lat"), p1.get("lon"), p2.get("lat"), p2.get("lon")):
            continue
        dist = _haversine_km(float(p1["lat"]), float(p1["lon"]), float(p2["lat"]), float(p2["lon"]))
        dt_hours = max(1e-6, (t2 - t1).total_seconds() / 3600.0)
        speed_kmh = dist / dt_hours
        if dist > 50.0 and speed_kmh > 350.0:
            issues.append(
                IssueCandidate(
                    issue_id=f"loc-jump-{id1}-{id2}",
                    category="LOCATION_IMPOSSIBLE_JUMP",
                    severity=Severity.MID,
                    title=f"위치 기록 비정상 점프 감지 ({dist:.1f}km, {speed_kmh:.0f}km/h)",
                    description=(
                        f"{id1}({t1.isoformat()}) → {id2}({t2.isoformat()}) 사이 {dist:.1f}km 이동은 "
                        f"비정상 GPS/IP 위치 튐으로 추정됩니다."
                    ),
                    affected_date=t2.date().isoformat(),
                    sources=["location_owntracks"],
                    confidence=0.89,
                    recommended_action="실내 Wi-Fi/VPN IP 위치 오인 여부를 확인하세요.",
                    raw_evidence=[
                        RawEvidence(source="location_owntracks", record_id=id1, kst_iso=t1.isoformat(), summary=f"({p1['lat']}, {p1['lon']})"),
                        RawEvidence(source="location_owntracks", record_id=id2, kst_iso=t2.isoformat(), summary=f"({p2['lat']}, {p2['lon']})"),
                    ],
                )
            )
        else:
            d = t2.date().isoformat()
            daily_distance_km[d] = round(daily_distance_km.get(d, 0.0) + dist, 2)

    return daily_distance_km, issues
