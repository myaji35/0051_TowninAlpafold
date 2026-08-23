// ISS-405 tenant-matcher 단위 테스트
import { readFileSync } from 'node:fs';
import { strict as assert } from 'node:assert';

const src = readFileSync(new URL('../viz/plugins/tenant-matcher.js', import.meta.url), 'utf-8');
const win = {};
new Function('window', 'console', src)(win, console);
const M = win.TenantMatcher;

const results = [];
function test(name, fn) {
  try {
    fn();
    results.push({ name, pass: true });
    console.log(`✅ ${name}`);
  } catch (e) {
    results.push({ name, pass: false, err: e.message });
    console.log(`❌ ${name}\n   ${e.message}`);
  }
}

const fullUnit = { unit_id: 'U-1', area_m2: 120, floor: 1, water_supply: true, hood: true, parking: true };
const fullContext = {
  demand: Object.fromEntries(['카페','음식점','편의점','세탁','의원','약국','학원','헬스','미용','펫'].map((c) => [c, 0.8])),
  supply: Object.fromEntries(['카페','음식점','편의점','세탁','의원','약국','학원','헬스','미용','펫'].map((c) => [c, 1])),
  trend: Object.fromEntries(['카페','음식점','편의점','세탁','의원','약국','학원','헬스','미용','펫'].map((c) => [c, 'up'])),
};

test('0. TenantMatcher 로드 + API 함수 노출', () => {
  assert.ok(M);
  ['match', 'computeScore', 'crossJudge', 'topDrivers'].forEach((k) => assert.equal(typeof M[k], 'function'));
  assert.ok(Object.keys(M.CATEGORY_REQUIREMENTS).length >= 8);
});

test('1. WEIGHTS 절대값 합 = 1.00', () => {
  const sum = Object.values(M.WEIGHTS).reduce((s, w) => s + Math.abs(w), 0);
  assert.ok(Math.abs(sum - 1) < 0.001);
});

test('1b. WEIGHTS는 동결되고 명세의 4축이다', () => {
  assert.ok(Object.isFrozen(M.WEIGHTS));
  assert.deepEqual(Object.keys(M.WEIGHTS), ['demand_fit', 'supply_gap', 'building_synergy', 'trend']);
});

test('2. 후드 없는 호실은 음식점 하드게이트에서 배제', () => {
  const r = M.match({ existing_tenants: [] }, { ...fullUnit, hood: false }, fullContext);
  const food = r.excluded.find((x) => x.category === '음식점');
  assert.ok(food);
  assert.ok(food.reasons.includes('후드 배기 불가'));
});

test('2b. 면적 미달 업종은 하드게이트에서 배제', () => {
  const r = M.match({ existing_tenants: [] }, { ...fullUnit, area_m2: 15 }, fullContext);
  assert.ok(r.excluded.find((x) => x.category === '카페').reasons.some((x) => x.includes('면적')));
});

test('2c. null 물리 필드는 배제하지 않고 warnings에 기록', () => {
  const unit = { unit_id: 'U-null', area_m2: 100, floor: 1, water_supply: null, hood: null, parking: null };
  const r = M.match({ existing_tenants: [] }, unit, fullContext);
  assert.ok(r.ranked.find((x) => x.category === '음식점'));
  const food = r.ranked.find((x) => x.category === '음식점');
  assert.ok(food.warnings.includes('급배수 확인 필요'));
  assert.ok(food.warnings.includes('후드 배기 확인 필요'));
});

test('2d. null 면적·층도 배제하지 않고 warnings에 기록', () => {
  const r = M.match({ existing_tenants: [] }, { ...fullUnit, area_m2: null, floor: null }, fullContext);
  const cafe = r.ranked.find((x) => x.category === '카페');
  assert.ok(cafe);
  assert.ok(cafe.warnings.includes('면적 확인 필요') && cafe.warnings.includes('층 확인 필요'));
});

test('3. 수요高+공급 공백은 opportunity이고 공급 기여가 양수', () => {
  const r = M.computeScore({ demand_fit: 0.9, supply_gap: 0.9, building_synergy: 0.5, trend: 0.5 });
  assert.equal(r.cross_judgment, 'opportunity');
  assert.ok(r.contributions.supply_gap > 0);
});

test('3b. 같은 공급 공백이라도 수요低이면 trap이고 공급 기여가 음수', () => {
  const opportunity = M.computeScore({ demand_fit: 0.9, supply_gap: 0.9, building_synergy: 0.5, trend: 0.5 });
  const trap = M.computeScore({ demand_fit: 0.1, supply_gap: 0.9, building_synergy: 0.5, trend: 0.5 });
  assert.equal(trap.cross_judgment, 'trap');
  assert.ok(trap.contributions.supply_gap < 0);
  assert.ok(opportunity.score > trap.score);
});

