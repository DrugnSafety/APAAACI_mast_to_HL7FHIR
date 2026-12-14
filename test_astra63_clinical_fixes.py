"""astra-6.3 검토(2026-12-12)의 임상 판정 지적 — 재현 테스트.

  CLIN-01        판정을 미룬 갑각류에 '소량부터 먹어 보라'는 집에서 하는 유발시험 안내를 싣지 않는다.
  CLIN-04        전신 증상 응급 안내는 거주국의 응급번호를 쓰고, 적신호가 하나만 있어도 행동하게 한다.
  CLIN-05        전신·아나필락시스·범위를 모르는 음식 반응에 '익히면 괜찮다'는 안심 문장을 붙이지 않는다.
  CLIN-06/FHIR-02 같은 교차반응 음식은 가장 심한 반응으로 합친다(항원 순서와 무관).
  CLIN-07        SPT 양성은 음성 대조(생리식염수)보다 3mm 이상 클 때다.
  CLIN-08/FHIR-05 '음식 전신 반응 있음' 한 가지 답으로 고르지 않은 음식을 확정하지 않는다.
  CLIN-10        한국 밖 거주자의 꽃가루 판정은 거주 지역의 시기로 한다.
  FHIR-04        '>100'(class 없음)은 양성, '<1.0' 은 음성이 아니다, '<0.35' 는 음성.
  WEB-04         부모 답이 바뀌어 숨겨진 후속 문항의 답은 판정에 쓰지 않는다.

LLM·연구실 서버는 부르지 않는다.
"""
import html as html_lib
import re

import pytest
from fastapi.testclient import TestClient

import server
from config.settings import settings
from models.schemas import (AllergenResult, ClinicalRelevance, OCRResult, PatientInfo, ScreeningProfile,
                            TestType)
from services import care_guidance_service as cg
from services.fhir_service import FHIRService
from services.questionnaire_service import get_questionnaire_engine
from services.relevance_service import RelevanceService, get_relevance_service
from services.report_service import get_report_service

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "app_db_path", tmp_path / "app.sqlite3")
    monkeypatch.setattr(settings, "i18n_db_path", tmp_path / "localized.sqlite3")
    monkeypatch.setattr(settings, "storage_enabled", True)
    monkeypatch.setattr(settings, "i18n_background", False)
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "llm_backend", "openai")
    monkeypatch.setattr(settings, "ollama_base_url", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    return TestClient(server.app, headers=ORIGIN, raise_server_exceptions=False)


def _row(i, name, value=5.0, cls=3, **kw):
    return {"index": i, "raw_text": name, "allergen_name": name, "value": value, "class": cls,
            "interpretation": "Positive", **kw}


def _body(rows, answers=None, screening=None, test_type="MAST", **extra):
    scr = {"allergic_diseases": [], "current_medications": [], "organ_systems": [], "pets": [], **(screening or {})}
    return {"ocr": {"test_type": test_type, "patient": {"name": "김환자", "test_date": "2026-06-15"}, "results": rows},
            "screening": scr, "answers": answers or {}, **extra}


def _post(client, path, body):
    r = client.post(path, json=body)
    assert r.status_code == 200, (r.status_code, r.text[:400])
    return r.json()


def _text(html_text):
    body = html_text[html_text.find("<body"):]
    body = re.sub(r"<(script|style).*?</\1>", " ", body, flags=re.S)
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", body)))


def _mast(names, **row_kw):
    rows = [AllergenResult(index=i + 1, raw_text=n, allergen_name=n, value=5.0, interpretation="Positive",
                           **{"class": 3}, **row_kw) for i, n in enumerate(names)]
    return OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t", test_date="2026-06-15"), results=rows)


def _classified(names, answers, screening=None):
    res = get_relevance_service().build_assessments(_mast(names), screening)
    get_questionnaire_engine().classify(res, answers, screening)
    return res


def _by(res, name):
    return next(a for a in res.assessments if a.allergen_name == name)


# ---------------------------------------------------------------------------
# CLIN-01 — 먹어 본 적 없는 갑각류에 집에서 먹어 보는 유발시험을 권하지 않는다
# ---------------------------------------------------------------------------
HOME_CHALLENGE = re.compile(r"소량부터|조금씩\s*(먹|섭취)|먹어\s*보(세요|면서|고)|섭취해\s*반응을\s*관찰|try a small")


class TestClin01NoHomeChallenge:
    BODY = _body([_row(1, "Shrimp", 60.0, 5)], {"shellfish_react__agn0": "never"})

    def test_rationale_directs_to_clinic_before_eating(self):
        a = _classified(["Shrimp"], {"shellfish_react__agn0": "never"}).assessments[0]
        assert a.relevance == ClinicalRelevance.INDETERMINATE
        assert not HOME_CHALLENGE.search(a.rationale_ko), a.rationale_ko
        assert "진료" in a.rationale_ko and "먹지 마세요" in a.rationale_ko, a.rationale_ko

    def test_report_and_chat_have_no_home_challenge(self, client):
        out = _post(client, "/api/classify", self.BODY)
        md = out["report_markdown"]
        assert "관찰이 필요한 알러젠" in md and not HOME_CHALLENGE.search(md)
        chat = _post(client, "/api/chat", {**self.BODY, "messages": [{"role": "user", "content": "안녕하세요"}]})
        answers = " ".join(s.get("answer") or "" for s in chat["suggestions"])
        assert "새우" in answers and not HOME_CHALLENGE.search(answers), answers


# ---------------------------------------------------------------------------
# CLIN-04 — 전신 증상 응급 안내: 거주국 응급번호 · 적신호 하나로도 · 에피네프린
# ---------------------------------------------------------------------------
class TestClin04EmergencyLine:
    @staticmethod
    def _urgent(country):
        res = _classified(["Peanut"], {"food_symptoms__agn0": ["anaphylaxis"]})
        scr = ScreeningProfile(organ_systems=["systemic"], residence_country=country)
        return next(s["urgent"] for s in cg.symptom_guidance(res.assessments, scr) if s["organ"] == "systemic")

    def test_us_resident_gets_911_not_119(self):
        line = self._urgent("US")
        assert "911" in line and "119" not in line, line

    def test_korean_resident_gets_119(self):
        line = self._urgent("KR")
        assert "119" in line and "911" not in line, line

    def test_unknown_residence_names_both(self):
        line = self._urgent(None)
        assert "119" in line and "911" in line, line

    def test_one_red_flag_is_enough_and_epinephrine_is_named(self):
        line = self._urgent("KR")
        assert "함께 오면" not in line, "세 증상이 함께 올 때만 행동하라고 하면 안 된다"
        assert "하나라도" in line and "에피네프린 자가주사기" in line, line
        for flag in ("숨", "목소리", "실신"):
            assert flag in line, (flag, line)

    def test_report_and_both_decks_carry_the_us_line(self, client):
        body = _body([_row(1, "Peanut", 20.0, 4)], {"food_symptoms__agn0": ["anaphylaxis"]},
                     {"organ_systems": ["systemic"], "residence_country": "US", "residence_region": "TX"})
        quest = _post(client, "/api/classify", {**body, "ui": "quest"})
        classic = _post(client, "/api/classify", {**body, "ui": "classic"})
        for text in (quest["report_markdown"], _text(quest["cardnews_html"]), _text(classic["cardnews_html"])):
            assert "119를 부르거나" not in text
            assert "911" in text and "에피네프린 자가주사기가 있으면" in text


# ---------------------------------------------------------------------------
# CLIN-05 — 전신·아나필락시스·범위 모름에는 '익히면 괜찮다'를 붙이지 않는다
# ---------------------------------------------------------------------------
COOKING = re.compile(r"익히면\s*대개|가열\s*시\s*증상이\s*줄")


class TestClin05NoCookingReassurance:
    BASE = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"]}

    def _report(self, res):
        return get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)

    def test_anaphylaxis_food_gets_no_cooking_reassurance(self):
        res = _classified(["Birch"], {**self.BASE, "crossreact_sev__agn0": "anaphylaxis"})
        a = res.assessments[0]
        assert a.oas_foods == ["사과"]
        md = self._report(res)
        assert not COOKING.search(a.rationale_ko), a.rationale_ko
        assert not COOKING.search(md)
        assert "익혀도" in md and "진료에서 확인하기 전에는 다시 먹지 마세요" in md

    def test_unanswered_scope_counts_as_unknown(self):
        res = _classified(["Birch"], dict(self.BASE))
        a = res.assessments[0]
        assert a.crossreact_severity is None, "답하지 않은 증상 범위를 '입·목 국소'로 지어내지 않는다"
        assert not COOKING.search(a.rationale_ko) and not COOKING.search(self._report(res))

    def test_oral_only_food_keeps_the_cooking_note(self):
        res = _classified(["Birch"], {**self.BASE, "crossreact_sev__agn0": "oral"})
        assert COOKING.search(res.assessments[0].rationale_ko)
        assert "익히면 대개 괜찮아지지만" in self._report(res)

    def test_same_food_severe_under_another_pollen_wins(self):
        """자작(입·목)과 참나무(아나필락시스)가 같은 사과를 골랐다 — 자작 쪽 문장도 안심시키지 않는다."""
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "crossreact__agn1": ["Apple"], "crossreact_sev__agn1": "anaphylaxis"}
        res = _classified(["Birch", "Oak"], ans)
        for a in res.assessments:
            assert not COOKING.search(a.rationale_ko), (a.allergen_name, a.rationale_ko)
        assert not COOKING.search(self._report(res))


# ---------------------------------------------------------------------------
# CLIN-06 / FHIR-02 — 같은 음식은 가장 심한 반응으로 합친다
# ---------------------------------------------------------------------------
class TestClin06CrossFoodMerge:
    @staticmethod
    def _apple(sev0, sev1):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": sev0,
               "crossreact__agn1": ["Apple"], "crossreact_sev__agn1": sev1}
        ocr = _mast(["Birch", "Oak"])
        res = get_relevance_service().build_assessments(ocr, None)
        eng = get_questionnaire_engine()
        eng.classify(res, ans, None)
        items = eng.crossreactive_food_items(res.assessments, ans)
        apples = [it for it in items if it["ko"] == "사과"]
        bundle = FHIRService().build_bundles_from_relevance(ocr, res, None, items)
        ai = [e["resource"] for e in bundle["allergy_intolerance_bundle"]["entry"] if e["resource"]["code"]["text"] == "사과"]
        return apples, ai

    @pytest.mark.parametrize("sev0,sev1", [("oral", "anaphylaxis"), ("anaphylaxis", "oral")])
    def test_highest_severity_regardless_of_order(self, sev0, sev1):
        apples, ai = self._apple(sev0, sev1)
        assert len(apples) == 1 and apples[0]["severity"] == "anaphylaxis", apples
        assert set(apples[0]["pollens"]) == {"자작나무 꽃가루", "참나무 꽃가루"}, apples
        assert len(ai) == 1 and ai[0]["criticality"] == "high" and ai[0]["reaction"][0]["severity"] == "severe"

    def test_existing_fields_are_kept(self):
        apples, _ai = self._apple("oral", "systemic")
        assert {"en", "ko", "pollens", "severity", "source"} <= set(apples[0]) and apples[0]["source"] == "pollen"
        assert apples[0]["severity"] == "systemic" and apples[0]["severity_known"] is True


