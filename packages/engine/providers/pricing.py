"""
Universal Pricing Engine for Multi-Provider Architecture.

USD per 1 million tokens, standard tier. The current models and their prices were read on
2026-12-31 (UTC) from each provider's own pages:
- OpenAI: https://developers.openai.com/api/docs/pricing,
  https://developers.openai.com/api/docs/guides/prompt-caching (cache writes) and each model's
  page under https://developers.openai.com/api/docs/models (dated snapshots)
- Anthropic: https://platform.claude.com/docs/en/about-claude/pricing and
  https://platform.claude.com/docs/en/about-claude/model-deprecations (model IDs)
- Google: https://ai.google.dev/gemini-api/docs/pricing and
  https://ai.google.dev/api/generate-content (what usageMetadata counts)

Where a page gives a price with an end date (Gemini Flash, through 2026-12-31), the price
after it is used. Models the providers no longer list keep the price they had here.
"""

import os
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Dict, Optional
import structlog

log = structlog.get_logger()

# The registry's names of the adapters that talk to the operator's own model servers.
LOCAL_ADAPTERS = frozenset({"ollama", "vllm", "docker", "local"})


def _row(prompt, completion) -> Dict[str, Decimal]:
    return {
        "prompt_tokens_per_million": Decimal(prompt),
        "completion_tokens_per_million": Decimal(completion),
    }


@lru_cache(maxsize=4)
def _parse_prices(raw: str) -> Dict[str, Dict[str, Decimal]]:
    """MODEL_PRICES: "model=input/output,..." in USD per million tokens."""
    prices = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        model, _, pair = item.rpartition("=")
        try:
            prompt, completion = (Decimal(value.strip()) for value in pair.split("/"))
            usable = all(value.is_finite() and value >= 0 for value in (prompt, completion))
        except (InvalidOperation, ValueError):
            usable = False
        if not model.strip() or not usable:
            raise ValueError("MODEL_PRICES: cannot read %r, expected model=input/output" % item)
        prices[model.strip()] = _row(prompt, completion)
    return prices


@lru_cache(maxsize=1024)
def _warn_unpriced(model: str, prompt_price: str, completion_price: str) -> None:
    """Said once per model, not once per request."""
    log.warning(
        "unknown_model_pricing",
        model=model,
        using_default=True,
        default_prompt_price=prompt_price,
        default_completion_price=completion_price,
    )


