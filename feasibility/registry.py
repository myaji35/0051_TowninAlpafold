"""Extract a limited, redacted summary from Korean real-estate registry PDFs."""

import re
import subprocess

SECTION = re.compile(r"^\s*【\s*(갑\s*구|을\s*구|표\s*제\s*부|주요\s*등기사항\s*요약)\s*】")
ROW = re.compile(r"^\s*(\d+(?:-\d+)?)\s{2,}(\S.*)$")
COLUMN = re.compile(r"\S+(?: \S+)*")
HEADER = re.compile(r"(접\s*수).*?(등\s*기\s*원\s*인).*?(권\s*리\s*자)")
DATE = re.compile(r"(\d{4})\s*(?:년\s*|[./-]\s*)(\d{1,2})\s*(?:월\s*|[./-]\s*)(\d{1,2})(?:\s*일)?")
AMOUNT = re.compile(r"(채권\s*최고\s*액|청구\s*금액)\s*[:：]?\s*(?:금\s*)?([\d,]+)\s*원?")
RIGHT_HOLDER = re.compile(
    r"(?:소유자|공유자|채권자|근저당권자|저당권자|전세권자|임차권자|가압류권자|권리자|수탁자|신탁자)"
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
    "소유권보존", "소유권이전", "소유권경정", "근저당권설정", "근저당권변경", "근저당권말소",
    "저당권설정", "저당권말소", "가압류", "압류", "가처분", "전세권설정", "임차권설정",
    "신탁", "경매개시결정", "말소",
)
CAUSES = ("상속", "매매", "증여", "설정계약", "변경계약", "해지", "변제", "신탁", "판결", "가압류결정", "압류")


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
        return name[0] + "○" * (len(name) - 1)
    return None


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
    purpose_column = list(COLUMN.finditer(lines[0]))[1][0]
    purpose, target_rank = _purpose(re.sub(r"\s+", "", purpose_column))
    receipt_parts, cause_parts = _registration_columns(lines, header)
    receipt = next((date for part in receipt_parts if (date := DATE.match(part))), None)
    cause_date = next((date for part in cause_parts if (date := DATE.match(part))), None)
    holders, amounts = [], {}
    for line in map(_redact, lines):
        for match in RIGHT_HOLDER.finditer(line):
            if (holder := _holder(match[1])) and holder not in holders:
                holders.append(holder)
        for label, value in AMOUNT.findall(line):
            amounts[re.sub(r"\s+", "", label)] = int(value.replace(",", ""))
    compact = re.sub(r"\s+", "", " ".join(cause_parts))
    cause = next((item for item in CAUSES if item in compact), None)
    result = {"rank": rank, "purpose": purpose, "receipt_date": None, "cause": cause, "holders": holders}
    if receipt and cause_date:
        year, month, day = map(int, receipt.groups())
        result["receipt_date"] = f"{year:04}-{month:02}-{day:02}"
    elif receipt or cause_date:
        result["receipt_date"] = "불명"
    if target_rank:
        result["target_rank"] = target_rank
    if section == "eul":
        result.update(max_claim=amounts.get("채권최고액"), claim_amount=amounts.get("청구금액"))
    return result


def parse_registry_text(text):
    """Return only structured, redacted values. Raw text is never returned."""
    result = {"gap": [], "eul": []}
    section = rank = header = None
    lines = []
    for line in text.splitlines():
        heading = SECTION.match(line)
        if heading:
            new_section = {"갑": "gap", "을": "eul"}.get(heading[1][0])
            if new_section != section:
                if rank:
                    result[section].append(_parse_row(rank, lines, section, header))
                section, rank, header, lines = new_section, None, None, []
            continue
        if section is None:
            continue
        columns = HEADER.search(line) if line.lstrip().startswith("순위") else None
        if columns:
            header = tuple(columns.start(index) for index in (1, 2, 3))
            continue
        row = ROW.match(line)
        if row:
            if rank:
                result[section].append(_parse_row(rank, lines, section, header))
            rank, lines = row[1], [line]
        elif rank:
            lines.append(line)
    if rank:
        result[section].append(_parse_row(rank, lines, section, header))
    return result


def parse_registry(path):
    try:
        result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path.resolve()), "-"],
                                capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {"gap": [], "eul": [], "status": "error", "reason": "등기부 텍스트 추출 실패"}
    parsed = parse_registry_text(result.stdout)
    if not any(parsed.values()):
        return {**parsed, "status": "error", "reason": "등기부 항목 미확보"}
    return {**parsed, "status": "ok", "reason": None}
