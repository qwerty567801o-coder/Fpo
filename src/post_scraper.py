"""Post scraper — main orchestrator for fetching Facebook posts.

Supports pages, groups, and profiles (including private ones).
Uses cursor-based GraphQL pagination for unlimited scraping.
Integrates rate limiter, media handler, and comment scraper.
"""

from __future__ import annotations

import logging
from typing import Optional

from .constants import (
    DOC_IDS,
    FRIENDLY_NAMES,
    FEED_LOCATIONS,
    MAX_EMPTY_RETRIES,
    TargetType,
)
from .models import PostData, AuthorInfo, ReactionBreakdown, MediaItem
from .graphql_engine import GraphQLEngine
from .media_handler import MediaHandler
from .comment_scraper import CommentScraper
from .rate_limiter import RateLimiter
from .response_parser import (
    extract_story_nodes,
    extract_post_text,
    extract_post_id,
    extract_feedback_id,
    extract_creation_time,
    extract_author_info,
    extract_permalink,
    extract_comment_count,
    extract_reaction_count,
    extract_share_count,
    extract_reaction_breakdown,
    extract_source_name,
    is_reel_or_video_post,
)

log = logging.getLogger(__name__)


class PostScraper:
    """Main scraper that fetches posts from pages, groups, and profiles.
    
    Works with:
    - Public pages (facebook.com/pagename)
    - Private groups (facebook.com/groups/ID) — if cookies have access
    - Private profiles (facebook.com/profile.php?id=XXX) — if cookies have access
    """

    def __init__(
        self,
        graphql_engine: GraphQLEngine,
        rate_limiter: RateLimiter,
        target_type: str,
        entity_id: str,
        include_comments: bool = False,
        include_media: bool = True,
        skip_reels: bool = True,
    ):
        self.engine = graphql_engine
        self.rate_limiter = rate_limiter
        self.target_type = target_type
        self.entity_id = entity_id
        self.include_comments = include_comments
        self.include_media = include_media
        self.skip_reels = skip_reels

        # Sub-scrapers
        self.media_handler = MediaHandler(
            graphql_engine=graphql_engine,
            rate_limiter=rate_limiter,
            download_media=include_media,
        )
        self.comment_scraper = CommentScraper(
            graphql_engine=graphql_engine,
            rate_limiter=rate_limiter,
        ) if include_comments else None

        # State
        self._source_name = ""
        self._seen_post_ids: set[str] = set()
        self._total_scraped = 0
        self._total_skipped = 0

    def _get_doc_id(self) -> str:
        """Get the appropriate GraphQL doc_id for the target type."""
        if self.target_type == TargetType.GROUP:
            return DOC_IDS["GROUP_FEED"]
        else:
            # Pages and profiles use the same timeline query
            return DOC_IDS["PROFILE_TIMELINE"]

    def _get_friendly_name(self) -> str:
        """Get the GraphQL friendly name for the target type."""
        if self.target_type == TargetType.GROUP:
            return FRIENDLY_NAMES["GROUP_FEED"]
        else:
            return FRIENDLY_NAMES["PROFILE_TIMELINE"]

    def _build_variables(self, cursor: Optional[str] = None) -> dict:
        """Build GraphQL query variables for the target type."""
        if self.target_type == TargetType.GROUP:
            return {
                "count": 3,
                "cursor": cursor,
                "feedLocation": "GROUP",
                "feedType": "DISCUSSION",
                "feedbackSource": 0,
                "filterTopicId": None,
                "focusCommentID": None,
                "privacySelectorRenderLocation": "COMET_STREAM",
                "renderLocation": "group",
                "scale": 2,
                "stream_initial_count": 1,
                "useDefaultActor": False,
                "id": self.entity_id,
            }
        else:
            # Pages and profiles
            return {
                "count": 3,
                "cursor": cursor,
                "id": self.entity_id,
                "feedLocation": "TIMELINE",
                "renderLocation": "timeline",
                "scale": 2,
                "useDefaultActor": False,
            }

    async def scrape(
        self,
        max_posts: int = 0,
        on_post_scraped=None,
    ) -> list[PostData]:
        """Scrape posts with unlimited pagination.
        
        Args:
            max_posts: Maximum posts to scrape (0 = unlimited)
            on_post_scraped: Async callback called after each post is scraped.
                Receives (post: PostData, total_so_far: int, max_posts: int).
                
        Returns:
            List of all scraped PostData objects
        """
        all_posts = []
        cursor = None
        page_num = 0
        
        doc_id = self._get_doc_id()
        friendly_name = self._get_friendly_name()
        
        limit_str = str(max_posts) if max_posts > 0 else "unlimited"
        log.info(
            f"\n{'='*60}\n"
            f"🚀 Starting scrape: {self.target_type} ({self.entity_id})\n"
            f"   Target: {limit_str} posts\n"
            f"   Comments: {'yes' if self.include_comments else 'no'}\n"
            f"   Media: {'yes' if self.include_media else 'no'}\n"
            f"   Skip reels: {'yes' if self.skip_reels else 'no'}\n"
            f"{'='*60}"
        )

        while True:
            # Check limit
            if max_posts > 0 and len(all_posts) >= max_posts:
                log.info(f"✅ Reached target of {max_posts} posts. Stopping.")
                break

            page_num += 1
            log.info(f"\n📄 Fetching page {page_num}...")

            variables = self._build_variables(cursor)

            # Retry loop for empty responses
            data = []
            for empty_attempt in range(MAX_EMPTY_RETRIES):
                data = await self.engine.request(
                    doc_id=doc_id,
                    variables=variables,
                    friendly_name=friendly_name,
                )
                if data:
                    break
                log.warning(
                    f"  ⚠️ Empty response (attempt {empty_attempt + 1}/{MAX_EMPTY_RETRIES})"
                )
                import asyncio
                await asyncio.sleep(2)

            if not data:
                log.warning("❌ No data after retries. Stopping pagination.")
                break

            # Extract Story nodes and cursor
            story_nodes, next_cursor = extract_story_nodes(data)
            log.info(f"  Found {len(story_nodes)} posts on page {page_num}")

            if not story_nodes:
                log.info("  No story nodes found. Stopping.")
                break

            # Process each story
            for node in story_nodes:
                # Check limit
                if max_posts > 0 and len(all_posts) >= max_posts:
                    break

                post_id = extract_post_id(node)
                if not post_id:
                    continue

                # Deduplicate
                if post_id in self._seen_post_ids:
                    continue
                self._seen_post_ids.add(post_id)

                # Skip reels/videos if configured
                if self.skip_reels and is_reel_or_video_post(node):
                    self._total_skipped += 1
                    log.info(f"  ⏭️  Skipping reel/video: {post_id}")
                    continue

                # Extract source name from first post
                if not self._source_name:
                    self._source_name = extract_source_name(node, self.target_type)
                    if self._source_name:
                        log.info(f"📂 Source: {self._source_name}")

                # Build PostData
                post = await self._extract_post(node, post_id)
                all_posts.append(post)
                self._total_scraped += 1

                log.info(
                    f"  ✅ Post #{self._total_scraped}: {post_id} "
                    f"({post.comment_count} comments, "
                    f"{post.reaction_count} reactions, "
                    f"{post.photo_count} photos)"
                )

                # Callback
                if on_post_scraped:
                    await on_post_scraped(post, len(all_posts), max_posts)

                # Rate limiter — random cooldown
                await self.rate_limiter.on_post_scraped()

            # Pagination
            if not next_cursor:
                log.info("🏁 No more pages (no cursor). Pagination complete.")
                break

            cursor = next_cursor
            await self.rate_limiter.pagination_delay()

        log.info(
            f"\n{'='*60}\n"
            f"🏁 Scraping complete!\n"
            f"   Total scraped: {self._total_scraped}\n"
            f"   Total skipped: {self._total_skipped}\n"
            f"   Source: {self._source_name}\n"
            f"{'='*60}"
        )

        return all_posts

    async def _extract_post(self, node: dict, post_id: str) -> PostData:
        """Extract all data from a Story node into a PostData object."""
        # Basic fields
        text = extract_post_text(node)
        feedback_id = extract_feedback_id(node)
        timestamp, created_at = extract_creation_time(node)
        author_info = extract_author_info(node)
        permalink = extract_permalink(node)
        comment_count = extract_comment_count(node)
        share_count = extract_share_count(node)
        reaction_breakdown = extract_reaction_breakdown(node)

        # Build post
        post = PostData(
            post_id=post_id,
            feedback_id=feedback_id,
            post_url=permalink,
            author=AuthorInfo(
                name=author_info["name"],
                profile_url=author_info["profile_url"],
                user_id=author_info["user_id"],
            ),
            text=text,
            created_at=created_at,
            created_timestamp=timestamp,
            reactions=ReactionBreakdown(
                total=reaction_breakdown["total"],
                like=reaction_breakdown["like"],
                love=reaction_breakdown["love"],
                haha=reaction_breakdown["haha"],
                wow=reaction_breakdown["wow"],
                sad=reaction_breakdown["sad"],
                angry=reaction_breakdown["angry"],
                care=reaction_breakdown["care"],
            ),
            comment_count=comment_count,
            share_count=share_count,
            source_type=self.target_type,
            source_name=self._source_name,
        )

        # Extract media
        if self.include_media:
            post.media = await self.media_handler.extract_media(node, post_id)

        # Fetch comments
        if self.include_comments and feedback_id:
            post.comments = await self.comment_scraper.fetch_comments(feedback_id)

        return post

    def get_source_name(self) -> str:
        """Get the detected source name."""
        return self._source_name

    def get_stats(self) -> dict:
        """Return scraper statistics."""
        stats = {
            "total_scraped": self._total_scraped,
            "total_skipped": self._total_skipped,
            "source_name": self._source_name,
            "target_type": self.target_type,
            "rate_limiter": self.rate_limiter.get_stats(),
            "media": self.media_handler.get_stats(),
        }
        if self.comment_scraper:
            stats["comments"] = self.comment_scraper.get_stats()
        return stats
