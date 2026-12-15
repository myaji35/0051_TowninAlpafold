"""Extract a limited, redacted summary from Korean real-estate registry PDFs."""

import re
import subprocess
from datetime import datetime, timedelta, timezone

HEADING = re.compile(r"^[ \t]*\[\s*(?P<kind>건물|집합건물|토지)\s*\][ \t]*(?P<address>.+)$", re.MULTILINE)
SECTION = re.compile(r"^\s*【\s*(갑\s*구|을\s*구|표\s*제\s*부|주요\s*등기사항\s*요약)\s*】")
ROW = re.compile(r"^\s*(\d+(?:-\d+)?)\s{2,}(\S.*)$")
COLUMN = re.compile(r"\S+(?: \S+)*")
HEADER = re.compile(r"(접\s*수).*?(등\s*기\s*원\s*인).*?(권\s*리\s*자)")
DATE = re.compile(r"(\d{4})\s*(?:년\s*|[./-]\s*)(\d{1,2})\s*(?:월\s*|[./-]\s*)(\d{1,2})(?:\s*일)?")
AMOUNT = re.compile(r"(채권\s*최고\s*액|청구\s*금액|거래\s*가액)\s*[:：]?\s*(?:금\s*)?([\d,]+)\s*원?")
RIGHT_HOLDER = re.compile(
    r"(소유자|공유자|채권자|근저당권자|저당권자|전세권자|임차권자|가압류권자|권리자|수탁자|신탁자)"
    r"\s*[:：]?\s+(?:지분\s+\d+분의\s*\d+\s+)?([^\n]+)"
)
CORPORATE = re.compile(
    r"(?:주식회사|유한회사|재단법인|사단법인|㈜|\(주\))\s*[가-힣A-Za-z0-9·]+"
    r"|[가-힣A-Za-z0-9·]+\s*(?:주식회사|유한회사|재단법인|사단법인|㈜|\(주\))"
    r"|[가-힣A-Za-z0-9·]{3,}\s*(?:은행|공사|공단|조합)|국민은행"
)
SENSITIVE = (
    (r"(?<![\d*○●#])[\d*○●#]{6}[ \t]*[-‐‑ ][ \t]*[\d*○●#]{7}(?![\d*○●#])", "######-#######"),
    (r"(?<=\()[ \t]*(?:\d{6}|\d{8})[ \t]*(?=\))", "######"),
    (r"(생년월일[ \t]*[:：]?[ \t]*)(?:\d{8}|\d{6})(?!\d)", r"\g<1>######"),
    (r"(?<!\d)(?:19|20)\d{2}\.[ \t]*\d{1,2}\.[ \t]*\d{1,2}(?!\d)", "######"),
    (r"(?<!\d)(?:19|20)\d{2}년[ \t]*\d{1,2}월[ \t]*\d{1,2}일[ \t]*(?=생)", "######"),
    (r"(?<!\d)(?:\(0\d{1,3}\)|0\d{1,3}|\+82[ .-]?(?:\(0\))?\d{1,3})"
     r"[ .-]?\d{3,4}[ .-]?\d{4}(?!\d)",
     "###-####-####"),
)
PURPOSES = (
    "가등기", "소유권보존", "소유권이전", "소유권경정", "근저당권설정", "근저당권변경", "근저당권말소",
    "저당권설정", "저당권말소", "가압류", "압류", "가처분", "전세권설정", "임차권설정",
    "신탁", "경매개시결정", "말소",
)
CAUSES = ("상속", "매매", "증여", "설정계약", "변경계약", "해지", "변제", "신탁", "판결", "가압류결정", "압류")
OWNERSHIP = {"소유권보존", "소유권이전", "소유권경정"}
RESTRICTIONS = {"가압류", "압류", "가처분", "경매개시결정", "가등기", "신탁"}
CADASTRAL_ADDRESS = re.compile(
    r"(?<!\S)((?:(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)\s+)?"
    r"(?:[가-힣\d]+(?:시|도|구|군)\s+)*[가-힣\d]+(?:동|읍|면|리|가)"
    r"(?:\s+\d+가)?\s+((?:산\s*)?\d{1,4}(?:\s*-\s*\d{1,4})?))(?![\d.-])"
)
AREA = r"([\d,]+(?:\.\d+)?)\s*(?:㎡|[mM][²2]|제곱미터)"
LAND_CATEGORY = (
    r"전|답|과수원|목장용지|임야|광천지|염전|대|공장용지|학교용지|주차장|주유소용지|창고용지|"
    r"도로|철도용지|제방|하천|구거|유지|양어장|수도용지|공원|체육용지|유원지|종교용지|사적지|묘지|잡종지"
)


