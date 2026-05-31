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
                if not parsed:
                    log.warning(f"  ⚠️ Facebook API returned 200 OK but parse_fb_response found no data.")
                    log.warning(f"  📝 Response text snippet: {response.text[:1000]}")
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
        
        Tries multiple pages and regex patterns to find the token.
        """
        import re
        log.info("🔑 Auto-fetching fb_dtsg token from Facebook...")

        # All known patterns for fb_dtsg in Facebook HTML/JS
        dtsg_patterns = [
            # Modern Facebook (2024+) — token in require/define calls
            r'\["DTSGInitData",\[\],\{"token":"([^"]+)"',
            r'\["DTSGInitialData",\[\],\{"token":"([^"]+)"',
            r'"DTSGInitData",\[\],\{"token":"([^"]+)"',
            r'"DTSGInitialData",\[\],\{"token":"([^"]+)"',
            # DTSG in various JSON structures
            r'"dtsg":\{"token":"([^"]+)"',
            r'"dtsg_ag":\{"token":"([^"]+)"',
            r'"fb_dtsg":"([^"]+)"',
            # HTML form field
            r'name="fb_dtsg"\s+value="([^"]+)"',
            r'name="fb_dtsg"[^>]*value="([^"]+)"',
            r'"fb_dtsg"\s*,\s*"([^"]+)"',
            # Broader fallbacks
            r'"DTSG"[^}]*"token":"([^"]+)"',
            r'dtsg.*?"token":"([^"]+)"',
        ]

        # Try multiple Facebook pages — different pages embed fb_dtsg differently
        urls_to_try = [
            "https://www.facebook.com/",
            "https://m.facebook.com/",
            "https://www.facebook.com/settings",
            "https://www.facebook.com/profile.php",
        ]

        for url in urls_to_try:
            try:
                headers = get_base_headers(user_agent=self._user_agent)
                response = await self._client.get(url, headers=headers)

                if response.status_code != 200:
                    log.debug(f"  Skipping {url}: HTTP {response.status_code}")
                    continue

                text = response.text

                # Try all patterns
                for pattern in dtsg_patterns:
                    matches = re.findall(pattern, text)
                    for token in matches:
                        # fb_dtsg tokens: typically 20-80 chars, start with letters
                        # like "AQHF...", "NAcj...", contain alphanumeric, :, -, _
                        if (
                            len(token) > 10
                            and not token.isdigit()
                            and not token.startswith("http")
                            and "DOCTYPE" not in token
                        ):
                            log.info(
                                f"✅ Auto-fetched fb_dtsg token "
                                f"({len(token)} chars) from {url}"
                            )
                            self.fb_dtsg = token
                            return token

                log.debug(f"  No fb_dtsg found in {url} ({len(text)} bytes)")

            except Exception as e:
                log.debug(f"  Error fetching {url}: {e}")
                continue

        # If we get here, log a debug snippet to help troubleshoot
        log.warning("⚠️ Could not find fb_dtsg in any Facebook page")
        log.info(
            "💡 Tip: Get fb_dtsg manually:\n"
            "   1. Open Facebook in Chrome → press F12\n"
            "   2. Go to Console tab\n"
            "   3. Paste: require('DTSGInitData').token\n"
            "   4. Copy the result and paste it in the fb_dtsg input field"
        )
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
