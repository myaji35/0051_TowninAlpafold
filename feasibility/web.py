"""Serve the address-based feasibility review on loopback."""

import argparse
import html
import json
import logging
import os
import re
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4

from . import import_xls, registry
from .admin_happybd import HappyBDAdmin
from .autofill import autofill
from .calc import calculate
from .cli import generate
from .district import district_data
from .fetch import CACHE_DIR
from .ledgers import render_ledgers
from .map_data import MapData, parse_bbox, property_location
from .model import load_property
from .registry import registry_evidence
from .registry_store import RegistryStore
from .render_form import render_form
from .studio import STUDIO_PAGE, _finite, analyze

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = ROOT / "data_raw" / "feasibility"
PRESETS_DIR = Path(__file__).resolve().parent / "presets"
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_XLS_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
FILE_TYPES = {"html": "text/html; charset=utf-8", "pdf": "application/pdf", "json": "application/json; charset=utf-8"}
OUTPUT_FILES = {f"{report}.{ext}" for report in ("review", "feasibility") for ext in FILE_TYPES} | {"form.html", "form.pdf"}
SLUG = re.compile(r"[\w-]+")

PAGE = """<!doctype html>
<html lang="ko">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>1차 타당성 검토 양식</title>
<style>
:root {
  --ink:#102a30; --teal:#176474; --pale:#e8f3f4; --line:#c8dcdf; --muted:#486269;
  --surface:#fff; --bg:#f3f8f8; --error:#9a2727;
}
* { box-sizing:border-box; }
[hidden] { display:none !important; }
body { margin:0; color:var(--ink); background:var(--bg); font:1rem/1.55 system-ui,sans-serif; }
header { background:var(--teal); color:var(--surface); padding:1.25rem max(1rem, calc((100vw - 54rem) / 2)); }
h1,h2 { margin:0; line-height:1.25; }
h1 { font-size:clamp(1.4rem,4vw,1.9rem); }
h2 { font-size:1.1rem; }
main { width:min(100% - 2rem,54rem); margin:1.5rem auto 3rem; display:grid; gap:1rem; }
section { background:var(--surface); border:1px solid var(--line); border-radius:.6rem; padding:1rem 1.25rem; }
form { display:grid; gap:1rem; }
fieldset { min-width:0; margin:0; padding:0; border:0; display:grid; gap:1rem; }
.options { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:1rem; }
label { display:block; margin-bottom:.25rem; font-weight:650; }
label span { color:var(--muted); font-weight:400; font-size:.875rem; }
input,select,button { font:inherit; }
input,select { width:100%; min-height:2.65rem; padding:.45rem .7rem; color:var(--ink); background:var(--surface);
  border:1px solid var(--line); border-radius:.35rem; }
input[type=file] { font-size:.875rem; }
input::file-selector-button { border:0; background:var(--pale); color:var(--ink); border-radius:.2rem;
  padding:.3rem .45rem; margin-right:.5rem; }
button { width:fit-content; background:var(--teal); color:white; padding:.65rem 1rem;
  border:0; border-radius:.35rem; font-weight:650; cursor:pointer; }
button:disabled { opacity:.7; cursor:wait; }
:focus-visible { outline:.16rem solid var(--teal); outline-offset:.2rem; }
a { color:var(--teal); text-underline-offset:.18rem; }
#status { margin:0; color:var(--muted); }
#status[data-state=error] { color:var(--error); }
.preview-head { display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between; gap:.5rem; }
.preview-head nav { display:flex; flex-wrap:wrap; gap:1rem; }
iframe { display:block; width:100%; height:min(78vh,60rem); margin-top:1rem; border:1px solid var(--line); }
#recent-list { margin:.65rem 0 0; padding:0; list-style:none; }
#recent-list li + li { border-top:1px solid var(--line); }
#recent-list a { display:block; padding:.5rem 0; overflow-wrap:anywhere; }
#recent-empty { margin:.6rem 0 0; color:var(--muted); }
@media (max-width:38rem) { .options { grid-template-columns:1fr; } button { width:100%; } }
</style>
<header><h1>1차 타당성 검토 양식</h1>
  <a href="<!--STUDIO_URL-->" style="color:inherit">HappyBD 작업 화면(시제품) →</a>
</header>
<main>
  <section aria-label="물건 입력">
    <form id="generate-form" action="/generate" method="post">
      <fieldset id="fields">
        <article>
          <label for="address">주소</label>
          <input id="address" name="address" placeholder="예: 서울특별시 강남구 역삼동 678-8" required>
        </article>
        <article class="options">
          <article>
            <label for="registry">등기부 PDF <span>선택 · 최대 20MB</span></label>
            <input id="registry" type="file" accept=".pdf,application/pdf">
          </article>
          <article>
            <label for="preset">프리셋</label>
            <select id="preset" name="preset"><option value="">없음(주소만)</option><!--PRESETS--></select>
          </article>
        </article>
        <button id="submit" type="submit">검토 양식 만들기</button>
      </fieldset>
      <p id="status" role="status" aria-live="polite"></p>
    </form>
  </section>
  <section id="preview" hidden>
    <article class="preview-head">
      <h2>검토 양식 미리보기</h2>
      <nav aria-label="검토 양식 파일">
        <a id="download" download="form.pdf">PDF 내려받기</a>
        <a id="download-appendix" download="review.pdf">부록 PDF 내려받기</a>
        <a id="open-report" target="_blank" rel="noopener">새 창으로 보기</a>
      </nav>
    </article>
    <nav aria-label="미리보기 전환">
      <a id="form-view" aria-current="page">원본 양식(자료표)</a> |
      <a id="appendix-view">1~8 검토(부록)</a>
    </nav>
    <iframe id="report" title="검토 양식 미리보기" sandbox="allow-scripts"></iframe>
  </section>
  <section><h2>최근 생성</h2>
    <p id="recent-empty" <!--RECENT_HIDDEN-->>아직 생성된 검토 양식이 없습니다.</p>
    <ul id="recent-list"><!--RECENT--></ul>
  </section>
</main>
<script>
const byId = id => document.getElementById(id);
const form = byId("generate-form");
const statusMessage = byId("status");
function preview(link) {
  for (const id of ["form-view", "appendix-view"]) byId(id).removeAttribute("aria-current");
  link.setAttribute("aria-current", "page");
  byId("report").src = link.href;
  byId("open-report").href = link.href;
}
for (const id of ["form-view", "appendix-view"]) {
  const link = byId(id);
  link.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    preview(link);
  });
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const address = byId("address").value.trim();
  if (!address) {
    statusMessage.dataset.state = "error";
    statusMessage.textContent = "주소를 입력해 주세요.";
    byId("address").focus();
    return;
  }
  const file = byId("registry").files[0];
  if (file && file.size === 0) {
    statusMessage.dataset.state = "error";
    statusMessage.textContent = "빈 파일입니다";
    return;
  }
  if (file && file.size > 20 * 1024 * 1024) {
    statusMessage.dataset.state = "error";
    statusMessage.textContent = "등기부 PDF는 20MB 이하여야 합니다.";
    return;
  }
  const query = new URLSearchParams({address, preset: byId("preset").value});
  const fields = byId("fields");
  fields.disabled = true;
  form.setAttribute("aria-busy", "true");
  statusMessage.dataset.state = "busy";
  statusMessage.textContent = "공공데이터를 조회하고 검토 양식을 만들고 있습니다.";
  try {
    const headers = file ? {"X-Registry-Attached":"1"} : {};
    const response = await fetch("/generate?" + query, {method:"POST", body:file || null, headers});
    let result;
    try {
      result = await response.json();
    } catch {
      throw new Error("서버 오류(HTTP " + response.status + ")");
    }
    if (!response.ok) throw new Error(result.error || "검토 양식을 생성하지 못했습니다.");
    byId("form-view").href = result.html;
    byId("appendix-view").href = result.review_html;
    byId("download").href = result.pdf;
    byId("download-appendix").href = result.review_pdf;
    preview(byId("form-view"));
    byId("preview").hidden = false;
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = result.html;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = address;
    item.append(link);
    const recent = byId("recent-list");
    recent.prepend(item);
    if (recent.children.length > 10) recent.lastElementChild.remove();
    byId("recent-empty").hidden = true;
    statusMessage.dataset.state = "done";
    statusMessage.textContent = "검토 양식을 생성했습니다.";
  } catch (error) {
    statusMessage.dataset.state = "error";
    statusMessage.textContent = error instanceof SyntaxError || error instanceof TypeError
      ? "로컬 서버에 연결하지 못했습니다. 서버 상태를 확인해 주세요." : error.message;
  } finally {
    fields.disabled = false;
    form.removeAttribute("aria-busy");
  }
});
</script>
</html>
"""