def _redact(text):
    for pattern, replacement in SENSITIVE:
        text = re.sub(pattern, replacement, text)
    return text


def _holder(text):
    candidate = re.split(r"\s{2,}|\s+(?=[\d#*○]|\([\d#*○])", text.strip(), maxsplit=1)[0]
    corporate = CORPORATE.fullmatch(candidate)
    if corporate:
        return corporate[0]
    personal = re.match(r"[가-힣A-Za-z]+", candidate)
    if personal:
        name = personal[0]
        if len(name) == 1:
            return "○○○"
        return name[0] + "○" * (len(name) - 1)
    return None


def _masked_holder(name):
    if isinstance(name, str) and re.fullmatch(r"[가-힣A-Za-z]○{1,30}|○○○", name):
        return name
    return "○○○"


def _purpose(text):
    end = text.find("말소")
    original = text if end < 0 else text[:end]
    purpose = next((item for item in PURPOSES if item in original), None)
    if end < 0:
        return purpose or "기타 등기", None
    if purpose:
        purpose = f'{re.sub(r"(설정|변경)$", "", purpose)}말소'
    target = re.search(r"(\d+(?:-\d+)?)번", original)
    return purpose or "말소", target[1] if target else None


def _registration_columns(lines, header):
    first = list(COLUMN.finditer(lines[0]))[2:]  # Rank and purpose.
    if header is None:
        # A pair of dates in a headerless row identifies the receipt and cause columns.
        if len(first) < 2 or not all(DATE.match(part[0]) for part in first[:2]):
            return [part[0] for part in first[:1] if DATE.match(part[0])], []
        receipt, cause = (part.start() for part in first[:2])
        rights = first[2].start() if len(first) > 2 else cause + (cause - receipt)
        header = (receipt, cause, rights)
    receipt, cause, rights = header
    receipt_parts, cause_parts = [], []
    for index, line in enumerate(lines):
        parts = first if index == 0 else COLUMN.finditer(line)
        for part in parts:
            text = part[0]
            # A rights label can drift left of its nominal column in layout text.
            if RIGHT_HOLDER.match(text) or AMOUNT.match(text) or part.start() >= (cause + rights) / 2:
                break
            if part.start() >= (receipt + cause) / 2:
                cause_parts.append(text)
            else:
                receipt_parts.append(text)
    return receipt_parts, cause_parts


def _parse_row(rank, lines, section, header):
    first_purpose = list(COLUMN.finditer(lines[0]))[1]
    purpose_parts = [first_purpose[0]]
    for line in lines[1:]:
        continuation = COLUMN.search(line)
        if continuation is None:
            continue
        if continuation.start() != first_purpose.start():
            break
        purpose_parts.append(continuation[0])
    purpose, target_rank = _purpose(re.sub(r"\s+", "", "".join(purpose_parts)))
    receipt_parts, cause_parts = _registration_columns(lines, header)
    receipt = next((date for part in receipt_parts if (date := DATE.match(part))), None)
    cause_date = next((date for part in cause_parts if (date := DATE.match(part))), None)
    holders, amounts = [], {}
    for line in map(_redact, lines):
        for match in RIGHT_HOLDER.finditer(line):
            role, name = match.groups()
            if purpose in OWNERSHIP and role not in ("소유자", "공유자"):
                continue
            if purpose == "근저당권설정" and role not in ("근저당권자", "채권자", "권리자"):
                continue
            if (holder := _holder(name)) and holder not in holders:
                holders.append(holder)
        for label, value in AMOUNT.findall(line):
            amounts[re.sub(r"\s+", "", label)] = int(value.replace(",", ""))
    compact = re.sub(r"\s+", "", " ".join(cause_parts))
    cause = next((item for item in CAUSES if item in compact), None)
    if section == "gap" and purpose in OWNERSHIP:
        holders = [_masked_holder(name) for name in holders]
    result = {"rank": rank, "purpose": purpose, "receipt_date": None, "cause": cause, "holders": holders}
    if receipt and cause_date:
        year, month, day = map(int, receipt.groups())
        result["receipt_date"] = f"{year:04}-{month:02}-{day:02}"
        if purpose in OWNERSHIP:
            year, month, day = map(int, cause_date.groups())
            result["cause_date"] = f"{year:04}-{month:02}-{day:02}"
    elif receipt or cause_date:
        result["receipt_date"] = "불명"
    if target_rank:
        result["target_rank"] = target_rank
    if section == "eul":
        result.update(max_claim=amounts.get("채권최고액"), claim_amount=amounts.get("청구금액"))
    elif "청구금액" in amounts:
        result["claim_amount"] = amounts["청구금액"]
    if section == "gap" and purpose == "소유권이전" and cause == "매매" and "거래가액" in amounts:
        result["trade_price"] = amounts["거래가액"]
    return result


