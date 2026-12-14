"""astra-6.3 검토 지적(저장·번역·메일) 회귀 테스트 — SRV-01 · STORE-01 · STORE-02.

LLM·SMTP 는 전부 가짜다(실제 번역 호출·실제 메일 발송 없음). DB 는 테스트마다 임시 폴더에 만든다.
백그라운드 번역은 응답 뒤에 바로 돌지 않게 붙잡아 두었다가, 테스트가 정한 순서로 끝나게 한다
(TestClient 는 원래 응답 직후 백그라운드 작업을 끝까지 돌려서, 작업이 엇갈리는 순서를 재현할 수 없다).
"""
import copy
import hashlib
import json
import smtplib
import sqlite3

import pytest
from fastapi.testclient import TestClient

import server
from config.settings import settings
from services import admin_api
from services.store_service import get_store
from services.translation_service import TranslationService

ORIGIN = {"Origin": "http://testserver"}
PEANUT = "Peanut"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "app_db_path", tmp_path / "app.sqlite3")
    monkeypatch.setattr(settings, "i18n_db_path", tmp_path / "localized.sqlite3")
    monkeypatch.setattr(settings, "storage_enabled", True)
    monkeypatch.setattr(settings, "i18n_background", True)
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "llm_backend", "openai")
    monkeypatch.setattr(settings, "ollama_base_url", "")
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "admin_session_secret", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "session_retention_days", 0)
    admin_api.reset_login_throttle()
    return TestClient(server.app, headers=ORIGIN)


@pytest.fixture
def translate(monkeypatch):
    """내용을 그대로 두고 표식만 붙이는 번역기 — 입력이 다르면 번역 결과도 다르다."""
    monkeypatch.setattr(TranslationService, "translate_markdown", lambda self, md, lang: f"[{lang}]\n\n{md}")
    monkeypatch.setattr(TranslationService, "translate_html", lambda self, html, lang: f"<!-- {lang} -->{html}")
    monkeypatch.setattr(TranslationService, "translate_obj", lambda self, obj, lang, keys: obj)
    monkeypatch.setattr(TranslationService, "translate_text", lambda self, text, lang: f"[{lang}] {text}")
    monkeypatch.setattr(TranslationService, "translate_batch",
                        lambda self, texts, lang: [f"[{lang}] {t}" for t in texts])


@pytest.fixture
def deferred(monkeypatch):
    """/api/classify 가 등록한 백그라운드 작업을 바로 돌리지 않고 모아 둔다. 테스트가 원하는 순서로 부른다."""
    jobs = []
    monkeypatch.setattr(server.BackgroundTasks, "add_task",
                        lambda self, func, *a, **k: jobs.append(lambda: func(*a, **k)))
    return jobs


class FakeSMTP:
    sent = []
    fail = False
    during_send = None

    def __init__(self, host, port, timeout=None, **kw):
        pass

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        if FakeSMTP.during_send:
            FakeSMTP.during_send()
        if FakeSMTP.fail:
            raise smtplib.SMTPRecipientsRefused({})
        FakeSMTP.sent.append(msg["To"])

    def quit(self):
        pass


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent, FakeSMTP.fail, FakeSMTP.during_send = [], False, None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings, "smtp_from", "noreply@clinic.test")
    monkeypatch.setattr(settings, "smtp_user", "")
    monkeypatch.setattr(settings, "smtp_tls", "starttls")
    return FakeSMTP


def _login(client, monkeypatch, password="s3cret-pw"):
    monkeypatch.setattr(settings, "admin_password", password)
    r = client.post("/api/admin/login", json={"username": "admin", "password": password})
    assert r.status_code == 200, r.text


def _peanut_payload(client, positive: bool, **extra):
    """데모 검사지 + 땅콩 한 줄. positive=False 는 환자가 땅콩을 음성으로 고친 입력이다."""
    ocr = client.get("/api/ocr/demo").json()
    row = copy.deepcopy(ocr["results"][-1])
    row.update({"index": len(ocr["results"]) + 1, "allergen_name": PEANUT, "korean_name": "땅콩",
                "raw_text": "Peanut", "unit": "kU/L",
                **({"class_value": 3, "value": 5.2, "interpretation": "Positive"} if positive
                   else {"class_value": 0, "value": 0.1, "interpretation": "Negative"})})
    ocr["results"].append(row)
    return {"ocr": ocr, "answers": {}, "screening": {"allergic_diseases": ["allergic_rhinitis"]}, **extra}


def _names(assessments):
    return [a["allergen_name"] for a in assessments]


def _expected(body, lang):
    """같은 입력으로 그 언어 산출물을 직접 만든 값(가짜 번역기는 결정적이다)."""
    return server._generate_outputs(server.ClassifyRequest(**copy.deepcopy(body)), lang)


def _i18n_rows(tmp_path, session_id):
    db = sqlite3.connect(tmp_path / "localized.sqlite3")
    try:
        return db.execute("SELECT lang, status FROM localized_outputs WHERE session_id=?",
                          (session_id,)).fetchall()
    finally:
        db.close()