# ---------------------------------------------------------------------------
# CLIN-07 — SPT 양성: 음성 대조보다 3mm 이상
# ---------------------------------------------------------------------------
def _spt(rows, histamine=6.0, saline=1.0):
    return OCRResult(test_type=TestType.SPT, results=rows,
                     patient=PatientInfo(name="t", test_date="2026-06-15", histamine_mean_mm=histamine,
                                         negative_control_mean_mm=saline))


class TestClin07SalineAdjustedSpt:
    def test_three_mm_over_one_mm_saline_is_not_plainly_positive(self):
        peanut = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", mean_mm=3.0,
                                interpretation="Positive")
        res = get_relevance_service().build_assessments(_spt([peanut]))
        assert res.assessments == []
        neg = [n for n in res.tested_negatives if n.allergen_name == "Peanut"]
        assert neg and neg[0].status == "equivocal", "대조 보정 전에만 양성인 결과는 '판독 확인 필요'로"

    def test_four_mm_over_saline_is_positive(self):
        peanut = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)
        res = get_relevance_service().build_assessments(_spt([peanut]))
        assert [a.allergen_name for a in res.assessments] == ["Peanut"]

    def test_saline_given_as_a_result_row(self):
        rows = [AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", mean_mm=6.0),
                AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", mean_mm=1.0),
                AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=3.0)]
        ocr = OCRResult(test_type=TestType.SPT, results=rows, patient=PatientInfo(name="t"))
        assert RelevanceService.negative_control_mm(ocr) == 1.0
        res = get_relevance_service().build_assessments(ocr)
        assert res.assessments == [] and res.control_check["status"] == "ok"

    def test_without_saline_value_the_rule_is_unchanged(self):
        peanut = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", mean_mm=3.0)
        res = get_relevance_service().build_assessments(_spt([peanut], saline=None))
        assert [a.allergen_name for a in res.assessments] == ["Peanut"]
        assert RelevanceService.result_status(peanut, TestType.SPT) == "positive"

    def test_result_status_accepts_the_saline_value(self):
        r = AllergenResult(index=1, raw_text="x", allergen_name="Peanut", mean_mm=3.0, interpretation="Positive")
        assert RelevanceService.result_status(r, TestType.SPT, negative_control_mm=1.0) == "equivocal"
        assert RelevanceService.result_status(r, TestType.SPT, negative_control_mm=0.0) == "positive"
        big = AllergenResult(index=2, raw_text="x", allergen_name="Peanut", mean_mm=6.0, interpretation="Negative")
        assert RelevanceService.result_status(big, TestType.SPT, negative_control_mm=1.0) == "equivocal", \
            "판독(음성)과 보정 수치(5mm)가 어긋나면 판독 확인 필요"
        small = AllergenResult(index=3, raw_text="x", allergen_name="Peanut", mean_mm=1.5)
        assert RelevanceService.result_status(small, TestType.SPT, negative_control_mm=0.5) == "negative"


class TestSptSizeTextIsTheWheal:
    """FHIR 쪽 후속 지적 — 판정도 크기 칸('5×3')에서 평균을 구한다. 읽지 못한 크기는 '음성'이 아니다."""

    @staticmethod
    def _r(size_text, **kw):
        return AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", size_text=size_text, unit="mm", **kw)

    @pytest.mark.parametrize("size_text", ["5x3", "5×3", "5*3", "4.5 × 3.5 mm"])
    def test_size_only_row_is_judged_from_its_mean(self, size_text):
        r = self._r(size_text)
        assert RelevanceService._is_positive(r, TestType.SPT)
        assert RelevanceService.result_status(r, TestType.SPT) == "positive"
        res = get_relevance_service().build_assessments(_spt([r], saline=None))
        assert [a.allergen_name for a in res.assessments] == ["Peanut"]

    @pytest.mark.parametrize("size_text", ["5/3", "?5", "5 x", "5-3"])
    def test_unreadable_size_is_unknown_not_negative(self, size_text):
        r = self._r(size_text)
        assert not RelevanceService._is_positive(r, TestType.SPT)
        assert RelevanceService.result_status(r, TestType.SPT) == "unknown"
        assert RelevanceService.result_status(r, TestType.SPT, negative_control_mm=1.0) == "unknown"

    @pytest.mark.parametrize("size_text", [None, "", "-", "0"])
    def test_blank_markers_stay_negative(self, size_text):
        assert RelevanceService.result_status(self._r(size_text), TestType.SPT) == "negative"

    def test_saline_adjustment_uses_the_size_mean(self):
        assert RelevanceService.result_status(self._r("4x4"), TestType.SPT, negative_control_mm=1.0) == "positive"
        assert RelevanceService.result_status(self._r("3x3"), TestType.SPT, negative_control_mm=1.0) == "equivocal"

    def test_report_flags_the_unreadable_row(self):
        res = get_relevance_service().build_assessments(_spt([self._r("5/3")], saline=None))
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert "판정하지 않은 항목" in md and "땅콩 (5/3)" in md


class TestSigeCutoffNeedsTheKuLScale:
    """0.35 는 kU/L(=kUA/L=kIU/L=IU/mL) 경계다. 다른 척도의 수치를 이 경계로 판정하지 않는다."""

    @staticmethod
    def _r(unit, value=100.0, cls=None, **kw):
        return AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=value, unit=unit,
                              **{"class": cls}, **kw)

    @pytest.mark.parametrize("unit", ["IU/L", "ng/mL", "kU/mL", "U/g", "IUmL"])
    def test_other_scale_without_class_is_unknown(self, unit):
        for r in (self._r(unit), self._r(unit, interpretation="Positive"), self._r(unit, value=0.1),
                  self._r(unit, value=None, value_text=">100")):
            assert not RelevanceService._is_positive(r, TestType.UNICAP), unit
            assert RelevanceService.result_status(r, TestType.UNICAP) == "unknown", (unit, r.value, r.value_text)

    @pytest.mark.parametrize("unit", ["kU/L", "kUA/L", "KU/l", "kIU/L", "IU/mL", "IU/ml", None, ""])
    def test_ku_l_scale_and_missing_unit_keep_the_cutoff(self, unit):
        assert RelevanceService.result_status(self._r(unit), TestType.UNICAP) == "positive"
        assert RelevanceService.result_status(self._r(unit, value=0.1), TestType.UNICAP) == "negative"

    def test_printed_class_still_decides_on_another_scale(self):
        assert RelevanceService.result_status(self._r("IU/L", cls=3), TestType.UNICAP) == "positive"
        assert RelevanceService.result_status(self._r("IU/L", cls=0), TestType.UNICAP) == "negative"

    def test_off_scale_row_is_flagged_not_dropped(self):
        ocr = OCRResult(test_type=TestType.UNICAP, patient=PatientInfo(name="t"),
                        results=[self._r("IU/L", interpretation="Positive")])
        res = get_relevance_service().build_assessments(ocr)
        assert res.assessments == [] and [n.status for n in res.tested_negatives] == ["unknown"]
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert "판정하지 않은 항목" in md and "땅콩 (100 IU/L)" in md


# ---------------------------------------------------------------------------
# CLIN-08 / FHIR-05 — 전체 '전신 반응 있음'으로 고르지 않은 음식을 확정하지 않는다
# ---------------------------------------------------------------------------
class TestClin08SystemicAttribution:
    def test_unpicked_food_stays_indeterminate(self):
        res = _classified(["Egg white", "Peanut"], {"food_systemic": "yes", "food_systemic_foods": ["agn0"]})
        egg, peanut = _by(res, "Egg white"), _by(res, "Peanut")
        assert egg.relevance == ClinicalRelevance.CLINICALLY_RELEVANT
        assert peanut.relevance == ClinicalRelevance.INDETERMINATE
        assert peanut.reported_symptoms == [] and peanut.severity is None

    def test_other_food_picked_does_not_confirm_peanut(self):
        ocr = _mast(["Peanut"])
        res = get_relevance_service().build_assessments(ocr, None)
        ans = {"food_systemic": "yes", "food_systemic_foods": ["other"]}
        get_questionnaire_engine().classify(res, ans, None)
        peanut = res.assessments[0]
        assert peanut.relevance == ClinicalRelevance.INDETERMINATE
        assert "그 밖의 음식" in peanut.rationale_ko, peanut.rationale_ko
        ai = FHIRService().build_bundles_from_relevance(ocr, res, None, [])["allergy_intolerance_bundle"]["entry"]
        r = ai[0]["resource"]
        assert r["verificationStatus"]["coding"][0]["code"] == "unconfirmed"
        assert not any("전신" in m["text"] for x in r.get("reaction", []) for m in x.get("manifestation", []))

    def test_unassigned_systemic_history_is_kept_in_the_rationale(self):
        res = _classified(["Peanut"], {"food_systemic": "yes"})
        peanut = res.assessments[0]
        assert peanut.relevance == ClinicalRelevance.INDETERMINATE
        assert "어느 음식" in peanut.rationale_ko, peanut.rationale_ko

    def test_food_specific_symptoms_still_confirm(self):
        res = _classified(["Peanut"], {"food_symptoms__agn0": ["skin"]})
        assert res.assessments[0].relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    def test_tolerated_food_stays_sensitized(self):
        res = _classified(["Peanut"], {"food_symptoms__agn0": ["none"], "food_systemic": "yes",
                                       "food_systemic_foods": ["other"]})
        assert res.assessments[0].relevance == ClinicalRelevance.SENSITIZED_ONLY


