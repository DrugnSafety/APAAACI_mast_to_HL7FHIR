/* =========================================================================
   퀘스트 UI(/) 와 클래식 UI(/classic/) 가 함께 쓰는 코드 — 두 화면의 app.js 보다 먼저 싣는다.
   · 순수 로직: 알러젠 검색, 언어 전환 폴링 판단, 상담 창 자르기, 빈 행 판별, 카드뉴스 체크 메시지 검증
     (Node 에서는 module.exports 로 내보낸다 — web/*.test.js)
   · 화면 로직: 알러젠 자동완성, 결과 언어 맞추기, 이메일 받기, 결과 상담, 언어 전환, 카드뉴스 체크 저장
     화면 로직은 각 app.js 가 전역에 정의한 것을 부를 때 찾아 쓴다(선언만 여기 있고, 호출은 app.js 가 다 실린 뒤다):
       S, t, $, esc, view, API, toast, render, catLabel, initEngine, refreshReviewSummary, posCount, reviewGateOpen, RESULT_TAB, UI_NAME('quest'|'classic')
     화면마다 다른 부분은 선택 훅으로 받는다: onAllergenPicked()(자동완성으로 알러젠을 골랐을 때), onPatientReset()(새 환자를 시작할 때)
   ========================================================================= */
'use strict';

/* ---------------- 알러젠 자동완성 — 순수 검색 로직 ----------------
   GET /api/allergens 로 받은 레지스트리를 화면에서 거른다. 영문명·한글명·별칭·중국어명에서 찾고
   완전 일치 → 앞부분 일치 → 단어 앞부분 일치 → 중간 일치 순으로, 같은 순위면 대표 이름(영문·한글) 일치를 먼저 둔다.
   아래 두 표식 사이는 DOM·전역 상태를 쓰지 않는다(web/allergen.test.js). */
// <allergen-search>
const AllergenSearch = (function () {
  const norm = (s) => String(s ?? '').normalize('NFKC').toLowerCase().replace(/\s+/g, ' ').trim();
  const squash = (s) => s.replace(/ /g, '');
  // 한글 입력 중 끝에 남은 낱자(예: '자ㅈ')는 떼고 찾는다 — 조합이 끝나기 전에도 목록이 유지된다
  // (NFKC 가 낱자를 조합용 자모로 바꾸므로 정규화하기 전에 뗀다)
  function queryKey(q) { return norm(String(q ?? '').replace(/[ㄱ-ㅎㅏ-ㅣ\s]+$/, '')) || norm(q); }
  const RANK = { exact: 0, prefix: 1, word: 2, contains: 3 };
  function index(items) {
    return (items || []).map(item => ({
      item,
      fields: [['canonical_name', item.canonical_name], ['korean_name', item.korean_name],
        ...(item.aliases || []).map(a => ['alias', a]), ...(item.zh_names || []).map(z => ['zh_name', z])]
        .filter(([, text]) => text && String(text).trim())
        .map(([field, text]) => { const key = norm(text); return { field, text: String(text), key, flat: squash(key), words: key.split(/[\s,()\/.\-]+/) }; }),
    }));
  }
  function matchType(f, q, flatQ) {
    if (f.flat === flatQ) return 'exact';
    if (f.flat.startsWith(flatQ)) return 'prefix';
    if (f.words.some(w => w.startsWith(q))) return 'word';
    return f.flat.includes(flatQ) ? 'contains' : null;
  }
  function search(indexed, query, limit) {
    const q = queryKey(query); const flatQ = squash(q);
    if (!flatQ) return [];
    const hits = [];
    for (const { item, fields } of indexed || []) {
      let best = null;
      for (const f of fields) {
        const type = matchType(f, q, flatQ); if (!type) continue;
        const score = RANK[type] * 2 + (f.field === 'canonical_name' || f.field === 'korean_name' ? 0 : 1);
        if (!best || score < best.score || (score === best.score && f.flat.length < best.len)) best = { score, len: f.flat.length, field: f.field, text: f.text, type };
      }
      if (best) hits.push({ item, best });
    }
    hits.sort((a, b) => a.best.score - b.best.score || a.best.len - b.best.len
      || String(a.item.canonical_name).localeCompare(String(b.item.canonical_name)));
    return hits.slice(0, limit || 8).map(({ item, best }) => ({ item, match: { field: best.field, text: best.text, type: best.type } }));
  }
  return { norm, queryKey, index, search };
})();
// </allergen-search>

/* ---------------- 순수 보조 로직 — 언어 전환 폴링·빈 행 판별 ----------------
   아래 두 표식 사이는 DOM·전역 상태를 쓰지 않는다(web/app.pure.test.js). */
// <pure-helpers>
const LangSync = (function () {
  const DELAYS = [1500, 2500, 4000, 6000, 8000];   // 처음에는 자주, 이후 10초 간격으로 묻는다
  const MAX_ATTEMPTS = 30;                          // 모두 합쳐 약 4분 반 — 그 뒤에는 실패로 안내한다
  function delay(attempt) { return attempt >= 0 && attempt < DELAYS.length ? DELAYS[attempt] : 10000; }
  // GET /api/sessions/{id}/status 응답에서 한 언어의 처지:
  // ready(받아 올 수 있다) / wait(만드는 중) / failed(더 기다려도 오지 않는다 — failed·partial·skipped·missing 등 나머지 전부)
  function verdict(status, lang) {
    const s = status && status.langs && status.langs[lang] && status.langs[lang].status;
    if (s === 'ready') return 'ready';
    return (s === 'pending' || s === 'running') ? 'wait' : 'failed';
  }
  return { DELAYS, MAX_ATTEMPTS, delay, verdict };
})();
// /api/chat 은 messages 40개·각 4000자를 넘으면 422 로 거절한다(서버 기본값) — 최근 대화만, 길이를 맞춰 보낸다.
const CHAT_MAX_MESSAGES = 40, CHAT_MAX_CHARS = 4000;
function chatWindow(messages, maxN, maxChars) {
  let out = (messages || []).filter(m => m && (m.role === 'user' || m.role === 'assistant')).slice(-maxN);
  while (out.length && out[0].role !== 'user') out = out.slice(1);   // 잘린 창이 답변으로 시작하지 않게 한다
  return out.map(m => ({ role: m.role, content: String(m.content ?? '').slice(0, maxChars) }));
}
// 직접 입력으로 막 추가한 빈 행(이름·수치·Class 가 모두 비어 있음) — 양성 수에 세지 않고 도감에도 올리지 않는다
function rowBlank(r) {
  const empty = (v) => v == null || String(v).trim() === '';
  return !r || (empty(r.allergen_name) && empty(r.korean_name) && empty(r.value) && empty(r.mean_mm) && empty(r.class_value));
}
// 검토 탭 분류: 수치>0 이면 measured, 그 외(0/빈값)는 zero
function rowIsZero(r) {
  const v = parseFloat(r.value);
  return isNaN(v) || v === 0;
}
// 검토 탭에 적는 건수 — 채우지 않은 빈 행은 어느 탭에도 세지 않는다(표에는 입력할 수 있게 그대로 보인다)
function reviewCounts(rows) {
  const filled = (rows || []).filter(r => !rowBlank(r));
  const zero = filled.filter(rowIsZero).length;
  return { measured: filled.length - zero, zero };
}

/* 알러젠 종류(카테고리). 종류는 서버가 정한다(data/category_rules.json valid_categories — venom·latex·drug·control 포함).
   서버가 종류를 실어 보낸 항목은 'other' 까지 그대로 쓴다. 아직 서버를 거치지 않은 행(직접 입력해 종류가 비어 있는 행)만
   이름으로 대조·라텍스·약물을 가늠한다 — 판정 전에도 검사 대조를 양성 수에서 빼기 위해서다. */
const CATEGORIES = ['mite', 'animal', 'pollen_tree', 'pollen_grass', 'pollen_weed', 'mold', 'insect', 'venom', 'food', 'latex', 'drug', 'control', 'other'];
const CATEGORY_NAME_RULES = [
  // 검사 대조선(양성·음성 대조) — 알러젠이 아니다. 'Histamine'·'Control' 은 서버 알러젠 목록의 대조 항목 이름이다.
  ['control', /^(positive|negative)[\s-]+control\b|^control$|^histamine$|^histamine\s+(control|solution|hcl|dihydrochloride)\b|양성\s*대조|음성\s*대조|阳性对照|阴性对照/i],
  ['latex', /\blatex\b|hevea|라텍스|乳胶/i],
  ['drug', /penicill|amoxicill|ampicill|cefaclor|cephalospor|페니실린|아목시실린|암피실린|세파클러|세팔로스포린|青霉素|阿莫西林|氨苄西林|头孢/i],
];
function refineCategory(category, ...names) {
  if (CATEGORIES.includes(category)) return category;
  const list = names.map(n => String(n == null ? '' : n).trim()).filter(Boolean);
  for (const [cat, re] of CATEGORY_NAME_RULES) if (list.some(n => re.test(n))) return cat;
  return 'other';
}
// 검사 대조 행/항목인가 — 양성 흔적으로 세지 않고, 판정 대상으로 보이지 않게 한다
function isControl(x) { return !!x && refineCategory(x.category, x.allergen_name, x.korean_name) === 'control'; }
// 결과 요약(판정별 개수·양성 수)에서 검사 대조를 뺀다. 서버 요약은 대조 항목까지 센다.
function resultSummary(c) {
  const sum = (c && c.summary) || {}; const src = sum.counts || {};
  const counts = { clinically_relevant: Number(src.clinically_relevant) || 0, sensitized_only: Number(src.sensitized_only) || 0, indeterminate: Number(src.indeterminate) || 0 };
  const list = (c && c.assessments) || []; const controls = list.filter(isControl);
  controls.forEach(a => { if (counts[a.relevance] > 0) counts[a.relevance] -= 1; });
  const total = sum.total_positive != null ? Number(sum.total_positive) || 0 : list.length;
  return { counts, total: Math.max(0, total - controls.length), controls: controls.length, allergens: list.length - controls.length };
}
/* 다중 선택 문항에서 칩 하나를 눌렀을 때의 새 답. 단독 선택지('해당 없음' 등)는 다른 선택과 함께 고를 수 없다.
   서버가 선택지에 exclusive 표식을 주면 그것을 따르고, 표식이 없는 선택지는 값이 'none'·'no' 일 때 단독으로 본다. */
function isExclusiveOption(o) {
  if (!o) return false;
  return typeof o.exclusive === 'boolean' ? o.exclusive : (o.value === 'none' || o.value === 'no');
}
function toggleMulti(options, current, value) {
  const cur = Array.isArray(current) ? current : [];
  const solo = new Set((options || []).filter(isExclusiveOption).map(o => o.value));
  if (solo.has(value)) return cur.includes(value) ? [] : [value];
  const rest = cur.filter(x => !solo.has(x));
  return rest.includes(value) ? rest.filter(x => x !== value) : [...rest, value];
}
// 추천 질문을 눌러 바로 보여 주는 답의 번역 수: 그 질문에 실려 온 수(sg.translation)가 있으면 그것, 없으면 응답 전체의 수
function suggestionCounts(sg, whole) { return (sg && sg.translation) || whole || null; }
// 문진이 기대는 양성 목록(검사 종류 + 순서대로의 이름). 문항 id 의 항원 번호(…__agn0, …__agn1)는 이 순서를 따른다 —
// 검토 표에서 양성 행을 지우거나 이름을 바꾸면 받아 둔 문진과 답은 다른 항원을 가리킨다(2026-12-12 검토 WEB-02).
// SPT 생리식염수 대조 값도 넣는다 — 대조가 바뀌면 어느 행이 양성인지가 바뀐다.
function panelKey(ocr) {
  if (!ocr) return '';
  const tt = ocr.test_type, sal = salineMm(ocr);
  return JSON.stringify([tt, sal, (ocr.results || []).filter(r => !rowBlank(r) && isPositive(r, tt, sal))
    .map(r => [String(r.allergen_name || '').trim(), String(r.korean_name || '').trim()])]);
}
// 이름 두 칸 중 하나를 손으로 고쳤을 때: 짝 이름과 이름에서 끌어낸 종류는 더 이상 같은 항원을 가리킨다고 볼 수 없다 — 비운다.
// (Shrimp/새우 → Peanut 으로 고치면 '새우'가 남아 FHIR 에 'Peanut (새우)'가 적혔다 — WEB-05) 비운 짝 이름은 칸을 떠날 때 서버에 물어 다시 채운다.
const NAME_PAIR = { allergen_name: 'korean_name', korean_name: 'allergen_name' };
function clearPairedName(row, field) {
  const other = NAME_PAIR[field];
  if (!row || !other) return null;
  row[other] = ''; row.category = null; row.subcategory = null;
  return other;
}
// </pure-helpers>

/* ---------------- 검사 등급(Class) 읽기 — 서버 models/schemas.py normalize_class_token·determine_interpretation 과 같은 규칙 ----------------
   표에서 Class 를 고치면 브라우저가 판정(interpretation)을 다시 적고, 서버는 그 판정을 그대로 믿는다. 예전에는 parseInt 로만 읽어
   '++'·'Ⅲ'·'P'·'3급' 같은 양성 등급이 '음성'으로 적혔다(WEB-03). 읽을 수 없는 등급은 음성으로 단정하지 않고 'Unknown'(확인 필요)으로 둔다.
   아래 두 표식 사이는 DOM·전역 상태를 쓰지 않는다(web/astra63.test.js). */
