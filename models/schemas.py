"""
Pydantic Models and Schemas
데이터 검증 및 직렬화를 위한 모델 정의
"""

import re
from typing import List, Optional, Dict, Any, Literal, Union
from datetime import datetime, date
from pydantic import BaseModel, Field, model_validator, validator
from enum import Enum


# ============= Enums =============

class TestType(str, Enum):
    """검사 종류"""
    SPT = "SPT"       # 피부단자검사 (Skin Prick Test), 팽진 크기 mm
    MAST = "MAST"     # 다중 알레르겐 동시검사, 특이 IgE (class / kU/L)
    UNICAP = "UniCAP"  # ImmunoCAP 정량 특이 IgE (kU/L), MAST 와 동일하게 해석


class InterpretationType(str, Enum):
    """검사 결과 판정"""
    POSITIVE = "Positive"
    NEGATIVE = "Negative"
    EQUIVOCAL = "Equivocal"
    UNKNOWN = "Unknown"


class AllergenCategory(str, Enum):
    """알레르겐 카테고리"""
    MITE = "Mite"
    POLLEN = "Pollen"
    MOLD = "Mold"
    ANIMAL = "Animal"
    INSECT = "Insect"
    FOOD = "Food"
    CONTROL = "Control"
    MIXTURE = "Mixture"
    OTHER = "Other"


class AllergenSubcategory(str, Enum):
    """알레르겐 서브카테고리"""
    TREE = "Tree"
    GRASS = "Grass"
    WEED = "Weed"
    INDOOR = "Indoor"
    OUTDOOR = "Outdoor"
    COCKROACH = "Cockroach"
    HOUSE_DUST_MITE = "House dust mite"
    TREE_POLLEN_MIX = "Tree pollen mix"
    MOLD_MIX = "Mold mix"


class ExposureStatus(str, Enum):
    """노출 후 증상 상태"""
    SYMPTOMATIC = "symptomatic"       # 증상 있음
    ASYMPTOMATIC = "asymptomatic"     # 노출되었지만 증상 없음
    UNKNOWN_EXPOSURE = "unknown_exposure"  # 노출 경험 없음


# ============= OCR Models =============

class PatientInfo(BaseModel):
    """환자 정보"""
    name: Optional[str] = Field(None, description="환자 이름")
    age: Optional[int] = Field(None, description="환자 나이")
    gender: Optional[Literal["M", "F", "남", "여"]] = Field(None, description="환자 성별")
    test_date: Optional[str] = Field(None, description="검사 날짜 (YYYY-MM-DD)")
    # 검사 기관/보고 정보 (HL7 FHIR performer/Organization 매핑용)
    facility: Optional[str] = Field(None, description="검사 시행 기관/병원/검사실 이름")
    ordering_provider: Optional[str] = Field(None, description="의뢰 의사/의뢰기관")
    report_date: Optional[str] = Field(None, description="보고서 발행일 (YYYY-MM-DD)")
    patient_id_external: Optional[str] = Field(None, description="검사지에 인쇄된 환자/차트 번호")
    histamine_mean_mm: Optional[float] = Field(None, description="SPT 히스타민 대조 평균값")
    negative_control_mean_mm: Optional[float] = Field(None, description="SPT 음성 대조 평균값")
    
    @validator('test_date')
    def validate_date_format(cls, v):
        if v:
            try:
                datetime.strptime(v, "%Y-%m-%d")
            except ValueError:
                # 다른 형식 시도
                for fmt in ["%Y/%m/%d", "%Y.%m.%d", "%Y년%m월%d일"]:
                    try:
                        dt = datetime.strptime(v.replace("년", "").replace("월", "").replace("일", ""), "%Y%m%d")
                        return dt.strftime("%Y-%m-%d")
                    except:
                        pass
        return v


