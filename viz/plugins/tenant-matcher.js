// ISS-405
// 호실 물리 조건 하드게이트 + 업종 적합도 4축 평가

(function() {
  'use strict';

  // ── 4축 가중치 (절대값 합 1.00) ──
  const WEIGHTS = Object.freeze({
    demand_fit:       0.32,
    supply_gap:       0.28,
    building_synergy: 0.22,
    trend:            0.18,
  });

  const _wsum = Object.values(WEIGHTS).reduce(function(sum, weight) {
    return sum + Math.abs(weight);
  }, 0);
  if (Math.abs(_wsum - 1.00) > 0.001) {
    console.error('[tenant-matcher] WEIGHTS abs-sum != 1.00:', _wsum);
  }

  // 물리 요건만 담는다. 매출·임대부담률 같은 미확보 사업 가정은 사용하지 않는다.
  const CATEGORY_REQUIREMENTS = Object.freeze({
    '카페':   Object.freeze({ min_area: 25, max_area: 180, floors: [1, 2], water_supply: true }),
    '음식점': Object.freeze({ min_area: 35, max_area: 300, floors: [1, 2], water_supply: true, hood: true }),
    '편의점': Object.freeze({ min_area: 30, max_area: 180, floors: [1], parking: false }),
    '세탁':   Object.freeze({ min_area: 20, max_area: 120, floors: [1], water_supply: true }),
    '의원':   Object.freeze({ min_area: 60, max_area: 500, floors: [1, 2, 3, 4, 5], parking: true }),
    '약국':   Object.freeze({ min_area: 20, max_area: 150, floors: [1], water_supply: true }),
    '학원':   Object.freeze({ min_area: 50, max_area: 500, floors: [2, 3, 4, 5] }),
    '헬스':   Object.freeze({ min_area: 100, max_area: 1000, floors: [-1, 1, 2, 3, 4, 5], water_supply: true, parking: true }),
    '미용':   Object.freeze({ min_area: 25, max_area: 180, floors: [1, 2], water_supply: true }),
    '펫':     Object.freeze({ min_area: 30, max_area: 250, floors: [1, 2], water_supply: true, parking: true }),
  });

  const AXES = Object.keys(WEIGHTS);
  const AXIS_LABELS = {
    demand_fit: '배후 수요',
    supply_gap: '인근 공급 공백',
    building_synergy: '건물 내 업종 구성',
    trend: '업종 추세',
  };
  const PLDDT_COLOR = { very_high: '#00529B', high: '#5BC0EB', medium: '#FED766', low: '#C9485B' };
  const ACTION_LABEL = { very_high: '적극 추천', high: '추천', medium: '신중 검토', low: '비추천' };
  const SOURCE = 'tenant-matcher.js (ISS-405 4축 가중치 모델)';

  function clamp01(x) {
    if (typeof x !== 'number' || isNaN(x)) return 0;
    return Math.max(0, Math.min(1, x));
  }

  /** 수요와 공급 공백을 함께 판정해 공급 0의 상반된 의미를 구분한다. */
  function crossJudge(demandScore, supplyGapScore) {
    const demand = clamp01(demandScore);
    const gap = clamp01(supplyGapScore);
    if (gap < 0.5) return 'saturated';
    return demand >= 0.5 ? 'opportunity' : 'trap';
  }

  /**
   * 이미 정규화된 4축 값으로 점수를 계산한다. null/undefined 축은 완전히 제외한다.
   * supply_gap은 A×B 판정에 따라 기여 방향이 달라진다.
   */
  function computeScore(features) {
    features = features || {};
    const usedAxes = AXES.filter(function(axis) {
      return typeof features[axis] === 'number' && !isNaN(features[axis]);
    });
    const excludedAxes = AXES.filter(function(axis) { return usedAxes.indexOf(axis) < 0; });
    const confidence = usedAxes.reduce(function(sum, axis) { return sum + WEIGHTS[axis]; }, 0);
    const contributions = {};
    const normalizedWeights = {};
    const judgment = (usedAxes.indexOf('demand_fit') >= 0 && usedAxes.indexOf('supply_gap') >= 0)
      ? crossJudge(features.demand_fit, features.supply_gap) : null;

    let raw = 0;
    usedAxes.forEach(function(axis) {
      const normalizedWeight = confidence > 0 ? WEIGHTS[axis] / confidence : 0;
      const value = clamp01(features[axis]);
      let signedValue = value;
      if (axis === 'supply_gap' && judgment === 'trap') signedValue = -value;
      if (axis === 'supply_gap' && judgment === 'saturated') signedValue = -(1 - value);
      // 시너지와 추세는 0.5를 중립으로 하여 약점도 실제 감점으로 표현한다.
      if (axis === 'building_synergy' || axis === 'trend') signedValue = value * 2 - 1;
      contributions[axis] = signedValue * normalizedWeight;
      normalizedWeights[axis] = normalizedWeight;
      raw += contributions[axis];
    });

    // raw의 의미상 범위 -1~+1을 UI 점수 0~100으로 변환한다.
    const score = Math.round(clamp01((raw + 1) / 2) * 100);
    return {
      score: score,
      contributions: contributions,
      raw: raw,
      normalized_weights: normalizedWeights,
      excluded_axes: excludedAxes,
      confidence: confidence,
      cross_judgment: judgment,
    };
  }

  function topDrivers(contributions, n) {
    return Object.entries(contributions || {})
      .map(function(entry) {
        return {
          factor: entry[0],
          contribution: entry[1],
          sign: entry[1] >= 0 ? '+' : '-',
          text: AXIS_LABELS[entry[0]] || entry[0],
        };
      })
      .sort(function(a, b) { return Math.abs(b.contribution) - Math.abs(a.contribution); })
      .slice(0, Math.max(0, n == null ? 3 : n));
  }

  function gradeFor(score) {
    const label = score >= 90 ? 'very_high' : score >= 70 ? 'high' : score >= 50 ? 'medium' : 'low';
    return { label: label, color: PLDDT_COLOR[label], actionLabel: ACTION_LABEL[label] };
  }

  /** 물리 조건 불충족은 reasons, 미확인은 warnings로 분리한다. */
  function hardGate(category, unit) {
    const req = CATEGORY_REQUIREMENTS[category];
    const reasons = [];
    const warnings = [];
    const data = unit || {};

    function unknown(field, label) {
      if (data[field] == null) {
        warnings.push(label + ' 확인 필요');
        return true;
      }
      return false;
    }

    if (!unknown('area_m2', '면적')) {
      if (data.area_m2 < req.min_area) reasons.push('최소 면적 ' + req.min_area + '㎡ 미달');
      if (data.area_m2 > req.max_area) reasons.push('최대 면적 ' + req.max_area + '㎡ 초과');
    }
    if (!unknown('floor', '층')) {
      if (req.floors.indexOf(data.floor) < 0) reasons.push('허용 층 아님');
    }
    [['water_supply', '급배수'], ['hood', '후드 배기'], ['parking', '주차']].forEach(function(pair) {
      const field = pair[0];
      const label = pair[1];
      if (req[field] !== true) return;
      if (unknown(field, label)) return;
      if (data[field] !== true) reasons.push(label + ' 불가');
    });
    return { category: category, excluded: reasons.length > 0, reasons: reasons, warnings: warnings };
  }

  function categoryValue(container, category) {
    if (container == null || typeof container !== 'object') return null;
    const value = container[category];
    return typeof value === 'number' && !isNaN(value) ? clamp01(value) : null;
  }

  function supplyGapValue(supply, category) {
    if (supply == null || typeof supply !== 'object') return null;
    const count = supply[category];
    if (typeof count !== 'number' || isNaN(count)) return null;
    // 반경 업소 0개=공백 1, 10개 이상=공백 0. 수요와의 교차 전에는 방향을 확정하지 않는다.
    return clamp01(1 - count / 10);
  }

  function buildingSynergy(project, category) {
    if (!project || !Array.isArray(project.existing_tenants)) return null;
    const sameCount = project.existing_tenants.filter(function(item) { return item === category; }).length;
    if (sameCount > 0) return clamp01(0.5 - sameCount * 0.25); // 동일 업종 카니발
    return 0.65; // 확인된 건물에 동일 업종이 없으면 약한 보완 효과
  }

  function trendValue(trend, category) {
    if (trend == null || typeof trend !== 'object') return null;
    const value = trend[category];
    if (value === 'up') return 1;
    if (value === 'flat') return 0.5;
    if (value === 'down') return 0;
    return null;
  }

  /** 모든 등록 업종을 하드게이트 후 평가해 적합도순으로 반환한다. */
  function match(project, unit, context) {
    project = project || {};
    context = context || {};
    const ranked = [];
    const excluded = [];

    Object.keys(CATEGORY_REQUIREMENTS).forEach(function(category) {
      const gate = hardGate(category, unit);
      if (gate.excluded) {
        excluded.push({ category: category, reasons: gate.reasons, warnings: gate.warnings });
        return;
      }
      const features = {
        demand_fit: categoryValue(context.demand, category),
        supply_gap: supplyGapValue(context.supply, category),
        building_synergy: buildingSynergy(project, category),
        trend: trendValue(context.trend, category),
      };
      const scored = computeScore(features);
      ranked.push({
        category: category,
        score: scored.score,
        grade: gradeFor(scored.score),
        top_drivers: topDrivers(scored.contributions, 3).map(function(driver) {
          return { sign: driver.sign, text: driver.text };
        }),
        cross_judgment: scored.cross_judgment,
        axis_contributions: scored.contributions,
        warnings: gate.warnings,
      });
    });
    ranked.sort(function(a, b) { return b.score - a.score || a.category.localeCompare(b.category); });

    // 축 상태는 업종별 키가 존재하는지가 아니라 context 데이터셋 확보 여부를 나타낸다.
    const axisStatus = {
      demand_fit: context.demand == null ? 'missing' : 'used',
      supply_gap: context.supply == null ? 'missing' : 'used',
      building_synergy: Array.isArray(project.existing_tenants) ? 'used' : 'missing',
      trend: context.trend == null ? 'missing' : 'used',
    };
    const excludedAxes = AXES.filter(function(axis) { return axisStatus[axis] === 'missing'; });
    const confidence = AXES.reduce(function(sum, axis) {
      return sum + (axisStatus[axis] === 'used' ? WEIGHTS[axis] : 0);
    }, 0);
    return {
      unit_id: unit && unit.unit_id,
      ranked: ranked,
      excluded: excluded,
      excluded_axes: excludedAxes,
      axis_status: axisStatus,
      confidence: confidence,
      source: SOURCE,
    };
  }

  window.TenantMatcher = {
    match: match,
    computeScore: computeScore,
    crossJudge: crossJudge,
    topDrivers: topDrivers,
    CATEGORY_REQUIREMENTS: CATEGORY_REQUIREMENTS,
    WEIGHTS: WEIGHTS,
  };
})();