// <class-grade>
const CLASS_NEG_WORDS = ['阴性', '陰性', '음성', 'negative', 'neg', '-'];
const CLASS_ROMAN = { 0: 0, 'Ⅰ': 1, 'Ⅱ': 2, 'Ⅲ': 3, 'Ⅳ': 4, 'Ⅴ': 5, 'Ⅵ': 6, I: 1, II: 2, III: 3, IV: 4, V: 5, VI: 6 };
const CLASS_POS_TOKENS = ['P', 'POSITIVE', '양성', '阳性', '陽性'];
const CLASS_NEG_TOKENS = ['N', 'NEGATIVE', '음성', '阴性', '陰性'];
// 등급 표기 → 0-6 정수, 못 읽으면 null. 숫자 · 'Class 3' · '3급' · '3级' · '+++'(+ 개수) · 'Ⅲ' · '阴性'(0)
function classGrade(value) {
  if (value == null) return null;
  const token = String(value).trim();
  if (!token) return null;
  if (CLASS_NEG_WORDS.includes(token.toLowerCase())) return 0;
  const plus = token.replace(/ /g, '');
  if (/^\++$/.test(plus)) return Math.min(plus.length, 6);
  const up = token.toUpperCase();
  if (Object.prototype.hasOwnProperty.call(CLASS_ROMAN, up)) return CLASS_ROMAN[up];
  // 전각 숫자('３级')도 숫자로 읽는다 — 서버(파이썬 \d)가 그렇게 읽는다
  const digits = token.replace(/[０-９]/g, (d) => String.fromCharCode(d.charCodeAt(0) - 0xFEE0));
  // 음수 표기('-1'·'−1'·'－1'·'Class -1')는 등급이 아니다 — 부호를 떼고 1급으로 읽으면 음성 칸의 표시가 양성이 된다.
  // 서버 normalize_class_token 과 같은 식(re.search). 숫자 뒤 이음표('1-2'·'0 - 1')와 붙여 쓴 'Class-3' 은 범위·구분자라 등급을 둔다.
  // 홀로 쓴 '-' 는 위에서 0. 못 읽으니 판정은 Unknown(확인 필요)
  if (/(?:^|[^\d\s]\s+)[-−–‐－﹣]\s*\d/.test(digits)) return null;
  const m = /(\d+(?:\.\d+)?)/.exec(digits);
  if (!m) return null;
  const n = Math.trunc(parseFloat(m[1]));
  return n >= 0 && n <= 6 ? n : null;
}
// 등급 한 칸으로 본 판정: 'Positive' | 'Negative' | 'Unknown'(적혀 있지만 읽을 수 없다) | null(비어 있다)
function classInterp(value) {
  if (value == null || String(value).trim() === '') return null;
  const c = classGrade(value);
  if (c != null) return c >= 1 ? 'Positive' : 'Negative';
  const token = String(value).trim().toUpperCase();
  if (CLASS_POS_TOKENS.includes(token)) return 'Positive';
  if (CLASS_NEG_TOKENS.includes(token)) return 'Negative';
  return 'Unknown';
}
/* 행 판정 — 서버 services/relevance_service.py 의 _is_positive · result_status 를 그대로 옮긴다.
   양성 목록이 서버와 같아야 문진 문항 번호(…__agn0)가 같은 항원을 가리키고, 검토 화면의 '음성/확인 필요'가 리포트·FHIR 과 같다.
   예전에는 브라우저가 따로 만든 규칙(표 값 → 보정)으로 정해, 규칙이 바뀔 때마다 한쪽만 고쳐졌다(라운드 2·3 검토).
   · SPT 생리식염수(음성 대조) 보정: 대조 값이 적혀 있으면(0mm 도 적힌 대조다) 팽진이 대조보다 3mm 이상 크고 '음성'으로 적히지 않았을 때만 양성.
   · 다른 척도 단위(IU/L·ng/mL 등)의 sIgE: 결과지가 찍은 class 의 극성만 본다. 수치·적힌 판정으로는 정하지 않는다.
   · class 와 구간 표기('<0.35'·'>100')가 반대면 어느 칸을 잘못 읽었는지 모른다 — 적힌 '양성'도 믿지 않고 판정하지 않는다.
   서버 판정 → 화면: positive 'Positive' · negative 'Negative' · equivocal 'Equivocal'(확인 필요 — 강조, 다음 단계는 막지 않는다) ·
   unknown 'Unknown'(판정할 수 없다 — 고치거나 양성/음성을 골라야 다음 단계로 간다). 브라우저만의 두 가지:
   · 다른 척도 단위의 unknown 은 'Equivocal' — 서버가 토글을 따르지 않아(class 만 본다) 막으면 넘어갈 길이 class·단위 고치기뿐이다.
   · kU/L 행에서 class 와 수치(0.35 경계)가 반대이고 양성/음성이 적혀 있지 않으면 'Unknown' — 서버의 읽기 검사(class_value_mismatch)는
     사용자가 값을 고치면 사라진다. 서버보다 엄격할 뿐, 양성 목록(isPositive)은 서버 그대로다. */
const SALINE_RE = /negative[\s\-_]*control|neg\.?\s*control|\bsaline\b|생리\s*식염수|식염수|음성\s*대조|阴性对照|陰性對照|生理盐水|生理鹽水/i;   // data/category_rules.json control_patterns(negative)
// 검사 대조 행의 이름 규칙 — 서버 category_resolver.control_kind(data/category_rules.json control_patterns: 음성·양성·종류 모름) 그대로
const CONTROL_NAME_RES = [SALINE_RE,
  /positive[\s\-_]*control|pos\.?\s*control|\bhistamine?\b|히스타민|양성\s*대조|阳性对照|陽性對照|组胺|組胺/i,
  /^\s*(control(\s*line)?|contro1|대조|대조군|대조선|对照|對照|质控|質控)\s*$/i];
// 검사 대조 행인가: 이름 규칙에 맞거나 category 가 control 이다. 서버는 대조를 판정하지 않고 값만 보여 준다(_controls)
function testControl(r) {
  return !!r && (isControl(r) || CONTROL_NAME_RES.some(rx => rx.test(r.allergen_name || '') || rx.test(r.korean_name || '')));
}
const WHEAL_RE = /^\s*(\d+(?:\.\d+)?)\s*(?:[x×X*✕]\s*(\d+(?:\.\d+)?))?\s*(?:mm)?\s*$/;   // models/schemas.py _WHEAL
const KUL_UNITS = ['ku/l', 'kua/l', 'kiu/l', 'iu/ml'];
const SIGE_CUTOFF = 0.35;   // models/schemas.py SIGE_POSITIVE_CUTOFF
// SPT 크기 칸의 '반응 없음' 표기 — 빈칸과 같다(relevance_service _SPT_NO_REACTION)
const SPT_NO_REACTION = ['', '-', '–', '—', '0', 'neg', 'negative', '음성', 'nd', 'none', '없음'];
// 결과지가 class 칸에 숫자 대신 찍는 정성 판정(relevance_service _CLASS_POSITIVE_WORDS / _CLASS_NEGATIVE_WORDS)
const POLARITY_POS_WORDS = ['p', 'pos', 'positive', '양성', '阳性', '陽性'];
const POLARITY_NEG_WORDS = ['n', 'neg', 'negative', '음성', '阴性', '陰性'];
// class 의 극성 'positive' | 'negative' | null(등급 표기가 아니다) — 서버 RelevanceService.class_polarity.
// 숫자 등급은 classGrade(normalize_class_token), 그 밖은 빈칸을 모두 지운 소문자 단어로 읽는다. 단위와 무관하다.
function classPolarity(value) {
  const c = classGrade(value);
  if (c != null) return c >= 1 ? 'positive' : 'negative';
  const w = String(value ?? '').replace(/\s+/g, '').toLowerCase();
  if (POLARITY_POS_WORDS.includes(w)) return 'positive';
  if (POLARITY_NEG_WORDS.includes(w)) return 'negative';
  return null;
}
const mmNum = (v) => (v == null || String(v).trim() === '' || isNaN(Number(v))) ? null : Number(v);
// 전각 숫자('０.３５')는 숫자로 읽는다 — 서버(파이썬 \d·float)가 그렇게 읽는다
const asciiDigits = (s) => String(s).replace(/[０-９]/g, (d) => String.fromCharCode(d.charCodeAt(0) - 0xFEE0));
// '<0.35' → ['<', 0.35], '≥100' → ['>=', 100]. 비교 연산자 표기가 아니면 null (models/schemas.py parse_bound · _BOUND)
const BOUND_OPS = { '<': '<', '>': '>', '<=': '<=', '>=': '>=', '≤': '<=', '≥': '>=', '＜': '<', '＞': '>', '≦': '<=', '≧': '>=' };
const BOUND_RE = new RegExp(String.raw`^\s*(<=|>=|[<>≤≥＜＞≦≧])\s*(\d*[.,]\d+|\d+)(?![eE][-+]?\d)\s*` +
  // 단위 분자를 괄호로 감싼 표기('[IU]/mL'·'k[IU]/L')도 받는다 — 서버 _BOUND_UNIT 의 k?\[?I?UA?\]?(검증4 R4-2).
  // 단위는 서버 _BOUND 처럼 세 번째 묶음으로 잡는다 — boundUnit 이 쓴다(검증7 R6-1)
  String.raw`((?:[\[(]?\s*(?:k?\[?I?UA?\]?|[mnμµu]g|P?AU)\s*/\s*(?:m?l|dl|㎖|ℓ)\s*[\])]?|mm|%))?\s*$`, 'i');
