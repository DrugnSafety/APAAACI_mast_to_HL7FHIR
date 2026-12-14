'use strict';
// 2026-12-12 외부 검토(astra-6.3) WEB-01 … WEB-06 회귀 테스트.
// 앞부분은 web/shared.js 의 순수 로직, 뒷부분은 두 화면(퀘스트 index.html · 클래식 classic/index.html)을
// 실제 <script> 순서대로 vm 에 싣고 같은 시나리오를 돌린다 — 고친 것이 두 화면 모두에 걸려 있는지 본다.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const Shared = require('./shared.js');

const WEB = __dirname;

/* ======================= 순수 로직 ======================= */

// 서버 models/schemas.py normalize_class_token · determine_interpretation(MAST, class 만) 의 출력(2026-12-12 실행 결과).
// 음수 표기는 (?:^|[^\d\s]\s+)[-−–‐－﹣]\s*\d 가 보이면 None — 범위·이음표('1-2'·'0 - 1'·'Class-3')는 등급을 둔다.
// '(-1)'·'<-1'·'≤-1'·'x-1'·'Class—1' 은 서버가 아직 1급으로 읽는다 — 서버와 같게 둔다
const SERVER_CLASS_TABLE = [[0, 0, 'Negative'], [3, 3, 'Positive'], ['3', 3, 'Positive'], ['3.0', 3, 'Positive'], ['3.9', 3, 'Positive'],
  ['Class 3', 3, 'Positive'], ['class 6', 6, 'Positive'], ['Class 7', null, 'Unknown'], ['3급', 3, 'Positive'], ['3级', 3, 'Positive'],
  ['３级', 3, 'Positive'], ['+', 1, 'Positive'], ['++', 2, 'Positive'], ['+++', 3, 'Positive'], ['+ +', 2, 'Positive'],
  ['+++++++', 6, 'Positive'], ['Ⅲ', 3, 'Positive'], ['ⅲ', 3, 'Positive'], ['III', 3, 'Positive'], ['iv', 4, 'Positive'],
  ['VI', 6, 'Positive'], ['VII', null, 'Unknown'], ['阴性', 0, 'Negative'], ['陰性', 0, 'Negative'], ['음성', 0, 'Negative'],
  ['Negative', 0, 'Negative'], ['NEG', 0, 'Negative'], ['-', 0, 'Negative'], ['--', null, 'Unknown'], ['P', null, 'Positive'],
  ['p', null, 'Positive'], ['Positive', null, 'Positive'], ['양성', null, 'Positive'], ['阳性', null, 'Positive'],
  ['陽性', null, 'Positive'], ['N', null, 'Negative'], ['n', null, 'Negative'], ['abc', null, 'Unknown'], ['±', null, 'Unknown'],
  ['+-', null, 'Unknown'], ['<0.35', 0, 'Negative'], ['-1', null, 'Unknown'], ['007', null, 'Unknown'], ['grade 2', 2, 'Positive'],
  ['−1', null, 'Unknown'], ['-2.5', null, 'Unknown'], ['– 3', null, 'Unknown'], ['- 1', null, 'Unknown'], ['-1.0', null, 'Unknown'],
  ['-0', null, 'Unknown'], ['-３', null, 'Unknown'], ['– 3级', null, 'Unknown'], ['－1', null, 'Unknown'], ['‐1', null, 'Unknown'],
  ['﹣1', null, 'Unknown'], ['Class -1', null, 'Unknown'], ['－１', null, 'Unknown'], ['1-2', 1, 'Positive'], ['0 - 1', 0, 'Negative'],
  ['2~3', 2, 'Positive'], ['Class-3', 3, 'Positive'], ['1 -2', 1, 'Positive'], ['1 - 2', 1, 'Positive'],
  ['Class - 1', null, 'Unknown'], ['grade -2', null, 'Unknown'], ['(-1)', 1, 'Positive'], ['x-1', 1, 'Positive'],
  ['+ -1', null, 'Unknown'], ['Class—1', 1, 'Positive'], ['−', null, 'Unknown'], ['–', null, 'Unknown'], ['－', null, 'Unknown'],
  ['<-1', 1, 'Positive'], ['≤-1', 1, 'Positive'], [-1, null, 'Unknown'], [-2.5, null, 'Unknown']];

test('WEB-03 classGrade: 서버 normalize_class_token 과 같은 등급을 낸다', () => {
  for (const [tok, grade] of SERVER_CLASS_TABLE) assert.equal(Shared.classGrade(tok), grade, JSON.stringify(tok));
  for (const empty of [null, undefined, '', '   ']) assert.equal(Shared.classGrade(empty), null);
});

test('WEB-03 classInterp: 서버 determine_interpretation 과 같은 판정 — 읽을 수 없는 등급은 음성이 아니라 Unknown', () => {
  for (const [tok, , interp] of SERVER_CLASS_TABLE) assert.equal(Shared.classInterp(tok), interp, JSON.stringify(tok));
  assert.equal(Shared.classInterp(''), null);     // 비어 있으면 등급으로는 정하지 않는다
  assert.equal(Shared.classInterp(null), null);
});

test('WEB-03 deriveInterp: 수치 없이 Class 만 고친 행 — "++"·"Ⅲ"·"P"·"3급" 은 양성, 모르는 표기는 Unknown(음성 아님)', () => {
  const row = (class_value, value = null) => ({ allergen_name: 'Peanut', class_value, value });
  for (const c of ['++', 'Ⅲ', 'P', '3급', 'Class 2', 3, '2']) assert.equal(Shared.deriveInterp(row(c), 'MAST'), 'Positive', String(c));
  for (const c of ['0', 0, '阴性', 'N', '-']) assert.equal(Shared.deriveInterp(row(c), 'MAST'), 'Negative', String(c));
  for (const c of ['abc', 'Class 9', '±', 'VII']) {
    assert.equal(Shared.deriveInterp(row(c), 'UniCAP'), 'Unknown', String(c));
    assert.notEqual(Shared.deriveInterp(row(c), 'MAST'), 'Negative');
  }
  // 수치가 양성이면 읽을 수 없는 등급이어도 양성(측정값이 근거)
  assert.equal(Shared.deriveInterp(row('abc', 5), 'MAST'), 'Positive');
  // 등급과 수치가 엇갈리면 어느 쪽으로도 단정하지 않는다
  assert.equal(Shared.deriveInterp(row('0', 5), 'MAST'), 'Unknown');
  assert.equal(Shared.deriveInterp(row('3', 0.1), 'MAST'), 'Unknown');
  assert.equal(Shared.deriveInterp(row('3', 5), 'MAST'), 'Positive');
  assert.equal(Shared.deriveInterp(row(null, 0.2), 'MAST'), 'Negative');
  // 이름만 있고 수치·class 가 없는 행: 서버 result_status 'unknown' — 음성으로 메우지 않는다(예전 브라우저는 음성)
  assert.equal(Shared.deriveInterp(row(null, null), 'MAST'), 'Unknown');
  // class 3 + 0.1: 서버는 class 로 양성(문진 목록에 넣는다). 화면은 class·수치가 반대라 막는다(서버보다 엄격, 양성 목록은 같다)
  assert.equal(Shared.isPositive(row('3', 0.1), 'MAST'), true);
  assert.equal(Shared.deriveInterp({ mean_mm: 4 }, 'SPT'), 'Positive');
});

test('WEB-03 rowInterp/isPositive: 명시된 양성·음성(토글·서버)을 먼저 따르고, 없을 때만 표 값으로 정한다', () => {
  assert.equal(Shared.isPositive({ class_value: '0', interpretation: 'Positive' }, 'MAST'), true);
  assert.equal(Shared.rowInterp({ class_value: '++', interpretation: 'Unknown' }, 'MAST'), 'Positive');
  assert.equal(Shared.rowInterp({ allergen_name: 'X', class_value: 'abc', interpretation: 'Unknown' }, 'MAST'), 'Unknown');
  assert.equal(Shared.rowUnresolved({ allergen_name: 'X', class_value: 'abc' }, 'MAST'), true);
  assert.equal(Shared.rowNeedsCheck({ allergen_name: 'X', class_value: '2' }, 'MAST'), false);
  assert.equal(Shared.rowNeedsCheck({ allergen_name: 'X', class_value: '2', review_flags: ['lod_with_class'] }, 'MAST'), true);
});

// 서버 questionnaire_service 의 전신 반응 게이트와 같은 모양
const FOOD_Q = {
  allergen_index: { agn0: { name: 'Peanut', korean_name: '땅콩', category: 'food' }, agn1: { name: 'Egg white', korean_name: '난백', category: 'food' } },
  answer_prefill: {},
  sections: [{ id: 'food', title: '음식', questions: [
    { id: 'food_symptoms__agn0', type: 'multi', title: '땅콩', applies_to: ['agn0'], options: [{ value: 'none', label: '없음', exclusive: true }, { value: 'anaphylaxis', label: '아나필락시스' }] },
    { id: 'food_symptoms__agn1', type: 'multi', title: '난백', applies_to: ['agn1'], options: [{ value: 'none', label: '없음', exclusive: true }, { value: 'anaphylaxis', label: '아나필락시스' }] },
    { id: 'food_systemic', type: 'single', title: '전신 반응', applies_to: [], options: [{ value: 'yes', label: '예' }, { value: 'no', label: '아니오' }] },
    { id: 'food_systemic_foods', type: 'multi', title: '어떤 음식', applies_to: [], reveal_if: { question: 'food_systemic', equals: 'yes' },
      options: [{ value: 'agn0', label: '땅콩' }, { value: 'agn1', label: '난백' }] },
    { id: 'food_systemic_sev__agn1', type: 'single', title: '중증도', applies_to: ['agn1'], reveal_if: { question: 'food_systemic_foods', includes_any: ['agn1'] },
      options: [{ value: 'severe', label: '심함' }] },
    { id: 'any_of_q', type: 'single', title: 'x', applies_to: [], reveal_if_any: [{ question: 'food_systemic', equals: 'yes' }, { question: 'food_symptoms__agn0', includes_any: ['anaphylaxis'] }],
      options: [{ value: 'a', label: 'a' }] },
  ] }],
};

test('WEB-04 pruneHiddenAnswers: 상위 답을 바꾸면 숨은 후속 답을 연쇄로 지운다', () => {
  const answers = { food_symptoms__agn1: ['none'], food_systemic: 'no', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'severe', any_of_q: 'a' };
  const removed = Shared.pruneHiddenAnswers(FOOD_Q, answers);
  assert.deepEqual(removed.sort(), ['any_of_q', 'food_systemic_foods', 'food_systemic_sev__agn1']);
  assert.deepEqual(answers, { food_symptoms__agn1: ['none'], food_systemic: 'no' });
});

test('WEB-04 pruneHiddenAnswers: 보이는 문항의 답·조건 없는 문항의 답은 그대로 둔다', () => {
  const answers = { food_systemic: 'yes', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'severe', food_symptoms__agn0: ['anaphylaxis'], any_of_q: 'a' };
  assert.deepEqual(Shared.pruneHiddenAnswers(FOOD_Q, answers), []);
  assert.equal(answers.food_systemic_sev__agn1, 'severe');
  // reveal_if_any 는 조건 하나만 맞아도 보인다
  const a2 = { food_systemic: 'no', food_symptoms__agn0: ['anaphylaxis'], any_of_q: 'a' };
  Shared.pruneHiddenAnswers(FOOD_Q, a2);
  assert.equal(a2.any_of_q, 'a');
  assert.deepEqual(Shared.pruneHiddenAnswers(null, {}), []);
});

test('WEB-05 clearPairedName: 이름 한 칸을 손으로 고치면 짝 이름과 종류를 비운다', () => {
  const r = { allergen_name: 'Peanut', korean_name: '새우', category: 'food', subcategory: 'shellfish' };
  assert.equal(Shared.clearPairedName(r, 'allergen_name'), 'korean_name');
  assert.deepEqual(r, { allergen_name: 'Peanut', korean_name: '', category: null, subcategory: null });
  const k = { allergen_name: 'Shrimp', korean_name: '땅콩', category: 'food' };
  assert.equal(Shared.clearPairedName(k, 'korean_name'), 'allergen_name');
  assert.equal(k.allergen_name, '');
  assert.equal(Shared.clearPairedName(k, 'value'), null);
});

test('WEB-02 panelKey: 양성 목록(순서·이름)이 바뀔 때만 달라진다', () => {
  const ocr = () => ({ test_type: 'MAST', results: [
    { allergen_name: 'Peanut', korean_name: '땅콩', value: 5, class_value: 3, interpretation: 'Positive' },
    { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive' },
    { allergen_name: 'Cat', korean_name: '고양이', value: 0.1, class_value: 0, interpretation: 'Negative' }] });
  const base = Shared.panelKey(ocr());
  const del = ocr(); del.results.splice(0, 1);
  const ren = ocr(); ren.results[0].allergen_name = 'Shrimp';
  const tog = ocr(); tog.results[0].interpretation = 'Negative';
  const add = ocr(); add.results[2].interpretation = 'Positive';
  const typ = ocr(); typ.test_type = 'UniCAP';
  for (const changed of [del, ren, tog, add, typ]) assert.notEqual(Shared.panelKey(changed), base);
  const negEdit = ocr(); negEdit.results[2].value = 0.2;      // 음성 행의 수치만 고친 것은 문진과 무관하다
  const posVal = ocr(); posVal.results[0].value = 7;          // 같은 항원의 수치만 바뀐 것도 답의 대상은 그대로다
  assert.equal(Shared.panelKey(negEdit), base);
  assert.equal(Shared.panelKey(posVal), base);
  assert.equal(Shared.panelKey(null), '');
});

// 서버(services/ocr_validation.py)가 새로 다는 검토 표시 3종 — 화면 문구가 세 언어 모두 있고, 한국어는 서버 문구와 같다
// 검증3 W7: OCR 쪽 새 행 표시 3종(name_conflict · bound_unparsed · size_value_mismatch)
const NEW_FLAGS = ['interpretation_conflict', 'repeated_rows', 'output_truncated', 'name_conflict', 'bound_unparsed', 'size_value_mismatch'];
test('검토 표시 문구: 새 표시 6종이 ko/en/zh 에 있고 한국어는 서버 문구와 같다', () => {
  const I18N = require('./i18n.js');
  const py = fs.readFileSync(path.join(WEB, '..', 'services', 'ocr_validation.py'), 'utf8');
  for (const code of NEW_FLAGS) {
    const m = new RegExp(`"${code}":\\s*"([^"]+)"`).exec(py);
    assert.ok(m, `서버에 ${code} 문구가 없다`);
    assert.equal(I18N.DICT.ko[`flag.${code}`], m[1], code);
    for (const lang of ['en', 'zh']) assert.ok(I18N.DICT[lang][`flag.${code}`], `${lang} flag.${code}`);
  }
});

/* ---------- 검증 2차(2026-12-12): SPT 생리식염수 대조 보정·다른 척도 단위 — 서버 양성 목록과 같아야 한다 ---------- */
// 서버 services/relevance_service.RelevanceService._is_positive(행, 검사 종류, 대조 mm) 출력(2026-12-12 실행 결과)
const SERVER_POSITIVE_TABLE = [
  ['SPT', 2, { mean_mm: 4 }, false], ['SPT', 2, { mean_mm: 5 }, true], ['SPT', 2, { mean_mm: 2 }, false],
  ['SPT', 2, { mean_mm: 4, interpretation: 'Positive' }, false], ['SPT', 2, { mean_mm: 6, interpretation: 'Negative' }, false],
  ['SPT', 0, { mean_mm: 4 }, true], ['SPT', null, { size_text: '5x3' }, true], ['SPT', 1, { size_text: '5x3' }, true],
  ['SPT', 2, { interpretation: 'Positive' }, true], ['SPT', null, { mean_mm: 2.5, interpretation: 'Positive' }, true],
  ['MAST', null, { unit: 'IU/L', interpretation: 'Positive' }, false], ['MAST', null, { unit: 'IU/L', class_value: '2' }, true],
  ['MAST', null, { unit: 'IU/L', class_value: '2', interpretation: 'Negative' }, true], ['MAST', null, { unit: 'kUA/L', value: 1.0 }, true],
  ['MAST', null, { unit: 'IU/mL', interpretation: 'Positive' }, true], ['MAST', null, { unit: 'ng/mL', value: 5.0 }, false]];

// 서버 relevance_service negative_control_mm · _is_positive · result_status 의 출력(2026-12-12 실행, 라운드 3 — 대조 0mm·크기 칸 우선·정성 class)
// [검사, 다른 행(대조), 환자 정보, 대상 행, 대조 mm, 양성인가, result_status]
const SERVER_R3_TABLE = [
  ["SPT", [{"allergen_name": "Saline", "value": 0}], {}, {"allergen_name": "Peanut", "mean_mm": 1, "interpretation": "Positive"}, 0.0, false, "equivocal"],
  ["SPT", [{"allergen_name": "Saline", "value": 0}], {}, {"allergen_name": "Peanut", "mean_mm": 2, "interpretation": "Positive"}, 0.0, false, "equivocal"],
  ["SPT", [{"allergen_name": "Saline", "value": 0}], {}, {"allergen_name": "Peanut", "value": 2, "interpretation": "Positive"}, 0.0, false, "equivocal"],
  ["SPT", [{"allergen_name": "Saline", "value": 0}], {}, {"allergen_name": "Peanut", "mean_mm": 5, "interpretation": "Positive"}, 0.0, true, "positive"],
  ["SPT", [], {"negative_control_mean_mm": 0}, {"allergen_name": "Peanut", "mean_mm": 2, "interpretation": "Positive"}, 0.0, false, "equivocal"],
  ["SPT", [], {}, {"allergen_name": "Peanut", "mean_mm": 2, "interpretation": "Positive"}, null, true, "positive"],
  ["SPT", [{"allergen_name": "Saline", "size_text": "4×4", "value": 0}], {}, {"allergen_name": "Peanut", "mean_mm": 5, "interpretation": "Positive"}, 4.0, false, "equivocal"],
  ["SPT", [{"allergen_name": "Saline", "size_text": "4×4", "value": 0}], {}, {"allergen_name": "Peanut", "mean_mm": 7}, 4.0, true, "positive"],
  ["SPT", [{"allergen_name": "Saline", "size_text": "", "value": 1}], {}, {"allergen_name": "Peanut", "mean_mm": 4}, 1.0, true, "positive"],
  ["SPT", [{"allergen_name": "Saline", "mean_mm": 0, "size_text": "3x3"}], {}, {"allergen_name": "Peanut", "mean_mm": 3}, 0.0, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "P", "interpretation": "Positive"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "P"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "양성", "value": 100, "interpretation": "Positive"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "POS"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "pos"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "Positive"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "阳性"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "陽性"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "N", "interpretation": "Positive"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "neg"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "음성"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "阴性"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "陰性"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "Negative"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "value": 0.1}, null, false, "unknown"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "value": 0.1, "interpretation": "Negative"}, null, false, "unknown"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "3"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "0", "interpretation": "Positive"}, null, false, "negative"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "P O S"}, null, true, "positive"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "abc"}, null, false, "unknown"],
  ["MAST", [], {}, {"allergen_name": "Peanut", "unit": "IU/L", "class_value": "-1"}, null, false, "unknown"]];

test('검증3 W8 크기 칸 숫자 하나(6 · 6 mm · 6mm)는 팽진 지름 — 서버 parse_wheal_mean · spt_wheal_mm 과 같다', () => {
  // 서버 parse_wheal_mean 출력(2026-12-12 실행)
  const T = ['5x3', '5×5 mm', '4,5 X 3', '6', '5/3', '', '5 x 3mm', '5x3 MM', '6 mm', '6mm', '6 MM', ' 6 ', '6.5', '0', '-', '?5'];
  assert.deepEqual(T.map(Shared.whealMean), [4, 5, 3.75, 6, null, null, 4, null, 6, 6, null, 6, 6.5, 0, null, null]);
  assert.equal(Shared.sptWhealMm({ size_text: '6 mm', value: 3 }), 6);          // 크기 칸이 수치보다 먼저
  assert.equal(Shared.sptWhealMm({ size_text: '5/3', value: 4 }), 4);           // 못 읽는 크기 칸 → 수치
  assert.equal(Shared.rowInterp({ allergen_name: 'X', size_text: '5/3' }, 'SPT'), 'Unknown');   // 수치도 없으면 판정할 수 없다(서버 unknown)
  assert.equal(Shared.rowInterp({ allergen_name: 'X', size_text: '-' }, 'SPT'), 'Negative');    // '-' 는 반응 없음
});

