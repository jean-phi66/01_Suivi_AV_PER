"""Client LLM 100 % local (Ollama / LM Studio) + Persistance SQLite RGPD pour Suivi AV/PER.

Garanties RGPD :
- `validate_localhost_url` bloque toute requête vers un hôte autre que `127.0.0.1`, `localhost` ou `::1`.
- L'historique des conversations et le journal d'audit sont enregistrés uniquement en local
  dans `~/.01_suivi_av_per/assistant_conversations.db` (permissions 0600, dossier 0700).
- Les codes OTP 2FA ne sont jamais persistés ni journalisés.
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from suivi_local_tools import (
    ASSISTANT_CHARTS_ROOT,
    LOCAL_STATE_DIR,
    SYSTEM_PROMPT_HYBRID,
    SYSTEM_PROMPT_LOCAL,
    TOOL_SPECS_BY_NAME,
    build_cli_command,
    ensure_local_state_dir,
    execute_tool,
    format_cli_preview,
    get_openai_tool_schemas,
    load_hybrid_system_prompt,
    sanitize_args_for_storage,
)

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_LMSTUDIO_URL = "http://127.0.0.1:1234/v1"
ALLOWED_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
ALLOWED_GEMINI_HOST = "generativelanguage.googleapis.com"
RECOMMENDED_GEMINI_MODELS: list[str] = [
    "gemini-2.5-flash",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-2.5-pro",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
]

RECOMMENDED_MODELS_M1_16GB: list[str] = [
    "qwen3.5:9b",
    "qwen3:8b",
    "ministral-3:8b",
    "qwen2.5:7b-instruct",
    "gemma4",
]

DEFAULT_DB_PATH = LOCAL_STATE_DIR / "assistant_conversations.db"


def _utc_now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def validate_localhost_url(url: str) -> str:
    """Valide qu'une URL pointe strictement vers la machine locale (conformité RGPD)."""
    raw = (url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(
            "Conformité RGPD : seule une URL strictement locale (127.0.0.1 / localhost) est autorisée."
        )
    hostname = (parsed.hostname or "").strip().lower()
    if hostname not in ALLOWED_LOCAL_HOSTS:
        raise ValueError(
            f"Conformité RGPD : hôte '{hostname or raw}' refusé. "
            "Seule une URL strictement locale (127.0.0.1 / localhost) est autorisée."
        )
    if parsed.username or parsed.password:
        raise ValueError("Conformité RGPD : identifiants intégrés dans l'URL non autorisés.")
    return raw


def _pick_recommended_model(models: list[str]) -> str:
    if not models:
        return ""
    lower_map = {m.lower(): m for m in models}
    for candidate in RECOMMENDED_MODELS_M1_16GB:
        if candidate.lower() in lower_map:
            return lower_map[candidate.lower()]
    for candidate in RECOMMENDED_MODELS_M1_16GB:
        prefix = candidate.split(":")[0].lower()
        for m in models:
            if prefix in m.lower():
                return m
    return models[0]


def validate_gemini_cloud_url(url: str) -> str:
    """Valide qu'une URL cloud pointe strictement vers l'API officielle Google Gemini (HTTPS)."""
    raw = (url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise ValueError(
            "Sécurité Mode Hybride : seul HTTPS est autorisé pour l'API Google Gemini."
        )
    hostname = (parsed.hostname or "").strip().lower()
    if hostname != ALLOWED_GEMINI_HOST:
        raise ValueError(
            f"Sécurité Mode Hybride : hôte '{hostname or raw}' refusé. "
            f"Seul {ALLOWED_GEMINI_HOST} est autorisé."
        )
    if parsed.username or parsed.password:
        raise ValueError("Sécurité Mode Hybride : identifiants intégrés dans l'URL non autorisés.")
    return raw


def _pick_recommended_gemini_model(models: list[str]) -> str:
    if not models:
        return ""
    lower_map = {m.lower(): m for m in models}
    for candidate in RECOMMENDED_GEMINI_MODELS:
        if candidate.lower() in lower_map:
            return lower_map[candidate.lower()]
    for m in models:
        if "flash" in m.lower():
            return m
    return models[0]


_EXCLUDED_GEMINI_MODEL_TERMS: tuple[str, ...] = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "aqa",
    "robotics",
    "transcribe",
    "translate",
    "image",
    "live",
    "audio",
    "dialog",
    "duplex",
    "music",
    "lyria",
    "omni",
    "genie",
    "computer-use",
    "deep-research",
    "nano-banana",
    "vision",
)


def _is_chat_capable_gemini_model(short_name: str, methods: list[str]) -> bool:
    """Retourne True uniquement pour les modèles Gemini compatibles chat multi-tours et outils."""
    low = str(short_name or "").strip().lower()
    if not low.startswith("gemini-"):
        return False
    if "generateContent" not in (methods or []):
        return False
    return not any(bad in low for bad in _EXCLUDED_GEMINI_MODEL_TERMS)


def check_gemini_hybrid_health(api_key: str | None = None, timeout: int = 5) -> dict[str, Any]:
    """Vérifie la clé API Gemini et liste les modèles compatibles chat multi-tours / outils."""
    key = (api_key or "").strip() if api_key is not None else ""
    if api_key is None:
        try:
            from gemini_secret import load_gemini_api_key

            key = str(load_gemini_api_key() or "").strip()
        except Exception as exc:
            return {
                "ok": False,
                "has_key": False,
                "models": [],
                "recommended": "",
                "error": f"Impossible de lire le coffre de clé Gemini ({type(exc).__name__}).",
            }
    if not key:
        return {
            "ok": False,
            "has_key": False,
            "models": [],
            "recommended": "",
            "error": "Aucune clé API Gemini enregistrée dans le coffre chiffré local.",
        }

    try:
        safe_base = validate_gemini_cloud_url(GEMINI_API_BASE_URL)
        resp = requests.get(
            f"{safe_base}/models",
            headers={"x-goog-api-key": key},
            timeout=timeout,
        )
        _raise_for_status_with_detail(resp)
        payload = resp.json()
        models: list[str] = []
        for item in payload.get("models") or []:
            raw_name = str(item.get("name") or "").strip()
            short_name = raw_name.removeprefix("models/")
            methods = item.get("supportedGenerationMethods") or []
            if not _is_chat_capable_gemini_model(short_name, methods):
                continue
            models.append(short_name)

        unique_models = sorted(set(models))
        rec_rank = {m.lower(): i for i, m in enumerate(RECOMMENDED_GEMINI_MODELS)}
        models_sorted = sorted(
            unique_models,
            key=lambda m: (rec_rank.get(m.lower(), len(rec_rank)), m.lower()),
        )
        return {
            "ok": True,
            "has_key": True,
            "models": models_sorted,
            "recommended": _pick_recommended_gemini_model(models_sorted),
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "has_key": True,
            "models": [],
            "recommended": "",
            "error": f"API Gemini non joignable ({type(exc).__name__}: {str(exc)[:180]}).",
        }


def probe_accessible_gemini_models(
    models: list[str],
    api_key: str | None = None,
    timeout: int = 8,
) -> dict[str, Any]:
    """Teste en parallèle (micro-ping 1 token) quels modèles Gemini sont accessibles sur la clé API."""
    from concurrent.futures import ThreadPoolExecutor

    key = (api_key or "").strip() if api_key is not None else ""
    if api_key is None:
        try:
            from gemini_secret import load_gemini_api_key

            key = str(load_gemini_api_key() or "").strip()
        except Exception as exc:
            return {
                "ok": False,
                "accessible": [],
                "blocked": {},
                "tested_count": 0,
                "error": f"Impossible de lire la clé Gemini ({type(exc).__name__}).",
            }
    if not key:
        return {
            "ok": False,
            "accessible": [],
            "blocked": {},
            "tested_count": 0,
            "error": "Aucune clé API Gemini enregistrée.",
        }

    candidates = [str(m).strip() for m in (models or []) if str(m).strip()]
    if not candidates:
        return {"ok": True, "accessible": [], "blocked": {}, "tested_count": 0, "error": ""}

    safe_base = validate_gemini_cloud_url(GEMINI_API_BASE_URL)
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    ping_payload = {
        "contents": [{"role": "user", "parts": [{"text": "ok"}]}],
        "generationConfig": {"maxOutputTokens": 1},
    }

    def _probe_one(model_name: str) -> tuple[str, bool, str]:
        url = f"{safe_base}/models/{model_name}:generateContent"
        try:
            resp = requests.post(url, headers=headers, json=ping_payload, timeout=timeout)
            try:
                if int(resp.status_code) == 200:
                    return model_name, True, ""
                short_err = f"HTTP {resp.status_code}"
                try:
                    _raise_for_status_with_detail(resp)
                except requests.HTTPError as http_exc:
                    short_err = str(http_exc)[:120]
                return model_name, False, short_err
            finally:
                resp.close()
        except Exception as exc:
            return model_name, False, f"{type(exc).__name__}: {str(exc)[:100]}"

    results_by_model: dict[str, tuple[bool, str]] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        for m_name, is_ok, reason in pool.map(_probe_one, candidates):
            results_by_model[m_name] = (is_ok, reason)

    accessible: list[str] = []
    blocked: dict[str, str] = {}
    for m_name in candidates:
        is_ok, reason = results_by_model.get(m_name, (False, "non testé"))
        if is_ok:
            accessible.append(m_name)
        else:
            blocked[m_name] = reason

    return {
        "ok": True,
        "accessible": accessible,
        "blocked": blocked,
        "tested_count": len(candidates),
        "error": "",
    }


def check_backend_health(backend: str, base_url: str, timeout: int = 3) -> dict[str, Any]:
    """Vérifie si Ollama, LM Studio, l'API Gemini ou Antigravity CLI (`agy`) répond et liste les modèles disponibles."""
    backend_norm = (backend or "ollama").strip().lower()
    if backend_norm == "gemini_hybrid":
        return check_gemini_hybrid_health(timeout=max(timeout, 5))
    if backend_norm == "antigravity_cli":
        from contract_ai_advisor import check_antigravity_cli_health

        return check_antigravity_cli_health(timeout=max(timeout, 20))

    try:
        safe_url = validate_localhost_url(base_url)
    except ValueError as exc:
        return {"ok": False, "models": [], "recommended": "", "error": str(exc)}

    try:
        if backend_norm == "ollama":
            resp = requests.get(f"{safe_url}/api/tags", timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            models = [
                str(item.get("name", "")).strip()
                for item in (payload.get("models") or [])
                if str(item.get("name", "")).strip()
            ]
        else:
            models_url = safe_url if safe_url.endswith("/models") else f"{safe_url}/models"
            resp = requests.get(models_url, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            models = [
                str(item.get("id", "")).strip()
                for item in (payload.get("data") or [])
                if str(item.get("id", "")).strip()
            ]
        return {
            "ok": True,
            "models": models,
            "recommended": _pick_recommended_model(models),
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "models": [],
            "recommended": "",
            "error": f"Moteur {backend_norm} non joignable sur {safe_url} ({type(exc).__name__}).",
        }


def _strip_think_tags(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


class _ThinkStreamSplitter:
    """Sépare en temps réel les balises <think>...</think> du contenu visible, même coupées entre chunks."""

    _OPEN_TAG = "<think>"
    _CLOSE_TAG = "</think>"

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def _longest_tag_prefix(self, text: str, tag: str) -> int:
        max_len = min(len(text), len(tag) - 1)
        lower_text = text.lower()
        for k in range(max_len, 0, -1):
            if lower_text.endswith(tag[:k]):
                return k
        return 0

    def feed(self, chunk: str) -> tuple[str, str]:
        """Retourne `(thinking_delta, content_delta)`."""
        if not chunk:
            return "", ""
        self._buf += chunk
        thinking_parts: list[str] = []
        content_parts: list[str] = []

        while self._buf:
            lower_buf = self._buf.lower()
            if self._in_think:
                idx = lower_buf.find(self._CLOSE_TAG)
                if idx != -1:
                    if idx > 0:
                        thinking_parts.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._CLOSE_TAG) :]
                    self._in_think = False
                    continue
                keep = self._longest_tag_prefix(self._buf, self._CLOSE_TAG)
                emit_len = len(self._buf) - keep
                if emit_len > 0:
                    thinking_parts.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break
            else:
                idx = lower_buf.find(self._OPEN_TAG)
                if idx != -1:
                    if idx > 0:
                        content_parts.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._OPEN_TAG) :]
                    self._in_think = True
                    continue
                keep = self._longest_tag_prefix(self._buf, self._OPEN_TAG)
                emit_len = len(self._buf) - keep
                if emit_len > 0:
                    content_parts.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break

        return "".join(thinking_parts), "".join(content_parts)

    def flush(self) -> tuple[str, str]:
        """Vide le tampon restant en fin de flux."""
        if not self._buf:
            return "", ""
        rem = self._buf
        self._buf = ""
        return (rem, "") if self._in_think else ("", rem)