function parseBound(text) {
  if (text == null) return null;
  const m = BOUND_RE.exec(asciiDigits(text));
  if (!m || !BOUND_OPS[m[1]]) return null;
  const x = parseFloat(m[2].replace(',', '.'));
  return isNaN(x) ? null : [BOUND_OPS[m[1]], x];
}
// 구간 전체가 0.35 경계의 어느 쪽인가: 'positive' | 'negative' | 'indeterminate'(걸친다) | null(구간 표기 아님) — bound_status
function boundStatus(text) {
  const b = parseBound(text); if (!b) return null;
  const [op, x] = b;
  if (op === '>' || op === '>=') return x >= SIGE_CUTOFF ? 'positive' : 'indeterminate';
  if (op === '<') return x <= SIGE_CUTOFF ? 'negative' : 'indeterminate';
  return x < SIGE_CUTOFF ? 'negative' : 'indeterminate';      // '<=' — 경계값 자체는 양성(class 1)이다
}
// class 극성과 구간 표기가 서로 반대인가(class 3 + '<0.35') — RelevanceService.class_bound_conflict
function classBoundConflict(r) {
  const pol = classPolarity(r.class_value), b = boundStatus(r.value_text);
  return pol != null && (b === 'positive' || b === 'negative') && pol !== b;
}
// SPT 크기 칸 '5x3'·'5×3 mm'·'6' → 평균 지름(mm), 못 읽으면 null (parse_wheal_mean)
function whealMean(sizeText) {
  if (sizeText == null) return null;
  const m = WHEAL_RE.exec(String(sizeText).replace(/,/g, '.'));
  if (!m) return null;
  return m[2] != null ? (parseFloat(m[1]) + parseFloat(m[2])) / 2 : parseFloat(m[1]);
}
// 행의 SPT 팽진(mm)과 '크기를 읽지 못함' — [평균, 읽지 못함] (spt_wheal_mm: mean_mm → 크기 칸 평균 → value)
// 빈칸·'-'·'0'·'음성' 은 반응 없음 [null, false]. 글자는 있는데 크기로 읽히지 않으면('5/3'·'?5') [null, true]
// 숫자(mean_mm·value)가 없고 크기 칸이 빈칸·반응 없음인데 class 칸에 양성 등급('3+')이 찍혔으면 [null, true] — 반응 없음이 아니라
// 찍혔지만 크기를 못 읽은 것이다(서버 검증5: class 3+ 인 진드기가 음성이 됐다). 크기 칸 평균보다 먼저 본다('0' + '3+' 도 못 읽음)
function sptWheal(r) {
  const a = mmNum(r.mean_mm); if (a != null) return [a, false];
  const size = String(r.size_text ?? '').trim();
  const noMark = SPT_NO_REACTION.includes(size.toLowerCase().replace(/ /g, ''));
  if (noMark && mmNum(r.value) == null && classPolarity(r.class_value) === 'positive') return [null, true];
  const b = size ? whealMean(size) : null; if (b != null) return [b, false];
  const v = mmNum(r.value); if (v != null) return [v, false];
  return [null, !noMark];
}
function sptWhealMm(r) { return sptWheal(r)[0]; }
// 결과지의 생리식염수 대조 팽진(mm). SPT 가 아니거나 없으면 null (negative_control_mm)
function salineMm(ocr) {
  if (!ocr || ocr.test_type !== 'SPT') return null;
  for (const r of ocr.results || []) {
    if (!r || !(SALINE_RE.test(r.allergen_name || '') || SALINE_RE.test(r.korean_name || ''))) continue;
    // 팽진과 같은 함수로 읽는다(서버 spt_wheal_mm) — 예전에는 value 를 크기 칸보다 먼저 읽어 '4×4'·value 0 인 대조가 0mm 가 됐다
    const mm = sptWhealMm(r); if (mm != null) return mm;
  }
  return mmNum(ocr.patient && ocr.patient.negative_control_mean_mm);
}
function offScaleUnit(unit) { const u = String(unit || '').replace(/\s+/g, '').toLowerCase(); return !!u && !KUL_UNITS.includes(u); }
// 구간 표기에 함께 찍힌 농도 단위 — '>100 (IU/L)' → 'IU/L', '<0.35 [IU]/mL' → 'IU/mL'. '/' 가 없으면(mm·%) null (models/schemas.py bound_unit)
function boundUnit(text) {
  if (text == null) return null;
  const m = BOUND_RE.exec(asciiDigits(text));
  if (!m || !m[3] || !m[3].includes('/')) return null;
  return m[3].replace(/[\[\]()\s]/g, '');
}
// 판정에 쓰는 단위 = 서버가 받는 단위. 단위 칸이 비었으면 수치 칸에 찍힌 단위를 쓴다 — 서버 AllergenResult 가 빈 단위 칸을 그렇게 채운다.
// 빈칸을 kU/L 로 보면 '>100 IU/L'(= 0.1 kU/L 초과)이 화면에서만 양성이 된다(검증7 R6-1). 채운 단위 칸은 그대로 쓴다 — 사용자가 고친 단위다
function effectiveUnit(r) { return String(r.unit ?? '').trim() ? r.unit : (boundUnit(r.value_text) || r.unit); }
// 적힌 판정(서버 InterpretationType) — 토글·서버 OCR 이 적은 값
function writtenInterp(s) {
  if (s === 'Positive' || s === '양성') return 'Positive';
  if (s === 'Negative' || s === '음성') return 'Negative';
  return (s === 'Equivocal' || s === 'Unknown') ? s : null;
}
// 서버 RelevanceService._is_positive 그대로
function serverPositive(r, testType, saline) {
  const interp = writtenInterp(r.interpretation), spt = testType === 'SPT';
  if (spt && saline != null) {
    const mm = sptWhealMm(r);
    if (mm != null) return mm - saline >= 3 && interp !== 'Negative';
  }
  if (!spt && offScaleUnit(effectiveUnit(r))) return classPolarity(r.class_value) === 'positive';
  if (!spt && classBoundConflict(r)) return false;
  if (interp === 'Positive') return true;
  if (interp === 'Negative') return false;
  if (spt) return (sptWhealMm(r) || 0) >= 3;
  const pol = classPolarity(r.class_value);
  if (pol != null) return pol === 'positive';
  const value = mmNum(r.value) ?? mmNum(r.mean_mm);
  if (value == null) { const b = boundStatus(r.value_text); if (b != null) return b === 'positive'; }
  return (value || 0) >= SIGE_CUTOFF;
}
// 서버 RelevanceService.result_status 그대로: 'positive' | 'negative' | 'equivocal' | 'unknown'
function serverStatus(r, testType, saline) {
  if (serverPositive(r, testType, saline)) return 'positive';
  const spt = testType === 'SPT', interp = writtenInterp(r.interpretation);
  if (!spt && offScaleUnit(effectiveUnit(r))) return classPolarity(r.class_value) === 'negative' ? 'negative' : 'unknown';
  if (!spt && classBoundConflict(r)) return 'unknown';
  if (interp === 'Equivocal') return 'equivocal';
  if (spt) {
    const [mm, unreadable] = sptWheal(r);
    if (unreadable) return 'unknown';
    if (mm != null && saline != null && (mm >= 3 || mm - saline >= 3 || interp === 'Positive')) return 'equivocal';
    return (mm == null || mm < 2) ? 'negative' : 'equivocal';
  }
  const v = mmNum(r.value);
  if (v != null && v >= SIGE_CUTOFF) return 'equivocal';
  if (interp === 'Negative') return 'negative';
  const bound = boundStatus(r.value_text);
  if (bound === 'negative') return 'negative';
  if (bound === 'positive') return 'equivocal';
  const pol = classPolarity(r.class_value);
  if (bound === 'indeterminate' && pol == null) return 'equivocal';
  if (pol != null) return pol;
  if (v != null) return v < SIGE_CUTOFF ? 'negative' : 'positive';
  return 'unknown';
}
// 브라우저만 더 엄격한 경우(kU/L 행, 양성/음성이 적혀 있지 않다):
//  · class 와 수치가 반대(class 3 + 0.1, class 0 + 5)
//  · class 칸에 글자가 있는데 등급으로 읽을 수 없다('±'·'abc') — 서버는 수치만 보고 음성으로 정한다(검증4 R4-5).
//    서버가 수치만으로 양성으로 세는 행(0.35 이상)은 막지 않는다 — 양성 목록에 이미 들어 있다.
function classValueConflict(r, testType) {
  if (testType === 'SPT' || offScaleUnit(effectiveUnit(r))) return false;
  const w = writtenInterp(r.interpretation);
  if (w === 'Positive' || w === 'Negative') return false;      // 토글·OCR 이 정한 판정은 따른다
  const pol = classPolarity(r.class_value), v = mmNum(r.value);
  if (pol == null && String(r.class_value ?? '').trim() !== '') return !serverPositive(r, testType, null);
  return pol != null && v != null && pol !== (v >= SIGE_CUTOFF ? 'positive' : 'negative');
}
// 행의 판정(화면): 서버 판정을 옮기고, 위 두 가지만 브라우저 규칙을 쓴다
function rowInterp(r, testType, saline) {
  r = r || {};
  if (classValueConflict(r, testType)) return 'Unknown';
  const st = serverStatus(r, testType, saline);
  if (st === 'positive') return 'Positive';
  if (st === 'negative') return 'Negative';
  if (st === 'equivocal') return 'Equivocal';
  return (testType !== 'SPT' && offScaleUnit(effectiveUnit(r))) ? 'Equivocal' : 'Unknown';
}
// 표 값으로 다시 정한 판정(사용자가 값·Class 를 고쳤을 때, 또는 OCR 이 판정을 적지 않았을 때 행에 적는다) — 옛 판정 글자를 빼고 정한다.
// 적은 값을 서버가 읽어도 판정이 그대로다: Positive·Negative 는 같은 결론, Equivocal·Unknown 은 서버가 수치로 다시 본다.
function deriveInterp(r, testType, saline) { return rowInterp(Object.assign({}, r, { interpretation: null }), testType, saline); }
// 양성 목록(문진 문항·panelKey)은 서버 _is_positive 그대로다 — 화면이 더 엄격하게 막는 행도 서버가 양성이면 양성으로 센다
function isPositive(r, testType, saline) { return serverPositive(r || {}, testType, saline); }
// SPT 크기 칸에 글자는 있는데 크기로 읽히지 않는다('0/5'·'?5') — 서버는 적힌 음성으로 정하지 않는다(unknown).
// 이 행은 양성/음성 버튼으로 정하지 않는다: 음성은 서버가 따르지 않고 양성만 통과하던 한쪽 길을 막는다(검증4 R4-4). 크기를 숫자로 적어야 한다.
function sizeUnreadable(r, testType) { return testType === 'SPT' && !!r && sptWheal(r)[1]; }
// 판정을 정할 수 없는 행 — 다음 단계로 넘어가기 전에 고치거나 양성/음성을 직접 골라야 한다.
// 검사 대조 행은 판정 대상이 아니다(서버가 값만 보여 준다) — 수치가 없어도 막지 않는다(검증4 R4-6). 검증 표시(review_flags)는 rowFlagged 가 따로 막는다.
function rowUnresolved(r, testType, saline) { return !rowBlank(r) && !testControl(r) && rowInterp(r, testType, saline) === 'Unknown'; }
// 다음 단계를 막는 행: 서버 검증 표시가 있거나 판정을 정할 수 없다
function rowFlagged(r, testType, saline) { return ((r && r.review_flags) || []).length > 0 || rowUnresolved(r, testType, saline); }
// 검토 화면에서 '확인 필요'로 강조하는 행: 위 + 서버가 양성으로 세지 않는 경계 행(Equivocal — 막지는 않는다)
function rowNeedsCheck(r, testType, saline) { return rowFlagged(r, testType, saline) || (!rowBlank(r) && !testControl(r) && rowInterp(r, testType, saline) === 'Equivocal'); }
// 양성/음성 토글을 눌렀을 때 행에 적을 판정. '확인 필요'(Equivocal)는 양성으로 바꿀 수 없으므로(서버가 따르지 않는다) 음성으로 확정한다
function toggledInterp(r, testType, saline) { const st = rowInterp(r, testType, saline); return (st === 'Positive' || st === 'Equivocal') ? 'Negative' : 'Positive'; }
// </class-grade>

/* ---------------- 문진 후속 문항 — 숨은 문항의 답 지우기 ----------------
   reveal_if: {question, equals} | {question, any:[…]} | {question, includes_any:[…]} / reveal_if_any: [조건…](하나만 맞아도 보인다)
   상위 답을 바꿔 후속 문항이 숨으면 그 답도 뺀다. 뺀 답이 또 다른 문항을 가리면 그것도 뺀다(더 뺄 것이 없을 때까지).
   화면(보이기·진행·게임)은 shownAnswers(숨은 답을 모두 뺀 사본)로 정한다. 보내는 답(S.answers)은 dropHiddenAnswers 로 지운다 —
   숨은 답은 지우되, 서버가 버리면서 '미해결 위험'으로 남기는 심한 반응 근거만 남긴다(검증5).
   예전 문제(WEB-04: '전신 반응 없음'으로 고쳐도 숨은 '달걀'이 중증으로 확정)는 서버가 숨은 답을 버려 막는다.
   아래 두 표식 사이는 DOM·전역 상태를 쓰지 않는다. */
// <answer-reveal>
function revealCond(q) { return q.reveal_if_any ? { any_of: q.reveal_if_any } : (q.reveal_if || null); }
function condMetIn(cond, answers) {
  if (!cond) return true;
  if (cond.any_of) return cond.any_of.some(c => condMetIn(c, answers));
  const a = (answers || {})[cond.question];
  if (cond.equals !== undefined) return a === cond.equals;
  if (cond.any) return cond.any.includes(a);
  if (cond.includes_any) return Array.isArray(a) && a.some(x => cond.includes_any.includes(x));
  return true;
}
// answers 를 고쳐 쓰고, 지운 문항 id 목록을 돌려준다
function pruneHiddenAnswers(questionnaire, answers) {
  const qs = [];
  ((questionnaire && questionnaire.sections) || []).forEach(sec => (sec.questions || []).forEach(q => qs.push(q)));
  const removed = [];
  for (let changed = true; changed;) {
    changed = false;
    qs.forEach(q => {
      const c = revealCond(q);
      if (c && Object.prototype.hasOwnProperty.call(answers, q.id) && !condMetIn(c, answers)) { delete answers[q.id]; removed.push(q.id); changed = true; }
    });
  }
  return removed;
}
// 보이는 문항의 답만 남긴 사본 — 문항 보이기·진행·요약·게임에 쓴다(숨은 답이 그 아래 문항을 열지 않게, 연쇄).
function shownAnswers(questionnaire, answers) { const a = Object.assign({}, answers); pruneHiddenAnswers(questionnaire, a); return a; }
// 숨은 답 하나가 서버 services/questionnaire_service.py _risks_from_dropped 에서 '미해결 위험' 기록이 되는가 — 그 조건을 그대로 옮겼다
// (음식 항원의 전신·심한 반응·아나필락시스. 서버 표: web/astra63.test.js SEVERE_TRUE). 음식인지는 문진 allergen_index 의 category(서버 _cat)로 본다.
const RISK_KEY_RE = /^agn(0|[1-9]\d{0,3})$/;          // 서버 _RISK_KEY — 'agn00' 은 agn0 이 아니다
function severeEvidence(qid, v, questionnaire) {
  const idx = (questionnaire && questionnaire.allergen_index) || {};
  const food = (k) => RISK_KEY_RE.test(String(k)) && Object.prototype.hasOwnProperty.call(idx, k) && (idx[k] || {}).category === 'food';
  const multi = (x) => (x == null ? [] : Array.isArray(x) ? x : [x]);
  const id = String(qid || '');
  if (id === 'food_systemic_foods') return multi(v).some(k => food(k));
  if (id.startsWith('food_systemic_sev__')) return food(id.slice('food_systemic_sev__'.length));   // 값과 상관없이 '전신 반응'으로 남긴다
  if (id.startsWith('severity__') && (v === 'severe' || v === 'anaphylaxis')) return food(id.slice('severity__'.length));
  if (id.startsWith('food_symptoms__') || id.startsWith('shellfish_react__')) {
    return food(id.slice(id.indexOf('__') + 2)) && multi(v).some(s => ['anaphylaxis', 'skin', 'gi', 'breathing', 'systemic'].includes(s));
  }
  return id.startsWith('crossreact_sev__') && (v === 'systemic' || v === 'anaphylaxis');   // 음식이 없어도 기록한다(교차반응 원인 항원에)
}
// 답을 고칠 때·보낼 때 숨은 문항의 답을 answers 에서 지운다(지운 문항 id 목록을 돌려준다). 서버가 버리는 숨은 답과 같은 집합이다.
// 남기는 것은 둘뿐이다 — ① 서버가 버리면서 미해결 위험으로 남기는 답(severeEvidence) ② 남긴 교차반응 증상 범위(crossreact_sev__K)를
// 음식에 잇는 교차반응 음식 선택(crossreact__K, 음식을 고른 경우만 — 서버 _picked 가 이 답에서 음식을 읽는다. 없으면 사과에 가열 안심 문장이 붙었다).
// 그 밖의 숨은 답을 남기면 문항이 다시 열릴 때 되살아나 새 답을 덮었다(검증5 R5-3: 숨은 '해당 없음'이 마무리 문항의 사과를 지움,
// R5-4: 숨은 '입·목만'이 새로 고른 복숭아의 증상 범위로 감). 남긴 답이 다시 보이면 고른 채로 보여 환자가 고칠 수 있다.
// marks(선택): 남긴 숨은 답의 문항 id 에 true 를 적는다 — 다시 열려도 환자가 그 문항을 고치기 전에는 '답한 음식'으로 세지 않는다(검증6 R5-3).
function dropHiddenAnswers(questionnaire, answers, marks) {
  const hidden = pruneHiddenAnswers(questionnaire, Object.assign({}, answers));
  const keep = new Set(hidden.filter(id => severeEvidence(id, answers[id], questionnaire)));
  const qById = {};
  ((questionnaire && questionnaire.sections) || []).forEach(sec => (sec.questions || []).forEach(q => { qById[q.id] = q; }));
  hidden.filter(id => keep.has(id) && id.startsWith('crossreact_sev__')).forEach(id => {
    const pick = 'crossreact__' + id.slice('crossreact_sev__'.length);
    const foods = ((qById[pick] || {}).options || []).filter(o => !isExclusiveOption(o)).map(o => o.value);
    if (hidden.includes(pick) && Array.isArray(answers[pick]) && answers[pick].some(x => foods.includes(x))) keep.add(pick);
  });
  const removed = hidden.filter(id => !keep.has(id));
  removed.forEach(id => { delete answers[id]; });
  if (marks) keep.forEach(id => { marks[id] = true; });
  return removed;
}
// </answer-reveal>

