"""Lodging registration, zoning and building-use review rules."""

from copy import deepcopy
import re

from . import rule

TOURISM_BASIS = "관광진흥법 제3조·제4조, 같은 법 시행령 제2조·제5조 및 별표 1"
HYGIENE_BASIS = "공중위생관리법 제2조·제3조, 같은 법 시행령 제4조 및 시행규칙 별표 1"
BUILDING_USE = "건축법 시행령 별표 1 제15호"
USE_CHANGE_BASIS = "건축법 제19조 및 건축법 시행령 제14조"
PROPERTY_RIGHT = "대지 및 건물의 소유권 또는 사용권 확보"


def _lodging(law, procedure, use, facilities, subject, *, rooms=None, max_rooms=None, area=None):
    return rule(
        f"{law}, {BUILDING_USE}", law=law, procedure=procedure, min_rooms=rooms, max_rooms=max_rooms,
        min_room_area_m2=area, required_facilities=facilities, building_use=use, operator_requirements=subject,
    )


LODGING_TYPES = {
    "호스텔업": _lodging(
        TOURISM_BASIS, "등록", "관광숙박시설",
        "개별 관광객용 객실, 화장실·샤워장·취사장, 문화·정보 교류시설. 편의시설은 공동 이용 가능", PROPERTY_RIGHT,
    ),
    "가족호텔업": _lodging(
        TOURISM_BASIS, "등록", "관광숙박시설",
        "객실별 또는 층별 공동 취사시설, 욕실 또는 샤워시설, 외국어 서비스 체제", PROPERTY_RIGHT, rooms=30, area=19,
    ),
    "의료관광호텔업": _lodging(
        f"{TOURISM_BASIS}, 의료 해외진출 및 외국인환자 유치 지원에 관한 법률 제6조",
        "등록", "관광숙박시설", "외국인 환자·동반자용 객실 및 편의시설",
        "외국인환자 유치 등록·실적 등 주체 요건은 관광진흥법 시행령 별표 1 현행본 확인", rooms=20, area=19,
    ),
    "소형호텔업": _lodging(
        TOURISM_BASIS, "등록", "관광숙박시설",
        "욕실 또는 샤워시설을 갖춘 객실, 부대시설 및 외국어 서비스 체제", PROPERTY_RIGHT, rooms=20, max_rooms=29,
    ),
    "관광호텔업": _lodging(
        TOURISM_BASIS, "등록", "관광숙박시설",
        "욕실 또는 샤워시설을 갖춘 객실, 외국어 서비스 체제", PROPERTY_RIGHT, rooms=30,
    ),
    "일반숙박업": _lodging(
        HYGIENE_BASIS, "신고", "일반숙박시설", "공중위생관리법 시행규칙 별표 1의 숙박업 시설·설비 기준",
        "관할 시·군·구에 영업신고",
    ),
    "생활숙박업": _lodging(
        HYGIENE_BASIS, "신고", "생활숙박시설", "취사시설 및 숙박업 시설·설비 기준",
        "관할 시·군·구에 영업신고. 주거용 이용 제한 확인",
    ),
}

ZONING_BASIS = "국토계획법 시행령 제71조 및 별표 2~22, 관할 시·군 조례"
GENERAL_RESIDENTIAL = ("제1종일반주거", "제2종일반주거", "제3종일반주거")
COMMERCIAL = ("중심상업", "일반상업", "근린상업", "유통상업")
RESTRICTED = ("제1종전용주거", "제2종전용주거", "보전녹지", "보전관리", "농림", "자연환경보전",
              "전용공업", "일반공업", "생산녹지", "생산관리")
LOCAL_REVIEW = ("준공업", "자연녹지", "계획관리")