test('검증3 W5 강도를 모르면(다른 척도 단위의 정성 class) 단계 점을 그리지 않는다', () => {
  const Game = require('./game.js');
  for (const a of [{ strength: null }, {}, { strength: 'unknown' }, { class_value: 'P', test_value: 100, test_unit: 'IU/L', strength: null }]) {
    const p = Game.levelPips(a, 'MAST');
    assert.equal(p.max, 0, JSON.stringify(a)); assert.equal(p.n, 0, JSON.stringify(a));
    assert.equal(Game.ui.pipsHtml(p, 'x'), '', `점을 그렸다 ${JSON.stringify(a)}`);
  }
  assert.deepEqual(Game.levelPips({ strength: 'weak' }, 'MAST'), { n: 1, max: 3, kind: 'strength' });
  assert.deepEqual(Game.levelPips({ class_value: 2 }, 'MAST'), { n: 2, max: 6, kind: 'class' });
  assert.equal(Game.strengthScore({ strength: null }), 0);
});

// admin.js 의 산출물 보기(renderOutputs)를 그 소스 그대로 떼어 가짜 화면에서 돌린다
function adminOutputs(out, status) {
  const src = fs.readFileSync(path.join(WEB, 'admin', 'admin.js'), 'utf8');
  const pick = (a, b) => src.slice(src.indexOf(a), src.indexOf(b, src.indexOf(a)));
  const code = pick('  const esc = ', '  const nf = ') + pick('  const LANG_LABEL = ', '  const REL_LABEL = ') +
    pick('  async function renderOutputs(panel) {', '  // ---------------- 공통 ----------------');
  const els = new Map(), calls = [];
  const $ = (id) => { if (!els.has(id)) els.set(id, makeEl()); return els.get(id); };
  const panel = makeEl();
  const sb = { $, document: { createElement: (t) => makeEl(t) }, URL: {}, fetch: async () => ({ ok: true }),
    DOMParser: class { parseFromString(h) { return { querySelectorAll: () => [], documentElement: { outerHTML: `<html>${h}</html>` } }; } },
    showError: (e) => calls.push(['error', e.message]),
    api: async (p, o) => { calls.push([p, o && o.method]); return p.endsWith('/retry') ? { langs: { ko: { status: 'ready' }, en: { status: 'ready' }, zh: { status: 'ready' } } } : out; } };
  sb.state = { drawer: { lang: 'en', view: 'report', session: { id: 'sess-1', i18n: { ko: { status: 'ready' }, en: { status }, zh: { status: 'ready' } } } } };
  vm.createContext(sb);
  vm.runInContext(code + '\nthis.renderOutputs = renderOutputs;', sb);
  return { sb, els, calls, panel, run: () => sb.renderOutputs(panel) };
}

test('검증3 W6 관리자: stale 산출물은 내용 위에 "재생성 필요" 를 알리고, 다시 생성할 수 있다', async () => {
  const stale = { status: 'stale', stale: true, report_markdown: '# 옛 리포트', report_document_html: '<p>옛 리포트</p>', cardnews_html: '' };
  const a = adminOutputs(stale, 'stale');
  await a.run();
  const shown = a.els.get('outBody')._shown;
  assert.ok(shown, '산출물을 그리지 않았다(stale 은 관리자가 볼 수 있다)');
  assert.ok(shown.length === 2 && shown[0].className.includes('banner') && shown[0].innerHTML.includes('재생성 필요'), '내용 위에 재생성 필요 안내가 없다');
  assert.equal(shown[1].tagName, 'IFRAME');
  assert.ok(a.calls.some(([p]) => p === '/api/admin/sessions/sess-1/outputs/en'));
  assert.ok(a.panel.innerHTML.includes('id="outPdfRow"') && a.panel.innerHTML.includes('row hidden'), 'stale 산출물의 PDF 받기를 열었다(환자 경로는 내주지 않는다)');
  await fire(a.els.get('staleRetryBtn'), 'click', { target: a.els.get('staleRetryBtn') });
  assert.ok(a.calls.some(([p, m]) => p === '/api/admin/sessions/sess-1/i18n/retry' && m === 'POST'), '다시 생성을 부르지 않았다');
  await new Promise((r) => setImmediate(r));
  assert.equal(a.calls.filter(([p]) => p === '/api/admin/sessions/sess-1/outputs/en').length, 2, '다시 생성한 뒤 옛 산출물(캐시)을 그대로 보여 줬다');
  // 지금 판정의 산출물(stale 아님)은 안내 없이 그린다
  const b = adminOutputs(Object.assign({}, stale, { status: 'ready', stale: false }), 'ready');
  await b.run();
  assert.equal(b.els.get('outBody')._shown.length, 1);
});

/* ---------- 검증 4차(2026-12-12): 검토 관문이 막히는 행 · 숨은 답 ---------- */
test('검증4 R4-6 검사 대조 행은 수치·class 가 없어도 행 판정으로 다음 단계를 막지 않는다 — 검증 표시는 그대로 막는다', () => {
  const ctl = { allergen_name: 'Control', category: 'control', unit: 'kU/L', value: null, class_value: null, interpretation: 'Unknown' };
  assert.equal(Shared.rowUnresolved(ctl, 'MAST'), false);
  assert.equal(Shared.rowFlagged(ctl, 'MAST'), false);
  assert.equal(Shared.rowNeedsCheck(ctl, 'MAST'), false);
  assert.equal(Shared.rowFlagged(Object.assign({}, ctl, { review_flags: ['histamine_not_read'] }), 'MAST'), true, '검증 표시가 있는 대조는 막는다');
  // 판독 확인(Equivocal) 강조도 대조에는 붙이지 않는다 — 대조는 양성/음성을 고르는 행이 아니다
  const weakHist = { allergen_name: 'Histamine', mean_mm: 2.5, unit: 'mm' };
  assert.equal(Shared.rowInterp(weakHist, 'SPT'), 'Equivocal');
  assert.equal(Shared.rowNeedsCheck(weakHist, 'SPT'), false);
  assert.equal(Shared.rowNeedsCheck(Object.assign({}, weakHist, { allergen_name: 'Peanut' }), 'SPT'), true);
  // 이름만으로 알아보는 대조(서버 control_kind 와 같은 이름 규칙) — 크기를 못 읽어도 행 판정으로는 막지 않는다
  for (const name of ['Saline', 'Histamine', '히스타민', '생리식염수', '대조', 'Positive control', 'Control line'])
    assert.equal(Shared.rowUnresolved({ allergen_name: name, size_text: '?', unit: 'mm' }, 'SPT'), false, name);
  // 같은 모양의 항원 행은 예전처럼 막는다
  assert.equal(Shared.rowUnresolved(Object.assign({}, ctl, { allergen_name: 'Peanut', category: 'food' }), 'MAST'), true);
  assert.equal(Shared.rowUnresolved({ allergen_name: 'Controlled substance', size_text: '?' }, 'SPT'), true);
});

test('검증4 R4-6 대조 이름 규칙은 서버 data/category_rules.json control_patterns 와 같다', () => {
  const rules = JSON.parse(fs.readFileSync(path.join(WEB, '..', 'data', 'category_rules.json'), 'utf8')).control_patterns;
  assert.deepEqual(Shared.CONTROL_NAME_RES.map((rx) => [rx.source, rx.flags]), rules.map((r) => [r.pattern, 'i']));
});

test('검증4 R4-5 읽을 수 없는 class(±·abc)는 서버가 양성으로 세지 않는 한 판정하지 않는다 — 빈 class 는 예전 그대로', () => {
  const row = (cls, value, interp) => ({ allergen_name: 'Peanut', unit: 'kU/L', class_value: cls, value, interpretation: interp });
  for (const cls of ['±', 'abc', '-1', '?']) {
    assert.equal(Shared.rowInterp(row(cls, 0.1), 'MAST'), 'Unknown', cls);
    assert.equal(Shared.deriveInterp(row(cls, 0.1, 'Negative'), 'MAST'), 'Unknown', `${cls}: 표 값으로 다시 정한 판정`);
    assert.equal(Shared.isPositive(row(cls, 0.1), 'MAST'), false, `${cls}: 양성 목록은 서버(음성)와 같다`);
    assert.equal(Shared.rowInterp(row(cls, 0.1, 'Negative'), 'MAST'), 'Negative', `${cls}: 사용자가 고른 음성은 따른다`);
    assert.equal(Shared.rowInterp(row(cls, 5), 'MAST'), 'Positive', `${cls}: 수치만으로 서버가 양성으로 센다`);
  }
  for (const cls of [null, '', '  ']) assert.equal(Shared.rowInterp(row(cls, 0.1), 'MAST'), 'Negative', JSON.stringify(cls));
  assert.equal(Shared.rowInterp(Object.assign(row('±', 100), { unit: 'IU/L' }), 'MAST'), 'Equivocal');   // 다른 척도 단위는 class 만 본다(예전 그대로)
});

test('검증4 R4-4 SPT 크기를 못 읽은 행은 버튼으로 정하지 않는다 — 숫자를 적으면 풀린다', () => {
  const egg = { allergen_name: 'Egg', size_text: '0/5', interpretation: 'Negative', unit: 'mm' };
  assert.equal(Shared.sizeUnreadable(egg, 'SPT'), true);
  assert.equal(Shared.rowInterp(egg, 'SPT'), 'Unknown');            // 서버 result_status: unknown — 적힌 음성으로 정하지 않는다
  for (const [r, want] of [[{ size_text: '6x4' }, false], [{ size_text: '-' }, false], [{}, false], [{ size_text: '0/5', mean_mm: 0 }, false],
    [{ size_text: '0/5', value: 4 }, false], [{ size_text: '?5' }, true]]) assert.equal(Shared.sizeUnreadable(r, 'SPT'), want, JSON.stringify(r));
  assert.equal(Shared.sizeUnreadable(egg, 'MAST'), false);
});

// 서버 RelevanceService.spt_wheal_mm 을 (mean_mm × value × 크기 칸 × class) 격자로 돌린 결과(2026-12-12, class 규칙 반영본 — scratch spt_wheal_gen.py).
// 숫자 = 팽진(mm), U = 크기를 읽지 못함(None, True), - = 반응 없음(None, False). 격자 순서는 아래 반복 순서와 같다.
const SERVER_SPT_WHEAL = [
  '- - U U - - U U - - - U U - - - U U - - U U - - - U U - - - U U - - U U - - - U U - - - U U - - U U - - - U U',
  '- 0 0 U U 0 0 U U 0 0 0 U U 0 - - U U - - U U - - - U U - - - U U - - U U - - - U U - - - U U - - U U - - - U',
  'U - 4 4 4 4 4 4 4 4 4 4 4 4 4 4 U U U U U U U U U U U U U U U U U U U U U U U U U U U U 6 6 6 6 6 6 6 6 6 6 6',
  '6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 0 0 0 0 0 0 0 0 0 0',
  '0 0 0 0 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 6 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0',
  '0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0',
  '0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 4 4 4 4 4 4 4 4 4 4 4 4 4 4 0 0 0 0 0 0',
  '0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4',
  '4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4 4'].join(' ').split(' ');
test('검증5 sptWheal: 서버 spt_wheal_mm 과 같다 — 크기·수치 없이 class 칸만 양성 등급(3+)이면 반응 없음이 아니라 크기를 읽지 못함(924칸)', () => {
  const MEANS = [null, 4], VALUES = [null, 6, 0], SIZES = [null, '', ' ', '-', '0', '음성', 'NEG', 'n d', '5x3', '?5', '3+'];
  const CLASSES = [null, '', '3+', '1+', '0', '-', 'P', 'pos', 'N', '±', 'abc', '3', 'Class 2', '0+'];
  let i = 0;
  for (const mean_mm of MEANS) for (const value of VALUES) for (const size_text of SIZES) for (const class_value of CLASSES) {
    const [mm, unreadable] = Shared.sptWheal({ mean_mm, value, size_text, class_value });
    assert.equal(mm == null ? (unreadable ? 'U' : '-') : String(mm), SERVER_SPT_WHEAL[i], JSON.stringify({ mean_mm, value, size_text, class_value }));
    i++;
  }
  assert.equal(i, SERVER_SPT_WHEAL.length);
  // 화면: class 3+ · 크기 빈칸 · 적힌 음성 → 판정하지 않는다(서버 unknown). 적힌 양성이면 서버도 양성으로 센다
  const df = { allergen_name: 'D. farinae', class_value: '3+', size_text: '', interpretation: 'Negative' };
  assert.equal(Shared.sizeUnreadable(df, 'SPT'), true);
  assert.equal(Shared.rowInterp(df, 'SPT'), 'Unknown');
  assert.equal(Shared.serverStatus(Object.assign({}, df, { interpretation: 'Positive' }), 'SPT', null), 'positive');
  for (const cls of ['0', '', '-']) assert.equal(Shared.serverStatus(Object.assign({}, df, { class_value: cls }), 'SPT', null), 'negative', cls);
});

test('검증4 N-3 shownAnswers: 숨은 답을 뺀 사본 — 보내는 답(원본)은 지우지 않는다', () => {
  const answers = { food_symptoms__agn1: ['none'], food_systemic: 'no', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'severe', any_of_q: 'a' };
  const before = clone(answers);
  assert.deepEqual(Shared.shownAnswers(FOOD_Q, answers), { food_symptoms__agn1: ['none'], food_systemic: 'no' });
  assert.deepEqual(answers, before);
});

// 검증5 로 바뀌었다: 숨은 답은 고칠 때·보낼 때 지우되(dropHiddenAnswers) 심한 반응 근거만 남긴다. 숨은 답을 모두 지우는
// pruneHiddenAnswers 는 S.answers 에 쓰지 않는다(서버가 미해결 위험을 남기지 못한다) — 보이기·진행은 사본(shownAnswers)으로 정한다
test('검증5 두 화면 모두 답을 고칠 때·보낼 때 dropHiddenAnswers 로 숨은 답을 지운다 — 모두 지우는 pruneHiddenAnswers 는 S.answers 에 쓰지 않는다', () => {
  for (const f of ['app.js', 'classic/app.js']) {
    const src = fs.readFileSync(path.join(WEB, f), 'utf8');
    assert.ok(!/pruneHiddenAnswers\([^)]*S\.answers\)/.test(src), `${f}: S.answers 에서 심한 반응 근거까지 지운다`);
    assert.ok(/function condMet\(cond\) \{ return condMetIn\(cond, shownAnswers\(S\.questionnaire, S\.answers\)\); \}/.test(src), `${f}: 보이기에 숨은 답까지 쓴다(연쇄)`);
    const submit = src.slice(src.indexOf('async function submitClassify()'), src.indexOf("API.post('/api/classify'", src.indexOf('async function submitClassify()')));
    assert.ok(/dropHiddenAnswers\(S\.questionnaire, S\.answers, S\.qRetained\)/.test(submit), `${f}: 보내기 전에 숨은 답을 지우지 않는다(남김 표시와 함께)`);
  }
});

test('검증4 N-3 숨은 교차반응 답은 마무리 문항(food_general_react)에서 음식을 빼는 근거가 아니다', async () => {
  // 꽃가루 시기 '아니오'로 교차반응 문항이 숨었다 — 숨은 답(사과)이 마무리 문항의 사과 답을 지우면 안 된다
  const XQ = { allergen_index: { agn0: { name: 'Birch', korean_name: '자작나무', category: 'pollen_tree' } }, answer_prefill: {}, sections: [{ id: 'p', title: 'p', questions: [
    { id: 'pollen_season__spring_tree', type: 'single', title: 'x', applies_to: [], options: [{ value: 'yes', label: '예' }, { value: 'no', label: '아니오' }] },
    { id: 'crossreact__agn0', type: 'multi', title: 'x', applies_to: ['agn0'], reveal_if: { question: 'pollen_season__spring_tree', any: ['yes'] }, options: [{ value: 'Apple', label: '사과' }, { value: 'none', label: '없음', exclusive: true }] },
    { id: 'food_general_react', type: 'multi', title: 'x', applies_to: [], options: [{ value: 'Apple', label: '사과' }, { value: 'none', label: '없음', exclusive: true }] }] }] };
  const u = await bootUi('index.html');
  await u.run('loadDemo()');
  u.run(`S.questionnaire = ${JSON.stringify(XQ)}; S.answers = { pollen_season__spring_tree: 'no', crossreact__agn0: ['Apple'], food_general_react: ['Apple'] }`);
  assert.equal(u.run(`foodJudged().has('Apple')`), false);
  u.run('pruneFoodGeneral()');
  assert.deepEqual(clone(u.S.answers.food_general_react), ['Apple'], '숨은 교차반응 답 때문에 보이는 답을 지웠다');
  // 검증5: 답을 고치면(클릭) 숨은 답 가운데 심한 반응 근거가 아닌 것은 지운다 — 다시 열면 빈 문항이라 사과를 다시 묻는다
  u.run('dropHiddenAnswers(S.questionnaire, S.answers)');
  u.run(`S.answers.pollen_season__spring_tree = 'yes'`);
  assert.equal(u.S.answers.crossreact__agn0, undefined);
  assert.equal(u.run(`foodJudged().has('Apple')`), false, '지운 교차반응 답이 다시 열려 사과를 판정한 음식으로 봤다');
  // 클래식은 같은 규칙을 화면 안에서 쓴다(DOM 단계라 소스로 확인)
  const src = fs.readFileSync(path.join(WEB, 'classic', 'app.js'), 'utf8');
  const body = src.slice(src.indexOf('const refreshFoodGeneralOptions = () => {'), src.indexOf("block.querySelectorAll('.chip-opt')", src.indexOf('const refreshFoodGeneralOptions = () => {')));
  assert.ok(/shown = shownAnswers\(q, S\.answers\)/.test(body) && /const ans = shown\[qq\.id\]/.test(body), '클래식: 숨은 교차반응 답을 판정한 음식으로 본다');
});