/* ---------------- 카드뉴스 '내 실천 체크' — 메시지 검증(순수) ----------------
   카드뉴스는 sandbox="allow-scripts" iframe(불투명 출처) 안에서 돌아 localStorage 를 쓸 수 없다. 그래서 체크 상태를
   앱이 대신 들고 있는다: 카드뉴스가 postMessage 로 '체크 목록이 있는 카드'(hello)와 '체크 변경'(set)을 알리고,
   앱은 저장해 둔 상태(state)를 돌려준다. 받은 메시지는 아래 틀에 맞을 때만 쓴다 — 크기에 한도가 있고, 값은 불리언뿐이며,
   카드뉴스가 알려 준 항목(id)만 받는다. 내용은 저장만 하고 HTML 로 넣거나 실행하지 않는다.
     카드뉴스 → 앱  { source:'allergy-cardnews', v:1, type:'hello', cards:{ '<카드 번호>': <항목 수> } }
                    { source:'allergy-cardnews', v:1, type:'set', id:'<카드 번호>:<항목 번호>', on:true|false }
     앱 → 카드뉴스  { source:'allergy-app', v:1, type:'state', checks:{ '<카드 번호>:<항목 번호>': true|false } } */
// <deck-bridge>
const DeckBridge = (function () {
  const FRAME = 'allergy-cardnews', APP = 'allergy-app', V = 1;
  const MAX_CARDS = 60, MAX_ITEMS = 40;
  const CARD_RE = /^[1-9]\d{0,2}$/, ID_RE = /^([1-9]\d{0,2}):(0|[1-9]\d?)$/;
  const plain = (o) => !!o && typeof o === 'object' && !Array.isArray(o);
  const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  // 카드뉴스가 보낸 메시지를 읽는다. 틀에 맞지 않으면 null.
  function parse(data) {
    if (!plain(data) || data.source !== FRAME || data.v !== V) return null;
    if (data.type === 'hello') {
      if (!plain(data.cards)) return null;
      const keys = Object.keys(data.cards);
      if (!keys.length || keys.length > MAX_CARDS) return null;
      const cards = {};
      for (const k of keys) {
        const n = data.cards[k];
        if (!CARD_RE.test(k) || !Number.isInteger(n) || n < 1 || n > MAX_ITEMS) return null;
        cards[k] = n;
      }
      return { type: 'hello', cards };
    }
    if (data.type === 'set') {
      if (typeof data.id !== 'string' || !ID_RE.test(data.id) || typeof data.on !== 'boolean') return null;
      return { type: 'set', id: data.id, on: data.on };
    }
    return null;
  }
  const shapeOf = (cards) => Object.keys(cards).sort((a, b) => a - b).map(k => `${k}:${cards[k]}`).join(',');
  function known(store, id) {
    const m = ID_RE.exec(String(id)); if (!m || !store || !store.cards) return false;
    return own(store.cards, m[1]) && Number(m[2]) < store.cards[m[1]];
  }
  // hello 를 받았을 때의 저장분. 카드 구성이 같으면(언어만 바뀐 같은 판정) 체크를 이어 쓰고, 달라졌으면 새로 시작한다.
  function hello(store, cards) {
    const shape = shapeOf(cards);
    return store && store.shape === shape ? store : { shape, cards, checks: {} };
  }
  // 체크 변경을 저장한다. 알려 준 적 없는 항목이면 버린다(false).
  function set(store, id, on) {
    if (!known(store, id) || typeof on !== 'boolean') return false;
    if (on) store.checks[id] = true; else delete store.checks[id];
    return true;
  }
  // 앱이 돌려주는 상태 — 알려 준 항목 전부를 불리언으로 싣는다
  function stateMessage(store) {
    const checks = {};
    Object.keys((store && store.cards) || {}).forEach(k => { for (let i = 0; i < store.cards[k]; i++) checks[`${k}:${i}`] = store.checks[`${k}:${i}`] === true; });
    return { source: APP, v: V, type: 'state', checks };
  }
  return { FRAME, APP, V, MAX_CARDS, MAX_ITEMS, parse, known, hello, set, stateMessage };
})();
// </deck-bridge>

const MAIL_KINDS = ['report', 'cardnews', 'fhir'];
function newMail() { return { email: '', include: { report: true, cardnews: true, fhir: true }, state: 'idle', code: '', detail: '', sent: null }; }
// 새 탐험(새 결과지·데모·직접 입력·다시 시작) = 새 세션. 이전 세션 id 와 메일 입력, 카드뉴스 체크를 버린다.
function resetSession() { S.sessionId = null; S.mail = newMail(); S.outputs = {}; S.langSync = null; SYNC_SEQ++; clearTimeout(SYNC_TIMER); DECK_CHECKS.clear(); }

/* ---------------- 환자 진행 상태 — 새 환자 비우기 · 지금 입력과 맞지 않는 문진·판정 버리기 ----------------
   예전에는 새 결과지를 올려도 세션만 비우고 이전 환자의 문진·답·판정·상담·열린 단계가 남아, 단계 표시로 결과를 누르면
   환자 B 의 이름 아래 환자 A 의 판정이 보이고 그대로 내려받혔다(WEB-01). 검토 표를 고친 뒤 단계 표시로 문진을 다시 열면
   옛 문진의 답(…__agn0)이 다른 항원에 붙었다(WEB-02). 이제는
   · 새 환자는 resetPatient 하나로 비운다(업로드·데모·직접 입력·다시 시작 모두).
   · 문진은 그것을 받을 때의 양성 목록(panelKey)을, 판정은 그것을 받을 때의 입력(inputKey)을 기억한다. 화면을 그리거나 단계를
     옮길 때(syncProgress) 지금 입력과 다르면 버리고, 갈 수 있는 단계를 줄인다 — 검토를 마치지 않았으면(posCount·reviewGateOpen)
     검토 다음 단계로, 문진이 없으면 문진으로, 판정이 없으면 결과로 가지 못한다. */
let PATIENT_SEQ = 0;   // 새 환자마다 올린다 — 그 전에 보낸 문진·판정 요청의 응답은 버린다
const newChat = () => ({ messages: [], suggestions: null, busy: false, hasKey: null });
// 판정 요청에 싣는 입력 그대로(/api/classify 의 ocr·screening·answers)
function inputKey() { return JSON.stringify([S.ocr, S.screening, S.answers]); }
function dropClassify() {
  S.classify = null; S.classifyKey = null; S.outputs = {}; S.langSync = null; S.fhir = null;
  SYNC_SEQ++; clearTimeout(SYNC_TIMER);   // 기다리던 언어 맞추기 응답도 버린다
  S.chat = newChat();                     // 상담 답은 버린 판정을 근거로 했다
}
function dropQuestionnaire() {
  S.questionnaire = null; S.qKey = null; S.qPanel = null; S.answers = {}; S.qRetained = {}; S.assessments = null; S.qLang = null; S.qState = null;
  dropClassify();
}
// 새 환자. 결과지를 읽기 '전에' 부른다(업로드·데모) — 기다리는 사이 이전 환자의 결과가 보이거나, 읽기에 실패했을 때
// 이전 환자가 남지 않는다. 읽은 결과는 그사이 다른 환자를 시작하지 않았을 때(PATIENT_SEQ 가 같을 때)만 S.ocr 에 둔다.
function resetPatient(ocr) {
  PATIENT_SEQ++;
  resetSession();
  S.ocr = ocr || null; S.ocrConfirmed = false; S.ocrAck = {}; S.screening = null; S.maxReached = 0;
  dropQuestionnaire();
  if (typeof onPatientReset === 'function') onPatientReset();   // 화면마다 따로 든 상태(퀘스트: 게임 기록·스테이지·도감 보기)
}
// 문진을 상태에 둔다(프로필 다음, 또는 서버가 패널이 바뀌었다고 했을 때 다시 받은 것). 서버가 준 panel_key 는 판정 요청에
// 그대로 돌려보낸다 — 서버가 그때의 양성 목록과 비교해 다르면 409 panel_changed 로 거절한다(옛 답이 다른 항원에 붙지 않게).
function setQuestionnaire(res, lang, key) {
  dropClassify();   // 새 문진 = 새 답 — 이전 판정은 더 이상 맞지 않는다
  S.questionnaire = res.questionnaire; S.qKey = key;
  S.qPanel = res.panel_key ?? (res.questionnaire && res.questionnaire.panel_key) ?? null;
  S.assessments = res.assessments; S.qLang = lang; S.qState = I18N.questionnaireState(lang, res);
  S.answers = Object.assign({}, res.questionnaire.answer_prefill || {});
  S.qRetained = {};   // 숨은 채 남긴 심한 반응 답의 문항 id(web/shared.js dropHiddenAnswers) — 새 문진이면 비운다
  if (typeof onQuestionnaireSet === 'function') onQuestionnaireSet();   // 퀘스트: 문진 안의 자리·본 문항 비우기
}
// 서버가 판정·상담·FHIR 를 409 panel_changed 로 거절했을 때: 문진을 받은 뒤 양성 목록이 바뀌었다. 옛 문진과 답을 버리고
// 지금 결과로 문진을 다시 받아 문진 단계로 간다.
async function rebuildQuestionnaire() {
  const seq = PATIENT_SEQ, lang = I18N.getLang(), key = panelKey(S.ocr);
  dropQuestionnaire();
  let res;
  try { res = await API.post('/api/questionnaire', { ocr: S.ocr, screening: S.screening, lang }); }
  catch (e) { if (seq === PATIENT_SEQ) { toast(I18N.errText(e) || t('s2.q_fail') + e.message); goto(2); } return; }
  if (seq !== PATIENT_SEQ || S.questionnaire) return;   // 기다리는 사이 새 환자를 시작했거나 문진을 이미 다시 받았다
  setQuestionnaire(res, lang, key);
  goto(3);
  toast(t('q.panel_changed'));
}
// panel_key 를 실은 요청(판정·상담·FHIR)의 409. true 면 처리했다 — 부른 쪽은 오류 안내를 띄우지 않는다.
//   panel_changed: 위 rebuildQuestionnaire(세 요청 모두에서 온다 — 옛 답으로 상담하거나 번들을 만들지 않는다).
//   superseded: 판정에서만 온다. 같은 세션의 더 새 판정이 이겼다 — 이 응답은 버리고 지금 상태를 둔다.
function panelConflict(e) {
  if (!e || e.status !== 409) return false;
  if (e.code === 'panel_changed') { rebuildQuestionnaire(); return true; }
  return e.code === 'superseded';
}
/* 문서 표시 중 '행 목록 자체를 믿을 수 없는' 두 가지 — 같은 행이 되풀이됨(지어낸 행), 판독이 중간에 끊김(빠진 행).
   일반 확인란 하나로 넘기지 않는다: 문제를 적은 확인란을 따로 체크해야 검토 다음 단계가 열린다. 결과지를 다시 읽으면(새 환자) 지운다. */
