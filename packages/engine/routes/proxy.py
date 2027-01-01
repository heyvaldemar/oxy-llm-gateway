"""
Proxy Route - AI Gateway Core
==============================

This module handles the /v1/chat/completions endpoint - the main request
path of the Oxy gateway. Extracted from main.py for better modularity.

CRITICAL: This is the hot path. Any changes must be tested thoroughly.

Features:
- Multi-provider support (OpenAI, Anthropic, Google, Ollama, vLLM)
- Budget management with atomic Redis operations
- Response caching for cost optimization
- Rate limiting (per-minute + burst protection)
- Dead key detection
- Audit logging
- 🆕 Tool/Function call support with DLP scanning
- 🆕 Agent session tracking
- 🆕 Local model routing (Ollama/vLLM)

Security:
- API key authentication (via dependencies)
- Organization-level budgets
- RLS enforcement via Supabase
- DLP scanning (sensitive data detection)
- 🆕 Tool input/output DLP scanning
- 🆕 Tool permission enforcement (RBAC)

Performance:
- Redis caching (potential cost savings on repeated requests; depends on workload)
- HTTP/2 connection pooling
- Circuit breakers for provider failures
- Streaming support for real-time responses

Machine-readable error responses:
- All errors return JSON with: code, message, hint, retry_after (if applicable)
- AI agents can self-heal by reading the hint field
"""

import json
import hashlib
import datetime
import functools
import time
import asyncio
import os
import uuid
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request, HTTPException, BackgroundTasks, Depends
from fastapi.responses import Response, StreamingResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
import httpx

# Core imports
from core import (
    log,
    resources,
    SUPABASE_URL,
    RATE_LIMIT_PER_MINUTE,
    DLP_PATTERNS,  # DLP scanning patterns (ALWAYS ENABLED)
    EMAIL_PATTERN,
)
from core.control import (LIVE_SESSION_STATUSES, ControlUnavailable, canonical_uuid, check_execution_allowed,
                          get_org_status, is_session_terminated, session_context_key)
from dependencies import (
    build_api_key_dependency,
    db_error_log_fields,
    load_org_privacy_mode,
    get_user_and_key_from_api_key,
    get_supabase_headers,
    CacheData,
    auth_scheme,
    hash_key,
)
from security_utils import log_error_safe, provider_error_log_fields
from providers import provider_registry, ProviderHTTPError, PricingEngine
from core.costs import calculate_cost, record_request
from core.privacy_logging import DEFAULT_MODE
from core.recorded_text import MODEL_NAME_LIMIT, UNFIT_NAME, clean_name, name_forms, tool_name_for_row
from core.redaction import (
    API_KEY_SETTING, CARD_ALONE, as_searched, card_text, model_for_row, redact_arguments, redact_call_arguments,
)
from core.provider_failure import may_have_been_charged
from core.request_scan import body_texts
from core.shared_keys import SWITCH as SHARED_KEYS_SWITCH, may_use_shared_keys
from core.tool_call_log import write_tool_call_log
import re  # For DLP regex scanning
from routes.usage import get_org_monthly_usage, increment_org_monthly_usage, current_month_slug

# Router setup
router = APIRouter(prefix="/v1", tags=["proxy"])
api_key_dependency = build_api_key_dependency(lambda: get_user_and_key_from_api_key)

# Rate limiter
limiter = Limiter(key_func=get_remote_address)


# ============================================================================
# MACHINE-READABLE ERROR RESPONSES
# ============================================================================
# Structured errors that AI agents can parse and self-heal from.
# Every error includes: code, message, hint (for AI), retry_after (if applicable)
# ============================================================================

def ai_error(
    status_code: int,
    code: str,
    message: str,
    hint: str,
    retry_after: int | None = None,
    context: dict | None = None
) -> HTTPException:
    """
    Create an AI-readable error response.
    
    Args:
        status_code: HTTP status code
        code: Machine-readable error code (e.g., "BUDGET_EXCEEDED")
        message: Human-readable message
        hint: Instruction for AI agents on how to handle this error
        retry_after: Seconds to wait before retrying (for 429 errors)
        context: Additional context (e.g., budget limits, rate limits)
    
    Returns:
        HTTPException with structured JSON detail
    """
    detail = {
        "error": {
            "code": code,
            "message": message,
            "hint": hint,
        }
    }
    if retry_after is not None:
        detail["error"]["retry_after"] = retry_after
    if context:
        detail["error"]["context"] = context
    
    return HTTPException(status_code=status_code, detail=detail)


async def _load_org_plan_and_flags(org_id: str) -> Dict[str, Any]:
    """
    Fetch organization plan and guardrail flags from Supabase.
    """
    try:
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/organizations",
            params={
                "id": f"eq.{org_id}",
                "select": "subscription_plan,paused,auto_suspend_on_cost_spikes,last_paused_at,last_pause_reason",
                "limit": 1,
            },
            headers=get_supabase_headers(),
        )
        res.raise_for_status()
        rows = res.json()
        if not rows:
            return {
                "plan_tier": "free",
                "org_paused": None,
                "auto_suspend_on_cost_spikes": None,
            }
        row = rows[0]
        return {
            "plan_tier": row.get("subscription_plan") or "free",
            "org_paused": row.get("paused", False),
            "auto_suspend_on_cost_spikes": row.get("auto_suspend_on_cost_spikes", True),
            "last_paused_at": row.get("last_paused_at"),
            "last_pause_reason": row.get("last_pause_reason"),
        }
    except Exception as e:
        log_error_safe(log, "org_plan_fetch_failed", e, organization_id=org_id)
        return {
            "plan_tier": "free",
            "org_paused": None,
            "auto_suspend_on_cost_spikes": None,
        }


async def _load_org_privacy_mode(org_id: str, unknown: str | None = DEFAULT_MODE) -> str | None:
    """Fetch organization privacy_mode; `unknown` (metadata_only by default) when it cannot be read."""
    return await load_org_privacy_mode(org_id, unknown)

# Guardrails: resolve paused status with multiple fallbacks (http_client → supabase → default False)
async def _resolve_org_paused(organization_id: str, key_data: CacheData) -> bool:
    cached = key_data.get("org_paused")
    if cached is True:
        return True

    paused: bool | None = None

    # Try Supabase client if available (sync client used in tests)
    sb = getattr(resources, "supabase", None)
    if sb is not None:
        try:
            res = (
                sb.table("organizations")
                .select("paused")
                .eq("id", organization_id)
                .limit(1)
                .execute()
            )
            if hasattr(res, "__await__"):  # the engine's client is async; test fakes may not be
                res = await res
            rows = getattr(res, "data", []) or []
            if rows:
                paused = bool(rows[0].get("paused", False))
                key_data["org_paused"] = paused
                return paused
        except Exception:
            pass

    # Fallback to cached False if set, else default False
    if cached is False:
        return False
    key_data["org_paused"] = bool(paused) if paused is not None else False
    return key_data["org_paused"]

# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

# Local providers run on the operator's own hardware and most take no key. One
# started with an API key of its own (vLLM's --api-key) gets it the same two
# ways as a hosted provider: the organization's provider page, or <NAME>_API_KEY.
LOCAL_PROVIDERS = {"ollama", "vllm", "docker", "local"}
# Not a prefix any mock key uses (see MOCK_KEY_PREFIXES in the request path).
from providers.local_provider import NO_KEY_PLACEHOLDER as LOCAL_PROVIDER_PLACEHOLDER_KEY


class ProviderNotConfigured(HTTPException):
    """No key for this provider: none in the organization's provider settings, none in the environment.

    A 400 for the caller, and the only thing get_provider_api_key reads as "no key" for a
    local provider. Every other failure of the lookup (the database, the vault) stays what it is.
    """

    def __init__(self, provider_name: str, detail: str):
        super().__init__(status_code=400, detail=detail)
        self.provider_name = provider_name


async def get_provider_api_key(organization_id: str, provider_name: str) -> str:
    """The provider's key for this organization; a local provider that has none is not an error.

    Up to 1.0.6 a request for ollama/..., vllm/... or local/... answered 400
    "Provider not configured" for want of a key the model never needed.
    """
    try:
        return await _provider_key_from_config(organization_id, provider_name)
    except ProviderNotConfigured:
        if provider_name in LOCAL_PROVIDERS:
            return LOCAL_PROVIDER_PLACEHOLDER_KEY
        raise


