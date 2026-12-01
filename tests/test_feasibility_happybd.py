import json
import re
from io import BytesIO
from secrets import token_urlsafe
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from feasibility import admin_happybd, web
from feasibility.report_happybd import render_report
from feasibility.studio import analyze


def request(server, method, path, data=None, **headers):
    body = json.dumps(data).encode() if data is not None else b""
    fields = {"Host": "127.0.0.1:8765", "Content-Length": str(len(body)), **headers}
    prefix = "\r\n".join([f"{method} {path} HTTP/1.1",
                          *(f"{key}: {value}" for key, values in fields.items()
                            for value in (values if isinstance(values, list) else [values])), "", ""])
    response = BytesIO()

    class Handler(web.ReviewHandler):
        def setup(self):
            self.rfile = BytesIO(prefix.encode() + body)
            self.wfile = response

        def finish(self):
            pass

    Handler(None, ("127.0.0.1", 1), server)
    head, content = response.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), head.decode("iso-8859-1"), content


@pytest.fixture
def server(tmp_path):
    assert tmp_path.resolve() == tmp_path
    return SimpleNamespace(server_port=8765, base_path="/feasibility", public_origin="https://example.test",
                           admin_token=token_urlsafe(32), presets_dir=web.PRESETS_DIR,
                           case_root=tmp_path / "happybd" / "cases", output_root=tmp_path / "out")


@pytest.fixture
def private_property():
    data = json.loads((web.PRESETS_DIR / "sample_office_lease.json").read_text())
    data["meta"].update(client="개인정보기록가", contact="개인정보기록나", author="개인정보기록다")
    data["registry"] = "개인정보기록라"
    data.setdefault("references", {})["registry_summary"] = {"owners": ["개인정보기록마"]}
    data["site"]["source"] = {"example": {"creditor_name": "개인정보기록바", "kind": "공공"}}
    data["financing"]["tranches"][0]["name"] = "개인정보기록사"
    return data


def comparison_row(data):
    result = analyze(data)
    return {"scenario": "임대 비교안", "total": result["costs"]["total"], "equity": result["equity"],
            "annual_net": result["annual"]["net"], "yields": result["yields"],
            "exit_profit": result["exit"]["gross_profit"]}


def test_report_sections_and_private_fields(private_property):
    result = analyze(private_property)
    page = render_report(private_property, result, number="HBD-20261201-001", comparison=[comparison_row(private_property)])
    for title in (
        "부동산 물건 타당성 평가서", "한눈 요약", "원본 자료표", "안 비교", "주변 실거래 시세",
        "상권분석", "용도변경·인허가 판정", "검산 경고와 확인 필요 사항", "자료 출처·조회 시각과 면책",
    ):
        assert f">{title}</h" in page
    assert "정식 평가" in page and "임대 비교안" in page and "10.50 억원" in page
    cover = page.split("</section>", 1)[0]
    assert all(label in cover for label in ("총사업비", "자기자본 수익률(이자 후)", "매각차익"))
    assert "정식 평가 · 본 평가서는 공공데이터와 의뢰 자료 기반이며 현장 확인이 필요합니다" in cover
    assert 'content:"HBD-20261201-001"' in page and "counter(page)" in page
    assert "개인정보기록" not in page
    assert "fitSheet" not in page
    assert '>TEL</th><td colspan="2"></td>' in page