const ROW_LIST_FLAGS = { repeated_rows: 'rv.ack_repeated', output_truncated: 'rv.ack_truncated' };
// 아직 확인하지 않은 표시 코드(순수)
function pendingAcks(review, acks) {
  return ((review && review.doc_flags) || []).filter(c => Object.prototype.hasOwnProperty.call(ROW_LIST_FLAGS, c) && !(acks && acks[c] === true));
}
function reviewAckHtml(rv) {
  return ((rv && rv.doc_flags) || []).filter(c => Object.prototype.hasOwnProperty.call(ROW_LIST_FLAGS, c)).map(c =>
    `<label style="display:flex;gap:8px;align-items:center;margin-top:8px;font-weight:700;cursor:pointer">
      <input type="checkbox" data-ack="${esc(c)}" ${S.ocrAck && S.ocrAck[c] === true ? 'checked' : ''} /> ${esc(t(ROW_LIST_FLAGS[c]))}</label>`).join('');
}
function bindReviewAcks() {
  view().querySelectorAll('[data-ack]').forEach(cb => cb.addEventListener('change', () => {
    if (!Object.prototype.hasOwnProperty.call(ROW_LIST_FLAGS, cb.dataset.ack)) return;
    S.ocrAck = Object.assign({}, S.ocrAck, { [cb.dataset.ack]: cb.checked }); refreshReviewGate();
  }));
}
// 지금 입력과 맞지 않는 문진·판정을 버리고, 지금 갈 수 있는 마지막 단계(0-4)를 돌려준다
function syncProgress() {
  if (S.questionnaire && S.qKey !== panelKey(S.ocr)) dropQuestionnaire();
  if (S.classify && S.classifyKey !== inputKey()) dropClassify();
  if (!S.ocr) return 0;
  if (!posCount() || !reviewGateOpen()) return 1;
  if (!S.questionnaire) return 2;
  return S.classify ? 4 : 3;
}
// 검토 표의 양성/음성 토글 문구 — 판정을 정할 수 없는 행·보정 때문에 양성으로 세지 않는 행은 '확인 필요'
function posToggleLabel(st) { return t(st === 'Positive' ? 's1.pos' : ((st === 'Unknown' || st === 'Equivocal') ? 'rv.tab' : 's1.neg')); }

// 서버 선택지(스크리닝 칩 라벨)는 화면 언어에 따라 달라진다 — 언어를 바꿀 때마다 다시 받는다.
async function loadOptions() {
  try {
    S.options = await API.health(I18N.getLang());
  } catch (_) {
    S.options = S.options || { has_api_key: false, screening_options: { diseases: [], medications: [], organ_systems: [] } };
  }
}

// 받아 온 판정 결과의 알러젠 종류를 화면용으로 다듬는다(refineCategory). 서버로 되돌려 보내는 값이 아니다.
function normalizeResult(out) {
  ((out && out.assessments) || []).forEach(a => { a.category = refineCategory(a.category, a.allergen_name, a.korean_name); });
  return out;
}
// 검토 표의 알러젠 이름 칸 아래에 붙이는 안내 두 가지. 이름을 고치는 동안에는 표를 다시 그리지 않으므로 그 칸만 맞춘다.
//  · 검사 대조 행(ctl-note)
//  · 등록 목록에 없는 이름(unk-note) — /api/allergen 이 known:false 로 답한 행. 막지 않는 안내일 뿐이고, 이름을 고치면 내린다.
const UNKNOWN_NAMES = new WeakSet();   // 행 객체 → 서버로 보내는 행 데이터에는 싣지 않는다
function noteAllergenLookup(row, kb) { if (kb && kb.known === false) UNKNOWN_NAMES.add(row); else UNKNOWN_NAMES.delete(row); }
const controlNoteHtml = (r) => isControl(r) ? `<div class="ctl-note">${t('s1.control_note')}</div>` : '';
const unknownNoteHtml = (r) => UNKNOWN_NAMES.has(r) && !isControl(r) ? `<div class="unk-note">${t('s1.unknown_note')}</div>` : '';
//  · class 와 '<'·'>' 구간이 반대인 행(cb-note) — 서버가 적힌 판정을 믿지 않아 양성/음성 버튼으로는 풀리지 않는다. 표에 구간 표기가
//    보이지 않으므로 두 값을 적고 고칠 칸(class·수치)을 알려 준다. 고치면 내린다(refreshRowStates).
const boundConflictNoteHtml = (r) => (S.ocr && S.ocr.test_type !== 'SPT' && !offScaleUnit(effectiveUnit(r)) && classBoundConflict(r))
  ? `<div class="cb-note" style="font-size:11.5px;color:var(--warn-ink, #b25e00);margin-top:3px">⚠️ ${t('s1.bound_conflict_note', { cls: esc(r.class_value), vt: esc(r.value_text) })}</div>` : '';
//  · SPT 크기를 읽지 못한 행(sz-note) — 결과지가 찍은 것(크기 칸 글자, 크기 칸이 비었으면 class 등급 — SPT 표에는 class 칸이 없다)을 보이고
//    세 길을 알린다: 크기를 숫자(mm)로 적기 · 결과지가 이 표기를 양성으로 보고했으면 양성 버튼 · 반응이 없었으면 0. 숫자를 적거나 양성으로
//    정하면 내린다(refreshRowStates). 음성 버튼으로는 풀리지 않는다 — 서버가 크기 없는 음성을 판정하지 않는다(검증6 R6-2).
const sizePrinted = (r) => { const s = String(r.size_text ?? '').trim(); return SPT_NO_REACTION.includes(s.toLowerCase().replace(/ /g, '')) ? `class ${String(r.class_value ?? '').trim()}` : s; };
const sizeNoteHtml = (r) => (S.ocr && sizeUnreadable(r, S.ocr.test_type) && rowInterp(r, S.ocr.test_type, salineMm(S.ocr)) !== 'Positive')
  ? `<div class="sz-note" style="font-size:11.5px;color:var(--warn-ink, #b25e00);margin-top:3px">⚠️ ${t('s1.size_unreadable_note', { printed: esc(sizePrinted(r)) })}</div>` : '';
const rowNotesHtml = (r) => controlNoteHtml(r) + unknownNoteHtml(r) + boundConflictNoteHtml(r) + sizeNoteHtml(r);
// 표를 다시 그리지 않고 각 행의 양성/음성/확인 필요 표시만 맞춘다 — 값을 고치는 동안 포커스를 잃지 않게.
// 생리식염수 대조 행을 고치면 다른 행의 판정도 바뀌므로 보이는 행 전부를 본다.
function refreshRowStates() {
  if (!S.ocr) return;
  const tt = S.ocr.test_type, sal = salineMm(S.ocr);
  view().querySelectorAll('#tbody tr[data-i]').forEach(tr => {
    const r = S.ocr.results[+tr.dataset.i]; if (!r) return;
    const st = rowInterp(r, tt, sal); const tog = tr.querySelector('.pos-toggle');
    if (tog) { tog.textContent = posToggleLabel(st); tog.classList.toggle('on', st === 'Positive'); tog.classList.toggle('off', st !== 'Positive'); }
    tr.classList.toggle('row-flag', rowNeedsCheck(r, tt, sal));
    const cell = tr.querySelector('input[data-f="allergen_name"]');
    [['.cb-note', boundConflictNoteHtml(r)], ['.sz-note', sizeNoteHtml(r)]].forEach(([sel, note]) => {
      const old = tr.querySelector(sel);
      if (note && !old && cell) cell.parentNode.insertAdjacentHTML('beforeend', note);
      else if (!note && old) old.remove();
    });
  });
}
function refreshRowNotes() {
  view().querySelectorAll('#tbody tr[data-i]').forEach(tr => {
    const r = S.ocr && S.ocr.results[+tr.dataset.i]; const cell = tr.querySelector('input[data-f="allergen_name"]');
    if (!r || !cell) return;
    [['.ctl-note', controlNoteHtml(r)], ['.unk-note', unknownNoteHtml(r)]].forEach(([sel, html]) => {
      const old = tr.querySelector(sel);
      if (html && !old) cell.parentNode.insertAdjacentHTML('beforeend', html);
      else if (!html && old) old.remove();
    });
  });
}
// 이름 칸을 떠날 때: 짝 이름 칸이 비어 있으면 서버에 이름을 물어 채운다 — 영문명 칸이면 한글명을, 한글명 칸이면 등록 목록의
// 영문명(canonical_name, 목록에 있는 이름일 때만)을. 종류도 함께 채우고, 목록에 없는 이름이면 안내를 붙인다.
// 응답을 기다리는 사이 제안을 골랐거나 이름을 고쳤으면 덮어쓰지 않는다. 표를 다시 그리지 않고 그 칸만 채운다
// (다시 그리면 방금 옮겨 간 칸의 포커스와 열려 있는 제안 목록이 사라진다).
async function lookupAllergenName(row, name, field) {
  field = field || 'allergen_name'; const other = NAME_PAIR[field];
  if (!row || !other || row[other]) return;
  let kb; try { kb = await API.allergen(name); } catch (_) { return; }
  const i = S.ocr ? S.ocr.results.indexOf(row) : -1;
  if (i < 0 || row[other] || String(row[field] || '').trim() !== name) return;
  const fill = field === 'allergen_name' ? kb.korean_name : (kb.known !== false && kb.canonical_name);
  if (fill) {
    row[other] = fill; row.category = kb.category;
    const inp = $(`#tbody tr[data-i="${i}"] input[data-f="${other}"]`); if (inp) inp.value = fill;
  }
  noteAllergenLookup(row, kb);
  refreshReviewSummary();
}

/* ---------------- 알러젠 자동완성 — 표 입력 칸의 콤보박스 ----------------
   표의 행은 innerHTML 로 다시 그려지므로 제안 목록(#acList)은 body 에 하나만 두고 position:fixed 로
   입력 칸 아래(자리가 없으면 위)에 붙인다 — 가로 스크롤되는 .tbl-wrap 에 잘리지 않는다.
   목록에 없는 이름은 입력한 그대로 남는다(제안은 고를 때만 값을 바꾼다). */