class PricingEngine:
    """
    Centralized pricing database for all LLM providers.
    
    Responsibilities:
    - Store pricing per model (prompt tokens, completion tokens)
    - Calculate cost for a given usage
    - Support dynamic pricing updates (future: from database)
    
    Pricing is stored in USD per 1 million tokens for precision.
    """
    
    # Pricing database: model_name → {prompt_price, completion_price}
    # Prices are per 1M tokens in USD
    PRICING_TABLE: Dict[str, Dict[str, Decimal]] = {
        # ========== OPENAI ==========
        
        # GPT-4 Turbo (latest, most cost-effective GPT-4)
        "gpt-4-turbo": {
            "prompt_tokens_per_million": Decimal("10.00"),
            "completion_tokens_per_million": Decimal("30.00"),
        },
        # GPT-4o family (latest OpenAI general models)
        "gpt-4o": {
            "prompt_tokens_per_million": Decimal("2.50"),
            "completion_tokens_per_million": Decimal("10.00"),
        },
        # This snapshot keeps the price the table had for gpt-4o before the alias got cheaper.
        "gpt-4o-2024-05-13": {
            "prompt_tokens_per_million": Decimal("5.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "gpt-4o-mini": {
            "prompt_tokens_per_million": Decimal("0.15"),
            "completion_tokens_per_million": Decimal("0.60"),
        },
        "gpt-4-turbo-preview": {
            "prompt_tokens_per_million": Decimal("10.00"),
            "completion_tokens_per_million": Decimal("30.00"),
        },
        "gpt-4-0125-preview": {
            "prompt_tokens_per_million": Decimal("10.00"),
            "completion_tokens_per_million": Decimal("30.00"),
        },
        "gpt-4-1106-preview": {
            "prompt_tokens_per_million": Decimal("10.00"),
            "completion_tokens_per_million": Decimal("30.00"),
        },
        
        # GPT-4 (original, more expensive)
        "gpt-4": {
            "prompt_tokens_per_million": Decimal("30.00"),
            "completion_tokens_per_million": Decimal("60.00"),
        },
        "gpt-4-0613": {
            "prompt_tokens_per_million": Decimal("30.00"),
            "completion_tokens_per_million": Decimal("60.00"),
        },
        "gpt-4-32k": {
            "prompt_tokens_per_million": Decimal("60.00"),
            "completion_tokens_per_million": Decimal("120.00"),
        },
        "gpt-4-32k-0613": {
            "prompt_tokens_per_million": Decimal("60.00"),
            "completion_tokens_per_million": Decimal("120.00"),
        },
        
        # GPT-3.5 Turbo (cheapest, fastest)
        "gpt-3.5-turbo": {
            "prompt_tokens_per_million": Decimal("0.50"),
            "completion_tokens_per_million": Decimal("1.50"),
        },
        "gpt-3.5-turbo-0125": {
            "prompt_tokens_per_million": Decimal("0.50"),
            "completion_tokens_per_million": Decimal("1.50"),
        },
        "gpt-3.5-turbo-1106": {
            "prompt_tokens_per_million": Decimal("1.00"),
            "completion_tokens_per_million": Decimal("2.00"),
        },
        "gpt-3.5-turbo-16k": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("4.00"),
        },
        
        # o1 series (reasoning models, expensive)
        "o1-preview": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("60.00"),
        },
        "o1-mini": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("12.00"),
        },
        
        # ========== ANTHROPIC ==========
        # Prices in USD per 1M tokens (prompt / completion).
        # Sourced from anthropic.com/pricing; update on each model release.

        # ----- Claude 4.6 (current generation as of 2026-05) -----
        "claude-haiku-4-6": {
            "prompt_tokens_per_million": Decimal("1.00"),
            "completion_tokens_per_million": Decimal("5.00"),
        },
        "claude-sonnet-4-6": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-opus-4-6": {
            "prompt_tokens_per_million": Decimal("5.00"),
            "completion_tokens_per_million": Decimal("25.00"),
        },

        # ----- Claude 4.5 -----
        "claude-haiku-4-5-20251001": {
            "prompt_tokens_per_million": Decimal("1.00"),
            "completion_tokens_per_million": Decimal("5.00"),
        },
        "claude-haiku-4-5": {
            "prompt_tokens_per_million": Decimal("1.00"),
            "completion_tokens_per_million": Decimal("5.00"),
        },
        "claude-sonnet-4-5-20250929": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-sonnet-4-5": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },

        # ----- Claude 4.1 (opus refresh) -----
        "claude-opus-4-1-20250805": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("75.00"),
        },
        "claude-opus-4-1": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("75.00"),
        },

        # ----- Claude 4 (initial 4-series, May 2025) -----
        "claude-sonnet-4-20250514": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-sonnet-4": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-opus-4-20250514": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("75.00"),
        },
        "claude-opus-4": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("75.00"),
        },

        # ----- Claude 3.7 Sonnet -----
        "claude-3-7-sonnet-20250219": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-3-7-sonnet": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },

        # ----- Claude 3.5 Haiku -----
        "claude-3-5-haiku-20241022": {
            "prompt_tokens_per_million": Decimal("0.80"),
            "completion_tokens_per_million": Decimal("4.00"),
        },
        "claude-3-5-haiku": {
            "prompt_tokens_per_million": Decimal("0.80"),
            "completion_tokens_per_million": Decimal("4.00"),
        },

        # ----- Claude 3.5 Sonnet -----
        "claude-3-5-sonnet-20241022": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-3-5-sonnet-20240620": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-3-5-sonnet": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },

        # ----- Claude 3 (legacy) -----
        "claude-3-opus-20240229": {
            "prompt_tokens_per_million": Decimal("15.00"),
            "completion_tokens_per_million": Decimal("75.00"),
        },
        "claude-3-sonnet-20240229": {
            "prompt_tokens_per_million": Decimal("3.00"),
            "completion_tokens_per_million": Decimal("15.00"),
        },
        "claude-3-haiku-20240307": {
            "prompt_tokens_per_million": Decimal("0.25"),
            "completion_tokens_per_million": Decimal("1.25"),
        },
        
        # ========== GOOGLE GEMINI ==========
        
        # Gemini 1.5 Pro (latest)
        "gemini-1.5-pro": {
            "prompt_tokens_per_million": Decimal("3.50"),
            "completion_tokens_per_million": Decimal("10.50"),
        },
        "gemini-1.5-pro-latest": {
            "prompt_tokens_per_million": Decimal("3.50"),
            "completion_tokens_per_million": Decimal("10.50"),
        },
        
        # Gemini 1.5 Flash (fast, cheap)
        "gemini-1.5-flash": {
            "prompt_tokens_per_million": Decimal("0.35"),
            "completion_tokens_per_million": Decimal("1.05"),
        },
        "gemini-1.5-flash-latest": {
            "prompt_tokens_per_million": Decimal("0.35"),
            "completion_tokens_per_million": Decimal("1.05"),
        },
        
        # Gemini 1.0 Pro (legacy)
        "gemini-1.0-pro": {
            "prompt_tokens_per_million": Decimal("0.50"),
            "completion_tokens_per_million": Decimal("1.50"),
        },
    }
    
    # ========== CURRENT MODELS (model: input, output) ==========
    PRICING_TABLE.update({model: _row(*price) for model, price in {
        # OpenAI
        "gpt-6.3-astra": ("8.00", "40.00"),
        "gpt-6.2-astra": ("8.00", "40.00"),
        "gpt-6-astra": ("10.00", "50.00"),
        "gpt-6.2-sol": ("2.00", "10.00"),
        "gpt-6.1-sol": ("2.00", "10.00"),
        "gpt-6-sol": ("2.00", "10.00"),
        "gpt-6.1-terra": ("1.00", "5.00"),
        "gpt-6-luna": ("0.10", "0.50"),
        "gpt-5.6-sol": ("5.00", "30.00"),
        "gpt-5.6-terra": ("2.00", "12.00"),
        "gpt-5.6-luna": ("0.20", "1.20"),
        "gpt-5.5": ("5.00", "30.00"),
        "gpt-5.5-pro": ("30.00", "180.00"),
        "gpt-5.4": ("2.50", "15.00"),
        "gpt-5.4-pro": ("30.00", "180.00"),
        "gpt-5.4-mini": ("0.75", "4.50"),
        "gpt-5.4-nano": ("0.20", "1.25"),
        "chat-latest": ("5.00", "30.00"),
        "gpt-5.3-codex": ("1.75", "14.00"),
        "gpt-5.2": ("1.75", "14.00"),
        "gpt-5.2-pro": ("21.00", "168.00"),
        "gpt-5.1": ("1.25", "10.00"),
        "gpt-4.1": ("2.00", "8.00"),
        "gpt-4.1-mini": ("0.40", "1.60"),
        # Anthropic
        "claude-fable-5-2": ("8.00", "40.00"),
        "claude-mythos-5-2": ("8.00", "40.00"),
        "claude-fable-5-1": ("10.00", "50.00"),
        "claude-mythos-5-1": ("10.00", "50.00"),
        "claude-fable-5": ("10.00", "50.00"),
        "claude-mythos-5": ("10.00", "50.00"),
        "claude-opus-5-6": ("4.00", "20.00"),
        "claude-opus-5-5": ("4.00", "20.00"),
        "claude-opus-5": ("5.00", "25.00"),
        "claude-opus-4-8": ("5.00", "25.00"),
        "claude-opus-4-7": ("5.00", "25.00"),
        "claude-opus-4-5": ("5.00", "25.00"),
        "claude-opus-4-5-20251101": ("5.00", "25.00"),
        "claude-sonnet-5-6": ("2.00", "10.00"),
        "claude-sonnet-5-5": ("2.00", "10.00"),
        "claude-sonnet-5": ("2.00", "10.00"),
        "claude-haiku-5-5": ("0.10", "0.50"),
        "claude-3-opus": ("15.00", "75.00"),
        "claude-3-sonnet": ("3.00", "15.00"),
        "claude-3-haiku": ("0.25", "1.25"),
        # Google
        "gemini-4-carbon": ("4.00", "20.00"),
        "gemini-4-neon": ("3.00", "15.00"),
        "gemini-4-hydrogen": ("1.50", "7.50"),
        "gemini-helium": ("1.50", "7.50"),
        "gemini-3.8-flash": ("1.50", "7.50"),
        "gemini-3.6-flash": ("1.50", "7.50"),
        "gemini-3.5-flash-lite": ("0.30", "2.50"),
        "gemini-3.1-flash-lite": ("0.25", "1.50"),
        "gemini-3.1-pro-preview": ("2.00", "12.00"),
        "gemini-3.1-pro-preview-customtools": ("2.00", "12.00"),
        "gemini-3-flash-preview": ("0.50", "3.00"),
        "gemini-2.5-flash-lite": ("0.10", "0.40"),
    }.items()})

    # Above this many input tokens the whole request is billed at these rates.
    LONG_CONTEXT = {
        model: (from_tokens, Decimal(prompt), Decimal(completion))
        for model, (from_tokens, prompt, completion) in {
            "gpt-6.3-astra": (272_000, "16.00", "60.00"),
            "gpt-6.2-astra": (272_000, "16.00", "60.00"),
            "gpt-6-astra": (272_000, "20.00", "75.00"),
            "gpt-6.2-sol": (272_000, "4.00", "15.00"),
            "gpt-6.1-sol": (272_000, "4.00", "15.00"),
            "gpt-6-sol": (272_000, "4.00", "15.00"),
            "gpt-6.1-terra": (272_000, "2.00", "7.50"),
            "gpt-6-luna": (272_000, "0.20", "0.75"),
            "gpt-5.6-sol": (272_000, "10.00", "45.00"),
            "gpt-5.6-terra": (272_000, "4.00", "18.00"),
            "gpt-5.6-luna": (272_000, "0.40", "1.80"),
            "gpt-5.5": (272_000, "10.00", "45.00"),
            "gpt-5.5-pro": (272_000, "60.00", "270.00"),
            "gpt-5.4": (272_000, "5.00", "22.50"),
            "gpt-5.4-pro": (272_000, "60.00", "270.00"),
            "claude-haiku-5-5": (100_000, "0.50", "2.50"),
            "gemini-3.1-pro-preview": (200_000, "4.00", "18.00"),
            "gemini-3.1-pro-preview-customtools": (200_000, "4.00", "18.00"),
        }.items()
    }

    # These bill input written to the provider's cache, which they do unasked, above the input
    # price. Where the answer does not say how much was written, a prompt long enough to be
    # written is counted whole at the write price. Google bills this for Gemini 4 from 12 January
    # 2027; until then those models are counted with that margin.
    CACHE_WRITE = {
        "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra", "gpt-6.2-sol", "gpt-6.1-sol",
        "gpt-6-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra",
        "gpt-5.6-luna", "gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen",
    }
    CACHE_WRITE_FACTOR = Decimal("1.25")
    LONG_CACHE_WRITE_FACTOR = Decimal("2")  # Anthropic's one-hour cache
    CACHE_WRITE_FROM = 1024

    # Tiers a provider may say it served a request on that cost more than the table.
    DEARER_TIERS = ("priority", "fast", "scale", "ultrafast")
    # Tiers billed at or below it. Another server may write anything here: that is only logged.
    PLAIN_TIERS = ("auto", "default", "standard", "flex", "batch")

    # Dated snapshots the providers list for a model, billed at that model's price.
    SNAPSHOTS = {
        "gpt-4.1-2025-04-14": "gpt-4.1",
        "gpt-4.1-mini-2025-04-14": "gpt-4.1-mini",
        "gpt-4o-2024-08-06": "gpt-4o",
        "gpt-4o-2024-11-20": "gpt-4o",
        "gpt-4o-mini-2024-07-18": "gpt-4o-mini",
        "gpt-5.1-2025-11-13": "gpt-5.1",
        "gpt-5.2-2025-12-11": "gpt-5.2",
        "gpt-5.2-pro-2025-12-11": "gpt-5.2-pro",
        "gpt-5.4-2026-03-05": "gpt-5.4",
        "gpt-5.4-mini-2026-03-17": "gpt-5.4-mini",
        "gpt-5.4-nano-2026-03-17": "gpt-5.4-nano",
        "gpt-5.4-pro-2026-03-05": "gpt-5.4-pro",
        "gpt-5.5-2026-04-23": "gpt-5.5",
        "gpt-5.5-pro-2026-04-23": "gpt-5.5-pro",
    }

    @classmethod
    def get_pricing(cls, model: str) -> Dict[str, Decimal]:
        """
        Get pricing for a model.

        Args:
            model: Model name (e.g., "gpt-4", "claude-3-opus")

        Returns:
            Dict with pricing per 1M tokens:
            {
                "prompt_tokens_per_million": Decimal("5.00"),
                "completion_tokens_per_million": Decimal("15.00")
            }

        The operator's price (MODEL_PRICES) comes first, then the table's. A model nobody
        has priced counts at the dearest rate the table has.
        """
        operator = cls.operator_prices().get(model)
        if operator:
            return operator

        if model in cls.PRICING_TABLE:
            return cls.PRICING_TABLE[model]

        # A model served by the operator's own hardware bills nothing per token
        # unless the operator says what a million tokens cost them (for example
        # the GPU's amortized cost), so a budget can still cap a local model.
        # Local means the request goes to a local adapter, by the same rule that routes it. A
        # second list of names said "DeepSeek-V3" was local while the route sent it to the paid API.
        from .base import provider_registry
        if provider_registry.get_provider_name_for_model(model) in LOCAL_ADAPTERS:
            return cls.local_pricing()

        _warn_unpriced(
            model,
            str(cls.DEFAULT_PRICING["prompt_tokens_per_million"]),
            str(cls.DEFAULT_PRICING["completion_tokens_per_million"]),
        )
        return cls.DEFAULT_PRICING

    @staticmethod
    def operator_prices() -> Dict[str, Dict[str, Decimal]]:
        return _parse_prices(os.getenv("MODEL_PRICES", ""))

    @classmethod
    def rates(cls, model: str, prompt_tokens: int) -> tuple[Decimal, Decimal]:
        """USD per million input and output tokens for one request with this much input."""
        pricing = cls.get_pricing(model)
        long = cls.LONG_CONTEXT.get(model)
        if long and prompt_tokens > long[0] and model not in cls.operator_prices():
            return long[1], long[2]
        return pricing["prompt_tokens_per_million"], pricing["completion_tokens_per_million"]

    @classmethod
    def cache_write_extra(cls, usage: Optional[dict]) -> Optional[Decimal]:
        """Input tokens to bill on top of the reported ones for what was written to the
        provider's cache, or None when the answer does not say what was written."""
        try:
            details = usage["prompt_tokens_details"]
            written = Decimal(int(details["cache_write_tokens"]))
            long = Decimal(int(details.get("cache_write_1h_tokens") or 0))
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
        return (written * (cls.CACHE_WRITE_FACTOR - 1)
                + long * (cls.LONG_CACHE_WRITE_FACTOR - cls.CACHE_WRITE_FACTOR))

    @staticmethod
    def local_pricing() -> Dict[str, Decimal]:
        """Per-million-token price of a local model: LOCAL_PROMPT_PRICE_PER_MILLION and
        LOCAL_COMPLETION_PRICE_PER_MILLION in USD, 0 when unset or not a number."""
        def price(name: str) -> Decimal:
            try:
                return max(Decimal(os.getenv(name, "0").strip() or "0"), Decimal("0"))
            except InvalidOperation:
                return Decimal("0")
        return {
            "prompt_tokens_per_million": price("LOCAL_PROMPT_PRICE_PER_MILLION"),
            "completion_tokens_per_million": price("LOCAL_COMPLETION_PRICE_PER_MILLION"),
        }

    @classmethod
    def calculate_cost(
        cls,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        usage: Optional[dict] = None,
        service_tier: Optional[str] = None,
    ) -> Decimal:
        """
        Calculate total cost for a request.

        Args:
            model: Model name
            prompt_tokens: Number of prompt tokens, cached ones included
            completion_tokens: Number of completion tokens
            usage: the provider's usage object, for what it says was written to its cache
            service_tier: the tier the provider says it served the request on

        Returns:
            Total cost in USD (Decimal for precision)

        Formula:
            cost = (prompt_tokens / 1M * prompt_price) + (completion_tokens / 1M * completion_price)
            with cache writes above the input price, and a tier dearer than standard counted
            at no less than the dearest rate the table has.

        Example:
            >>> PricingEngine.calculate_cost("gpt-4", 1000, 500)
            Decimal("0.06")  # $0.06 = 6 cents
        """
        prompt_price, completion_price = cls.rates(model, prompt_tokens)
        million = Decimal("1000000")
        prompt = Decimal(str(prompt_tokens))
        completion = Decimal(str(completion_tokens))

        extra = cls.cache_write_extra(usage)
        if extra is not None:
            billed_prompt = prompt + extra
        elif (prompt_tokens >= cls.CACHE_WRITE_FROM and model in cls.CACHE_WRITE
              and model not in cls.operator_prices()):
            billed_prompt = prompt * cls.CACHE_WRITE_FACTOR
        else:
            billed_prompt = prompt

        total_cost = billed_prompt / million * prompt_price + completion / million * completion_price
        if service_tier in cls.DEARER_TIERS:
            log.warning("served_tier_unpriced", model=model, service_tier=service_tier)
            total_cost = max(
                total_cost,
                prompt / million * cls.DEFAULT_PRICING["prompt_tokens_per_million"]
                + completion / million * cls.DEFAULT_PRICING["completion_tokens_per_million"],
            )
        elif service_tier and service_tier not in cls.PLAIN_TIERS:
            log.warning("served_tier_unknown", model=model, service_tier=str(service_tier)[:40])

        # Round to 6 decimal places (sub-cent precision)
        return total_cost.quantize(Decimal("0.000001"))

    @classmethod
    def get_supported_models(cls) -> list[str]:
        """
        Get list of all models with known pricing.
        
        Returns:
            List of model names
        """
        return list(cls.PRICING_TABLE.keys())
    
    @classmethod
    def get_models_by_provider(cls, provider: str) -> list[str]:
        """
        Get models for a specific provider.
        
        Args:
            provider: Provider name ("openai", "anthropic", "google")
        
        Returns:
            List of model names for that provider
        """
        # Simple heuristic: model name prefixes
        prefixes = {
            "openai": ["gpt-", "o1-", "text-"],
            "anthropic": ["claude-"],
            "google": ["gemini-"],
        }
        
        provider_prefixes = prefixes.get(provider, [])
        
        return [
            model
            for model in cls.PRICING_TABLE.keys()
            if any(model.startswith(prefix) for prefix in provider_prefixes)
        ]
    
    @classmethod
    def estimate_max_cost_for_model(cls, model: str, max_tokens: int = 4000) -> Decimal:
        """
        Estimate maximum cost for a request (used for budget reservation).
        
        Conservative estimate assuming:
        - Prompt: max_tokens / 2
        - Completion: max_tokens / 2
        
        Args:
            model: Model name
            max_tokens: Maximum total tokens (default: 4000)
        
        Returns:
            Estimated maximum cost in USD
        
        Example:
            >>> PricingEngine.estimate_max_cost_for_model("gpt-4", 4000)
            Decimal("0.18")  # $0.18 for 4k tokens (2k prompt + 2k completion)
        """
        pricing = cls.get_pricing(model)
        
        # Conservative estimate: assume 50/50 split
        estimated_prompt_tokens = max_tokens // 2
        estimated_completion_tokens = max_tokens // 2
        
        return cls.calculate_cost(model, estimated_prompt_tokens, estimated_completion_tokens)


