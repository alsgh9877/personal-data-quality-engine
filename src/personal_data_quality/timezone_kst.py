"""KST (+09:00) timezone normalization and date-boundary verification.

Preserves original raw_timestamp and raw_timezone without mutating source records.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

from .models import IssueCandidate, NormalizedTimestamp, RawEvidence, Severity

KST = timezone(timedelta(hours=9))

_TZ_NAME_MAP: dict[str, timezone] = {
    "KST": KST,
    "ASIA/SEOUL": KST,
    "UTC": timezone.utc,
    "GMT": timezone.utc,
    "Z": timezone.utc,
    "EST": timezone(timedelta(hours=-5)),
    "EDT": timezone(timedelta(hours=-4)),
    "PST": timezone(timedelta(hours=-8)),
    "PDT": timezone(timedelta(hours=-7)),
    "JST": timezone(timedelta(hours=9)),
}

_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def parse_timezone_hint(tz_hint: str | None) -> timezone | None:
    if not tz_hint or not isinstance(tz_hint, str):
        return None
    s = tz_hint.strip()
    if s.upper() in _TZ_NAME_MAP:
        return _TZ_NAME_MAP[s.upper()]
    m = _OFFSET_RE.match(s)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, mins = int(m.group(2)), int(m.group(3))
        if hours <= 23 and mins <= 59:
            return timezone(sign * timedelta(hours=hours, minutes=mins))
    return None


def _extract_raw_tz_label(raw_str: str, explicit_tz: str | None) -> str | None:
    if explicit_tz:
        return explicit_tz
    s = raw_str.strip()
    if s.endswith("Z"):
        return "UTC"
    m = re.search(r"([+-]\d{2}:?\d{2})$", s)
    if m:
        return m.group(1)
    return None


def normalize_to_kst(
    raw_ts: Any,
    source_tz_hint: str | None = None,
    *,
    default_tz: timezone = KST,
) -> NormalizedTimestamp:
    """Normalize a raw timestamp to KST (+09:00) while preserving raw metadata."""
    if raw_ts is None or raw_ts == "":
        return NormalizedTimestamp(
            raw_timestamp=raw_ts,
            raw_timezone=source_tz_hint,
            kst_iso=None,
            kst_date=None,
            parse_error=True,
            error_reason="빈 타임스탬프",
        )

    # Numeric epoch seconds or milliseconds
    if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool):
        try:
            sec = float(raw_ts) / 1000.0 if abs(float(raw_ts)) > 1e11 else float(raw_ts)
            dt_utc = datetime.fromtimestamp(sec, tz=timezone.utc)
            dt_kst = dt_utc.astimezone(KST)
            return NormalizedTimestamp(
                raw_timestamp=raw_ts,
                raw_timezone=source_tz_hint or "epoch_utc",
                kst_iso=dt_kst.isoformat(timespec="seconds"),
                kst_date=dt_kst.date().isoformat(),
                timezone_assumed=False,
                offset_shifted_date=(dt_utc.date() != dt_kst.date()),
            )
        except (OSError, OverflowError, ValueError) as exc:
            return NormalizedTimestamp(
                raw_timestamp=raw_ts,
                raw_timezone=source_tz_hint,
                kst_iso=None,
                kst_date=None,
                parse_error=True,
                error_reason=f"epoch 변환 실패: {exc}",
            )

    raw_str = str(raw_ts).strip()
    iso_candidate = raw_str[:-1] + "+00:00" if raw_str.endswith("Z") else raw_str
    iso_candidate = iso_candidate.replace("/", "-")

    dt: datetime | None = None
    for candidate in (iso_candidate,):
        try:
            dt = datetime.fromisoformat(candidate)
            break
        except ValueError:
            pass

    if dt is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw_str, fmt)
                break
            except ValueError:
                continue

    if dt is None:
        return NormalizedTimestamp(
            raw_timestamp=raw_ts,
            raw_timezone=source_tz_hint,
            kst_iso=None,
            kst_date=None,
            parse_error=True,
            error_reason=f"해석 불가한 시각 형식: {raw_str!r}",
        )

    raw_tz_label = _extract_raw_tz_label(raw_str, source_tz_hint)
    tz_assumed = False
    if dt.tzinfo is None:
        hinted = parse_timezone_hint(source_tz_hint)
        if hinted is not None:
            dt = dt.replace(tzinfo=hinted)
        else:
            dt = dt.replace(tzinfo=default_tz)
            tz_assumed = True
            if raw_tz_label is None:
                raw_tz_label = "naive(assumed_KST)"

    dt_kst = dt.astimezone(KST)
    offset_shifted = dt.date() != dt_kst.date()

    return NormalizedTimestamp(
        raw_timestamp=raw_ts,
        raw_timezone=raw_tz_label,
        kst_iso=dt_kst.isoformat(timespec="seconds"),
        kst_date=dt_kst.date().isoformat(),
        timezone_assumed=tz_assumed,
        offset_shifted_date=offset_shifted,
    )


def check_timestamp_normalization(
    records: list[dict[str, Any]],
    *,
    source_name: str,
    id_field: str = "id",
    ts_field: str = "timestamp",
    tz_field: str = "timezone",
    date_field: str = "date",
) -> tuple[list[dict[str, Any]], list[IssueCandidate]]:
    """Return read-only normalized views (preserving raw fields) + timezone/boundary issues."""
    normalized_views: list[dict[str, Any]] = []
    issues: list[IssueCandidate] = []

    for idx, rec in enumerate(records):
        rec_id = str(rec.get(id_field) or f"{source_name}-{idx}")
        raw_ts = rec.get(ts_field)
        tz_hint = rec.get(tz_field)
        norm = normalize_to_kst(raw_ts, tz_hint)

        view = {
            **rec,
            "_kst": norm.to_dict(),
        }
        normalized_views.append(view)

        if norm.parse_error:
            issues.append(
                IssueCandidate(
                    issue_id=f"tz-parse-{source_name}-{rec_id}",
                    category="TIMEZONE_PARSE_ERROR",
                    severity=Severity.HIGH,
                    title=f"[{source_name}] 타임스탬프 파싱 실패 ({rec_id})",
                    description=f"원시 시각({raw_ts!r})을 KST(+09:00)로 변환할 수 없습니다: {norm.error_reason}",
                    affected_date=rec.get(date_field),
                    sources=[source_name],
                    confidence=0.98,
                    recommended_action="원본 내보내기의 시각 포맷을 확인하세요(원본은 수정하지 않음).",
                    raw_evidence=[
                        RawEvidence(
                            source=source_name,
                            record_id=rec_id,
                            raw_timestamp=raw_ts,
                            raw_timezone=tz_hint,
                            kst_iso=None,
                            summary=norm.error_reason or "파싱 오류",
                            raw_fields={k: v for k, v in rec.items() if k != "raw_payload"},
                        )
                    ],
                )
            )
            continue

        if norm.timezone_assumed:
            issues.append(
                IssueCandidate(
                    issue_id=f"tz-naive-{source_name}-{rec_id}",
                    category="NAIVE_TIMESTAMP_ASSUMED_KST",
                    severity=Severity.LOW,
                    title=f"[{source_name}] 시간대 정보 없는 시각 ({rec_id})",
                    description=f"원시 시각({raw_ts!r})에 시간대 오프셋이 없어 KST(+09:00)로 가정했습니다.",
                    affected_date=norm.kst_date,
                    sources=[source_name],
                    confidence=0.75,
                    recommended_action="원본 수집기에서 ISO-8601 오프셋(+09:00 또는 Z) 포함 여부를 확인하세요.",
                    raw_evidence=[
                        RawEvidence(
                            source=source_name,
                            record_id=rec_id,
                            raw_timestamp=raw_ts,
                            raw_timezone=norm.raw_timezone,
                            kst_iso=norm.kst_iso,
                            summary="오프셋 누락 → KST 가정",
                        )
                    ],
                )
            )

        reported_date = rec.get(date_field)
        if reported_date and norm.kst_date and str(reported_date)[:10] != norm.kst_date:
            issues.append(
                IssueCandidate(
                    issue_id=f"tz-date-shift-{source_name}-{rec_id}",
                    category="KST_DATE_BOUNDARY_SHIFT",
                    severity=Severity.MID,
                    title=f"[{source_name}] UTC/원시 날짜와 KST 날짜 불일치 ({rec_id})",
                    description=(
                        f"기록된 날짜({reported_date})와 KST 정규화 날짜({norm.kst_date}, {norm.kst_iso})가 다릅니다."
                        + (" (시간대 오프셋으로 날짜 경계 이동)" if norm.offset_shifted_date else "")
                    ),
                    affected_date=norm.kst_date,
                    sources=[source_name],
                    confidence=0.92,
                    recommended_action="KST 기준 일자 귀속 여부를 검토하세요(원본 날짜 필드는 유지됨).",
                    raw_evidence=[
                        RawEvidence(
                            source=source_name,
                            record_id=rec_id,
                            raw_timestamp=raw_ts,
                            raw_timezone=norm.raw_timezone,
                            kst_iso=norm.kst_iso,
                            summary=f"reported_date={reported_date} vs kst_date={norm.kst_date}",
                        )
                    ],
                    details={
                        "reported_date": reported_date,
                        "kst_date": norm.kst_date,
                        "offset_shifted_date": norm.offset_shifted_date,
                    },
                )
            )

    return normalized_views, issues