class AllergenResult(BaseModel):
    """개별 알레르겐 검사 결과"""
    index: int = Field(..., description="순서 번호")
    raw_text: str = Field(..., description="원본 OCR 텍스트")
    allergen_name: str = Field(..., description="알레르겐 이름")
    korean_name: Optional[str] = Field(None, description="한국어 이름")
    
    # SPT 관련 필드
    size_text: Optional[str] = Field(None, description="SPT 크기 (예: '3x4')")
    mean_mm: Optional[float] = Field(None, description="SPT 평균 직경 (mm, 팽진 평균)")
    wheal_major_mm: Optional[float] = Field(None, description="SPT 팽진 장축(major axis, mm)")
    wheal_minor_mm: Optional[float] = Field(None, description="SPT 팽진 단축(minor axis, mm)")
    ah_ratio: Optional[float] = Field(None, description="SPT A/H 비(알러젠팽진/히스타민팽진)")
    
    # MAST 관련 필드
    value: Optional[float] = Field(None, description="MAST/UniCAP 수치")
    value_text: Optional[str] = Field(None, description="수치가 숫자가 아닐 때 원문(예: '<0.35', 'N/A', 'undetectable') — FHIR comparator/dataAbsentReason 근거")
    unit: Optional[str] = Field(None, description="단위 (mm, kU/L, IU/mL)")
    class_value: Optional[Union[int, str]] = Field(None, description="Class 값 (0-6, P, N)", alias="class")

    # 공통 필드
    # category/subcategory 는 OCR·매핑·KB·프론트에서 다양한 표기(대문자 enum, 소문자
    # 정규화값 'pollen_tree' 등)로 들어오므로 관대하게 문자열로 받는다(다운스트림에서 normalize).
    category: Optional[str] = None
    subcategory: Optional[str] = None
    interpretation: Optional[InterpretationType] = None
    confidence: float = Field(1.0, description="OCR 신뢰도 (0-1)")
    note: Optional[str] = Field(None, description="추가 메모")
    # OCR 검증(services/ocr_validation.py) — 값을 고치지 않고 의심 표시만 단다. 확인 화면에서 강조된다.
    printed_no: Optional[str] = Field(None, description="결과지에 인쇄된 행 번호(빠진 행 탐지용)")
    value_raw: Optional[str] = Field(None, description="수치 칸을 인쇄된 그대로 옮긴 문자열('.48' 등)")
    value_raw_conflict: bool = Field(False, description="인쇄 문자열과 모델이 준 숫자가 달라 인쇄 문자열을 택함")
    review_flags: List[str] = Field(default_factory=list, description="검증 규칙이 단 의심 표시 코드")

    class Config:
        populate_by_name = True  # 'class' alias 와 'class_value' 필드명 모두 허용

    @model_validator(mode="after")
    def _unit_from_value_cell(self):
        """단위 칸이 비었으면 수치 칸에 함께 찍힌 농도 단위('>100 (IU/L)'·'<0.35 [IU]/mL')를 쓴다.

        단위 칸이 비었다고 kU/L 로 보면 '>100 IU/L'(= 0.1 kU/L 초과)가 100 kU/L 초과(양성)가 된다(2026-12-12 5차 검토).
        단위 칸에 값이 있으면 그 값을 둔다 — 확인 화면에서 사용자가 고친 단위를 옛 표기로 되돌리지 않는다(6차 검토).
        판독 직후의 행은 OCR 파서가 수치 칸의 단위를 단위 칸에 먼저 옮겨 둔다.
        """
        if not (self.unit or "").strip():
            printed = bound_unit(self.value_text)
            if printed:
                self.unit = printed
        return self


class OCRResult(BaseModel):
    """OCR 추출 결과"""
    test_type: TestType
    patient: PatientInfo
    results: List[AllergenResult]
    metadata: Optional[Dict[str, Any]] = None
    
    class Config:
        populate_by_name = True  # alias 사용 허용


# ============= FHIR Models =============

class FHIRCoding(BaseModel):
    """FHIR Coding 요소"""
    system: Optional[str] = None
    code: Optional[str] = None
    display: Optional[str] = None


class FHIRCodeableConcept(BaseModel):
    """FHIR CodeableConcept"""
    coding: Optional[List[FHIRCoding]] = None
    text: Optional[str] = None


class FHIRReference(BaseModel):
    """FHIR Reference"""
    reference: str
    display: Optional[str] = None


class FHIRObservation(BaseModel):
    """FHIR Observation 리소스 (간소화)"""
    resourceType: Literal["Observation"] = "Observation"
    id: str
    status: Literal["final"] = "final"
    code: FHIRCodeableConcept
    subject: FHIRReference
    effectiveDateTime: Optional[str] = None
    valueQuantity: Optional[Dict[str, Any]] = None
    interpretation: Optional[List[FHIRCodeableConcept]] = None
    component: Optional[List[Dict[str, Any]]] = None


class FHIRAllergyIntolerance(BaseModel):
    """FHIR AllergyIntolerance 리소스 (간소화)"""
    resourceType: Literal["AllergyIntolerance"] = "AllergyIntolerance"
    id: str
    clinicalStatus: FHIRCodeableConcept
    verificationStatus: FHIRCodeableConcept
    type: Optional[Literal["allergy", "intolerance"]] = "allergy"
    category: Optional[List[str]] = None
    criticality: Optional[str] = None
    code: FHIRCodeableConcept
    patient: FHIRReference
    recordedDate: Optional[str] = None
    reaction: Optional[List[Dict[str, Any]]] = None