def _presets(directory):
    return {path.name: path for path in sorted(directory.glob("*.json"))
            if path.is_file() and path.resolve().parent == directory}


def _report_file(root, slug, name):
    if not SLUG.fullmatch(slug) or name not in OUTPUT_FILES:
        return None
    try:
        path = (root / slug / name).resolve(strict=True)
        if path.is_relative_to(root) and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _recent(root):
    if not root.is_dir():
        return []
    reports = []
    for entry in root.iterdir():
        if entry.name.startswith("."):
            continue
        filename = "form.html"
        path = _report_file(root, entry.name, filename)
        if path is None:
            filename = "review.html"
            path = _report_file(root, entry.name, filename)
        if path:
            try:
                reports.append((path.stat().st_mtime_ns, entry.name, filename))
            except OSError:
                continue
    recent = []
    for _, slug, filename in sorted(reports, reverse=True)[:10]:
        title = slug
        metadata = _report_file(root, slug, "review.json")
        if metadata:
            try:
                project = json.loads(metadata.read_text(encoding="utf-8")).get("project")
                if isinstance(project, str) and project.strip():
                    title = project
            except (OSError, ValueError, AttributeError):
                pass
        recent.append((slug, title, filename))
    return recent


def _page(presets, recent, base_path=""):
    options = "".join(f'<option value="{html.escape(name)}">{html.escape(Path(name).stem)}</option>' for name in presets)
    links = "".join(f'<li><a href="{base_path}/out/{quote(slug)}/{filename}" target="_blank" rel="noopener">'
                    f'{html.escape(title)}</a></li>' for slug, title, filename in recent)
    page = PAGE.replace('action="/generate"', f'action="{base_path}/generate"').replace(
        'fetch("/generate?', f'fetch("{base_path}/generate?')
    return page.replace("<!--STUDIO_URL-->", f"{base_path}/studio").replace(
        "<!--RECENT_HIDDEN-->", "hidden" if recent else "").replace(
        "<!--RECENT-->", links).replace("<!--PRESETS-->", options)