def _emit_event(on_event: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if on_event is not None:
        on_event(event)


def _compute_tok_per_s(eval_tokens: int, eval_duration_ns: int | float | None, elapsed_s: float) -> float:
    if eval_tokens <= 0:
        return 0.0
    if eval_duration_ns and float(eval_duration_ns) > 0:
        return round(eval_tokens / (float(eval_duration_ns) / 1e9), 1)
    if elapsed_s > 0:
        return round(eval_tokens / elapsed_s, 1)
    return 0.0


def _raise_for_status_with_detail(resp: requests.Response) -> None:
    """Lève une HTTPError enrichie avec le message JSON renvoyé par LM Studio / Ollama."""
    if int(getattr(resp, "status_code", 200)) < 400:
        return
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("type") or "").strip()
            elif err:
                detail = str(err).strip()
            elif body.get("message"):
                detail = str(body.get("message")).strip()
    except Exception:
        detail = ""
    if not detail:
        detail = str(getattr(resp, "text", "") or "").strip()[:300]
    if detail:
        raise requests.HTTPError(f"HTTP {resp.status_code}: {detail}", response=resp)
    resp.raise_for_status()


def _parse_tool_arguments(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        text = raw_args.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _extract_inline_tool_calls(content: str, known_tool_names: set[str]) -> list[dict[str, Any]]:
    """Fallback défensif si un petit modèle 8B émet un JSON d'appel d'outil dans `content`."""
    if not content:
        return []
    text = _strip_think_tags(content)
    calls: list[dict[str, Any]] = []

    candidates: list[str] = []
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.extend(fenced)
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)

    for raw in candidates:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        name = str(obj.get("name") or obj.get("tool") or "").strip()
        if name in known_tool_names:
            args = _parse_tool_arguments(obj.get("arguments") or obj.get("parameters") or {})
            calls.append({"id": f"inline_{uuid.uuid4().hex[:8]}", "name": name, "arguments": args})
    return calls