class FHIRBundle(BaseModel):
    """FHIR Bundle"""
    resourceType: Literal["Bundle"] = "Bundle"
    type: Literal["collection"] = "collection"
    entry: List[Dict[str, Any]]


# ============= Chatbot Models =============

class SymptomFeedback(BaseModel):
    """증상 피드백 결과"""
    patient_id: str
    test_date: str
    patient_name: Optional[str] = None
    patient_age: Optional[int] = None
    patient_gender: Optional[str] = None
    exposure_feedback: Dict[str, List[str]]  # symptomatic, asymptomatic, unknown_exposure


class ChatMessage(BaseModel):
    """채팅 메시지"""
    role: Literal["system", "assistant", "user"]
    content: str
    timestamp: Optional[datetime] = Field(default_factory=datetime.now)


class ChatSession(BaseModel):
    """채팅 세션"""
    session_id: str
    patient_id: str
    messages: List[ChatMessage] = []
    symptom_feedback: Optional[SymptomFeedback] = None
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)


# ============= Report Models =============

class AllergyManagementSection(BaseModel):
    """리포트 섹션"""
    title: str
    content: List[str]
    icon: Optional[str] = None


class AllergyManagementReport(BaseModel):
    """알레르기 관리 리포트"""
    patient_name: str
    patient_age: Optional[int] = None
    patient_gender: Optional[str] = None
    test_date: str
    key_allergens: List[str]
    sections: List[AllergyManagementSection]
    markdown_content: Optional[str] = None
    pdf_path: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.now)


# ============= Allergen Mapping Models =============

class AllergenMapping(BaseModel):
    """알레르겐 매핑 정보"""
    canonical_name: str
    korean_name: str
    aliases: List[str] = []
    ocr_aliases: List[str] = []
    category: str
    subcategory: Optional[str] = None
    snomed: Optional[str] = None


class AllergenDatabase(BaseModel):
    """알레르겐 데이터베이스"""
    version: str
    locale: str
    global_rules: Dict[str, Any]
    entries: List[AllergenMapping]


# ============= Screening & Clinical Relevance Models =============

class ClinicalRelevance(str, Enum):
    """알레르겐의 임상적 의미 판정
    - CLINICALLY_RELEVANT: 감작 + 노출 시 실제 증상 유발 → 진짜 알레르기
    - SENSITIZED_ONLY: 감작은 되어 있으나 노출에도 증상 없음 → 임상적으로 무의미
    - INDETERMINATE: 노출 경험/증상 정보가 불충분하여 판정 보류
    - CLINICIAN_REVIEW: 약물 항원 — 이 앱이 판정하지 않는다('진료 확인 필요').
      약물 특이 IgE 양성은 반응 병력이 있어도 그것만으로 약물 알레르기라고 하지 않고, 반응이 없었어도
      '써도 된다'고 하지 않는다. 그 약을 피할지·다시 쓸지는 진료에서 정한다.
      API 의 `relevance` 필드는 기존 소비자가 아는 세 값만 내보내므로 이 값은 'indeterminate' 로 나가고,
      새 필드 `verdict` 에 'clinician_review' 로 실린다(public_relevance 참고).
    - NOT_ASSESSED: 아직 평가하지 않음
    """
    CLINICALLY_RELEVANT = "clinically_relevant"
    SENSITIZED_ONLY = "sensitized_only"
    INDETERMINATE = "indeterminate"
    CLINICIAN_REVIEW = "clinician_review"
    NOT_ASSESSED = "not_assessed"


# 판정별 표시 이름 — 리포트·카드뉴스·상담·FHIR note·API(verdict_label_ko)가 같은 글자를 쓴다.
CLINICIAN_REVIEW_LABEL_KO = "진료 확인 필요"


def public_relevance(relevance) -> str:
    """API·저장소로 나가는 `relevance` 값. 기존 소비자(화면·관리자 통계·저장된 세션)가 아는 값만 쓴다:
    '진료 확인 필요'(약물)는 확정도 무혐의도 아닌 'indeterminate' 로 내보내고, 정확한 판정은 `verdict` 로 준다."""
    value = getattr(relevance, "value", relevance) or "not_assessed"
    return "indeterminate" if value == ClinicalRelevance.CLINICIAN_REVIEW.value else value


class SymptomSeasonPattern(str, Enum):
    """증상의 계절 패턴"""
    PERENNIAL = "perennial"   # 연중
    SEASONAL = "seasonal"     # 계절성
    BOTH = "both"             # 연중 + 계절 악화
    NONE = "none"             # 뚜렷한 패턴 없음/무증상


