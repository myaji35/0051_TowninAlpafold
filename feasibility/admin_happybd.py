"""Private HappyBD operator console and case storage."""

import hmac
import json
import os
import re
import time
from datetime import datetime
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4
from weakref import WeakValueDictionary

from .heights import with_verified_heights
from .map_data import property_location
from .report_happybd import KST, PRIVATE_VALUE, YIELDS, public_property, write_report_pdf
from .studio import analyze

STATES = ("접수", "분석중", "검토", "발송완료")
CASE_NUMBER = re.compile(r"^HBD-[0-9]{8}-[0-9]{3}$")
LEGACY_CASE_NUMBER = re.compile(r"[0-9]{1,39}")
CASE_NUMBER_LOCK = Lock()
CASE_LOCKS_GUARD = Lock()
CASE_LOCKS = WeakValueDictionary()
COOKIE = "happybd_operator"
SESSION_SECONDS = 8 * 60 * 60

STYLE = """
body{margin:0;background:#edf4f6;color:#172d3a;font:1rem/1.5 system-ui,sans-serif}
main{width:min(90%,76rem);margin:2rem auto}
section{background:white;border:1px solid #d7e4e8;border-radius:.65rem;padding:1rem;overflow:auto}
table{width:100%;border-collapse:collapse;text-align:left}
td,th{border-bottom:1px solid #d7e4e8;padding:.65rem;vertical-align:top;overflow-wrap:anywhere}
th{white-space:nowrap;background:#edf4f6}
.case-number{white-space:normal;max-width:10rem;font-variant-numeric:tabular-nums}
input,select,textarea,button{font:inherit;padding:.35rem;border:1px solid #586e7a;border-radius:.35rem}
textarea{display:block;width:14rem;max-width:100%;box-sizing:border-box;margin:.4rem 0}
button{background:#176474;color:white;cursor:pointer}
button:disabled{opacity:.7;cursor:wait}
a{color:#176474}
form{margin-block:.4rem}
[role=status]{min-height:1.5em}
"""

SCRIPT = """
for (const form of document.querySelectorAll("form")) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    const status = document.getElementById("status");
    button.disabled = true;
    status.textContent = "처리 중입니다.";
    try {
      const response = await fetch(form.dataset.action, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(Object.fromEntries(new FormData(form)))
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "요청을 처리하지 못했습니다.");
      if (data.pdf) {
        const link = form.parentElement.querySelector("a");
        link.href = data.pdf;
        link.hidden = false;
        link.click();
        status.textContent = "평가서를 만들었습니다.";
      } else if (data.redirect) {
        window.location.assign(data.redirect);
      } else {
        status.textContent = "상태와 메모를 저장했습니다.";
      }
    } catch (error) {
      status.textContent = error instanceof TypeError ? "서버에 연결하지 못했습니다." : error.message;
    } finally {
      button.disabled = false;
    }
  });
}
"""


def _page(body):
    return (f'<!doctype html><html lang="ko"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>HappyBD 운영자 콘솔</title><style>{STYLE}</style><main>'
            f'<h1>HappyBD 운영자 콘솔</h1><p id="status" role="status"></p>{body}</main>'
            f'<script>{SCRIPT}</script></html>').encode()


def _write_json(path, value):
    with TemporaryDirectory(dir=path.parent) as temporary:
        pending = Path(temporary) / path.name
        pending.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        os.replace(pending, path)


def _read_json(path):
    if path.is_symlink():
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _comparison_rows(value):
    if not isinstance(value, list):
        raise ValueError
    rows = []
    for row in value:
        fields = ("total", "equity", "annual_net", "exit_profit")
        if not isinstance(row["scenario"], str):
            raise ValueError
        numbers = [row[key] for key in fields] + [row["yields"][key] for key in YIELDS]
        if any(number is not None and type(number) not in (int, float) for number in numbers):
            raise ValueError
        scenario = "비교안" if PRIVATE_VALUE.search(row["scenario"]) else row["scenario"]
        rows.append({"scenario": scenario, **{key: row[key] for key in fields},
                     "yields": {key: row["yields"][key] for key in YIELDS}})
    return rows