def _chat_ollama(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    num_ctx: int = 16384,
    disable_thinking: bool = True,
    temperature: float = 0.1,
    timeout: int = 180,
    stream: bool = True,
    step: int = 1,
    max_tokens: int = 2048,
    max_thinking_chars: int = 4500,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    safe_url = validate_localhost_url(base_url)
    endpoint = f"{safe_url}/api/chat"

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "stream": bool(stream),
        "options": {
            "num_ctx": int(num_ctx),
            "num_predict": int(max_tokens),
            "temperature": float(temperature),
        },
    }
    model_lower = model.lower()
    use_think_flag = bool(disable_thinking and ("qwen3" in model_lower or "deepseek-r1" in model_lower))
    if use_think_flag:
        payload["think"] = False

    t0 = time.monotonic()
    resp = requests.post(endpoint, json=payload, timeout=timeout, stream=bool(stream))
    resp.encoding = "utf-8"
    # Certaines anciennes versions d'Ollama rejettent le champ `think` avec HTTP 400
    if resp.status_code == 400 and "think" in payload:
        resp.close()
        payload.pop("think", None)
        resp = requests.post(endpoint, json=payload, timeout=timeout, stream=bool(stream))
        resp.encoding = "utf-8"

    try:
        _raise_for_status_with_detail(resp)

        raw_content_parts: list[str] = []
        visible_parts: list[str] = []
        thinking_parts: list[str] = []
        raw_calls: list[dict[str, Any]] = []
        prompt_tokens = 0
        eval_tokens = 0
        eval_duration_ns: int | float | None = None
        last_msg: dict[str, Any] = {}
        thinking_truncated = False

        if stream:
            splitter = _ThinkStreamSplitter()
            thinking_chars = 0
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                if isinstance(raw_line, bytes):
                    raw_line = raw_line.decode("utf-8", errors="replace")
                try:
                    chunk = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue

                msg = chunk.get("message") or {}
                if isinstance(msg, dict) and msg:
                    last_msg = msg
                    t_native = str(msg.get("thinking") or "")
                    if t_native:
                        thinking_parts.append(t_native)
                        thinking_chars += len(t_native)
                        _emit_event(
                            on_event,
                            {
                                "type": "thinking_delta",
                                "step": step,
                                "delta": t_native,
                                "total_chars": thinking_chars,
                            },
                        )

                    c_chunk = str(msg.get("content") or "")
                    if c_chunk:
                        raw_content_parts.append(c_chunk)
                        t_delta, c_delta = splitter.feed(c_chunk)
                        if t_delta:
                            thinking_parts.append(t_delta)
                            thinking_chars += len(t_delta)
                            _emit_event(
                                on_event,
                                {
                                    "type": "thinking_delta",
                                    "step": step,
                                    "delta": t_delta,
                                    "total_chars": thinking_chars,
                                },
                            )
                        if c_delta:
                            visible_parts.append(c_delta)
                            _emit_event(
                                on_event,
                                {
                                    "type": "content_delta",
                                    "step": step,
                                    "delta": c_delta,
                                },
                            )

                    chunk_calls = msg.get("tool_calls") or []
                    if isinstance(chunk_calls, list) and chunk_calls:
                        raw_calls.extend(chunk_calls)

                if chunk.get("done"):
                    prompt_tokens = int(chunk.get("prompt_eval_count") or prompt_tokens)
                    eval_tokens = int(chunk.get("eval_count") or eval_tokens)
                    if chunk.get("eval_duration") is not None:
                        eval_duration_ns = chunk.get("eval_duration")

                if (
                    max_thinking_chars > 0
                    and thinking_chars >= max_thinking_chars
                    and not visible_parts
                    and not raw_calls
                ):
                    thinking_truncated = True
                    break

            t_rem, c_rem = splitter.flush()
            if t_rem:
                thinking_parts.append(t_rem)
                thinking_chars += len(t_rem)
                _emit_event(
                    on_event,
                    {
                        "type": "thinking_delta",
                        "step": step,
                        "delta": t_rem,
                        "total_chars": thinking_chars,
                    },
                )
            if c_rem:
                visible_parts.append(c_rem)
                _emit_event(
                    on_event,
                    {
                        "type": "content_delta",
                        "step": step,
                        "delta": c_rem,
                    },
                )
            content = "".join(visible_parts).strip()
            thinking = "".join(thinking_parts).strip()
            raw_content = "".join(raw_content_parts)
        else:
            data = resp.json()
            msg = data.get("message") or {}
            last_msg = msg
            raw_content = str(msg.get("content") or "")
            thinking = str(msg.get("thinking") or "").strip()
            content = _strip_think_tags(raw_content)
            raw_calls = list(msg.get("tool_calls") or [])
            prompt_tokens = int(data.get("prompt_eval_count") or 0)
            eval_tokens = int(data.get("eval_count") or 0)
            eval_duration_ns = data.get("eval_duration")
    finally:
        resp.close()

    elapsed_s = round(time.monotonic() - t0, 2)
    tok_per_s = _compute_tok_per_s(eval_tokens, eval_duration_ns, elapsed_s)

    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls):
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        tool_calls.append(
            {
                "id": str(tc.get("id") or f"call_{idx}_{uuid.uuid4().hex[:6]}"),
                "name": name,
                "arguments": _parse_tool_arguments(fn.get("arguments")),
            }
        )
    if not tool_calls:
        tool_calls = _extract_inline_tool_calls(raw_content, set(TOOL_SPECS_BY_NAME.keys()))
        if tool_calls:
            content = ""
    return {
        "content": content,
        "thinking": thinking,
        "tool_calls": tool_calls,
        "raw_message": last_msg,
        "metrics": {
            "elapsed_s": elapsed_s,
            "prompt_tokens": prompt_tokens,
            "eval_tokens": eval_tokens,
            "tok_per_s": tok_per_s,
            "thinking_truncated": thinking_truncated,
        },
    }