for _snapshot, _model in PricingEngine.SNAPSHOTS.items():
    PricingEngine.PRICING_TABLE[_snapshot] = PricingEngine.PRICING_TABLE[_model]
    if _model in PricingEngine.LONG_CONTEXT:
        PricingEngine.LONG_CONTEXT[_snapshot] = PricingEngine.LONG_CONTEXT[_model]
    if _model in PricingEngine.CACHE_WRITE:
        PricingEngine.CACHE_WRITE.add(_snapshot)

# A model nobody has priced is counted at the dearest input and the dearest output rate
# known: a budget is a cap only if no request is counted below its price.
PricingEngine.DEFAULT_PRICING = _row(
    max([row["prompt_tokens_per_million"] for row in PricingEngine.PRICING_TABLE.values()]
        + [long[1] for long in PricingEngine.LONG_CONTEXT.values()]),
    max([row["completion_tokens_per_million"] for row in PricingEngine.PRICING_TABLE.values()]
        + [long[2] for long in PricingEngine.LONG_CONTEXT.values()]),
)

# Per-token floats of the same table, for main.py and cache_warmer.py, which read this shape.
PricingEngine.PRICES = {
    model: (float(row["prompt_tokens_per_million"]) / 1_000_000,
            float(row["completion_tokens_per_million"]) / 1_000_000)
    for model, row in PricingEngine.PRICING_TABLE.items()
}

