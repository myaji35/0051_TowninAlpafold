import json
import os
from http.client import HTTPConnection
from threading import Thread
from urllib.parse import unquote, urlencode

import pytest

from feasibility import web

ADDRESS = "서울특별시 강남구 역삼동 678-8"


@pytest.fixture
def app(tmp_path, monkeypatch, request):
    root = tmp_path / "feasibility"
    presets = tmp_path / "presets"
    presets.mkdir()
    (presets / "sample.json").write_text("{}")
    calls = []

    def generate(**kwargs):
        calls.append(kwargs)
        out = kwargs["out"]
        out.mkdir(parents=True, exist_ok=True)
        (out / "review.html").write_text("<h1>시험 검토 양식</h1>", encoding="utf-8")
        (out / "form.html").write_text("<h1>시험 원본 양식</h1>", encoding="utf-8")
        (out / "review.json").write_text(json.dumps({"project": kwargs["address"]}), encoding="utf-8")
        return out

    monkeypatch.setattr(web, "generate", generate)
    monkeypatch.setattr(web.ReviewServer, "_warm_map_summary", lambda _server: None)
    with web.create_server(0, data_root=root, presets_dir=presets, **getattr(request, "param", {})) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server, root, calls
        finally:
            server.shutdown()
            thread.join()


