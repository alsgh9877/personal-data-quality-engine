"""CLI entrypoint for Personal Data Quality & Reconciliation Engine."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .engine import PersonalDataQualityEngine


def _is_same_path(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Personal Data Quality & Reconciliation Engine (Read-Only)")
    parser.add_argument("input_json", type=Path, help="합성 또는 읽기 전용 입력 번들 JSON 경로")
    parser.add_argument("--as-of", dest="as_of_kst", help="기준 시각 (KST ISO-8601)")
    parser.add_argument("--format", choices=("json", "markdown", "dashboard-card"), default="json")
    parser.add_argument("--output", type=Path, help="결과 저장 경로(지정하지 않으면 stdout)")
    args = parser.parse_args(argv)

    if args.output and _is_same_path(args.output, args.input_json):
        print(
            f"오류: 출력 경로({args.output})가 원본 입력 경로({args.input_json})와 동일하여 덮어쓰기가 차단되었습니다.",
            file=sys.stderr,
        )
        return 2

    bundle = json.loads(args.input_json.read_text(encoding="utf-8-sig"))
    report = PersonalDataQualityEngine().run(bundle, as_of_kst=args.as_of_kst)

    if args.format == "markdown":
        rendered = report["integrations"]["life_analytics_briefing"]["markdown"]
    elif args.format == "dashboard-card":
        rendered = json.dumps(report["integrations"]["unified_dashboard_v2_card"], ensure_ascii=False, indent=2)
    else:
        rendered = json.dumps(report, ensure_ascii=False, indent=2)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
