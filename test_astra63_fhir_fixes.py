"""gpt-6.3-astra 독립 검토(2026-12-12) — FHIR 내보내기·항원 코딩 결함의 회귀.

검토가 지적한 것을 합성 입력으로 재현한 뒤 고쳤다. 각 테스트의 설명이 곧 재현 시나리오다.
LLM·외부 용어 서버는 부르지 않는다(SNOMED 코드는 고칠 때 tx.fhir.org $lookup 으로 확인했다).
"""
import json
import logging
import re

import pytest
from fastapi.testclient import TestClient

import server
from config.settings import settings
from models.schemas import AllergenResult, InterpretationType, OCRResult, PatientInfo, TestType
from services.fhir_service import FHIRService
from services.ocr_service import get_ocr_service
from services.questionnaire_service import QP_POLLEN, Q_PATTERN
from test_release_gate_fixes import HARD_NEGATIVES, OWN
from utils.allergen_mapper import get_allergen_mapper

logging.getLogger("utils.allergen_mapper").setLevel(logging.ERROR)
logging.getLogger("services.ocr_service").setLevel(logging.ERROR)

ORIGIN = {"Origin": "http://testserver"}
SCT = "http://snomed.info/sct"
# FHIR R4 id 문법(http://hl7.org/fhir/R4/datatypes.html#id)
FHIR_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
HISTAMINE_REAGENT = "36703747"     # OMOP 'Skin prick test histamine positive control' — 시약/대조이지 검사 기법이 아니다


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


def _fhir(client, test_type, rows, answers=None, screening=None, patient=None):
    scr = {"allergic_diseases": [], "current_medications": [], "organ_systems": [], "pets": [], **(screening or {})}
    body = {"ocr": {"test_type": test_type, "patient": {"name": "김환자", "test_date": "2026-06-15", **(patient or {})},
                    "results": rows},
            "screening": scr, "answers": answers or {}}
    r = client.post("/api/fhir", json=body)
    assert r.status_code == 200, (r.status_code, r.text[:400])
    return r.json()


def _resources(bundle):
    return [e["resource"] for e in bundle["entry"]]


def _allergen_obs(out, name):
    hits = [o for o in _resources(out["observation_bundle"]) if o["code"].get("text", "").endswith(f" - {name}")]
    assert len(hits) == 1, [o["code"].get("text") for o in _resources(out["observation_bundle"])]
    return hits[0]


def _allergy(out, name):
    hits = [r for r in _resources(out["allergy_intolerance_bundle"]) if r["code"]["text"].startswith(name)]
    assert len(hits) == 1, [r["code"]["text"] for r in _resources(out["allergy_intolerance_bundle"])]
    return hits[0]


def _interp(obs):
    return [c["code"] for i in obs.get("interpretation", []) for c in i.get("coding", [])]


def _parse(data):
    return get_ocr_service()._parse_ocr_result(data)


# ---------------------------------------------------------------------------
# FHIR-01 — valueQuantity 와 interpretation 이 서로 다른 팽진 값을 봤다
# ---------------------------------------------------------------------------
class TestWhealMeanIsDerivedOnce:
    def _obs(self, **row):
        r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", unit="mm", **row)
        return FHIRService().create_observation(r, patient_id="p1", test_type=TestType.SPT, histamine_mean_mm=6.0)

    def test_multiplication_sign_gives_one_mean_for_value_and_interpretation(self):
        """size_text='5×3', 평균 없음 → 예전에는 valueQuantity 4.0 mm 인데 interpretation 은 NEG 였다."""
        obs = self._obs(size_text="5×3")
        assert obs["valueQuantity"]["value"] == 4.0
        assert _interp(obs) == ["POS"]
        comps = {c["code"]["coding"][0]["code"]: c["valueQuantity"]["value"] for c in obs["component"]
                 if c.get("valueQuantity")}
        assert comps["45880776"] == 4.0, "평균 component 도 같은 값"

    @pytest.mark.parametrize("size_text", ["5/3", "5-3", "5 x", "?5"])
    def test_unreadable_measurement_is_not_reported_negative(self, size_text):
        """숫자는 있는데 읽지 못한 표기는 '반응 없음'이 아니다 — 값도 판정도 붙이지 않는다."""
        obs = self._obs(size_text=size_text)
        assert "valueQuantity" not in obs and obs["dataAbsentReason"]["coding"][0]["code"] == "unknown"
        assert size_text in obs["dataAbsentReason"].get("text", "")
        assert "interpretation" not in obs, obs.get("interpretation")
        mm = [c for c in obs.get("component", []) if c.get("valueQuantity", {}).get("unit") == "mm"]
        assert mm == [], "읽지 못한 표기에서 장축·단축을 지어내지 않는다"

    @pytest.mark.parametrize("size_text", [None, "", "-", "0"])
    def test_blank_cell_stays_negative(self, size_text):
        """SPT 입력폼의 빈칸(·'-'·0)은 '반응 없음'이다 — 기존 판정을 유지한다."""
        assert _interp(self._obs(size_text=size_text)) == ["NEG"]

    def test_end_to_end_from_ocr_rows(self, client):
        """OCR 파서 → /api/fhir: '5×3'(히스타민 6) 행이 4.0 mm·POS 로 나가고 알레르기 판정 대상에도 든다."""
        parsed = _parse({"test_type": "SPT", "patient": {"histamine_mean_mm": 6, "negative_control_mean_mm": 0},
                         "results": [{"allergen_name": "Peanut", "size_text": "5×3"}]})
        ocr = json.loads(parsed.model_dump_json())
        out = _fhir(client, "SPT", ocr["results"], patient=ocr["patient"])
        obs = _allergen_obs(out, "Peanut")
        assert obs["valueQuantity"]["value"] == 4.0 and _interp(obs) == ["POS"]
        assert [r["code"]["text"].split(" ")[0] for r in _resources(out["allergy_intolerance_bundle"])] == ["Peanut"]


# ---------------------------------------------------------------------------
# FHIR-03 — CDM 부분 문자열 폴백이 이름이 닮은 다른 항원의 코드를 붙였다
# ---------------------------------------------------------------------------
class TestCodingNeverBorrowsAnotherAntigen:
    @pytest.mark.parametrize("name,forbidden,category", HARD_NEGATIVES, ids=[n for n, _f, _c in HARD_NEGATIVES])
    def test_lookalike_names_get_no_borrowed_coding(self, name, forbidden, category):
        """F2 의 닮은 이름 목록을 FHIR 코딩 경로(get_coding)로도 본다. 예전: Pea → Peanut(42538933),
        Rye → Rye grass pollen, Goat milk → Oat, Catfish → Cat dander, Bee → Beech pollen."""
        m = get_allergen_mapper()
        c = m.get_coding(name, "")
        own = OWN.get(name)
        if own:
            assert c and c == m.get_coding(own, ""), (name, c)
        else:
            assert c is None, f"{name} 에 다른 항원의 코드: {c}"

    @pytest.mark.parametrize("name,canonical", [
        ("Cashew nut", "Cashew"), ("Pineapp1e", "Pineapple"), ("Rye f1our", "Rye flour"), ("Egg yo1k", "Egg yolk"),
        ("Cu1tivated oat", "Cultivated oat"), ("Birch pollen", "Birch"), ("Birch (t3)", "Birch"),
        ("Cat hair", "Cat dander"), ("Cow", "Cow dander"),
    ])
    def test_registry_aliases_and_typos_resolve_to_their_own_code(self, name, canonical):
        """레지스트리 별칭·OCR 오타는 같은 항원 판정(find_allergen)을 거쳐 자기 코드로 간다.
        예전에는 부분 문자열이 먼저 붙어 Pineapp1e → Pine pollen, Rye f1our → Rye grass pollen,
        Cashew nut → White ash pollen 이었다."""
        m = get_allergen_mapper()
        want = m.get_coding(canonical, "")
        assert want and want["system"] == SCT
        assert m.get_coding(name, "") == want, (name, m.get_coding(name, ""))

    @pytest.mark.parametrize("name,borrowed", [("Pea", "42538933"), ("Catfish", "4125384")])
    def test_fhir_resources_keep_unresolved_allergen_text_only(self, client, name, borrowed):
        """양성 Pea(피부 증상) → 예전에는 confirmed AllergyIntolerance 의 코드가 Peanut 이었다."""
        out = _fhir(client, "MAST", [{"index": 1, "raw_text": name, "allergen_name": name, "value": 5.0, "class": 3,
                                      "interpretation": "Positive"}],
                    answers={"food_symptoms__agn0": ["skin"]})
        ai = _allergy(out, name)
        assert ai["code"]["coding"] == [] and ai["code"]["text"] == name
        obs = _allergen_obs(out, name)
        assert borrowed not in json.dumps(out, ensure_ascii=False)
        assert not any(c["code"].get("coding") and "IgE class" not in c["code"].get("text", "")
                       for c in obs.get("component", [])), obs.get("component")


