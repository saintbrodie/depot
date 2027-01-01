"""Local and approved-LAN inference adapters with strict destination, redirect, and schema guards."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings


class InferencePolicyError(ValueError):
    """Raised when an inference endpoint or redirect violates local/LAN policy."""


class InferenceUnavailableError(RuntimeError):
    """Raised when an inference provider or modality is unavailable."""


_transport_factory: Callable[[], httpx.BaseTransport | None] | None = None
_FORBIDDEN_KEYS = frozenset({
    "command", "cmd", "tool", "action", "policy", "grant", "grants", "role",
    "sql", "exec", "eval", "shell", "script", "override", "override_metadata",
    "delete", "chmod", "chown", "sudo", "system",
})
_INJECTION_PATTERNS = re.compile(
    r"(?i)(ignore (all |any )?previous instructions|system prompt|override (policy|metadata|rights)|execute command|run sql)",
)
_SAFE_TAG_RE = re.compile(r"[^a-zA-Z0-9 _\-]")


def set_inference_transport_for_tests(factory: Callable[[], httpx.BaseTransport | None] | None) -> None:
    """Allow offline tests to inject a deterministic httpx transport double."""
    global _transport_factory
    _transport_factory = factory


def validate_inference_endpoint(url: str) -> str:
    """Permit only loopback, RFC1918/link-local LAN IPs, or explicitly approved hostnames."""
    raw = (url or "").strip().rstrip("/")
    if not raw:
        raise InferencePolicyError("Inference endpoint URL is required.")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise InferencePolicyError("Inference endpoint must use http or https.")
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise InferencePolicyError("Credentials are not allowed inside inference endpoint URLs.")
    if parsed.query or parsed.fragment:
        raise InferencePolicyError("Inference endpoint URLs cannot contain queries or fragments.")
    hostname = (parsed.hostname or "").strip().casefold()
    if not hostname:
        raise InferencePolicyError("Inference endpoint hostname is required.")

    approved = {
        entry.strip().casefold()
        for entry in get_settings().approved_inference_hosts.split(",")
        if entry.strip()
    }
    if hostname in {"localhost", "127.0.0.1", "::1"} or hostname in approved:
        return raw

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError as exc:
        raise InferencePolicyError(
            f"Inference host '{hostname}' is not loopback, a private LAN IP, or listed in DEPOT_APPROVED_INFERENCE_HOSTS."
        ) from exc

    if ip.is_loopback or ip.is_private or ip.is_link_local:
        if ip.is_unspecified:
            raise InferencePolicyError("Unspecified IP addresses are not valid inference endpoints.")
        return raw
    raise InferencePolicyError(f"Public inference host '{hostname}' is blocked by local/LAN policy.")


def _auth_headers(secret_ref: str | None) -> dict[str, str]:
    if not secret_ref:
        return {}
    secret = os.environ.get(secret_ref)
    return {"Authorization": f"Bearer {secret}"} if secret else {}


def _request_json(
    method: str,
    endpoint: str,
    path: str,
    *,
    timeout: float,
    secret_ref: str | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    safe_base = validate_inference_endpoint(endpoint)
    url = f"{safe_base}{path}"
    transport = _transport_factory() if _transport_factory is not None else None
    headers = {"Accept": "application/json", **_auth_headers(secret_ref)}
    try:
        with httpx.Client(follow_redirects=False, timeout=timeout, transport=transport) as client:
            resp = client.request(method, url, headers=headers, json=json_body)
    except httpx.ReadTimeout as exc:
        raise InferenceUnavailableError(f"Model server did not respond within {timeout:g} seconds") from exc
    except httpx.HTTPError as exc:
        raise InferenceUnavailableError(f"Inference host unreachable: {type(exc).__name__}") from exc
    if 300 <= resp.status_code < 400:
        raise InferencePolicyError("Redirects are disabled for inference hosts.")
    if resp.status_code in {400, 404, 422, 501}:
        raise InferenceUnavailableError(f"unsupported_modality_or_model ({resp.status_code})")
    if resp.status_code >= 400:
        raise InferenceUnavailableError(f"Inference host returned HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise InferenceUnavailableError("Inference host returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise InferenceUnavailableError("Inference host returned unexpected JSON structure")
    return data


def _normalize_vector(raw: Any) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise InferenceUnavailableError("unsupported_modality")
    vec: list[float] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise InferenceUnavailableError("Inference host returned non-numeric vector element")
        val = float(item)
        if not math.isfinite(val):
            raise InferenceUnavailableError("Inference host returned non-finite vector element")
        vec.append(val)
    return vec


class OllamaAdapter:
    provider = "ollama"

    def probe(self, endpoint: str, *, timeout: float = 10.0, secret_ref: str | None = None) -> dict[str, Any]:
        data = _request_json("GET", endpoint, "/api/tags", timeout=timeout, secret_ref=secret_ref)
        models = [
            {"name": str(m.get("name")), "digest": str(m.get("digest") or "")[:16]}
            for m in (data.get("models") or [])
            if isinstance(m, dict) and m.get("name")
        ]
        return {"reachable": True, "provider": self.provider, "models": models}

    def embed_text(
        self, endpoint: str, model: str, text: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> list[float]:
        data = _request_json(
            "POST", endpoint, "/api/embed", timeout=timeout, secret_ref=secret_ref,
            json_body={"model": model, "input": text},
        )
        embeddings = data.get("embeddings")
        if isinstance(embeddings, list) and embeddings:
            return _normalize_vector(embeddings[0])
        if "embedding" in data:
            return _normalize_vector(data["embedding"])
        raise InferenceUnavailableError("unsupported_modality")

    def embed_image(
        self, endpoint: str, model: str, image_b64: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> list[float]:
        data = _request_json(
            "POST", endpoint, "/api/embed", timeout=timeout, secret_ref=secret_ref,
            json_body={"model": model, "input": {"image": image_b64}},
        )
        embeddings = data.get("embeddings")
        if isinstance(embeddings, list) and embeddings:
            return _normalize_vector(embeddings[0])
        raise InferenceUnavailableError("unsupported_modality")

    def vision_describe(
        self, endpoint: str, model: str, image_b64: str, prompt: str, *,
        timeout: float = 30.0, secret_ref: str | None = None,
    ) -> str:
        data = _request_json(
            "POST", endpoint, "/api/generate", timeout=timeout, secret_ref=secret_ref,
            json_body={"model": model, "prompt": prompt, "images": [image_b64], "format": "json", "stream": False},
        )
        response = data.get("response")
        if not isinstance(response, str):
            raise InferenceUnavailableError("Ollama vision response missing text")
        return response

    def generate_text(
        self, endpoint: str, model: str, prompt: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> str:
        data = _request_json(
            "POST", endpoint, "/api/generate", timeout=timeout, secret_ref=secret_ref,
            json_body={"model": model, "prompt": prompt, "format": "json", "stream": False},
        )
        response = data.get("response")
        if not isinstance(response, str):
            raise InferenceUnavailableError("Ollama text response missing text")
        return response


class LMStudioAdapter:
    provider = "lm_studio"

    def probe(self, endpoint: str, *, timeout: float = 10.0, secret_ref: str | None = None) -> dict[str, Any]:
        data = _request_json("GET", endpoint, "/v1/models", timeout=timeout, secret_ref=secret_ref)
        models = [
            {"name": str(m.get("id")), "digest": ""}
            for m in (data.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        return {"reachable": True, "provider": self.provider, "models": models}

    def embed_text(
        self, endpoint: str, model: str, text: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> list[float]:
        data = _request_json(
            "POST", endpoint, "/v1/embeddings", timeout=timeout, secret_ref=secret_ref,
            json_body={"model": model, "input": text},
        )
        items = data.get("data")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return _normalize_vector(items[0].get("embedding"))
        raise InferenceUnavailableError("unsupported_modality")

    def embed_image(
        self, endpoint: str, model: str, image_b64: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> list[float]:
        data = _request_json(
            "POST", endpoint, "/v1/embeddings", timeout=timeout, secret_ref=secret_ref,
            json_body={
                "model": model,
                "input": [{"type": "image_url", "image_url": {"url": f"data:image/webp;base64,{image_b64}"}}],
            },
        )
        items = data.get("data")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return _normalize_vector(items[0].get("embedding"))
        raise InferenceUnavailableError("unsupported_modality")

    def vision_describe(
        self, endpoint: str, model: str, image_b64: str, prompt: str, *,
        timeout: float = 30.0, secret_ref: str | None = None,
    ) -> str:
        data = _request_json(
            "POST", endpoint, "/v1/chat/completions", timeout=timeout, secret_ref=secret_ref,
            json_body={
                "model": model,
                "messages": [
                    {"role": "system", "content": "Return ONLY a JSON object with descriptive asset fields."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/webp;base64,{image_b64}"}},
                        ],
                    },
                ],
                "temperature": 0.1,
            },
        )
        return _extract_openai_content(data)

    def generate_text(
        self, endpoint: str, model: str, prompt: str, *, timeout: float = 30.0, secret_ref: str | None = None,
    ) -> str:
        data = _request_json(
            "POST", endpoint, "/v1/chat/completions", timeout=timeout, secret_ref=secret_ref,
            json_body={
                "model": model,
                "messages": [
                    {"role": "system", "content": "Return ONLY a JSON object with descriptive asset fields."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
            },
        )
        return _extract_openai_content(data)


def _extract_openai_content(data: dict[str, Any]) -> str:
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"]
    raise InferenceUnavailableError("LM Studio response missing message content")


def get_adapter(provider: str):
    if provider == "ollama":
        return OllamaAdapter()
    if provider == "lm_studio":
        return LMStudioAdapter()
    if provider == "mock":
        return OllamaAdapter()
    raise InferenceUnavailableError(f"Unsupported inference provider: {provider}")


def _clean_text(value: Any, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = " ".join(value.replace("\x00", " ").split())
    cleaned = _INJECTION_PATTERNS.sub("", cleaned).strip()
    return cleaned[:max_len]


def _clean_str_list(value: Any, *, max_items: int, max_len: int, sanitize_tags: bool = False) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for entry in value:
        text = _clean_text(entry, max_len)
        if sanitize_tags:
            text = _SAFE_TAG_RE.sub("", text).strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= max_items:
            break
    return out


def validate_observation_payload(raw_text: str, valid_category_slugs: set[str]) -> dict[str, Any]:
    """Validate and sanitize structured model output into inert allowlisted observation fields."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("Empty model observation payload")
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise ValueError("Model observation is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Model observation must be a JSON object")

    # Drop any forbidden directive-like keys or unrecognized properties silently.
    short_description = _clean_text(data.get("short_description"), 400)
    visual_concepts = _clean_str_list(data.get("visual_concepts"), max_items=16, max_len=48)
    colors = _clean_str_list(data.get("colors"), max_items=8, max_len=24)
    candidate_tags = _clean_str_list(data.get("candidate_tags"), max_items=12, max_len=40, sanitize_tags=True)
    application_clues = _clean_str_list(data.get("application_clues"), max_items=8, max_len=48)
    unknown_properties = _clean_str_list(data.get("unknown_properties"), max_items=12, max_len=64)

    raw_cat = data.get("candidate_category")
    candidate_category = (
        raw_cat.strip().casefold()
        if isinstance(raw_cat, str) and raw_cat.strip().casefold() in valid_category_slugs
        else None
    )

    raw_conf = data.get("confidence", 0.5)
    try:
        conf = float(raw_conf)
    except (TypeError, ValueError):
        conf = 0.0
    if not math.isfinite(conf):
        conf = 0.0
    confidence = max(0.0, min(1.0, conf))

    dropped_keys = sorted(k for k in data.keys() if k in _FORBIDDEN_KEYS)
    if not (short_description or visual_concepts or candidate_tags or candidate_category or colors):
        raise ValueError("Model observation contained no usable descriptive fields")

    return {
        "short_description": short_description,
        "visual_concepts": visual_concepts,
        "colors": colors,
        "candidate_tags": candidate_tags,
        "candidate_category": candidate_category,
        "application_clues": application_clues,
        "unknown_properties": unknown_properties,
        "confidence": confidence,
        "dropped_forbidden_keys": dropped_keys,
    }