# 표준 코드 목록 (UI 및 검증용)
ALLERGIC_DISEASE_OPTIONS = [
    "allergic_rhinitis",       # 알레르기 비염
    "asthma",                  # 천식
    "atopic_dermatitis",       # 아토피 피부염
    "allergic_conjunctivitis", # 알레르기 결막염
    "chronic_urticaria",       # 만성 두드러기
    "food_allergy",            # 음식 알레르기
    "anaphylaxis",             # 아나필락시스 병력
    "drug_allergy",            # 약물 알레르기
    "sinusitis",               # 부비동염
    "none",                    # 없음
]

MEDICATION_OPTIONS = [
    "antihistamine",     # 항히스타민제 (검사 전 5-7일 중단 필요)
    "nasal_steroid",     # 비강 스테로이드
    "inhaled_steroid",   # 흡입 스테로이드
    "leukotriene",       # 류코트리엔 조절제
    "systemic_steroid",  # 전신 스테로이드
    "immunotherapy",     # 면역치료(SCIT/SLIT)
    "biologics",         # 생물학적 제제
    "decongestant",      # 충혈완화제
    "none",              # 복용 안 함
]

ORGAN_SYSTEM_OPTIONS = [
    "nasal",         # 코 (재채기/콧물/코막힘)
    "ocular",        # 눈 (가려움/충혈/눈물)
    "lower_airway",  # 하기도 (기침/천명/호흡곤란)
    "skin",          # 피부 (두드러기/가려움/습진)
    "gi",            # 소화기 (복통/설사/구토)
    "systemic",      # 전신 (아나필락시스/어지럼)
]


class ScreeningProfile(BaseModel):
    """검사 전/기저 스크리닝 정보 (알레르기 질환력, 약제, 증상 패턴)"""
    # 기저 알레르기 질환
    allergic_diseases: List[str] = Field(default_factory=list)
    disease_other: Optional[str] = None
    # 약제 사용 (SPT 해석에 영향)
    current_medications: List[str] = Field(default_factory=list)
    medication_note: Optional[str] = None
    antihistamine_recent: Optional[bool] = Field(
        None, description="최근 5-7일 내 항히스타민제 복용 여부 (SPT 위음성 가능)"
    )
    # 증상 특성
    symptom_present: bool = Field(True, description="현재 알레르기 증상 유무")
    season_pattern: SymptomSeasonPattern = SymptomSeasonPattern.NONE
    worse_months: List[int] = Field(default_factory=list, description="증상 악화 월 (1-12)")
    organ_systems: List[str] = Field(default_factory=list)
    symptom_severity: Optional[str] = Field(None, description="mild/moderate/severe")
    perennial_symptom: Optional[bool] = Field(None, description="연중 지속 증상 여부")
    triggers_free_text: Optional[str] = Field(None, description="스스로 인지한 유발요인")
    # 음식/구강 알레르기 스크리닝
    oral_allergy_syndrome: Optional[bool] = Field(
        None, description="과일·채소·견과 섭취 시 입·입술·목 가려움/부종 (구강알레르기증후군, OAS)"
    )
    oas_foods: List[str] = Field(default_factory=list, description="OAS 유발 음식(자유 기재)")
    food_systemic_reaction: Optional[bool] = Field(
        None, description="특정 음식 섭취 후 두드러기·호흡곤란·복통 등 전신 반응"
    )
    food_reaction_foods: List[str] = Field(default_factory=list, description="전신 반응 유발 음식")
    # 반려동물 사육 여부 (동물 알러젠 노출 판정에 활용)
    # 거주 지역 — 꽃가루 시기는 지역을 탄다. 미국처럼 넓은 나라는 같은 수목 시즌이
    # 남동부 1월, 알래스카 4월로 석 달까지 차이 난다. 없으면 기존 전국 기본값을 쓴다.
    residence_country: Optional[str] = Field(None, description="거주 국가 코드 (KR/US/CN)")
    residence_region: Optional[str] = Field(None, description="지역 코드 또는 미국 주 코드 (예: TX)")
    residence_postal_code: Optional[str] = Field(None, description="우편번호(미국 ZIP, 선택)")
    residence_lat: Optional[float] = Field(None, description="실시간 예보용 위도(선택)")
    residence_lon: Optional[float] = Field(None, description="실시간 예보용 경도(선택)")

    pets: List[str] = Field(default_factory=list, description="키우는 동물 코드 (cat/dog/other)")
    pets_other: Optional[str] = Field(None, description="기타 반려동물(주관식)")
    notes: Optional[str] = None

    @validator('worse_months', each_item=True)
    def _valid_month(cls, v):
        if v < 1 or v > 12:
            raise ValueError("월은 1-12 사이여야 합니다")
        return v