# ---------------------------------------------------------------------------
# FHIR-04 — 비교 연산자를 '<' 만 읽고 '<=' 를 '<' 로 바꿨다
# ---------------------------------------------------------------------------
class TestComparatorIsPreserved:
    @pytest.mark.parametrize("text,op,value", [
        (">100", ">", 100.0), ("≥100", ">=", 100.0), (">=17.5", ">=", 17.5),
        ("<=0.35", "<=", 0.35), ("≤0.35", "<=", 0.35), ("<0.35", "<", 0.35), ("< 1.0", "<", 1.0),
    ])
    def test_value_quantity_keeps_operator(self, text, op, value):
        r = AllergenResult(index=1, raw_text=f"Peanut {text}", allergen_name="Peanut", value=None,
                           value_text=text, unit="kU/L")
        obs = FHIRService().create_observation(r, patient_id="p1", test_type=TestType.UNICAP)
        vq = obs["valueQuantity"]
        assert (vq["comparator"], vq["value"], vq["code"]) == (op, value, "kU/L")
        assert "dataAbsentReason" not in obs

    def test_interpretation_follows_the_whole_interval(self):
        """OCR 파서 → FHIR: '>100' 은 POS, '<1.0'·'<=0.35' 는 0.35 를 걸치므로 NEG 로 단정하지 않는다."""
        parsed = _parse({"test_type": "UniCAP", "results": [
            {"allergen_name": "Peanut", "value_text": ">100"},
            {"allergen_name": "Egg white", "value_text": "<1.0"},
            {"allergen_name": "Milk", "value_text": "<=0.35"},
            {"allergen_name": "Soybean", "value_text": "<0.35"}]})
        bundle = FHIRService().create_observation_bundle(parsed, patient_id="p1")
        got = {o["code"]["text"].split(" - ")[-1]: _interp(o) for o in _resources(bundle)}
        assert got["Peanut"] == ["POS"]
        assert got["Soybean"] == ["NEG"]
        assert "NEG" not in got["Egg white"] and "NEG" not in got["Milk"], got


# ---------------------------------------------------------------------------
# FHIR-06 — 환자 이름이 리소스 id 가 되고, 차트 번호는 버려졌다
# ---------------------------------------------------------------------------
class TestPatientReference:
    ROWS = [{"index": 1, "raw_text": "Birch", "allergen_name": "Birch", "value": 5.0, "class": 3,
             "interpretation": "Positive"}]

    @staticmethod
    def _refs(out):
        refs = []
        for key in ("observation_bundle", "allergy_intolerance_bundle", "screening_bundle"):
            for r in _resources(out[key]):
                refs.append(r.get("subject") or r.get("patient"))
        return refs

    def test_same_name_different_charts_are_told_apart(self, client):
        """'Alex Kim' 두 명(A100·B100) → 예전에는 둘 다 Patient/Alex_Kim(밑줄은 id 문법 위반)."""
        outs = {chart: _fhir(client, "MAST", self.ROWS, screening={"allergic_diseases": ["asthma"]},
                             patient={"name": "Alex Kim", "patient_id_external": chart}) for chart in ("A100", "B100")}
        seen = {}
        for chart, out in outs.items():
            refs = self._refs(out)
            assert len(refs) >= 3
            targets = {ref["reference"] for ref in refs}
            assert len(targets) == 1, "한 내보내기 안에서는 모든 리소스가 같은 환자를 가리킨다"
            target = targets.pop()
            assert target.startswith("Patient/") and FHIR_ID.match(target.split("/", 1)[1]), target
            assert "Alex" not in target, "이름을 식별자로 쓰지 않는다"
            for ref in refs:
                assert ref["display"] == "Alex Kim"
                assert ref["identifier"]["value"] == chart
                assert ref["identifier"]["type"]["coding"][0]["code"] == "MR"
            seen[chart] = target
        assert seen["A100"] != seen["B100"]

    def test_every_resource_id_is_valid(self, client):
        out = _fhir(client, "MAST", self.ROWS, screening={"allergic_diseases": ["asthma"], "organ_systems": ["nasal"]},
                    patient={"name": "김 환자_테스트"})
        for key in ("observation_bundle", "allergy_intolerance_bundle", "screening_bundle"):
            assert FHIR_ID.match(out[key]["id"])
            for r in _resources(out[key]):
                assert FHIR_ID.match(r["id"]), r["id"]
                ref = (r.get("subject") or r.get("patient"))["reference"]
                assert FHIR_ID.match(ref.split("/", 1)[1]), ref
                assert "identifier" not in (r.get("subject") or r.get("patient")), "차트 번호가 없으면 붙이지 않는다"

    def test_direct_builders_do_not_turn_a_name_into_an_id(self):
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="홍 길동"), results=[
            AllergenResult(index=1, raw_text="Birch", allergen_name="Birch", value=5.0, class_value=3)])
        fs = FHIRService()
        for bundle in (fs.create_observation_bundle(ocr), fs.create_observation_bundle(ocr, patient_id="홍 길동")):
            ref = _resources(bundle)[0]["subject"]
            assert FHIR_ID.match(ref["reference"].split("/", 1)[1]) and ref["display"] == "홍 길동", ref
        assert _resources(fs.create_observation_bundle(ocr, patient_id="showcase-patient"))[0]["subject"][
            "reference"] == "Patient/showcase-patient", "유효한 id 는 그대로 쓴다"


# ---------------------------------------------------------------------------
# FHIR-07 — 소 상피(Cattle)가 소고기와 같은 SNOMED 코드를 받았다
# ---------------------------------------------------------------------------
class TestCowDanderIsNotBeef:
    def test_cattle_aliases_get_cow_dander_code(self):
        """Cattle epithelium 5 kU/L · Beef 0 kU/L → 예전에는 둘 다 1208812005(Bos taurus protein)."""
        m = get_allergen_mapper()
        for name in ("Cattle", "Cattle epithelium", "Cattle dander", "Cow epithelium", "Cow hair", "소 상피"):
            assert m.get_coding(name, "")["code"] == "260153004", name
        assert m.get_coding("Beef", "")["code"] == "1208812005"

    def test_opposite_results_do_not_share_one_code(self):
        ocr = OCRResult(test_type=TestType.MAST, patient=PatientInfo(name="x"), results=[
            AllergenResult(index=1, raw_text="Cattle epithelium", allergen_name="Cattle epithelium", value=5.0,
                           class_value=3),
            AllergenResult(index=2, raw_text="Beef", allergen_name="Beef", value=0.0, class_value=0)])
        obs = _resources(FHIRService().create_observation_bundle(ocr, patient_id="p1"))
        codes = [o["component"][0]["code"]["coding"][0]["code"] for o in obs]
        assert codes == ["260153004", "1208812005"]

    def test_every_registry_alias_resolves_to_its_canonical_code(self):
        """레지스트리 항목의 모든 이름(정규명·한글명·별칭·OCR 변형)은 정규명과 같은 코드로 풀린다."""
        m = get_allergen_mapper()
        bad = []
        for e in m.database.entries:
            want = m.get_coding(e.canonical_name, "")
            if not want or want["system"] != SCT:
                continue
            for n in [e.korean_name] + e.aliases + e.ocr_aliases:
                got = m.get_coding(n, "") if n else want
                if not got or got["code"] != want["code"]:
                    bad.append((e.canonical_name, n, got and got["code"], want["code"]))
        assert bad == []


