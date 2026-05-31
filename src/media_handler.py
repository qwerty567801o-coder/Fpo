"""Media handler for downloading photos and traversing albums.

Handles:
- Single photo extraction
- Album photo extraction (up to 4 from subattachments)
- Extended album traversal (5+ photos via CometPhotoRootContentQuery)
- Video URL extraction
- High-resolution image download to Apify key-value store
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

log = logging.getLogger(__name__)


class MediaHandler:
    """Extracts and downloads media from Facebook posts."""

    def __init__(self, graphql_engine, rate_limiter=None, download_media: bool = True):
        self.engine = graphql_engine
        self.rate_limiter = rate_limiter
        self.download_media = download_media
        self._total_photos = 0
        self._total_videos = 0

    async def extract_media(self, node: dict, post_id: str) -> list[MediaItem]:
        """Extract all media (photos + videos) from a post node.
        
        Handles:
        1. Single photo attachments
        2. Album photos (from all_subattachments, up to 4 inline)
        3. Extended albums (5+ photos via linked-list GraphQL traversal)
        4. Video attachments
        """
        media_items = []
        last_media_id = None
        photo_count = 0

        attachments = node.get("attachments") or []
        for att in attachments:
            styles = att.get("styles") or {}
            attachment = styles.get("attachment") or {}

            # --- Single photo ---
            single_media = attachment.get("media")
            if single_media:
                # Photo with photo_image key
                if "photo_image" in single_media:
                    photo_count += 1
                    last_media_id = single_media.get("id")
                    item = MediaItem(
                        media_id=last_media_id or "",
                        type="photo",
                        url=single_media["photo_image"].get("uri", ""),
                        width=single_media["photo_image"].get("width"),
                        height=single_media["photo_image"].get("height"),
                    )
                    media_items.append(item)
                    self._total_photos += 1

                # Photo with image key
                elif "image" in single_media:
                    photo_count += 1
                    last_media_id = single_media.get("id")
                    item = MediaItem(
                        media_id=last_media_id or "",
                        type="photo",
                        url=single_media["image"].get("uri", ""),
                        width=single_media["image"].get("width"),
                        height=single_media["image"].get("height"),
                    )
                    media_items.append(item)
                    self._total_photos += 1

                # Video
                if single_media.get("__typename") == "Video":
                    item = MediaItem(
                        media_id=single_media.get("id", ""),
                        type="video",
                        url=single_media.get("playable_url", ""),
                    )
                    media_items.append(item)
                    self._total_videos += 1

            # --- Album (multiple photos/videos) ---
            all_sub = attachment.get("all_subattachments", {}).get("nodes", [])
            for sub in all_sub:
                media_node = sub.get("media") or {}

                if "image" in media_node:
                    photo_count += 1
                    last_media_id = media_node.get("id")
                    item = MediaItem(
                        media_id=last_media_id or "",
                        type="photo",
                        url=media_node["image"].get("uri", ""),
                        width=media_node["image"].get("width"),
                        height=media_node["image"].get("height"),
                        accessibility_caption=media_node.get("accessibility_caption", ""),
                    )
                    media_items.append(item)
                    self._total_photos += 1

                if media_node.get("__typename") == "Video":
                    item = MediaItem(
                        media_id=media_node.get("id", ""),
                        type="video",
                        url=media_node.get("playable_url", ""),
                    )
                    media_items.append(item)
                    self._total_videos += 1

        # --- Extended album traversal (5+ photos) ---
        if photo_count >= 5 and last_media_id:
            remaining = await self._fetch_remaining_images(
                last_media_id, post_id, photo_count
            )
            media_items.extend(remaining)

        if media_items:
            photos = sum(1 for m in media_items if m.type == "photo")
            videos = sum(1 for m in media_items if m.type == "video")
            log.info(f"  📎 Media: {photos} photos, {videos} videos")

        return media_items

    async def _fetch_remaining_images(
        self, last_media_id: str, post_id: str, current_count: int
    ) -> list[MediaItem]:
        """Fetch remaining album photos using CometPhotoRootContentQuery.
        
        Facebook only returns 4-5 photos inline in the feed response.
        For albums with more photos, we traverse a linked list using
        nextMediaAfterNodeId to get each subsequent photo.
        """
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

                # Extract current image URL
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
        """Return media handler statistics."""
        return {
            "total_photos_extracted": self._total_photos,
            "total_videos_extracted": self._total_videos,
        }
