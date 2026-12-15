"""Generate property feasibility artifacts from JSON."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from .autofill import autofill
from .calc import calculate
from .checks import check
from .heights import with_verified_heights
from .model import REVENUE_FIELDS, infer_revenue_kind, load_property
from .pdf import print_pdf
from .registry import parse_registry
from .render import render_html, render_incomplete
from .render_form import render_form
from .render_review import render_review
from .review import build_review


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
        missing.append("운영 수입 입력값")
    return missing


def generate(address=None, input_path=None, assumptions=None, registry=None, photo=None, refresh=False, out=None, pdf=True):
    """Generate the existing report and, for an address lookup, its review form."""
    if bool(address) == bool(input_path):
        raise ValueError("주소 또는 입력 파일을 하나만 지정하세요.")
    input_path = Path(input_path) if input_path else None
    source_path = input_path or (Path(assumptions) if isinstance(assumptions, (str, Path)) else None)
    input_dir = source_path.resolve().parent if source_path else Path.cwd()
    if address:
        if isinstance(assumptions, (str, Path)):
            assumptions = json.loads(Path(assumptions).read_text(encoding="utf-8"))
        data = autofill(address, assumptions, refresh=refresh)
    else:
        data = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("물건 입력은 JSON 객체여야 합니다.")
    if photo:
        data["site"]["photo"] = str(Path(photo).resolve())
        data["site"].setdefault("source", {})["photo"] = "수기"
    registry_path = Path(registry) if registry else None
    if registry_path is None and isinstance(data.get("registry"), str) and data["registry"]:
        registry_path = input_dir / data["registry"]
    summary = parse_registry(registry_path) if registry_path else None
    missing = _missing_inputs(data) if address else []
    warnings = []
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
    if address:
        result["property"] = with_verified_heights({
            key: value for key, value in data.items() if key not in ("registry", "references")
        })
        result["references"] = data["references"]
    if summary is not None:
        result["registry"] = summary
    name = data.get("meta", {}).get("slug") or (input_path.stem if input_path else address)
    slug = re.sub(r"[^\w-]+", "-", name).strip("-_") or "property"
    repo = Path(__file__).resolve().parent.parent
    output = Path(out) if out is not None else repo / "data_raw" / "feasibility" / "out" / slug
    output.mkdir(parents=True, exist_ok=True)
    html_path = output / "feasibility.html"
    html_path.write_text(report, encoding="utf-8")
    (output / "feasibility.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    pdf_inputs = [html_path]
    form_data = data
    if data["site"].get("photo"):
        form_data = {**data, "site": {**data["site"], "photo": str(input_dir / data["site"]["photo"])}}
    form_path = output / "form.html"
    form_path.write_text(render_form(form_data, None if missing else result, warnings, summary, address),
                         encoding="utf-8")
    if address:
        review = build_review(data, summary, None if missing else result, warnings, address=address)
        review_path = output / "review.html"
        review_path.write_text(render_review(review), encoding="utf-8")
        (output / "review.json").write_text(
            json.dumps(review, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        pdf_inputs.append(review_path)
    if pdf:
        for path in (*pdf_inputs, form_path):
            print_pdf(path, path.with_suffix(".pdf"))
    return output.resolve()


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
        output = generate(args.address, args.input, args.assumptions, args.registry, args.photo,
                          args.refresh, args.out, not args.no_pdf)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"자료표 생성 실패: {error}\n")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
