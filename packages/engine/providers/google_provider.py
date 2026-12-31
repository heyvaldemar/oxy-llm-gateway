"""
GOOGLE GEMINI PROVIDER
======================

Purpose: Adapter for Google Gemini API (gemini-1.5-flash, gemini-1.5-pro)
Strategy: Convert OpenAI format -> Google format -> Execute -> Convert back to OpenAI format

The adapter speaks Gemini's REST API through the engine's shared httpx client and
sends the organization's key in the x-goog-api-key header of each request. The key
lives on the instance, which the registry builds for each request, and nowhere
else. (Up to 1.1.1 the adapter used Google's SDK and handed it the key through
genai.configure, a setting of the whole process: concurrent requests of different
organizations could leave with each other's key.)

OpenAI compatibility:
- Streaming outputs OpenAI-compatible SSE format
- Finish reasons mapped (stop, length, content_filter)
- Imports aligned with base.py

MOCK MODE (SIMULATOR):
    If API key starts with 'goog-test', returns mock responses without making real API calls.
    This enables local testing without spending money or requiring real API keys.

Key Differences from OpenAI:
1. System prompts: Go into `systemInstruction`, not the message list
2. Message roles: 'assistant' -> 'model', 'user' -> 'user'
3. Content structure: 'content' -> 'parts' array
4. Safety settings: Must be configured to avoid over-blocking

Model notes:
- Gemini 1.5 Flash: low per-token price
- Gemini 1.5 Pro: 1M token context

GEMINI_API_BASE (optional) names another server that speaks the same API, as
OPENAI_API_BASE does for OpenAI. The proofs point it at a recording fake.
"""

import os
import re
import json
import time
import uuid
import structlog
from typing import Dict, List, Optional, Any, AsyncGenerator
from decimal import Decimal
import httpx

from .base import LLMProvider, ProviderHTTPError
from security_utils import log_error_safe
from .pricing import PricingEngine, calculate_google_cost

log = structlog.get_logger()


# ============================================================================
# MOCK MODE CONFIGURATION
# ============================================================================

def is_mock_google_key(api_key: str) -> bool:
    """Check if this is a mock/test Google API key."""
    return api_key.startswith("goog-test")


def generate_mock_google_response(model: str, messages: list) -> Dict[str, Any]:
    """
    Generate a mock Google Gemini response (in OpenAI format).
    
    Returns a properly structured response that matches what complete() would return.
    """
    # Estimate token counts based on message content
    total_input_chars = sum(len(str(m.get("content", ""))) for m in messages)
    input_tokens = max(10, total_input_chars // 4)  # ~4 chars per token
    output_tokens = 15  # Fixed mock output length
    
    return {
        "id": f"chatcmpl-mock-gemini-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": f"[MOCK GEMINI RESPONSE] This is a simulated response for model {model}. Your request was processed successfully in mock mode."
                },
                "finish_reason": "stop"
            }
        ],
        "usage": {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens
        },
        # Custom field to indicate mock mode
        "_mock": True
    }


async def generate_mock_google_stream(model: str, messages: list) -> AsyncGenerator[str, None]:
    """
    Generate a mock Google Gemini streaming response (in OpenAI format).
    
    Yields SSE chunks in OpenAI format.
    """
    chunk_id = f"chatcmpl-mock-gemini-{uuid.uuid4().hex[:12]}"
    created = int(time.time())
    
    # Mock response text split into chunks
    mock_text = f"[MOCK GEMINI STREAM] Simulated streaming response for {model}."
    chunks = [mock_text[i:i+5] for i in range(0, len(mock_text), 5)]
    
    # Initial chunk with role
    initial_chunk = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]
    }
    yield f"data: {json.dumps(initial_chunk)}\n\n"
    
    # Content chunks
    for chunk_text in chunks:
        content_chunk = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": chunk_text}, "finish_reason": None}]
        }
        yield f"data: {json.dumps(content_chunk)}\n\n"
    
    # Final chunk
    final_chunk = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
    }
    yield f"data: {json.dumps(final_chunk)}\n\n"
    yield "data: [DONE]\n\n"

# ============================================================================
# GOOGLE API KEY VALIDATION
# ============================================================================

