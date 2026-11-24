#!/usr/bin/env python3
"""Run the tenant matcher with real project data and disclosed mockups."""

import argparse
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MATCHER = ROOT / "viz" / "plugins" / "tenant-matcher.js"
MOCKUP_FILES = {
    "demand_fit": ROOT / "data_raw" / "mockup" / "namyangju_dasan_demand.json",
    "supply_gap": ROOT / "data_raw" / "mockup" / "namyangju_dasan_supply.json",
    "trend": ROOT / "data_raw" / "mockup" / "category_trend.json",
}
def load_json(path):
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 파싱 실패: {path}: {exc}") from exc


def unpack_mockup(document, field):
    if document is None:
        return None
    if document.get("marker") != "mockup":
        raise ValueError(f"목업 marker 누락: axis={document.get('axis', 'unknown')}")
    categories = document.get("categories")
    if not isinstance(categories, dict):
        raise ValueError(f"목업 categories 형식 오류: axis={document.get('axis')}")
    unpacked = {}
    for category, item in categories.items():
        if not isinstance(item, dict) or item.get("marker") != "mockup":
            raise ValueError(f"업종 목업 marker 누락: {category}")
        if not item.get("basis"):
            raise ValueError(f"업종 목업 basis 누락: {category}")
        unpacked[category] = item.get(field)
    return unpacked


def mockup_axis_detail(document, category, field, input_label):
    """Return one category's disclosed mockup input without inventing a fallback."""
    categories = document.get("categories") if isinstance(document, dict) else None
    item = categories.get(category) if isinstance(categories, dict) else None
    value = item.get(field) if isinstance(item, dict) else None
    if value is None:
        return {"input": None, "input_label": "데이터 없음", "source_type": "missing"}
    return {
        "input": value,
        "input_label": input_label(value),
        "basis": item["basis"],
        "source_type": "mockup",
    }


def axis_detail_for(category, project, documents):
    demand = mockup_axis_detail(
        documents["demand_fit"], category, "value",
        lambda value: f"배후수요 적합도 {value}",
    )
    supply_document = documents["supply_gap"]
    radius = supply_document.get("radius_m", 500) if isinstance(supply_document, dict) else 500
    supply = mockup_axis_detail(
        supply_document, category, "count",
        lambda value: f"반경 {radius}m 내 {value}개",
    )
    trend_labels = {"up": "상승", "flat": "보합", "down": "하락"}
    trend = mockup_axis_detail(
        documents["trend"], category, "value",
        lambda value: trend_labels.get(value, str(value)),
    )

    tenants = project.get("existing_tenants")
    if isinstance(tenants, list):
        same_count = sum(tenant == category for tenant in tenants)
        building = {
            "input": None,
            "input_label": (
                f"건물 내 동일업종 {same_count}개 — 자기잠식"
                if same_count else "건물 내 동일업종 없음"
            ),
            "basis": "프로젝트 호실 데이터",
            "source_type": "real",
        }
    else:
        building = {"input": None, "input_label": "데이터 없음", "source_type": "missing"}

    return {
        "demand_fit": demand,
        "supply_gap": supply,
        "building_synergy": building,
        "trend": trend,
    }