# ---------------------------------------------------------------------------
# CLIN-10 — 한국 밖 거주자의 꽃가루 판정은 거주 지역의 시기로
# ---------------------------------------------------------------------------
class TestClin10RegionalPollen:
    ANS = {"worse_seasons": ["fall"], "pollen_season__fall_weed": "unsure"}

    def test_alaska_fall_symptoms_do_not_confirm_ragweed(self):
        scr = ScreeningProfile(residence_country="US", residence_region="AK")
        a = _classified(["Ragweed"], dict(self.ANS), scr).assessments[0]
        assert a.relevance == ClinicalRelevance.INDETERMINATE, a.rationale_ko
        assert a.season_overlap is False
        assert "7~8월" in a.rationale_ko, a.rationale_ko

    def test_korean_residence_is_unchanged(self):
        for scr in (None, ScreeningProfile(residence_country="KR")):
            a = _classified(["Ragweed"], dict(self.ANS), scr).assessments[0]
            assert a.relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    def test_alaska_question_uses_regional_months(self):
        scr = ScreeningProfile(residence_country="US", residence_region="AK")
        res = get_relevance_service().build_assessments(_mast(["Ragweed"]), scr)
        q = get_questionnaire_engine().build(res, scr)
        title = next(qq["title"] for s in q["sections"] for qq in s["questions"]
                     if qq["id"] == "pollen_season__fall_weed")
        assert "7~8월" in title and "8~10월" not in title, title

    def test_direct_answer_to_the_regional_question_decides(self):
        scr = ScreeningProfile(residence_country="US", residence_region="AK")
        a = _classified(["Ragweed"], {"worse_seasons": ["fall"], "pollen_season__fall_weed": "yes"},
                        scr).assessments[0]
        assert a.relevance == ClinicalRelevance.CLINICALLY_RELEVANT

    def test_matching_regional_months_confirm(self):
        scr = ScreeningProfile(residence_country="US", residence_region="AK")
        a = _classified(["Ragweed"], {"worse_seasons": ["summer"]}, scr).assessments[0]
        assert a.relevance == ClinicalRelevance.CLINICALLY_RELEVANT and a.season_overlap is True

    def test_unknown_us_region_withholds_the_overlap_verdict(self):
        scr = ScreeningProfile(residence_country="US")
        a = _classified(["Ragweed"], {"worse_seasons": ["fall"]}, scr).assessments[0]
        assert a.relevance == ClinicalRelevance.INDETERMINATE and a.season_overlap is None


# ---------------------------------------------------------------------------
# FHIR-04 (판정 쪽) — 비교 연산자 표기
# ---------------------------------------------------------------------------
class TestFhir04BoundClassification:
    @staticmethod
    def _r(text, cls=None):
        return AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=None, value_text=text,
                              **{"class": cls})

    def test_above_range_without_class_is_positive(self):
        r = self._r(">100")
        assert RelevanceService._is_positive(r, TestType.UNICAP)
        assert RelevanceService.result_status(r, TestType.UNICAP) == "positive"
        ocr = OCRResult(test_type=TestType.UNICAP, patient=PatientInfo(name="t"), results=[r])
        assert [a.allergen_name for a in get_relevance_service().build_assessments(ocr).assessments] == ["Peanut"]

    def test_interval_crossing_the_cutoff_is_not_negative(self):
        for text in ("<1.0", "<=0.35", "≤0.35"):
            r = self._r(text)
            assert not RelevanceService._is_positive(r, TestType.MAST)
            assert RelevanceService.result_status(r, TestType.MAST) == "equivocal", text

    def test_below_cutoff_stays_negative(self):
        for text in ("<0.35", "<0.1"):
            assert RelevanceService.result_status(self._r(text), TestType.MAST) == "negative", text

    def test_class_still_decides_when_present(self):
        assert RelevanceService.result_status(self._r("<1.0", cls=0), TestType.MAST) == "negative"


# ---------------------------------------------------------------------------
# WEB-04 (서버 쪽) — 숨겨진 후속 문항의 답은 쓰지 않는다
# ---------------------------------------------------------------------------
class TestWeb04HiddenFollowUps:
    STALE = {"food_symptoms__agn0": ["none"], "food_systemic": "no", "food_systemic_foods": ["agn0"],
             "food_systemic_sev__agn0": "anaphylaxis"}

    def test_stale_systemic_selection_is_dropped(self):
        res = get_relevance_service().build_assessments(_mast(["Egg white"]), None)
        eng = get_questionnaire_engine()
        clean, ignored = eng.sanitize_answers(res, dict(self.STALE))
        assert "food_systemic_foods" not in clean and "food_systemic_sev__agn0" not in clean, clean
        assert {i["id"] for i in ignored if i["reason"] == "hidden_followup"} == {
            "food_systemic_foods", "food_systemic_sev__agn0"}
        eng.classify(res, dict(self.STALE))
        egg = res.assessments[0]
        # 숨겨진 답으로 아나필락시스를 확정하지 않는다(중증도 없음). 3차 C1: 그렇다고 '먹어도 괜찮다'(감작만)로
        # 안심시키지도 않는다 — 판정 보류 + 이전 답변의 아나필락시스를 진료에서 확인하라는 문장
        assert egg.relevance == ClinicalRelevance.INDETERMINATE and egg.severity is None
        assert "이전 답변에 계란 흰자 아나필락시스가 적혀 있었지만" in egg.rationale_ko, egg.rationale_ko

    def test_api_reports_the_dropped_answers(self, client):
        out = _post(client, "/api/classify", _body([_row(1, "Egg white")], dict(self.STALE)))
        assert out["assessments"][0]["relevance"] == "indeterminate"      # 3차 C1(위 테스트 참고)
        assert any(i["reason"] == "hidden_followup" for i in out["ignored_answers"])

    def test_visible_follow_up_is_kept(self):
        res = get_relevance_service().build_assessments(_mast(["Egg white"]), None)
        ans = {"food_systemic": "yes", "food_systemic_foods": ["agn0"], "food_systemic_sev__agn0": "severe"}
        clean, ignored = get_questionnaire_engine().sanitize_answers(res, ans)
        assert clean == ans and ignored == []

    def test_follow_up_without_its_parent_answer_is_dropped_like_the_browser(self):
        """부모 답이 없으면 웹 condMet 은 그 문항을 숨긴다 — 서버도 같은 답을 버린다(2차 검토)."""
        ans = {"food_symptoms__agn0": ["none"], "food_systemic_foods": ["agn0"], "food_systemic_sev__agn0": "severe"}
        res = get_relevance_service().build_assessments(_mast(["Egg white"]), None)
        eng = get_questionnaire_engine()
        clean, ignored = eng.sanitize_answers(res, dict(ans))
        # 숨겨진 답은 확정에 쓰지 않는다(2차). 다만 그 안의 심한 반응은 '미해결 위험'으로 남긴다(3차 C1)
        assert {k: v for k, v in clean.items() if k != "_unresolved_risk"} == {"food_symptoms__agn0": ["none"]}
        assert {(u["question"], u["value"]) for u in clean["_unresolved_risk"]} == {
            ("food_systemic_foods", "systemic"), ("food_systemic_sev__agn0", "severe")}
        assert {i["id"] for i in ignored if i["reason"] == "hidden_followup"} == {
            "food_systemic_foods", "food_systemic_sev__agn0"}
        eng.classify(res, dict(ans))      # sanitize 를 거치지 않은 직접 호출도 같은 결론
        egg = res.assessments[0]
        # 3차 C1: 심한 반응이 확정되지는 않지만(중증도 없음) '먹어도 괜찮다'(감작만)로 안심시키지도 않는다
        assert egg.relevance == ClinicalRelevance.INDETERMINATE and egg.severity is None
        assert "이전 답변에" in egg.rationale_ko and "진료에서 꼭 확인" in egg.rationale_ko


# ---------------------------------------------------------------------------
# 2차 검토(독립 검증) — 대조 값 한 함수 · class 극성 · 음식별 근거 모으기 · 0mm 대조
# ---------------------------------------------------------------------------
class TestRound2ControlsReadOneWay:
    def _ocr(self, rows, **patient):
        return OCRResult(test_type=TestType.SPT, results=rows, patient=PatientInfo(name="t", **patient))

    def test_saline_size_text_wins_over_a_zero_value(self):
        rows = [AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6x6"),
                AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text="4×4", value=0.0),
                AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=4.0)]
        ocr = self._ocr(rows)
        assert RelevanceService.negative_control_mm(ocr) == 4.0
        res = get_relevance_service().build_assessments(ocr)
        assert res.assessments == [], "4mm 생리식염수 보정 뒤 땅콩 4mm 는 양성이 아니다"
        assert [n.status for n in res.tested_negatives if n.allergen_name == "Peanut"] == ["equivocal"]
        neg = next(c for c in res.controls if c.kind == "negative")
        assert neg.value == 4.0 and neg.status != "negative" and res.control_check["status"] == "caution"

    def test_control_values_come_from_size_text(self):
        rows = [AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6×4"),
                AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text="0×0"),
                AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)]
        res = get_relevance_service().build_assessments(self._ocr(rows))
        assert {c.kind: c.value for c in res.controls} == {"positive": 5.0, "negative": 0.0}
        assert res.control_check["status"] == "ok" and "5mm" in res.control_check["line_ko"]
        assert [a.allergen_name for a in res.assessments] == ["Peanut"]

    def test_zero_mm_saline_is_a_recorded_control(self):
        r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", mean_mm=1.0, interpretation="Positive")
        assert not RelevanceService._is_positive(r, TestType.SPT, 0.0)
        assert RelevanceService.result_status(r, TestType.SPT, negative_control_mm=0.0) == "equivocal"
        res = get_relevance_service().build_assessments(_spt([r], saline=0.0))
        assert res.assessments == [] and [n.status for n in res.tested_negatives] == ["equivocal"]


class TestRound2PrintedClassKeepsItsPolarity:
    @staticmethod
    def _r(cls, unit="IU/L", value=120.0, **kw):
        return AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=value, unit=unit,
                              **{"class": cls}, **kw)

    @pytest.mark.parametrize("token,polarity", [
        ("P", "positive"), ("양성", "positive"), ("阳性", "positive"), ("Positive", "positive"), (3, "positive"),
        ("+++", "positive"), ("N", "negative"), ("음성", "negative"), ("阴性", "negative"), (0, "negative"),
        (None, None), ("", None), ("?", None)])
    def test_class_polarity(self, token, polarity):
        assert RelevanceService.class_polarity(token) == polarity

    @pytest.mark.parametrize("token", ["P", "양성", "阳性"])
    def test_qualitative_positive_class_on_another_scale_is_positive(self, token):
        for r in (self._r(token), self._r(token, interpretation="Positive")):
            assert RelevanceService.result_status(r, TestType.MAST) == "positive"
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t"), results=[self._r(token)])
        assert [a.allergen_name for a in get_relevance_service().build_assessments(ocr).assessments] == ["Peanut"]

    @pytest.mark.parametrize("token", ["N", "음성", "阴性"])
    def test_qualitative_negative_class_on_another_scale_is_negative(self, token):
        assert RelevanceService.result_status(self._r(token), TestType.MAST) == "negative"

    def test_qualitative_class_on_the_ku_l_scale(self):
        assert RelevanceService.result_status(self._r("P", unit="kU/L", value=None), TestType.MAST) == "positive"

    def test_every_unknown_row_is_listed_in_the_report(self):
        rows = [self._r(None), AllergenResult(index=2, raw_text="Cat", allergen_name="Cat dander")]
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t"), results=rows)
        res = get_relevance_service().build_assessments(ocr)
        assert sorted(n.status for n in res.tested_negatives) == ["unknown", "unknown"]
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        line = re.search(r"\*\*판정하지 않은 항목\*\*.*?\n+(- .*)", md).group(1)
        assert "땅콩 (120 IU/L)" in line and "(값 없음)" in line, line