# ---------------------------------------------------------------------------
# FHIR-08 — 검사 대조 판정(control_check)이 FHIR 에서 사라졌다
# ---------------------------------------------------------------------------
class TestSkinTestControlsTravelWithTheResults:
    @staticmethod
    def _rows(saline_mm):
        return [{"index": 1, "raw_text": "Peanut 4", "allergen_name": "Peanut", "mean_mm": 4.0, "unit": "mm"},
                {"index": 2, "raw_text": "Histamine 6", "allergen_name": "Histamine", "mean_mm": 6.0, "unit": "mm"},
                {"index": 3, "raw_text": f"Saline {saline_mm}", "allergen_name": "Saline", "mean_mm": saline_mm,
                 "unit": "mm"}]

    def test_reactive_saline_qualifies_the_export(self, client):
        """Peanut 4 mm·히스타민 6·생리식염수 4 → 예전에는 생리식염수 0 일 때와 똑같이 final·POS 로만 나갔다.
        판정 코드는 감별 화면과 같은 기준(result_status, 음성 대조 보정)을 따르고, 대조 경고를 함께 싣는다."""
        from services.relevance_service import RelevanceService
        bad = _fhir(client, "SPT", self._rows(4.0), answers={"food_symptoms__agn0": ["skin"]})
        good = _fhir(client, "SPT", self._rows(0.0), answers={"food_symptoms__agn0": ["skin"]})
        b_obs, g_obs = _allergen_obs(bad, "Peanut"), _allergen_obs(good, "Peanut")
        peanut = AllergenResult(index=1, raw_text="Peanut 4", allergen_name="Peanut", mean_mm=4.0)
        want = {"positive": "POS", "negative": "NEG", "equivocal": "IND"}[
            RelevanceService.result_status(peanut, TestType.SPT, 4.0)]
        assert _interp(b_obs) == [want] and _interp(g_obs) == ["POS"]
        assert want != "NEG"
        b_note = " ".join(n["text"] for n in b_obs.get("note", []))
        assert "음성 대조에도 반응" in b_note and "주의" in b_obs["interpretation"][0]["text"]
        assert "음성 대조에도 반응" not in " ".join(n["text"] for n in g_obs.get("note", []))
        assert "text" not in g_obs["interpretation"][0]

    def test_controls_are_exported_as_their_own_measurements(self, client):
        out = _fhir(client, "SPT", self._rows(4.0))
        ctrl = [o for o in _resources(out["observation_bundle"]) if "control" in o["code"].get("text", "").lower()]
        by_kind = {("positive" if "positive" in o["code"]["text"].lower() else "negative"): o for o in ctrl}
        assert by_kind["positive"]["valueQuantity"]["value"] == 6.0
        assert by_kind["negative"]["valueQuantity"]["value"] == 4.0
        assert any(c["code"] == HISTAMINE_REAGENT for c in by_kind["positive"]["code"].get("coding", []))
        # 대조는 알러젠 결과처럼 보이지 않는다: 알러젠 코드·component 없음, POS/NEG 판정 코드 없음 — 유효성만 글로
        assert "양성 결과 해석 주의" in by_kind["negative"]["interpretation"][0]["text"], "반응한 음성 대조"
        assert "검사 유효" in by_kind["positive"]["interpretation"][0]["text"]
        for o in ctrl:
            assert _interp(o) == [] and "component" not in o
            assert all(c.get("code") != "37968009" for c in o["code"].get("coding", [])), "Prick test(알러젠 검사) 코드 아님"
            assert o["subject"] == _allergen_obs(out, "Peanut")["subject"]
            assert "알레르기 결과가 아닙니다" in o["note"][0]["text"]
        # 대조는 알레르기가 아니다
        ai = " ".join(r["code"]["text"] for r in _resources(out["allergy_intolerance_bundle"]))
        assert "Histamine" not in ai and "Saline" not in ai

    def test_method_is_the_technique_not_the_histamine_reagent(self, client):
        obs = _allergen_obs(_fhir(client, "SPT", self._rows(0.0)), "Peanut")
        assert obs["method"].get("text") and "prick" in obs["method"]["text"].lower()
        assert all(c["code"] != HISTAMINE_REAGENT for c in obs["method"].get("coding", []))

    def test_direct_observation_bundle_carries_controls_too(self):
        """검증 2차: create_observation_bundle(Streamlit app.py 경로)은 대조 행을 버려 대조 측정·경고가 사라졌다."""
        rows = [AllergenResult(**r) for r in self._rows(4.0)]
        ocr = OCRResult(test_type=TestType.SPT, results=rows, patient=PatientInfo(name="김환자", test_date="2026-06-15"))
        b = FHIRService().create_observation_bundle(ocr)
        texts = [o["code"]["text"] for o in _resources(b)]
        assert texts == ["Prick test - Peanut", "Skin prick test positive control (histamine)",
                         "Skin prick test negative control (saline)"]
        peanut = _resources(b)[0]
        assert "음성 대조에도 반응" in " ".join(n["text"] for n in peanut.get("note", []))
        assert "주의" in peanut["interpretation"][0]["text"]
        assert len({json.dumps(o["subject"], sort_keys=True) for o in _resources(b)}) == 1

    def test_api_and_direct_paths_export_the_same_controls(self, client):
        rows = self._rows(4.0)
        api = _fhir(client, "SPT", rows)["observation_bundle"]
        ocr = OCRResult(test_type=TestType.SPT, results=[AllergenResult(**r) for r in rows],
                        patient=PatientInfo(name="김환자", test_date="2026-06-15"))
        direct = FHIRService().create_observation_bundle(ocr)

        def shape(b):
            return [(o["code"]["text"], (o.get("valueQuantity") or {}).get("value"),
                     [i.get("text") for i in o.get("interpretation", [])]) for o in _resources(b)]
        assert shape(api) == shape(direct)

    @pytest.mark.parametrize("hist,saline,want_vals", [("6×4", "0×0", [5.0, 0.0]), ("6x4", "1x1", [5.0, 1.0])])
    def test_size_text_only_controls_keep_their_values(self, client, hist, saline, want_vals):
        """검증 2차: 대조가 크기 칸('6×4')으로만 오면 값 없이 dataAbsentReason 인데 해석은 '검사 유효'라고 했다."""
        rows = [{"index": 1, "raw_text": "Peanut", "allergen_name": "Peanut", "mean_mm": 5.0, "unit": "mm"},
                {"index": 2, "raw_text": "Histamine", "allergen_name": "Histamine", "size_text": hist, "unit": "mm"},
                {"index": 3, "raw_text": "Saline", "allergen_name": "Saline", "size_text": saline, "unit": "mm"}]
        out = _fhir(client, "SPT", rows)
        ctrl = [o for o in _resources(out["observation_bundle"]) if "control" in o["code"]["text"].lower()]
        assert [o["valueQuantity"]["value"] for o in ctrl] == want_vals
        assert all("dataAbsentReason" not in o for o in ctrl)
        assert "검사 유효" in ctrl[0]["interpretation"][0]["text"]
        assert "적절" in ctrl[1]["interpretation"][0]["text"]
        # 히스타민 크기 칸이 A/H 비 component 에도 쓰인다(Peanut 5 / 히스타민 5 = 1.0)
        peanut = _allergen_obs(out, "Peanut")
        assert [c["valueQuantity"]["value"] for c in peanut["component"] if "A/H" in c["code"].get("text", "")] == [1.0]
        # 직접 경로도 같다
        ocr = OCRResult(test_type=TestType.SPT, results=[AllergenResult(**r) for r in rows],
                        patient=PatientInfo(name="김환자"))
        direct = [o for o in _resources(FHIRService().create_observation_bundle(ocr))
                  if "control" in o["code"]["text"].lower()]
        assert [o["valueQuantity"]["value"] for o in direct] == want_vals

    def test_unreadable_control_is_not_called_valid(self):
        """크기를 읽지 못한 대조는 '검사 유효'도 '대조 반응 있음'도 아니다."""
        from models.schemas import TestControl
        b = {"entry": []}
        controls = [TestControl(kind="positive", name="Histamine", size_text="?6", status="unknown"),
                    TestControl(kind="negative", name="Saline", size_text="1/1", status="unknown")]
        FHIRService()._attach_spt_controls(b, controls, None, {"reference": "Patient/p1"}, None)
        for o in _resources(b):
            assert "dataAbsentReason" in o and "valueQuantity" not in o
            assert "읽지 못함" in o["interpretation"][0]["text"]

    def test_patient_field_controls_are_exported_too(self, client):
        """결과지의 환자 정보 칸에서 읽은 대조 값(histamine_mean_mm·negative_control_mean_mm)도 내보낸다."""
        out = _fhir(client, "SPT", self._rows(0.0)[:1],
                    patient={"histamine_mean_mm": 1.0, "negative_control_mean_mm": 0.0})
        obs = _allergen_obs(out, "Peanut")
        assert "양성 대조(히스타민) 반응이 약하거나 없습니다" in " ".join(n["text"] for n in obs.get("note", []))
        ctrl = [o for o in _resources(out["observation_bundle"]) if "control" in o["code"].get("text", "").lower()]
        assert sorted(o["valueQuantity"]["value"] for o in ctrl) == [0.0, 1.0]