async def _provider_key_from_config(organization_id: str, provider_name: str) -> str:
    """
    Fetch and DECRYPT the provider API key (OpenAI, Anthropic, Google) for an organization.
    
    SECURITY CRITICAL:
    - Provider keys are stored ENCRYPTED in Supabase Vault
    - The 'providers' table stores only a UUID reference (key_secret_id)
    - We must call vault.decrypted_secrets to get the actual plaintext key
    
    Args:
        organization_id: Organization UUID
        provider_name: Provider name ('openai', 'anthropic', 'google')
    
    Returns:
        Provider API key string (decrypted)
    
    Raises:
        HTTPException 400: If provider not configured for this organization
        HTTPException 500: If decryption fails
    """
    # Env-var fallback when no org-level provider key is configured. The
    # original code only honoured OPENAI_API_KEY; for a self-hosted
    # deployment any provider should be able to use the same pattern, so
    # also pick up ANTHROPIC_API_KEY and GOOGLE_API_KEY (or GEMINI_API_KEY)
    # when the dashboard hasn't been used to onboard a per-org key.
    # The operator's keys: only for the organizations the operator names.
    _ENV_FALLBACK = {
        "openai": ("OPENAI_API_KEY",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "google": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        "ollama": ("OLLAMA_API_KEY",),
        "vllm": ("VLLM_API_KEY",),
        "docker": ("DOCKER_API_KEY",),
        "local": ("LOCAL_API_KEY",),
    }
    env_fallback_key = None
    for env_name in _ENV_FALLBACK.get(provider_name, ()):
        candidate = os.getenv(env_name)
        if candidate:
            env_fallback_key = candidate
            break
    if env_fallback_key and not may_use_shared_keys(organization_id):
        env_fallback_key = None
    
    try:
        # STEP 1: Get the vault secret ID from providers table
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/providers",
            params={
                "select": "key_secret_id",
                "organization_id": f"eq.{organization_id}",
                "provider_name": f"eq.{provider_name}",
                "is_active": "eq.true",
                "limit": "1"
            },
            headers=get_supabase_headers(),
            timeout=10.0
        )
        
        if res.status_code != 200:
            # The database's error, by status and code: its body carries the row's values.
            log.error("provider_key_fetch_error",
                     organization_id=organization_id,
                     provider_name=provider_name,
                     **await db_error_log_fields(res, organization_id))
            if env_fallback_key:
                log.warning(
                    "provider_key_env_fallback",
                    provider=provider_name,
                    reason="supabase_fetch_failed"
                )
                return env_fallback_key
            raise HTTPException(
                status_code=500, 
                detail="Failed to fetch provider configuration"
            )
        
        rows = res.json()
        if not rows:
            if env_fallback_key:
                log.info(
                    "provider_key_env_fallback",
                    provider=provider_name,
                    reason="not_configured_in_db"
                )
                return env_fallback_key
            env_var_hint = {
                "openai": "OPENAI_API_KEY",
                "anthropic": "ANTHROPIC_API_KEY",
                "google": "GOOGLE_API_KEY",
            }.get(provider_name, f"{provider_name.upper()}_API_KEY")
            raise ProviderNotConfigured(
                provider_name,
                f"Provider '{provider_name}' not configured for this organization. Add its API key on the provider "
                f"page. The operator's own {env_var_hint} serves only the organizations named in {SHARED_KEYS_SWITCH}."
            )
        
        key_secret_id = rows[0].get('key_secret_id')
        if not key_secret_id:
            if env_fallback_key:
                log.warning(
                    "provider_key_env_fallback",
                    provider=provider_name,
                    reason="missing_key_reference"
                )
                return env_fallback_key
            raise HTTPException(
                status_code=500,
                detail=f"Provider key reference missing for {provider_name}"
            )
        
        # STEP 2: Decrypt the key using Supabase Vault RPC function
        # SECURITY: This calls the vault.decrypted_secrets view via RPC
        # The secret is decrypted server-side and returned over HTTPS. The function
        # answers only for the organization the secret belongs to, so it is told which.
        vault_res = await resources.http_client.post(
            f"{SUPABASE_URL}/rest/v1/rpc/fn_decrypt_provider_key",
            json={"p_secret_id": str(key_secret_id), "p_organization_id": str(organization_id)},
            headers=get_supabase_headers(),
            timeout=10.0
        )
        
        if vault_res.status_code != 200:
            # The vault's error, by status and code; its body only in debug_full (it can name what was decrypted).
            log.error("vault_decryption_failed",
                     organization_id=organization_id,
                     provider_name=provider_name,
                     **await db_error_log_fields(vault_res, organization_id))
            if env_fallback_key:
                log.warning(
                    "provider_key_env_fallback",
                    provider=provider_name,
                    reason="vault_decryption_failed"
                )
                return env_fallback_key
            raise HTTPException(
                status_code=500,
                detail=f"Failed to decrypt {provider_name} key from vault"
            )
        
        vault_data = vault_res.json()
        
        # Handle different response formats (object vs scalar)
        if isinstance(vault_data, dict):
            provider_key = vault_data.get('decrypted_secret') or vault_data.get('secret')
        elif isinstance(vault_data, str):
            provider_key = vault_data
        else:
            provider_key = None
        
        if not provider_key:
            log.error("vault_decryption_empty",
                     organization_id=organization_id,
                     provider_name=provider_name,
                     response_type=type(vault_data).__name__)
            if env_fallback_key:
                log.warning(
                    "provider_key_env_fallback",
                    provider=provider_name,
                    reason="vault_decryption_empty"
                )
                return env_fallback_key
            raise HTTPException(
                status_code=500,
                detail=f"Provider key decryption returned empty for {provider_name}"
            )
        
        log.info("provider_key_decrypted",
                organization_id=organization_id,
                provider_name=provider_name)
        
        return provider_key
        
    except HTTPException:
        raise
    except Exception as e:
        log.error("provider_key_fetch_failed", 
                 error=str(e),
                 organization_id=organization_id,
                 provider_name=provider_name)
        if env_fallback_key:
            log.warning(
                "provider_key_env_fallback",
                provider=provider_name,
                reason="unexpected_error"
            )
            return env_fallback_key
        raise HTTPException(
            status_code=500,
            detail="Failed to retrieve provider configuration"
        )

def get_rate_limit_key(request: Request) -> str:
    """Get rate limit key from API key (hashed, never the key itself) or IP."""
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        api_key = auth_header.replace("Bearer ", "").strip()
        return f"key:{hash_key(api_key)}"
    return f"ip:{get_remote_address(request)}"


async def check_burst_rate_limit(request: Request, user_id: str) -> None:
    """
    Burst rate limiter: 10 requests/second per user.
    
    Prevents rapid-fire attacks (DDoS, credential stuffing).
    SlowAPI only checks per-minute, allowing short bursts.
    """
    burst_key = f"burst:{user_id}"
    burst_window = 1  # 1 second
    # Per-user requests per second; BURST_LIMIT_PER_SECOND overrides (the proofs raise it).
    burst_limit = int(os.getenv("BURST_LIMIT_PER_SECOND", "10"))
    
    if resources.redis is None or not hasattr(resources.redis, "incr"):
        log.debug("burst_rate_limit_disabled", user_id=user_id)
        return
    try:
        current_count = await resources.redis.incr(burst_key)
        if current_count == 1:
            await resources.redis.expire(burst_key, burst_window)
        if current_count > burst_limit:
            log.warn(
                "burst_rate_limit_exceeded",
                user_id=user_id,
                count=current_count,
                limit=burst_limit,
            )
            raise ai_error(
                status_code=429,
                code="RATE_LIMITED",
                message=f"Rate limit exceeded: {burst_limit} requests per second.",
                hint="Implement exponential backoff. Start with 1 second delay, double on each retry. Max 5 retries.",
                retry_after=1,
                context={"limit": burst_limit, "window": "1 second"},
            )
    except HTTPException:
        raise
    except Exception as e:
        log.error("burst_rate_limit_check_failed", user_id=user_id, error=str(e)[:100])


# What a request is reserved for: its size and the limit it sets.
RESERVED_OUTPUT_TOKENS = 2000   # an OpenAI or local request that sets no limit
ADAPTER_OUTPUT_TOKENS = 4096    # what the Anthropic and Gemini adapters send when none is set
IMAGE_TOKENS = 10_000           # an image is billed by its size on screen, not by its bytes
DEAR_IMAGE_TOKENS = 50_000      # gpt-4o-mini: 2,833 tokens and 5,667 a tile, 48,169 at most
FILE_TOKENS = 50_000            # a file or document, on top of its bytes: they do not say what it holds
IMAGE_PARTS = ("image_url", "input_image", "image")


def _asked(value) -> int:
    """A limit the request sets, or 0. One written as a string or a fraction counts too: some
    servers read it."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        number = value if isinstance(value, int) else int(float(value))
    except (ValueError, OverflowError):
        return 0
    return min(number, 10_000_000) if number > 0 else 0


def _without_image_bytes(part: dict) -> dict:
    """An image part with the image itself taken out and everything else left to be counted."""
    held, source = part.get("image_url"), part.get("source")
    if isinstance(held, str) and held.startswith("data:"):
        return {**part, "image_url": ""}
    if isinstance(held, dict) and str(held.get("url", "")).startswith("data:"):
        return {**part, "image_url": {**held, "url": ""}}
    if isinstance(source, dict) and source.get("type") == "base64":
        return {**part, "source": {**source, "data": ""}}
    return part


def _count_parts(parts: list, found: dict) -> list:
    """Content parts as they are counted by size, and the images and files among them, also in the
    parts a tool result or a document holds. Anything else is read by a provider as text."""
    out = []
    for part in parts:
        if isinstance(part, dict):
            kind = part.get("type")
            if kind in IMAGE_PARTS:
                found["images"] += 1
                part = _without_image_bytes(part)
            elif kind in ("file", "document"):
                found["files"] += 1
                source = part.get("source")
                if isinstance(source, dict) and isinstance(source.get("content"), list):
                    part = {**part, "source": {**source, "content": _count_parts(source["content"], found)}}
            elif kind == "tool_result" and isinstance(part.get("content"), list):
                part = {**part, "content": _count_parts(part["content"], found)}
        out.append(part)
    return out


def _misshapen(body: dict) -> Optional[str]:
    """The name of the field that is not a list of objects, or None. `tools` and `functions` may
    be left out or null; `messages` left out is the provider's to refuse."""
    for name in ("messages", "tools", "functions"):
        if name not in body or (body[name] is None and name != "messages"):
            continue
        if not isinstance(body[name], list) or not all(isinstance(item, dict) for item in body[name]):
            return name
    return None


