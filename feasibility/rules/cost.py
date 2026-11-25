"""Construction cost ranges per square metre for the review form."""

from . import rule


UNIT_COSTS = {
    kind: rule("시공사 견적 비교(법정 단가 없음)", min_per_m2=None, max_per_m2=None,
               note="단가 미확보(시공사 견적 2곳 확보)")
    for kind in ("신축 호텔", "신축 근린생활", "신축 오피스", "리모델링 대수선", "리모델링 인테리어")
}


def cost_range(area_m2, kind):
    """Return the lower and upper estimate in won; preserve unfilled endpoints."""
    row = UNIT_COSTS.get(kind)
    if row is None or area_m2 is None or area_m2 < 0:
        return None, None
    lower, upper = row["min_per_m2"], row["max_per_m2"]
    return (None if lower is None else area_m2 * lower, None if upper is None else area_m2 * upper)