def _parse_title(lines, kind):
    if not kind:
        return {}
    blocks = [[]]
    for line in lines:
        if ROW.match(line):
            blocks.append([])
        blocks[-1].append(line)
    parsed = {}
    for block in blocks:
        text = "\n".join(block)
        location = CADASTRAL_ADDRESS.search(text)
        if location:
            parsed.update(address=" ".join(location[1].split()), lot=re.sub(r"\s+", "", location[2]))
        if kind == "land":
            match = re.search(rf"(?<![가-힣])({LAND_CATEGORY})\s+(?:면적\s*[:：]?\s*)?{AREA}", text)
            if match:
                parsed.update(land_category=match[1], area_m2=float(match[2].replace(",", "")))
            else:
                category = re.search(rf"지\s*목\s*[:：]?\s*({LAND_CATEGORY})(?![가-힣])", text)
                area = re.search(AREA, text)
                if category:
                    parsed["land_category"] = category[1]
                if area:
                    parsed["area_m2"] = float(area[1].replace(",", ""))
        else:
            total = re.search(rf"연\s*면\s*적\s*[:：]?\s*{AREA}", text)
            floors = re.findall(rf"(?:(?:지하|지상|옥탑)\s*(?:\d+\s*)?|\d+\s*)층\s*[:：]?\s*{AREA}", text)
            if total:
                parsed["total_area_m2"] = float(total[1].replace(",", ""))
            elif floors:
                parsed["total_area_m2"] = sum(float(area.replace(",", "")) for area in floors)
    return parsed


def _live_rows(rows):
    cancelled = {row["target_rank"] for row in rows if "말소" in row["purpose"] and "target_rank" in row}
    return [row for row in rows if row["rank"] not in cancelled and "말소" not in row["purpose"]]


def _summarize(gap, eul):
    owners = [row for row in gap if row["purpose"] in OWNERSHIP]
    current = owners[-1] if owners else {}
    sales = [row for row in gap if row["purpose"] == "소유권이전" and row["cause"] == "매매"]
    mortgages = [{"rank": row["rank"], "max_claim": row["max_claim"], "holders": row["holders"]}
                 for row in eul if row["purpose"] == "근저당권설정"]
    restrictions = [{"section": section, "rank": row["rank"], "purpose": row["purpose"]}
                    for section, rows in (("gap", gap), ("eul", eul))
                    for row in rows if row["purpose"] in RESTRICTIONS]
    return {
        "current_owner": current.get("holders", []), "acquired_date": current.get("cause_date"),
        "acquired_cause": current.get("cause"),
        "last_trade_price": sales[-1].get("trade_price") if sales else None,
        "live_mortgages": mortgages, "live_mortgage_total": sum(row["max_claim"] or 0 for row in mortgages),
        "restrictions": restrictions,
    }


def restriction_label(record):
    section = "갑구" if record["section"] == "gap" else "을구"
    return f'{record["purpose"]}({section} {record["rank"]}순위)'


