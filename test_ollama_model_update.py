"""연구실 Ollama 모델 갱신(2026-12-12: qwen4:35b-a3b, medgemma:27b) 회귀.

medgemma 처럼 생각(thinking) 기능이 없는 모델에 reasoning_effort 를 보내면 Ollama 가
400 `"medgemma:27b" does not support thinking` 으로 거절한다(실측). 오류 문구에 'reasoning' 이
없어서 예전 재시도 조건에 걸리지 않았고, 상담이 "답변을 생성하지 못했습니다" 로 끝났다.
"""
from types import SimpleNamespace

import pytest

from config.settings import settings
from services import llm_backend


class _NoThinkingClient:
    """reasoning_effort 가 실려 오면 Ollama 의 실제 400 문구로 거절하는 가짜 클라이언트."""

    def __init__(self, message: str = '"medgemma:27b" does not support thinking'):
        self.calls = []
        self._message = message
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if "reasoning_effort" in kw:
            err = RuntimeError(f"Error code: 400 - {{'error': {{'message': '{self._message}'}}}}")
            err.status_code = 400
            raise err
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
                               usage=None)


@pytest.fixture
def ollama(monkeypatch):
    monkeypatch.setattr(settings, "ollama_base_url", "https://ollama.invalid")
    monkeypatch.setattr(settings, "ollama_api_key", "test-key")
    client = _NoThinkingClient()
    monkeypatch.setitem(llm_backend._clients, "ollama", client)
    return client


def test_default_local_models():
    """기본값: OCR 은 qwen4:35b-a3b, 상담은 gpt-oss:120b(2026-12-12 표본 측정으로 유지). 환경 변수가 덮어쓸 수 있다."""
    from config.settings import Settings
    fields = Settings.model_fields
    assert fields["ollama_vision_model"].default == "qwen4:35b-a3b"
    assert fields["ollama_chat_model"].default == "gpt-oss:120b"


def test_chat_retries_without_reasoning_when_model_cannot_think(ollama):
    resp = llm_backend.complete_chat([{"role": "user", "content": "hi"}], backend="ollama",
                                     model="medgemma:27b", reasoning_effort="low")
    assert resp.choices[0].message.content == "ok"
    assert len(ollama.calls) == 2
    assert "reasoning_effort" in ollama.calls[0] and "reasoning_effort" not in ollama.calls[1]


def test_chat_does_not_retry_unrelated_errors(monkeypatch):
    monkeypatch.setattr(settings, "ollama_base_url", "https://ollama.invalid")
    monkeypatch.setattr(settings, "ollama_api_key", "test-key")
    client = _NoThinkingClient(message="model runner has unexpectedly stopped")
    monkeypatch.setitem(llm_backend._clients, "ollama", client)
    with pytest.raises(RuntimeError):
        llm_backend.complete_chat([{"role": "user", "content": "hi"}], backend="ollama",
                                  model="medgemma:27b", reasoning_effort="low")
    assert len(client.calls) == 1, "멈춘 서버에 같은 요청을 두 번 보내지 않는다"