const AC_FIELDS = ['allergen_name', 'korean_name'];
const AC_ATTRS = 'role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="acList" autocomplete="off" autocapitalize="off" spellcheck="false"';
const AC = { input: null, items: [], active: -1 };
let ALLERGEN_INDEX = null, ALLERGEN_LOAD = null;
function loadAllergenRegistry() {
  if (!ALLERGEN_LOAD) {
    ALLERGEN_LOAD = API.allergens().then(d => {
      ALLERGEN_INDEX = AllergenSearch.index(d.items);
      const el = document.activeElement;   // 목록을 받기 전에 이미 입력 중이었다면 바로 제안한다
      if (el && el.dataset && AC_FIELDS.includes(el.dataset.f) && el.value) acUpdate(el);
    }).catch(() => { ALLERGEN_LOAD = null; });   // 실패하면 자동완성 없이 직접 입력만 — 다음 렌더 때 다시 시도
  }
  return ALLERGEN_LOAD;
}
function acListEl() {
  let el = $('#acList');
  if (!el || !el.isConnected) {
    el = document.createElement('ul'); el.id = 'acList'; el.className = 'ac-list hidden'; el.setAttribute('role', 'listbox');
    const status = document.createElement('div'); status.id = 'acStatus'; status.className = 'sr-only'; status.setAttribute('aria-live', 'polite');
    // mousedown 기본 동작(포커스 이동)을 막는다 → 입력 칸이 blur 되지 않아 click 이 먼저 처리된다
    el.addEventListener('mousedown', e => e.preventDefault());
    el.addEventListener('click', e => { const li = e.target.closest('[data-ac]'); if (li) acPick(+li.dataset.ac); });
    document.body.appendChild(el); document.body.appendChild(status);
    window.addEventListener('scroll', acPlace, true); window.addEventListener('resize', acPlace);
    if (window.visualViewport) window.visualViewport.addEventListener('resize', acPlace);
  }
  return el;
}
function acUpdate(inp) {
  const res = ALLERGEN_INDEX ? AllergenSearch.search(ALLERGEN_INDEX, inp.value, 8) : [];
  if (!res.length) return acClose();
  if (AC.input && AC.input !== inp) acClose();
  AC.input = inp; AC.items = res; AC.active = -1;
  const el = acListEl();
  el.setAttribute('aria-label', t('ac.aria'));
  el.innerHTML = res.map(({ item, match }, k) => {
    const via = (match.field === 'alias' || match.field === 'zh_name') && ![item.canonical_name, item.korean_name].includes(match.text) ? ` · ${esc(match.text)}` : '';
    return `<li role="option" id="acOpt${k}" data-ac="${k}" aria-selected="false">
      <span class="ac-main"><b>${esc(item.canonical_name)}</b>${item.korean_name ? `<span>${esc(item.korean_name)}</span>` : ''}</span>
      <span class="ac-sub">${esc(catLabel(refineCategory(item.category, item.canonical_name, item.korean_name)))}${via}</span></li>`;
  }).join('');
  el.classList.remove('hidden'); el.scrollTop = 0;
  inp.setAttribute('aria-expanded', 'true'); inp.removeAttribute('aria-activedescendant');
  const st = $('#acStatus'); if (st) st.textContent = t('ac.count', { n: res.length });
  acPlace();
}
function acPlace() {
  const inp = AC.input; if (!inp) return;
  if (!inp.isConnected) return acClose();
  const el = acListEl(); const r = inp.getBoundingClientRect();
  const vv = window.visualViewport;   // 모바일 키보드가 올라오면 보이는 높이가 줄어든다
  const vh = vv ? vv.height + vv.offsetTop : window.innerHeight; const vw = document.documentElement.clientWidth;
  if (r.bottom < 0 || r.top > vh) return acClose();
  const below = vh - r.bottom - 8, above = r.top - 8;
  const up = below < 170 && above > below;
  const w = Math.min(Math.max(r.width, 260), vw - 16);
  el.style.width = w + 'px';
  el.style.left = Math.max(8, Math.min(r.left, vw - 8 - w)) + 'px';
  el.style.maxHeight = Math.max(96, Math.min(300, up ? above : below)) + 'px';
  el.style.top = up ? 'auto' : (r.bottom + 4) + 'px';
  el.style.bottom = up ? (window.innerHeight - r.top + 4) + 'px' : 'auto';
}
function acSetActive(k) {
  const el = acListEl(); AC.active = k;
  el.querySelectorAll('[role="option"]').forEach((li, j) => li.setAttribute('aria-selected', j === k));
  const cur = k >= 0 ? el.querySelector(`#acOpt${k}`) : null;
  if (cur) { AC.input.setAttribute('aria-activedescendant', cur.id); if (cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' }); }
  else AC.input.removeAttribute('aria-activedescendant');
}
function acPick(k) {
  const hit = AC.items[k]; const inp = AC.input;
  const tr = inp && inp.closest('tr'); const row = tr && S.ocr && S.ocr.results[+tr.dataset.i];
  if (!hit || !row) return acClose();
  row.allergen_name = hit.item.canonical_name || ''; row.korean_name = hit.item.korean_name || ''; row.category = hit.item.category || null;
  UNKNOWN_NAMES.delete(row);
  AC_FIELDS.forEach(f => { const el = tr.querySelector(`input[data-f="${f}"]`); if (el) el.value = row[f]; });
  if (typeof onAllergenPicked === 'function') onAllergenPicked();
  acClose();
  refreshReviewSummary();
}
function acClose() {
  const inp = AC.input; AC.input = null; AC.items = []; AC.active = -1;
  if (inp) { inp.setAttribute('aria-expanded', 'false'); inp.removeAttribute('aria-activedescendant'); }
  const el = $('#acList'); if (el && el.classList) el.classList.add('hidden');
  const st = $('#acStatus'); if (st) st.textContent = '';
}
function acKeydown(e) {
  if (!e.target.dataset || !AC_FIELDS.includes(e.target.dataset.f)) return;
  if (e.isComposing || e.keyCode === 229) return;   // 한글·중국어 조합 중의 키는 입력기가 쓴다
  const open = AC.input === e.target && AC.items.length;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    if (!open) { if (e.key === 'ArrowDown' && e.target.value.trim()) { acUpdate(e.target); if (AC.items.length) { e.preventDefault(); acSetActive(0); } } return; }
    e.preventDefault();
    const n = AC.items.length, d = e.key === 'ArrowDown' ? 1 : -1;
    acSetActive(AC.active < 0 ? (d > 0 ? 0 : n - 1) : (AC.active + d + n) % n);
  } else if (e.key === 'Enter') {
    if (open && AC.active >= 0) { e.preventDefault(); acPick(AC.active); }
    else if (open) acClose();
  } else if (e.key === 'Escape') {
    if (open) { e.preventDefault(); e.stopPropagation(); acClose(); }
  }
}

/* ---------------- 결과 화면의 언어 맞추기 ----------------
   서버는 판정 때 요청 언어의 산출물을 바로 주고 나머지 두 언어는 뒤에서 만들어 세션에 저장한다.
   화면 언어를 바꾸면 그 언어의 저장분(리포트·카드뉴스·도감·요약)을 받아 통째로 바꾼다. 아직 준비되지 않았으면
   '준비 중' 안내를 띄운 채 상태를 물어보며 기다리고(간격을 늘려 가며), 끝내 못 받으면 지금 보이는 언어를 밝혀 둔다. */
const OUTPUT_KEYS = ['assessments', 'summary', 'report_markdown', 'report_html', 'report_document_html', 'cardnews_html'];
let SYNC_SEQ = 0, SYNC_TIMER = null;
const langName = (code) => (I18N.LANGS.find(l => l.code === code) || {}).label || code;
// 지금 보이는 결과의 번역 상태와 실제 언어. 요청한 언어(c.lang)가 아니라 서버가 센 번역 수(translation)와
// 저장 상태(i18n[lang])로 판단한다 — 번역 엔진이 없으면 lang 이 'en' 이어도 내용은 한국어 원문이다.
function resultLangState(c) {
  const state = I18N.translationState(c.lang, c.translation, c.i18n && c.i18n[c.lang]);
  return { state, shown: state === 'none' ? 'ko' : c.lang };
}
function langSyncHtml() {
  const c = S.classify; if (!c) return '';
  const ls = S.langSync; const ui = I18N.getLang(); const { state, shown } = resultLangState(c);
  const v = { target: esc(langName(ls ? ls.lang : ui)), shown: esc(langName(shown)) };
  const warn = (key, kind) => `<div class="notice warn lang-sync" data-sync="${kind}">⚠️ <span>${t(key, v)}</span> <button type="button" class="btn subtle sm" id="langRetry">${t('lang.retry')}</button></div>`;
  if (ls && ls.state === 'preparing') return `<div class="notice info lang-sync" data-sync="preparing"><span class="spinner" style="border-color:var(--brand-soft);border-top-color:var(--brand)"></span> <span>${t('lang.preparing', v)}</span></div>`;
  if ((ls && ls.state === 'failed') || shown !== ui) return warn('lang.failed', 'failed');   // 보이는 언어가 화면 언어와 다르다
  if (state === 'partial') { v.shown = esc(langName('ko')); return warn('lang.partial', 'partial'); }   // 일부만 번역됐다
  return '';
}
function applyOutputs(lang, out) {
  const c = Object.assign({}, S.classify);
  normalizeResult(out);
  OUTPUT_KEYS.forEach(k => { if (out[k] != null) c[k] = out[k]; });
  c.lang = lang;
  c.translation = out.translation || null; c.i18n = out.i18n || null;   // 저장분(ready)에는 없다 — 다시 판정받은 결과만 번역 수를 싣고 온다
  S.outputs[lang] = c; S.classify = c; S.langSync = null;
}
// 화면 언어로 받았지만 번역되지 않은(또는 일부만 번역된) 결과를 같은 세션에 다시 만든다 — 배너의 '다시 시도'.
async function retranslateResult() {
  const lang = I18N.getLang(); const seq = ++SYNC_SEQ; clearTimeout(SYNC_TIMER);
  S.langSync = { lang, state: 'preparing' }; render();
  let err = null;
  try {
    const out = await API.post('/api/classify', { ocr: S.ocr, screening: S.screening, answers: S.answers, ui: UI_NAME, lang, session_id: S.sessionId || undefined });
    if (seq !== SYNC_SEQ || !S.classify) return;
    S.sessionId = out.session_id || S.sessionId;
    applyOutputs(out.lang || lang, out);
  } catch (e) { if (seq !== SYNC_SEQ) return; err = e; }
  S.langSync = null;
  if (S.step === 4) { render(); const b = $('#langRetry'); if (b) b.focus({ preventScroll: true }); }
  if (err) toast(I18N.errText(err) || t('lang.retry_fail', { target: langName(lang) }));
  else if (resultLangState(S.classify).state === 'ok') toast(t('lang.switched', { target: langName(lang) }));
}
// 화면 언어와 보이는 결과의 언어를 맞춘다. 이미 받아 둔 언어면 그 자리에서 바꾸고, 아니면 받아 오기 시작한다.
function syncResultLang() {
  const lang = I18N.getLang(); const seq = ++SYNC_SEQ; clearTimeout(SYNC_TIMER);
  S.langSync = null;
  // S.outputs 에 없는 S.classify 는 지난 탐험의 결과다(새 결과지를 올린 뒤) — 건드리지 않는다
  if (!S.classify || S.outputs[S.classify.lang] !== S.classify || S.classify.lang === lang) return;
  if (S.outputs[lang]) { S.classify = S.outputs[lang]; return; }
  S.langSync = { lang, state: 'preparing' };
  pollResultLang(seq, lang, 0, 0);
}
async function pollResultLang(seq, lang, attempt, errs) {
  const alive = () => seq === SYNC_SEQ && !!S.classify;
  const finish = (failed) => {
    if (failed) S.langSync = { lang, state: 'failed' };
    if (S.step === 4) render();
    if (!failed && resultLangState(S.classify).state === 'ok') toast(t('lang.switched', { target: langName(lang) }));   // 번역되지 않은 채 왔으면 배너가 알린다
  };
  const again = (e) => {
    if (attempt + 1 >= LangSync.MAX_ATTEMPTS) return finish(true);
    SYNC_TIMER = setTimeout(() => pollResultLang(seq, lang, attempt + 1, e), LangSync.delay(attempt));
  };
  try {
    const sid = S.sessionId;
    if (!sid) {   // 저장이 꺼져 있거나 세션이 사라졌다 — 저장분이 없으니 새 언어로 다시 판정받는다
      const out = await API.post('/api/classify', { ocr: S.ocr, screening: S.screening, answers: S.answers, ui: UI_NAME, lang });
      if (!alive()) return;
      S.sessionId = out.session_id || null;
      applyOutputs(lang, out); return finish(false);
    }
    const base = `/api/sessions/${encodeURIComponent(sid)}`;
    const sr = await fetch(`${base}/status`);
    if (!alive()) return;
    if (sr.status === 404) { if (S.sessionId === sid) resetSessionId(); return pollResultLang(seq, lang, attempt, errs); }
    if (!sr.ok) throw new Error('status ' + sr.status);
    let verdict = LangSync.verdict(await sr.json(), lang);
    let out = null;
    if (verdict === 'ready') {
      const or = await fetch(`${base}/outputs/${encodeURIComponent(lang)}`);
      if (or.status === 409) {   // 상태 조회와 그 사이에 다시 만들기 시작했다
        const d = (await or.json().catch(() => ({}))).detail || {};
        verdict = LangSync.verdict({ langs: { [lang]: { status: d.status } } }, lang);
      } else if (!or.ok) throw new Error('outputs ' + or.status);
      else out = await or.json();
    }
    if (!alive()) return;
    if (out) { applyOutputs(lang, out); return finish(false); }
    if (verdict === 'wait') return again(0);
    finish(true);
  } catch (_) {
    if (!alive()) return;
    if (errs + 1 >= 3) return finish(true);   // 연달아 세 번 닿지 못하면 그만 기다린다
    again(errs + 1);
  }
}
// 세션이 서버에서 사라졌을 때: 그 id 에 기대는 메일 패널도 함께 비운다
function resetSessionId() { S.sessionId = null; S.mail = newMail(); }
// 배너의 '다시 시도' — 결과 화면을 그린 뒤 부른다
function bindLangRetry() {
  const lr = $('#langRetry');
  if (lr) lr.addEventListener('click', () => {
    if (S.classify.lang === I18N.getLang()) retranslateResult();   // 이 언어로 받았지만 번역이 덜 됐다 — 다시 만든다
    else { syncResultLang(); render(); }
  });
}

/* ---------------- 결과 이메일 받기 ----------------
   메일 발송이 켜져 있으면(health.services.email) 입력한 주소로 리포트·카드뉴스·FHIR 를 보낸다.
   발송이 꺼져 있고 저장만 켜져 있으면 같은 칸으로 기록만 계정에 연결한다(identify). 둘 다 아니면 숨긴다. */
const MAIL_ERRORS = ['email_not_configured', 'storage_disabled', 'invalid_email', 'rate_limited', 'not_ready', 'send_failed', 'nothing_to_send', 'session_not_found', 'network', 'recipient_mismatch', 'email_already_bound'];
function mailMode() {
  const sv = (S.options && S.options.services) || {};
  if (!S.sessionId || !sv.storage) return null;
  return sv.email ? 'send' : 'link';
}
function mailMsgHtml() {
  const m = S.mail;
  if (m.state === 'err') {
    const known = MAIL_ERRORS.includes(m.code);
    if (m.code === 'rate_limited' && m.retryAfter) return `<div class="notice warn">⚠️ <span>${t('mail.err.rate_limited_wait', { s: m.retryAfter })}</span></div>`;
    // 안내문이 가리키는 '다시 시작' 버튼의 이름은 화면마다 다르다(퀘스트: 새 탐험 시작 / 클래식: 처음부터 다시)
    const restart = esc(t(UI_NAME === 'classic' ? 'c.s4.restart' : 's4.restart'));
    return `<div class="notice warn">⚠️ <span>${t(known ? `mail.err.${m.code}` : 'mail.err.unknown', { restart })}${!known && m.detail ? ` (${esc(m.detail)})` : ''}</span></div>`;
  }
  if (m.state !== 'ok' || !m.sent) return '';
  const s = m.sent;
  if (s.mode === 'link') return `<div class="notice info">✅ <span>${t('mail.linked', { to: esc(s.to) })}</span></div>`;
  return `<div class="notice info">✅ <div><div>${t('mail.sent', { to: esc(s.to) })}</div>
    ${s.attachments.length ? `<div class="mail-files"><span>${t('mail.sent_files')} (${s.attachments.length})</span><ul>${s.attachments.map(a => `<li><code>${esc(a)}</code></li>`).join('')}</ul></div>` : ''}
    ${s.fallback ? `<div class="hint" id="mailFallback">${t('mail.sent_lang', { asked: esc(langName(s.asked)), lang: esc(langName(s.lang)) })}</div>` : ''}</div></div>`;
}
// 상태가 바뀔 때는 패널을 다시 만들지 않고 안내·버튼만 바꾼다(입력 포커스와 aria-live 알림 유지)
function mailRefresh() {
  const m = S.mail; const busy = m.state === 'sending'; const mode = mailMode();
  const msg = $('#mailMsg'); if (!msg || !mode) return;
  msg.innerHTML = mailMsgHtml();
  const btn = $('#mailSend'); btn.disabled = busy;
  btn.innerHTML = busy ? `<span class="spinner"></span> ${t(mode === 'send' ? 'mail.sending' : 'mail.linking')}` : t(mode === 'send' ? 'mail.send' : 'mail.link_send');
  const inp = $('#mailTo'); inp.disabled = busy;
  if (m.state === 'err' && m.code === 'invalid_email') inp.setAttribute('aria-invalid', 'true'); else inp.removeAttribute('aria-invalid');
  $('#mailBox').querySelectorAll('[data-kind]').forEach(cb => { cb.disabled = busy; });
}
function renderMailPanel() {
  const box = $('#mailBox'); if (!box) return;
  const mode = mailMode();
  if (!mode) { box.innerHTML = ''; return; }
  const m = S.mail;
  const withPdf = !!(S.options && S.options.services && S.options.services.pdf);   // 리포트가 PDF 로도 첨부되는 서버
  box.innerHTML = `<section class="card soft mail-panel" aria-labelledby="mailTitle">
    <h2 id="mailTitle">${t(mode === 'send' ? 'mail.title' : 'mail.link_title')}</h2>
    <p class="q-help">${t(mode === 'send' ? (withPdf ? 'mail.desc_pdf' : 'mail.desc') : 'mail.link_desc')}</p>
    <form id="mailForm" novalidate>
      ${mode === 'send' ? `<fieldset class="mail-kinds"><legend>${t('mail.include')}</legend>
        ${MAIL_KINDS.map(k => `<label class="mail-kind"><input type="checkbox" data-kind="${k}" ${m.include[k] ? 'checked' : ''} /> <span>${t(k === 'report' && withPdf ? 'mail.kind.report_pdf' : `mail.kind.${k}`)}</span></label>`).join('')}
      </fieldset>` : ''}
      <label class="mail-label" for="mailTo">${t('mail.label')}</label>
      <div class="mail-row">
        <input class="input" id="mailTo" type="email" inputmode="email" autocomplete="email" autocapitalize="off" spellcheck="false"
          placeholder="name@example.com" value="${esc(m.email)}" aria-describedby="mailNote" />
        <button type="submit" class="btn primary sm" id="mailSend"></button>
      </div>
    </form>
    <div id="mailMsg" role="status" aria-live="polite"></div>
    <p class="hint" id="mailNote">${t(mode === 'send' ? 'mail.note' : 'mail.link_note')}</p>
  </section>`;
  mailRefresh();
  $('#mailTo').addEventListener('input', e => {
    m.email = e.target.value;
    if (m.state === 'err' || m.state === 'ok') { m.state = 'idle'; mailRefresh(); }
  });
  box.querySelectorAll('[data-kind]').forEach(cb => cb.addEventListener('change', () => {
    m.include[cb.dataset.kind] = cb.checked;
    if (m.state === 'err' || m.state === 'ok') { m.state = 'idle'; mailRefresh(); }
  }));
  $('#mailForm').addEventListener('submit', e => { e.preventDefault(); submitMail(); });
}
async function submitMail() {
  const m = S.mail; const mode = mailMode(); const sid = S.sessionId;
  if (!mode || m.state === 'sending') return;
  const fail = (code, detail, retryAfter) => { m.state = 'err'; m.code = code; m.detail = detail || ''; m.retryAfter = retryAfter || null; mailRefresh(); if (code === 'invalid_email') { const inp = $('#mailTo'); if (inp) inp.focus(); } };
  const email = m.email.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return fail('invalid_email');
  const include = MAIL_KINDS.filter(k => m.include[k]);
  if (mode === 'send' && !include.length) return fail('nothing_to_send');
  m.state = 'sending'; mailRefresh();
  const asked = I18N.getLang();
  try {
    const r = mode === 'send'
      ? await API.post(`/api/sessions/${encodeURIComponent(sid)}/email`, { email, lang: asked, include })
      : await API.post(`/api/sessions/${encodeURIComponent(sid)}/identify`, { email });
    if (S.mail !== m) return;   // 기다리는 사이 새 탐험을 시작했다
    m.state = 'ok'; // 서버가 실제로 보낸 언어(lang)와 요청한 언어(requested_lang)가 다르면 fallback — 다른 언어로 갔다고 알린다
    const sentLang = r.lang || null; const wanted = r.requested_lang || asked;
    m.sent = { mode, to: r.to || r.email || email, lang: sentLang, asked: wanted, attachments: r.attachments || [],
      fallback: mode === 'send' && !!sentLang && (r.fallback != null ? !!r.fallback : sentLang !== wanted) };
    mailRefresh();
  } catch (e) {
    if (S.mail !== m) return;
    // 422 는 주소 형식 오류(서버 검증), status 가 없으면 서버에 닿지 못한 것
    fail(e.code || (e.status === 422 ? 'invalid_email' : (e.status ? 'unknown' : 'network')), e.status ? e.message : '', e.retryAfter);
  }
}

/* ---------------- 리포트 PDF 받기 ----------------
   서버가 PDF 를 만들 수 있고(health.services.pdf) 저장 세션이 있을 때만 버튼을 보인다. 화면 언어의 리포트를 받는다 —
   그 언어가 준비되지 않았으면 다른 언어를 대신 받지 않고 그 사실을 알린다: 만드는 중이면 not_ready, 만들지 못했거나
   번역을 건너뛰었으면 lang_unavailable. 세션 상태를 먼저 물어 가르고, 그 사이 상태가 바뀌어 PDF 요청이 409 로 오면 not_ready 로 본다. */
const PDF_ERRORS = ['not_ready', 'lang_unavailable', 'pdf_unavailable', 'session_not_found', 'network'];
function pdfAvailable() { const sv = (S.options && S.options.services) || {}; return !!(sv.pdf && S.sessionId); }
// 리포트 탭의 내려받기 줄 맨 앞 두 버튼: 'PDF 받기'(쓸 수 있을 때) + 브라우저 인쇄
function pdfButtonsHtml() {
  const on = pdfAvailable();
  return `${on ? `<button type="button" class="btn primary sm" id="dlPdfFile">${t('s4.dl_pdf_file')}</button>` : ''}
        <button type="button" class="btn ${on ? 'subtle' : 'primary'} sm" id="dlPdf">${t(on ? 's4.print' : 's4.dl_pdf')}</button>`;
}
function pdfErrorText(e, lang) {
  const code = e && (e.code || (e.status ? 'unknown' : 'network'));
  return I18N.errText(e) || t(PDF_ERRORS.includes(code) ? `pdf.err.${code}` : 'pdf.err.unknown', { target: esc(langName(lang)) });
}
async function downloadReportPdf() {
  const btn = $('#dlPdfFile'); const sid = S.sessionId;
  if (!btn || btn.disabled || !sid) return;
  const lang = I18N.getLang();
  const say = (html) => { const m = $('#pdfMsg'); if (m) m.innerHTML = html; };
  btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> ${t('s4.pdf_making')}`; say('');
  let err = null, blob = null;
  try {
    const base = `/api/sessions/${encodeURIComponent(sid)}`;
    const sr = await fetch(`${base}/status`);
    if (sr.status === 404) throw await apiError(sr, '');
    if (sr.ok) {
      const v = LangSync.verdict(await sr.json(), lang);
      if (v !== 'ready') throw Object.assign(new Error(''), { status: 409, code: v === 'wait' ? 'not_ready' : 'lang_unavailable' });
    }
    const r = await fetch(`${base}/report.pdf?lang=${encodeURIComponent(lang)}`);
    if (!r.ok) throw await apiError(r, '');
    blob = await r.blob();
  } catch (e) { err = e; }
  if (S.sessionId !== sid) return;   // 기다리는 사이 새 탐험을 시작했다
  if (blob) download(`${(S.ocr.patient.name || 'patient')}_allergy_report_${lang}.pdf`, blob, 'application/pdf');
  const now = $('#dlPdfFile');       // 그 사이 탭을 다시 그렸을 수 있다
  if (now) { now.disabled = false; now.textContent = t('s4.dl_pdf_file'); }
  if (err) say(`<div class="notice warn">⚠️ <span>${pdfErrorText(err, lang)}</span></div>`);
}
function bindReportPdf() { const b = $('#dlPdfFile'); if (b) b.addEventListener('click', downloadReportPdf); }

/* =========================================================================
   결과 상담 챗봇 — 답변 근거는 서버가 이 환자의 판정 결과로 고정한다.
   ========================================================================= */
function renderChat(body) {
  const c = S.chat;
  const bubbles = c.messages.map(m => `
    <div class="chat-msg ${m.role}">
      <div class="chat-who">${m.role === 'user' ? t('chat.you') : t('chat.bot')}</div>
      <div class="chat-bubble">${m.role === 'user' ? esc(m.content) : mdLite(m.content)}</div>
      ${m.role === 'assistant' ? chatTrNote(m) + knowledgeSources(m.sources) : ''}
    </div>`).join('');
  const sugg = (c.suggestions || []).map((sg, i) =>
    `<button type="button" class="chip-opt" data-sg="${i}">${esc(sg.text)}</button>`).join('');
  body.innerHTML = `<div class="card soft chat-panel">
      <p class="q-help" style="margin-bottom:10px">${t('chat.intro')}</p>
      ${c.hasKey === false ? `<div class="notice warn" style="margin-bottom:10px">${t('chat.nokey')}</div>` : ''}
      ${sugg && c.sugState && c.sugState !== 'ok' && c.sugLang === I18N.getLang() ? `<div class="notice warn" id="chatTrNotice" data-tr="${c.sugState}" style="margin-bottom:10px">${t('chat.tr_notice', { target: esc(langName(c.sugLang)) })}</div>` : ''}
      ${sugg ? `<div class="chat-sugg"><div class="chat-sugg-t">${t('chat.suggested')}</div><div class="chips">${sugg}</div></div>` : ''}
      <div class="chat-log" id="chatLog" aria-live="polite">${bubbles}
        ${c.busy ? `<div class="chat-msg assistant"><div class="chat-who">${t('chat.bot')}</div><div class="chat-bubble"><span class="spinner"></span> ${t('chat.thinking')}</div></div>` : ''}
      </div>
      ${c.full ? `<div class="notice info" style="margin-top:10px">${esc(t('err.chat_full'))}</div>` : ''}
      ${c.error ? `<div class="notice warn" id="chatErr" role="alert" style="margin-top:10px">⚠️ <span>${esc(c.error)}</span></div>` : ''}
      <div class="chat-input">
        <input class="input" id="chatQ" placeholder="${t('chat.placeholder')}" value="${esc(c.draft || '')}" ${c.error ? 'aria-describedby="chatErr"' : ''} ${c.busy ? 'disabled' : ''} />
        <button class="btn primary sm" id="chatSend" ${c.busy ? 'disabled' : ''}>${t('chat.send')}</button>
      </div>
      <div class="chat-foot">
        <span>${t('app.disclaimer')}</span>
        ${c.messages.length ? `<button class="btn subtle sm" id="chatReset">${t('chat.reset')}</button>` : ''}
      </div>
    </div>`;

  const log = $('#chatLog'); if (log) log.scrollTop = log.scrollHeight;
  const send = () => {
    const inp = $('#chatQ'); const v = (inp.value || '').trim();
    if (!v || c.busy) return;
    if (v.length > CHAT_MAX_CHARS) {   // 서버가 422 로 거절할 길이 — 보내지 않고, 입력은 그대로 둔 채 알린다
      c.error = t('chat.too_long', { n: CHAT_MAX_CHARS, len: v.length }); c.draft = v; renderChat(body);
      const again = $('#chatQ'); if (again) again.focus();
      return;
    }
    c.error = null; c.draft = ''; askChat(v);
  };
  $('#chatQ').addEventListener('input', e => { c.draft = e.target.value; });
  $('#chatSend').addEventListener('click', send);
  $('#chatQ').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); send(); } });
  const rst = $('#chatReset');
  if (rst) rst.addEventListener('click', () => { c.messages = []; c.error = null; renderChat(body); });
  body.querySelectorAll('[data-sg]').forEach(b => b.addEventListener('click', () => {
    const sg = (c.suggestions || [])[parseInt(b.dataset.sg)];
    if (!sg) return;
    if (sg.answer) {   // 서버가 판정 데이터에서 바로 만든 답 — API 호출 불필요
      c.messages.push({ role: 'user', content: sg.text });
      c.messages.push({ role: 'assistant', content: sg.answer, tr: I18N.answerState(c.sugLang, sg.answer, suggestionCounts(sg, c.sugTr)), trLang: c.sugLang });
      logChatTurn(sg.text, sg.answer);
      renderChat(body);
    } else { askChat(sg.text); }
  }));
  if (c.suggestions === null && !c.busy) askChat(null);   // 최초 진입: 추천 질문만 받아온다
}

// 화면에서 바로 답한 추천 질문도 세션의 상담 기록에 남긴다. 기다리지 않고 보내며, 실패(엔드포인트가 아직 없는
// 서버·세션 없음·네트워크 오류 포함)해도 상담은 그대로 이어진다.
function logChatTurn(question, answer) {
  const sid = S.sessionId; if (!sid) return;
  try {
    fetch(`/api/sessions/${encodeURIComponent(sid)}/chat/turn`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
      body: JSON.stringify({ question, answer, lang: I18N.getLang(), source: 'suggestion' }),
    }).then(r => (r.status === 429 ? r.json() : null)).then(d => {
      if (!d || !d.detail || d.detail.code !== 'chat_full' || S.chat.full) return;
      S.chat.full = true;   // 저장 한도 도달 — 상담은 이어지지만 기록되지 않는다고 한 번 알린다
      if (S.step === 4 && RESULT_TAB === 'chat') renderChat($('#tabBody'));
    }).catch(() => {});
  } catch (_) {}
}

// 일반 질환 지식(온톨로지)을 참고한 답변에는 출처를 밝힌다.
// 스냅샷 usage_rules 가 '검토 상태·원문 URL 표시'를 요구한다. 환자에게 내부 ID 를 그대로 읽히는
// 대신, 주제·항목·검토상태를 보여주고 원문(Wikipedia 문서)으로 링크한다.
function knowledgeSources(sources) {
  if (!sources || !sources.length) return '';
  const byTopic = Object.create(null);   // 주제 이름이 '__proto__' 여도 Object.prototype 에 쓰지 않는다
  sources.forEach(s => { (byTopic[s.topic] = byTopic[s.topic] || { url: s.url, items: [] }).items.push(s); });
  const groups = Object.keys(byTopic).map(topic => {
    const g = byTopic[topic];
    // 연동 가이드: 관계명·claim ID·evidence ID·원문 URL·검토 상태를 표시할 것.
    // 원문 인용을 함께 보여줘야 'based on symptoms' 같은 라벨의 맥락을 알 수 있다.
    const items = g.items.slice(0, 6).map(s => `
      <li>
        <span class="src-pred">${esc(s.predicate_ko)}</span> ${esc(s.label)}
        ${s.quote ? `<div class="src-quote">“${esc(s.quote)}”</div>` : ''}
        <div class="src-ids">${esc(s.review_status || '')}${s.claim_id ? ' · ' + esc(s.claim_id) : ''}${s.evidence_id ? ' · ' + esc(s.evidence_id) : ''}</div>
      </li>`).join('');
    // 링크는 http(s) 주소만 — esc 는 따옴표만 막고 javascript:·data: 주소는 그대로 둔다(누르면 앱 출처에서 실행). 그 밖은 주제 이름만 글자로
    const url = String(g.url || '').trim();
    const link = /^https?:\/\//i.test(url) ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(topic)}</a>` : esc(topic);
    const mapping = g.items[0] && g.items[0].mapping_state
      ? `<span class="src-map">${t('chat.src_mapping', { s: esc(g.items[0].mapping_state) })}</span>` : '';
    return `<div class="src-item">${link} ${mapping}<ul class="src-list">${items}</ul></div>`;
  }).join('');
  return `<details class="kb-src"><summary>${t('chat.src_summary', { n: sources.length })}</summary>
    ${groups}<div class="src-note">${t('chat.src_note')}</div></details>`;
}