def reserved_tokens(provider: str, model: str, body: dict) -> tuple:
    """(input, output) tokens a request is reserved for. Input: three bytes of what is sent to a
    token, which is on the high side for text, and never less than 500 a message plus 1,000.
    Output: the limit the adapter sends on, once for each choice asked for."""
    found, messages = {"images": 0, "files": 0}, []
    for message in body.get("messages") or []:
        if isinstance(message, dict) and isinstance(message.get("content"), list):
            message = {**message, "content": _count_parts(message["content"], found)}
        messages.append(message)
    sent = [messages] + [body[k] for k in ("tools", "functions", "response_format") if body.get(k)]
    size = sum(len(json.dumps(part, ensure_ascii=False).encode("utf-8", "replace")) for part in sent)
    per_image = DEAR_IMAGE_TOKENS if model.startswith("gpt-4o-mini") else IMAGE_TOKENS
    input_tokens = (max((size + 2) // 3 + 8 * len(messages), 500 * len(messages) + 1000)
                    + found["images"] * per_image + found["files"] * FILE_TOKENS)
    if provider == "openai":
        limit = max(_asked(body.get("max_tokens")), _asked(body.get("max_completion_tokens")))
        return input_tokens, (limit or RESERVED_OUTPUT_TOKENS) * min(_asked(body.get("n")) or 1, 128)
    unset = ADAPTER_OUTPUT_TOKENS if provider in ("anthropic", "google") else RESERVED_OUTPUT_TOKENS
    return input_tokens, _asked(body.get("max_tokens")) or unset


def estimate_max_cost_for_model(model: str, body: dict) -> Decimal:
    """What the budget reserves before the provider is called. The actual cost replaces it after."""
    provider = provider_registry.get_provider_name_for_model(model)
    input_tokens, output_tokens = reserved_tokens(provider, model, body)
    return PricingEngine.calculate_cost(model, input_tokens, output_tokens)


def _log_supabase_side_effect_failure(event: str, level: str = "warning", **fields) -> None:
    """
    Centralized logging for non-critical Supabase side effects (request logs, achievements).
    Keeps user traffic flowing while still emitting useful diagnostics.
    """
    logger = getattr(log, level, log.warning)
    logger(event, **fields)


async def log_request(
    user_id: str,
    project_id: str,
    organization_id: str,
    model: str,
    provider: str,
    status: str,
    threat: str,
    threat_type: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost: Decimal,
    subscription_id: str,
    reserved_amount: Decimal,
    *,
    privacy_mode: str | None = None,
    prompt_text: str | None = None,
    response_text: str | None = None,
    latency_ms: int | None = None,
    api_key_id: str | None = None,
    agent_id: str | None = None,
    session_id: str | None = None,
):
    """
    Backward-compatible wrapper around core.costs.record_request. The key, agent
    and session go on the row: without them a served request was not attributed
    to the key that made it.
    """
    await record_request(
        user_id=user_id,
        project_id=project_id,
        organization_id=organization_id,
        api_key_id=api_key_id,
        agent_id=agent_id,
        session_id=session_id,
        model=model,
        provider=provider,
        status=status,
        threat=threat,
        threat_type=threat_type,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost=cost,
        subscription_id=subscription_id,
        reserved_amount=reserved_amount,
        cache_hit=False,
        cost_tags={"project_id": project_id},
        privacy_mode=privacy_mode,
        prompt_text=prompt_text,
        response_text=response_text,
        latency_ms=latency_ms,
    )


KEY_USE_WINDOW_SECONDS = 60
_key_use_writes: set = set()  # references to the fire-and-forget writes, so none is collected early


async def touch_key_last_used(key_id: Optional[str]) -> bool:
    """Write api_keys.last_used_at for a key that just made a request, at most once
    a minute per key; True when this call wrote it.

    Nothing wrote the column before, so the dashboard's API Keys page said "Never"
    for every key, used or not. The minute is kept in Redis (SET NX EX), so a burst
    of requests costs one database write. When Redis or the database cannot answer,
    the write is skipped: it never holds up or fails the request it is about.
    """
    if not key_id or getattr(resources, "redis", None) is None or getattr(resources, "http_client", None) is None:
        return False
    try:
        first = await resources.redis.set("key_used:%s" % key_id, "1", nx=True, ex=KEY_USE_WINDOW_SECONDS)
    except Exception:
        return False
    if not first:
        return False
    try:
        res = await resources.http_client.patch(
            f"{SUPABASE_URL}/rest/v1/api_keys",
            params={"id": f"eq.{key_id}"},
            headers=get_supabase_headers(prefer="return=minimal"),
            json={"last_used_at": datetime.datetime.now(datetime.timezone.utc).isoformat()},
            timeout=5.0,
        )
        res.raise_for_status()
        return True
    except Exception as e:
        log_error_safe(log, "key_last_used_write_failed", e, key_id=key_id)
        return False


def note_key_use(key_id: Optional[str]) -> None:
    """touch_key_last_used without waiting for it: the request goes on at once."""
    task = asyncio.create_task(touch_key_last_used(key_id))
    _key_use_writes.add(task)
    task.add_done_callback(_key_use_writes.discard)


# What a refused request may cost: how much of its body is read to name its
# model, and how long that name may be in its audit row.
REFUSED_BODY_READ_LIMIT = 1024 * 1024


async def _model_of(request: Request) -> str:
    """The model a request asked for, for the audit row of a request refused before
    its body is parsed, as a row may hold it; "unknown" when the body is not JSON,
    names none or is longer than REFUSED_BODY_READ_LIMIT."""
    try:
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > REFUSED_BODY_READ_LIMIT:
                return "unknown"
        body = json.loads(bytes(raw))
        return model_for_row(body.get("model") if isinstance(body, dict) else None)
    except Exception:
        return "unknown"


async def record_blocked_request(
    *,
    key_data: CacheData,
    model: str,
    messages: list,
    reason: str,
    request_start_ms: float,
    agent_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> None:
    """Write a request_logs row for a request the gateway refused by policy: the
    budget, the kill switch, the burst limit, a suspended organization, a body
    that is not JSON. Such a refusal is not a threat (threat_detected false);
    DLP findings are recorded where DLP runs.

    Awaited rather than queued: these paths end in a raised error or an early
    response, and the audit trail must not depend on background tasks running.
    """
    try:
        await record_request(
            user_id=key_data["user_id"],
            project_id=key_data["project_id"],
            organization_id=key_data["organization_id"],
            api_key_id=key_data.get("key_id"),
            model=model,
            provider="blocked",
            status="blocked",
            threat="blocked",
            threat_type=reason,
            prompt_tokens=0,
            completion_tokens=0,
            cost=Decimal("0"),
            subscription_id=None,
            reserved_amount=Decimal("0"),
            cache_hit=False,
            # Agent and session ids on a refused request come from request headers and
            # are not verified to belong to this organization: keep them as claims in
            # cost_tags, never in the agent_id/session_id foreign-key columns.
            cost_tags={"project_id": key_data["project_id"], "claimed_agent_id": agent_id, "claimed_session_id": session_id},
            privacy_mode=key_data.get("privacy_mode") or DEFAULT_MODE,
            prompt_text=json.dumps(messages),
            response_text=None,
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
            threat_detected=False,
        )
    except Exception as e:
        log.warning("blocked_request_log_failed", reason=reason, error=str(e)[:200])


async def record_failed_request(
    *,
    key_data: CacheData,
    model: str,
    provider: str,
    subscription_id: Optional[str],
    reserved_amount: Decimal,
    privacy_mode: Optional[str],
    prompt_text: Optional[str],
    request_start_ms: float,
    agent_id: Optional[str] = None,
    session_id: Optional[str] = None,
    error: Optional[BaseException] = None,
) -> None:
    """Write the request_logs row of a request the gateway accepted and could not serve
    (the provider answered with an error, could not be reached, or the request could not
    be built). The budget reserved for it is given back where nothing can be owed for
    `error`; otherwise it stays spent, and the row shows it as the request's cost with
    the threat type "no_answer" (core/provider_failure.py).

    Awaited, never queued. Up to 1.1.3 these paths queued the row as a background task and
    then raised: FastAPI does not run background tasks of a request that raises, so such a
    request left no row and its reservation stayed counted as spent for good.
    """
    unanswered = may_have_been_charged(error)
    cost = (reserved_amount or Decimal("0")) if unanswered else Decimal("0")
    if unanswered:
        log.warning("reservation_kept_no_answer", provider=provider, project_id=key_data.get("project_id"),
                    cost=float(cost))
    try:
        await log_request(
            key_data["user_id"], key_data["project_id"], key_data["organization_id"], model, provider,
            "error", "safe", "no_answer" if unanswered else "none", 0, 0, cost, subscription_id, reserved_amount,
            api_key_id=key_data.get("key_id"), agent_id=agent_id, session_id=session_id,
            privacy_mode=privacy_mode,
            prompt_text=prompt_text,
            response_text=None,
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
        )
    except Exception as e:
        log_error_safe(log, "failed_request_log_failed", e, project_id=key_data.get("project_id"))


async def check_and_celebrate_first_request(user_id: str, cost: Decimal, model: str):
    """
    FIRST REQUEST ACHIEVEMENT
    =========================
    
    Check if this is the user's first API request.
    If so, create an achievement record that the dashboard shows once.
    
    Implementation:
    1. Check if user has any previous request_logs (count = 0?)
    2. If 0: Insert achievement record ("first_request")
    3. Frontend polls achievements table → detects new achievement
    4. Frontend shows <CelebrationModal />
    """
    try:
        if getattr(resources, "http_client", None) is None or getattr(resources, "supabase", None) is None:
            _log_supabase_side_effect_failure(
                "first_request_ceremony_skipped_supabase_missing",
                level="info",
                user_id=user_id,
            )
            return

        count_res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/request_logs",
            params={
                "select": "id",
                "user_id": f"eq.{user_id}",
                "limit": "1"
            },
            headers=get_supabase_headers(prefer="count=exact"),
            timeout=5.0
        )
        
        if count_res.status_code != 200:
            _log_supabase_side_effect_failure(
                "first_request_check_failed_http",
                level="warning",
                user_id=user_id,
                status=count_res.status_code,
            )
            return
        
        content_range = count_res.headers.get('Content-Range', '0-0/0')
        total_count = int(content_range.split('/')[-1])
        
        if total_count <= 1:
            log.info("first_request_detected", user_id=user_id, model=model, cost=float(cost))
            
            achievement_data = {
                "cost_saved": float(cost),
                "model": model,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
            }
            
            try:
                resp = await resources.supabase.table("user_achievements").insert({
                    "user_id": user_id,
                    "achievement_type": "first_request",
                    "achievement_data": achievement_data
                }).execute()
                status_code = getattr(resp, "status_code", 200)
                if status_code == 409:
                    log.debug("first_request_achievement_already_exists", user_id=user_id)
                elif status_code and status_code >= 400:
                    _log_supabase_side_effect_failure(
                        "first_request_achievement_failed_soft",
                        level="warning",
                        user_id=user_id,
                        status_code=status_code,
                    )
                else:
                    log.info("first_request_achievement_created", 
                            user_id=user_id, 
                            cost_saved=float(cost))
            except Exception as e:
                if "duplicate key" in str(e).lower() or "unique constraint" in str(e).lower() or "409" in str(e):
                    log.debug("first_request_achievement_already_exists", user_id=user_id)
                else:
                    _log_supabase_side_effect_failure(
                        "first_request_achievement_failed_soft",
                        level="warning",
                        user_id=user_id,
                        error=str(e)[:200],
                    )
        
    except Exception:
        # Fail silently - don't block request if ceremony fails
        _log_supabase_side_effect_failure(
            "first_request_ceremony_failed_soft",
            level="warning",
            user_id=user_id,
        )



# ============================================================================
# DLP SCANNER (ALWAYS ENABLED - NO DEV MODE BYPASS)
# ============================================================================
# CRITICAL: This scanner runs ALWAYS, even on localhost/development.
# Every request is scanned, in every environment.
# ============================================================================

def scan_for_secrets(messages: list, cards_alone: bool = False) -> dict:
    """
    Scan messages for sensitive data (API keys, secrets, PII).

    CRITICAL: This function runs ALWAYS - no environment bypass.

    Args:
        messages: List of message dicts with 'content' field
        cards_alone: a card number counts only where it stands apart, not inside a longer
            run of digits or a UUID (core/request_scan.card_text)

    Returns:
        dict with:
            - threat_detected: bool
            - threat_type: str (first detected pattern type or 'none')
            - threat_count: int (total matches across all patterns)
            - details: list of detected pattern names
    """
    threat_detected = False
    threat_types = []
    threat_count = 0
    
    # Extract all text content from messages
    all_content = ""
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            all_content += content + " "
        elif isinstance(content, list):
            # Handle multimodal content (text + images)
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    all_content += item.get("text", "") + " "
    
    # Heuristic combo: email + api_key-like token should count as a threat.
    # We deliberately do NOT flag email-only. This is only used when both signals exist.
    # Linear in the prompt's length: a match starts only where a run of address
    # characters starts, and each part is bounded by the RFC's lengths. The old
    # pattern restarted at every character of a long run ('%' * n): quadratic, and
    # 200,000 characters held the event loop for about 45 s (tests/test_dlp_linear.py).
    email_matches = re.findall(EMAIL_PATTERN, all_content)
    api_key_like_matches = re.findall(API_KEY_SETTING, all_content, re.IGNORECASE)
    if email_matches and api_key_like_matches:
        threat_detected = True
        threat_types.extend(["email", "api_key_like"])
        threat_count += len(email_matches) + len(api_key_like_matches)
        log.warning(
            "dlp_combo_email_and_key_detected",
            email_matches=len(email_matches),
            api_key_like_matches=len(api_key_like_matches),
        )

    # Scan for each DLP pattern
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        searched = all_content
        if cards_alone and pattern_name == "credit_card":
            pattern_regex, searched = CARD_ALONE, card_text(all_content)
        try:
            matches = re.findall(pattern_regex, searched, re.IGNORECASE)
            if matches:
                threat_detected = True
                threat_types.append(pattern_name)
                threat_count += len(matches)
                log.warning(
                    "dlp_threat_detected",
                    pattern=pattern_name,
                    match_count=len(matches),
                    # DO NOT log the actual matches (secret leakage!)
                )
        except re.error as e:
            log.error("dlp_regex_error", pattern=pattern_name, error=str(e)[:100])

    return {
        "threat_detected": threat_detected,
        "threat_type": threat_types[0] if threat_types else "none",
        "threat_count": threat_count,
        "details": threat_types
    }


def scan_request_for_secrets(messages: list, body: dict) -> dict:
    """What a request holds, its tool definitions apart (scan_tools_for_secrets).

    A message's text is read as scan_for_secrets reads it, and everything else the provider would
    receive is read too: every string, key and number of the body (core/request_scan).
    """
    text = scan_for_secrets(messages)
    rest = {k: v for k, v in body.items() if k not in ("tools", "functions")}
    # Ids of long digits are ordinary there, so a card number has to stand apart.
    whole = scan_for_secrets([{"content": "\n".join(body_texts(rest))}], cards_alone=True)
    found = text["details"] + [name for name in whole["details"] if name not in text["details"]]
    return {
        "threat_detected": bool(found),
        "threat_type": found[0] if found else "none",
        "threat_count": max(text["threat_count"], whole["threat_count"]),
        "details": found,
    }


def redact_secrets(content: str) -> str:
    """
    Redact detected secrets from content before logging.
    
    CRITICAL: Use this when logging message content (audit trail).
    """
    redacted = content
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        try:
            redacted = re.sub(pattern_regex, f"[REDACTED_{pattern_name.upper()}]", redacted, flags=re.IGNORECASE)
        except re.error:
            pass
    return redacted


def redact_tool_name(name: str) -> str:
    """A tool's name with its secrets replaced, or the label when what is left still holds
    a finding or an `api_key=` value."""
    redacted = redact_secrets(name)
    left = (scan_for_secrets([{"content": redacted}])["threat_detected"]
            or re.search(API_KEY_SETTING, redacted, re.IGNORECASE))
    return UNFIT_NAME if left else redacted


# ============================================================================
# TOOL/FUNCTION CALL DLP SCANNER (AGENT SUPPORT)
# ============================================================================
# CRITICAL: Agents use tools to interact with external systems.
# Tool parameters and outputs can contain secrets.
# Tool inputs and outputs are scanned too.
# ============================================================================

def _first_threat_type(current: str, found: str) -> str:
    """The type of the first scan that found something.

    A scan that finds nothing hands back the string "none", which is truthy, so
    `current or found` kept "none" and a secret that sat only in `tools` or
    `functions` was refused as "(none)".
    """
    return current if current and current != "none" else found


def scan_tools_for_secrets(tools: list) -> dict:
    """
    Scan tool definitions for sensitive data.
    
    Agents can accidentally expose secrets in:
    - Tool descriptions (e.g., "Use this API key: sk-...")
    - Parameter examples in schemas
    - Default values
    
    Args:
        tools: What the request sends as `tools` or `functions`, whatever its shape

    Returns:
        dict with threat info
    """
    if not tools:
        return {"threat_detected": False, "threat_type": "none", "threat_count": 0, "details": []}

    threat_detected = False
    threat_types = []
    threat_count = 0

    # Everything in them: a provider receives a definition whole, its custom fields too.
    all_content = "\n".join(body_texts(tools))

    # Scan for each DLP pattern
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        try:
            matches = re.findall(pattern_regex, all_content, re.IGNORECASE)
            if matches:
                threat_detected = True
                threat_types.append(f"tool_{pattern_name}")
                threat_count += len(matches)
                log.warning(
                    "dlp_tool_definition_threat",
                    pattern=pattern_name,
                    match_count=len(matches)
                )
        except re.error as e:
            log.error("dlp_tool_regex_error", pattern=pattern_name, error=str(e)[:100])
    
    return {
        "threat_detected": threat_detected,
        "threat_type": threat_types[0] if threat_types else "none",
        "threat_count": threat_count,
        "details": threat_types
    }


def scan_tool_call_for_secrets(tool_call: dict) -> dict:
    """
    Scan a tool call (from LLM response) for sensitive data.
    
    LLMs can generate tool calls with secrets in arguments:
    - {"name": "execute_sql", "arguments": {"query": "SELECT * FROM users WHERE api_key = 'sk-...'"}}
    
    Args:
        tool_call: Tool call object from LLM response
        
    Returns:
        dict with threat info
    """
    if not tool_call:
        return {"threat_detected": False, "threat_type": "none", "threat_count": 0, "details": []}
    
    function = tool_call.get("function", {})
    # The name is the model's text too: searched here, before anything stands in for it.
    texts = [as_searched(function.get("arguments", "")), *name_forms(function.get("name"))]

    return scan_for_secrets([{"content": text} for text in texts])


def collect_tool_fragments(calls: dict, choice: str, delta: dict) -> None:
    """Add one delta's pieces of tool calls (the older function_call among them) to the
    calls being assembled: a stream sends a name and its arguments in fragments. A call
    is told apart by its index, as a client assembles it, and by its id where a server
    sends no index."""
    fragments = [(call.get("index"), call.get("id"), call.get("function"))
                 for call in delta.get("tool_calls") or [] if isinstance(call, dict)]
    fragments.append(("function_call", None, delta.get("function_call")))
    for index, call_id, part in fragments:
        if not isinstance(part, dict):
            continue
        same = calls.setdefault((choice, str(index)), [])
        if index is None and call_id:
            whole = next((call for call in same if call["id"] == call_id), None)
        else:
            whole = same[-1] if same else None
        if whole is None:
            whole = {"id": call_id, "name": "", "arguments": ""}
            same.append(whole)
        for key in ("name", "arguments"):
            piece = part.get(key)
            if piece:
                whole[key] += piece if isinstance(piece, str) else json.dumps(piece)


def scan_content_for_dlp_threats(content: str) -> dict:
    """
    Scan arbitrary content for sensitive data (used in streaming).
    
    Args:
        content: Text content to scan
        
    Returns:
        Dict with threat_detected, threat_type, threat_count, details
    """
    if not content:
        return {"threat_detected": False, "threat_type": "none", "threat_count": 0, "details": []}
    
    threat_detected = False
    threat_types = []
    threat_count = 0
    
    for pattern_name, pattern_regex in DLP_PATTERNS.items():
        try:
            matches = re.findall(pattern_regex, content, re.IGNORECASE)
            if matches:
                threat_detected = True
                threat_types.append(pattern_name)
                threat_count += len(matches)
        except re.error:
            pass
    
    return {
        "threat_detected": threat_detected,
        "threat_type": threat_types[0] if threat_types else "none",
        "threat_count": threat_count,
        "details": threat_types
    }


def scan_tool_result_for_secrets(tool_result: str) -> dict:
    """
    Scan tool execution result for sensitive data.
    
    CRITICAL: Tool outputs (e.g., file contents, DB query results) 
    often contain secrets that should NOT be sent back to LLMs.
    
    Examples:
    - File read: Contains .env with API keys
    - DB query: Returns user passwords
    - API call: Response includes tokens
    
    Args:
        tool_result: String content of tool execution result
        
    Returns:
        dict with threat info
    """
    if not tool_result:
        return {"threat_detected": False, "threat_type": "none", "threat_count": 0, "details": []}
    
    return scan_for_secrets([{"content": tool_result}])


def extract_tool_calls_from_response(response_data: dict) -> list:
    """
    Extract tool_calls from LLM response (OpenAI format), from every choice.

    Handles:
    - OpenAI: choices[].message.tool_calls
    - Anthropic (converted): choices[].message.tool_calls
    - Legacy function_call: choices[].message.function_call
    """
    tool_calls = []

    try:
        for choice in response_data.get("choices") or []:
            message = choice.get("message") or {}

            # Modern tool_calls format
            tool_calls.extend(message.get("tool_calls") or [])

            # Legacy function_call format (convert to tool_calls)
            if message.get("function_call"):
                tool_calls.append({
                    "id": f"call_{int(time.time())}",
                    "type": "function",
                    "function": message["function_call"]
                })

    except Exception as e:
        log.error("extract_tool_calls_failed", error=str(e)[:100])
    
    return tool_calls


# ============================================================================
# AGENT SESSION TRACKING
# ============================================================================
# Track agent "runs" for audit, debugging, and kill switch functionality.
# ============================================================================

# Agent and session ids arrive as request headers: claims, until checked against
# the API key's organization. Ownership is cached briefly in Redis; the kill state
# comes from the Redis kill flag (set at once by every kill path) and from the
# agent_sessions row, which is the authority.
SESSION_CONTEXT_TTL_SECONDS = 30
AGENT_OWNER_TTL_SECONDS = 300


# What the caller of a stopped session is told.
STOPPED_SESSION_HINT = ("This session was stopped. Do not retry, and do not open a new session: "
                        "contact your operator.")
FINISHED_SESSION_HINT = "A finished session takes no more requests. Start a new session for new work."


class AgentContextRefused(Exception):
    """A request whose agent or session headers the gateway will not serve."""

    def __init__(self, status_code: int, code: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.hint = hint


async def _session_row_from_db(session_id: str) -> Optional[dict]:
    """The agent_sessions row (owner, agent, kill state), or None. Raises ControlUnavailable."""
    try:
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/agent_sessions",
            params={
                "id": f"eq.{session_id}",
                "select": "organization_id,agent_id,status,kill_requested_at",
                "limit": "1",
            },
            headers=get_supabase_headers(),
            timeout=5.0,
        )
        res.raise_for_status()
        rows = res.json() or []
    except Exception as e:
        log_error_safe(log, "session_lookup_failed", e, session_id=session_id)
        raise ControlUnavailable("agent_sessions unreadable") from e
    if not rows:
        return None
    row = rows[0]
    terminated = row.get("status") == "killed" or bool(row.get("kill_requested_at"))
    return {
        "organization_id": str(row.get("organization_id")),
        "agent_id": str(row.get("agent_id")),
        "terminated": terminated,
        "finished": None if terminated or row.get("status") in LIVE_SESSION_STATUSES else row.get("status"),
    }


async def _session_context(session_id: str) -> tuple[Optional[dict], bool]:
    """(row, read_from_database_now). Redis copy first, the database on a miss or a Redis error."""
    cache_name = session_context_key(session_id)
    if resources.redis is not None:
        try:
            raw = await resources.redis.get(cache_name)
            if raw:
                return json.loads(raw), False
        except Exception as e:
            # Redis cannot answer: the database decides below. Never "assume alive".
            log_error_safe(log, "session_context_cache_failed", e, session_id=session_id)
    row = await _session_row_from_db(session_id)
    if row is not None and resources.redis is not None:
        try:
            await resources.redis.setex(cache_name, SESSION_CONTEXT_TTL_SECONDS, json.dumps(row))
        except Exception:
            pass
    return row, True


async def _agent_owner(agent_id: str) -> Optional[str]:
    """The organization that owns an agent, or None. Raises ControlUnavailable."""
    cache_name = f"oxy:agent:{agent_id}:org"
    if resources.redis is not None:
        try:
            cached = await resources.redis.get(cache_name)
            if cached:
                return cached
        except Exception as e:
            log_error_safe(log, "agent_owner_cache_failed", e, agent_id=agent_id)
    try:
        res = await resources.http_client.get(
            f"{SUPABASE_URL}/rest/v1/agents",
            params={"id": f"eq.{agent_id}", "select": "organization_id", "limit": "1"},
            headers=get_supabase_headers(),
            timeout=5.0,
        )
        res.raise_for_status()
        rows = res.json() or []
    except Exception as e:
        log_error_safe(log, "agent_lookup_failed", e, agent_id=agent_id)
        raise ControlUnavailable("agents unreadable") from e
    if not rows:
        return None
    owner = str(rows[0].get("organization_id"))
    if resources.redis is not None:
        try:
            await resources.redis.setex(cache_name, AGENT_OWNER_TTL_SECONDS, owner)
        except Exception:
            pass
    return owner


async def resolve_agent_context(request_headers: dict, organization_id: str) -> dict:
    """
    Agent and session of a request, checked against the API key's organization.

    Headers:
    - X-Oxy-Agent-Id: agent UUID (optional)
    - X-Oxy-Session-Id: agent session UUID (optional; the agent is then the session's)
    - X-Oxy-Agent-Name: human-readable agent name (for logging)

    An agent or session the key's organization does not own is refused with 403,
    the same answer as for an id that does not exist, so one tenant cannot probe
    another's ids or write them into its own request_logs rows. A killed session
    is refused with 410. If neither Redis nor the database can say whether the
    session was killed, ControlUnavailable is raised and the request is refused:
    the kill switch fails closed.

    Returns dict with agent_id, session_id, agent_name (all None for a plain request).
    """
    agent_id = request_headers.get("x-oxy-agent-id") or None
    session_id = request_headers.get("x-oxy-session-id") or None
    agent_name = request_headers.get("x-oxy-agent-name", "unknown")

    if not agent_id and not session_id:
        return {"agent_id": None, "session_id": None, "agent_name": None}

    # One spelling of each id from here on: cache entries, the kill flag and the database
    # must all mean the same session however the request writes it.
    ids = {}
    for header, value in (("X-Oxy-Agent-Id", agent_id), ("X-Oxy-Session-Id", session_id)):
        ids[header] = canonical_uuid(value) if value else None
        if value and ids[header] is None:
            raise AgentContextRefused(400, "invalid_agent_header", f"{header} must be a UUID.")
    agent_id, session_id = ids["X-Oxy-Agent-Id"], ids["X-Oxy-Session-Id"]

    if session_id:
        row, fresh = await _session_context(session_id)
        if row is None or row.get("organization_id") != str(organization_id):
            raise AgentContextRefused(
                403, "session_not_in_organization",
                "This session does not belong to the API key's organization.",
            )
        if agent_id and row.get("agent_id") != str(agent_id):
            raise AgentContextRefused(
                403, "session_not_of_agent",
                "This session belongs to a different agent.",
            )
        agent_id = row.get("agent_id")
        terminated = bool(row.get("terminated"))
        finished = row.get("finished")
        if not terminated and not finished:
            try:
                terminated = await is_session_terminated(session_id)
            except ControlUnavailable:
                if not fresh:
                    # The copy came from Redis, which has stopped answering: ask the database.
                    fresh_row = await _session_row_from_db(session_id)
                    terminated = fresh_row is None or bool(fresh_row.get("terminated"))
                    finished = fresh_row and fresh_row.get("finished")
                # A row read from the database just now already decides.
        if finished:
            log.warning("agent_session_finished", session_id=session_id, status=finished)
            raise AgentContextRefused(
                410, "session_finished",
                f"Agent session {session_id} has finished.",
                hint=FINISHED_SESSION_HINT,
            )
        if terminated:
            log.warning("agent_session_killed", session_id=session_id)
            raise AgentContextRefused(
                410, "session_terminated",
                f"Agent session {session_id} has been terminated.",
                hint=STOPPED_SESSION_HINT,
            )
    else:
        owner = await _agent_owner(agent_id)
        if owner != str(organization_id):
            raise AgentContextRefused(
                403, "agent_not_in_organization",
                "This agent does not belong to the API key's organization.",
            )

    return {"agent_id": agent_id, "session_id": session_id, "agent_name": agent_name}


async def log_tool_call(
    organization_id: str,
    session_id: str,
    tool_name: str,
    tool_id: str,
    input_parameters: dict,
    output_result: any,
    threat_detected: bool = False,
    threat_type: str = None,
    was_blocked: bool = False,
    was_redacted: bool = False,
    duration_ms: int = None,
    status: str = "success",
    error_message: str = None,
    privacy_mode: str = None
):
    """
    Log a tool call for audit trail.

    Stored in tool_call_logs table for:
    - Security auditing
    - Debugging
    - Compliance
    - Usage analytics

    The arguments and the result follow the privacy mode (core/tool_call_log).
    """
    name = tool_name_for_row(tool_name, redact_tool_name)  # the model wrote it
    try:
        await write_tool_call_log(
            privacy_mode=privacy_mode or await _load_org_privacy_mode(organization_id),
            parameters=input_parameters,
            result=output_result if not was_redacted else {"redacted": True},
            redact=redact_secrets,
            organization_id=organization_id,
            agent_session_id=session_id,
            tool_name=name,
            tool_id=tool_id,
            threat_detected=threat_detected,
            threat_type=threat_type,
            was_blocked=was_blocked,
            was_redacted=was_redacted,
            duration_ms=duration_ms,
            status=status,
            error_message=error_message,
        )
    except Exception as e:
        log_error_safe(log, "log_tool_call_failed", e, tool_name=name)


def _asks_long_cache(body) -> bool:
    """A prompt cache kept longer than the default 30 minutes, asked for the whole request or for a
    part of it. OpenAI bills writing one at 2.5 times the input price."""
    stack = [body]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in ("prompt_cache_options", "prompt_cache_breakpoint"):
                held = node.get(key)
                if isinstance(held, dict) and held.get("ttl") not in (None, "30m"):
                    return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def maybe_handle_gateway_healthcheck(model: str, messages: list[dict], provider_kwargs: dict):
    """
    Short-circuit healthcheck for the Oxy Gateway.
    Triggered only when:
      - model is gpt-4.1-mini
      - system message contains "healthcheck bot for the Oxy Gateway"
      - user message content is exactly "ping"
    Returns JSONResponse or None to continue normal flow.
    """
    try:
        if model != "gpt-4.1-mini":
            return None
        system_ok = any(
            m.get("role") == "system"
            and "healthcheck bot for the oxy gateway" in str(m.get("content", "")).lower()
            for m in messages
        )
        user_ok = any(m.get("role") == "user" and m.get("content") == "ping" for m in messages)
        if not (system_ok and user_ok):
            return None
        response = {
            "id": "chatcmpl-healthcheck",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "pong from Oxy Gateway"
                    },
                    "finish_reason": "stop"
                }
            ],
            "usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0
            }
        }
        return JSONResponse(response)
    except Exception:
        return None


