"""Proxy manager with block detection and rotation.

Supports both Apify proxy and user-provided proxy URLs.
Detects Facebook blocks (403/429/503, checkpoint, login_required)
and proxy infrastructure errors (407, tunnel failures).
"""

from __future__ import annotations

import logging
import random
from typing import Optional

from .constants import BLOCK_STATUS_CODES, BLOCK_KEYWORDS, PROXY_ERROR_KEYWORDS

log = logging.getLogger(__name__)


class ProxyManager:
    """Manages proxy rotation and block detection."""

    def __init__(self, proxy_url: Optional[str] = None):
        self.proxy_url = proxy_url
        self._block_count = 0
        self._total_requests = 0
        
        if proxy_url:
            log.info(f"🔒 Proxy configured: {self._mask_proxy(proxy_url)}")
        else:
            log.info("⚠️  No proxy configured — requests will use direct connection")

    def get_proxy_dict(self) -> Optional[dict]:
        """Get proxy configuration for httpx."""
        if self.proxy_url:
            return self.proxy_url
        return None

    def is_blocked(self, status_code: int = 0, response_text: str = "") -> bool:
        """Check if Facebook has blocked the request.
        
        Detection signals:
        - HTTP 403: IP banned / geo-blocked
        - HTTP 429: Rate limited
        - HTTP 503: Service unavailable (soft IP block)
        - Response body containing checkpoint/login_required/blocked
        """
        self._total_requests += 1
        
        if status_code in BLOCK_STATUS_CODES:
            self._block_count += 1
            log.warning(f"🚫 Block detected: HTTP {status_code} (total blocks: {self._block_count})")
            return True
        
        if response_text:
            text_lower = response_text[:500].lower()
            for keyword in BLOCK_KEYWORDS:
                if keyword in text_lower:
                    self._block_count += 1
                    log.warning(f"🚫 Block detected: '{keyword}' in response (total blocks: {self._block_count})")
                    return True
        
        return False

    def is_proxy_error(self, status_code: int = 0, error: Exception = None) -> bool:
        """Check if the error is a proxy infrastructure issue.
        
        Signals:
        - HTTP 407: Proxy auth required
        - ProxyError, ConnectionError exceptions
        - Error messages containing proxy/tunnel/connection keywords
        """
        if status_code == 407:
            return True
        
        if error is not None:
            error_msg = str(error).lower()
            for keyword in PROXY_ERROR_KEYWORDS:
                if keyword in error_msg:
                    return True
        
        return False

    def on_success(self) -> None:
        """Called after a successful request."""
        self._total_requests += 1

    def get_stats(self) -> dict:
        """Return proxy statistics."""
        return {
            "total_requests": self._total_requests,
            "blocks_detected": self._block_count,
            "proxy_configured": bool(self.proxy_url),
        }

    @staticmethod
    def _mask_proxy(url: str) -> str:
        """Mask proxy credentials for logging."""
        if "@" in url:
            parts = url.split("@")
            return f"***@{parts[-1]}"
        return url
