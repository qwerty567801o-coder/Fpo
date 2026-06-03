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

    async def fetch_single_post(self, post_url: str) -> Optional[dict]:
        """Fetch a single Facebook post by its permalink URL.
        
        Opens the post URL (like visiting it in a browser), parses the
        embedded JSON data from the HTML, and returns the full Story node
        with all engagement, text, and media data.
        
        This is used for shared posts — the timeline feed only includes a
        stub for attached_story, so we visit the shared post URL directly
        to get the full data.
        
        Args:
            post_url: Full Facebook post permalink URL
            
        Returns:
            A Story node dict with full data, or None if extraction failed
        """
        import re
        
        if not post_url:
            return None
            
        log.info(f"  🔗 Fetching shared post: {post_url[:80]}...")
        
        try:
            headers = get_base_headers(user_agent=self._user_agent)
            self._total_requests += 1
            response = await self._client.get(post_url, headers=headers)
            
            if response.status_code != 200:
                log.warning(f"  ⚠️ Failed to fetch shared post: HTTP {response.status_code}")
                return None
            
            text = response.text
            self.proxy_manager.on_success()
            
            # Facebook embeds full post data in the HTML as JSON inside script tags.
            # We look for Story nodes in the embedded data.
            story_node = None
            
            # Strategy 1: Find JSON blocks with "result" containing Story data
            # Facebook uses patterns like: {"require":[["...",{"__bbox":{"result":{"data":{"node":{...}}}}}]]}
            # We search for story-like JSON objects
            
            # Extract all JSON objects from the HTML
            json_candidates = []
            
            # Look for large JSON blocks in script tags
            script_pattern = re.compile(r'<script[^>]*>\s*(.*?)\s*</script>', re.DOTALL)
            for script_match in script_pattern.finditer(text):
                script_content = script_match.group(1).strip()
                if not script_content or len(script_content) < 100:
                    continue
                # Skip scripts that are clearly JS code, not JSON data
                if script_content.startswith('(function') or script_content.startswith('var '):
                    continue
                    
                # Try to find JSON objects containing story data
                # Facebook often wraps data like: {"require":[["RelayPrefetchedStreamCache",...,{"__bbox":{"result":{"data":...}}}]]}
                try:
                    obj = json.loads(script_content)
                    json_candidates.append(obj)
                except json.JSONDecodeError:
                    pass
            
            # Also look for data embedded in define() calls with __bbox
            bbox_pattern = re.compile(r'"__bbox":\s*(\{.*?"result".*?\})\s*\}', re.DOTALL)
            
            # More targeted: look for Story nodes in the response
            # Facebook embeds these as {"__typename":"Story","id":"...","comet_sections":...}
            story_pattern = re.compile(
                r'\{"__typename":"Story"[^}]*"post_id":"(\d+)".*?"comet_sections":\{',
                re.DOTALL
            )
            
            # Try a simpler approach: find all JSON objects that contain story data
            # by looking for the key patterns we need
            def _extract_story_from_obj(obj, depth=0):
                """Recursively search a parsed JSON object for a Story node."""
                if depth > 15 or not isinstance(obj, (dict, list)):
                    return None
                    
                if isinstance(obj, dict):
                    # Check if this is a Story node with the data we need
                    if (obj.get("__typename") == "Story" 
                        and obj.get("comet_sections") 
                        and isinstance(obj.get("comet_sections"), dict)):
                        # Verify it has substantive data (feedback section = engagement)
                        cs = obj["comet_sections"]
                        if cs.get("feedback") or cs.get("content"):
                            return obj
                    
                    # Recurse into values
                    for key, val in obj.items():
                        result = _extract_story_from_obj(val, depth + 1)
                        if result:
                            return result
                            
                elif isinstance(obj, list):
                    for item in obj:
                        result = _extract_story_from_obj(item, depth + 1)
                        if result:
                            return result
                return None
            
            # Search through parsed JSON candidates
            for candidate in json_candidates:
                story_node = _extract_story_from_obj(candidate)
                if story_node:
                    log.info(f"  ✅ Found full Story node from script tag JSON")
                    break
            
            # If not found in clean JSON, try parsing fragmented JSON from the HTML
            if not story_node:
                # Look for the for(;;); prefixed JSON responses (SSR data)
                for_pattern = re.compile(r'for\s*\(;;\)\s*;\s*(\{.+)', re.DOTALL)
                for match in for_pattern.finditer(text):
                    try:
                        # Try to parse just enough
                        raw = match.group(1)
                        # Find matching closing brace
                        depth_count = 0
                        for i, ch in enumerate(raw):
                            if ch == '{':
                                depth_count += 1
                            elif ch == '}':
                                depth_count -= 1
                                if depth_count == 0:
                                    block = raw[:i+1]
                                    obj = json.loads(block)
                                    story_node = _extract_story_from_obj(obj)
                                    if story_node:
                                        log.info(f"  ✅ Found full Story node from for(;;) block")
                                        break
                                    break
                    except (json.JSONDecodeError, Exception):
                        continue
                    if story_node:
                        break
            
            # Fallback: parse embedded data from HTML data attributes and inline scripts
            if not story_node:
                # Try to find story data in require() calls
                require_pattern = re.compile(
                    r'"\{.*?\\?"__typename\\?":\\?"Story\\?".*?\}"',
                    re.DOTALL
                )
                # Look for raw JSON-like blocks with Story data
                raw_story_pattern = re.compile(
                    r'"data"\s*:\s*\{\s*"node"\s*:\s*(\{[^<]+?"__typename"\s*:\s*"Story"[^<]+?\})\s*\}',
                    re.DOTALL
                )
                for match in raw_story_pattern.finditer(text):
                    try:
                        candidate_text = match.group(1)
                        # This might be truncated, try parsing
                        obj = json.loads(candidate_text)
                        if obj.get("__typename") == "Story" and obj.get("comet_sections"):
                            story_node = obj
                            log.info(f"  ✅ Found full Story node from raw HTML pattern")
                            break
                    except json.JSONDecodeError:
                        continue
            
            if story_node:
                log.info(f"  ✅ Shared post fetched successfully — "
                         f"keys: {list(story_node.keys())[:10]}")
                return story_node
            else:
                log.warning(f"  ⚠️ Could not extract Story node from shared post HTML "
                           f"({len(text)} bytes)")
                return None
                
        except Exception as e:
            self._failed_requests += 1
            log.warning(f"  ⚠️ Error fetching shared post: {e}")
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
