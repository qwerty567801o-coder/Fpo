"""AI-powered image analysis for Facebook post media.

Downloads images from Facebook CDN URLs and sends them to a vision AI API
to get accurate image descriptions, replacing Facebook's often-inaccurate
``accessibility_caption``.

Supported providers:
- **Gemini** — Google's free-tier vision model (``gemini-2.0-flash``)
- **OpenAI** — GPT-4o vision
- **Grok** — xAI Grok-2 Vision
- **Claude** — Anthropic Claude Sonnet via Messages API
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VISION_PROMPT = (
    "Describe this image in detail. Include ALL visible text exactly as written, "
    "all objects, people, actions, and setting. Be accurate and concise."
)

_DEFAULT_URLS: dict[str, str] = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openai": "https://api.openai.com/v1",
    "grok": "https://api.x.ai/v1",
    "claude": "https://api.anthropic.com/v1",
}

_DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-2.0-flash",
    "openai": "gpt-4o",
    "grok": "grok-2-vision",
    "claude": "claude-sonnet-4-20250514",
}

# Gemini free-tier rate limit (requests per minute)
_GEMINI_RPM = 10

# Retry settings
_MAX_RETRIES = 3
_INITIAL_BACKOFF = 1.0  # seconds

# Image download timeout (seconds)
_DOWNLOAD_TIMEOUT = 30.0


# ---------------------------------------------------------------------------
# Stats tracker
# ---------------------------------------------------------------------------

@dataclass
class _AnalyzerStats:
    """Internal stats for the analyzer."""
    total_analyzed: int = 0
    total_failed: int = 0
    total_skipped: int = 0


# ---------------------------------------------------------------------------
# AIAnalyzer
# ---------------------------------------------------------------------------

class AIAnalyzer:
    """Multi-provider AI vision analyzer for Facebook post images.

    Downloads an image from a Facebook CDN URL, encodes it, and sends it
    to the configured vision API to produce an accurate description.

    Args:
        provider: One of ``gemini``, ``openai``, ``grok``, ``claude``.
        api_key: API key / token for the chosen provider.
        api_url: Optional base URL override.  Falls back to the provider's
                 default endpoint when empty.
    """

    def __init__(self, provider: str, api_key: str, api_url: str = "") -> None:
        self.provider = provider.lower().strip()
        if self.provider not in _DEFAULT_URLS:
            raise ValueError(
                f"Unsupported provider '{self.provider}'. "
                f"Choose from: {', '.join(_DEFAULT_URLS)}"
            )

        self.api_key = api_key
        self.api_url = (api_url.rstrip("/") if api_url else _DEFAULT_URLS[self.provider])
        self.model = _DEFAULT_MODELS[self.provider]

        # Rate-limit bookkeeping (primarily for Gemini free tier)
        self._request_timestamps: list[float] = []
        self._rpm_limit = _GEMINI_RPM if self.provider == "gemini" else 0

        self._stats = _AnalyzerStats()

        log.info(
            f"🤖 AI Analyzer initialized — provider={self.provider}, "
            f"model={self.model}, url={self.api_url}"
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def analyze_image(self, image_url: str) -> str:
        """Download *image_url* and return an AI-generated description.

        Returns an empty string when the image cannot be downloaded or
        the vision API fails after all retries.
        """
        return await self._analyze(image_url, label="image")

    async def analyze_video_thumbnail(self, thumbnail_url: str) -> str:
        """Download a video thumbnail and return an AI-generated description.

        Identical to :meth:`analyze_image` but logged separately for clarity.
        """
        return await self._analyze(thumbnail_url, label="video thumbnail")

    def get_stats(self) -> dict:
        """Return analysis statistics."""
        return {
            "total_analyzed": self._stats.total_analyzed,
            "total_failed": self._stats.total_failed,
            "total_skipped": self._stats.total_skipped,
        }

    # ------------------------------------------------------------------
    # Core pipeline
    # ------------------------------------------------------------------

    async def _analyze(self, url: str, *, label: str = "image") -> str:
        """Download an image and send it to the vision API."""
        if not url:
            log.debug(f"🤖 Skipping {label} analysis — no URL provided")
            self._stats.total_skipped += 1
            return ""

        # 1. Download the image
        image_bytes, mime_type = await self._download_image(url)
        if image_bytes is None:
            log.warning(f"🤖 Skipping {label} analysis — download failed: {url[:80]}")
            self._stats.total_skipped += 1
            return ""

        # 2. Send to vision API (with retries)
        description = await self._call_vision_api(image_bytes, mime_type)
        if description:
            self._stats.total_analyzed += 1
            log.info(f"🤖 {label.capitalize()} analyzed: {description[:80]}...")
        else:
            self._stats.total_failed += 1
            log.warning(f"🤖 {label.capitalize()} analysis failed after retries")

        return description

    # ------------------------------------------------------------------
    # Image download
    # ------------------------------------------------------------------

    async def _download_image(self, url: str) -> tuple[Optional[bytes], str]:
        """Download an image and return ``(raw_bytes, mime_type)``.

        Returns ``(None, "")`` on failure.
        """
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(_DOWNLOAD_TIMEOUT),
                follow_redirects=True,
            ) as client:
                resp = await client.get(url)
                resp.raise_for_status()

            content_type = resp.headers.get("content-type", "image/jpeg")
            # Normalise to a simple MIME type
            mime = content_type.split(";")[0].strip()
            if mime not in ("image/jpeg", "image/png", "image/gif", "image/webp"):
                mime = "image/jpeg"

            log.debug(f"🤖 Downloaded {len(resp.content):,} bytes ({mime}) from {url[:60]}")
            return resp.content, mime

        except httpx.HTTPStatusError as exc:
            log.warning(f"🤖 Image download HTTP {exc.response.status_code}: {url[:80]}")
        except httpx.TimeoutException:
            log.warning(f"🤖 Image download timed out: {url[:80]}")
        except Exception as exc:
            log.warning(f"🤖 Image download error: {exc}")

        return None, ""

    # ------------------------------------------------------------------
    # Vision API dispatch
    # ------------------------------------------------------------------

    async def _call_vision_api(self, image_bytes: bytes, mime_type: str) -> str:
        """Call the appropriate provider endpoint with retry logic."""
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                await self._enforce_rate_limit()

                if self.provider == "gemini":
                    result = await self._call_gemini(image_bytes, mime_type)
                elif self.provider in ("openai", "grok"):
                    result = await self._call_openai_compatible(image_bytes, mime_type)
                elif self.provider == "claude":
                    result = await self._call_claude(image_bytes, mime_type)
                else:
                    result = ""

                if result:
                    return result

            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    log.warning(
                        f"🤖 Rate limited (429) on attempt {attempt}/{_MAX_RETRIES}"
                    )
                elif status >= 500:
                    log.warning(
                        f"🤖 Server error ({status}) on attempt {attempt}/{_MAX_RETRIES}"
                    )
                else:
                    log.warning(
                        f"🤖 HTTP {status} on attempt {attempt}/{_MAX_RETRIES}: "
                        f"{exc.response.text[:200]}"
                    )
            except httpx.TimeoutException:
                log.warning(f"🤖 API timeout on attempt {attempt}/{_MAX_RETRIES}")
            except Exception as exc:
                log.warning(f"🤖 API error on attempt {attempt}/{_MAX_RETRIES}: {exc}")

            if attempt < _MAX_RETRIES:
                backoff = _INITIAL_BACKOFF * (2 ** (attempt - 1))
                log.info(f"🤖 Retrying in {backoff:.1f}s…")
                await asyncio.sleep(backoff)

        return ""

    # ------------------------------------------------------------------
    # Provider implementations
    # ------------------------------------------------------------------

    async def _call_gemini(self, image_bytes: bytes, mime_type: str) -> str:
        """Google Gemini — inline base64 image in ``generateContent``."""
        url = (
            f"{self.api_url}/models/{self.model}:generateContent"
            f"?key={self.api_key}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": VISION_PROMPT},
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(image_bytes).decode(),
                            }
                        },
                    ]
                }
            ]
        }

        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()

        data = resp.json()
        try:
            return (
                data["candidates"][0]["content"]["parts"][0]["text"].strip()
            )
        except (KeyError, IndexError, TypeError):
            log.warning(f"🤖 Gemini unexpected response shape: {str(data)[:200]}")
            return ""

    async def _call_openai_compatible(
        self, image_bytes: bytes, mime_type: str
    ) -> str:
        """OpenAI / Grok — Chat Completions with base64 image_url."""
        url = f"{self.api_url}/chat/completions"
        b64 = base64.b64encode(image_bytes).decode()
        data_uri = f"data:{mime_type};base64,{b64}"

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": VISION_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": data_uri},
                        },
                    ],
                }
            ],
            "max_tokens": 500,
        }

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()

        data = resp.json()
        try:
            return (
                data["choices"][0]["message"]["content"].strip()
            )
        except (KeyError, IndexError, TypeError):
            log.warning(f"🤖 {self.provider} unexpected response: {str(data)[:200]}")
            return ""

    async def _call_claude(self, image_bytes: bytes, mime_type: str) -> str:
        """Anthropic Claude — Messages API with base64 image source."""
        url = f"{self.api_url}/messages"
        b64 = base64.b64encode(image_bytes).decode()

        payload = {
            "model": self.model,
            "max_tokens": 500,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": mime_type,
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": VISION_PROMPT},
                    ],
                }
            ],
        }

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()

        data = resp.json()
        try:
            return data["content"][0]["text"].strip()
        except (KeyError, IndexError, TypeError):
            log.warning(f"🤖 Claude unexpected response: {str(data)[:200]}")
            return ""

    # ------------------------------------------------------------------
    # Rate limiting
    # ------------------------------------------------------------------

    async def _enforce_rate_limit(self) -> None:
        """Sliding-window rate limiter (only active for Gemini free tier).

        Tracks request timestamps in the last 60 s and sleeps if the
        window is full.
        """
        if self._rpm_limit <= 0:
            return

        now = time.monotonic()
        window = 60.0

        # Prune timestamps older than the window
        self._request_timestamps = [
            ts for ts in self._request_timestamps if now - ts < window
        ]

        if len(self._request_timestamps) >= self._rpm_limit:
            oldest = self._request_timestamps[0]
            wait = window - (now - oldest) + 0.5  # small buffer
            if wait > 0:
                log.info(f"🤖 Rate limit: waiting {wait:.1f}s (Gemini {self._rpm_limit} RPM)")
                await asyncio.sleep(wait)

        self._request_timestamps.append(time.monotonic())
