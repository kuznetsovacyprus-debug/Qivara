"""Provider adapters. Real adapters perform HTTP calls only when the router allows live calls.

* openai_compatible: any /chat/completions API (OpenAI, DeepSeek, Qwen DashScope compatible mode, ...).
* anthropic: Claude Messages API through the official `anthropic` SDK.
* gemini: Google Generative Language API generateContent.
* mock: deterministic, offline. For development and tests only; every call is flagged is_mock.
"""
import hashlib
import json
import time
from collections.abc import Callable

import httpx

from app.core.errors import ProviderError
from app.services.ai.base import AIRequest, AIResponse, ProviderAdapter, ProviderConfig

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def _http_error(provider: str, status: int, body: str, retry_after: str | None = None) -> ProviderError:
    details = {"status": status}
    try:
        if retry_after:
            details["retry_after"] = float(retry_after)
    except ValueError:
        pass
    low = (body or "").lower()
    if status == 402 or "insufficient balance" in low or "insufficient_quota" in low:
        details["error_type"] = "insufficient_balance"
    elif status in (400, 413) and ("context" in low and ("length" in low or "window" in low or "too long" in low)):
        details["error_type"] = "context_overflow"
    elif status in (404,) and "model" in low:
        details["error_type"] = "model_unavailable"
    return ProviderError(f"{provider} HTTP {status}: {body[:300]}", code=f"http_{status}",
                         retryable=status in RETRYABLE_STATUS, details=details)


def _net_error(provider: str, e: Exception) -> ProviderError:
    """Connection never made -> safe to retry. Anything after the request may have been sent (read timeout, dropped
    connection) -> outcome unknown: the provider may have processed and billed it, so it is never retried blindly."""
    if isinstance(e, httpx.ConnectTimeout | httpx.ConnectError | httpx.PoolTimeout):
        return ProviderError(f"{provider} connection failed: {type(e).__name__}", code="connect_failed",
                             retryable=True, details={"error_type": "connect_failed", "sent": False})
    kind = "timeout" if isinstance(e, httpx.TimeoutException) else "network"
    return ProviderError(f"{provider} {kind} after sending ({type(e).__name__}); outcome unknown", code=kind,
                         retryable=False, details={"error_type": "outcome_unknown", "sent": True})


def auth_headers(cfg: ProviderConfig) -> dict:
    """Headers for an OpenAI-compatible API, by the provider's authentication type. The key only ever goes here."""
    extra = dict(cfg.extra.get("headers") or {})
    t = cfg.auth_type or "bearer"
    if t == "none" or not cfg.api_key:
        return extra
    if t == "x-api-key":
        return {"x-api-key": cfg.api_key, **extra}
    if t == "x-goog-api-key":
        return {"x-goog-api-key": cfg.api_key, **extra}
    return {"Authorization": f"Bearer {cfg.api_key}", **extra}


def _oa_content(m):
    if not getattr(m, "images", None):
        return m.content
    return [{"type": "text", "text": m.content}] + [{"type": "image_url", "image_url": {"url": u}} for u in m.images]


