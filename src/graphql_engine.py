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

    def _build_payload(self, doc_id: str, variables: dict, friendly_name: str = "") -> dict:
        """Build the GraphQL POST payload.
        
        Matches the format used by Facebook's internal XHR module
        (as used by browser extensions like ESUIT).
        """
        user_id = self.cookies.get("c_user", "0")
        payload = {
            "av": user_id,
            "__user": user_id,
            "__a": "1",
            "fb_dtsg": self.fb_dtsg,
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": friendly_name,
            "server_timestamps": "true",
            "doc_id": doc_id,
            "variables": json.dumps(variables),
        }
        return payload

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
        payload = self._build_payload(doc_id, variables, friendly_name)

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
        """Fetch a single Facebook post's full data via GraphQL API.
        
        Three-step process:
        1. GET the post URL HTML to extract the base64 storyID
        2. Fetch the current doc_id for CometSinglePostDialogContentQuery 
           from a remote config server (same approach as browser extensions)
        3. POST a GraphQL request with storyID + doc_id to get the full Story node
        """
        import re
        import base64 as base64_mod
        
        if not post_url:
            return None
            
        log.info(f"  === SHARED POST FETCH START ===")
        log.info(f"  URL: {post_url}")
        
        try:
            # ── Step 1: GET the post URL to extract storyID ──
            log.info(f"  [Step 1] Fetching post URL to extract storyID...")
            headers = get_base_headers(user_agent=self._user_agent)
            self._total_requests += 1
            response = await self._client.get(post_url, headers=headers)
            
            log.info(f"  [Step 1] HTTP status: {response.status_code}, "
                     f"size: {len(response.text)} bytes, "
                     f"final URL: {str(response.url)[:100]}")
            
            if response.status_code != 200:
                log.warning(f"  [Step 1] FAILED: HTTP {response.status_code}")
                
                # For /reel/ URLs that return 400, try converting to watch URL
                if "/reel/" in post_url:
                    reel_match = re.search(r'/reel/(\d+)', post_url)
                    if reel_match:
                        reel_id = reel_match.group(1)
                        alt_url = f"https://www.facebook.com/watch/?v={reel_id}"
                        log.info(f"  [Step 1] Reel detected, trying watch URL: {alt_url}")
                        self._total_requests += 1
                        response = await self._client.get(alt_url, headers=headers)
                        log.info(f"  [Step 1] Watch URL: HTTP {response.status_code}, "
                                 f"{len(response.text)} bytes")
                        if response.status_code != 200:
                            return None
                    else:
                        return None
                else:
                    return None
            
            page_text = response.text
            self.proxy_manager.on_success()
            
            # Check if we got a login page
            if "/login/" in page_text[:3000].lower() or "login_form" in page_text[:3000]:
                log.warning(f"  [Step 1] FAILED: Got login page redirect!")
                return None
            
            # Extract storyID from the HTML — try multiple patterns
            story_id = None
            
            # Pattern 1: "storyID":"..." (most common for posts)
            story_id_match = re.search(r'"storyID"\s*:\s*"([^"]+)"', page_text)
            if story_id_match:
                story_id = story_id_match.group(1)
                log.info(f"  [Step 1] Found storyID: {story_id[:60]}...")
                try:
                    decoded = base64_mod.b64decode(story_id).decode('utf-8')
                    log.info(f"  [Step 1] Decoded storyID: {decoded}")
                except Exception:
                    log.info(f"  [Step 1] storyID is not base64 decodable (raw value)")
            
            # Pattern 2: "story_id":"..." (alternative format)
            if not story_id:
                m = re.search(r'"story_id"\s*:\s*"([^"]+)"', page_text)
                if m:
                    story_id = m.group(1)
                    log.info(f"  [Step 1] Found story_id: {story_id[:60]}...")
            
            # Pattern 3: For reels/videos — build storyID from video_id
            if not story_id and "/reel/" in post_url:
                reel_match = re.search(r'/reel/(\d+)', post_url)
                if reel_match:
                    reel_id = reel_match.group(1)
                    # Try to find any storyID that contains this reel_id
                    m = re.search(r'"storyID"\s*:\s*"([^"]*' + reel_id + r'[^"]*)"', page_text)
                    if m:
                        story_id = m.group(1)
                        log.info(f"  [Step 1] Found storyID with reel ID: {story_id[:60]}...")
            
            if not story_id:
                log.warning(f"  [Step 1] FAILED: No storyID found in HTML!")
                has_checkpoint = "checkpoint" in page_text[:5000].lower()
                has_comet = "CometSinglePost" in page_text
                has_story = '"storyID"' in page_text
                log.info(f"  [Step 1] HTML debug: checkpoint={has_checkpoint}, "
                         f"CometSinglePost={has_comet}, storyID_raw={has_story}")
                log.info(f"  [Step 1] First 500 chars: {page_text[:500]}")
                return None
            
            # ── Step 2: Get the doc_id ──
            log.info(f"  [Step 2] Fetching doc_id from ESUIT server...")
            doc_id = await self._get_single_post_doc_id()
            if not doc_id:
                log.warning(f"  [Step 2] FAILED: Could not get doc_id")
                return None
            log.info(f"  [Step 2] Got doc_id: {doc_id}")
            
            # ── Step 3: Make GraphQL request ──
            variables = {
                "feedbackSource": 2,
                "feedLocation": "PERMALINK",
                "focusCommentID": None,
                "privacySelectorRenderLocation": "COMET_STREAM",
                "renderLocation": "permalink",
                "storyID": story_id,
                "useDefaultActor": False,
                "scale": 1,
                "__relay_internal__pv__GHLShouldChangeAdIdFieldNamerelayprovider": False,
                "__relay_internal__pv__GHLShouldChangeSponsoredDataFieldNamerelayprovider": False,
                "__relay_internal__pv__IsWorkUserrelayprovider": False,
                "__relay_internal__pv__FBReels_deprecate_short_form_video_context_gkrelayprovider": False,
                "__relay_internal__pv__FeedDeepDiveTopicPillThreadViewEnabledrelayprovider": False,
                "__relay_internal__pv__CometImmersivePhotoCanUserDisable3DMotionrelayprovider": False,
                "__relay_internal__pv__WorkCometIsEmployeeGKProviderrelayprovider": False,
                "__relay_internal__pv__IsMergQAPollsrelayprovider": False,
                "__relay_internal__pv__FBReelsMediaFooter_comet_enable_reels_ads_gkrelayprovider": False,
                "__relay_internal__pv__CometUFIReactionsEnableShortNamerelayprovider": False,
                "__relay_internal__pv__CometUFIShareActionMigrationrelayprovider": False,
                "__relay_internal__pv__CometUFI_dedicated_comment_routable_dialog_gkrelayprovider": False,
                "__relay_internal__pv__StoriesArmadilloReplyEnabledrelayprovider": False,
                "__relay_internal__pv__FBReelsIFUTileContent_reelsIFUPlayOnHoverrelayprovider": False,
            }
            
            log.info(f"  [Step 3] Making CometSinglePostDialogContentQuery...")
            log.info(f"  [Step 3] doc_id={doc_id}, storyID={story_id[:40]}...")
            log.info(f"  [Step 3] fb_dtsg={'SET' if self.fb_dtsg else 'MISSING!'}")
            
            data_blocks = await self.request(
                doc_id=doc_id,
                variables=variables,
                friendly_name="CometSinglePostDialogContentQuery",
            )
            
            log.info(f"  [Step 3] GraphQL returned: {len(data_blocks) if data_blocks else 0} blocks")
            
            if data_blocks:
                # Log each block's structure
                for i, block in enumerate(data_blocks[:5]):
                    if isinstance(block, dict):
                        keys = list(block.keys())[:10]
                        log.info(f"  [Step 3] Block {i} keys: {keys}")
                        # Check for errors
                        if "errors" in block:
                            log.warning(f"  [Step 3] Block {i} has ERRORS: {json.dumps(block['errors'])[:300]}")
                        # Check for data
                        if "data" in block:
                            data_val = block["data"]
                            if isinstance(data_val, dict):
                                log.info(f"  [Step 3] Block {i}.data keys: {list(data_val.keys())[:10]}")
                                node = data_val.get("node") or data_val.get("story")
                                if node and isinstance(node, dict):
                                    log.info(f"  [Step 3] Block {i}.data.node __typename={node.get('__typename')}")
                                    log.info(f"  [Step 3] Block {i}.data.node keys: {list(node.keys())[:15]}")
                    else:
                        log.info(f"  [Step 3] Block {i} type: {type(block)}")
                
                # Search for the Story node in the response
                for block in data_blocks:
                    story_node = self._find_story_node(block)
                    if story_node:
                        # Log what we found
                        cs = story_node.get("comet_sections", {})
                        fb = story_node.get("feedback", {})
                        log.info(f"  [Step 3] SUCCESS! Got Story node!")
                        log.info(f"  [Step 3] comet_sections keys: {list(cs.keys()) if isinstance(cs, dict) else 'N/A'}")
                        log.info(f"  [Step 3] feedback keys: {list(fb.keys())[:10] if isinstance(fb, dict) else 'N/A'}")
                        return story_node
                
                log.warning(f"  [Step 3] No Story node found in any block")
                # Dump first block content for debugging
                if data_blocks and isinstance(data_blocks[0], dict):
                    snippet = json.dumps(data_blocks[0])[:1000]
                    log.info(f"  [Step 3] First block snippet: {snippet}")
            else:
                log.warning(f"  [Step 3] GraphQL returned empty/null response")
            
            log.info(f"  === SHARED POST FETCH FAILED ===")
            return None
                
        except Exception as e:
            self._failed_requests += 1
            log.warning(f"  === SHARED POST FETCH ERROR: {e} ===")
            import traceback
            log.info(traceback.format_exc())
            return None
    
    async def _get_single_post_doc_id(self) -> Optional[str]:
        """Fetch the current doc_id for CometSinglePostDialogContentQuery.
        
        Uses a remote config server that tracks Facebook's changing doc_ids
        (same approach used by browser extensions like ESUIT).
        Falls back to a hardcoded doc_id if the server is unreachable.
        """
        import base64 as base64_mod
        
        # Cache the doc_id for this session
        if hasattr(self, '_single_post_doc_id_cache') and self._single_post_doc_id_cache:
            return self._single_post_doc_id_cache
        
        QUERY_NAME = "CometSinglePostDialogContentQuery"
        SERVERS = [
            "https://graphql-info.esuit.dev",
            "https://esuit-dev-site-graphql-args.web.app",
        ]
        
        for server in SERVERS:
            try:
                resp = await self._client.get(
                    f"{server}/{QUERY_NAME}",
                    headers={"Content-Type": "text/plain"},
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    decrypted = self._decrypt_esuit_config(resp.text)
                    config = json.loads(decrypted)
                    doc_id = config.get("docId")
                    if doc_id:
                        log.info(f"  🔑 Got doc_id from {server}: {doc_id}")
                        self._single_post_doc_id_cache = str(doc_id)
                        return self._single_post_doc_id_cache
            except Exception as e:
                log.debug(f"  Failed to fetch doc_id from {server}: {e}")
                continue
        
        # Fallback: hardcoded doc_id (may become stale)
        FALLBACK_DOC_ID = "26984230991269129"
        log.warning(f"  ⚠️ Using fallback doc_id: {FALLBACK_DOC_ID}")
        self._single_post_doc_id_cache = FALLBACK_DOC_ID
        return FALLBACK_DOC_ID
    
    @staticmethod
    def _decrypt_esuit_config(encrypted_b64: str, key: str = "string") -> str:
        """Decrypt XOR-encrypted config from the ESUIT server.
        
        Replicates the extension's ce() function:
        1. Base64 decode to get hex string
        2. Parse hex pairs to bytes
        3. XOR with repeated key bytes
        4. Decode result as UTF-8
        """
        import base64 as base64_mod
        
        # Step 1: base64 decode → hex string
        hex_string = base64_mod.b64decode(encrypted_b64).decode('ascii')
        
        # Step 2: hex pairs → byte array
        encrypted_bytes = [int(hex_string[i:i+2], 16) for i in range(0, len(hex_string), 2)]
        
        # Step 3: XOR with repeated key
        key_bytes = key.encode('utf-8')
        decrypted = [encrypted_bytes[i] ^ key_bytes[i % len(key_bytes)] for i in range(len(encrypted_bytes))]
        
        # Step 4: bytes → string
        return bytes(decrypted).decode('utf-8')
    
    def _find_story_node(self, obj: Any, depth: int = 0) -> Optional[dict]:
        """Recursively search a parsed JSON object for a Story node."""
        if depth > 15 or not isinstance(obj, (dict, list)):
            return None
            
        if isinstance(obj, dict):
            if (obj.get("__typename") == "Story" 
                and obj.get("comet_sections") 
                and isinstance(obj.get("comet_sections"), dict)):
                cs = obj["comet_sections"]
                if cs.get("feedback") or cs.get("content"):
                    return obj
            
            for val in obj.values():
                result = self._find_story_node(val, depth + 1)
                if result:
                    return result
                    
        elif isinstance(obj, list):
            for item in obj:
                result = self._find_story_node(item, depth + 1)
                if result:
                    return result
        return None
    
    def _extract_story_from_html(self, html_text: str) -> Optional[dict]:
        """Try to extract a Story node from Facebook HTML page.
        
        On authenticated sessions, Facebook may embed post data in script tags.
        """
        import re
        
        # Strategy 1: Parse script tags as JSON and search for Story nodes
        script_pattern = re.compile(r'<script[^>]*>\s*(.*?)\s*</script>', re.DOTALL)
        for script_match in script_pattern.finditer(html_text):
            script_content = script_match.group(1).strip()
            if not script_content or len(script_content) < 200:
                continue
            if '"__typename":"Story"' not in script_content:
                continue
            try:
                obj = json.loads(script_content)
                story = self._find_story_node(obj)
                if story:
                    return story
            except json.JSONDecodeError:
                pass
        
        # Strategy 2: Find Story nodes by brace-counting around "__typename":"Story"
        story_positions = [m.start() for m in re.finditer(r'"__typename"\s*:\s*"Story"', html_text)]
        for pos in story_positions[:3]:
            # Walk backwards to find opening {
            brace_depth = 0
            obj_start = -1
            for ci in range(pos, max(pos - 50000, -1), -1):
                if html_text[ci] == '}':
                    brace_depth += 1
                elif html_text[ci] == '{':
                    if brace_depth == 0:
                        obj_start = ci
                        break
                    brace_depth -= 1
            
            if obj_start < 0:
                continue
                
            # Walk forward to find matching }
            brace_depth = 0
            for ci in range(obj_start, min(obj_start + 500000, len(html_text))):
                if html_text[ci] == '{':
                    brace_depth += 1
                elif html_text[ci] == '}':
                    brace_depth -= 1
                    if brace_depth == 0:
                        try:
                            obj = json.loads(html_text[obj_start:ci + 1])
                            if (obj.get("__typename") == "Story" 
                                and obj.get("comet_sections")):
                                return obj
                        except json.JSONDecodeError:
                            pass
                        break
        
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
