"""Media handler for downloading photos, videos, reels, live videos, and GIFs.

Handles:
- Single photo/video extraction
- Album photo extraction (up to 4 from subattachments)
- Extended album traversal (5+ photos via CometPhotoRootContentQuery)
- Video/reel/live video URL extraction
- GIF detection
- Media type classification
"""

from __future__ import annotations

import logging
from typing import Optional

from .constants import (
    DOC_IDS,
    FRIENDLY_NAMES,
    MAX_IMAGES_PER_POST,
)
from .models import MediaItem
from .response_parser import classify_media_type

log = logging.getLogger(__name__)


class MediaHandler:
    """Extracts and downloads ALL media from Facebook posts."""

    def __init__(self, graphql_engine, rate_limiter=None, download_media: bool = True):
        self.engine = graphql_engine
        self.rate_limiter = rate_limiter
        self.download_media = download_media
        self._total_photos = 0
        self._total_videos = 0
        self._total_reels = 0
        self._total_live_videos = 0
        self._total_gifs = 0

    async def extract_media(self, node: dict, post_id: str) -> list[MediaItem]:
        """Extract all media (photos, videos, reels, live videos, GIFs) from a post."""
        media_items = []
        last_media_id = None
        photo_count = 0

        attachments = node.get("attachments") or []
        for att in attachments:
            styles = att.get("styles") or {}
            attachment = styles.get("attachment") or {}

            # --- Single media attachment ---
            single_media = attachment.get("media")
            if single_media and isinstance(single_media, dict):
                media_type = classify_media_type(single_media, node)

                if media_type == "photo":
                    # Photo with photo_image or image key
                    img_data = single_media.get("photo_image") or single_media.get("image") or {}
                    if img_data:
                        photo_count += 1
                        last_media_id = single_media.get("id")
                        item = MediaItem(
                            media_id=last_media_id or "",
                            type="photo",
                            url=img_data.get("uri", ""),
                            width=img_data.get("width"),
                            height=img_data.get("height"),
                            accessibility_caption=single_media.get("accessibility_caption", ""),
                        )
                        media_items.append(item)
                        self._total_photos += 1

                elif media_type in ("video", "reel", "live_video", "gif"):
                    # Video / Reel / Live Video / GIF
                    playable_url = (
                        single_media.get("playable_url_quality_hd")
                        or single_media.get("playable_url")
                        or ""
                    )
                    thumbnail = single_media.get("preferred_thumbnail", {}).get("image", {}).get("uri", "")
                    if not thumbnail:
                        thumbnail = single_media.get("thumbnailImage", {}).get("uri", "")

                    duration = single_media.get("playable_duration_in_ms")
                    if duration:
                        duration = duration / 1000.0  # Convert to seconds

                    view_count = None
                    play_count = single_media.get("play_count")
                    if play_count:
                        view_count = play_count

                    item = MediaItem(
                        media_id=single_media.get("id", ""),
                        type=media_type,
                        url=playable_url,
                        thumbnail_url=thumbnail,
                        width=single_media.get("width"),
                        height=single_media.get("height"),
                        accessibility_caption=single_media.get("accessibility_caption", ""),
                        video_transcript=single_media.get("captions_url", "") or single_media.get("transcript", ""),
                        duration_seconds=duration,
                        view_count=view_count,
                    )
                    media_items.append(item)
                    self._increment_counter(media_type)

            # --- Album (multiple photos/videos) ---
            all_sub = attachment.get("all_subattachments", {}).get("nodes", [])
            for sub in all_sub:
                media_node = sub.get("media") or {}
                if not media_node:
                    continue

                media_type = classify_media_type(media_node, node)

                if media_type == "photo":
                    img_data = media_node.get("image") or media_node.get("photo_image") or {}
                    if img_data:
                        photo_count += 1
                        last_media_id = media_node.get("id")
                        item = MediaItem(
                            media_id=last_media_id or "",
                            type="photo",
                            url=img_data.get("uri", ""),
                            width=img_data.get("width"),
                            height=img_data.get("height"),
                            accessibility_caption=media_node.get("accessibility_caption", ""),
                        )
                        media_items.append(item)
                        self._total_photos += 1

                elif media_type in ("video", "reel", "live_video", "gif"):
                    playable_url = (
                        media_node.get("playable_url_quality_hd")
                        or media_node.get("playable_url")
                        or ""
                    )
                    item = MediaItem(
                        media_id=media_node.get("id", ""),
                        type=media_type,
                        url=playable_url,
                        accessibility_caption=media_node.get("accessibility_caption", ""),
                        video_transcript=media_node.get("captions_url", "") or media_node.get("transcript", ""),
                    )
                    media_items.append(item)
                    self._increment_counter(media_type)

        # --- Extended album traversal (5+ photos) ---
        if photo_count >= 5 and last_media_id:
            remaining = await self._fetch_remaining_images(
                last_media_id, post_id, photo_count
            )
            media_items.extend(remaining)

        if media_items:
            type_counts = {}
            for m in media_items:
                type_counts[m.type] = type_counts.get(m.type, 0) + 1
            counts_str = ", ".join(f"{v} {k}{'s' if v > 1 else ''}" for k, v in type_counts.items())
            log.info(f"  📎 Media: {counts_str}")

        return media_items

    def _increment_counter(self, media_type: str) -> None:
        if media_type == "video":
            self._total_videos += 1
        elif media_type == "reel":
            self._total_reels += 1
        elif media_type == "live_video":
            self._total_live_videos += 1
        elif media_type == "gif":
            self._total_gifs += 1

    async def _fetch_remaining_images(
        self, last_media_id: str, post_id: str, current_count: int
    ) -> list[MediaItem]:
        """Fetch remaining album photos using CometPhotoRootContentQuery linked-list traversal."""
        log.info(f"  🔄 Fetching remaining album images after #{current_count}...")

        remaining = []
        current_node = last_media_id
        visited = set()
        image_index = current_count

        while (
            current_node
            and current_node not in visited
            and image_index < MAX_IMAGES_PER_POST
        ):
            visited.add(current_node)

            variables = {
                "isMediaset": True,
                "renderLocation": "comet_media_viewer",
                "nodeID": current_node,
                "mediasetToken": f"pcb.{post_id}",
                "scale": 2,
                "feedLocation": "COMET_MEDIA_VIEWER",
                "feedbackSource": 65,
                "focusCommentID": None,
                "privacySelectorRenderLocation": "COMET_MEDIA_VIEWER",
                "useDefaultActor": False,
                "shouldShowComments": True,
            }

            try:
                data_blocks = await self.engine.request(
                    doc_id=DOC_IDS["PHOTO_VIEWER"],
                    variables=variables,
                    friendly_name=FRIENDLY_NAMES["PHOTO_VIEWER"],
                )

                if not data_blocks:
                    break

                image_url = None
                next_node = None

                for block in data_blocks:
                    if "currMedia" in block:
                        image_url = block["currMedia"].get("image", {}).get("uri")
                    if (
                        "nextMediaAfterNodeId" in block
                        and block["nextMediaAfterNodeId"]
                    ):
                        node_id = block["nextMediaAfterNodeId"].get("id")
                        if node_id:
                            next_node = node_id

                if image_url:
                    image_index += 1
                    item = MediaItem(
                        media_id=current_node,
                        type="photo",
                        url=image_url,
                    )
                    remaining.append(item)
                    self._total_photos += 1

                if next_node:
                    current_node = next_node
                    if self.rate_limiter:
                        await self.rate_limiter.media_delay()
                else:
                    break

            except Exception as e:
                log.warning(f"  ⚠️ Error fetching album image: {e}")
                break

        if remaining:
            log.info(f"  ✅ Fetched {len(remaining)} additional album images")

        return remaining

    def get_stats(self) -> dict:
        return {
            "total_photos": self._total_photos,
            "total_videos": self._total_videos,
            "total_reels": self._total_reels,
            "total_live_videos": self._total_live_videos,
            "total_gifs": self._total_gifs,
            "total_media": (
                self._total_photos + self._total_videos +
                self._total_reels + self._total_live_videos + self._total_gifs
            ),
        }