# ---------------------------------------------------------------------------
# FHIR-09 — 단위 앞부분만 보고 UCUM 코드를 붙였다(IU/L → [IU]/mL, 1,000배)
# ---------------------------------------------------------------------------
class TestUnitCoding:
    @staticmethod
    def _obs(unit, value=100.0, class_value=None):
        r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=value, unit=unit,
                           class_value=class_value)
        return FHIRService().create_observation(r, patient_id="p1", test_type=TestType.UNICAP)

    @pytest.mark.parametrize("unit,code", [
        ("kU/L", "kU/L"), ("kUA/L", "kU/L"), ("KU/l", "kU/L"), ("kIU/L", "k[IU]/L"),
        ("IU/mL", "[IU]/mL"), ("IU/ml", "[IU]/mL"), ("IU/L", "[IU]/L"),
    ])
    def test_complete_unit_is_mapped(self, unit, code):
        vq = self._obs(unit)["valueQuantity"]
        assert (vq["value"], vq["unit"], vq["code"], vq["system"]) == (100.0, unit, code, "http://unitsofmeasure.org")

    @pytest.mark.parametrize("unit", ["IU/L", "ng/mL", "kU/mL", "U/g"])
    def test_cutoff_is_not_applied_on_another_scale(self, unit):
        """100 IU/L = 0.1 kU/L — 0.35 kU/L 기준으로 POS 를 붙이지 않는다(값을 바꾸지 않고 판정을 미룬다)."""
        obs = self._obs(unit)
        assert "interpretation" not in obs
        assert any("0.35 kU/L" in n["text"] for n in obs.get("note", []))

    @pytest.mark.parametrize("unit", ["ng/mL", "kU/mL", "U/g", "IUmL"])
    def test_unknown_unit_gets_no_ucum_code(self, unit):
        vq = self._obs(unit)["valueQuantity"]
        assert vq["unit"] == unit and "code" not in vq and "system" not in vq

    def test_report_class_still_interprets_on_another_scale(self):
        """결과지가 직접 찍은 class 는 단위와 무관한 판정이다."""
        assert _interp(self._obs("IU/L", class_value=3)) == ["POS"]

    @pytest.mark.parametrize("cls,want", [
        ("P", "POS"), ("양성", "POS"), ("阳性", "POS"), ("N", "NEG"), ("음성", "NEG"), ("阴性", "NEG"), (0, "NEG"),
    ])
    def test_printed_qualitative_class_keeps_its_polarity(self, cls, want):
        """검증 2차: MAST Peanut class='P'·IU/L·100 → 예전에는 단위 때문에 해석을 지웠다.
        판정은 result_status 그대로이고, '기준 미적용' 메모는 class 가 아예 없는 행에만 붙는다."""
        from services.relevance_service import RelevanceService
        obs = self._obs("IU/L", class_value=cls)
        r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", value=100.0, unit="IU/L",
                           class_value=cls)
        assert _interp(obs) == [{"positive": "POS", "negative": "NEG", "equivocal": "IND"}[
            RelevanceService.result_status(r, TestType.UNICAP)]] == [want]
        assert not any("0.35 kU/L" in n["text"] for n in obs.get("note", []))


# ---------------------------------------------------------------------------
# FHIR-10 — 환자 전체의 아나필락시스 병력이 모든 항원의 criticality 를 high 로 올렸다
# ---------------------------------------------------------------------------
class TestCriticalityIsPerAllergen:
    PEANUT = [{"index": 1, "raw_text": "Peanut", "allergen_name": "Peanut", "value": 5.0, "class": 3,
               "interpretation": "Positive"}]

    def test_tolerated_food_is_not_high_because_of_other_history(self, client):
        """아나필락시스 병력 + Peanut 양성 + '먹어도 증상 없음' → 감작만인데 예전에는 criticality=high."""
        out = _fhir(client, "MAST", self.PEANUT, answers={"food_symptoms__agn0": ["none"]},
                    screening={"allergic_diseases": ["anaphylaxis"], "organ_systems": ["systemic"]})
        ai = _allergy(out, "Peanut")
        assert ai["verificationStatus"]["coding"][0]["code"] == "unconfirmed"
        assert ai["criticality"] == "low"
        # 병력 자체는 문진 번들에 그대로 남는다
        conds = [r["code"]["coding"][0]["code"] for r in _resources(out["screening_bundle"])
                 if r["resourceType"] == "Condition" and r["code"].get("coding")]
        assert "39579001" in conds

    def test_relevant_pollen_is_not_high_because_of_food_anaphylaxis(self, client):
        rows = [{"index": 1, "raw_text": "Birch", "allergen_name": "Birch", "value": 5.0, "class": 3,
                 "interpretation": "Positive"}]
        out = _fhir(client, "MAST", rows, answers={Q_PATTERN: "seasonal", QP_POLLEN + "spring_tree": "yes"},
                    screening={"allergic_diseases": ["anaphylaxis"]})
        ai = _allergy(out, "Birch")
        assert ai["verificationStatus"]["coding"][0]["code"] == "confirmed" and ai["criticality"] == "low"

    def test_own_severe_reaction_still_raises_criticality(self, client):
        out = _fhir(client, "MAST", self.PEANUT, answers={"food_symptoms__agn0": ["anaphylaxis"]},
                    screening={"allergic_diseases": ["anaphylaxis"]})
        assert _allergy(out, "Peanut")["criticality"] == "high"


