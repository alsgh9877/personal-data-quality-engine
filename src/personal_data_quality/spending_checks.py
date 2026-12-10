"""Spending ledger quality checks (read-only).

Covers:
1. Card approval / cancellation / partial refund / installment pairing & double-count detection
2. Zero-KRW / declined / test authorization filtering & foreign currency unconverted detection
3. Exact & near-duplicate detection across channels without misclassifying legitimate repeat payments
4. Double-counting detection between credit card bill payments and actual card spending
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .models import IssueCandidate, RawEvidence, Severity
from .timezone_kst import normalize_to_kst

CARD_BILL_KEYWORDS = (
    "카드대금",
    "신용카드대금",
    "카드결제대금",
    "신용카드 결제",
    "카드 자동이체",
    "삼성카드",
    "현대카드",
    "신한카드",
    "국민카드",
    "kb카드",
    "롯데카드",
    "하나카드",
    "우리카드",
    "비씨카드",
    "nh카드",
)

CARD_BILL_STRICT_HINTS = ("대금", "결제대금", "자동이체", "납부", "청구")
KRW_CURRENCIES = {"", "KRW", "원", "₩", "WON"}


def _norm_merchant(name: str | None) -> str:
    if not name:
        return ""
    return re.sub(r"[\s_\-\(\)\[\].,·]+", "", str(name).lower())


def _is_card_source(source: str) -> bool:
    s = source.lower()
    return s in ("card", "card_ledger", "credit_card", "debit_card", "card_sms", "card_webhook") or "card" in s


def _is_card_bill_payment(tx: dict[str, Any]) -> bool:
    tx_type = str(tx.get("tx_type") or "").lower()
    if tx_type == "card_bill_payment":
        return True
    if str(tx.get("source") or "").lower() not in ("bank_transfer", "cash", "account"):
        return False
    text = f"{tx.get('merchant') or ''} {tx.get('memo') or ''} {tx.get('category') or ''}".lower()
    has_card_kw = any(kw.lower() in text for kw in CARD_BILL_KEYWORDS)
    has_bill_hint = any(h in text for h in CARD_BILL_STRICT_HINTS)
    return has_card_kw and has_bill_hint


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        try:
            d = Decimal(str(val))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    s = str(val).strip().replace(",", "")
    if not s:
        return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def _parse_kst_dt(kst_iso: str | None) -> datetime | None:
    if not kst_iso:
        return None
    try:
        return datetime.fromisoformat(kst_iso)
    except ValueError:
        return None


def _evidence_from_tx(tx: dict[str, Any], kst_iso: str | None, summary: str) -> RawEvidence:
    return RawEvidence(
        source=str(tx.get("source") or "unknown"),
        record_id=str(tx.get("tx_id") or ""),
        raw_timestamp=tx.get("timestamp"),
        raw_timezone=tx.get("timezone"),
        kst_iso=kst_iso,
        summary=summary,
        raw_fields={
            "tx_type": tx.get("tx_type"),
            "status": tx.get("status"),
            "amount_krw": tx.get("amount_krw"),
            "currency": tx.get("currency"),
            "merchant": tx.get("merchant"),
            "approval_no": tx.get("approval_no"),
            "card_last4": tx.get("card_last4"),
            "installment_months": tx.get("installment_months"),
            "installment_seq": tx.get("installment_seq"),
            "linked_tx_id": tx.get("linked_tx_id"),
            "memo": tx.get("memo"),
        },
    )


def _has_distinct_identity(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Return True if two transactions carry conflicting authoritative identifiers proving they are distinct."""
    ra, rb = a["raw"], b["raw"]
    for key in ("approval_no", "order_id", "card_last4"):
        va, vb = ra.get(key), rb.get(key)
        if va is not None and vb is not None and str(va).strip() and str(vb).strip():
            if str(va).strip() != str(vb).strip():
                return True
    # Different installment sequence numbers are distinct monthly charges
    sa, sb = ra.get("installment_seq"), rb.get("installment_seq")
    if sa is not None and sb is not None and sa != sb:
        return True
    return False