def _studio_page(presets, base_path, *, operator=False, preview=False):
    labels = {
        "yeoksam_hotel_mg_2026-11-24.json": "역삼역 신축호텔",
        "sample_office_lease.json": "가상 오피스 임대",
    }
    groups = {}
    options = []
    map_presets = []
    for index, (name, path) in enumerate(presets.items(), 1):
        try:
            prop = load_property(path)
            meta = prop.meta
            location = property_location(vars(prop.site)) or {"address": prop.site.address}
        except (OSError, ValueError):
            meta = location = None
        label = meta.scenario if meta and meta.scenario else labels.get(name, f"프리셋 {index}")
        if location:
            map_presets.append({**location, "id": name, "name": label})
        option = f'<option value="{html.escape(name)}">{html.escape(label)}</option>'
        if meta and meta.project_key:
            _, members = groups.setdefault(meta.project_key, (meta.project_name, []))
            members.append(option)
        else:
            options.append(option)
    for title, members in groups.values():
        options.append(f'<optgroup label="{html.escape(title)}">{"".join(members)}</optgroup>')
    options = "".join(options)
    controls = (f'<strong>운영자</strong> <a href="{base_path}/admin">운영자 콘솔</a> '
                '<button id="send-case">운영자 콘솔로 보내기</button>') if operator else ""
    banner = '<p class="preview-banner">맛보기 분석 · 자동 계산 결과이며 정식 평가가 아닙니다</p>'
    pdf = ('<p>정식 평가서는 의뢰 시 제공(1건 30만원)</p>' if preview else
           '<button id="pdf">자료표 PDF 만들기</button>')
    markers = json.dumps(map_presets, ensure_ascii=False).replace("<", r"\u003c")
    return (STUDIO_PAGE.replace("<!--BASE-->", base_path).replace("<!--OPERATOR-->", controls)
            .replace("<!--PREVIEW-->", banner if preview else "")
            .replace("<!--PDF_CONTROL-->", pdf).replace("<!--PRESETS-->", options)
            .replace("<!--MAP_PRESETS-->", markers).replace("<!--LEDGERS-->", render_ledgers({})))