_stream_settlements: set = set()  # held so that none is collected before it has run


class SettledStreamingResponse(StreamingResponse):
    """A stream whose row is written and reservation settled however it ends: read
    to the end, stopped, or left by the client before or after its first chunk."""

    def __init__(self, content, settle, **kwargs):
        super().__init__(content, **kwargs)
        self._settle = settle

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            task = asyncio.create_task(self._settle())
            _stream_settlements.add(task)
            task.add_done_callback(_stream_settlements.discard)
            await asyncio.shield(task)  # a cancelled request does not cancel its row


def audit_minute_limit(endpoint):
    """A request refused by the per-minute limit has its request_logs row too.

    The limiter refuses before the endpoint's body runs, so the body cannot
    write that row: this wraps the limiter, between the route and @limiter.limit.
    """
    @functools.wraps(endpoint)
    async def audited(*args, **kwargs):
        request_start_ms = time.monotonic()
        try:
            return await endpoint(*args, **kwargs)
        except RateLimitExceeded:
            key_data = kwargs["key_data"]
            note_key_use(key_data.get("key_id"))
            if key_data.get("privacy_mode") is None:
                key_data["privacy_mode"] = await _load_org_privacy_mode(key_data["organization_id"])
            await record_blocked_request(
                key_data=key_data, model=await _model_of(kwargs["request"]), messages=[],
                reason="rate_limited_per_minute", request_start_ms=request_start_ms,
            )
            raise

    return audited