// 화면 언어로 오지 않은 답변(전부 또는 일부가 한국어 원문)에 붙이는 표시
function chatTrNote(m) {
  if (!m.tr || m.tr === 'ok') return '';
  return `<div class="chat-tr" data-tr="${m.tr}">${t(`chat.tr_${m.tr}`, { target: esc(langName(m.trLang)), shown: esc(langName('ko')) })}</div>`;
}

// 마크다운 최소 렌더(굵게·줄바꿈·번호목록) — 답변은 서버 생성 텍스트다
function mdLite(txt) {
  const lines = esc(txt).split('\n');
  return lines.map(l => l.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')).join('<br/>');
}

async function askChat(question) {
  const c = S.chat; const body = $('#tabBody');
  if (question) c.messages.push({ role: 'user', content: question });
  c.busy = true; renderChat(body);
  const lang = I18N.getLang();
  try {
    // 판정이 발급한 세션 id 를 실어야 이번 차례가 그 세션의 상담 기록에 남는다(없으면 서버는 답만 하고 저장하지 않는다)
    // panel_key: 답(agnN)이 가리키는 항원 목록 — 서버가 지금 결과의 목록과 다르면 409 panel_changed 로 상담을 거절한다
    const r = await API.post('/api/chat', {
      ocr: S.ocr, screening: S.screening, answers: S.answers, lang, ui: UI_NAME, session_id: S.sessionId || undefined,
      panel_key: S.qPanel || undefined, messages: chatWindow(c.messages, CHAT_MAX_MESSAGES, CHAT_MAX_CHARS),
    });
    c.suggestions = lang === I18N.getLang() ? (r.suggestions || []) : null;   // 기다리는 사이 언어가 바뀌었으면 새 언어로 다시 받는다
    c.hasKey = !!r.has_api_key;
    // 추천 질문·준비된 답이 화면 언어로 왔는지. 질문마다 실려 온 번역 수 → 응답 전체의 번역 수(translation) → 문장에 남은 한글 순으로 판단한다
    const tr = r.translation || null;
    c.sugLang = lang; c.sugTr = tr;
    c.sugState = I18N.suggestionsState(lang, r.suggestions, tr);
    if (question) c.messages.push({ role: 'assistant', content: r.reply, sources: r.knowledge_sources || [], tr: I18N.answerState(lang, r.reply, tr), trLang: lang });
  } catch (e) {
    // 문진 뒤 항원 목록이 바뀌었다(409 panel_changed) — 문진을 다시 받으며 이 상담도 비운다. 다시 보낼 질문으로 되돌리지 않는다
    if (S.chat === c && panelConflict(e)) return;
    // 보내지 못한 질문은 대화에서 빼고 입력 칸에 되돌려 둔다 — 다시 누르기만 하면 된다(요청 과다 429 포함)
    if (question) {
      if (c.messages.length && c.messages[c.messages.length - 1].content === question) c.messages.pop();
      c.draft = question; c.error = I18N.errText(e) || t('chat.fail') + e.message;
    }
    c.suggestions = c.suggestions || [];
  } finally {
    c.busy = false;
    if (S.chat === c && S.step === 4 && RESULT_TAB === 'chat') renderChat($('#tabBody'));
  }
}

/* ---------------- 언어 전환 ----------------
   사전(web/i18n.js)에 있는 화면 문구는 바로 바뀐다. 서버가 만든 내용은 새 언어로 다시 받는다:
   스크리닝 선택지(health)·문진 문항(questionnaire)·추천 질문(chat)·결과 산출물(세션 저장분).
   답변·현재 문항·입력값은 코드로 들고 있으므로 그대로 남는다. */
let LANG_SEQ = 0;
async function changeLang(code) {
  I18N.setLang(code);
  const seq = ++LANG_SEQ;
  S.chat.suggestions = null;          // 추천 질문은 언어별로 만든다 — 상담 탭을 그릴 때 다시 받는다
  syncResultLang();                   // 결과가 있으면 그 언어의 저장분으로 바꾸거나 받아 오기 시작한다
  render();                           // 사전 기반 화면 문구는 즉시 반영
  await loadOptions();                // 스크리닝 칩 라벨
  if (seq !== LANG_SEQ) return;
  initEngine();
  if (S.step === 2) render();
  if (S.step === 3) reloadQuestionnaire();
}
// 문진 문항을 화면 언어로 다시 받는다(문진 화면에 있을 때, 또는 다른 언어로 받아 둔 문진으로 돌아올 때).
// S.answers·S.sub.q 는 코드라서 그대로다 — 같은 문항이 새 언어로 다시 그려진다.
async function reloadQuestionnaire() {
  const lang = I18N.getLang(); const q = S.questionnaire; const key = S.qKey;
  if (!q || S.qLang === lang || key !== panelKey(S.ocr)) return;   // 양성 목록이 바뀐 문진은 다시 받지 않는다 — syncProgress 가 버린다
  try {
    const res = await API.post('/api/questionnaire', { ocr: S.ocr, screening: S.screening, lang });
    // 그 사이 새 문진을 받았거나, 언어를 또 바꿨거나, 검사결과를 고쳤다(syncProgress 가 버린다)
    if (S.questionnaire !== q || I18N.getLang() !== lang || panelKey(S.ocr) !== key) return;
    // 답(agn0, agn1 …)은 그것을 받을 때의 항원 목록(S.qPanel)을 가리킨다. 서버가 지금 만든 목록의 표식이 다르면 같은 번호가 다른
    // 항원을 가리킨다 — 브라우저의 양성 목록(panelKey)이 같아도 서버와 판정이 어긋났을 수 있다. 번역본으로 갈아 끼우며 답을 남기면
    // 새 표식 아래에서 옛 답이 서버 검사를 통과한다(예: 땅콩 아나필락시스 답이 달걀에 붙는다). 409 panel_changed 와 같이 답·판정을
    // 버리고 받은 새 문진으로 다시 답하게 한다.
    const incoming = res.panel_key ?? (res.questionnaire && res.questionnaire.panel_key) ?? null;
    if (incoming !== (S.qPanel ?? null)) {
      setQuestionnaire(res, lang, key);
      goto(3);
      toast(t('q.panel_changed'));
      return;
    }
    S.questionnaire = res.questionnaire; S.assessments = res.assessments; S.qLang = lang; S.qState = I18N.questionnaireState(lang, res);
    if (S.step === 3) render();
  } catch (_) { if (S.questionnaire === q && I18N.getLang() === lang) toast(t('lang.q_fail')); }
}

/* ---------------- 카드뉴스 '내 실천 체크' — 앱 쪽 저장 ----------------
   카드뉴스 iframe 을 띄울 때 mountDeckBridge(iframe) 를 부른다. 보낸 창이 지금 화면의 카드뉴스 iframe 이고
   (event.source === iframe.contentWindow), 출처가 sandbox 의 불투명 출처("null")인 메시지만 받는다.
   상태는 세션별로 들고 있어, 탭을 옮기거나 언어를 바꿔 카드뉴스를 다시 띄워도 체크가 남는다(새 탐험을 시작하면 비운다). */
const DECK_CHECKS = new Map();   // 세션 id('' = 저장 세션 없음) → { shape, cards, checks }
let DECK_FRAME = null, DECK_BOUND = false;
function onDeckMessage(e) {
  const f = DECK_FRAME;
  if (!f || !f.isConnected || !f.contentWindow || e.source !== f.contentWindow || e.origin !== 'null') return;
  const m = DeckBridge.parse(e.data); if (!m) return;
  const key = S.sessionId || '';
  if (m.type === 'hello') {
    const store = DeckBridge.hello(DECK_CHECKS.get(key), m.cards);
    DECK_CHECKS.set(key, store);
    // 불투명 출처는 targetOrigin 으로 지정할 수 없다 — 받는 창을 위에서 확인했고, 싣는 것은 불리언뿐이다
    f.contentWindow.postMessage(DeckBridge.stateMessage(store), '*');
  } else if (m.type === 'set') {
    DeckBridge.set(DECK_CHECKS.get(key), m.id, m.on);
  }
}
function mountDeckBridge(iframe) {
  DECK_FRAME = iframe || null;
  if (!DECK_BOUND) { DECK_BOUND = true; window.addEventListener('message', onDeckMessage); }
}

if (typeof module === 'object' && module.exports) {
  module.exports = { AllergenSearch, LangSync, CHAT_MAX_MESSAGES, CHAT_MAX_CHARS, chatWindow, rowBlank, rowIsZero, reviewCounts,
    CATEGORIES, refineCategory, isControl, resultSummary, DeckBridge, isExclusiveOption, toggleMulti, suggestionCounts,
    panelKey, clearPairedName, classGrade, classInterp, deriveInterp, rowInterp, isPositive, rowUnresolved, rowNeedsCheck,
    condMetIn, pruneHiddenAnswers, whealMean, sptWheal, sptWhealMm, salineMm, offScaleUnit, boundUnit, effectiveUnit, classPolarity, boundConflictNoteHtml, sizeNoteHtml, sizeUnreadable, testControl, CONTROL_NAME_RES, shownAnswers, severeEvidence, dropHiddenAnswers, parseBound, boundStatus, BOUND_RE, classBoundConflict, serverPositive, serverStatus, rowFlagged, toggledInterp, pendingAcks };
}
