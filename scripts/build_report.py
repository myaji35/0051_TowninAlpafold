#!/usr/bin/env python3
"""규칙 기반 상권 요약 리포트 생성기 (scenario_result.json -> HTML -> PDF)."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import quote


CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
ALLOWED_COLORS = {"#00529B", "#5BC0EB", "#FED766", "#C9485B"}
JUDGMENT_LABELS = {"opportunity": "기회", "trap": "함정", "saturated": "포화"}
AXIS_LABELS = {
    "demand_fit": "배후수요",
    "supply_gap": "공급",
    "building_synergy": "건물 적합성",
    "trend": "업종 추세",
}

# 리포트 공개 범위
# ----------------
# 이 파일은 의도적으로 scenario_result의 일부만 렌더링한다. 다음 값들은 입력에
# 존재하더라도 요약본 HTML에 넣지 않는다.
#
# * axis_contributions
# * axis_detail의 basis와 원본 input_label
# * excluded의 reasons와 warnings
# * 대표 호실 이외 호실의 추천 순위
#
# 이는 누락이 아니라 $10 이하 요약본과 별도 상세본 사이의 상품 경계다. 차트에
# 필요한 demand_fit.input 및 supply_gap.input은 좌표 계산에만 사용하고 본문이나
# 툴팁에 원본 상세값으로 공개하지 않는다. SVG의 title도 요약 차트 해석에 필요한
# 최소 정보만 담는다.


def esc(value: object) -> str:
    if value is None or value == "":
        return "데이터 없음"
    return html.escape(str(value))


def clamp01(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or math.isnan(value):
        return None
    return max(0.0, min(1.0, float(value)))


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"입력 파일을 읽을 수 없습니다: {path} ({exc})") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"JSON 최상위 값은 객체여야 합니다: {path}")
    return value


def normalized(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def find_project_file(input_path: Path, project: dict, explicit: Path | None) -> Path | None:
    if explicit:
        return explicit if explicit.exists() else None
    wanted = normalized(str(project.get("name") or project.get("project_id") or ""))
    roots = [input_path.parent / "projects", Path.cwd() / "projects"]
    for root in roots:
        if not root.is_dir():
            continue
        candidates = list(root.glob("*/project.json"))
        for candidate in candidates:
            if normalized(candidate.parent.name) == wanted:
                return candidate
        for candidate in candidates:
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            names = (data.get("name"), data.get("project_id"))
            if wanted and any(normalized(str(name or "")) == wanted for name in names):
                return candidate
    return None


def has_sample_units(result: dict, project_data: dict | None) -> bool:
    if result.get("units_are_sample"):
        return True
    units = (project_data or {}).get("units", [])
    return any(isinstance(unit, dict) and "_sample_note" in unit for unit in units)


def representative_unit(units: list[dict]) -> dict | None:
    usable = [u for u in units if isinstance(u, dict) and isinstance(u.get("area_m2"), (int, float))]
    if not usable:
        return units[0] if units else None
    ordered = sorted(usable, key=lambda unit: (unit["area_m2"], str(unit.get("unit_id", ""))))
    # 짝수일 때 통계적 중앙값에 가장 가까운 실제 호실을 택하며 동률이면 작은 면적을 택한다.
    middle = (ordered[(len(ordered) - 1) // 2]["area_m2"] + ordered[len(ordered) // 2]["area_m2"]) / 2
    return min(ordered, key=lambda unit: (abs(unit["area_m2"] - middle), unit["area_m2"]))


def union_points(units: list[dict]) -> list[dict]:
    """전 호실 ranked 합집합. 같은 업종은 최고 점수 항목을 대표점으로 쓴다."""
    by_category: dict[str, dict] = {}
    for unit in units:
        for item in unit.get("ranked", []):
            category = item.get("category")
            if not category:
                continue
            previous = by_category.get(category)
            if previous is None or item.get("score", 0) > previous.get("score", 0):
                by_category[category] = item
    return sorted(by_category.values(), key=lambda item: (-item.get("score", 0), item.get("category", "")))


def point_values(item: dict) -> tuple[float, float, int | float] | None:
    detail = item.get("axis_detail") or {}
    demand = clamp01((detail.get("demand_fit") or {}).get("input"))
    count = (detail.get("supply_gap") or {}).get("input")
    if demand is None or not isinstance(count, (int, float)) or isinstance(count, bool):
        return None
    gap = clamp01(1 - float(count) / 10)
    return (gap, demand, count) if gap is not None else None


def judgment(demand: float, gap: float) -> str:
    # viz/plugins/supply-demand-quadrant.js와 동일: 좌측 전체 포화, 우상 기회, 우하 함정.
    if gap < 0.5:
        return "saturated"
    return "opportunity" if demand >= 0.5 else "trap"


def quadrant_svg(items: list[dict]) -> tuple[str, dict[str, list[str]]]:
    points: list[tuple[dict, float, float, int | float, str]] = []
    groups = {key: [] for key in JUDGMENT_LABELS}
    for item in items:
        values = point_values(item)
        if values is None:
            continue
        gap, demand, count = values
        kind = judgment(demand, gap)
        points.append((item, gap, demand, count, kind))
        groups[kind].append(str(item.get("category")))
    parts = [
        '<svg class="quadrant" viewBox="0 0 520 520" role="img" '
        'aria-label="업종별 공급 공백과 배후 수요 사분면">',
        '<!-- 규칙 출처: viz/plugins/supply-demand-quadrant.js (ISS-416). '
        'X=clamp01(1-count/10), Y=demand_fit, 경계=0.5 -->',
        '<rect x="54" y="28" width="208" height="416" fill="#f2f3f5"/>',
        '<rect x="262" y="28" width="208" height="208" fill="#e9f6ec"/>',
        '<rect x="262" y="236" width="208" height="208" fill="#fdeceb"/>',
        '<rect x="54" y="28" width="416" height="416" fill="none" stroke="#e3e6ea"/>',
        '<path d="M262 28V444 M54 236H470" stroke="#687386" stroke-dasharray="4 4"/>',
        '<g class="qlabel"><text x="66" y="50">포화</text><text x="274" y="50" fill="#00529B">기회</text>',
        '<text x="274" y="258" fill="#C9485B">함정</text></g>',
        '<g class="ticks"><text x="54" y="466">0.0</text><text x="262" y="466">0.5</text>',
        '<text x="470" y="466">1.0</text><text x="45" y="448">0.0</text>',
        '<text x="45" y="240">0.5</text><text x="45" y="32">1.0</text></g>',
        '<text class="axis" x="262" y="494">공급 공백 정규화값 →</text>',
        '<text class="axis" x="15" y="236" transform="rotate(-90 15 236)">배후 수요 →</text>',
    ]
    occupied: list[tuple[float, float]] = []
    for item, gap, demand, count, kind in points:
        x, y = 54 + gap * 416, 444 - demand * 416
        score = item.get("score", 0) if isinstance(item.get("score"), (int, float)) else 0
        radius = 5 + max(0, min(1, (score - 40) / 50)) * 6
        color = (item.get("grade") or {}).get("color")
        color = color if color in ALLOWED_COLORS else "#C9485B"
        label_y = y + 4
        while any(abs(px - x) < 58 and abs(py - label_y) < 14 for px, py in occupied) and label_y - y < 46:
            label_y += 14
        occupied.append((x, label_y))
        category = esc(item.get("category"))
        anchor, label_x = ("end", x - radius - 4) if x + radius + 4 + len(category) * 12 > 472 else ("start", x + radius + 4)
        parts.append(
            f'<g aria-label="{category}, {JUDGMENT_LABELS[kind]}"><title>{category} / 점수 '
            f'{score:g} / 판정 {JUDGMENT_LABELS[kind]}</title>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}" fill="{color}" stroke="#fff" stroke-width="2"/>'
            f'<text class="point-label" x="{label_x:.1f}" y="{label_y:.1f}" text-anchor="{anchor}">{category}</text></g>'
        )
    parts.append("</svg>")
    return "".join(parts), groups


def source_table(axis_sources: dict) -> str:
    rows = []
    for key in ("demand_fit", "supply_gap", "building_synergy", "trend"):
        source = axis_sources.get(key) or {}
        source_type = source.get("type", "missing")
        state = "실데이터" if source_type == "real" else "목업" if source_type == "mockup" else "데이터 없음"
        badge_class = "real" if source_type == "real" else "mock" if source_type == "mockup" else "missing"
        origin = source.get("source") or source.get("file") or "데이터 없음"
        rows.append(f'<tr><th>{esc(AXIS_LABELS[key])}</th><td><span class="badge {badge_class}">{state}</span></td><td>{esc(origin)}</td></tr>')
    return "".join(rows)


def build_html(data: dict, project_data: dict | None, sample: bool, generated: dt.date) -> str:
    project = data.get("project") or {}
    location = project.get("location") or {}
    units = [unit for unit in data.get("units", []) if isinstance(unit, dict)]
    representative = representative_unit(units)
    points = union_points(units)
    svg, groups = quadrant_svg(points)
    confidence = data.get("confidence_real")
    confidence_number = float(confidence) if isinstance(confidence, (int, float)) else 0.0
    low_confidence = confidence_number < 0.5
    warning = (
        f'<div class="sale-warning">⚠ 본 리포트는 배후수요·공급 데이터가 확보되지 않은 상태에서 생성된 '
        f'<strong>참고용</strong>입니다. (신뢰도 {confidence_number:.2f})<br>'
        '유료 판매 기준(신뢰도 0.5 이상)에 미달합니다.</div>' if low_confidence else ""
    )
    sample_warning = '<div class="sample-warning">호실 정보는 예시이며 실측값이 아님</div>' if sample else ""
    project_overview = (project_data or {}).get("overview") or {}
    usage = project_overview.get("building_type") or project.get("building_type")
    ranked = (representative or {}).get("ranked", [])[:3]
    recommendation_rows = "".join(
        f'<tr><td>{index}</td><th>{esc(item.get("category"))}</th><td>{esc(item.get("score"))}</td>'
        f'<td><span class="grade" style="border-color:{esc((item.get("grade") or {}).get("color"))}">'
        f'{esc((item.get("grade") or {}).get("label"))}</span></td><td>{esc(JUDGMENT_LABELS.get(item.get("cross_judgment"), item.get("cross_judgment")))}</td></tr>'
        for index, item in enumerate(ranked, 1)
    ) or '<tr><td colspan="5">데이터 없음</td></tr>'
    summary_cards = "".join(
        f'<div class="summary-card {kind}"><b>{label} {len(groups[kind])}개</b><span>{esc(", ".join(groups[kind]) or "없음")}</span></div>'
        for kind, label in JUDGMENT_LABELS.items()
    )
    name = esc(project.get("name"))
    address = esc(location.get("refined_address") or project.get("address"))
    coordinates = "데이터 없음"
    if location.get("lat") is not None and location.get("lon") is not None:
        coordinates = f'{location["lat"]:.6f}, {location["lon"]:.6f}'
    generated_text = generated.strftime("%Y년 %m월 %d일")
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>상권 요약 리포트 - {name}</title>
<style>
@page {{ size:A4; margin:12mm 14mm; }}
*,*::before,*::after{{box-sizing:border-box;-webkit-print-color-adjust:exact!important;print-color-adjust:exact!important}}
:root{{--blue:#16325C;--real:#00529B;--high:#5BC0EB;--medium:#FED766;--low:#C9485B;--line:#e3e6ea;--text:#202936;--muted:#687386}}
html,body{{margin:0;line-height:1.45;letter-spacing:.02em;font-family:"Apple SD Gothic Neo","Noto Sans KR",Arial,sans-serif;color:var(--text)}}
body{{counter-reset:page}} h1{{font-size:22px;margin:0 0 14px}} h2{{font-size:16px;color:var(--blue);margin:0 0 10px}} h3{{font-size:13px;margin:0 0 8px}} p,li{{font-size:11px}} table{{width:100%;border-collapse:collapse;font-size:10.5px}} th,td{{padding:5px 7px;border:1px solid var(--line);text-align:left;vertical-align:middle}} th{{background:#f2f3f5}}
.cover{{background-color:#16325C!important;min-height:250mm;padding:28mm 20mm;position:relative;page-break-after:always}} .cover *{{color:#fff!important}} .cover .eyebrow{{font-size:12px;letter-spacing:.18em;margin-bottom:26mm}} .cover h1{{font-size:30px;margin-bottom:8px}} .cover .name{{font-size:22px;font-weight:700;margin:0}} .cover .address{{font-size:12px;margin-top:8px;opacity:.9}} .cover .date{{position:absolute;left:20mm;bottom:28mm;font-size:11px}}
.sale-warning{{border:2px solid var(--low);background:#fdeceb;padding:10px 12px;font-size:11px;margin:12px 0;color:#6b2130}} .cover .sale-warning{{position:absolute;left:20mm;right:20mm;bottom:48mm;background:#C9485B!important;border-color:#fff;color:#fff!important}} .sample-warning{{border-left:4px solid var(--medium);background:#fff8d9;padding:8px 10px;font-size:11px;margin:10px 0}}
.page{{position:relative;min-height:257mm;padding-bottom:10mm}} .page-break{{page-break-before:always}} .page-number{{position:absolute;bottom:0;right:0;color:var(--muted);font-size:9px}}
.section{{margin:0 0 14px;break-inside:avoid}} .grid{{display:grid;grid-template-columns:1fr 1fr;gap:12px}} .panel{{border:1px solid var(--line);padding:11px;border-radius:5px}} .facts{{display:grid;grid-template-columns:1fr 1fr;gap:0}} .fact{{padding:7px;border-bottom:1px solid var(--line)}} .fact b{{display:block;color:var(--muted);font-size:9px}} .fact span{{font-size:11px}}
.badge{{display:inline-block;padding:2px 6px;border-radius:10px;font-size:9px;font-weight:700}} .badge.real{{background:#e7f2fb;color:#00529B}} .badge.mock{{background:#fff4c4;color:#685400}} .badge.missing{{background:#f2f3f5;color:#687386}}
.quadrant{{width:100%;max-height:132mm;display:block}} .quadrant text{{font-family:inherit;fill:#687386;font-size:11px}} .quadrant .qlabel text,.point-label{{font-weight:700}} .quadrant .axis{{fill:#202936;text-anchor:middle;font-size:12px;font-weight:700}} .quadrant .ticks text{{text-anchor:middle;font-size:10px}} .quadrant .ticks text:nth-child(n+4){{text-anchor:end}}
.summary-row{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}} .summary-card{{padding:8px;border:1px solid var(--line);border-top:4px solid #e3e6ea;min-height:58px}} .summary-card.opportunity{{border-top-color:#5BC0EB}} .summary-card.trap{{border-top-color:#C9485B}} .summary-card.saturated{{border-top-color:#687386}} .summary-card b,.summary-card span{{display:block;font-size:10px}} .summary-card span{{margin-top:4px;color:var(--muted)}}
.grade{{padding:2px 6px;border-left:4px solid}} .fineprint{{font-size:9px;color:var(--muted)}} .detail-table strong{{color:var(--blue)}}
</style></head><body>
<section class="cover"><div class="eyebrow">COMMERCIAL DISTRICT BRIEF</div><h1>상권 요약 리포트</h1><p class="name">{name}</p><p class="address">{address}</p>{warning}<p class="date">생성일 {generated_text}</p></section>
<main class="page">
{warning}{sample_warning}
<section class="section"><h2>1. 물건 개요</h2><div class="panel facts">
<div class="fact"><b>물건명</b><span>{name}</span></div><div class="fact"><b>공실 호실 수</b><span>{len(units)}개</span></div>
<div class="fact"><b>주소</b><span>{address}</span></div><div class="fact"><b>좌표</b><span>{coordinates}</span></div>
<div class="fact"><b>용도</b><span>{esc(usage)}</span></div><div class="fact"><b>물건 데이터</b><span class="badge real">실데이터</span></div>
</div></section>
<section class="section"><h2>2. 수급 사분면</h2><div class="panel">{svg}</div><p class="fineprint">전 호실의 배제되지 않은 업종 합집합 기준. X=1−반경 업소수/10(0~1 제한), Y=배후수요 적합도, 경계값 0.5.</p></section>
<div class="page-number">2</div></main>
<main class="page page-break">
<section class="section"><h2>3. 상권 판정 요약</h2><div class="summary-row">{summary_cards}</div></section>
<section class="section"><h2>4. 대표 호실 추천 Top 3</h2><p>공실 면적 중앙값 기준 대표 호실: <strong>{esc((representative or {}).get("unit_id"))}호</strong> · {esc((representative or {}).get("floor"))}층 · {esc((representative or {}).get("area_m2"))}㎡</p>
<table><thead><tr><th>순위</th><th>업종</th><th>점수</th><th>등급</th><th>판정</th></tr></thead><tbody>{recommendation_rows}</tbody></table></section>
<section class="section"><h2>5. 신뢰도와 데이터 출처</h2><div class="panel"><h3>실데이터 신뢰도 {confidence_number:.2f}</h3><p>실데이터가 확보된 평가축의 비중입니다. 목업을 포함한 완성도와 구분하여 해석해야 합니다.</p></div>
<table><thead><tr><th>평가축</th><th>상태</th><th>출처</th></tr></thead><tbody>{source_table(data.get("axis_sources") or {})}</tbody></table></section>
<section class="section"><h2>6. 상세 리포트 안내</h2><table class="detail-table"><thead><tr><th>항목</th><th>요약본(본 리포트)</th><th>상세 리포트</th></tr></thead><tbody>
<tr><th>수급 사분면</th><td>✓</td><td>✓</td></tr><tr><th>상권 판정</th><td>✓</td><td>✓</td></tr>
<tr><th>호실별 추천</th><td>대표 1개</td><td><strong>전 호실</strong></td></tr><tr><th>추천 근거 4단계</th><td>—</td><td><strong>✓ (축별 기여도·원본값·계산식)</strong></td></tr>
<tr><th>물리조건 배제 사유</th><td>—</td><td><strong>✓</strong></td></tr><tr><th>반경 업종별 업소수</th><td>—</td><td><strong>✓</strong></td></tr>
</tbody></table><p><strong>상세 리포트는 별도 문의</strong></p></section>
<p class="fineprint">본 자료는 입점 검토를 돕는 요약 정보이며 수익을 보장하지 않습니다. 현장 조사와 계약 조건 확인이 필요합니다.</p><div class="page-number">3</div></main>
</body></html>'''


def safe_filename(value: object) -> str:
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", str(value or "물건명없음")).strip(" .")
    return name or "물건명없음"


def render_pdf(html_path: Path, pdf_path: Path) -> None:
    if not CHROME.is_file():
        raise SystemExit(f"Chrome을 찾을 수 없습니다: {CHROME}")
    url = "file://" + quote(str(html_path.resolve()), safe="/:~")
    # 배치 실행끼리 Chrome 프로필 잠금을 공유하지 않도록 매 실행에 임시 프로필을 쓴다.
    # 임시 경로는 성공/실패와 무관하게 정리한다. HOME도 함께 분리하면 CI 환경에서
    # Chrome이 사용자의 Library 아래에 Crashpad 상태를 쓰려는 일을 피할 수 있다.
    profile_root = Path(tempfile.mkdtemp(prefix="town-report-chrome-"))
    command = [
        str(CHROME),
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-crash-reporter",
        f"--user-data-dir={profile_root / 'profile'}",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        url,
    ]
    environment = os.environ.copy()
    environment["HOME"] = str(profile_root)
    environment["XDG_CONFIG_HOME"] = str(profile_root / "config")
    environment["XDG_CACHE_HOME"] = str(profile_root / "cache")
    proc: subprocess.Popen[str] | None = None
    stdout = ""
    stderr = ""
    timed_out = False

    def kill_chrome_process_group(process: subprocess.Popen[str], context: str) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except OSError as exc:
            print(f"경고: {context}: {exc}", file=sys.stderr)

    try:
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=environment,
                start_new_session=True,
            )
        except OSError as exc:
            raise SystemExit(f"PDF 생성 실패: Chrome을 실행할 수 없습니다 ({exc})") from exc

        try:
            stdout, stderr = proc.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            kill_chrome_process_group(proc, "Chrome 자식 프로세스 정리 실패")
            stdout, stderr = proc.communicate()
    finally:
        if proc is not None:
            kill_chrome_process_group(proc, "Chrome 프로세스 정리 실패")
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        try:
            shutil.rmtree(profile_root)
        except OSError as exc:
            print(f"경고: Chrome 임시 프로필 정리 실패 ({profile_root}): {exc}", file=sys.stderr)

    pdf_is_valid = pdf_path.is_file() and pdf_path.stat().st_size >= 1024
    if timed_out:
        if pdf_is_valid:
            print("경고: Chrome이 시간 내 종료되지 않았으나 PDF는 생성됨", file=sys.stderr)
            return
        detail = (stderr or stdout).strip()
        reason = "PDF가 없거나 크기가 1KB 미만입니다"
        if detail:
            reason += f": {detail}"
        raise SystemExit(f"PDF 생성 실패: Chrome 실행 시간이 90초를 초과했고 {reason}")
    if proc.returncode != 0 or not pdf_path.is_file():
        detail = (stderr or stdout).strip()
        raise SystemExit(f"PDF 생성 실패 (exit={proc.returncode}): {detail}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="상권 요약 HTML/PDF를 생성합니다.")
    parser.add_argument("--input", type=Path, default=Path("scenario_result.json"))
    parser.add_argument("--out", type=Path, default=Path("docs/"))
    parser.add_argument("--project", type=Path, help="호실 원본 project.json 경로")
    parser.add_argument("--open", action="store_true", dest="open_pdf", help="생성 후 PDF 열기")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    input_path = args.input.resolve()
    data = load_json(input_path)
    project_file = find_project_file(input_path, data.get("project") or {}, args.project)
    project_data = load_json(project_file) if project_file else None
    sample = has_sample_units(data, project_data)
    confidence = data.get("confidence_real")
    confidence_number = float(confidence) if isinstance(confidence, (int, float)) else 0.0
    if confidence_number < 0.5:
        print(f"경고: confidence_real={confidence_number:.2f} < 0.5 — 판매용 리포트로 부적합", file=sys.stderr)
    generated = dt.datetime.now().astimezone().date()
    stem = f'상권요약_{safe_filename((data.get("project") or {}).get("name"))}_{generated.strftime("%y%m%d")}'
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path, pdf_path = out_dir / f"{stem}.html", out_dir / f"{stem}.pdf"
    report = build_html(data, project_data, sample, generated)
    html_path.write_text(report, encoding="utf-8")
    render_pdf(html_path, pdf_path)
    print(f"HTML: {html_path}")
    print(f"PDF: {pdf_path}")
    if args.open_pdf:
        subprocess.run(["open", str(pdf_path)], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