class TestRound2FoodEvidenceIsAggregated:
    """같은 음식의 직접 반응과 교차반응을 먼저 모은 뒤 중증도·'익히면' 문장을 정한다."""

    def test_direct_anaphylaxis_suppresses_the_pollen_cooking_note(self):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "food_symptoms__agn1": ["anaphylaxis"]}
        res = _classified(["Birch", "Apple"], ans)
        birch = _by(res, "Birch")
        assert birch.oas_foods == ["사과"]
        assert not COOKING.search(birch.rationale_ko), birch.rationale_ko
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert not COOKING.search(md)
        eng = get_questionnaire_engine()
        items = eng.crossreactive_food_items(res.assessments, ans)
        apple = next(it for it in items if it["ko"] == "사과")
        assert apple["cooking_reassurance"] is False and sorted(apple["reports"]) == ["anaphylaxis", "oral"]
        # FHIR 가 읽는 모양 — 표시 이름(한·영)과 정규화 이름이 모두 같은 목록을 가리킨다
        reports = eng.food_severity_reports(res.assessments, ans)
        assert reports["사과"] is reports["Apple"] is reports["apple"]
        assert sorted(reports["Apple"]) == ["anaphylaxis", "oral"]
        bundles = FHIRService().build_bundles_from_relevance(_mast(["Birch", "Apple"]), res, None, items, ans)
        notes = " ".join(n["text"] for e in bundles["allergy_intolerance_bundle"]["entry"]
                         for n in e["resource"].get("note", []))
        assert "익히면 완화" not in notes and not COOKING.search(notes), notes

    def test_cross_anaphylaxis_raises_the_direct_oral_food(self):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"],
               "crossreact_sev__agn0": "anaphylaxis", "food_symptoms__agn1": ["oral"], "food_systemic": "yes"}
        res = _classified(["Birch", "Apple"], ans)
        apple = _by(res, "Apple")
        assert apple.relevance == ClinicalRelevance.CLINICALLY_RELEVANT
        assert apple.severity == "anaphylaxis", "같은 사과의 교차반응 아나필락시스를 경증으로 덮지 않는다"
        assert not COOKING.search(apple.rationale_ko), apple.rationale_ko
        assert not COOKING.search(get_report_service().build_patient_report_markdown(res, {"name": "t"}, None))

    def test_oral_reports_everywhere_keep_the_note(self):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "food_symptoms__agn1": ["oral"], "severity__agn1": "mild"}
        res = _classified(["Birch", "Apple"], ans)
        assert COOKING.search(_by(res, "Birch").rationale_ko) and COOKING.search(_by(res, "Apple").rationale_ko)
        items = get_questionnaire_engine().crossreactive_food_items(res.assessments, ans)
        assert next(it for it in items if it["ko"] == "사과")["cooking_reassurance"] is True


# ---------------------------------------------------------------------------
# 후속 — 카드뉴스 '익히면' 문장 · 벌독 응급번호(거주국)
# ---------------------------------------------------------------------------
class TestCardnewsCookingTipFollowsTheReports:
    """퀘스트·클래식 두 카드뉴스의 '주의할 음식' 카드가 같은 규칙을 따른다."""

    @pytest.fixture(params=["quest", "classic"])
    def deck(self, request):
        from services.cardnews_classic import get_classic_cardnews_service
        from services.cardnews_service import get_cardnews_service
        return get_cardnews_service() if request.param == "quest" else get_classic_cardnews_service()

    @pytest.fixture
    def _card(self, deck):
        def render(answers):
            res = _classified(["Birch", "Apple"], {"pollen_season__spring_tree": "yes",
                                                   "crossreact__agn0": ["Apple"], **answers})
            return _text(deck.generate_html(res, {}, None))
        return render

    def test_direct_anaphylaxis_drops_the_cooking_tip(self, _card):
        text = _card({"crossreact_sev__agn0": "oral", "food_symptoms__agn1": ["anaphylaxis"]})
        assert "익히면 증상이 줄어드는" not in text and not COOKING.search(text), text
        assert re.search(r"사과\s*는 전신 반응이나 심한 증상이", text) and "익혀도 안전하다고 보지 마세요" in text

    def test_unanswered_scope_drops_the_cooking_tip(self, _card):
        text = _card({"food_symptoms__agn1": ["oral"], "severity__agn1": "mild"})
        assert "익히면 증상이 줄어드는" not in text and "익혀도 안전하다고 보지 마세요" in text

    def test_oral_only_everywhere_keeps_the_tip(self, _card):
        text = _card({"crossreact_sev__agn0": "oral", "food_symptoms__agn1": ["oral"], "severity__agn1": "mild"})
        assert "익히면 증상이 줄어드는" in text and "익혀도 안전하다고 보지 마세요" not in text


class TestVenomEmergencyNumberFollowsResidence:
    TIP = "쏘인 뒤 온몸 두드러기"

    @pytest.mark.parametrize("screening,present,absent", [
        ({"residence_country": "US", "residence_region": "TX"}, ["911"], ["119"]),
        ({"residence_country": "KR"}, ["119"], ["911"]),
        ({}, ["119", "911"], []),
    ])
    def test_api_payload_and_fhir_use_the_residence_number(self, client, screening, present, absent):
        body = _body([_row(1, "Honey bee venom", 20.0, 4)], {}, screening)
        out = _post(client, "/api/classify", body)
        tip = next(t for t in out["assessments"][0]["avoidance_control_ko"] if self.TIP in t)
        assert "{emergency_number}" not in tip
        assert all(n in tip for n in present) and not any(n in tip for n in absent), tip
        res = get_relevance_service().build_assessments(
            _mast(["Honey bee venom"]), ScreeningProfile(**screening) if screening else None)
        assert tip in res.assessments[0].kb["avoidance_control_ko"]

    def test_no_kb_entry_leaks_the_placeholder(self):
        from services.knowledge_service import get_knowledge_service
        ks = get_knowledge_service()
        names = [e.get("canonical_name") for e in ks.generated] + [e.get("canonical_name") for e in ks.entries]
        assert len(names) > 100
        names += ["Honey bee venom", "Yellow jacket venom", "Bee venom", "Hornet venom", "벌독"]
        for n in names:
            kb = ks.get_backdata(n)
            flat = " ".join(v if isinstance(v, str) else " ".join(t for t in v if isinstance(t, str))
                            for v in kb.values() if isinstance(v, (str, list)))
            assert "{emergency_number}" not in flat, n

    def test_cached_knowledge_keeps_its_template(self):
        from services.knowledge_service import get_knowledge_service
        ks = get_knowledge_service()
        us = ks.get_backdata("Honey bee venom", screening=ScreeningProfile(residence_country="US"))
        kr = ks.get_backdata("Honey bee venom", screening=ScreeningProfile(residence_country="KR"))
        assert any("911" in t for t in us["avoidance_control_ko"])
        assert any("바로 119에" in t for t in kr["avoidance_control_ko"]), "앞 호출이 공유 지식을 바꾸지 않는다"


# ---------------------------------------------------------------------------
# 3차 검토(astra-6.3) — C1 버린 답의 심한 반응 · C2 판정 근거 보존 · C3 class↔구간 충돌 · C4 강도 · C5 읽지 못한 대조
# ---------------------------------------------------------------------------
def _decks(res):
    from services.cardnews_classic import get_classic_cardnews_service
    from services.cardnews_service import get_cardnews_service
    return [_text(get_cardnews_service().generate_html(res, {}, None)),
            _text(get_classic_cardnews_service().generate_html(res, {}, None))]


class TestR3C1DroppedSevereEvidenceIsNotReassurance:
    ORPHAN = {"food_symptoms__agn0": ["oral"], "food_systemic_foods": ["agn0"],
              "food_systemic_sev__agn0": "anaphylaxis"}

    def test_sanitize_records_the_dropped_risk(self):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        clean, _ = get_questionnaire_engine().sanitize_answers(res, dict(self.ORPHAN))
        assert "food_systemic_foods" not in clean and "food_systemic_sev__agn0" not in clean
        assert clean["_unresolved_risk"] == [
            {"key": "agn0", "question": "food_systemic_foods", "value": "systemic", "food": "Apple", "food_ko": "사과"},
            {"key": "agn0", "question": "food_systemic_sev__agn0", "value": "anaphylaxis", "food": "Apple",
             "food_ko": "사과"}]

    def test_direct_classify_withholds_mild_and_cooking(self):
        res = _classified(["Apple"], dict(self.ORPHAN))
        apple = res.assessments[0]
        assert apple.relevance == ClinicalRelevance.CLINICALLY_RELEVANT
        assert apple.severity is None, "답하지 않은 중증도를 '경증'으로 채우지 않는다"
        assert not COOKING.search(apple.rationale_ko), apple.rationale_ko
        assert "이전 답변에 사과 아나필락시스가 적혀 있었지만" in apple.rationale_ko, apple.rationale_ko
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert not COOKING.search(md) and "이전 답변에 사과" in md
        for text in _decks(res):
            assert "이전 답변에 사과" in text and "익혀도 안전하다고 보지 마세요" in text
            assert "익히면 증상이 줄어드는" not in text

    def test_api_path_keeps_the_risk_through_the_second_sanitize(self, client):
        out = _post(client, "/api/classify", _body([_row(1, "Apple", 20.0, 4)], dict(self.ORPHAN)))
        assert not COOKING.search(out["report_markdown"]) and "이전 답변에 사과" in out["report_markdown"]

    @pytest.mark.parametrize("gate", [None, "no"])
    def test_crossreact_anaphylaxis_behind_a_closed_gate(self, gate):
        ans = {"crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "anaphylaxis",
               "food_symptoms__agn1": ["oral"], "severity__agn1": "mild"}
        if gate:
            ans["pollen_season__spring_tree"] = gate
        res = _classified(["Birch", "Apple"], ans)
        birch, apple = _by(res, "Birch"), _by(res, "Apple")
        assert birch.oas_foods == [], "닫힌 문항의 교차반응은 확정하지 않는다(WEB-04)"
        assert "이전 답변에 사과 아나필락시스가" in birch.rationale_ko
        assert not COOKING.search(apple.rationale_ko) and "이전 답변에 사과" in apple.rationale_ko
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert not COOKING.search(md)
        for text in _decks(res):
            assert "이전 답변에 사과 아나필락시스" in text and "익히면 증상이 줄어드는" not in text

    def test_pollen_only_patient_still_sees_the_warning(self):
        res = _classified(["Birch"], {"pollen_season__spring_tree": "no", "crossreact__agn0": ["Apple"],
                                      "crossreact_sev__agn0": "anaphylaxis"})
        assert "이전 답변에 사과 아나필락시스가" in res.assessments[0].rationale_ko
        assert "이전 답변에 사과 아나필락시스" in get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        for text in _decks(res):
            assert "사과" in text and "진료 확인 필요" in text and "이전 답변에 사과 아나필락시스" in text

    def test_reserved_key_survives_and_is_validated(self):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        eng = get_questionnaire_engine()
        clean, _ = eng.sanitize_answers(res, dict(self.ORPHAN))
        again, ignored = eng.sanitize_answers(res, clean)
        assert again == clean and not ignored
        bogus = {"_unresolved_risk": [
            {"key": "agn0", "question": "food_systemic_foods", "value": "anaphylaxis", "food": "<b>x</b>"},
            {"key": "agn7", "question": "food_systemic_foods", "value": "anaphylaxis", "food": "Apple"},
            {"key": "agn0", "question": "nope", "value": "anaphylaxis", "food": "Apple"},
            {"key": "agn0", "question": "food_systemic_foods", "value": "mild", "food": "Apple"}, "junk"]}
        assert eng.sanitize_answers(res, bogus)[0] == {}

    def test_raw_answer_callers_read_the_persisted_risk(self):
        res = _classified(["Apple"], dict(self.ORPHAN))
        reports = get_questionnaire_engine().food_severity_reports(res.assessments, {"food_symptoms__agn0": ["oral"]})
        assert None in reports["사과"]