def _autofill_property(data, registry_store=None):
    address = data.get("address")
    asset = data.get("asset_type")
    scheme = data.get("scheme")
    if not isinstance(address, str) or not address.strip():
        return {"error": "주소를 입력해 주세요."}
    if asset not in ("hotel", "office", "retail", "residential", "other") or scheme not in ("develop", "remodel", "hold"):
        return {"error": "목록에서 자산유형과 사업방식을 선택해 주세요."}
    revenue = ({"kind": "hotel", "adr": 0, "occupancy": 0} if asset == "hotel" else
               {"kind": "lease", "monthly_rent_per_pyeong": 0, "vacancy": 0})
    assumptions = {"meta": {"asset_type": asset, "scheme": scheme}, "acquisition": {"price": 0},
                   "operation": {"revenue": revenue}}
    try:
        result = autofill(address.strip(), assumptions)
        statuses = result.get("references", {}).get("lookup_status", {})
        if statuses and all(source.get("status") == "error" for source in statuses.values()):
            return {"error": "공공데이터를 찾지 못했습니다. 주소를 확인하거나 직접 입력해 주세요."}
        site = result.get("site", {})
        attached = registry_evidence(data.get("registry"))
        evidence = attached if attached and "viewed_at" not in attached else None
        if evidence is None and registry_store is not None:
            documents = registry_store.lookup_documents(site.get("parcel_address"))
            evidence = max(documents.values(), key=lambda doc: doc["viewed_at"] or "", default=None)
            if "land" in documents and documents["land"] is not evidence:
                result["land_registry"] = documents["land"]
        if evidence is not None:
            result["registry"] = evidence
        return result
    except Exception:
        return {"error": "공공데이터를 불러오지 못했습니다. 잠시 후 다시 시도하거나 직접 입력해 주세요."}


def _reject_json_constant(value):
    raise ValueError("유한한 숫자만 입력할 수 있습니다.")


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, *, data_root=DATA_ROOT, presets_dir=PRESETS_DIR, base_path="", public_origin=None):
        base_path = base_path.strip("/")
        if base_path and not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", base_path):
            raise ValueError("--base-path에 사용할 수 없는 경로입니다.")
        self.base_path = f"/{base_path}" if base_path else ""
        self.public_origin = public_origin.rstrip("/") if public_origin else None
        data_root = Path(data_root).resolve()
        self.registry_store = RegistryStore(data_root, max_bytes=MAX_PDF_BYTES)
        self.map_data = MapData(district_data, CACHE_DIR)
        self.admin_token = os.environ.get("HAPPYBD_ADMIN_TOKEN") or None
        self.case_root = ((data_root.parent if data_root == DATA_ROOT.resolve() else data_root)
                          / "happybd" / "cases")
        self.output_root = (data_root / "out").resolve()
        self.upload_root = (data_root / "uploads").resolve()
        if self.output_root.parent != data_root or self.upload_root.parent != data_root:
            raise ValueError("산출물과 업로드 폴더는 타당성 분석 데이터 경로 아래에 있어야 합니다.")
        if self.output_root == self.upload_root:
            raise ValueError("산출물 폴더와 업로드 폴더가 같습니다.")
        self.presets_dir = Path(presets_dir).resolve()
        super().__init__(("127.0.0.1", port), ReviewHandler)

    def serve_forever(self, poll_interval=0.5):
        Thread(target=self._warm_map_summary, name="map-summary-warmup", daemon=True).start()
        super().serve_forever(poll_interval)

    def _warm_map_summary(self):
        try:
            self.map_data.summary()
        except Exception:
            logging.getLogger(__name__).exception("전국 지도 집계를 미리 계산하지 못했습니다.")