/* ---------- 검증 5차(2026-12-12): 숨은 답은 지우고, 서버가 미해결 위험으로 남길 답만 남긴다 ---------- */
// 서버 services/questionnaire_service.py _risks_from_dropped 를 숨은 답 하나씩(문항 × 값) 돌린 결과(2026-12-12 실행,
// Birch agn0 pollen_tree + Apple agn1 food, scratch severe_parity.py). 기록이 생긴 칸만 SEVERE_TRUE 에 적었다 — 나머지 칸은 기록이 없다.
const SEVERE_GRID_Q = ["food_systemic_foods", "food_systemic", "oral_allergy_syndrome", "pollen_season__spring_tree", "food_general_react", "severity__pollen_spring_tree", "food_react__agn1", "other_symptom__agn1", "food_systemic_sev__agn0", "severity__agn0", "food_symptoms__agn0", "shellfish_react__agn0", "crossreact_sev__agn0", "crossreact__agn0", "food_systemic_sev__agn1", "severity__agn1", "food_symptoms__agn1", "shellfish_react__agn1", "crossreact_sev__agn1", "crossreact__agn1", "food_systemic_sev__agn2", "severity__agn2", "food_symptoms__agn2", "shellfish_react__agn2", "crossreact_sev__agn2", "crossreact__agn2", "food_systemic_sev__agn01", "severity__agn01", "food_symptoms__agn01", "shellfish_react__agn01", "crossreact_sev__agn01", "crossreact__agn01"];
const SEVERE_GRID_V = ["mild", "moderate", "severe", "anaphylaxis", "oral", "systemic", "none", "never", "yes", "no", "unsure", [], ["agn1"], ["agn0"], ["agn2"], ["other"], ["agn1", "other"], ["oral"], ["skin"], ["gi"], ["breathing"], ["anaphylaxis"], ["systemic"], ["none"], ["oral", "skin"], ["oral", "none"], ["Apple"], ["Apple", "Peach"]];
const SEVERE_TRUE = [["food_systemic_foods", ["agn1"]], ["food_systemic_foods", ["agn1", "other"]], ["crossreact_sev__agn0", "anaphylaxis"], ["crossreact_sev__agn0", "systemic"], ["food_systemic_sev__agn1", "mild"], ["food_systemic_sev__agn1", "moderate"], ["food_systemic_sev__agn1", "severe"], ["food_systemic_sev__agn1", "anaphylaxis"], ["food_systemic_sev__agn1", "oral"], ["food_systemic_sev__agn1", "systemic"], ["food_systemic_sev__agn1", "none"], ["food_systemic_sev__agn1", "never"], ["food_systemic_sev__agn1", "yes"], ["food_systemic_sev__agn1", "no"], ["food_systemic_sev__agn1", "unsure"], ["food_systemic_sev__agn1", []], ["food_systemic_sev__agn1", ["agn1"]], ["food_systemic_sev__agn1", ["agn0"]], ["food_systemic_sev__agn1", ["agn2"]], ["food_systemic_sev__agn1", ["other"]], ["food_systemic_sev__agn1", ["agn1", "other"]], ["food_systemic_sev__agn1", ["oral"]], ["food_systemic_sev__agn1", ["skin"]], ["food_systemic_sev__agn1", ["gi"]], ["food_systemic_sev__agn1", ["breathing"]], ["food_systemic_sev__agn1", ["anaphylaxis"]], ["food_systemic_sev__agn1", ["systemic"]], ["food_systemic_sev__agn1", ["none"]], ["food_systemic_sev__agn1", ["oral", "skin"]], ["food_systemic_sev__agn1", ["oral", "none"]], ["food_systemic_sev__agn1", ["Apple"]], ["food_systemic_sev__agn1", ["Apple", "Peach"]], ["severity__agn1", "severe"], ["severity__agn1", "anaphylaxis"], ["food_symptoms__agn1", "anaphylaxis"], ["food_symptoms__agn1", "systemic"], ["food_symptoms__agn1", ["skin"]], ["food_symptoms__agn1", ["gi"]], ["food_symptoms__agn1", ["breathing"]], ["food_symptoms__agn1", ["anaphylaxis"]], ["food_symptoms__agn1", ["systemic"]], ["food_symptoms__agn1", ["oral", "skin"]], ["shellfish_react__agn1", "anaphylaxis"], ["shellfish_react__agn1", "systemic"], ["shellfish_react__agn1", ["skin"]], ["shellfish_react__agn1", ["gi"]], ["shellfish_react__agn1", ["breathing"]], ["shellfish_react__agn1", ["anaphylaxis"]], ["shellfish_react__agn1", ["systemic"]], ["shellfish_react__agn1", ["oral", "skin"]], ["crossreact_sev__agn1", "anaphylaxis"], ["crossreact_sev__agn1", "systemic"], ["crossreact_sev__agn2", "anaphylaxis"], ["crossreact_sev__agn2", "systemic"], ["crossreact_sev__agn01", "anaphylaxis"], ["crossreact_sev__agn01", "systemic"]];
// 서버가 만든 실제 문진(Birch+Apple, 2026-12-12)에서 이 테스트에 쓰는 문항만 뗐다 — id·type·열림 조건·선택지 값은 그대로, 라벨은 값으로
const BIRCH_APPLE_Q = {"allergen_index": {"agn0": {"name": "Birch", "korean_name": "자작나무", "category": "pollen_tree"}, "agn1": {"name": "Apple", "korean_name": "사과", "category": "food"}}, "answer_prefill": {}, "sections": [{"id": "s", "title": "s", "questions": [{"id": "pollen_season__spring_tree", "type": "single", "title": "pollen_season__spring_tree", "applies_to": ["agn0"], "options": [{"value": "yes", "label": "yes"}, {"value": "no", "label": "no"}, {"value": "unsure", "label": "unsure"}]}, {"id": "severity__pollen_spring_tree", "type": "single", "title": "severity__pollen_spring_tree", "applies_to": ["agn0"], "reveal_if": {"question": "pollen_season__spring_tree", "any": ["yes"]}, "options": [{"value": "mild", "label": "mild"}, {"value": "moderate", "label": "moderate"}, {"value": "severe", "label": "severe"}, {"value": "anaphylaxis", "label": "anaphylaxis"}]}, {"id": "oral_allergy_syndrome", "type": "single", "title": "oral_allergy_syndrome", "applies_to": [], "options": [{"value": "yes", "label": "yes"}, {"value": "no", "label": "no"}, {"value": "unsure", "label": "unsure"}]}, {"id": "food_symptoms__agn1", "type": "multi", "title": "food_symptoms__agn1", "applies_to": ["agn1"], "options": [{"value": "oral", "label": "oral"}, {"value": "skin", "label": "skin"}, {"value": "gi", "label": "gi"}, {"value": "breathing", "label": "breathing"}, {"value": "anaphylaxis", "label": "anaphylaxis"}, {"value": "none", "label": "none", "exclusive": true}]}, {"id": "severity__agn1", "type": "single", "title": "severity__agn1", "applies_to": ["agn1"], "reveal_if": {"question": "food_symptoms__agn1", "includes_any": ["oral", "skin", "gi", "breathing", "anaphylaxis"]}, "options": [{"value": "mild", "label": "mild"}, {"value": "moderate", "label": "moderate"}, {"value": "severe", "label": "severe"}, {"value": "anaphylaxis", "label": "anaphylaxis"}]}, {"id": "crossreact__agn0", "type": "multi", "title": "crossreact__agn0", "applies_to": ["agn0"], "reveal_if_any": [{"question": "pollen_season__spring_tree", "any": ["yes", "unsure"]}, {"question": "oral_allergy_syndrome", "any": ["yes", "unsure"]}, {"question": "food_general_react", "includes_any": ["Apple", "Peach", "Pear", "Cherry", "plum/apricot", "Kiwi", "Carrot", "Celery", "Hazelnut", "Almond", "Peanut", "Soybean"]}], "options": [{"value": "Apple", "label": "Apple"}, {"value": "Peach", "label": "Peach"}, {"value": "Pear", "label": "Pear"}, {"value": "Cherry", "label": "Cherry"}, {"value": "plum/apricot", "label": "plum/apricot"}, {"value": "Kiwi", "label": "Kiwi"}, {"value": "Carrot", "label": "Carrot"}, {"value": "Celery", "label": "Celery"}, {"value": "Hazelnut", "label": "Hazelnut"}, {"value": "Almond", "label": "Almond"}, {"value": "Peanut", "label": "Peanut"}, {"value": "Soybean", "label": "Soybean"}, {"value": "none", "label": "none", "exclusive": true}]}, {"id": "crossreact_sev__agn0", "type": "single", "title": "crossreact_sev__agn0", "applies_to": ["agn0"], "reveal_if": {"question": "crossreact__agn0", "includes_any": ["Apple", "Peach", "Pear", "Cherry", "plum/apricot", "Kiwi", "Carrot", "Celery", "Hazelnut", "Almond", "Peanut", "Soybean"]}, "options": [{"value": "oral", "label": "oral"}, {"value": "systemic", "label": "systemic"}, {"value": "anaphylaxis", "label": "anaphylaxis"}]}, {"id": "crossreact__agn1", "type": "multi", "title": "crossreact__agn1", "applies_to": ["agn1"], "reveal_if_any": [{"question": "food_symptoms__agn1", "includes_any": ["oral", "skin", "gi", "breathing", "anaphylaxis"]}, {"question": "shellfish_react__agn1", "any": ["oral", "systemic"]}, {"question": "food_general_react", "includes_any": ["Almond", "Banana", "Apricot", "Celery", "Carrot", "Cherry", "Grape", "Maize (corn)"]}], "options": [{"value": "Almond", "label": "Almond"}, {"value": "Banana", "label": "Banana"}, {"value": "Apricot", "label": "Apricot"}, {"value": "Celery", "label": "Celery"}, {"value": "Carrot", "label": "Carrot"}, {"value": "Cherry", "label": "Cherry"}, {"value": "Grape", "label": "Grape"}, {"value": "Maize (corn)", "label": "Maize (corn)"}, {"value": "none", "label": "none", "exclusive": true}]}, {"id": "crossreact_sev__agn1", "type": "single", "title": "crossreact_sev__agn1", "applies_to": ["agn1"], "reveal_if": {"question": "crossreact__agn1", "includes_any": ["Almond", "Banana", "Apricot", "Celery", "Carrot", "Cherry", "Grape", "Maize (corn)"]}, "options": [{"value": "oral", "label": "oral"}, {"value": "systemic", "label": "systemic"}, {"value": "anaphylaxis", "label": "anaphylaxis"}]}, {"id": "food_general_react", "type": "multi", "title": "food_general_react", "applies_to": [], "options": [{"value": "Apple", "label": "Apple"}, {"value": "Peach", "label": "Peach"}, {"value": "Pear", "label": "Pear"}, {"value": "Cherry", "label": "Cherry"}, {"value": "plum/apricot", "label": "plum/apricot"}, {"value": "Kiwi", "label": "Kiwi"}, {"value": "Carrot", "label": "Carrot"}, {"value": "Celery", "label": "Celery"}, {"value": "Hazelnut", "label": "Hazelnut"}, {"value": "Almond", "label": "Almond"}, {"value": "Peanut", "label": "Peanut"}, {"value": "Soybean", "label": "Soybean"}, {"value": "Banana", "label": "Banana"}, {"value": "Apricot", "label": "Apricot"}, {"value": "Grape", "label": "Grape"}, {"value": "Maize (corn)", "label": "Maize (corn)"}, {"value": "none", "label": "none", "exclusive": true}]}, {"id": "food_systemic", "type": "single", "title": "food_systemic", "applies_to": [], "options": [{"value": "yes", "label": "yes"}, {"value": "no", "label": "no"}, {"value": "unsure", "label": "unsure"}]}, {"id": "food_systemic_foods", "type": "multi", "title": "food_systemic_foods", "applies_to": [], "reveal_if": {"question": "food_systemic", "equals": "yes"}, "options": [{"value": "agn1", "label": "agn1"}, {"value": "other", "label": "other"}]}, {"id": "food_systemic_sev__agn1", "type": "single", "title": "food_systemic_sev__agn1", "applies_to": ["agn1"], "reveal_if": {"question": "food_systemic_foods", "includes_any": ["agn1"]}, "options": [{"value": "mild", "label": "mild"}, {"value": "moderate", "label": "moderate"}, {"value": "severe", "label": "severe"}, {"value": "anaphylaxis", "label": "anaphylaxis"}]}]}]};
test('검증5 severeEvidence: 서버 _risks_from_dropped 가 미해결 위험으로 바꾸는 숨은 답과 같다(32문항 × 28값)', () => {
  const want = new Set(SEVERE_TRUE.map(r => JSON.stringify(r)));
  const Q = { allergen_index: { agn0: { category: 'pollen_tree' }, agn1: { category: 'food' } } };
  let n = 0;
  for (const q of SEVERE_GRID_Q) for (const v of SEVERE_GRID_V) { assert.equal(Shared.severeEvidence(q, v, Q), want.has(JSON.stringify([q, v])), `${q} = ${JSON.stringify(v)}`); n++; }
  assert.equal(n, 896);
  assert.equal(Shared.severeEvidence('severity__agn1', 'severe', null), false);   // 문진이 없으면 음식인지 모른다
});