GOOGLE_API_KEY_REGEX = re.compile(r'^AIza[0-9A-Za-z_-]{35}$')

def validate_google_key_format(key: str) -> bool:
    """
    Validate Google API key format.
    
    Format: AIza[35 alphanumeric/underscore/hyphen characters]
    Example: AIzaSyD1234567890abcdefghijklmnopqrstu
    
    Returns:
        True if format is valid, False otherwise
    """
    return bool(GOOGLE_API_KEY_REGEX.match(key))

# ============================================================================
# GEMINI REST API
# ============================================================================

DEFAULT_API_BASE = "https://generativelanguage.googleapis.com"
API_VERSION = "v1beta"

# The model name is part of the URL path and comes from the caller. It is one path
# segment of letters, digits, dots, hyphens and underscores, and never something
# that could change the path (a slash, a dot-dot, a colon, a query).
MODEL_NAME_REGEX = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')

# Safety settings: BLOCK_NONE for enterprise use cases
# (Customers want content filtering OFF by default, they'll implement their own)
SAFETY_SETTINGS = [
    {"category": category, "threshold": "BLOCK_NONE"}
    for category in (
        "HARM_CATEGORY_HARASSMENT",
        "HARM_CATEGORY_HATE_SPEECH",
        "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "HARM_CATEGORY_DANGEROUS_CONTENT",
    )
]

# Gemini finishReason -> OpenAI finish_reason. Anything not listed is "stop".
FINISH_REASONS = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
    "PROHIBITED_CONTENT": "content_filter",
    "SPII": "content_filter",
    "IMAGE_SAFETY": "content_filter",
}

# ============================================================================
# GOOGLE GEMINI PROVIDER
# ============================================================================

