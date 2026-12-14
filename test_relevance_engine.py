"""
Relevance/Screening 엔진 회귀 테스트 (streamlit/openai 불필요)

실행: python test_relevance_engine.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from models.schemas import (
    OCRResult, PatientInfo, AllergenResult, TestType, InterpretationType,
    AllergenCategory, ScreeningProfile, SymptomSeasonPattern, ClinicalRelevance,
)
from services.knowledge_service import get_knowledge_service, normalize_category
from services.relevance_service import (
    get_relevance_service, Q_EXPOSED, Q_SYMPTOM, Q_REPRODUCIBLE,
)
from services.screening_service import get_screening_service


def _mast(name, ko, value, cls, cat, interp=InterpretationType.POSITIVE, idx=1):
    return AllergenResult(index=idx, raw_text=name, allergen_name=name, korean_name=ko,
                          value=value, unit="kU/L", category=cat,
                          interpretation=interp, class_value=cls)


def build_case():
    return OCRResult(
        test_type=TestType.MAST,
        patient=PatientInfo(name="테스트", age=30, gender="F", test_date="2026-06-01"),
        results=[
            _mast("Dermatophagoides farinae", "미국집먼지진드기", 30.0, 4, AllergenCategory.MITE, idx=1),
            _mast("Japanese hop pollen", "환삼덩굴 꽃가루", 8.0, 3, AllergenCategory.POLLEN, idx=2),
            _mast("Cat dander", "고양이 비듬", 1.5, 2, AllergenCategory.ANIMAL, idx=3),
            _mast("Birch pollen", "자작나무 꽃가루", 2.0, 2, AllergenCategory.POLLEN, idx=4),
            _mast("Dog dander", "개 비듬", 0.1, 0, AllergenCategory.ANIMAL,
                  interp=InterpretationType.NEGATIVE, idx=5),
        ],
    )


def test_knowledge_base_loaded():
    ks = get_knowledge_service()
    assert ks.stats()["total"] >= 10, "지식베이스가 비어 있습니다"
    assert ks.get_rubric().get("principles_ko"), "감별 rubric이 없습니다"
    # 카테고리 정규화
    assert normalize_category("Pollen") in ("pollen_tree", "pollen_grass", "pollen_weed")
    assert normalize_category("Mite") == "mite"
    print("✓ knowledge base loaded & rubric present")


def test_only_positive_assessed():
    rs = get_relevance_service()
    res = rs.build_assessments(build_case(), None)
    names = [a.allergen_name for a in res.assessments]
    assert "Dog dander" not in names, "음성 알러젠이 포함됨"
    assert len(res.assessments) == 4, f"양성 4개여야 하는데 {len(res.assessments)}개"
    print("✓ only positive allergens assessed")


def test_strength():
    rs = get_relevance_service()
    assert rs.compute_strength(TestType.MAST, None, None, 4) == "strong"
    assert rs.compute_strength(TestType.MAST, None, None, 2) == "moderate"
    assert rs.compute_strength(TestType.MAST, None, 1.0, None) == "weak"
    assert rs.compute_strength(TestType.SPT, 9.0, None, None) == "strong"
    assert rs.compute_strength(TestType.MAST, None, 0.1, 0) is None
    print("✓ sensitization strength calculation")


def test_classification_logic():
    rs = get_relevance_service()
    res = rs.build_assessments(build_case(), None)
    by_name = {a.allergen_name: a for a in res.assessments}

    # 진드기: 노출+증상+재현 → clinically_relevant
    by_name["Dermatophagoides farinae"].answers = {Q_EXPOSED: "yes", Q_SYMPTOM: "yes", Q_REPRODUCIBLE: "yes"}
    # 고양이: 노출했지만 증상 없음 → sensitized_only
    by_name["Cat dander"].answers = {Q_EXPOSED: "yes", Q_SYMPTOM: "no", Q_REPRODUCIBLE: "no"}
    # 자작나무: 노출 경험 없음 → indeterminate
    by_name["Birch pollen"].answers = {Q_EXPOSED: "no", Q_SYMPTOM: "unsure", Q_REPRODUCIBLE: "unsure"}
    # 환삼덩굴: 증상 있음 → clinically_relevant
    by_name["Japanese hop pollen"].answers = {Q_EXPOSED: "yes", Q_SYMPTOM: "yes", Q_REPRODUCIBLE: "unsure"}

    rs.classify_all(res)
    assert by_name["Dermatophagoides farinae"].relevance == ClinicalRelevance.CLINICALLY_RELEVANT
    assert by_name["Cat dander"].relevance == ClinicalRelevance.SENSITIZED_ONLY
    assert by_name["Birch pollen"].relevance == ClinicalRelevance.INDETERMINATE
    assert by_name["Japanese hop pollen"].relevance == ClinicalRelevance.CLINICALLY_RELEVANT
    for a in res.assessments:
        assert a.rationale_ko, f"근거 문구 없음: {a.allergen_name}"
    print("✓ classification: relevant / sensitized-only / indeterminate")


def test_season_overlap_autosuggest():
    """봄 악화 환자 + 봄 나무꽃가루 → season_overlap True & 증상악화 자동제안 yes"""
    rs = get_relevance_service()
    screening = ScreeningProfile(season_pattern=SymptomSeasonPattern.SEASONAL, worse_months=[3, 4, 5])
    res = rs.build_assessments(build_case(), screening)
    birch = next(a for a in res.assessments if a.allergen_name == "Birch pollen")
    assert birch.season_overlap is True, "봄 겹침이 감지되지 않음"
    assert birch.answers.get(Q_SYMPTOM) == "yes", "시즌 일치 자동제안이 되지 않음"
    print("✓ season overlap auto-suggestion from screening")


def test_screening_antihistamine_flag():
    sc = get_screening_service()
    prof = ScreeningProfile(current_medications=["antihistamine"], antihistamine_recent=True)
    summ = sc.summarize(prof)
    assert any("항히스타민" in f for f in summ["flags"]), "항히스타민제 주의 플래그 없음"
    print("✓ screening antihistamine SPT-false-negative flag")


def test_unicap_pipeline():
    """UniCAP(ImmunoCAP) 결과가 MAST 와 동일하게 특이 IgE(kU/L)로 해석되는지"""
    from models.schemas import determine_interpretation
    from services.fhir_service import FHIRService
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.UNICAP,
        patient=PatientInfo(name="유니캡", age=28, gender="M", test_date="2026-06-10"),
        results=[
            AllergenResult(index=1, raw_text="Der f 3.52", allergen_name="Dermatophagoides farinae",
                           korean_name="집먼지진드기", value=3.52, unit="kU/L", class_value=3),
            AllergenResult(index=2, raw_text="Cat 0.12", allergen_name="Cat dander",
                           korean_name="고양이", value=0.12, unit="kU/L", class_value=0),
        ],
    )
    # 양성 판정: ≥0.35 kU/L
    assert determine_interpretation(TestType.UNICAP, value=3.52) == InterpretationType.POSITIVE
    assert determine_interpretation(TestType.UNICAP, value=0.12) == InterpretationType.NEGATIVE
    # 양성만 평가 대상
    res = rs.build_assessments(ocr, None)
    names = [a.allergen_name for a in res.assessments]
    assert names == ["Dermatophagoides farinae"], f"UniCAP 양성 필터 실패: {names}"
    assert res.assessments[0].test_unit == "kU/L"
    assert rs.compute_strength(TestType.UNICAP, None, 3.52, 3) == "moderate"
    # FHIR: 특이 IgE 코드 + kU/L
    obs = FHIRService().create_observation(ocr.results[0], patient_id="p1",
                                           test_type=TestType.UNICAP, test_date="2026-06-10")
    # 검증된 SCTID: 397691009 Allergen specific IgE antibody measurement, quantitative (구 165967004 는 미존재 코드)
    assert obs["code"]["coding"][0]["code"] == "397691009"
    assert obs["valueQuantity"]["unit"] == "kU/L"
    print("✓ UniCAP handled as specific-IgE (parse/positivity/strength/FHIR)")


def test_ocr_parsing_large_mast_panel():
    """대형 다열 MAST 패널 파싱: Total IgE 제외, Class 기반 양성판정, 단위 보존, 잘린 응답 복구"""
    import json as _json
    from services.ocr_service import OCRService
    from services.relevance_service import RelevanceService
    from utils.allergen_mapper import get_allergen_mapper
    svc = OCRService.__new__(OCRService)
    svc.allergen_mapper = get_allergen_mapper()

    rows = [
        {"index": 1, "allergen_name": "Total IgE (총 IgE)", "class": None, "value": 100, "unit": "IU/ml"},
        {"index": 2, "allergen_name": "D. pteronyssinus (진드기 Dp)", "class": 3, "value": 15.12, "unit": "IU/ml"},
        {"index": 3, "allergen_name": "D. farinae (진드기 Df)", "class": 0, "value": 0.21, "unit": "IU/ml"},
        {"index": 21, "allergen_name": "House dust (집먼지)", "class": 2, "value": 1.50, "unit": "IU/ml"},
        {"index": 42, "allergen_name": "Peanut (땅콩)", "class": 2, "value": 3.40, "unit": "IU/ml"},
        {"index": 61, "allergen_name": "Mushroom (버섯)", "class": 1, "value": 0.62, "unit": "IU/ml"},
        {"index": 62, "allergen_name": "Candida albicans (칸디다곰팡이)", "class": 4, "value": 22.25, "unit": "IU/ml"},
    ]
    full = _json.dumps({"test_type": "MAST", "patient": {}, "results": rows}, ensure_ascii=False)

    res = svc._parse_ocr_result(svc._extract_json(full))
    assert res.test_type == TestType.MAST
    assert all("total ige" not in r.allergen_name.lower() for r in res.results), "Total IgE 미제외"
    assert res.results[0].unit == "IU/ml", "단위(IU/ml) 보존 실패"
    pos = [r for r in res.results if RelevanceService._is_positive(r, res.test_type)]
    assert len(pos) == 5, f"Class 기반 양성 5개 기대, 실제 {len(pos)}"

    # 잘린 응답 → SPT 빈 결과가 아니라 완성 행 복구 + MAST 유지
    cut = full[: full.find("Peanut") - 20]
    res2 = svc._parse_ocr_result(svc._extract_json(cut))
    assert res2.test_type == TestType.MAST, "잘린 응답에서 test_type이 SPT로 유실됨"
    assert len(res2.results) >= 2, "잘린 응답 복구 실패"
    print("✓ OCR: large multi-column MAST panel (Total IgE 제외·Class 양성·단위보존·truncation 복구)")


def test_questionnaire_engine():
    """적응형 문진 생성 + 그룹 답변 기반 판정 검증"""
    from services.questionnaire_service import (
        get_questionnaire_engine, Q_PATTERN, Q_SEASONS, Q_INDOOR_TIMING,
        Q_MITE_DUST, QP_POLLEN, QP_ANIMAL_CONTACT, QP_ANIMAL_WORSE, QP_FOOD_SYMPTOMS,
        Q_OAS, Q_FOOD_SYSTEMIC,
    )
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST,
        patient=PatientInfo(name="문진", test_date="2026-06-01"),
        results=[
            _mast("Dermatophagoides farinae", "미국집먼지진드기", 20.0, 4, AllergenCategory.MITE, idx=1),
            _mast("Birch pollen", "자작나무 꽃가루", 6.0, 3, AllergenCategory.POLLEN, idx=2),
            _mast("Cat dander", "고양이 비듬", 1.5, 2, AllergenCategory.ANIMAL, idx=3),
            _mast("Peanut", "땅콩", 2.0, 2, AllergenCategory.FOOD, idx=4),
        ],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    q = eng.build(res, None)

    # 섹션이 카테고리별로 생성되고, 알러젠마다 3문항 반복이 아님
    sec_ids = [s["id"] for s in q["sections"]]
    assert "pattern" in sec_ids and "pollen" in sec_ids and "indoor" in sec_ids
    assert "animal" in sec_ids and "food" in sec_ids
    # 꽃가루는 시즌 그룹당 1문항 (알러젠 수와 무관) — severity 후속 문항은 제외하고 카운트
    from services.questionnaire_service import QP_POLLEN, QP_SEVERITY
    pollen_sec = next(s for s in q["sections"] if s["id"] == "pollen")
    season_qs = [qq for qq in pollen_sec["questions"] if qq["id"].startswith(QP_POLLEN)]
    assert len(season_qs) == 1, "나무꽃가루 1종이면 봄 시즌 1문항이어야 함"
    # severity 후속 문항이 reveal 조건과 함께 존재
    sev_qs = [qq for qq in pollen_sec["questions"] if qq["id"].startswith(QP_SEVERITY)]
    assert len(sev_qs) == 1 and sev_qs[0].get("reveal_if"), "시즌 증상 있음 → 중증도 후속 문항 필요"

    # 판정: 진드기(아침+먼지 yes)→relevant, 자작(봄 no)→sensitized,
    #       고양이(접촉 yes/악화 no)→sensitized, 땅콩(섭취 no)→sensitized
    answers = {
        Q_PATTERN: "perennial",
        Q_SEASONS: [],
        QP_POLLEN + "spring_tree": "no",
        Q_INDOOR_TIMING: "yes",
        Q_MITE_DUST: "yes",
        QP_ANIMAL_CONTACT + "agn2": "yes",
        QP_ANIMAL_WORSE + "agn2": "no",
        QP_FOOD_SYMPTOMS + "agn3": ["none"],  # 땅콩 문제없이 섭취 → 감작만
        Q_OAS: "no", Q_FOOD_SYSTEMIC: "no",
    }
    eng.classify(res, answers, None)
    by = {a.allergen_name: a.relevance for a in res.assessments}
    assert by["Dermatophagoides farinae"] == ClinicalRelevance.CLINICALLY_RELEVANT
    assert by["Birch pollen"] == ClinicalRelevance.SENSITIZED_ONLY
    assert by["Cat dander"] == ClinicalRelevance.SENSITIZED_ONLY
    assert by["Peanut"] == ClinicalRelevance.SENSITIZED_ONLY
    for a in res.assessments:
        assert a.rationale_ko, f"근거 문구 없음: {a.allergen_name}"
    print("✓ adaptive questionnaire build + grouped-answer classification")


def test_shellfish_and_mite_tropomyosin():
    """갑각류 양방향 감별 + 진드기↔갑각류 트로포마이오신 교차반응(성분 엔진, P3)"""
    from services.questionnaire_service import (
        get_questionnaire_engine, Q_PATTERN, Q_INDOOR_TIMING, Q_MITE_DUST,
        QP_SHELLFISH, QP_CROSSREACT,
    )
    from services.crossreactivity_service import get_crossreactivity_service
    rs = get_relevance_service()
    eng = get_questionnaire_engine()

    # (a) 새우 강양성이지만 잘 먹음 → 감작만 (reverse scenario)
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="새우"),
                    results=[_mast("Shrimp", "새우", 25.0, 4, AllergenCategory.FOOD, idx=1)])
    res = rs.build_assessments(ocr, None)
    q = eng.build(res, None)
    fq = [x["id"] for s in q["sections"] if s["id"] == "food" for x in s["questions"]]
    assert any(x.startswith("shellfish_react__") for x in fq), "갑각류 섭취반응 질문 없음"
    eng.classify(res, {QP_SHELLFISH + "agn0": "none"}, None)
    assert res.assessments[0].relevance == ClinicalRelevance.SENSITIZED_ONLY, "강양성+무증상은 감작만이어야"

    if not get_crossreactivity_service().has_data():
        print("✓ shellfish bidirectional (교차반응 성분엔진 스킵 — 레지스트리 미생성)")
        return
    # (b) 진드기 양성, 갑각류 미검사 → 성분(tropomyosin) 기반 갑각류 교차반응 질문 생성(데이터 파생)
    ocr2 = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="진드기"),
                     results=[_mast("Dermatophagoides farinae", "집먼지진드기", 20.0, 4, AllergenCategory.MITE, idx=1)])
    res2 = rs.build_assessments(ocr2, None)
    q2 = eng.build(res2, None)
    crossq = [x for s in q2["sections"] if s["id"] == "food"
              for x in s["questions"] if x["id"].startswith(QP_CROSSREACT)]
    assert crossq, "진드기 양성 시 성분기반 갑각류 교차반응 질문이 있어야"
    opts = [o["value"] for o in crossq[0]["options"]]
    assert any(v in opts for v in ("Shrimp", "Crab", "Lobster")), f"갑각류 후보 누락: {opts}"
    # 새우 선택 → FHIR 교차반응 항목(component)에 포함
    eng.classify(res2, {Q_PATTERN: "perennial", Q_INDOOR_TIMING: "yes", Q_MITE_DUST: "yes",
                        QP_CROSSREACT + "agn0": ["Shrimp"]}, None)
    items = eng.crossreactive_food_items(res2.assessments, {QP_CROSSREACT + "agn0": ["Shrimp"]})
    comp = [it for it in items if it["source"] == "component"]
    assert comp and any("새우" in (it["ko"] or "") for it in comp), f"진드기→갑각류 교차반응 항목 누락: {items}"
    print("✓ shellfish bidirectional + 진드기→갑각류 성분기반 교차반응(P3)")


def test_is_shellfish_registry_based_item3():
    """item3: is_shellfish() 레지스트리(성분) 기반 이관 —
    food+tropomyosin=조개/갑각, 어류(parvalbumin)·진드기·바퀴는 제외."""
    from services.knowledge_service import get_knowledge_service
    from services.crossreactivity_service import get_crossreactivity_service
    ks = get_knowledge_service()
    if not get_crossreactivity_service().has_data():
        print("✓ (skip) 레지스트리 미생성 — item3 shellfish 스킵")
        return
    for en, ko in [("Shrimp", "새우"), ("Crab", "게"), ("Lobster", "랍스터"),
                   ("Clam", "조개"), ("Oyster", "굴"), ("Squid", "오징어"),
                   ("Abalone", "전복"), ("Snail", "달팽이")]:
        assert ks.is_shellfish(en, ko), f"{en} 은(는) shellfish 여야"
    for en, ko in [("Cod", "대구"), ("Salmon", "연어"), ("Tuna", "참치"),
                   ("House dust mite", "집먼지진드기"), ("Cockroach", "바퀴"),
                   ("Milk", "우유"), ("Peanut", "땅콩"), ("Birch pollen", "자작나무")]:
        assert not ks.is_shellfish(en, ko), f"{en} 은(는) shellfish 가 아니어야"
    print("✓ item3 is_shellfish 레지스트리 기반(어류·진드기·바퀴 제외)")


def test_spt_observation_components_item5():
    """item5: SPT 측정을 CDM qualifier concept 기반 Observation.component 로 세분화 —
    장축·단축·평균·A/H비. size_text/히스타민 대조로 파생값도 계산."""
    from models.schemas import OCRResult, PatientInfo, TestType, AllergenResult, InterpretationType
    from services.fhir_service import FHIRService
    ocr = OCRResult(
        test_type=TestType.SPT,
        patient=PatientInfo(name="SPT", test_date="2026-07-23", histamine_mean_mm=3.0),
        results=[
            AllergenResult(index=1, raw_text="Df 3x5", allergen_name="Dermatophagoides farinae",
                           korean_name="집먼지진드기", size_text="3x5",
                           interpretation=InterpretationType.POSITIVE, category="mite"),
        ],
    )
    b = FHIRService().create_observation_bundle(ocr, patient_id="SPT")
    obs = b["entry"][0]["resource"]
    # 방법(method) = 검사 기법(텍스트). 히스타민 양성대조 시약 concept 은 기법이 아니다(astra-6.3 FHIR-08)
    assert "prick" in obs.get("method", {}).get("text", "").lower(), "SPT method 텍스트 누락"
    assert not obs["method"].get("coding"), "대조 시약 concept 을 method 로 쓰지 않는다"
    # 대표값 valueQuantity = 파생 평균((3+5)/2=4)
    assert obs["valueQuantity"]["value"] == 4.0, f"SPT 대표 평균 파생 실패: {obs.get('valueQuantity')}"
    comps = {c["code"]["coding"][0]["code"]: c for c in obs.get("component", [])}
    # CDM qualifier concept_id (major 4037344, minor 4038107, average 45880776, A/H 4187346)
    assert comps.get("4037344", {}).get("valueQuantity", {}).get("value") == 5.0, "장축(major) 파생 실패"
    assert comps.get("4038107", {}).get("valueQuantity", {}).get("value") == 3.0, "단축(minor) 파생 실패"
    assert comps.get("45880776", {}).get("valueQuantity", {}).get("value") == 4.0, "평균(average) 파생 실패"
    # A/H = 평균4 / 히스타민3 = 1.33
    assert comps.get("4187346", {}).get("valueQuantity", {}).get("value") == 1.33, "A/H비 파생 실패"
    # 알러젠 코딩 component 도 유지(component[0])
    assert obs["component"][0]["code"]["coding"][0]["code"] == "112476003", "SPT 알러젠 SCTID component 누락"
    print("✓ item5 SPT Observation.component 세분화(장축·단축·평균·A/H, CDM qualifier concept)")


def test_oas_component_engine_integration_item4():
    """item4: OAS(꽃가루-음식)를 성분 엔진으로 통합 —
    (a) find()가 'Birch pollen'→'Birch' 수식어 흡수, (b) OAS 옵션이 큐레이션 PFAS +
    성분엔진 파생을 통합(엔진 전용 음식도 포함)."""
    from services.crossreactivity_service import get_crossreactivity_service
    svc = get_crossreactivity_service()
    if not svc.has_data():
        print("✓ (skip) 레지스트리 미생성 — item4 OAS 통합 스킵")
        return
    # (a) 수식어가 붙은 검사표기도 레지스트리 항원으로 해소
    a = svc.find("Birch pollen", "자작나무 꽃가루")
    assert a and a["canonical_name"] == "Birch" and "pr10" in a.get("components", []), \
        f"'Birch pollen' 성분 lookup 실패: {a}"
    assert svc.find("Cat epithelium", "고양이 상피"), "'Cat epithelium' 수식어 해소 실패"

    from services.questionnaire_service import get_questionnaire_engine
    rs = get_relevance_service()
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="꽃"),
                    results=[_mast("Birch pollen", "자작나무 꽃가루", 5.0, 3, AllergenCategory.POLLEN, idx=1)])
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    opts, link = eng._pfas_options(res.assessments)
    labels = {o["label"] for o in opts}
    # 큐레이션 PFAS 음식(자작-사과) 유지
    assert "사과" in labels, f"큐레이션 PFAS 음식(사과) 누락: {labels}"
    # 성분엔진 전용 음식(자작 큐레이션 목록에 없는 것)도 통합됨
    assert labels & {"바나나", "옥수수"}, f"성분엔진 파생 음식 통합 실패: {labels}"
    print("✓ item4 OAS 성분엔진 통합(수식어 해소 + 큐레이션+엔진 음식 통합)")


def test_category_resolver_p4():
    """P4: 카테고리 resolve 파이프라인 — 이름변형(Dog hair·Horse dander)도 강건 분류 +
    동물 문진 누락 버그(원 보고 버그) 해결."""
    from services.category_resolver import resolve_category
    cases = {
        ("Dog hair", "개털"): "animal", ("Horse dander", "말 비듬"): "animal",
        ("Cat epithelium", "고양이 상피"): "animal", ("Feline", "고양이"): "animal",
        ("Alternaria alternata", "알터나리아"): "mold", ("Timothy grass", "티모시"): "pollen_grass",
        ("Ragweed", "돼지풀"): "pollen_weed", ("Birch", "자작나무"): "pollen_tree",
        ("Celery", "샐러리"): "food", ("Latex", "라텍스"): "latex",
        ("Blatella germanica", "독일바퀴"): "insect",
    }
    for (n, k), exp in cases.items():
        got = resolve_category(n, k)
        assert got == exp, f"{n}({k}) → {got}, 기대 {exp}"
    assert resolve_category("완전신종물질ZZZ", "") == "other"

    # 원 버그 재현·해결: Dog hair 양성 → 동물 감별 문진 섹션이 생성되어야
    rs = get_relevance_service()
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="개"),
                    results=[
                        _mast("Dermatophagoides farinae", "집먼지진드기", 20.0, 4, AllergenCategory.MITE, idx=1),
                        _mast("Dog hair", "개털", 3.0, 3, None, idx=2)])
    res = rs.build_assessments(ocr, None)
    from services.questionnaire_service import get_questionnaire_engine, _cat
    q = get_questionnaire_engine().build(res, None)
    dog = next(a for a in res.assessments if a.allergen_name == "Dog hair")
    assert _cat(dog) == "animal", f"Dog hair 카테고리 오류: {_cat(dog)}"
    assert "animal" in [s["id"] for s in q["sections"]], "Dog hair 양성인데 동물 문진 섹션 누락(원 버그)"
    print("✓ P4 카테고리 resolve(Dog hair·Horse dander→animal, 꽃가루 세분) + 동물 문진 누락 버그 해결")


def test_component_crossreactivity_p2():
    """P2: 성분(component) 기반 교차반응 문진 자동생성 + 선택 → confirmed FHIR 교차반응 항원."""
    from services.crossreactivity_service import get_crossreactivity_service
    if not get_crossreactivity_service().has_data():
        print("✓ (skip) 레지스트리 미생성 — P2 교차반응 스킵")
        return
    from services.questionnaire_service import get_questionnaire_engine, QP_CROSSREACT, _key
    from services.fhir_service import FHIRService
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST, patient=PatientInfo(name="교차", test_date="2026-07-13"),
        results=[
            _mast("Celery", "샐러리", 5.0, 3, AllergenCategory.FOOD, idx=1),
            _mast("Shrimp", "새우", 8.0, 3, AllergenCategory.FOOD, idx=2),
        ],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    q = eng.build(res, None)
    # 셀러리·새우 각각 교차반응 문항이 데이터에서 생성됨
    cq = {qq["id"]: qq for sec in q["sections"] for qq in sec["questions"] if qq["id"].startswith(QP_CROSSREACT)}
    assert len(cq) == 2, f"교차반응 문항 2개 기대: {list(cq)}"
    celery_opts = [o["value"] for qid, qq in cq.items() for o in qq["options"] if "샐러리" in qq["title"]]
    assert "Carrot" in celery_opts and "Apple" in celery_opts, f"셀러리 교차반응 후보 누락: {celery_opts}"
    shrimp_opts = [o["value"] for qid, qq in cq.items() for o in qq["options"] if "새우" in qq["title"]]
    assert "Crab" in shrimp_opts, f"새우 교차반응 후보(게) 누락: {shrimp_opts}"

    # 셀러리 교차반응으로 당근·사과 선택 → confirmed 교차반응 항원 FHIR
    ans = {QP_CROSSREACT + _key(0): ["Carrot", "Apple"], QP_CROSSREACT + _key(1): ["Crab"]}
    eng.classify(res, ans, None)
    items = eng.crossreactive_food_items(res.assessments, ans)
    kos = {it["ko"] for it in items}
    assert {"당근", "사과", "게"} <= kos, f"교차반응 항목 누락: {kos}"
    assert all(it["source"] == "component" for it in items if it["ko"] in ("당근", "사과", "게"))
    bundles = FHIRService().build_bundles_from_relevance(ocr, res, None, items)
    ai = [e["resource"] for e in bundles["allergy_intolerance_bundle"]["entry"]]
    carrot = next(r for r in ai if r["code"]["text"] == "당근")
    assert carrot["verificationStatus"]["coding"][0]["code"] == "confirmed"
    assert carrot["code"].get("coding"), "당근 SNOMED coding 누락"
    print("✓ P2 성분기반 교차반응 문진(셀러리→당근·사과, 새우→게) + confirmed FHIR 교차반응 항원")


def test_questionnaire_report_restructure():
    """고도화 2차: 임상그룹(Df/Dp 통합, Q-0) · 항원별 구체 OAS 문항(A2) · 교차반응 중증도(A3)
    · catch-all 재배치(A4) · severity 전파(B) · 실내/실외 + 음식 동급 경고(C) · 음식중심 카드(D)."""
    from services.crossreactivity_service import get_crossreactivity_service
    if not get_crossreactivity_service().has_data():
        print("✓ (skip) 레지스트리 미생성 — 재구성 테스트 스킵")
        return
    from services.questionnaire_service import (
        get_questionnaire_engine, Q_OAS, QP_POLLEN, QP_ANIMAL_WORSE, QP_CROSSREACT,
        QP_CROSSREACT_SEV, Q_FOOD_GENERAL, Q_FOOD_SYSTEMIC, QP_SEVERITY, Q_MITE_DUST, _key)
    from services.report_service import get_report_service
    from services.cardnews_service import get_cardnews_service
    rs = get_relevance_service()
    eng = get_questionnaire_engine()
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="홍길동"), results=[
        _mast("Dermatophagoides farinae", "집먼지진드기(D.farinae)", 20, 4, AllergenCategory.MITE, idx=1),
        _mast("Dermatophagoides pteronyssinus", "집먼지진드기(D.pteronyssinus)", 18, 4, AllergenCategory.MITE, idx=2),
        _mast("Cat dander", "고양이 비듬", 5, 3, AllergenCategory.ANIMAL, idx=3),
        _mast("Birch pollen", "자작나무 꽃가루", 8, 3, AllergenCategory.POLLEN, idx=4),
    ])
    res = rs.build_assessments(ocr, None)
    q = eng.build(res, None)
    food = [s for s in q["sections"] if s["id"] == "food"][0]["questions"]
    ids = [x["id"] for x in food]

    # Q-0: Df/Dp 는 교차반응 문항 1개로 통합(agn0만, agn1 없음)
    cr_ids = [x for x in ids if x.startswith(QP_CROSSREACT)]
    assert QP_CROSSREACT + _key(0) in cr_ids and QP_CROSSREACT + _key(1) not in cr_ids, \
        f"Df/Dp 교차반응 문항이 통합되지 않음: {cr_ids}"
    mite_q = next(x for x in food if x["id"] == QP_CROSSREACT + _key(0))
    assert "집먼지진드기" in mite_q["title"] and _key(1) in mite_q["applies_to"], "그룹 라벨/적용대상 오류"

    # A2: 꽃가루 문항이 그 꽃가루의 '구체적인' PFAS 음식을 나열
    birch_q = next(x for x in food if x["id"] == QP_CROSSREACT + _key(3))
    labels = [o["label"] for o in birch_q["options"]]
    assert "자작나무" in birch_q["title"] and {"사과", "체리"} <= set(labels), f"자작 OAS 구체 목록 누락: {labels}"

    # A3: 교차반응 증상 범위 문항 존재
    assert QP_CROSSREACT_SEV + _key(3) in ids, "교차반응 중증도 문항 누락"
    # A4: catch-all 이 전신 문항 바로 앞(마무리)에 위치
    assert ids.index(Q_FOOD_GENERAL) < ids.index(Q_FOOD_SYSTEMIC), "catch-all 이 마무리 위치가 아님"
    assert ids.index(Q_FOOD_GENERAL) > ids.index(QP_CROSSREACT + _key(0)), "catch-all 이 교차반응보다 앞"

    # 답변: 진드기→새우(전신), 자작→체리(국소), 고양이 접촉 증상 중증
    ans = {Q_MITE_DUST: "yes", QP_SEVERITY + "indoor": "moderate",
           QP_ANIMAL_WORSE + _key(2): "yes", QP_SEVERITY + _key(2): "severe",
           QP_POLLEN + "spring_tree": "yes", Q_OAS: "yes",
           QP_CROSSREACT + _key(3): ["cherry"], QP_CROSSREACT_SEV + _key(3): "oral",
           QP_CROSSREACT + _key(0): ["Shrimp"], QP_CROSSREACT_SEV + _key(0): "systemic"}
    eng.classify(res, ans, None)
    assert res.assessments[0].crossreact_severity == "systemic", "교차반응 중증도 전파 실패"

    md = get_report_service().build_patient_report_markdown(res, {"name": "홍길동"}, None)
    # A1/C: Df/Dp 통합 서술 + 실내/실외 구분
    assert "집먼지진드기(유럽·미국 두 종)" in md, "Df/Dp 통합 서술 누락"
    assert md.count("### 집먼지진드기(유럽·미국 두 종)") == 1, "집먼지진드기가 중복 서술됨"
    assert "🏠 실내 항원" in md and "🌳 실외(계절성) 항원" in md, "실내/실외 구분 누락"
    # B: 중증도 배지 + 중증 경고
    assert "🔴 **중증**" in md and "중증 반응 병력" in md, "severity 리포트 반영 누락"
    # C/R-4: 음식 동급 경고 + 교차반응 범위 배지
    assert "반드시 함께 주의할 음식" in md and "**새우**" in md, "음식 동급 경고 누락"
    assert "🔴 **전신 반응**" in md, "교차반응 전신 배지 누락"

    # D: 카드뉴스는 음식 중심 + Df/Dp 통합
    html = get_cardnews_service().generate_html(res, {"name": "홍길동"}, None)
    assert "이 음식들을" in html and "새우" in html, "카드뉴스 음식중심 카드 누락"
    assert html.count("집먼지진드기(유럽·미국 두 종)") <= 1, "카드뉴스 Df/Dp 중복"

    # 버그 재발 방지: 요약 불릿·카드뉴스 chip 도 Df/Dp 를 한 번만 표기해야 한다
    # ('지금 우선 관리할 알러젠 요약'에서 같은 줄이 두 번 출력되던 버그)
    assert md.count("- **집먼지진드기**") == 1, f"요약 불릿에서 집먼지진드기 중복 표기: {md.count('- **집먼지진드기**')}회"
    assert html.count("<b>집먼지진드기</b>") == 1, f"카드뉴스 chip에서 집먼지진드기 중복 표기: {html.count('<b>집먼지진드기</b>')}회"
    print("✓ 임상그룹 통합 + 항원별 구체 OAS + 교차반응 중증도 + 재배치 + 실내외/음식 동급 경고")


def test_crossreact_gating_reactivation_and_other_fallthrough():
    """고도화: 교차반응 증상 게이트(Q-3)+catch-all 재활성(Q-5), 동물 교차반응,
    미분류(other) 양성 항원 질문 누락 차단(Q-1), 리포트 그룹화+확대경고(R-1/R-2)."""
    from services.crossreactivity_service import get_crossreactivity_service
    if not get_crossreactivity_service().has_data():
        print("✓ (skip) 레지스트리 미생성 — 고도화 문진/리포트 스킵")
        return
    from services.questionnaire_service import (
        get_questionnaire_engine, QP_CROSSREACT, Q_FOOD_GENERAL, QP_OTHER_SYMPTOM,
        QP_ANIMAL_WORSE, _key)
    from services.report_service import get_report_service
    rs = get_relevance_service()
    eng = get_questionnaire_engine()
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="복합"),
                    results=[_mast("Cat dander", "고양이 비듬", 5, 3, AllergenCategory.ANIMAL, idx=1)])
    res = rs.build_assessments(ocr, None)
    q = eng.build(res, None)
    allq = {qq["id"]: qq for s in q["sections"] for qq in s["questions"]}
    # 동물도 교차반응 질문을 받고, 게이트(reveal_if_any)가 걸려 있음
    cq = [qq for qid, qq in allq.items() if qid.startswith(QP_CROSSREACT)]
    assert cq, "동물(고양이) 교차반응 질문 누락"
    assert all(qq.get("reveal_if_any") for qq in cq), "교차반응 질문에 증상 게이트(reveal) 없음"
    assert Q_FOOD_GENERAL in allq, "종합 음식반응 catch-all 누락"

    # 재활성(Q-5): 무증상이라 숨겨졌어도 catch-all 에서 후보 음식 지목 → confirmed
    from services.crossreactivity_service import get_crossreactivity_service as _svc
    cat_cands = [c["name"] for c in _svc().candidate_foods("Cat dander", "고양이 비듬", limit=8)]
    pick = cat_cands[0]
    eng.classify(res, {Q_FOOD_GENERAL: [pick]}, None)
    assert res.assessments[0].crossreact_confirmed, "catch-all 재활성 confirmed 실패"

    # 리포트: 원인 항원별 그룹 + 확대 가능성 경고(R-1/R-2)
    md = get_report_service().build_patient_report_markdown(res, {"name": "복합"}, None)
    assert "## 🍽️ 교차반응 — 알아 둘 음식" in md, "교차반응 관찰 섹션 누락"
    assert "「고양이 비듬」과 교차반응이 보고된 음식" in md, "원인 항원별 그룹 헤더 누락"
    assert "확대 가능성" in md, "OAS/교차반응 확대 경고(R-2) 누락"

    # Q-1: 미분류(other) 양성 항원도 증상 질문을 받고 판정됨
    ocr2 = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="신종"),
                     results=[_mast("완전신종물질ZZZ", "완전신종물질ZZZ", 5, 3, AllergenCategory.OTHER, idx=1)])
    res2 = rs.build_assessments(ocr2, None)
    q2 = eng.build(res2, None)
    oq = [qid for s in q2["sections"] for qq in s["questions"]
          for qid in [qq["id"]] if qid.startswith(QP_OTHER_SYMPTOM)]
    assert oq, "미분류 양성 항원 증상 질문 누락(fallthrough)"
    eng.classify(res2, {QP_OTHER_SYMPTOM + _key(0): ["skin"]}, None)
    assert res2.assessments[0].relevance == ClinicalRelevance.CLINICALLY_RELEVANT, "미분류 항원 증상 판정 실패"
    print("✓ 교차반응 게이트/재활성 + 동물 교차반응 + other 누락차단 + 리포트 그룹화·확대경고")


def test_crossreact_risk_vs_confirmed_item1():
    """item1: 교차반응을 confirmed(증상보고)/risk(가능성)로 분리 + 리포트/카드뉴스/FHIR 반영."""
    from services.crossreactivity_service import get_crossreactivity_service
    if not get_crossreactivity_service().has_data():
        print("✓ (skip) 레지스트리 미생성 — item1 교차반응 스킵")
        return
    from services.questionnaire_service import (get_questionnaire_engine, QP_CROSSREACT, QP_FOOD_SYMPTOMS,
                                                QP_SHELLFISH, _key)
    from services.fhir_service import FHIRService
    from services.report_service import get_report_service
    from services.cardnews_service import get_cardnews_service
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST, patient=PatientInfo(name="교차", test_date="2026-07-13"),
        results=[_mast("Celery", "샐러리", 5.0, 3, AllergenCategory.FOOD, idx=1)],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    eng.build(res, None)
    # 당근만 증상보고(confirmed) → 나머지 후보(사과 등)는 risk 로 분류돼야 함
    # 교차반응 문항은 원인 음식에 증상이 있을 때만 열린다 — 부모 답 없이 보낸 교차반응 답은 화면처럼 버린다(2차 검토)
    ans = {QP_FOOD_SYMPTOMS + _key(0): ["oral"], QP_CROSSREACT + _key(0): ["Carrot"]}
    eng.classify(res, ans, None)
    celery = res.assessments[0]
    assert "당근" in celery.crossreact_confirmed, f"confirmed 에 당근 없음: {celery.crossreact_confirmed}"
    assert "당근" not in celery.crossreact_risk, "당근이 risk 에 중복"
    # 증상이 없는 후보는 보고된 교차반응 증후군이 있는 음식만 risk(알아 둘 음식)로 남긴다. 샐러리와 사과는
    # 성분(PR-10·프로필린)을 공유할 뿐이라 싣지 않는다 — 문항 후보로는 계속 묻는다.
    assert "사과" not in celery.crossreact_risk, f"성분만 공유하는 후보가 risk 에 있음: {celery.crossreact_risk}"
    q = eng.build(res, None)
    opts = [o["label"] for s in q["sections"] for qq in s["questions"] if qq["id"] == QP_CROSSREACT + _key(0)
            for o in qq["options"]]
    assert "사과" in opts, "문진의 교차반응 후보에서는 빠지지 않는다"

    # FHIR note: confirmed/risk 각각 문구 반영
    bundles = FHIRService().build_bundles_from_relevance(
        ocr, res, None, eng.crossreactive_food_items(res.assessments, ans))
    ai = [e["resource"] for e in bundles["allergy_intolerance_bundle"]["entry"]]
    celery_ai = next(r for r in ai if "샐러리" in r["code"]["text"] and r["code"]["text"] != "당근")
    note = " ".join(n["text"] for n in celery_ai.get("note", []))
    assert "교차반응(확인됨)" in note and "당근" in note, f"FHIR confirmed 노트 누락: {note}"
    assert "사과" not in note, f"성분만 공유하는 후보가 FHIR note 에 실림: {note}"

    # 보고된 교차반응이 있는 조합(새우 → 같은 갑각류)은 risk 로 남고 FHIR note 에도 실린다
    ocr_s = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="갑각", test_date="2026-07-13"),
                      results=[_mast("Shrimp", "새우", 5.0, 3, AllergenCategory.FOOD, idx=1)])
    res_s = rs.build_assessments(ocr_s, None)
    ans_s = {QP_SHELLFISH + _key(0): "oral", QP_CROSSREACT + _key(0): ["Crab"]}
    eng.classify(res_s, ans_s, None)
    shrimp = res_s.assessments[0]
    assert shrimp.crossreact_confirmed == ["게"] and "바닷가재" in shrimp.crossreact_risk
    assert "아니사키스" not in shrimp.crossreact_risk and "게" not in shrimp.crossreact_risk
    note_s = " ".join(n["text"] for e in FHIRService().build_bundles_from_relevance(
        ocr_s, res_s, None, eng.crossreactive_food_items(res_s.assessments, ans_s))["allergy_intolerance_bundle"]["entry"]
        if "Shrimp" in e["resource"]["code"]["text"] for n in e["resource"].get("note", []))
    assert "교차반응 가능(미확인)" in note_s and "바닷가재" in note_s, f"FHIR risk 노트 누락: {note_s}"
    # 확인된 교차반응(당근)은 별도 AllergyIntolerance 로 존재
    assert any(r["code"]["text"] == "당근" for r in ai), "확인된 교차반응(당근) 별도 항목 누락"

    # 리포트: confirmed 요약(item1.2 — 확인된 성분 교차반응을 리포트에 반영)
    md = get_report_service().build_patient_report_markdown(res, {}, None)
    assert "반드시 함께 주의할 음식" in md and "당근" in md, "리포트 confirmed 교차반응(음식 동급 경고) 누락"
    # 카드뉴스: confirmed 카드 생성
    html = get_cardnews_service().generate_html(res, {}, None)
    assert "반드시 주의할 음식" in html and "당근" in html, "카드뉴스 음식 중심 경고 카드 누락"
    print("✓ item1 교차반응 risk/confirmed 분리 + FHIR·리포트·카드뉴스 반영")


def test_questionnaire_food_systemic_and_oas():
    """전신 음식반응/OAS 로직: 전신반응 yes → 음식 알러젠 relevant, OAS 교차반응 노트"""
    from services.questionnaire_service import get_questionnaire_engine, Q_FOOD_SYSTEMIC, Q_OAS, QP_POLLEN
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST, patient=PatientInfo(name="음식"),
        results=[
            _mast("Peanut", "땅콩", 5.0, 3, AllergenCategory.FOOD, idx=1),
            _mast("Birch pollen", "자작나무 꽃가루", 5.0, 3, AllergenCategory.POLLEN, idx=2),
        ],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    eng.build(res, None)
    eng.classify(res, {Q_FOOD_SYSTEMIC: "yes", Q_OAS: "yes", QP_POLLEN + "spring_tree": "yes"}, None)
    by = {a.allergen_name: a for a in res.assessments}
    # astra-6.3 CLIN-08: '음식 전신 반응 있음' 한 가지 답으로 고르지 않은 음식을 확정하지 않는다.
    # 어느 음식인지 고르지 않은 전신 반응 병력은 판정 근거에 따로 남긴다.
    assert by["Peanut"].relevance == ClinicalRelevance.INDETERMINATE
    assert "전신" in by["Peanut"].rationale_ko
    assert "구강알레르기증후군" in by["Birch pollen"].rationale_ko  # OAS 교차반응 노트
    # 전신 반응 음식으로 땅콩을 직접 고르면 확정한다
    pk = f"agn{[a.allergen_name for a in res.assessments].index('Peanut')}"
    eng.classify(res, {Q_FOOD_SYSTEMIC: "yes", "food_systemic_foods": [pk]}, None)
    peanut = next(a for a in res.assessments if a.allergen_name == "Peanut")
    assert peanut.relevance == ClinicalRelevance.CLINICALLY_RELEVANT and "전신" in peanut.rationale_ko
    print("✓ food systemic reaction + OAS cross-reaction note")


def test_pfas_and_immunotherapy():
    """PFAS 교차반응 데이터 + 면역치료 정보 로드/조회"""
    from services.knowledge_service import get_knowledge_service
    ks = get_knowledge_service()
    pf = ks.pfas_foods_for("Birch pollen", "pollen_tree")
    assert any(f["en"] == "apple" for f in pf["foods"]), "자작나무 PFAS 사과 없음"
    pf2 = ks.pfas_foods_for("Ragweed pollen", "pollen_weed")
    assert any("melon" in f["en"] for f in pf2["foods"]), "돼지풀 PFAS 멜론 없음"
    assert ks.immunotherapy_info("mite")["eligible"] is True
    assert ks.immunotherapy_info("food")["eligible"] is False
    print("✓ PFAS dataset + immunotherapy eligibility")


def test_fhir_v2_bundles():
    """FHIR v2: 전체 Observation(음성 포함) + AllergyIntolerance(confirmed/unconfirmed/criticality) + OAS 음식"""
    from services.fhir_service import FHIRService
    from services.questionnaire_service import (
        get_questionnaire_engine, Q_PATTERN, QP_POLLEN, Q_INDOOR_TIMING, Q_MITE_DUST, Q_OAS,
        QP_CROSSREACT, _key,
    )
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST,
        patient=PatientInfo(name="에프", test_date="2026-06-01", facility="OO병원"),
        results=[
            _mast("Dermatophagoides farinae", "집먼지진드기", 20.0, 4, AllergenCategory.MITE, idx=1),
            _mast("Birch pollen", "자작나무 꽃가루", 6.0, 3, AllergenCategory.POLLEN, idx=2),
            _mast("Dog dander", "개 비듬", 0.1, 0, AllergenCategory.ANIMAL,
                  interp=InterpretationType.NEGATIVE, idx=3),
        ],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    eng.build(res, None)
    # A2 이후 OAS 음식은 꽃가루(자작, idx1) 항원별 교차반응 문항에서 구체적으로 받는다
    answers = {Q_PATTERN: "both", QP_POLLEN + "spring_tree": "yes",
               Q_INDOOR_TIMING: "yes", Q_MITE_DUST: "yes", Q_OAS: "yes",
               QP_CROSSREACT + _key(1): ["apple"]}
    eng.classify(res, answers, None)
    oas_foods = eng.oas_selected_foods(res.assessments, answers)
    bundles = FHIRService().build_bundles_from_relevance(ocr, res, None, oas_foods)

    obs = bundles["observation_bundle"]["entry"]
    assert len(obs) == 3, "Observation은 음성 포함 전체 3개여야 함"
    assert obs[0]["resource"].get("performer"), "검사기관 performer 누락"
    ai = bundles["allergy_intolerance_bundle"]["entry"]
    codes = [e["resource"].get("code", {}).get("text", "") for e in ai]
    verifs = {e["resource"]["code"]["text"]: e["resource"]["verificationStatus"]["coding"][0]["code"] for e in ai}
    assert any("apple" in c or "사과" in c for c in codes), "OAS 교차반응 음식(사과) AllergyIntolerance 누락"
    # 임상적 유의(진드기·자작)=confirmed
    assert any(v == "confirmed" for v in verifs.values())

    # CDM(OMOP) 기매핑이 Observation.component 코드로 반영되는지 검증
    obs_codes = {}
    for e in obs:
        comp = e["resource"].get("component", [])
        if comp:
            c = comp[0]["code"]["coding"][0]
            obs_codes[c["code"]] = c["display"]
    assert "112476003" in obs_codes and obs_codes["112476003"] == "Dermatophagoides farinae", \
        f"D.farinae SCTID/display 누락: {obs_codes}"
    assert "256262001" in obs_codes and obs_codes["256262001"] == "European white birch pollen", \
        f"Birch SCTID/display 누락: {obs_codes}"
    # AllergyIntolerance.code 도 같은 SCTID 사용
    ai_codes = [e["resource"]["code"]["coding"][0]["code"]
                for e in ai if e["resource"]["code"].get("coding")]
    assert "256262001" in ai_codes, f"Birch AllergyIntolerance SCTID 누락: {ai_codes}"
    print("✓ FHIR v2 bundles (all-obs + performer + AllergyIntolerance status + OAS food + CDM SNOMED coding)")


def test_cdm_snomed_mapping():
    """병원 제공 CDM(OMOP) 기매핑 엑셀 → 알러젠별 concept_id·concept_name·vocabulary 조회."""
    from utils.allergen_mapper import get_allergen_mapper
    m = get_allergen_mapper()
    assert len(getattr(m, "cdm_entries", [])) >= 150, "CDM 기매핑 항원 수 부족"
    # CDM 조회 자체는 그대로 동작 (concept_id·concept_name)
    cdm_cases = [
        ("Birch", "765811", "Birch pollen"),
        ("Dermatophagoides farinae", "46273588", "Dermatophagoides farinae protein"),
        ("Cat", "4125384", "Cat dander"),
        ("Cat hair", "4125384", "Cat dander"),  # 신규 별칭
        ("Squid", "42536271", "Squid"),          # 신규 음식 항원
    ]
    for name, cid, disp in cdm_cases:
        e = m.cdm_find(name, "")
        assert e and str(e["concept_id"]) == cid and e["concept_name"] == disp, f"{name} CDM 조회 오류: {e}"
    # get_coding 은 실제 SCTID 를 CDM 보다 우선한다(2026-09 확장)
    c = m.get_coding("Birch", "")
    assert c["system"] == "http://snomed.info/sct" and c["code"] == "256262001", c
    # 혼합 항원은 더 넓지만 실재하는 SNOMED 개념을 쓴다(성분 분해 불가 → Tree pollen)
    c = m.get_coding("Tree mixture 1", "")
    assert c["system"] == "http://snomed.info/sct" and c["code"] == "782576004", c
    # SCTID 를 붙이지 않는 음성 대조는 CDM 으로 폴백하되, OMOP concept_id 를 SNOMED 로 위장하지 않는다
    c = m.get_coding("Control", "")
    assert c["system"] == m.OMOP_SYSTEM and c["code"] == "4076975", c
    # 미매핑 항원은 None (예외 없이)
    assert m.get_coding("완전신종알러젠ZZZ", "") is None
    print("✓ CDM(OMOP) SNOMED 기매핑 로드 및 concept 조회(신규 별칭 포함)")


def test_allergen_registry_p0():
    """P0: 단일 항원 레지스트리 + 성분(component) 교차반응 파생 데이터 검증."""
    import json
    root = Path(__file__).resolve().parent
    reg_path = root / "data" / "allergens.json"
    if not reg_path.exists():
        print("✓ (skip) data/allergens.json 미생성 — scripts/build_allergen_registry.py 필요")
        return
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    _fam = json.loads((root / "data" / "allergen_components.json").read_text(encoding="utf-8"))["families"]
    comp = {f["id"]: f for f in _fam} if isinstance(_fam, list) else _fam  # WHO/IUIS ingest: families 리스트
    antigens = reg["antigens"]
    by = {a["canonical_name"]: a for a in antigens}
    # 대부분 항원이 코드 보유(FHIR 정합). 일부 신규 음식 항원(참깨·캐슈 등)은 CDM 서브셋에
    # OMOP 코드가 없어 text-only coding 이 됨(유효). 커버리지로 검증.
    coded = sum(1 for a in antigens if a["coding"].get("snomed_ct") or a["coding"]["omop_concept_id"] or a["coding"]["snomed"])
    assert coded >= 115, f"코드 보유 항원 부족: {coded}/{len(antigens)}"
    # category 보정: 성분 근거로 food 로 교정된 항원들
    for food in ["Apple", "Celery", "Shrimp", "Lobster", "Peach", "Cod"]:
        assert by[food]["category"] == "food", f"{food} category 보정 실패: {by[food]['category']}"

    # 성분 역인덱스로 교차반응 후보 파생
    from collections import defaultdict
    import re
    def norm(s): return re.sub(r"[^a-z0-9가-힣]", "", (s or "").lower())
    name2a = {}
    for a in antigens:
        for nm in [a["canonical_name"], a.get("korean_name")] + a.get("aliases", []):
            if nm: name2a.setdefault(norm(nm), a)
    c2a = defaultdict(list)
    for a in antigens:
        for c in a.get("components", []):
            c2a[c].append(a["canonical_name"])
    def crossreact(q):
        a = name2a[norm(q)]
        out = set()
        for c in a.get("components", []):
            out |= {x for x in c2a[c] if x != a["canonical_name"]}
        return out
    # 새우 → tropomyosin 공유로 진드기·다른 갑각/연체 후보(음식↔음식 + 진드기↔갑각류)
    sh = crossreact("Shrimp")
    assert "Dermatophagoides pteronyssinus" in sh and "Lobster" in sh, f"새우 교차반응 파생 실패: {sh}"
    # 셀러리 → PR-10/nsLTP 공유로 당근·사과·복숭아
    ce = crossreact("Celery")
    assert "Carrot" in ce and "Apple" in ce, f"셀러리 교차반응 파생 실패: {ce}"
    # 대구 → parvalbumin 공유로 고등어·연어
    cod = crossreact("Cod")
    assert "Mackerel" in cod and "Salmon" in cod, f"대구 교차반응 파생 실패: {cod}"
    print("✓ P0 항원 레지스트리 + 성분 교차반응 파생(새우↔진드기·갑각, 셀러리↔당근·사과, 대구↔생선)")


def test_cardnews_and_report():
    from services.cardnews_service import get_cardnews_service
    from services.report_service import ReportService
    rs = get_relevance_service()
    res = rs.build_assessments(build_case(), None)
    for a in res.assessments:
        a.answers = {Q_EXPOSED: "yes", Q_SYMPTOM: "yes", Q_REPRODUCIBLE: "yes"}
    rs.classify_all(res)
    pinfo = {"name": "테스트", "age": 30, "gender": "F", "test_date": "2026-06-01"}

    html = get_cardnews_service().generate_html(res, pinfo)
    assert "테스트" in html and "카드뉴스" in html
    svc = ReportService.__new__(ReportService)
    svc.api_key = None
    md = ReportService.build_patient_report_markdown(svc, res, pinfo, None)
    assert "실제 주의가 필요한 알러젠" in md and "예방·관리" in md
    print("✓ card news + deterministic patient report generated")


def test_cardnews_quest_theme():
    """카드뉴스 도감 테마: 판정 도장·카테고리 스탬프·서사 문구 + 기존 마커 유지"""
    from services.cardnews_service import get_cardnews_service, _CATEGORY_STAMP_SVG
    rs = get_relevance_service()
    res = rs.build_assessments(build_case(), None)
    for a in res.assessments:
        a.answers = {Q_EXPOSED: "yes", Q_SYMPTOM: "yes", Q_REPRODUCIBLE: "yes"}
    rs.classify_all(res)
    html = get_cardnews_service().generate_html(res, {"name": "테스트", "test_date": "2026-06-01"})
    assert "알러젠 탐험 리포트" in html, "표지 서사 문구 누락"
    assert 'class="stamp-verdict' in html and "진범 확정" in html, "진범 확정 도장 누락"
    assert "무혐의 · 감작만" in html and "감작은 남아 있어 추적이 필요" in html, "무혐의 도장/추적 부연 누락"
    assert 'class="cat-stamp' in html and "<svg" in html, "카테고리 스탬프 SVG 누락"
    assert "Do+Hyeon" in html, "디스플레이 폰트 링크 누락"
    for c in ("mite", "animal", "pollen_tree", "pollen_grass", "pollen_weed", "mold", "insect", "food", "other"):
        assert _CATEGORY_STAMP_SVG[c].startswith("<svg"), c
    # 기존 마커 유지
    assert "카드뉴스" in html and "테스트" in html
    print("✓ 카드뉴스 도감 테마(도장·스탬프·서사) + 기존 마커 유지")


def test_fhir_observation_codes_methods_and_absent_values():
    """FHIR Observation 정밀화: 검증된 SNOMED CT 코드(code/method) + 0·N/A·undetectable 값 표현.
    코드 검증: tx.fhir.org SNOMED International 20250201 — 37968009 Prick test(procedure),
    399788006 Allergen specific IgE antibody measurement, MAST type, 397691009 ... quantitative,
    703446000 Immunoblot assay(technique), 703447009 Enzyme immunoassay technique, 703444002 Immunofluorescence technique."""
    from services.fhir_service import FHIRService
    fs = FHIRService()
    SCT = "http://snomed.info/sct"

    def codes(obs, key):
        return {c["code"]: c for c in obs.get(key, {}).get("coding", []) if c.get("system") == SCT}

    # --- MAST: 0 값·N/A·undetectable 모두 Observation 으로 표현
    rows = [
        _mast("Dermatophagoides farinae", "집먼지진드기", 17.6, 4, AllergenCategory.MITE, idx=1),
        _mast("Dog dander", "개 비듬", 0.0, 0, AllergenCategory.ANIMAL, interp=InterpretationType.NEGATIVE, idx=2),
        AllergenResult(index=3, raw_text="Egg white <0.35", allergen_name="Egg white", korean_name="난백",
                       value=None, value_text="<0.35", unit="kU/L", class_value=0,
                       interpretation=InterpretationType.NEGATIVE),
        AllergenResult(index=4, raw_text="Peanut N/A", allergen_name="Peanut", korean_name="땅콩",
                       value=None, value_text="N/A", unit="kU/L", class_value=None, interpretation=None),
        AllergenResult(index=5, raw_text="Soybean undetectable", allergen_name="Soybean", korean_name="대두",
                       value=None, value_text="undetectable", unit="kU/L", class_value=0,
                       interpretation=InterpretationType.NEGATIVE),
    ]
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="코드", test_date="2026-06-01"), results=rows)
    b = fs.create_observation_bundle(ocr)
    obs = [e["resource"] for e in b["entry"]]
    assert len(obs) == 5, "0·N/A·undetectable 행도 Observation 으로 포함되어야 함"
    o = {x["code"]["text"].split(" - ")[-1]: x for x in obs}
    # code: MAST type
    assert "399788006" in codes(obs[0], "code"), f"MAST Observation.code SCTID 누락: {obs[0]['code']}"
    assert "165967004" not in codes(obs[0], "code"), "존재하지 않는 SCTID 165967004 사용 금지"
    # method: Immunoblot assay (technique)
    assert "703446000" in codes(obs[0], "method"), f"MAST method 703446000 누락: {obs[0].get('method')}"
    # 0 값은 valueQuantity 0
    assert o["Dog dander"]["valueQuantity"]["value"] == 0.0
    # class component (0-6)
    cls = [c for c in o["Dog dander"].get("component", []) if c["code"].get("text", "").startswith("IgE class")]
    assert cls and cls[0]["valueInteger"] == 0, "IgE class component 누락"
    # <0.35 → comparator
    vq = o["Egg white"]["valueQuantity"]
    assert vq.get("comparator") == "<" and vq["value"] == 0.35, f"comparator 표현 실패: {vq}"
    # undetectable → 검출한계 미만(comparator <, 0.35 kU/L)
    vq2 = o["Soybean"]["valueQuantity"]
    assert vq2.get("comparator") == "<" and vq2["value"] == 0.35, f"undetectable 표현 실패: {vq2}"
    # N/A → dataAbsentReason, valueQuantity 없음
    na = o["Peanut"]
    assert "valueQuantity" not in na and na["dataAbsentReason"]["coding"][0]["code"] in ("not-performed", "unknown"), na

    # --- UniCAP: quantitative + FEIA method (EIA technique 1순위, immunofluorescence 2순위)
    ocr_u = OCRResult(test_type=TestType.UNICAP, patient=PatientInfo(name="유"), results=[rows[0]])
    ou = fs.create_observation_bundle(ocr_u)["entry"][0]["resource"]
    assert "397691009" in codes(ou, "code"), ou["code"]
    m = codes(ou, "method")
    assert "703447009" in m and "703444002" in m, f"UniCAP method 누락: {ou.get('method')}"

    # --- SPT: Prick test(procedure) + 값 없으면 dataAbsentReason, 기존 OMOP 히스타민 대조 코딩은 유지
    spt_rows = [
        AllergenResult(index=1, raw_text="D.f 5x3", allergen_name="Dermatophagoides farinae", korean_name="집먼지진드기",
                       size_text="5x3", unit="mm", interpretation=InterpretationType.POSITIVE),
        AllergenResult(index=2, raw_text="Cat -", allergen_name="Cat dander", korean_name="고양이 비듬",
                       size_text=None, mean_mm=None, unit="mm", interpretation=None),
    ]
    ocr_s = OCRResult(test_type=TestType.SPT, patient=PatientInfo(name="에스", histamine_mean_mm=3.0), results=spt_rows)
    so = [e["resource"] for e in fs.create_observation_bundle(ocr_s)["entry"]]
    assert "37968009" in codes(so[0], "code"), so[0]["code"]
    assert "398166005" not in codes(so[0], "code"), "'Performed'(398166005) 를 SPT 코드로 쓰면 안 됨"
    assert so[0]["valueQuantity"]["value"] == 4.0
    assert "valueQuantity" not in so[1] and so[1].get("dataAbsentReason"), so[1]
    # 히스타민 양성대조 시약 concept(OMOP)은 method 가 아니라 대조 측정 Observation 의 code 에 쓴다(astra-6.3 FHIR-08)
    assert "prick" in so[0]["method"]["text"].lower() and not so[0]["method"].get("coding"), so[0]["method"]
    print("✓ FHIR Observation 정밀화: 검증된 SCTID code/method + 0·<LoD·N/A 값 표현 + class component")


def test_mold_vs_mite_discrimination():
    """곰팡이·집먼지진드기 동시 양성: '습할 때 악화' 만으로는 구분 불가 → 보류.
    곰팡이 특이 단서(늘 젖은 공간·실외 포자·제습 후 호전)가 있어야 원인으로 인정한다."""
    from services.questionnaire_service import (
        get_questionnaire_engine, Q_INDOOR_TIMING, Q_MITE_DUST, Q_MOLD_DAMP,
        Q_MOLD_SPACE, Q_MOLD_OUTDOOR, Q_MOLD_DEHUM_TRIAL, Q_MITE_BEDDING_TRIAL, mold_habitat,
    )
    rs = get_relevance_service()

    def build():
        ocr = OCRResult(
            test_type=TestType.MAST,
            patient=PatientInfo(name="곰"),
            results=[
                _mast("Dermatophagoides farinae", "집먼지진드기", 20.0, 4, AllergenCategory.MITE, idx=1),
                _mast("Alternaria alternata", "얼터나리아", 5.0, 3, AllergenCategory.MOLD, idx=2),
            ],
        )
        res = rs.build_assessments(ocr, None)
        get_questionnaire_engine().build(res, None)
        return res

    def mold_of(res):
        return [a for a in res.assessments if "lternaria" in a.allergen_name][0]

    def mite_of(res):
        return [a for a in res.assessments if "farinae" in a.allergen_name][0]

    eng = get_questionnaire_engine()

    # 문진에 감별 문항이 실제로 생성되는가
    res0 = build()
    q = eng.build(res0, None)
    ids = {qq["id"] for sec in q["sections"] for qq in sec["questions"]}
    for qid in (Q_MOLD_SPACE, Q_MOLD_OUTDOOR, Q_MITE_BEDDING_TRIAL, Q_MOLD_DEHUM_TRIAL):
        assert qid in ids, f"감별 문항 누락: {qid}"

    # ① 습할 때 악화만 → 진드기와 구분 불가 → 곰팡이는 보류
    res = build()
    eng.classify(res, {Q_INDOOR_TIMING: "yes", Q_MITE_DUST: "yes", Q_MOLD_DAMP: "yes"}, None)
    assert mold_of(res).relevance == ClinicalRelevance.INDETERMINATE, "구분 불가인데 곰팡이를 단정함"
    assert "구분할 수 없습니다" in mold_of(res).rationale_ko
    assert mite_of(res).relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    # ② 실외 포자 단서(낙엽·비 온 뒤) → 곰팡이 원인 확정
    res = build()
    eng.classify(res, {Q_INDOOR_TIMING: "yes", Q_MITE_DUST: "yes", Q_MOLD_DAMP: "yes",
                       Q_MOLD_OUTDOOR: ["leaves", "rain"]}, None)
    assert mold_of(res).relevance == ClinicalRelevance.CLINICALLY_RELEVANT
    assert "실외" in mold_of(res).rationale_ko

    # ③ 늘 젖은 공간 단서 → 곰팡이 원인 확정
    res = build()
    eng.classify(res, {Q_MOLD_DAMP: "yes", Q_MOLD_SPACE: ["bathroom", "water_damage"]}, None)
    assert mold_of(res).relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    # ④ 침구 관리로만 호전 + 제습 미시도 → 진드기 쪽으로 기울되 곰팡이는 보류
    res = build()
    eng.classify(res, {Q_MOLD_DAMP: "yes", Q_MITE_BEDDING_TRIAL: "better",
                       Q_MOLD_DEHUM_TRIAL: "never"}, None)
    assert mold_of(res).relevance == ClinicalRelevance.INDETERMINATE
    assert "집먼지진드기로 설명될 가능성" in mold_of(res).rationale_ko
    assert mite_of(res).relevance == ClinicalRelevance.CLINICALLY_RELEVANT, "침구 조치 호전이 진드기 근거로 반영되지 않음"

    # ⑤ 제습 후 호전 → 곰팡이 원인 확정
    res = build()
    eng.classify(res, {Q_MOLD_DAMP: "unsure", Q_MOLD_DEHUM_TRIAL: "better"}, None)
    assert mold_of(res).relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    # ⑥ 명시적 부정 → 감작만 + 진드기로 설명된다는 안내
    res = build()
    eng.classify(res, {Q_INDOOR_TIMING: "yes", Q_MOLD_DAMP: "no", Q_MOLD_SPACE: ["none"]}, None)
    assert mold_of(res).relevance == ClinicalRelevance.SENSITIZED_ONLY
    assert "집먼지진드기로 설명" in mold_of(res).rationale_ko

    # 서식지 구분(실외/실내)에 따라 회피 조언이 갈린다
    assert mold_habitat(mold_of(res)) == "outdoor"
    print("✓ 곰팡이 ↔ 집먼지진드기 감별(공간·실외 포자·환경 조치 반응 기반)")


def test_real_sctid_coverage_expanded():
    """실제 SNOMED CT SCTID 확장(22 → 147종). 코드는 tx.fhir.org(SNOMED International)로
    존재·활성 확인된 것만 넣는다. 미매핑 항원은 OMOP(CDM) 로 폴백하되 SNOMED 로 위장하지 않는다."""
    import json
    from utils.allergen_mapper import get_allergen_mapper
    root = Path(__file__).resolve().parent
    reg = json.loads((root / "data" / "allergens.json").read_text())["antigens"]
    unmapped = {x["canonical_name"] for x in
                json.loads((root / "data" / "snomed_ct_unmapped.json").read_text())["items"]}
    m = get_allergen_mapper()

    # 2026-10 에 레지스트리에 올린 항원(집먼지 추출물·약물 5종)은 아직 코드를 붙이지 않았다 — tx.fhir.org 로
    # 확인한 코드만 넣는다는 규칙 때문이다. 코드 없는 항원이 이 목록 밖에서 생기면 실패한다.
    uncoded_expected = {"House dust", "Penicillin G", "Penicillin V", "Ampicillin", "Amoxicillin", "Cefaclor"}
    covered, omop, uncoded = [], [], set()
    for a in reg:
        c = m.get_coding(a["canonical_name"], a.get("korean_name") or "")
        if not c:
            uncoded.add(a["canonical_name"])
            continue
        (covered if c["system"] == "http://snomed.info/sct" else omop).append(a["canonical_name"])
    assert uncoded == uncoded_expected, f"코딩 없음: {sorted(uncoded ^ uncoded_expected)}"
    # 2026-10: 벌독 5종(꿀벌·땅벌·쌍살벌·말벌 2종)을 tx.fhir.org $lookup 으로 확인한 SCTID 와 함께 더했다(147 → 152)
    assert len(covered) == 152 and len(omop) == 1, \
        f"SCTID/OMOP 분포가 바뀜: SCTID {len(covered)} · OMOP {len(omop)} (기대 152·1)"
    venom_codes = {a["canonical_name"]: a["coding"]["snomed_ct"] for a in reg if a["category"] == "venom"}
    assert venom_codes == {"Honey bee venom": "256439001", "Yellow jacket venom": "260193001",
                           "Paper wasp venom": "260194007", "White-faced hornet venom": "260191004",
                           "Yellow hornet venom": "260195008"}
    # 미매핑 목록은 실제 매퍼 결과와 정확히 일치해야 한다.
    # 한쪽만 고치면 문서가 코드와 어긋난다(실제로 cornflour 가 유령 항목으로 남아 있었다).
    assert set(omop) == unmapped, (
        f"미매핑 목록 불일치 — 목록에만 있음: {unmapped - set(omop)} · "
        f"목록에 빠짐: {set(omop) - unmapped}")

    # 카테고리별 대표값 — 꽃가루는 식물이 아니라 'pollen' 개념, 동물은 비듬 개념
    cases = {
        "Mugwort": ("256293000", "Mugwort pollen"),
        "Oak": ("256270006", "Oak pollen"),
        "Birch": ("256262001", "European white birch pollen"),
        "Cat dander": ("260152009", "Cat dander"),
        "Chicken": ("260165000", "Chicken feathers"),
        "Alternaria alternata": ("36703000", "Alternaria alternata"),
        "Hazelnut": ("256353000", "Hazelnut"),   # 성분(Cor a 8) 아님
        "Shrimp": ("278840001", "Shrimp"),
        # 혼합 항원은 구성 종을 알 수 없어 성분 분해가 불가능하다. 단일 종 대신
        # 더 넓지만 실재하는 개념을 쓴다 — 덜 구체적일 뿐 틀린 코드가 아니다.
        "Tree mixture 1": ("782576004", "Tree pollen"),
        "Indoor mold mixture": ("722071008", "Mold antigen"),
        "Histamine": ("54235008", "Histamine"),
        "2-spotted spider mite": ("106854009", "Family Tetranychidae"),
    }
    for name, (code, disp) in cases.items():
        c = m.get_coding(name, "")
        assert c["system"] == "http://snomed.info/sct" and c["code"] == code and c["display"] == disp, \
            f"{name} SCTID 매핑 오류: {c}"
    # OCR 수식어 흡수: 'Birch pollen' 도 같은 SCTID 로 해석
    assert m.get_coding("Birch pollen", "")["code"] == "256262001"
    print(f"✓ 실제 SNOMED CT SCTID 확장 ({len(covered)}/148 매핑, {len(omop)}종 OMOP 폴백)")


def test_result_chat_grounding_and_guardrails():
    """결과 상담 챗봇: 근거 컨텍스트 구성 + 응급 우선 + 키 없을 때 결정론적 추천 답변."""
    from services.questionnaire_service import get_questionnaire_engine, Q_INDOOR_TIMING, Q_MITE_DUST
    from services.result_chat_service import ResultChatService
    rs = get_relevance_service()
    ocr = OCRResult(
        test_type=TestType.MAST, patient=PatientInfo(name="상담", test_date="2026-06-01"),
        results=[
            _mast("Dermatophagoides farinae", "집먼지진드기(D.farinae)", 17.6, 4, AllergenCategory.MITE, idx=1),
            _mast("Dermatophagoides pteronyssinus", "집먼지진드기(D.pteronyssinus)", 8.2, 3, AllergenCategory.MITE, idx=2),
            _mast("Dog dander", "개 비듬", 0.1, 0, AllergenCategory.ANIMAL,
                  interp=InterpretationType.NEGATIVE, idx=3),
        ],
    )
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    eng.build(res, None)
    eng.classify(res, {Q_INDOOR_TIMING: "yes", Q_MITE_DUST: "yes"}, None)

    svc = ResultChatService(api_key="")          # 키 없음 = LLM 미사용 경로
    assert svc.client is None
    pinfo = {"name": "상담", "test_date": "2026-06-01", "test_type": TestType.MAST}

    # 근거 컨텍스트에는 판정·근거·회피 수칙이 들어가고, 음성 항원은 결과 밖이다
    ctx = svc.build_context(res, pinfo, None, {})
    assert "집먼지진드기" in ctx and "판정 근거:" in ctx and "회피 수칙:" in ctx
    assert "MAST" in ctx

    # 응급 표현은 다른 설명보다 먼저
    for q in ["지금 숨쉬기가 힘들어요", "I think I can't breathe", "现在呼吸困难"]:
        r = svc.answer(res, pinfo, [{"role": "user", "content": q}], None, {}, "ko")
        assert r["source"] == "emergency", f"응급 우선 실패: {q}"
        assert "119" in r["reply"] or "emergency" in r["reply"].lower()

    # 키가 없으면 자유 질문은 안내로 대체(조용한 실패 금지)
    r = svc.answer(res, pinfo, [{"role": "user", "content": "침구 관리 어떻게 하나요?"}], None, {}, "ko")
    assert r["source"] == "no_api_key"

    # 추천 질문은 키 없이도 판정 데이터에서 바로 답한다
    sg = svc.suggestions(res, "ko")
    top = [x for x in sg if x["key"] == "why_relevant"][0]
    assert top["answer"] and "집먼지진드기" in top["answer"]
    # Df/Dp 는 한 그룹으로 세고, 같은 뜻의 수칙을 두 번 쓰지 않는다
    assert "1가지" in top["answer"], top["answer"]
    tips = [l for l in top["answer"].split("\n") if l[:2] in ("1.", "2.", "3.", "4.")]
    assert len(tips) == len({t.split(".", 1)[1].strip()[:6] for t in tips}), f"중복 수칙: {tips}"
    rat = [x for x in sg if x["key"] == "rationale"][0]
    assert rat["answer"] and "판정 근거" in rat["answer"]

    # 언어별 추천 질문
    for lang in ("en", "zh"):
        s2 = svc.suggestions(res, lang)
        assert s2 and all(x["text"] for x in s2)
    print("✓ 결과 상담 챗봇(근거 고정·응급 우선·키 없이 결정론적 답변)")


def test_server_content_translation():
    """서버 생성 콘텐츠 다국어화: ko 는 무변경, 캐시 적중 시 LLM 없이 번역,
    키가 없으면 원문 유지(조용한 실패 금지), HTML 마크업은 보존."""
    from services.translation_service import TranslationService
    svc = TranslationService(api_key="")          # 키 없음 = 네트워크 호출 없음
    assert svc.client is None
    svc._cache = {}                               # 디스크 캐시와 분리해 결정론적으로 검증
    svc.save = lambda: None                       # 테스트가 캐시 파일을 건드리지 않도록

    ko_src = "침구는 55~60℃ 이상 뜨거운 물로 주 1회 세탁"
    # 1) ko 요청은 번역 경로를 타지 않는다
    assert svc.translate_batch([ko_src], "ko") == [ko_src]
    assert svc.translate_markdown("## 제목\n\n본문", "ko") == "## 제목\n\n본문"
    # 2) 키가 없고 캐시에도 없으면 원문을 그대로 돌려준다
    assert svc.translate_batch([ko_src], "en") == [ko_src]

    # 3) 캐시에 있으면 키 없이도 번역된다
    svc._cache[svc._key(ko_src, "en")] = "Wash bedding weekly in water above 55~60℃"
    assert svc.translate_batch([ko_src], "en")[0].startswith("Wash bedding")

    # 4) 구조 번역은 지정한 키만 건드린다(식별자·코드는 불변)
    q = {"id": "mite_dust", "type": "single", "title": ko_src,
         "options": [{"value": "yes", "label": ko_src}]}
    svc._cache[svc._key(ko_src, "en")] = "WASHED"
    tr = svc.translate_obj(q, "en", {"title", "label"})
    assert tr["title"] == "WASHED" and tr["options"][0]["label"] == "WASHED"
    assert tr["id"] == "mite_dust" and tr["options"][0]["value"] == "yes", "식별자가 번역됨"
    assert q["title"] == ko_src and q["options"][0]["label"] == ko_src, "입력 원본이 제자리에서 바뀜"

    # 5) HTML: 태그·스타일은 그대로, 텍스트만. <b> 는 마크다운으로 오갔다가 복원된다
    src_sentence = "검사 양성이면서 **노출 시 증상이 나타나는** 항목입니다."
    svc._cache[svc._key(src_sentence, "en")] = "Positive test with **symptoms on exposure**."
    html = ('<style>.a{color:#fff} /* 표지 */</style>'
            '<p class="desc">검사 양성이면서 <b>노출 시 증상이 나타나는</b> 항목입니다.</p>')
    out = svc.translate_html(html, "en")
    assert "<style>.a{color:#fff} /* 표지 */</style>" in out, "style 블록이 번역되어 CSS 가 훼손됨"
    assert "<b>symptoms on exposure</b>" in out, f"굵게 마크업 복원 실패: {out}"
    assert 'class="desc"' in out and "**" not in out

    # 6) 자리표시자(줄바꿈)가 유실된 번역은 채택하지 않는다
    src_br = "증상을 유발하는⟦0⟧알러젠"
    svc._cache[svc._key(src_br, "en")] = "Allergen causing symptoms"   # ⟦0⟧ 누락
    kept = svc.translate_html("<h2>증상을 유발하는<br/>알러젠</h2>", "en")
    assert "<br/>" in kept and "증상을 유발하는" in kept, f"마크업 파손 방지 실패: {kept}"
    print("✓ 서버 생성 콘텐츠 번역(ko 무변경·캐시 적중·키 없음 폴백·마크업 보존)")


def test_translation_length_mismatch_recovery():
    """모델이 배열 길이를 어겨도 묶음 전체를 버리지 않는다.

    이전 구현은 길이가 다르면 그 묶음을 통째로 포기해 사용자에게 한국어가 그대로 보였다.
    이제는 절반으로 나눠 재시도하고, 끝내 실패한 자리만 원문으로 남긴다.
    실패한 자리를 캐시에 넣지 않는 것이 핵심이다(넣으면 영영 한국어가 나온다)."""
    from services.translation_service import TranslationService
    svc = TranslationService(api_key="")
    svc._cache = {}
    svc.save = lambda: None
    svc.client = object()                 # 호출 경로를 열되 실제 네트워크는 쓰지 않는다

    src = ["가", "나", "다", "라"]
    calls = []

    # 1) 전체 묶음은 길이를 어기고, 절반으로 나누면 정상 응답하는 모델을 흉내낸다
    def flaky(_src, _lang):
        calls.append(list(_src))
        if len(_src) == len(src):
            return ["X"] * (len(_src) + 3)          # 길이 불일치
        return [t.upper() + "-" + _lang for t in _src]

    svc._call = flaky
    out = svc.translate_batch(src, "en")
    assert out == ["가-en", "나-en", "다-en", "라-en"], f"분할 재시도 실패: {out}"
    assert len(calls) == 3, f"전체 1회 + 절반 2회여야 함: {len(calls)}"
    assert svc._cache[svc._key("가", "en")] == "가-en"

    # 2) 끝까지 실패하면 그 자리는 원문을 유지하고 캐시에는 넣지 않는다
    svc2 = TranslationService(api_key="")
    svc2._cache = {}
    svc2.save = lambda: None
    svc2.client = object()
    svc2._call = lambda _src, _lang: None            # 항상 실패
    out2 = svc2.translate_batch(["가", "나"], "en")
    assert out2 == ["가", "나"], f"실패 시 원문 유지 실패: {out2}"
    assert svc2._cache == {}, "번역 실패한 원문이 캐시에 굳어짐"

    # 3) 한 항목을 여러 줄로 쪼갠 응답은 되붙여 살린다
    svc3 = TranslationService(api_key="")
    svc3._cache = {}
    svc3.save = lambda: None
    svc3.client = object()
    svc3._call = lambda _src, _lang: ["line one", "line two"]
    out3 = svc3.translate_batch(["첫 줄\n둘째 줄"], "en")
    assert out3 == ["line one\nline two"], f"여러 줄 재결합 실패: {out3}"

    print("✓ 번역 길이 불일치 복구(분할 재시도·원문 유지·캐시 오염 방지)")


def test_multiselect_scalar_answer_is_not_split_into_characters():
    """다중 선택 답변으로 문자열이 오면 글자 단위로 쪼개지 않는다.

    `/api/*` 의 answers 는 Dict[str, Any] 라 스칼라가 들어올 수 있다. 예전에는 "Apple" 을
    그대로 순회해 리포트에 '교차반응으로 **A, p, p, l, e** 섭취' 같은 문장이 나왔다.
    환자용 의료 문서에 존재하지 않는 음식이 찍히면 안 된다."""
    from services.questionnaire_service import (_multi, QP_CROSSREACT, _key as qkey,
                                                get_questionnaire_engine)
    assert _multi("Apple") == ["Apple"], "문자열이 글자 단위로 쪼개짐"
    assert _multi(["Apple", "Peach"]) == ["Apple", "Peach"]
    assert _multi(None) == [] and _multi([]) == []
    assert _multi(("a", "b")) == ["a", "b"]

    rs = get_relevance_service()
    ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="꽃"),
                    results=[_mast("Birch pollen", "자작나무 꽃가루", 5.0, 3,
                                   AllergenCategory.POLLEN, idx=1)])
    res = rs.build_assessments(ocr, None)
    eng = get_questionnaire_engine()
    specs = eng._crossreact_specs(res.assessments)
    assert specs, "자작나무 교차반응 문항이 생성되지 않음"
    qid = QP_CROSSREACT + qkey(specs[0]["lead_i"])
    food = specs[0]["cands"][0]["name"]

    as_list = eng.oas_selected_foods(res.assessments, {qid: [food]})
    as_scalar = eng.oas_selected_foods(res.assessments, {qid: food})
    assert [f["en"] for f in as_scalar] == [food], \
        f"스칼라 답변이 글자 단위로 분해됨: {[f['en'] for f in as_scalar]}"
    assert [f["en"] for f in as_scalar] == [f["en"] for f in as_list]
    print("✓ 다중 선택 스칼라 답변 방어(문자열 글자 분해 방지)")


def test_translation_cache_save_is_atomic_and_thread_safe():
    """캐시 저장이 동시 요청에 안전하고, 실패해도 기존 파일을 망가뜨리지 않는다.

    FastAPI 는 sync 엔드포인트를 스레드풀에서 돌리므로 요청 여러 개가 동시에 캐시를 고친다.
    잠금 없이 직렬화하면 순회 중 dict 가 바뀌어 터지고, 같은 경로에 바로 쓰면 쓰다가
    죽었을 때 캐시가 잘린 채 남아 배포본이 통째로 한국어가 된다."""
    import json as _json
    import tempfile
    import threading
    import services.translation_service as tsvc

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "i18n_cache.json"
        original = tsvc.CACHE_PATH
        tsvc.CACHE_PATH = path
        try:
            svc = tsvc.TranslationService(api_key="")
            svc._cache = {f"en:seed{i}": f"v{i}" for i in range(300)}
            svc._dirty = True
            svc.save()
            assert _json.loads(path.read_text())["count"] == 300

            # 저장하는 동안 다른 스레드가 캐시를 계속 고쳐도 터지지 않는다
            stop = threading.Event()
            errors = []

            def churn():
                # 키 공간을 고정해 캐시가 무한히 커지지 않게 한다(저장 비용 폭증 방지)
                i = 0
                while not stop.is_set():
                    svc._cache[f"en:x{i % 500}"] = f"v{i}"
                    i += 1

            def saver():
                try:
                    for _ in range(10):
                        svc._dirty = True
                        svc.save()
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

            t1 = threading.Thread(target=churn, daemon=True)
            t2 = threading.Thread(target=saver)
            t1.start(); t2.start(); t2.join(); stop.set(); t1.join(timeout=2)
            assert not errors, f"동시 저장 중 예외: {errors[0]!r}"

            # 저장이 실패해도 기존 파일은 그대로 남고, 다음에 다시 저장한다
            good = path.read_text()
            svc._cache = {"en:new": "v"}
            svc._dirty = True
            broken = tsvc.os.replace
            tsvc.os.replace = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
            try:
                svc.save()
            finally:
                tsvc.os.replace = broken
            assert path.read_text() == good, "저장 실패가 기존 캐시를 망가뜨림"
            assert svc._dirty is True, "저장 실패 후 다시 저장하지 않음"
            svc.save()
            assert _json.loads(path.read_text())["map"] == {"en:new": "v"}
            assert not list(path.parent.glob("*.tmp*")), "임시 파일이 남음"
        finally:
            tsvc.CACHE_PATH = original
    print("✓ 번역 캐시 저장 원자성·동시성(임시파일 교체·실패 시 원본 보존)")


def test_ocr_preserves_below_detection_limit_and_wheal_size():
    """OCR 파서가 '<0.15' 표기와 팽진 크기 원문을 보존한다.

    합성 픽스처로 정확도를 재다가 찾은 결함이다. 프롬프트가 value_text·size_text 를
    요구하지 않아 두 기능이 데이터를 못 받고 있었고, 파서도 모델이 보낸 value_text 를
    무시했다. '0.15 미만'이 '측정값 0.15'가 되면 임상적 의미가 바뀌고, 팽진 크기가
    비면 SPT Observation.component(장축·단축·평균)가 통째로 빈다."""
    from services.ocr_service import OCRService
    from config.settings import settings
    svc = OCRService(settings)

    prompt = svc._get_default_prompt()
    for key in ("value_text", "size_text", "histamine_mean_mm"):
        assert key in prompt, f"OCR 프롬프트가 {key} 를 요구하지 않음"

    # 1) 모델이 value=null, value_text='<0.15' 로 정확히 답한 경우
    data = {"test_type": "MAST", "patient": {"name": "홍길동"}, "results": [
        {"index": 1, "allergen_name": "D. farinae (집먼지진드기)",
         "class": 0, "value": None, "value_text": "<0.15", "unit": "IU/ml"},
        {"index": 2, "allergen_name": "Cat dander (고양이 비듬)",
         "class": 3, "value": 7.14, "value_text": None, "unit": "IU/ml"},
    ]}
    out = svc._parse_ocr_result(data)
    r0, r1 = out.results[0], out.results[1]
    assert r0.value_text == "<0.15", f"검출한계 미만 원문 유실: {r0.value_text!r}"
    assert r0.value is None, f"'<0.15' 가 측정값 {r0.value} 로 승격됨"
    assert r1.value == 7.14 and r1.value_text is None

    # 2) 예전 방식(value 에 문자열)도 계속 받아준다
    old_style = {"test_type": "MAST", "patient": {}, "results": [
        {"index": 1, "allergen_name": "Birch", "class": 0, "value": "<0.35", "unit": "kU/L"}]}
    assert svc._parse_ocr_result(old_style).results[0].value_text == "<0.35"

    # 3) SPT 팽진 크기 원문에서 장축·단축·평균이 나온다
    spt = {"test_type": "SPT", "patient": {"histamine_mean_mm": 4.0}, "results": [
        {"index": 1, "allergen_name": "D. farinae", "size_text": "4.5x3", "unit": "mm"},
        {"index": 2, "allergen_name": "Birch", "size_text": None, "unit": "mm"}]}
    sr = svc._parse_ocr_result(spt).results
    assert sr[0].size_text == "4.5x3" and sr[0].mean_mm == 3.75, \
        f"팽진 크기 파싱 실패: {sr[0].size_text!r} mean={sr[0].mean_mm}"
    assert sr[1].mean_mm is None, "반응 없는 행에 크기를 지어냄"
    print("✓ OCR 검출한계 미만 표기·팽진 크기 원문 보존")


def test_chinese_and_english_report_support():
    """중국어·영어 결과지도 항원 매핑과 등급 해석이 된다.

    영어·중국어 합성 픽스처를 만들어 재 보니 중국어 결과지가 재현율 0% 였다. OCR 은
    중국어를 정확히 읽는데(户尘螨·猫毛皮屑) 레지스트리에 중국어명이 없어 매핑이 전부
    실패했고, 그러면 지식베이스 조회·감별 판정·SNOMED 코딩이 함께 무너진다.
    등급도 나라마다 표기가 달라(중국 '+++' · '3级', 영어 'Class 3') 숫자만 받으면
    중국어 양성 결과가 등급 없음으로 떨어진다."""
    from utils.allergen_mapper import get_allergen_mapper
    from models.schemas import normalize_class_token, determine_interpretation

    m = get_allergen_mapper()
    for zh, expect in (("户尘螨", "Dermatophagoides pteronyssinus"),
                       ("粉尘螨", "Dermatophagoides farinae"),
                       ("猫毛皮屑", "Cat dander"),
                       ("交链孢霉", "Alternaria alternata"),
                       ("矮豚草", "Ragweed"),
                       ("花生", "Peanut")):
        got = m.find_allergen(zh)
        assert got and got.canonical_name == expect, f"중국어 항원 매핑 실패: {zh} -> {got}"

    # 등급 표기 정규화 — 나라별 표기를 모두 0-6 으로 접는다
    for token, expect in ((3, 3), ("3", 3), ("3.0", 3), ("Class 3", 3), ("3급", 3),
                          ("3级", 3), ("+++", 3), ("+", 1), ("++++++", 6), ("Ⅲ", 3),
                          ("", None), (None, None), ("7", None)):
        assert normalize_class_token(token) == expect, f"등급 정규화 실패: {token!r}"

    # 중국식 '+' 등급만 있고 수치가 없어도 양성으로 판정된다
    pos = determine_interpretation(test_type=TestType.MAST, class_value="++", value=None)
    neg = determine_interpretation(test_type=TestType.MAST, class_value="阴性", value=None)
    assert pos == InterpretationType.POSITIVE, f"'++' 가 양성으로 안 읽힘: {pos}"
    assert neg == InterpretationType.NEGATIVE, f"'阴性' 이 음성으로 안 읽힘: {neg}"

    # FHIR component 도 같은 정규화를 쓴다(숫자만 받으면 '+++' 가 통째로 빠진다)
    from services.fhir_service import FHIRService
    assert FHIRService._class_int("+++") == 3 and FHIRService._class_int("3级") == 3

    # OCR 프롬프트가 비한국어 표기 규칙을 담고 있다
    from services.ocr_service import OCRService
    from config.settings import settings
    prompt = OCRService(settings)._get_default_prompt()
    for key in ("免疫印迹法", "阴性", "FSU", "Phadia"):
        assert key in prompt, f"OCR 프롬프트에 {key} 규칙 없음"
    print("✓ 중국어·영어 결과지 지원(항원 매핑·등급 표기 정규화·프롬프트 규칙)")


def test_parenthetical_allergen_names_map():
    """결과지가 인쇄하는 괄호 표기 그대로도 항원이 매핑된다.

    이미지 한 장을 끝까지 통과시켜 보니(scripts/pipeline_from_image.py) 한국어·영어·중국어
    모두 행의 3분의 1 가량이 매핑에 실패했다. 실제 결과지는 항원명을 거의 항상 괄호와 함께
    인쇄하는데('Birch (t3)', 'D. farinae(미국집먼지진드기)', '户尘螨(尘螨)') 그 형태로는
    어느 표에도 없었다. 매핑이 끊기면 지식베이스·문진·판정·SNOMED 코딩이 함께 빈다."""
    from utils.allergen_mapper import get_allergen_mapper
    m = get_allergen_mapper()

    cases = [
        ("Birch (t3)", "Birch"),                       # 영어 + Phadia 코드
        ("Birch(자작나무)", "Birch"),                    # 영어 + 한글명
        ("Alder (오리나무)(T2)", "Alder"),               # 괄호 두 번
        ("D. farinae(미국집먼지진드기)", "Dermatophagoides farinae"),
        ("A. alternata (m6)", "Alternaria alternata"),  # 속명 약어 + 코드
        ("C. herbarum (m2)", "Cladosporium herbarum"),
        ("户尘螨(尘螨)", "Dermatophagoides pteronyssinus"),   # 중국어 + 괄호
    ]
    for printed, expect in cases:
        got = m.find_allergen(printed)
        assert got and got.canonical_name == expect, \
            f"괄호 표기 매핑 실패: {printed!r} -> {got.canonical_name if got else None}"

    # 정규명 자체에 괄호가 있는 항원을 망가뜨리지 않는다
    maize = m.find_allergen("Maize (corn)")
    assert maize and maize.canonical_name == "Maize (corn)", f"정규명 훼손: {maize}"

    # 괄호 안이 의미 없는 코드뿐이면 엉뚱한 항원으로 끌려가지 않는다
    assert m.find_allergen("존재하지않는항원(zz9)") is None
    print("✓ 괄호 표기 항원명 매핑(코드·한글명·중국어·이중 괄호)")


def test_tested_negatives_kept_for_chat_report_and_fhir():
    """음성도 결과다 — '검사 안 함'과 구분돼야 한다.
    회귀: 개 sIgE 0.1(class 0) 인데 챗봇이 '강아지는 이 검사에 없다'고 답했다(양성만 남겼기 때문)."""
    from services.result_chat_service import get_result_chat_service
    from services.report_service import get_report_service
    from services.fhir_service import FHIRService
    ocr = build_case()
    # SPT 식 빈칸·대조액·class/수치 충돌 행을 더한다
    ocr.results.append(_mast("Total IgE", "총 IgE", 120.0, None, AllergenCategory.OTHER,
                             interp=InterpretationType.UNKNOWN, idx=6))
    ocr.results.append(_mast("Horse dander", "말 비듬", 0.64, 0, AllergenCategory.ANIMAL,
                             interp=InterpretationType.NEGATIVE, idx=7))
    rs = get_relevance_service()
    res = rs.build_assessments(ocr, None)
    neg = {n.allergen_name: n for n in res.tested_negatives}
    assert "Dog dander" in neg and neg["Dog dander"].status == "negative", neg
    assert "Total IgE" not in neg, "총 IgE 는 항원이 아니다"
    # class 0 인데 수치 0.64 — OCR 충돌은 음성으로 단정하지 않는다
    assert neg["Horse dander"].status == "equivocal", neg["Horse dander"]

    ctx = get_result_chat_service().build_context(res, {"name": "테스트"})
    assert "검사했고 음성" in ctx and "개 비듬 (Dog dander)" in ctx, ctx[-600:]
    assert "미검사" in ctx

    md = get_report_service().build_patient_report_markdown(res, {"name": "테스트"}, None, "ko")
    assert "## ⚫ 검사했고 음성인 항목" in md and "개 비듬" in md.split("## ⚫")[1][:400]
    assert "| ⚫ 음성 |" in md

    fs = FHIRService()
    rs_q = __import__("services.questionnaire_service", fromlist=["x"]).get_questionnaire_engine()
    rs_q.classify(res, {}, None)
    b = fs.build_bundles_from_relevance(ocr, res, None, [])
    codes = {}
    for e in b["observation_bundle"]["entry"]:
        r = e["resource"]
        codes[r["code"]["text"].split(" - ")[-1]] = [c["coding"][0]["code"] for c in r.get("interpretation", [])]
    assert codes["Dog dander"] == ["NEG"], codes
    assert codes["Horse dander"] == ["IND"], codes
    assert "screening_bundle" not in b
    print("✓ 음성 결과 보존(챗봇 '검사함·음성' vs '미검사' 구분·리포트 음성 섹션·FHIR NEG/IND)")


def test_spt_blank_wheal_is_negative_not_unknown():
    """SPT 입력폼의 빈칸은 '반응 없음'이다. 예전 FHIR 은 NEG 코드에 display 'Unknown' 을 붙였다."""
    from services.relevance_service import RelevanceService
    blank = AllergenResult(index=1, raw_text="Oak", allergen_name="Oak", size_text=None,
                           interpretation=InterpretationType.UNKNOWN)
    small = AllergenResult(index=2, raw_text="Elm", allergen_name="Elm", size_text="2.5x2", mean_mm=2.25,
                           interpretation=InterpretationType.EQUIVOCAL)
    big = AllergenResult(index=3, raw_text="Birch", allergen_name="Birch", size_text="5x4", mean_mm=4.5,
                         interpretation=InterpretationType.POSITIVE)
    assert RelevanceService.result_status(blank, TestType.SPT) == "negative"
    assert RelevanceService.result_status(small, TestType.SPT) == "equivocal"
    assert RelevanceService.result_status(big, TestType.SPT) == "positive"
    print("✓ SPT 빈칸=음성, 2-3mm=경계")


def test_screening_maps_to_fhir_condition_symptom_and_questionnaire():
    """문진의 기저 질환·증상이 FHIR 로 남아야 한다. SNOMED 코드는 tx.fhir.org $lookup 으로 확인한 값."""
    from services.fhir_service import FHIRService
    sc = ScreeningProfile(allergic_diseases=["allergic_rhinitis", "chronic_urticaria", "anaphylaxis", "none"],
                          organ_systems=["nasal", "gi"], symptom_severity="moderate",
                          current_medications=["antihistamine"], pets=["dog"],
                          residence_country="KR", residence_region="seoul")
    b = FHIRService().build_screening_bundle(sc, "p1", "테스트", "2026-06-01", {"q1": "yes"})
    res = [e["resource"] for e in b["entry"]]
    conds = {r["code"]["coding"][0]["code"]: r for r in res if r["resourceType"] == "Condition"}
    assert set(conds) == {"61582004", "51611005", "39579001"}, conds.keys()  # 만성 두드러기는 51611005(402408009 는 급성)
    assert conds["39579001"]["clinicalStatus"]["coding"][0]["code"] == "resolved"   # 아나필락시스는 병력
    assert all(c["verificationStatus"]["coding"][0]["code"] == "provisional" for c in conds.values())
    obs = [r for r in res if r["resourceType"] == "Observation"]
    assert {o["code"]["coding"][0]["code"] for o in obs} == {"249307003", "267045008"}
    qr = [r for r in res if r["resourceType"] == "QuestionnaireResponse"][0]
    links = {i["linkId"] for i in qr["item"]}
    assert {"allergic_diseases", "organ_systems", "current_medications", "pets",
            "residence_country", "allergen-q/q1"} <= links, links
    print("✓ 문진 → FHIR Condition·Observation(survey)·QuestionnaireResponse")


def test_trim_sentences_never_cuts_mid_sentence():
    """카드뉴스가 '온도 20~2…' 처럼 문장 중간에서 잘리던 회귀."""
    from utils.text_utils import trim_sentences
    t = ("사람 피부 각질을 먹고 사는 0.2~0.3mm 크기의 진드기입니다. 침구에 많습니다. "
         "온도 20~25℃, 습도 70% 이상에서 잘 번식합니다.")
    for n in (10, 40, 60, 90, 300):
        out = trim_sentences(t, n)
        assert "…" not in out and out.endswith("."), (n, out)
        assert out in t
    assert trim_sentences(t, 300) == t
    assert "0.2~0.3mm" in trim_sentences(t, 10)   # 소수점에서 나뉘지 않는다
    print("✓ 문장 경계에서만 줄이기")


def test_ontology_disease_knowledge_in_report_and_cardnews():
    """온톨로지 질환 일반 정보를 리포트·카드뉴스에 싣는다 — 환자가 고른 질환만, 검토 전임을 밝히고.
    요약 파일은 손으로 고른 라벨 대응표로 만든다. LLM 선별이 천식의 흡입 스테로이드를 '비강 스테로이드'로
    옮기고 두드러기 항히스타민제를 '유발 요인 피하기'로 옮긴 적이 있어, 그 실수를 고정해 막는다."""
    import json as _json
    from services.ontology_service import disease_summaries_for, load_disease_summaries
    from services.report_service import get_report_service
    from services.cardnews_service import get_cardnews_service
    data = load_disease_summaries()
    assert data.get("review_status") == "candidate"
    blob = _json.dumps(data, ensure_ascii=False).lower()
    for drug in ("montelukast", "loratadine", "salbutamol", "dupilumab", "hydroxyzine", "diphenhydramine"):
        assert f'"ko": "{drug}' not in blob, drug
    asthma = data["topics"]["asthma"]
    assert all("비강" not in x["ko"] for x in asthma["management"]), asthma["management"]
    for t in data["topics"].values():
        for field in ("symptoms", "evaluation", "management", "related"):
            for x in t.get(field, []):
                assert x["claims"], f"근거 claim 없음: {x}"      # 추적 가능해야 한다

    sc = ScreeningProfile(allergic_diseases=["allergic_rhinitis", "food_allergy"])
    assert [d["topic"] for d in disease_summaries_for(sc)] == ["allergic rhinitis"]
    assert [d["topic"] for d in disease_summaries_for(None)] == ["allergy"]

    res = get_relevance_service().build_assessments(build_case(), sc)
    md = get_report_service().build_patient_report_markdown(res, {"name": "테스트"}, sc, "ko")
    sec = md.split("## 📚 알아두면 좋은 질환 정보")[1].split("## 4️⃣")[0]
    assert "알레르기 비염" in sec and "전문가 검토 전" in sec and "wikipedia.org" in sec
    assert "천식" not in sec.split("함께 나타날 수 있는 질환")[0]   # 고르지 않은 질환을 끌어오지 않는다
    html = get_cardnews_service().generate_html(res, {"name": "테스트"}, sc)
    assert 'section knowledge' in html and "검토 전" in html
    print("✓ 온톨로지 질환 일반 정보 → 리포트·카드뉴스(고른 질환만·검토 전 표기·약 이름 없음)")


def test_ocr_validation_rules_and_double_read_merge():
    """OCR 검증 규칙 — 값을 고치지 않고 의심 표시만 단다(확인 화면에서 강조).
    2026-09-14 평가의 실제 오류를 고정한다: '.48'→4.8, 'Class 0/1' 막대→class 1, 행 밀림, 검사자 이름."""
    from services.ocr_validation import parse_printed_number, validate, merge_double_read, class_from_value
    from services.ocr_service import OCRService
    from config.settings import settings
    assert parse_printed_number(".48") == 0.48 and parse_printed_number("0,48") == 0.48
    assert parse_printed_number("<0.35") is None and parse_printed_number("12.23") == 12.23
    assert [class_from_value(v) for v in (0.1, 0.35, 0.7, 3.5, 17.5, 50, 100)] == [0, 1, 2, 3, 4, 5, 6]

    svc = OCRService.__new__(OCRService)      # 모델 호출 없이 파서만 쓴다
    svc.settings = settings
    raw = {"test_type": "MAST",
           "patient": {"name": "최재원", "name_label": "검사자", "test_date": "2026-01-20"},
           "results": [
               # 영어 결과지: 인쇄 '.48' 을 모델이 4.8 로 옮김 → 인쇄 문자열을 택하고 표시
               {"no": "1", "allergen_name": "Dog dander (e5)", "value": 4.8, "value_raw": ".48", "class": None},
               # 막대 'Class 0/1' 을 class 1 로 읽음 → 수치(0.26)와 안 맞음
               {"no": "2", "allergen_name": "Alternaria alternata (m6)", "value": 0.26, "value_raw": ".26", "class": 1},
               {"no": "4", "allergen_name": "Birch (t3)", "value": 3.0, "value_raw": "3.0", "class": 2},
               {"no": "5", "allergen_name": "Timothy (g6)", "value": None, "value_raw": "<.01", "class": 0},
               {"no": "6", "allergen_name": "Oak (t7)", "value": 0.68, "value_raw": "0.68", "class": 1},
           ]}
    ocr = svc._parse_ocr_result(raw)
    rows = {r.allergen_name.split(" (")[0]: r for r in ocr.results}
    validate(ocr, raw_patient=raw["patient"])
    assert rows["Dog dander"].value == 0.48, rows["Dog dander"].value
    assert "value_raw_mismatch" in rows["Dog dander"].review_flags, rows["Dog dander"].review_flags
    assert "class_value_mismatch" in rows["Alternaria alternata"].review_flags
    assert not rows["Birch"].review_flags                                # 3.0 은 class 2 경계 안 — 맞는 행
    assert rows["Timothy"].value is None and rows["Timothy"].value_text == "<.01"
    assert not rows["Oak"].review_flags                                  # 맞는 행에는 표시가 없어야 한다
    rv = ocr.metadata["review"]
    assert "patient_name_from_staff" in rv["doc_flags"] and rv["missing_row_numbers"] == [3]
    assert rv["needs_review"]

    # 두 번 읽기: 값이 다르면 표시 + 다른 판독값 메모, 두 번째에만 있는 행은 추가
    second = svc._parse_ocr_result({"test_type": "MAST", "patient": {}, "results": [
        {"allergen_name": "Oak (t7)", "value": 6.8, "class": 3},
        {"allergen_name": "Elm (t8)", "value": 3.46, "class": 2},
    ]})
    first = svc._parse_ocr_result({"test_type": "MAST", "patient": {}, "results": [
        {"allergen_name": "Oak (t7)", "value": 0.68, "class": 1},
    ]})
    st = merge_double_read(first, second)
    oak = [r for r in first.results if r.allergen_name.startswith("Oak")][0]
    elm = [r for r in first.results if r.allergen_name.startswith("Elm")][0]
    assert "double_read_mismatch" in oak.review_flags and "6.8" in (oak.note or "")
    assert "second_read_only" in elm.review_flags and st["added"] == 1
    print("✓ OCR 검증 규칙(인쇄값 우선·class↔수치·빠진 행·검사자 이름) + 두 번 읽기 비교")


def test_mapper_splits_unbracketed_english_korean_names():
    """OCR 이 괄호를 빠뜨리거나 한글명을 지어내 붙인 'Fusarium 붉은점박이곰팡이' 도 영문으로 매핑한다.
    (인쇄보고서 한 장이 34/69 행만 매핑되던 원인)"""
    from utils.allergen_mapper import get_allergen_mapper
    m = get_allergen_mapper()
    for printed, want in [("Fusarium 붉은점박이곰팡이", "Fusarium"),
                          ("T. putrescentiae 건분진드기", "Tyrophagus putrescentiae"),
                          ("M. racemosus 쿠르바리아", "Mucor racemosus"),
                          ("Dog(개)", "Dog dander"), ("바퀴벌레 혼합", "Cockroach, Mix")]:
        got = m.find_allergen(printed)
        assert got and got.canonical_name == want, (printed, got and got.canonical_name)
    print("✓ 괄호 없는 '영문 한글' 항원명 매핑 + 별칭(개·바퀴벌레 혼합)")


def test_llm_backend_selection_and_no_secret_leak():
    """AI 엔진 선택 — OpenAI / 연구실 Ollama. 요청 헤더로 고르고, 화면에는 키·주소를 내보내지 않는다."""
    from services import llm_backend as L
    from config.settings import settings
    assert L.normalize("OLLAMA") == "ollama" and L.normalize("local") == "ollama"
    assert L.normalize("gpt") is None and L.normalize("") is None
    with L.use("ollama"):
        if L.is_available("ollama"):
            assert L.active() == "ollama" and L.vision_model() == settings.ollama_vision_model
            assert L.chat_model() == settings.ollama_chat_model
    d = L.describe()
    blob = str(d)
    assert set(d["backends"]) == {"openai", "ollama"}
    for secret in (settings.ollama_api_key, settings.openai_api_key, settings.ollama_base_url):
        if secret:
            assert secret not in blob, "키·주소가 화면용 응답에 섞였다"
    # http 연결은 암호화되지 않았다고 표시해야 한다
    if (settings.ollama_base_url or "").startswith("http://"):
        assert d["backends"]["ollama"]["encrypted"] is False

    # 번역 호출이 gpt-5 계열에 temperature 를 넘기지 않는다(예전엔 오류로 한국어가 남았다)
    calls = []

    class FakeCompletions:
        def create(self, **kw):
            calls.append(kw)
            class R:  # noqa: D401
                choices = [type("C", (), {"message": type("M", (), {"content": "{}"})()})()]
            return R()

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    orig = L.client
    L.client = lambda backend=None: FakeClient()
    try:
        with L.use("openai"):
            L.complete_chat([{"role": "user", "content": "x"}], model="gpt-5.6-luna", temperature=0,
                            json_mode=True, max_tokens=4000)
            L.complete_chat([{"role": "user", "content": "x"}], model="gpt-4o-mini", temperature=0)
    finally:
        L.client = orig
    assert "temperature" not in calls[0] and "max_completion_tokens" in calls[0]
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[1]["temperature"] == 0 and "max_tokens" in calls[1]
    print("✓ AI 엔진 선택(OpenAI/Ollama)·키 비노출·gpt-5 계열 파라미터")


def test_class_token_negative_words_map_to_zero():
    """중국어 결과지에서 모델이 등급 칸에 '阴性'을 적으면 class 가 비던 문제(gpt-5.4 재측정에서 발견)."""
    from models.schemas import normalize_class_token
    for tok in ("阴性", "陰性", "음성", "Negative", "-"):
        assert normalize_class_token(tok) == 0, tok
    assert normalize_class_token("阳性") is None and normalize_class_token("양성") is None
    assert normalize_class_token("+++") == 3 and normalize_class_token("Class 2") == 2
    print("✓ 등급 칸의 음성 판정어 → class 0")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
        except AssertionError as e:
            failed += 1
            print(f"✗ {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"✗ {t.__name__}: ERROR {e}")
    print("\n" + ("ALL TESTS PASSED ✅" if failed == 0 else f"{failed} TEST(S) FAILED ❌"))
    sys.exit(1 if failed else 0)