test('검증5 dropHiddenAnswers: 숨은 답은 지우고, 심한 반응 근거와 그 근거를 음식에 잇는 교차반응 선택만 남긴다', () => {
  const Q = BIRCH_APPLE_Q;
  // (a) 꽃가루 시기를 '아니오'로 바꿨다 → 교차반응 두 문항이 숨는다. 아나필락시스와 그 음식(사과)은 남긴다 — 서버 _picked 가 사과를 읽는다
  const a = { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', severity__pollen_spring_tree: 'severe', crossreact__agn0: ['Apple'], crossreact_sev__agn0: 'anaphylaxis', food_symptoms__agn1: ['oral'], severity__agn1: 'mild', food_systemic: 'no' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, a), ['severity__pollen_spring_tree']);   // 꽃가루 중증도는 음식 근거가 아니다
  assert.deepEqual(a.crossreact__agn0, ['Apple']);
  assert.equal(a.crossreact_sev__agn0, 'anaphylaxis');
  assert.deepEqual(Object.keys(Shared.shownAnswers(Q, a)).sort(), ['food_symptoms__agn1', 'food_systemic', 'oral_allergy_syndrome', 'pollen_season__spring_tree', 'severity__agn1'], '남긴 답이 화면에 보인다');
  // (b) 음식 전신 반응을 '없음'으로 바꿨다 → 두 답 모두 그 자체로 근거다
  const b = { food_symptoms__agn1: ['oral'], severity__agn1: 'mild', food_systemic: 'no', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'anaphylaxis' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, b), []);
  // R5-3: 숨은 '해당 없음'은 근거가 아니다 — 남기면 다시 열릴 때 마무리 문항의 사과를 지웠다
  const r3 = { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', crossreact__agn0: ['none'] };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, r3), ['crossreact__agn0']);
  // R5-4: 숨은 '입·목만'은 근거가 아니다 — 남기면 다음에 고른 복숭아의 증상 범위가 됐다
  const r4 = { pollen_season__spring_tree: 'yes', crossreact__agn0: [], crossreact_sev__agn0: 'oral' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, r4), ['crossreact_sev__agn0']);
  assert.deepEqual(r4, { pollen_season__spring_tree: 'yes', crossreact__agn0: [] }, '보이는 답을 지웠다');
  // 숨은 아나필락시스는 남기되, 음식을 고르지 않은 교차반응 답('해당 없음')은 잇지 않는다 — 서버도 그 답에서 음식을 읽지 않는다
  const n1 = { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', crossreact__agn0: ['none'], crossreact_sev__agn0: 'anaphylaxis' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, n1), ['crossreact__agn0']);
  assert.equal(n1.crossreact_sev__agn0, 'anaphylaxis');
  // 서버는 음식별 전신 반응 중증도를 값과 상관없이 기록한다('경증'도 전신 반응) — 같게 남긴다. '다른 음식'만 고른 답은 근거가 아니다
  const n2 = { food_systemic: 'no', food_systemic_foods: ['other'], food_systemic_sev__agn1: 'mild' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, n2), ['food_systemic_foods']);
  assert.equal(n2.food_systemic_sev__agn1, 'mild');
  assert.deepEqual(Shared.dropHiddenAnswers(null, {}), []);
  // 검증6: 남긴 숨은 답에 '남김' 표시를 단다(세 번째 인자) — 다시 열려도 환자가 고치기 전에는 '답한 음식'으로 세지 않는다
  const marks = {};
  const m = { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', severity__pollen_spring_tree: 'mild', crossreact__agn0: ['Apple'], crossreact_sev__agn0: 'anaphylaxis' };
  assert.deepEqual(Shared.dropHiddenAnswers(Q, m, marks), ['severity__pollen_spring_tree']);
  assert.deepEqual(marks, { crossreact__agn0: true, crossreact_sev__agn0: true });
});

// 서버 models/schemas.py parse_bound · bound_status 의 출력(2026-12-12 실행, 검증4 R4-2: 단위의 분자를 괄호로 감싼 표기 '[IU]/mL'·'k[IU]/L')
const SERVER_BOUND_TABLE = [['<0.35 [IU]/mL', ['<', 0.35], 'negative'], ['>100 (IU/L)', ['>', 100], 'positive'], ['<0.35 k[IU]/L', ['<', 0.35], 'negative'],
  ['<0.35 [IU/mL]', ['<', 0.35], 'negative'], ['>100 invalid', null, null], ['<0.35]', null, null], ['>100 [/mL', null, null],
  ['<0.35 kUA/L', ['<', 0.35], 'negative'], ['<0.35 [IU]]/mL', null, null], ['<0.35 [[IU]/mL', ['<', 0.35], 'negative'],
  ['<0.35 k[IU/L', ['<', 0.35], 'negative'], ['<0.35 kIU]/L', ['<', 0.35], 'negative'], ['< 0,35 [IU]/ml', ['<', 0.35], 'negative'],
  ['>100 mm', ['>', 100], 'positive'], ['>0.35 %', ['>', 0.35], 'positive']];
test('검증4 R4-2 구간 표기의 단위 분자를 괄호로 감싸도(\'<0.35 [IU]/mL\') 구간으로 읽는다 — 서버 parse_bound·bound_status 와 같다', () => {
  for (const [text, bound, status] of SERVER_BOUND_TABLE) {
    assert.deepEqual(Shared.parseBound(text), bound, text);
    assert.equal(Shared.boundStatus(text), status, text);
  }
  // 단위 규칙은 서버 _BOUND_UNIT 문자열 그대로다(서버가 바꾸면 여기서 드러난다). JS source 는 '/' 를 '\/' 로 적는다.
  // 서버 _BOUND 처럼 단위를 세 번째 묶음으로 잡는다 — bound_unit 이 그 묶음을 쓴다(검증7 R6-1)
  const py = fs.readFileSync(path.join(WEB, '..', 'models', 'schemas.py'), 'utf8');
  const unit = /^_BOUND_UNIT = r"(.+)"$/m.exec(py)[1];
  assert.ok(/\(" \+ _BOUND_UNIT \+ r"\)\?\\s\*\$"/.test(py), '전제: 서버 _BOUND 는 단위를 묶음으로 잡는다');
  assert.ok(Shared.BOUND_RE.source.replace(/\\\//g, '/').endsWith('(' + unit + ')?\\s*$'), '구간 단위 규칙이 서버와 다르다');
  // 예전에는 '<0.35 [IU]/mL' 을 구간으로 못 읽어 class 와의 충돌을 놓쳤다 — 이제 class 3 과 반대인 구간이다
  assert.equal(Shared.classBoundConflict({ class_value: '3', value_text: '<0.35 [IU]/mL' }), true);
  assert.equal(Shared.rowInterp({ allergen_name: 'Peanut', unit: 'kU/L', value_text: '<0.35 k[IU]/L' }, 'MAST'), 'Negative');
});

// 서버 models/schemas.py bound_unit 출력(2026-12-12 실행, 검증7 R6-1) — 구간 표기에 함께 찍힌 농도 단위. '/' 가 없는 단위(mm·%)는 쓰지 않는다
const SERVER_BOUND_UNIT = [['>100 (IU/L)', 'IU/L'], ['<0.35 [IU]/mL', 'IU/mL'], ['<0.35 k[IU]/L', 'kIU/L'], ['>100', null], ['>3 mm', null],
  ['>100 invalid', null], ['>100 IU/L', 'IU/L'], ['<0.35 kU/L', 'kU/L'], ['<0.35kUA/L', 'kUA/L'], ['>100 ng/mL', 'ng/mL'], ['<0.1 (PAU/L)', 'PAU/L'],
  ['>0.35 %', null], ['>100 IU / L', 'IU/L'], ['>100 IU/L)', 'IU/L'], ['>100 (IU/L', 'IU/L'], ['<０.３５ IU/mL', 'IU/mL'], ['≥100 IU/L', 'IU/L'],
  ['＞100 IU/L', 'IU/L'], ['>100 mg/dl', 'mg/dl'], ['>100 µg/mL', 'µg/mL'], ['>100 μg/ml', 'μg/ml'], ['<0.35 [IU/mL]', 'IU/mL'],
  ['<0.35 [IU]]/mL', null], ['<0.35 [[IU]/mL', 'IU/mL'], ['< 0,35 [IU]/ml', 'IU/ml'], ['>1e2 IU/L', null], ['100 IU/L', null], ['', null],
  ['   ', null], [null, null], ['>100 IU/㎖', 'IU/㎖'], ['>100 IU/ℓ', 'IU/ℓ'], ['<=0.35 kIU/L', 'kIU/L'], ['>=100 AU/mL', 'AU/mL'],
  ['>100 (kUA/L)', 'kUA/L'], ['>100 k[IU]/l', 'kIU/l'], ['>100 IU/L\n', 'IU/L']];
test('검증7 R6-1 단위 칸이 비면 수치 칸 구간 표기에 찍힌 단위로 판정한다 — 서버 bound_unit·AllergenResult 단위 채우기와 같다', () => {
  for (const [text, want] of SERVER_BOUND_UNIT) assert.equal(Shared.boundUnit(text), want, JSON.stringify(text));
  // 채운 단위 칸은 그대로 둔다(확인 화면에서 고친 단위를 옛 표기로 되돌리지 않는다). 빈칸·공백·없음만 수치 칸의 단위를 쓴다
  for (const [text, printed] of SERVER_BOUND_UNIT)
    for (const unit of [null, undefined, '', '  ', 'kU/L', 'IU/L', 'IU/mL'])
      assert.equal(Shared.effectiveUnit({ unit, value_text: text }), String(unit ?? '').trim() ? unit : (printed ?? unit), JSON.stringify([unit, text]));
  // '>100 IU/L' 행의 단위 칸을 비우면 서버는 IU/L(다른 척도 — class 가 없으면 판정 안 함)로 본다. kU/L 로 적으면 양성이다
  const row = (unit, value_text = '>100 IU/L') => ({ allergen_name: 'Peanut', unit, value: null, class_value: null, value_text });
  for (const unit of ['', null, '  ', 'IU/L']) {
    assert.equal(Shared.serverStatus(row(unit), 'UniCAP', null), 'unknown', JSON.stringify(unit));
    assert.equal(Shared.isPositive(row(unit), 'UniCAP', null), false, `${JSON.stringify(unit)}: 빈 단위를 kU/L 로 보고 양성으로 셌다`);
    assert.equal(Shared.rowInterp(row(unit), 'UniCAP', null), 'Equivocal', JSON.stringify(unit));
  }
  assert.equal(Shared.serverStatus(row('kU/L'), 'UniCAP', null), 'positive');
  assert.equal(Shared.serverStatus(row('', '>100'), 'UniCAP', null), 'positive', '단위가 찍히지 않은 구간은 kU/L 로 본다');
  assert.equal(Shared.serverStatus(row('', '>3 mm'), 'UniCAP', null), 'positive', "'/' 가 없는 단위는 채우지 않는다(서버도 kU/L 로 본다)");
});

// 서버 판정 격자(라운드 3): 단위 × class 표기 × 수치/구간 표기 × 생리식염수 대조 × 적힌 판정.
// R3_GRID_STATUS 는 2026-12-12 서버 relevance_service.result_status 실행 결과(p 양성 · n 음성 · e 판독 확인 · u 판정 안 함) — 같은 순서다.
// 검증5에서 SPT class 행 1080개를 뒤에 붙여 서버(spt_wheal_mm class 규칙 반영본)로 다시 뽑았다 — 앞 1725 행은 그대로였다.
// 검증7에서 빈 단위 칸 + 단위가 찍힌 구간 표기 행 1250개를 뒤에 붙여 서버(AllergenResult 단위 채우기 반영본)로 다시 뽑았다 — 앞 2805 행은 그대로였다.
function R3_GRID() {
  const INTERPS = [null, 'Positive', 'Negative', 'Equivocal', 'Unknown'];
  const cases = [];
  for (const unit of ['kU/L', 'IU/L', null, 'IU/mL'])
    for (const cls of [null, '0', '3', 'P', 'N', 'abc', '-1'])
      for (const [value, value_text] of [[null, null], [0.1, null], [5, null], [null, '<0.35'], [null, '>100'], [null, '<1.0'],
        [0.1, '<0.35'], [null, '>100 invalid'], [5, '<0.35'], [null, '＜０.３５']])
        for (const interpretation of INTERPS)
          cases.push({ tt: 'MAST', rows: [], patient: {}, target: { allergen_name: 'Peanut', unit, class_value: cls, value, value_text, interpretation } });
  const SALINES = [[[], {}], [[{ allergen_name: 'Saline', value: 0 }], {}], [[{ allergen_name: 'Saline', mean_mm: 2 }], {}],
    [[{ allergen_name: 'Saline', size_text: '4×4', value: 0 }], {}], [[], { negative_control_mean_mm: 1 }]];
  for (const [rows, patient] of SALINES)
    for (const t of [{ mean_mm: 1 }, { mean_mm: 2.5 }, { mean_mm: 4 }, { mean_mm: 6 }, { size_text: '5x3' }, { size_text: '5/3' }, { size_text: '6' },
      { size_text: '6 mm' }, { size_text: '6mm' }, { size_text: '-' }, {}, { size_text: '5/3', value: 4 }, { size_text: '?5' }])
      for (const interpretation of INTERPS)
        cases.push({ tt: 'SPT', rows, patient, target: Object.assign({ allergen_name: 'Peanut', unit: 'mm', interpretation }, t) });
  // 검증5(뒤에 붙였다 — 앞 1725 행의 순서는 그대로): 크기 칸이 비었거나 '반응 없음'인데 class 칸에 등급이 찍힌 SPT 행(서버 spt_wheal_mm 3단계).
  // 생리식염수도 class 1+·빈 크기면 대조 크기를 읽지 못한 것이다 — 다음 대조 행(0mm)을 쓴다
  for (const [rows, patient] of [[[], {}], [[{ allergen_name: 'Saline', class_value: '1+' }], {}],
    [[{ allergen_name: 'Saline', class_value: '1+', size_text: '-' }, { allergen_name: 'Saline', mean_mm: 0 }], {}]])
    for (const cls of ['3+', '1+', 'P', '0', '-', '', '±', 'N'])
      for (const t of [{}, { size_text: '-' }, { size_text: '0' }, { size_text: '음성' }, { value: 6 }, { value: 0 }, { mean_mm: 4 }, { size_text: '5x3' }, { size_text: '?5' }])
        for (const interpretation of INTERPS)
          cases.push({ tt: 'SPT', rows, patient, target: Object.assign({ allergen_name: 'Peanut', unit: 'mm', interpretation, class_value: cls }, t) });
  // 검증7 R6-1(뒤에 붙였다 — 앞 2805 행의 순서는 그대로): 단위 칸이 비었거나 공백인데 수치 칸 구간 표기에 단위가 찍힌 행.
  // 서버 AllergenResult 가 빈 단위 칸만 그 단위로 채운다(bound_unit) — 채운 단위 칸(kU/L·IU/L)은 그대로 둔다
  for (const unit of ['', null, '  ', 'kU/L', 'IU/L'])
    for (const value_text of ['>100 IU/L', '>100 (IU/L)', '<0.35 [IU]/mL', '<0.35 k[IU]/L', '>100 ng/mL', '<0.35 kU/L', '<1.0 IU/L', '>100 invalid', '>3 mm', '>100'])
      for (const [cls, value] of [[null, null], ['3', null], ['N', null], [null, 5], ['0', 5]])
        for (const interpretation of INTERPS)
          cases.push({ tt: 'UniCAP', rows: [], patient: {}, target: { allergen_name: 'Peanut', unit, class_value: cls, value, value_text, interpretation } });
  return cases;
}
const R3_GRID_STATUS = [
  'upneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnennpnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnen',
  'ppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuuppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuu',
  'npnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnenupneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnen',
  'upneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnenuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuu',
  'nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnpppppppppppppppppppppppppppppppppppppppppppppppppp',
  'ppppppppppppppppppppppppppppppppppppppppppppppppppnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn',
  'uuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuu',
  'upneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnennpnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnen',
  'ppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuuppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuu',
  'npnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnenupneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnen',
  'upneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnenupneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnen',
  'npnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnenppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuu',
  'ppnppppnppppeppuuuuuppnppppnppuuuuuppnppuuuuuuuuuunpnennpnenepeeenpnenuuuuunpnennpnennpnenepeeenpnen',
  'upneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnenupneunpnenppeppnpnenppnppepneenpnenupneuppeppnpnen',
  'npnenepeeeppeppppeppppeppupueuppeppppeppppeppnpnennpnenppeppupueuneneneeeeeppeppppeppppeppupueuppepp',
  'ppeppppeppnpnennpnenppeppupueuneneneeeeeeeeeeppeppeeeeeupueuppeppppeppppeppnpnennpneneeeeeupueunenen',
  'eeeeeeeeeeeeeeeeeeeeupueueeeeeeeeeeeeeeenpnennpneneeeeeupueuneneneeeeeppeppppeppppeppupueuppeppppepp',
  'ppeppnpnennpnenppeppupueuupueuupueuupueuupueuppeppnpnenppeppppeppupueuupueuupueuupueuupueuppeppnpnen',
  'ppeppppeppupueuupueuupueuupueuupueuppeppnpnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppeppppepp',
  'upueunpnennpnennpnennpnenppeppnpnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppeppppeppupueunpnen',
  'npnennpnennpnenppeppnpnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppeppppeppupueuupueuupueuupueu',
  'upueuppeppnpnenppeppppeppupueuupueuupueuupueuupueuppeppnpnenppeppppeppupueuupueuupueuupueuupueuppepp',
  'npnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppepp',
  'ppeppupueunpnennpnennpnennpnenppeppnpnenppeppppeppupueunpnennpnennpnennpnenppeppnpnenppeppppeppupueu',
  'npnennpnennpnennpnenppeppnpnenppeppppeppupueuupueuupueuupueuupueuppeppnenenppeppppeppupueuupueuupueu',
  'upueuupueuppeppnenenppeppppeppupueuupueuupueuupueuupueuppeppnenenppeppppeppupueunpnennpnennenennpnen',
  'ppeppnenenppeppppeppupueunpnennpnennenennpnenppeppnenenppeppppeppupueunpnennpnennenennpnenppeppnenen',
  'ppeppppeppupueunpnennpnennenennpnenppeppnenenppeppppeppupueunpnennpnennenennpnenppeppnenenppeppppepp',
  'upueuuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnnpnenuuuuunpnenppeppepeeenpnenuuuuunpnenppepp',
  'epeeeuuuuupppppnnnnnuuuuunnnnnnpnenuuuuunpnenppeppepeeeuuuuupppppnnnnnuuuuunnnnnupneuppnppnpnenppepp',
  'epeeeppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppeppuuuuuuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuu',
  'nnnnnnpnenuuuuunpnenppeppepeeenpnenuuuuunpnenppeppepeeeuuuuupppppnnnnnuuuuunnnnnnpnenuuuuunpnenppepp',
  'epeeeuuuuupppppnnnnnuuuuunnnnnupneuppnppnpnenppeppepeeeppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppepp',
  'uuuuuuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnnpnenuuuuunpnenppeppepeeenpnenuuuuunpnenppepp',
  'epeeeuuuuupppppnnnnnuuuuunnnnnnpnenuuuuunpnenppeppepeeeuuuuupppppnnnnnuuuuunnnnnupneuppnppnpnenppepp',
  'epeeeppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppepp',
  'uuuuunpnenuuuuunpnenppeppepeeenpnenuuuuunpnenppeppepeeeppnppppnppuuuuuppeppuuuuunpnenuuuuunpnenppepp',
  'epeeeepneeppnppnpnenppeppepeeeupneuppnppnpnenppeppepeeeppnppppnppuuuuuppeppuuuuuppnppppnppuuuuuppepp',
  'uuuuuuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuu',
  'nnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuu',
  'nnnnnuuuuupppppnnnnnuuuuunnnnnuuuuupppppnnnnnuuuuunnnnn'].join('');

test('검증3 W4 서버 판정 격자: 양성 목록·판정이 서버 _is_positive·result_status 와 같다(4055 행)', () => {
  const cases = R3_GRID(), M = { positive: 'p', negative: 'n', equivocal: 'e', unknown: 'u' };
  assert.equal(cases.length, R3_GRID_STATUS.length, '격자와 서버 결과의 길이가 다르다 — 격자를 바꿨으면 서버로 다시 뽑아야 한다');
  const salines = new Set();
  cases.forEach((c, i) => {
    const ocr = { test_type: c.tt, patient: c.patient, results: [c.target, ...c.rows] }, why = `${i} ${JSON.stringify([c.tt, c.rows, c.patient, c.target])}`;
    const sal = Shared.salineMm(ocr), want = R3_GRID_STATUS[i];
    if (c.tt === 'SPT') salines.add(sal);
    assert.equal(M[Shared.serverStatus(c.target, c.tt, sal)], want, `result_status ${why}`);
    assert.equal(Shared.isPositive(c.target, c.tt, sal), want === 'p', `양성 ${why}`);
    // 화면 판정 = 서버 판정. 브라우저 규칙 두 가지만 다르다(web/shared.js 행 판정 설명).
    // 단위는 서버 AllergenResult 가 채운 값이다 — 빈 단위 칸이면 수치 칸에 찍힌 단위(검증7, SERVER_BOUND_UNIT 로 따로 맞춘 boundUnit)
    const t = c.target, unit = String(t.unit ?? '').trim() ? t.unit : (Shared.boundUnit(t.value_text) ?? t.unit);
    const offScale = c.tt !== 'SPT' && Shared.offScaleUnit(unit);
    const pol = Shared.classPolarity(t.class_value), written = t.interpretation === 'Positive' || t.interpretation === 'Negative';
    const valueConflict = c.tt !== 'SPT' && !offScale && !written && pol != null && t.value != null && pol !== (t.value >= 0.35 ? 'positive' : 'negative');
    // 검증4 R4-5: 읽을 수 없는 class(비어 있지 않음)는 서버가 양성으로 세지 않으면 막는다
    const unreadableClass = c.tt !== 'SPT' && !offScale && !written && String(t.class_value ?? '').trim() !== '' && pol == null && want !== 'p';
    const shown = valueConflict || unreadableClass ? 'Unknown' : { p: 'Positive', n: 'Negative', e: 'Equivocal', u: offScale ? 'Equivocal' : 'Unknown' }[want];
    assert.equal(Shared.rowInterp(t, c.tt, sal), shown, `화면 ${why}`);
    assert.equal(Shared.deriveInterp(t, c.tt, sal), Shared.rowInterp(Object.assign({}, t, { interpretation: null }), c.tt, sal), why);
  });
  assert.deepEqual([...salines], [null, 0, 2, 4, 1], '대조 값(없음 · 행 value 0 · 행 mean 2 · 크기 칸 4×4 · 환자 정보 1)');
});

test('검증3 W4 class 와 구간 표기가 반대면 적힌 양성도 믿지 않고 판정하지 않는다(Unknown — 다음 단계를 막는다)', () => {
  for (const [cls, vt] of [['3', '<0.35'], ['0', '>100'], ['P', '<0.35'], ['N', '>=100'], ['3', '≤0.1 kU/L']]) {
    const r = { allergen_name: 'Peanut', unit: 'kU/L', class_value: cls, value_text: vt, interpretation: 'Positive' };
    assert.equal(Shared.classBoundConflict(r), true, `${cls} ${vt}`);
    assert.equal(Shared.isPositive(r, 'MAST'), false, `${cls} ${vt}: 양성으로 셌다`);
    assert.equal(Shared.rowInterp(r, 'MAST'), 'Unknown', `${cls} ${vt}`);
    assert.equal(Shared.rowUnresolved(r, 'MAST'), true);
  }
  // 걸치는 구간('<1.0')·다른 척도 단위는 충돌이 아니다
  assert.equal(Shared.classBoundConflict({ class_value: '3', value_text: '<1.0' }), false);
  assert.equal(Shared.isPositive({ allergen_name: 'X', unit: 'IU/L', class_value: '3', value_text: '<0.35' }, 'MAST'), true);
  // 구간 표기(서버 parse_bound): 단위만 뒤에 온다 · 지수 표기는 받지 않는다 · 전각 숫자도 읽는다
  assert.deepEqual(['<0.35', '≥100', '＞100', '<= 0,34', '>100 kUA/L', '>100 invalid', '>1e-3', '<.5', '100', ''].map(Shared.parseBound),
    [['<', 0.35], ['>=', 100], ['>', 100], ['<=', 0.34], ['>', 100], null, null, ['<', 0.5], null, null]);
  // 0.35 경계(서버 bound_status 실행 결과): '<=0.35' 는 경계값(양성)을 포함하므로 걸친다
  assert.deepEqual(['<=0.35', '<0.35', '>=0.35', '>0.35', '>0.3', '<0.5', '<=0.34', '≦0.34', '＞100', '100', null].map(Shared.boundStatus),
    ['indeterminate', 'negative', 'positive', 'positive', 'indeterminate', 'indeterminate', 'negative', 'negative', 'positive', null, null]);
});

test('검증3 W2·W3 서버와 같은 대조 값·양성 목록, 서버가 판정하지 않는 행(unknown)은 음성으로 메우지 않는다', () => {
  for (const [tt, rows, patient, target, saline, pos, status] of SERVER_R3_TABLE) {
    const ocr = { test_type: tt, patient, results: [Object.assign({ index: 1 }, target), ...rows.map((r, i) => Object.assign({ index: i + 2 }, r))] };
    const sal = Shared.salineMm(ocr), why = JSON.stringify([tt, rows, patient, target]);
    assert.equal(sal, saline, `대조 값 ${why}`);
    assert.equal(Shared.isPositive(target, tt, sal), pos, `양성 ${why}`);
    const st = Shared.rowInterp(target, tt, sal);
    if (status === 'negative') assert.equal(st, 'Negative', why);
    if (status === 'equivocal') assert.equal(st, 'Equivocal', why);
    if (status === 'unknown') assert.ok(st === 'Equivocal' || st === 'Unknown', `서버가 판정하지 않는 행을 ${st} 로 그렸다 ${why}`);
  }
});

test('검증3 W3 classPolarity: 서버 RelevanceService.class_polarity 와 같다(숫자 등급 + P/N·양성/음성·阳性/阴性)', () => {
  const T = [['P', 'positive'], ['p', 'positive'], ['POS', 'positive'], ['pos', 'positive'], ['Positive', 'positive'], ['P O S', 'positive'],
    ['양성', 'positive'], ['阳性', 'positive'], ['陽性', 'positive'], ['3', 'positive'], ['+', 'positive'], ['Ⅱ', 'positive'],
    ['N', 'negative'], ['neg', 'negative'], ['Negative', 'negative'], ['음성', 'negative'], ['阴性', 'negative'], ['陰性', 'negative'],
    ['0', 'negative'], [0, 'negative'], ['-', 'negative'], ['abc', null], ['-1', null], ['', null], [null, null], [undefined, null]];
  for (const [tok, pol] of T) assert.equal(Shared.classPolarity(tok), pol, JSON.stringify(tok));
});

test('검증2-1a isPositive: 서버 _is_positive 와 같은 양성 목록(생리식염수 보정·다른 척도 단위)', () => {
  for (const [tt, sal, row, pos] of SERVER_POSITIVE_TABLE) {
    assert.equal(Shared.isPositive(Object.assign({ allergen_name: 'X' }, row), tt, sal), pos, JSON.stringify([tt, sal, row]));
  }
});

test('검증2-1a 보정 때문에 양성으로 세지 않는 행은 Equivocal(확인 필요) — 강조하지만 다음 단계는 막지 않는다', () => {
  const r = { allergen_name: 'Peanut', mean_mm: 4 };
  assert.equal(Shared.rowInterp(r, 'SPT', 2), 'Equivocal');        // 예전 기준(3mm)이면 양성, 대조 보정(4−2<3)이면 아니다
  assert.equal(Shared.rowInterp(r, 'SPT', 0), 'Positive');         // 대조 0 → 예전 기준
  assert.equal(Shared.rowInterp(r, 'SPT', null), 'Positive');
  assert.equal(Shared.rowInterp({ allergen_name: 'X', mean_mm: 2 }, 'SPT', 2), 'Equivocal');   // 서버 result_status: 2mm 이상 3mm 미만은 판독 확인(equivocal)
  assert.equal(Shared.deriveInterp(r, 'SPT', 2), 'Equivocal');
  assert.equal(Shared.rowNeedsCheck(r, 'SPT', 2), true);
  assert.equal(Shared.rowFlagged(r, 'SPT', 2), false);
  assert.equal(Shared.rowUnresolved(r, 'SPT', 2), false);
  assert.equal(Shared.toggledInterp(r, 'SPT', 2), 'Negative');      // 양성으로는 바꿀 수 없다(서버가 따르지 않는다) — 음성으로 확정
  assert.equal(Shared.toggledInterp({ allergen_name: 'X', mean_mm: 1 }, 'SPT', 2), 'Positive');
  assert.equal(Shared.rowInterp({ allergen_name: 'X', unit: 'ng/mL', value: 5 }, 'MAST'), 'Equivocal');
});

test('검증2-1a 대조 값: 음성 대조 행(mean_mm → 크기 칸 → value) → 환자 정보 negative_control_mean_mm, SPT 만', () => {
  const spt = (rows, patient) => ({ test_type: 'SPT', patient: patient || {}, results: rows });
  assert.equal(Shared.salineMm(spt([{ allergen_name: 'Saline', mean_mm: 2 }])), 2);
  assert.equal(Shared.salineMm(spt([{ allergen_name: 'Negative control', value: 1.5 }])), 1.5);
  assert.equal(Shared.salineMm(spt([{ allergen_name: '', korean_name: '생리식염수', size_text: '2x2' }])), 2);
  assert.equal(Shared.salineMm(spt([{ allergen_name: 'Saline' }], { negative_control_mean_mm: 1 })), 1);
  assert.equal(Shared.salineMm(spt([{ allergen_name: 'Histamine', mean_mm: 6 }])), null);
  assert.equal(Shared.salineMm({ test_type: 'MAST', patient: { negative_control_mean_mm: 2 }, results: [{ allergen_name: 'Saline', value: 2 }] }), null);
  // 서버 parse_wheal_mean 출력: [4, 5, 3.75, 6, None, None, 4, None]
  assert.deepEqual(['5x3', '5×5 mm', '4,5 X 3', '6', '5/3', '', '5 x 3mm', '5x3 MM'].map(Shared.whealMean), [4, 5, 3.75, 6, null, null, 4, null]);
});

test('검증2-1a panelKey: 생리식염수 대조 값이 바뀌면 달라진다(양성 목록이 같아도)', () => {
  const ocr = (sal) => ({ test_type: 'SPT', patient: {}, results: [
    { allergen_name: 'Saline', mean_mm: sal }, { allergen_name: 'Peanut', mean_mm: 4 }, { allergen_name: 'Egg white', mean_mm: 8 }] });
  assert.notEqual(Shared.panelKey(ocr(2)), Shared.panelKey(ocr(0)));     // Peanut 이 빠지고 들어온다
  assert.notEqual(Shared.panelKey(ocr(0.5)), Shared.panelKey(ocr(0)));   // 양성 목록은 같아도 대조 값이 키에 있다
  assert.ok(!JSON.parse(Shared.panelKey(ocr(2)))[2].some(([n]) => n === 'Peanut'));
});

test('검증2-2 도감: 알러젠 이름이 "__proto__" 여도 Object.prototype 에 쓰지 않는다', () => {
  const Game = require('./game.js');
  const g = Game.createState();
  try {
    Game.discover(g, [{ allergen_name: '__proto__', korean_name: '오염', value: 5, unit: 'kU/L', class_value: 3 }], 'MAST');
    Game.applyResults(g, { assessments: [{ allergen_name: '__proto__', korean_name: '오염', relevance: 'clinically_relevant' }] }, {});
    Game.answer(g, '__proto__', 'yes'); Game.completeStage(g, '__proto__'); Game.completeChapter(g, '__proto__'); Game.completeStep(g, '__proto__');
    for (const k of ['name', 'en', 'value', 'verdict', 'cls']) assert.equal(({})[k], undefined, `Object.prototype.${k}`);
    assert.equal(Object.keys(g.discovered).length, 1);
    assert.equal(g.discovered['__proto__'].verdict, 'clinically_relevant');
    assert.equal(Object.keys(Game.createState().discovered).length, 0);    // 다음 환자의 도감은 비어 있다
  } finally {
    for (const k of ['name', 'category', 'stars', 'verdict', 'en', 'value', 'unit', 'cls', 'no']) delete Object.prototype[k];
  }
});

test('검증2-4 pendingAcks: 되풀이·끊김 표시는 따로 확인해야 하고, 다른 문서 표시는 해당 없다', () => {
  const rv = { doc_flags: ['missing_rows', 'repeated_rows', 'output_truncated'] };
  assert.deepEqual(Shared.pendingAcks(rv, {}), ['repeated_rows', 'output_truncated']);
  assert.deepEqual(Shared.pendingAcks(rv, { repeated_rows: true }), ['output_truncated']);
  assert.deepEqual(Shared.pendingAcks(rv, { repeated_rows: true, output_truncated: true }), []);
  assert.deepEqual(Shared.pendingAcks({ doc_flags: ['missing_rows'] }, {}), []);
  assert.deepEqual(Shared.pendingAcks(null, null), []);
  assert.deepEqual(Shared.pendingAcks(rv, { repeated_rows: 'yes', output_truncated: 1 }), ['repeated_rows', 'output_truncated']);   // 참(true)만 확인이다
});

test('서버 계약 stale: 다시 만들어야 하는 언어 산출물은 실패(오지 않음)로 본다 — 기다리지도, 옛 산출물을 받지도 않는다', () => {
  assert.equal(Shared.LangSync.verdict({ langs: { en: { status: 'stale' } } }, 'en'), 'failed');
  assert.equal(Shared.LangSync.verdict({ langs: { en: { status: 'stale' }, ko: { status: 'ready' } } }, 'en'), 'failed');
});

test('서버 계약 stale: 관리자 화면이 상태 이름 대신 "재생성 필요" 를 쓰고, 산출물 현황 목록에도 센다', () => {
  const src = fs.readFileSync(path.join(WEB, 'admin', 'admin.js'), 'utf8');
  const m = /const STATUS_LABEL = (\{[^}]*\});/.exec(src);
  assert.ok(m, 'STATUS_LABEL 을 찾지 못했다');
  assert.equal(vm.runInNewContext(`(${m[1]})`).stale, '재생성 필요');
  const legend = /\$\('i18nStatus'\)\.innerHTML = `<ul class="legend">\$\{(\[[^\]]*\])\.map/.exec(src);
  assert.ok(legend, '산출물 현황 목록을 찾지 못했다');
  assert.ok(vm.runInNewContext(legend[1]).includes('stale'), '서버 통계(localized_outputs)의 stale 건수가 현황에 보이지 않는다');
  // 상태 이름을 그리는 곳마다 사전에 없는 상태는 원래 이름으로 보인다('undefined' 가 아니라)
  const uses = [...src.matchAll(/\$\{STATUS_LABEL\[[^}]*\}/g)].map(m => m[0]);   // 템플릿 안의 조회 하나(${ … })
  assert.ok(uses.length >= 4, String(uses.length));
  for (const u of uses) assert.ok(u.includes(' || '), `대체 표시 없는 조회: ${u}`);
  // 다른 상태(ready·failed·pending·running)처럼 stale 알약에도 색이 있다
  const css = fs.readFileSync(path.join(WEB, 'admin', 'admin.css'), 'utf8');
  assert.match(css, /\.pill\.stale\b[^{]*\{[^}]*background/);
});

/* ======================= 두 화면 통합 ======================= */

function makeEl(tag) {
  const cls = new Set();
  return {
    tagName: String(tag || 'div').toUpperCase(), style: { setProperty() {}, removeProperty() {} }, dataset: {}, attributes: {}, children: [], _l: {},
    classList: { add: (...c) => c.forEach(x => cls.add(x)), remove: (...c) => c.forEach(x => cls.delete(x)),
      toggle: (c, on) => { const v = on === undefined ? !cls.has(c) : !!on; if (v) cls.add(c); else cls.delete(c); return v; }, contains: (c) => cls.has(c) },
    _html: '', get innerHTML() { return this._html; }, set innerHTML(v) { this._html = String(v); },
    value: '', textContent: '', checked: false, disabled: false, isConnected: true, scrollTop: 0, scrollHeight: 0,
    appendChild(c) { this.children.push(c); return c; }, remove() {}, focus() {}, blur() {}, click() {}, scrollIntoView() {},
    setAttribute(k, v) { this.attributes[k] = String(v); }, getAttribute(k) { return this.attributes[k]; }, removeAttribute(k) { delete this.attributes[k]; },
    addEventListener(type, fn) { (this._l[type] = this._l[type] || []).push(fn); }, removeEventListener() {},
    querySelector() { return makeEl(); }, querySelectorAll() { return []; }, closest() { return null; },
    replaceChildren(...n) { this._shown = n; }, insertAdjacentHTML() {}, getBoundingClientRect() { return { top: 0, left: 0, bottom: 0, right: 0, width: 0, height: 0 }; },
  };
}
// id 선택자마다 같은 요소를 돌려준다 — 화면이 #view·#tbody 에 쓴 내용과 붙인 핸들러를 테스트가 읽는다
function makeDocument() {
  const ids = new Map();
  const get = (sel) => { if (!ids.has(sel)) ids.set(sel, makeEl()); return ids.get(sel); };
  return { ids, documentElement: makeEl('html'), body: makeEl('body'), head: makeEl('head'), activeElement: null,
    createElement: (t) => makeEl(t), getElementById: (id) => get('#' + id), querySelector: (sel) => get(sel), querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {} };
}
const clone = (x) => JSON.parse(JSON.stringify(x));
const ocrOf = (name, rows) => ({ test_type: 'MAST', patient: { name, test_date: '2026-12-01' }, results: rows.map((r, i) => Object.assign({ index: i + 1, raw_text: r.allergen_name, unit: 'kU/L', review_flags: [] }, r)) });
const PATIENT_A = ocrOf('환자A', [
  { allergen_name: 'Peanut', korean_name: '땅콩', value: 5, class_value: 3, interpretation: 'Positive', category: 'food' },
  { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
const PATIENT_B = ocrOf('환자B', [
  { allergen_name: 'Shrimp', korean_name: '새우', value: 1.2, class_value: 2, interpretation: 'Positive', category: 'food' },
  { allergen_name: 'Cat', korean_name: '고양이', value: null, class_value: null, interpretation: 'Negative', category: 'animal' }]);
const CLASSIFY_A = { session_id: null, lang: 'ko', summary: { counts: { clinically_relevant: 1 }, total_positive: 2 },
  assessments: [{ allergen_name: 'Peanut', korean_name: '땅콩', category: 'food', relevance: 'clinically_relevant', severity: 'anaphylaxis', test_value: 5, class_value: 3 },
    { allergen_name: 'Egg white', korean_name: '난백', category: 'food', relevance: 'sensitized_only', test_value: 2, class_value: 2 }],
  report_html: '<p>환자A 리포트</p>', report_document_html: '<p>환자A 리포트</p>', report_markdown: '환자A', cardnews_html: '' };

async function bootUi(htmlFile) {
  const scripts = [...fs.readFileSync(path.join(WEB, htmlFile), 'utf8').matchAll(/<script src="\/([^"]+)"><\/script>/g)].map(m => m[1]);
  const document = makeDocument(); const calls = []; const errors = [];
  const routes = {
    '/api/health': { ok: true, has_api_key: false, screening_options: { diseases: [], medications: [], organ_systems: [] } },
    '/api/pollen/regions': { countries: [] },
    '/api/ocr/demo': PATIENT_A,
    '/api/questionnaire': { questionnaire: FOOD_Q, assessments: [] },
    '/api/classify': CLASSIFY_A,
    '/api/fhir': { observation_bundle: { entry: [] }, allergy_intolerance_bundle: { entry: [] } },
  };
  const fetch = async (url, opts) => {
    const p = String(url).split('?')[0];
    calls.push({ path: p, body: opts && opts.body && typeof opts.body === 'string' ? JSON.parse(opts.body) : null });
    let data = routes[p], status = 200;
    // 함수 경로: 요청 본문을 받아 { status, data } 를(약속으로도) 돌려준다 — 응답을 늦추거나 409 를 흉내 낸다
    if (typeof data === 'function') ({ status = 200, data } = await data(calls[calls.length - 1].body));
    if (data === undefined) return { ok: false, status: 404, headers: { get: () => null }, json: async () => ({}) };
    return { ok: status < 400, status, headers: { get: () => null }, json: async () => clone(data) };
  };
  const store = {};
  const sb = { document, fetch, console: { log() {}, info() {}, warn() {}, debug() {}, error: (...a) => errors.push(a.join(' ')) },
    localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; } },
    matchMedia: () => ({ matches: true, addEventListener() {}, addListener() {} }),   // 모션 축소 — 연출 타이머를 줄인다
    setTimeout, clearTimeout, setInterval, clearInterval, requestAnimationFrame: (f) => setTimeout(f, 0), cancelAnimationFrame() {},
    navigator: { language: 'ko-KR', languages: ['ko-KR'], userAgent: 'test' },
    location: { href: 'http://t/', pathname: '/', search: '', hash: '', origin: 'http://t' }, history: { pushState() {}, replaceState() {} },
    FormData: class { append() {} }, Blob: class {}, URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} },
    alert() {}, scrollTo() {}, scrollBy() {}, addEventListener() {}, removeEventListener() {}, innerHeight: 800, innerWidth: 1200, scrollY: 0 };
  sb.window = sb; sb.self = sb; sb.globalThis = sb;
  vm.createContext(sb);
  for (const f of scripts) vm.runInContext(fs.readFileSync(path.join(WEB, f), 'utf8'), sb, { filename: f });
  await new Promise((r) => setTimeout(r, 20));   // 부팅(health·pollen)을 마친다
  const run = (code) => vm.runInContext(code, sb);
  return { sb, document, calls, routes, errors, run, S: run('S'), view: () => document.ids.get('#view') };
}
// 그 요소에 마지막으로 붙은 핸들러를 부른다(화면을 다시 그릴 때마다 새로 붙으므로 마지막 것이 지금 화면의 것)
function fire(el, type, ev) { const fns = (el && el._l[type]) || []; assert.ok(fns.length, `${type} 핸들러 없음`); return fns[fns.length - 1](ev); }
// 검토 표의 한 행(tr)과 그 안의 입력 칸 흉내
function fakeRow(i, cells) {
  const tr = makeEl('tr'); tr.dataset.i = String(i);
  tr.querySelector = (sel) => { const m = /data-f="(\w+)"/.exec(sel); return m ? (cells[m[1]] = cells[m[1]] || makeEl('input')) : (sel === '.pos-toggle' ? (cells.toggle = cells.toggle || makeEl('button')) : null); };
  return tr;
}
function inputEvent(tr, field, value) {
  const target = makeEl('input'); target.dataset.f = field; target.value = value;
  target.closest = (sel) => (sel === 'tr' ? tr : null);
  return { target };
}
// 문진 화면의 답 버튼 흉내(검증5) — #view 에 그린 HTML 에서 문항 묶음(data-single/data-multi)·버튼(data-v, sel)·문항 칸(q-block)을 읽어
// 가짜 요소로 돌려준다. 화면이 붙인 클릭 핸들러를 그대로 부르고, 클래식이 끄는 선택 표시(sel)를 읽는다. 다시 그리면 새로 만든다
function questionDom(u) {
  const v = u.document.getElementById('view');
  const dom = { groups: new Map(), blocks: new Map() };
  const parse = (html) => {
    dom.groups = new Map(); dom.blocks = new Map();
    const marks = [...html.matchAll(/data-(single|multi)="([^"]+)"/g)];
    marks.forEach((m, i) => {
      const seg = html.slice(m.index, i + 1 < marks.length ? marks[i + 1].index : html.length);
      const g = makeEl('div'); g.dataset[m[1]] = m[2];
      g.buttons = [...seg.matchAll(/class="(chip-opt|choice)\s*(sel)?\s*" data-v="([^"]*)"/g)].map(b => {
        const el = makeEl('button'); el.dataset.v = b[3]; el.classList.add(b[1]); if (b[2]) el.classList.add('sel'); return el; });
      g.querySelectorAll = (s) => (s === '.chip-opt' || s === '.choice' ? g.buttons : []);
      dom.groups.set(m[2], g);
      const blk = makeEl('div'); blk.dataset.qid = m[2];
      blk.querySelectorAll = (s) => (s === '.sel' ? g.buttons.filter(b => b.classList.contains('sel')) : []);
      dom.blocks.set(m[2], blk);
    });
  };
  Object.defineProperty(v, 'innerHTML', { configurable: true, get() { return this._html; }, set(h) { this._html = String(h); parse(this._html); } });
  v.querySelectorAll = (s) => (s === '[data-single]' ? [...dom.groups.values()].filter(g => g.dataset.single)
    : s === '[data-multi]' ? [...dom.groups.values()].filter(g => g.dataset.multi)
      : s === '.q-block[data-qid]' ? [...dom.blocks.values()] : []);
  v.querySelector = (s) => { const m = /^\[data-multi="([^"]+)"\]$/.exec(s); return m ? (dom.groups.get(m[1]) || null) : makeEl(); };
  dom.selected = (id) => { const g = dom.groups.get(id); return g ? g.buttons.filter(b => b.classList.contains('sel')).map(b => b.dataset.v) : null; };
  return dom;
}
// 자작나무+사과 양성 환자를 문진까지 진행하고, 문항 하나를 눌러 답하는 함수를 돌려준다(퀘스트는 그 문항으로 가서 누른다)
async function birchApple(html, ui) {
  const u = await bootUi(html);
  u.routes['/api/ocr/demo'] = ocrOf('환자F', [
    { allergen_name: 'Birch', korean_name: '자작나무', value: 5, class_value: 3, interpretation: 'Positive', category: 'pollen_tree' },
    { allergen_name: 'Apple', korean_name: '사과', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
  u.routes['/api/questionnaire'] = { questionnaire: BIRCH_APPLE_Q, assessments: [] };
  const dom = questionDom(u);
  await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
  assert.equal(u.S.step, 3);
  const answer = (id, v) => {
    if (ui === '퀘스트') u.run(`questGo(${JSON.stringify(id)})`);
    const g = dom.groups.get(id); assert.ok(g, `${id} 문항이 화면에 없다(숨었다)`);
    const b = g.buttons.find(x => x.dataset.v === v); assert.ok(b, `${id} 에 ${v} 선택지가 없다`);
    fire(g, 'click', { target: { closest: (s) => (s === (g.dataset.single ? '.choice' : '.chip-opt') ? b : null) } });
  };
  const sent = async () => { await u.run('submitClassify()'); return clone(u.calls.filter(c => c.path === '/api/classify').pop().body.answers); };
  return { u, dom, answer, sent };
}
// 환자 A 를 결과 화면까지 진행한다(데모 → 검토 → 프로필 → 문진 → 판정)
async function completePatientA(ui) {
  await ui.run('loadDemo()');
  ui.run('goto(2)');
  await ui.run('submitScreening()');
  ui.run(`S.answers.food_symptoms__agn0 = ['anaphylaxis']; S.answers.food_symptoms__agn1 = ['none']`);
  ui.S.chat.messages.push({ role: 'user', content: '땅콩 먹어도 돼요?' }, { role: 'assistant', content: '피하세요' });
  await ui.run('submitClassify()');
  assert.equal(ui.S.step, 4, '환자 A 결과 화면');
  assert.ok(ui.S.classify);
}
// 검증7: 결과지 UniCAP 땅콩 '>100 IU/L'(단위 IU/L · class·수치 없음) — 다른 척도라 판정하지 않는다(확인 필요)
const peanutIUL = (extra) => ({ test_type: 'UniCAP', patient: { name: '환자V' }, results: [Object.assign({ index: 1, raw_text: 'Peanut', allergen_name: 'Peanut',
  korean_name: '땅콩', value: null, value_text: '>100 IU/L', unit: 'IU/L', class_value: null, category: 'food', review_flags: [] }, extra)] });
// 검토 표의 첫 행을 화면에 둔다 — refreshRowStates 는 #view 에서 행(tr)을 찾아 판정 버튼·'확인 필요' 표시를 다시 맞춘다
function reviewRow(u) {
  const cells = {}, tr = fakeRow(0, cells);
  u.view().querySelectorAll = (s) => (s === '#tbody tr[data-i]' ? [tr] : []);
  u.run('refreshRowStates(); refreshReviewSummary(); refreshReviewGate()');
  return { tr, cells };
}

for (const [ui, html] of [['퀘스트', 'index.html'], ['클래식', 'classic/index.html']]) {
  test(`[${ui}] WEB-01 새 결과지(데모·직접 입력)를 올리면 이전 환자의 문진·답·판정·상담·진행 단계가 남지 않는다`, async () => {
    for (const start of ['loadDemo()', 'startManual()']) {
      const u = await bootUi(html);
      await completePatientA(u);
      u.routes['/api/ocr/demo'] = PATIENT_B;
      await u.run(start);
      const S = u.S;
      assert.equal(S.classify, null, `${start}: 판정`);
      assert.equal(S.questionnaire, null, `${start}: 문진`);
      assert.deepEqual(Object.keys(S.answers), [], `${start}: 답`);
      assert.equal(S.chat.messages.length, 0, `${start}: 상담`);
      assert.ok(S.maxReached <= 1, `${start}: 진행 단계 ${S.maxReached}`);
      // 결과 단계로 바로 가려 해도 B 의 화면에 A 의 판정이 그려지지 않는다
      u.run('goto(4)');
      assert.ok(S.step < 4, `${start}: 결과로 이동함(step ${S.step})`);
      assert.ok(!u.view().innerHTML.includes('환자A 리포트'));
      assert.deepEqual(u.errors, []);
    }
  });

  test(`[${ui}] WEB-01 다시 시작도 같은 초기화를 쓰고, 기다리던 판정 응답은 새 환자에게 붙지 않는다`, async () => {
    const u = await bootUi(html);
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    const pending = u.run('submitClassify()');        // 판정을 기다리는 사이 새 환자를 시작한다
    u.routes['/api/ocr/demo'] = PATIENT_B;
    await u.run('loadDemo()');
    await pending;
    assert.equal(u.S.classify, null, '이전 환자의 판정 응답이 새 환자에 붙었다');
    assert.equal(u.S.ocr.patient.name, '환자B');
    assert.equal(u.S.step, 1);
  });

  test(`[${ui}] WEB-02 검토 표에서 양성 행을 지우면 문진·답·판정이 무효가 되고 문진으로 바로 가지 못한다`, async () => {
    const u = await bootUi(html);
    await completePatientA(u);
    u.run('goto(1)');
    const tbody = u.document.ids.get('#tbody');
    fire(tbody, 'click', { target: { closest: (sel) => (sel === '[data-del]' ? { dataset: { del: '0' } } : null) } });   // 땅콩 행 삭제
    assert.equal(u.S.ocr.results[0].allergen_name, 'Egg white');
    u.run('goto(3)');                                   // 단계 표시로 문진을 다시 연다
    assert.ok(u.S.step < 3, `옛 문진이 열렸다(step ${u.S.step})`);
    assert.equal(u.S.questionnaire, null);
    assert.equal(u.S.answers.food_symptoms__agn0, undefined, '땅콩의 답(agn0)이 난백에 붙는다');
    assert.equal(u.S.classify, null);
    u.run('goto(4)');
    assert.ok(u.S.step < 4);
  });

  test(`[${ui}] WEB-02 판정 뒤 답을 바꾸면 그 판정은 결과로 그려지지 않는다`, async () => {
    const u = await bootUi(html);
    await completePatientA(u);
    u.run('goto(3)');
    u.run(`S.answers.food_symptoms__agn0 = ['none']`);
    u.run('goto(4)');
    assert.equal(u.S.step, 3);
    assert.equal(u.S.classify, null);
  });

  test(`[${ui}] WEB-03 수치 없이 Class 를 '++' 로 고치면 양성, 읽을 수 없는 표기는 확인 필요로 막는다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자C', [
      { allergen_name: 'Peanut', korean_name: '땅콩', value: null, class_value: null, interpretation: 'Negative', category: 'food' },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    const cells = {}; const tr = fakeRow(0, cells);
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'class_value', '++'));
    assert.equal(u.S.ocr.results[0].interpretation, 'Positive');
    assert.equal(u.run('posCount()'), 2);
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'class_value', 'abc'));
    assert.notEqual(u.S.ocr.results[0].interpretation, 'Negative');
    assert.equal(u.run('posCount()'), 1);
    assert.equal(u.run('reviewGateOpen()'), false, '판정을 정할 수 없는 행이 있는데 다음으로 넘어간다');
    u.run('goto(2)');
    assert.equal(u.S.step, 1);
  });

  // 검증4 N-3 로 계약이 바뀌었다: 숨은 답은 화면에서만 숨기고 요청에는 싣는다 — 서버 sanitize_answers 가 버리고 심한 반응은 미해결 위험으로 남긴다
  test(`[${ui}] WEB-04 숨은 후속 문항의 답은 화면에서 숨고, 판정 요청에는 그대로 실려 서버가 버린다`, async () => {
    const u = await bootUi(html);
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    u.run(`Object.assign(S.answers, { food_symptoms__agn1: ['none'], food_systemic: 'yes', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'severe' })`);
    u.run(`S.answers.food_systemic = 'no'`);           // 전신 반응을 '없음'으로 고쳤다
    await u.run('submitClassify()');
    const sent = u.calls.filter(c => c.path === '/api/classify').pop().body.answers;
    assert.equal(sent.food_systemic, 'no');
    assert.deepEqual(sent.food_systemic_foods, ['agn1'], '숨은 전신 반응 음식을 빼고 보냈다(서버가 미해결 위험을 남기지 못한다)');
    assert.equal(sent.food_systemic_sev__agn1, 'severe');
    assert.equal(u.run(`condMet({ question: 'food_systemic_foods', includes_any: ['agn1'] })`), false, '숨은 답이 그 아래 문항을 열었다');
    assert.deepEqual(sent.food_symptoms__agn1, ['none']);
  });

  test(`[${ui}] WEB-05 영문명을 손으로 고치면 옛 한글명이 남지 않는다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = PATIENT_B;
    await u.run('loadDemo()');
    const cells = { korean_name: makeEl('input') }; cells.korean_name.value = '새우';
    const tr = fakeRow(0, cells);
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'allergen_name', 'Peanut'));
    const row = u.S.ocr.results[0];
    assert.equal(row.allergen_name, 'Peanut');
    assert.equal(row.korean_name, '', '새우가 남았다');
    assert.equal(cells.korean_name.value, '');
    assert.equal(row.category, null);
    // 한글명을 고친 경우도 마찬가지 — 영문명이 남지 않는다
    const r2 = u.S.ocr.results[1]; const c2 = { allergen_name: makeEl('input') }; c2.allergen_name.value = 'Cat';
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(1, c2), 'korean_name', '개'));
    assert.equal(r2.allergen_name, '');
    assert.equal(c2.allergen_name.value, '');
    // 한글명 칸을 떠나면 등록 목록의 영문명으로 다시 채운다 — 목록에 없는 이름이면 비워 둔다(지어내지 않는다)
    const leave = async (value, kb) => {
      u.routes['/api/allergen'] = kb;
      const target = makeEl('input'); target.dataset.f = 'korean_name'; target.value = value;
      target.closest = (sel) => (sel === 'tr' ? fakeRow(1, {}) : null);
      fire(u.document.ids.get('#tbody'), 'blur', { target });
      await new Promise((r) => setTimeout(r, 10));
    };
    await leave('개', { korean_name: '개', canonical_name: 'Dog dander', category: 'animal', known: true });
    assert.equal(r2.allergen_name, 'Dog dander');
    assert.equal(r2.category, 'animal');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(1, {}), 'korean_name', '도토리나무껍질'));
    await leave('도토리나무껍질', { korean_name: null, canonical_name: '도토리나무껍질', category: 'other', known: false });
    assert.equal(r2.allergen_name, '');
  });

  test(`[${ui}] 검증2-3 새 결과지를 읽는 동안·읽기에 실패해도 이전 환자의 결과에 갈 수 없다`, async () => {
    const u = await bootUi(html);
    await completePatientA(u);
    let fail; u.routes['/api/ocr'] = () => new Promise((_, rej) => { fail = rej; });
    const pending = u.run('handleFile({ name: "b.jpg" })');
    assert.equal(u.S.ocr, null, '읽는 동안 A 의 결과지가 남았다');
    assert.equal(u.S.classify, null, '읽는 동안 A 의 판정이 남았다');
    u.run('goto(4)');
    assert.equal(u.S.step, 0);
    fail(new Error('network down'));
    await pending;
    assert.equal(u.S.ocr, null, '읽기에 실패하면 빈 상태여야 한다(A 가 아니라)');
    u.run('goto(4)');
    assert.equal(u.S.step, 0);
    assert.ok(!u.view().innerHTML.includes('환자A 리포트'));
  });

  test(`[${ui}] 검증2-3 B 를 읽는 사이 C 를 시작하면, 늦게 온 B 가 C 를 덮지 않는다`, async () => {
    const u = await bootUi(html);
    let finishB; u.routes['/api/ocr'] = () => new Promise((res) => { finishB = res; });
    const b = u.run('handleFile({ name: "b.jpg" })');
    u.routes['/api/ocr/demo'] = PATIENT_B;                 // C = 데모(환자B 데이터)
    await u.run('loadDemo()');
    assert.equal(u.S.ocr.patient.name, '환자B');
    finishB({ data: ocrOf('늦은B', [{ allergen_name: 'Cat', korean_name: '고양이', value: 3, class_value: 2, interpretation: 'Positive' }]) });
    await b;
    assert.equal(u.S.ocr.patient.name, '환자B', '늦게 온 결과지가 나중에 시작한 환자를 덮었다');
    assert.equal(u.S.step, 1);
  });

  test(`[${ui}] 검증2-1b 판정에 문진의 panel_key 를 돌려보내고, 409 panel_changed 면 문진을 새로 받아 다시 답하게 한다`, async () => {
    const u = await bootUi(html);
    let qn = 0;
    u.routes['/api/questionnaire'] = () => { qn += 1; return { data: { questionnaire: Object.assign(clone(FOOD_Q), { answer_prefill: qn > 1 ? { food_systemic: 'no' } : {} }), assessments: [], panel_key: `PK${qn}` } }; };
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    u.run(`S.answers.food_symptoms__agn0 = ['anaphylaxis']`);
    let cn = 0;
    u.routes['/api/classify'] = (body) => { cn += 1; return cn === 1 ? { status: 409, data: { detail: { code: 'panel_changed', message: 'panel changed' } } } : { data: CLASSIFY_A }; };
    await u.run('submitClassify()');
    await new Promise((r) => setTimeout(r, 10));            // 문진을 다시 받는다
    const sent = u.calls.filter(c => c.path === '/api/classify');
    assert.equal(sent[0].body.panel_key, 'PK1');
    assert.equal(qn, 2, '문진을 다시 받지 않았다');
    assert.equal(u.S.step, 3);
    assert.equal(u.S.answers.food_symptoms__agn0, undefined, '옛 답이 새 문진에 남았다');
    assert.deepEqual(clone(u.S.answers), { food_systemic: 'no' });
    assert.equal(u.S.classify, null);
    assert.equal(u.document.ids.get('#toast').textContent, require('./i18n.js').DICT.ko['q.panel_changed']);
    await u.run('submitClassify()');
    assert.equal(u.calls.filter(c => c.path === '/api/classify').pop().body.panel_key, 'PK2');
    assert.equal(u.S.step, 4);
  });

  test(`[${ui}] 검증2-1b 409 superseded 는 그 응답을 버리고 지금 상태를 둔다(오류 안내 없음)`, async () => {
    const u = await bootUi(html);
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    u.run(`S.answers.food_symptoms__agn0 = ['none']`);
    const before = JSON.stringify([u.S.questionnaire, u.S.answers]);
    u.document.ids.get('#toast').textContent = '';
    u.routes['/api/classify'] = () => ({ status: 409, data: { detail: { code: 'superseded', message: 'newer' } } });
    await u.run('submitClassify()');
    assert.equal(u.S.classify, null);
    assert.equal(JSON.stringify([u.S.questionnaire, u.S.answers]), before);
    assert.equal(u.S.step, 3);
    assert.equal(u.document.ids.get('#toast').textContent, '', '덮인 판정에 오류 안내를 띄웠다');
  });

  test(`[${ui}] 서버 계약: 상담·FHIR 요청에도 panel_key 를 싣고, 409 panel_changed 면 문진을 새로 받아 다시 답하게 한다`, async () => {
    const KO = require('./i18n.js').DICT.ko;
    for (const [what, route, call, tab] of [['상담', '/api/chat', "askChat('땅콩 먹어도 돼요?')", 'chat'], ['FHIR', '/api/fhir', 'loadFhir()', 'fhir']]) {
      const u = await bootUi(html);
      let qn = 0;
      u.routes['/api/questionnaire'] = () => { qn += 1; return { data: { questionnaire: clone(FOOD_Q), assessments: [], panel_key: `PK${qn}` } }; };
      await completePatientA(u);
      u.run(`RESULT_TAB = '${tab}'`);
      u.document.ids.get('#toast').textContent = '';
      u.document.querySelector('#fhirPreview').textContent = '';
      u.routes[route] = () => ({ status: 409, data: { detail: { code: 'panel_changed', panel_key: 'PK-now', message: 'panel changed' } } });
      await u.run(call);
      await new Promise((r) => setTimeout(r, 10));            // 문진을 다시 받는다
      const sent = u.calls.filter(c => c.path === route);
      assert.equal(sent.length, 1, what);
      assert.equal(sent[0].body.panel_key, 'PK1', `${what}: 문진의 panel_key 를 싣지 않았다`);
      assert.equal(qn, 2, `${what}: 문진을 다시 받지 않았다`);
      assert.equal(u.S.step, 3, what);
      assert.equal(u.S.classify, null, `${what}: 옛 판정이 남았다`);
      assert.equal(u.S.fhir, null, what);
      assert.equal(u.S.answers.food_symptoms__agn0, undefined, `${what}: 옛 답이 새 문진에 남았다`);
      assert.equal(u.S.chat.messages.length, 0, `${what}: 옛 판정 근거의 상담이 남았다`);
      assert.equal(u.S.qPanel, 'PK2', what);
      assert.equal(u.document.ids.get('#toast').textContent, KO['q.panel_changed'], what);
      assert.equal(u.document.querySelector('#fhirPreview').textContent, '', `${what}: 오류 안내를 띄웠다`);
      assert.deepEqual(u.errors, [], what);
    }
  });

  test(`[${ui}] 서버 계약: 생것 주의는 OAS 음식이 있으면 늘 붙이고, '대개 익히면 완화' 는 oas_cooking_ok === true 일 때만 붙인다`, async () => {
    const u = await bootUi(html);
    const D = require('./i18n.js').DICT;
    const card = (a) => u.run(ui === '퀘스트' ? `dexCard(${JSON.stringify(a)}, 0, {})` : `cardForAllergen(${JSON.stringify(a)})`);
    const base = { allergen_name: 'Birch', korean_name: '자작나무', category: 'pollen_tree', relevance: 'clinically_relevant', test_value: 3, test_unit: 'kU/L', class_value: 3,
      rationale_ko: '근거', oas_foods: ['사과', '복숭아'] };
    for (const lang of ['ko', 'en', 'zh']) {
      u.run(`I18N.setLang('${lang}')`);
      const raw = D[lang]['dex.oas_raw_caution'], cooked = D[lang]['dex.oas_cooked_milder'];
      assert.ok(raw && cooked, `${lang}: 문구 키가 없다`);
      const ok = card(Object.assign({}, base, { oas_cooking_ok: true }));
      assert.ok(ok.includes('사과, 복숭아' + raw + cooked), `${lang}: 국소 반응만 보고된 음식에는 주의와 완화 안내를 함께 붙인다`);
      for (const v of [false, undefined, null, 'true', 1]) {
        const a = Object.assign({}, base); if (v !== undefined) a.oas_cooking_ok = v;
        const out = card(a);
        assert.ok(out.includes('사과, 복숭아' + raw), `${lang}/${JSON.stringify(v)}: 생것 주의가 빠졌다`);
        assert.ok(!out.includes(cooked), `${lang}/${JSON.stringify(v)}: '익히면 완화' 를 붙였다`);
      }
      // OAS 음식이 없으면 어느 문구도 붙이지 않는다
      const none = card(Object.assign({}, base, { oas_foods: [], oas_cooking_ok: true }));
      assert.ok(!none.includes(raw) && !none.includes(cooked), `${lang}: OAS 음식 없이 문구를 그렸다`);
    }
    u.run(`I18N.setLang('ko')`);
  });

  test(`[${ui}] 지식 출처 링크: http(s) 주소만 링크로 그리고, javascript:·data: 등은 주제 이름만 글자로 둔다`, async () => {
    const u = await bootUi(html);
    const src = (url) => [{ topic: '천식', url, predicate_ko: '관련', label: 'L', review_status: 'reviewed' }];
    const render = (url) => u.run(`knowledgeSources(${JSON.stringify(src(url))})`);
    for (const bad of ['javascript:alert(1)', 'JavaScript:alert(1)', ' javascript:alert(1)', '\tjavascript:alert(1)', 'java\nscript:alert(1)',
      'data:text/html,<script>alert(1)</script>', 'vbscript:msgbox(1)', '//evil.example/x', 'ftp://x.example/', '/relative', 'https:/x', '']) {
      const out = render(bad);
      assert.ok(!/<a\b/i.test(out), `링크로 그렸다: ${JSON.stringify(bad)}`);
      assert.ok(!/href=/i.test(out), `href 를 남겼다: ${JSON.stringify(bad)}`);
      assert.ok(out.includes('천식'), `주제 이름이 빠졌다: ${JSON.stringify(bad)}`);
    }
    for (const good of ['https://en.wikipedia.org/wiki/Asthma', 'HTTP://example.org/a?b=1&c=2', ' https://example.org/ ']) {
      const out = render(good);
      assert.match(out, /<a href="https?:\/\/[^"]+" target="_blank" rel="noopener noreferrer">천식<\/a>/i, JSON.stringify(good));
    }
    assert.ok(render('https://x.example/?q="><img src=x onerror=alert(1)>').includes('&quot;&gt;&lt;img'), '주소 안의 따옴표를 이스케이프하지 않았다');
  });

  test(`[${ui}] 서버 계약: 해외 거주자의 꽃가루 시기 라벨이 빈 문자열이면 시기 줄을 그리지 않는다('undefined'·빈 구분자 없음)`, async () => {
    const u = await bootUi(html);
    const KO = require('./i18n.js').DICT.ko;
    const card = (a) => u.run(ui === '퀘스트' ? `dexCard(${JSON.stringify(a)}, 0, {})` : `cardForAllergen(${JSON.stringify(a)})`);
    const base = { allergen_name: 'Ragweed', korean_name: '돼지풀', category: 'pollen_weed', relevance: 'sensitized_only', test_value: 2, test_unit: 'kU/L', class_value: 2, rationale_ko: '근거' };
    const row = `<div class="k">${KO['dex.season']}</div>`;
    const shown = card(Object.assign({}, base, { season_label_ko: '8~10월' }));
    assert.ok(shown.includes(row) && shown.includes('8~10월'), '라벨이 있으면 시기 줄을 그린다(대조)');
    for (const label of ['', null, undefined]) {
      const out = card(Object.assign({}, base, { season_label_ko: label }));
      assert.ok(!out.includes(row), `시기 줄을 그렸다(${JSON.stringify(label)})`);
      assert.ok(!/undefined|null/.test(out), `'undefined'/'null' 을 그렸다(${JSON.stringify(label)})`);
      assert.ok(!/<span class="clamp">\s*<\/span>|<div class="v">\s*<\/div>/.test(out), '빈 값 칸을 그렸다');
    }
  });

  test(`[${ui}] 검증2-1a SPT 생리식염수 대조: 대조보다 3mm 이상 크지 않은 팽진은 양성으로 세지 않고, 대조를 고치면 문진이 무효가 된다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = { test_type: 'SPT', patient: { name: '환자S' }, results: [
      { index: 1, raw_text: 'Saline', allergen_name: 'Saline', korean_name: '생리식염수', mean_mm: 2, value: 2, unit: 'mm', category: 'control', review_flags: [] },
      { index: 2, raw_text: 'Peanut', allergen_name: 'Peanut', korean_name: '땅콩', mean_mm: 4, value: 4, unit: 'mm', category: 'food', review_flags: [] },
      { index: 3, raw_text: 'Egg', allergen_name: 'Egg white', korean_name: '난백', mean_mm: 8, value: 8, unit: 'mm', category: 'food', review_flags: [] }] };
    await u.run('loadDemo()');
    assert.equal(u.S.ocr.results[1].interpretation, 'Equivocal');
    assert.equal(u.run('posCount()'), 1);                    // 난백만
    assert.equal(u.run('reviewGateOpen()'), true);           // 확인 필요(Equivocal)는 막지 않는다
    assert.ok(u.view().innerHTML.includes('row-flag'));
    u.run('goto(2)'); await u.run('submitScreening()');
    assert.ok(u.S.questionnaire);
    u.run('goto(1)');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'value', '0'));   // 대조를 0 으로 고쳤다 → 땅콩도 양성
    assert.equal(u.run('posCount()'), 2);
    u.run('goto(3)');
    assert.ok(u.S.step < 3, '대조를 고쳤는데 옛 문진이 열렸다');
    assert.equal(u.S.questionnaire, null);
  });

  test(`[${ui}] 검증3 W2 대조 0mm 도 대조다 · 대조 행은 크기 칸을 수치보다 먼저 읽는다 — 서버와 같은 행만 양성으로 센다`, async () => {
    const spt = (saline, peanut) => ({ test_type: 'SPT', patient: { name: '환자S' }, results: [
      Object.assign({ index: 1, raw_text: 'Saline', allergen_name: 'Saline', korean_name: '생리식염수', unit: 'mm', category: 'control', review_flags: [] }, saline),
      Object.assign({ index: 2, raw_text: 'Peanut', allergen_name: 'Peanut', korean_name: '땅콩', unit: 'mm', category: 'food', interpretation: 'Positive', review_flags: [] }, peanut),
      { index: 3, raw_text: 'Egg', allergen_name: 'Egg white', korean_name: '난백', mean_mm: 8, value: 8, unit: 'mm', category: 'food', interpretation: 'Positive', review_flags: [] }] });
    // 서버(SERVER_R3_TABLE): 대조 0 + 땅콩 2mm 판독 양성 → 양성 아님(equivocal) / 대조 '4×4'·value 0 + 땅콩 5mm → 대조 4mm, 양성 아님
    for (const [saline, peanut] of [[{ value: 0 }, { mean_mm: 2, value: 2 }], [{ value: 0 }, { mean_mm: 1, value: 1 }], [{ size_text: '4×4', value: 0 }, { mean_mm: 5, value: 5 }]]) {
      const u = await bootUi(html);
      u.routes['/api/ocr/demo'] = spt(saline, peanut);
      await u.run('loadDemo()');
      const why = JSON.stringify([saline, peanut]);
      assert.equal(u.run('posCount()'), 1, `난백만 양성이어야 한다 ${why}`);
      assert.equal(u.run('rowInterp(S.ocr.results[1], S.ocr.test_type, salineMm(S.ocr))'), 'Equivocal', why);
      assert.equal(u.run('reviewGateOpen()'), true, why);                // 확인 필요(Equivocal)는 막지 않는다
      assert.ok(u.view().innerHTML.includes('row-flag'), why);
    }
  });

  test(`[${ui}] 검증3 W3 다른 척도 단위(IU/L)의 정성 class: 'P' 한 줄뿐이어도 양성으로 세어 다음 단계가 열리고, class 없는 수치는 음성으로 메우지 않는다`, async () => {
    const mast = (rows) => ({ test_type: 'MAST', patient: { name: '환자M' }, results: rows.map((r, i) =>
      Object.assign({ index: i + 1, raw_text: r.allergen_name, unit: 'IU/L', category: 'food', review_flags: [] }, r)) });
    for (const cls of ['P', 'POS', '양성', '阳性']) {
      const u = await bootUi(html);
      u.routes['/api/ocr/demo'] = mast([{ allergen_name: 'Peanut', korean_name: '땅콩', class_value: cls, value: null, interpretation: 'Positive' }]);
      await u.run('loadDemo()');
      assert.equal(u.run('posCount()'), 1, `${cls}: 서버는 양성으로 센다`);
      assert.equal(u.run('reviewGateOpen()'), true, `${cls}: 다음 단계가 막혔다`);
    }
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = mast([{ allergen_name: 'Peanut', korean_name: '땅콩', class_value: 'P', value: 100 },
      { allergen_name: 'Egg white', korean_name: '난백', class_value: null, value: 0.1 },
      { allergen_name: 'Milk', korean_name: '우유', class_value: 'N', value: 50, interpretation: 'Positive' }]);
    await u.run('loadDemo()');
    assert.equal(u.run('posCount()'), 1, '땅콩만 양성');
    assert.notEqual(u.S.ocr.results[1].interpretation, 'Negative', 'class 없는 IU/L 수치를 음성으로 적었다(서버는 unknown)');
    assert.notEqual(u.run('rowInterp(S.ocr.results[1], "MAST", null)'), 'Negative');
    assert.equal(u.run('rowInterp(S.ocr.results[2], "MAST", null)'), 'Negative', '결과지 class 가 N 이면 음성(서버 negative)');
    assert.equal(u.run('reviewGateOpen()'), true);
  });

  test(`[${ui}] 검증4 category 없이 이름으로만 알아보는 대조(Saline·히스타민)는 양성 항원 수에 세지 않는다 — 서버 build_assessments 가 건너뛴다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자Q', [
      { allergen_name: 'Saline', korean_name: '', value: 5, class_value: 3, interpretation: 'Positive' },
      { allergen_name: '', korean_name: '히스타민', value: 8, class_value: 4, interpretation: 'Positive' },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    assert.equal(u.run('isControl(S.ocr.results[0])'), false, '전제: category 로는 대조가 아니다');
    assert.equal(u.run('posCount()'), 1, '이름으로 알아보는 대조를 양성 항원으로 셌다');
  });

  test(`[${ui}] 검증4 R4-6 수치 없는 검사 대조 행(Control)이 있어도 검토를 마칠 수 있다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자K', [
      { allergen_name: 'Control', korean_name: '', category: 'control', value: null, class_value: null, interpretation: 'Unknown' },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    assert.equal(u.run('flaggedCount()'), 0);
    assert.equal(u.run('reviewGateOpen()'), true, '대조 행 때문에 다음 단계가 막혔다');
    assert.equal(u.run('posCount()'), 1);
    u.run('refreshReviewGate()');
    assert.equal(u.document.ids.get('#next').disabled, false);
  });

  test(`[${ui}] 검증6 R6-2 등급만 찍힌 SPT 행(class 3+ · 크기 빈칸)은 막히지 않는다 — 결과지 등급을 안내에 보이고, 양성 버튼으로 정한다`, async () => {
    const u = await bootUi(html);
    const D = require('./i18n.js').DICT.ko;
    u.routes['/api/ocr/demo'] = { test_type: 'SPT', patient: { name: '환자U' }, results: [
      { index: 1, raw_text: 'Peanut', allergen_name: 'Peanut', korean_name: '땅콩', mean_mm: 6, value: 6, unit: 'mm', category: 'food', interpretation: 'Positive', review_flags: [] },
      { index: 2, raw_text: 'D. farinae', allergen_name: 'D. farinae', korean_name: '집먼지진드기', class_value: '3+', size_text: '', unit: 'mm', category: 'mite', interpretation: 'Unknown', review_flags: [] }] };
    await u.run('loadDemo()');
    const st = () => [u.run('rowInterp(S.ocr.results[1], "SPT", null)'), u.run('serverStatus(S.ocr.results[1], "SPT", null)'), u.run('reviewGateOpen()')];
    assert.deepEqual(st(), ['Unknown', 'unknown', false]);
    u.run(`REVIEW_TAB = 'flag'; renderReview()`);
    const page = u.view().innerHTML, note = D['s1.size_unreadable_note'].replace('{printed}', 'class 3+');
    assert.ok(page.includes(note), '안내에 결과지 등급이 없다(SPT 표에는 class 칸이 없다)');
    assert.ok(/양성/.test(note) && /0/.test(note) && /mm/.test(note), '안내가 세 가지 길(크기·양성·0)을 말하지 않는다');
    assert.doesNotMatch(page, /data-toggle="\d+" disabled/, '양성/음성 버튼을 잠갔다 — 숫자가 없는 결과지는 막다른 길이 된다');
    const tog = makeEl('button'); tog.dataset.toggle = '1';
    const click = () => fire(u.document.ids.get('#tbody'), 'click', { target: { closest: (sel) => (sel === '[data-toggle]' ? tog : null) } });
    click();                                                    // 결과지가 3+ 를 양성으로 보고했다
    assert.deepEqual(st(), ['Positive', 'positive', true], '화면 양성 = 서버 양성 · 다음 단계가 열린다');
    assert.equal(u.run('sizeNoteHtml(S.ocr.results[1])'), '');
    assert.equal(u.run('posCount()'), 2);
    click();                                                    // 음성은 크기 없이 정할 수 없다 — 서버도 판정하지 않는다
    assert.deepEqual(st(), ['Unknown', 'unknown', false]);
    assert.notEqual(u.run('sizeNoteHtml(S.ocr.results[1])'), '', '막힌 행의 안내가 사라졌다');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(1, {}), 'value', '6'));   // 원본에 크기가 있으면 적는다
    assert.equal(u.S.ocr.results[1].mean_mm, 6);
    assert.deepEqual(st(), ['Positive', 'positive', true]);
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증4 R4-4 크기를 못 읽은 SPT 행은 안내가 붙고, 양성 버튼만 판정을 정한다(R6-2) — 크기를 숫자로 적으면 그 숫자로 판정한다`, async () => {
    const u = await bootUi(html);
    const D = require('./i18n.js').DICT.ko;
    u.routes['/api/ocr/demo'] = { test_type: 'SPT', patient: { name: '환자T' }, results: [
      { index: 1, raw_text: 'Egg', allergen_name: 'Egg', korean_name: '달걀', size_text: '0/5', unit: 'mm', category: 'food', interpretation: 'Negative', review_flags: [] },
      { index: 2, raw_text: 'Peanut', allergen_name: 'Peanut', korean_name: '땅콩', mean_mm: 8, value: 8, unit: 'mm', category: 'food', interpretation: 'Positive', review_flags: [] }] };
    await u.run('loadDemo()');
    assert.equal(u.run('rowInterp(S.ocr.results[0], "SPT", null)'), 'Unknown');
    assert.equal(u.run('reviewGateOpen()'), false);
    u.run(`REVIEW_TAB = 'flag'; renderReview()`);
    const page = u.view().innerHTML;
    assert.ok(page.includes(D['s1.size_unreadable_note'].replace('{printed}', '0/5')), '크기 안내(결과지 표기)가 없다');
    // 검증6 R6-2 로 바뀌었다: 버튼을 잠그지 않는다 — 결과지가 양성으로 보고했으면 양성으로 정한다(서버도 적힌 양성을 따른다).
    // 음성은 크기 없이 정할 수 없다(서버 unknown) — 판정 안 함으로 남고 안내도 남는다
    assert.doesNotMatch(page, /data-toggle="\d+" disabled/, '양성/음성 버튼을 잠갔다');
    const tog = makeEl('button'); tog.dataset.toggle = '0';
    const click = () => fire(u.document.ids.get('#tbody'), 'click', { target: { closest: (sel) => (sel === '[data-toggle]' ? tog : null) } });
    click();
    assert.equal(u.S.ocr.results[0].interpretation, 'Positive');
    assert.equal(u.run('rowInterp(S.ocr.results[0], "SPT", null)'), 'Positive');
    assert.equal(u.run('serverStatus(S.ocr.results[0], "SPT", null)'), 'positive');
    assert.equal(u.run('sizeNoteHtml(S.ocr.results[0])'), '', '양성으로 정했는데 안내가 남았다');
    assert.equal(u.run('reviewGateOpen()'), true);
    click();
    assert.equal(u.S.ocr.results[0].interpretation, 'Negative');
    assert.equal(u.run('rowInterp(S.ocr.results[0], "SPT", null)'), 'Unknown', '크기 없이 음성으로 정했다');
    assert.equal(u.run('serverStatus(S.ocr.results[0], "SPT", null)'), 'unknown');
    assert.notEqual(u.run('sizeNoteHtml(S.ocr.results[0])'), '');
    assert.equal(u.run('reviewGateOpen()'), false);
    // 원본을 보고 크기를 숫자로 적는다 → 크기 칸은 지우고, 서버도 그 숫자로 판정한다
    for (const [typed, want, status] of [['0', 'Negative', 'negative'], ['6', 'Positive', 'positive']]) {
      fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'value', typed));
      const r = u.S.ocr.results[0];
      assert.equal(r.size_text, null, typed); assert.equal(r.mean_mm, Number(typed), typed);
      assert.equal(r.interpretation, want, typed);
      assert.equal(u.run('serverStatus(S.ocr.results[0], "SPT", null)'), status, typed);
      assert.equal(u.run('sizeNoteHtml(S.ocr.results[0])'), '', `${typed}: 안내가 남았다`);
      assert.equal(u.run('reviewGateOpen()'), true, typed);
    }
  });

  test(`[${ui}] 검증4 R4-5 class 를 읽을 수 없는 표기(±)로 고치면 행은 계속 막히고 검증 표시도 남는다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자P', [
      { allergen_name: 'Peanut', korean_name: '땅콩', value: 0.1, class_value: 3, interpretation: 'Negative', category: 'food', review_flags: ['class_value_mismatch'] },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    const r = u.S.ocr.results[0];
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'class_value', '±'));
    assert.equal(r.class_value, '±');
    assert.equal(r.interpretation, 'Unknown');
    assert.deepEqual(clone(r.review_flags), ['class_value_mismatch'], '읽을 수 없는 class 로 고쳤는데 검증 표시를 내렸다');
    assert.notEqual(r.reviewed, true);
    assert.equal(u.run('reviewGateOpen()'), false);
    assert.equal(u.run('isPositive(S.ocr.results[0], "MAST", null)'), false);
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'class_value', '0'));   // 읽을 수 있는 class 로 고쳤다
    assert.deepEqual(clone(r.review_flags), []);
    assert.equal(r.interpretation, 'Negative');
    assert.equal(u.run('reviewGateOpen()'), true);
  });

  test(`[${ui}] 검증4 N-3 닫은 질문 아래의 심한 반응 답도 서버로 보낸다 — 결과는 서버의 미해결 위험 문장을 보이고, 다시 열면 예전 선택이 보인다`, async () => {
    const u = await bootUi(html);
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    u.run(`Object.assign(S.answers, { food_symptoms__agn0: ['none'], food_symptoms__agn1: ['none'], food_systemic: 'yes', food_systemic_foods: ['agn1'], food_systemic_sev__agn1: 'severe' })`);
    u.run(`S.answers.food_systemic = 'no'`);                    // 전신 반응을 '없음'으로 고쳤다 → 아래 두 문항이 숨는다(연쇄)
    assert.equal(u.run(`condMet({ question: 'food_systemic', equals: 'yes' })`), false);
    assert.equal(u.run(`condMet({ question: 'food_systemic_foods', includes_any: ['agn1'] })`), false, '숨은 답이 그 아래 문항을 열었다');
    const sentence = '이전 답변에 난백 심한 반응이 적혀 있었지만 지금 답과 맞지 않아 판정에 쓰지 않았습니다. 그 반응이 있었는지 진료에서 꼭 확인하세요.';
    const res = clone(CLASSIFY_A); Object.assign(res.assessments[1], { relevance: 'indeterminate', rationale_ko: sentence });
    u.routes['/api/classify'] = res;
    await u.run('submitClassify()');
    assert.equal(u.S.step, 4);
    for (const route of ['/api/classify', '/api/chat', '/api/fhir']) {
      if (route === '/api/chat') { u.run(`RESULT_TAB = 'chat'`); u.routes['/api/chat'] = { reply: '답', source: 'rule', disclaimer: '', suggestions: [], translation: { total: 0, untranslated: 0 } }; await u.run(`askChat('난백 먹어도 돼요?')`); }
      if (route === '/api/fhir') { u.run(`RESULT_TAB = 'fhir'`); await u.run('loadFhir()'); }
      const sent = u.calls.filter(c => c.path === route).pop().body.answers;
      assert.equal(sent.food_systemic, 'no', route);
      assert.deepEqual(sent.food_systemic_foods, ['agn1'], `${route}: 숨은 전신 반응 음식을 빼고 보냈다`);
      assert.equal(sent.food_systemic_sev__agn1, 'severe', route);
    }
    const card = u.run(ui === '퀘스트' ? 'dexCard(S.classify.assessments[1], 1, {})' : 'cardForAllergen(S.classify.assessments[1])');
    assert.ok(card.includes(sentence), '서버의 미해결 위험 문장을 보이지 않는다');
    // 질문을 다시 열면 예전 선택이 그대로 보여 지울 수 있다
    u.run(`S.answers.food_systemic = 'yes'`);
    u.run('goto(3)');
    if (ui === '퀘스트') u.run(`questGo('food_systemic_foods')`);
    const page = u.view().innerHTML;
    assert.match(page, /class="chip-opt sel" data-v="agn1"/, '다시 연 문항에 예전 선택이 없다');
    if (ui === '클래식') assert.match(page, /<div class="q-block" data-qid="food_systemic_foods"/, '다시 연 문항이 숨어 있다');
    assert.deepEqual(u.errors, []);
  });

  // 검증5: 숨은 답은 고칠 때 지우되, 서버가 미해결 위험으로 남길 심한 반응 근거(와 그 음식 선택)만 남긴다. 보낸 답은 scratch
  // classify_check.py 로 서버 판정을 확인했다 — (a)(b)는 사과에 미해결 위험 문장·가열 안심 문장 없음, R5-4 는 복숭아 중증도 미상
  test(`[${ui}] 검증5 R5-3 숨은 교차반응 '해당 없음'은 지운다 — 마무리 문항에서 고른 사과가 남아 서버로 간다`, async () => {
    const { u, dom, answer, sent } = await birchApple(html, ui);
    answer('oral_allergy_syndrome', 'no');
    answer('pollen_season__spring_tree', 'yes');
    answer('crossreact__agn0', 'none');
    answer('pollen_season__spring_tree', 'no');                 // 교차반응 문항이 숨는다 — '해당 없음'은 근거가 아니라 지운다
    assert.equal(u.S.answers.crossreact__agn0, undefined, '숨은 해당 없음을 남겼다');
    if (ui === '클래식') assert.deepEqual(dom.selected('crossreact__agn0'), [], '지운 답의 선택 표시가 남았다(다시 열리면 보인다)');
    answer('food_general_react', 'Apple');                      // 사과가 교차반응 문항을 다시 연다 — 빈 문항이라 사과를 '답한 음식'으로 보지 않는다
    assert.deepEqual(clone(u.S.answers.food_general_react), ['Apple'], '다시 열린 숨은 답이 사과를 지웠다');
    assert.equal(u.run(`condMet({ question: 'food_general_react', includes_any: ['Apple'] })`), true);
    assert.deepEqual(await sent(), { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', food_general_react: ['Apple'] });
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증5 R5-4 숨은 '입·목만'은 지운다 — 다음에 고른 복숭아의 증상 범위로 보내지 않는다`, async () => {
    const { u, dom, answer, sent } = await birchApple(html, ui);
    answer('pollen_season__spring_tree', 'yes');
    answer('crossreact__agn0', 'Apple');
    answer('crossreact_sev__agn0', 'oral');
    answer('crossreact__agn0', 'Apple');                        // 사과를 빼서 증상 범위 문항이 숨는다 — '입·목만'은 근거가 아니라 지운다
    assert.equal(u.S.answers.crossreact_sev__agn0, undefined, '숨은 입·목만을 남겼다');
    if (ui === '클래식') assert.deepEqual(dom.selected('crossreact_sev__agn0'), [], '지운 답의 선택 표시가 남았다');
    answer('crossreact__agn0', 'Peach');                        // 복숭아를 골랐다 → 증상 범위 문항이 빈 채로 다시 열린다
    if (ui === '퀘스트') { u.run(`questGo('crossreact_sev__agn0')`); assert.deepEqual(dom.selected('crossreact_sev__agn0'), [], '다시 연 문항에 예전 답이 보인다'); }
    assert.deepEqual(await sent(), { pollen_season__spring_tree: 'yes', crossreact__agn0: ['Peach'] }, '답하지 않은 증상 범위를 보냈다');
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증6 R5-3 남긴 숨은 교차반응 답이 다시 열려도 '답한 음식'이 아니다 — 마무리 문항에서 고른 복숭아와 사과 근거가 함께 간다`, async () => {
    const { u, answer, sent } = await birchApple(html, ui);
    answer('oral_allergy_syndrome', 'no');
    answer('pollen_season__spring_tree', 'yes');
    answer('crossreact__agn0', 'Apple');
    answer('crossreact_sev__agn0', 'anaphylaxis');
    answer('pollen_season__spring_tree', 'no');                 // 두 답은 심한 반응 근거라 숨은 채 남긴다
    assert.deepEqual(clone(u.S.qRetained), { crossreact__agn0: true, crossreact_sev__agn0: true });
    answer('food_general_react', 'Peach');                      // 복숭아가 교차반응 문항을 다시 연다 — 남긴 답(사과)은 환자가 새로 답한 것이 아니다
    assert.deepEqual(clone(u.S.answers.food_general_react), ['Peach'], '다시 열린 남긴 답이 복숭아를 지웠다');
    if (ui === '퀘스트') assert.equal(u.run(`foodJudged().has('Peach')`), false);
    assert.deepEqual(await sent(), { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', crossreact__agn0: ['Apple'], crossreact_sev__agn0: 'anaphylaxis', food_general_react: ['Peach'] });
    // 환자가 그 문항을 다시 고치면 '남김' 표시를 지운다 — 그 뒤로는 그 문항에서 답한 음식으로 본다
    u.run('goto(3)');
    answer('crossreact__agn0', 'Peach');
    assert.equal(u.S.qRetained.crossreact__agn0, undefined, '환자가 고친 답에 남김 표시가 남았다');
    assert.equal(u.S.qRetained.crossreact_sev__agn0, true);
    answer('pollen_season__spring_tree', 'yes');
    answer('crossreact_sev__agn0', 'systemic');                 // 한 개 고르는 문항도 고치면 표시를 지운다
    assert.equal(u.S.qRetained.crossreact_sev__agn0, undefined);
    // 새 문진·새 환자면 표시를 비운다
    u.run('S.qRetained.x = true'); u.run(`setQuestionnaire({ questionnaire: S.questionnaire, assessments: [] }, 'ko', S.qKey)`);
    assert.deepEqual(clone(u.S.qRetained), {});
    u.run('S.qRetained.x = true'); await u.run('loadDemo()');
    assert.deepEqual(clone(u.S.qRetained), {});
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증5 보내기 직전에도 숨은 답을 지운다(저장된 답 등 클릭 없이 남은 것) — 그 판정은 버려지지 않는다`, async () => {
    const { u, sent } = await birchApple(html, ui);
    u.run(`Object.assign(S.answers, { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', crossreact__agn0: ['none'], food_systemic: 'no', food_systemic_foods: ['agn1'] })`);
    assert.deepEqual(await sent(), { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', food_systemic: 'no', food_systemic_foods: ['agn1'] });
    assert.equal(u.S.step, 4, '보내기 전에 답을 지운 뒤 입력 키를 잡지 않아 판정을 버렸다');
    assert.ok(u.S.classify);
  });

  test(`[${ui}] 검증5 N-3(a) 숨은 교차반응 아나필락시스와 그 음식(사과)은 남겨 보낸다 — 다시 열면 고른 채로 보인다`, async () => {
    const { u, dom, answer, sent } = await birchApple(html, ui);
    answer('oral_allergy_syndrome', 'no');
    answer('pollen_season__spring_tree', 'yes');
    answer('severity__pollen_spring_tree', 'moderate');
    answer('crossreact__agn0', 'Apple');
    answer('crossreact_sev__agn0', 'anaphylaxis');
    answer('food_symptoms__agn1', 'oral');
    answer('severity__agn1', 'mild');
    answer('food_systemic', 'no');
    answer('pollen_season__spring_tree', 'no');                 // 교차반응 두 문항·꽃가루 중증도가 숨는다 — 꽃가루 중증도는 음식 근거가 아니라 지운다
    assert.equal(u.S.answers.severity__pollen_spring_tree, undefined);
    assert.equal(u.run(`condMet({ question: 'crossreact__agn0', includes_any: ['Apple'] })`), false, '남긴 숨은 답이 그 아래 문항을 열었다');
    assert.equal(u.run(`shownAnswers(S.questionnaire, S.answers).crossreact_sev__agn0`), undefined);
    if (ui === '클래식') {
      assert.deepEqual(dom.selected('severity__pollen_spring_tree'), [], '지운 답의 선택 표시가 남았다');
      assert.deepEqual(dom.selected('crossreact_sev__agn0'), ['anaphylaxis'], '남긴 답의 선택 표시를 껐다');
      assert.deepEqual(dom.selected('pollen_season__spring_tree'), ['no'], '방금 고른 답의 표시를 껐다');
    }
    assert.deepEqual(await sent(), { oral_allergy_syndrome: 'no', pollen_season__spring_tree: 'no', crossreact__agn0: ['Apple'], crossreact_sev__agn0: 'anaphylaxis',
      food_symptoms__agn1: ['oral'], severity__agn1: 'mild', food_systemic: 'no' });
    // 다시 열면 남긴 답이 고른 채로 보인다(환자가 보고 고칠 수 있다)
    u.run(`S.answers.pollen_season__spring_tree = 'yes'`); u.run('goto(3)');
    if (ui === '퀘스트') u.run(`questGo('crossreact_sev__agn0')`);
    assert.deepEqual(dom.selected('crossreact_sev__agn0'), ['anaphylaxis']);
    if (ui === '퀘스트') u.run(`questGo('crossreact__agn0')`);
    assert.deepEqual(dom.selected('crossreact__agn0'), ['Apple']);
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증5 N-3(b) 숨은 음식 전신 반응(사과·아나필락시스)은 남겨 보낸다`, async () => {
    const { u, answer, sent } = await birchApple(html, ui);
    answer('food_symptoms__agn1', 'oral');
    answer('severity__agn1', 'mild');
    answer('food_systemic', 'yes');
    answer('food_systemic_foods', 'agn1');
    answer('food_systemic_sev__agn1', 'anaphylaxis');
    answer('pollen_season__spring_tree', 'no');
    answer('oral_allergy_syndrome', 'no');
    answer('food_systemic', 'no');                              // 전신 반응을 '없음'으로 고쳤다 → 아래 두 문항이 숨는다
    assert.equal(u.run(`condMet({ question: 'food_systemic_foods', includes_any: ['agn1'] })`), false);
    assert.deepEqual(await sent(), { food_symptoms__agn1: ['oral'], severity__agn1: 'mild', food_systemic: 'no', food_systemic_foods: ['agn1'],
      food_systemic_sev__agn1: 'anaphylaxis', pollen_season__spring_tree: 'no', oral_allergy_syndrome: 'no' });
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증3 W4 class 와 '<'·'>' 구간이 반대인 행은 적힌 양성이어도 세지 않고 다음 단계를 막는다 — class 를 고치면 풀린다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자C', [
      { allergen_name: 'Peanut', korean_name: '땅콩', value: null, value_text: '<0.35', class_value: '3', interpretation: 'Positive', category: 'food' },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    assert.equal(u.run('posCount()'), 1, '난백만 양성(서버 _is_positive)');
    assert.equal(u.run('rowInterp(S.ocr.results[0], "MAST", null)'), 'Unknown');
    assert.equal(u.run('reviewGateOpen()'), false, '판정할 수 없는 행이 있는데 다음 단계가 열렸다');
    // 양성/음성 버튼으로는 풀리지 않는다(서버가 적힌 판정을 믿지 않는다) — 고칠 칸을 안내한다. 표에는 '<0.35' 가 보이지 않으므로 안내에 적는다
    const D = require('./i18n.js').DICT.ko;
    assert.ok(u.run('flaggedCount()') >= 1);
    u.run(`REVIEW_TAB = 'flag'; renderReview()`);   // 업로드는 막힌 행이 있으면 이 탭으로 연다(flaggedCount)
    assert.ok(u.view().innerHTML.includes(D['s1.bound_conflict_note'].replace('{cls}', '3').replace('{vt}', '&lt;0.35')), '고칠 칸 안내가 없다');
    u.run(`S.ocr.results[0].interpretation = toggledInterp(S.ocr.results[0], 'MAST', null)`);
    assert.equal(u.run('rowInterp(S.ocr.results[0], "MAST", null)'), 'Unknown', '버튼으로 풀렸다(서버는 이 행을 판정하지 않는다)');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'class_value', '0'));   // 원본을 보고 class 를 0 으로 고쳤다
    assert.equal(u.S.ocr.results[0].interpretation, 'Negative');
    assert.equal(u.run('reviewGateOpen()'), true);
    assert.equal(u.run('boundConflictNoteHtml(S.ocr.results[0])'), '', 'class 를 고친 뒤에도 안내가 남는다');
  });

  test(`[${ui}] 검증3 다른 척도 단위(IU/L) 행의 수치를 고쳐도 kU/L 기준 class 를 지어내지 않는다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = ocrOf('환자M', [
      { allergen_name: 'Peanut', korean_name: '땅콩', value: 100, unit: 'IU/L', class_value: 'N', interpretation: 'Negative', category: 'food' },
      { allergen_name: 'Egg white', korean_name: '난백', value: 2, class_value: 2, interpretation: 'Positive', category: 'food' }]);
    await u.run('loadDemo()');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(0, {}), 'value', '0.5'));   // kU/L 기준이면 class 1(양성)
    assert.equal(u.S.ocr.results[0].class_value, 'N', 'IU/L 수치로 class 를 바꿨다');
    assert.equal(u.run('posCount()'), 1, '땅콩이 양성이 됐다');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(fakeRow(1, {}), 'value', '0.1'));   // kU/L 행은 예전처럼 class 를 다시 계산한다
    assert.equal(u.S.ocr.results[1].class_value, u.run('valueToClass(0.1)'));
  });

  test(`[${ui}] 검증7 R6-3 단위만 kU/L 로 고쳐도 행 표시·양성 수·다음 단계가 바로 바뀐다 — 수치를 고칠 때와 같다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = peanutIUL();
    await u.run('loadDemo()');
    const { tr, cells } = reviewRow(u), next = () => u.document.ids.get('#next').disabled;
    assert.equal(u.run('rowInterp(S.ocr.results[0], "UniCAP", null)'), 'Equivocal');
    assert.deepEqual([tr.classList.contains('row-flag'), u.run('posCount()'), next()], [true, 0, true]);
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'unit', 'kU/L'));
    assert.equal(u.S.ocr.results[0].unit, 'kU/L');
    assert.equal(u.run('serverStatus(S.ocr.results[0], "UniCAP", null)'), 'positive', '전제: 서버는 kU/L 의 >100 을 양성으로 센다');
    assert.equal(tr.classList.contains('row-flag'), false, "'확인 필요' 표시가 남았다");
    assert.equal(cells.toggle.textContent, u.run('posToggleLabel("Positive")'));
    assert.ok(cells.toggle.classList.contains('on'));
    assert.equal(u.document.ids.get('#posN').textContent, 1);
    assert.equal(next(), false, '하나뿐인 양성 행인데 다음 단계가 막혀 있다');
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'unit', 'IU/L'));   // 되돌리면 다시 판정하지 않는다
    assert.deepEqual([tr.classList.contains('row-flag'), u.run('posCount()'), next()], [true, 0, true]);
    // 단위만 고친 행은 적힌 판정(결과지가 보고한 양성)을 지우지 않는다 — kU/L 수치가 0.1 이어도 서버는 적힌 양성을 따른다
    Object.assign(u.S.ocr.results[0], { value: 0.1, value_text: null, interpretation: 'Positive' });
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'unit', 'kU/L'));
    assert.equal(u.S.ocr.results[0].interpretation, 'Positive', '단위를 고쳤더니 결과지의 양성이 음성으로 바뀌었다');
    assert.equal(u.run('serverStatus(S.ocr.results[0], "UniCAP", null)'), 'positive');
    assert.deepEqual([tr.classList.contains('row-flag'), u.run('posCount()'), next()], [false, 1, false]);
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증7 R6-1 단위 칸을 비우면 수치 칸에 찍힌 단위(IU/L)로 판정한다 — 서버 AllergenResult 가 빈 단위를 그 단위로 채운다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = peanutIUL();
    await u.run('loadDemo()');
    const { tr } = reviewRow(u);
    const st = () => [u.run('serverStatus(S.ocr.results[0], "UniCAP", null)'), u.run('rowInterp(S.ocr.results[0], "UniCAP", null)'),
      u.run('posCount()'), u.document.ids.get('#next').disabled, tr.classList.contains('row-flag')];
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'unit', 'kU/L'));
    assert.deepEqual(st(), ['positive', 'Positive', 1, false, false]);
    for (const cleared of ['', '  ']) {
      fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'unit', cleared));
      assert.equal(u.S.ocr.results[0].unit, cleared, '빈 단위 칸을 화면이 채웠다(서버가 채운다)');
      assert.deepEqual(st(), ['unknown', 'Equivocal', 0, true, true], `${JSON.stringify(cleared)}: 빈 단위를 kU/L 로 보고 '>100 IU/L' 을 양성으로 셌다`);
    }
    // 수치를 적으면 결과지 표기(value_text)는 지운다 — 이제 빈 단위는 kU/L 이다(서버도 채울 단위가 없다)
    fire(u.document.ids.get('#tbody'), 'input', inputEvent(tr, 'value', '5'));
    assert.equal(u.S.ocr.results[0].value_text, null);
    assert.equal(u.S.ocr.results[0].class_value, u.run('valueToClass(5)'), 'kU/L 수치인데 class 를 계산하지 않았다');
    assert.deepEqual(st(), ['positive', 'Positive', 1, false, false]);
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증7 R6-1 빈 단위 칸으로 들어온 행·검사 종류를 바꾼 행도 수치 칸의 단위를 쓴다 — kU/L 로 채우지 않는다`, async () => {
    const u = await bootUi(html);
    u.routes['/api/ocr/demo'] = peanutIUL({ unit: '', value_text: '>100 (IU/L)' });
    await u.run('loadDemo()');
    assert.equal(u.S.ocr.results[0].unit, 'IU/L', "빈 단위를 kU/L 로 채웠다 — '>100 IU/L' 이 100 kU/L 초과(양성)가 된다");
    assert.equal(u.run('posCount()'), 0);
    u.S.ocr.results[0].unit = '';
    fire(u.document.ids.get('#testType'), 'change', { target: { value: 'MAST' } });
    assert.equal(u.S.ocr.results[0].unit, 'IU/L');
    assert.equal(u.run('posCount()'), 0);
    // class 와 구간이 반대라는 안내도 kU/L 행에만 붙인다 — IU/L 구간은 0.35 경계로 읽지 않는다(서버 off-scale 행은 class 만 본다)
    Object.assign(u.S.ocr.results[0], { unit: '', value_text: '<0.35 IU/L', class_value: '3', interpretation: null });
    assert.equal(u.run('boundConflictNoteHtml(S.ocr.results[0])'), '');
    assert.equal(u.run('posCount()'), 1, '서버는 IU/L 행의 class 3 을 양성으로 센다');
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증3 W5 강도를 모르는 항원 카드(IU/L 정성 class)는 단계 점·강도 문구를 그리지 않는다`, async () => {
    const u = await bootUi(html);
    const D = require('./i18n.js').DICT.ko;
    const a = { allergen_name: 'Peanut', korean_name: '땅콩', category: 'food', relevance: 'sensitized_only', class_value: 'P', test_value: 100, test_unit: 'IU/L', strength: null, rationale_ko: '근거' };
    const out = u.run(ui === '퀘스트' ? `dexCard(${JSON.stringify(a)}, 0, {})` : `cardForAllergen(${JSON.stringify(a)})`);
    assert.ok(!out.includes('class="pips'), '강도를 모르는데 단계 점을 그렸다');
    // '감작 강' 은 단계 칸 이름 '감작 강도' 에도 들어 있다 — 뒤에 한글이 이어지지 않는 강도 문구만 센다
    for (const k of ['weak', 'moderate', 'strong']) assert.ok(!new RegExp(D['dex.strength'].replace('{s}', D[`strength.${k}`]) + '(?![가-힣])').test(out), `강도 문구(${k})를 그렸다`);
    assert.ok(!/undefined|strength\.null/.test(out));
    if (ui === '퀘스트') assert.ok(out.includes(`<dt>${D['dex.stat_level']}</dt><dd><span class="dim">—</span></dd>`), '단계 칸은 빈 표시(—)');
  });

  test(`[${ui}] 검증3 W6 판정 503 store_unavailable: 화면 언어로 '잠시 후 다시' 를 알리고, 버튼을 되살려 다시 보낼 수 있다`, async () => {
    const u = await bootUi(html);
    const D = require('./i18n.js').DICT;
    await u.run('loadDemo()'); u.run('goto(2)'); await u.run('submitScreening()');
    u.run(`S.answers.food_symptoms__agn0 = ['none']`);
    u.routes['/api/classify'] = () => ({ status: 503, data: { detail: { code: 'store_unavailable', message: '결과 저장소를 쓸 수 없어 판정을 저장하지 못했습니다. 잠시 후 다시 시도해 주세요.' } } });
    for (const lang of ['ko', 'en', 'zh']) {
      u.run(`I18N.setLang('${lang}')`);
      await u.run('submitClassify()');
      assert.equal(u.document.ids.get('#toast').textContent, D[lang]['err.store_unavailable'], lang);
      assert.equal(u.S.step, 3, lang);
      assert.equal(u.S.classify, null, lang);
      assert.equal(u.document.ids.get('#next').disabled, false, `${lang}: 다시 보낼 수 없다`);
    }
    u.run(`I18N.setLang('ko')`);
    u.routes['/api/classify'] = CLASSIFY_A;
    await u.run('submitClassify()');
    assert.equal(u.S.step, 4, '다시 보내면 결과로 간다');
  });

  test(`[${ui}] 검증3 W6 항원 목록이 바뀐 상담의 응급 답(200, source emergency)은 그대로 보여 주고 문진을 다시 받지 않는다`, async () => {
    const u = await bootUi(html);
    let qn = 0;
    u.routes['/api/questionnaire'] = () => { qn += 1; return { data: { questionnaire: clone(FOOD_Q), assessments: [], panel_key: `PK${qn}` } }; };
    await completePatientA(u);
    u.run(`RESULT_TAB = 'chat'`);
    const reply = '지금 바로 119 에 전화하세요. 에피네프린 자가주사기가 있으면 사용하세요.';
    u.routes['/api/chat'] = () => ({ data: { reply, source: 'emergency', disclaimer: 'x', suggestions: [], translation: { total: 0, untranslated: 0 }, has_api_key: false, session_id: null } });
    const before = u.S.chat.messages.length;
    await u.run("askChat('숨을 못 쉬어요')");
    assert.equal(qn, 1, '응급 답인데 문진을 다시 받았다');
    assert.equal(u.S.step, 4);
    assert.ok(u.S.classify);
    const msgs = u.S.chat.messages;
    assert.equal(msgs.length, before + 2);
    assert.equal(msgs[msgs.length - 1].role, 'assistant');
    assert.equal(msgs[msgs.length - 1].content, reply);
    assert.ok(u.document.ids.get('#tabBody').innerHTML.includes('119'), '응급 답을 그리지 않았다');
    assert.deepEqual(u.errors, []);
  });

  test(`[${ui}] 검증3 W1 언어를 바꿔 문진을 다시 받을 때 서버 panel_key 가 다르면 답을 버리고 새 문진으로 다시 답하게 한다`, async () => {
    const D = require('./i18n.js').DICT;
    for (const changed of [true, false]) {
      const u = await bootUi(html);
      u.routes['/api/questionnaire'] = (body) => ({ data: { questionnaire: Object.assign(clone(FOOD_Q), { answer_prefill: body.lang === 'en' ? { food_systemic: 'no' } : {} }),
        assessments: [], panel_key: body.lang === 'en' && changed ? 'PK-egg-only' : 'PK-peanut-egg' } });
      await completePatientA(u);                                   // ko 문진 · agn0 = 아나필락시스 · 판정까지
      assert.equal(u.S.qPanel, 'PK-peanut-egg');
      u.document.ids.get('#toast').textContent = '';
      u.run(`I18N.setLang('en')`);
      u.run('goto(3)');                                            // 단계 표시로 문진을 다시 연다 → 화면 언어로 다시 받는다
      await new Promise((r) => setTimeout(r, 10));
      const why = changed ? '키가 바뀜' : '키가 같음';
      assert.equal(u.calls.filter(c => c.path === '/api/questionnaire').pop().body.lang, 'en', why);
      assert.equal(u.S.step, 3, why);
      if (changed) {
        assert.equal(u.S.answers.food_symptoms__agn0, undefined, '다른 항원 목록의 답(agn0 = 땅콩 아나필락시스)이 남았다');
        assert.deepEqual(clone(u.S.answers), { food_systemic: 'no' });
        assert.equal(u.S.qPanel, 'PK-egg-only');
        assert.equal(u.S.classify, null, '옛 판정이 남았다');
        assert.equal(u.S.chat.messages.length, 0);
        assert.equal(u.document.ids.get('#toast').textContent, D.en['q.panel_changed']);
      } else {
        assert.deepEqual(clone(u.S.answers.food_symptoms__agn0), ['anaphylaxis'], '같은 패널인데 답을 버렸다');
        assert.equal(u.S.qPanel, 'PK-peanut-egg');
        assert.ok(u.S.classify, '같은 패널인데 판정을 버렸다');
        assert.equal(u.document.ids.get('#toast').textContent, '');
      }
      assert.equal(u.S.qLang, 'en', why);
      assert.deepEqual(u.errors, [], why);
    }
  });

  test(`[${ui}] 검증2-4 되풀이·끊김 표시가 있으면 일반 확인란만으로는 넘어가지 못하고, 다시 읽으면 확인을 지운다`, async () => {
    const u = await bootUi(html);
    const ocr = ocrOf('환자R', [{ allergen_name: 'Peanut', korean_name: '땅콩', value: 5, class_value: 3, interpretation: 'Positive' }]);
    ocr.metadata = { review: { doc_flags: ['repeated_rows', 'output_truncated'] } };
    u.routes['/api/ocr/demo'] = ocr;
    await u.run('loadDemo()');
    const I18N = require('./i18n.js');
    const out = u.view().innerHTML;
    for (const k of ['rv.ack_repeated', 'rv.ack_truncated']) assert.ok(out.includes(I18N.DICT.ko[k]), k);
    assert.ok(out.includes('data-ack="repeated_rows"') && out.includes('data-ack="output_truncated"'));
    u.run('S.ocrConfirmed = true');
    assert.equal(u.run('reviewGateOpen()'), false, '일반 확인란만으로 열렸다');
    u.run('S.ocrAck = { repeated_rows: true }');
    assert.equal(u.run('reviewGateOpen()'), false);
    u.run('S.ocrAck = { repeated_rows: true, output_truncated: true }');
    assert.equal(u.run('reviewGateOpen()'), true);
    await u.run('loadDemo()');                               // 결과지를 다시 읽었다
    u.run('S.ocrConfirmed = true');
    assert.equal(u.run('reviewGateOpen()'), false, '다시 읽었는데 이전 확인이 남았다');
  });

  test(`[${ui}] 새 검토 표시(행·문서)는 missing_rows 와 같은 문구 조회로 그려진다`, async () => {
    const u = await bootUi(html);
    const ocr = ocrOf('환자E', [{ allergen_name: 'Peanut', korean_name: '땅콩', value: 5, class_value: 3, interpretation: 'Positive', review_flags: ['interpretation_conflict'] },
      { allergen_name: 'Egg white', korean_name: '우유', value: 2, class_value: 2, interpretation: 'Positive', review_flags: ['name_conflict', 'bound_unparsed', 'size_value_mismatch'] }]);
    ocr.metadata = { review: { doc_flags: ['repeated_rows', 'output_truncated', 'missing_rows'], missing_row_numbers: [4] } };
    u.routes['/api/ocr/demo'] = ocr;
    await u.run('loadDemo()');
    const out = u.view().innerHTML;
    const I18N = require('./i18n.js');
    // 문구는 HTML 로 이스케이프돼 그려진다('<'·'>' 표기 문구)
    for (const code of [...NEW_FLAGS, 'missing_rows']) assert.ok(out.includes(u.run(`esc(${JSON.stringify(I18N.DICT.ko[`flag.${code}`])})`)), code);
    assert.equal(u.run('reviewGateOpen()'), false);   // 표시된 행이 있으면 다음으로 넘어가지 않는다
  });

  test(`[${ui}] WEB-06 OCR Class 문자열은 검토 표의 속성 값으로 이스케이프된다`, async () => {
    const u = await bootUi(html);
    const evil = '0" autofocus onfocus="alert(1)"><b class="x">Negative</b><input value="';
    u.routes['/api/ocr/demo'] = ocrOf('환자D', [{ allergen_name: 'Peanut', korean_name: '땅콩', value: 0.5, class_value: evil, interpretation: 'Positive' }]);
    await u.run('loadDemo()');
    const out = u.view().innerHTML;
    assert.ok(!out.includes('<b class="x">'), '표에 가짜 판정 요소가 생겼다');
    assert.ok(!out.includes('onfocus="alert'), '속성이 끊겼다');
    assert.ok(out.includes('value="0&quot; autofocus'), out.slice(out.indexOf('data-f="class_value"') - 10, out.indexOf('data-f="class_value"') + 120));
  });
}