def check_spending_quality(
    transactions: list[dict[str, Any]],
    *,
    near_dup_minutes: int = 10,
    same_channel_dup_minutes: float = 1.0,
) -> dict[str, Any]:
    """Inspect card, cash, and transfer records without modifying input dicts."""
    issues: list[IssueCandidate] = []
    enriched: list[dict[str, Any]] = []
    unconverted_fx_ids: set[str] = set()

    for idx, tx in enumerate(transactions):
        norm = normalize_to_kst(tx.get("timestamp"), tx.get("timezone"))
        tx_id = str(tx.get("tx_id") or f"tx-{idx}")
        currency = str(tx.get("currency") or "KRW").strip().upper()
        raw_amt_krw = tx.get("amount_krw")
        amt_dec = _to_decimal(raw_amt_krw)
        tx_type = str(tx.get("tx_type") or "approval").lower()

        # Detect foreign currency missing KRW conversion instead of silently treating as 0 KRW
        if currency not in KRW_CURRENCIES and amt_dec is None and tx.get("amount") is not None:
            unconverted_fx_ids.add(tx_id)
            issues.append(
                IssueCandidate(
                    issue_id=f"spend-fx-unconverted-{tx_id}",
                    category="FOREIGN_CURRENCY_UNCONVERTED",
                    severity=Severity.MID,
                    title=f"외화 거래 원화 환산 누락 ({tx.get('merchant') or tx_id}, {tx.get('amount')} {currency})",
                    description=(
                        f"통화가 {currency}이고 amount_krw가 비어 있어 원화 순소비 합계에 정확히 합산할 수 없습니다."
                    ),
                    affected_date=norm.kst_date,
                    sources=[str(tx.get("source") or "unknown")],
                    confidence=0.95,
                    recommended_action="카드 청구 환율 기준 amount_krw를 확인하세요(0원으로 간주하지 않음).",
                    raw_evidence=[
                        _evidence_from_tx(tx, norm.kst_iso, f"currency={currency}, amount={tx.get('amount')}, amount_krw=None")
                    ],
                )
            )
            amt_dec = Decimal("0")

        if amt_dec is None:
            amt_dec = Decimal("0")

        # Negative approval amounts represent implicit cancel/refund records in some card exports
        if tx_type == "approval" and amt_dec < 0:
            tx_type = "cancel"

        enriched.append({
            "raw": tx,
            "tx_id": tx_id,
            "source": str(tx.get("source") or "unknown"),
            "tx_type": tx_type,
            "status": str(tx.get("status") or "approved").lower(),
            "amount": amt_dec,
            "currency": currency,
            "merchant_norm": _norm_merchant(tx.get("merchant")),
            "norm": norm,
            "dt": _parse_kst_dt(norm.kst_iso),
            "is_card_bill": _is_card_bill_payment(tx),
            "is_recurring": bool(tx.get("recurring")) or tx_type == "recurring",
            "installment_months": int(tx["installment_months"]) if tx.get("installment_months") else None,
            "installment_seq": int(tx["installment_seq"]) if tx.get("installment_seq") else None,
        })

    # 1. Zero-KRW / Declined / Test authorizations
    zero_or_declined_ids: set[str] = set()
    for item in enriched:
        if item["tx_id"] in unconverted_fx_ids:
            continue
        if item["amount"] == Decimal("0") or item["status"] in ("declined", "rejected", "failed"):
            zero_or_declined_ids.add(item["tx_id"])
            issues.append(
                IssueCandidate(
                    issue_id=f"spend-zero-declined-{item['tx_id']}",
                    category="ZERO_OR_DECLINED_TX",
                    severity=Severity.LOW,
                    title=f"0원/승인 거절 거래 제외 대상 ({item['raw'].get('merchant') or item['tx_id']})",
                    description=(
                        f"금액={int(item['amount']):,}원, 상태={item['status']} 거래는 실제 소비 합계에서 제외해야 합니다."
                    ),
                    affected_date=item["norm"].kst_date,
                    sources=[item["source"]],
                    confidence=0.95,
                    recommended_action="테스트 결제·승인 거절 건으로, 소비 집계 제외 여부를 확인하세요.",
                    raw_evidence=[
                        _evidence_from_tx(
                            item["raw"],
                            item["norm"].kst_iso,
                            f"amount={item['amount']}, status={item['status']}",
                        )
                    ],
                )
            )

    # 2. Exact & Near-Duplicate Detection
    seen_exact: dict[tuple[Any, ...], dict[str, Any]] = {}
    dup_ids: set[str] = set()
    for item in enriched:
        if item["tx_id"] in zero_or_declined_ids or item["tx_id"] in unconverted_fx_ids:
            continue
        if item["tx_type"] in ("cancel", "refund", "installment_bill", "installment_payment"):
            continue
        tx = item["raw"]
        approval_no = tx.get("approval_no")
        if approval_no:
            key = ("approval", str(approval_no), abs(item["amount"]), item["tx_type"], item["installment_seq"])
            if key in seen_exact:
                prev = seen_exact[key]
                dup_ids.add(item["tx_id"])
                issues.append(
                    IssueCandidate(
                        issue_id=f"spend-exact-dup-{prev['tx_id']}-{item['tx_id']}",
                        category="DUPLICATE_TRANSACTION",
                        severity=Severity.HIGH,
                        title=f"승인번호 동일 중복 거래 후보 ({tx.get('merchant')}, {int(item['amount']):,}원)",
                        description=(
                            f"승인번호 {approval_no}가 {prev['source']}({prev['tx_id']})와 "
                            f"{item['source']}({item['tx_id']})에 중복 기록되었습니다."
                        ),
                        affected_date=item["norm"].kst_date,
                        sources=sorted({prev["source"], item["source"]}),
                        confidence=0.97,
                        recommended_action="동일 승인 건의 웹훅/문자/원장 중복 수집 여부를 확인 후 1건만 집계하세요.",
                        raw_evidence=[
                            _evidence_from_tx(prev["raw"], prev["norm"].kst_iso, "선행 기록"),
                            _evidence_from_tx(item["raw"], item["norm"].kst_iso, "중복 후보 기록"),
                        ],
                    )
                )
                continue
            seen_exact[key] = item

    # Cross-channel & same-channel near-duplicate (guarding against legitimate repeat payments)
    active_spend = [
        it for it in enriched
        if it["tx_id"] not in zero_or_declined_ids
        and it["tx_id"] not in unconverted_fx_ids
        and it["tx_id"] not in dup_ids
        and it["tx_type"] not in ("cancel", "refund", "installment_bill", "installment_payment")
        and not it["is_card_bill"]
        and it["amount"] > Decimal("0")
    ]
    # [성능병목 수정 2026-12-10] 전수 쌍 비교 O(N^2) -> (merchant_norm, amount) 그룹 + dt 윈도우 열거.
    # 후보 조건이 merchant_norm·amount 동일 + 시간차 near_dup_minutes 이내이므로 결과 집합은 동일하다.
    # 구 측정: 1k=0.27s, 5k=2.0s, 10k=8.1s, 20k=38.4s (제곱 증가 확인)
    _groups: dict[tuple, list] = {}
    for _it in active_spend:
        if _it["merchant_norm"] and _it["dt"]:
            _groups.setdefault((_it["merchant_norm"], _it["amount"]), []).append(_it)
    _window_s = float(near_dup_minutes) * 60.0
    for _group in _groups.values():
        _group.sort(key=lambda _it: _it["dt"])
        for _j in range(len(_group)):
            b = _group[_j]
            _s = _j - 1
            while _s >= 0 and (b["dt"] - _group[_s]["dt"]).total_seconds() <= _window_s:
                _s -= 1
            for _ai in range(_s + 1, _j):
                a = _group[_ai]
                if a["tx_id"] in dup_ids or b["tx_id"] in dup_ids:
                    continue
                if not (a["merchant_norm"] and a["merchant_norm"] == b["merchant_norm"] and a["amount"] == b["amount"]):
                    continue
                if not (a["dt"] and b["dt"]):
                    continue
                # Never flag as duplicate if authoritative IDs prove distinct purchases or recurring payments
                if _has_distinct_identity(a, b):
                    continue
                if a["is_recurring"] or b["is_recurring"]:
                    continue

                diff_min = abs((b["dt"] - a["dt"]).total_seconds()) / 60.0
                if diff_min > near_dup_minutes:
                    continue

                same_channel = a["source"].lower() == b["source"].lower()
                if same_channel and diff_min > same_channel_dup_minutes:
                    # Same channel > 1 min apart without approval_no: advisory review only, DO NOT drop from net spending
                    issues.append(
                        IssueCandidate(
                            issue_id=f"spend-repeat-review-{a['tx_id']}-{b['tx_id']}",
                            category="REPEAT_PAYMENT_REVIEW",
                            severity=Severity.LOW,
                            title=f"동일 상점·금액 반복 결제 확인 후보 ({a['raw'].get('merchant')}, {int(a['amount']):,}원)",
                            description=(
                                f"동일 채널({a['source']})에서 {diff_min:.1f}분 간격으로 같은 금액이 결제되었습니다. "
                                "승인번호가 없어 정상 반복 결제와 중복을 구분하기 위해 순소비에서 제외하지 않고 검토 후보로만 표시합니다."
                            ),
                            affected_date=b["norm"].kst_date,
                            sources=[a["source"]],
                            confidence=0.60,
                            recommended_action="정상 반복 결제(예: 추가 구매/교통 연속 태그)이면 무시하고, 중복이면 승인번호를 대조하세요.",
                            raw_evidence=[
                                _evidence_from_tx(a["raw"], a["norm"].kst_iso, "선행 거래"),
                                _evidence_from_tx(b["raw"], b["norm"].kst_iso, f"{diff_min:.1f}분 후 동일 채널 거래"),
                            ],
                        )
                    )
                else:
                    dup_ids.add(b["tx_id"])
                    issues.append(
                        IssueCandidate(
                            issue_id=f"spend-near-dup-{a['tx_id']}-{b['tx_id']}",
                            category="DUPLICATE_TRANSACTION",
                            severity=Severity.HIGH,
                            title=f"동일 가맹점·금액 근접 중복 후보 ({a['raw'].get('merchant')}, {int(a['amount']):,}원)",
                            description=(
                                f"{a['source']}({a['tx_id']})와 {b['source']}({b['tx_id']})가 "
                                f"{diff_min:.1f}분 간격으로 동일 금액·가맹점에 기록되었습니다."
                            ),
                            affected_date=b["norm"].kst_date,
                            sources=sorted({a["source"], b["source"]}),
                            confidence=0.88,
                            recommended_action="카드·현금·계좌이체·웹훅 간 이중 기록인지 원문을 대조하세요.",
                            raw_evidence=[
                                _evidence_from_tx(a["raw"], a["norm"].kst_iso, "기준 거래"),
                                _evidence_from_tx(b["raw"], b["norm"].kst_iso, f"{diff_min:.1f}분 차이 근접 거래"),
                            ],
                        )
                    )


    # 3. Installment Double-Counting Detection (full approval + monthly installment bills in same ledger)
    installment_double_ids: set[str] = set()
    full_installment_approvals = [
        it for it in enriched
        if it["tx_type"] == "approval"
        and it["tx_id"] not in zero_or_declined_ids
        and it["tx_id"] not in dup_ids
        and (it["installment_months"] or 0) > 1
        and it["installment_seq"] is None
    ]
    full_inst_by_id = {it["tx_id"]: it for it in full_installment_approvals}

    for item in enriched:
        is_inst_bill = item["tx_type"] in ("installment_bill", "installment_payment") or (
            item["installment_seq"] is not None and (item["installment_months"] or 0) > 1
        )
        if not is_inst_bill or item["tx_id"] in zero_or_declined_ids or item["tx_id"] in dup_ids:
            continue
        tx = item["raw"]
        parent = full_inst_by_id.get(str(tx.get("linked_tx_id") or ""))
        if parent is None and tx.get("approval_no"):
            for cand in full_installment_approvals:
                if cand["raw"].get("approval_no") == tx.get("approval_no"):
                    parent = cand
                    break
        if parent is None:
            for cand in full_installment_approvals:
                if (
                    cand["merchant_norm"] == item["merchant_norm"]
                    and cand["installment_months"] == item["installment_months"]
                    and cand["amount"] > item["amount"]
                ):
                    parent = cand
                    break
        if parent is not None:
            installment_double_ids.add(item["tx_id"])
            issues.append(
                IssueCandidate(
                    issue_id=f"spend-inst-double-{parent['tx_id']}-{item['tx_id']}",
                    category="INSTALLMENT_DOUBLE_COUNT",
                    severity=Severity.HIGH,
                    title=f"할부 원승인·월별 청구 이중계상 후보 ({tx.get('merchant')}, {int(item['amount']):,}원)",
                    description=(
                        f"할부 원승인({parent['tx_id']}, {int(parent['amount']):,}원, {parent['installment_months']}개월)과 "
                        f"월별 할부 청구({item['tx_id']}, {int(item['amount']):,}원)가 동시에 존재합니다."
                    ),
                    affected_date=item["norm"].kst_date,
                    sources=sorted({parent["source"], item["source"]}),
                    confidence=0.95,
                    recommended_action="원승인 기준 집계 시 월별 할부 청구분을 소비 합계에서 제외하세요.",
                    raw_evidence=[
                        _evidence_from_tx(parent["raw"], parent["norm"].kst_iso, "할부 원승인 전액"),
                        _evidence_from_tx(tx, item["norm"].kst_iso, f"할부 청구 {item['installment_seq'] or ''}회차"),
                    ],
                )
            )

    # 4. Approval vs Cancel/Refund Pairing (excluding dup_ids from approval pool)
    approvals_by_id = {
        it["tx_id"]: it for it in enriched
        if it["tx_type"] in ("approval", "cash_spend", "transfer", "recurring")
        and it["tx_id"] not in zero_or_declined_ids
        and it["tx_id"] not in dup_ids
        and it["tx_id"] not in unconverted_fx_ids
        and not it["is_card_bill"]
    }
    cancelled_or_refunded: dict[str, Decimal] = {}

    for item in enriched:
        if item["tx_type"] not in ("cancel", "refund"):
            continue
        tx = item["raw"]
        cancel_amt = abs(item["amount"])
        linked_id = tx.get("linked_tx_id")
        matched: dict[str, Any] | None = approvals_by_id.get(str(linked_id)) if linked_id else None

        if matched is None and tx.get("approval_no"):
            for cand in approvals_by_id.values():
                if cand["raw"].get("approval_no") == tx.get("approval_no"):
                    matched = cand
                    break

        # Fallback 1: exact amount match on same merchant
        if matched is None:
            for cand in approvals_by_id.values():
                rem = cand["amount"] - cancelled_or_refunded.get(cand["tx_id"], Decimal("0"))
                if cand["merchant_norm"] == item["merchant_norm"] and rem == cancel_amt:
                    matched = cand
                    break

        # Fallback 2: partial refund match on same merchant (0 < cancel_amt < remaining)
        if matched is None:
            for cand in approvals_by_id.values():
                rem = cand["amount"] - cancelled_or_refunded.get(cand["tx_id"], Decimal("0"))
                if cand["merchant_norm"] == item["merchant_norm"] and Decimal("0") < cancel_amt < rem:
                    if not (cand["dt"] and item["dt"]) or item["dt"] >= cand["dt"]:
                        matched = cand
                        break

        if matched is None:
            issues.append(
                IssueCandidate(
                    issue_id=f"spend-orphan-cancel-{item['tx_id']}",
                    category="ORPHAN_CANCEL_OR_REFUND",
                    severity=Severity.MID,
                    title=f"원거래 없는 취소/환불 후보 ({tx.get('merchant')}, {int(cancel_amt):,}원)",
                    description=(
                        f"취소/환불 거래({item['tx_id']})에 대응하는 원 승인 거래를 현재 기간 원장에서 찾지 못했습니다."
                    ),
                    affected_date=item["norm"].kst_date,
                    sources=[item["source"]],
                    confidence=0.85,
                    recommended_action="이전 기간 원승인 거래 존재 여부를 확인하세요(순소비 차감 시 주의).",
                    raw_evidence=[
                        _evidence_from_tx(tx, item["norm"].kst_iso, f"미매칭 {item['tx_type']} ({int(cancel_amt):,}원)")
                    ],
                )
            )
        else:
            prev_refund = cancelled_or_refunded.get(matched["tx_id"], Decimal("0"))
            new_total_refund = prev_refund + cancel_amt
            cancelled_or_refunded[matched["tx_id"]] = new_total_refund
            if new_total_refund < matched["amount"]:
                net = matched["amount"] - new_total_refund
                issues.append(
                    IssueCandidate(
                        issue_id=f"spend-partial-refund-{matched['tx_id']}-{item['tx_id']}",
                        category="PARTIAL_REFUND_DETECTED",
                        severity=Severity.LOW,
                        title=f"부분 환불 감지 ({tx.get('merchant')}, 순소비 {int(net):,}원)",
                        description=(
                            f"원승인 {int(matched['amount']):,}원 중 {int(new_total_refund):,}원이 환불되어 "
                            f"실제 순소비는 {int(net):,}원입니다."
                        ),
                        affected_date=item["norm"].kst_date,
                        sources=sorted({matched["source"], item["source"]}),
                        confidence=0.95,
                        recommended_action="소비 요약 원장이 원승인 전액이 아닌 순소비 기준으로 반영되었는지 확인하세요.",
                        raw_evidence=[
                            _evidence_from_tx(matched["raw"], matched["norm"].kst_iso, "원승인 거래"),
                            _evidence_from_tx(tx, item["norm"].kst_iso, "부분 환불 거래"),
                        ],
                    )
                )
            elif new_total_refund > matched["amount"]:
                issues.append(
                    IssueCandidate(
                        issue_id=f"spend-over-refund-{matched['tx_id']}-{item['tx_id']}",
                        category="OVER_REFUND_ANOMALY",
                        severity=Severity.HIGH,
                        title=f"환불액이 원승인액을 초과함 ({tx.get('merchant')})",
                        description=(
                            f"원승인({int(matched['amount']):,}원) 대비 누적 취소/환불({int(new_total_refund):,}원)이 더 큽니다."
                        ),
                        affected_date=item["norm"].kst_date,
                        sources=sorted({matched["source"], item["source"]}),
                        confidence=0.96,
                        recommended_action="중복 환불 기록 또는 다른 승인 건 오매칭 여부를 점검하세요.",
                        raw_evidence=[
                            _evidence_from_tx(matched["raw"], matched["norm"].kst_iso, "원승인"),
                            _evidence_from_tx(tx, item["norm"].kst_iso, "초과 환불"),
                        ],
                    )
                )

    # 5. Card Bill Payment vs. Actual Card Spending Double-Counting Detection
    card_purchases = [
        it for it in enriched
        if _is_card_source(it["source"])
        and it["tx_type"] in ("approval", "recurring")
        and it["tx_id"] not in zero_or_declined_ids
        and it["tx_id"] not in dup_ids
        and it["tx_id"] not in installment_double_ids
        and it["tx_id"] not in unconverted_fx_ids
    ]
    card_net_total = sum(
        (max(Decimal("0"), it["amount"] - cancelled_or_refunded.get(it["tx_id"], Decimal("0"))) for it in card_purchases),
        Decimal("0"),
    )

    card_bill_payments = [it for it in enriched if it["is_card_bill"] and it["amount"] > Decimal("0")]
    for bill in card_bill_payments:
        if card_purchases:
            issues.append(
                IssueCandidate(
                    issue_id=f"spend-cardbill-double-{bill['tx_id']}",
                    category="CARD_BILL_DOUBLE_COUNT",
                    severity=Severity.HIGH,
                    title=f"카드대금 납부와 개별 카드 소비 이중계상 후보 ({int(bill['amount']):,}원)",
                    description=(
                        f"계좌/현금 출금 '{bill['raw'].get('merchant') or bill['tx_id']}'({int(bill['amount']):,}원)은 "
                        f"이미 카드 원장에 개별 소비(순합계 {int(card_net_total):,}원, {len(card_purchases)}건)로 "
                        f"기록된 카드 사용액의 정산 이체일 가능성이 높습니다."
                    ),
                    affected_date=bill["norm"].kst_date,
                    sources=sorted({bill["source"], "card"}),
                    confidence=0.93,
                    recommended_action="카드대금 납부 건을 소비 통계에서 제외(정산 이체 분류)할지 검토하세요.",
                    raw_evidence=[
                        _evidence_from_tx(bill["raw"], bill["norm"].kst_iso, "카드대금 납부 후보"),
                        *[
                            _evidence_from_tx(cp["raw"], cp["norm"].kst_iso, "기존 카드 개별 소비")
                            for cp in card_purchases[:3]
                        ],
                    ],
                    details={
                        "card_bill_amount_krw": float(bill["amount"]),
                        "card_ledger_net_total_krw": float(card_net_total),
                        "card_purchase_count": len(card_purchases),
                    },
                )
            )

    # Compute net daily spending by KST date
    daily_net_spending: dict[str, Decimal] = {}
    for it in enriched:
        if (
            it["tx_id"] in zero_or_declined_ids
            or it["tx_id"] in dup_ids
            or it["tx_id"] in installment_double_ids
            or it["tx_id"] in unconverted_fx_ids
        ):
            continue
        if it["tx_type"] in ("cancel", "refund") or it["is_card_bill"]:
            continue
        kst_date = it["norm"].kst_date
        if not kst_date:
            continue
        net_amt = max(Decimal("0"), it["amount"] - cancelled_or_refunded.get(it["tx_id"], Decimal("0")))
        daily_net_spending[kst_date] = daily_net_spending.get(kst_date, Decimal("0")) + net_amt

    return {
        "issues": issues,
        "daily_net_spending_krw": {k: float(round(v, 2)) for k, v in sorted(daily_net_spending.items())},
        "summary": {
            "total_records": len(enriched),
            "zero_or_declined_count": len(zero_or_declined_ids),
            "duplicate_candidate_count": len(dup_ids),
            "installment_double_count": len(installment_double_ids),
            "card_bill_payment_count": len(card_bill_payments),
            "cancelled_or_refunded_approvals": len(cancelled_or_refunded),
            "unconverted_fx_count": len(unconverted_fx_ids),
        },
    }