def _permission(zone, business):
    tourist = LODGING_TYPES[business]["procedure"] == "등록"
    basis = ZONING_BASIS
    if zone in COMMERCIAL:
        status = "가능"
        condition = "조례와 지구단위계획의 불허용도, 주거지역 경계 이격 및 적용 예외를 확인"
    elif zone in GENERAL_RESIDENTIAL and tourist:
        basis += ", 관광진흥법 제15조 및 같은 법 시행령 제13조"
        status = "조건부"
        condition = "관광숙박업 사업계획 승인, 도로 접도 및 주거환경 요건과 적용 특례를 확인"
    elif zone in (*GENERAL_RESIDENTIAL, *RESTRICTED):
        status = "불가"
        condition = "용도지역 기준 불가 — 관광진흥법 등 개별 특례 확인"
    elif zone == "준주거":
        status = "조건부"
        condition = ("생활숙박시설의 입지 및 주거지역 경계 조건을 조례에서 확인" if business == "생활숙박업"
                     else "관할 조례상 숙박시설 허용 범위와 주거지역 경계 조건 확인")
    else:
        status = "조건부"
        condition = "시행령 별표와 관할 조례에 해당 업종의 허용 근거가 있는지 확인"
    return rule(basis, status=status, condition=condition)


ZONE_PERMISSION = {
    f"{zone}지역": {business: _permission(zone, business) for business in LODGING_TYPES}
    for zone in (*GENERAL_RESIDENTIAL, *COMMERCIAL, *RESTRICTED, *LOCAL_REVIEW, "준주거")
}


def lodging_requirements():
    return deepcopy(LODGING_TYPES)


def _specific_matches(text, aliases):
    hits = [(match.start(), match.end(), value)
            for alias, value in aliases for match in re.finditer(re.escape(alias), text)]
    return list(dict.fromkeys(value for start, end, value in sorted(hits, key=lambda hit: hit[0])
                              if not any(left <= start and end <= right and right - left > end - start
                                         for left, right, _ in hits)))


def _zones(zoning):
    text = "".join((zoning or "").split())
    return _specific_matches(text, ((zone.removesuffix("지역"), zone) for zone in ZONE_PERMISSION))


def zone_permission(zoning, address):
    """Return a preliminary permission row for every lodging business type."""
    matching = _zones(zoning)
    if not matching:
        return {business: rule(ZONING_BASIS, status="조건부", condition="용도지역과 관할 조례 확인")
                for business in LODGING_TYPES}
    severity = {"가능": 0, "조건부": 1, "불가": 2}
    rows = {}
    for business in LODGING_TYPES:
        strictest = max((ZONE_PERMISSION[zone][business] for zone in matching), key=lambda row: severity[row["status"]])
        row = dict(strictest)
        if len(matching) > 1:
            row["condition"] += f" · 여러 용도지역 걸침: {', '.join(matching)} — 면적 과반·건축법 제54조 확인"
        rows[business] = row
    if (address or "").lstrip().startswith("서울"):
        for row in rows.values():
            row["basis"] += ", 서울특별시 도시계획조례"
    return rows


FACILITY_GROUPS = {
    1: ("자동차 관련 시설군", ("자동차관련시설",)),
    2: ("산업 등 시설군", ("운수시설", "창고시설", "공장", "위험물저장및처리시설", "자원순환관련시설", "묘지관련시설", "장례시설")),
    3: ("전기통신시설군", ("방송통신시설", "발전시설")),
    4: ("문화집회시설군", ("문화및집회시설", "종교시설", "위락시설", "관광휴게시설")),
    5: ("영업시설군", ("판매시설", "운동시설", "숙박", "호텔", "호스텔", "다중생활시설")),
    6: ("교육 및 복지시설군", ("의료시설", "교육연구시설", "노유자시설", "수련시설", "유스호스텔", "야영장시설")),
    7: ("근린생활시설군", ("근린생활시설",)),
    8: ("주거업무시설군", ("단독주택", "공동주택", "업무시설", "오피스텔", "교정시설", "군사시설")),
    9: ("그 밖의 시설군", ("동물및식물관련시설",)),
}