class AllergenAssessment(BaseModel):
    """개별 양성 알레르겐에 대한 임상적 의미 평가"""
    allergen_name: str
    korean_name: Optional[str] = None
    category: Optional[str] = None
    # 검사 수치
    test_value: Optional[float] = None
    test_unit: Optional[str] = None
    class_value: Optional[Union[int, str]] = None
    strength: Optional[str] = Field(None, description="weak/moderate/strong 감작 강도")
    # 지식베이스 backdata
    kb: Optional[Dict[str, Any]] = Field(None, description="알레르겐 지식베이스 항목")
    # 감별 질문 응답 (probe_id -> yes/no/unsure)
    answers: Dict[str, str] = Field(default_factory=dict)
    # 자동 계산: 알레르겐 시즌과 환자 악화 시즌의 겹침
    season_overlap: Optional[bool] = None
    # 구강알레르기증후군(OAS): 이 알러젠과 교차반응으로 환자가 증상을 보고한 음식(한글명)
    oas_foods: List[str] = Field(default_factory=list)
    # 성분(component) 교차반응 — 증상 확인됨(confirmed): 문진에서 반응 보고한 교차 음식(한글명)
    crossreact_confirmed: List[str] = Field(default_factory=list)
    # 성분(component) 교차반응 — 가능성(risk-only): 공유 성분 후보이나 증상 미확인(한글명)
    crossreact_risk: List[str] = Field(default_factory=list)
    # 교차반응 증상 범위: oral(입·목 국소)/systemic(전신)/anaphylaxis — 문진에서 직접 확인
    crossreact_severity: Optional[str] = None
    # 문진에서 보고된 실제 증상(노출 시 발현) — FHIR reaction.manifestation.text 로 사용
    reported_symptoms: List[str] = Field(default_factory=list)
    # 문진에서 확인된 증상의 부위(ORGAN_SYSTEM_OPTIONS 코드). None = 부위를 따로 묻지 않았다(항원군의 기본 부위로
    # 본다), [] = 물었고 해당 부위가 없다(입·목 증상만 등). '주증상별 안내'가 이 값으로 알러젠을 잇는다.
    symptom_sites: Optional[List[str]] = None
    # 판정을 미룬 항목에서, 이 항원에 해당하는 문진 문항 가운데 아직 답이 없거나 '잘 모르겠어요'인 것의 제목.
    # None = 적응형 문진을 거치지 않았다(예전 3문항 경로). 리포트의 '확인 포인트'는 이 목록에서만 나온다 —
    # 이미 답한 것을 다시 묻지 않는다.
    open_questions_ko: Optional[List[str]] = None
    # 같은 임상 그룹(집먼지진드기 두 종 등)에서 이번에 양성으로 나온 항원 수. None = 세지 않았다.
    clinical_group_count: Optional[int] = None
    # 증상 중증도: none/mild/moderate/severe/anaphylaxis — FHIR reaction.severity·criticality 로 사용
    severity: Optional[str] = None
    # 판정
    relevance: ClinicalRelevance = ClinicalRelevance.NOT_ASSESSED
    rationale_ko: Optional[str] = None


class TestedNegative(BaseModel):
    """검사했지만 양성이 아닌 항원.

    '음성'과 '검사 안 함'은 전혀 다른 정보다. 양성만 남기면 챗봇·리포트가 음성 항원을
    '검사 결과에 없다'로 오해한다(예: 개 sIgE 0 인데 '강아지 검사는 안 했다'고 답함).
    """
    allergen_name: str
    korean_name: Optional[str] = None
    category: Optional[str] = None
    # negative: 음성 / equivocal: 경계(SPT 2-3mm 등) / unknown: 값을 못 읽음
    status: str = "negative"
    test_value: Optional[float] = None
    value_text: Optional[str] = None
    test_unit: Optional[str] = None
    class_value: Optional[Union[int, str]] = None
    size_text: Optional[str] = None


class TestControl(BaseModel):
    """검사 대조(양성: 히스타민 / 음성: 생리식염수). 알러젠이 아니다 —
    판정(assessments)에도 '검사한 음성 항원'(tested_negatives)에도 넣지 않는다."""
    # positive / negative / unspecified('Control' 처럼 어느 쪽인지 알 수 없는 표기)
    kind: str
    name: str                      # 결과지·입력에 적힌 이름(행이 아니라 환자 정보 칸에서 왔으면 표준 이름)
    korean_name: Optional[str] = None
    value: Optional[float] = None  # SPT 팽진 평균(mm) 또는 MAST 수치
    unit: Optional[str] = None
    class_value: Optional[Union[int, str]] = None
    size_text: Optional[str] = None
    # 같은 검사의 판정 기준으로 본 반응: positive / negative / equivocal / unknown
    status: str = "unknown"


