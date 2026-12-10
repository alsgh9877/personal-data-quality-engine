"""Cross-ledger reconciliation between raw ledgers and LifeAnalytics daily summaries."""
from __future__ import annotations

from typing import Any

from .models import IssueCandidate, RawEvidence, Severity


def reconcile_ledgers(
    *,
    life_daily: list[dict[str, Any]],
    raw_daily_spending: dict[str, float],
    raw_daily_sleep: dict[str, float],
    raw_daily_aw_minutes: dict[str, float],
    raw_daily_distance_km: dict[str, float],
    spending_tolerance_krw: float = 1.0,
    sleep_tolerance_hours: float = 0.2,
    aw_tolerance_minutes: float = 5.0,
) -> list[IssueCandidate]:
    """Compare LifeAnalytics daily ledger against raw source aggregates without modifying either."""
    issues: list[IssueCandidate] = []
    la_by_date = {str(r["date"]): r for r in life_daily if isinstance(r, dict) and r.get("date")}

    all_dates = sorted(
        set(la_by_date)
        | set(raw_daily_spending)
        | set(raw_daily_sleep)
        | set(raw_daily_aw_minutes)
        | set(raw_daily_distance_km)
    )

    for d in all_dates:
        la = la_by_date.get(d, {})

        # 1. Spending reconciliation: raw net spending vs LifeAnalytics spending_krw
        la_spend = la.get("spending_krw")
        raw_spend = raw_daily_spending.get(d)
        if la_spend is not None and raw_spend is not None:
            diff = round(float(la_spend) - float(raw_spend), 2)
            if abs(diff) > spending_tolerance_krw:
                issues.append(
                    IssueCandidate(
                        issue_id=f"recon-spend-{d}",
                        category="CROSS_LEDGER_SPENDING_MISMATCH",
                        severity=Severity.HIGH,
                        title=f"[{d}] 소비 원장 ↔ LifeAnalytics 일일 합계 불일치 ({diff:+,.0f}원)",
                        description=(
                            f"LifeAnalytics 일일 소비({float(la_spend):,.0f}원)와 원시 거래 순합계"
                            f"(중복·0원·카드대금·취소 제외 {float(raw_spend):,.0f}원) 사이에 "
                            f"{abs(diff):,.0f}원 차이가 있습니다."
                        ),
                        affected_date=d,
                        sources=["life_analytics_daily", "spending_ledger"],
                        confidence=0.95,
                        recommended_action="중복 승인·카드대금 납부 포함·미반영 환불 여부를 원장에서 대조하세요.",
                        raw_evidence=[
                            RawEvidence(
                                source="life_analytics_daily",
                                record_id=d,
                                summary=f"spending_krw={la_spend}",
                            ),
                            RawEvidence(
                                source="spending_ledger",
                                record_id=d,
                                summary=f"net_spending_krw={raw_spend}",
                            ),
                        ],
                        details={
                            "life_analytics_spending_krw": float(la_spend),
                            "raw_net_spending_krw": float(raw_spend),
                            "diff_krw": diff,
                        },
                    )
                )
        elif raw_spend is not None and raw_spend > 0 and la_spend is None:
            issues.append(
                IssueCandidate(
                    issue_id=f"recon-spend-missing-la-{d}",
                    category="CROSS_LEDGER_MISSING_IN_SUMMARY",
                    severity=Severity.MID,
                    title=f"[{d}] 원시 소비({raw_spend:,.0f}원)가 LifeAnalytics 요약에 누락됨",
                    description=f"원시 거래 원장에 {raw_spend:,.0f}원이 있으나 LifeAnalytics 일일 요약은 null입니다.",
                    affected_date=d,
                    sources=["life_analytics_daily", "spending_ledger"],
                    confidence=0.92,
                    recommended_action="소비_내역 → LifeAnalytics 일일 내보내기 동기화 누락 여부를 확인하세요.",
                    raw_evidence=[
                        RawEvidence(source="spending_ledger", record_id=d, summary=f"net_spending_krw={raw_spend}"),
                        RawEvidence(source="life_analytics_daily", record_id=d, summary="spending_krw=None"),
                    ],
                )
            )

        # 2. Sleep reconciliation
        la_sleep = la.get("sleep_hours")
        raw_sleep = raw_daily_sleep.get(d)
        if la_sleep is not None and raw_sleep is not None:
            s_diff = round(float(la_sleep) - float(raw_sleep), 2)
            if abs(s_diff) > sleep_tolerance_hours:
                issues.append(
                    IssueCandidate(
                        issue_id=f"recon-sleep-{d}",
                        category="CROSS_LEDGER_SLEEP_MISMATCH",
                        severity=Severity.MID,
                        title=f"[{d}] 수면 원시 세션 ↔ LifeAnalytics 불일치 ({s_diff:+.2f}h)",
                        description=(
                            f"LifeAnalytics 수면({float(la_sleep):.2f}h)과 기상일 기준 원시 수면 합계"
                            f"({float(raw_sleep):.2f}h)이 {abs(s_diff):.2f}시간 다릅니다."
                        ),
                        affected_date=d,
                        sources=["life_analytics_daily", "health_sleep"],
                        confidence=0.90,
                        recommended_action="자정 경계 수면 귀속 규칙(기상일 vs 취침일)을 확인하세요.",
                        raw_evidence=[
                            RawEvidence(source="life_analytics_daily", record_id=d, summary=f"sleep_hours={la_sleep}"),
                            RawEvidence(source="health_sleep", record_id=d, summary=f"wake_date_sum={raw_sleep}"),
                        ],
                    )
                )

        # 3. ActivityWatch reconciliation
        la_aw = la.get("activity_minutes")
        raw_aw = raw_daily_aw_minutes.get(d)
        if la_aw is not None and raw_aw is not None:
            aw_diff = round(float(la_aw) - float(raw_aw), 2)
            if abs(aw_diff) > aw_tolerance_minutes:
                issues.append(
                    IssueCandidate(
                        issue_id=f"recon-aw-{d}",
                        category="CROSS_LEDGER_ACTIVITY_MISMATCH",
                        severity=Severity.MID,
                        title=f"[{d}] ActivityWatch 원시 합계 ↔ LifeAnalytics 불일치 ({aw_diff:+.1f}분)",
                        description=(
                            f"LifeAnalytics 기기 활동({float(la_aw):.1f}분)과 KST 자정 분할 원시 합계"
                            f"({float(raw_aw):.1f}분)가 {abs(aw_diff):.1f}분 차이납니다."
                        ),
                        affected_date=d,
                        sources=["life_analytics_daily", "activitywatch"],
                        confidence=0.90,
                        recommended_action="ActivityWatch 자정 경계 이벤트 분할 또는 AFK 필터 기준을 확인하세요.",
                        raw_evidence=[
                            RawEvidence(source="life_analytics_daily", record_id=d, summary=f"activity_minutes={la_aw}"),
                            RawEvidence(source="activitywatch", record_id=d, summary=f"kst_split_sum={raw_aw}"),
                        ],
                    )
                )

        # 4. Cross-domain plausibility: OwnTracks outdoor distance vs steps=0
        dist_km = raw_daily_distance_km.get(d)
        steps = la.get("steps")
        if dist_km is not None and dist_km >= 3.0 and steps is not None and float(steps) == 0.0:
            issues.append(
                IssueCandidate(
                    issue_id=f"recon-loc-steps-{d}",
                    category="CROSS_DOMAIN_LOC_VS_STEPS",
                    severity=Severity.MID,
                    title=f"[{d}] 위치 이동({dist_km:.1f}km) 대비 걸음 수 0보 불일치",
                    description=(
                        f"OwnTracks에서 {dist_km:.1f}km 이동이 기록되었으나 걸음 수는 0보입니다. "
                        "실제 0보가 아니라 워치 미착용/걸음 수집 누락일 가능성이 높습니다."
                    ),
                    affected_date=d,
                    sources=["location_owntracks", "health_steps"],
                    confidence=0.87,
                    recommended_action="해당 날짜의 걸음 0을 실제 0이 아닌 미착용/결측으로 분류하세요.",
                    raw_evidence=[
                        RawEvidence(source="location_owntracks", record_id=d, summary=f"distance_km={dist_km}"),
                        RawEvidence(source="health_steps", record_id=d, summary=f"steps={steps}"),
                    ],
                )
            )

    return issues
