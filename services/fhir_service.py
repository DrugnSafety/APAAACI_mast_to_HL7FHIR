"""
FHIR Service
HL7 FHIR Observation 및 AllergyIntolerance 리소스 생성 서비스
"""

import json
import logging
import re
from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple
from uuid import uuid4

from models.schemas import (
    OCRResult, AllergenResult, TestType, InterpretationType,
    SymptomFeedback, ExposureStatus, FHIRBundle, normalize_class_token,
    parse_bound, parse_wheal_mean
)
from utils.allergen_mapper import get_allergen_mapper
from utils.text_utils import josa

# 로거 설정
logger = logging.getLogger(__name__)


class FHIRService:
    """FHIR 리소스 생성 및 관리 서비스"""
    
    def __init__(self):
        self.allergen_mapper = get_allergen_mapper()

    # ---- SNOMED CT(International 20250201, tx.fhir.org $lookup 으로 존재·활성 검증) ----
    SCT = "http://snomed.info/sct"
    OBS_CODE = {
        TestType.SPT: ("37968009", "Prick test"),
        TestType.MAST: ("399788006", "Allergen specific IgE antibody measurement, MAST type"),
        TestType.UNICAP: ("397691009", "Allergen specific IgE antibody measurement, quantitative"),
    }
    # Observation.method: Technique(272394005) 하위 qualifier value.
    #  MAST(면역블롯 기반 다중항원 동시검사) → Immunoblot assay 703446000
    #  UniCAP/ImmunoCAP(FEIA, 형광효소면역측정) → Enzyme immunoassay technique 703447009 (1순위: FEIA 는 EIA 의 한 형태)
    #                                            + Immunofluorescence technique 703444002 (2순위: 형광 판독 관점)
    OBS_METHOD = {
        TestType.MAST: {"coding": [{"system": SCT, "code": "703446000", "display": "Immunoblot assay (qualifier value)"}],
                        "text": "Immunoblot (MAST)"},
        TestType.UNICAP: {"coding": [{"system": SCT, "code": "703447009", "display": "Enzyme immunoassay technique (qualifier value)"},
                                     {"system": SCT, "code": "703444002", "display": "Immunofluorescence technique (qualifier value)"}],
                          "text": "FEIA — fluorescent enzyme immunoassay (ImmunoCAP/UniCAP)"},
    }
    SIGE_LOD_KUL = 0.35          # 특이 IgE 검출한계(class 0/1 경계)
    _UNDETECTABLE = ("undetectable", "not detected", "nd", "검출안됨", "미검출", "검출되지않음", "negative", "-", "<lod")
    UCUM = "http://unitsofmeasure.org"
    # 결과지 단위(대소문자·공백 무시) → (UCUM 코드, kU/L 로 바꾸는 배율). 단위 문자열 전체로만 찾는다.
    # 예전에는 앞 글자만 보고 'IU/L' 에 '[IU]/mL' 을 붙여, 받는 쪽이 1,000배 큰 농도로 읽었다(2026-12-12 검토).
    # kUA/L(ImmunoCAP 항원특이 단위)은 수치가 kU/L 과 같아 기존대로 kU/L 로 코딩한다.
    # 표에 없는 단위는 결과지 표기만 남기고 UCUM 코드를 붙이지 않는다.
    _SIGE_UNITS = {
        "ku/l": ("kU/L", 1.0), "kua/l": ("kU/L", 1.0), "kiu/l": ("k[IU]/L", 1.0),
        "iu/ml": ("[IU]/mL", 1.0), "iu/l": ("[IU]/L", 0.001),
    }
    # FHIR R4 id 문법(datatypes.html#id). 환자 이름(공백·밑줄·한글)은 여기에 맞지 않고, 식별자로 써서도 안 된다.
    _FHIR_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
    _V2_0203 = "http://terminology.hl7.org/CodeSystem/v2-0203"
    _INTERP_SYSTEM = "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"
    _INTERP = {"positive": ("POS", "Positive"), "negative": ("NEG", "Negative"),
               "equivocal": ("IND", "Indeterminate")}

    @classmethod
    def _patient_id(cls, candidate: Optional[str] = None) -> str:
        """FHIR id 문법에 맞는 환자 id. 맞지 않으면(이름 등) 새로 만든다.
        예전에는 이름을 id 로 써서, 이름이 같은 두 환자(차트 A100·B100)가 모두 Patient/Alex_Kim 이 됐다."""
        c = str(candidate or "")
        return c if cls._FHIR_ID.match(c) else f"patient-{uuid4().hex}"

    def _patient_ref(self, patient_id: str, patient: Any = None, name: Optional[str] = None) -> Dict[str, Any]:
        """환자 Reference — 이름은 display, 결과지에 인쇄된 차트 번호는 identifier(MR)로 남긴다."""
        ref: Dict[str, Any] = {"reference": f"Patient/{patient_id}"}
        name = name or getattr(patient, "name", None)
        if name:
            ref["display"] = name
        chart = (getattr(patient, "patient_id_external", None) or "").strip()
        if chart:
            ref["identifier"] = {
                "type": {"coding": [{"system": self._V2_0203, "code": "MR", "display": "Medical record number"}],
                         "text": "검사지에 인쇄된 환자/차트 번호"},
                "value": chart}
        return ref

    @classmethod
    def _sige_unit(cls, unit: str) -> Tuple[Optional[str], Optional[float]]:
        """결과지 단위 → (UCUM 코드, kU/L 배율). 모르는 단위는 (None, None)."""
        return cls._SIGE_UNITS.get(re.sub(r"\s+", "", unit or "").lower(), (None, None))

    @staticmethod
    def _spt_mean(ar: AllergenResult) -> Tuple[Optional[float], bool]:
        """SPT 팽진 평균(mm)과 '읽지 못함' — RelevanceService.spt_wheal_mm 그대로다(표시용으로 소수 둘째 자리만 맞춘다).

        FHIR 가 크기 칸을 따로 읽으면 감별·화면과 어긋난다. 예전에는 class '3+'·크기 '0' 인 행을 여기서 0 mm 로 읽어
        Observation 이 0 mm·NEG 인데 감별·화면은 '판정 안 함'이었다(검증 6차). 반환: (평균, 읽지 못함)."""
        from services.relevance_service import RelevanceService
        mm, unreadable = RelevanceService.spt_wheal_mm(ar)
        return (round(mm, 2) if mm is not None else None), unreadable

    @classmethod
    def _spt_printed(cls, ar: AllergenResult) -> str:
        """읽지 못한 SPT 행(_spt_mean 의 '읽지 못함')에 남길 결과지 원문.
        크기 칸 자체를 못 읽었으면('5/3') 그 글자, 크기 칸은 빈칸·'0' 인데 class 칸에 양성 등급이 찍혔으면 그 등급을 적는다
        — '0' 만 남기면 받는 쪽이 0 mm 로 읽는다."""
        size = (ar.size_text or "").strip()
        if size and cls._spt_mean(AllergenResult(index=0, raw_text="", allergen_name=ar.allergen_name,
                                                 size_text=size))[1]:
            return size
        grade = f"class {str(ar.class_value).strip()}" if ar.class_value is not None else ""
        return ", ".join(t for t in (size, grade) if t)

    @classmethod
    def _is_undetectable(cls, text: Optional[str]) -> bool:
        if not text:
            return False
        t = str(text).strip().lower().replace(" ", "")
        return t in cls._UNDETECTABLE or t.startswith("undetect") or t.startswith("notdetect")

    @staticmethod
    def _absent_reason(text: Optional[str]) -> Dict[str, Any]:
        t = (text or "").strip().lower()
        code, disp = ("not-performed", "Not Performed") if t in ("n/a", "na", "not performed", "미시행", "") else ("unknown", "Unknown")
        out = {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                           "code": code, "display": disp}]}
        if text:
            out["text"] = f"보고서 표기: {text}"
        return out

    @staticmethod
    def _class_int(v) -> Optional[int]:
        """class 표기를 정수로. 중국 '+++' · '3级', 영어 'Class 3' 도 받는다."""
        return normalize_class_token(v)

    @staticmethod
    def _parse_size_text(size_text: Optional[str]):
        """'3x4'·'3×4'·'3*4' → (major, minor) mm. 실패 시 (None, None).
        parse_wheal_mean 이 읽는 표기만 받는다 — '5/3'·'5-3' 처럼 읽지 못한 표기에서 장축·단축을 지어내지 않는다."""
        if parse_wheal_mean(size_text) is None:
            return None, None
        nums = re.findall(r"\d+(?:\.\d+)?", str(size_text).replace(",", "."))
        if len(nums) >= 2:
            a, b = float(nums[0]), float(nums[1])
            return max(a, b), min(a, b)
        if len(nums) == 1:
            return float(nums[0]), None
        return None, None

    def _spt_measurement_components(self, ar: AllergenResult,
                                    histamine_mean_mm: Optional[float] = None) -> List[Dict[str, Any]]:
        """SPT 측정을 CDM qualifier concept 기반 Observation.component 로 세분화(item5).
        장축(major)·단축(minor)·평균(average)·A/H비(ah_ratio). 명시값이 없으면
        size_text/평균/히스타민 대조로 파생한다."""
        mean, unreadable = self._spt_mean(ar)      # valueQuantity·판정과 같은 값(spt_wheal_mm)
        if unreadable:
            # 크기를 읽지 못한 행에 장축·단축·평균·A/H 0 mm 를 만들지 않는다 — valueQuantity 도 비어 있다
            return []
        p_major, p_minor = self._parse_size_text(ar.size_text)
        major = ar.wheal_major_mm if ar.wheal_major_mm is not None else p_major
        minor = ar.wheal_minor_mm if ar.wheal_minor_mm is not None else p_minor
        if mean is None and major is not None and minor is not None:
            mean = round((major + minor) / 2, 2)
        ah = ar.ah_ratio
        if ah is None and mean is not None and histamine_mean_mm:
            try:
                if histamine_mean_mm > 0:
                    ah = round(mean / histamine_mean_mm, 2)
            except (TypeError, ZeroDivisionError):
                ah = None

        def _mm(qkey, value):
            coding = self.allergen_mapper.get_qualifier_coding(qkey)
            if value is None or coding is None:
                return None
            return {
                "code": {"coding": [coding], "text": coding.get("display", qkey)},
                "valueQuantity": {"value": value, "unit": "mm",
                                  "system": "http://unitsofmeasure.org", "code": "mm"},
            }

        comps: List[Dict[str, Any]] = []
        for qkey, val in (("major_axis", major), ("minor_axis", minor), ("average", mean)):
            c = _mm(qkey, val)
            if c:
                comps.append(c)
        # A/H 비는 무차원(비율)
        ah_coding = self.allergen_mapper.get_qualifier_coding("ah_ratio")
        if ah is not None and ah_coding is not None:
            comps.append({
                "code": {"coding": [ah_coding], "text": ah_coding.get("display", "A/H Ratio")},
                "valueQuantity": {"value": ah, "unit": "ratio",
                                  "system": "http://unitsofmeasure.org", "code": "1"},
            })
        return comps

    def create_observation(
        self,
        allergen_result: AllergenResult,
        patient_id: str,
        test_date: Optional[str] = None,
        test_type: TestType = TestType.SPT,
        histamine_mean_mm: Optional[float] = None,
        subject: Optional[Dict[str, Any]] = None,
        negative_control_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        알레르겐 검사 결과를 FHIR Observation으로 변환

        Args:
            allergen_result: 알레르겐 검사 결과
            patient_id: 환자 ID
            test_date: 검사 날짜
            test_type: 검사 종류
            subject: 환자 Reference(_patient_ref). 없으면 patient_id 로 만든다.
            negative_control_mm: SPT 음성 대조(생리식염수) 팽진 평균 — 감별과 같은 대조 보정 기준으로 판정한다.

        Returns:
            FHIR Observation 딕셔너리
        """
        try:
            # Observation 딕셔너리 생성
            observation = {
                "resourceType": "Observation",
                "id": f"obs-{uuid4().hex[:8]}",
                "status": "final"
            }
            
            # 검사 코드(SNOMED CT International, tx.fhir.org 20250201 로 검증)
            #  - SPT   : 37968009  Prick test (procedure)
            #  - MAST  : 399788006 Allergen specific IgE antibody measurement, MAST type (procedure)
            #  - UniCAP: 397691009 Allergen specific IgE antibody measurement, quantitative (procedure)
            #  (구버전 398166005 는 'Performed', 165967004 는 존재하지 않는 코드였음)
            test_code, test_display = self.OBS_CODE[test_type]
            observation["code"] = {
                "coding": [
                    {
                        "system": "http://snomed.info/sct",
                        "code": test_code,
                        "display": test_display
                    }
                ],
                "text": f"{test_display} - {allergen_result.allergen_name}"
            }
            # 검사 기법(Observation.method) — SNOMED CT Technique(272394005) 하위 qualifier value
            method = self.OBS_METHOD.get(test_type)
            if method:
                observation["method"] = {"coding": [dict(c) for c in method["coding"]], "text": method["text"]}
            
            # 환자 참조
            observation["subject"] = dict(subject) if subject else {"reference": f"Patient/{patient_id}"}
            
            # 검사 날짜
            if test_date:
                observation["effectiveDateTime"] = test_date
            
            # 검사 결과 값 — 0, 검출한계 미만(<LoD), N/A 도 모두 Observation 으로 남긴다.
            #  * 숫자(0 포함)      → valueQuantity
            #  * '<0.35' 같은 원문 → valueQuantity(comparator '<')
            #  * undetectable/ND   → valueQuantity(comparator '<', 검사 검출한계 0.35 kU/L)
            #  * N/A·빈값          → dataAbsentReason (value 없이)
            unreadable, off_scale = False, False
            if test_type == TestType.SPT:
                # SPT 대표값 = 팽진 평균(mean) — spt_wheal_mm 하나로 읽는다(판정 result_status 도 같은 함수를 쓴다).
                # 판정은 원래 행으로 한다. 예전에는 여기서 읽은 숫자를 mean_mm 에 넣고 판정해, class '3+'·크기 '0' 인 행이
                # 0 mm·NEG 가 됐다(감별·화면은 '판정 안 함' — 검증 6차).
                spt_mean, unreadable = self._spt_mean(allergen_result)
                if spt_mean is not None:
                    observation["valueQuantity"] = {
                        "value": spt_mean,
                        "unit": "mm",
                        "system": "http://unitsofmeasure.org",
                        "code": "mm"
                    }
                else:
                    observation["dataAbsentReason"] = self._absent_reason(
                        self._spt_printed(allergen_result) if unreadable else allergen_result.value_text)

            elif test_type in (TestType.MAST, TestType.UNICAP):
                unit = allergen_result.unit or "kU/L"
                ucum, scale = self._sige_unit(unit)

                def _qty(value, comparator=None):
                    q: Dict[str, Any] = {"value": value}
                    if comparator:
                        q["comparator"] = comparator
                    q["unit"] = unit
                    if ucum:
                        q.update(system=self.UCUM, code=ucum)
                    return q

                bound = parse_bound(allergen_result.value_text)
                # 0.35 kU/L 기준은 kU/L(=IU/mL) 척도에서만 맞다. 판정은 언제나 result_status 가 정한다
                # (다른 척도 단위는 수치로 판정하지 않고, 결과지가 찍은 class — 숫자든 P/N·양성/음성이든 — 만 쓴다).
                # 여기서는 class 가 아예 없어 판정을 비워 둔 행에만 '기준을 적용하지 않았다'는 메모를 단다.
                # 예전에는 class 'P' 가 있는 IU/L 행까지 해석을 지웠다(2026-12-12 검증 2차).
                off_scale = (scale != 1.0 and (allergen_result.value is not None or bound is not None)
                             and not str(allergen_result.class_value if allergen_result.class_value is not None
                                         else "").strip())
                if allergen_result.value is not None:
                    observation["valueQuantity"] = _qty(allergen_result.value)
                else:
                    # '<0.35'·'<=0.35'·'>100'·'≥100' — 연산자를 그대로 comparator 로 남긴다('<=' 를 '<' 로 바꾸지 않는다)
                    if bound is not None:
                        observation["valueQuantity"] = _qty(bound[1], bound[0])
                    elif self._is_undetectable(allergen_result.value_text):
                        observation["valueQuantity"] = {
                            "value": self.SIGE_LOD_KUL, "comparator": "<", "unit": "kU/L",
                            "system": "http://unitsofmeasure.org", "code": "kU/L"}
                        observation.setdefault("note", []).append(
                            {"text": f"보고서 표기 '{allergen_result.value_text}': 검출한계(<{self.SIGE_LOD_KUL} kU/L) 미만"})
                    else:
                        observation["dataAbsentReason"] = self._absent_reason(allergen_result.value_text)
            
            # 해석 — 양성·음성·경계를 판정 로직과 같은 기준으로 코딩한다.
            # 예전에는 POSITIVE 가 아니면 전부 NEG 로 찍어, 경계(Equivocal)와 '값 모름'(Unknown)까지 음성이 됐다.
            # SPT 입력폼의 빈칸은 '반응 없음'(음성)이다. 값을 못 읽은 행은 해석을 붙이지 않는다.
            # SPT 는 원래 행 그대로(result_status 안에서 valueQuantity 와 같은 spt_wheal_mm 으로 읽는다),
            # 감별과 같은 음성 대조 보정으로 판정한다.
            from services.relevance_service import RelevanceService
            status = RelevanceService.result_status(allergen_result, test_type, negative_control_mm)
            if unreadable and status != "positive":
                status = None      # 읽지 못한 크기를 '반응 없음'으로 적지 않는다(양성 표기는 버리지 않는다)
            if (test_type in (TestType.MAST, TestType.UNICAP) and status not in self._INTERP
                    and RelevanceService.class_bound_conflict(allergen_result)):
                # class 극성과 구간 표기가 반대(class 3 + '<0.35') — result_status 가 판정하지 않았다. 까닭을 남긴다.
                observation.setdefault("note", []).append({"text": (
                    f"결과지의 class('{allergen_result.class_value}')와 수치 표기('{allergen_result.value_text}')가 "
                    f"서로 맞지 않아 양성·음성을 판정하지 않았습니다(결과지 원본 확인 필요).")})
            if off_scale and status not in self._INTERP:
                observation.setdefault("note", []).append({"text": (
                    f"단위 '{allergen_result.unit}' 는 kU/L 과 척도가 같은지 확인되지 않아 "
                    f"0.35 kU/L 기준으로 양성·음성을 판정하지 않았습니다(결과지 수치·단위는 그대로 기록).")})
            interp = self._INTERP.get(status)
            if interp:
                interpretation_code, interpretation_display = interp
                observation["interpretation"] = [
                    {
                        "coding": [
                            {
                                "system": self._INTERP_SYSTEM,
                                "code": interpretation_code,
                                "display": interpretation_display
                            }
                        ]
                    }
                ]
            
            # 알레르겐 정보를 component로 추가 (CDM 기매핑 우선 → concept_name 을 display 로)
            coding = self.allergen_mapper.get_coding(
                allergen_result.allergen_name, allergen_result.korean_name or "")
            components: List[Dict[str, Any]] = []
            if coding:
                components.append({
                    "code": {
                        "coding": [coding],
                        "text": f"{allergen_result.allergen_name} ({allergen_result.korean_name})"
                    }
                })
            # SPT: 측정을 CDM qualifier concept 기반 component 로 세분화(장축·단축·평균·A/H비) — item5
            if test_type == TestType.SPT:
                # method 는 검사 기법이다. 예전에는 히스타민 양성대조 시약 concept(OMOP 36703747)를 붙였는데,
                # 대조액은 기법이 아니다 — 그 concept 은 대조 측정 Observation(_attach_spt_controls)의 code 로 옮겼다.
                # SNOMED 에 prick 전용 technique 코드가 없어 텍스트로만 적는다.
                observation["method"] = {"text": "Skin prick test — wheal mean diameter (mm)"}
                components.extend(
                    self._spt_measurement_components(allergen_result, histamine_mean_mm))
            # MAST/UniCAP: 보고서의 IgE class(0-6) 를 component 로 보존(0 포함)
            if test_type in (TestType.MAST, TestType.UNICAP):
                cls = self._class_int(allergen_result.class_value)
                if cls is not None:
                    components.append({
                        "code": {"text": "IgE class (0-6, report semi-quantitative class)"},
                        "valueInteger": cls})
            if components:
                observation["component"] = components

            # 메모 추가
            if allergen_result.note:
                observation.setdefault("note", []).append({"text": allergen_result.note})
            
            return observation
            
        except Exception as e:
            logger.error(f"Observation 생성 실패: {e}")
            raise
    
    def create_observation_bundle(
        self,
        ocr_result: OCRResult,
        patient_id: Optional[str] = None,
        controls: Optional[List[Any]] = None,
        control_check: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        OCR 결과 전체를 FHIR Observation Bundle로 변환

        Args:
            ocr_result: OCR 결과
            patient_id: 환자 ID (None 이거나 FHIR id 문법에 맞지 않으면 새로 만든다)
            controls, control_check: SPT 검사 대조와 그 판정(RelevanceService). 감별 결과가 있으면 그것을 넘기고,
                없으면(Streamlit app.py 등 직접 호출) 여기서 같은 방법으로 구한다.

        Returns:
            FHIR Bundle 딕셔너리
        """
        try:
            # 환자 ID 결정 — 이름은 id 가 아니다(display 로만 남긴다)
            patient_id = self._patient_id(patient_id)
            subject = self._patient_ref(patient_id, ocr_result.patient)

            # Bundle 생성
            bundle = {
                "resourceType": "Bundle",
                "id": f"bundle-obs-{uuid4().hex[:8]}",
                "type": "collection",
                "entry": []
            }
            
            # 각 알레르겐 결과를 Observation으로 변환
            # 검사 대조(히스타민·생리식염수) 행은 알러젠 검사 Observation 으로 내보내지 않는다. 양성 대조 값은
            # 기존 설계대로 각 항원 Observation 의 A/H 비 component 에 쓴다(환자 정보 칸에 없으면 대조 행에서 가져온다).
            from services.category_resolver import control_kind
            from services.relevance_service import RelevanceService
            saline_mm = RelevanceService.negative_control_mm(ocr_result)
            kinds = [control_kind(r.allergen_name, r.korean_name or "", r.category) for r in ocr_result.results]
            hist = getattr(ocr_result.patient, "histamine_mean_mm", None)
            if hist is None and ocr_result.test_type == TestType.SPT:
                # 크기 칸('6×4')만 있는 대조 행도 같은 평균(_spt_mean = spt_wheal_mm)으로 읽는다
                hist = next((self._spt_mean(r)[0]
                             for r, kind in zip(ocr_result.results, kinds) if kind == "positive"), None)
            for allergen_result, kind in zip(ocr_result.results, kinds):
                if kind:
                    continue
                observation = self.create_observation(
                    allergen_result=allergen_result,
                    patient_id=patient_id,
                    test_date=ocr_result.patient.test_date,
                    test_type=ocr_result.test_type,
                    histamine_mean_mm=hist,
                    subject=subject,
                    negative_control_mm=saline_mm,
                )
                
                # Bundle entry로 추가
                bundle["entry"].append({
                    "resource": observation
                })

            # SPT 검사 대조 — 어느 경로로 내보내도(감별 API·Streamlit) 대조 측정과 대조 이상 경고가 함께 간다
            if ocr_result.test_type == TestType.SPT:
                if controls is None:
                    from services.relevance_service import get_relevance_service
                    controls = get_relevance_service()._controls(ocr_result)
                    control_check = RelevanceService.control_check(controls, ocr_result.test_type)
                self._attach_spt_controls(bundle, controls or [], control_check, subject,
                                          ocr_result.patient.test_date)

            logger.info(f"Observation Bundle 생성 완료: {len(bundle['entry'])}개 항목")
            return bundle
            
        except Exception as e:
            logger.error(f"Observation Bundle 생성 실패: {e}")
            raise
    
    def create_allergy_intolerance(
        self,
        allergen_name: str,
        patient_id: str,
        patient_name: Optional[str] = None,
        test_date: Optional[str] = None,
        exposure_status: ExposureStatus = ExposureStatus.SYMPTOMATIC
    ) -> Dict[str, Any]:
        """
        AllergyIntolerance 리소스 생성
        
        Args:
            allergen_name: 알레르겐 이름
            patient_id: 환자 ID
            patient_name: 환자 이름
            test_date: 검사/기록 날짜
            exposure_status: 노출 후 증상 상태
            
        Returns:
            FHIR AllergyIntolerance 딕셔너리
        """
        try:
            patient_id = self._patient_id(patient_id)
            # 알레르겐 정보 조회
            mapping = self.allergen_mapper.find_allergen(allergen_name)
            korean_name = mapping.korean_name if mapping else None
            category = mapping.category if mapping else "environment"
            
            # AllergyIntolerance 생성
            allergy = {
                "resourceType": "AllergyIntolerance",
                "id": f"allergy-{uuid4().hex[:8]}"
            }
            
            # Clinical Status (active/inactive)
            if exposure_status == ExposureStatus.SYMPTOMATIC:
                clinical_status = "active"
            elif exposure_status == ExposureStatus.ASYMPTOMATIC:
                clinical_status = "inactive"
            else:
                clinical_status = "resolved"
            
            allergy["clinicalStatus"] = {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                        "code": clinical_status,
                        "display": clinical_status.capitalize()
                    }
                ]
            }
            
            # Verification Status
            if exposure_status == ExposureStatus.SYMPTOMATIC:
                verification = "confirmed"
            elif exposure_status == ExposureStatus.UNKNOWN_EXPOSURE:
                verification = "unconfirmed"
            else:
                verification = "refuted"
            
            allergy["verificationStatus"] = {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                        "code": verification,
                        "display": verification.capitalize()
                    }
                ]
            }
            
            # Type
            allergy["type"] = "allergy"
            
            # Category
            category_map = {
                "Food": "food",
                "Mite": "environment",
                "Pollen": "environment",
                "Mold": "environment",
                "Animal": "environment",
                "Insect": "environment",
                "Latex": "environment",
                "Drug": "medication",
                "Other": "environment"
            }
            allergy["category"] = [category_map.get(category, "environment")]
            
            # Criticality
            allergy["criticality"] = "high" if exposure_status == ExposureStatus.SYMPTOMATIC else "low"
            
            # Code (allergen) — CDM 기매핑 우선
            allergy["code"] = {}
            coding = self.allergen_mapper.get_coding(allergen_name, korean_name or "")
            if coding:
                allergy["code"]["coding"] = [coding]
            allergy["code"]["text"] = f"{allergen_name} ({korean_name})" if korean_name else allergen_name
            
            # Patient
            allergy["patient"] = {
                "reference": f"Patient/{patient_id}"
            }
            if patient_name:
                allergy["patient"]["display"] = patient_name
            
            # Recorded date
            if test_date:
                allergy["recordedDate"] = test_date
            else:
                allergy["recordedDate"] = datetime.now().strftime("%Y-%m-%d")
            
            # Reaction (증상이 있는 경우만)
            if exposure_status == ExposureStatus.SYMPTOMATIC:
                allergy["reaction"] = [
                    {
                        "manifestation": [
                            {
                                "coding": [
                                    {
                                        "system": "http://snomed.info/sct",
                                        "code": "165014009",
                                        "display": "Allergy test positive"
                                    }
                                ],
                                "text": "알레르기 검사 양성"
                            }
                        ],
                        "severity": "moderate"
                    }
                ]
            
            return allergy
            
        except Exception as e:
            logger.error(f"AllergyIntolerance 생성 실패: {e}")
            raise
    
    def create_allergy_intolerance_bundle(
        self,
        symptom_feedback: SymptomFeedback,
        ocr_result: Optional[OCRResult] = None,
        patient_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        증상 피드백을 기반으로 AllergyIntolerance Bundle 생성

        Args:
            symptom_feedback: 증상 피드백 결과
            ocr_result: OCR 결과 (추가 정보용 — 차트 번호를 Reference.identifier 로)
            patient_id: 같은 내보내기의 Observation 번들과 같은 환자 id. 없으면 symptom_feedback.patient_id
                (FHIR id 문법에 맞지 않으면 새로 만든다).

        Returns:
            FHIR Bundle 딕셔너리
        """
        try:
            # Bundle 생성
            bundle = {
                "resourceType": "Bundle",
                "id": f"bundle-allergy-{uuid4().hex[:8]}",
                "type": "collection",
                "entry": []
            }
            
            # 증상이 있는 알레르겐들에 대해 AllergyIntolerance 생성
            from services.category_resolver import control_kind
            # 한 번들 안에서, 그리고 같은 내보내기의 Observation 번들과 같은 환자를 가리킨다
            patient_id = self._patient_id(patient_id or symptom_feedback.patient_id)
            subject = self._patient_ref(patient_id, ocr_result.patient if ocr_result else None,
                                        name=symptom_feedback.patient_name)
            for allergen_name in symptom_feedback.exposure_feedback.get("symptomatic", []):
                if control_kind(allergen_name):
                    continue      # 검사 대조(히스타민·생리식염수)는 알레르기가 아니다
                allergy = self.create_allergy_intolerance(
                    allergen_name=allergen_name,
                    patient_id=patient_id,
                    patient_name=symptom_feedback.patient_name,
                    test_date=symptom_feedback.test_date,
                    exposure_status=ExposureStatus.SYMPTOMATIC
                )
                allergy["patient"] = dict(subject)

                bundle["entry"].append({
                    "resource": allergy
                })
            
            logger.info(f"AllergyIntolerance Bundle 생성 완료: {len(bundle['entry'])}개 항목")
            return bundle
            
        except Exception as e:
            logger.error(f"AllergyIntolerance Bundle 생성 실패: {e}")
            raise
    
    # =====================================================================
    # v2: 감별(relevance) 결과 기반 통합 번들 — Observation(전체) + AllergyIntolerance
    # =====================================================================
    def _category_fhir(self, cat: str) -> str:
        """내부 카테고리 → FHIR AllergyIntolerance.category (food|medication|environment|biologic)"""
        cat = (cat or "").lower()
        if cat == "food":
            return "food"
        if cat == "drug":
            return "medication"
        return "environment"

    def _lookup_mapping(self, name: str, korean: str = ""):
        """SNOMED 매핑 조회 — 실패 시 'pollen/dander/protein' 접미사 제거·한글명으로 재시도."""
        m = self.allergen_mapper.find_allergen(name)
        if m:
            return m
        import re
        stripped = re.sub(r"\b(pollen|dander|epithelium|protein|mix|allergen)\b", "", name, flags=re.I).strip()
        if stripped and stripped.lower() != (name or "").lower():
            m = self.allergen_mapper.find_allergen(stripped)
            if m:
                return m
        if korean:
            m = self.allergen_mapper.find_allergen(korean)
        return m

    def build_allergy_intolerance_from_assessment(
        self, a: Any, patient_id: str, patient_name: Optional[str],
        recorded_date: Optional[str], extra_note: Optional[str] = None,
        patient_ref: Optional[Dict[str, Any]] = None,
        cooking_ok_foods: Optional[set] = None,
    ) -> Dict[str, Any]:
        """AllergenAssessment(감별 결과)를 AllergyIntolerance 로 변환.
        - verificationStatus: confirmed(임상적 유의) / unconfirmed(감작만·미확정=의심·약물)
        - criticality: high(이 항원에서 중증·아나필락시스 반응) / low / unable-to-assess(미확정·미평가·약물)
        - clinicalStatus: active
        약물 항원('진료 확인 필요')은 언제나 unconfirmed + unable-to-assess 다. 환자가 문진에서 말한 반응은
        reaction 에 '환자 보고'로 남기되(중증도 포함), 그것만으로 criticality=high 를 단정하지 않는다 —
        리포트가 '진료에서 확인'이라고 말하는 것과 같은 수준으로 적는다.
        """
        from models.schemas import ClinicalRelevance
        name = a.allergen_name
        korean = a.korean_name
        coding = self.allergen_mapper.get_coding(name, korean or "")  # CDM 기매핑 우선
        cat = self._category_fhir(str(a.category))

        rel = a.relevance
        severity = getattr(a, "severity", None)
        has_symptoms = bool(getattr(a, "reported_symptoms", None))
        # 약물은 특이 IgE 양성과 환자가 말한 반응만으로 확정하지 않는다 — 약물 알레르기 진단과 그 약을 피할지는
        # 진료에서 정한다. 반응 병력이 있어도 unconfirmed 로 남긴다.
        is_drug = cat == "medication" or rel == ClinicalRelevance.CLINICIAN_REVIEW
        if rel == ClinicalRelevance.CLINICALLY_RELEVANT and not is_drug:
            verification = ("confirmed", "Confirmed")
        else:  # sensitized_only / indeterminate / 약물(진료 확인 필요) → 의심(미확인)
            verification = ("unconfirmed", "Unconfirmed")

        # criticality: 이 항원에 대해 환자가 답한 반응의 중증도로만 정한다. 증상이 없었던(감작만) 알러젠은 low,
        # 미확정·미평가는 평가불가. 이 항원에서 중증·아나필락시스 반응이 있었을 때만 high 로 격상한다.
        # 환자 전체의 아나필락시스·전신 반응 병력은 어느 항원 때문인지 알 수 없다 — 예전에는 그것만으로 모든
        # 항원을 high 로 올려, '먹어도 괜찮다'고 답한 땅콩(감작만)까지 high 가 됐다(2026-12-12 검토).
        # 그 병력은 문진 번들(Condition: Anaphylaxis)에 따로 남는다.
        # 약물은 문진만으로 위험도를 단정하지 않는다. 예전에는 환자가 고른 중증도(또는 다른 항원의 아나필락시스
        # 병력)만으로 unconfirmed 약물에 criticality=high 를 붙여, '진료에서 확인'이라는 리포트와 어긋났다.
        if rel in (ClinicalRelevance.INDETERMINATE, ClinicalRelevance.NOT_ASSESSED) or is_drug:
            criticality = "unable-to-assess"
        elif rel == ClinicalRelevance.CLINICALLY_RELEVANT and severity in ("severe", "anaphylaxis"):
            criticality = "high"
        else:  # relevant(경증·중등증) 또는 sensitized_only(무증상)
            criticality = "low"
        # 문진 정리에서 버린 답(숨겨진 문항)에 이 음식의 전신·심한 반응·아나필락시스가 있었다(questionnaire_service
        # A_UNRESOLVED_RISK). 판정에 쓰지 않았지만 '위험 낮음'이라고도 적지 않는다 — 진료에서 확인할 때까지 평가불가.
        from services.questionnaire_service import unresolved_food_risks, unresolved_risk_sentence_ko
        unresolved = unresolved_food_risks([a])
        own_keys = {self._food_key(name), self._food_key(korean)} - {""}
        if criticality == "low" and cat == "food" and any(
                not (u.get("food") or u.get("food_ko"))
                or {self._food_key(u.get("food")), self._food_key(u.get("food_ko"))} & own_keys
                for u in unresolved):
            criticality = "unable-to-assess"

        coding_text = f"{name}" + (f" ({korean})" if korean and korean != name else "")
        res: Dict[str, Any] = {
            "resourceType": "AllergyIntolerance",
            "id": f"allergy-{uuid4().hex[:8]}",
            "clinicalStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                "code": "active", "display": "Active"}]},
            "verificationStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                "code": verification[0], "display": verification[1]}]},
            "type": "allergy",
            "category": [cat],
            "criticality": criticality,
            "code": {"coding": ([coding] if coding else []),
                     "text": coding_text},
            "patient": dict(patient_ref) if patient_ref else self._patient_ref(patient_id, name=patient_name),
        }
        if recorded_date:
            res["recordedDate"] = recorded_date

        # ── reaction.manifestation.text = 문진에서 확인된 실제 증상(노출 시 발현) ──
        # ── note.text = 맞춤리포트·카드뉴스의 해당 알러젠 코멘트(감별근거·생활사·노출·회피·면역치료·OAS) ──
        kb = a.kb or {}
        notes = []
        if a.rationale_ko:
            notes.append(a.rationale_ko)
        if is_drug:
            from services.care_guidance_service import drug_review_label
            notes.append(f"판정: {drug_review_label()}. 약물 특이 IgE 양성. 약물 알레르기 여부와 회피·재투여는 진료에서 판단 — "
                         "verificationStatus=unconfirmed, criticality=unable-to-assess"
                         "(환자가 문진에서 말한 반응은 reaction 에 환자 보고로 기록).")
        elif rel != ClinicalRelevance.CLINICALLY_RELEVANT:
            notes.append("검사 양성이나 임상적 유발은 미확인(감작/의심) 상태 — verificationStatus=unconfirmed.")
        # OAS: 이 꽃가루 감작이 원인이 되어 아래 음식에 교차반응이 나타남을 관련 꽃가루 note 에 명시
        # '익히면 대개 완화'는 그 음식의 모든 반응 보고가 입·목 국소일 때만 쓴다(cooking_ok_foods, _cooking_ok).
        # 근거를 받지 못한 직접 호출(cooking_ok_foods=None)은 안심 문장을 쓰지 않는다.
        if getattr(a, "oas_foods", None):
            foods = list(a.oas_foods)
            unsafe = [f for f in foods if f not in (cooking_ok_foods or ())]
            if not unsafe:
                notes.append(
                    f"구강알레르기증후군(OAS): {name} 감작으로 인해 {', '.join(foods)} 섭취 시 "
                    f"입·목 교차반응이 나타납니다(생것 주의, 익히면 대개 완화). 해당 음식은 별도 AllergyIntolerance 로 함께 기록됩니다.")
            else:
                notes.append(
                    f"구강알레르기증후군(OAS): {name} 감작과의 교차반응으로 {', '.join(foods)} 섭취 시 증상이 보고되었습니다. "
                    f"{', '.join(unsafe)}{josa(unsafe[-1], '은는')} 전신 반응이 있었거나 증상 범위를 알 수 없어 "
                    f"익혀도 안전하다고 보지 않습니다(진료에서 확인). 해당 음식은 별도 AllergyIntolerance 로 함께 기록됩니다.")
        # 성분(component) 교차반응 — 증상이 확인된 항목: 별도 AllergyIntolerance 로 기록됨을 명시
        if getattr(a, "crossreact_confirmed", None):
            notes.append(
                f"성분 교차반응(확인됨): {', '.join(a.crossreact_confirmed)} — 실제 섭취 시 증상이 보고되어 "
                f"별도 AllergyIntolerance 로 함께 기록됩니다.")
        # 성분(component) 교차반응 — 가능성만(미확인): FHIR text 에 간단히 언급(별도 항목 생성하지 않음)
        if getattr(a, "crossreact_risk", None):
            notes.append(
                f"성분 교차반응 가능(미확인): {', '.join(a.crossreact_risk)} 등과 성분을 공유해 교차반응 가능성이 있으나 "
                f"증상은 확인되지 않았습니다. 섭취 시 증상 발현 여부에 주의하세요.")
        # 동물 항원: 문진에서 답한 노출 상황(함께 사는지·접촉 빈도·직업 노출)
        try:
            from services.exposure_guidance_service import animal_exposure_note
            exposure = animal_exposure_note(a)
            if exposure:
                notes.append(f"노출 상황(환자 문진): {exposure}.")
        except Exception:  # noqa: BLE001
            pass
        if kb.get("season_label_ko"):
            notes.append(f"주요 시기: {kb['season_label_ko']}.")
        if kb.get("exposure_environment_ko"):
            notes.append(f"주요 노출 환경: {kb['exposure_environment_ko']}")
        av = kb.get("avoidance_control_ko") or []
        if av:
            notes.append("회피·관리: " + "; ".join(av[:3]) + ".")
        try:
            from services.knowledge_service import get_knowledge_service
            # 리포트와 같은 조건: 증상이 확인된 항원이고, 항원 단위 목록·병력 조건(벌독=전신 반응)을 만족할 때만
            imt = get_knowledge_service().immunotherapy_info(
                a.category, a.allergen_name, korean or "", assessment=a)
            if rel == ClinicalRelevance.CLINICALLY_RELEVANT and imt.get("eligible"):
                notes.append("면역치료(SCIT/SLIT) 고려 가능 대상.")
        except Exception:
            pass
        # 버린 답의 심한 반응 기록 — 판정 근거(rationale_ko)에 이미 들어 있으면 다시 적지 않는다
        unresolved_line = unresolved_risk_sentence_ko(unresolved)
        if unresolved_line and unresolved_line not in " ".join(notes):
            notes.append(unresolved_line)
        if extra_note:
            notes.append(extra_note)
        if notes:
            res["note"] = [{"text": " ".join(notes)}]

        # 문진에서 실제 증상이 확인된 경우에만 reaction 을 기록(감작만/미확정은 reaction 없음)
        manifestations = getattr(a, "reported_symptoms", None) or []
        if (rel == ClinicalRelevance.CLINICALLY_RELEVANT or is_drug) and manifestations:
            reaction = {
                "manifestation": [{"text": m} for m in manifestations],
                "severity": self._fhir_reaction_severity(severity),
                "description": ("환자가 문진에서 보고한 약물 사용 뒤 반응(확인되지 않음 — 진료에서 평가)" if is_drug
                                else "환자 문진에서 확인된 노출 시 증상"),
            }
            if severity == "anaphylaxis":
                reaction["manifestation"].append({"text": "아나필락시스 병력(응급)"})
            res["reaction"] = [reaction]
        return res

    @staticmethod
    def _fhir_reaction_severity(severity: Optional[str]) -> str:
        """내부 중증도 → FHIR reaction.severity(mild|moderate|severe). 아나필락시스는 severe."""
        return {"mild": "mild", "moderate": "moderate",
                "severe": "severe", "anaphylaxis": "severe"}.get(severity or "", "moderate")

    def build_bundles_from_relevance(
        self, ocr_result: OCRResult, relevance_result: Any,
        screening: Any = None, oas_foods: Optional[List[Dict[str, Any]]] = None,
        answers: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """검사 전체는 Observation 으로, 양성/의심 알러젠은 AllergyIntolerance 로,
        환자 문진(기저 질환·증상)은 Condition·Observation(survey)·QuestionnaireResponse 로 매핑."""
        # 환자 id 는 FHIR id 문법에 맞게 새로 만든다. 이름은 Reference.display, 결과지의 차트 번호는
        # Reference.identifier 로 남긴다 — 이름이 같은 두 환자가 같은 Patient 를 가리키지 않게.
        patient_id = self._patient_id()
        patient_name = ocr_result.patient.name
        subject = self._patient_ref(patient_id, ocr_result.patient)
        recorded = ocr_result.patient.test_date

        # 1) Observation — 모든 결과(양성+음성) + 검사기관 performer
        obs_bundle = self.create_observation_bundle(
            ocr_result, patient_id=patient_id,
            controls=getattr(relevance_result, "controls", None) or [],
            control_check=getattr(relevance_result, "control_check", None))
        facility = getattr(ocr_result.patient, "facility", None)
        if facility:
            for entry in obs_bundle.get("entry", []):
                entry["resource"]["performer"] = [{"display": facility}]

        # 2) AllergyIntolerance — 감별 대상(양성) 전부 + 교차반응 음식
        # criticality 는 항원마다 그 항원에 대해 답한 반응으로 정한다(환자 전체 병력으로 올리지 않는다).
        allergy_bundle = {
            "resourceType": "Bundle", "id": f"bundle-allergy-{uuid4().hex[:8]}",
            "type": "collection", "entry": []
        }
        # '익히면 대개 완화' 안심 문장은 그 음식의 모든 반응 보고가 입·목 국소일 때만 쓴다(_cooking_ok).
        # 같은 음식이 다른 꽃가루 문항에서 아나필락시스로, 또는 음식 자체 문진에서 전신 반응으로 보고됐을 수 있다.
        reports: Dict[str, List[Optional[str]]] = {}
        if answers:
            from services.questionnaire_service import get_questionnaire_engine
            reports = get_questionnaire_engine().food_severity_reports(relevance_result.assessments, answers)
        # 항목이 들고 온 근거를 그대로 쓴다 — 합친 보고(reports)와 명시적 판정(cooking_reassurance=False).
        # answers 없이 부르는 경로(scripts/pipeline_from_image.py 등)도 같다. 예전에는 answers 가 없으면 항목의
        # severity('oral')만 봐서, 자작나무(입·목)·참나무(범위 미응답)가 함께 고른 사과에 안심 문장이 붙었다(검증 3차).
        # 문진 정리에서 버린 답의 심한 반응 기록(A_UNRESOLVED_RISK) — 정리된 answers 에 있으면 그것, 없으면 판정 근거.
        from services.questionnaire_service import (
            A_UNRESOLVED_RISK, unresolved_food_risks, unresolved_risk_sentence_ko)
        if isinstance(answers, dict) and A_UNRESOLVED_RISK in answers:
            unresolved = [u for u in (answers.get(A_UNRESOLVED_RISK) or []) if isinstance(u, dict)]
        else:
            unresolved = unresolved_food_risks(relevance_result.assessments)

        def risks_for(*names) -> List[Dict[str, Any]]:
            keys = {self._food_key(n) for n in names} - {""}
            return [u for u in unresolved
                    if {self._food_key(u.get("food")), self._food_key(u.get("food_ko"))} & keys]

        cooking_ok = set()
        for f in (oas_foods or []):
            if f.get("cooking_reassurance") is False:
                continue
            own = [self._food_scope(f)] + list(f.get("reports") or [])
            names = [f.get("ko"), f.get("en")]
            if risks_for(*names):
                continue      # 버린 답에 이 음식의 심한 반응이 있었다 — 안심시키지 않는다
            if self._cooking_ok(names, reports, relevance_result.assessments, own):
                cooking_ok.update(n for n in names if n)

        for a in relevance_result.assessments:
            ai = self.build_allergy_intolerance_from_assessment(
                a, patient_id, patient_name, recorded, patient_ref=subject, cooking_ok_foods=cooking_ok)
            allergy_bundle["entry"].append({"resource": ai})

        # 교차반응 음식 알러젠 추가 — 설문에서 증상이 확인되었으므로 confirmed + SNOMED 코딩
        for f in (oas_foods or []):
            source = f.get("source", "pollen")
            severity = self._food_scope(f)  # oral / systemic / anaphylaxis / None(모름)
            en, ko = f.get("en"), f.get("ko")
            # 교차반응 항원도 SNOMED(CDM 기매핑) 코딩
            coding = self.allergen_mapper.get_coding(en or "", ko or "")
            # 증상 표현(reaction.manifestation) + 중증도
            if severity == "anaphylaxis":
                sym_txt, fhir_sev, crit = "섭취 시 아나필락시스(호흡곤란·전신 두드러기·어지럼)", "severe", "high"
            elif severity == "systemic":
                sym_txt, fhir_sev, crit = "섭취 시 전신 두드러기 등 전신 반응", "severe", "high"
            elif severity is None:
                # 증상 범위를 모른다 — severity 'oral' 은 호환용 기본값일 뿐이다. 입·목 국소·경증·low 로 적지 않는다.
                sym_txt, fhir_sev, crit = "섭취 시 증상(증상 범위 미응답)", None, "unable-to-assess"
            else:  # oral
                sym_txt, fhir_sev, crit = "섭취 시 입·입술·목 가려움/부종(국소)", "mild", "low"
            # criticality 는 이 음식에 대한 모든 보고(합친 reports — 다른 꽃가루 문항·음식 직접 문진 포함) 가운데
            # 가장 나쁜 것을 따른다. reaction 은 이 교차반응에서 보고된 그대로 둔다.
            reps = list(f.get("reports") or [])
            if any(r in ("systemic", "anaphylaxis", "severe") for r in reps):
                crit = "high"
            elif (None in reps or risks_for(en, ko)) and crit == "low":
                # 같은 음식의 다른 보고는 범위를 모르거나, 버린 답에 심한 반응이 있었다 — 낮다고 단정하지 않는다
                crit = "unable-to-assess"
            if source == "mite_tropomyosin":
                trigger = "집먼지진드기(트로포마이오신 교차반응)"
                note = (f"교차반응 원인 항원: {trigger}. 집먼지진드기와 갑각류는 공통 단백질(트로포마이오신)로 "
                        f"교차반응하여, 갑각류 검사가 없거나 음성이어도 새우·게 섭취 시 증상이 나타날 수 있습니다. "
                        f"이번 반응은 이 교차반응으로 인해 발생했습니다.")
                manifestation = f"새우·게(갑각류) {sym_txt}"
            elif source == "component":
                trigger = f.get("trigger") or "교차반응 항원"
                note = (f"교차반응 원인 항원: {trigger}. {trigger}{josa(trigger, '과와')} 공통 단백질 성분을 공유해 교차반응하며, "
                        f"{ko or en} 섭취 시 증상이 발생했습니다(성분 기반 교차반응). "
                        f"열·소화에 안정한 성분은 조리해도 반응이 남을 수 있어 주의가 필요합니다.")
                manifestation = f"{ko or en} {sym_txt}(교차반응)"
            else:
                pollens = ", ".join(f.get("pollens", [])) or "관련 꽃가루"
                trigger = pollens
                note = (f"교차반응 원인 항원: {trigger}. 위 꽃가루 감작과의 교차반응(구강알레르기증후군)으로 인해 "
                        f"{ko or en} 섭취 시 증상이 발생했습니다. ")
                if (ko or en) in cooking_ok:
                    note += "대개 생것에서 증상이 나타나고 익히면 완화되지만, 전신 반응 병력이 있으면 전문의 평가가 필요합니다."
                else:
                    note += ("이 음식은 전신 반응이 있었거나 증상 범위를 알 수 없어 익혀도 안전하다고 보지 않습니다. "
                             "진료에서 확인하기 전에는 다시 먹지 마세요.")
                manifestation = f"{ko or en} {sym_txt}(구강알레르기증후군)"
            ai = {
                "resourceType": "AllergyIntolerance",
                "id": f"allergy-{uuid4().hex[:8]}",
                "clinicalStatus": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                    "code": "active", "display": "Active"}]},
                # 설문을 통해 증상이 확인되었으므로 confirmed
                "verificationStatus": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                    "code": "confirmed", "display": "Confirmed"}]},
                "type": "allergy", "category": ["food"],
                "criticality": crit,
                "code": {"coding": ([coding] if coding else []),
                         "text": ko or en},
                "patient": dict(subject),
                "reaction": [{
                    "manifestation": [{"text": manifestation}],
                    "severity": fhir_sev,
                    "description": "환자 문진에서 확인된 교차반응 증상",
                }],
                "note": [{"text": note}],
            }
            unresolved_line = unresolved_risk_sentence_ko(risks_for(en, ko))
            if unresolved_line:
                ai["note"][0]["text"] += " " + unresolved_line
            if fhir_sev is None:
                del ai["reaction"][0]["severity"]      # 범위를 모른다 — 중증도를 적지 않는다
            if recorded:
                ai["recordedDate"] = recorded
            allergy_bundle["entry"].append({"resource": ai})

        out = {"observation_bundle": obs_bundle, "allergy_intolerance_bundle": allergy_bundle}
        if screening is not None:
            out["screening_bundle"] = self.build_screening_bundle(
                screening, patient_id, patient_name, recorded, answers, subject=subject)
        return out

    @staticmethod
    def _food_key(s: Optional[str]) -> str:
        """음식 이름 비교 키 — questionnaire_service 가 음식 보고를 묶는 키와 같은 정규화."""
        return re.sub(r"[^a-z0-9가-힣]", "", (s or "").lower())

    @staticmethod
    def _food_scope(f: Dict[str, Any]) -> Optional[str]:
        """교차반응 음식 항목의 반응 범위(oral/systemic/anaphylaxis). 모르면 None.

        'oral' 은 severity_known=True 일 때만 믿는다 — questionnaire_service 는 범위에 답하지 않은 항목에도
        호환용으로 severity='oral' 을 넣고, 예전 호출자는 severity_known 을 넣지 않는다. 그 기본값을 '입·목 국소'로
        읽으면 모르는 반응이 경증·안심 문장이 된다. 더 심한 값(systemic·anaphylaxis)은 적혀 있으면 그대로 쓴다."""
        sev = f.get("severity")
        if sev in ("systemic", "anaphylaxis"):
            return sev
        if sev == "oral" and f.get("severity_known") is True:
            return "oral"
        return None

    def _cooking_ok(self, names: List[Optional[str]], reports: Dict[str, List[Optional[str]]],
                    assessments: List[Any], own: List[Optional[str]]) -> bool:
        """'익히면 대개 완화' 안심 문장을 써도 되는가 — 이 음식에 대한 모든 반응 보고가 입·목 국소(oral)일 때만.

        보고 = 교차반응 문항마다의 범위(food_severity_reports, 답 없음은 None) + 이 항목 자체의 범위(own)
        + 같은 음식을 직접 검사·문진한 결과(먹어도 괜찮았던 감작만 제외). 전신·아나필락시스·범위 모름이 하나라도
        있으면 False — questionnaire_service.oral_only 와 같은 규칙이다. 예전 FHIR 는 이 검사 없이 늘 안심 문장을 썼다."""
        from models.schemas import ClinicalRelevance
        from services.questionnaire_service import oral_only
        from utils.allergen_mapper import same_antigen_name
        names = [n for n in dict.fromkeys(names) if n]
        rep: List[Optional[str]] = list(own)
        for n in names:
            rep.extend(reports.get(n) or [])
        for a in assessments or []:
            if self._category_fhir(str(a.category)) != "food":
                continue
            if not any(n == (a.korean_name or "") or same_antigen_name(n, a.allergen_name or "") for n in names):
                continue
            if a.relevance == ClinicalRelevance.SENSITIZED_ONLY:
                continue      # 먹어도 증상이 없었다 — 반응 보고가 아니다
            oral = (a.relevance == ClinicalRelevance.CLINICALLY_RELEVANT
                    and getattr(a, "symptom_sites", None) == []
                    and getattr(a, "severity", None) in ("mild", "moderate"))
            rep.append("oral" if oral else None)
        return oral_only(rep)

    # ---- SPT 검사 대조 ----
    _CONTROL_TEXT = {"positive": "Skin prick test positive control (histamine)",
                     "negative": "Skin prick test negative control (saline)",
                     "unspecified": "Skin prick test control"}
    # (대조 종류, 기대한 반응이 나왔나) → 검사 유효성 문구. 기준은 control_check 와 같다(result_status).
    _CONTROL_VALIDITY = {
        ("positive", True): "대조 반응 적절 — 피부가 히스타민에 반응함(검사 유효)",
        ("positive", False): "대조 반응 약함·없음 — 음성 결과 해석 주의",
        ("negative", True): "대조 반응 없음 — 적절",
        ("negative", False): "대조에도 반응 있음 — 양성 결과 해석 주의",
    }
    _CONTROL_UNREADABLE = "대조 값을 읽지 못함 — 검사 해석 주의(진료에서 확인)"

    def _attach_spt_controls(self, obs_bundle: Dict[str, Any], controls: List[Any],
                             check: Optional[Dict[str, Any]], subject: Dict[str, Any],
                             test_date: Optional[str]) -> None:
        """SPT 대조 측정과 그것으로 본 검사 해석 가능 여부(RelevanceService.control_check)를 Observation 번들에 싣는다.

        예전에는 대조 행을 버려, 생리식염수 4 mm(피부묘기증 의심)인 검사와 0 mm 인 검사가 같은 final·POS 로 나갔다.
        - 대조는 알러젠 결과와 따로, 대조 측정 Observation 으로 남긴다(알레르기 결과가 아님).
        - 대조가 어긋나면(caution) 알러젠 Observation 마다 그 문장을 note 로 붙이고, 어긋난 대조가 흔드는 방향의
          판정에 '해석 주의'를 적는다 — 음성 대조 반응: 양성·경계, 양성 대조 약함·없음: 음성.
          판정 코드 자체는 바꾸지 않는다(측정값과 기준은 그대로이고, 해석은 진료에서 한다)."""
        from services.relevance_service import RelevanceService
        allergen_obs = [e["resource"] for e in obs_bundle.get("entry", [])]
        validities = {id(c): RelevanceService.control_validity(c) for c in controls}
        for c in controls:
            code: Dict[str, Any] = {"text": self._CONTROL_TEXT.get(c.kind, self._CONTROL_TEXT["unspecified"])}
            if c.kind == "positive":
                reagent = self.allergen_mapper.get_spt_method_coding()
                if reagent:
                    code["coding"] = [reagent]
            obs: Dict[str, Any] = {"resourceType": "Observation", "id": f"obs-control-{uuid4().hex[:8]}",
                                   "status": "final", "code": code, "subject": dict(subject)}
            if test_date:
                obs["effectiveDateTime"] = test_date
            # 크기 칸('6×4')만 있는 대조도 알러젠 행과 같은 평균(_spt_mean)으로 값을 남긴다.
            # 예전에는 값이 비어 dataAbsentReason 인데 해석 문구는 '검사 유효'라고 했다(2026-12-12 검증 2차).
            # 대조 해석은 RelevanceService.control_validity 하나로 정한다 — control_check(알러젠 메모 line_ko)와 같은 분류.
            # 예전에는 FHIR 가 따로 판단해, 읽지 못한 생리식염수('1/1')를 대조 Observation 은 '읽지 못함', 알러젠 메모는
            # '음성 대조에도 반응'으로 적었고, 빈칸 생리식염수(잰 결과 '반응 없음')는 '읽지 못함'이 됐다(검증 3차).
            validity = validities[id(c)]
            # 측정값과 '읽지 못함'은 알러젠 행과 같은 함수(_spt_mean = spt_wheal_mm)로 읽는다 — 크기 칸·class 칸을
            # FHIR 가 따로 읽지 않는다. c.value 는 _controls 가 이미 spt_wheal_mm 으로 구한 값이라 mean_mm 자리에 둔다.
            # 예전에는 크기 칸만 따로 읽어, class '3+'·크기 '0' 인 히스타민이 0 mm 로 나갔다(검증 6차).
            row = AllergenResult(index=0, raw_text="", allergen_name=c.name or "control",
                                 mean_mm=c.value, size_text=c.size_text, class_value=c.class_value)
            value, unreadable = self._spt_mean(row)
            # 0 mm 는 '반응 없음'으로 적힌 대조(빈칸·'-'·'0'·'음성', class 도 0·음성·빈칸)에만 쓴다 — 재어 본 결과다.
            # '3+'·'1+' 가 크기 칸이나 class 칸에 찍힌 대조는 0 mm 가 아니다 — 값을 비우고 원문을 dataAbsentReason 에 남긴다.
            # 예전에는 판정(validity)만 보고 0 을 넣어, 히스타민 '3+'(양성)이 '0 mm·검사 유효'로 나갔다(검증 4·5차).
            if value is None and not unreadable and validity in ("expected", "abnormal"):
                value = 0.0
            if value is not None:
                obs["valueQuantity"] = {"value": value, "unit": "mm", "system": self.UCUM, "code": "mm"}
            else:
                obs["dataAbsentReason"] = self._absent_reason(self._spt_printed(row) if unreadable else c.size_text)
            # 대조에는 알러젠 판정 코드(POS/NEG)를 붙이지 않는다 — 받는 쪽이 '양성 결과'로 세지 않게.
            # 대신 대조가 제 역할을 했는지(검사 유효성)만 글로 적는다. 읽지 못했으면 유효하다고도 어긋났다고도 적지 않는다.
            if validity == "unreadable":
                obs["interpretation"] = [{"text": self._CONTROL_UNREADABLE}]
            elif validity in ("expected", "abnormal") and c.kind in ("positive", "negative"):
                obs["interpretation"] = [{"text": self._CONTROL_VALIDITY[(c.kind, validity == "expected")]}]
            obs["note"] = [{"text": f"검사 대조({c.korean_name or c.name}) — 검사가 제대로 되었는지 보는 항목이며 알레르기 결과가 아닙니다."}]
            obs_bundle["entry"].append({"resource": obs})

        if not check or check.get("status") != "caution":
            return

        def reason(kind: str) -> Optional[str]:
            """이 종류의 대조가 그 방향 판정을 흔드는 까닭 — 잰 값이 어긋남 > 읽지 못함 > (양성 대조) 기록 없음."""
            vs = [validities[id(c)] for c in controls if c.kind == kind]
            if "abnormal" in vs:
                return "검사 대조 이상으로 해석 주의(진료에서 확인)"
            if "unreadable" in vs:
                return "검사 대조 값을 읽지 못해 해석 주의(진료에서 확인)"
            if not vs and kind == "positive":
                return "양성 대조 기록이 없어 해석 주의(진료에서 확인)"
            return None

        # 음성 대조(생리식염수)는 양성·경계 판정을, 양성 대조(히스타민)는 음성 판정을 흔든다
        why = {"POS": reason("negative"), "IND": reason("negative"), "NEG": reason("positive")}
        for o in allergen_obs:
            o.setdefault("note", []).append({"text": check.get("line_ko", "")})
            for i in o.get("interpretation", []):
                coding = (i.get("coding") or [{}])[0]
                if why.get(coding.get("code")):
                    i["text"] = f"{coding.get('display', coding.get('code'))} — {why[coding.get('code')]}"

    # ---- 환자 문진(스크리닝) → FHIR ----
    # 모든 코드는 tx.fhir.org(SNOMED CT International 20250201) $lookup 으로 존재·표시명을 확인했다.
    # (402408009 는 Acute urticaria 여서 만성 두드러기에 쓰면 안 된다 → 51611005)
    DISEASE_SCT = {
        "allergic_rhinitis": ("61582004", "Allergic rhinitis"),
        "asthma": ("195967001", "Asthma"),
        "atopic_dermatitis": ("24079001", "Atopic dermatitis"),
        "allergic_conjunctivitis": ("473460002", "Allergic conjunctivitis"),
        "chronic_urticaria": ("51611005", "Chronic urticaria"),
        "food_allergy": ("414285001", "Allergy to food"),
        "anaphylaxis": ("39579001", "Anaphylaxis"),
        "drug_allergy": ("416098002", "Allergy to drug"),
        "sinusitis": ("36971009", "Sinusitis"),
    }
    SYMPTOM_SCT = {
        "nasal": ("249307003", "Nasal symptom"),
        "ocular": ("308923001", "Eye symptom"),
        "lower_airway": ("161920001", "Respiratory symptom"),
        "skin": ("106076001", "Skin finding"),
        "gi": ("267045008", "Gastrointestinal symptom"),
        "systemic": ("404640003", "Dizziness"),
    }

    def build_screening_bundle(self, screening: Any, patient_id: str, patient_name: Optional[str],
                               recorded: Optional[str], answers: Optional[Dict[str, Any]] = None,
                               subject: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """환자가 문진에서 답한 기저 알레르기 질환·증상을 FHIR 로 남긴다.

        - 동반 알레르기 질환 → Condition (환자 보고이므로 verificationStatus=provisional)
          · 아나필락시스는 '병력'이므로 clinicalStatus=resolved
        - 증상 부위 → Observation(category=survey, valueBoolean=true)
        - 문진 전체(약·계절·악화 월·반려동물·거주지·자유 기재·항원별 감별 문항) → QuestionnaireResponse
        """
        from services.screening_service import (
            DISEASE_LABELS_KO, ORGAN_SYSTEM_LABELS_KO, MEDICATION_LABELS_KO)
        subject = dict(subject) if subject else self._patient_ref(self._patient_id(patient_id), name=patient_name)
        entries: List[Dict[str, Any]] = []
        cond_cat = [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-category",
                                 "code": "problem-list-item", "display": "Problem List Item"}]}]
        for d in (getattr(screening, "allergic_diseases", None) or []):
            if d == "none":
                continue
            code = self.DISEASE_SCT.get(d)
            status = "resolved" if d == "anaphylaxis" else "active"
            cond = {
                "resourceType": "Condition", "id": f"condition-{uuid4().hex[:8]}",
                "clinicalStatus": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": status}]},
                "verificationStatus": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                    "code": "provisional", "display": "Provisional"}]},
                "category": cond_cat,
                "code": {"coding": ([{"system": self.SCT, "code": code[0], "display": code[1]}] if code else []),
                         "text": DISEASE_LABELS_KO.get(d, d) + (" 병력" if d == "anaphylaxis" and "병력" not in DISEASE_LABELS_KO.get(d, "") else "")},
                "subject": subject,
                "note": [{"text": "환자 문진에서 보고한 기저 알레르기 질환(의료진 확인 전)"}],
            }
            if recorded:
                cond["recordedDate"] = recorded
            entries.append({"resource": cond})
        other = (getattr(screening, "disease_other", None) or "").strip()
        if other:
            entries.append({"resource": {
                "resourceType": "Condition", "id": f"condition-{uuid4().hex[:8]}",
                "verificationStatus": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status", "code": "provisional"}]},
                "category": cond_cat, "code": {"text": other}, "subject": subject,
                "note": [{"text": "환자 자유 기재"}]}})

        severity = getattr(screening, "symptom_severity", None)
        survey_cat = [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                   "code": "survey", "display": "Survey"}]}]
        for o in (getattr(screening, "organ_systems", None) or []):
            code = self.SYMPTOM_SCT.get(o)
            obs = {
                "resourceType": "Observation", "id": f"obs-symptom-{uuid4().hex[:8]}",
                "status": "final", "category": survey_cat,
                "code": {"coding": ([{"system": self.SCT, "code": code[0], "display": code[1]}] if code else []),
                         "text": ORGAN_SYSTEM_LABELS_KO.get(o, o)},
                "subject": subject, "valueBoolean": True,
                "note": [{"text": "환자 문진에서 보고한 알레르기 증상 부위"
                                  + (f" · 본인 평가 중증도: {severity}" if severity else "")}],
            }
            if recorded:
                obs["effectiveDateTime"] = recorded
            entries.append({"resource": obs})

        entries.append({"resource": self._screening_questionnaire_response(
            screening, subject, recorded, answers, DISEASE_LABELS_KO, ORGAN_SYSTEM_LABELS_KO,
            MEDICATION_LABELS_KO)})
        return {"resourceType": "Bundle", "id": f"bundle-screening-{uuid4().hex[:8]}",
                "type": "collection", "entry": entries}

    @staticmethod
    def _screening_questionnaire_response(screening, subject, recorded, answers,
                                          dis_ko, org_ko, med_ko) -> Dict[str, Any]:
        def item(link, text, values):
            vals = [v for v in (values if isinstance(values, list) else [values]) if v not in (None, "", [])]
            if not vals:
                return None
            ans = []
            for v in vals:
                if isinstance(v, bool):
                    ans.append({"valueBoolean": v})
                elif isinstance(v, int) and not isinstance(v, bool):
                    ans.append({"valueInteger": v})
                else:
                    ans.append({"valueString": str(v)})
            return {"linkId": link, "text": text, "answer": ans}

        g = lambda k: getattr(screening, k, None)  # noqa: E731
        sp = g("season_pattern")
        items = [
            item("allergic_diseases", "기저 알레르기 질환",
                 [dis_ko.get(d, d) for d in (g("allergic_diseases") or []) if d != "none"]),
            item("disease_other", "기타 질환", g("disease_other")),
            item("current_medications", "복용 중인 약",
                 [med_ko.get(m, m) for m in (g("current_medications") or []) if m != "none"]),
            item("antihistamine_recent", "최근 5-7일 내 항히스타민제 복용", g("antihistamine_recent")),
            item("symptom_present", "현재 알레르기 증상", g("symptom_present")),
            item("organ_systems", "증상 부위", [org_ko.get(o, o) for o in (g("organ_systems") or [])]),
            item("symptom_severity", "증상 정도(본인 평가)", g("symptom_severity")),
            item("season_pattern", "증상 계절 패턴", getattr(sp, "value", sp)),
            item("worse_months", "증상 악화 월", list(g("worse_months") or [])),
            item("perennial_symptom", "연중 지속 증상", g("perennial_symptom")),
            item("triggers_free_text", "스스로 느끼는 유발요인", g("triggers_free_text")),
            item("oral_allergy_syndrome", "과일·채소 섭취 시 입·목 가려움(OAS)", g("oral_allergy_syndrome")),
            item("oas_foods", "OAS 유발 음식", list(g("oas_foods") or [])),
            item("food_systemic_reaction", "음식 섭취 후 전신 반응", g("food_systemic_reaction")),
            item("food_reaction_foods", "전신 반응 유발 음식", list(g("food_reaction_foods") or [])),
            item("pets", "반려동물", [p for p in (g("pets") or []) if p != "none"]),
            item("pets_other", "기타 반려동물", g("pets_other")),
            item("residence_country", "거주 국가", g("residence_country")),
            item("residence_region", "거주 지역", g("residence_region")),
            item("residence_postal_code", "우편번호", g("residence_postal_code")),
        ]
        # 항원별 증상 감별 문항 응답 — 문항 id 그대로 남긴다(질문지는 입력으로부터 결정론적으로 재생성된다)
        # '_' 로 시작하는 키는 문항 답이 아니라 정리 과정이 남긴 예약 키다(예: '_unresolved_risk' — 버린 답의 심한 반응
        # 기록, dict 목록). 답으로 싣지 않는다 — 그 위험은 AllergyIntolerance 의 위험도·메모로 따로 남긴다.
        for qid, v in (answers or {}).items():
            if str(qid).startswith("_"):
                continue
            items.append(item(f"allergen-q/{qid}", None, v if isinstance(v, list) else [v]))
        qr = {
            "resourceType": "QuestionnaireResponse", "id": f"qr-screening-{uuid4().hex[:8]}",
            "status": "completed", "subject": subject,
            "item": [i for i in items if i],
        }
        for i in qr["item"]:
            if i.get("text") is None:
                i.pop("text")
        if recorded:
            qr["authored"] = recorded
        return qr

    def bundle_to_dict(self, bundle: Dict[str, Any]) -> Dict[str, Any]:
        """
        FHIR Bundle을 딕셔너리로 변환 (이미 딕셔너리이므로 그대로 반환)
        
        Args:
            bundle: FHIR Bundle 딕셔너리
            
        Returns:
            딕셔너리 형태의 Bundle
        """
        return bundle
    
    def validate_fhir_resource(self, resource: Dict[str, Any]) -> Dict[str, Any]:
        """
        FHIR 리소스 유효성 검증
        
        Args:
            resource: FHIR 리소스 딕셔너리
            
        Returns:
            검증 결과 딕셔너리
        """
        try:
            issues = []
            warnings = []
            
            # 필수 필드 확인
            if not resource.get('resourceType'):
                issues.append("resourceType이 없습니다")
            
            if not resource.get('id'):
                warnings.append("id가 없습니다")
            
            # Observation 특정 검증
            if resource.get('resourceType') == 'Observation':
                if not resource.get('status'):
                    issues.append("Observation status가 없습니다")
                if not resource.get('code'):
                    issues.append("Observation code가 없습니다")
                if not resource.get('subject'):
                    warnings.append("Observation subject가 없습니다")
            
            # AllergyIntolerance 특정 검증
            elif resource.get('resourceType') == 'AllergyIntolerance':
                if not resource.get('clinicalStatus'):
                    issues.append("AllergyIntolerance clinicalStatus가 없습니다")
                if not resource.get('verificationStatus'):
                    issues.append("AllergyIntolerance verificationStatus가 없습니다")
                if not resource.get('patient'):
                    issues.append("AllergyIntolerance patient가 없습니다")
            
            return {
                "valid": len(issues) == 0,
                "issues": issues,
                "warnings": warnings
            }
            
        except Exception as e:
            logger.error(f"FHIR 리소스 검증 실패: {e}")
            return {
                "valid": False,
                "issues": [str(e)],
                "warnings": []
            }


# 싱글톤 인스턴스
_fhir_service: Optional[FHIRService] = None


def get_fhir_service() -> FHIRService:
    """FHIR 서비스 싱글톤 인스턴스 반환"""
    global _fhir_service
    if _fhir_service is None:
        _fhir_service = FHIRService()
    return _fhir_service