class RelevanceAssessmentResult(BaseModel):
    """전체 양성 알레르겐 감별 결과"""
    patient_name: Optional[str] = None
    test_date: Optional[str] = None
    # 검사 종류(MAST/UNICAP/SPT). 피부반응검사에만 해당하는 주의(항히스타민제 위음성)를 가리는 데 쓴다.
    test_type: Optional[TestType] = None
    assessments: List[AllergenAssessment] = Field(default_factory=list)
    # 검사했지만 양성이 아닌 항원 — 음성도 결과다
    tested_negatives: List[TestedNegative] = Field(default_factory=list)
    # 검사 대조 값과, 그것으로 본 검사 해석 가능 여부(RelevanceService.control_check)
    controls: List[TestControl] = Field(default_factory=list)
    control_check: Optional[Dict[str, Any]] = None
    created_at: datetime = Field(default_factory=datetime.now)

    def by_relevance(self, relevance: ClinicalRelevance) -> List[AllergenAssessment]:
        return [a for a in self.assessments if a.relevance == relevance]


# ============= Processing Status Models =============

class ProcessingStep(str, Enum):
    """처리 단계"""
    UPLOAD = "upload"
    OCR = "ocr"
    PATIENT_INFO = "patient_info"
    SYMPTOM_FEEDBACK = "symptom_feedback"
    FHIR_OBSERVATION = "fhir_observation"
    FHIR_ALLERGY = "fhir_allergy"
    REPORT_GENERATION = "report_generation"
    COMPLETED = "completed"


class ProcessingStatus(BaseModel):
    """처리 상태"""
    current_step: ProcessingStep
    completed_steps: List[ProcessingStep] = []
    errors: List[str] = []
    warnings: List[str] = []
    progress: float = Field(0.0, ge=0.0, le=100.0)
    message: str = ""


class ProcessingResult(BaseModel):
    """전체 처리 결과"""
    session_id: str
    status: ProcessingStatus
    ocr_result: Optional[OCRResult] = None
    patient_info: Optional[PatientInfo] = None
    symptom_feedback: Optional[SymptomFeedback] = None
    fhir_observations: Optional[FHIRBundle] = None
    fhir_allergy_intolerances: Optional[FHIRBundle] = None
    report: Optional[AllergyManagementReport] = None
    created_at: datetime = Field(default_factory=datetime.now)
    completed_at: Optional[datetime] = None


# ============= Validation Utilities =============

def validate_allergen_name(name: str, allergen_db: AllergenDatabase) -> Optional[AllergenMapping]:
    """알레르겐 이름 검증 및 매핑"""
    name_lower = name.lower().strip()
    
    for entry in allergen_db.entries:
        # 정확한 매칭
        if entry.canonical_name.lower() == name_lower:
            return entry
        if entry.korean_name == name:
            return entry
        
        # Alias 매칭
        for alias in entry.aliases + entry.ocr_aliases:
            if alias.lower() == name_lower:
                return entry
    
    return None