class OpenAICompatibleAdapter(ProviderAdapter):
    kind = "openai_compatible"

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    def complete(self, cfg, model_name, req, body_params, max_tokens):
        if not cfg.base_url:
            raise ProviderError(f"Provider {cfg.name} has no base_url", code="config")
        msgs = []
        if req.system:
            msgs.append({"role": "system", "content": req.system})
        msgs += [{"role": m.role, "content": _oa_content(m)} for m in req.messages]
        body = {"model": model_name, "messages": msgs, cfg.extra.get("max_tokens_field", "max_tokens"): max_tokens,
                **body_params}
        if req.json_mode:
            body.setdefault("response_format", {"type": "json_object"})
        headers = auth_headers(cfg)
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=cfg.timeout, transport=self.transport) as c:
                r = c.post(cfg.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as e:
            raise _net_error(cfg.name, e) from e
        if r.status_code != 200:
            raise _http_error(cfg.name, r.status_code, r.text, r.headers.get("retry-after"))
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        usage = data.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or usage.get("prompt_cache_hit_tokens", 0)
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        return AIResponse(reasoning_tokens=reasoning, usage_reported=bool(usage),
            text=(choice.get("message") or {}).get("content") or "", input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0), model_name=data.get("model", model_name),
            provider_name=cfg.name, stop_reason=choice.get("finish_reason"),
            latency_ms=int((time.monotonic() - t0) * 1000), cached_input_tokens=cached or 0,
        )


    def _post(self, cfg, path: str, body: dict) -> tuple[dict, int]:
        if not cfg.base_url:
            raise ProviderError(f"Provider {cfg.name} has no base_url", code="config")
        headers = auth_headers(cfg)
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=cfg.timeout, transport=self.transport) as c:
                r = c.post(cfg.base_url.rstrip("/") + path, json=body, headers=headers)
        except httpx.HTTPError as e:
            raise _net_error(cfg.name, e) from e
        if r.status_code != 200:
            raise _http_error(cfg.name, r.status_code, r.text, r.headers.get("retry-after"))
        return r.json(), int((time.monotonic() - t0) * 1000)

    def embed(self, cfg, model_name, req, body_params):
        data, ms = self._post(cfg, "/embeddings", {"model": model_name, "input": req.inputs, **body_params})
        vecs = [d.get("embedding") for d in sorted(data.get("data") or [], key=lambda d: d.get("index", 0))]
        usage = data.get("usage") or {}
        return AIResponse(text="", input_tokens=usage.get("prompt_tokens", usage.get("total_tokens", 0)),
                          output_tokens=0, model_name=data.get("model", model_name), provider_name=cfg.name,
                          latency_ms=ms, embeddings=vecs)

    def image(self, cfg, model_name, req, body_params):
        import base64

        out, ms_total, usage_in, usage_out = [], 0, 0, 0
        for prompt in req.inputs:
            body = {"model": model_name, "prompt": prompt, "n": 1, **body_params}
            if req.image_size:
                body["size"] = req.image_size
            data, ms = self._post(cfg, "/images/generations", body)
            ms_total += ms
            usage = data.get("usage") or {}
            usage_in += usage.get("input_tokens", 0)
            usage_out += usage.get("output_tokens", 0)
            item = (data.get("data") or [{}])[0]
            if item.get("b64_json"):
                out.append(base64.b64decode(item["b64_json"]))
            elif item.get("url"):  # some gateways return a short-lived URL instead of bytes
                try:
                    with httpx.Client(timeout=cfg.timeout, transport=self.transport) as c:
                        rr = c.get(item["url"])
                    out.append(rr.content if rr.status_code == 200 else b"")
                except httpx.HTTPError:
                    out.append(b"")
            else:
                out.append(b"")
        return AIResponse(text="", input_tokens=usage_in, output_tokens=usage_out, model_name=model_name,
                          provider_name=cfg.name, latency_ms=ms_total, images=out,
                          units=sum(1 for b in out if b))


class AnthropicAdapter(ProviderAdapter):
    kind = "anthropic"

    def __init__(self, client_factory: Callable | None = None):
        self.client_factory = client_factory

    def _client(self, cfg: ProviderConfig):
        if self.client_factory:
            return self.client_factory(cfg)
        import anthropic

        # the router does the retrying (only where it is safe); the SDK must not retry on its own
        kw = {"api_key": cfg.api_key, "timeout": cfg.timeout, "max_retries": int(cfg.extra.get("max_retries", 0))}
        if cfg.base_url:
            kw["base_url"] = cfg.base_url
        return anthropic.Anthropic(**kw)

    def complete(self, cfg, model_name, req, body_params, max_tokens):
        import anthropic

        client = self._client(cfg)
        kwargs = {"model": model_name, "max_tokens": max_tokens,
                  "messages": [{"role": m.role, "content": _an_content(m)} for m in req.messages], **body_params}
        if req.system:
            kwargs["system"] = req.system
        t0 = time.monotonic()
        try:
            if max_tokens > 16000:  # long outputs: stream so the SDK's long-request guard never refuses
                with client.messages.stream(**kwargs) as stream:
                    resp = stream.get_final_message()
            else:
                resp = client.messages.create(**kwargs)
        except anthropic.RateLimitError as e:
            raise ProviderError(f"{cfg.name} rate limited", code="http_429", retryable=True) from e
        except anthropic.APIStatusError as e:
            raise _http_error(cfg.name, e.status_code, str(e)) from e
        except anthropic.APITimeoutError as e:
            raise _net_error(cfg.name, httpx.ReadTimeout("timeout")) from e
        except anthropic.APIConnectionError as e:
            cause = e.__cause__ if isinstance(e.__cause__, httpx.HTTPError) else httpx.ReadError("connection error")
            raise _net_error(cfg.name, cause) from e
        if resp.stop_reason == "refusal":
            raise ProviderError(f"{cfg.name} declined the request (refusal)", code="refusal", retryable=False)
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        u = resp.usage
        cached = getattr(u, "cache_read_input_tokens", 0) or 0
        created = getattr(u, "cache_creation_input_tokens", 0) or 0
        return AIResponse(
            text=text, input_tokens=(u.input_tokens or 0) + cached + created, output_tokens=u.output_tokens or 0,
            model_name=resp.model, provider_name=cfg.name, stop_reason=resp.stop_reason,
            latency_ms=int((time.monotonic() - t0) * 1000), cached_input_tokens=cached,
        )