def use_change(main_use):
    text = "".join((main_use or "").split())
    text = re.sub(r"(?:제2종)?근린생활시설(?:\(다중생활시설\)|중다중생활시설)", "다중생활시설", text)
    groups = _specific_matches(text, ((alias, group) for group, (_, aliases) in FACILITY_GROUPS.items() for alias in aliases))
    if not groups:
        return rule(USE_CHANGE_BASIS, current_group=None, target_group="영업시설군", procedure=None,
                    condition="건축물대장 주용도 및 시설군 확인")
    procedures = {"기재변경": 0, "신고": 1, "허가": 2}
    procedure = max(("허가" if group > 5 else "신고" if group < 5 else "기재변경" for group in groups),
                    key=procedures.__getitem__)
    condition = "같은 용도 유지 및 기재변경 예외는 관할 건축부서 확인"
    if len(groups) > 1:
        condition += " · 복합 용도 — 용도별 면적 확인"
    return rule(USE_CHANGE_BASIS, current_group=" / ".join(FACILITY_GROUPS[group][0] for group in groups),
                target_group="영업시설군", procedure=procedure, condition=condition)


def special_zone_flags(designations):
    flags = []
    for entry in designations or ():
        name = entry.get("name") if isinstance(entry, dict) else entry
        if not isinstance(name, str):
            continue
        text = "".join(name.split())
        if "교육환경보호구역" in text:
            flags.append(rule("교육환경 보호에 관한 법률 제8조·제9조", name=name,
                              message="교육환경보호구역 금지행위 및 심의 대상 여부 확인"))
        if "지구단위계획" in text:
            flags.append(rule("국토계획법 제52조·제54조", name=name,
                              message="지구단위계획 결정도·시행지침의 불허용도 확인"))
    return flags

def conversion_review(zoning, address, current_uses, rooms, floor_room_areas, *, new_build=False):
    """Review the proposed room count and gross floor area per room."""
    known_zone = bool(_zones(zoning))
    permissions = zone_permission(zoning, address)
    changes = [use_change(use) for use in current_uses] or [use_change(None)]
    procedures = {
        "허가": "용도변경 허가", "신고": "용도변경 신고", "기재변경": "건축물대장 기재변경 여부 확인",
        None: "현재 용도와 용도변경 절차 확인",
    }
    building_steps = (["신축 건축허가·신고 확인"] if new_build else
                      list(dict.fromkeys(procedures[change["procedure"]] for change in changes)))
    rows = []
    for name, requirements in LODGING_TYPES.items():
        permission = permissions[name]
        status = permission["status"] if known_zone else "확인 필요"
        notes = [permission["condition"]]
        minimum = requirements["min_rooms"]
        maximum = requirements["max_rooms"]
        area = requirements["min_room_area_m2"]
        if minimum or maximum:
            limit = f"{minimum}~{maximum}실" if maximum else f"{minimum}실 이상"
            notes.append(f"객실 기준 {limit}")
            if rooms is None:
                if status != "불가":
                    status = "확인 필요"
            elif rooms < minimum or (maximum and rooms > maximum):
                status = "불가"
                notes.append("계획 객실 수가 기준을 벗어남")
        if area:
            notes.append(f"객실당 {area}㎡ 이상")
            if any(estimate < area for estimate in floor_room_areas):
                status = "불가"
                notes.append("층 전체 면적을 객실 수로 나눈 값이 기준 미달")
            else:
                if status == "가능":
                    status = "조건부" if floor_room_areas else "확인 필요"
                notes.append("도면에서 개별 객실 면적 확인")
        if not new_build and any(change["procedure"] is None for change in changes) and status == "가능":
            status = "확인 필요"
        steps = list(building_steps)
        if requirements["procedure"] == "등록":
            steps.append("관광숙박업 사업계획 승인 여부 확인")
        steps.append(f"{name} {requirements['procedure']}")
        rows.append({
            "name": name, "status": status, "notes": notes,
            "basis": list(dict.fromkeys((permission["basis"], requirements["basis"], USE_CHANGE_BASIS)
                                        if not new_build else
                                        (permission["basis"], requirements["basis"], "건축법 제11조·제14조"))),
            "procedures": steps, "facilities": requirements["required_facilities"],
            "operator_requirements": requirements["operator_requirements"],
        })
    return rows