# ---------------------------------------------------------------------------
# 검증 2차 — 꽃가루-음식 교차반응 메모의 '익히면 완화'는 입·목 국소만 보고된 음식에만
# ---------------------------------------------------------------------------
class TestCookingReassuranceNeedsOralOnlyEvidence:
    COOKING = re.compile(r"익히면\s*(대개\s*)?(완화|증상이\s*줄)|가열\s*시\s*증상이\s*줄")
    BASE = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"]}

    @staticmethod
    def _rows(*names):
        return [{"index": i, "raw_text": n, "allergen_name": n, "value": 5.0, "class": 3, "unit": "kU/L"}
                for i, n in enumerate(names, 1)]

    def _ai_notes(self, client, names, answers):
        out = _fhir(client, "MAST", self._rows(*names), answers=answers)
        ai = _resources(out["allergy_intolerance_bundle"])
        return ai, " ".join(n["text"] for r in ai for n in r.get("note", []))

    def test_oral_only_food_keeps_the_cooking_note(self, client):
        ai, notes = self._ai_notes(client, ["Birch"], {**self.BASE, "crossreact_sev__agn0": "oral"})
        assert self.COOKING.search(notes)
        apple = [r for r in ai if r["code"]["text"] == "사과"]
        assert apple and apple[0]["criticality"] == "low" and apple[0]["reaction"][0]["severity"] == "mild"

    def test_anaphylaxis_food_gets_no_cooking_reassurance(self, client):
        _ai, notes = self._ai_notes(client, ["Birch"], {**self.BASE, "crossreact_sev__agn0": "anaphylaxis"})
        assert not self.COOKING.search(notes), notes
        assert "익혀도 안전하다고 보지 않습니다" in notes

    def test_unanswered_scope_is_not_written_as_oral(self, client):
        """범위에 답하지 않았다 — 'oral' 은 호환용 기본값이다. 안심 문장도, 경증·low 도 적지 않는다."""
        ai, notes = self._ai_notes(client, ["Birch"], dict(self.BASE))
        assert not self.COOKING.search(notes), notes
        apple = [r for r in ai if r["code"]["text"] == "사과"][0]
        assert apple["criticality"] == "unable-to-assess" and "severity" not in apple["reaction"][0]
        assert "입·입술·목" not in apple["reaction"][0]["manifestation"][0]["text"]

    def test_same_food_severe_under_another_pollen_wins(self, client):
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "crossreact__agn1": ["Apple"], "crossreact_sev__agn1": "anaphylaxis"}
        _ai, notes = self._ai_notes(client, ["Birch", "Oak"], ans)
        assert not self.COOKING.search(notes), notes

    def test_direct_severe_reaction_to_the_same_food_wins(self, client):
        """교차반응 문항은 입·목만이지만, 같은 사과를 직접 검사·문진해 아나필락시스를 답했다."""
        ans = {**self.BASE, "crossreact_sev__agn0": "oral", "food_symptoms__agn1": ["anaphylaxis"]}
        _ai, notes = self._ai_notes(client, ["Birch", "Apple"], ans)
        assert not self.COOKING.search(notes), notes

    def test_builder_without_evidence_does_not_reassure(self):
        """근거(cooking_ok_foods)를 받지 못한 직접 호출은 안심 문장을 쓰지 않는다."""
        from models.schemas import AllergenAssessment
        a = AllergenAssessment(allergen_name="Birch", korean_name="자작나무 꽃가루", category="tree_pollen",
                               test_value=5.0, oas_foods=["사과"])
        res = FHIRService().build_allergy_intolerance_from_assessment(a, "p1", "t", "2026-06-15")
        notes = " ".join(n["text"] for n in res.get("note", []))
        assert "사과" in notes and not self.COOKING.search(notes)


# ---------------------------------------------------------------------------
# 검증 2차 — Streamlit 경로: 같은 내보내기의 두 번들이 같은 환자를 가리킨다
# ---------------------------------------------------------------------------
class TestLegacyBundlesShareOnePatient:
    def test_allergy_bundle_takes_the_observation_patient_id(self):
        from models.schemas import SymptomFeedback
        fs = FHIRService()
        ocr = OCRResult(test_type=TestType.MAST,
                        results=[AllergenResult(index=1, raw_text="Birch", allergen_name="Birch", value=5.0, class_value=3)],
                        patient=PatientInfo(name="Alex Kim", patient_id_external="A100"))
        pid = fs._patient_id()
        obs = fs.create_observation_bundle(ocr, patient_id=pid)
        fb = SymptomFeedback(patient_id="Alex Kim", patient_name="Alex Kim", test_date="2026-06-15",
                             exposure_feedback={"symptomatic": ["Birch"]})
        ai = fs.create_allergy_intolerance_bundle(fb, ocr, patient_id=pid)
        subjects = [o["subject"] for o in _resources(obs)] + [r["patient"] for r in _resources(ai)]
        assert {s["reference"] for s in subjects} == {f"Patient/{pid}"}
        assert all(s["display"] == "Alex Kim" and s["identifier"]["value"] == "A100" for s in subjects)

    def test_without_patient_id_the_name_is_still_not_an_id(self):
        from models.schemas import SymptomFeedback
        fb = SymptomFeedback(patient_id="Alex Kim", patient_name="Alex Kim", test_date="2026-06-15",
                             exposure_feedback={"symptomatic": ["Birch"]})
        ai = _resources(FHIRService().create_allergy_intolerance_bundle(fb))
        ref = ai[0]["patient"]["reference"].split("/", 1)[1]
        assert FHIR_ID.match(ref) and ref != "Alex Kim" and ai[0]["patient"]["display"] == "Alex Kim"


# ---------------------------------------------------------------------------
# 검증 3차 R3-3 — 안심 문장은 항목이 들고 온 근거(합친 reports·cooking_reassurance)를 따른다(answers 없이도)
# ---------------------------------------------------------------------------
class TestCookingGateUsesTheItemEvidence:
    COOKING = TestCookingReassuranceNeedsOralOnlyEvidence.COOKING

    @staticmethod
    def _classified(names, answers):
        from services.questionnaire_service import get_questionnaire_engine
        from services.relevance_service import get_relevance_service
        rows = [AllergenResult(index=i, raw_text=n, allergen_name=n, value=5.0, class_value=3, unit="kU/L")
                for i, n in enumerate(names, 1)]
        ocr = OCRResult(test_type=TestType.MAST, results=rows, patient=PatientInfo(name="t", test_date="2026-06-15"))
        res = get_relevance_service().build_assessments(ocr, None)
        eng = get_questionnaire_engine()
        eng.build(res, None)
        eng.classify(res, answers, None)
        return ocr, res, eng

    @staticmethod
    def _apple(bundle):
        ai = [e["resource"] for e in bundle["allergy_intolerance_bundle"]["entry"]]
        notes = " ".join(n["text"] for r in ai for n in r.get("note", []))
        return [r for r in ai if r["code"]["text"] == "사과"], notes

    def test_one_unanswered_report_blocks_reassurance_without_answers(self):
        """자작나무(입·목)·참나무(범위 미응답)가 사과를 골랐다 → reports=['oral', None], cooking_reassurance=False.
        scripts/pipeline_from_image.py 처럼 answers 없이 부르면 예전에는 안심 문장이 붙었다."""
        ans = {"pollen_season__spring_tree": "yes", "crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "oral",
               "crossreact__agn1": ["Apple"]}
        ocr, res, eng = self._classified(["Birch", "Oak"], ans)
        items = eng.crossreactive_food_items(res.assessments, ans)
        assert [(i["ko"], sorted(i["reports"], key=str), i["cooking_reassurance"]) for i in items] == \
            [("사과", [None, "oral"], False)]
        for answers in (None, ans):
            apple, notes = self._apple(FHIRService().build_bundles_from_relevance(ocr, res, None, items, answers))
            assert not self.COOKING.search(notes), notes
            assert apple[0]["criticality"] == "unable-to-assess", "범위를 모르는 보고가 있으면 low 로 단정하지 않는다"

    def test_explicit_false_is_honoured(self):
        ocr, res, _eng = self._classified(["Birch"], {"pollen_season__spring_tree": "yes"})
        item = {"en": "Apple", "ko": "사과", "pollens": ["자작나무 꽃가루"], "source": "pollen",
                "severity": "oral", "severity_known": True, "reports": ["oral"], "cooking_reassurance": False}
        _apple, notes = self._apple(FHIRService().build_bundles_from_relevance(ocr, res, None, [item]))
        assert not self.COOKING.search(notes)

    def test_positive_oral_only_evidence_keeps_it(self):
        ocr, res, _eng = self._classified(["Birch"], {"pollen_season__spring_tree": "yes"})
        item = {"en": "Apple", "ko": "사과", "pollens": ["자작나무 꽃가루"], "source": "pollen",
                "severity": "oral", "severity_known": True, "reports": ["oral"], "cooking_reassurance": True}
        apple, notes = self._apple(FHIRService().build_bundles_from_relevance(ocr, res, None, [item]))
        assert self.COOKING.search(notes) and apple[0]["criticality"] == "low"

    @pytest.mark.parametrize("meta,crit", [
        ({}, "unable-to-assess"),                                   # 범위 정보가 아예 없다
        ({"severity": "oral"}, "unable-to-assess"),                 # severity_known 이 없다 — 'oral' 은 기본값일 수 있다
        ({"severity": "oral", "severity_known": False}, "unable-to-assess"),
        ({"severity": "anaphylaxis"}, "high"),                      # 더 심한 값은 적혀 있으면 그대로
    ])
    def test_missing_severity_metadata_is_unknown(self, meta, crit):
        ocr, res, _eng = self._classified(["Birch"], {"pollen_season__spring_tree": "yes"})
        item = {"en": "Apple", "ko": "사과", "pollens": ["자작나무 꽃가루"], "source": "pollen", **meta}
        apple, notes = self._apple(FHIRService().build_bundles_from_relevance(ocr, res, None, [item]))
        assert not self.COOKING.search(notes), notes
        assert apple[0]["criticality"] == crit
        if crit != "high":
            assert "severity" not in apple[0]["reaction"][0]
            assert "입·입술·목" not in apple[0]["reaction"][0]["manifestation"][0]["text"]

    def test_direct_severe_report_in_reports_raises_criticality(self):
        """합친 reports 에 같은 음식의 직접 아나필락시스가 있으면, 교차반응 항목의 반응이 입·목이어도 위험도는 high."""
        ocr, res, _eng = self._classified(["Birch"], {"pollen_season__spring_tree": "yes"})
        item = {"en": "Apple", "ko": "사과", "pollens": ["자작나무 꽃가루"], "source": "pollen",
                "severity": "oral", "severity_known": True, "reports": ["oral", "anaphylaxis"],
                "cooking_reassurance": False}
        apple, notes = self._apple(FHIRService().build_bundles_from_relevance(ocr, res, None, [item]))
        assert apple[0]["criticality"] == "high" and apple[0]["reaction"][0]["severity"] == "mild"
        assert not self.COOKING.search(notes)