def parse_registry_text(text):
    """Return only structured, redacted values. Raw text is never returned."""
    result = {"gap": [], "eul": []}
    section = rank = header = row_header = None
    lines = []
    title_lines = []
    sections_read = []
    pdf_heading = None
    previous_line = ""
    for line in text.splitlines():
        heading = SECTION.match(line)
        if heading:
            new_section = {"갑": "gap", "을": "eul", "표": "title"}.get(heading[1][0])
            # 일부 PDF에서는 첫 표제부 기호 바로 앞에 동 제목이 나온다.
            if new_section == "title" and not sections_read and re.fullmatch(
                    r"\(?\d+동의건물의표시\)?", re.sub(r"\s+", "", previous_line)):
                title_lines.append(previous_line)
            if new_section and new_section not in sections_read:
                sections_read.append(new_section)
            if new_section != section:
                if rank:
                    result[section].append(_parse_row(rank, lines, section, row_header))
                section, rank, header, lines = new_section, None, None, []
            if section == "title":
                title_lines.append(line)
            continue
        if section is None:
            if not sections_read:
                pdf_heading = pdf_heading or HEADING.match(line)
                previous_line = line
            continue
        if section == "title":
            title_lines.append(line)
            continue
        columns = HEADER.search(line) if line.lstrip().startswith("순위") else None
        if columns:
            header = tuple(columns.start(index) for index in (1, 2, 3))
            continue
        row = ROW.match(line)
        if row:
            if rank:
                result[section].append(_parse_row(rank, lines, section, row_header))
            rank, lines, row_header = row[1], [line], header
        elif rank:
            lines.append(line)
    if rank:
        result[section].append(_parse_row(rank, lines, section, row_header))
    # 집합건물 표제부에는 대지권의 목적인 토지의 표시도 함께 나온다.
    title_text = re.sub(r"\s+", "", "".join(title_lines))
    if pdf_heading:
        kind = "land" if pdf_heading["kind"] == "토지" else "building"
    elif "건물의표시" in title_text:
        kind = "building"
    elif "토지의표시" in title_text:
        kind = "land"
    else:
        kind = None
    result.update(kind=kind, title=_parse_title(title_lines, kind), sections_read=sections_read,
                  summary=_summarize(_live_rows(result["gap"]), _live_rows(result["eul"])))
    return result


def parse_registry(path):
    try:
        if path.suffix.lower() == ".txt":
            text = path.read_text(encoding="utf-8-sig")
            source = "등기부(첨부 TXT)"
        else:
            result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path.resolve()), "-"],
                                    capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
            text, source = result.stdout, "등기부(첨부 PDF)"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"gap": [], "eul": [], "status": "error", "reason": "등기부 텍스트 추출 실패"}
    parsed = parse_registry_text(text)
    if not any(parsed[key] for key in ("gap", "eul", "title")):
        return {**parsed, "status": "error", "reason": "등기부 항목 미확보"}
    return {**parsed, "status": "ok", "reason": None, "source": source}


SERVER_SOURCE = "서버 보관 등기부"
KST = timezone(timedelta(hours=9))
VIEW_TIME = re.compile(
    r"열\s*람\s*일\s*시[ \t]*[:：]?[ \t]*" + DATE.pattern
    + r"\.?[ \t]+(?:(오전|오후)[ \t]+)?(\d{1,2})[:시][ \t]*(\d{1,2})"
      r"(?:[:분][ \t]*(\d{1,2})초?)?"
)


def _viewed_at(text):
    for match in VIEW_TIME.finditer(text):
        year, month, day, period, hour, minute, second = match.groups()
        hour = int(hour)
        if period and 1 <= hour <= 12:
            hour = hour % 12 + (12 if period == "오후" else 0)
        try:
            return datetime(int(year), int(month), int(day), hour, int(minute),
                            int(second or 0)).isoformat(sep=" ")
        except ValueError:
            continue
    return None


def server_registry_label(evidence):
    if not evidence or "viewed_at" not in evidence:
        return None
    return f'등기부 확보(서버 보관, 열람일 {evidence["viewed_at"] or "미확인"})'


def stale_registry(evidence):
    value = evidence.get("viewed_at")
    return bool(value and datetime.now(KST).replace(tzinfo=None) - datetime.fromisoformat(value)
                > timedelta(days=30))


def extract_pdf_text(body, *, first_page=False):
    pages = ["-f", "1", "-l", "1"] if first_page else []
    result = subprocess.run(
        ["pdftotext", *pages, "-layout", "-enc", "UTF-8", "-", "-"],
        input=body, capture_output=True, check=True, timeout=30,
    )
    return result.stdout.decode("utf-8")


def parse_registry_pdf(body, *, server_stored=False):
    """Read a text PDF from stdin so the uploaded bytes never become a file."""
    try:
        text = extract_pdf_text(body)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"status": "error", "reason": "등기부 텍스트 추출 실패"}
    if not text.strip():
        return {"status": "error", "reason": "글자 추출이 안 되는 스캔본입니다"}
    parsed = {**parse_registry_text(text), "status": "ok"}
    if server_stored:
        parsed.update(source=SERVER_SOURCE, viewed_at=_viewed_at(text))
    return registry_evidence(parsed) or {"status": "error", "reason": "등기부 항목 미확보"}