def _an_content(m):
    if not getattr(m, "images", None):
        return m.content
    parts = []
    for u in m.images:
        if u.startswith("data:"):
            head, data = u.split(",", 1)
            parts.append({"type": "image", "source": {"type": "base64", "media_type": head[5:].split(";")[0],
                                                       "data": data}})
        else:
            parts.append({"type": "image", "source": {"type": "url", "url": u}})
    return parts + [{"type": "text", "text": m.content}]


class GeminiAdapter(ProviderAdapter):
    kind = "gemini"

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    def complete(self, cfg, model_name, req, body_params, max_tokens):
        base = (cfg.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        contents = [{"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
                    for m in req.messages]
        gen = {"maxOutputTokens": max_tokens, **body_params.get("generationConfig", {})}
        if req.json_mode:
            gen.setdefault("responseMimeType", "application/json")
        body = {"contents": contents, "generationConfig": gen,
                **{k: v for k, v in body_params.items() if k != "generationConfig"}}
        if req.system:
            body["systemInstruction"] = {"parts": [{"text": req.system}]}
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=cfg.timeout, transport=self.transport) as c:
                r = c.post(f"{base}/models/{model_name}:generateContent", json=body,
                           headers={"x-goog-api-key": cfg.api_key or ""})
        except httpx.HTTPError as e:
            raise _net_error(cfg.name, e) from e
        if r.status_code != 200:
            raise _http_error(cfg.name, r.status_code, r.text, r.headers.get("retry-after"))
        data = r.json()
        cands = data.get("candidates") or []
        if not cands:
            fb = data.get("promptFeedback", {})
            raise ProviderError(f"{cfg.name} returned no candidates: {fb}", code="blocked", retryable=False)
        parts = (cands[0].get("content") or {}).get("parts") or []
        um = data.get("usageMetadata") or {}
        return AIResponse(reasoning_tokens=um.get("thoughtsTokenCount", 0) or 0, usage_reported=bool(um),
            text="".join(p.get("text", "") for p in parts), input_tokens=um.get("promptTokenCount", 0),
            output_tokens=um.get("candidatesTokenCount", 0) + um.get("thoughtsTokenCount", 0),
            model_name=model_name, provider_name=cfg.name, stop_reason=cands[0].get("finishReason"),
            latency_ms=int((time.monotonic() - t0) * 1000), cached_input_tokens=um.get("cachedContentTokenCount", 0),
        )


MockResponder = Callable[[AIRequest], str]
_mock_responders: dict[str, MockResponder] = {}


def register_mock_responder(task_type: str, fn: MockResponder) -> None:
    """Tests and development fixtures can script mock output per task type."""
    _mock_responders[task_type] = fn


def clear_mock_responders() -> None:
    _mock_responders.clear()


class MockAdapter(ProviderAdapter):
    """Deterministic offline provider. NOT a translation engine: output is labelled [MOCK]."""

    kind = "mock"
    is_mock = True

    def complete(self, cfg, model_name, req, body_params, max_tokens):
        if cfg.extra.get("fail_with_status"):
            st = int(cfg.extra["fail_with_status"])
            raise _http_error(cfg.name, st, "mock configured failure")
        prompt = "\n".join(m.content for m in req.messages)
        fn = _mock_responders.get(req.task_type)
        if fn:
            text = fn(req)
        elif req.json_mode:
            text = json.dumps({"mock": True, "task_type": req.task_type,
                               "digest": hashlib.sha256(prompt.encode()).hexdigest()[:16]})
        else:
            text = f"[MOCK {req.task_type}] " + hashlib.sha256(prompt.encode()).hexdigest()[:16]
        from app.services.ai.pricing import estimate_tokens

        return AIResponse(text=text, input_tokens=estimate_tokens((req.system or "") + prompt),
                          output_tokens=estimate_tokens(text), model_name=model_name, provider_name=cfg.name,
                          stop_reason="end_turn", latency_ms=1, is_mock=True)


def _mock_embed(self, cfg, model_name, req, body_params):
    from app.services.ai.pricing import estimate_tokens

    dim = int(cfg.extra.get("embedding_dim", 64))
    vecs = []
    for t in req.inputs:  # deterministic bag-of-characters vector: similar texts get similar vectors
        v = [0.0] * dim
        for ch in t:
            v[ord(ch) % dim] += 1.0
        n = sum(x * x for x in v) ** 0.5 or 1.0
        vecs.append([x / n for x in v])
    return AIResponse(text="", input_tokens=sum(estimate_tokens(t) for t in req.inputs), output_tokens=0,
                      model_name=model_name, provider_name=cfg.name, latency_ms=1, is_mock=True, embeddings=vecs)


def _mock_image(self, cfg, model_name, req, body_params):
    import io

    from PIL import Image, ImageDraw

    out = []
    for p in req.inputs:  # a labelled placeholder, never presented as an illustration: lifecycle stays mock
        w, h = (int(x) for x in (req.image_size or "320x180").split("x"))
        img = Image.new("RGB", (w, h), (90, 90, 90))
        ImageDraw.Draw(img).text((8, 8), "[MOCK] " + hashlib.sha256(p.encode()).hexdigest()[:8], fill=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        out.append(buf.getvalue())
    return AIResponse(text="", input_tokens=0, output_tokens=0, model_name=model_name, provider_name=cfg.name,
                      latency_ms=1, is_mock=True, images=out, units=len(out))


MockAdapter.embed = _mock_embed
MockAdapter.image = _mock_image

ADAPTERS: dict[str, ProviderAdapter] = {
    "openai_compatible": OpenAICompatibleAdapter(),
    "anthropic": AnthropicAdapter(),
    "gemini": GeminiAdapter(),
    "mock": MockAdapter(),
}


# ---------------------------------------------------------------- free availability checks (no generation)

def list_models(kind: str, cfg: ProviderConfig, transport: httpx.BaseTransport | None = None) -> list[dict]:
    """The provider's own model list. Costs nothing: no tokens are generated. Keys go only in headers and
    never appear in returned data or errors."""
    if kind == "mock":
        return [{"id": "mock-model"}]
    if kind == "openai_compatible" and cfg.extra.get("public_models_url"):
        try:
            with httpx.Client(timeout=min(cfg.timeout, 30), transport=transport) as c:
                return _gateway_models(c, cfg)
        except httpx.TimeoutException as e:
            raise ProviderError(f"{cfg.name} timeout", code="timeout", retryable=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"{cfg.name} network error: {type(e).__name__}", code="network", retryable=True) from e
    if not cfg.api_key:
        raise ProviderError(f"{cfg.name}: API key not configured", code="no_key")
    try:
        with httpx.Client(timeout=min(cfg.timeout, 30), transport=transport) as c:
            if kind == "openai_compatible":
                if not cfg.base_url:
                    raise ProviderError(f"Provider {cfg.name} has no base_url", code="config")
                r = c.get(cfg.base_url.rstrip("/") + "/models",
                          headers=auth_headers(cfg))
                if r.status_code != 200:
                    raise _http_error(cfg.name, r.status_code, r.text)
                return [{"id": m.get("id"), "owned_by": m.get("owned_by")} for m in r.json().get("data") or []]
            if kind == "anthropic":
                base = (cfg.base_url or "https://api.anthropic.com").rstrip("/")
                out, after = [], None
                for _ in range(10):
                    params = {"limit": 1000, **({"after_id": after} if after else {})}
                    r = c.get(f"{base}/v1/models", params=params,
                              headers={"x-api-key": cfg.api_key, "anthropic-version": "2023-06-01"})
                    if r.status_code != 200:
                        raise _http_error(cfg.name, r.status_code, r.text)
                    d = r.json()
                    out += [{"id": m.get("id"), "display_name": m.get("display_name"),
                             "context_window": m.get("max_input_tokens"), "max_output_tokens": m.get("max_tokens")}
                            for m in d.get("data") or []]
                    if not d.get("has_more"):
                        break
                    after = d.get("last_id")
                return out
            if kind == "gemini":
                base = (cfg.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
                out, token = [], None
                for _ in range(10):
                    r = c.get(f"{base}/models", params={"pageSize": 1000, **({"pageToken": token} if token else {})},
                              headers={"x-goog-api-key": cfg.api_key})
                    if r.status_code != 200:
                        raise _http_error(cfg.name, r.status_code, r.text)
                    d = r.json()
                    out += [{"id": (m.get("name") or "").removeprefix("models/"), "display_name": m.get("displayName"),
                             "context_window": m.get("inputTokenLimit"), "max_output_tokens": m.get("outputTokenLimit")}
                            for m in d.get("models") or []
                            if "generateContent" in (m.get("supportedGenerationMethods") or [])]
                    token = d.get("nextPageToken")
                    if not token:
                        break
                return out
    except httpx.TimeoutException as e:
        raise ProviderError(f"{cfg.name} timeout", code="timeout", retryable=True) from e
    except httpx.HTTPError as e:
        raise ProviderError(f"{cfg.name} network error: {type(e).__name__}", code="network", retryable=True) from e
    raise ProviderError(f"unknown provider kind {kind}", code="config")


def _gateway_models(c: httpx.Client, cfg: ProviderConfig) -> list[dict]:
    """Gateways such as Atlas Cloud publish their catalog (ids, prices, limits) without a key. The key itself
    is then checked against the authenticated model list when the gateway offers one."""
    r = c.get(cfg.extra["public_models_url"])
    if r.status_code != 200:
        raise _http_error(cfg.name, r.status_code, r.text)
    data = r.json()
    items = data.get("data") if isinstance(data, dict) else data
    out = []
    for m in items or []:
        mid = m.get("model") or m.get("id")
        if not mid or m.get("display_console") is False:
            continue
        typ = (m.get("type") or "").lower()
        if typ and typ not in ("text", "llm", "chat"):
            continue

        def num(m, *keys):
            for k in keys:
                v = m.get(k)
                if v not in (None, ""):
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        return None
            return None

        # Atlas Cloud publishes price.actual.{input_price, output_price, cache_price} (price.original = list price
        # before a discount); older/flat lists put the same keys at the top level
        price = m.get("price") if isinstance(m.get("price"), dict) else {}
        actual = price.get("actual") if isinstance(price.get("actual"), dict) else price
        inp = num(actual, "input_price", "inputPrice") if actual else None
        outp = num(actual, "output_price", "outputPrice") if actual else None
        cached = num(actual, "cache_price", "cached_price", "cachePrice") if actual else None
        if inp is None and outp is None:
            inp, outp, cached = num(m, "input_price", "inputPrice"), num(m, "output_price", "outputPrice"), \
                num(m, "cache_price", "cached_price")
        pr = m.get("pricing") if isinstance(m.get("pricing"), dict) else None
        if inp is None and pr:  # OpenRouter style: USD per token as strings -> USD per 1M tokens
            def per_m(k, pr=pr):
                v = num(pr, k)
                return None if v is None or v < 0 else round(v * 1_000_000, 6)
            inp, outp, cached = per_m("prompt"), per_m("completion"), per_m("input_cache_read")
        top = m.get("top_provider") if isinstance(m.get("top_provider"), dict) else {}
        out.append({"id": mid, "display_name": m.get("display_name") or m.get("displayName") or m.get("name"),
                    "input": inp, "output": outp, "cached": cached,
                    "context_window": m.get("context_length") or m.get("contextLength"),
                    "max_output_tokens": m.get("max_completion_tokens") or m.get("maxCompletionTokens")
                    or top.get("max_completion_tokens"),
                    "features": m.get("supported_features") or m.get("supported_parameters")})
    key_check = None
    if cfg.api_key and cfg.base_url:
        rk = c.get(cfg.base_url.rstrip("/") + "/models", headers=auth_headers(cfg))
        key_check = {200: "valid", 401: "rejected", 403: "rejected"}.get(rk.status_code, f"not verifiable (HTTP {rk.status_code})")
    for o in out:
        o["key_check"] = key_check
    if key_check == "rejected":
        raise ProviderError(f"{cfg.name}: API key rejected", code="http_401", details={"status": 401})
    return out