# ============================================================================
# PROXY ENDPOINT
# ============================================================================

@router.post("/chat/completions")
@audit_minute_limit
@limiter.limit(f"{RATE_LIMIT_PER_MINUTE}/minute", key_func=get_rate_limit_key)
async def chat_completions_proxy(
    request: Request,
    bt: BackgroundTasks,
    key_data: CacheData = Depends(api_key_dependency),
    creds: HTTPAuthorizationCredentials = Depends(auth_scheme)
):
    """
    Universal AI Gateway Proxy - Routes to OpenAI/Anthropic/Google.
    
    This is the main request path. Handle with extreme care.
    
    Flow:
    1. Extract API key metadata (user_id, project_id, budget_limit)
    2. Burst rate limiting (10 req/sec)
    3. Organization suspension
    4. Agent and session checked against the key's organization; kill switch
    5. DLP, then budget reservation (atomic Redis Lua; refused when it cannot be checked)
    6. Parse request body
    7. Route to appropriate provider
    8. Stream/return response
    9. Log request + adjust budget
    """
    
    # Extract key metadata
    user_id = key_data['user_id']
    project_id = key_data['project_id']
    organization_id = key_data['organization_id']
    oxy_api_key = key_data['api_key']  # The Oxy API key used for auth
    budget_limit = key_data['budget_limit']
    api_key_used = creds.credentials
    # Start timer for latency_ms recording — read at each bt.add_task call site below.
    request_start_ms = time.monotonic()
    # The key was used, refused or not: the API Keys page shows when.
    note_key_use(key_data.get("key_id"))

    # Load org plan/flags if missing in cache
    if key_data.get("plan_tier") is None or key_data.get("org_paused") is None:
        if getattr(resources, "http_client", None) is None:
            key_data.setdefault("plan_tier", "free")
            key_data.setdefault("org_paused", False)
            key_data.setdefault("auto_suspend_on_cost_spikes", True)
        else:
            org_meta = await _load_org_plan_and_flags(organization_id)
            key_data["plan_tier"] = org_meta.get("plan_tier", "free")
            key_data["org_paused"] = org_meta.get("org_paused", False)
            key_data["auto_suspend_on_cost_spikes"] = org_meta.get("auto_suspend_on_cost_spikes", True)
    if key_data.get("privacy_mode") is None:
        key_data["privacy_mode"] = await _load_org_privacy_mode(organization_id, unknown=None)

    org_status_payload = await get_org_status(organization_id)
    if org_status_payload.get("status") == "suspended":
        await record_blocked_request(
            key_data=key_data, model=await _model_of(request), messages=[], reason="org_suspended",
            request_start_ms=request_start_ms,
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": {
                    "code": "org_suspended",
                    "message": "This organization is suspended and cannot accept new requests.",
                    "reason": org_status_payload.get("reason"),
                }
            },
        )
    org_paused = bool(key_data.get("org_paused", False) or org_status_payload.get("status") == "suspended")

    # No plan request quota on the request path: a self-hosted gateway does not cap
    # an organization's requests by a plan tier. Budgets (below) are the spend
    # control; monthly usage is still counted for the dashboard.

    # Burst rate limiting. A refused request still gets its audit row: the
    # prompt is not stored (it was never read), the model is when the body has one.
    try:
        await check_burst_rate_limit(request, user_id)
    except HTTPException as exc:
        if exc.status_code == 429:
            await record_blocked_request(
                key_data=key_data, model=await _model_of(request), messages=[], reason="rate_limited",
                request_start_ms=request_start_ms,
            )
        raise
    
    # No subscription lookup on the request path; request logs carry no subscription.
    subscription_id = None

    # Parse request body
    try:
        body_bytes = await request.body()
        body_dict = json.loads(body_bytes)
        model = body_dict.get("model", "gpt-4")
        messages = body_dict.get("messages", [])
        provider_kwargs = {k: v for k, v in body_dict.items() if k not in ("model", "messages")}
        prompt_snapshot = json.dumps(messages)
        
        # 🆕 AGENT SUPPORT: Extract tool/function definitions
        tools = body_dict.get("tools", [])
        tool_choice = body_dict.get("tool_choice")
        functions = body_dict.get("functions", [])  # Legacy format
        function_call = body_dict.get("function_call")  # Legacy format
        
    except Exception as e:
        await record_blocked_request(
            key_data=key_data, model="unknown", messages=[], reason="invalid_request",
            request_start_ms=request_start_ms,
        )
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    # Everything below reads messages and tools as lists of objects.
    misshapen = _misshapen(body_dict)
    if misshapen:
        await record_blocked_request(
            key_data=key_data, model=model_for_row(model), messages=[], reason="invalid_request",
            request_start_ms=request_start_ms,
        )
        raise HTTPException(status_code=400, detail={"error": {
            "code": "INVALID_REQUEST_SHAPE", "message": f"'{misshapen}' must be a list of objects."}})

    # The name is checked before anything uses it (core/recorded_text). Only the cleaned
    # one is used from here on; the refusal comes after the DLP scan, which sees the
    # request first.
    cleaned = clean_name(model)
    model_refused = not cleaned or cleaned != model
    # A name that holds a secret is refused by the scan below, and no row keeps it (core/costs).
    model = cleaned or "unknown"
    # What a provider would bill above what is counted here is not passed to it: (message, hint).
    unbilled = None
    if provider_kwargs.get("service_tier") not in (None, "auto", "default", "flex"):
        unbilled = ("service_tier must be 'auto', 'default' or 'flex'.",
                    "Leave service_tier out, or send 'default' or 'flex'. Do not retry with this value.")
    elif _asks_long_cache(body_dict):
        unbilled = ("A prompt cache ttl must be '30m'.",
                    "Leave ttl out, or send '30m'. Do not retry with this value.")
    
    # Short-circuit healthcheck (no provider call). Answered by the gateway itself,
    # and audited like any other request.
    healthcheck_response = maybe_handle_gateway_healthcheck(model, messages, provider_kwargs)
    if healthcheck_response:
        await record_request(
            user_id=user_id, project_id=project_id, organization_id=organization_id,
            api_key_id=key_data.get("key_id"), model=model, provider="oxy-healthcheck",
            status="success", threat="none", threat_type="none", prompt_tokens=0,
            completion_tokens=0, cost=Decimal("0"), subscription_id=None,
            reserved_amount=Decimal("0"), cache_hit=False,
            privacy_mode=key_data.get("privacy_mode") or DEFAULT_MODE,
            prompt_text=json.dumps(messages), response_text=None,
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
        )
        return healthcheck_response
    
    provider_name = provider_registry.get_provider_name_for_model(model)
    
    # =========================================================================
    # 🆕 AGENT SESSION TRACKING
    # =========================================================================
    # Check for agent headers and validate session
    # =========================================================================
    try:
        agent_context = await resolve_agent_context(dict(request.headers), organization_id)
    except (AgentContextRefused, ControlUnavailable) as e:
        hint = None
        if isinstance(e, AgentContextRefused):
            status, code, message, hint = e.status_code, e.code, e.message, e.hint
        else:
            status, code = 503, "kill_switch_unavailable"
            message = "The kill switch cannot be checked right now; the request is refused."
        await record_blocked_request(
            key_data=key_data, model=model, messages=messages, reason=code,
            request_start_ms=request_start_ms,
            agent_id=request.headers.get("x-oxy-agent-id"), session_id=request.headers.get("x-oxy-session-id"),
        )
        error = {"code": code, "message": message}
        if hint:
            error["hint"] = hint
        return JSONResponse(status_code=status, content={"error": error})
    agent_id = agent_context.get("agent_id")
    session_id = agent_context.get("session_id")
    agent_name = agent_context.get("agent_name")
    privacy_mode = key_data.get("privacy_mode") or DEFAULT_MODE
    
    if agent_id:
        log.info("agent_request", 
                agent_id=agent_id, 
                session_id=session_id, 
                agent_name=agent_name,
                has_tools=len(tools) > 0)

    # =========================================================================
    # CENTRAL CONTROL HOOK (org/agent/session status)
    # =========================================================================
    control_result = await check_execution_allowed(
        org_id=organization_id,
        agent_id=agent_id,
        session_id=None,  # checked above by resolve_agent_context, with the database as authority
    )
    if not control_result.get("allowed", False):
        await record_blocked_request(
            key_data=key_data, model=model, messages=messages,
            reason=control_result.get("code", "blocked"), request_start_ms=request_start_ms,
            agent_id=agent_id, session_id=session_id,
        )
        error_payload = {
            "error": {
                "code": control_result.get("code", "blocked"),
                "message": control_result.get("message", "Request blocked by control policy."),
            }
        }
        if control_result.get("reason"):
            error_payload["error"]["reason"] = control_result.get("reason")
        if control_result.get("suspended_until"):
            error_payload["error"]["suspended_until"] = control_result.get("suspended_until")
        return JSONResponse(
            status_code=control_result.get("status_code", 403),
            content=error_payload,
        )
    # Sync org_paused flag from control (if present)
    org_paused = org_paused or control_result.get("org_status") in ("suspended", "disabled", "paused")
    
    # =========================================================================
    # DLP SCANNING (ALWAYS ENABLED - NO DEV MODE BYPASS)
    # =========================================================================
    # CRITICAL: Scan for secrets BEFORE any processing.
    # This runs in ALL environments: localhost, staging, production.
    # v0.1 scope: secrets/keys/PCI only (no broad PII). Messages/tools are
    # hard-blocked here; tool call arguments are handled later via log+redact.
    # =========================================================================

    # 1. Everything the provider would receive, not the messages alone. The tools are read
    #    below, so that a finding there is named as theirs.
    dlp_mode = key_data.get("dlp_mode", "block")
    dlp_result = scan_request_for_secrets(messages, body_dict)
    threat_detected = dlp_result["threat_detected"]
    threat_type = dlp_result["threat_type"]
    threat_count = dlp_result["threat_count"]
    all_threats = dlp_result["details"].copy()
    
    # 2. 🆕 Scan tool definitions (hard block if secrets/keys/PCI found)
    if tools:
        tool_dlp_result = scan_tools_for_secrets(tools)
        if tool_dlp_result["threat_detected"]:
            threat_detected = True
            threat_type = _first_threat_type(threat_type, tool_dlp_result["threat_type"])
            threat_count += tool_dlp_result["threat_count"]
            all_threats.extend(tool_dlp_result["details"])
            log.warning("dlp_tool_definition_blocked",
                       user_id=user_id,
                       threats=tool_dlp_result["details"])
    
    # 3. The legacy `functions`
    if functions:
        func_dlp_result = scan_tools_for_secrets(functions)
        if func_dlp_result["threat_detected"]:
            threat_detected = True
            threat_type = _first_threat_type(threat_type, func_dlp_result["threat_type"])
            threat_count += func_dlp_result["threat_count"]
            all_threats.extend(func_dlp_result["details"])
    
    if threat_detected:
        log.warning(
            "dlp_threat_detected",
            user_id=user_id,
            project_id=project_id,
            organization_id=organization_id,
            threat_type=threat_type,
            threat_count=threat_count,
            patterns_detected=all_threats,
            mode=dlp_mode,
        )
        # Log the event for audit trail (even in log-only mode)
        bt.add_task(
            record_request,
            user_id=user_id,
            project_id=project_id,
            organization_id=organization_id,
            api_key_id=key_data.get("key_id"),
            agent_id=agent_id,
            session_id=session_id,
            model=model,
            provider="blocked" if dlp_mode == "block" or model_refused or unbilled else provider_name,
            status="blocked" if dlp_mode == "block" or model_refused or unbilled else "success",
            threat="blocked" if dlp_mode == "block" else "detected",
            threat_type=threat_type,
            prompt_tokens=0,
            completion_tokens=0,
            cost=Decimal("0"),
            subscription_id=subscription_id,
            reserved_amount=Decimal("0"),
            cache_hit=False,
            cost_tags={"agent_id": agent_id, "project_id": project_id} if agent_id else {"project_id": project_id},
            privacy_mode=privacy_mode,
            prompt_text=json.dumps(messages),
            response_text=None,
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
        )

        if dlp_mode == "block":
            return JSONResponse(
                status_code=451,
                content={
                    "error": {
                        "code": "DLP_BLOCKED",
                        "message": f"Request blocked: Sensitive data detected ({threat_type}).",
                        "hint": f"Remove the {threat_type} from your message. The gateway checks for API keys, tokens, private keys and card numbers.",
                    }
                },
            )
    
    if model_refused:
        if not threat_detected:  # a finding has its row already
            await record_blocked_request(
                key_data=key_data, model=model, messages=messages, reason="invalid_request",
                request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id,
            )
        return JSONResponse(status_code=400, content={"error": {
            "code": "invalid_request",
            "message": f"model must be a string of 1 to {MODEL_NAME_LIMIT} characters, none of them a control character.",
        }})

    if unbilled:
        if not threat_detected:  # a finding has its row already
            await record_blocked_request(
                key_data=key_data, model=model, messages=messages, reason="invalid_request",
                request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id,
            )
        return JSONResponse(status_code=400, content={"error": {
            "code": "invalid_request",
            "message": unbilled[0],
            "hint": unbilled[1],
        }})

    # Budget reservation. Fails closed: a budget that cannot be checked is not
    # spent, the request is refused with 503 and recorded.
    reservation_amount = Decimal("0")
    if budget_limit > 0:
        if getattr(resources, "budget_manager", None) is None:
            # Only in offline tests: the engine does not start without Redis.
            log.debug("budget_manager_unavailable_skip_reservation", project_id=project_id)
        else:
            try:
                reservation_amount = estimate_max_cost_for_model(model, body_dict)
                
                result = await resources.budget_manager.reserve_budget(
                    project_id=project_id,
                    organization_id=organization_id,
                    amount=reservation_amount,
                    budget_limit=Decimal(str(budget_limit))
                )
                status = str(result.get("status", ""))
                
                if status == "BUDGET_EXCEEDED":
                    await record_blocked_request(
                        key_data=key_data, model=model, messages=messages, reason="budget_exceeded",
                        request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id,
                    )
                    raise ai_error(
                        status_code=402,  # Payment Required
                        code="BUDGET_EXCEEDED",
                        message=f"Budget limit of ${budget_limit} exceeded.",
                        hint="Ask an operator to raise the project's budget_limit. Do not retry until it changes.",
                        context={"budget_limit": float(budget_limit), "current_spend": float(result.get("current_spend", 0))}
                    )
                if not status.startswith("OK"):
                    raise RuntimeError(f"budget reservation returned {status or 'nothing'}")
                if status in ("OK", "OK_UNLIMITED"):
                    from workers.budget_alerts import check_budget_and_alert
                    bt.add_task(
                        check_budget_and_alert,
                        project_id,
                        result.get("current_spend", Decimal("0")),
                        Decimal(str(budget_limit)),
                        user_id,
                        organization_id,
                    )
            except HTTPException:
                raise
            except Exception as e:
                log.error(
                    "budget_check_failed",
                    user_id=user_id,
                    project_id=project_id,
                    organization_id=organization_id,
                    budget_limit=str(budget_limit),
                    reservation_amount=str(reservation_amount),
                    error_type=type(e).__name__,
                    error_message=str(e)[:200],
                )
                await record_blocked_request(
                    key_data=key_data, model=model, messages=messages, reason="budget_unavailable",
                    request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id,
                )
                return JSONResponse(
                    status_code=503,
                    content={"error": {
                        "code": "budget_unavailable",
                        "message": "The budget cannot be checked right now; the request is refused.",
                    }},
                    headers={"Retry-After": "5"},
                )
    
    # --- OXY MOCK INTERCEPTOR (E2E Testing) ---
    # Allows testing Budget & DLP without external API calls.
    # Triggered ONLY if model is 'oxy-mock'.
    # ORDER: DLP → Budget → THIS → Provider (never reaches provider)
    if model == "oxy-mock":
        # Simulate network latency to allow race conditions to manifest
        # This gives concurrent requests time to overlap in the budget check window
        await asyncio.sleep(0.05)
        
        log.info("oxy_mock_hit", project_id=project_id, user_id=user_id, cost="reserved")
        return JSONResponse({
            "id": f"mock-{int(time.time())}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "oxy-mock",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "🟢 SYSTEM OPERATIONAL."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
        })
    # ------------------------------------------
    
    # Route to provider
    # Step 1: Determine which provider handles this model (without instantiating)
    provider_name = provider_registry.get_provider_name_for_model(model)
    
    # =========================================================================
    # DEV MODE BYPASS REMOVED (2025-11-27)
    # =========================================================================
    # SECURITY FIX: The old "dev_mode_nuclear_bypass" skipped DLP scanning.
    # This was a security vulnerability - secrets could be leaked in dev mode.
    # 
    # Now ALL requests go through full security pipeline:
    # 1. DLP scanning (above) - ALWAYS
    # 2. Budget checks - ALWAYS
    # 3. Provider routing - ALWAYS
    #
    # For development without external API calls, use:
    # - Mock providers in provider_registry
    # - Integration tests with mocked responses
    # =========================================================================
    
    # Step 2: Fetch the provider's API key from DB/Vault
    try:
        provider_api_key = await get_provider_api_key(organization_id, provider_name)
    except Exception:
        # The budget is reserved by now: a request with no key to send is a failed request.
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id,
        )
        raise
    
    # =========================================================================
    # UNIVERSAL MOCK MODE (All Providers)
    # =========================================================================
    # Supports test keys for ALL providers:
    #   - "sk-test-*"      → OpenAI test keys
    #   - "sk-ant-test-*"  → Anthropic test keys  
    #   - "AIza-test-*"    → Google Gemini test keys
    #   - "mock-*"         → Generic mock (any provider)
    #
    # SECURITY: DLP scanning already ran above - this is SAFE.
    # USAGE: Store any test key in Settings to enable mock responses.
    # =========================================================================
    MOCK_KEY_PREFIXES = [
        "sk-test",       # OpenAI
        "sk-ant-test",   # Anthropic
        "AIza-test",     # Google Gemini
        "mock-",         # Generic (works for any provider)
    ]
    
    # Check if provider key matches any mock prefix
    matched_prefix = None
    if provider_api_key:
        for prefix in MOCK_KEY_PREFIXES:
            if provider_api_key.startswith(prefix):
                matched_prefix = prefix
                break
    
    if matched_prefix:
        log.info(
            "universal_mock_hit",
            user_id=user_id,
            project_id=project_id,
            provider=provider_name,
            model=model,
            key_prefix=matched_prefix
        )
        
        # Calculate mock cost for budget tracking
        mock_prompt_tokens = 10
        mock_completion_tokens = 5
        mock_cost = PricingEngine.calculate_cost(model, mock_prompt_tokens, mock_completion_tokens)
        
        # Log the mock request for audit trail
        bt.add_task(
            log_request,
            user_id, project_id, organization_id, model, provider_name,
            "mock", "safe", "none",
            mock_prompt_tokens, mock_completion_tokens, mock_cost,
            subscription_id, reservation_amount,
            api_key_id=key_data.get("key_id"), agent_id=agent_id, session_id=session_id,
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
        )
        
        # Return OpenAI-compatible response (universal format for all providers)
        return JSONResponse({
            "id": f"chatcmpl-mock-{provider_name}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,  # Returns requested model (e.g., "claude-3-opus", "gemini-1.5-pro")
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": (
                        f"🧪 Universal Mock Response\n\n"
                        f"Provider: {provider_name}\n"
                        f"Model: {model}\n"
                        f"Key Prefix: {matched_prefix}\n\n"
                        f"This is a test response. No external API was called."
                    )
                },
                "finish_reason": "stop"
            }],
            "usage": {
                "prompt_tokens": mock_prompt_tokens,
                "completion_tokens": mock_completion_tokens,
                "total_tokens": mock_prompt_tokens + mock_completion_tokens
            }
        })
    # =========================================================================
    
    stream = body_dict.get("stream", False)
    # The cache keeps whole answers: not for zero_prompt_logging, and not when the mode could not be read.
    keeps_answers = key_data.get("privacy_mode") in ("metadata_only", "debug_full")
    response_cache = resources.response_cache if keeps_answers else None
    cached_response_data = None
    
    if not stream and response_cache:
        try:
            cached_response_data = await response_cache.get_cached_response(
                provider=provider_name,
                model=model,
                messages=messages,
                params=body_dict,
                scope=organization_id,
            )
        except Exception as cache_error:
            log.warning(
                "response_cache_get_failed",
                provider=provider_name,
                model=model,
                project_id=project_id,
                error=str(cache_error)[:200]
            )
    
    if cached_response_data:
        usage = cached_response_data.get("usage", {}) or {}
        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)
        cost = calculate_cost(model, prompt_tokens, completion_tokens, usage=usage,
                              service_tier=cached_response_data.get("service_tier"))
        
        bt.add_task(
            record_request,
            user_id=user_id,
            project_id=project_id,
            organization_id=organization_id,
            api_key_id=key_data.get("key_id"),
            agent_id=agent_id,
            session_id=session_id,
            model=model,
            provider=provider_name,
            status="cache_hit",
            threat="safe",
            threat_type="none",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
            subscription_id=subscription_id,
            reserved_amount=reservation_amount,
            cache_hit=True,
            cost_tags={"agent_id": agent_id, "project_id": project_id} if agent_id else {"project_id": project_id},
            privacy_mode=privacy_mode,
            prompt_text=json.dumps(messages),
            response_text=json.dumps(cached_response_data),
            latency_ms=int((time.monotonic() - request_start_ms) * 1000),
        )
        bt.add_task(check_and_celebrate_first_request, user_id, cost, model)
        
        log.info(
            "response_cache_hit",
            provider=provider_name,
            model=model,
            project_id=project_id
        )
        
        return Response(
            content=json.dumps(cached_response_data),
            media_type="application/json",
            headers={"X-Oxy-Cache": "hit"}
        )
    
    # Make provider request
    try:
        # Step 3: Get provider instance with the correct API key and http_client. Inside the
        # try: a key the adapter refuses (a ValueError) answers 400 and is recorded like the rest.
        provider_instance = provider_registry.get_provider_for_model(
            model=model,
            api_key=provider_api_key,
            http_client=resources.http_client,
            privacy_mode=privacy_mode
        )
        if stream:
            # =================================================================
            # STREAMING IMPLEMENTATION
            # =================================================================
            # Provider.stream() returns AsyncGenerator[str, None] of SSE events
            # We wrap it with DLP scanning, usage tracking, and proper cleanup
            # =================================================================
            
            # What the stream has shown so far. settle() reads it after the last byte,
            # or after the client is gone.
            seen = {"text": {}, "calls": {}, "prompt_tokens": 0, "completion_tokens": 0,
                    "started": False, "output": False, "usage": False, "end": None,
                    "reported": None, "tier": None, "error": None}
            # The gateway asks OpenAI for a stream's usage itself (providers/openai_provider.py).
            options = body_dict.get("stream_options")
            keep_usage = provider_name == "openai" and not (isinstance(options, dict) and options.get("include_usage") is True)

            async def stream_with_tracking():
                """
                Streaming response with:
                1. Real-time token accumulation
                2. Cooperative cancellation by the kill switch
                3. What settle() needs, kept in `seen`
                """
                seen["started"] = True
                try:
                    # Stream from provider
                    stream = provider_instance.stream(
                        model=model,
                        messages=messages,
                        **provider_kwargs
                    )
                    async for chunk in stream:
                        seen["output"] = True
                        usage_only = False
                        # Parse chunk for token tracking (best effort)
                        if chunk.startswith("data: ") and chunk != "data: [DONE]\n\n":
                            try:
                                chunk_json = json.loads(chunk[6:].strip())
                                for choice in chunk_json.get("choices") or []:
                                    number = str(choice.get("index", 0))
                                    delta = choice.get("delta") or {}
                                    if delta.get("content"):
                                        seen["text"][number] = seen["text"].get(number, "") + delta["content"]
                                    collect_tool_fragments(seen["calls"], number, delta)
                                seen["tier"] = chunk_json.get("service_tier") or seen["tier"]
                                # Check for usage in final chunk
                                usage = chunk_json.get("usage", {})
                                if usage:
                                    seen["usage"] = True
                                    seen["reported"] = usage
                                    seen["prompt_tokens"] = usage.get("prompt_tokens", seen["prompt_tokens"])
                                    seen["completion_tokens"] = usage.get("completion_tokens", seen["completion_tokens"])
                                    usage_only = chunk_json.get("choices") == []
                            except json.JSONDecodeError:
                                pass  # Skip malformed chunks

                        if chunk.strip() == "data: [DONE]":
                            seen["end"] = "complete"  # a client may close as soon as it has this

                        # Yield SSE chunk directly
                        if not (usage_only and keep_usage):
                            yield chunk

                        if seen["end"]:
                            await stream.aclose()
                            break  # nothing is forwarded after [DONE]

                        # Cooperative cancellation (kill switch). A flag that cannot
                        # be read stops the stream too: the kill switch fails closed.
                        if session_id:
                            try:
                                stopped = "session_killed" if await is_session_terminated(session_id) else None
                            except ControlUnavailable:
                                stopped = "kill_switch_unavailable"
                            if stopped:
                                log.info("stream_terminated_by_flag", session_id=session_id)
                                seen["end"] = stopped
                                yield "data: [DONE]\n\n"
                                return

                    seen["end"] = "complete"
                except Exception as stream_error:
                    log.error("stream_failed",
                             model=model,
                             error=str(stream_error)[:200])
                    if seen["end"]:
                        return  # the client already has [DONE]
                    seen["end"] = "failed"
                    seen["error"] = stream_error
                    # Yield error as SSE event
                    error_event = {
                        "error": {
                            "message": "Stream interrupted",
                            "type": "stream_error",
                            "code": "stream_interrupted"
                        }
                    }
                    yield f"data: {json.dumps(error_event)}\n\n"
                    yield "data: [DONE]\n\n"

            async def settle():
                """The request's row and its reservation, however the stream ended."""
                end = seen["end"] or "client_disconnected"
                row = dict(
                    user_id=user_id, project_id=project_id, organization_id=organization_id,
                    api_key_id=key_data.get("key_id"), agent_id=agent_id, session_id=session_id,
                    model=model, provider=provider_name, subscription_id=subscription_id,
                    reserved_amount=reservation_amount, cache_hit=False,
                    cost_tags={"agent_id": agent_id, "project_id": project_id} if agent_id else {"project_id": project_id},
                    privacy_mode=privacy_mode, prompt_text=json.dumps(messages),
                    latency_ms=int((time.monotonic() - request_start_ms) * 1000),
                )
                if end == "failed" and not seen["output"] and not may_have_been_charged(seen["error"]):
                    # Never sent, or the provider answered with an error and produced nothing.
                    await record_request(
                        **row, status="error", threat="safe", threat_type="none",
                        prompt_tokens=0, completion_tokens=0, cost=Decimal("0"), response_text=None,
                    )
                    return

                content = "\n".join(seen["text"][number] for number in sorted(seen["text"]))
                prompt_tokens, completion_tokens = seen["prompt_tokens"], seen["completion_tokens"]
                # Estimate tokens if not provided. A stream that never started asked the
                # provider for nothing and costs nothing.
                if completion_tokens == 0 and content:
                    completion_tokens = max(1, len(content) // 4)
                if prompt_tokens == 0 and seen["started"]:
                    total_input = sum(len(str(m.get("content", ""))) for m in messages)
                    prompt_tokens = max(1, total_input // 4)
                if provider_name == "openai" and end == "complete" and seen["started"] and not seen["usage"]:
                    log.warning("stream_usage_missing", model=model, project_id=project_id)  # costed by estimate
                cost = calculate_cost(model, prompt_tokens, completion_tokens,
                                      usage=seen["reported"], service_tier=seen["tier"])
                # A stream cut before the provider said what it used may have generated more
                # than arrived here: it is not charged less than what was reserved for it.
                if end != "complete" and seen["started"] and not seen["usage"]:
                    cost = max(cost, reservation_amount or Decimal("0"))

                # DLP scan of what was streamed
                content_scan = scan_content_for_dlp_threats(content)
                threat_type = "none"
                if content_scan["threat_detected"]:
                    threat_type = content_scan["threat_type"]
                    log.warning("dlp_stream_threat_detected",
                               model=model,
                               threats=content_scan["details"],
                               session_id=session_id)
                # and of the arguments of its tool calls
                flagged = []
                for call in [c for same in seen["calls"].values() for c in same]:
                    found = scan_tool_call_for_secrets({"function": call})
                    if found["threat_detected"]:
                        name = tool_name_for_row(call["name"], redact_tool_name)  # the model wrote it
                        flagged.append((name, found["threat_type"]))
                        if threat_type == "none":
                            threat_type = found["threat_type"]
                        log.warning("dlp_tool_call_threat",
                                   tool_name=name,
                                   threats=found["details"],
                                   session_id=session_id)
                threat = "safe" if threat_type == "none" else "stream_threat"
                status = {"complete": "success", "failed": "error"}.get(end, "interrupted")
                if status == "interrupted" and threat_type == "none":
                    threat_type = end
                if status == "error" and not seen["output"] and threat_type == "none":
                    threat_type = "no_answer"  # the cost is what was reserved: an estimate

                await record_request(
                    **row, status=status,
                    threat=threat, threat_type=threat_type, prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens, cost=cost, response_text=content,
                )
                if session_id:
                    # The session's record of a flagged call, without its arguments
                    for name, found_type in flagged:
                        await log_tool_call(
                            organization_id=organization_id, session_id=session_id,
                            tool_name=name or "unknown", tool_id=None, input_parameters={},
                            output_result=None, threat_detected=True, threat_type=found_type,
                            was_blocked=False, status="threat_detected", privacy_mode=privacy_mode,
                        )
                if end == "complete":
                    # First request ceremony
                    await check_and_celebrate_first_request(user_id, cost, model)
                log.info("stream_complete",
                        model=model,
                        end=end,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cost=float(cost))

            # Return streaming response
            try:
                await increment_org_monthly_usage(organization_id)
            except Exception:
                log.warn("usage_increment_failed_soft", organization_id=organization_id)
            return SettledStreamingResponse(
                stream_with_tracking(),
                settle=settle,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Oxy-Stream": "true",
                    "X-Oxy-Model": model,
                    "X-Oxy-Session-Id": session_id or "",
                }
            )
        else:
            response_data = await provider_instance.complete(model=model, messages=messages, **provider_kwargs)
            try:
                await increment_org_monthly_usage(organization_id)
            except Exception:
                log.warn("usage_increment_failed_soft", organization_id=organization_id)
            
            # Extract usage
            usage = response_data.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            cost = calculate_cost(model, prompt_tokens, completion_tokens, usage=usage,
                                  service_tier=response_data.get("service_tier"))
            
            # =================================================================
            # 🆕 TOOL CALL DLP SCANNING (AGENT SECURITY)
            # =================================================================
            # Scan tool calls in LLM response for secrets.
            # LLMs can generate malicious tool calls with exposed secrets.
            # =================================================================
            tool_calls = extract_tool_calls_from_response(response_data)
            tool_call_threats = []
            
            if tool_calls:
                for tc in tool_calls:
                    tc_dlp = scan_tool_call_for_secrets(tc)
                    if tc_dlp["threat_detected"]:
                        tool_call_threats.extend(tc_dlp["details"])
                        log.warning("dlp_tool_call_threat",
                                   tool_name=tool_name_for_row(tc.get("function", {}).get("name"), redact_tool_name),
                                   threats=tc_dlp["details"],
                                   session_id=session_id)
                        
                        # Log the tool call for audit
                        if session_id:
                            bt.add_task(
                                log_tool_call,
                                organization_id=organization_id,
                                session_id=session_id,
                                tool_name=tc.get("function", {}).get("name", "unknown"),
                                tool_id=None,
                                input_parameters=redact_arguments(tc.get("function", {}).get("arguments", {})),
                                output_result=None,
                                threat_detected=True,
                                threat_type=tc_dlp["threat_type"],
                                was_blocked=False,  # We don't block, just log
                                status="threat_detected",
                                privacy_mode=privacy_mode
                            )
                
                # Optionally redact secrets from tool call arguments
                if tool_call_threats:
                    # Redact secrets in the response before returning
                    redact_call_arguments(response_data)
            
            response_text = json.dumps(response_data)

            if response_cache:
                try:
                    await response_cache.set_cached_response(
                        provider=provider_name,
                        model=model,
                        messages=messages,
                        params=body_dict,
                        response=response_data,
                        estimated_cost=float(cost),
                        scope=organization_id,
                    )
                except Exception as cache_error:
                    log.warning(
                        "response_cache_set_failed",
                        provider=provider_name,
                        model=model,
                        project_id=project_id,
                        error=str(cache_error)[:200]
                    )
            
            # Log request (include tool info)
            log_status = "success"
            log_threat = "safe" if not tool_call_threats else "tool_threat"
            log_threat_type = "none" if not tool_call_threats else ",".join(tool_call_threats[:3])
            
            bt.add_task(
                log_request,
                user_id, project_id, organization_id, model, provider_name,
                log_status, log_threat, log_threat_type, 
                prompt_tokens, completion_tokens, cost, subscription_id, reservation_amount,
                api_key_id=key_data.get("key_id"), agent_id=agent_id, session_id=session_id,
                privacy_mode=privacy_mode,
                prompt_text=prompt_snapshot,
                response_text=response_text,
                latency_ms=int((time.monotonic() - request_start_ms) * 1000),
            )
            
            # ====================================================================
            # FIRST REQUEST ACHIEVEMENT
            # ====================================================================
            # Check if this is user's first request (0 previous request_logs)
            # If so: Set X-Oxy-First-Request header + create achievement record
            # Frontend detects header → triggers confetti celebration modal
            # ====================================================================
            bt.add_task(check_and_celebrate_first_request, user_id, cost, model)
            
            # Add tool call metadata to response headers
            headers = {}
            if tool_calls:
                headers["X-Oxy-Tool-Calls"] = str(len(tool_calls))
            if session_id:
                headers["X-Oxy-Session-Id"] = session_id
            if tool_call_threats:
                headers["X-Oxy-Tool-Threats"] = ",".join(tool_call_threats[:5])
            
            return Response(
                content=response_text, 
                media_type="application/json",
                headers=headers if headers else None
            )
    
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        # The provider answered and the answer cannot be read. Before ValueError, which they are.
        log.error("provider_answer_unreadable", user_id=user_id, provider=provider_name, error_type=type(e).__name__)
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        raise HTTPException(
            status_code=502,
            detail={
                "error": {
                    "code": "PROVIDER_UNREADABLE_ANSWER",
                    "message": f"{provider_name} answered with something that is not JSON.",
                    "provider": provider_name
                }
            }
        )
    except ValueError as e:
        log.error("provider_request_config_error", user_id=user_id, error=str(e))
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        raise HTTPException(
            status_code=400,
            detail={
                "error": {
                    "code": "PROVIDER_CONFIG_MISSING",
                    "message": str(e),
                    "hint": "Set OPENAI_API_KEY or configure a provider key for this organization."
                }
            }
        )
    except ProviderHTTPError as e:
        status_code = e.status_code or 502
        # The status and the adapter's short message; the body only in privacy mode debug_full.
        log.error(
            "provider_http_error_structured",
            user_id=user_id,
            provider=e.provider,
            status_code=status_code,
            error_message=e.message,
            **provider_error_log_fields(e.safe_body or "", privacy_mode=privacy_mode, api_key=provider_api_key)
        )
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        raise HTTPException(
            status_code=status_code,
            detail={
                "error": {
                    "code": "PROVIDER_HTTP_ERROR",
                    "message": e.message,
                    "provider": e.provider
                }
            }
        )
    except httpx.HTTPStatusError as e:
        status_code = e.response.status_code if e.response else 502
        # The status and a redacted message; the body only in privacy mode debug_full.
        log_error_safe(
            log, "provider_http_error", e,
            user_id=user_id,
            status_code=status_code,
            provider=provider_name,
            **provider_error_log_fields(
                (lambda: e.response.text) if e.response else "no_response_body",
                privacy_mode=privacy_mode, api_key=provider_api_key
            )
        )
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        raise HTTPException(
            status_code=status_code,
            detail={
                "error": {
                    "code": "PROVIDER_HTTP_ERROR",
                    "message": f"{provider_name} returned HTTP {status_code}",
                    "provider": provider_name
                }
            }
        )
    except httpx.RequestError as e:
        log.error(
            "provider_unreachable",
            user_id=user_id,
            provider=provider_name,
            error=str(e)
        )
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        hint = "Check OPENAI_API_KEY/OPENAI_API_BASE and network connectivity."
        if may_have_been_charged(e):
            hint = ("The provider had the request and did not answer, so the amount reserved for it counts "
                    "as spent. PROVIDER_TIMEOUT_SECONDS sets how long the gateway waits.")
        raise HTTPException(
            status_code=502,
            detail={
                "error": {
                    "code": "PROVIDER_UNREACHABLE",
                    "message": f"Failed to reach {provider_name} endpoint.",
                    "provider": provider_name,
                    "hint": hint
                }
            }
        )
    except Exception as e:
        log.error("provider_request_failed", user_id=user_id, error=str(e), exc_info=True)
        # Log error
        await record_failed_request(
            key_data=key_data, model=model, provider=provider_name, subscription_id=subscription_id,
            reserved_amount=reservation_amount, privacy_mode=privacy_mode, prompt_text=prompt_snapshot,
            request_start_ms=request_start_ms, agent_id=agent_id, session_id=session_id, error=e,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "code": "PROVIDER_UNKNOWN_ERROR",
                    "message": "Provider request failed",
                    "provider": provider_name
                }
            }
        )

