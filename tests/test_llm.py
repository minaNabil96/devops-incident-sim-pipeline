"""Behavioural tests for the LLM client using mocked HTTP responses.

These tests exercise the resilience logic (truncation recovery, error
classification, backoff) without hitting the real Gemini endpoint.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
import requests

import src.core.llm as llm_module
from src.config.settings import APIConfig

from src.core.llm import (
    LLMClient,
    LLMConfigError,
    ProviderAccessError,
    QuotaExhaustedError,
    TransientAPIError,
    _Provider,
)


@pytest.fixture(autouse=True)
def _isolated_credentials(monkeypatch):
    """
    Keep a developer's real .env out of the suite.

    Catalog tests resolve provider keys through ``_resolve_env_key``, so a
    real GIGACHAT_AUTHORIZATION_KEY / GROQ_API_KEY sitting in .env would add
    providers and break the exact chain assertions. Tests that need a key
    patch this resolver explicitly inside the test.
    """
    monkeypatch.setattr(
        "src.config.settings._resolve_env_key", lambda name: ""
    )


@pytest.fixture(autouse=True)
def _no_cloud_catalog(request, monkeypatch):
    """
    Keep the deterministic HTTP tests free of the keyless cloud tier.

    The built-in catalog adds OVHcloud/LLM7/Kilo to every chain, which would
    change call counts and labels in the legacy tests. Tests that exercise
    the catalog opt in by keeping ``cloud_catalog`` in their name.
    """
    if "cloud_catalog" in request.node.name:
        return
    monkeypatch.setattr(llm_module, "_resolve_catalog_providers", lambda *a, **k: [])



def _make_stream_resp(events):
    resp = MagicMock()
    resp.status_code = 200
    resp.iter_lines.return_value = [e.encode() for e in events]
    resp.headers = {}
    return resp


def _sse(pieces, finish=None, include_done=True, usage_tokens=None):
    lines = []
    for p in pieces:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": p}}]}))
    if finish:
        lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}))
    if usage_tokens is not None:
        # Usage-only chunk (empty choices), OpenAI include_usage style.
        lines.append(
            "data: "
            + json.dumps({"choices": [], "usage": {"completion_tokens": usage_tokens}})
        )
    if include_done:
        lines.append("data: [DONE]")
    return lines


def _err_resp(status_code, body='{"error":{"message":"err"}}', headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = body
    resp.headers = headers or {}
    resp.iter_lines.return_value = []
    return resp


def _build_client(max_retries=2, model="gemini-3.8-flash", keys=("test-key",)):
    cfg = APIConfig(
        base_url="http://x",
        model=model,
        gemini_models="",  # single Gemini model for deterministic tests
        max_retries=max_retries,
        timeout_s=5,
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=list(keys)), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""):
        return LLMClient(cfg)


def _build_fallback_client(max_retries=2):
    """Client with the OrcaRouter fallback provider enabled."""
    cfg = APIConfig(
        base_url="http://primary",
        model="gemini-3.8-flash",
        gemini_models="",
        fallback_base_url="http://fallback",
        fallback_model="deepseek/deepseek-v4-flash-free",
        enable_fallback=True,
        max_retries=max_retries,
        timeout_s=5,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["test-key"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_fallback_api_key", return_value="sk-orca-test"):
        return LLMClient(cfg)


# ---------------------------------------------------------------------------
# Test 1: complete response (single call, finish_reason=stop)
# ---------------------------------------------------------------------------
def test_complete_response():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        return _make_stream_resp(_sse(["Hello", " world"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Hello world", r.content
    assert r.finish_reason == "stop"
    assert len(calls) == 1, f"expected 1 call, got {len(calls)}"
    print("[OK] test_complete_response")


# ---------------------------------------------------------------------------
# Test 2: finish_reason=length triggers continuation
# ---------------------------------------------------------------------------
def test_truncation_continues():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        msgs = json["messages"]
        if len(msgs) == 1:
            return _make_stream_resp(_sse(["## Part one - ", "cut here"], finish="length"))
        return _make_stream_resp(_sse([" continued.", "\nEnd."], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert "Part one" in r.content
    assert "continued" in r.content
    assert "End" in r.content
    assert len(calls) == 2
    print("[OK] test_truncation_continues")


# ---------------------------------------------------------------------------
# Test 3: quota-exhausted 429 fails fast (NO retries, NO continuation)
# ---------------------------------------------------------------------------
def test_quota_exhausted_fails_fast():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        return _err_resp(
            429,
            body='{"error":{"code":429,"message":"You exceeded your current quota, please check your plan and billing details"}}',
        )

    c = _build_client(max_retries=3)
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except QuotaExhaustedError as e:
            assert len(calls) == 1, f"expected 1 call only, got {len(calls)}"
            assert "quota" in str(e).lower()
            print("[OK] test_quota_exhausted_fails_fast")
            return
    raise AssertionError("expected QuotaExhaustedError")


# ---------------------------------------------------------------------------
# Test 4: transient 429 honors Retry-After, then succeeds
# ---------------------------------------------------------------------------
def test_transient_429_with_retry_after():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        if len(calls) == 1:
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"rate exceeded"}}',
                headers={"Retry-After": "1"},
            )
        return _make_stream_resp(_sse(["OK"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep") as sleep_mock:
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "OK"
    assert len(calls) == 2
    # sleep should be called with a value >= Retry-After (1)
    sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
    assert any(s >= 1.0 for s in sleeps), f"expected sleep >= 1s, got {sleeps}"
    print("[OK] test_transient_429_with_retry_after")


# ---------------------------------------------------------------------------
# Test 5: 400 / 403 / 404 fail fast as LLMConfigError
# ---------------------------------------------------------------------------
def test_config_error_fails_fast():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        return _err_resp(404, body='{"error":{"code":404,"message":"model not found"}}')

    c = _build_client(max_retries=3)
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except LLMConfigError as e:
            assert len(calls) == 1
            print("[OK] test_config_error_fails_fast")
            return
    raise AssertionError("expected LLMConfigError")


# ---------------------------------------------------------------------------
# Test 6: dropped stream (no [DONE]) triggers continuation
# ---------------------------------------------------------------------------
def test_dropped_stream_continues():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        msgs = json["messages"]
        if len(msgs) == 1:
            # stream ends without [DONE]
            return _make_stream_resp(_sse(["Some content"], finish=None, include_done=False))
        return _make_stream_resp(_sse([" more text"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert "Some content" in r.content
    assert "more text" in r.content
    assert len(calls) == 2
    print("[OK] test_dropped_stream_continues")


# ---------------------------------------------------------------------------
# Test 7: reasoning_effort 400 -> retry once without it
# ---------------------------------------------------------------------------
def test_reasoning_effort_400_fallback():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        if json.get("reasoning_effort"):
            return _err_resp(400, body='{"error":{"message":"unsupported field"}}')
        return _make_stream_resp(_sse(["Worked"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Worked"
    assert len(calls) == 2
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]
    print("[OK] test_reasoning_effort_400_fallback")


# ---------------------------------------------------------------------------
# Test 8: _strip_reasoning still strips reasoning tags
# ---------------------------------------------------------------------------
def test_strip_reasoning_tags():
    out = LLMClient._strip_reasoning("<think>secret</think>visible")
    assert "secret" not in out
    assert "visible" in out
    print("[OK] test_strip_reasoning_tags")


# ---------------------------------------------------------------------------
# Test 9: 5xx retries with exponential backoff
# ---------------------------------------------------------------------------
def test_5xx_retries_then_succeeds():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        if len(calls) < 2:
            return _err_resp(503, body='{"error":{"message":"unavailable"}}')
        return _make_stream_resp(_sse(["Recovered"], finish="stop"))

    c = _build_client(max_retries=3)
    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep"):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Recovered"
    assert len(calls) == 2
    print("[OK] test_5xx_retries_then_succeeds")


# ---------------------------------------------------------------------------
# Test 10: continuation hits quota mid-stream -> QuotaExhaustedError propagates
# ---------------------------------------------------------------------------
def test_continuation_quota_propagates():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        msgs = json["messages"]
        if len(msgs) == 1:
            return _make_stream_resp(_sse(["Start "], finish="length"))
        # Continuation hits daily quota
        return _err_resp(
            429,
            body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
        )

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except QuotaExhaustedError:
            assert len(calls) == 2, f"expected 2 calls, got {len(calls)}"
            print("[OK] test_continuation_quota_propagates")
            return
    raise AssertionError("expected QuotaExhaustedError")


# ---------------------------------------------------------------------------
# Test 11: _looks_incomplete catches mid-JSON truncation
# ---------------------------------------------------------------------------
def test_looks_incomplete_json():
    assert LLMClient._looks_incomplete('{"a": 1, "b": "')
    assert LLMClient._looks_incomplete('{"a": 1,')
    assert not LLMClient._looks_incomplete('{"a": 1}')
    print("[OK] test_looks_incomplete_json")


# ---------------------------------------------------------------------------
# Test 12: _looks_incomplete catches unclosed code fence
# ---------------------------------------------------------------------------
def test_looks_incomplete_code_fence():
    assert LLMClient._looks_incomplete("```bash\necho hi")
    assert not LLMClient._looks_incomplete("```bash\necho hi\n```")
    print("[OK] test_looks_incomplete_code_fence")


# ---------------------------------------------------------------------------
# Test 13: _strip_preamble removes leaked planning outline
# ---------------------------------------------------------------------------
def test_strip_preamble_outline():
    text = (
        "), Stage 1 (Alert), Stage 2 (Triage), Stage 3 (Root Cause), "
        "Stage 4 (Remediation), Stage 5 (Communication).\n\n"
        "6.  **Refine Markdown Formatting**: Clean headers.\n\n"
        "# Post-Mortem Report: payment-gateway-service\n\nBody"
    )
    out = LLMClient._strip_preamble(text)
    assert out.startswith("# Post-Mortem Report"), out
    assert "Body" in out
    print("[OK] test_strip_preamble_outline")


# ---------------------------------------------------------------------------
# Test 14: _strip_preamble leaves legitimate intros untouched
# ---------------------------------------------------------------------------
def test_strip_preamble_keeps_legit_intro():
    text = "Welcome to the incident response. Here is our analysis.\n\n## Findings\n\nBody"
    out = LLMClient._strip_preamble(text)
    assert out == text, out
    print("[OK] test_strip_preamble_keeps_legit_intro")


# ---------------------------------------------------------------------------
# Test 15: mid-JSON truncation with finish_reason=stop still continues
# ---------------------------------------------------------------------------
def test_incomplete_content_continues_even_on_stop():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(json)
        msgs = json["messages"]
        if len(msgs) == 1:
            # finish_reason="stop" but content is cut mid-JSON
            return _make_stream_resp(_sse(['{"alerts": [{"name": '], finish="stop"))
        return _make_stream_resp(_sse(['"completed"}],"status": "ok"}'], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert "completed" in r.content
    assert r.content.strip().endswith("}")
    assert len(calls) == 2
    print("[OK] test_incomplete_content_continues_even_on_stop")


# ---------------------------------------------------------------------------
# Test 16: primary quota-exhausted -> OrcaRouter fallback serves the response
# ---------------------------------------------------------------------------
def test_fallback_on_primary_quota():
    urls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        urls.append(url)
        if url == "http://primary":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["Fallback answer"], finish="stop"))

    c = _build_fallback_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Fallback answer"
    assert r.model == "deepseek/deepseek-v4-flash-free"
    assert "http://primary" in urls
    assert "http://fallback" in urls
    print("[OK] test_fallback_on_primary_quota")


# ---------------------------------------------------------------------------
# Test 17: primary exhausts retries (5xx) -> fallback serves the response
# ---------------------------------------------------------------------------
def test_fallback_on_primary_persistent_5xx():
    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        if url == "http://primary":
            return _err_resp(503, body='{"error":{"message":"unavailable"}}')
        return _make_stream_resp(_sse(["Recovered via fallback"], finish="stop"))

    c = _build_fallback_client(max_retries=2)
    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep"):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Recovered via fallback"
    assert r.model == "deepseek/deepseek-v4-flash-free"
    print("[OK] test_fallback_on_primary_persistent_5xx")


# ---------------------------------------------------------------------------
# Test 18: fallback provider never carries the Gemini reasoning_effort field
# ---------------------------------------------------------------------------
def test_fallback_payload_has_no_reasoning_effort():
    payloads = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        payloads.append((url, json))
        if url == "http://primary":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["ok"], finish="stop"))

    c = _build_fallback_client()
    with patch.object(requests, "post", side_effect=mock):
        c.generate("test", max_new_tokens=100)

    fallback_payloads = [p for (u, p) in payloads if u == "http://fallback"]
    assert fallback_payloads, "fallback was never called"
    assert all("reasoning_effort" not in p for p in fallback_payloads)
    print("[OK] test_fallback_payload_has_no_reasoning_effort")


# ---------------------------------------------------------------------------
# Test 19: fallback disabled (no key) -> quota error propagates, no 2nd provider
# ---------------------------------------------------------------------------
def test_no_fallback_when_disabled():
    urls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        urls.append(url)
        return _err_resp(
            429,
            body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
        )

    c = _build_client(max_retries=3)  # fallback disabled
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except QuotaExhaustedError:
            assert all(u == "http://x" for u in urls)
            print("[OK] test_no_fallback_when_disabled")
            return
    raise AssertionError("expected QuotaExhaustedError")


# ---------------------------------------------------------------------------
# Test 20: primary succeeds -> fallback provider is never contacted
# ---------------------------------------------------------------------------
def test_primary_success_skips_fallback():
    urls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        urls.append(url)
        return _make_stream_resp(_sse(["Primary answer"], finish="stop"))

    c = _build_fallback_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Primary answer"
    assert r.model == "gemini-3.8-flash"
    assert "http://fallback" not in urls
    print("[OK] test_primary_success_skips_fallback")


# ---------------------------------------------------------------------------
# Test 21: provider usage.completion_tokens is used for the token count
# ---------------------------------------------------------------------------
def test_usage_tokens_reported():
    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        # single content chunk (chunk_count would be 1) but usage says 128
        return _make_stream_resp(
            _sse(["The full answer in one chunk"], finish="stop", usage_tokens=128)
        )

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "The full answer in one chunk"
    assert r.tokens_used == 128, r.tokens_used
    print("[OK] test_usage_tokens_reported")


# ---------------------------------------------------------------------------
# Test 22: single-chunk response without usage still reports > 0 tokens
# ---------------------------------------------------------------------------
def test_single_chunk_nonzero_tokens():
    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        # One content chunk, no usage summary -> must not report 0 tokens
        return _make_stream_resp(_sse(["hello there general kenobi"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "hello there general kenobi"
    assert r.tokens_used > 0, r.tokens_used
    print("[OK] test_single_chunk_nonzero_tokens")


# ---------------------------------------------------------------------------
# Test 23: stream_options.include_usage is present in the request payload
# ---------------------------------------------------------------------------
def test_payload_requests_usage():
    payloads = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        payloads.append(json)
        return _make_stream_resp(_sse(["ok"], finish="stop"))

    c = _build_client()
    with patch.object(requests, "post", side_effect=mock):
        c.generate("test", max_new_tokens=100)

    assert payloads[0].get("stream_options") == {"include_usage": True}
    print("[OK] test_payload_requests_usage")


# ---------------------------------------------------------------------------
# Test 24: OrcaRouter err_free_access_denied -> ProviderAccessError, fails fast
# ---------------------------------------------------------------------------
def test_orcarouter_access_denied_fails_fast():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        return _err_resp(
            429,
            body=(
                '{"error":{"code":"free_rate_limited","message":"Free models are '
                'not available to this account yet. They require the workspace '
                'owner to link a GitHub account that has been registered for some '
                'time.","metadata":{"reason":"err_free_access_denied",'
                '"retryable":false}}}'
            ),
        )

    c = _build_fallback_client(max_retries=3)
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except ProviderAccessError as e:
            msg = str(e).lower()
            assert "github" in msg, msg
            assert "orcarouter" in msg or "account" in msg
            # fail-fast: primary quota(1) + fallback access-denied(1), NO retries
            assert len(calls) <= 2, f"expected no retries, got {len(calls)} calls"
            print("[OK] test_orcarouter_access_denied_fails_fast")
            return
    raise AssertionError("expected ProviderAccessError")


# ---------------------------------------------------------------------------
# Test 25: OrcaRouter err_free_prompt_cap (400) -> ProviderAccessError fast
# ---------------------------------------------------------------------------
def test_orcarouter_prompt_cap_fails_fast():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        return _err_resp(
            400,
            body=(
                '{"error":{"type":"invalid_request_error","code":"free_rate_limited",'
                '"message":"prompt too large","metadata":{"reason":"err_free_prompt_cap",'
                '"retryable":false}}}'
            ),
        )

    c = _build_client(
        max_retries=3, model="deepseek/deepseek-v4-flash-free"
    )
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except ProviderAccessError as e:
            assert "prompt cap" in str(e).lower()
            assert len(calls) == 1, f"expected 1 call, got {len(calls)}"
            print("[OK] test_orcarouter_prompt_cap_fails_fast")
            return
    raise AssertionError("expected ProviderAccessError")


# ---------------------------------------------------------------------------
# Test 26: OrcaRouter err_free_rate remains transient (retry with Retry-After)
# ---------------------------------------------------------------------------
def test_orcarouter_free_rate_is_transient():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return _err_resp(
                429,
                body=(
                    '{"error":{"code":"free_rate_limited","message":"Free model '
                    'capacity is limited right now.","metadata":{"reason":'
                    '"err_free_rate","retry_after_seconds":37}}}'
                ),
                headers={"Retry-After": "37"},
            )
        return _make_stream_resp(_sse(["Recovered"], finish="stop"))

    c = _build_client(max_retries=2)
    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep") as sleep_mock:
        r = c.generate("test", max_new_tokens=100)

    assert r.content == "Recovered"
    sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
    assert any(s >= 1.0 for s in sleeps), sleeps
    print("[OK] test_orcarouter_free_rate_is_transient")


# ---------------------------------------------------------------------------
# Test 27: _parse_error_meta extracts code + metadata.reason
# ---------------------------------------------------------------------------
def test_parse_error_meta():
    code, reason = LLMClient._parse_error_meta(
        '{"error":{"code":"free_rate_limited","metadata":{"reason":"err_free_access_denied"}}}'
    )
    assert code == "free_rate_limited"
    assert reason == "err_free_access_denied"
    assert LLMClient._parse_error_meta("not json") == (None, None)
    assert LLMClient._parse_error_meta('{"error":"oops"}') == (None, None)
    print("[OK] test_parse_error_meta")


# ---------------------------------------------------------------------------
# Test 28: Gemini geo-restriction 400 -> ProviderAccessError with guidance
# ---------------------------------------------------------------------------
def test_gemini_geo_restriction_message():
    calls = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        return _err_resp(
            400,
            body='[{"error":{"code":400,"message":"User location is not supported '
                 'for the API use.","status":"FAILED_PRECONDITION"}}]',
        )

    c = _build_client(max_retries=3, model="gemini-3.8-flash")
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except ProviderAccessError as e:
            msg = str(e).lower()
            assert "location" in msg and "region" in msg
            print("[OK] test_gemini_geo_restriction_message")
            return
    raise AssertionError("expected ProviderAccessError")


# ---------------------------------------------------------------------------
# Test 29: Gemini model chain falls through to the next model
# ---------------------------------------------------------------------------
def test_gemini_model_chain_falls_through():
    models_called = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        models_called.append(json["model"])
        if json["model"] == "gemini-3.8-flash":
            return _err_resp(404, body='{"error":{"code":404,"message":"model not found"}}')
        return _make_stream_resp(_sse(["From 3.7"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="gemini-3.7-flash",
        max_retries=2,
        timeout_s=5,
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]):
        c = LLMClient(cfg)
    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=100)

    assert models_called == ["gemini-3.8-flash", "gemini-3.7-flash"]
    assert r.content == "From 3.7"
    assert r.model == "gemini-3.7-flash"
    print("[OK] test_gemini_model_chain_falls_through")


# ---------------------------------------------------------------------------
# Test 30: gemini_model_chain property dedupes and keeps GEMINI_MODEL first
# ---------------------------------------------------------------------------
def test_gemini_model_chain_property():
    cfg = APIConfig(
        model="gemini-3.8-flash",
        gemini_models="gemini-3.7-flash, gemini-3.8-flash ,gemini-3.6-flash",
    )
    assert cfg.gemini_model_chain == [
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
    ]
    single = APIConfig(model="gemini-3.8-flash", gemini_models="")
    assert single.gemini_model_chain == ["gemini-3.8-flash"]
    print("[OK] test_gemini_model_chain_property")


# ---------------------------------------------------------------------------
# Test 31: final error lists EVERY provider's failure (not just the last)
# ---------------------------------------------------------------------------
def test_error_summary_includes_all_providers():
    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        if url == "http://primary":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _err_resp(
            429,
            body='{"error":{"code":"free_rate_limited","message":"Free models are '
                 'not available to this account yet.","metadata":'
                 '{"reason":"err_free_access_denied","retryable":false}}}',
        )

    c = _build_fallback_client(max_retries=2)
    with patch.object(requests, "post", side_effect=mock):
        try:
            c.generate("test", max_new_tokens=100)
        except ProviderAccessError as e:
            msg = str(e)
            assert "gemini-3.8-flash" in msg, msg
            assert "orcarouter" in msg, msg
            assert "quota" in msg.lower(), msg
            print("[OK] test_error_summary_includes_all_providers")
            return
    raise AssertionError("expected ProviderAccessError")


# ---------------------------------------------------------------------------
# Test 32: multiple Gemini keys -> model-major provider order (no secrets leaked)
# ---------------------------------------------------------------------------
def test_multiple_gemini_keys_model_major_order():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="gemini-3.7-flash",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1", "k2"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""):
        c = LLMClient(cfg)

    assert c._provider_labels() == [
        "gemini-3.8-flash#1",
        "gemini-3.8-flash#2",
        "gemini-3.7-flash#1",
        "gemini-3.7-flash#2",
    ]
    # labels must never contain key material
    assert all("k1" not in lbl and "k2" not in lbl for lbl in c._provider_labels())
    print("[OK] test_multiple_gemini_keys_model_major_order")


# ---------------------------------------------------------------------------
# Test 33: second Gemini key is used when the first key's quota is exhausted
# ---------------------------------------------------------------------------
def test_second_gemini_key_used_when_first_exhausted():
    seen_auth: list[str] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        seen_auth.append(headers["Authorization"])
        if headers["Authorization"] == "Bearer k1":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["served by k2"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1", "k2"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""):
        c = LLMClient(cfg)

    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=50)

    assert r.content == "served by k2"
    assert seen_auth == ["Bearer k1", "Bearer k2"]
    print("[OK] test_second_gemini_key_used_when_first_exhausted")


# ---------------------------------------------------------------------------
# Test 34: AgentRouter sits between Gemini and OrcaRouter in the chain
# ---------------------------------------------------------------------------
def test_agentrouter_provider_order():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        agentrouter_base_url="http://agentrouter",
        agentrouter_model="deepseek-v4-flash",
        fallback_base_url="http://fallback",
        fallback_model="deepseek/deepseek-v4-flash-free",
        enable_fallback=True,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value="ar-key"), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_fallback_api_key", return_value="sk-orca-test"):
        c = LLMClient(cfg)

    assert c._provider_labels() == [
        "gemini-3.8-flash",
        "deepseek-v4-flash (agentrouter)",
        "deepseek/deepseek-v4-flash-free (orcarouter)",
    ]
    print("[OK] test_agentrouter_provider_order")


# ---------------------------------------------------------------------------
# Test 35: AgentRouter serves the response when Gemini is exhausted
# ---------------------------------------------------------------------------
def test_agentrouter_serves_after_gemini_fails():
    urls: list[str] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        urls.append(url)
        if url == "http://x":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["from agentrouter"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        agentrouter_base_url="http://agentrouter",
        agentrouter_model="deepseek-v4-flash",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value="ar-key"), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""):
        c = LLMClient(cfg)

    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=50)

    assert r.content == "from agentrouter"
    assert r.model == "deepseek-v4-flash"
    assert urls == ["http://x", "http://agentrouter"]
    print("[OK] test_agentrouter_serves_after_gemini_fails")


# ---------------------------------------------------------------------------
# Test 36: 401 fails fast (no retries) and the chain moves to the next provider
# ---------------------------------------------------------------------------
def test_401_fails_fast_and_falls_through():
    calls: list[str] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        if url == "http://x":
            return _err_resp(401, body='{"message":"UNAUTHENTICATED"}')
        return _make_stream_resp(_sse(["from agentrouter"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        agentrouter_base_url="http://agentrouter",
        agentrouter_model="deepseek-v4-flash",
        enable_fallback=False,
        max_retries=3,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value="ar-key"), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""):
        c = LLMClient(cfg)

    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep") as sleep_mock:
        r = c.generate("test", max_new_tokens=50)

    assert r.content == "from agentrouter"
    # 1 call for the 401 primary (no retries) + 1 for the secondary
    assert calls == ["http://x", "http://agentrouter"], calls
    assert sleep_mock.call_count == 0, "401 must not trigger backoff sleeps"
    print("[OK] test_401_fails_fast_and_falls_through")


# ---------------------------------------------------------------------------
# Test 37: FreeLLMAPI sits between Gemini and AgentRouter
# ---------------------------------------------------------------------------
def test_freellmapi_provider_order():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        freellmapi_base_url="http://freellmapi/v1/chat/completions",
        freellmapi_model="auto",
        agentrouter_base_url="http://agentrouter",
        agentrouter_model="deepseek-v4-flash",
        enable_fallback=True,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value="freellmapi-k"), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value="ar-key"), \
         patch("src.core.llm._resolve_fallback_api_key", return_value="sk-orca-test"):
        c = LLMClient(cfg)

    assert c._provider_labels() == [
        "gemini-3.8-flash",
        "auto (freellmapi)",
        "deepseek-v4-flash (agentrouter)",
        "deepseek/deepseek-v4-flash-free (orcarouter)",
    ]
    print("[OK] test_freellmapi_provider_order")


# ---------------------------------------------------------------------------
# Test 38: FreeLLMAPI serves the run when Gemini's quota is exhausted
# ---------------------------------------------------------------------------
def test_freellmapi_serves_after_gemini_quota():
    seen: list[tuple[str, int]] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        seen.append((url, json["max_tokens"]))
        if url == "http://x":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["from freellmapi"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        freellmapi_base_url="http://freellmapi",
        freellmapi_model="auto",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value="freellmapi-k"), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

    with patch.object(requests, "post", side_effect=mock):
        r = c.generate("test", max_new_tokens=1000)

    assert r.content == "from freellmapi"
    assert r.model == "auto"
    assert [u for u, _ in seen] == ["http://x", "http://freellmapi"]
    # Reasoning models routed by FreeLLMAPI get a scaled budget (x3, floor 8000)
    assert seen[1][1] >= 8000, seen[1][1]
    print("[OK] test_freellmapi_serves_after_gemini_quota")


# ---------------------------------------------------------------------------
# Test 39: LLM_EXTRA_PROVIDERS parsing (URL normalisation, env keys, junk)
# ---------------------------------------------------------------------------
def test_extra_providers_parsing():
    raw = json.dumps(
        [
            {
                "name": "groq",
                "base_url": "https://api.groq.com/openai/v1/",
                "model": "llama-3.3-70b-versatile",
                "api_key_env": "GROQ_API_KEY",
            },
            {
                "name": "local",
                "base_url": "http://127.0.0.1:8000/v1/chat/completions",
                "model": "qwen3",
                "api_key": "sk-local",
                "reasoning": True,
            },
            {"name": "no-key", "base_url": "http://x", "model": "m"},
            {"name": "no-model", "base_url": "http://x", "api_key": "k"},
            "not-a-dict",
        ]
    )

    def fake_env(name):
        return {"GROQ_API_KEY": "gsk-test"}.get(name, "")

    with patch("src.config.settings._resolve_env_key", side_effect=fake_env):
        parsed = APIConfig(extra_providers=raw).extra_provider_list

    assert [p["name"] for p in parsed] == ["groq", "local"]
    assert parsed[0]["base_url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert parsed[0]["api_key"] == "gsk-test"
    # Already a chat-completions URL -> unchanged
    assert parsed[1]["base_url"] == "http://127.0.0.1:8000/v1/chat/completions"
    assert parsed[1]["reasoning"] is True

    assert APIConfig(extra_providers="not json").extra_provider_list == []
    assert APIConfig(extra_providers='{"a": 1}').extra_provider_list == []
    print("[OK] test_extra_providers_parsing")


# ---------------------------------------------------------------------------
# Test 40: extra providers are tried before AgentRouter
# ---------------------------------------------------------------------------
def test_extra_provider_in_chain():
    raw = json.dumps(
        [
            {
                "name": "groq",
                "base_url": "https://api.groq.com/openai/v1",
                "model": "llama-3.3-70b-versatile",
                "api_key": "gsk-test",
                "reasoning": False,
            }
        ]
    )
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        extra_providers=raw,
        agentrouter_base_url="http://agentrouter",
        agentrouter_model="deepseek-v4-flash",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value="ar-key"):
        c = LLMClient(cfg)

    assert c._provider_labels() == [
        "gemini-3.8-flash",
        "llama-3.3-70b-versatile (groq)",
        "deepseek-v4-flash (agentrouter)",
    ]
    # Non-reasoning extra providers keep the requested budget
    payload = c._base_payload(c._providers[1], 1000)
    assert payload["max_tokens"] == 1000, payload["max_tokens"]
    print("[OK] test_extra_provider_in_chain")


# ---------------------------------------------------------------------------
# Test 40b: reasoning_effort is opt-in, and the budget cap is honoured
# ---------------------------------------------------------------------------
def test_reasoning_effort_is_opt_in_and_capped():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]):
        c = LLMClient(cfg)

    router = _Provider(
        name="tokenrouter",
        base_url="http://tr",
        model="deepseek/deepseek-v4.1-flash-1017-free",
        headers={},
        is_reasoning_model=True,
        token_scale=3.0,
        token_floor=8000,
        token_cap=6000,
        accepts_reasoning_effort=True,
    )
    payload = c._base_payload(router, 6000)
    # 6000 * 3 would be 18000; the advertised cap wins, or the model thinks
    # until the budget is gone and returns an empty answer.
    assert payload["max_tokens"] == 6000, payload["max_tokens"]
    assert payload["reasoning_effort"] == "low", payload

    # A DeepSeek router that rejects the field must never receive it.
    other = _Provider(
        name="orcarouter",
        base_url="http://o",
        model="deepseek/deepseek-v4-flash-free",
        headers={},
        is_reasoning_model=True,
        token_scale=3.0,
        token_floor=8000,
    )
    assert "reasoning_effort" not in c._base_payload(other, 1000)
    print("[OK] test_reasoning_effort_is_opt_in_and_capped")


# ---------------------------------------------------------------------------
# Test 41: an unreachable provider (e.g. FreeLLMAPI on a laptop) is skipped
# ---------------------------------------------------------------------------
def test_unreachable_provider_falls_through():
    calls: list[str] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        calls.append(url)
        if url == "http://freellmapi":
            raise requests.exceptions.ConnectionError("localhost refused")
        return _make_stream_resp(_sse(["from extras"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        freellmapi_base_url="http://freellmapi",
        extra_providers=json.dumps(
            [
                {
                    "name": "extras",
                    "base_url": "http://extras",
                    "model": "m1",
                    "api_key": "k",
                    "reasoning": False,
                }
            ]
        ),
        enable_fallback=False,
        max_retries=2,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value="freellmapi-k"), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep"):
        r = c.generate("test", max_new_tokens=50)

    assert r.content == "from extras"
    assert calls == [
        "http://freellmapi",
        "http://freellmapi",
        "http://extras/chat/completions",
    ], calls
    print("[OK] test_unreachable_provider_falls_through")


# ---------------------------------------------------------------------------
# Test 42: the chain can be built from free aggregators alone (no Gemini key)
# ---------------------------------------------------------------------------
def test_non_gemini_chain_without_gemini_key():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        freellmapi_base_url="http://freellmapi",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value="freellmapi-k"), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

    assert c._provider_labels() == ["auto (freellmapi)"]
    print("[OK] test_non_gemini_chain_without_gemini_key")


# ---------------------------------------------------------------------------
# Test 43: describe_provider_chain returns [] when nothing is configured
# ---------------------------------------------------------------------------
def test_describe_provider_chain_empty():
    from src.core.llm import describe_provider_chain

    cfg = APIConfig(extra_providers="", enable_fallback=False)
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_fallback_api_key", return_value=""):
        assert describe_provider_chain(cfg) == []
    print("[OK] test_describe_provider_chain_empty")


# ---------------------------------------------------------------------------
# Test 44: probe_providers reports per-provider health without raising
# ---------------------------------------------------------------------------
def test_probe_providers_reports_health():
    from src.core.llm import describe_provider_chain

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        if url == "http://x":
            return _err_resp(401, body='{"error":{"message":"invalid key"}}')
        resp = MagicMock()
        resp.status_code = 200
        resp.text = '{"choices":[{"message":{"content":"OK"}}]}'
        resp.headers = {}
        return resp

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        freellmapi_base_url="http://freellmapi",
        freellmapi_model="auto",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value="freellmapi-k"), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)
        assert describe_provider_chain(cfg) == ["gemini-3.8-flash", "auto (freellmapi)"]
        with patch.object(requests, "post", side_effect=mock):
            rows = c.probe_providers()

    assert [r["name"] for r in rows] == ["gemini", "freellmapi"]
    assert rows[0]["ok"] is False and rows[0]["status"] == 401
    assert rows[0]["detail"] == "invalid key", rows[0]["detail"]
    assert rows[1]["ok"] is True and rows[1]["status"] == 200
    print("[OK] test_probe_providers_reports_health")


# ---------------------------------------------------------------------------
# Test 45: built-in catalog exposes the keyless cloud providers
# ---------------------------------------------------------------------------
def test_cloud_catalog_keyless_entries():
    from src.config.settings import _resolve_catalog_providers

    with patch("src.config.settings._resolve_env_key", return_value=""):
        entries = _resolve_catalog_providers()

    by_name = {e["name"]: e for e in entries}
    assert set(by_name) == {
        "pollinations",
        "ovh",
        "ovh-qwen",
        "ovh-llama",
        "llm7",
        "kilo",
    }, by_name
    assert all(e["keyless"] and not e["api_key"] for e in entries)
    assert by_name["ovh"]["base_url"].endswith("/chat/completions")
    assert by_name["ovh"]["model"] == "gpt-oss-120b"
    print("[OK] test_cloud_catalog_keyless_entries")


# ---------------------------------------------------------------------------
# Test 46: key-gated free tiers join only when their key is configured
# ---------------------------------------------------------------------------
def test_cloud_catalog_key_gated_provider():
    from src.config.settings import _resolve_catalog_providers

    def fake_key(name):
        return "groq-key" if name == "GROQ_API_KEY" else ""

    with patch("src.config.settings._resolve_env_key", side_effect=fake_key):
        entries = _resolve_catalog_providers()

    names = [e["name"] for e in entries]
    assert "groq" in names and "nvidia" not in names, names
    groq = next(e for e in entries if e["name"] == "groq")
    assert groq["api_key"] == "groq-key" and not groq["keyless"]

    # A user-provided key outranks the shared anonymous tiers.
    cfg = APIConfig(
        model="gemini-3.8-flash", gemini_models="", enable_fallback=False
    )
    with patch("src.config.settings._resolve_env_key", side_effect=fake_key), \
         patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)
    assert c._provider_labels()[0] == "openai/gpt-oss-120b (groq)"
    assert c._provider_labels()[1:] == [
        "openai (pollinations, keyless)",
        "gpt-oss-120b (ovh, keyless)",
        "Qwen3.5-397B-A17B (ovh-qwen, keyless)",
        "Meta-Llama-3_3-70B-Instruct (ovh-llama, keyless)",
        "gpt-oss:20b (llm7, keyless)",
        "kilo-auto/free (kilo, keyless)",
    ], c._provider_labels()
    print("[OK] test_cloud_catalog_key_gated_provider")


# ---------------------------------------------------------------------------
# Test 47: blocked countries, the policy list and the disable list filter
# ---------------------------------------------------------------------------
def test_cloud_catalog_country_and_disable_filters():
    import src.config.settings as settings_module
    from src.config.provider_catalog import CloudProvider

    il_provider = CloudProvider(
        name="example-il",
        country="IL",
        base_url="https://il.example/v1",
        model="m1",
        docs_url="",
        keyless=True,
    )
    us_provider = CloudProvider(
        name="example-us",
        country="US",
        base_url="https://us.example/v1",
        model="m2",
        docs_url="",
        keyless=True,
    )
    catalog = (il_provider, us_provider)

    with patch.object(settings_module, "CATALOG", catalog), \
         patch("src.config.settings._resolve_env_key", return_value=""):
        names = [e["name"] for e in settings_module._resolve_catalog_providers()]
        assert names == ["example-us"], names

        names = [
            e["name"]
            for e in settings_module._resolve_catalog_providers(
                disabled_raw="example-us"
            )
        ]
        assert names == [], names

        names = [
            e["name"]
            for e in settings_module._resolve_catalog_providers(blocked_raw="none")
        ]
        assert names == ["example-il", "example-us"], names
    print("[OK] test_cloud_catalog_country_and_disable_filters")


# ---------------------------------------------------------------------------
# Test 48: keyless catalog serves the run after Gemini's quota is exhausted
# ---------------------------------------------------------------------------
def test_cloud_catalog_serves_after_gemini_quota():
    seen: list[tuple[str, dict]] = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
        seen.append((url, dict(headers or {})))
        if url == "http://x":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota"}}',
            )
        return _make_stream_resp(_sse(["from ovh"], finish="stop"))

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

        assert c._provider_labels()[:2] == [
            "gemini-3.8-flash",
            "openai (pollinations, keyless)",
        ]
        with patch.object(requests, "post", side_effect=mock):
            r = c.generate("test", max_new_tokens=1000)

    assert r.content == "from ovh"
    assert r.model == "openai"
    assert seen[1][0] == (
        "https://text.pollinations.ai/openai/v1/chat/completions"
    )
    # Keyless: no Authorization header is sent.
    assert "Authorization" not in seen[1][1], seen[1][1]
    print("[OK] test_cloud_catalog_serves_after_gemini_quota")


# ---------------------------------------------------------------------------
# Test 49: the catalog can be disabled through config
# ---------------------------------------------------------------------------
def test_cloud_catalog_disable_via_config():
    assert APIConfig(enable_cloud_catalog=False).catalog_provider_list == []
    print("[OK] test_cloud_catalog_disable_via_config")


# ---------------------------------------------------------------------------
# Test 50: diagnostics skip the shared anonymous tiers by default
# ---------------------------------------------------------------------------
def test_cloud_catalog_probe_skips_keyless():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

        def mock(url, headers=None, json=None, stream=None, timeout=None, **kwargs):
            return _err_resp(401, body='{"error":{"message":"invalid key"}}')

        with patch.object(requests, "post", side_effect=mock) as post:
            rows = c.probe_providers()

    keyless = [r for r in rows if r["keyless"]]
    assert len(keyless) == 6, rows
    assert all(r["ok"] is None and r.get("skipped") for r in keyless)
    # Only the keyed provider was actually probed.
    assert post.call_count == 1, post.call_count
    print("[OK] test_cloud_catalog_probe_skips_keyless")


# ---------------------------------------------------------------------------
# Test 51: keyless tiers rotate so per-model quotas are spread over stages
# ---------------------------------------------------------------------------
def test_cloud_catalog_rotates_keyless_tier():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["k1"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)
        first = [p.name for p in c._ordered_providers()]
        assert first[:5] == [
            "gemini",
            "pollinations",
            "ovh",
            "ovh-qwen",
            "ovh-llama",
        ], first

        c._keyless_offset = 1
        second = [p.name for p in c._ordered_providers()]
        assert second[0] == "gemini", second
        assert second[1] == "pollinations", second
        assert second[2:6] == [
            "ovh-qwen",
            "ovh-llama",
            "ovh",
            "llm7",
        ], second
    print("[OK] test_cloud_catalog_rotates_keyless_tier")


# ---------------------------------------------------------------------------
# Test 52: the anonymous prompt cap skips the tier without a request
# ---------------------------------------------------------------------------
def test_cloud_catalog_skips_oversized_prompt():
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""):
        c = LLMClient(cfg)

    pollinations = next(p for p in c._providers if p.name == "pollinations")
    assert pollinations.max_prompt_chars == 15000

    with patch.object(requests, "post") as post:
        with pytest.raises(llm_module.LLMConfigError) as excinfo:
            c._generate_with_provider(
                pollinations, "x" * 20000, max_new_tokens=100, max_retries=3
            )

    assert not post.called, "an oversized prompt must not be sent"
    assert "anonymous cap" in str(excinfo.value)
    print("[OK] test_cloud_catalog_skips_oversized_prompt")


# ---------------------------------------------------------------------------
# Test 53: an optional Pollinations key authenticates and lifts the cap
# ---------------------------------------------------------------------------
def test_cloud_catalog_optional_key_lifts_cap():
    import src.config.settings as settings_module

    def fake_key(name):
        return "pol-key" if name == "POLLINATIONS_API_KEY" else ""

    with patch("src.config.settings._resolve_env_key", side_effect=fake_key):
        entries = settings_module._resolve_catalog_providers()

    pollinations = next(e for e in entries if e["name"] == "pollinations")
    assert pollinations["api_key"] == "pol-key"
    assert pollinations["keyless"] is True  # still anonymous *capable*

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch(
             "src.core.llm._resolve_catalog_providers",
             return_value=[pollinations],
         ):
        c = LLMClient(cfg)

    provider = c._providers[0]
    assert provider.name == "pollinations"
    assert not provider.keyless, "a keyed tier is not anonymous"
    assert provider.max_prompt_chars == 0, "the key lifts the prompt cap"
    assert provider.headers["Authorization"] == "Bearer pol-key"
    print("[OK] test_cloud_catalog_optional_key_lifts_cap")


# ---------------------------------------------------------------------------
# Test 54: GigaChat (Russia-friendly free tier) joins with an OAuth token
# ---------------------------------------------------------------------------
def test_cloud_catalog_gigachat_oauth_provider():
    import src.config.settings as settings_module
    import src.core.gigachat as gigachat

    gigachat.reset_token_cache()

    def fake_key(name):
        return "auth-key" if name == "GIGACHAT_AUTHORIZATION_KEY" else ""

    with patch("src.config.settings._resolve_env_key", side_effect=fake_key):
        entries = settings_module._resolve_catalog_providers()

    entry = next(e for e in entries if e["name"] == "gigachat")
    assert entry["api_key"] == "auth-key"
    assert entry["model"] == "GigaChat-2"
    assert entry["scope"] == "GIGACHAT_API_PERS"
    assert entry["base_url"] == "https://api.giga.chat/v1/chat/completions"

    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_catalog_providers", return_value=[entry]):
        c = LLMClient(cfg)

    provider = c._providers[0]
    assert provider.name == "gigachat"
    assert provider.supports_stream_options is False
    assert str(provider.verify).endswith("russian_trusted_ca.pem")

    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {
        "access_token": "oauth-token",
        "expires_at": 9_999_999_999_000,
    }
    with patch("src.core.gigachat.requests.post", return_value=token_resp) as post:
        headers = provider.auth_headers()
        again = provider.auth_headers()

    assert headers["Authorization"] == "Bearer oauth-token"
    assert headers["Content-Type"] == "application/json"
    assert again["Authorization"] == "Bearer oauth-token"
    assert post.call_count == 1, "the token is cached until it expires"
    kwargs = post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Basic auth-key"
    assert kwargs["data"] == {"scope": "GIGACHAT_API_PERS"}
    print("[OK] test_cloud_catalog_gigachat_oauth_provider")


# ---------------------------------------------------------------------------
# Test 55: GigaChat accepts a client id/secret pair (derives the auth key)
# ---------------------------------------------------------------------------
def test_cloud_catalog_gigachat_client_credentials():
    import base64
    import src.config.settings as settings_module

    values = {
        "GIGACHAT_CLIENT_ID": "client-id",
        "GIGACHAT_CLIENT_SECRET": "client-secret",
    }

    with patch(
        "src.config.settings._resolve_env_key",
        side_effect=lambda name: values.get(name, ""),
    ):
        entries = settings_module._resolve_catalog_providers()

    entry = next(e for e in entries if e["name"] == "gigachat")
    expected = base64.b64encode(b"client-id:client-secret").decode()
    assert entry["api_key"] == expected
    print("[OK] test_cloud_catalog_gigachat_client_credentials")


# ---------------------------------------------------------------------------
# Test 56: a rejected GigaChat key fails fast and names the fix
# ---------------------------------------------------------------------------
def test_cloud_catalog_gigachat_auth_error_fails_fast():
    import src.core.gigachat as gigachat

    gigachat.reset_token_cache()

    entry = {
        "name": "gigachat",
        "base_url": "https://api.giga.chat/v1/chat/completions",
        "model": "GigaChat-2",
        "api_key": "bad-key",
        "keyless": False,
        "reasoning": False,
        "max_output_tokens": 8192,
        "max_prompt_chars": 0,
        "auth": "gigachat",
        "scope": "GIGACHAT_API_PERS",
    }
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
        max_retries=1,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_catalog_providers", return_value=[entry]):
        c = LLMClient(cfg)

    token_resp = MagicMock()
    token_resp.status_code = 401
    token_resp.text = '{"message":"Unauthorized"}'
    with patch("src.core.gigachat.requests.post", return_value=token_resp):
        with pytest.raises(ProviderAccessError) as exc:
            c.generate("hello", max_new_tokens=10)

    assert "GigaChat rejected the authorization key" in str(exc.value)
    print("[OK] test_cloud_catalog_gigachat_auth_error_fails_fast")


# ---------------------------------------------------------------------------
# Test 57: a GigaChat run streams without OpenAI-only fields
# ---------------------------------------------------------------------------
def test_cloud_catalog_gigachat_streams_without_stream_options():
    import src.core.gigachat as gigachat

    gigachat.reset_token_cache()

    entry = {
        "name": "gigachat",
        "base_url": "https://api.giga.chat/v1/chat/completions",
        "model": "GigaChat-2",
        "api_key": "auth-key",
        "keyless": False,
        "reasoning": False,
        "max_output_tokens": 8192,
        "max_prompt_chars": 0,
        "auth": "gigachat",
        "scope": "GIGACHAT_API_PERS",
    }
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
        max_retries=1,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=[]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_catalog_providers", return_value=[entry]):
        c = LLMClient(cfg)

    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {
        "access_token": "oauth-token",
        "expires_at": 9_999_999_999_000,
    }

    chat_calls = []

    def fake_post(url, headers=None, json=None, stream=None, timeout=None, **kw):
        if url == gigachat.TOKEN_URL:
            return token_resp
        chat_calls.append({"headers": dict(headers or {}), "payload": dict(json or {}), "kwargs": kw})
        return _make_stream_resp(_sse(["postmortem text"], finish="stop"))

    with patch("src.core.gigachat.requests.post", side_effect=fake_post), \
         patch("src.core.llm.requests.post", side_effect=fake_post):
        resp = c.generate("write a postmortem", max_new_tokens=500)

    assert resp.content == "postmortem text"
    assert len(chat_calls) == 1
    call = chat_calls[0]
    assert call["headers"]["Authorization"] == "Bearer oauth-token"
    assert "stream_options" not in call["payload"]
    assert call["payload"]["max_tokens"] <= 8192
    assert str(call["kwargs"]["verify"]).endswith("russian_trusted_ca.pem")
    print("[OK] test_cloud_catalog_gigachat_streams_without_stream_options")


# ---------------------------------------------------------------------------
# Test 58: an exhausted provider is parked, so later stages skip it
# ---------------------------------------------------------------------------
def test_cloud_catalog_parks_quota_exhausted_provider():
    entry = {
        "name": "gigachat",
        "base_url": "http://giga",
        "model": "GigaChat-2",
        "api_key": "key",
        "keyless": False,
        "reasoning": False,
        "max_output_tokens": 8192,
        "max_prompt_chars": 0,
    }
    cfg = APIConfig(
        base_url="http://x",
        model="gemini-3.8-flash",
        gemini_models="",
        enable_fallback=False,
        max_retries=2,
    )
    with patch("src.core.llm._resolve_api_keys", return_value=["gemini-key"]), \
         patch("src.core.llm._resolve_freellmapi_api_key", return_value=""), \
         patch("src.core.llm._resolve_agentrouter_api_key", return_value=""), \
         patch("src.core.llm._resolve_catalog_providers", return_value=[entry]):
        c = LLMClient(cfg)

    hits = []

    def mock(url, headers=None, json=None, stream=None, timeout=None, **kw):
        hits.append(url)
        if url == "http://x":
            return _err_resp(
                429,
                body='{"error":{"code":429,"message":"You exceeded your current quota."}}',
            )
        return _make_stream_resp(_sse(["ok"], finish="stop"))

    with patch.object(requests, "post", side_effect=mock):
        first = c.generate("one", max_new_tokens=10)
        second = c.generate("two", max_new_tokens=10)

    assert first.content == "ok"
    assert second.content == "ok"
    assert hits.count("http://x") == 1, "second stage must not re-probe Gemini"
    print("[OK] test_cloud_catalog_parks_quota_exhausted_provider")


# ---------------------------------------------------------------------------
# Test 59: a silent stream costs one read timeout, not one per retry
# ---------------------------------------------------------------------------
def test_timeout_moves_on_without_repeating_the_full_timeout():
    c = _build_client(max_retries=3)
    urls = []

    def mock(url, **kw):
        urls.append(url)
        raise requests.exceptions.ReadTimeout("stream went silent")

    with patch.object(requests, "post", side_effect=mock), \
         patch("src.core.llm.time.sleep"):
        with pytest.raises(RuntimeError):
            c.generate("test", max_new_tokens=10)

    assert len(urls) == 1, f"expected one attempt, got {len(urls)}"
    assert c._providers[0].parked_until > 0
    print("[OK] test_timeout_moves_on_without_repeating_the_full_timeout")


# ---------------------------------------------------------------------------
# Test 60: when everything is parked, the chain sweeps again
# ---------------------------------------------------------------------------
def test_all_parked_providers_are_probed_again():
    c = _build_client(max_retries=1)
    hits = []

    def mock(url, **kw):
        hits.append(url)
        return _err_resp(
            429, body='{"error":{"code":429,"message":"quota exceeded"}}'
        )

    with patch.object(requests, "post", side_effect=mock):
        with pytest.raises(QuotaExhaustedError):
            c.generate("one", max_new_tokens=10)
        with pytest.raises(QuotaExhaustedError):
            c.generate("two", max_new_tokens=10)

    assert len(hits) == 2, "a fully parked chain must still issue a request"
    print("[OK] test_all_parked_providers_are_probed_again")


def test_stream_wall_clock_deadline_parks_provider():
    from src.core.llm import StreamDeadlineExceeded

    resp = MagicMock()
    resp.iter_lines.return_value = [
        b'data: {"choices":[{"delta":{"reasoning_content":"still thinking"}}]}'
    ] * 3

    # Start at t=0, then the second line is observed 601 s later.
    ticks = iter([0.0, 0.0, 601.0])
    with patch(
        "src.core.llm.time.monotonic", side_effect=lambda: next(ticks)
    ):
        with pytest.raises(StreamDeadlineExceeded):
            LLMClient._consume_stream(resp, deadline_s=600.0)

    resp.close.assert_called_once()
    print("[OK] test_stream_wall_clock_deadline_parks_provider")


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import src.core.llm as _llm

    # The hand-run harness has no pytest fixture: disable the keyless catalog
    # for the legacy assertions, then restore it for the catalog tests.
    _llm._resolve_catalog_providers = lambda *a, **k: []

    test_complete_response()
    test_truncation_continues()
    test_quota_exhausted_fails_fast()
    test_transient_429_with_retry_after()
    test_config_error_fails_fast()
    test_dropped_stream_continues()
    test_reasoning_effort_400_fallback()
    test_strip_reasoning_tags()
    test_5xx_retries_then_succeeds()
    test_continuation_quota_propagates()
    test_looks_incomplete_json()
    test_looks_incomplete_code_fence()
    test_strip_preamble_outline()
    test_strip_preamble_keeps_legit_intro()
    test_incomplete_content_continues_even_on_stop()
    test_fallback_on_primary_quota()
    test_fallback_on_primary_persistent_5xx()
    test_fallback_payload_has_no_reasoning_effort()
    test_no_fallback_when_disabled()
    test_primary_success_skips_fallback()
    test_usage_tokens_reported()
    test_single_chunk_nonzero_tokens()
    test_payload_requests_usage()
    test_orcarouter_access_denied_fails_fast()
    test_orcarouter_prompt_cap_fails_fast()
    test_orcarouter_free_rate_is_transient()
    test_parse_error_meta()
    test_gemini_geo_restriction_message()
    test_gemini_model_chain_falls_through()
    test_gemini_model_chain_property()
    test_error_summary_includes_all_providers()
    test_multiple_gemini_keys_model_major_order()
    test_second_gemini_key_used_when_first_exhausted()
    test_agentrouter_provider_order()
    test_agentrouter_serves_after_gemini_fails()
    test_401_fails_fast_and_falls_through()
    test_freellmapi_provider_order()
    test_freellmapi_serves_after_gemini_quota()
    test_extra_providers_parsing()
    test_extra_provider_in_chain()
    test_unreachable_provider_falls_through()
    test_non_gemini_chain_without_gemini_key()
    test_describe_provider_chain_empty()
    test_probe_providers_reports_health()
    test_stream_wall_clock_deadline_parks_provider()

    from src.config.settings import _resolve_catalog_providers as _catalog

    _llm._resolve_catalog_providers = _catalog
    test_cloud_catalog_keyless_entries()
    test_cloud_catalog_key_gated_provider()
    test_cloud_catalog_country_and_disable_filters()
    test_cloud_catalog_serves_after_gemini_quota()
    test_cloud_catalog_disable_via_config()
    test_cloud_catalog_probe_skips_keyless()
    test_cloud_catalog_rotates_keyless_tier()
    test_cloud_catalog_skips_oversized_prompt()
    test_cloud_catalog_optional_key_lifts_cap()
    test_cloud_catalog_gigachat_oauth_provider()
    test_cloud_catalog_gigachat_client_credentials()
    test_cloud_catalog_gigachat_auth_error_fails_fast()
    test_cloud_catalog_gigachat_streams_without_stream_options()
    print("\n=== ALL 57 TESTS PASSED ===")