class HappyBDAdmin:
    @property
    def _admin_enabled(self):
        return bool(getattr(self.server, "admin_token", None))

    def _admin_token_matches(self, value):
        return isinstance(value, str) and hmac.compare_digest(
            value.encode("utf-8"), self.server.admin_token.encode("utf-8")
        )

    def _admin_signature(self, payload):
        return hmac.digest(self.server.admin_token.encode(), payload.encode("ascii"), "sha256").hex()

    def _admin_cookie_valid(self):
        if not self._admin_enabled:
            return False
        for header in self.headers.get_all("Cookie", []):
            for part in header.split(";"):
                key, separator, value = part.strip().partition("=")
                if not separator or key.strip() != COOKIE:
                    continue
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1]
                match = re.fullmatch(r"([0-9]{1,12}\.[0-9a-f]{32})\.([0-9a-f]{64})", value)
                if match:
                    payload, signature = match.groups()
                    if (hmac.compare_digest(signature, self._admin_signature(payload))
                            and int(payload.split(".", 1)[0]) > time.time()):
                        return True
        return False

    def _admin_authorized(self):
        if not self._admin_enabled:
            return False
        authorization = self.headers.get("Authorization")
        if authorization is not None:
            scheme, _, value = authorization.partition(" ")
            if scheme.lower() == "bearer" and self._admin_token_matches(value):
                return True
        return self._admin_cookie_valid()

    def _admin_login(self, data):
        if not self._admin_token_matches(data.get("token")):
            return self._json(401, {"error": "운영자 토큰을 확인해 주세요."})
        payload = f"{int(time.time()) + SESSION_SECONDS}.{uuid4().hex}"
        base = self.server.base_path
        secure = "; Secure" if (self.server.public_origin or "").startswith("https://") else ""
        cookie = (f"{COOKIE}={payload}.{self._admin_signature(payload)}; Path={base or '/'}; "
                  f"Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Strict{secure}")
        body = json.dumps({"redirect": f"{base}/admin"}).encode()
        return self._bytes(200, "application/json; charset=utf-8", body, headers={"Set-Cookie": cookie})

    def _case_dir(self, number, *, listing=False):
        root = self.server.case_root
        valid = CASE_NUMBER.fullmatch(number) or (listing and LEGACY_CASE_NUMBER.fullmatch(number))
        if not valid or root.resolve() != root:
            raise FileNotFoundError
        path = root / number
        if path.resolve() != path or not path.is_dir():
            raise FileNotFoundError
        return path

    def _case_row(self, path, metadata):
        number = path.name
        prop = _read_json(path / "property.json")
        if not isinstance(prop, dict) or not isinstance(metadata, dict):
            raise TypeError
        project = prop["meta"]["project_name"]
        address = prop["site"]["address"]
        created = metadata["created_at"]
        state = metadata["status"]
        if not all(isinstance(field, str) for field in (project, address, created, state)):
            raise TypeError
        row = (
            f'<tr><th scope="row" class="case-number">{number}</th><td>{escape(project)}</td>'
            f'<td>{escape(address)}</td><td>{escape(created[:10])}</td>'
        )
        if LEGACY_CASE_NUMBER.fullmatch(number):
            return row + f'<td>{escape(state)}</td><td>—</td></tr>'
        url = f"{self.server.base_path}/api/admin/cases/{number}"
        options = "".join(f'<option{" selected" if option == state else ""}>{option}</option>'
                          for option in STATES)
        memo = metadata["memo"]
        if not isinstance(memo, str):
            raise TypeError
        pdf = path / "report.pdf"
        hidden = "" if pdf.is_file() and not pdf.is_symlink() else " hidden"
        return row + (
            f'<td><form method="post" data-action="{url}">'
            f'<label>상태 <select name="status">{options}</select></label>'
            f'<label>내부 메모<textarea name="memo" maxlength="4000">{escape(memo)}</textarea></label>'
            '<button>저장</button></form></td>'
            f'<td><form method="post" data-action="{url}/report"><button>평가서 만들기</button></form>'
            f'<a href="{url}/report.pdf" download="HappyBD-{number}.pdf"{hidden}>평가서 PDF</a></td></tr>'
        )

    def _admin_page(self):
        base = self.server.base_path
        if not self._admin_authorized():
            return self._bytes(401, "text/html; charset=utf-8", _page(
                f'<section><h2>운영자 로그인</h2><form method="post" data-action="{base}/api/admin/login">'
                '<label>운영자 토큰 <input type="password" name="token" required autofocus></label> '
                '<button>로그인</button></form></section>'
            ))
        root = self.server.case_root
        rows = []
        if root.is_dir() and root.resolve() == root:
            for path in sorted(root.iterdir()):
                try:
                    path = self._case_dir(path.name, listing=True)
                except (OSError, RuntimeError):
                    continue
                try:
                    metadata = _read_json(path / "case.json")
                    row = self._case_row(path, metadata)
                    rows.append((metadata["created_at"], row))
                except (OSError, ValueError, KeyError, RuntimeError, TypeError, AttributeError):
                    rows.append(("", f'<tr><th scope="row" class="case-number">{path.name}</th>'
                                     '<td colspan="5">손상된 의뢰</td></tr>'))
        body = "".join(row for _, row in sorted(rows, reverse=True))
        body = body or '<tr><td colspan="6">접수된 물건이 없습니다.</td></tr>'
        return self._bytes(200, "text/html; charset=utf-8", _page(
            f'<nav><a href="{base}/studio">분석 화면</a></nav>'
            '<p>의뢰인 정보·결제는 대표님 결정 후 연결</p>'
            '<section><h2>의뢰 물건</h2><table><thead><tr><th>번호</th><th>물건명</th>'
            '<th>주소</th><th>만든 날짜</th><th>상태·내부 메모</th><th>평가서</th></tr></thead>'
            f'<tbody>{body}</tbody></table></section>'
        ))

    def _create_case(self, data):
        prop = public_property(data["property"])
        result = analyze(prop)
        if "error" in result:
            return self._json(400, result)
        if not prop["site"]["address"].strip() or not prop["meta"]["project_name"].strip():
            raise ValueError
        comparison = _comparison_rows(data.get("comparison", []))
        root = self.server.case_root
        if root.resolve() != root:
            raise FileNotFoundError
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with CASE_NUMBER_LOCK:
            now = datetime.now(KST)
            prefix = f"HBD-{now:%Y%m%d}-"
            sequence = max((int(path.name[-3:]) for path in root.glob(f"{prefix}*")
                            if CASE_NUMBER.fullmatch(path.name)), default=0) + 1
            if sequence > 999:
                return self._json(503, {"error": "오늘 발급할 수 있는 의뢰 번호를 모두 사용했습니다."})
            number = f"{prefix}{sequence:03d}"
            with TemporaryDirectory(dir=root) as temporary:
                staging = Path(temporary) / number
                staging.mkdir(mode=0o700)
                _write_json(staging / "property.json", prop)
                _write_json(staging / "case.json", {
                    "status": STATES[0], "memo": "", "created_at": now.isoformat(),
                    "comparison": comparison,
                })
                staging.rename(root / number)
        return self._json(201, {"number": number, "url": f"{self.server.base_path}/admin"})

    def _generate_case_report(self, number):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or lengths not in ([], ["0"]):
            if self._json_body() is None:
                return
        try:
            try:
                directory = self._case_dir(number)
            except FileNotFoundError:
                return self._json(404, {"error": "의뢰 물건을 찾을 수 없습니다."})
            prop = _read_json(directory / "property.json")
            metadata = _read_json(directory / "case.json")
            with TemporaryDirectory(dir=directory) as temporary:
                pdf = Path(temporary) / "report.pdf"
                write_report_pdf(prop, pdf, number=number, comparison=metadata["comparison"])
                os.replace(pdf, directory / pdf.name)
        except Exception:
            return self._json(500, {"error": "평가서를 만들지 못했습니다"})
        return self._json(200, {"pdf": f"{self.server.base_path}/api/admin/cases/{number}/report.pdf"})

    def _map_cases(self):
        cases = []
        root = self.server.case_root
        if root.is_dir() and root.resolve() == root:
            for path in sorted(root.iterdir()):
                try:
                    directory = self._case_dir(path.name, listing=True)
                    prop = _read_json(directory / "property.json")
                    location = property_location(prop["site"])
                    if location:
                        cases.append({**location, "id": directory.name,
                                      "name": prop["meta"].get("project_name") or location["address"]})
                except (OSError, ValueError, KeyError, RuntimeError, AttributeError, TypeError):
                    continue
        return self._json(200, {"cases": cases})

    def _admin_route(self, method, path):
        if not self._admin_enabled:
            return self._json(404, {"error": "요청 경로를 찾을 수 없습니다."})
        if method == "GET" and path == "/admin":
            return self._admin_page()
        if method == "POST" and path == "/api/admin/login":
            data = self._json_body()
            return self._admin_login(data) if data is not None else None
        if not self._admin_authorized():
            return self._json(401, {"error": "운영자 인증이 필요합니다."})
        parts = path.split("/")
        try:
            if method == "GET" and path == "/api/admin/map/cases":
                return self._map_cases()
            if method == "GET" and parts[:5] == ["", "api", "admin", "map", "cases"] and len(parts) == 6:
                directory = self._case_dir(parts[5], listing=True)
                return self._json(200, with_verified_heights(_read_json(directory / "property.json")))
            if method == "POST" and path == "/api/admin/cases":
                data = self._json_body()
                return self._create_case(data) if data is not None else None
            if parts[:4] != ["", "api", "admin", "cases"] or len(parts) not in (5, 6):
                raise FileNotFoundError
            number = parts[4]
            if method == "POST" and parts[5:] == ["report"]:
                return self._generate_case_report(number)
            directory = self._case_dir(number)
            metadata_path = directory / "case.json"
            if method == "GET" and parts[5:] == ["report.pdf"]:
                pdf = directory / "report.pdf"
                if pdf.is_symlink():
                    raise FileNotFoundError
                return self._bytes(200, "application/pdf", pdf.read_bytes(),
                                   headers={"Content-Disposition": f'attachment; filename="HappyBD-{number}.pdf"'})
            if method == "POST" and len(parts) == 5:
                data = self._json_body()
                if data is None:
                    return
                status, memo = data.get("status"), data.get("memo")
                if status not in STATES or not isinstance(memo, str) or len(memo) > 4000:
                    raise ValueError
                with CASE_LOCKS_GUARD:
                    lock = CASE_LOCKS.get(directory)
                    if lock is None:
                        lock = CASE_LOCKS[directory] = Lock()
                with lock:
                    metadata = _read_json(metadata_path)
                    _write_json(metadata_path, {**metadata, "status": status, "memo": memo})
                return self._json(200, {"status": status})
            raise FileNotFoundError
        except (FileNotFoundError, RuntimeError):
            return self._json(404, {"error": "의뢰 물건 또는 파일을 찾을 수 없습니다."})
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            return self._json(400, {"error": "물건 입력값, 상태 또는 메모를 확인해 주세요."})
        except OSError:
            return self._json(500, {"error": "파일을 처리하지 못했습니다. 서버 상태를 확인해 주세요."})