class ReviewHandler(HappyBDAdmin, BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, format, *args):
        # The request path can contain the property's address.
        return

    def _respond(self, status, content_type, size, *, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _bytes(self, status, content_type, body, *, headers=None):
        self._respond(status, content_type, len(body), headers=headers)
        self.wfile.write(body)

    def _json(self, status, data):
        self._bytes(status, FILE_TYPES["json"], json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _local_host(self):
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update(("127.0.0.1", "localhost"))
        return self.headers.get("Host", "") in allowed

    def _routed_path(self, path):
        base = self.server.base_path
        return path[len(base):] if base and path.startswith(base + "/") else path

    @staticmethod
    def _is_admin_path(path):
        return path in ("/admin", "/api/admin") or path.startswith("/api/admin/")

    def do_GET(self):
        if not self._local_host():
            return self._json(403, {"error": "로컬 주소에서 접속해 주세요."})
        try:
            request = urlsplit(self.path)
            path = self._routed_path(unquote(request.path, errors="strict"))
        except (UnicodeError, ValueError):
            return self._json(404, {"error": "파일을 찾을 수 없습니다."})
        if self._is_admin_path(path):
            return self._admin_route("GET", path)
        if path == "/" and (not self._admin_enabled or self._admin_authorized()):
            page = _page(_presets(self.server.presets_dir), _recent(self.server.output_root), self.server.base_path)
            return self._bytes(200, FILE_TYPES["html"], page.encode("utf-8"))
        if path in ("/", "/studio"):
            operator = self._admin_authorized()
            page = _studio_page(_presets(self.server.presets_dir), self.server.base_path,
                                operator=operator, preview=self._admin_enabled and not operator)
            return self._bytes(200, FILE_TYPES["html"], page.encode("utf-8"))
        if path == "/studio-map.js":
            script = Path(__file__).with_name("studio_map.js").read_bytes()
            return self._bytes(200, "text/javascript; charset=utf-8", script)
        if path == "/api/map/summary":
            summary = self.server.map_data.summary()
            body = json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return self._bytes(200, FILE_TYPES["json"], body)
        if path == "/api/map/lodging":
            try:
                query = parse_qs(request.query, max_num_fields=10, keep_blank_values=True)
                values = query.get("bbox", [])
                if len(values) != 1:
                    raise ValueError("지도 범위를 한 번 입력해 주세요.")
                bbox = parse_bbox(values[0])
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            return self._json(200, self.server.map_data.lodging(bbox))
        if path == "/api/preset":
            try:
                query = parse_qs(request.query, max_num_fields=10, errors="strict")
                preset = _presets(self.server.presets_dir).get(query.get("name", [""])[0])
                if preset is None:
                    return self._json(404, {"error": "목록에 있는 프리셋을 선택해 주세요."})
                data = json.loads(preset.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                return self._json(400, {"error": "프리셋을 읽지 못했습니다."})
            return self._json(200, data)
        segments = path.split("/")
        if len(segments) == 4 and segments[:2] == ["", "out"]:
            if self._admin_enabled and not self._admin_authorized():
                return self._json(403, {"error": "운영자 인증이 필요합니다."})
            file = _report_file(self.server.output_root, segments[2], segments[3])
            if file:
                try:
                    stream = file.open("rb")
                except OSError:
                    stream = None
                if stream is not None:
                    with stream:
                        ext = segments[3].rsplit(".", 1)[1]
                        self._respond(200, FILE_TYPES[ext], os.fstat(stream.fileno()).st_size)
                        shutil.copyfileobj(stream, self.wfile)
                    return
        self._json(404, {"error": "파일을 찾을 수 없습니다."})

    def _json_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,8}", lengths[0]) or int(lengths[0]) > MAX_JSON_BYTES):
            self._json(400, {"error": "요청 본문은 1MB 이하여야 합니다."})
            return None
        try:
            length = int(lengths[0])
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError
            data = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant)
            if not isinstance(data, dict):
                raise ValueError
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError, OSError):
            self._json(400, {"error": "올바른 JSON 객체를 보내 주세요."})
            return None
        return data

    def _studio_post(self, path):
        data = self._json_body()
        if data is None:
            return
        if path == "/api/ledgers":
            return self._json(200, {"html": render_ledgers(data)})
        if path == "/api/compare":
            names = data.get("presets")
            presets = _presets(self.server.presets_dir)
            if (not isinstance(names, list) or not 2 <= len(names) <= len(presets)
                    or any(not isinstance(name, str) or name not in presets for name in names)
                    or len(set(names)) != len(names)):
                return self._json(400, {"error": "비교할 예시 안을 두 개 이상 선택해 주세요."})
            rows = []
            project_key = None
            try:
                for name in names:
                    assumptions = json.loads(presets[name].read_text(encoding="utf-8"))
                    meta = load_property(assumptions).meta
                    if not meta.project_key or (project_key is not None and meta.project_key != project_key):
                        raise ValueError
                    project_key = meta.project_key
                    result = analyze(assumptions)
                    if "error" in result:
                        raise ValueError
                    rows.append({"scenario": meta.scenario or meta.project_name,
                                 "total": result["costs"]["total"], "equity": result["equity"],
                                 "annual_net": result["annual"]["net"], "yields": result["yields"],
                                 "exit_profit": result["exit"]["gross_profit"]})
            except (OSError, ValueError):
                return self._json(400, {"error": "같은 물건의 예시 안을 확인해 주세요."})
            return self._json(200, rows)
        if path == "/api/form":
            try:
                result = calculate(load_property(data))
                _finite(result)
                page = render_form(data, result, screen=True).encode("utf-8")
            except (ValueError, OverflowError, ZeroDivisionError, RecursionError, TypeError, KeyError, AttributeError):
                return self._json(400, {"error": "자료표를 만들 수 없습니다. 물건 입력값을 확인해 주세요."})
            return self._bytes(200, FILE_TYPES["html"], page)
        return self._json(200, analyze(data) if path == "/api/analyze" else _autofill_property(data, getattr(self.server, "registry_store", None)))

    def _registry_post(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,8}", lengths[0]) or int(lengths[0]) > MAX_PDF_BYTES):
            return self._json(400, {"error": "등기부 PDF는 20MB 이하여야 합니다."})
        length = int(lengths[0])
        body = self.rfile.read(length)
        if len(body) != length or not body.startswith(b"%PDF-"):
            return self._json(400, {"error": "올바른 등기부 PDF를 선택해 주세요."})
        try:
            evidence = registry.parse_registry_pdf(body)
        except Exception:
            return self._json(400, {"error": "등기부 PDF를 읽을 수 없습니다."})
        if evidence["status"] != "ok":
            return self._json(400, {"error": evidence["reason"]})
        return self._json(200, evidence)

    def _import_xls_post(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,8}", lengths[0]) or int(lengths[0]) > MAX_XLS_BYTES):
            return self._json(400, {"error": "자료표 엑셀은 20MB 이하여야 합니다."})
        length = int(lengths[0])
        body = self.rfile.read(length)
        if len(body) != length or not body.startswith(bytes.fromhex("D0CF11E0")):
            return self._json(400, {"error": "올바른 자료표 엑셀(.xls)을 선택해 주세요."})
        try:
            data = import_xls.import_workbook(body)
            return self._json(200, data)
        except import_xls.XlrdUnavailable:
            return self._json(501, {"error": "서버에 xlrd 가 설치되지 않았습니다"})
        except Exception:
            # Parser errors can include spreadsheet content. Return a fixed message.
            return self._json(400, {"error": "엑셀 자료표를 읽을 수 없습니다. 시트와 자료표 양식을 확인해 주세요."})

    def do_POST(self):
        origin = self.headers.get("Origin")
        allowed_origins = (f'http://{self.headers.get("Host", "")}', self.server.public_origin)
        if (not self._local_host() or origin and origin not in allowed_origins
                or self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin")):
            return self._json(403, {"error": "로컬 입력 화면에서 요청해 주세요."})
        try:
            request = urlsplit(self.path)
            path = self._routed_path(unquote(request.path, errors="strict"))
            if self._is_admin_path(path):
                return self._admin_route("POST", path)
            if path == "/generate" and self._admin_enabled and not self._admin_authorized():
                return self._json(403, {"error": "정식 평가서는 의뢰 시 제공(1건 30만원)"})
            if path == "/api/registry":
                return self._registry_post()
            if path == "/api/import-xls":
                return self._import_xls_post()
            if path in ("/api/analyze", "/api/form", "/api/autofill", "/api/compare", "/api/ledgers"):
                return self._studio_post(path)
            query = parse_qs(request.query, keep_blank_values=True, max_num_fields=10, errors="strict")
            address = query.get("address", [""])[0].strip()
            preset_name = query.get("preset", [""])[0]
        except (ValueError, UnicodeError):
            return self._json(400, {"error": "주소와 프리셋을 확인해 주세요."})
        if path != "/generate":
            return self._json(404, {"error": "요청 경로를 찾을 수 없습니다."})
        if not address:
            return self._json(400, {"error": "주소를 입력해 주세요."})
        preset = _presets(self.server.presets_dir).get(preset_name)
        if preset_name and preset is None:
            return self._json(400, {"error": "목록에 있는 프리셋을 선택해 주세요."})
        length = self.headers.get("Content-Length", "0")
        if (self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) > 1
                or not re.fullmatch(r"[0-9]{1,8}", length) or int(length) > MAX_PDF_BYTES):
            return self._json(400, {"error": "등기부 PDF는 20MB 이하여야 합니다."})
        size = int(length)
        body = self.rfile.read(size) if size else b""
        if (not size and self.headers.get("Content-Length") is not None
                and self.headers.get("X-Registry-Attached") == "1"):
            return self._json(400, {"error": "빈 파일입니다"})
        if size and (len(body) != size or not body.startswith(b"%PDF-")):
            return self._json(400, {"error": "올바른 등기부 PDF를 선택해 주세요."})

        name = re.sub(r"[^\w-]+", "-", address).strip("-_")[:48] or "property"
        token = uuid4().hex
        slug = f"{name}-{token[:12]}"
        final = self.server.output_root / slug
        pending = self.server.output_root / f".tmp-{token}"
        registry = None
        created_output = created_upload = False
        try:
            pending.mkdir(parents=True)
            created_output = True
            if body:
                upload_root = self.server.upload_root
                upload_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                upload_root.chmod(0o700)
                registry = upload_root / slug / "registry.pdf"
                registry.parent.mkdir(mode=0o700)
                created_upload = True
                with registry.open("xb") as stream:
                    stream.write(body)
            generate(address=address, assumptions=preset, registry=registry, out=pending, pdf=True)
            os.replace(pending, final)
        except Exception:
            if created_output:
                shutil.rmtree(pending, ignore_errors=True)
            if created_upload:
                shutil.rmtree(registry.parent, ignore_errors=True)
            return self._json(500, {"error": "검토 양식을 생성하지 못했습니다. 입력과 서버 상태를 확인해 주세요."})
        prefix = f"{self.server.base_path}/out/{quote(slug)}"
        self._json(200, {"html": f"{prefix}/form.html", "pdf": f"{prefix}/form.pdf",
                         "review_html": f"{prefix}/review.html", "review_pdf": f"{prefix}/review.pdf"})


def create_server(port=8765, *, data_root=DATA_ROOT, presets_dir=PRESETS_DIR, base_path="", public_origin=None):
    return ReviewServer(port, data_root=data_root, presets_dir=presets_dir,
                        base_path=base_path, public_origin=public_origin)


def main(argv=None):
    parser = argparse.ArgumentParser(description="로컬 타당성 검토 입력 화면")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--base-path", default="", help="리버스 프록시가 사용하는 공개 경로 접두어")
    parser.add_argument("--public-origin", help="리버스 프록시의 공개 출처")
    parser.add_argument("--data-root", type=Path, default=DATA_ROOT, help="산출물·업로드 저장 경로")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port는 0~65535 사이여야 합니다.")
    try:
        server = create_server(args.port, base_path=args.base_path, public_origin=args.public_origin,
                               data_root=args.data_root)
    except ValueError as error:
        parser.error(str(error))
    with server:
        url = server.public_origin or f"http://127.0.0.1:{server.server_port}"
        print(f"{url}{server.base_path}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