# ---------------------------------------------------------------------------
# 검증 3차 N-1 — 영문·한글 이름이 서로 다른 항원이면 어느 쪽 코드도 쓰지 않는다
# ---------------------------------------------------------------------------
class TestConflictingBilingualNames:
    @pytest.mark.parametrize("name,korean", [("Peanut (f13)", "호두"), ("Peanut", "호두"), ("Walnut", "땅콩"),
                                             ("Birch", "고양이 비듬")])
    def test_conflict_gets_no_coding(self, name, korean):
        m = get_allergen_mapper()
        assert m.get_coding(name, "") and m.get_coding("", korean), "두 이름은 각각 풀린다"
        assert m.get_coding(name, korean) is None

    def test_fhir_observation_is_text_only(self):
        """MAST 'Peanut (f13)' / '호두' class 3 → 예전에는 땅콩 이름에 호두 코드 256352005."""
        r = AllergenResult(index=1, raw_text="Peanut (f13)", allergen_name="Peanut (f13)", korean_name="호두",
                           value=5.0, class_value=3)
        obs = FHIRService().create_observation(r, patient_id="p1", test_type=TestType.MAST)
        codes = [c.get("code") for comp in obs.get("component", []) for c in comp["code"].get("coding", [])]
        assert "256352005" not in codes and "762952008" not in codes
        assert "Peanut (f13)" in obs["code"]["text"]

    @pytest.mark.parametrize("name,korean,code", [
        ("Peanut (f13)", "땅콩", "762952008"), ("Walnut", "호두", "256352005"),
        ("Birch pollen", "자작나무 꽃가루", "256262001"), ("Cattle epithelium", "소 상피", "260153004"),
        ("Peanut", "", "762952008"), ("", "호두", "256352005"),
    ])
    def test_agreeing_or_single_names_keep_their_code(self, name, korean, code):
        assert get_allergen_mapper().get_coding(name, korean)["code"] == code

    def test_registry_pairs_never_conflict_with_themselves(self):
        m = get_allergen_mapper()
        lost = [(al, e.korean_name) for e in m.database.entries if e.korean_name
                for al in [e.canonical_name, *e.aliases] if m._coding(al, e.korean_name) and not m.get_coding(al, e.korean_name)]
        assert lost == []


# ---------------------------------------------------------------------------
# FHIR 판정은 result_status 와 같다(class·구간 표기가 어긋난 행 포함)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cls,vt", [(3, "<0.35"), ("P", "<0.35"), (0, ">100"), ("N", ">100"), (2, "1.2"), (None, "<0.35")])
def test_fhir_interpretation_is_result_status(cls, vt):
    from services.relevance_service import RelevanceService
    r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", class_value=cls, value_text=vt,
                       value=float(vt) if vt[0].isdigit() else None)
    obs = FHIRService().create_observation(r, patient_id="p1", test_type=TestType.MAST)
    want = {"positive": ["POS"], "negative": ["NEG"], "equivocal": ["IND"]}.get(
        RelevanceService.result_status(r, TestType.MAST), [])
    assert _interp(obs) == want


