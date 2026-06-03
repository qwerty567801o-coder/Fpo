"""Facebook GraphQL response parser.

Facebook's GraphQL API returns responses in a unique format:
- Prefixed with 'for (;;);' (anti-XSSI protection)
- Multiple JSON objects separated by newlines
- Deeply nested data structures with multiple possible paths

This module handles parsing all of that reliably, including:
- Post type detection (photo, video, reel, live, link, poll, event, etc.)
- Audience/privacy extraction
- Feeling/activity, location/check-in, tagged people
- Life events, shared posts, polls, events
- All URLs (article links, external URLs)
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlparse

from .constants import FB_RESPONSE_PREFIX

log = logging.getLogger(__name__)


# =============================================================================
# Response Parsing
# =============================================================================

def parse_fb_response(text: str) -> list[dict]:
    """Parse a Facebook GraphQL response into a list of data blocks.
    
    Facebook returns multiple JSON objects separated by newlines,
    each potentially prefixed with 'for (;;);'. We parse each line
    and extract the 'data' key from each.
    """
    blocks = []
    # Split by newlines — each line is a separate JSON response
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        # Strip anti-XSSI prefix
        if line.startswith(FB_RESPONSE_PREFIX):
            line = line[len(FB_RESPONSE_PREFIX):]
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and "data" in obj:
                data = obj["data"]
                if isinstance(data, dict):
                    # Remove noise
                    data.pop("errors", None)
                    data.pop("extensions", None)
                    blocks.append(data)
        except json.JSONDecodeError:
            continue
    
    # Fallback: if line-by-line found nothing, try the old brace-counting method
    if not blocks:
        log.debug("Line-by-line parsing found no data blocks, trying brace-counting fallback...")
        raw = text.replace(FB_RESPONSE_PREFIX, "").strip()
        blocks = _extract_data_blocks_fallback(raw)
    
    return blocks


def _extract_data_blocks_fallback(raw_text: str) -> list[dict]:
    """Fallback: Extract JSON objects containing 'data' keys using brace-depth counting."""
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


def parse_fb_json_first(response_text: str) -> dict:
    """Parse Facebook response and return the first valid JSON object."""
    text = response_text.strip()
    if text.startswith(FB_RESPONSE_PREFIX):
        text = text[len(FB_RESPONSE_PREFIX):]
    first_line = text.split("\n")[0].strip()
    try:
        return json.loads(first_line)
    except json.JSONDecodeError as e:
        log.warning(f"Failed to parse first JSON block: {e}")
        return {}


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
    """Extract Story nodes and next cursor from parsed response data."""
    story_nodes = []
    next_cursor = None
    last_cursor = None
    
    for block in cleaned_data:
        if not isinstance(block, dict):
            continue
        
        # Check for page_info in ANY block (not just ones with "node")
        if "page_info" in block:
            page_info = block["page_info"]
            if isinstance(page_info, dict):
                if page_info.get("has_next_page") or page_info.get("end_cursor"):
                    next_cursor = page_info.get("end_cursor")
        
        # Track cursor from edge-level blocks (e.g. {node: ..., cursor: "abc"})
        if "cursor" in block and block["cursor"]:
            last_cursor = block["cursor"]
        
        # Extract story nodes from blocks that have a "node" key
        node = block.get("node")
        if not node or not isinstance(node, dict):
            continue
            
        node_typename = node.get("__typename")
        
        if "timeline_list_feed_units" in node:
            timeline = node["timeline_list_feed_units"]
            edges = timeline.get("edges", [])
            for edge in edges:
                edge_node = edge.get("node")
                if edge_node and edge_node.get("__typename") == "Story":
                    story_nodes.append(edge_node)
            page_info = timeline.get("page_info", {})
            if page_info.get("has_next_page") or page_info.get("end_cursor"):
                next_cursor = page_info.get("end_cursor")
        elif node_typename == "Story":
            story_nodes.append(node)
        elif node_typename == "Group":
            edges = node.get("group_feed", {}).get("edges", [])
            for edge in edges:
                edge_node = edge.get("node", {})
                if edge_node.get("__typename") == "Story":
                    story_nodes.append(edge_node)
            page_info = node.get("group_feed", {}).get("page_info", {})
            if page_info.get("has_next_page") or page_info.get("end_cursor"):
                next_cursor = page_info.get("end_cursor")
    
    # If no cursor found from page_info, use the last edge cursor as fallback
    if not next_cursor and last_cursor and story_nodes:
        next_cursor = last_cursor
                    
    return story_nodes, next_cursor


# =============================================================================
# Post Field Extraction — Basic
# =============================================================================

def extract_post_text(node: dict) -> str:
    """Extract post text/message from a Story node."""
    try:
        # Primary: comet_sections.content.story.message.text
        message = (
            node.get("comet_sections", {})
            .get("content", {})
            .get("story", {})
            .get("message", {})
        )
        if isinstance(message, dict) and message.get("text"):
            return message.get("text", "")
        
        # Fallback 1: message directly on node (attached_story flat structure)
        message = node.get("message")
        if isinstance(message, dict) and message.get("text"):
            return message.get("text", "")
        
        # Fallback 2: comet_sections.message (some layouts)
        message = node.get("comet_sections", {}).get("message", {})
        if isinstance(message, dict) and message.get("story", {}).get("message", {}).get("text"):
            return message["story"]["message"]["text"]
        
        # Fallback 3: recursive search
        text = _find_nested_value(node, "message")
        if isinstance(text, dict) and text.get("text"):
            return text["text"]
        
        return ""
    except Exception:
        return ""


def extract_post_id(node: dict) -> str:
    """Extract post ID from a Story node."""
    post_id = node.get("post_id", "")
    if not post_id:
        # Fallback for nested post_id
        post_id = _find_nested_value(node, "post_id")
    return str(post_id) if post_id else ""


def extract_feedback_id(node: dict) -> str:
    """Extract feedback ID (used for comment fetching)."""
    return node.get("feedback", {}).get("id", "") or ""


def extract_creation_time(node: dict) -> tuple[int, str, str, str]:
    """Extract creation timestamp, ISO string, date, and time.
    
    Returns:
        Tuple of (unix_timestamp, iso_string, date_str, time_str)
        e.g., (1705325400, "2024-01-15T14:30:00+00:00", "2024-01-15", "14:30:00")
    """
    timestamp = node.get("creation_time", 0)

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

    if not timestamp:
        timestamp = _find_nested_value(node, "creation_time") or 0

    if timestamp:
        try:
            dt = datetime.fromtimestamp(timestamp, tz=timezone.utc)
            iso_str = dt.isoformat()
            date_str = dt.strftime("%Y-%m-%d")
            time_str = dt.strftime("%H:%M:%S")
            return timestamp, iso_str, date_str, time_str
        except (ValueError, OSError):
            pass

    return timestamp, "", "", ""


def extract_author_info(node: dict) -> dict:
    """Extract author name and profile URL."""
    author = {"name": "", "profile_url": "", "user_id": ""}
    try:
        # Check top-level actors first (attached_story flat structure)
        actors = node.get("actors", [])
        if actors and len(actors) > 0:
            actor = actors[0]
            author["name"] = actor.get("name", "")
            author["profile_url"] = actor.get("url", "")
            author["user_id"] = actor.get("id", "")
            return author
        # comet_sections.content.story.actors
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
        # comet_sections.context_layout.story.comet_sections.actor_photo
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
    permalink = node.get("permalink_url", "")
    if permalink:
        return permalink
    try:
        attachments = node.get("attachments", [])
        if attachments:
            url = attachments[0].get("styles", {}).get("attachment", {}).get("url", "")
            if url:
                return url
    except Exception:
        pass
    post_id = node.get("post_id", "")
    if post_id:
        return f"https://www.facebook.com/{post_id}"
    return ""


# =============================================================================
# Engagement Metrics
# =============================================================================

def extract_comment_count(node: dict) -> int:
    """Extract comment count (checks 6 different JSON paths)."""
    paths_to_try = [
        lambda n: (n.get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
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
        lambda n: (n.get("comet_sections", {})
                   .get("feedback", {})
                   .get("story", {})
                   .get("feedback_context", {})
                   .get("feedback_target_with_context", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
        lambda n: (n.get("feedback", {})
                   .get("comments_count_summary_renderer", {})
                   .get("feedback", {})
                   .get("comment_rendering_instance", {})
                   .get("comments", {})
                   .get("total_count")),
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
            
    # Fallback to recursive search
    try:
        comments_info = _find_nested_value(node, "comments")
        if isinstance(comments_info, dict) and comments_info.get("total_count") is not None:
            return int(comments_info.get("total_count"))
    except Exception:
        pass
        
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
            
    # Fallback to recursive search
    try:
        reaction_info = _find_nested_value(node, "reaction_count")
        if isinstance(reaction_info, dict) and reaction_info.get("count") is not None:
            return int(reaction_info.get("count"))
    except Exception:
        pass
        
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
            
    # Fallback to recursive search
    try:
        share_info = _find_nested_value(node, "share_count")
        if isinstance(share_info, dict) and share_info.get("count") is not None:
            return int(share_info.get("count"))
    except Exception:
        pass
        
    return 0


def extract_reaction_breakdown(node: dict) -> dict:
    """Extract reaction breakdown (like, love, haha, wow, sad, angry, care)."""
    breakdown = {
        "total": 0, "like": 0, "love": 0, "haha": 0,
        "wow": 0, "sad": 0, "angry": 0, "care": 0,
    }
    feedback = node.get("feedback", {})
    top_reactions = feedback.get("top_reactions", {})
    if not top_reactions:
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
            
    if not top_reactions:
        # Fallback to recursive search
        top_reactions = _find_nested_value(node, "top_reactions")
        
    if top_reactions and isinstance(top_reactions, dict):
        edges = top_reactions.get("edges", [])
        for edge in edges:
            reaction_node = edge.get("node", {})
            reaction_type = (reaction_node.get("reaction_type") or reaction_node.get("localized_name") or "").lower()
            count = edge.get("reaction_count", 0)
            if reaction_type in breakdown:
                breakdown[reaction_type] = count
            elif reaction_type == "care":
                breakdown["care"] = count
    total = extract_reaction_count(node)
    if total > 0:
        breakdown["total"] = total
    else:
        breakdown["total"] = sum(v for k, v in breakdown.items() if k != "total")
    return breakdown


# =============================================================================
# Post Type Detection
# =============================================================================

def detect_post_type(node: dict) -> str:
    """Detect the type of Facebook post from its Story node.
    
    Returns one of:
        status, photo, video, reel, live_video, link, poll, event,
        album, gif, shared_post, life_event, cover_photo,
        profile_picture, fundraiser, marketplace, note
    """
    attachments = node.get("attachments") or []
    attached_story = node.get("attached_story")

    # Check for shared post first
    if attached_story:
        return "shared_post"

    # Check for life event
    life_event = _find_nested_value(node, "life_event")
    if life_event:
        return "life_event"

    # Story header text checks (cover photo, profile picture, etc.)
    header_text = _get_header_text(node).lower()
    if "cover photo" in header_text or "cover video" in header_text:
        return "cover_photo"
    if "profile picture" in header_text or "updated his picture" in header_text or "updated her picture" in header_text:
        return "profile_picture"
    if "fundraiser" in header_text:
        return "fundraiser"
    if "marketplace" in header_text:
        return "marketplace"
    if "created a note" in header_text or "published a note" in header_text:
        return "note"
    if "went live" in header_text or "was live" in header_text:
        return "live_video"
    if "created a poll" in header_text:
        return "poll"
    if "created an event" in header_text:
        return "event"

    if not attachments:
        return "status"

    # Check attachment types
    photo_count = 0
    video_count = 0
    has_link = False
    has_poll = False
    has_event = False
    has_reel = False
    has_live = False
    has_gif = False

    for att in attachments:
        styles = att.get("styles") or {}
        attachment = styles.get("attachment") or {}
        att_typename = attachment.get("__typename", "")

        # Check attachment type names
        if "Poll" in att_typename:
            has_poll = True
        if "Event" in att_typename:
            has_event = True

        # Check target type (for links)
        target = attachment.get("target") or {}
        target_typename = target.get("__typename", "")
        if target_typename in ("ExternalUrl", "ExternalLink"):
            has_link = True
        if target_typename == "Event":
            has_event = True

        # Check media
        single_media = attachment.get("media") or {}
        media_typename = single_media.get("__typename", "")

        if media_typename == "Photo":
            photo_count += 1
        elif media_typename == "Video":
            # Distinguish between video, reel, and live video
            if single_media.get("is_live_streaming") or single_media.get("is_live_streaming_now"):
                has_live = True
            elif _is_reel(single_media, node):
                has_reel = True
            elif _is_gif(single_media):
                has_gif = True
            else:
                video_count += 1

        # Check subattachments (album)
        all_sub = attachment.get("all_subattachments", {}).get("nodes", [])
        for sub in all_sub:
            media_node = sub.get("media") or {}
            sub_type = media_node.get("__typename", "")
            if sub_type == "Photo":
                photo_count += 1
            elif sub_type == "Video":
                video_count += 1

        # URL/link attachment
        if attachment.get("url") and not single_media and not all_sub:
            has_link = True

        # Story attachment (shared link with preview)
        story_attachment = attachment.get("story_attachment_link_renderer")
        if story_attachment:
            has_link = True

    # Determine type by priority
    if has_poll:
        return "poll"
    if has_event:
        return "event"
    if has_live:
        return "live_video"
    if has_reel:
        return "reel"
    if has_gif:
        return "gif"
    if photo_count > 1:
        return "album"
    if photo_count == 1 and not has_link:
        return "photo"
    if video_count > 0:
        return "video"
    if has_link:
        return "link"
    if photo_count == 1:
        return "photo"

    return "status"


def _is_reel(media_node: dict, story_node: dict) -> bool:
    """Check if a video is a reel."""
    # Check direct fields
    if media_node.get("is_reel"):
        return True

    # Check __typename
    typename = media_node.get("__typename", "")
    if "reel" in typename.lower():
        return True

    # Check URL for reel indicators
    url = media_node.get("url", "") or ""
    if "/reel/" in url or "/reels/" in url:
        return True

    # Check story header
    header = _get_header_text(story_node).lower()
    if "shared a reel" in header or "reel" in header:
        return True

    return False


def _is_gif(media_node: dict) -> bool:
    """Check if a video is actually a GIF."""
    if media_node.get("is_looping"):
        return True
    url = (media_node.get("playable_url") or "").lower()
    if "gif" in url:
        return True
    typename = media_node.get("__typename", "")
    if "gif" in typename.lower():
        return True
    # Short looping videos (under 10s) from giphy/tenor are usually GIFs
    source = (media_node.get("attribution_app") or {}).get("name", "").lower()
    if source in ("giphy", "tenor"):
        return True
    return False


def _get_header_text(node: dict) -> str:
    """Extract the story header/title text (e.g., 'shared a reel', 'went live')."""
    try:
        # Path 1: context_layout > title > story > title > text
        title = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
            .get("story", {})
            .get("title", {})
            .get("text", "")
        )
        if title:
            return title

        # Path 2: context_layout > title > story > message > text
        msg = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
            .get("story", {})
            .get("message", {})
            .get("text", "")
        )
        if msg:
            return msg

        # Path 3: header_renderer text
        header = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
        )
        if isinstance(header, dict):
            text = header.get("text", "")
            if text:
                return text

    except Exception:
        pass
    return ""


# =============================================================================
# Audience / Privacy
# =============================================================================

def extract_audience(node: dict) -> str:
    """Extract the post's audience/privacy setting.
    
    Returns: "Public", "Friends", "Friends of friends", "Only me",
             "Custom", "Group members", or "" if not found.
    """
    # Path 1: privacy_scope > label
    try:
        privacy = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("metadata", [])
        )
        if isinstance(privacy, list):
            for item in privacy:
                if isinstance(item, dict):
                    story = item.get("story", {})
                    privacy_scope = story.get("privacy_scope", {})
                    if privacy_scope:
                        label = privacy_scope.get("label", "")
                        if label:
                            return label
                        # Also check description
                        description = privacy_scope.get("description", "")
                        if description:
                            return description
    except Exception:
        pass

    # Path 2: Direct feedback > owning_profile > privacy
    try:
        privacy_icon = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("metadata", [])
        )
        if isinstance(privacy_icon, list):
            for item in privacy_icon:
                if isinstance(item, dict):
                    renderer = item.get("__typename", "")
                    if "Privacy" in renderer or "privacy" in str(item):
                        icon = _find_nested_value(item, "privacy_icon")
                        if icon:
                            return _privacy_icon_to_label(icon)
    except Exception:
        pass

    # Path 3: Recursive search for privacy_scope
    try:
        scope = _find_nested_value(node, "privacy_scope")
        if isinstance(scope, dict):
            return scope.get("label", "") or scope.get("description", "")
    except Exception:
        pass

    # Path 4: For group posts, the audience is always "Group members"
    try:
        associated_group = node.get("feedback", {}).get("associated_group")
        if associated_group:
            return "Group members"
    except Exception:
        pass

    return ""


def _privacy_icon_to_label(icon: str) -> str:
    """Convert Facebook privacy icon names to readable labels."""
    icon_map = {
        "EVERYONE": "Public",
        "PUBLIC": "Public",
        "FRIENDS": "Friends",
        "ALL_FRIENDS": "Friends",
        "FRIENDS_OF_FRIENDS": "Friends of friends",
        "SELF": "Only me",
        "ONLY_ME": "Only me",
        "CUSTOM": "Custom",
        "SPECIFIC_FRIENDS": "Custom",
        "NETWORKS_FRIENDS": "Friends",
    }
    return icon_map.get(icon.upper(), icon)


# =============================================================================
# URLs / Links / Articles
# =============================================================================

def extract_shared_urls(node: dict) -> tuple[list[str], str, str, str]:
    """Extract all URLs shared in a post.
    
    Returns:
        Tuple of (url_list, link_title, link_description, link_domain)
    """
    urls = []
    link_title = ""
    link_description = ""
    link_domain = ""

    # 1. URLs from post text
    text = extract_post_text(node)
    if text:
        text_urls = re.findall(r'https?://[^\s<>"\']+', text)
        urls.extend(text_urls)

    # 2. URLs from attachments
    attachments = node.get("attachments") or []
    for att in attachments:
        styles = att.get("styles") or {}
        attachment = styles.get("attachment") or {}

        # Shared link URL
        att_url = attachment.get("url", "")
        if att_url and att_url.startswith("http"):
            urls.append(att_url)

        # Link attachment target
        target = attachment.get("target") or {}
        target_url = target.get("url", "")
        if target_url and target_url.startswith("http"):
            urls.append(target_url)

        # ExternalUrl target
        if target.get("__typename") in ("ExternalUrl", "ExternalLink"):
            ext_url = target.get("url", "")
            if ext_url:
                urls.append(ext_url)

        # Title and description from link attachment
        title_obj = attachment.get("title_with_entities") or {}
        if isinstance(title_obj, dict):
            link_title = link_title or title_obj.get("text", "")

        desc_obj = attachment.get("description") or {}
        if isinstance(desc_obj, dict):
            link_description = link_description or desc_obj.get("text", "")
        elif isinstance(desc_obj, str):
            link_description = link_description or desc_obj

        # Source (domain)
        source_obj = attachment.get("source") or {}
        if isinstance(source_obj, dict):
            link_domain = link_domain or source_obj.get("text", "")
        elif isinstance(source_obj, str):
            link_domain = link_domain or source_obj

        # Story attachment link renderer
        link_renderer = attachment.get("story_attachment_link_renderer") or {}
        renderer_url = link_renderer.get("url", "")
        if renderer_url and renderer_url.startswith("http"):
            urls.append(renderer_url)

        # Web link
        web_link = attachment.get("web_link") or {}
        web_url = web_link.get("url", "")
        if web_url and web_url.startswith("http"):
            urls.append(web_url)

    # 3. Extract domain from first URL if not already set
    if not link_domain and urls:
        try:
            parsed = urlparse(urls[0])
            link_domain = parsed.netloc.replace("www.", "")
        except Exception:
            pass

    # Deduplicate and filter out facebook.com internal URLs
    seen = set()
    unique_urls = []
    for url in urls:
        clean_url = url.rstrip("/")
        if clean_url not in seen:
            seen.add(clean_url)
            unique_urls.append(url)

    return unique_urls, link_title, link_description, link_domain


# =============================================================================
# Feeling / Activity
# =============================================================================

def extract_feeling_activity(node: dict) -> str:
    """Extract feeling/activity status from a post.
    
    E.g., "feeling happy", "watching Netflix", "eating pizza",
    "celebrating birthday", "drinking coffee"
    """
    try:
        # Path 1: context_layout > title text contains "feeling" or "—"
        title_text = _get_header_text(node)
        if title_text:
            # Facebook formats it as "Author Name — feeling happy" or "Author Name is feeling happy"
            feeling_patterns = [
                r'(?:—|–|-)\s*(feeling\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(watching\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(listening to\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(eating\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(drinking\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(reading\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(playing\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(traveling to\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(celebrating\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(attending\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(looking for\s+.+?)(?:\.|$)',
                r'(?:—|–|-)\s*(thinking about\s+.+?)(?:\.|$)',
                r'is\s+(feeling\s+\w+)',
            ]
            for pattern in feeling_patterns:
                match = re.search(pattern, title_text, re.IGNORECASE)
                if match:
                    return match.group(1).strip().rstrip(".")
        
        # Path 2: Structured feeling/activity data
        title_section = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
            .get("story", {})
        )
        if title_section:
            # Check for attached_activity
            activity = title_section.get("attached_activity")
            if isinstance(activity, dict):
                activity_text = activity.get("text", "")
                if activity_text:
                    return activity_text

            # Check ranges for feeling/activity entities
            ranges = title_section.get("title", {}).get("ranges", [])
            for r in ranges:
                if isinstance(r, dict) and r.get("__typename") in (
                    "FeelingEntity", "ActivityEntity", "SubActivityEntity"
                ):
                    entity = r.get("entity", {})
                    return entity.get("name", "") or entity.get("text", "")

    except Exception:
        pass
    return ""


# =============================================================================
# Location / Check-in
# =============================================================================

def extract_location(node: dict) -> tuple[str, str]:
    """Extract location/check-in data from a post.
    
    Returns:
        Tuple of (location_name, location_address)
    """
    location_name = ""
    location_address = ""
    
    try:
        # Path 1: Title text "at Location Name"
        title_text = _get_header_text(node)
        if title_text:
            at_match = re.search(r'\bat\s+(.+?)(?:\s*(?:—|–|-|with|\.|$))', title_text, re.IGNORECASE)
            if at_match:
                location_name = at_match.group(1).strip().rstrip(".")

        # Path 2: Structured place data from title ranges
        title_section = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
            .get("story", {})
        )
        if title_section:
            # to > __typename: "Page" (check-in location)
            to_obj = title_section.get("to", {})
            if to_obj and to_obj.get("__typename") in ("Page", "Place"):
                location_name = to_obj.get("name", "") or location_name
                address = to_obj.get("address", {})
                if isinstance(address, dict):
                    parts = [
                        address.get("street", ""),
                        address.get("city", ""),
                        address.get("state", ""),
                        address.get("country", ""),
                    ]
                    location_address = ", ".join(p for p in parts if p)

            # Check places array
            places = title_section.get("places", [])
            if places and len(places) > 0:
                place = places[0]
                location_name = location_name or place.get("name", "")

            # Check title ranges for Place entities
            ranges = (title_section.get("title", {}) or {}).get("ranges", [])
            for r in ranges:
                if isinstance(r, dict):
                    entity = r.get("entity", {})
                    if isinstance(entity, dict) and entity.get("__typename") in ("Page", "Place"):
                        location_name = location_name or entity.get("name", "")

        # Path 3: Recursive search for place
        if not location_name:
            place = _find_nested_value(node, "place")
            if isinstance(place, dict):
                location_name = place.get("name", "")
                address = place.get("address", {})
                if isinstance(address, dict):
                    location_address = address.get("street", "")

    except Exception:
        pass
    
    return location_name, location_address


# =============================================================================
# Tagged People
# =============================================================================

def extract_tagged_people(node: dict) -> list[str]:
    """Extract list of people tagged in the post."""
    tagged = []
    try:
        # Path 1: Title text "with Person Name and N others"
        title_text = _get_header_text(node)
        if title_text and "with " in title_text.lower():
            with_match = re.search(r'with\s+(.+?)(?:\s*(?:at|—|–|-|\.|$))', title_text, re.IGNORECASE)
            if with_match:
                people_str = with_match.group(1).strip().rstrip(".")
                # Split by ", " and " and "
                people = re.split(r',\s*|\s+and\s+', people_str)
                tagged.extend(p.strip() for p in people if p.strip() and "other" not in p.lower())

        # Path 2: Structured entity data from title ranges
        title_section = (
            node.get("comet_sections", {})
            .get("context_layout", {})
            .get("story", {})
            .get("comet_sections", {})
            .get("title", {})
            .get("story", {})
        )
        if title_section:
            # with field
            with_tags = title_section.get("with_tags", {})
            if with_tags:
                nodes = with_tags.get("nodes", [])
                for person in nodes:
                    name = person.get("name", "")
                    if name and name not in tagged:
                        tagged.append(name)

            # title > ranges with User entities
            ranges = (title_section.get("title", {}) or {}).get("ranges", [])
            for r in ranges:
                if isinstance(r, dict):
                    entity = r.get("entity", {})
                    if isinstance(entity, dict) and entity.get("__typename") == "User":
                        name = entity.get("name", "")
                        if name and name not in tagged:
                            tagged.append(name)

        # Path 3: message > ranges (inline mentions in post text)
        message = (
            node.get("comet_sections", {})
            .get("content", {})
            .get("story", {})
            .get("message", {})
        )
        if isinstance(message, dict):
            ranges = message.get("ranges", [])
            for r in ranges:
                if isinstance(r, dict):
                    entity = r.get("entity", {})
                    if isinstance(entity, dict) and entity.get("__typename") == "User":
                        name = entity.get("name", "")
                        if name and name not in tagged:
                            tagged.append(name)

    except Exception:
        pass
    return tagged


# =============================================================================
# Life Event
# =============================================================================

def extract_life_event(node: dict) -> tuple[str, str]:
    """Extract life event data from a post.
    
    Returns:
        Tuple of (life_event_text, life_event_type)
    """
    try:
        # Check header text
        header = _get_header_text(node)
        if header:
            life_event_keywords = [
                "got engaged", "got married", "started a new job",
                "moved to", "graduated from", "had a baby",
                "started a relationship", "ended a relationship",
                "lost a loved one", "got a new pet",
                "bought a house", "retired", "started school",
            ]
            for keyword in life_event_keywords:
                if keyword in header.lower():
                    return header.strip(), keyword

        # Structured life_event data
        life_event = _find_nested_value(node, "life_event")
        if isinstance(life_event, dict):
            title = life_event.get("title", {})
            text = title.get("text", "") if isinstance(title, dict) else str(title)
            event_type = life_event.get("life_event_type", "")
            return text, event_type

    except Exception:
        pass
    return "", ""


# =============================================================================
# Shared Post
# =============================================================================

def extract_shared_post_info(node: dict) -> tuple[bool, str, str, dict]:
    """Extract information about shared/reposted content.
    
    Returns:
        Tuple of (is_shared, shared_from_name, shared_from_url, shared_post_details)
        shared_post_details is a dict with full data of the attached/shared post.
    """
    shared_details = {}
    try:
        attached_story = node.get("attached_story")
        if attached_story and isinstance(attached_story, dict):
            # Debug: log what keys the attached_story has
            log.info(f"  🔗 attached_story keys: {list(attached_story.keys())}")
            cs = attached_story.get("comet_sections")
            if cs and isinstance(cs, dict):
                log.info(f"  🔗 comet_sections keys: {list(cs.keys())}")
                for k, v in cs.items():
                    if isinstance(v, dict):
                        log.info(f"  🔗 cs.{k} keys: {list(v.keys())[:15]}")
                        # Go one level deeper for story
                        story_inner = v.get("story")
                        if story_inner and isinstance(story_inner, dict):
                            log.info(f"  🔗 cs.{k}.story keys: {list(story_inner.keys())[:15]}")
            
            # ── AUTHOR ──
            shared_from_name = ""
            shared_from_url = ""
            
            # Path 1: top-level actors
            actors = attached_story.get("actors", [])
            if actors and len(actors) > 0:
                shared_from_name = actors[0].get("name", "")
                shared_from_url = actors[0].get("url", "")
            
            # Path 2: comet_sections.context_layout.story.comet_sections.actor_photo.story.actors
            if not shared_from_name:
                try:
                    actors = (
                        attached_story.get("comet_sections", {})
                        .get("context_layout", {}).get("story", {})
                        .get("comet_sections", {}).get("actor_photo", {})
                        .get("story", {}).get("actors", [])
                    )
                    if actors and len(actors) > 0:
                        shared_from_name = actors[0].get("name", "")
                        shared_from_url = actors[0].get("url", "")
                except Exception:
                    pass
            
            # Path 3: comet_sections.content.story.actors
            if not shared_from_name:
                try:
                    actors = (
                        attached_story.get("comet_sections", {})
                        .get("content", {}).get("story", {})
                        .get("actors", [])
                    )
                    if actors and len(actors) > 0:
                        shared_from_name = actors[0].get("name", "")
                        shared_from_url = actors[0].get("url", "")
                except Exception:
                    pass
            
            # Path 4: feedback.owning_profile
            if not shared_from_name:
                owning = attached_story.get("feedback", {}).get("owning_profile", {})
                if owning:
                    shared_from_name = owning.get("name", "")
                    shared_from_url = owning.get("url", "")
            
            # ── POST ID ──
            sp_id = attached_story.get("post_id", "")
            if not sp_id:
                sp_id = attached_story.get("id", "")
            if not sp_id:
                sp_id = _find_nested_value(attached_story, "post_id") or ""
            
            # ── PERMALINK ──
            sp_url = attached_story.get("permalink_url", "")
            if not sp_url:
                sp_url = extract_permalink(attached_story)
            
            # ── TEXT ──
            sp_text = ""
            # Path 1: comet_sections.content.story.message.text
            try:
                sp_text = (
                    attached_story.get("comet_sections", {})
                    .get("content", {}).get("story", {})
                    .get("message", {}).get("text", "")
                )
            except Exception:
                pass
            # Path 2: direct message
            if not sp_text:
                msg = attached_story.get("message")
                if isinstance(msg, dict):
                    sp_text = msg.get("text", "")
            # Path 3: comet_sections.message.story.message.text
            if not sp_text:
                try:
                    sp_text = (
                        attached_story.get("comet_sections", {})
                        .get("message", {}).get("story", {})
                        .get("message", {}).get("text", "")
                    )
                except Exception:
                    pass
            # Path 4: recursive search
            if not sp_text:
                msg = _find_nested_value(attached_story, "message")
                if isinstance(msg, dict):
                    sp_text = msg.get("text", "")
            
            # ── TYPE ──
            sp_type = ""
            atts = attached_story.get("attachments") or []
            if atts:
                for att in atts:
                    styles = att.get("styles") or {}
                    attachment = styles.get("attachment") or att
                    media = attachment.get("media")
                    if media and isinstance(media, dict):
                        sp_type = classify_media_type(media, attached_story)
                        break
                    # Check typename
                    att_type = attachment.get("__typename", "")
                    if "Photo" in att_type:
                        sp_type = "photo"
                        break
                    elif "Video" in att_type:
                        sp_type = "video"
                        break
                    elif "ExternalUrl" in att_type or "Share" in att_type:
                        sp_type = "link"
                        break
            if not sp_type:
                # Check if it's a video by looking for video fields
                if attached_story.get("is_live_streaming") is not None:
                    sp_type = "live_video"
                elif _find_nested_value(attached_story, "playable_url"):
                    sp_type = "video"
                elif sp_text:
                    sp_type = "status"
                else:
                    sp_type = "status"
            
            # ── DATE/TIME ──
            sp_timestamp = attached_story.get("creation_time", 0)
            if not sp_timestamp:
                sp_timestamp = _find_nested_value(attached_story, "creation_time") or 0
            sp_created_at = ""
            sp_date = ""
            sp_time = ""
            if sp_timestamp:
                try:
                    dt = datetime.fromtimestamp(sp_timestamp, tz=timezone.utc)
                    sp_created_at = dt.isoformat()
                    sp_date = dt.strftime("%Y-%m-%d")
                    sp_time = dt.strftime("%H:%M:%S")
                except Exception:
                    pass
            
            # ── ENGAGEMENT ──
            sp_reactions = extract_reaction_breakdown(attached_story)
            sp_comment_count = extract_comment_count(attached_story)
            sp_share_count = extract_share_count(attached_story)
            
            # ── MEDIA ──
            sp_media_items = []
            for att in atts:
                styles = att.get("styles") or {}
                attachment = styles.get("attachment") or att
                media = attachment.get("media")
                if media and isinstance(media, dict):
                    media_type = classify_media_type(media, attached_story)
                    if media_type == "photo":
                        img = (media.get("photo_image") or media.get("image") 
                               or media.get("comet_photo_attachment_resolution_renderer", {})
                               .get("image", {}) or {})
                        if img.get("uri"):
                            sp_media_items.append({
                                "type": "photo",
                                "url": img.get("uri", ""),
                                "width": img.get("width"),
                                "height": img.get("height"),
                            })
                    elif media_type in ("video", "reel", "live_video", "gif"):
                        vid_url = (media.get("playable_url_quality_hd") 
                                   or media.get("playable_url") or "")
                        thumb = (media.get("preferred_thumbnail", {})
                                 .get("image", {}).get("uri", ""))
                        sp_media_items.append({
                            "type": media_type,
                            "url": vid_url,
                            "thumbnail_url": thumb,
                        })
                
                # Subattachments (album)
                all_sub = attachment.get("all_subattachments", {}).get("nodes", [])
                for sub in all_sub:
                    media_node = sub.get("media") or {}
                    if not media_node:
                        continue
                    m_type = classify_media_type(media_node, attached_story)
                    if m_type == "photo":
                        img = (media_node.get("image") or media_node.get("photo_image") or {})
                        if img.get("uri"):
                            sp_media_items.append({
                                "type": "photo",
                                "url": img.get("uri", ""),
                            })
                    elif m_type in ("video", "reel", "live_video", "gif"):
                        vid_url = (media_node.get("playable_url_quality_hd") 
                                   or media_node.get("playable_url") or "")
                        sp_media_items.append({
                            "type": m_type,
                            "url": vid_url,
                        })
            
            sp_media_urls = ", ".join(m.get("url", "") for m in sp_media_items if m.get("url"))
            
            # ── LINKS ──
            sp_link_title = ""
            sp_link_domain = ""
            _, sp_link_title, _, sp_link_domain = extract_shared_urls(attached_story)
            
            # ── POLL ──
            sp_poll_question, sp_poll_options = extract_poll_data(attached_story)
            
            shared_details = {
                "shared_post_id": str(sp_id) if sp_id else "",
                "shared_post_url": sp_url or "",
                "shared_post_type": sp_type or "status",
                "shared_post_text": sp_text or "",
                "shared_post_date": sp_date or "",
                "shared_post_time": sp_time or "",
                "shared_post_created_at": sp_created_at or "",
                "shared_post_author_name": shared_from_name,
                "shared_post_author_url": shared_from_url,
                "shared_post_reaction_count": sp_reactions.get("total", 0),
                "shared_post_comment_count": sp_comment_count,
                "shared_post_share_count": sp_share_count,
                "shared_post_media_count": len(sp_media_items),
                "shared_post_media_urls": sp_media_urls,
                "shared_post_media": sp_media_items,
                "shared_post_link_title": sp_link_title or "",
                "shared_post_link_domain": sp_link_domain or "",
                "shared_post_poll_question": sp_poll_question or "",
                "shared_post_poll_options": " | ".join(sp_poll_options) if sp_poll_options else "",
            }
            
            log.info(f"  🔗 Shared post extracted: author='{shared_from_name}', "
                     f"type='{sp_type}', text_len={len(sp_text)}, media={len(sp_media_items)}")
            
            return True, shared_from_name, shared_from_url, shared_details
    except Exception as e:
        log.warning(f"⚠️ Error extracting shared post details: {e}")
    return False, "", "", shared_details


# =============================================================================
# Poll Data
# =============================================================================

def extract_poll_data(node: dict) -> tuple[str, list[str]]:
    """Extract poll question and options from a post.
    
    Returns:
        Tuple of (question_text, option_list)
    """
    try:
        attachments = node.get("attachments") or []
        for att in attachments:
            styles = att.get("styles") or {}
            attachment = styles.get("attachment") or {}
            att_typename = attachment.get("__typename", "")
            if "Poll" in att_typename:
                # Extract poll question
                question = attachment.get("question", {})
                question_text = question.get("text", "") if isinstance(question, dict) else str(question)

                # Extract options
                options = []
                option_nodes = attachment.get("options", [])
                for opt in option_nodes:
                    opt_text = ""
                    if isinstance(opt, dict):
                        opt_text = opt.get("text", "") or opt.get("name", "")
                        vote_count = opt.get("vote_count", 0)
                        if vote_count:
                            opt_text = f"{opt_text} ({vote_count} votes)"
                    if opt_text:
                        options.append(opt_text)

                return question_text, options

        # Alternate: poll in target
        for att in attachments:
            target = att.get("styles", {}).get("attachment", {}).get("target", {})
            if target.get("__typename") == "QuestionPoll":
                question_text = target.get("question_text", "")
                options = []
                for opt in target.get("options", []):
                    if isinstance(opt, dict):
                        options.append(opt.get("text", ""))
                return question_text, options

    except Exception:
        pass
    return "", []


# =============================================================================
# Event Data
# =============================================================================

def extract_event_data(node: dict) -> tuple[str, str]:
    """Extract event name and URL from a post.
    
    Returns:
        Tuple of (event_name, event_url)
    """
    try:
        attachments = node.get("attachments") or []
        for att in attachments:
            styles = att.get("styles") or {}
            attachment = styles.get("attachment") or {}
            target = attachment.get("target") or {}

            if target.get("__typename") == "Event":
                return target.get("name", ""), target.get("url", "")

            # Check media for event type
            media = attachment.get("media") or {}
            if media.get("__typename") == "Event":
                return media.get("name", ""), media.get("url", "")

    except Exception:
        pass
    return "", ""


# =============================================================================
# Media Type Classification
# =============================================================================

def classify_media_type(media_node: dict, story_node: dict = None) -> str:
    """Classify a media node's type.
    
    Returns: "photo", "video", "reel", "live_video", or "gif"
    """
    typename = media_node.get("__typename", "")

    if typename == "Photo":
        return "photo"
    elif typename == "Video":
        if media_node.get("is_live_streaming") or media_node.get("is_live_streaming_now"):
            return "live_video"
        if _is_reel(media_node, story_node or {}):
            return "reel"
        if _is_gif(media_node):
            return "gif"
        return "video"
    elif "reel" in typename.lower():
        return "reel"
    elif "gif" in typename.lower():
        return "gif"

    # Default based on available fields
    if media_node.get("playable_url") or media_node.get("playable_url_quality_hd"):
        return "video"
    if media_node.get("photo_image") or media_node.get("image"):
        return "photo"

    return "photo"


# =============================================================================
# Source Name
# =============================================================================

def extract_source_name(node: dict, target_type: str) -> str:
    """Extract the page/group/profile name from the first post."""
    if target_type == "group":
        return _extract_group_name(node)
    else:
        return _extract_page_name(node)


def _extract_page_name(node: dict) -> str:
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
    try:
        context_layout = node.get("comet_sections", {}).get("context_layout", {})
        story = context_layout.get("story", {})
        title_section = story.get("comet_sections", {}).get("title", {})
        title_story = title_section.get("story", {})
        to_obj = title_story.get("to", {})
        if to_obj.get("__typename") == "Group":
            return to_obj.get("name", "")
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
    """Parse a Facebook URL to determine target type and ID."""
    url = url.strip().rstrip("/")
    url = url.replace("https://web.facebook.com", "https://www.facebook.com")
    url = url.replace("http://", "https://")
    if not url.startswith("https://"):
        url = "https://www.facebook.com/" + url

    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    query = parse_qs(parsed.query)

    group_match = re.match(r"groups/([^/]+)", path)
    if group_match:
        group_id = group_match.group(1)
        return "group", group_id, f"https://www.facebook.com/groups/{group_id}"

    if "profile.php" in path and "id" in query:
        user_id = query["id"][0]
        return "profile", user_id, f"https://www.facebook.com/profile.php?id={user_id}"

    path = re.sub(r"/(posts|about|photos|videos|events|reviews)/?$", "", path)
    if path and "/" not in path:
        return "page", path, f"https://www.facebook.com/{path}"

    identifier = path.split("/")[0] if path else ""
    return "page", identifier, f"https://www.facebook.com/{identifier}"


# =============================================================================
# Cookie Parsing
# =============================================================================

def parse_cookies(cookie_str: str) -> dict:
    """Parse cookies from ANY format into a simple {name: value} dictionary.
    
    Supports:
    1. Netscape HTTP Cookie File format (tab-separated, from browser extensions)
    2. JSON array format (from Cookie Editor / cookie exporter extensions)
    3. JSON object format ({"name": "value"})
    4. Header string format (name=value; name=value)
    """
    if not cookie_str:
        return {}
    cookie_str = cookie_str.strip()

    # --- Format 1: JSON array from cookie exporter extensions ---
    # [{"domain":".facebook.com","name":"datr","value":"abc123"}, ...]
    if cookie_str.startswith("["):
        try:
            cookie_list = json.loads(cookie_str)
            cookies = {}
            for item in cookie_list:
                if isinstance(item, dict) and "name" in item and "value" in item:
                    # Only include facebook.com cookies
                    domain = item.get("domain", "")
                    if "facebook.com" in domain or not domain:
                        cookies[item["name"]] = item["value"]
            if cookies:
                log.info(f"🍪 Parsed {len(cookies)} cookies from JSON array format")
                return cookies
        except json.JSONDecodeError:
            pass

    # --- Format 2: JSON object ---
    # {"c_user": "123", "xs": "abc"}
    if cookie_str.startswith("{"):
        try:
            cookies = json.loads(cookie_str)
            if isinstance(cookies, dict):
                log.info(f"🍪 Parsed {len(cookies)} cookies from JSON object format")
                return cookies
        except json.JSONDecodeError:
            pass

    # --- Format 3: Netscape HTTP Cookie File ---
    # .facebook.com\tTRUE\t/\tTRUE\t1814781900\tdatr\tzAccakdve75Q5nFvBLD_qM43
    if "\t" in cookie_str and (".facebook.com" in cookie_str or "# Netscape" in cookie_str or "# HTTP Cookie" in cookie_str):
        cookies = {}
        for line in cookie_str.split("\n"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                domain = parts[0]
                name = parts[5]
                value = parts[6]
                if "facebook.com" in domain:
                    cookies[name] = value
        if cookies:
            log.info(f"🍪 Parsed {len(cookies)} cookies from Netscape format")
            return cookies

    # --- Format 4: Header string (key=value; key=value) ---
    cookies = {}
    for pair in cookie_str.split(";"):
        pair = pair.strip()
        if "=" in pair:
            key, _, value = pair.partition("=")
            cookies[key.strip()] = value.strip()
    if cookies:
        log.info(f"🍪 Parsed {len(cookies)} cookies from header string format")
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