def run_matcher(project, units, context):
    runner = r"""
const fs = require('fs');
const vm = require('vm');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
const sandbox = {window: {}, console};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox, {filename: process.argv[1]});
const matcher = sandbox.window.TenantMatcher;
const output = payload.units.map(unit => {
  const matched = matcher.match(payload.project, unit, payload.context);
  matched.ranked.forEach(item => {
    const category = item.category;
    const demand = payload.context.demand && payload.context.demand[category];
    const count = payload.context.supply && payload.context.supply[category];
    const tenants = payload.project.existing_tenants;
    const sameCount = Array.isArray(tenants)
      ? tenants.filter(tenant => tenant === category).length : null;
    const trend = payload.context.trend && payload.context.trend[category];
    const features = {
      demand_fit: typeof demand === 'number' ? demand : null,
      supply_gap: typeof count === 'number' ? Math.max(0, Math.min(1, 1 - count / 10)) : null,
      building_synergy: sameCount == null ? null : (sameCount > 0
        ? Math.max(0, Math.min(1, 0.5 - sameCount * 0.25)) : 0.65),
      trend: trend === 'up' ? 1 : (trend === 'flat' ? 0.5 : (trend === 'down' ? 0 : null)),
    };
    item.raw = matcher.computeScore(features).raw;
  });
  return matched;
});
process.stdout.write(JSON.stringify({results: output, weights: matcher.WEIGHTS}));
"""
    payload = json.dumps(
        {"project": project, "units": units, "context": context},
        ensure_ascii=False,
    )
    try:
        completed = subprocess.run(
            ["node", "-e", runner, str(MATCHER)],
            input=payload,
            text=True,
            capture_output=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("node 실행 파일을 찾을 수 없습니다") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        raise RuntimeError(f"tenant-matcher.js 실행 실패: {detail}") from exc
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("tenant-matcher.js 출력이 올바른 JSON이 아닙니다") from exc


def source_record(axis, document, path):
    if document is None:
        return {"type": "missing", "file": str(path.relative_to(ROOT)), "marker": None,
                "badge": "[미확보]"}
    return {
        "type": "mockup",
        "file": str(path.relative_to(ROOT)),
        "marker": document["marker"],
        "badge": "[목업]",
        "basis": document.get("basis"),
        "limitation": document.get("limitation"),
    }


def summarize(results, measured=False):
    judgments = {}
    judgment_variants = {}
    for result in results:
        for item in result["ranked"]:
            category = item["category"]
            judgment = item["cross_judgment"]
            judgments.setdefault(category, judgment)
            judgment_variants.setdefault(category, set()).add(judgment)

    for category, variants in sorted(judgment_variants.items()):
        if len(variants) > 1:
            print(
                f"경고: 업종 '{category}'의 cross_judgment가 호실마다 다릅니다: "
                f"{', '.join(sorted(variants))}",
                file=sys.stderr,
            )

    opportunities = sorted(
        category for category, value in judgments.items() if value == "opportunity"
    )
    traps = sorted(category for category, value in judgments.items() if value == "trap")
    saturated = sorted(category for category, value in judgments.items() if value == "saturated")
    return {
        "opportunity_categories": opportunities,
        "trap_categories": traps,
        "saturated_categories": saturated,
        "note": ("배후수요가 없어 수요와 공급을 교차 판정할 수 없습니다." if measured else
            "목업 가정상 세탁·펫은 공급 공백 후보이며, 포화 업종은 추가 입점보다 차별화 또는 "
            "대체 구성을 우선 검토해야 한다. 이는 현장 조사 결과가 아닌 상권활성화 시나리오다."
        ),
    }


def parse_args():
    parser = argparse.ArgumentParser(description="현대디포레 4축 업종 매칭 시나리오")
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--out", default=ROOT / "scenario_result.json", type=Path)
    return parser.parse_args()


def observed_supply(observed):
    stores_path = ROOT / observed["stores_file"]
    stores = load_json(stores_path)
    vacancy = load_json(ROOT / observed["vacancy_source"])
    index = load_json(stores_path.parent.parent / "index.json")
    if not isinstance(stores, list) or not isinstance(vacancy, dict) or not isinstance(index, dict):
        return None
    building = next((row for row in index.get("buildings", [])
                     if str(row.get("mgmBldrgstPk")) == stores_path.parent.name), None)
    if building is None or building.get("errors") or vacancy.get("errors") or index.get("errors"):
        return None
    distribution = Counter(row["indsSclsNm"] for row in stores if row.get("indsSclsNm"))
    return {category: sum(distribution[label] for label in labels)
            for category, labels in observed["store_categories"].items()}


def main():
    args = parse_args()
    project_path = args.project if args.project.is_absolute() else ROOT / args.project
    out_path = args.out if args.out.is_absolute() else ROOT / args.out
    project = load_json(project_path)
    if project is None:
        raise FileNotFoundError(f"프로젝트 파일 없음: {project_path}")

    observed = project.get("observed_vacancy")
    measured = observed is not None
    if measured:
        vacant = load_json(project_path.parent / observed["units_file"])
        if not isinstance(vacant, list):
            raise ValueError("실측 호실 목록이 누락됐습니다.")
        supply = observed_supply(observed)
        context = {"demand": None, "supply": supply, "trend": None}
        axis_sources = {axis: {"type": "missing"} for axis in
                        ("demand_fit", "supply_gap", "building_synergy", "trend")}
        if supply is not None:
            axis_sources["supply_gap"] = {
                "type": "real", "file": observed["stores_file"],
                "basis": "소상공인 상가정보의 건물 내 업종 분포",
            }
        real_axes = [axis for axis, source in axis_sources.items() if source["type"] == "real"]
        available_axes = real_axes
    else:
        documents = {axis: load_json(path) for axis, path in MOCKUP_FILES.items()}
        context = {
            "demand": unpack_mockup(documents["demand_fit"], "value"),
            "supply": unpack_mockup(documents["supply_gap"], "count"),
            "trend": unpack_mockup(documents["trend"], "value"),
        }
        vacant = [unit for unit in project.get("units", []) if unit.get("status") == "vacant"]
        axis_sources = {axis: source_record(axis, documents[axis], path)
                        for axis, path in MOCKUP_FILES.items()}
        axis_sources["building_synergy"] = {
            "type": "real", "source": "project.json units", "marker": None, "badge": "[실데이터]"
        }
        axis_sources["trend"] = axis_sources.pop("trend")
        real_axes = ["building_synergy"] if isinstance(project.get("existing_tenants"), list) else []
        available_axes = real_axes + [axis for axis, doc in documents.items() if doc is not None]
    js_output = run_matcher(project, vacant, context)
    weights = js_output["weights"]
    confidence_real = round(sum(weights[axis] for axis in real_axes), 2)
    confidence_with_mockup = round(sum(weights[axis] for axis in set(available_axes)), 2)

    units = []
    by_id = {unit.get("unit_id"): unit for unit in vacant}
    for matched in js_output["results"]:
        unit = by_id.get(matched.get("unit_id"), {})
        for item in matched["ranked"]:
            if measured:
                item["axis_detail"] = {
                    axis: {"input": None, "input_label": "데이터 없음", "source_type": "missing"}
                    for axis in axis_sources
                }
                count = (context["supply"] or {}).get(item["category"])
                if count is not None:
                    item["axis_detail"]["supply_gap"] = {
                        "input": count, "input_label": f"건물 내 대응 업소 {count}곳",
                        "basis": axis_sources["supply_gap"]["basis"], "source_type": "real",
                    }
                    for driver in item["top_drivers"]:
                        if driver["text"] == "인근 공급 공백":
                            driver["text"] = "건물 내 공급 분포"
            else:
                item["axis_detail"] = axis_detail_for(item["category"], project, documents)
        counts = Counter(item.get("cross_judgment") for item in matched["ranked"])
        units.append({
            "unit_id": matched.get("unit_id"),
            "area_m2": unit.get("area_m2"),
            "floor": unit.get("floor"),
            "ranked": matched["ranked"],
            "excluded": matched["excluded"],
            "cross_judgment_counts": dict(counts),
        })
        if measured:
            units[-1].update({field: unit.get(field) for field in ("purpose", "floor_status", "vacancy_status")})

    result = {
        "project": {key: project.get(key) for key in ("name", "address", "location")},
        "axis_sources": axis_sources,
        "confidence_real": confidence_real,
        "score_formula": "score = round(clamp01((raw+1)/2)*100)",
        "units": units,
        "activation_summary": summarize(js_output["results"], measured=measured),
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
    }
    if measured:
        result.update({
            "units_are_sample": False,
            "fetched_at": observed["fetched_at"],
            "sources": observed["sources"],
            "disclaimer": (
                "후보 층의 실제 등재 호실입니다. 개별 호실의 공실 여부는 확인되지 않았습니다. "
                "추천은 건물 내 업종 분포와 확인 가능한 층·면적 조건을 바탕으로 한 검토 순서입니다."
            ),
        })
    else:
        result["confidence_with_mockup"] = confidence_with_mockup
        result["disclaimer"] = (
            "A/B/D축은 목업 가정치이며 실데이터가 아니다. 현대디포레 정확 소재지와 현장 상권 "
            "데이터 확인 후 교체해야 하며, 목업은 confidence_real을 높이지 않는다."
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    unit_label = "후보 층 실측 호실" if measured else "공실"
    print(f"프로젝트: {project.get('name')} / {unit_label} {len(units)}개")
    if measured:
        print("데이터 없음: " + ", ".join(axis for axis, source in axis_sources.items() if source["type"] == "missing"))
        print(f"추천 산출 호실: {sum(bool(unit['ranked']) for unit in units)}개")
    else:
        print("경고: A축 배후수요, B축 공급포화, D축 업종추세는 모두 [목업] 가정치입니다.")
        print(f"신뢰도: 실데이터만 {confidence_real:.2f} / 목업 포함 {confidence_with_mockup:.2f}")
    for unit in units:
        top = ", ".join(f"{item['category']}({item['score']})" for item in unit["ranked"][:3])
        print(f"- {unit['unit_id']}호 ({unit['floor']}층, {unit['area_m2']}㎡) Top3: {top or '추천 없음'}")
    print(f"결과 저장: {out_path}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        raise SystemExit(1)