def test_operator_authentication(server):
    admin = "/feasibility/admin"
    login = "/feasibility/api/admin/login"
    assert request(server, "GET", admin)[0] == 401
    assert request(server, "GET", admin, Authorization="Bearer " + token_urlsafe(32))[0] == 401
    assert request(server, "POST", login, {"token": token_urlsafe(32)})[0] == 401
    assert request(server, "POST", login, {"token": server.admin_token},
                   Origin="https://outside.test")[0] == 403
    auth = {"Authorization": f"Bearer {server.admin_token}"}
    assert request(server, "GET", admin, **auth)[0] == 200
    status, headers, _ = request(server, "POST", login, {"token": server.admin_token},
                                 Origin=server.public_origin)
    assert status == 200 and server.admin_token not in headers
    cookie = next(line.split(": ", 1)[1] for line in headers.splitlines() if line.startswith("Set-Cookie: "))
    assert all(item in cookie for item in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/feasibility"))
    value = cookie.split(";", 1)[0]
    forged = value[:-1] + ("0" if value[-1] != "0" else "1")
    assert request(server, "GET", admin, Cookie=forged)[0] == 401
    assert request(server, "GET", admin, Cookie=f"broken; {value}; another")[0] == 200
    assert request(server, "GET", admin, Cookie=f"{forged}; {value}")[0] == 200
    assert request(server, "GET", admin, Cookie=[forged, f'other=x; {value}'])[0] == 200
    assert request(server, "GET", admin, Cookie=[value, forged])[0] == 200
    assert request(server, "GET", admin, Cookie=[forged, "happybd_operator=invalid"])[0] == 401
    page = request(server, "GET", "/feasibility/studio", Cookie=value)[2].decode()
    assert "운영자 콘솔로 보내기" in page and 'id="pdf"' in page
    assert 'class="preview-banner"' not in page
    server.admin_token = None
    assert request(server, "GET", admin, **auth)[0] == 404
    assert request(server, "POST", login, {})[0] == 404


def test_admin_list_isolates_corrupt_cases(server, monkeypatch):
    metadata = {"created_at": "2026-12-01T12:00:00", "status": "접수", "memo": ""}
    prop = {"meta": {"project_name": "정상 물건"}, "site": {"address": "정상 주소"}}
    cases = [
        (metadata, prop),
        ([], prop),
        (metadata, "property"),
        ({**metadata, "created_at": None}, prop),
        ({**metadata, "created_at": 20261201}, prop),
        ({**metadata, "status": 1}, prop),
        ({**metadata, "memo": 12}, prop),
        (metadata, {**prop, "meta": {"project_name": 12}}),
        (metadata, {**prop, "site": {"address": None}}),
        (metadata, prop),
    ]
    for index, (case_data, property_data) in enumerate(cases, 1):
        path = server.case_root / f"HBD-20261201-{index:03d}"
        path.mkdir(parents=True)
        (path / "case.json").write_text(json.dumps(case_data), encoding="utf-8")
        (path / "property.json").write_text(json.dumps(property_data), encoding="utf-8")

    original_read = admin_happybd._read_json

    def read(path):
        if path.parent.name.endswith("-010"):
            raise AttributeError("invalid record")
        return original_read(path)

    monkeypatch.setattr(admin_happybd, "_read_json", read)
    status, _, body = request(server, "GET", "/admin", Authorization=f"Bearer {server.admin_token}")
    assert status == 200
    page = body.decode()
    assert "정상 물건</td><td>정상 주소" in page
    for index in range(2, len(cases) + 1):
        assert f'HBD-20261201-{index:03d}</th><td colspan="5">손상된 의뢰</td>' in page


def test_case_storage_status_report_and_traversal(server, private_property, monkeypatch):
    auth = {"Authorization": f"Bearer {server.admin_token}"}
    endpoint = "/feasibility/api/admin/cases"
    status, _, body = request(server, "POST", endpoint,
                              {"property": private_property, "comparison": [comparison_row(private_property)]}, **auth)
    assert status == 201
    number = json.loads(body)["number"]
    assert re.fullmatch(r"HBD-[0-9]{8}-001", number)
    folder = server.case_root / number
    prop = (folder / "property.json").read_text()
    assert "개인정보기록" not in prop
    assert "접수" in request(server, "GET", "/admin", **auth)[2].decode()
    assert request(server, "POST", f"{endpoint}/{number}", {"status": "완료", "memo": ""}, **auth)[0] == 400
    assert request(server, "POST", f"{endpoint}/{number}",
                   {"status": "검토", "memo": "내부 <확인>"}, **auth)[0] == 200
    assert "내부 &lt;확인&gt;" in request(server, "GET", "/admin", **auth)[2].decode()
    for traversal in ("%2e%2e", "%2f", "123x"):
        assert request(server, "GET", f"{endpoint}/{traversal}/report.pdf", **auth)[0] == 404
    outside = folder.parent.parent
    symlink = number[:-3] + "002"
    (server.case_root / symlink).symlink_to(outside, target_is_directory=True)
    assert request(server, "GET", f"{endpoint}/{symlink}/report.pdf", **auth)[0] == 404

    def print_report(data, path, *, number, comparison):
        page = render_report(data, number=number, comparison=comparison)
        assert "내부" not in page and "임대 비교안" in page
        path.write_bytes(b"%PDF-1.7")

    monkeypatch.setattr(admin_happybd, "write_report_pdf", print_report)
    url = f"{endpoint}/{number}"
    assert request(server, "POST", f"{url}/report")[0] == 401
    assert request(server, "POST", f"{url}/report", **auth)[0] == 200
    assert request(server, "GET", f"{url}/report.pdf")[0] == 401
    status, headers, contents = request(server, "GET", f"{url}/report.pdf", **auth)
    assert status == 200 and "Content-Disposition: attachment;" in headers and contents.startswith(b"%PDF")


def test_preview_and_development_pdf(server, monkeypatch):
    generate = "/feasibility/generate?" + urlencode({"address": "서울특별시 강남구 역삼동 678-8"})
    page = request(server, "GET", "/studio")[2].decode()
    assert "맛보기 분석 · 자동 계산 결과이며 정식 평가가 아닙니다" in page
    assert '</header>\n<p class="preview-banner">' in page
    assert "정식 평가서는 의뢰 시 제공(1건 30만원)" in page
    assert 'id="pdf"' not in page
    assert request(server, "POST", generate)[0] == 403
    assert request(server, "POST", "/api/analyze", {})[0] == 200
    monkeypatch.setattr(web, "generate", lambda **kwargs: None)
    assert request(server, "POST", generate, Authorization=f"Bearer {server.admin_token}")[0] == 200
    operator = request(server, "GET", "/studio", Authorization=f"Bearer {server.admin_token}")[2].decode()
    assert 'class="preview-banner"' not in operator and 'id="send-case"' in operator
    server.admin_token = None
    development = request(server, "GET", "/studio")[2].decode()
    assert 'class="preview-banner"' not in development and 'id="pdf"' in development
    assert request(server, "POST", generate)[0] == 200


@pytest.mark.parametrize("failure", [RuntimeError, ValueError, KeyError, FileNotFoundError])
def test_report_errors_are_private(server, private_property, monkeypatch, failure):
    auth = {"Authorization": f"Bearer {server.admin_token}"}
    endpoint = "/api/admin/cases"
    _, _, body = request(server, "POST", endpoint, {"property": private_property}, **auth)
    number = json.loads(body)["number"]
    report = f"{endpoint}/{number}/report"

    def fail(*args, **kwargs):
        raise failure("비공개 내부 오류")

    monkeypatch.setattr(admin_happybd, "write_report_pdf", fail)
    assert request(server, "POST", report, [], **auth)[0] == 400
    status, _, body = request(server, "POST", report, **auth)
    assert (status, json.loads(body)) == (500, {"error": "평가서를 만들지 못했습니다"})
    assert request(server, "POST", f"{endpoint}/HBD-20000101-999/report", **auth)[0] == 404
    (server.case_root / number / "property.json").unlink()
    status, _, body = request(server, "POST", report, **auth)
    assert (status, json.loads(body)) == (500, {"error": "평가서를 만들지 못했습니다"})


def test_private_key_substrings_and_values(private_property):
    from feasibility.report_happybd import public_property

    private_property["acquisition"]["price"] = 9001011234567
    expected = analyze(private_property)
    private_property["meta"].update({
        f"extra_{key.upper()}_data": "비공개"
        for key in ("tel", "phone", "mobile", "contact", "email", "owner", "holder", "creditor",
                    "debtor", "resident", "rrn", "birth", "author", "memo", "note", "remark", "photo", "client")
    })
    private_property["meta"]["purpose"] = "연락 010-1234-5678"
    private_property["references"]["examples"] = ["공공", "900101-1234567", {"label": "01012345678"}]
    clean = public_property(private_property)
    assert "비공개" not in json.dumps(clean, ensure_ascii=False)
    assert "purpose" not in clean["meta"]
    assert clean["references"]["examples"] == ["공공", {}]
    actual = analyze(clean)
    assert clean["acquisition"]["price"] == 9001011234567
    for name in ("costs", "annual", "equity", "yields", "exit"):
        assert actual[name] == expected[name]


def test_concurrent_case_numbers_and_status_updates(server, private_property, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    auth = {"Authorization": f"Bearer {server.admin_token}"}
    endpoint = "/api/admin/cases"

    def create(_):
        status, _, body = request(server, "POST", endpoint, {"property": private_property}, **auth)
        assert status == 201
        return json.loads(body)["number"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        numbers = sorted(pool.map(create, range(4)))

    url = f"{endpoint}/{numbers[0]}"
    writing = Event()
    release = Event()
    second_read = Event()
    read_json, write_json = admin_happybd._read_json, admin_happybd._write_json

    def read(path):
        if writing.is_set() and not release.is_set():
            second_read.set()
        return read_json(path)

    def write(path, value):
        if value["memo"] == "첫 번째":
            writing.set()
            assert release.wait(5)
        write_json(path, value)

    monkeypatch.setattr(admin_happybd, "_read_json", read)
    monkeypatch.setattr(admin_happybd, "_write_json", write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request, server, "POST", url, {"status": "분석중", "memo": "첫 번째"}, **auth)
        assert writing.wait(5)
        second = pool.submit(request, server, "POST", url, {"status": "검토", "memo": "두 번째"}, **auth)
        try:
            assert not second_read.wait(0.2)
        finally:
            release.set()
        assert first.result()[0] == second.result()[0] == 200
    metadata = read_json(server.case_root / numbers[0] / "case.json")
    assert (metadata["status"], metadata["memo"]) == ("검토", "두 번째")
    assert all(re.fullmatch(r"HBD-[0-9]{8}-[0-9]{3}", number) for number in numbers)
    assert [number[-3:] for number in numbers] == ["001", "002", "003", "004"]



def test_legacy_case_is_listed_without_actions(server, private_property):
    auth = {"Authorization": f"Bearer {server.admin_token}"}
    endpoint = "/api/admin/cases"
    _, _, body = request(server, "POST", endpoint, {"property": private_property}, **auth)
    (server.case_root / json.loads(body)["number"]).rename(server.case_root / "123")
    page = request(server, "GET", "/admin", **auth)[2].decode()
    assert ">123</th>" in page and "/cases/123" not in page
    assert request(server, "POST", f"{endpoint}/123/report", **auth)[0] == 404
