"""Model client for the extraction stage.

Gemini by default, on the Generative Language API. The same key can also drive
marker's LLM pass during ingest (`--use_llm`), so one vendor covers the page
and the registry. Azure AI Foundry is reachable with `DGZ_PROVIDER=azure` for
comparison runs. Foundry resources live on `*.cognitiveservices.azure.com`, so
that path is built by hand rather than by an SDK that assumes
`*.openai.azure.com`.

Reproducibility matters beyond price. Some Foundry reasoning deployments refuse
`temperature` outright, which leaves the response cache as the only thing that
makes a re-run exact. Gemini accepts `temperature=0` and `seed`, so the pinning
is real before the cache is consulted rather than after.

Settings come from the process environment, then from the env file (see
`dgz.config`). The key is never logged and never written into an artefact. It
travels in a header, not in the URL, so it cannot end up in a proxy log.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .config import first_setting, setting

DEFAULT_API_VERSION = "2025-01-01-preview"
DEFAULT_DEPLOYMENT = ""
DEFAULT_PROVIDER = "gemini"
DEFAULT_GEMINI_MODEL = "gemini-3.1-pro-preview"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta"

# Gemini 3 is a thinking model and reasoning tokens are drawn from the same
# budget as the answer, so a 16k request can spend 16k thinking and return an
# empty string. Extraction is recall against a quoted span, not a problem that
# rewards deliberation, so the budget is capped low and `MAX_TOKENS` is treated
# as a failure rather than as a short answer.
DEFAULT_THINKING_LEVEL = "low"

class LLMError(RuntimeError):
    pass


# A digitization run has to be reproducible: the registry it produces gates
# G2-COVERAGE, and a gate whose input resamples every run cannot be compared with
# itself. Two `dgz extract` runs on byte-identical input differed by 14 parameters
# and 10 conditions before this.
#
# Three layers, weakest to strongest:
#   temperature 0   removes most sampling variance, but not all of it
#   seed            asks the provider for determinism; honoured on a best-effort
#                   basis, and `system_fingerprint` says whether the backend moved
#   cache           makes the re-run exact, because it does not call the model
#
# The first two are requests, not guarantees, and a deployment may refuse them
# outright: some reasoning deployments reject any temperature but 1. So they are sent
# optimistically and dropped if the provider says it does not support them
# (`_drop_unsupported`), which is recorded rather than hidden: it is the reason
# reproducibility rests on the cache.
#
# The cache is keyed on everything that can change the answer. `--refresh`
# re-samples deliberately.
DEFAULT_TEMPERATURE = 0.0
DEFAULT_SEED = 20260810
CACHE_VERSION = 1

# Distinguishes "caller did not say" from "caller said none" — a stage that wants
# the provider default has to be able to ask for it.
_UNSET: Any = object()


class Client:
    """Minimal chat client. One method, two modes: text and JSON."""

    def __init__(
        self,
        endpoint: Optional[str] = None,
        api_key: Optional[str] = None,
        deployment: Optional[str] = None,
        api_version: Optional[str] = None,
        cache_dir: Optional[str] = None,
        refresh: bool = False,
        temperature: Optional[float] = DEFAULT_TEMPERATURE,
        seed: Optional[int] = DEFAULT_SEED,
        provider: Optional[str] = None,
    ):
        def pick(name: str, fallback: Optional[str] = None) -> Optional[str]:
            return setting(name, fallback)

        self.provider = (provider or pick("DGZ_PROVIDER", DEFAULT_PROVIDER) or "").lower()
        if self.provider not in ("gemini", "azure"):
            raise LLMError(
                f"Unknown provider {self.provider!r}. Set DGZ_PROVIDER to 'gemini' or 'azure'."
            )

        # DGZ_MODEL is checked first so a cheaper model can be pointed at for
        # testing without changing the provider's own settings.
        if self.provider == "gemini":
            self.endpoint = (endpoint or pick("GEMINI_ENDPOINT") or GEMINI_ENDPOINT).rstrip("/")
            # Tools disagree on the name: GEMINI_API_KEY is the common one,
            # marker wants GOOGLE_API_KEY, and the Vercel AI SDK looks for
            # GOOGLE_GENERATIVE_AI_API_KEY. Read all three rather than making
            # the caller know which one this module meant.
            self.api_key = api_key or gemini_key()
            self.deployment = deployment or pick("DGZ_MODEL") or pick(
                "GEMINI_MODEL", DEFAULT_GEMINI_MODEL
            )
            self.api_version = "v1beta"
            self.thinking_level = pick("GEMINI_THINKING_LEVEL", DEFAULT_THINKING_LEVEL)
        else:
            self.endpoint = (endpoint or pick("AZURE_AI_ENDPOINT") or "").rstrip("/")
            self.api_key = api_key or pick("AZURE_AI_KEY")
            self.deployment = deployment or pick("DGZ_MODEL") or pick(
                "AZURE_AI_DEPLOYMENT", DEFAULT_DEPLOYMENT
            )
            self.api_version = api_version or pick("AZURE_AI_API_VERSION", DEFAULT_API_VERSION)
            self.thinking_level = None

        self.temperature = temperature
        self.seed = seed
        self.cache_dir = os.path.expanduser(cache_dir or pick("DGZ_CACHE_DIR") or os.path.join(
            "~", ".cache", "dgz", "llm"
        ))
        self.refresh = refresh
        self.calls = 0
        self.cache_hits = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        # Reasoning tokens, billed and budgeted but never returned. Worth its own
        # counter: it is the difference between "the model said little" and "the
        # model spent the whole budget before it said anything".
        self.thinking_tokens = 0
        # Set by the provider when it can attest which backend served the request.
        # A change here explains a changed answer at a fixed seed.
        self.fingerprints: List[str] = []
        # Determinism knobs this deployment rejected, discovered at run time.
        self.unsupported: List[str] = []

    def available(self) -> bool:
        return bool(self.endpoint and self.api_key and self.deployment)

    def _url(self) -> str:
        if self.provider == "gemini":
            # The key goes in a header, not the query string, so it cannot be
            # captured by anything that logs URLs.
            return f"{self.endpoint}/models/{self.deployment}:generateContent"
        return (
            f"{self.endpoint}/openai/deployments/{self.deployment}"
            f"/chat/completions?api-version={self.api_version}"
        )

    def _headers(self) -> Dict[str, str]:
        if self.provider == "gemini":
            return {"Content-Type": "application/json", "x-goog-api-key": self.api_key or ""}
        return {"Content-Type": "application/json", "api-key": self.api_key or ""}

    def _cache_key(self, payload: Dict[str, Any]) -> str:
        """Hash of everything that can change the answer."""
        material = json.dumps(
            {"v": CACHE_VERSION, "provider": self.provider, "deployment": self.deployment,
             "api_version": self.api_version, "payload": payload},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def _cache_read(self, key: str) -> Optional[str]:
        path = os.path.join(self.cache_dir, key[:2], key + ".json")
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh).get("content")
        except (OSError, ValueError):
            return None

    def _cache_write(self, key: str, content: str, meta: Dict[str, Any]) -> None:
        path = os.path.join(self.cache_dir, key[:2], key + ".json")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"content": content, **meta}, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass  # a cache that cannot be written is a slow run, not a failed one

    def _drop_unsupported(self, payload: Dict[str, Any], detail: str) -> Optional[str]:
        """Remove a parameter the model has just rejected. Returns its name.

        Reasoning models commonly refuse `temperature`, and some refuse `seed`.
        The response names the offending field, so take it at its word rather than
        maintaining a table of which model supports what.
        """
        try:
            err = (json.loads(detail) or {}).get("error") or {}
        except ValueError:
            return None

        if self.provider == "gemini":
            # Gemini does not return a machine-readable field name, so the knobs
            # this client sets are looked for by name in the message. Only those
            # — never an arbitrary token out of the error text.
            if err.get("status") not in ("INVALID_ARGUMENT", "FAILED_PRECONDITION"):
                return None
            message = str(err.get("message") or "")
            config = payload.get("generationConfig") or {}
            for knob in ("thinkingConfig", "seed", "temperature", "responseMimeType"):
                if knob in config and knob.lower() in message.lower():
                    config.pop(knob, None)
                    if knob not in self.unsupported:
                        self.unsupported.append(knob)
                    return knob
            return None

        if err.get("code") not in ("unsupported_value", "unsupported_parameter"):
            return None
        param = err.get("param")
        if not param or param not in payload:
            return None
        payload.pop(param, None)
        if param not in self.unsupported:
            self.unsupported.append(str(param))
        return str(param)

    def _payload(
        self,
        messages: List[Dict[str, str]],
        json_mode: bool,
        max_tokens: int,
        temperature: Optional[float],
        seed: Optional[int],
    ) -> Dict[str, Any]:
        """The request body, in the shape the chosen provider expects."""
        if self.provider != "gemini":
            payload: Dict[str, Any] = {
                "messages": messages,
                "max_completion_tokens": max_tokens,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            if temperature is not None:
                payload["temperature"] = temperature
            if seed is not None:
                payload["seed"] = seed
            return payload

        system = "\n\n".join(
            m["content"] for m in messages if m.get("role") == "system" and m.get("content")
        )
        contents = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m.get("content") or ""}],
            }
            for m in messages
            if m.get("role") != "system"
        ]

        config: Dict[str, Any] = {"maxOutputTokens": max_tokens}
        if json_mode:
            config["responseMimeType"] = "application/json"
        if temperature is not None:
            config["temperature"] = temperature
        if seed is not None:
            config["seed"] = seed
        if self.thinking_level:
            config["thinkingConfig"] = {
                "thinkingLevel": self.thinking_level,
                "includeThoughts": False,
            }

        payload = {"contents": contents, "generationConfig": config}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        return payload

    def _read(self, data: Dict[str, Any]) -> Tuple[str, Optional[str]]:
        """The text, and a fingerprint if the provider offered one.

        Raises rather than returning a partial answer. A slice that stopped at
        the token ceiling produces JSON missing its closing brace, and the
        callers above parse leniently enough to turn that into a short,
        plausible, wrong registry.
        """
        if self.provider != "gemini":
            choices = data.get("choices") or []
            if not choices:
                raise LLMError(f"No choices in response: {json.dumps(data)[:400]}")
            finish = choices[0].get("finish_reason")
            if finish == "length":
                raise LLMError("Response hit the token ceiling; raise max_tokens")
            content = choices[0].get("message", {}).get("content") or ""
            return content, data.get("system_fingerprint")

        usage = data.get("usageMetadata") or {}
        candidates = data.get("candidates") or []
        if not candidates:
            blocked = (data.get("promptFeedback") or {}).get("blockReason")
            raise LLMError(
                f"No candidates in response{f' (blocked: {blocked})' if blocked else ''}: "
                f"{json.dumps(data)[:400]}"
            )
        candidate = candidates[0]
        finish = candidate.get("finishReason")
        parts = (candidate.get("content") or {}).get("parts") or []
        # includeThoughts is off, but a thought part must never be mistaken for
        # the answer if that ever changes.
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))

        if finish == "MAX_TOKENS":
            spent = usage.get("thoughtsTokenCount") or 0
            raise LLMError(
                f"Response hit the token ceiling ({usage.get('candidatesTokenCount') or 0} "
                f"answer + {spent} reasoning tokens); raise max_tokens or lower "
                f"GEMINI_THINKING_LEVEL (currently {self.thinking_level})"
            )
        if finish and finish not in ("STOP", "MAX_TOKENS"):
            raise LLMError(f"Generation stopped: {finish}")
        if not text:
            raise LLMError(f"Empty response ({finish or 'no finish reason'})")

        return text, data.get("modelVersion")

    def chat(
        self,
        messages: List[Dict[str, str]],
        json_mode: bool = False,
        max_tokens: int = 16000,
        temperature: Optional[float] = _UNSET,
        seed: Optional[int] = _UNSET,
        retries: int = 3,
    ) -> str:
        if not self.available():
            raise LLMError(
                "Model is not configured. Set GEMINI_API_KEY in the environment or "
                "in .dgz.env (or DGZ_PROVIDER=azure with AZURE_AI_ENDPOINT, "
                "AZURE_AI_KEY and AZURE_AI_DEPLOYMENT). See docs/configuration.md."
            )

        temperature = self.temperature if temperature is _UNSET else temperature
        seed = self.seed if seed is _UNSET else seed
        payload = self._payload(messages, json_mode, max_tokens, temperature, seed)

        # Key on the payload as first constructed. A knob the deployment drops
        # mid-flight must not split the cache, or every run misses.
        key = self._cache_key(payload)
        if not self.refresh:
            hit = self._cache_read(key)
            if hit is not None:
                self.cache_hits += 1
                return hit

        body = json.dumps(payload).encode("utf-8")
        last: Optional[Exception] = None

        attempt = 0
        while attempt < retries:
            req = urllib.request.Request(
                self._url(), data=body, headers=self._headers(), method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=600) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.calls += 1
                usage = data.get("usage") or data.get("usageMetadata") or {}
                self.prompt_tokens += int(
                    usage.get("prompt_tokens") or usage.get("promptTokenCount") or 0
                )
                self.completion_tokens += int(
                    usage.get("completion_tokens") or usage.get("candidatesTokenCount") or 0
                )
                self.thinking_tokens += int(usage.get("thoughtsTokenCount") or 0)
                content, fingerprint = self._read(data)
                if fingerprint and fingerprint not in self.fingerprints:
                    self.fingerprints.append(str(fingerprint))
                self._cache_write(
                    key,
                    content,
                    {"provider": self.provider, "deployment": self.deployment,
                     "system_fingerprint": fingerprint,
                     "temperature": temperature, "seed": seed},
                )
                return content
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:600]
                dropped = self._drop_unsupported(payload, detail)
                if dropped:
                    # The deployment refuses a determinism knob. Losing the knob is
                    # survivable; losing the whole extraction because of it is not.
                    # Deliberately not counted as an attempt — the request was never
                    # tried, and there is one knob per retry to burn otherwise.
                    body = json.dumps(payload).encode("utf-8")
                    continue
                attempt += 1
                last = LLMError(f"HTTP {exc.code}: {detail}")
                if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(2 ** attempt * 3)
                    continue
                raise last
            except LLMError:
                # A truncated, blocked or empty response will not come back
                # different at the same seed. Re-raise rather than spend two
                # more full-size calls learning that.
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                last = exc
                if attempt < retries:
                    time.sleep(2 ** attempt * 2)
                    continue
                raise LLMError(str(exc)) from exc

        raise LLMError(str(last))

    def json(
        self,
        system: str,
        user: str,
        max_tokens: int = 16000,
        retries: int = 3,
        temperature: Optional[float] = _UNSET,
        seed: Optional[int] = _UNSET,
    ) -> Any:
        """Chat in JSON mode and parse. Tolerates a fenced block if one appears."""
        raw = self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            json_mode=True,
            max_tokens=max_tokens,
            retries=retries,
            temperature=temperature,
            seed=seed,
        )
        return parse_json(raw)

    def usage(self) -> Dict[str, Any]:
        """What a run cost, and what it would take to reproduce it."""
        return {
            "provider": self.provider,
            "model": self.deployment,
            "calls": self.calls,
            "cache_hits": self.cache_hits,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "thinking_tokens": self.thinking_tokens,
            "temperature": self.temperature,
            "seed": self.seed,
            "thinking_level": self.thinking_level,
            "system_fingerprints": list(self.fingerprints),
            "unsupported_params": list(self.unsupported),
        }


def parse_json(raw: str) -> Any:
    raw = (raw or "").strip()
    if not raw:
        raise LLMError("Empty response")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fenced = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1).strip())
        except json.JSONDecodeError:
            pass
    start = min([i for i in (raw.find("{"), raw.find("[")) if i >= 0], default=-1)
    if start >= 0:
        for end in range(len(raw), start, -1):
            chunk = raw[start:end].strip()
            if chunk and chunk[-1] in "}]":
                try:
                    return json.loads(chunk)
                except json.JSONDecodeError:
                    continue
    raise LLMError(f"Could not parse JSON from response: {raw[:300]}")


def gemini_key() -> Optional[str]:
    """The Gemini key, from the environment or the env file.

    Public because marker needs the same one: `dgz ingest` runs it with
    `--use_llm`, which is Gemini underneath. Reading it here means the key is
    resolved once, in one order, rather than each caller re-deciding which of
    the three names it goes by.
    """
    return first_setting("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY")


_client: Optional[Client] = None


def client(
    refresh: bool = False,
    deployment: Optional[str] = None,
    provider: Optional[str] = None,
) -> Client:
    """The process-wide client.

    Rebuilt when a caller asks for a different model or provider, or asks to
    re-sample, so a stage does not silently inherit an earlier stage's client.
    """
    global _client
    stale = _client is not None and (
        (refresh and not _client.refresh)
        or (deployment is not None and deployment != _client.deployment)
        or (provider is not None and provider.lower() != _client.provider)
    )
    if _client is None or stale:
        _client = Client(refresh=refresh, deployment=deployment, provider=provider)
    return _client