class TestR3C2EvidenceIsPersistedOnTheAssessment:
    ANS = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
           "food_symptoms__agn1": ["oral"], "food_systemic": "yes", "food_systemic_foods": ["agn1"],
           "food_systemic_sev__agn1": "moderate"}

    def test_explicit_systemic_pick_is_not_rebuilt_as_oral(self):
        import json
        from services.questionnaire_service import food_reports_lookup, food_scope_from_assessments, oral_only
        res = _classified(["Birch", "Apple"], dict(self.ANS))
        apple = _by(res, "Apple")
        assert apple.symptom_sites == [], "고른 증상이 입·목뿐이라 부위는 비어 있다 — 이것으로 범위를 짐작하면 안 된다"
        ev = json.loads(apple.answers["food_evidence"])
        assert sorted(ev["foods"][0]["reports"]) == ["oral", "systemic"]
        scope = food_reports_lookup(food_scope_from_assessments(res.assessments), "사과")
        assert "systemic" in scope and not oral_only(scope)
        assert not COOKING.search(get_report_service().build_patient_report_markdown(res, {"name": "t"}, None))
        for text in _decks(res):
            assert "익히면 증상이 줄어드는" not in text

    def test_server_cooking_flag_agrees(self, client):
        rows = [_row(1, "Birch", 20.0, 4), _row(2, "Apple", 20.0, 4)]
        out = _post(client, "/api/classify", _body(rows, dict(self.ANS)))
        birch = next(a for a in out["assessments"] if a["allergen_name"] == "Birch")
        assert birch["oas_foods"] == ["사과"] and birch.get("oas_cooking_ok") is False

    def test_legacy_result_without_evidence_never_infers_oral(self):
        from services.questionnaire_service import food_reports_lookup, food_scope_from_assessments
        res = _classified(["Apple"], {"food_symptoms__agn0": ["oral"], "severity__agn0": "mild"})
        res.assessments[0].answers.pop("food_evidence")
        assert food_reports_lookup(food_scope_from_assessments(res.assessments), "Apple") == [None]

    def test_reclassify_drops_the_old_evidence(self):
        from services.questionnaire_service import unresolved_food_risks
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        eng = get_questionnaire_engine()
        eng.classify(res, dict(TestR3C1DroppedSevereEvidenceIsNotReassurance.ORPHAN))
        assert unresolved_food_risks(res.assessments)
        eng.classify(res, {"food_symptoms__agn0": ["oral"], "severity__agn0": "mild"})
        assert unresolved_food_risks(res.assessments) == [] and COOKING.search(res.assessments[0].rationale_ko)


class TestR3C3ClassAgainstBound:
    @staticmethod
    def _r(cls, text, interp=None, unit="kU/L"):
        return AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=None, value_text=text,
                              unit=unit, interpretation=interp, **{"class": cls})

    @pytest.mark.parametrize("cls,text", [(3, "<0.35"), ("P", "<0.35"), ("양성", "<0.35"), (0, ">100"),
                                          ("N", ">100"), ("음성", ">100")])
    @pytest.mark.parametrize("interp", [None, "Positive", "Negative"])
    def test_contradiction_is_unknown(self, cls, text, interp):
        r = self._r(cls, text, interp)
        assert RelevanceService.class_bound_conflict(r)
        assert not RelevanceService._is_positive(r, TestType.MAST)
        assert RelevanceService.result_status(r, TestType.MAST) == "unknown"

    @pytest.mark.parametrize("cls,text,status", [(3, ">100", "positive"), (0, "<0.35", "negative"),
                                                 (3, "<1.0", "positive"), (None, "<0.35", "negative")])
    def test_agreement_is_unchanged(self, cls, text, status):
        r = self._r(cls, text)
        assert not RelevanceService.class_bound_conflict(r)
        assert RelevanceService.result_status(r, TestType.MAST) == status

    def test_conflict_row_is_listed_as_unjudged(self):
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t"), results=[self._r(3, "<0.35", "Positive")])
        res = get_relevance_service().build_assessments(ocr)
        assert res.assessments == [] and [n.status for n in res.tested_negatives] == ["unknown"]
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        line = re.search(r"\*\*판정하지 않은 항목\*\*.*?\n+(- .*)", md).group(1)
        assert "땅콩 (<0.35 kU/L, class 3)" in html_lib.unescape(line), line


class TestR3C4StrengthNeedsTheScale:
    def test_qualitative_class_on_iu_l_has_no_strength(self):
        rs = get_relevance_service()
        assert rs.compute_strength(TestType.MAST, None, 100.0, "P", unit="IU/L") is None
        assert rs.compute_strength(TestType.MAST, None, 100.0, None, unit="IU/L") is None
        assert rs.compute_strength(TestType.MAST, None, 100.0, 3, unit="IU/L") == "moderate"
        assert rs.compute_strength(TestType.MAST, None, 100.0, None) == "strong"          # kU/L 은 그대로
        assert rs.compute_strength(TestType.MAST, None, 100.0, None, unit="kUA/L") == "strong"

    def test_report_does_not_print_a_strength(self):
        row = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=100.0, unit="IU/L",
                             interpretation="Positive", **{"class": "P"})
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t"), results=[row])
        res = get_relevance_service().build_assessments(ocr)
        assert [a.allergen_name for a in res.assessments] == ["Peanut"] and res.assessments[0].strength is None
        get_questionnaire_engine().classify(res, {"food_symptoms__agn0": ["skin"]})
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert not any(w in md for w in ("강한 양성", "중등도 양성", "약한 양성"))

    def test_spt_size_text_only_wheal_gets_a_strength(self):
        rows = [AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", size_text="9×9")]
        res = get_relevance_service().build_assessments(_spt(rows))
        assert res.assessments[0].strength == RelevanceService.compute_strength(TestType.SPT, 9.0, None, None)


class TestR3C5UnreadableControl:
    @staticmethod
    def _res(saline_text, histamine_text="6x6"):
        rows = [AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text=histamine_text),
                AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text=saline_text),
                AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)]
        return get_relevance_service().build_assessments(
            OCRResult(test_type=TestType.SPT, patient=PatientInfo(name="t"), results=rows))

    def test_unreadable_saline_is_not_a_reaction(self):
        res = self._res("1/1")
        neg = next(c for c in res.controls if c.kind == "negative")
        assert neg.status == "unknown" and RelevanceService.control_validity(neg) == "unreadable"
        chk = res.control_check
        assert chk["status"] == "caution"
        assert "음성 대조(생리식염수) 크기를 읽지 못했습니다(1/1). 결과지에서 직접 확인하세요" in chk["line_ko"]
        assert "피부묘기증" not in chk["line_ko"] and "반응이 있습니다" not in chk["line_ko"]
        assert {i["kind"]: i["validity"] for i in chk["items"]} == {"positive": "expected", "negative": "unreadable"}

    def test_unreadable_histamine_is_not_weak(self):
        chk = self._res("0", histamine_text="?6").control_check
        assert "양성 대조(히스타민) 크기를 읽지 못했습니다" in chk["line_ko"]
        assert "약하거나 없습니다" not in chk["line_ko"]

    def test_measured_reaction_still_warns(self):
        chk = self._res("4x4").control_check
        assert "음성 대조에도 반응이 있습니다(4mm)" in chk["line_ko"] and "피부묘기증" in chk["line_ko"]

    def test_fhir_peanut_note_follows(self):
        res = self._res("1/1")
        ocr = OCRResult(test_type=TestType.SPT, patient=PatientInfo(name="t"), results=[
            AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6x6"),
            AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text="1/1"),
            AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)])
        obs = FHIRService().build_bundles_from_relevance(ocr, res, None, [])["observation_bundle"]["entry"]
        notes = " ".join(n["text"] for e in obs for n in e["resource"].get("note", [])
                         if "Peanut" in str(e["resource"].get("code")))
        assert "읽지 못했습니다" in notes and "피부묘기증" not in notes, notes


# ---------------------------------------------------------------------------
# 4차 검토(astra-6.3) — R4-2 예약 키의 형식 · R4-3 서버 기록 우선·정규 키·음식 관계 · R4-5 미해결 음식의 카드 문구
# ---------------------------------------------------------------------------
UNRESOLVED_HEAD = "이전 답변에 심한 반응이 적혀 있어 진료실에서 확인이 필요한 음식"
STOP_EATING = "진료에서 확인하기 전에는 다시 먹지 마세요"


def _risk(key, question, value, food=None, food_ko=None):
    return {"key": key, "question": question, "value": value, "food": food, "food_ko": food_ko}