def normalize_class_token(value) -> Optional[int]:
    """검사 class 표기를 0-6 정수로 정규화한다. 못 읽으면 None.

    나라마다 표기가 다르다. 한국 결과지는 숫자(0-6)를 쓰지만, 중국 면역블롯
    보고서(敏筛 등)는 '+' 개수로 등급을 나타내고 '3级' 처럼 급수를 붙이며,
    영어 보고서는 'Class 3' 로 쓴다. 숫자만 받으면 중국어 양성 결과가 등급 없음으로
    떨어져 음성처럼 취급된다.

    받는 표기: 3 · '3' · '3.0' · 'Class 3' · '3급' · '3级' · '+++' · 'Ⅲ' · '阴性'(0)
    """
    if value is None:
        return None
    token = str(value).strip()
    if not token:
        return None

    # 음성 판정어를 등급 칸에 적는 결과지·모델이 있다(중국 면역블롯 '阴性' = 0급).
    # 예전에는 None 이 되어 등급이 비었다 — 판정은 음성으로 남았지만 class 가 사라졌다.
    # 양성 판정어(阳性·양성)는 등급을 알 수 없으므로 None 그대로 둔다.
    if token.lower() in ("阴性", "陰性", "음성", "negative", "neg", "-"):
        return 0

    # '+' 개수 = 등급 (중국 면역블롯 관행: + 는 1급, ++ 는 2급 …)
    plus = token.replace(" ", "")
    if plus and set(plus) == {"+"}:
        return min(len(plus), 6)

    # 로마 숫자 등급
    roman = {"0": 0, "Ⅰ": 1, "Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6,
             "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
    up = token.upper()
    if up in roman:
        return roman[up]

    # 음수 표기('-1', '−2.5')는 등급이 아니다 — 부호를 떼고 1급으로 읽으면 음성 칸의 표시가 양성이 된다
    # 범위 표기('1-2', '0 - 1')는 숫자 뒤의 이음표라 여기 걸리지 않는다. 'Class -1' 처럼 말 뒤에 띄어 쓴 음수는 걸린다.
    if re.search(r"(?:^|[^\d\s]\s+)[-−–‐－﹣]\s*\d", token):
        return None

    # 'Class 3' · '3급' · '3级' · 'grade 3' 처럼 숫자를 감싼 표기
    m = re.search(r"(\d+(?:\.\d+)?)", token)
    if m:
        try:
            n = int(float(m.group(1)))
            return n if 0 <= n <= 6 else None
        except (ValueError, TypeError):
            return None
    return None


# 비교 연산자가 붙은 수치 표기('<0.35', '>100', '≥100', '≤0.35'). OCR·판정·FHIR 이 같은 파서를 쓴다.
_BOUND_OPS = {"<": "<", ">": ">", "<=": "<=", ">=": ">=", "≤": "<=", "≥": ">=", "＜": "<", "＞": ">",
              "≦": "<=", "≧": ">="}
# 숫자 뒤에는 단위만 온다. 지수 표기('>1e-3')는 가수만 읽으면 값이 1000배 달라지므로 받지 않는다(None → 확인 필요).
# 뒤에는 단위만 온다 — 아무 글자나 받으면 '>100 invalid' 가 100 초과(양성)로 읽힌다(2026-12-12 3차 검토).
# 분자의 대괄호('[IU]/mL'·'k[IU]/L' — 이 프로젝트가 FHIR 에 쓰는 UCUM 표기)도 받는다. 빼면 '<0.35 [IU]/mL' 이
# 구간으로 읽히지 않아 0.35(양성)로 남는다(2026-12-12 4차 검토).
_BOUND_UNIT = r"(?:[\[(]?\s*(?:k?\[?I?UA?\]?|[mnμµu]g|P?AU)\s*/\s*(?:m?l|dl|㎖|ℓ)\s*[\])]?|mm|%)"
_BOUND = re.compile(r"^\s*(<=|>=|[<>≤≥＜＞≦≧])\s*(\d*[.,]\d+|\d+)(?![eE][-+]?\d)\s*(" + _BOUND_UNIT + r")?\s*$", re.I)

_CLASS_POSITIVE_WORDS = frozenset({"p", "pos", "positive", "양성", "阳性", "陽性"})
_CLASS_NEGATIVE_WORDS = frozenset({"n", "neg", "negative", "음성", "阴性", "陰性"})


def class_polarity(class_value) -> Optional[str]:
    """결과지가 찍은 class 의 극성 — 'positive' / 'negative' / None(등급 표기가 아니다).

    숫자 등급(0-6·'Class 3'·'+++'·'Ⅲ')과 정성 판정(P/N·양성/음성·阳性/阴性)을 함께 읽는다.
    OCR 판정·검증 표시가 같은 함수를 쓴다(RelevanceService.class_polarity 와 같은 규칙).
    """
    c = normalize_class_token(class_value)
    if c is not None:
        return "positive" if c >= 1 else "negative"
    t = re.sub(r"\s+", "", str(class_value or "")).lower()
    if t in _CLASS_POSITIVE_WORDS:
        return "positive"
    if t in _CLASS_NEGATIVE_WORDS:
        return "negative"
    return None


def class_bound_conflict(class_value, value_text) -> bool:
    """class 의 극성과 '<0.35'·'>100' 같은 구간 표기가 서로 반대인가(class 3 + '<0.35', class 0 + '>100', P + '<0.35')."""
    by_class, by_bound = class_polarity(class_value), bound_status(value_text)
    return bool(by_class) and by_bound in ("positive", "negative") and by_bound != by_class

# sIgE 양성 경계(kU/L = IU/mL) — class 1 의 하한
SIGE_POSITIVE_CUTOFF = 0.35


def parse_bound(text) -> Optional[tuple]:
    """'<0.35' → ('<', 0.35), '≥100' → ('>=', 100.0). 비교 연산자 표기가 아니면 None.

    연산자를 버리지 않는다 — '>100' 은 '100 초과'이지 '측정 안 됨'이 아니고, '≤0.35' 는 '<0.35' 와 다르다.
    """
    if text is None:
        return None
    m = _BOUND.match(str(text))
    if not m:
        return None
    try:
        return _BOUND_OPS[m.group(1)], float(m.group(2).replace(",", "."))
    except (KeyError, ValueError):
        return None


def bound_unit(text) -> Optional[str]:
    """구간 표기에 함께 찍힌 농도 단위 — '>100 (IU/L)' → 'IU/L', '<0.35 [IU]/mL' → 'IU/mL'. 없으면 None.

    단위 칸이 비었을 때 이 단위를 쓴다. 버리면 '>100 (IU/L)'(= 0.1 kU/L 초과)가 기본 단위 kU/L 의 100 초과가 된다.
    """
    if text is None:
        return None
    m = _BOUND.match(str(text))
    if not m or not m.group(3) or "/" not in m.group(3):
        return None
    return re.sub(r"[\[\]()\s]", "", m.group(3))


def bound_status(text, cutoff: float = SIGE_POSITIVE_CUTOFF) -> Optional[str]:
    """비교 연산자 표기가 나타내는 구간 전체가 양성 경계의 어느 쪽인가.

    'positive'      — 구간 전체가 경계 이상 ('>100', '>=0.35')
    'negative'      — 구간 전체가 경계 미만 ('<0.35', '<=0.34')
    'indeterminate' — 구간이 경계를 걸친다 ('<1.0', '<=0.35', '>0.1') → 음성·양성으로 단정하지 않는다
    None            — 비교 연산자 표기가 아니다
    """
    b = parse_bound(text)
    if b is None:
        return None
    op, x = b
    if op in (">", ">="):
        return "positive" if x >= cutoff else "indeterminate"
    if op == "<":
        return "negative" if x <= cutoff else "indeterminate"
    return "negative" if x < cutoff else "indeterminate"      # '<=' — 경계값 자체는 양성(class 1)이다


_WHEAL = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:[x×X*✕]\s*(\d+(?:\.\d+)?))?\s*(?:mm)?\s*$")


