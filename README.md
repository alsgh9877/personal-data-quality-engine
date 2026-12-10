# Personal Data Quality Engine

개인 생활 데이터(소비·수면·활동·위치·출처 동기화 상태)를 **읽기 전용**으로 점검해 정합성 오류 *후보*를 원문 근거와 함께 보여 주는 Python 엔진입니다. 원본 데이터는 절대 수정하지 않으며(`read_only: true`, `auto_mutate_ledger: false`), 외부 네트워크·유료 API를 쓰지 않고, 런타임 의존성이 없습니다.

## 무엇을 점검하나

| 영역 | 점검 예 |
|---|---|
| 시간대 | UTC·외부 시각을 KST(+09:00)로 정규화하며 원본 시각 보존, 자정 경계로 날짜가 바뀌는 기록 표시 |
| 소비 | 승인번호 동일 중복, 부분 환불, 0원·거절 거래, 카드대금 납부와 개별 결제 이중계상 |
| 수면·활동·위치 | 기상일 기준 수면 귀속 불일치, 자정을 넘는 활동 구간, 불가능한 위치 이동 속도 |
| 일일 요약 대조 | 원시 기록 합계와 일일 요약 값 불일치, 이동 거리는 있는데 걸음 0 같은 교차 이상 |
| 출처 신선도 | 출처별 마지막 동기화 시각 기준 FRESH / DELAYED / STALE / NEVER_SYNCED |
| 관측 상태 | 정상·실제 0·미수집·누락·오류를 구분(미수집을 0으로 취급하지 않음) |

## 설치·실행

Python 3.11 이상.

```bash
pip install .
personal-data-quality fixtures/synthetic_bundle.json --format markdown
personal-data-quality fixtures/synthetic_bundle.json --format json --output report.json
personal-data-quality fixtures/synthetic_bundle.json --format dashboard-card
```

출력 경로가 입력 파일과 같으면 덮어쓰기를 거부합니다(종료 코드 2).

```python
from personal_data_quality.engine import PersonalDataQualityEngine
report = PersonalDataQualityEngine().run(bundle, as_of_kst="2026-12-10T02:16:17+09:00")
```

입력 번들 형식과 출력 형식(일일 브리핑 블록·대시보드 품질 카드·제어 스냅숏 패치)은 [`docs/INTERFACES.md`](docs/INTERFACES.md)에 있습니다. `api_hub_status` 입력은 선택이며 [personal-api-hub](https://github.com/alsgh9877/personal-api-hub)의 `status()` 형식과 호환됩니다.

## 테스트

```bash
pip install pytest
python -m pytest -q   # 7 passed
```

`fixtures/synthetic_bundle.json`과 테스트 데이터는 모두 합성 데이터입니다(실제 거래·위치·건강 정보 없음). 자기 데이터로 만든 번들과 결과 파일은 공개 저장소에 올리지 마십시오.

## 라이선스

MIT — `LICENSE` 참조.