class TestR42ReservedKeyNeverRaises:
    """예약 키(_unresolved_risk)는 클라이언트도 보낼 수 있다. 무엇이 와도 예외 없이 버린다."""
    BAD = [
        [{"key": "agn0", "question": [], "value": "anaphylaxis", "food": "Apple"}],      # 검토에서 500 을 낸 값
        [{"key": "agn0", "question": {}, "value": "anaphylaxis", "food": "Apple"}],
        [{"key": [], "question": "food_systemic_foods", "value": "systemic", "food": "Apple"}],
        [{"key": 0, "question": "food_systemic_foods", "value": "systemic", "food": "Apple"}],
        [{"key": "agn0", "question": "food_systemic_foods", "value": [], "food": "Apple"}],
        [{"key": "agn0", "question": "food_systemic_foods", "value": {}, "food": "Apple"}],
        [{"key": "agn0", "question": "food_systemic_foods", "value": "systemic", "food": []}],
        [{"key": "agn0", "question": "food_systemic_foods", "value": "systemic", "food": {"x": 1}}],
        [{"key": "agn0", "question": "food_systemic_foods", "value": "systemic", "food": "Apple", "food_ko": [1]}],
        [{"key": "agn" + "9" * 5000, "question": "food_systemic_foods", "value": "systemic", "food": "Apple"}],
        [{"key": "agn0", "question": "x" * 10000, "value": "systemic", "food": "Apple"}],
        [None, 1, 2.5, [], [[]], "junk", {"key": None}],
        "not-a-list", {"key": "agn0"}, 7, None,
    ]

    @pytest.mark.parametrize("raw", BAD)
    def test_sanitize_and_classify_drop_it(self, raw):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        eng = get_questionnaire_engine()
        assert eng.sanitize_answers(res, {"_unresolved_risk": raw})[0] == {}
        eng.classify(res, {"_unresolved_risk": raw, "food_symptoms__agn0": ["none"]})
        assert res.assessments[0].relevance == ClinicalRelevance.SENSITIZED_ONLY

    def test_chat_and_classify_answer_instead_of_500(self, client):
        body = _body([_row(1, "Apple", 20.0, 4)],
                     {"_unresolved_risk": [{"key": "agn0", "question": [], "value": "anaphylaxis", "food": "Apple"}]})
        _post(client, "/api/classify", body)
        _post(client, "/api/chat", {**body, "messages": [{"role": "user", "content": "사과 먹어도 되나요?"}]})