def _insert_orphan(tmp_path, session_id="deleted-session-id"):
    """세션은 지워졌는데 산출물만 남은 행(이 수정 전의 늦은 번역, 또는 삭제 도중 프로세스가 죽은 경우)."""
    db = sqlite3.connect(tmp_path / "localized.sqlite3")
    db.execute("INSERT INTO localized_outputs(session_id, lang, status, report_markdown, assessments_json,"
               " created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
               (session_id, "en", "ready", "# Peanut allergy report of a deleted patient",
                '[{"allergen_name": "Peanut"}]', "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    db.commit()
    db.close()
    return session_id


# ============================================================
# SRV-01 — 늦게 끝난 옛 번역이 고친 결과의 리포트를 덮어쓰지 못한다
# ============================================================
class TestTranslationRevision:
    def test_stale_translation_finishing_last_cannot_overwrite_corrected_report(
            self, client, translate, deferred):
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        first = client.post("/api/classify", json=positive).json()
        sid = first["session_id"]
        assert PEANUT in _names(first["assessments"])
        second = client.post("/api/classify", json={**corrected, "session_id": sid}).json()
        assert second["session_id"] == sid and PEANUT not in _names(second["assessments"])
        stale_job, corrected_job = deferred

        corrected_job()          # 고친 입력의 번역이 먼저 끝나고
        stale_job()              # 옛 입력(땅콩 양성)의 번역이 나중에 끝난다

        expected = _expected(corrected, "en")
        assert expected["report_markdown"] != _expected(positive, "en")["report_markdown"]
        for lang in ("en", "zh"):
            saved = client.get(f"/api/sessions/{sid}/outputs/{lang}")
            assert saved.status_code == 200, saved.text
            assert PEANUT not in _names(saved.json()["assessments"]), lang
            assert saved.json()["summary"] == get_store().get_session(sid)["summary"]
        assert client.get(f"/api/sessions/{sid}/outputs/en").json()["report_markdown"] == \
            expected["report_markdown"]
        assert sorted(client.get(f"/api/sessions/{sid}/status").json()["ready"]) == ["en", "ko", "zh"]

    def test_stale_translation_finishing_before_the_new_one_is_not_served(self, client, translate, deferred):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": sid})
        stale_job, corrected_job = deferred

        stale_job()              # 고친 입력의 번역은 아직 돌고 있다
        r = client.get(f"/api/sessions/{sid}/outputs/en")
        assert r.status_code == 409, r.text                      # 옛 리포트를 대신 내주지 않는다
        assert client.get(f"/api/sessions/{sid}/status").json()["langs"]["en"]["status"] == "pending"

        corrected_job()
        en = client.get(f"/api/sessions/{sid}/outputs/en").json()
        assert PEANUT not in _names(en["assessments"])

    def test_reclassify_without_background_hides_the_previous_languages(
            self, client, translate, deferred, smtp, monkeypatch):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        deferred.pop()()                                          # 땅콩 양성 리포트가 en/zh 로 준비된다
        assert client.get(f"/api/sessions/{sid}/outputs/en").status_code == 200

        monkeypatch.setattr(settings, "i18n_background", False)
        out = client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": sid}).json()
        assert out["i18n"] == {"ko": "ready", "en": "missing", "zh": "missing"}
        assert client.get(f"/api/sessions/{sid}/outputs/en").status_code == 409
        assert client.get(f"/api/sessions/{sid}/report.pdf", params={"lang": "en"}).status_code == 409
        st = client.get(f"/api/sessions/{sid}/status").json()
        assert st["ready"] == ["ko"] and st["langs"]["en"]["status"] == "missing"

        # 메일도 옛 영어 리포트를 새 FHIR 번들과 섞어 보내지 않는다 — 준비된(현재 입력의) 한국어로 보낸다
        r = client.post(f"/api/sessions/{sid}/email", json={"email": "a@b.co", "lang": "en",
                                                            "include": ["report", "fhir"]})
        assert r.status_code == 200, r.text
        assert r.json()["lang"] == "ko" and r.json()["fallback"] is True

    def test_reads_are_pinned_to_one_revision(self, client, translate, deferred):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        store = get_store()
        before = store.get_session(sid)
        assert before["revision"]
        assert store.get_localized(sid, "ko", revision=before["revision"])["status"] == "ready"
        client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": sid})
        after = store.get_session(sid)
        assert after["revision"] != before["revision"]
        # 먼저 읽은 세션(옛 입력)과 짝이 맞는 산출물은 더 이상 없다 — 새 입력의 산출물과 섞이지 않는다
        assert store.get_localized(sid, "ko", revision=before["revision"]) is None
        ko = store.get_localized(sid, "ko", revision=after["revision"])
        assert PEANUT not in _names(ko["assessments"])
        # 옛 판정 차수로는 쓰기도 거절된다
        assert store.save_localized(sid, "en", "ready", {"report_markdown": "stale"},
                                    revision=before["revision"]) is False
        assert store.localized_status(sid)["en"]["status"] == "pending"

    def test_stale_job_stops_before_spending_more_llm_calls(self, client, translate, deferred, monkeypatch):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": sid})
        calls = []
        real = server._generate_outputs
        monkeypatch.setattr(server, "_generate_outputs", lambda req, lang: calls.append(lang) or real(req, lang))
        deferred[0]()                                             # 옛 작업: 판정이 바뀌었으니 만들지 않는다
        assert calls == []
        deferred[1]()
        assert calls == ["en", "zh"]


class TestRevisionStorage:
    def test_existing_databases_are_migrated_and_old_outputs_are_kept_as_stale(self, tmp_path):
        """판정 차수 열이 없던 DB(운영 중인 DB) — 열을 더한다. 옛 산출물은 내용을 두되 stale 로 표시한다(R3-8)."""
        from services.store_service import Store
        main, loc = tmp_path / "app.sqlite3", tmp_path / "localized.sqlite3"
        db = sqlite3.connect(main)
        db.executescript(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT NOT NULL,"
            " updated_at TEXT NOT NULL, lang TEXT NOT NULL DEFAULT 'ko', ui TEXT NOT NULL DEFAULT 'quest',"
            " test_type TEXT, patient_name TEXT, result_count INTEGER NOT NULL DEFAULT 0,"
            " positive_count INTEGER NOT NULL DEFAULT 0, has_outputs INTEGER NOT NULL DEFAULT 0,"
            " input_json TEXT NOT NULL, summary_json TEXT);"
            "INSERT INTO sessions(id, created_at, updated_at, input_json) VALUES('old','t','t','{}');")
        db.commit()
        db.close()
        db = sqlite3.connect(loc)
        db.executescript(
            "CREATE TABLE localized_outputs (session_id TEXT NOT NULL, lang TEXT NOT NULL, status TEXT NOT NULL,"
            " error TEXT, report_markdown TEXT, report_html TEXT, report_document_html TEXT, cardnews_html TEXT,"
            " assessments_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
            " PRIMARY KEY (session_id, lang));"
            "INSERT INTO localized_outputs(session_id, lang, status, report_markdown, created_at, updated_at)"
            " VALUES('old','ko','ready','# old report','t','t');")
        db.commit()
        db.close()

        store = Store(main, loc)
        assert store.get_localized("old", "ko")["report_markdown"] == "# old report"
        assert store.localized_status("old")["ko"]["status"] == "stale"
        # 다시 판정하면 옛 산출물은 새 판정의 것이 아니다
        store.save_session(session_id="old", email=None, lang="ko", ui="quest", input_data={"ocr": {}},
                           summary={}, assessments=[])
        assert store.get_localized("old", "ko") is None and store.localized_status("old") == {}
        store.close()

    def test_one_file_for_both_databases_does_not_lock_itself(self, tmp_path):
        """본 DB 와 산출물 DB 를 같은 파일로 설정해도 쓰기 잠금을 쥔 채 스스로를 기다리지 않는다."""
        from services.store_service import Store
        store = Store(tmp_path / "one.sqlite3", tmp_path / "one.sqlite3")
        sid = store.save_session(session_id=None, email=None, lang="ko", ui="quest", input_data={"ocr": {}},
                                 summary={}, assessments=[])
        assert store.save_localized(sid, "ko", "ready", {"report_markdown": "# r"}) is True
        assert store.get_localized(sid, "ko")["report_markdown"] == "# r"
        assert store.delete_session(sid) and store.get_localized(sid, "ko") is None
        store.close()


# ============================================================
# STORE-02 — 지운 세션의 산출물이 되살아나지 않는다
# ============================================================
class TestDeletedSessionOutputs:
    def test_translation_finishing_after_admin_delete_does_not_resurrect_the_report(
            self, client, translate, deferred, monkeypatch, tmp_path):
        _login(client, monkeypatch)
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        assert client.delete(f"/api/admin/sessions/{sid}").status_code == 200
        assert _i18n_rows(tmp_path, sid) == []

        deferred[0]()                                             # 삭제 뒤에 번역이 끝난다
        assert _i18n_rows(tmp_path, sid) == []
        assert client.get(f"/api/admin/sessions/{sid}/outputs/en").status_code == 404

    def test_retention_purges_orphaned_outputs_even_with_retention_off(self, client, deferred, tmp_path):
        keep = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        orphan = _insert_orphan(tmp_path)
        assert server.purge_expired_sessions() == 0               # 보존 기간 0(기본): 세션은 지우지 않지만
        assert _i18n_rows(tmp_path, orphan) == []                 # 세션 없는 산출물은 지운다
        assert ("ko", "ready") in _i18n_rows(tmp_path, keep)
        assert get_store().get_session(keep)

    def test_retention_purge_with_days_also_removes_orphans(self, client, deferred, tmp_path):
        keep = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        orphan = _insert_orphan(tmp_path)
        assert get_store().purge_older_than(30) == 0
        assert _i18n_rows(tmp_path, orphan) == [] and _i18n_rows(tmp_path, keep)

    def test_admin_output_endpoint_never_returns_an_orphan(self, client, monkeypatch, tmp_path):
        _login(client, monkeypatch)
        orphan = _insert_orphan(tmp_path)
        r = client.get(f"/api/admin/sessions/{orphan}/outputs/en")
        assert r.status_code == 404 and "Peanut" not in r.text
        assert get_store().get_localized(orphan, "en") is None
        assert get_store().localized_status(orphan) == {}


# ============================================================
# STORE-01 — 결과는 한 주소로만 간다(발송 예약도 수신자 고정에 든다)
# ============================================================
class TestRecipientBinding:
    def test_identify_cannot_bind_another_address_while_delivery_is_pending(self, client, smtp):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        during = []
        smtp.during_send = lambda: during.append(TestClient(server.app, headers=ORIGIN).post(
            f"/api/sessions/{sid}/identify", json={"email": "b@other.co"}))

        r = client.post(f"/api/sessions/{sid}/email", json={"email": "a@owner.co", "include": ["fhir"]})
        assert r.status_code == 200, r.text
        (identify,) = during
        assert identify.status_code == 409 and identify.json()["detail"]["code"] == "email_already_bound"
        assert get_store().get_session(sid)["email"] == "a@owner.co"

        smtp.during_send = None
        r = client.post(f"/api/sessions/{sid}/email", json={"email": "b@other.co", "include": ["fhir"]})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "recipient_mismatch"
        assert smtp.sent == ["a@owner.co"]

    def test_classify_cannot_bind_another_address_while_delivery_is_pending(self, client, smtp):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        during = []
        smtp.during_send = lambda: during.append(TestClient(server.app, headers=ORIGIN).post(
            "/api/classify", json={**_peanut_payload(client, False), "session_id": sid,
                                   "email": "b@other.co"}).json())

        assert client.post(f"/api/sessions/{sid}/email",
                           json={"email": "a@owner.co", "include": ["fhir"]}).status_code == 200
        (out,) = during
        assert out["session_id"] == sid and out["user_email"] is None
        assert get_store().get_session(sid)["email"] == "a@owner.co"

    def test_identify_with_the_reserved_address_is_allowed(self, client, smtp):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        did, refused = get_store().reserve_email(sid, "a@owner.co", None, per_session_hour=0,
                                                 per_recipient_day=0, per_ip_day=0, global_day=0)
        assert did and refused is None
        assert client.post(f"/api/sessions/{sid}/identify", json={"email": "A@owner.co"}).status_code == 200
        assert get_store().get_session(sid)["email"] == "a@owner.co"

    def test_failed_delivery_releases_the_reservation_without_binding(self, client, smtp):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        smtp.fail = True
        r = client.post(f"/api/sessions/{sid}/email", json={"email": "typo@owner.co", "include": ["fhir"]})
        assert r.status_code == 502
        assert get_store().get_session(sid)["email"] is None
        smtp.fail = False
        assert client.post(f"/api/sessions/{sid}/identify", json={"email": "a@owner.co"}).status_code == 200
        assert client.post(f"/api/sessions/{sid}/email",
                           json={"email": "a@owner.co", "include": ["fhir"]}).status_code == 200
        assert smtp.sent == ["a@owner.co"]

    def test_successful_delivery_binds_in_the_same_transaction(self, client):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        store = get_store()
        did, _ = store.reserve_email(sid, "a@owner.co", None, per_session_hour=0, per_recipient_day=0,
                                     per_ip_day=0, global_day=0)
        store.finish_email(did, "sent", lang="ko", attachments=[])
        assert store.session_email(sid) == "a@owner.co"
        assert store.attach_user(sid, "b@other.co") == "conflict"

    def test_failed_finish_does_not_bind(self, client):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        store = get_store()
        did, _ = store.reserve_email(sid, "a@owner.co", None, per_session_hour=0, per_recipient_day=0,
                                     per_ip_day=0, global_day=0)
        store.finish_email(did, "failed", lang="ko", error="SMTPRecipientsRefused", attachments=[])
        assert store.session_email(sid) is None
        assert store.attach_user(sid, "b@other.co") == "bound"


# ============================================================
# 2차 검증 — SRV-01 나머지: 먼저 시작해 늦게 끝난 판정이 나중 판정을 덮어쓰지 못한다
# ============================================================
class TestOverlappingClassify:
    def test_older_classify_finishing_last_is_superseded(self, client, translate, deferred, monkeypatch):
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        sid = client.post("/api/classify", json=positive).json()["session_id"]
        deferred.clear()
        real, inner = server._generate_outputs, []

        def generate(req, lang):
            # 땅콩 양성 판정(A)이 도는 사이에 고친 판정(B)이 처음부터 끝까지 돈다
            if not inner and any(r.allergen_name == PEANUT and r.class_value == 3 for r in req.ocr.results):
                inner.append(TestClient(server.app, headers=ORIGIN).post(
                    "/api/classify", json={**corrected, "session_id": sid}))
            return real(req, lang)

        monkeypatch.setattr(server, "_generate_outputs", generate)
        stale = client.post("/api/classify", json={**positive, "session_id": sid})
        (newer,) = inner
        assert newer.status_code == 200 and PEANUT not in _names(newer.json()["assessments"])
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "superseded"
        assert "report_markdown" not in stale.text                 # 옛 판정의 내용을 돌려주지 않는다

        session = get_store().get_session(sid)
        peanut = [r for r in session["input"]["ocr"]["results"] if r["allergen_name"] == PEANUT]
        assert [r["class_value"] for r in peanut] == [0]
        assert PEANUT not in _names(client.get(f"/api/sessions/{sid}/outputs/ko").json()["assessments"])
        assert len(deferred) == 1                                   # 옛 판정은 번역 작업도 걸지 않았다
        deferred[0]()
        assert PEANUT not in _names(client.get(f"/api/sessions/{sid}/outputs/en").json()["assessments"])

    def test_attempts_are_ordered_by_arrival_in_the_store(self, client):
        """순번은 도착할 때 받는다. 나중에 도착한 판정이 저장한 뒤에는 먼저 도착한 판정이 덮어쓰지 못한다.
        나중 판정이 아직 저장하지 않았으면 먼저 도착한 판정은 저장할 수 있다 — 나중 판정이 검증에서 거절될 수 있다."""
        store = get_store()
        sid = store.save_session(session_id=None, email=None, lang="ko", ui="quest",
                                 input_data={"ocr": {"results": []}}, summary={}, assessments=[])

        def save(attempt, x):
            return store.save_session(session_id=sid, email=None, lang="ko", ui="quest",
                                      input_data={"ocr": {"results": [{"x": x}]}}, summary={}, assessments=[],
                                      attempt=attempt)

        first, second = store.begin_attempt(sid), store.begin_attempt(sid)
        assert second == first + 1
        assert save(first, 1) == sid                     # 먼저 도착한 판정이 먼저 끝났다
        assert save(second, 2) == sid                    # 나중에 도착한 판정이 덮어쓴다
        kept = store.get_session(sid)
        assert save(first, 3) is None                    # 먼저 도착한 판정은 다시 덮어쓰지 못한다
        assert store.get_session(sid)["input"] == kept["input"] and store.get_session(sid)["revision"] == \
            kept["revision"]
        third, fourth = store.begin_attempt(sid), store.begin_attempt(sid)
        assert save(fourth, 4) == sid and save(third, 5) is None        # 늦게 끝난 먼저 도착한 판정
        assert store.get_session(sid)["input"]["ocr"]["results"] == [{"x": 4}]
        assert store.begin_attempt("no-such-session") is None and store.begin_attempt(None) is None

    def test_older_classify_paused_in_panel_validation_is_superseded(self, client, translate, deferred,
                                                                     monkeypatch):
        """먼저 도착한 판정(A)이 항원 목록 확인에서 멈춘 사이 고친 판정(B)이 저장했다 — A 는 B 를 덮어쓰지 못한다."""
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        key = client.post("/api/questionnaire",
                          json={"ocr": positive["ocr"], "screening": positive["screening"]}).json()["panel_key"]
        sid = client.post("/api/classify", json=positive).json()["session_id"]
        real, inner = server._require_same_panel, []

        def validate(req):
            if not inner and req.panel_key == key:
                inner.append(TestClient(server.app, headers=ORIGIN).post(
                    "/api/classify", json={**corrected, "session_id": sid}))
            return real(req)

        monkeypatch.setattr(server, "_require_same_panel", validate)
        stale = client.post("/api/classify", json={**positive, "session_id": sid, "panel_key": key})
        (newer,) = inner
        assert newer.status_code == 200 and PEANUT not in _names(newer.json()["assessments"])
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "superseded"
        peanut = [r for r in get_store().get_session(sid)["input"]["ocr"]["results"] if r["allergen_name"] == PEANUT]
        assert [r["class_value"] for r in peanut] == [0]

    def test_request_refused_for_panel_change_does_not_supersede(self, client, translate, deferred, monkeypatch):
        """고친 판정(A)이 도는 사이 옛 문진 표식을 실은 요청(B)이 도착해 409 panel_changed — A 는 그대로 저장된다."""
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        sid = client.post("/api/classify", json=positive).json()["session_id"]
        real, inner = server._generate_outputs, []

        def generate(req, lang):
            if not inner:
                inner.append(TestClient(server.app, headers=ORIGIN).post(
                    "/api/classify", json={**positive, "session_id": sid, "panel_key": "0" * 64}))
            return real(req, lang)

        monkeypatch.setattr(server, "_generate_outputs", generate)
        r = client.post("/api/classify", json={**corrected, "session_id": sid})
        (refused,) = inner
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "panel_changed"
        assert r.status_code == 200 and r.json()["session_id"] == sid
        peanut = [x for x in get_store().get_session(sid)["input"]["ocr"]["results"] if x["allergen_name"] == PEANUT]
        assert [x["class_value"] for x in peanut] == [0]

    def test_attempt_registration_failure_fails_closed(self, client, translate, deferred, monkeypatch):
        """순번을 받지 못하면 순서 확인 없이 저장하지 않는다(503) — 세션은 그대로다."""
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        sid = client.post("/api/classify", json=positive).json()["session_id"]

        def broken(self, session_id):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(type(get_store()), "begin_attempt", broken)
        r = client.post("/api/classify", json={**corrected, "session_id": sid})
        assert r.status_code == 503 and r.json()["detail"]["code"] == "store_unavailable"
        peanut = [x for x in get_store().get_session(sid)["input"]["ocr"]["results"] if x["allergen_name"] == PEANUT]
        assert [x["class_value"] for x in peanut] == [3]
        assert client.post("/api/classify", json=corrected).status_code == 200    # 새 세션은 순번이 필요 없다

    def test_request_without_a_ticket_never_overwrites(self, client, translate, deferred, monkeypatch):
        """4차 검증: A 가 순번을 받을 때 DB 를 열지 못했다(get_store → None). 그 사이 저장소가 살아나 고친 판정 B 가
        저장한다. 예전에는 A 가 순번 없이(attempt=None) 저장해 B 를 덮어썼다 — 이제 A 는 도착할 때 503 이다."""
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        sid = client.post("/api/classify", json=positive).json()["session_id"]
        real_store, real_generate, armed, inner = server.get_store, server._generate_outputs, [True], []

        def flaky_store():
            if armed:
                armed.clear()
                return None
            return real_store()

        def generate(req, lang):
            if not inner and any(r.allergen_name == PEANUT and r.class_value == 3 for r in req.ocr.results):
                inner.append(TestClient(server.app, headers=ORIGIN).post(
                    "/api/classify", json={**corrected, "session_id": sid}))
            return real_generate(req, lang)

        monkeypatch.setattr(server, "get_store", flaky_store)
        monkeypatch.setattr(server, "_generate_outputs", generate)
        stale = client.post("/api/classify", json={**positive, "session_id": sid})
        assert stale.status_code == 503 and stale.json()["detail"]["code"] == "store_unavailable"
        peanut = [x for x in real_store().get_session(sid)["input"]["ocr"]["results"] if x["allergen_name"] == PEANUT]
        assert [x["class_value"] for x in peanut] == [3]                   # A 는 아무것도 쓰지 않았다

    def test_unticketed_save_never_overwrites_a_ticketed_save_in_the_store(self, client):
        store = get_store()

        def save(sid, attempt, x):
            return store.save_session(session_id=sid, email=None, lang="ko", ui="quest",
                                      input_data={"ocr": {"results": [{"x": x}]}}, summary={}, assessments=[],
                                      attempt=attempt)

        legacy = save(None, None, 0)
        assert save(legacy, None, 1) == legacy                    # 순번으로 저장한 적 없는 세션(옛 세션)은 그대로 된다
        sid = save(None, None, 0)
        assert save(sid, store.begin_attempt(sid), 1) == sid
        assert save(sid, None, 2) is None                         # 순번 없는 저장은 순번으로 저장된 판정을 덮지 못한다
        assert store.get_session(sid)["input"]["ocr"]["results"] == [{"x": 1}]

    def test_deployment_without_a_store_still_classifies(self, client, monkeypatch):
        monkeypatch.setattr(settings, "storage_enabled", False)
        r = client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": "a" * 32})
        assert r.status_code == 200 and r.json()["session_id"] is None

    def test_sequential_reclassify_still_saves(self, client, translate, deferred):
        sid = client.post("/api/classify", json=_peanut_payload(client, True)).json()["session_id"]
        r = client.post("/api/classify", json={**_peanut_payload(client, False), "session_id": sid})
        assert r.status_code == 200 and r.json()["session_id"] == sid


# ============================================================
# 2차 검증 — 문진 답(agnN)이 다른 항원 목록에 붙지 않는다(panel_key)
# ============================================================
class TestPanelKey:
    def test_questionnaire_returns_the_documented_panel_key(self, client):
        body = _peanut_payload(client, True)
        q = client.post("/api/questionnaire", json={"ocr": body["ocr"], "screening": body["screening"]}).json()
        panel = ["MAST", [[f"agn{i}", a["allergen_name"], a["korean_name"]] for i, a in enumerate(q["assessments"])]]
        canonical = json.dumps(panel, ensure_ascii=False, separators=(",", ":"))
        assert q["panel_key"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        r = client.post("/api/classify", json={**body, "panel_key": q["panel_key"]})
        assert r.status_code == 200, r.text

    def test_answers_for_another_allergen_list_are_refused(self, client, deferred):
        """땅콩이 목록에서 빠지면 agnN 이 다른 항원을 가리킨다 — 그 답으로 판정·상담·FHIR 를 만들지 않는다."""
        asked = _peanut_payload(client, True)
        q = client.post("/api/questionnaire", json={"ocr": asked["ocr"], "screening": asked["screening"]}).json()
        peanut_key = f"agn{_names(q['assessments']).index(PEANUT)}"
        now = _peanut_payload(client, False)
        now_key = client.post("/api/questionnaire",
                              json={"ocr": now["ocr"], "screening": now["screening"]}).json()["panel_key"]
        assert now_key != q["panel_key"]
        stale = {**now, "panel_key": q["panel_key"], "answers": {peanut_key: "yes"}}

        r = client.post("/api/classify", json=stale)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "panel_changed"
        assert r.json()["detail"]["panel_key"] == now_key
        assert get_store().list_sessions()["total"] == 0            # 판정하지 않았고 세션도 만들지 않았다
        for path, extra in (("/api/chat", {"messages": [{"role": "user", "content": "땅콩 먹어도 되나요?"}]}),
                            ("/api/fhir", {})):
            r = client.post(path, json={**stale, **extra})
            assert r.status_code == 409 and r.json()["detail"]["code"] == "panel_changed", path
        assert client.post("/api/classify", json={**stale, "panel_key": now_key}).status_code == 200

    def test_refused_panel_saves_nothing(self, client):
        """거절된 요청은 도착 순번은 받지만 저장하지 않는다 — 다른 판정을 막지도 않는다
        (TestOverlappingClassify.test_request_refused_for_panel_change_does_not_supersede)."""
        positive, corrected = _peanut_payload(client, True), _peanut_payload(client, False)
        sid = client.post("/api/classify", json=positive).json()["session_id"]
        r = client.post("/api/classify", json={**corrected, "session_id": sid, "panel_key": "0" * 64})
        assert r.status_code == 409
        peanut = [x for x in get_store().get_session(sid)["input"]["ocr"]["results"] if x["allergen_name"] == PEANUT]
        assert [x["class_value"] for x in peanut] == [3]
        assert client.post("/api/classify", json={**corrected, "session_id": sid}).json()["session_id"] == sid

    def test_without_panel_key_behaves_as_before(self, client):
        body = _peanut_payload(client, True)
        assert client.post("/api/classify", json=body).status_code == 200
        assert client.post("/api/fhir", json=body).status_code == 200


# ============================================================
# 2차 검증 — CLIN-10 나머지: 한국 밖 거주자의 도감 카드에 한국 꽃가루 시기를 쓰지 않는다
# ============================================================
class TestAbroadSeasonLabel:
    @staticmethod
    def _labels(client, path, residence):
        body = _peanut_payload(client, True)
        body["screening"] = {**body["screening"], **residence}
        r = client.post(path, json={"ocr": body["ocr"], "screening": body["screening"], "answers": {}})
        assert r.status_code == 200, r.text
        return {a["allergen_name"]: a["season_label_ko"] for a in r.json()["assessments"]}

    @pytest.mark.parametrize("path", ["/api/questionnaire", "/api/classify"])
    def test_us_resident_gets_the_regional_season(self, client, path):
        from services.pollen_forecast_service import get_pollen_forecast_service
        korea = self._labels(client, path, {"residence_country": "KR"})
        us = self._labels(client, path, {"residence_country": "US", "residence_region": "NORTHEAST"})
        tree = get_pollen_forecast_service().season_for("pollen_tree", "US", "NORTHEAST")["label_ko"]
        assert us["Birch pollen"] == tree != korea["Birch pollen"]
        assert us["Dermatophagoides farinae"] == korea["Dermatophagoides farinae"]   # 꽃가루가 아니면 그대로

    @pytest.mark.parametrize("path", ["/api/questionnaire", "/api/classify"])
    def test_resident_without_a_regional_calendar_gets_no_season(self, client, path):
        labels = self._labels(client, path, {"residence_country": "CN"})
        assert labels["Birch pollen"] == "" and labels["Ragweed pollen"] == ""
        assert labels["Dermatophagoides farinae"]

    def test_korean_resident_keeps_the_korean_label(self, client):
        from services.knowledge_service import get_knowledge_service
        labels = self._labels(client, "/api/questionnaire", {})
        assert labels["Birch pollen"] == get_knowledge_service().get_backdata(name="Birch pollen")["season_label_ko"]


# ============================================================
# 2차 검증 — 판정 차수 도입 전 산출물: 요청 언어 외에는 stale 로 두고 다시 만든다
# ============================================================
def _legacy_databases(tmp_path, session_lang="ko"):
    """판정 차수 열이 없던 시절의 두 DB — 세션 하나(요청 언어 session_lang)와 세 언어 산출물."""
    main, loc = tmp_path / "app.sqlite3", tmp_path / "localized.sqlite3"
    ocr = server._demo_ocr().model_dump(mode="json")
    db = sqlite3.connect(main)
    db.executescript(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL, lang TEXT NOT NULL DEFAULT 'ko', ui TEXT NOT NULL DEFAULT 'quest',"
        " test_type TEXT, patient_name TEXT, result_count INTEGER NOT NULL DEFAULT 0,"
        " positive_count INTEGER NOT NULL DEFAULT 0, has_outputs INTEGER NOT NULL DEFAULT 0,"
        " input_json TEXT NOT NULL, summary_json TEXT);")
    db.execute("INSERT INTO sessions(id, created_at, updated_at, lang, input_json, summary_json)"
               " VALUES('legacy','2026-11-01T00:00:00+00:00','2026-11-01T00:00:00+00:00',?,?,'{}')",
               (session_lang, json.dumps({"ocr": ocr, "screening": None, "answers": {}, "ui": "quest"})))
    db.commit()
    db.close()
    db = sqlite3.connect(loc)
    db.executescript(
        "CREATE TABLE localized_outputs (session_id TEXT NOT NULL, lang TEXT NOT NULL, status TEXT NOT NULL,"
        " error TEXT, report_markdown TEXT, report_html TEXT, report_document_html TEXT, cardnews_html TEXT,"
        " assessments_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
        " PRIMARY KEY (session_id, lang));")
    for lang in ("ko", "en", "zh"):
        db.execute("INSERT INTO localized_outputs(session_id, lang, status, report_markdown, report_document_html,"
                   " assessments_json, created_at, updated_at) VALUES('legacy',?,'ready',?,?,'[]','t','t')",
                   (lang, f"# {lang} legacy report", f"<html><body>{lang} legacy</body></html>"))
    db.commit()
    db.close()
    return main, loc


def _add_revision_columns(main, loc):
    """2차 코드로 이미 한 번 연 DB — 차수 열은 있고(값은 빈 문자열) 옛 산출물 표시는 아직 안 된 상태."""
    for path, table in ((main, "sessions"), (loc, "localized_outputs")):
        db = sqlite3.connect(path)
        db.execute(f"ALTER TABLE {table} ADD COLUMN revision TEXT NOT NULL DEFAULT ''")
        db.commit()
        db.close()


class TestLegacyOutputs:
    @pytest.mark.parametrize("has_revision_column", [False, True])
    def test_every_legacy_output_is_marked_stale_once(self, tmp_path, has_revision_column):
        """차수가 빈 산출물은 요청 언어까지 모두 stale. 열이 이미 있는 DB 도 표시한다. 표시는 처음 한 번만."""
        from services.store_service import Store
        main, loc = _legacy_databases(tmp_path, session_lang="en")
        if has_revision_column:
            _add_revision_columns(main, loc)
        store = Store(main, loc)
        st = store.localized_status("legacy")
        assert {lang: v["status"] for lang, v in st.items()} == {"ko": "stale", "en": "stale", "zh": "stale"}
        raw = sqlite3.connect(loc).execute("SELECT report_markdown FROM localized_outputs WHERE lang='en'").fetchone()
        assert raw[0] == "# en legacy report"                                   # 내용은 둔다
        store.save_localized("legacy", "en", "ready", {"report_markdown": "# regenerated"})   # 관리자 재시도
        store.close()
        reopened = Store(main, loc)              # 다시 만든 산출물(세션 차수가 아직 빈 값)을 또 표시하지 않는다
        assert reopened.localized_status("legacy")["en"]["status"] == "ready"
        assert reopened.stats()["localized_outputs"]["stale"] == 2
        reopened.close()

    def test_stale_outputs_are_not_served_or_emailed_and_retry_regenerates(
            self, client, translate, smtp, monkeypatch, tmp_path):
        _legacy_databases(tmp_path, session_lang="ko")
        for lang in ("ko", "en"):                                               # 요청 언어(ko)도 내주지 않는다
            r = client.get(f"/api/sessions/legacy/outputs/{lang}")
            assert r.status_code == 409 and r.json()["detail"]["status"] == "stale"
        assert client.get("/api/sessions/legacy/report.pdf", params={"lang": "ko"}).status_code == 409
        st = client.get("/api/sessions/legacy/status").json()
        assert st["ready"] == [] and st["langs"]["ko"]["status"] == "stale"

        m = client.post("/api/sessions/legacy/email", json={"email": "a@b.co", "lang": "ko", "include": ["report"]})
        assert m.status_code == 409 and m.json()["detail"]["code"] == "not_ready" and smtp.sent == []

        _login(client, monkeypatch)
        admin = client.get("/api/admin/sessions/legacy/outputs/ko")             # 관리자에게는 보이되 stale 로 표시
        assert admin.status_code == 200 and admin.json()["stale"] is True and admin.json()["status"] == "stale"
        assert admin.json()["report_markdown"] == "# ko legacy report"
        retry = client.post("/api/admin/sessions/legacy/i18n/retry").json()
        assert sorted(retry["retried"]) == ["en", "ko", "zh"]
        assert {v["status"] for v in retry["langs"].values()} == {"ready"}
        assert client.get("/api/sessions/legacy/outputs/ko").json()["report_markdown"] != "# ko legacy report"
        assert client.get("/api/admin/sessions/legacy/outputs/ko").json()["stale"] is False


# ============================================================
# 도감 카드 '대개 익히면 완화' — 입·목 국소 반응만 보고된 구강알레르기 음식에만(oas_cooking_ok)
# ============================================================
class TestOasCookingOk:
    @staticmethod
    def _birch(severity):
        from models.schemas import AllergenAssessment
        return AllergenAssessment(allergen_name="Birch pollen", korean_name="자작나무 꽃가루", category="pollen_tree",
                                  oas_foods=["사과"], crossreact_severity=severity)

    @staticmethod
    def _flag(target, assessments):
        from services.questionnaire_service import food_scope_from_assessments
        return server._assessment_public(target, None, food_scope_from_assessments(assessments))["oas_cooking_ok"]

    def test_oral_only_report_allows_the_cooking_note(self):
        birch = self._birch("oral")
        assert self._flag(birch, [birch]) is True

    def test_direct_anaphylaxis_to_the_same_food_withholds_it(self):
        from models.schemas import AllergenAssessment, ClinicalRelevance
        birch = self._birch("oral")
        apple = AllergenAssessment(allergen_name="Apple", korean_name="사과", category="food",
                                   relevance=ClinicalRelevance.CLINICALLY_RELEVANT, severity="anaphylaxis")
        assert self._flag(birch, [birch, apple]) is False

    def test_anaphylaxis_reported_under_another_pollen_withholds_it(self):
        from models.schemas import AllergenAssessment
        birch = self._birch("oral")
        alder = AllergenAssessment(allergen_name="Alder", korean_name="오리나무", category="pollen_tree",
                                   oas_foods=["사과"], crossreact_severity="anaphylaxis")
        assert self._flag(birch, [birch, alder]) is False

    @pytest.mark.parametrize("severity", [None, "severe", "systemic"])
    def test_unanswered_or_wider_scope_withholds_it(self, severity):
        birch = self._birch(severity)
        assert self._flag(birch, [birch]) is False

    def test_no_oas_foods_or_no_reports_is_false(self):
        from models.schemas import AllergenAssessment
        plain = AllergenAssessment(allergen_name="Cat dander", korean_name="고양이 비듬", category="animal")
        assert self._flag(plain, [plain]) is False
        assert server._assessment_public(self._birch("oral"))["oas_cooking_ok"] is False   # 보고를 안 넘기면 안심하지 않는다

    @pytest.mark.parametrize("path", ["/api/questionnaire", "/api/classify"])
    def test_field_is_a_boolean_on_every_assessment(self, client, path):
        body = _peanut_payload(client, True)
        r = client.post(path, json={**body, "lang": "en"})
        assert r.status_code == 200, r.text
        assert all(a["oas_cooking_ok"] is False for a in r.json()["assessments"])     # 답이 없으면 범위를 모른다


# ============================================================
# 3차 검증 — 응급 문장은 항원 목록 확인(409 panel_changed)보다 먼저 답한다(R3-2)
# ============================================================
class TestChatEmergencyBeforePanel:
    STALE = "0" * 64

    @staticmethod
    def _body(client):
        body = _peanut_payload(client, True)
        body["screening"]["residence_country"] = "US"
        return body

    @staticmethod
    def _chat(client, body, text, panel_key):
        return client.post("/api/chat", json={**body, "lang": "en", "panel_key": panel_key,
                                              "messages": [{"role": "user", "content": text}]})

    def test_emergency_is_answered_even_with_a_stale_panel(self, client):
        r = self._chat(client, self._body(client), "I cannot breathe", self.STALE)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["source"] == "emergency" and "911" in out["reply"] and out["disclaimer"]
        # web/shared.js askChat 이 읽는 필드: reply · suggestions · has_api_key · translation · session_id
        assert out["suggestions"] == [] and out["has_api_key"] is False and out["session_id"] is None
        assert out["translation"] == {"segments": 0, "untranslated": 0, "errors": 0}

    def test_emergency_turn_is_kept_in_the_session(self, client, translate, deferred):
        body = self._body(client)
        sid = client.post("/api/classify", json=body).json()["session_id"]
        r = client.post("/api/chat", json={**body, "lang": "en", "panel_key": self.STALE, "session_id": sid,
                                           "messages": [{"role": "user", "content": "I cannot breathe"}]})
        assert r.status_code == 200 and r.json()["session_id"] == sid
        turns = get_store().list_chat(sid)
        assert [t["role"] for t in turns][-2:] == ["user", "assistant"] and "911" in turns[-1]["content"]
        assert turns[-1]["source"] == "emergency"

    def test_ordinary_question_with_a_stale_panel_is_still_refused(self, client):
        r = self._chat(client, self._body(client), "Can I eat peanuts?", self.STALE)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "panel_changed"

    def test_emergency_never_waits_for_classification(self, client, monkeypatch):
        """4차 검증 R4-2: 목록이 맞든(현재 표식) 다르든 없든, 응급 문장은 판정을 돌리기 전에 답한다.
        판정이 어떤 이유로 실패해도(망가진 문진 답 등) 응급 안내가 500 으로 바뀌지 않는다."""
        body = self._body(client)
        key = client.post("/api/questionnaire", json={"ocr": body["ocr"], "screening": body["screening"]}).json()

        def broken(*a, **k):
            raise TypeError("unhashable type: 'list'")

        monkeypatch.setattr(server, "_classified", broken)
        monkeypatch.setattr(server.get_relevance_service(), "build_assessments", broken)
        raw = TestClient(server.app, headers=ORIGIN, raise_server_exceptions=False)
        for panel_key in (key["panel_key"], self.STALE, None):
            r = self._chat(raw, body, "I cannot breathe", panel_key)
            assert r.status_code == 200, (panel_key, r.status_code)
            assert r.json()["source"] == "emergency" and "911" in r.json()["reply"]
            assert r.json()["suggestions"] == []

    def test_malformed_answers_do_not_block_the_emergency_reply(self, client):
        body = self._body(client)
        key = client.post("/api/questionnaire", json={"ocr": body["ocr"], "screening": body["screening"]}).json()
        body["answers"] = {"_unresolved_risk": [{"key": "agn0", "question": [], "value": "anaphylaxis",
                                                 "food": "Apple"}]}
        raw = TestClient(server.app, headers=ORIGIN, raise_server_exceptions=False)
        r = self._chat(raw, body, "I cannot breathe", key["panel_key"])
        assert r.status_code == 200 and r.json()["source"] == "emergency"

    def test_ordinary_question_survives_a_classification_error_without_500(self, client, monkeypatch):
        def broken(*a, **k):
            raise TypeError("unhashable type: 'list'")

        monkeypatch.setattr(server, "_classified", broken)
        raw = TestClient(server.app, headers=ORIGIN, raise_server_exceptions=False)
        r = self._chat(raw, self._body(client), "Can I eat peanuts?", None)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unreadable_input"
