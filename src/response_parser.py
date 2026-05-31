"""Facebook GraphQL response parser.

Facebook's GraphQL API returns responses in a unique format:
- Prefixed with 'for (;;);' (anti-XSSI protection)
- Multiple JSON objects separated by newlines
- Deeply nested data structures with multiple possible paths

This module handles parsing all of that reliably.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from .constants import FB_RESPONSE_PREFIX

log = logging.getLogger(__name__)


# =============================================================================
# Response Parsing
# =============================================================================

def parse_fb_response(text: str) -> list[dict]:
    """Parse a Facebook GraphQL response into a list of data blocks.
    
    Handles:
    - Stripping 'for (;;);' prefix
    - Splitting multiple JSON objects
    - Extracting nested 'data' blocks via brace-depth counting
    """
    text = text.replace(FB_RESPONSE_PREFIX, "").strip()
    extracted = _extract_data_blocks(text)
    cleaned = _clean_data_blocks(extracted)
    return cleaned


def parse_fb_json_first(response_text: str) -> dict:
    """Parse Facebook response and return the first valid JSON object.
    
    Used for simpler responses (comments, replies) where we only need
    the first JSON block.
    """
    text = response_text.strip()
    if text.startswith(FB_RESPONSE_PREFIX):
        text = text[len(FB_RESPONSE_PREFIX):]
    
    # Take only the first line (first JSON object)
    first_line = text.split("\n")[0].strip()
    try:
        return json.loads(first_line)
    except json.JSONDecodeError as e:
        log.warning(f"Failed to parse first JSON block: {e}")
        return {}


def _extract_data_blocks(raw_text: str) -> list[dict]:
    """Extract all JSON objects containing 'data' keys using brace-depth counting.
    
    This is more reliable than simple JSON splitting because Facebook
    sometimes returns malformed or concatenated JSON.
    """
    blocks = []
    i = 0
    n = len(raw_text)

    while True:
        idx = raw_text.find('"data"', i)
        if idx == -1:
            break

        brace_start = raw_text.find('{', idx)
        if brace_start == -1:
            break

        depth = 0
        for j in range(brace_start, n):
            if raw_text[j] == '{':
                depth += 1
            elif raw_text[j] == '}':
                depth -= 1
                if depth == 0:
                    block_text = raw_text[brace_start:j + 1]
                    try:
                        block = json.loads(block_text)
                        blocks.append(block)
                    except json.JSONDecodeError:
                        pass
                    i = j + 1
                    break
        else:
            break

    return blocks


def _clean_data_blocks(blocks: list[dict]) -> list[dict]:
    """Remove error/extension metadata from data blocks."""
    cleaned = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block.pop("errors", None)
        block.pop("extensions", None)
        cleaned.append(block)
    return cleaned


# =============================================================================
# Story Node Extraction
# =============================================================================

def extract_story_nodes(cleaned_data: list[dict]) -> tuple[list[dict], Optional[str]]:
    """Extract Story nodes and next cursor from parsed response data.
    
    Stories can appear in multiple places:
    1. Inside timeline_list_feed_units.edges[]  (pages/profiles)
    2. As standalone nodes with __typename: 'Story'
    3. Inside Group.group_feed.edges[]  (groups)
    
    Returns:
        Tuple of (story_nodes, next_cursor)
    """
    story_nodes = []
    next_cursor = None

    for block in cleaned_data:
        if not isinstance(block, dict):
            continue

        node = block.get("node", {})
        node_typename = node.get("__typename")

        # Timeline feed (pages/profiles)
        if "timeline_list_feed_units" in node:
            timeline = node["timeline_list_feed_units"]
            edges = timeline.get("edges", [])
            for edge in edges:
                edge_node = edge.get("node")
                if edge_node and edge_node.get("__typename") == "Story":
                    story_nodes.append(edge_node)
            
            # Extract pagination cursor
            page_info = timeline.get("page_info", {})
            if page_info.get("has_next_page") or page_info.get("end_cursor"):
                next_cursor = page_info.get("end_cursor")

        # Standalone Story node
        elif node_typename == "Story":
            story_nodes.append(node)

        # Group feed
        elif node_typename == "Group":
            edges = node.get("group_feed", {}).get("edges", [])
            for edge in edges:
                edge_node = edge.get("node", {})
                if edge_node.get("__typename") == "Story":
                    story_nodes.append(edge_node)

        # Look for page_info at block level (groups use this)
        if "page_info" in block:
            page_info = block["page_info"]
            if page_info.get("has_next_page") or page_info.get("end_cursor"):
                next_cursor = page_info.get("end_cursor")

    return story_nodes, next_cursor


# =============================================================================
# Post Field Extraction
# =============================================================================

def extract_post_text(node: dict) -> str:
    """Extract post text/message from a Story node."""
    try:
        message = (
            node.get("comet_sections", {})
            .get("content", {})
            .get("story", {})
            .get("message", {})
        )
        if isinstance(message, dict):
            return message.get("text", "") or ""
        return ""
    except Exception:
        return ""


def extract_post_id(node: dict) -> str:
    """Extract post ID from a Story node."""
    return node.get("post_id", "") or ""


def extract_feedback_id(node: dict) -> str:
    """Extract feedback ID (used for comment fetching) from a Story node."""
    return node.get("feedback", {}).get("id", "") or ""


def extract_creation_time(node: dict) -> tuple[int, str]:
    """Extract creation timestamp and formatted datetime string.
    
    Returns:
        Tuple of (unix_timestamp, iso_formatted_string)
    """
    timestamp = 0
    
    # Path 1: Direct creation_time on the node
    timestamp = node.get("creation_time", 0)
    
    # Path 2: From comet_sections > context_layout > story > comet_sections > metadata
    if not timestamp:
        try:
            metadata = (
                node.get("comet_sections", {})
                .get("context_layout", {})
                .get("story", {})
                .get("comet_sections", {})
                .get("metadata", [])
            )
            if isinstance(metadata, list):
                for item in metadata:
                    if isinstance(item, dict) and "creation_time" in item.get("story", {}):
                        timestamp = item["story"]["creation_time"]
                        break
        except Exception:
            pass

    # Path 3: Recursive search for creation_time
    if not timestamp:
        timestamp = _find_nested_value(node, "creation_time") or 0

    if timestamp:
        try:
            dt = datetime.fromtimestamp(timestamp, tz=timezone.utc)
            return timestamp, dt.isoformat()
        except (ValueError, OSError):
            pass
    
    return timestamp, ""


def extract_author_info(node: dict) -> dict:
    """Extract author name and profile URL from a Story node."""
    author = {"name": "", "profile_url": "", "user_id": ""}
    
    try:
        # Path 1: actors array
        actors = (
            node.get("comet_sections", {})
            .get("content", {})
            .get("story", {})
            .get("actors", [])
        )
        if actors and len(actors) > 0:
            actor = actors[0]
            author["name"] = actor.get("name", "")
            author["profile_url"] = actor.get("url", "")
            author["user_id"] = actor.get("id", "")
            return author
        
        # Path 2: context_layout > story > comet_sections > actor_photo > story > actors
        actors = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("actor_photo", {})
            .get("story", {})
            .get("actors", [])
        )
        if actors and len(actors) > 0:
            actor = actors[0]
            author["name"] = actor.get("name", "")
            author["profile_url"] = actor.get("url", "")
            author["user_id"] = actor.get("id", "")
            return author

        # Path 3: feedback > owning_profile
        owning_profile = node.get("feedback", {}).get("owning_profile", {})
        if owning_profile:
            author["name"] = owning_profile.get("name", "") or owning_profile.get("short_name", "")
            author["profile_url"] = owning_profile.get("url", "")
            author["user_id"] = owning_profile.get("id", "")
            return author

    except Exception:
        pass

    return author


def extract_permalink(node: dict) -> str:
    """Extract post permalink URL."""
    # Direct permalink
    permalink = node.get("permalink_url", "")
    if permalink:
        return permalink
    
    # From attachments
    try:
        attachments = node.get("attachments", [])
        if attachments:
            url = attachments[0].get("styles", {}).get("attachment", {}).get("url", "")
            if url:
                return url
    except Exception:
        pass
    
    # Construct from post_id
    post_id = node.get("post_id", "")
    if post_id:
        return f"https://www.facebook.com/{post_id}"
    
    return ""


def extract_comment_count(node: dict) -> int:
    """Extract comment count from a Story node.
    
    Facebook stores this in many different nested paths depending on
    the type of post and the response version.
    """
    paths_to_try = [
        # Path 1: Direct feedback path
        lambda n: (n.get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        
        # Path 2: Through story_ufi_container
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("story_ufi_container", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        
        # Path 3: Through comet_ufi_summary_and_actions_renderer
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("story_ufi_container", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comet_ufi_summary_and_actions_renderer", {})
                   .get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        
        # Path 4: Old structure (no story_ufi_container)
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        
        # Path 5: Through comments_count_summary_renderer
        lambda n: (n.get("feedback", {})
                   .get("comments_count_summary_renderer", {})
                   .get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        
        # Path 6: Deep nested through comet_ufi + comments_count_summary
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("story_ufi_container", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comet_ufi_summary_and_actions_renderer", {})
                   .get("feedback", {})
                   .get("comments_count_summary_renderer", {})
                   .get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
    ]
    
    for path_fn in paths_to_try:
        try:
            result = path_fn(node)
            if result is not None:
                return int(result)
        except Exception:
            continue
    
    return 0


def extract_reaction_count(node: dict) -> int:
    """Extract total reaction count."""
    paths = [
        lambda n: n.get("feedback", {}).get("reaction_count", {}).get("count"),
        lambda n: n.get("feedback", {}).get("reactors", {}).get("count"),
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comet_ufi_summary_and_actions_renderer", {})
                   .get("feedback", {})
                   .get("reaction_count", {})
                   .get("count")),
    ]
    for path_fn in paths:
        try:
            result = path_fn(node)
            if result is not None:
                return int(result)
        except Exception:
            continue
    return 0


def extract_share_count(node: dict) -> int:
    """Extract share count."""
    paths = [
        lambda n: n.get("feedback", {}).get("share_count", {}).get("count"),
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comet_ufi_summary_and_actions_renderer", {})
                   .get("feedback", {})
                   .get("share_count", {})
                   .get("count")),
    ]
    for path_fn in paths:
        try:
            result = path_fn(node)
            if result is not None:
                return int(result)
        except Exception:
            continue
    return 0


def extract_reaction_breakdown(node: dict) -> dict:
    """Extract reaction breakdown (like, love, haha, wow, sad, angry, care)."""
    breakdown = {
        "total": 0, "like": 0, "love": 0, "haha": 0,
        "wow": 0, "sad": 0, "angry": 0, "care": 0,
    }
    
    # Try to find top_reactions
    feedback = node.get("feedback", {})
    top_reactions = feedback.get("top_reactions", {})
    
    if not top_reactions:
        # Try deeper path
        try:
            top_reactions = (
                node.get("comet_sections", {})
                .get("feedback", {})
                .get("story", {})
                .get("feedback_context", {})
                .get("feedback_target_with_context", {})
                .get("comet_ufi_summary_and_actions_renderer", {})
                .get("feedback", {})
                .get("top_reactions", {})
            )
        except Exception:
            pass

    if top_reactions:
        edges = top_reactions.get("edges", [])
        for edge in edges:
            reaction_node = edge.get("node", {})
            reaction_type = reaction_node.get("reaction_type", "").lower()
            count = edge.get("reaction_count", 0)
            
            if reaction_type in breakdown:
                breakdown[reaction_type] = count

    # Set total from reaction_count or sum
    total = extract_reaction_count(node)
    if total > 0:
        breakdown["total"] = total
    else:
        breakdown["total"] = sum(v for k, v in breakdown.items() if k != "total")

    return breakdown


def is_reel_or_video_post(node: dict) -> bool:
    """Check if a post is a reel or video-only post."""
    # Check __typename
    typename = node.get("__typename", "")
    if "reel" in typename.lower():
        return True

    # Check content typename
    content = node.get("comet_sections", {}).get("content", {})
    content_typename = content.get("__typename", "")
    if "reel" in content_typename.lower():
        return True

    # Check attachments
    attachments = node.get("attachments") or []
    for att in attachments:
        styles = att.get("styles") or {}
        attachment = styles.get("attachment") or {}
        
        single_media = attachment.get("media")
        if single_media:
            if single_media.get("__typename") == "Video":
                return True
            if "reel" in str(single_media.get("__typename", "")).lower():
                return True

        all_media = attachment.get("all_subattachments", {}).get("nodes", [])
        for m in all_media:
            media_node = m.get("media") or {}
            if media_node.get("__typename") == "Video":
                return True

    return False


def extract_source_name(node: dict, target_type: str) -> str:
    """Extract the page/group/profile name from the first post."""
    if target_type == "group":
        return _extract_group_name(node)
    else:
        return _extract_page_name(node)


def _extract_page_name(node: dict) -> str:
    """Extract page/profile name from a post node."""
    try:
        actors = (
            node.get("comet_sections", {})
            .get("content", {})
            .get("story", {})
            .get("actors", [])
        )
        if actors and len(actors) > 0:
            return actors[0].get("name", "")
        
        owning_profile = node.get("feedback", {}).get("owning_profile", {})
        if owning_profile:
            return owning_profile.get("name", "") or owning_profile.get("short_name", "")
    except Exception:
        pass
    return ""


def _extract_group_name(node: dict) -> str:
    """Extract group name from a post node."""
    try:
        # Path 1: context_layout > story > comet_sections > title > story > to
        context_layout = node.get("comet_sections", {}).get("context_layout", {})
        story = context_layout.get("story", {})
        title_section = story.get("comet_sections", {}).get("title", {})
        title_story = title_section.get("story", {})
        to_obj = title_story.get("to", {})
        if to_obj.get("__typename") == "Group":
            return to_obj.get("name", "")
        
        # Path 2: feedback > associated_group
        feedback = node.get("feedback", {})
        associated_group = feedback.get("associated_group", {})
        if associated_group and "name" in associated_group:
            return associated_group.get("name", "")
    except Exception:
        pass
    return ""


# =============================================================================
# URL Parsing
# =============================================================================

def parse_target_url(url: str) -> tuple[str, str, str]:
    """Parse a Facebook URL to determine target type and ID.
    
    Supports:
    - Pages: facebook.com/pagename, facebook.com/pagename/posts
    - Groups: facebook.com/groups/123456, facebook.com/groups/groupname
    - Profiles: facebook.com/profile.php?id=123, facebook.com/username
    
    Returns:
        Tuple of (target_type, entity_id_or_username, cleaned_url)
    """
    url = url.strip().rstrip("/")
    
    # Normalize URL
    url = url.replace("https://web.facebook.com", "https://www.facebook.com")
    url = url.replace("http://", "https://")
    if not url.startswith("https://"):
        url = "https://www.facebook.com/" + url
    
    # Remove query params except id
    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    query = parse_qs(parsed.query)
    
    # Groups: /groups/ID or /groups/name
    group_match = re.match(r"groups/([^/]+)", path)
    if group_match:
        group_id = group_match.group(1)
        return "group", group_id, f"https://www.facebook.com/groups/{group_id}"
    
    # Profiles with explicit ID: /profile.php?id=XXX
    if "profile.php" in path and "id" in query:
        user_id = query["id"][0]
        return "profile", user_id, f"https://www.facebook.com/profile.php?id={user_id}"
    
    # Pages/Profiles by username: /username or /pagename
    # Remove common suffixes
    path = re.sub(r"/(posts|about|photos|videos|events|reviews)/?$", "", path)
    if path and "/" not in path:
        # Could be a page or profile - we'll auto-detect via the GraphQL response
        return "page", path, f"https://www.facebook.com/{path}"
    
    # Fallback: treat as page with the given path
    identifier = path.split("/")[0] if path else ""
    return "page", identifier, f"https://www.facebook.com/{identifier}"


# =============================================================================
# Cookie Parsing
# =============================================================================

def parse_cookies(cookie_str: str) -> dict:
    """Parse a cookie string into a dictionary.
    
    Accepts both:
    - Raw cookie string: 'c_user=123; xs=abc; datr=def'
    - JSON object: {'c_user': '123', 'xs': 'abc'}
    """
    if not cookie_str:
        return {}
    
    cookie_str = cookie_str.strip()
    
    # Try JSON first
    if cookie_str.startswith("{"):
        try:
            return json.loads(cookie_str)
        except json.JSONDecodeError:
            pass
    
    # Parse as cookie string
    cookies = {}
    for pair in cookie_str.split(";"):
        pair = pair.strip()
        if "=" in pair:
            key, _, value = pair.partition("=")
            cookies[key.strip()] = value.strip()
    
    return cookies


# =============================================================================
# Utilities
# =============================================================================

def _find_nested_value(obj: Any, target_key: str, max_depth: int = 10) -> Any:
    """Recursively search for a key in a nested dictionary."""
    if max_depth <= 0:
        return None
    
    if isinstance(obj, dict):
        if target_key in obj:
            return obj[target_key]
        for value in obj.values():
            result = _find_nested_value(value, target_key, max_depth - 1)
            if result is not None:
                return result
    elif isinstance(obj, list):
        for item in obj:
            result = _find_nested_value(item, target_key, max_depth - 1)
            if result is not None:
                return result
    
    return None