test('3c. 공급 공백이 작으면 saturated이며 감점', () => {
  const r = M.computeScore({ demand_fit: 0.9, supply_gap: 0.1, building_synergy: 0.5, trend: 0.5 });
  assert.equal(r.cross_judgment, 'saturated');
  assert.ok(r.contributions.supply_gap < 0);
});

test('4. 기존 카페가 있으면 동일 조건의 카페 점수가 낮아진다', () => {
  const none = M.match({ existing_tenants: [] }, fullUnit, fullContext).ranked.find((x) => x.category === '카페');
  const existing = M.match({ existing_tenants: ['카페'] }, fullUnit, fullContext).ranked.find((x) => x.category === '카페');
  assert.ok(existing.score < none.score, `${existing.score} < ${none.score} 기대`);
});

test('4b. 카니발은 building_synergy 기여도도 낮춘다', () => {
  const none = M.match({ existing_tenants: [] }, fullUnit, fullContext).ranked.find((x) => x.category === '카페');
  const existing = M.match({ existing_tenants: ['카페'] }, fullUnit, fullContext).ranked.find((x) => x.category === '카페');
  assert.ok(existing.axis_contributions.building_synergy < none.axis_contributions.building_synergy);
});

test('5. demand=null이면 축 제외 + confidence 0.68', () => {
  const r = M.match({ existing_tenants: [] }, fullUnit, { ...fullContext, demand: null });
  assert.ok(r.excluded_axes.includes('demand_fit'));
  assert.equal(r.axis_status.demand_fit, 'missing');
  assert.ok(Math.abs(r.confidence - 0.68) < 0.001);
});

test('5b. 결측축 제외 후 사용축 가중치 합은 1.00으로 재정규화', () => {
  const r = M.computeScore({ demand_fit: null, supply_gap: 0.8, building_synergy: 0.6, trend: 1 });
  const sum = Object.values(r.normalized_weights).reduce((s, w) => s + w, 0);
  assert.ok(r.excluded_axes.includes('demand_fit'));
  assert.ok(Math.abs(sum - 1) < 0.001, `sum=${sum}`);
  assert.ok(r.confidence < 1);
});

test('6. 등급 경계값 4분기와 pLDDT 색상 매핑', () => {
  const expected = { low: '#C9485B', medium: '#FED766', high: '#5BC0EB', very_high: '#00529B' };
  const grade = (score) => score >= 90 ? 'very_high' : score >= 70 ? 'high' : score >= 50 ? 'medium' : 'low';
  [0, 49, 50, 69, 70, 89, 90, 100].forEach((score) => assert.ok(expected[grade(score)]));
  const r = M.match({ existing_tenants: [] }, fullUnit, fullContext);
  r.ranked.forEach((item) => assert.equal(item.grade.color, expected[item.grade.label]));
});

test('6b. grade 객체에는 actionLabel이 있다', () => {
  M.match({ existing_tenants: [] }, fullUnit, fullContext).ranked.forEach((item) => {
    assert.ok(item.grade.actionLabel);
  });
});

test('7. score는 극단·결측 입력에서도 항상 0~100 정수', () => {
  [{}, { demand_fit: -10, supply_gap: 99, building_synergy: -2, trend: 10 },
    { demand_fit: 1, supply_gap: 1, building_synergy: 1, trend: 1 },
    { demand_fit: 0, supply_gap: 0, building_synergy: 0, trend: 0 }].forEach((f) => {
    const score = M.computeScore(f).score;
    assert.ok(Number.isInteger(score) && score >= 0 && score <= 100, `score=${score}`);
  });
});

test('7b. match 결과에도 source/confidence 메타와 정수 점수가 있다', () => {
  const r = M.match({ existing_tenants: [] }, fullUnit, fullContext);
  assert.ok(r.source && typeof r.confidence === 'number');
  r.ranked.forEach((x) => assert.ok(Number.isInteger(x.score) && x.score >= 0 && x.score <= 100));
});

const failed = results.filter((r) => !r.pass);
console.log(`\n━━━ tenant-matcher 단위 테스트 ━━━`);
console.log(`총 ${results.length} · 통과 ${results.length - failed.length} · 실패 ${failed.length}`);
if (failed.length) {
  failed.forEach((f) => console.log(`  ❌ ${f.name}: ${f.err}`));
  process.exit(1);
}