# ---------------------------------------------------------------------------
# 검증 3차 R3-7 — 대조 Observation 과 알러젠 메모가 같은 대조 분류(control_validity)를 쓴다
# ---------------------------------------------------------------------------
class TestControlValidityIsShared:
    @staticmethod
    def _rows(saline):
        return [{"index": 1, "raw_text": "Peanut", "allergen_name": "Peanut", "mean_mm": 5.0, "unit": "mm"},
                {"index": 2, "raw_text": "Histamine", "allergen_name": "Histamine", "mean_mm": 6.0, "unit": "mm"},
                {"index": 3, "raw_text": "Saline", "allergen_name": "Saline", "unit": "mm", **saline}]

    @staticmethod
    def _saline(out):
        return [o for o in _resources(out["observation_bundle"]) if "negative control" in o["code"]["text"]][0]

    def test_unreadable_saline_is_never_called_reactive(self, client):
        """생리식염수 크기 칸 '1/1'(읽지 못함) → 예전에는 대조 Observation 은 '읽지 못함', 땅콩 메모는 '음성 대조에도 반응'."""
        out = _fhir(client, "SPT", self._rows({"size_text": "1/1"}))
        saline, peanut = self._saline(out), _allergen_obs(out, "Peanut")
        assert "읽지 못함" in saline["interpretation"][0]["text"] and "dataAbsentReason" in saline
        text = " ".join(n["text"] for n in peanut.get("note", [])) + " " + \
            " ".join(i.get("text", "") for i in peanut.get("interpretation", []))
        assert "음성 대조에도 반응" not in text and "피부묘기증" not in text
        assert "대조 이상" not in text
        if peanut.get("interpretation") and peanut["interpretation"][0].get("text"):
            assert "읽지 못해" in peanut["interpretation"][0]["text"]

    @pytest.mark.parametrize("saline", [{"size_text": ""}, {"size_text": "-"}, {"size_text": "0"}, {}])
    def test_blank_saline_is_a_measured_no_reaction(self, client, saline):
        """빈칸·'-'·'0' 은 재어 본 '반응 없음'(기대한 결과)이다 — '읽지 못함'도 '검사 안 함'도 아니다."""
        out = _fhir(client, "SPT", self._rows(saline))
        s = self._saline(out)
        assert s["interpretation"][0]["text"] == FHIRService._CONTROL_VALIDITY[("negative", True)]
        assert s.get("valueQuantity", {}).get("value") == 0.0 and "dataAbsentReason" not in s
        peanut = _allergen_obs(out, "Peanut")
        assert not any("대조" in (i.get("text") or "") for i in peanut.get("interpretation", []))

    def test_reactive_saline_still_qualifies_positives(self, client):
        out = _fhir(client, "SPT", self._rows({"mean_mm": 4.0}))
        assert self._saline(out)["interpretation"][0]["text"] == FHIRService._CONTROL_VALIDITY[("negative", False)]
        peanut = _allergen_obs(out, "Peanut")
        assert "대조 이상" in peanut["interpretation"][0]["text"]

    def test_every_control_text_comes_from_control_validity(self):
        from models.schemas import TestControl
        from services.relevance_service import RelevanceService
        controls = [TestControl(kind="positive", name="Histamine", value=1.0, status="negative"),
                    TestControl(kind="negative", name="Saline", size_text="?", status="unknown"),
                    TestControl(kind="unspecified", name="Control", value=2.0, status="equivocal")]
        b = {"entry": []}
        FHIRService()._attach_spt_controls(b, controls, None, {"reference": "Patient/p1"}, None)
        want = {"abnormal": FHIRService._CONTROL_VALIDITY[("positive", False)],
                "unreadable": FHIRService._CONTROL_UNREADABLE, "unspecified": None}
        got = [(o.get("interpretation") or [{}])[0].get("text") for o in _resources(b)]
        assert got == [want[RelevanceService.control_validity(c)] for c in controls]

    # 검증 4차 R4-1 — 판정(validity)만 보고 0 mm 를 넣어, 크기 대신 등급('3+')이 인쇄된 대조가 '0 mm'로 나갔다
    @staticmethod
    def _no_number(obs, printed):
        assert "valueQuantity" not in obs, obs.get("valueQuantity")
        assert not any("valueQuantity" in c for c in obs.get("component", []))
        assert obs["dataAbsentReason"]["text"] == f"보고서 표기: {printed}"

    def test_printed_grade_histamine_is_not_zero_mm(self, client):
        rows = self._rows({})
        rows[1] = {"index": 2, "raw_text": "Histamine", "allergen_name": "Histamine", "size_text": "3+",
                   "interpretation": "Positive", "unit": "mm"}
        out = _fhir(client, "SPT", rows)
        hist = [o for o in _resources(out["observation_bundle"]) if "positive control" in o["code"]["text"]][0]
        self._no_number(hist, "3+")
        # 해석 문구는 control_check 와 같은 분류(양성 표기 → 기대한 반응)를 따른다 — 0 mm 라고 하지 않을 뿐이다
        assert hist["interpretation"][0]["text"] == FHIRService._CONTROL_VALIDITY[("positive", True)]
        assert self._saline(out)["valueQuantity"]["value"] == 0.0     # 빈칸 생리식염수는 여전히 잰 '반응 없음'

    @pytest.mark.parametrize("interpretation", ["Positive", None])
    def test_printed_grade_saline_is_not_zero_mm(self, client, interpretation):
        out = _fhir(client, "SPT", self._rows({"size_text": "1+", "interpretation": interpretation}))
        s = self._saline(out)
        self._no_number(s, "1+")
        assert s["interpretation"][0]["text"] != FHIRService._CONTROL_VALIDITY[("negative", True)]

    def test_zero_mm_only_for_the_relevance_no_reaction_marks(self):
        """0 mm 를 쓰는 표기는 relevance 의 spt_wheal_mm 이 '반응 없음'으로 보는 것과 같다 — 목록을 따로 두지 않는다."""
        from models.schemas import TestControl
        from services.relevance_service import _SPT_NO_REACTION
        marks = sorted(_SPT_NO_REACTION) + [None]
        controls = [TestControl(kind="negative", name="Saline", size_text=m, status="negative") for m in marks]
        controls += [TestControl(kind="positive", name="Histamine", size_text="3+", status="positive"),
                     TestControl(kind="negative", name="Saline", size_text="1+", status="positive")]
        b = {"entry": []}
        FHIRService()._attach_spt_controls(b, controls, None, {"reference": "Patient/p1"}, None)
        obs = _resources(b)
        assert [o.get("valueQuantity", {}).get("value") for o in obs[:len(marks)]] == [0.0] * len(marks)
        self._no_number(obs[-2], "3+")
        self._no_number(obs[-1], "1+")

    # 검증 5차 — 등급이 크기 칸이 아니라 class 칸에 찍힌 대조(크기 빈칸)도 0 mm 로 나갔다
    def test_class_grade_histamine_is_not_zero_mm(self, client):
        rows = self._rows({})
        rows[1] = {"index": 2, "raw_text": "Histamine", "allergen_name": "Histamine", "class": "3+",
                   "interpretation": "Positive", "unit": "mm"}
        out = _fhir(client, "SPT", rows)
        hist = [o for o in _resources(out["observation_bundle"]) if "positive control" in o["code"]["text"]][0]
        self._no_number(hist, "class 3+")      # 6차: class 칸 등급은 'class' 를 붙여 적는다(크기 칸 '3+' 와 구분)
        assert self._saline(out)["valueQuantity"]["value"] == 0.0

    @pytest.mark.parametrize("interpretation", ["Positive", None])
    def test_class_grade_saline_is_not_zero_mm(self, client, interpretation):
        out = _fhir(client, "SPT", self._rows({"class": "1+", "interpretation": interpretation}))
        self._no_number(self._saline(out), "class 1+")

    @pytest.mark.parametrize("saline", [{"class": "0"}, {"class": "-", "size_text": "-"}, {"class": "음성"},
                                        {"class": ""}, {}])
    def test_zero_or_negative_class_saline_is_still_zero_mm(self, client, saline):
        """0·음성 등급이나 빈 class 는 '반응 없음'으로 적힌 것이다 — 재어 본 0 mm 그대로 둔다."""
        s = self._saline(_fhir(client, "SPT", self._rows(saline)))
        assert s.get("valueQuantity", {}).get("value") == 0.0 and "dataAbsentReason" not in s


