"""OCR 결과 검증 — 모델이 읽은 값을 규칙으로 다시 보고, 의심스러운 곳에 표시를 단다.

왜 필요한가 (2026-09-14 평가)
  글자 정확도는 높아도 임상적으로 중요한 오류가 남았다.
    - 영어 결과지 '.48' → 4.8 (10배), 막대 그래프 'Class 0/1' → class 1 (음성이 양성으로)
    - 촬영본에서 값이 이웃 행으로 밀림 (class 와 수치가 서로 안 맞게 됨)
    - 환자명 자리에 검사자 이름
  이런 오류는 모델을 바꿔도 0 이 되지 않는다. 그래서 값을 '고치지' 않고 **표시만** 한다 —
  무엇이 맞는지는 원본을 보는 사람이 정한다. 표시된 행은 확인 화면에서 강조되고,
  사용자가 확인하기 전에는 리포트를 만들지 않는다(확인 화면 필수화).

규칙은 결정론적이고 외부 호출이 없다. 같은 입력이면 같은 표시가 나온다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from models.schemas import (OCRResult, TestType, normalize_class_token, parse_bound, bound_status,
                            class_polarity, class_bound_conflict, parse_wheal_mean)

# ImmunoCAP / MAST 공통 class 경계(kU/L = IU/mL)
CLASS_BANDS = (0.35, 0.7, 3.5, 17.5, 50.0, 100.0)

# 사람이 읽는 표시 문구(ko). 코드는 프론트에서 번역 키로도 쓴다.
FLAG_TEXT_KO = {
    "class_value_mismatch": "class 와 수치가 서로 맞지 않아요(행이 밀렸거나 한쪽을 잘못 읽었을 수 있어요)",
    "lod_with_class": "'<' 미만 표기인데 class 가 1 이상이에요",
    "value_raw_mismatch": "인쇄된 값과 읽은 숫자가 달라요(소수점 확인)",
    "value_out_of_range": "수치가 흔한 범위를 벗어나요",
    "size_unparsed": "팽진 크기 표기를 해석하지 못했어요",
    "size_out_of_range": "팽진 크기가 비정상적으로 커요",
    "unmapped_name": "항원 이름을 목록에서 찾지 못했어요",
    "duplicate_allergen": "같은 항원이 두 번 나오고 값이 달라요",
    "double_read_mismatch": "두 번 읽은 값이 서로 달라요",
    "second_read_only": "두 번째 판독에서만 찾은 행이에요",
    "first_read_only": "두 번째 판독에서는 이 행을 찾지 못했어요",
    "interpretation_conflict": "적힌 판정(양성/음성)과 수치·class 가 서로 달라요 — 수치 기준으로 판정했어요",
    "name_conflict": "영문 이름과 한글 이름이 서로 다른 항원이에요 — 원본과 대조해 주세요",
    "bound_unparsed": "'<'·'>' 표기를 해석하지 못했어요 — 원본의 수치를 확인해 주세요",
    "size_value_mismatch": "팽진 크기 표기와 읽은 숫자가 달라요 — 크기 표기 기준으로 계산했어요",
}
_COMPARATOR = re.compile(r"^\s*(<=|>=|[<>≤≥＜＞≦≧])")


def names_conflict(english: Optional[str], korean: Optional[str], mapper=None) -> bool:
    """영문명과 한글명이 둘 다 목록에 있는데 서로 다른 항원인가('Peanut (f13)' + '호두').

    한쪽이라도 목록에 없으면 비교할 근거가 없다 — False."""
    if not (english or "").strip() or not (korean or "").strip():
        return False
    if mapper is None:
        from utils.allergen_mapper import get_allergen_mapper
        mapper = get_allergen_mapper()
    a, b = mapper.find_allergen(english.strip()), mapper.find_allergen(korean.strip())
    if a is None or b is None:
        return False
    return (getattr(a, "canonical_name", None) or getattr(a, "name", None)) != \
           (getattr(b, "canonical_name", None) or getattr(b, "name", None))
DOC_FLAG_TEXT_KO = {
    "missing_rows": "인쇄된 번호 중 빠진 행이 있어요",
    "patient_name_from_staff": "환자명이 검사자·의사 칸에서 읽혔을 수 있어요",
    "histamine_not_read": "히스타민(양성 대조) 크기를 읽지 못했어요 — 피부반응 판정 기준에 영향",
    "identity_confirm": "환자명·검사일은 원본과 대조해 주세요",
    "repeated_rows": "같은 행이 여러 번 되풀이됐어요 — 판독이 반복에 빠졌을 수 있으니 원본과 행 수를 대조해 주세요",
    "output_truncated": "판독이 중간에 끊겼어요 — 뒤쪽 행이 빠졌을 수 있으니 다시 읽거나 원본과 대조해 주세요",
}

# 되풀이 판정 기준: 한 항원이 3번 이상 나오거나, 되풀이된 행이 5행 이상이면서 전체의 20% 를 넘을 때.
# 결과 표와 요약 칸에 같은 항원이 한 번씩 더 인쇄되는 양식이 있어, 한두 번의 중복만으로는 표시하지 않는다.
REPEAT_MAX_PER_ROW = 3
REPEAT_MIN_ROWS = 5
REPEAT_MIN_RATIO = 0.2

_STAFF_LABEL = re.compile(r"검사자|보고자|판독|의사|담당|examiner|reported|physician|doctor|检验|审核|医生", re.I)
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:[x×X*]\s*(\d+(?:\.\d+)?))?\s*(?:mm)?\s*$")


def class_from_value(v: float) -> int:
    for i, edge in enumerate(CLASS_BANDS):
        if v < edge:
            return i
    return 6


def parse_printed_number(raw: Optional[str]) -> Optional[float]:
    """인쇄 문자열 → 숫자. 앞자리 0 없는 '.48'·쉼표 소수점 '0,48' 도 읽는다. '<' 표기는 숫자가 아니다."""
    if raw is None:
        return None
    t = str(raw).strip().replace(",", ".").replace(" ", "")
    if not t or t.startswith(("<", ">", "≤", "≥")):
        return None
    m = re.fullmatch(r"(\d*\.\d+|\d+(?:\.\d+)?)", t)
    return float(m.group(1)) if m else None


def _flag(row, code: str) -> None:
    flags = list(getattr(row, "review_flags", None) or [])
    if code not in flags:
        flags.append(code)
    row.review_flags = flags


def validate(ocr: OCRResult, raw_rows: Optional[List[Dict[str, Any]]] = None,
             raw_patient: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """행마다 review_flags 를 달고, 문서 단위 표시를 metadata['review'] 로 돌려준다(in-place)."""
    from utils.allergen_mapper import get_allergen_mapper
    mapper = get_allergen_mapper()
    tt = ocr.test_type
    doc: List[str] = []

    seen: Dict[str, Any] = {}
    key_counts: Dict[str, int] = {}
    for r in ocr.results:
        # 1) 항원 이름이 목록에 붙는가
        hit = mapper.find_allergen(r.allergen_name or "") if (r.allergen_name or "").strip() else None
        if hit is None and r.korean_name:
            hit = mapper.find_allergen(r.korean_name)
        if hit is None:
            _flag(r, "unmapped_name")
        # 두 이름이 서로 다른 항원 — 코드 조회가 어느 이름을 먼저 보느냐에 따라 다른 항원의 코드가 붙는다
        elif names_conflict(r.allergen_name, r.korean_name, mapper):
            _flag(r, "name_conflict")
        # 같은 항원이 두 번 — 병합 키(_row_key)로 본다. 성분 항원(rPru p 4)은 모항원(Peach)과 다른 행이다.
        key = _row_key(r, mapper)
        key_counts[key] = key_counts.get(key, 0) + 1
        prev = seen.get(key)
        if prev is not None and (prev.value, prev.size_text, str(prev.class_value)) != \
                (r.value, r.size_text, str(r.class_value)):
            _flag(prev, "duplicate_allergen")
            _flag(r, "duplicate_allergen")
        seen.setdefault(key, r)

        if tt == TestType.SPT:
            st = (r.size_text or "").strip()
            if st:
                m = _SIZE.match(st)
                if not m:
                    _flag(r, "size_unparsed")
                elif max(float(m.group(1)), float(m.group(2) or 0)) > 30:
                    _flag(r, "size_out_of_range")
            elif r.mean_mm is None and r.value is None and class_polarity(r.class_value) == "positive":
                # 크기 없이 class 칸에 등급('3+')만 있는 행 — 크기 칸의 '3+' 와 같다. 표시가 없으면 빈칸(반응 없음)으로
                # 읽혀 양성 등급이 음성이 된다(2026-12-12 5차 검토).
                _flag(r, "size_unparsed")
            continue

        # 2) MAST/UniCAP — class 와 수치가 서로 맞는가
        c = normalize_class_token(r.class_value)
        vt = (r.value_text or "").strip()
        if vt.startswith("<") and c is not None and c >= 1:
            _flag(r, "lod_with_class")
        # 반대 방향 — class 0 인데 '>100'(구간 전체가 양성). 행이 밀렸거나 한쪽을 잘못 읽었다.
        if c == 0 and bound_status(vt) == "positive":
            _flag(r, "class_value_mismatch")
        # 정성 class('P'/'N'·양성/음성)도 같은 규칙 — 숫자 등급이 아니라 위의 두 검사에 안 걸린다
        if c is None and class_bound_conflict(r.class_value, vt):
            _flag(r, "class_value_mismatch")
        # '>1e-3'·'>100 invalid' 처럼 비교 표기로 시작하는데 구간으로 못 읽은 것 — 판정 근거가 없다는 뜻이다
        if _COMPARATOR.match(vt) and parse_bound(vt) is None:
            _flag(r, "bound_unparsed")
        if r.value is not None:
            if r.value < 0 or r.value > 1000:
                _flag(r, "value_out_of_range")
            elif c is not None and c != class_from_value(r.value):
                _flag(r, "class_value_mismatch")

    # 3) 인쇄 문자열과 읽은 숫자 — 파서가 이미 인쇄 문자열을 우선했으면 여기서 다시 보지 않는다
    for r in ocr.results:
        if getattr(r, "value_raw_conflict", False):
            _flag(r, "value_raw_mismatch")

    # 4) 빠진 행 — 인쇄된 번호가 있으면 연속성을 본다
    nums = sorted({int(n) for n in (getattr(r, "printed_no", None) for r in ocr.results)
                   if n is not None and str(n).strip().isdigit()})
    missing: List[int] = []
    if len(nums) >= 5:
        full = set(range(nums[0], nums[-1] + 1))
        missing = sorted(full - set(nums))
        # SPT 대조액(히스타민·식염수)처럼 번호 없이 끼는 행은 없으니, 빠진 번호는 곧 빠진 행이다
        if missing:
            doc.append("missing_rows")

    # 4-1) 되풀이 — 값이 같은 중복은 위의 duplicate_allergen(값이 다를 때만)에 안 걸린다.
    #       모델이 같은 행을 되풀이해 지어내면(2026-12-12 실측: 3행 요약 페이지 → 62행) 표시 없이 통과했다.
    repeated = sum(n - 1 for n in key_counts.values() if n > 1)
    total = len(ocr.results)
    if any(n >= REPEAT_MAX_PER_ROW for n in key_counts.values()) or \
            (repeated >= REPEAT_MIN_ROWS and total and repeated / total > REPEAT_MIN_RATIO):
        doc.append("repeated_rows")

    # 4-2) 잘린 판독 — 출력 한도에서 끊겼거나 잘린 JSON 에서 앞부분만 건진 경우(_read_once 가 표시)
    md_in = ocr.metadata or {}
    if md_in.get("truncated") or md_in.get("truncated_second"):
        doc.append("output_truncated")

    # 5) 환자명 출처
    label = (raw_patient or {}).get("name_label") if raw_patient else None
    if label and _STAFF_LABEL.search(str(label)):
        doc.append("patient_name_from_staff")
    if ocr.patient and (ocr.patient.name or ocr.patient.test_date):
        doc.append("identity_confirm")

    if tt == TestType.SPT and getattr(ocr.patient, "histamine_mean_mm", None) is None:
        doc.append("histamine_not_read")

    flagged = [r for r in ocr.results if getattr(r, "review_flags", None)]
    review = {
        "flagged_rows": len(flagged),
        "doc_flags": doc,
        "missing_row_numbers": missing[:30],
        "repeated_row_count": repeated,
        "flag_text_ko": {**FLAG_TEXT_KO, **DOC_FLAG_TEXT_KO},
        # 확인이 필요한가 — 표시된 행이 있거나, 문서 단위 문제가 있으면
        "needs_review": bool(flagged) or any(d for d in doc if d != "identity_confirm"),
    }
    md = dict(ocr.metadata or {})
    md["review"] = review
    ocr.metadata = md
    return review


# ---------------------------------------------------------------------------
# 두 번 읽기 비교
# ---------------------------------------------------------------------------
_ROMAN = {"Ⅰ": " I", "Ⅱ": " II", "Ⅲ": " III", "Ⅳ": " IV", "Ⅴ": " V"}   # 앞 공백: 'mixtureⅡ' 도 낱말로 떨어지게
_CODE_TOKEN = re.compile(r"^(?:[a-z]{1,3}\d{1,4}[a-z]?|fx)$")
_HAS_LATIN = re.compile(r"[A-Za-z]{2}")


_COMPONENT = re.compile(r"^\s*[rn][A-Z][a-z]{2}")       # rAra h 2, nGal d 1 — 성분 항원 명명법
# 코드를 지우고 나면 서로 구분이 안 되는 일반 낱말 — 'Grass mix (gx1)' / 'Grass mix (gx2)' 는 코드가 곧 이름이다
_GENERIC = {"mix", "mixture", "grass", "tree", "weed", "mould", "mold", "food", "pollen", "mite", "animal",
            "hair", "dander", "epithelium", "nut", "fish", "fruit", "vegetable", "meat", "i", "ii", "iii", "iv", "v"}


def _latin_tokens(name: Optional[str]) -> List[str]:
    """영문·숫자 낱말(원래 대소문자). 로마숫자 글꼴(Ⅱ→II)을 통일하고 코드 낱말(f244, T2, FX)은 뺀다.

    예외 — 코드를 남기는 경우: 성분 항원('rAra h2' 처럼 붙여 쓴 h2 는 코드가 아니라 성분 번호)과,
    코드를 빼면 일반 낱말만 남는 이름('Grass mix (gx1)' 와 '(gx2)' 는 코드로만 구분된다).
    """
    s = name or ""
    for k, v in _ROMAN.items():
        s = s.replace(k, v)
    if _COMPONENT.match(s):
        # 성분 표기만('rAra h 2' / 'rAra h2' / 'rAra h 2, (Peanut) (땅콩 성분 h2)' 모두 → r ara h 2) — 괄호 앞 부분을
        # 글자/숫자 경계로 나눈다. 모항원·한글은 키에 안 들어간다
        head = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", s.split("(")[0])
        return re.findall(r"[A-Za-z0-9]+", head)
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.'\-]*", s)
    kept = [w for w in words if not _CODE_TOKEN.match(w.lower())]
    if kept and all(w.lower().strip(".'-") in _GENERIC for w in kept):
        return words
    return kept


def name_core(name: Optional[str]) -> str:
    """병합·중복 비교용 이름 정규화 — 코드(f244, T2)·괄호 안 한글·mix* 표시·로마숫자 글꼴·낱말 순서 차이를 지운다.

    실제 결과지 29장 평가(2026-10-09)에서 두 번 읽기 병합이 같은 항원을 'Cucumber (f244)' 와
    'Cucumber (f244) (오이)' 처럼 다른 표기로 받아 중복 행을 만들었다(정밀도 91.5%, 중복 130행).
    영문이 있으면 영문 낱말만(코드 제외, 알파벳순) 이어 붙이고, 영문이 없으면 한글만 남긴다 —
    '플라타너스 (Sycamore)' 와 'Sycamore (플라타너스)', 'Ragweed, short' 와 'Short ragweed' 가 같은 키가 된다.
    성분 항원의 숫자(rAra h 2 / h 8)는 남긴다.
    """
    words = sorted(w.lower().replace(".", "").replace("'", "") for w in _latin_tokens(name))
    if sum(len(w) for w in words if w.isalpha()) >= 3:
        return "".join(words)
    return re.sub(r"\W+", "", re.sub(r"\([^)]*\)", " ", name or "")).lower()


def _row_key(r, mapper) -> str:
    """두 판독·중복 비교용 행 키.

    영문명이 인쇄돼 있으면 **레지스트리 매퍼를 쓰지 않는다** — 매퍼는 다운스트림 분류용이라 별칭·부분
    문자열로 서로 다른 인쇄 행을 한 항원으로 접는다(Wasp↔Yellow jacket, 'Lamb meat'→'양고기'→Sheep,
    'Ragweed, false'→'돼지풀'→Ragweed, 'rPru p 4 (Peach)'→Peach). 그러면 두 번째 판독이 복구한 양성 행이
    다른 항원의 '다른 판독값'으로 붙는다(2026-10-09 리뷰에서 재현). 한 결과지 안에서 인쇄된 영문명은 서로
    다르므로 영문 낱말만으로 키를 만든다. 한글만 인쇄된 행은 레지스트리 한글명으로 정규화한다.
    """
    name = (r.allergen_name or "").strip()
    if _HAS_LATIN.search(name):
        core = name_core(name)
        if core:
            return core
    for cand in (name, (r.korean_name or "").strip()):
        if cand:
            hit = mapper.find_allergen(cand)
            if hit is not None:
                return name_core(hit.canonical_name) or hit.canonical_name.lower()
    return name_core(name) or re.sub(r"\W+", "", (r.korean_name or "").lower())


def _reading(r, tt) -> tuple:
    """두 판독을 비교할 값 — 표기 차이(0.4 vs 0.40, '4.5x3' vs '4.5 x 3')는 같은 것으로 본다."""
    if tt == TestType.SPT:
        st = (r.size_text or "").lower().replace(" ", "").replace("×", "x").replace("*", "x").replace("mm", "")
        # 크기 표기가 없고 숫자(mean_mm/value)만 있는 판독도 비교한다 — 예전에는 둘 다 ('size','') 가 되어
        # 0mm 와 6mm 가 '일치'였다(2026-12-12 검토). 표기가 있으면 표기가 곧 값이므로 숫자는 넣지 않는다.
        # 표기가 풀리지 않을 때('5/3')도 숫자를 본다 — 표기만 같고 숫자가 다른 두 판독이 '일치'가 된다.
        # 풀리는지는 판정이 쓰는 원문으로 본다 — 여기서 다듬은 글자('5 MM' → '5')로 보면 판정은 못 읽은 표기를
        # 읽은 것으로 쳐서 숫자가 다른 두 판독이 '일치'가 된다(4차 검토).
        num = verdict = None
        if not st or parse_wheal_mean(r.size_text) is None:
            raw = r.mean_mm if r.mean_mm is not None else r.value
            # 소수 둘째 자리까지 본다 — 첫째 자리로 줄이면 2.99(확인 필요)와 3.01(양성)이 같은 판독이 된다
            num = round(float(raw), 2) if raw is not None else None
            if st or num is None:
                # 풀리지 않는 표기('3+'·'5 MM')는 옆의 숫자가 인쇄된 값이 아니다. 적힌 판정도 결과의 일부이므로
                # 판정이 반대면 다른 판독이다(숫자가 같아도). 크기도 숫자도 없이 class 등급만 있는 행도 같다.
                verdict = (getattr(r.interpretation, "value", r.interpretation), class_polarity(r.class_value))
        return ("size", st, num, verdict)
    vt = (r.value_text or "").strip().replace(" ", "")
    # '<0.15' 와 '<0.35' 는 같은 판독으로 보되(둘 다 경계 미만), '≥100' 과 '≤0.10' 은 다르다 —
    # 예전에는 '<' 로 시작하는지만 봐서 둘 다 (False, None, None) 로 '일치'였다.
    # 양성 쪽 구간은 한계값도 본다 — '>0.35' 와 '≥100' 은 둘 다 양성이지만 등급이 다르다(2026-12-12 3차 검토).
    b = parse_bound(vt)
    status = bound_status(vt) if b else None
    lod = (b[0][0], status, b[1] if status != "negative" else None) if b else vt.startswith("<")
    v = None if lod or r.value is None else round(float(r.value), 2)
    cls = normalize_class_token(r.class_value)
    if cls is None and r.class_value not in (None, ""):
        # 정성 class('P'/'N'·'양성')는 숫자 등급이 아니어서 None 이 된다 — 극성은 따로 비교한다
        cls = {"positive": "P", "negative": "N"}.get(class_polarity(r.class_value))
    return ("sige", lod, v, cls)


def _describe(r, tt) -> str:
    if tt == TestType.SPT:
        if r.size_text:
            return r.size_text
        mm = r.mean_mm if r.mean_mm is not None else r.value
        return f"{mm:g} mm" if mm else "반응 없음"
    val = r.value_text or (f"{r.value:g}" if r.value is not None else "-")
    cls = f", class {r.class_value}" if r.class_value not in (None, "") else ""
    return f"{val}{cls}"


def merge_double_read(first: OCRResult, second: OCRResult) -> Dict[str, Any]:
    """첫 판독(전체 이미지)을 기준으로 두 번째 판독(위·아래 절반 확대본)과 행마다 비교한다.

    - 둘 다 있는데 값이 다르면 double_read_mismatch — 어느 쪽이 맞는지 정하지 않고, 다른 판독값을
      note 에 남겨 확인 화면에서 원본과 대조하게 한다.
    - 두 번째에만 있는 행은 추가하고 second_read_only 로 표시한다(첫 판독이 빠뜨린 행 복구).
    - 첫 번째에만 있는 행은, 두 번째 판독이 충분히 읽었을 때만(80% 이상) first_read_only 로 표시한다.
    """
    from utils.allergen_mapper import get_allergen_mapper
    mapper = get_allergen_mapper()
    tt = first.test_type
    a = {}
    for r in first.results:
        a.setdefault(_row_key(r, mapper), r)
    b = {}
    for r in second.results:
        b.setdefault(_row_key(r, mapper), r)
    stats = {"both": 0, "mismatch": 0, "added": 0, "first_only": 0}
    for k, ra in a.items():
        rb = b.get(k)
        if rb is None:
            continue
        stats["both"] += 1
        if _reading(ra, tt) != _reading(rb, tt):
            stats["mismatch"] += 1
            _flag(ra, "double_read_mismatch")
            note = f"다른 판독: {_describe(rb, tt)}"
            ra.note = f"{ra.note} · {note}" if ra.note else note
    b_cover = len(set(a) & set(b)) / max(1, len(a))
    for k, ra in a.items():
        if k not in b and b_cover >= 0.8:
            stats["first_only"] += 1
            _flag(ra, "first_read_only")
    next_index = max([r.index for r in first.results] or [0]) + 1
    for k, rb in b.items():
        if k in a:
            continue
        rb.index = next_index
        next_index += 1
        _flag(rb, "second_read_only")
        first.results.append(rb)
        stats["added"] += 1
    # 환자 정보가 첫 판독에 비어 있으면 두 번째에서 채운다(값이 다르면 문서 표시)
    for fld in ("name", "age", "gender", "test_date", "report_date", "facility"):
        va, vb = getattr(first.patient, fld, None), getattr(second.patient, fld, None)
        if va in (None, "") and vb not in (None, ""):
            setattr(first.patient, fld, vb)
        elif va not in (None, "") and vb not in (None, "") and str(va) != str(vb):
            stats.setdefault("patient_mismatch", []).append(fld)
    if first.test_type == TestType.SPT and getattr(first.patient, "histamine_mean_mm", None) is None:
        first.patient.histamine_mean_mm = getattr(second.patient, "histamine_mean_mm", None)
    return stats