class TestR43ServerRecordsComeFirst:
    FOODS = ["Peach", "Apple", "Egg white", "Milk", "Soybean", "Wheat", "Peanut", "Pork", "Beef", "Tomato"]
    ORPHAN = {"food_symptoms__agn0": ["oral"], "food_systemic_foods": ["agn0"],
              "food_systemic_sev__agn0": "anaphylaxis"}

    @staticmethod
    def _client_records(rows):
        """다른 음식 행의, 모양과 관계가 모두 맞는 기록 — 행마다 8건."""
        out = []
        for i in rows:
            k = f"agn{i}"
            out += [_risk(k, "food_systemic_foods", "systemic")]
            out += [_risk(k, f"food_systemic_sev__{k}", v) for v in ("systemic", "severe", "anaphylaxis")]
            out += [_risk(k, f"severity__{k}", v) for v in ("severe", "anaphylaxis")]
            out += [_risk(k, f"food_symptoms__{k}", v) for v in ("systemic", "anaphylaxis")]
        return out

    def _answers(self):
        names = self.FOODS
        recs = [dict(r, food=names[int(r["key"][3:])]) for r in self._client_records(range(2, 10))]
        junk = [{"key": "agn99", "question": "nope", "value": "anaphylaxis", "food": "Apple"}] * 40
        return {**self.ORPHAN, "_unresolved_risk": junk + recs}

    def test_client_records_cannot_push_out_the_server_record(self):
        res = get_relevance_service().build_assessments(_mast(self.FOODS), None)
        clean, _ = get_questionnaire_engine().sanitize_answers(res, self._answers())
        risks = clean["_unresolved_risk"]
        assert [r["key"] for r in risks[:2]] == ["agn0", "agn0"], "서버가 버린 답에서 찾은 기록이 맨 앞"
        assert {r["question"] for r in risks[:2]} == {"food_systemic_foods", "food_systemic_sev__agn0"}
        # 클라이언트 기록의 상한은 패널에 맞춘다(5차 검토 — 예전 기댓값 40건은 고정 상한이었다)
        room = get_questionnaire_engine()._risk_room(res.assessments)
        assert len([r for r in risks if r["key"] != "agn0"]) == min(64, room)

    def test_peach_is_not_mild_after_both_sanitize_passes(self, client):
        res = _classified(self.FOODS, self._answers())
        peach = _by(res, "Peach")
        assert peach.severity is None and not COOKING.search(peach.rationale_ko), peach.rationale_ko
        assert "이전 답변에 복숭아" in peach.rationale_ko
        out = _post(client, "/api/classify", _body([_row(i + 1, n, 20.0, 4) for i, n in enumerate(self.FOODS)],
                                                   self._answers()))
        assert "이전 답변에 복숭아" in out["report_markdown"]
        peach_api = next(a for a in out["assessments"] if a["allergen_name"] == "Peach")
        assert not COOKING.search(peach_api["rationale_ko"]) and "이전 답변에 복숭아" in peach_api["rationale_ko"]

    @pytest.mark.parametrize("key", ["agn00", "agn000", "agn01", " agn0", "agn0 ", "agn0\n", "AGN0", "agn-0"])
    def test_only_the_canonical_key_is_accepted(self, key):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        raw = [_risk(key, "food_systemic_sev__agn0", "anaphylaxis", "Apple")]
        assert get_questionnaire_engine().sanitize_answers(res, {"_unresolved_risk": raw})[0] == {}

    def test_duplicates_collapse_to_one_record(self):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        raw = [_risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", "Apple"),
               _risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", None, "사과"),
               _risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", "apple", "사과")]
        clean, _ = get_questionnaire_engine().sanitize_answers(res, {"_unresolved_risk": raw})
        assert clean["_unresolved_risk"] == [_risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", "Apple", "사과")]


class TestR43FoodMustBeTheQuestionsFood:
    def test_other_rows_question_cannot_flag_a_tolerated_food(self, client):
        ans = {"food_symptoms__agn1": ["none"],
               "_unresolved_risk": [_risk("agn0", "food_symptoms__agn0", "anaphylaxis", "Apple")]}
        res = get_relevance_service().build_assessments(_mast(["Peach", "Apple"]), None)
        assert "_unresolved_risk" not in get_questionnaire_engine().sanitize_answers(res, dict(ans))[0]
        res = _classified(["Peach", "Apple"], dict(ans))
        assert _by(res, "Apple").relevance == ClinicalRelevance.SENSITIZED_ONLY
        out = _post(client, "/api/classify", _body([_row(1, "Peach", 20.0, 4), _row(2, "Apple", 20.0, 4)], dict(ans)))
        assert next(a for a in out["assessments"] if a["allergen_name"] == "Apple")["relevance"] == "sensitized_only"

    @pytest.mark.parametrize("rec", [
        _risk("agn0", "food_symptoms__agn1", "anaphylaxis", "Apple"),         # 문항이 다른 행
        _risk("agn1", "food_systemic_sev__agn1", "anaphylaxis", None),        # 음식을 적지 않은 행 기록
        _risk("agn1", "food_systemic_foods", "anaphylaxis", "Apple"),         # 이 문항이 만들지 않는 값
        _risk("agn1", "severity__agn1", "systemic", "Apple"),                 # 이 문항이 만들지 않는 값
        _risk("agn1", "crossreact__agn1", "anaphylaxis", "Apple"),            # 위험 문항이 아니다
        _risk("agn1", "food_systemic_sev__agn1", "anaphylaxis", "Apple", "복숭아"),   # 두 이름이 다른 음식
    ])
    def test_mismatched_records_are_rejected(self, rec):
        res = get_relevance_service().build_assessments(_mast(["Peach", "Apple"]), None)
        assert get_questionnaire_engine().sanitize_answers(res, {"_unresolved_risk": [rec]})[0] == {}

    def test_matching_row_record_is_kept_in_canonical_form(self):
        res = get_relevance_service().build_assessments(_mast(["Peach", "Apple"]), None)
        clean, _ = get_questionnaire_engine().sanitize_answers(
            res, {"_unresolved_risk": [_risk("agn1", "food_systemic_sev__agn1", "anaphylaxis", None, "사과")]})
        assert clean["_unresolved_risk"] == [_risk("agn1", "food_systemic_sev__agn1", "anaphylaxis", "Apple", "사과")]

    def test_crossreact_record_must_name_a_candidate_of_that_lead(self):
        res = get_relevance_service().build_assessments(_mast(["Birch", "Milk"]), None)
        eng = get_questionnaire_engine()
        ok = eng.sanitize_answers(res, {"_unresolved_risk": [
            _risk("agn0", "crossreact_sev__agn0", "anaphylaxis", "Apple")]})[0]
        assert ok["_unresolved_risk"] == [_risk("agn0", "crossreact_sev__agn0", "anaphylaxis", "Apple", "사과")]
        for food in ("Milk", "우유", "Codfish"):
            bad = [_risk("agn0", "crossreact_sev__agn0", "anaphylaxis", food)]
            assert eng.sanitize_answers(res, {"_unresolved_risk": bad})[0] == {}, food


class TestR45UnresolvedFoodsAreNotConfirmed:
    SCENARIO = {"food_symptoms__agn0": ["none"], "food_systemic": "no", "food_systemic_foods": ["agn0"],
                "food_systemic_sev__agn0": "anaphylaxis"}

    def test_unresolved_only_food_gets_its_own_conditional_card(self):
        res = _classified(["Apple"], dict(self.SCENARIO))
        assert res.assessments[0].relevance == ClinicalRelevance.INDETERMINATE
        for text in _decks(res):
            assert "실제로 증상이 확인된" not in text and "반드시 주의할 음식" not in text, text[:600]
            assert UNRESOLVED_HEAD in text and "이전 답변에 사과 아나필락시스" in text
            assert "익혀도 안전하다고 보지 마세요" in text and STOP_EATING in text
            assert "증상이 확인된 음식은 얼마나 주의해야" not in text, "미해결 음식에 '확인된 음식' 퀴즈를 붙이지 않는다"
            assert "증상 없이 드시던 음식은 이 결과만으로 끊지 않습니다" not in text, "같은 음식에 '끊지 않는다'를 쓰지 않는다"
            assert "사과는 이전 답변에 심한 반응이 적혀 있어 진료에서 확인하기 전에는 다시 먹지 마세요" in text

    def test_mixed_card_keeps_the_lists_apart(self):
        res = _classified(["Birch", "Apple", "Peach"], {
            "pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
            "food_symptoms__agn1": ["none"], "food_symptoms__agn2": ["none"],
            "food_systemic_foods": ["agn2"], "food_systemic_sev__agn2": "anaphylaxis"})
        quest, classic = _decks(res)
        for text in (quest, classic):
            confirmed = text[text.index("실제로 증상이 확인된"):text.index(UNRESOLVED_HEAD)]
            pending = text[text.index(UNRESOLVED_HEAD):]
            assert "사과" in confirmed and "복숭아" not in confirmed, confirmed
            assert "복숭아" in pending[:300] and "이전 답변에 복숭아 아나필락시스" in pending
            assert "복숭아 는 익혀도 안전하다고 보지 마세요" in pending or "복숭아는 익혀도 안전하다고 보지 마세요" in pending
        assert quest.count("증상이 확인된 음식은 얼마나 주의해야 할까요?") == 1

    @pytest.mark.parametrize("ui", ["quest", "classic"])
    @pytest.mark.parametrize("lang", ["ko", "en", "zh"])
    def test_every_language_and_deck_keeps_the_separate_block(self, client, ui, lang):
        out = _post(client, "/api/classify",
                    _body([_row(1, "Apple", 20.0, 4)], dict(self.SCENARIO), ui=ui, lang=lang))
        html_text = out["cardnews_html"]
        assert 'class="pending-foods"' in html_text
        assert 'class="section oas"' not in html_text, "'증상이 확인된 음식' 카드(와 그 퀴즈)를 만들지 않는다"


# ---------------------------------------------------------------------------
# 5차 검토(astra-6.3) — R4-3a 두 번째 정리의 상한 · R4-3b 전각 숫자 키 · R3-3 미해결 위험 음식의 '경증'
# ---------------------------------------------------------------------------
def _kb_names(*cats):
    import json
    from config.settings import BASE_DIR
    entries = json.loads((BASE_DIR / "data" / "allergen_knowledge_generated.json").read_text(encoding="utf-8"))["entries"]
    return [e["canonical_name"] for e in entries if e["category"] in cats]


def _orphan_all(n_food):
    """음식 전신 반응 '아니오' + 숨겨진 음식 선택·아나필락시스 — 첫 정리에서 음식마다 2건의 서버 기록."""
    keys = [f"agn{i}" for i in range(n_food)]
    return {"food_systemic": "no", "food_systemic_foods": keys,
            **{f"food_systemic_sev__{k}": "anaphylaxis" for k in keys}}


class TestR5SecondSanitizeKeepsEveryServerRecord:
    """server.py 가 정리하고 classify 가 다시 정리한다 — 첫 정리의 서버 기록은 두 번째에서 잘리지 않는다."""

    @staticmethod
    def _panel(n_food, n_other=0):
        foods = [n for n in _kb_names("food") if n != "Apple"][:n_food - 1] + ["Apple"]
        others = (_kb_names("pollen_tree", "pollen_grass", "pollen_weed", "mold", "animal", "mite", "insect")
                  [:n_other])
        assert len(foods) == n_food and len(others) == n_other
        return foods, others

    @pytest.mark.parametrize("n_food,n_other", [(21, 0), (75, 35)])
    def test_both_passes_keep_the_last_food(self, n_food, n_other):
        foods, others = self._panel(n_food, n_other)
        res = get_relevance_service().build_assessments(_mast(foods + others), None)
        eng = get_questionnaire_engine()
        clean, _ = eng.sanitize_answers(res, _orphan_all(n_food))
        assert len(clean["_unresolved_risk"]) == 2 * n_food
        again, _ = eng.sanitize_answers(res, clean)
        assert again == clean, "두 번째 정리에서 기록이 잘리면 안 된다"
        res = _classified(foods + others, _orphan_all(n_food))
        apple = _by(res, "Apple")
        assert "이전 답변에 사과 아나필락시스" in apple.rationale_ko, apple.rationale_ko

    def test_api_21_foods_apple_last(self, client):
        foods, _ = self._panel(21)
        out = _post(client, "/api/classify",
                    _body([_row(i + 1, n, 20.0, 4) for i, n in enumerate(foods)], _orphan_all(21)))
        apple = next(a for a in out["assessments"] if a["allergen_name"] == "Apple")
        assert "이전 답변에 사과 아나필락시스" in apple["rationale_ko"]
        assert "사과 아나필락시스" in out["report_markdown"]

    def test_api_110_rows(self, client):
        foods, others = self._panel(75, 35)
        rows = [_row(i + 1, n, 20.0, 4) for i, n in enumerate(foods + others)]
        assert len(rows) == 110
        out = _post(client, "/api/classify", _body(rows, _orphan_all(75)))
        apple = next(a for a in out["assessments"] if a["allergen_name"] == "Apple")
        assert "이전 답변에 사과 아나필락시스" in apple["rationale_ko"]

    def test_client_cap_still_binds(self):
        """상한은 패널에 맞출 뿐 없어지지 않는다 — 행마다 8가지 기록을 모두 보내면 상한에서 자르고, 서버 기록은 맨 앞."""
        foods, _ = self._panel(75)
        res = get_relevance_service().build_assessments(_mast(foods), None)
        eng = get_questionnaire_engine()
        room = eng._risk_room(res.assessments)
        client = [dict(r, food=foods[int(r["key"][3:])])
                  for r in TestR43ServerRecordsComeFirst._client_records(range(74))]
        ans = {"food_systemic": "no", "food_systemic_foods": ["agn74"], "food_systemic_sev__agn74": "anaphylaxis",
               "_unresolved_risk": client}
        risks = eng.sanitize_answers(res, ans)[0]["_unresolved_risk"]
        assert [r["key"] for r in risks[:2]] == ["agn74", "agn74"], "서버 기록이 맨 앞"
        assert len(risks) == 2 + room, (len(risks), room)

    def test_small_panel_keeps_the_floor(self):
        res = get_relevance_service().build_assessments(_mast(["Apple"]), None)
        assert get_questionnaire_engine()._risk_room(res.assessments) == 40


class TestR5KeyDigitsAreAscii:
    FOODS = ["Peach", "Egg yolk", "Banana", "Carrot", "Celery", "Cherry", "Grape", "Kiwi", "Melon", "Pear", "Apple"]

    @pytest.mark.parametrize("key", ["agn1０", "agn１０", "agn1٠", "agn١٠", "agn1𝟎"])
    def test_unicode_digit_key_is_rejected(self, client, key):
        assert self.FOODS.index("Apple") == 10
        ans = {"food_symptoms__agn10": ["none"],
               "_unresolved_risk": [_risk(key, "food_systemic_foods", "systemic", "Apple")]}
        res = get_relevance_service().build_assessments(_mast(self.FOODS), None)
        assert "_unresolved_risk" not in get_questionnaire_engine().sanitize_answers(res, dict(ans))[0]
        assert _by(_classified(self.FOODS, dict(ans)), "Apple").relevance == ClinicalRelevance.SENSITIZED_ONLY
        out = _post(client, "/api/classify",
                    _body([_row(i + 1, n, 20.0, 4) for i, n in enumerate(self.FOODS)], dict(ans)))
        assert next(a for a in out["assessments"] if a["allergen_name"] == "Apple")["relevance"] == "sensitized_only"

    def test_ascii_key_for_the_same_row_is_still_accepted(self):
        res = get_relevance_service().build_assessments(_mast(self.FOODS), None)
        clean, _ = get_questionnaire_engine().sanitize_answers(
            res, {"_unresolved_risk": [_risk("agn10", "food_systemic_foods", "systemic", "Apple")]})
        assert clean["_unresolved_risk"] == [_risk("agn10", "food_systemic_foods", "systemic", "Apple", "사과")]


class TestR5UnresolvedFoodIsNeverMild:
    ORPHAN_SEV = {"food_systemic": "no", "food_systemic_foods": ["agn0"], "food_systemic_sev__agn0": "anaphylaxis"}

    @staticmethod
    def _no_mild(res, name):
        a = _by(res, name)
        assert a.severity != "mild", (name, a.severity)
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        line = next(x for x in md.splitlines() if f"**{a.korean_name}**" in x and "—" in x)
        assert "경증" not in line, line
        for text in _decks(res):
            assert not re.search(rf"{a.korean_name}[^.]{{0,40}}경증", text)
        ocr = _mast([x.allergen_name for x in res.assessments])
        bundle = FHIRService().build_bundles_from_relevance(ocr, res, None, [])
        sevs = [r.get("severity") for e in bundle["allergy_intolerance_bundle"]["entry"]
                for r in e["resource"].get("reaction", [])
                if name in str(e["resource"].get("code"))]
        assert "mild" not in sevs, sevs
        return a

    def test_shellfish_oral_with_unanswered_severity(self):
        res = _classified(["Shrimp"], {"shellfish_react__agn0": "oral", **self.ORPHAN_SEV})
        a = self._no_mild(res, "Shrimp")
        assert a.severity is None and "이전 답변에 새우 아나필락시스" in a.rationale_ko

    @pytest.mark.parametrize("name,ans,expected", [
        ("Shrimp", {"shellfish_react__agn0": "oral", "severity__agn0": "mild"}, None),
        ("Apple", {"food_symptoms__agn0": ["oral"], "severity__agn0": "mild"}, None),
        # 지금 답의 피부 증상(전신 보고)이 중등증 하한을 준다 — 경증이 아니면 그대로 둔다
        ("Apple", {"food_symptoms__agn0": ["skin"], "severity__agn0": "mild"}, "moderate"),
    ])
    def test_explicit_mild_is_not_kept_next_to_the_unresolved_record(self, name, ans, expected):
        res = _classified([name], {**ans, **self.ORPHAN_SEV})
        assert self._no_mild(res, name).severity == expected

    def test_reclassifying_clears_an_earlier_mild(self):
        res = get_relevance_service().build_assessments(_mast(["Shrimp"]), None)
        eng = get_questionnaire_engine()
        eng.classify(res, {"shellfish_react__agn0": "oral"})
        assert res.assessments[0].severity == "mild"
        eng.classify(res, {"shellfish_react__agn0": "oral", **self.ORPHAN_SEV})
        assert res.assessments[0].severity is None

    def test_without_the_record_mild_is_unchanged(self):
        res = _classified(["Shrimp"], {"shellfish_react__agn0": "oral"})
        assert res.assessments[0].severity == "mild"

    def test_crossreact_scope_is_not_shown_as_local_for_that_food(self):
        """자작나무 문항에서 사과 입·목 + 사과 행의 버린 답에 아나필락시스 — '🟢 입·목 국소'·FHIR mild 로 적지 않는다."""
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "food_symptoms__agn1": ["oral"], "food_systemic_foods": ["agn1"], "food_systemic_sev__agn1": "anaphylaxis"}
        res = _classified(["Birch", "Apple"], dict(ans))
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        line = next(x for x in md.splitlines() if x.startswith("- 🚫 **사과**"))
        assert "입·목 국소" not in line and "경증" not in line, line
        eng = get_questionnaire_engine()
        clean = eng.normalize_answers(res, dict(ans))
        items = eng.crossreactive_food_items(res.assessments, clean)
        apple = next(it for it in items if it["en"] == "Apple")
        assert apple["severity_known"] is False
        bundle = FHIRService().build_bundles_from_relevance(_mast(["Birch", "Apple"]), res, None, items, clean)
        sevs = [r.get("severity") for e in bundle["allergy_intolerance_bundle"]["entry"]
                for r in e["resource"].get("reaction", []) if "Apple" in str(e["resource"].get("code"))]
        assert "mild" not in sevs, sevs

    def test_other_crossreact_foods_keep_their_badge(self):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple", "Pear"], "crossreact_sev__agn0": "oral",
               "food_symptoms__agn1": ["oral"], "food_systemic_foods": ["agn1"], "food_systemic_sev__agn1": "anaphylaxis"}
        res = _classified(["Birch", "Apple"], dict(ans))
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        pear = next(x for x in md.splitlines() if x.startswith("- 🚫 **배**"))
        assert "입·목 국소" in pear, pear