# ---------------------------------------------------------------------------
# 검증 6차 R6-1 — FHIR 가 SPT 크기 칸을 따로 읽어, class '3+'·크기 '0' 행이 0 mm·NEG(감별·화면은 '판정 안 함')
# ---------------------------------------------------------------------------
class TestSptRowsUseTheSharedWhealReading:
    @staticmethod
    def _obs(**row):
        ar = AllergenResult(index=1, raw_text="", allergen_name="Peanut", **row)
        return ar, FHIRService().create_observation(ar, "p1", test_type=TestType.SPT, histamine_mean_mm=6.0)

    @staticmethod
    def _measured(obs):
        return [c for c in obs.get("component", []) if "valueQuantity" in c]

    def test_class_grade_over_zero_size_is_not_zero_mm_negative(self, client):
        rows = [{"index": 1, "raw_text": "Peanut", "allergen_name": "Peanut", "class": "3+", "size_text": "0",
                 "unit": "mm"}]
        obs = _allergen_obs(_fhir(client, "SPT", rows), "Peanut")
        assert "valueQuantity" not in obs and not self._measured(obs)
        assert obs["dataAbsentReason"]["coding"][0]["code"] == "unknown"
        assert obs["dataAbsentReason"]["text"] == "보고서 표기: 0, class 3+"
        assert _interp(obs) == []          # result_status 'unknown' — 화면·감별과 같이 판정하지 않는다

    def test_class_grade_with_printed_positive_is_pos_without_a_number(self):
        for row in ({"class": "3+", "interpretation": "Positive"},
                    {"class": "3+", "size_text": "0", "interpretation": "Positive"}):
            _, obs = self._obs(**row)
            assert _interp(obs) == ["POS"], row
            assert "valueQuantity" not in obs and not self._measured(obs), row
            assert obs["dataAbsentReason"]["text"].endswith("class 3+"), row

    def test_zero_class_zero_size_is_still_zero_mm_negative(self):
        _, obs = self._obs(**{"class": "0", "size_text": "0"})
        assert obs["valueQuantity"]["value"] == 0.0 and _interp(obs) == ["NEG"]
        assert "dataAbsentReason" not in obs

    def test_size_only_row_is_unchanged(self):
        _, obs = self._obs(size_text="5x5")
        assert obs["valueQuantity"]["value"] == 5.0 and _interp(obs) == ["POS"]
        assert [c["valueQuantity"]["value"] for c in self._measured(obs)][:3] == [5.0, 5.0, 5.0]

    @pytest.mark.parametrize("row", [
        {"class": "3+", "size_text": "0"}, {"class": "3+"}, {"class": "1+", "size_text": "-"},
        {"class": "3+", "interpretation": "Positive"}, {"class": "0", "size_text": "0"}, {"size_text": "5x5"},
        {"size_text": "5x4"}, {"size_text": "5/3"}, {"size_text": "0"}, {}, {"mean_mm": 4.0, "class": "3+"},
        {"value": 6.0}, {"size_text": "3+"}, {"size_text": "undetectable"}])
    def test_value_and_verdict_follow_spt_wheal_mm_and_result_status(self, row):
        """valueQuantity 는 spt_wheal_mm, 해석은 원래 행의 result_status 그대로 — FHIR 가 따로 읽지 않는다."""
        from services.relevance_service import RelevanceService
        ar, obs = self._obs(**row)
        mm, unreadable = RelevanceService.spt_wheal_mm(ar)
        assert obs.get("valueQuantity", {}).get("value") == (round(mm, 2) if mm is not None else None)
        status = RelevanceService.result_status(ar, TestType.SPT)
        if unreadable and status != "positive":
            assert _interp(obs) == [] and obs["dataAbsentReason"]["coding"][0]["code"] == "unknown"
        else:
            want = [FHIRService._INTERP[status][0]] if status in FHIRService._INTERP else []
            assert _interp(obs) == want

    def test_class_grade_over_zero_size_histamine_control_is_not_zero_mm(self, client):
        rows = [{"index": 1, "raw_text": "Peanut", "allergen_name": "Peanut", "mean_mm": 5.0, "unit": "mm"},
                {"index": 2, "raw_text": "Histamine", "allergen_name": "Histamine", "class": "3+", "size_text": "0",
                 "interpretation": "Positive", "unit": "mm"}]
        out = _fhir(client, "SPT", rows)
        hist = [o for o in _resources(out["observation_bundle"]) if "positive control" in o["code"]["text"]][0]
        assert "valueQuantity" not in hist
        assert hist["dataAbsentReason"]["text"] == "보고서 표기: 0, class 3+"
        peanut = _allergen_obs(out, "Peanut")
        assert not any("A/H" in (c["code"].get("text") or "") for c in peanut.get("component", []))


# ---------------------------------------------------------------------------
# 검증 3차 — 정리된 answers 의 예약 키(_unresolved_risk)와 버린 답의 심한 반응
# ---------------------------------------------------------------------------
class TestUnresolvedRiskInFhir:
    ORPHAN = {"food_symptoms__agn0": ["oral"], "food_systemic_foods": ["agn0"],
              "food_systemic_sev__agn0": "anaphylaxis"}
    COOKING = TestCookingReassuranceNeedsOralOnlyEvidence.COOKING

    @staticmethod
    def _rows(*names):
        return [{"index": i, "raw_text": n, "allergen_name": n, "value": 20.0, "class": 4, "unit": "kU/L"}
                for i, n in enumerate(names, 1)]

    def test_reserved_keys_are_not_questionnaire_answers(self, client):
        out = _fhir(client, "MAST", self._rows("Apple"), answers=dict(self.ORPHAN))
        qr = [r for r in _resources(out["screening_bundle"]) if r["resourceType"] == "QuestionnaireResponse"][0]
        ids = [i["linkId"] for i in qr["item"]]
        assert not any(i.startswith("allergen-q/_") for i in ids), ids
        assert "allergen-q/food_symptoms__agn0" in ids

    def test_dropped_anaphylaxis_keeps_the_food_off_low_and_says_so(self, client):
        out = _fhir(client, "MAST", self._rows("Apple"), answers=dict(self.ORPHAN))
        apple = _allergy(out, "Apple")
        assert apple["criticality"] == "unable-to-assess", "버린 답의 아나필락시스 — '위험 낮음'으로 적지 않는다"
        notes = " ".join(n["text"] for n in apple.get("note", []))
        assert "이전 답변에 사과" in notes and notes.count("이전 답변에 사과") == 1
        assert not self.COOKING.search(notes)

    def test_crossreact_risk_behind_a_closed_gate(self, client):
        """닫힌 꽃가루 문항의 교차반응 아나필락시스(버린 답) + 사과 직접 입·목 경증 → 사과는 low 가 아니다."""
        ans = {"crossreact__agn0": ["Apple"], "crossreact_sev__agn0": "anaphylaxis",
               "food_symptoms__agn1": ["oral"], "severity__agn1": "mild"}
        out = _fhir(client, "MAST", self._rows("Birch", "Apple"), answers=ans)
        apple = _allergy(out, "Apple")
        assert apple["criticality"] == "unable-to-assess"
        notes = " ".join(n["text"] for r in _resources(out["allergy_intolerance_bundle"]) for n in r.get("note", []))
        assert not self.COOKING.search(notes) and "이전 답변에 사과" in notes

    def test_builder_cross_food_item_with_a_dropped_risk(self):
        """answers 없이 부르는 경로 — 판정 근거에 남은 기록으로 교차반응 음식 항목도 low·안심 문장을 받지 않는다."""
        from services.questionnaire_service import get_questionnaire_engine
        from services.relevance_service import get_relevance_service
        rows = [AllergenResult(index=1, raw_text="Birch", allergen_name="Birch", value=5.0, class_value=3)]
        ocr = OCRResult(test_type=TestType.MAST, results=rows, patient=PatientInfo(name="t"))
        res = get_relevance_service().build_assessments(ocr, None)
        get_questionnaire_engine().classify(res, {"pollen_season__spring_tree": "no", "crossreact__agn0": ["Apple"],
                                                  "crossreact_sev__agn0": "anaphylaxis"})
        item = {"en": "Apple", "ko": "사과", "pollens": ["자작나무 꽃가루"], "source": "pollen",
                "severity": "oral", "severity_known": True, "reports": ["oral"], "cooking_reassurance": True}
        b = FHIRService().build_bundles_from_relevance(ocr, res, None, [item])
        apple = [e["resource"] for e in b["allergy_intolerance_bundle"]["entry"] if e["resource"]["code"]["text"] == "사과"][0]
        assert apple["criticality"] == "unable-to-assess"
        assert "이전 답변에 사과" in apple["note"][0]["text"] and not self.COOKING.search(apple["note"][0]["text"])


@pytest.mark.parametrize("cls,vt", [(3, "<0.35"), ("P", "<0.35"), (0, ">100"), ("N", ">100")])
def test_class_against_bound_exports_no_verdict_and_says_why(cls, vt):
    """검증 3차: class 3 + '<0.35' 는 예전에 POS 로 나갔다. 판정하지 않고, 까닭을 메모로 남긴다."""
    r = AllergenResult(index=1, raw_text="Peanut", allergen_name="Peanut", class_value=cls, value_text=vt)
    obs = FHIRService().create_observation(r, patient_id="p1", test_type=TestType.MAST)
    assert "interpretation" not in obs
    assert any("서로 맞지 않아" in n["text"] for n in obs.get("note", []))
    assert obs["valueQuantity"]["comparator"] == vt[0]
