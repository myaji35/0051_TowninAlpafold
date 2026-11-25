"""Coverage and base floor area ratios from the supplied zoning tables."""

import re

SEOUL_RULES = {
    "제1종전용주거": (50, 100), "제2종전용주거": (40, 120),
    "제1종일반주거": (60, 150), "제2종일반주거": (60, 200), "제3종일반주거": (50, 250),
    "준주거": (60, 400), "중심상업": (60, 1000), "일반상업": (60, 800), "근린상업": (60, 600),
    "유통상업": (60, 600), "전용공업": (60, 200), "일반공업": (60, 200), "준공업": (60, 400),
    "보전녹지": (20, 50), "생산녹지": (20, 50), "자연녹지": (20, 50),
}
NATIONAL_CAPS = {
    "제1종전용주거": (50, 100), "제2종전용주거": (50, 150),
    "제1종일반주거": (60, 200), "제2종일반주거": (60, 250), "제3종일반주거": (50, 300),
    "준주거": (70, 500), "중심상업": (90, 1500), "일반상업": (80, 1300), "근린상업": (70, 900),
    "유통상업": (80, 1100), "전용공업": (70, 300), "일반공업": (70, 350), "준공업": (70, 400),
    "보전녹지": (20, 80), "생산녹지": (20, 100), "자연녹지": (20, 100),
}
SEOUL_DOWNTOWN_FAR = {"중심상업": 800, "일반상업": 600, "근린상업": 500}
RULE_FIELDS = ("coverage_limit_pct", "far_base_pct")


def zoning_limits(zoning, address):
    """Return matched limits and their field-level provenance, or an empty mapping."""
    text = re.sub(r"\s+", "", zoning or "")
    if not text:
        return {}
    seoul = bool(re.match(r"\s*(?:대한민국\s+)?서울(?:특별시)?(?=\s|$)", address))
    rules = SEOUL_RULES if seoul else NATIONAL_CAPS
    matches = [name for name in rules if name in text]
    if not matches:
        return {}
    zone = min(matches, key=lambda name: (-len(name), text.index(name)))
    coverage, far = rules[zone]
    far_note = ""
    if seoul and zone in SEOUL_DOWNTOWN_FAR and re.search(r"(?:^|\s)(?:종로구|중구)(?=\s|$)", address):
        far = SEOUL_DOWNTOWN_FAR[zone]
        far_note = " · 도심부 예외(4대문 안 여부 확인)"
    label = ("서울특별시 도시계획조례(용도지역 기준)" if seoul
             else "국토계획법 시행령 상한(시·군 조례 확인 필요)")
    source = {"kind": "공공" if seoul else "법정상한", "source": label, "status": "ok"}
    coverage_article, far_article = ("제54조", "제55조") if seoul else ("제84조", "제85조")
    return {
        "coverage_limit_pct": coverage, "far_base_pct": far,
        "source": {"coverage_limit_pct": {**source, "note": f"{coverage_article} 건폐율"},
                   "far_base_pct": {**source, "note": f"{far_article} 용적률{far_note}"}},
    }
