"""Generate property feasibility artifacts from JSON."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from .autofill import autofill
from .calc import calculate
from .checks import check
from .model import REVENUE_FIELDS, infer_revenue_kind, load_property
from .pdf import print_pdf
from .registry import parse_registry
from .render import render_html, render_incomplete


def _missing_inputs(data):
    meta = data.get("meta", {})
    revenue = data.get("operation", {}).get("revenue", {})
    kind = infer_revenue_kind(revenue, "hotel" if meta.get("asset_type") == "hotel" else "lease")
    missing = [label for key, label in (("asset_type", "자산유형"), ("scheme", "사업방식"))
               if meta.get(key) is None]
    if not data["site"].get("parcels"):
        missing.append("필지 및 토지 면적")
    if not data["building"].get("floors"):
        missing.append("층별 건물 현황")
    if data.get("acquisition", {}).get("price") is None:
        missing.append("매입가")
    if kind in REVENUE_FIELDS and any(revenue.get(key) is None for key in REVENUE_FIELDS[kind]):
        missing.append("운영 수입 가정")
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser(description="부동산 물건 타당성분석 자료표 생성")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--input", type=Path)
    inputs.add_argument("--address")
    parser.add_argument("--assumptions", type=Path)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--photo", type=Path)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-pdf", action="store_true")
    args = parser.parse_args(argv)
    if args.input and (args.assumptions or args.refresh):
        parser.error("--assumptions 및 --refresh는 --address와 함께 사용하세요.")

    try:
        source_path = args.input or args.assumptions
        input_dir = source_path.resolve().parent if source_path else Path.cwd()
        if args.address:
            assumptions = json.loads(args.assumptions.read_text(encoding="utf-8")) if args.assumptions else None
            data = autofill(args.address, assumptions, refresh=args.refresh)
        else:
            data = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("물건 입력은 JSON 객체여야 합니다.")
        if args.photo:
            data["site"]["photo"] = str(args.photo.resolve())
            data["site"].setdefault("source", {})["photo"] = "수기"
        registry_path = args.registry
        if registry_path is None and isinstance(data.get("registry"), str) and data["registry"]:
            registry_path = input_dir / data["registry"]
        summary = parse_registry(registry_path) if registry_path else None
        missing = _missing_inputs(data) if args.address else []
        if missing:
            report = render_incomplete(data, input_dir, summary, missing)
            result = {"status": "incomplete", "missing_inputs": missing}
        else:
            prop = load_property(data)
            prop.input_dir = input_dir
            prop.registry_summary = summary
            result = calculate(prop)
            warnings = check(prop, result)
            report = render_html(prop, result, warnings)
            result["warnings"] = warnings
            if prop.references:
                result["references"] = prop.references
        if args.address:
            result["property"] = {key: value for key, value in data.items() if key not in ("registry", "references")}
            result["references"] = data["references"]
        if summary is not None:
            result["registry"] = summary
        name = data.get("meta", {}).get("slug") or (args.input.stem if args.input else args.address)
        slug = re.sub(r"[^\w-]+", "-", name).strip("-_") or "property"
        repo = Path(__file__).resolve().parent.parent
        output = args.out or repo / "data_raw" / "feasibility" / "out" / slug
        output.mkdir(parents=True, exist_ok=True)
        html_path = output / "feasibility.html"
        html_path.write_text(report, encoding="utf-8")
        (output / "feasibility.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        if not args.no_pdf:
            print_pdf(html_path, output / "feasibility.pdf")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"자료표 생성 실패: {error}\n")
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