def parse_wheal_mean(size_text) -> Optional[float]:
    """SPT 팽진 표기 → 평균 직경(mm). '5x5'·'5×5'·'5*5'·'4.5 X 3 mm' → 두 지름의 평균, '6' → 6.0.

    못 읽으면 None — 호출하는 쪽이 '빈칸'과 '읽지 못함'을 구분해야 한다.
    구분 기호마다 다르게 처리하던 곳이 있어, '5×5' 가 평균 없는 행(판정 불가)이 된 적이 있다(2026-12-12 검토).
    """
    if size_text is None:
        return None
    m = _WHEAL.match(str(size_text).replace(",", "."))
    if not m:
        return None
    a = float(m.group(1))
    return (a + float(m.group(2))) / 2 if m.group(2) is not None else a


def determine_interpretation(
    test_type: TestType,
    mean_mm: Optional[float] = None,
    class_value: Optional[Union[int, str]] = None,
    value: Optional[float] = None,
    histamine_control: Optional[float] = None,
    value_text: Optional[str] = None,
) -> InterpretationType:
    """검사 결과 해석"""
    if test_type == TestType.SPT:
        if mean_mm is None:
            return InterpretationType.UNKNOWN
        
        # SPT 양성 기준: 3mm 이상 또는 히스타민 대조의 50% 이상
        if mean_mm >= 3.0:
            return InterpretationType.POSITIVE
        elif histamine_control and mean_mm >= (histamine_control * 0.5):
            return InterpretationType.POSITIVE
        elif mean_mm >= 2.0:
            return InterpretationType.EQUIVOCAL
        else:
            return InterpretationType.NEGATIVE
    
    elif test_type in (TestType.MAST, TestType.UNICAP):
        # MAST/UniCAP 양성 기준: Class 1 이상 또는 0.35 kU/L 이상
        if class_value is not None and str(class_value).strip() != "":
            by_class = class_polarity(class_value)
            if by_class:
                # class 0 인데 '>100', class 3 인데 '<0.35' — 행이 밀렸거나 한쪽을 잘못 읽은 것이다.
                # 어느 쪽이 맞는지 여기서 정하지 않는다(확인 화면에서 원본과 대조).
                by_bound = bound_status(value_text)
                if by_bound in ("positive", "negative") and by_bound != by_class:
                    return InterpretationType.UNKNOWN
                return InterpretationType.POSITIVE if by_class == "positive" else InterpretationType.NEGATIVE

        if value is not None:
            if value >= 0.35:
                return InterpretationType.POSITIVE
            else:
                return InterpretationType.NEGATIVE

        # class·수치가 없고 '>100'·'<0.35' 같은 구간 표기만 있을 때 — 구간 전체가 한쪽일 때만 판정한다
        status = bound_status(value_text)
        if status == "positive":
            return InterpretationType.POSITIVE
        if status == "negative":
            return InterpretationType.NEGATIVE

    return InterpretationType.UNKNOWN