def _chat_openai_local(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    num_ctx: int = 16384,
    temperature: float = 0.1,
    timeout: int = 180,
    stream: bool = True,
    step: int = 1,
    max_tokens: int = 2048,
    max_thinking_chars: int = 4500,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    safe_url = validate_localhost_url(base_url)
    endpoint = safe_url if safe_url.endswith("/chat/completions") else f"{safe_url}/chat/completions"

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": bool(stream),
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}

    t0 = time.monotonic()
    resp = requests.post(endpoint, json=payload, timeout=timeout, stream=bool(stream))
    resp.encoding = "utf-8"
    if resp.status_code == 400 and "stream_options" in payload:
        resp.close()
        payload.pop("stream_options", None)
        resp = requests.post(endpoint, json=payload, timeout=timeout, stream=bool(stream))
        resp.encoding = "utf-8"

    try:
        _raise_for_status_with_detail(resp)

        raw_content_parts: list[str] = []
        visible_parts: list[str] = []
        thinking_parts: list[str] = []
        assembled_calls: dict[int, dict[str, Any]] = {}
        prompt_tokens = 0
        eval_tokens = 0
        non_empty_chunks = 0
        last_msg: dict[str, Any] = {}
        thinking_truncated = False

        if stream:
            splitter = _ThinkStreamSplitter()
            thinking_chars = 0
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                if isinstance(raw_line, bytes):
                    raw_line = raw_line.decode("utf-8", errors="replace")
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str:
                    continue
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue

                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    prompt_tokens = int(usage.get("prompt_tokens") or prompt_tokens)
                    eval_tokens = int(usage.get("completion_tokens") or eval_tokens)

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if not isinstance(delta, dict):
                    continue

                t_native = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
                if t_native:
                    non_empty_chunks += 1
                    thinking_parts.append(t_native)
                    thinking_chars += len(t_native)
                    _emit_event(
                        on_event,
                        {
                            "type": "thinking_delta",
                            "step": step,
                            "delta": t_native,
                            "total_chars": thinking_chars,
                        },
                    )

                c_chunk = str(delta.get("content") or "")
                if c_chunk:
                    non_empty_chunks += 1
                    raw_content_parts.append(c_chunk)
                    t_delta, c_delta = splitter.feed(c_chunk)
                    if t_delta:
                        thinking_parts.append(t_delta)
                        thinking_chars += len(t_delta)
                        _emit_event(
                            on_event,
                            {
                                "type": "thinking_delta",
                                "step": step,
                                "delta": t_delta,
                                "total_chars": thinking_chars,
                            },
                        )
                    if c_delta:
                        visible_parts.append(c_delta)
                        _emit_event(
                            on_event,
                            {
                                "type": "content_delta",
                                "step": step,
                                "delta": c_delta,
                            },
                        )

                for tc_delta in delta.get("tool_calls") or []:
                    if not isinstance(tc_delta, dict):
                        continue
                    idx = int(tc_delta.get("index", 0))
                    entry = assembled_calls.setdefault(
                        idx,
                        {"id": "", "name": "", "arguments": ""},
                    )
                    if tc_delta.get("id"):
                        entry["id"] = str(tc_delta["id"])
                    fn = tc_delta.get("function") or {}
                    if fn.get("name"):
                        entry["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        entry["arguments"] += str(fn["arguments"])
                        non_empty_chunks += 1

                if (
                    max_thinking_chars > 0
                    and thinking_chars >= max_thinking_chars
                    and not visible_parts
                    and not assembled_calls
                ):
                    thinking_truncated = True
                    break

            t_rem, c_rem = splitter.flush()
            if t_rem:
                thinking_parts.append(t_rem)
                thinking_chars += len(t_rem)
                _emit_event(
                    on_event,
                    {
                        "type": "thinking_delta",
                        "step": step,
                        "delta": t_rem,
                        "total_chars": thinking_chars,
                    },
                )
            if c_rem:
                visible_parts.append(c_rem)
                _emit_event(
                    on_event,
                    {
                        "type": "content_delta",
                        "step": step,
                        "delta": c_rem,
                    },
                )

            raw_content = "".join(raw_content_parts)
            content = "".join(visible_parts).strip()
            thinking = "".join(thinking_parts).strip()
            raw_calls = [
                {
                    "id": assembled_calls[idx]["id"],
                    "function": {
                        "name": assembled_calls[idx]["name"],
                        "arguments": assembled_calls[idx]["arguments"],
                    },
                }
                for idx in sorted(assembled_calls.keys())
            ]
            if eval_tokens <= 0 and non_empty_chunks > 0:
                eval_tokens = non_empty_chunks
        else:
            data = resp.json()
            usage = data.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            eval_tokens = int(usage.get("completion_tokens") or 0)
            choices = data.get("choices") or []
            msg = (choices[0].get("message") if choices else None) or {}
            last_msg = msg
            raw_content = str(msg.get("content") or "")
            thinking = str(msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
            content = _strip_think_tags(raw_content)
            raw_calls = list(msg.get("tool_calls") or [])
    finally:
        resp.close()

    elapsed_s = round(time.monotonic() - t0, 2)
    tok_per_s = _compute_tok_per_s(eval_tokens, None, elapsed_s)

    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls):
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        tool_calls.append(
            {
                "id": str(tc.get("id") or f"call_{idx}_{uuid.uuid4().hex[:6]}"),
                "name": name,
                "arguments": _parse_tool_arguments(fn.get("arguments")),
            }
        )
    if not tool_calls:
        tool_calls = _extract_inline_tool_calls(raw_content, set(TOOL_SPECS_BY_NAME.keys()))
        if tool_calls:
            content = ""
    return {
        "content": content,
        "thinking": thinking,
        "tool_calls": tool_calls,
        "raw_message": last_msg,
        "metrics": {
            "elapsed_s": elapsed_s,
            "prompt_tokens": prompt_tokens,
            "eval_tokens": eval_tokens,
            "tok_per_s": tok_per_s,
            "thinking_truncated": thinking_truncated,
        },
    }


def _json_schema_to_gemini_schema(schema: Any) -> Any:
    """Convertit récursivement un JSON Schema OpenAI en Schema REST Gemini `v1beta`."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    raw_type = schema.get("type")
    if isinstance(raw_type, str) and raw_type.strip():
        out["type"] = raw_type.strip().upper()
    if schema.get("description"):
        out["description"] = str(schema["description"])
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        out["enum"] = list(schema["enum"])
    if "items" in schema:
        out["items"] = _json_schema_to_gemini_schema(schema["items"])
    if isinstance(schema.get("properties"), dict):
        out["properties"] = {
            str(k): _json_schema_to_gemini_schema(v)
            for k, v in schema["properties"].items()
        }
    req = schema.get("required")
    if isinstance(req, list) and req:
        out["required"] = [str(x) for x in req]
    return out


def _openai_tools_to_gemini_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convertit la liste des outils format OpenAI vers `functionDeclarations` Gemini."""
    declarations: list[dict[str, Any]] = []
    for item in tools or []:
        fn = (item.get("function") if isinstance(item, dict) else None) or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        decl: dict[str, Any] = {
            "name": name,
            "description": str(fn.get("description") or ""),
        }
        params = fn.get("parameters")
        if isinstance(params, dict):
            decl["parameters"] = _json_schema_to_gemini_schema(params)
        declarations.append(decl)
    return declarations


def _chat_gemini_hybrid(
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    contents: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    temperature: float = 0.1,
    timeout: int = 120,
    stream: bool = True,
    step: int = 1,
    max_tokens: int = 2048,
    stream_filter: Any | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Appelle l'API REST native Google Gemini (`v1beta`) avec streaming SSE et préservation des `thoughtSignature`."""
    safe_base = validate_gemini_cloud_url(base_url)
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("Aucune clé API Gemini configurée.")

    if stream:
        endpoint = f"{safe_base}/models/{model}:streamGenerateContent?alt=sse"
    else:
        endpoint = f"{safe_base}/models/{model}:generateContent"

    gemini_declarations = _openai_tools_to_gemini_declarations(tools)
    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": float(temperature),
            "maxOutputTokens": int(max_tokens),
        },
    }
    if gemini_declarations:
        payload["tools"] = [{"functionDeclarations": gemini_declarations}]

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": clean_key,
    }

    t0 = time.monotonic()
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout, stream=bool(stream))
    resp.encoding = "utf-8"

    visible_parts: list[str] = []
    thinking_parts: list[str] = []
    raw_model_parts: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    prompt_tokens = 0
    eval_tokens = 0
    thinking_chars = 0

    def _consume_parts(parts: list[Any]) -> None:
        nonlocal thinking_chars
        for part in parts:
            if not isinstance(part, dict):
                continue
            part_sig = part.get("thoughtSignature")
            if part.get("thought"):
                t_chunk = str(part.get("text") or "")
                if t_chunk:
                    thinking_parts.append(t_chunk)
                    thinking_chars += len(t_chunk)
                    _emit_event(
                        on_event,
                        {
                            "type": "thinking_delta",
                            "step": step,
                            "delta": t_chunk,
                            "total_chars": thinking_chars,
                        },
                    )
                if (
                    raw_model_parts
                    and raw_model_parts[-1].get("thought")
                    and "functionCall" not in raw_model_parts[-1]
                    and (not part_sig or not raw_model_parts[-1].get("thoughtSignature"))
                ):
                    raw_model_parts[-1]["text"] = str(raw_model_parts[-1].get("text") or "") + t_chunk
                    if part_sig:
                        raw_model_parts[-1]["thoughtSignature"] = part_sig
                else:
                    raw_model_parts.append(copy.deepcopy(part))
            elif "functionCall" in part:
                raw_model_parts.append(copy.deepcopy(part))
                fc = part.get("functionCall") or {}
                name = str(fc.get("name") or "").strip()
                if not name:
                    continue
                raw_id = fc.get("id")
                tool_calls.append(
                    {
                        "id": str(raw_id or f"call_{len(tool_calls)}_{uuid.uuid4().hex[:6]}"),
                        "raw_id": str(raw_id) if raw_id else None,
                        "name": name,
                        "arguments": _parse_tool_arguments(fc.get("args")),
                    }
                )
            elif "text" in part:
                c_chunk = str(part.get("text") or "")
                if c_chunk:
                    visible_parts.append(c_chunk)
                    emitted = stream_filter.feed(c_chunk) if stream_filter is not None else c_chunk
                    if emitted:
                        _emit_event(
                            on_event,
                            {
                                "type": "content_delta",
                                "step": step,
                                "delta": emitted,
                            },
                        )
                if (
                    raw_model_parts
                    and "text" in raw_model_parts[-1]
                    and not raw_model_parts[-1].get("thought")
                    and "functionCall" not in raw_model_parts[-1]
                    and (not part_sig or not raw_model_parts[-1].get("thoughtSignature"))
                ):
                    raw_model_parts[-1]["text"] = str(raw_model_parts[-1].get("text") or "") + c_chunk
                    if part_sig:
                        raw_model_parts[-1]["thoughtSignature"] = part_sig
                else:
                    raw_model_parts.append(copy.deepcopy(part))
            else:
                raw_model_parts.append(copy.deepcopy(part))

    try:
        _raise_for_status_with_detail(resp)
        if stream:
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                if isinstance(raw_line, bytes):
                    raw_line = raw_line.decode("utf-8", errors="replace")
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                usage = chunk.get("usageMetadata")
                if isinstance(usage, dict):
                    prompt_tokens = int(usage.get("promptTokenCount") or prompt_tokens)
                    eval_tokens = int(usage.get("candidatesTokenCount") or eval_tokens)
                candidates = chunk.get("candidates") or []
                if candidates and isinstance(candidates[0], dict):
                    parts = (candidates[0].get("content") or {}).get("parts") or []
                    _consume_parts(parts)
        else:
            data = resp.json()
            usage = data.get("usageMetadata")
            if isinstance(usage, dict):
                prompt_tokens = int(usage.get("promptTokenCount") or 0)
                eval_tokens = int(usage.get("candidatesTokenCount") or 0)
            candidates = data.get("candidates") or []
            if candidates and isinstance(candidates[0], dict):
                parts = (candidates[0].get("content") or {}).get("parts") or []
                _consume_parts(parts)

        if stream_filter is not None:
            flushed = stream_filter.flush()
            if flushed:
                _emit_event(
                    on_event,
                    {
                        "type": "content_delta",
                        "step": step,
                        "delta": flushed,
                    },
                )
    finally:
        resp.close()

    elapsed_s = round(time.monotonic() - t0, 2)
    tok_per_s = _compute_tok_per_s(eval_tokens, None, elapsed_s)
    content = "".join(visible_parts).strip()
    thinking = "".join(thinking_parts).strip()

    return {
        "content": content,
        "thinking": thinking,
        "tool_calls": tool_calls,
        "raw_model_parts": raw_model_parts,
        "metrics": {
            "elapsed_s": elapsed_s,
            "prompt_tokens": prompt_tokens,
            "eval_tokens": eval_tokens,
            "tok_per_s": tok_per_s,
            "thinking_truncated": False,
        },
    }


