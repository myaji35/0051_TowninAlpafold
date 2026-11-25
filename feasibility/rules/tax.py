"""Tax criteria and limited calculations for the review form."""

from . import rule


def _acquisition(basis, acquisition_rate=None, rural_rate=None, education_rate=None, note=None):
    rates = (acquisition_rate, rural_rate, education_rate)
    total = round(sum(rates), 6) if all(rate is not None for rate in rates) else None
    return rule(basis, acquisition_rate=acquisition_rate, rural_rate=rural_rate,
                education_rate=education_rate, total_rate=total, note=note)


ACQUISITION = {
    "유상": _acquisition("지방세법 제11조·제151조, 농어촌특별세법 제5조", 0.04, 0.002, 0.004,
                      "농지 외 부동산의 일반 유상취득 기준"),
    "원시취득": _acquisition("지방세법 제11조·제151조, 농어촌특별세법 제5조", 0.028, 0.002, 0.0016,
                         "신축 등 원시취득 기준"),
    "대도시 법인 중과": _acquisition("지방세법 제13조 및 같은 법 시행령 제26조",
                              note="대도시 중과 대상, 업종별 예외 및 부가세목 적용 여부 확인"),
}

PROPERTY_TAX = {
    "건축물": rule("지방세법 제111조", rate=0.0025),
    "별도합산 토지": rule("지방세법 제110조·제111조 및 같은 법 시행령 제109조",
                    assessment_ratio=0.70, brackets=((200_000_000, 0.002), (1_000_000_000, 0.003), (None, 0.004))),
    "도시지역분": rule("지방세법 제112조", rate=0.0014),
    "지방교육세": rule("지방세법 제151조", rate=0.20),
}
COMPREHENSIVE = {
    "별도합산 토지": rule("종합부동산세법 제13조·제14조", deduction=8_000_000_000, rates=(0.005, 0.007),
                    note="공정시장가액비율 및 과세구간 확인"),
}
TRANSFER = {
    "개인 부동산": rule("소득세법 제55조·제95조·제104조", rates=(0.06, 0.45),
                    note="단기 보유 중과, 장기보유특별공제 및 적용 요건 확인"),
}
CORPORATE = {
    "법인 소득": rule("법인세법 제55조", brackets=None, rates=None, note="과세표준별 적용 세율의 현행본 확인"),
}
VAT = {
    "건물": rule("부가가치세법 제29조·제30조", rate=0.10, note="토지·건물 가액 안분 확인"),
    "토지": rule("부가가치세법 제26조", rate=None, exempt=True),
    "사업의 포괄양도": rule("부가가치세법 제10조 및 같은 법 시행령 제23조", rate=None,
                        note="재화의 공급으로 보지 않는 사업 양도 요건 확인"),
}


def acquisition_tax(price, kind):
    """Return the combined acquisition-related tax in won when a rate is available."""
    row = ACQUISITION.get(kind)
    rate = row["total_rate"] if row else None
    return price * rate if price is not None and price >= 0 and rate is not None else None


def land_property_tax(official_total):
    """Apply the separate-aggregate land brackets to the assessed property-tax base."""
    if official_total is None or official_total < 0:
        return None
    land = PROPERTY_TAX["별도합산 토지"]
    taxable = official_total * land["assessment_ratio"]
    tax, lower = 0, 0
    for upper, rate in land["brackets"]:
        ceiling = taxable if upper is None else min(taxable, upper)
        tax += (ceiling - lower) * rate
        if ceiling == taxable:
            break
        lower = upper
    return tax