# A MODEL_PRICES that cannot be read stops the engine at start, not at a request.
PricingEngine.operator_prices()


# Convenience function for direct import
def calculate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    """Convenience wrapper for PricingEngine.calculate_cost()"""
    return PricingEngine.calculate_cost(model, prompt_tokens, completion_tokens)


def get_pricing(model: str) -> Dict[str, Decimal]:
    """Convenience wrapper for PricingEngine.get_pricing()"""
    return PricingEngine.get_pricing(model)


# ============================================================================
# GOOGLE GEMINI TIERED PRICING
# ============================================================================
# Google has context-based pricing tiers:
# - <=128k tokens: Base rate
# - >128k tokens: 2× base rate
# 
# This dramatically impacts profitability at scale. A 1M token request on
# Gemini 1.5 Pro costs $21 (output), not $10.50. Our pricing engine MUST
# handle this or we'll lose 50% margin on long-context requests.
# ============================================================================

def calculate_google_cost(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    """
    Calculate cost for Google Gemini models with tiered pricing.
    
    Google's pricing structure (as of Nov 2024):
    
    **Gemini 1.5 Flash:**
    - Input <=128k: $0.075/1M, >128k: $0.15/1M
    - Output <=128k: $0.30/1M, >128k: $0.60/1M
    
    **Gemini 1.5 Pro:**
    - Input <=128k: $3.50/1M, >128k: $7.00/1M
    - Output <=128k: $10.50/1M, >128k: $21.00/1M
    
    **Gemini 1.0 Pro:**
    - Flat rate: $0.50/1M input, $1.50/1M output
    
    Args:
        model: Gemini model name (e.g., "gemini-1.5-pro")
        input_tokens: Number of input tokens
        output_tokens: Number of output tokens
    
    Returns:
        Total cost in USD (Decimal for precision)
    
    Example:
        >>> calculate_google_cost("gemini-1.5-pro", 200000, 50000)
        Decimal("2.45")  # $1.40 (input) + $1.05 (output)
        
        Breakdown:
        - Input: 128k @ $3.50/1M + 72k @ $7.00/1M = $0.448 + $0.504 = $0.952
        - Output: 50k @ $10.50/1M = $0.525
        - Total: $1.477 (rounded to $1.48)
    
    Why it matters:
        Without tiered pricing logic, a 1M token request would be under-counted
        by about 50% in cost tracking and budgets.
    """
    TIER_THRESHOLD = 128_000  # 128k tokens
    
    # Pricing tables per model (per 1M tokens)
    TIERED_PRICING = {
        # Gemini 1.5 Flash
        "gemini-1.5-flash": {
            "input_base": Decimal("0.075"),
            "input_extended": Decimal("0.15"),
            "output_base": Decimal("0.30"),
            "output_extended": Decimal("0.60"),
        },
        "gemini-1.5-flash-latest": {
            "input_base": Decimal("0.075"),
            "input_extended": Decimal("0.15"),
            "output_base": Decimal("0.30"),
            "output_extended": Decimal("0.60"),
        },
        # Gemini 1.5 Pro
        "gemini-1.5-pro": {
            "input_base": Decimal("3.50"),
            "input_extended": Decimal("7.00"),
            "output_base": Decimal("10.50"),
            "output_extended": Decimal("21.00"),
        },
        "gemini-1.5-pro-latest": {
            "input_base": Decimal("3.50"),
            "input_extended": Decimal("7.00"),
            "output_base": Decimal("10.50"),
            "output_extended": Decimal("21.00"),
        },
    }
    
    # Check if model has tiered pricing
    if model not in TIERED_PRICING:
        # Fall back to standard pricing for Gemini 1.0 Pro and unknown models
        log.info(
            "google_using_flat_rate_pricing",
            model=model,
            reason="Model not in tiered pricing table"
        )
        return PricingEngine.calculate_cost(model, input_tokens, output_tokens)
    
    pricing = TIERED_PRICING[model]
    
    # Calculate input cost with tiers
    if input_tokens <= TIER_THRESHOLD:
        # All tokens at base rate
        input_cost = (Decimal(str(input_tokens)) / Decimal("1000000")) * pricing["input_base"]
    else:
        # First 128k at base rate, rest at extended rate
        base_tokens = TIER_THRESHOLD
        extended_tokens = input_tokens - TIER_THRESHOLD
        
        input_cost = (
            (Decimal(str(base_tokens)) / Decimal("1000000")) * pricing["input_base"] +
            (Decimal(str(extended_tokens)) / Decimal("1000000")) * pricing["input_extended"]
        )
    
    # Calculate output cost with tiers
    if output_tokens <= TIER_THRESHOLD:
        # All tokens at base rate
        output_cost = (Decimal(str(output_tokens)) / Decimal("1000000")) * pricing["output_base"]
    else:
        # First 128k at base rate, rest at extended rate
        base_tokens = TIER_THRESHOLD
        extended_tokens = output_tokens - TIER_THRESHOLD
        
        output_cost = (
            (Decimal(str(base_tokens)) / Decimal("1000000")) * pricing["output_base"] +
            (Decimal(str(extended_tokens)) / Decimal("1000000")) * pricing["output_extended"]
        )
    
    total_cost = input_cost + output_cost
    
    # Round to 6 decimal places (sub-cent precision)
    total_cost = total_cost.quantize(Decimal("0.000001"))
    
    log.info(
        "google_tiered_cost_calculated",
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        input_tier="base" if input_tokens <= TIER_THRESHOLD else "extended",
        output_tier="base" if output_tokens <= TIER_THRESHOLD else "extended",
        total_cost_usd=float(total_cost)
    )
    
    return total_cost