class TestR5SptClassGradeIsNotNoReaction:
    """SPT 행의 class 칸에 양성 등급('3+')만 있고 크기 숫자가 없으면 '반응 없음'이 아니라 '찍혔지만 읽지 못함'이다.
    한 곳(spt_wheal_mm)에서 정해 result_status·_is_positive·대조·FHIR 가 모두 따른다."""

    @staticmethod
    def _r(name="D. farinae", **kw):
        return AllergenResult(index=1, raw_text=name, allergen_name=name, **kw)

    @staticmethod
    def _res(rows):
        return get_relevance_service().build_assessments(
            OCRResult(test_type=TestType.SPT, patient=PatientInfo(name="t"), results=rows))

    @pytest.mark.parametrize("size_text", [None, "", "-", "0", "음성"])
    @pytest.mark.parametrize("cls", ["3+", "1+", "+", "Class 2", "P", "양성"])
    def test_positive_grade_without_a_number_is_unreadable(self, cls, size_text):
        r = self._r(**{"class": cls}, size_text=size_text)
        assert RelevanceService.spt_wheal_mm(r) == (None, True)
        assert RelevanceService.result_status(r, TestType.SPT) == "unknown"
        assert RelevanceService.result_status(r, TestType.SPT, negative_control_mm=1.0) == "unknown"
        assert not RelevanceService._is_positive(r, TestType.SPT)

    def test_printed_positive_keeps_its_effect(self):
        r = self._r(**{"class": "3+"}, interpretation="Positive")
        assert RelevanceService.result_status(r, TestType.SPT) == "positive"
        assert RelevanceService._is_positive(r, TestType.SPT)
        same = self._r(size_text="3+", interpretation="Positive")         # 크기 칸의 '3+' 와 같은 상태
        assert RelevanceService.result_status(same, TestType.SPT) == "positive"

    @pytest.mark.parametrize("cls", ["0", "", "-", None, "N", "음성", "0+"])
    def test_zero_or_blank_class_stays_no_reaction(self, cls):
        r = self._r(**{"class": cls})
        assert RelevanceService.spt_wheal_mm(r) == (None, False)
        assert RelevanceService.result_status(r, TestType.SPT) == "negative"

    @pytest.mark.parametrize("kw,status", [
        ({"mean_mm": 1.0}, "negative"), ({"mean_mm": 0.0}, "negative"), ({"value": 1.0}, "negative"),
        ({"value": 5.0}, "positive"), ({"size_text": "5x3"}, "positive"), ({"size_text": "1x1"}, "negative"),
    ])
    def test_a_number_still_wins(self, kw, status):
        r = self._r(**{"class": "3+"}, **kw)
        assert RelevanceService.spt_wheal_mm(r)[1] is False
        assert RelevanceService.result_status(r, TestType.SPT) == status

    def test_allergen_row_is_not_reported_negative(self):
        ocr_rows = [AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6x6"),
                    AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text="0"),
                    self._r(**{"class": "3+"})]
        res = self._res(ocr_rows)
        neg = next(n for n in res.tested_negatives if n.allergen_name == "D. farinae")
        assert neg.status == "unknown"
        md = get_report_service().build_patient_report_markdown(res, {"name": "t"}, None)
        assert "판정하지 않은 항목" in md and "미국집먼지진드기 (값 없음, class 3+)" in md
        ocr = OCRResult(test_type=TestType.SPT, patient=PatientInfo(name="t"), results=ocr_rows)
        obs = FHIRService().build_bundles_from_relevance(ocr, res, None, [])["observation_bundle"]["entry"]
        df = next(e["resource"] for e in obs if "D. farinae" in str(e["resource"].get("code")))
        codes = [c.get("code") for i in df.get("interpretation") or [] for c in i.get("coding") or []]
        assert "N" not in codes and "NEG" not in codes, df.get("interpretation")

    def test_saline_with_a_positive_class_is_unreadable(self):
        res = self._res([AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6x6"),
                         AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", **{"class": "1+"}),
                         AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)])
        neg = next(c for c in res.controls if c.kind == "negative")
        assert neg.status == "unknown" and RelevanceService.control_validity(neg) == "unreadable"
        line = res.control_check["line_ko"]
        assert "음성 대조(생리식염수) 크기를 읽지 못했습니다(class 1+). 결과지에서 직접 확인하세요" in line
        assert "대조 반응 없음" not in line and "적절" not in line.split("양성 대조")[0]
        assert RelevanceService.negative_control_mm(OCRResult(
            test_type=TestType.SPT, patient=PatientInfo(name="t"),
            results=[AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", **{"class": "1+"})])) is None

    def test_histamine_with_a_positive_class_is_unreadable_not_weak(self):
        res = self._res([AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", **{"class": "3+"}),
                         AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", size_text="0"),
                         AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)])
        pos = next(c for c in res.controls if c.kind == "positive")
        assert RelevanceService.control_validity(pos) == "unreadable"
        line = res.control_check["line_ko"]
        assert "양성 대조(히스타민) 크기를 읽지 못했습니다(class 3+)" in line and "약하거나 없습니다" not in line

    def test_controls_with_zero_class_are_unchanged(self):
        res = self._res([AllergenResult(index=1, raw_text="Histamine", allergen_name="Histamine", size_text="6x6"),
                         AllergenResult(index=2, raw_text="Saline", allergen_name="Saline", **{"class": "0"}),
                         AllergenResult(index=3, raw_text="Peanut", allergen_name="Peanut", mean_mm=5.0)])
        neg = next(c for c in res.controls if c.kind == "negative")
        assert RelevanceService.control_validity(neg) == "expected"


# ---------------------------------------------------------------------------
# 6차 검토(astra-6.3) — 한글 이름만 있는 음식 행의 버린 답 기록
# ---------------------------------------------------------------------------
class TestR6RowsAreIdentifiedByIndex:
    """행은 agn 번호로 정한다. 서버가 만든 기록은 행의 이름이 어떻든 자기 두 번째 정리에서 살아남는다."""
    KINDS = {
        "en_only": {"allergen_name": "Codfish"},                                   # 지식베이스에 한글 이름이 없다
        "ko_only": {"allergen_name": "", "korean_name": "사과", "category": "food"},
        "both": {"allergen_name": "Peach"},
    }

    @classmethod
    def _res(cls, kinds):
        rows = [AllergenResult(index=i + 1, raw_text="x", value=20.0, **{"class": 4}, **cls.KINDS[k])
                for i, k in enumerate(kinds)]
        res = get_relevance_service().build_assessments(
            OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="t"), results=rows))
        assert len(res.assessments) == len(kinds)
        return res

    @staticmethod
    def _answers(n):
        keys = [f"agn{i}" for i in range(n)]
        return {**{f"food_symptoms__{k}": ["oral"] for k in keys}, "food_systemic": "no",
                "food_systemic_foods": keys, **{f"food_systemic_sev__{k}": "anaphylaxis" for k in keys}}

    @pytest.mark.parametrize("kinds", [["en_only"], ["ko_only"], ["both"], ["en_only", "ko_only", "both"],
                                       ["ko_only", "both", "en_only"]])
    def test_sanitize_twice_keeps_every_derived_record(self, kinds):
        res = self._res(kinds)
        eng = get_questionnaire_engine()
        first, _ = eng.sanitize_answers(res, self._answers(len(kinds)))
        derived = first["_unresolved_risk"]
        assert sorted((r["key"], r["question"]) for r in derived) == sorted(
            (f"agn{i}", q) for i in range(len(kinds)) for q in ("food_systemic_foods", f"food_systemic_sev__agn{i}"))
        second, _ = eng.sanitize_answers(res, first)
        assert second["_unresolved_risk"] == derived
        assert all(r["food"] or r["food_ko"] for r in derived)
        assert all(r["food"] != "" and r["food_ko"] != "" for r in derived), "빈 이름은 None 으로 둔다"

    def test_korean_only_apple_is_not_mild_after_both_passes(self, client):
        res = self._res(["ko_only"])
        eng = get_questionnaire_engine()
        first, _ = eng.sanitize_answers(res, self._answers(1))
        eng.classify(res, first)                      # server.py 와 같은 순서 — 정리한 답을 다시 정리한다
        apple = res.assessments[0]
        assert apple.severity is None and not COOKING.search(apple.rationale_ko), apple.rationale_ko
        assert "이전 답변에 사과 아나필락시스" in apple.rationale_ko
        row = {"index": 1, "raw_text": "사과", "allergen_name": "", "korean_name": "사과", "category": "food",
               "value": 20.0, "class": 4}
        out = _post(client, "/api/classify", _body([row], self._answers(1)))
        api = out["assessments"][0]
        assert "이전 답변에 사과 아나필락시스" in api["rationale_ko"] and not COOKING.search(api["rationale_ko"])
        assert not COOKING.search(out["report_markdown"])
        for deck in (out["cardnews_html"],):
            assert "익히면 증상이 줄어드는" not in _text(deck)

    @pytest.mark.parametrize("food,food_ko,kept", [
        (None, "사과", True), ("사과", None, True), ("Apple", None, False), (None, None, False), ("Peach", "사과", False)])
    def test_client_record_for_a_korean_only_row(self, food, food_ko, kept):
        res = self._res(["ko_only"])
        rec = _risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", food, food_ko)
        clean, _ = get_questionnaire_engine().sanitize_answers(res, {"_unresolved_risk": [rec]})
        if kept:
            assert clean["_unresolved_risk"] == [_risk("agn0", "food_systemic_sev__agn0", "anaphylaxis", None, "사과")]
        else:
            assert clean == {}