_AGY_TOOL_CALLS_BLOCK_RE = re.compile(
    r"```json_tool_calls\s*(\[.*?\]|\{.*?\})\s*```",
    re.DOTALL | re.IGNORECASE,
)


def _format_tools_catalog_for_agy(tools: list[dict[str, Any]]) -> str:
    """Formate un catalogue compact des outils CLI locaux `suivi_*` pour Antigravity CLI."""
    lines: list[str] = []
    for t in tools or []:
        fn = t.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        desc = " ".join(str(fn.get("description") or "").split())
        if len(desc) > 220:
            desc = desc[:217].rstrip() + "..."
        props = (fn.get("parameters") or {}).get("properties") or {}
        req = set((fn.get("parameters") or {}).get("required") or [])
        params_desc: list[str] = []
        for p_name, p_schema in props.items():
            p_type = str((p_schema or {}).get("type") or "any")
            star = "*" if p_name in req else ""
            params_desc.append(f"{p_name}{star}: {p_type}")
        sig = ", ".join(params_desc)
        lines.append(f"- `{name}({sig})`: {desc}")
    return "\n".join(lines)


def _parse_agy_tool_calls(raw_text: str, valid_tool_names: set[str]) -> list[dict[str, Any]]:
    """Extrait les appels d'outils `suivi_*` retournés dans un bloc `json_tool_calls` (ou en repli inline)."""
    text = str(raw_text or "")
    parsed_calls: list[dict[str, Any]] = []
    match = _AGY_TOOL_CALLS_BLOCK_RE.search(text)
    if match:
        try:
            obj = json.loads(match.group(1))
        except json.JSONDecodeError:
            obj = None
        items = obj if isinstance(obj, list) else ([obj] if isinstance(obj, dict) else [])
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("tool") or "").strip()
            if not name or name not in valid_tool_names:
                continue
            raw_args = item.get("arguments")
            if raw_args is None:
                raw_args = item.get("args")
            parsed_calls.append(
                {
                    "id": f"call_{idx}_{uuid.uuid4().hex[:6]}",
                    "name": name,
                    "arguments": _parse_tool_arguments(raw_args),
                }
            )
        if parsed_calls:
            return parsed_calls
    return _extract_inline_tool_calls(text, valid_tool_names)


