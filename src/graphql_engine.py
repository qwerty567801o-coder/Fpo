"""GraphQL HTTP request engine for Facebook API.

Pure HTTP POST to facebook.com/api/graphql/ — no browser needed.
Handles retry logic, response parsing, and block detection.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Optional

import httpx

from .constants import (
    GRAPHQL_URL,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_BASE_DELAY,
    get_base_headers,
    get_random_user_agent,
)
from .proxy_manager import ProxyManager
from .response_parser import parse_fb_response, parse_fb_json_first

log = logging.getLogger(__name__)


class GraphQLEngine:
    """Pure HTTP engine for Facebook GraphQL API requests.
    
    All data fetching happens via POST to /api/graphql/ with doc_id + variables.
    No browser automation needed.
    """

    def __init__(
        self,
        cookies: dict,
        fb_dtsg: str,
        proxy_manager: Optional[ProxyManager] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ):
        self.cookies = cookies
        self.fb_dtsg = fb_dtsg
        self.proxy_manager = proxy_manager or ProxyManager()
        self.timeout = timeout
        self.max_retries = max_retries
        self._user_agent = get_random_user_agent()
        self._total_requests = 0
        self._failed_requests = 0

        # Build httpx client
        proxy_url = self.proxy_manager.get_proxy_dict()
        self._client = httpx.AsyncClient(
            proxy=proxy_url,
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            cookies=cookies,
        )

        user_id = cookies.get("c_user", "0")
        log.info(f"🔗 GraphQL engine initialized (user_id: {user_id})")

    async def close(self):
        """Close the HTTP client."""
        await self._client.aclose()

    def _build_payload(self, doc_id: str, variables: dict) -> dict:
        """Build the GraphQL POST payload."""
        user_id = self.cookies.get("c_user", "0")
        return {
            "av": user_id,
            "__user": user_id,
            "__a": "1",
            "fb_dtsg": self.fb_dtsg,
            "doc_id": doc_id,
            "variables": json.dumps(variables),
        }

    async def request(
        self,
        doc_id: str,
        variables: dict,
        friendly_name: str = "",
    ) -> list[dict]:
        """Make a GraphQL request and return parsed data blocks.
        
        Args:
            doc_id: Facebook GraphQL document ID
            variables: Query variables as a dictionary
            friendly_name: Human-readable query name for headers and logging
            
        Returns:
            List of parsed data blocks from the response
        """
        headers = get_base_headers(
            user_agent=self._user_agent,
            friendly_name=friendly_name,
        )
        payload = self._build_payload(doc_id, variables)

        for attempt in range(1, self.max_retries + 1):
            try:
                self._total_requests += 1
                response = await self._client.post(
                    GRAPHQL_URL,
                    data=payload,
                    headers=headers,
                )

                # Check for blocks
                if self.proxy_manager.is_blocked(
                    status_code=response.status_code,
                    response_text=response.text[:500] if response.status_code != 200 else "",
                ):
                    log.warning(
                        f"  🚫 Attempt {attempt}/{self.max_retries}: "
                        f"Blocked (HTTP {response.status_code})"
                    )
                    if attempt < self.max_retries:
                        wait = attempt * DEFAULT_RETRY_BASE_DELAY
                        log.info(f"  ⏳ Retrying in {wait}s...")
                        await asyncio.sleep(wait)
                    continue

                if response.status_code != 200:
                    log.warning(
                        f"  ⚠️ Attempt {attempt}/{self.max_retries}: "
                        f"HTTP {response.status_code}"
                    )
                    if attempt < self.max_retries:
                        wait = attempt * DEFAULT_RETRY_BASE_DELAY
                        await asyncio.sleep(wait)
                    continue

                # Success — parse response
                self.proxy_manager.on_success()
                parsed = parse_fb_response(response.text)
                return parsed

            except httpx.ProxyError as e:
                self._failed_requests += 1
                log.warning(
                    f"  🚫 Attempt {attempt}/{self.max_retries}: "
                    f"Proxy error: {e}"
                )
                if attempt < self.max_retries:
                    wait = attempt * DEFAULT_RETRY_BASE_DELAY
                    await asyncio.sleep(wait)

            except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout) as e:
                self._failed_requests += 1
                log.warning(
                    f"  ⚠️ Attempt {attempt}/{self.max_retries}: "
                    f"Connection error: {e}"
                )
                if attempt < self.max_retries:
                    wait = attempt * DEFAULT_RETRY_BASE_DELAY
                    await asyncio.sleep(wait)

            except Exception as e:
                self._failed_requests += 1
                log.error(
                    f"  ❌ Attempt {attempt}/{self.max_retries}: "
                    f"Unexpected error: {e}"
                )
                if attempt < self.max_retries:
                    wait = attempt * DEFAULT_RETRY_BASE_DELAY
                    await asyncio.sleep(wait)

        log.error(f"❌ All {self.max_retries} attempts failed for {friendly_name or doc_id}")
        return []

    async def request_json(
        self,
        doc_id: str,
        variables: dict,
        friendly_name: str = "",
    ) -> dict:
        """Make a GraphQL request and return the first JSON object.
        
        Used for simpler responses like comments and replies.
        """
        headers = get_base_headers(
            user_agent=self._user_agent,
            friendly_name=friendly_name,
        )
        payload = self._build_payload(doc_id, variables)

        for attempt in range(1, self.max_retries + 1):
            try:
                self._total_requests += 1
                response = await self._client.post(
                    GRAPHQL_URL,
                    data=payload,
                    headers=headers,
                )

                if self.proxy_manager.is_blocked(
                    status_code=response.status_code,
                    response_text=response.text[:500] if response.status_code != 200 else "",
                ):
                    if attempt < self.max_retries:
                        wait = attempt * DEFAULT_RETRY_BASE_DELAY
                        await asyncio.sleep(wait)
                    continue

                if response.status_code == 200:
                    self.proxy_manager.on_success()
                    return parse_fb_json_first(response.text)

                if attempt < self.max_retries:
                    wait = attempt * DEFAULT_RETRY_BASE_DELAY
                    await asyncio.sleep(wait)

            except Exception as e:
                self._failed_requests += 1
                log.warning(f"  ⚠️ Attempt {attempt}/{self.max_retries}: {e}")
                if attempt < self.max_retries:
                    wait = attempt * DEFAULT_RETRY_BASE_DELAY
                    await asyncio.sleep(wait)

        return {}

    async def resolve_entity_id(self, url: str) -> Optional[str]:
        """Resolve a Facebook URL to a numeric entity ID.
        
        Fetches the page HTML and extracts the entity ID from embedded
        script data. This handles pages/profiles that use vanity URLs.
        
        Works for private pages/groups as long as the cookies have access.
        """
        try:
            headers = get_base_headers(user_agent=self._user_agent)
            response = await self._client.get(url, headers=headers)
            
            if response.status_code != 200:
                log.warning(f"Failed to resolve entity ID from {url}: HTTP {response.status_code}")
                return None
            
            text = response.text
            
            # Method 1: Look for userID in scripts
            import re
            patterns = [
                r'"userID"\s*:\s*"(\d+)"',
                r'"ownerID"\s*:\s*"(\d+)"',
                r'"pageID"\s*:\s*"(\d+)"',
                r'"groupID"\s*:\s*"(\d+)"',
                r'"entity_id"\s*:\s*"(\d+)"',
                r'"profile_id"\s*:\s*"(\d+)"',
                r'"actorID"\s*:\s*"(\d+)"',
                r'"id"\s*:\s*"(\d{10,})"',  # Long numeric IDs
            ]
            
            for pattern in patterns:
                match = re.search(pattern, text)
                if match:
                    entity_id = match.group(1)
                    # Skip the logged-in user's own ID
                    if entity_id != self.cookies.get("c_user", ""):
                        log.info(f"🔍 Resolved entity ID: {entity_id}")
                        return entity_id
            
            # Method 2: Check for group ID in URL-embedded data
            group_pattern = r'"groupID"\s*:\s*"(\d+)"'
            match = re.search(group_pattern, text)
            if match:
                return match.group(1)
            
            log.warning(f"Could not resolve entity ID from {url}")
            return None
            
        except Exception as e:
            log.error(f"Error resolving entity ID: {e}")
            return None

    async def auto_fetch_fb_dtsg(self) -> Optional[str]:
        """Auto-fetch the fb_dtsg CSRF token from Facebook.
        
        Loads facebook.com with the session cookies and extracts fb_dtsg
        from the HTML/script data. This eliminates the need for users
        to manually find this token.
        
        Returns:
            The fb_dtsg token string, or None if extraction fails.
        """
        log.info("🔑 Auto-fetching fb_dtsg token from Facebook...")
        try:
            headers = get_base_headers(user_agent=self._user_agent)
            response = await self._client.get(
                "https://www.facebook.com/",
                headers=headers,
            )
            
            if response.status_code != 200:
                log.warning(f"Failed to fetch Facebook homepage: HTTP {response.status_code}")
                return None
            
            text = response.text
            import re
            
            # Method 1: DTSGInitData (most reliable)
            dtsg_patterns = [
                r'"DTSGInitData"\s*,\s*\[\]\s*,\s*\{"token"\s*:\s*"([^"]+)"',
                r'"DTSGInitialData"\s*,\s*\[\]\s*,\s*\{"token"\s*:\s*"([^"]+)"',
                r'"dtsg"\s*:\s*\{"token"\s*:\s*"([^"]+)"',
                r'"fb_dtsg"\s*:\s*"([^"]+)"',
                r'name="fb_dtsg"\s+value="([^"]+)"',
                r'"token"\s*:\s*"([A-Za-z0-9_:%-]+)"',
            ]
            
            for pattern in dtsg_patterns:
                match = re.search(pattern, text)
                if match:
                    token = match.group(1)
                    # fb_dtsg tokens are usually 20+ chars and contain specific patterns
                    if len(token) > 10 and not token.isdigit():
                        log.info(f"✅ Auto-fetched fb_dtsg token ({len(token)} chars)")
                        self.fb_dtsg = token
                        return token
            
            log.warning("⚠️ Could not find fb_dtsg in Facebook page")
            return None
            
        except Exception as e:
            log.error(f"Error auto-fetching fb_dtsg: {e}")
            return None

    def get_stats(self) -> dict:
        """Return engine statistics."""
        return {
            "total_requests": self._total_requests,
            "failed_requests": self._failed_requests,
            "success_rate": (
                f"{(self._total_requests - self._failed_requests) / max(1, self._total_requests) * 100:.1f}%"
            ),
        }
