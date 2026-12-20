"""LLM-based prediction plugin.

Uses Claude or OpenAI API to analyze prediction market questions
and generate probability estimates based on current knowledge.

Optionally uses Perplexity for real-time news grounding before prediction.
"""

import json
import logging
from collections import deque
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from polybot.config import get_settings
from polybot.plugins.base import AIModelPlugin, MarketContext, Prediction

logger = logging.getLogger(__name__)


DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_AZURE_API_VERSION = "2024-02-01"


def _record_tokens_metric(provider: str, model: str, tokens: int) -> None:
    """Add to polybot_llm_tokens_total (no-op without prometheus_client)."""
    from polybot.api.metrics import record_llm_tokens

    record_llm_tokens(provider, model, tokens)


def _record_budget_exhausted_metric(limit: str) -> None:
    """Add to polybot_llm_budget_exhausted_total (no-op without prometheus_client)."""
    from polybot.api.metrics import record_llm_budget_exhausted

    record_llm_budget_exhausted(limit)


def _optional_positive_int(config: dict[str, Any], key: str) -> int | None:
    """Read an optional positive integer limit from the plugin config."""
    value = config.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{key} must be a positive integer")
    return value


class LLMPlugin(AIModelPlugin):
    """LLM-powered prediction plugin.

    Uses Claude (Anthropic), OpenAI, Azure OpenAI, or any OpenAI-compatible
    endpoint (vLLM, Ollama, LiteLLM proxy, etc.) to analyze market questions
    and generate probability predictions.

    Configuration:
        provider: "anthropic", "openai", "azure_openai", or "openai_compatible"
        api_key: API key for the provider (optional for "openai_compatible")
        model: Model or Azure deployment name (e.g., "claude-sonnet-4-20250514", "gpt-4o")
        base_url: Custom API base URL (defaults to official provider URL;
            required for "azure_openai" and "openai_compatible")
        api_version: Azure OpenAI API version query parameter (e.g., "2024-06-01")
        extra_headers: Optional dict of additional HTTP headers for gateways/proxies
        temperature: Sampling temperature (default: 0.3)
        max_tokens: Max response tokens (default: 1024)
        use_perplexity_grounding: If True, fetch real-time news via Perplexity first
        perplexity_api_key: Perplexity API key (or uses PERPLEXITY_API_KEY env var)
        max_tokens_per_day: Optional token budget per UTC day; once used up,
            predict() returns a no-trade prediction until UTC midnight
        max_requests_per_hour: Optional limit on provider calls in any rolling hour
        allowed_models: Optional list of model names this config may use;
            initialisation fails if ``model`` is not in it
    """

    name = "llm"
    version = "1.2.0"
    description = (
        "LLM-powered market prediction using Claude, OpenAI, Azure OpenAI, "
        "or OpenAI-compatible endpoints (with optional Perplexity grounding)"
    )
    supports_batch = False

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._provider: str = "anthropic"
        self._api_key: str = ""
        self._model: str = "claude-sonnet-4-20250514"
        self._base_url: str = ""
        self._api_version: str = ""
        self._extra_headers: dict[str, str] = {}
        self._temperature: float | None = 0.3
        self._max_tokens: int | None = 1024
        self._predictions_made: int = 0
        self._total_tokens_used: int = 0

        # Budget and allow-list
        self._max_tokens_per_day: int | None = None
        self._max_requests_per_hour: int | None = None
        self._allowed_models: list[str] | None = None
        self._budget_day: date | None = None
        self._tokens_today: int = 0
        self._request_times: deque[datetime] = deque()
        self._budget_warning_logged: bool = False

        # Perplexity grounding
        self._use_perplexity_grounding: bool = False
        self._perplexity_api_key: str = ""
        self._perplexity_client: httpx.AsyncClient | None = None

    async def initialize(self, config: dict[str, Any]) -> None:
        """Initialize the LLM client.

        Args:
            config: Configuration with provider, api_key, model, base_url, etc.
        """
        settings = get_settings()

        self._provider = config.get("provider", "anthropic")
        self._api_key = config.get("api_key", "")
        self._model = config.get("model", self._default_model())
        self._base_url = (config.get("base_url") or "").strip()
        self._api_version = (config.get("api_version") or "").strip()
        self._temperature = config.get("temperature", 0.3)
        self._max_tokens = config.get("max_tokens", 1024)

        self._max_tokens_per_day = _optional_positive_int(config, "max_tokens_per_day")
        self._max_requests_per_hour = _optional_positive_int(config, "max_requests_per_hour")

        allowed_models = config.get("allowed_models")
        if allowed_models is None:
            self._allowed_models = None
        elif isinstance(allowed_models, list) and all(isinstance(m, str) for m in allowed_models):
            self._allowed_models = list(allowed_models)
        else:
            raise ValueError("allowed_models must be a list of model names")
        if self._allowed_models is not None and self._model not in self._allowed_models:
            raise ValueError(
                f"model {self._model!r} is not in allowed_models {self._allowed_models!r}"
            )

        extra_headers = config.get("extra_headers")
        if extra_headers is None:
            self._extra_headers = {}
        elif isinstance(extra_headers, dict):
            self._extra_headers = {str(k): str(v) for k, v in extra_headers.items()}
        else:
            raise ValueError("extra_headers must be a dict of header names to values")

        # Perplexity grounding configuration
        self._use_perplexity_grounding = config.get("use_perplexity_grounding", False)
        self._perplexity_api_key = config.get("perplexity_api_key") or getattr(
            settings, "perplexity_api_key", ""
        )

        if self._provider in ("openai_compatible", "azure_openai") and not self._base_url:
            raise ValueError(f"base_url is required for {self._provider} provider")

        if self._provider == "azure_openai" and not self._api_version:
            self._api_version = DEFAULT_AZURE_API_VERSION

        if self._provider != "openai_compatible" and not self._api_key:
            raise ValueError("API key is required for LLM plugin")

        # httpx.AsyncClient respects HTTPS_PROXY, HTTP_PROXY, NO_PROXY, and
        # SSL_CERT_FILE from the environment by default (trust_env=True).
        self._client = httpx.AsyncClient(timeout=60.0)

        # Initialize Perplexity client if grounding is enabled
        if self._use_perplexity_grounding and self._perplexity_api_key:
            self._perplexity_client = httpx.AsyncClient(
                timeout=60.0,
                headers={
                    "Authorization": f"Bearer {self._perplexity_api_key}",
                    "Content-Type": "application/json",
                },
            )
            logger.info(
                f"LLM plugin initialized with Perplexity grounding: provider={self._provider}, model={self._model}"
            )
        else:
            logger.info(f"LLM plugin initialized: provider={self._provider}, model={self._model}")

    def _default_model(self) -> str:
        """Get default model for provider."""
        if self._provider == "anthropic":
            return "claude-sonnet-4-20250514"
        elif self._provider in ("openai", "azure_openai"):
            return "gpt-4o"
        elif self._provider == "openai_compatible":
            return ""
        return "claude-sonnet-4-20250514"

    def _is_azure(self) -> bool:
        """Return True when configured to talk to Azure OpenAI."""
        return self._provider == "azure_openai" or (
            self._provider == "openai" and bool(self._api_version)
        )

    def _anthropic_endpoint(self) -> str:
        """Build the Anthropic messages endpoint URL."""
        base = (self._base_url or DEFAULT_ANTHROPIC_BASE_URL).rstrip("/")
        if base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return f"{base}/messages"
        return f"{base}/v1/messages"

    def _openai_endpoint(self) -> str:
        """Build the OpenAI / Azure OpenAI / OpenAI-compatible chat completions URL."""
        base = (self._base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if self._is_azure() and "/openai/deployments/" not in base:
            return f"{base}/openai/deployments/{self._model}/chat/completions"
        return f"{base}/chat/completions"

    async def predict(self, context: MarketContext) -> Prediction:
        """Generate prediction using LLM.

        Args:
            context: Market context with question, prices, etc.

        Returns:
            Prediction with probability and reasoning
        """
        if not self._client:
            raise RuntimeError("LLM client not initialized")

        exhausted = self._exhausted_limit()
        if exhausted is not None:
            return self._budget_exhausted_prediction(context, exhausted)
        self._budget_warning_logged = False
        self._request_times.append(self._now())

        # Optionally fetch real-time news grounding from Perplexity
        news_context = ""
        if self._use_perplexity_grounding and self._perplexity_client:
            news_context = await self._fetch_perplexity_grounding(context.question)

        prompt = self._build_prompt(context, news_context=news_context)

        try:
            if self._provider == "anthropic":
                result = await self._call_anthropic(prompt)
            elif self._provider in ("openai", "azure_openai", "openai_compatible"):
                result = await self._call_openai(prompt)
            else:
                raise ValueError(f"Unknown provider: {self._provider}")

            self._predictions_made += 1
            return result

        except Exception as e:
            logger.error(f"LLM prediction error: {e}")
            # Return neutral prediction on error
            return Prediction(
                yes_probability=0.5,
                confidence=0.0,
                reasoning=f"Error generating prediction: {str(e)}",
                model_version=self.version,
            )

    async def _fetch_perplexity_grounding(self, question: str) -> str:
        """Fetch real-time news context from Perplexity.

        Args:
            question: Market question to search for

        Returns:
            News summary to include in LLM prompt
        """
        if not self._perplexity_client:
            return ""

        try:
            response = await self._perplexity_client.post(
                "https://api.perplexity.ai/chat/completions",
                json={
                    "model": "sonar",
                    "messages": [
                        {
                            "role": "system",
                            "content": "You are a news researcher. Provide a brief, factual summary of recent news relevant to the question. Focus on the last 7 days. Be concise.",
                        },
                        {
                            "role": "user",
                            "content": f"What are the latest news and developments related to: {question}",
                        },
                    ],
                    "temperature": 0.1,
                    "max_tokens": 512,
                },
            )
            response.raise_for_status()
            data = response.json()

            content = data["choices"][0]["message"]["content"]
            citations = data.get("citations", [])

            if citations:
                sources = ", ".join(citations[:3])
                return f"{content}\n\n[Sources: {sources}]"
            return content

        except Exception as e:
            logger.warning(f"Failed to fetch Perplexity grounding: {e}")
            return ""

    def _build_prompt(self, context: MarketContext, news_context: str = "") -> str:
        """Build the analysis prompt for the LLM.

        Args:
            context: Market context
            news_context: Optional real-time news from Perplexity

        Returns:
            Formatted prompt string
        """
        prompt = f"""You are an expert prediction market analyst. Analyze the following market and estimate the probability of the YES outcome.

## Market Information

**Question:** {context.question}
"""
        if context.description:
            prompt += f"\n**Description:** {context.description}\n"

        prompt += f"""
**Current Prices:**
- YES: ${context.current_yes_price:.3f} ({context.current_yes_price * 100:.1f}%)
- NO: ${context.current_no_price:.3f} ({context.current_no_price * 100:.1f}%)
- Spread: {context.spread * 100:.2f}%
"""

        if context.volume_24h:
            prompt += f"\n**24h Volume:** ${context.volume_24h:,.0f}"

        if context.hours_remaining is not None:
            if context.hours_remaining < 24:
                prompt += f"\n**Time Remaining:** {context.hours_remaining:.1f} hours"
            else:
                days = context.hours_remaining / 24
                prompt += f"\n**Time Remaining:** {days:.1f} days"

        if context.tags:
            prompt += f"\n**Tags:** {', '.join(context.tags)}"

        # Include real-time news if available (from Perplexity grounding)
        if news_context:
            prompt += f"""

## Recent News & Developments (Real-time)

{news_context}
"""

        prompt += """

## Your Task

Analyze this prediction market and provide:
1. Your estimated probability that YES is the correct outcome (0.0 to 1.0)
2. Your confidence in this estimate (0.0 to 1.0)
3. Brief reasoning for your prediction

Consider:
- Base rates and historical patterns for similar events
- Current news and information that might affect the outcome
- Whether the current market price seems accurate
- Time remaining until resolution
- Any potential biases in market pricing

Respond with a JSON object in this exact format:
```json
{
    "yes_probability": 0.XX,
    "confidence": 0.XX,
    "reasoning": "Your brief explanation here"
}
```

Be calibrated in your predictions - don't be overconfident. If you're uncertain, reflect that in both your probability estimate and confidence score.
"""
        return prompt

    async def _call_anthropic(self, prompt: str) -> Prediction:
        """Call Anthropic Claude API (or configured Anthropic-compatible gateway)."""
        assert self._client is not None
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
            **self._extra_headers,
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._temperature is not None:
            payload["temperature"] = self._temperature

        response = await self._client.post(
            self._anthropic_endpoint(),
            headers=headers,
            json=payload,
        )
        response.raise_for_status()
        data = response.json()

        # Track token usage
        if "usage" in data:
            self._add_tokens(
                data["usage"].get("input_tokens", 0) + data["usage"].get("output_tokens", 0)
            )

        # Extract text from response
        content = data["content"][0]["text"]
        return self._parse_response(content)

    async def _call_openai(self, prompt: str) -> Prediction:
        """Call OpenAI, Azure OpenAI, or OpenAI-compatible chat completions API."""
        assert self._client is not None
        is_azure = self._is_azure()
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if is_azure:
            headers["api-key"] = self._api_key
        elif self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        headers.update(self._extra_headers)

        payload: dict[str, Any] = {
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._model and not is_azure:
            payload["model"] = self._model
        if self._temperature is not None:
            payload["temperature"] = self._temperature
        if self._max_tokens is not None:
            payload["max_tokens"] = self._max_tokens

        params = {"api-version": self._api_version} if is_azure else None

        response = await self._client.post(
            self._openai_endpoint(),
            headers=headers,
            params=params,
            json=payload,
        )
        response.raise_for_status()
        data = response.json()

        # Track token usage
        if "usage" in data:
            self._add_tokens(data["usage"].get("total_tokens", 0))

        # Extract text from response
        content = data["choices"][0]["message"]["content"]
        return self._parse_response(content)

    def _now(self) -> datetime:
        """Current UTC time (a method so tests can control the clock)."""
        return datetime.now(UTC)

    def _roll_budget_window(self, now: datetime) -> None:
        """Reset the daily token count at UTC midnight and drop calls older than an hour."""
        if self._budget_day != now.date():
            self._budget_day = now.date()
            self._tokens_today = 0
        hour_ago = now - timedelta(hours=1)
        while self._request_times and self._request_times[0] <= hour_ago:
            self._request_times.popleft()

    def _exhausted_limit(self) -> str | None:
        """Return the name of the limit that is used up, or None."""
        self._roll_budget_window(self._now())
        if self._max_tokens_per_day is not None and self._tokens_today >= self._max_tokens_per_day:
            return "max_tokens_per_day"
        if (
            self._max_requests_per_hour is not None
            and len(self._request_times) >= self._max_requests_per_hour
        ):
            return "max_requests_per_hour"
        return None

    def _budget_exhausted_prediction(self, context: MarketContext, limit: str) -> Prediction:
        """No-trade prediction returned while a budget limit is used up."""
        _record_budget_exhausted_metric(limit)
        if not self._budget_warning_logged:
            logger.warning(
                f"LLM budget exhausted ({limit}); returning no-trade predictions until it resets"
            )
            self._budget_warning_logged = True
        return Prediction(
            yes_probability=context.current_yes_price,
            confidence=0.0,
            reasoning=f"LLM budget exhausted ({limit}); no prediction made, no trade",
            model_version=self.version,
        )

    def _add_tokens(self, tokens: int) -> None:
        """Count tokens towards the lifetime total, today's budget and the metric."""
        self._total_tokens_used += tokens
        self._roll_budget_window(self._now())
        self._tokens_today += tokens
        _record_tokens_metric(self._provider, self._model, tokens)

    def _parse_response(self, content: str) -> Prediction:
        """Parse LLM response into Prediction."""
        # Try to extract JSON from response
        try:
            # Look for JSON in code block
            if "```json" in content:
                json_start = content.find("```json") + 7
                json_end = content.find("```", json_start)
                json_str = content[json_start:json_end].strip()
            elif "```" in content:
                json_start = content.find("```") + 3
                json_end = content.find("```", json_start)
                json_str = content[json_start:json_end].strip()
            else:
                # Try to find JSON object directly
                json_start = content.find("{")
                json_end = content.rfind("}") + 1
                json_str = content[json_start:json_end]

            data = json.loads(json_str)

            yes_prob = float(data.get("yes_probability", 0.5))
            confidence = float(data.get("confidence", 0.5))
            reasoning = data.get("reasoning", "No reasoning provided")

            # Validate ranges
            yes_prob = max(0.01, min(0.99, yes_prob))
            confidence = max(0.0, min(1.0, confidence))

            return Prediction(
                yes_probability=yes_prob,
                confidence=confidence,
                reasoning=reasoning,
                model_version=f"{self._model}",
                features_used=["llm_analysis", "market_context"],
            )

        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning(f"Failed to parse LLM response: {e}")
            # Return neutral prediction if parsing fails
            return Prediction(
                yes_probability=0.5,
                confidence=0.1,
                reasoning=f"Failed to parse response: {content[:200]}...",
                model_version=self.version,
            )

    async def should_update(self) -> bool:
        """LLM models don't need updating in the traditional sense."""
        return False

    async def shutdown(self) -> None:
        """Close the HTTP clients."""
        if self._client:
            await self._client.aclose()
            self._client = None
        if self._perplexity_client:
            await self._perplexity_client.aclose()
            self._perplexity_client = None

    def get_info(self) -> dict[str, Any]:
        """Get plugin information including usage stats."""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "provider": self._provider,
            "model": self._model,
            "base_url": self._base_url or None,
            "predictions_made": self._predictions_made,
            "total_tokens_used": self._total_tokens_used,
            "tokens_used_today": self._tokens_today,
            "max_tokens_per_day": self._max_tokens_per_day,
            "max_requests_per_hour": self._max_requests_per_hour,
            "perplexity_grounding_enabled": self._use_perplexity_grounding,
        }


# Register plugin
Plugin = LLMPlugin