def _chat_antigravity_cli_agent(
    model: str,
    system_prompt: str,
    transcript_entries: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    step: int = 1,
    timeout: int = 180,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Appelle `agy` isolé (dossier temporaire vide, `--sandbox`) avec un protocole d'outils `json_tool_calls`."""
    from contract_ai_advisor import _call_antigravity_cli

    catalog = _format_tools_catalog_for_agy(tools)
    agy_sys = (
        f"{str(system_prompt or '').strip()}\n\n"
        "### PROTOCOLE D'EXÉCUTION DES OUTILS LOCAUX (STRICT)\n"
        "- Tu n'as AUCUN accès aux outils système (fichiers, terminal, web) : ne les appelle JAMAIS.\n"
        "- Pour exécuter une action locale de l'application Suivi AV/PER, réponds **UNIQUEMENT** par un bloc "
        "de code exactement au format suivant (sans texte parasite autour) :\n"
        "```json_tool_calls\n"
        '[{"name": "nom_outil", "arguments": {"param": "valeur"}}]\n'
        "```\n"
        "- Tu peux appeler plusieurs outils en parallèle dans le tableau.\n"
        "- Une fois que tu disposes de tous les résultats d'outils nécessaires (ou si aucun outil n'est requis), "
        "réponds directement en français clair et structuré (Markdown) **SANS** bloc `json_tool_calls`.\n"
        "- Utilise strictement les pseudonymes (`CLIENT_NNN`, `CTR_NNN`) dans tes arguments d'outils et tes réponses.\n\n"
        "### CATALOGUE DES OUTILS `suivi_*` DISPONIBLES\n"
        f"{catalog}"
    )

    conv_blocks: list[str] = []
    for entry in transcript_entries or []:
        role = str(entry.get("role") or "").strip().lower()
        content = str(entry.get("content") or "").strip()
        if role == "user" and content:
            conv_blocks.append(f"[UTILISATEUR]\n{content}")
        elif role == "assistant" and content:
            conv_blocks.append(f"[ASSISTANT]\n{content}")
        elif role == "tool" and content:
            t_name = str(entry.get("name") or "outil").strip()
            conv_blocks.append(f"[RÉSULTAT OUTIL {t_name}]\n{content}")
    agy_user = "\n\n---\n\n".join(conv_blocks)

    t0 = time.monotonic()
    res = _call_antigravity_cli(model, agy_sys, agy_user, timeout=timeout)
    elapsed_s = round(time.monotonic() - t0, 2)

    raw_content = str(res.get("content") or "")
    tool_calls = _parse_agy_tool_calls(raw_content, set(TOOL_SPECS_BY_NAME.keys()))
    visible_content = "" if tool_calls else raw_content.strip()
    if visible_content:
        _emit_event(
            on_event,
            {
                "type": "content_delta",
                "step": step,
                "delta": visible_content,
            },
        )

    raw_m = res.get("metrics") or {}
    prompt_tokens = int(raw_m.get("prompt_tokens") or 0)
    eval_tokens = int(raw_m.get("output_tokens") or 0)
    api_dur = float(raw_m.get("duration_seconds") or elapsed_s)
    tok_per_s = _compute_tok_per_s(eval_tokens, None, api_dur or elapsed_s)

    return {
        "content": visible_content,
        "thinking": "",
        "tool_calls": tool_calls,
        "raw_text": raw_content,
        "metrics": {
            "elapsed_s": round(api_dur, 2) if api_dur > 0 else elapsed_s,
            "prompt_tokens": prompt_tokens,
            "eval_tokens": eval_tokens,
            "tok_per_s": tok_per_s,
            "thinking_truncated": False,
        },
    }


def run_agent_turn(
    *,
    backend: str,
    base_url: str,
    model: str,
    history_messages: list[dict[str, Any]],
    user_text: str,
    demo_mode: bool = False,
    anonymize: bool = False,
    conversation_id: str = "default",
    num_ctx: int = 16384,
    disable_thinking: bool = True,
    max_steps: int = 8,
    max_tokens: int = 2048,
    max_thinking_chars: int = 4500,
    stream: bool = True,
    api_key: str | None = None,
    gateway: Any | None = None,
    on_tool_event: Callable[[dict[str, Any]], None] | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Exécute un tour complet d'agent local ou hybride (Sas RGPD local → API Gemini ou Antigravity CLI `agy`)."""
    turn_t0 = time.monotonic()
    backend_norm = (backend or "ollama").strip().lower()
    is_gemini_hybrid = backend_norm == "gemini_hybrid"
    is_agy = backend_norm == "antigravity_cli"
    is_hybrid = is_gemini_hybrid or is_agy
    tools = get_openai_tool_schemas()

    gw: Any | None = None
    resolved_api_key = ""
    safe_url = ""
    privacy_report: dict[str, Any] | None = None
    effective_anonymize = bool(anonymize)
    hybrid_system_prompt = SYSTEM_PROMPT_HYBRID
    skill_loaded = False
    gemini_contents: list[dict[str, Any]] = []
    agy_transcript: list[dict[str, Any]] = []
    llm_messages: list[dict[str, Any]] = []

    if is_hybrid:
        from hybrid_privacy_gateway import (
            DeanonymizeStreamFilter,
            HybridPrivacyGateway,
            _count_mask_tokens,
        )

        if is_gemini_hybrid:
            safe_url = validate_gemini_cloud_url(base_url or GEMINI_API_BASE_URL)
            resolved_api_key = (api_key or "").strip()
            if not resolved_api_key:
                from gemini_secret import load_gemini_api_key

                resolved_api_key = str(load_gemini_api_key() or "").strip()
            if not resolved_api_key:
                raise ValueError(
                    "Aucune clé API Gemini enregistrée dans le coffre chiffré local. "
                    "Renseignez votre clé dans « Moteur & RGPD »."
                )
        else:
            safe_url = "antigravity-cli://local"

        gw = gateway if gateway is not None else HybridPrivacyGateway(demo_mode=demo_mode)
        effective_anonymize = True
        hybrid_system_prompt, skill_loaded = load_hybrid_system_prompt()

        anon_history = gw.pseudonymize_messages((history_messages or [])[-12:])
        anon_user_text, prompt_stats = gw.pseudonymize_text(user_text)
        privacy_report = {
            "mode": backend_norm,
            "anonymized_prompt": anon_user_text,
            "clients_masked": prompt_stats["clients_masked"],
            "contracts_masked": prompt_stats["contracts_masked"],
            "patterns_masked": prompt_stats["patterns_masked"],
            "total_replacements": prompt_stats["total_replacements"],
            "vault_clients_count": gw.clients_count,
            "vault_contracts_count": gw.contracts_count,
            "skill_loaded": skill_loaded,
        }
        _emit_event(on_event, {"type": "privacy_ready", "report": privacy_report})

        if is_agy:
            for hm in anon_history:
                role = str(hm.get("role") or "").strip()
                content = str(hm.get("content") or "").strip()
                if role in {"user", "assistant"} and content:
                    agy_transcript.append({"role": role, "content": content})
            agy_transcript.append({"role": "user", "content": anon_user_text})
        else:
            for hm in anon_history:
                role = str(hm.get("role") or "").strip()
                content = str(hm.get("content") or "").strip()
                if role in {"user", "assistant"} and content:
                    gemini_contents.append(
                        {"role": "model" if role == "assistant" else "user", "parts": [{"text": content}]}
                    )
            gemini_contents.append({"role": "user", "parts": [{"text": anon_user_text}]})
    else:
        safe_url = validate_localhost_url(base_url)
        llm_messages = [{"role": "system", "content": SYSTEM_PROMPT_LOCAL}]
        # Conserver au plus les 12 derniers messages textuels pour préserver la RAM sur M1 16 Go
        for hm in (history_messages or [])[-12:]:
            role = str(hm.get("role") or "").strip()
            content = str(hm.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                llm_messages.append({"role": role, "content": content})
        llm_messages.append({"role": "user", "content": user_text})

    tool_events: list[dict[str, Any]] = []
    collected_charts: dict[str, str] = {}
    collected_artifacts: list[str] = []
    seen_artifacts: set[str] = set()
    pending_action: dict[str, Any] | None = None
    otp_request: dict[str, Any] | None = None
    final_content = ""

    total_eval_tokens = 0
    total_llm_elapsed = 0.0
    llm_steps = 0
    last_tok_per_s = 0.0
    any_thinking_truncated = False

    tool_payloads_sent: list[dict[str, Any]] = []
    tools_client_tokens = 0
    tools_contract_tokens = 0
    tools_pattern_masks = 0
    raw_anon_reply = ""
    resp_c_tok = 0
    resp_ctr_tok = 0

    for step_idx in range(max_steps):
        step_num = step_idx + 1
        _emit_event(
            on_event,
            {
                "type": "llm_start",
                "step": step_num,
                "max_steps": max_steps,
                "model": model,
                "num_messages": len(agy_transcript) if is_agy else (len(gemini_contents) if is_gemini_hybrid else len(llm_messages)),
            },
        )

        if is_agy:
            reply = _chat_antigravity_cli_agent(
                model,
                hybrid_system_prompt,
                agy_transcript,
                tools,
                step=step_num,
                on_event=on_event,
            )
        elif is_gemini_hybrid:
            reply = _chat_gemini_hybrid(
                safe_url,
                resolved_api_key,
                model,
                hybrid_system_prompt,
                gemini_contents,
                tools,
                stream=stream,
                step=step_num,
                max_tokens=max_tokens,
                stream_filter=DeanonymizeStreamFilter(gw) if gw is not None else None,
                on_event=on_event,
            )
        elif backend_norm == "ollama":
            reply = _chat_ollama(
                safe_url,
                model,
                llm_messages,
                tools,
                num_ctx=num_ctx,
                disable_thinking=disable_thinking,
                stream=stream,
                step=step_num,
                max_tokens=max_tokens,
                max_thinking_chars=max_thinking_chars,
                on_event=on_event,
            )
        else:
            reply = _chat_openai_local(
                safe_url,
                model,
                llm_messages,
                tools,
                num_ctx=num_ctx,
                stream=stream,
                step=step_num,
                max_tokens=max_tokens,
                max_thinking_chars=max_thinking_chars,
                on_event=on_event,
            )

        llm_steps += 1
        rm = reply.get("metrics") or {}
        if rm.get("thinking_truncated"):
            any_thinking_truncated = True
        step_elapsed = float(rm.get("elapsed_s") or 0.0)
        step_eval_tokens = int(rm.get("eval_tokens") or 0)
        step_prompt_tokens = int(rm.get("prompt_tokens") or 0)
        step_tok_per_s = float(rm.get("tok_per_s") or 0.0)
        total_eval_tokens += step_eval_tokens
        total_llm_elapsed += step_elapsed
        if step_tok_per_s > 0:
            last_tok_per_s = step_tok_per_s

        tool_calls = reply["tool_calls"]
        _emit_event(
            on_event,
            {
                "type": "llm_done",
                "step": step_num,
                "elapsed_s": step_elapsed,
                "tok_per_s": step_tok_per_s,
                "eval_tokens": step_eval_tokens,
                "prompt_tokens": step_prompt_tokens,
                "tool_calls_count": len(tool_calls),
            },
        )

        if not tool_calls:
            final_content = _strip_think_tags(reply["content"])
            if is_hybrid and gw is not None and final_content:
                raw_anon_reply = final_content
                resp_c_tok, resp_ctr_tok, _ = _count_mask_tokens(raw_anon_reply)
                final_content = gw.deanonymize_text(final_content)
            if not final_content and rm.get("thinking_truncated"):
                final_content = (
                    "⚠️ La réflexion interne du modèle a dépassé la limite de sécurité "
                    f"({max_thinking_chars} caractères) et a été interrompue pour éviter une boucle. "
                    "Les appels CLI déjà exécutés restent affichés ci-dessus ; "
                    "essayez un modèle **Instruct** sans `<think>` (ex. `ministral-3-8b-instruct-2512`) "
                    "ou reformulez plus simplement."
                )
            break

        # Ajouter le message assistant avec tool_calls au contexte courant
        if is_agy:
            agy_transcript.append(
                {
                    "role": "assistant",
                    "content": "```json_tool_calls\n"
                    + json.dumps(
                        [{"name": tc["name"], "arguments": tc["arguments"]} for tc in tool_calls],
                        ensure_ascii=False,
                    )
                    + "\n```",
                }
            )
        elif is_gemini_hybrid:
            gemini_contents.append({"role": "model", "parts": reply.get("raw_model_parts") or []})
        elif backend_norm == "ollama":
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": reply["content"] or "",
                    "tool_calls": [
                        {"function": {"name": tc["name"], "arguments": tc["arguments"]}}
                        for tc in tool_calls
                    ],
                }
            )
        else:
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": reply["content"] or "",
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )

        gemini_fn_responses: list[dict[str, Any]] = []
        for tc in tool_calls:
            try:
                preview_cmd = build_cli_command(
                    tc["name"],
                    tc["arguments"],
                    demo_mode=demo_mode,
                    anonymize=effective_anonymize,
                )
                preview_str = format_cli_preview(preview_cmd)
            except Exception:
                preview_str = tc["name"]

            _emit_event(
                on_event,
                {
                    "type": "tool_start",
                    "step": step_num,
                    "tool_name": tc["name"],
                    "cli_preview": preview_str,
                },
            )

            result = execute_tool(
                tc["name"],
                tc["arguments"],
                demo_mode=demo_mode,
                anonymize=effective_anonymize,
                allow_write=False,
                conversation_id=conversation_id,
                artifact_resolver=gw.resolve_local_artifact_path if (is_hybrid and gw is not None) else None,
            )
            ev = {
                "tool_name": tc["name"],
                "arguments": sanitize_args_for_storage(tc["arguments"]),
                "cli_preview": result.get("cli_preview", ""),
                "status": result.get("status", "error"),
                "duration_s": result.get("duration_s", 0.0),
                "message": result.get("message", ""),
            }
            tool_events.append(ev)
            if on_tool_event is not None:
                on_tool_event(ev)
            _emit_event(
                on_event,
                {
                    "type": "tool_done",
                    "step": step_num,
                    "event": ev,
                },
            )

            for k, v in (result.get("charts") or {}).items():
                collected_charts[k] = v
            for art in result.get("artifacts") or []:
                if art not in seen_artifacts:
                    seen_artifacts.add(art)
                    collected_artifacts.append(art)

            if result.get("requires_confirmation"):
                confirm_preview = result.get("cli_preview", "")
                if is_hybrid and gw is not None and confirm_preview:
                    confirm_preview = gw.deanonymize_text(confirm_preview)
                pending_action = {
                    "resolved": False,
                    "resolution": "",
                    "tool_name": tc["name"],
                    "arguments": sanitize_args_for_storage(tc["arguments"]),
                    "exec_arguments": result.get("raw_arguments_for_confirm") or dict(tc["arguments"]),
                    "reason": result.get("reason", ""),
                    "cli_preview": confirm_preview,
                }

            if result.get("otp_required"):
                raw_res = result.get("raw_result") or {}
                otp_request = {
                    "resolved": False,
                    "tool_name": tc["name"],
                    "exec_arguments": {
                        k: v
                        for k, v in (tc["arguments"] or {}).items()
                        if k != "otp"
                    },
                    "contact": str(raw_res.get("contact") or ""),
                    "type_contact": str(raw_res.get("type_contact") or ""),
                    "message": result.get("message", "Code de sécurité 2FA APICIL requis."),
                }

            if is_hybrid and gw is not None:
                # Défense en profondeur : repasser le résumé d'outil par le sas RGPD avant envoi au modèle cloud
                safe_summary, _ = gw.pseudonymize_text(result["llm_summary"])
                c_tok, ctr_tok, p_tok = _count_mask_tokens(safe_summary)
                tools_client_tokens += c_tok
                tools_contract_tokens += ctr_tok
                tools_pattern_masks += p_tok
                tool_payloads_sent.append(
                    {
                        "step": step_num,
                        "tool_name": tc["name"],
                        "client_tokens": c_tok,
                        "contract_tokens": ctr_tok,
                        "pattern_masks": p_tok,
                        "payload_chars": len(safe_summary),
                        "payload_preview": safe_summary[:1800]
                        + ("\n… [tronqué]" if len(safe_summary) > 1800 else ""),
                    }
                )
                if is_agy:
                    agy_transcript.append(
                        {
                            "role": "tool",
                            "name": tc["name"],
                            "content": safe_summary,
                        }
                    )
                else:
                    fn_resp_payload: dict[str, Any] = {
                        "name": tc["name"],
                        "response": {"output": safe_summary},
                    }
                    if tc.get("raw_id"):
                        fn_resp_payload["id"] = tc["raw_id"]
                    gemini_fn_responses.append({"functionResponse": fn_resp_payload})
            else:
                tool_msg: dict[str, Any] = {
                    "role": "tool",
                    "content": result["llm_summary"],
                }
                if backend_norm == "ollama":
                    tool_msg["tool_name"] = tc["name"]
                else:
                    tool_msg["tool_call_id"] = tc["id"]
                llm_messages.append(tool_msg)

        if is_gemini_hybrid and gemini_fn_responses:
            gemini_contents.append({"role": "user", "parts": gemini_fn_responses})
    else:
        final_content = (
            final_content
            or "J'ai atteint la limite d'étapes d'outils pour ce tour. Vous pouvez préciser votre demande pour continuer."
        )
        if is_hybrid and gw is not None and final_content:
            raw_anon_reply = final_content
            resp_c_tok, resp_ctr_tok, _ = _count_mask_tokens(raw_anon_reply)
            final_content = gw.deanonymize_text(final_content)

    if is_hybrid and privacy_report is not None:
        privacy_report.update(
            {
                "tools_sent_count": len(tool_payloads_sent),
                "tools_client_tokens": tools_client_tokens,
                "tools_contract_tokens": tools_contract_tokens,
                "tools_pattern_masks": tools_pattern_masks,
                "response_client_tokens_restored": resp_c_tok,
                "response_contract_tokens_restored": resp_ctr_tok,
                "total_pseudonyms_exchanged": (
                    int(privacy_report.get("total_replacements") or 0)
                    + tools_client_tokens
                    + tools_contract_tokens
                    + tools_pattern_masks
                ),
                "tool_payloads_sent": tool_payloads_sent,
                "anonymized_reply_preview": raw_anon_reply[:1800]
                + ("\n… [tronqué]" if len(raw_anon_reply) > 1800 else ""),
            }
        )

    total_elapsed_s = round(time.monotonic() - turn_t0, 2)
    avg_tok_per_s = last_tok_per_s
    if total_eval_tokens > 0 and total_llm_elapsed > 0 and avg_tok_per_s <= 0:
        avg_tok_per_s = round(total_eval_tokens / total_llm_elapsed, 1)

    return {
        "content": final_content,
        "tool_events": tool_events,
        "charts": collected_charts,
        "artifacts": collected_artifacts,
        "pending_action": pending_action,
        "otp_request": otp_request,
        "privacy_report": privacy_report,
        "metrics": {
            "total_elapsed_s": total_elapsed_s,
            "llm_steps": llm_steps,
            "eval_tokens": total_eval_tokens,
            "tok_per_s": avg_tok_per_s,
            "thinking_truncated": any_thinking_truncated,
        },
    }