def registry_evidence(data, *, include_masks=True):
    """Select structured registry evidence safe for JSON, checks and publication."""
    if not isinstance(data, dict) or data.get("status") != "ok":
        return None

    def matching(value, pattern):
        return value if isinstance(value, str) and re.fullmatch(pattern, value) else None

    def amount(value):
        return value if type(value) in (int, float) and 0 <= value < float("inf") else None

    def rows(value):
        return (row for row in value if isinstance(row, dict)) if isinstance(value, list) else ()

    title_source = data.get("title")
    title_source = title_source if isinstance(title_source, dict) else {}
    title = {
        "lot": matching(title_source.get("lot"), r"(?:산)?[0-9]{1,4}(?:-[0-9]{1,4})?"),
        "land_category": matching(title_source.get("land_category"), LAND_CATEGORY),
        "area_m2": amount(title_source.get("area_m2")),
        "total_area_m2": amount(title_source.get("total_area_m2")),
    }
    title = {key: value for key, value in title.items() if value is not None}
    purposes = {*PURPOSES, "기타 등기", *(re.sub(r"(설정|변경)$", "", item) + "말소" for item in PURPOSES)}
    prepared = {}
    for section in ("gap", "eul"):
        prepared[section] = []
        for row in rows(data.get(section)):
            rank = matching(row.get("rank"), r"[0-9]{1,5}(?:-[0-9]{1,5})?")
            if rank is None:
                continue
            holders = row.get("holders")
            safe = {
                "rank": rank,
                "purpose": matching(row.get("purpose"), r"[가-힣 ]{1,16}"),
                "receipt_date": matching(row.get("receipt_date"), r"[0-9]{4}-[0-9]{2}-[0-9]{2}|불명"),
                "cause_date": matching(row.get("cause_date"), r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
                "cause": row.get("cause") if row.get("cause") in CAUSES else None,
                "max_claim": amount(row.get("max_claim")),
                "trade_price": amount(row.get("trade_price")),
                "holders": [_masked_holder(name) for name in holders]
                           if include_masks and isinstance(holders, list) else [],
            }
            if safe["purpose"] not in purposes:
                safe["purpose"] = "기타 등기"
            target = matching(row.get("target_rank"), r"[0-9]{1,5}(?:-[0-9]{1,5})?")
            if target:
                safe["target_rank"] = target
            prepared[section].append(safe)
    if not (title or prepared["gap"] or prepared["eul"]):
        return None
    sections = data.get("sections_read")
    source = "인터넷등기소 등기부등본 PDF"
    metadata = {}
    if data.get("source") == SERVER_SOURCE or (
        "viewed_at" in data and isinstance(data.get("source"), str)
        and data["source"].startswith(SERVER_SOURCE + " · 열람일 ")
    ):
        viewed_at = matching(data.get("viewed_at"), r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
        if viewed_at:
            try:
                datetime.fromisoformat(viewed_at)
            except ValueError:
                viewed_at = None
        metadata["viewed_at"] = viewed_at
        source = f'{SERVER_SOURCE} · 열람일 {viewed_at or "미확인"}'
    return {
        **prepared, **metadata, "status": "ok", "source": source,
        "sections_read": [key for key in ("title", "gap", "eul") if isinstance(sections, list) and key in sections],
        "kind": data.get("kind") if data.get("kind") in ("land", "building") else None,
        "title": title, "summary": _summarize(*(_live_rows(prepared[key]) for key in ("gap", "eul"))),
    }


def land_evidence(data, *, include_masks=True):
    document = registry_evidence(data, include_masks=include_masks)
    return document if document and document["kind"] == "land" else None


def owner_display(names, has_document):
    masked = []
    for name in names or []:
        # 생년월일이 병기된 자료표 값도 원문을 출력하지 않는다.
        if isinstance(name, str) and re.fullmatch(r"[가-힣A-Za-z]+\s+\((?:\d{6}|\d{8})\)", name):
            name = _holder(_redact(name))
        masked.append(_masked_holder(name))
    return " / ".join(masked) or (
        "미확인(갑구 소유자 정보 없음)" if has_document else "미확인(등기부 자료 없음)"
    )