def _request(server, method, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")
    finally:
        connection.close()


def _generate_path(address=ADDRESS, preset=""):
    return "/generate?" + urlencode({"address": address, "preset": preset})


def test_local_form_lists_address_pdf_and_default_preset(app):
    server, _, _ = app
    assert server.server_address[0] == "127.0.0.1"
    status, page = _request(server, "GET", "/")
    assert status == 200
    assert 'placeholder="예: 서울특별시 강남구 역삼동 678-8"' in page
    assert 'type="file" accept=".pdf,application/pdf"' in page
    assert '<option value="">없음(주소만)</option><option value="sample.json">sample</option>' in page
    assert page.count('type="submit"') == 1
    assert 'id="report"' in page and "PDF 내려받기" in page
    assert "원본 양식(자료표)" in page and "1~8 검토(부록)" in page and "부록 PDF 내려받기" in page


def test_generate_with_pdf_and_preset_returns_only_served_artifacts(app):
    server, root, calls = app
    upload = b"%PDF-1.7\nprivate fixture"
    status, body = _request(server, "POST", _generate_path(preset="sample.json"), upload)
    assert status == 200
    urls = json.loads(body)
    assert set(urls) == {"html", "pdf", "review_html", "review_pdf"}
    assert urls["html"].startswith("/out/") and urls["html"].endswith("/form.html")
    assert urls["pdf"].endswith("/form.pdf") and urls["review_pdf"].endswith("/review.pdf")
    assert "private fixture" not in body
    assert _request(server, "GET", urls["html"]) == (200, "<h1>시험 원본 양식</h1>")
    assert _request(server, "GET", urls["review_html"]) == (200, "<h1>시험 검토 양식</h1>")
    call, = calls
    assert call["address"] == ADDRESS and call["pdf"] is True
    assert call["assumptions"] == server.presets_dir / "sample.json"
    slug = unquote(urls["html"].split("/")[2])
    uploaded = root / "uploads" / slug / "registry.pdf"
    assert call["registry"] == uploaded and uploaded.read_bytes() == upload
    assert call["out"].name.startswith(".tmp-") and not call["out"].exists()
    assert (root / "out" / slug / "review.html").is_file()
    assert _request(server, "GET", urls["html"].replace("form.html", "registry.pdf"))[0] == 404
    assert ADDRESS in _request(server, "GET", "/")[1]


@pytest.mark.parametrize("path", ["/out/../../.env", "/out/%2e%2e/%2e%2e/.env", "/uploads/example/registry.pdf",
                                 "/out/example/report.txt"])
def test_output_rejects_unknown_paths_and_traversal(app, path):
    assert _request(app[0], "GET", path)[0] == 404


def test_output_rejects_symlinks_outside_the_report_root(app, tmp_path):
    server, root, _ = app
    secret = tmp_path / "private.txt"
    secret.write_text("private")
    folder = root / "out" / "outside"
    folder.mkdir(parents=True)
    (folder / "review.html").symlink_to(secret)
    assert _request(server, "GET", "/out/outside/review.html")[0] == 404
    assert "/out/outside/review.html" not in _request(server, "GET", "/")[1]


@pytest.mark.parametrize(("address", "preset", "body"), [
    ("   ", "", None), (ADDRESS, "", b"not a PDF"), (ADDRESS, "../sample.json", None),
])
def test_generate_rejects_invalid_inputs_before_writing(app, address, preset, body):
    server, root, calls = app
    status, response = _request(server, "POST", _generate_path(address, preset), body)
    assert status == 400 and json.loads(response)["error"]
    assert calls == [] and not root.exists()


def test_large_upload_is_rejected_before_reading_body(app):
    server, _, calls = app
    status, _ = _request(server, "POST", _generate_path(), b"",
                         {"Content-Length": str(web.MAX_PDF_BYTES + 1)})
    assert status == 400 and calls == []


def test_cross_origin_post_is_rejected_and_generation_failures_are_generic(app, monkeypatch):
    server, _, calls = app
    assert _request(server, "POST", _generate_path(), headers={"Origin": "https://example.invalid"})[0] == 403
    assert calls == []

    def fail(**kwargs):
        raise OSError("/private/path/registry.pdf")

    monkeypatch.setattr(web, "generate", fail)
    status, body = _request(server, "POST", _generate_path())
    assert status == 500 and "검토 양식을 생성하지 못했습니다" in json.loads(body)["error"]
    assert "/private/path" not in body


def test_recent_reports_are_latest_ten_and_escape_metadata(app):
    server, root, _ = app
    for index in range(12):
        folder = root / "out" / f"report-{index}"
        folder.mkdir(parents=True)
        report = folder / "review.html"
        report.write_text("review")
        os.utime(report, (100 + index, 100 + index))
        (folder / "review.json").write_text(json.dumps({"project": f"<주소 {index}>"}))
    page = _request(server, "GET", "/")[1]
    links = page.split('<ul id="recent-list">', 1)[1].split("</ul>", 1)[0]
    assert links.count("<li>") == 10
    assert links.index("report-11") < links.index("report-10")
    assert "report-1/" not in links and "report-0/" not in links
    assert "&lt;주소 11&gt;" in links


def test_recent_accepts_form_only_report_and_links_to_form(app):
    server, root, _ = app
    target = root / "out" / "form-only"
    target.mkdir(parents=True)
    (target / "form.html").write_text("form")
    (target / "form.pdf").write_bytes(b"%PDF-1.7")
    assert "/out/form-only/form.html" in _request(server, "GET", "/")[1]
    assert _request(server, "GET", "/out/form-only/form.pdf") == (200, "%PDF-1.7")


def test_empty_attached_pdf_is_rejected_but_address_only_is_allowed(app):
    server, _, calls = app
    page = _request(server, "GET", "/")[1]
    guard = page.split("if (file && file.size === 0)", 1)[1].split("if (file && file.size >", 1)[0]
    assert 'statusMessage.textContent = "빈 파일입니다";' in guard and "return;" in guard
    assert 'file ? {"X-Registry-Attached":"1"}' in page
    status, body = _request(server, "POST", _generate_path(), b"", {"X-Registry-Attached": "1"})
    assert status == 400 and json.loads(body)["error"] == "빈 파일입니다"
    assert not calls
    assert _request(server, "POST", _generate_path(), b"")[0] == 200
    assert calls[0]["registry"] is None


@pytest.mark.parametrize("header", [b"%PDF", b"%PDF invalid", b"%PDF1.7"])
def test_upload_requires_pdf_header_with_hyphen(app, header):
    server, root, calls = app
    assert _request(server, "POST", _generate_path(), header)[0] == 400
    assert not calls and not root.exists()


def test_generation_failure_cleans_temporary_output_and_upload(app, monkeypatch):
    server, root, _ = app
    pending = []

    def fail(**kwargs):
        output, registry = kwargs["out"], kwargs["registry"]
        assert output.name.startswith(".tmp-")
        (output / "review.html").write_text("partial")
        pending.extend((output, registry.parent))
        assert registry.is_file()
        assert web._recent(root / "out") == []
        raise OSError("generation failed")

    monkeypatch.setattr(web, "generate", fail)
    assert _request(server, "POST", _generate_path(), b"%PDF-1.7")[0] == 500
    assert len(pending) == 2 and all(not path.exists() for path in pending)
    assert not list((root / "out").iterdir())
    assert not list((root / "uploads").iterdir())
    assert web._recent(root / "out") == []


def test_web_threads_are_daemonized_and_connections_have_timeout(app):
    assert app[0].daemon_threads is True
    assert app[0].RequestHandlerClass.timeout == 60


def test_non_json_response_has_http_specific_message_in_form_script(app):
    page = _request(app[0], "GET", "/")[1]
    assert 'result = await response.json();' in page
    assert 'throw new Error("서버 오류(HTTP " + response.status + ")");' in page
    assert "로컬 서버에 연결하지 못했습니다." in page


@pytest.mark.parametrize("preexisting", [False, True])
def test_upload_root_is_private_for_new_and_existing_directory(app, preexisting):
    server, root, _ = app
    upload_root = root / "uploads"
    if preexisting:
        upload_root.mkdir(parents=True)
        upload_root.chmod(0o755)
    assert _request(server, "POST", _generate_path(), b"%PDF-1.7")[0] == 200
    assert upload_root.stat().st_mode & 0o777 == 0o700


PUBLIC_ORIGIN = "https://towninalpafold.158.247.235.31.nip.io"


@pytest.mark.parametrize("app", [{"base_path": "/feasibility/", "public_origin": PUBLIC_ORIGIN}], indirect=True)
def test_proxy_prefix_for_page_generation_and_recent_paths(app):
    server, _, calls = app
    assert server.server_address[0] == "127.0.0.1" and server.base_path == "/feasibility"
    status, page = _request(server, "GET", "/")
    assert status == 200 and 'action="/feasibility/generate"' in page
    assert 'fetch("/feasibility/generate?"' in page
    assert _request(server, "POST", _generate_path(), headers={"Origin": "https://elsewhere.invalid"})[0] == 403
    assert not calls
    status, body = _request(server, "POST", _generate_path(),
                            headers={"Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin"})
    assert status == 200 and len(calls) == 1
    urls = json.loads(body)
    assert all(path.startswith("/feasibility/out/") for path in urls.values())
    assert _request(server, "GET", urls["html"].removeprefix("/feasibility"))[0] == 200
    assert f'href="{urls["html"]}"' in _request(server, "GET", "/")[1]