class GoogleProvider(LLMProvider):
    """
    Google Gemini API adapter for Oxy Engine.
    
    Converts OpenAI-format requests to Gemini's REST format and back.
    Handles system instructions, role mapping, and safety settings.
    
    The organization's key goes in the x-goog-api-key header of each request this
    instance makes and is never put in a URL, a log line or a module-level setting.
    
    OpenAI compatibility:
    - stream() returns OpenAI-compatible SSE strings
    - complete() properly maps Gemini finish_reason to OpenAI format
    - All imports aligned with base.py (LLMProvider only)
    """
    
    def __init__(
        self,
        api_key: str,
        http_client: httpx.AsyncClient,
        provider_name: str = "google"
    ):
        """
        Initialize Google Gemini provider.
        
        Args:
            api_key: Google AI Studio API key (format: AIza...) or mock key (goog-test...)
            http_client: Shared async HTTP client
            provider_name: Provider identifier (default: "google")
            
        Raises:
            ValueError: If API key format is invalid (unless mock mode)
        """
        super().__init__(api_key, http_client, provider_name)
        
        self.api_key = api_key
        self.log = log.bind(provider="google")
        self._mock_mode = is_mock_google_key(api_key)
        self.base_url = (os.getenv("GEMINI_API_BASE") or DEFAULT_API_BASE).rstrip("/")
        
        # MOCK MODE: Skip validation
        if self._mock_mode:
            self.log.debug("google_provider_mock_mode")
            return
        
        if not validate_google_key_format(api_key):
            raise ValueError(
                "Invalid Google API key format. "
                "Expected format: AIza[35 characters]. "
                "Get your key from https://aistudio.google.com/app/api-keys"
            )
        
        self.log.debug("google_provider_initialized")  # built for each request: no key material, no info line
    
    # ------------------------------------------------------------------------
    # Request building
    # ------------------------------------------------------------------------
    
    def _headers(self) -> Dict[str, str]:
        """Headers of one request: the key is sent here and only here."""
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }
    
    def _safe_body(self, text: str) -> str:
        """An error body fit for a log line: cut short, and without the key should the server echo it."""
        return text.replace(self.api_key, "[redacted]")[:500]
    
    def _model_url(self, model: str, method: str) -> str:
        """URL of a model method, after checking that the model name is one path segment."""
        if not isinstance(model, str) or not MODEL_NAME_REGEX.match(model):
            raise ProviderHTTPError(
                status_code=400,
                provider="google",
                message="Invalid Gemini model name"
            )
        return f"{self.base_url}/{API_VERSION}/models/{model}:{method}"
    
    @staticmethod
    def _content_text(content: Any) -> str:
        """The text of an OpenAI message content: a string, or a list of typed parts."""
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content
                if not isinstance(part, dict) or part.get("type", "text") == "text"
            )
        return str(content)
    
    def _convert_messages_to_gemini_format(
        self, 
        messages: List[Dict[str, Any]]
    ) -> tuple[Optional[str], List[Dict[str, Any]]]:
        """
        Convert OpenAI message format to Gemini's REST format.
        
        OpenAI Format:
        [
          {"role": "system", "content": "You are helpful"},
          {"role": "user", "content": "Hello"},
          {"role": "assistant", "content": "Hi!"}
        ]
        
        Gemini Format:
        system_instruction = "You are helpful"
        contents = [
          {"role": "user", "parts": [{"text": "Hello"}]},
          {"role": "model", "parts": [{"text": "Hi!"}]}
        ]
        
        CRITICAL: System messages MUST be extracted and NOT included in contents.
        If left in contents, Gemini will hallucinate.
        
        Returns:
            (system_instruction, contents)
        """
        system_instruction = None
        contents = []
        
        for msg in messages:
            role = msg.get("role")
            text = self._content_text(msg.get("content", ""))
            
            if role == "system":
                # System messages become systemInstruction (separate field)
                if system_instruction is None:
                    system_instruction = text
                else:
                    # If multiple system messages, concatenate them
                    system_instruction += "\n\n" + text
            elif role in ("user", "assistant") and text:
                # OpenAI 'assistant' -> Gemini 'model'
                contents.append({
                    "role": "user" if role == "user" else "model",
                    "parts": [{"text": text}]
                })
        
        return system_instruction, contents
    
    def _build_payload(
        self,
        messages: list,
        temperature: Optional[float],
        max_tokens: Optional[int],
        kwargs: Dict[str, Any],
    ) -> Dict[str, Any]:
        """The body of a generateContent / streamGenerateContent request."""
        system_instruction, contents = self._convert_messages_to_gemini_format(messages)
        
        if not contents:
            raise ProviderHTTPError(
                status_code=400,
                provider="google",
                message="No messages found in request"
            )
        
        payload: Dict[str, Any] = {
            "contents": contents,
            "safetySettings": SAFETY_SETTINGS,
            "generationConfig": {
                # 0 is a temperature (deterministic); only a missing one gets the default
                "temperature": 0.7 if temperature is None else temperature,
                "maxOutputTokens": max_tokens or 4096,
                "topP": kwargs.get("top_p", 1.0),
            },
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
        return payload
    
    # ------------------------------------------------------------------------
    # Response reading
    # ------------------------------------------------------------------------
    
    @staticmethod
    def _extract_text(response: Dict[str, Any]) -> str:
        """Text of the first candidate: its text parts, joined."""
        candidates = response.get("candidates") or []
        if not candidates:
            return ""
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        return "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    
    def _finish_reason_of(self, response: Dict[str, Any]) -> Optional[str]:
        """
        The OpenAI finish_reason a Gemini response (or one streamed event) carries,
        or None when it carries none yet.
        
        A prompt Gemini refused has no candidate and a promptFeedback.blockReason:
        that is a content_filter too.
        """
        candidates = response.get("candidates") or []
        if not candidates:
            if (response.get("promptFeedback") or {}).get("blockReason"):
                self.log.warning("gemini_safety_block", reason=response["promptFeedback"]["blockReason"])
                return "content_filter"
            return None
        
        gemini_reason = candidates[0].get("finishReason")
        if not gemini_reason:
            return None
        gemini_reason = str(gemini_reason)
        finish_reason = FINISH_REASONS.get(gemini_reason, "stop")
        if finish_reason == "content_filter":
            self.log.warning("gemini_safety_block", reason=gemini_reason)
        elif gemini_reason not in FINISH_REASONS:
            self.log.warning("unknown_gemini_finish_reason", reason=gemini_reason)
        return finish_reason
    
    def _map_finish_reason(self, response: Dict[str, Any]) -> str:
        """Map Gemini's finishReason to OpenAI format ("stop" when the response names none)."""
        return self._finish_reason_of(response) or "stop"
    
    @staticmethod
    def _usage(response: Dict[str, Any]) -> tuple[int, int]:
        """(prompt tokens, completion tokens) from usageMetadata. Thinking is billed as output and
        tool-use prompts as input, and neither is inside the count named for its side."""
        usage = response.get("usageMetadata") or {}

        def count(name: str) -> int:
            return int(usage.get(name) or 0)

        return (count("promptTokenCount") + count("toolUsePromptTokenCount"),
                count("candidatesTokenCount") + count("thoughtsTokenCount"))
    
    # ------------------------------------------------------------------------
    # Completion
    # ------------------------------------------------------------------------
    
    async def complete(
        self,
        model: str,
        messages: list,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Execute non-streaming completion via Google Gemini API.
        
        Args:
            model: Gemini model name (e.g., "gemini-1.5-pro")
            messages: OpenAI-format messages
            temperature: Sampling temperature (0.0-2.0)
            max_tokens: Maximum tokens to generate
            **kwargs: Additional parameters (top_p, etc.)
            
        Returns:
            OpenAI-format completion response:
            {
                "id": "chatcmpl-...",
                "object": "chat.completion",
                "created": 1234567890,
                "model": "gemini-1.5-pro",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "..."},
                    "finish_reason": "stop"
                }],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "total_tokens": 30
                }
            }
            
        Raises:
            ProviderHTTPError: Gemini answered with an error status, or the request cannot be sent
            httpx.RequestError: Gemini could not be reached
            
        MOCK MODE: If API key starts with 'goog-test', returns mock response.
        """
        # MOCK MODE: no network call for test keys (MUST BE FIRST!)
        if self._mock_mode:
            self.log.info("google_hard_mock", model=model)
            return {
                "id": "mock-gemini-hard",
                "object": "chat.completion",
                "created": 1234567890,
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "HARD MOCK GEMINI"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}
            }
        
        url = self._model_url(model, "generateContent")
        payload = self._build_payload(messages, temperature, max_tokens, kwargs)
        
        try:
            response = await self.http_client.post(
                url,
                json=payload,
                headers=self._headers(),
                timeout=60.0  # 60 seconds for non-streaming
            )
            response.raise_for_status()
            result = response.json()
        
        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            safe_body = self._safe_body(e.response.text)
            # The status and a redacted message; the body only in privacy mode debug_full.
            log_error_safe(
                self.log, "google_api_error", e,
                model=model,
                status_code=status_code,
                **self.error_log_fields(safe_body)
            )
            raise ProviderHTTPError(
                status_code=status_code,
                provider="google",
                message=f"Google returned HTTP {status_code}",
                safe_body=safe_body
            )
        
        except Exception as e:
            self.log.error(
                "google_request_failed",
                model=model,
                error_type=type(e).__name__
            )
            raise
        
        response_text = self._extract_text(result)
        finish_reason = self._map_finish_reason(result)
        input_tokens, output_tokens = self._usage(result)
        cost = calculate_google_cost(model, input_tokens, output_tokens)
        
        self.log.info(
            "google_completion_success",
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=float(cost),
            finish_reason=finish_reason
        )
        
        # Return OpenAI-compatible response
        return {
            "id": f"chatcmpl-gemini-{os.urandom(12).hex()}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": response_text
                },
                "finish_reason": finish_reason
            }],
            "usage": {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens
            }
        }
    
    async def stream(
        self,
        model: str,
        messages: list,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> AsyncGenerator[str, None]:
        """
        Execute streaming completion via Google Gemini API.
        
        Output:
        - Yields OpenAI-compatible SSE strings: "data: {json}\n\n"
        - Includes role initialization chunk
        - Last chunk carries finish_reason and usage
        - Includes [DONE] marker
        
        MOCK MODE: If API key starts with 'goog-test', returns mock stream.
        
        Args:
            model: Gemini model name
            messages: OpenAI-format messages
            temperature: Sampling temperature
            max_tokens: Maximum tokens to generate
            **kwargs: Additional parameters
            
        Yields:
            OpenAI-format SSE strings:
            "data: {chunk}\n\n"
            ...
            "data: [DONE]\n\n"
            
        Raises:
            ProviderHTTPError: Gemini answered with an error status, or the request cannot be sent
            httpx.RequestError: Gemini could not be reached
        """
        # MOCK MODE: Return simulated stream for test keys
        if self._mock_mode:
            self.log.info("google_mock_stream", model=model)
            async for chunk in generate_mock_google_stream(model, messages):
                yield chunk
            return
        
        url = self._model_url(model, "streamGenerateContent")
        payload = self._build_payload(messages, temperature, max_tokens, kwargs)
        
        chunk_id = f"chatcmpl-gemini-{os.urandom(8).hex()}"
        created_timestamp = int(time.time())
        
        def sse(delta: Dict[str, Any], finish_reason: Optional[str] = None, usage: Optional[Dict[str, int]] = None) -> str:
            chunk: Dict[str, Any] = {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": created_timestamp,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]
            }
            if usage:
                chunk["usage"] = usage
            return f"data: {json.dumps(chunk)}\n\n"
        
        try:
            async with self.http_client.stream(
                "POST",
                url,
                params={"alt": "sse"},
                json=payload,
                headers=self._headers(),
                timeout=300.0  # 5 minutes for streaming
            ) as response:
                if response.status_code >= 400:
                    error_body = (await response.aread()).decode("utf-8", "replace")
                    safe_body = self._safe_body(error_body)
                    self.log.error(
                        "google_stream_error",
                        model=model,
                        status_code=response.status_code,
                        error_message="Google returned HTTP %d" % response.status_code,
                        **self.error_log_fields(safe_body)
                    )
                    raise ProviderHTTPError(
                        status_code=response.status_code,
                        provider="google",
                        message=f"Google returned HTTP {response.status_code}",
                        safe_body=safe_body
                    )
                
                # Role initialization first (OpenAI standard)
                yield sse({"role": "assistant"})
                
                finish_reason = "stop"
                input_tokens = 0
                output_tokens = 0
                
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        self.log.warning("google_stream_chunk_malformed")
                        continue
                    if not isinstance(event, dict):
                        continue
                    
                    chunk_text = self._extract_text(event)
                    if chunk_text:
                        yield sse({"content": chunk_text})
                    
                    finish_reason = self._finish_reason_of(event) or finish_reason
                    if event.get("usageMetadata"):
                        input_tokens, output_tokens = self._usage(event)
            
            usage = None
            if input_tokens or output_tokens:
                usage = {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens
                }
            
            # Final chunk with finish_reason (OpenAI standard)
            yield sse({}, finish_reason=finish_reason, usage=usage)
            
            # Send [DONE] marker (OpenAI standard)
            yield "data: [DONE]\n\n"
            
            self.log.info("google_stream_complete", model=model)
        
        except ProviderHTTPError:
            raise
        
        except Exception as e:
            self.log.error(
                "google_stream_failed",
                model=model,
                error_type=type(e).__name__
            )
            raise
    
    def get_pricing(self, model: str) -> Dict[str, Decimal]:
        """Get Google Gemini pricing from centralized pricing engine."""
        return PricingEngine.get_pricing(model)
    
    def calculate_cost(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int
    ) -> Decimal:
        """Calculate cost using centralized pricing engine."""
        return calculate_google_cost(model, prompt_tokens, completion_tokens)
    
    def get_supported_models(self) -> list[str]:
        """Get list of Google Gemini models."""
        return PricingEngine.get_models_by_provider("google")
    
    async def validate_key(self) -> bool:
        """
        Validate Google API key by listing one model.
        
        Returns:
            True if key is valid, False otherwise
        """
        try:
            response = await self.http_client.get(
                f"{self.base_url}/{API_VERSION}/models",
                params={"pageSize": 1},
                headers=self._headers(),
                timeout=10.0
            )
            return response.status_code == 200
        except Exception as e:
            self.log.warning("google_key_validation_failed", error_type=type(e).__name__)
            return False


# Factory function for easy instantiation
def create_google_provider(
    api_key: str,
    http_client: httpx.AsyncClient
) -> GoogleProvider:
    """
    Factory function to create Google provider instance.
    
    Args:
        api_key: Google API key (starts with "AIza")
        http_client: Async HTTP client
    
    Returns:
        GoogleProvider instance
    """
    return GoogleProvider(
        api_key=api_key,
        http_client=http_client,
        provider_name="google"
    )