class ConversationStore:
    """Stockage SQLite 100 % local des conversations et du journal d'audit RGPD."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path).expanduser().resolve() if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        if self.db_path == DEFAULT_DB_PATH:
            ensure_local_state_dir()
        self._init_schema()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    backend TEXT,
                    model TEXT,
                    demo_mode INTEGER DEFAULT 0,
                    pinned INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_events_json TEXT,
                    charts_json TEXT,
                    artifacts_json TEXT,
                    pending_action_json TEXT,
                    otp_request_json TEXT,
                    privacy_report_json TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    conversation_id TEXT,
                    tool_name TEXT NOT NULL,
                    cli_preview TEXT NOT NULL,
                    write_confirmed INTEGER DEFAULT 0,
                    status TEXT NOT NULL
                );
                """
            )
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "privacy_report_json" not in cols:
                conn.execute("ALTER TABLE messages ADD COLUMN privacy_report_json TEXT")

            conv_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(conversations)").fetchall()
            }
            if "pinned" not in conv_cols:
                conn.execute("ALTER TABLE conversations ADD COLUMN pinned INTEGER DEFAULT 0")

    def create_conversation(
        self,
        title: str = "Nouvelle conversation",
        *,
        backend: str = "ollama",
        model: str = "",
        demo_mode: bool = False,
    ) -> str:
        conv_id = uuid.uuid4().hex
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversations (id, title, created_at, updated_at, backend, model, demo_mode)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (conv_id, title.strip() or "Nouvelle conversation", now, now, backend, model, int(demo_mode)),
            )
        return conv_id

    def list_conversations(self, search: str = "", limit: int = 100) -> list[dict[str, Any]]:
        query = (search or "").strip()
        with self._connect() as conn:
            if query:
                pattern = f"%{query}%"
                rows = conn.execute(
                    """
                    SELECT DISTINCT c.*
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    WHERE c.title LIKE ? OR m.content LIKE ?
                    ORDER BY COALESCE(c.pinned, 0) DESC, c.updated_at DESC
                    LIMIT ?
                    """,
                    (pattern, pattern, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM conversations ORDER BY COALESCE(pinned, 0) DESC, updated_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        messages: list[dict[str, Any]] = []
        for r in rows:
            messages.append(
                {
                    "id": r["id"],
                    "conversation_id": r["conversation_id"],
                    "role": r["role"],
                    "content": r["content"],
                    "tool_events": json.loads(r["tool_events_json"]) if r["tool_events_json"] else [],
                    "charts": json.loads(r["charts_json"]) if r["charts_json"] else {},
                    "artifacts": json.loads(r["artifacts_json"]) if r["artifacts_json"] else [],
                    "pending_action": json.loads(r["pending_action_json"]) if r["pending_action_json"] else None,
                    "otp_request": json.loads(r["otp_request_json"]) if r["otp_request_json"] else None,
                    "privacy_report": json.loads(r["privacy_report_json"]) if r["privacy_report_json"] else None,
                    "created_at": r["created_at"],
                }
            )
        return messages

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        tool_events: list[dict[str, Any]] | None = None,
        charts: dict[str, str] | None = None,
        artifacts: list[str] | None = None,
        pending_action: dict[str, Any] | None = None,
        otp_request: dict[str, Any] | None = None,
        privacy_report: dict[str, Any] | None = None,
    ) -> int:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (
                    conversation_id, role, content, tool_events_json, charts_json,
                    artifacts_json, pending_action_json, otp_request_json, privacy_report_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    role,
                    content,
                    json.dumps(tool_events, ensure_ascii=False) if tool_events else None,
                    json.dumps(charts, ensure_ascii=False) if charts else None,
                    json.dumps(artifacts, ensure_ascii=False) if artifacts else None,
                    json.dumps(pending_action, ensure_ascii=False) if pending_action else None,
                    json.dumps(otp_request, ensure_ascii=False) if otp_request else None,
                    json.dumps(privacy_report, ensure_ascii=False) if privacy_report else None,
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            return int(cur.lastrowid)

    def update_message_pending_status(
        self,
        message_id: int,
        *,
        pending_action: dict[str, Any] | None | object = ...,
        otp_request: dict[str, Any] | None | object = ...,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if pending_action is not ...:
            sets.append("pending_action_json = ?")
            params.append(json.dumps(pending_action, ensure_ascii=False) if pending_action else None)
        if otp_request is not ...:
            sets.append("otp_request_json = ?")
            params.append(json.dumps(otp_request, ensure_ascii=False) if otp_request else None)
        if not sets:
            return
        params.append(int(message_id))
        with self._connect() as conn:
            conn.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id = ?", params)

    def rename_conversation(self, conversation_id: str, new_title: str) -> None:
        title = (new_title or "").strip()
        if not title:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title[:120], _utc_now_iso(), conversation_id),
            )

    def toggle_pin_conversation(self, conversation_id: str) -> bool:
        """Inverse l'état d'épinglage d'une conversation sans modifier ses messages."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(pinned, 0) AS pinned FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                return False
            new_val = 0 if int(row["pinned"]) else 1
            conn.execute(
                "UPDATE conversations SET pinned = ? WHERE id = ?",
                (new_val, conversation_id),
            )
            return bool(new_val)

    def delete_conversation(self, conversation_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        safe_conv = re.sub(r"[^a-zA-Z0-9_-]", "_", str(conversation_id))[:48]
        charts_subdir = ASSISTANT_CHARTS_ROOT / safe_conv
        if charts_subdir.exists():
            shutil.rmtree(charts_subdir, ignore_errors=True)

    def purge_all(self) -> None:
        """Droit à l'effacement RGPD : supprime toutes les conversations, messages, audit et graphiques locaux."""
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM messages;
                DELETE FROM conversations;
                DELETE FROM audit_log;
                """
            )
        if ASSISTANT_CHARTS_ROOT.exists():
            shutil.rmtree(ASSISTANT_CHARTS_ROOT, ignore_errors=True)

    def log_audit(
        self,
        conversation_id: str | None,
        tool_name: str,
        cli_preview: str,
        write_confirmed: bool,
        status: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_log (timestamp, conversation_id, tool_name, cli_preview, write_confirmed, status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_utc_now_iso(), conversation_id, tool_name, cli_preview, int(bool(write_confirmed)), status),
            )

    def get_audit_log(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
