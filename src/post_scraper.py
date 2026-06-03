"""Post scraper — main orchestrator for fetching Facebook posts.

Supports pages, groups, and profiles (including private ones).
Uses cursor-based GraphQL pagination for unlimited scraping.
Extracts ALL post data: type, audience, media, URLs, feeling/activity,
location, tagged people, life events, polls, events, shared posts.
"""

from __future__ import annotations

import logging
from datetime import datetime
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
    detect_post_type,
    extract_audience,
    extract_shared_urls,
    extract_feeling_activity,
    extract_location,
    extract_tagged_people,
    extract_life_event,
    extract_shared_post_info,
    extract_poll_data,
    extract_event_data,
)

log = logging.getLogger(__name__)


class PostScraper:
    """Main scraper that fetches ALL posts from pages, groups, and profiles."""

    def __init__(
        self,
        graphql_engine: GraphQLEngine,
        rate_limiter: RateLimiter,
        target_type: str,
        entity_id: str,
        include_comments: bool = False,
        include_media: bool = True,
        start_date: str = "",
        end_date: str = "",
        ai_analyzer=None,
    ):
        self.engine = graphql_engine
        self.rate_limiter = rate_limiter
        self.target_type = target_type
        self.entity_id = entity_id
        self.include_comments = include_comments
        self.include_media = include_media
        self.ai_analyzer = ai_analyzer

        # Date filter (parsed to timestamps for fast comparison)
        self._start_ts = 0
        self._end_ts = 0
        if start_date:
            try:
                self._start_ts = int(datetime.strptime(start_date, "%Y-%m-%d").timestamp())
                log.info(f"📅 Start date filter: {start_date}")
            except ValueError:
                log.warning(f"⚠️ Invalid startDate format: {start_date} (expected YYYY-MM-DD)")
        if end_date:
            try:
                # End of the end_date day (23:59:59)
                self._end_ts = int(datetime.strptime(end_date, "%Y-%m-%d").timestamp()) + 86399
                log.info(f"📅 End date filter: {end_date}")
            except ValueError:
                log.warning(f"⚠️ Invalid endDate format: {end_date} (expected YYYY-MM-DD)")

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
        self._date_skipped = 0

    def _get_doc_id(self) -> str:
        if self.target_type == TargetType.GROUP:
            return DOC_IDS["GROUP_FEED"]
        else:
            return DOC_IDS["PROFILE_TIMELINE"]

    def _get_friendly_name(self) -> str:
        if self.target_type == TargetType.GROUP:
            return FRIENDLY_NAMES["GROUP_FEED"]
        else:
            return FRIENDLY_NAMES["PROFILE_TIMELINE"]

    def _build_variables(self, cursor: Optional[str] = None) -> dict:
        if self.target_type == TargetType.GROUP:
            variables = {
                "count": 10,
                "cursor": cursor,
                "feedLocation": "GROUP",
                "feedType": "DISCUSSION",
                "feedbackSource": 0,
                "filterTopicId": None,
                "focusCommentID": None,
                "privacySelectorRenderLocation": "COMET_STREAM",
                "renderLocation": "group",
                "scale": 2,
                "stream_initial_count": 10,
                "useDefaultActor": False,
                "id": self.entity_id,
            }
        else:
            variables = {
                "count": 10,
                "cursor": cursor,
                "id": self.entity_id,
                "feedLocation": "TIMELINE",
                "renderLocation": "timeline",
                "scale": 2,
                "stream_initial_count": 10,
                "useDefaultActor": False,
            }
            # Pass beforeTime to Facebook's API so it returns posts
            # before our end date (server-side filtering, like the extension does)
            if self._end_ts:
                variables["beforeTime"] = self._end_ts
        return variables

    async def scrape(
        self,
        max_posts: int = 0,
        on_post_scraped=None,
    ) -> list[PostData]:
        """Scrape ALL posts with unlimited pagination."""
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
            f"   Scraping ALL post types (photos, videos, reels, live, links, polls, etc.)\n"
            f"{'='*60}"
        )

        while True:
            if max_posts > 0 and len(all_posts) >= max_posts:
                log.info(f"✅ Reached target of {max_posts} posts. Stopping.")
                break

            page_num += 1
            log.info(f"\n📄 Fetching page {page_num}...")

            variables = self._build_variables(cursor)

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

            story_nodes, next_cursor = extract_story_nodes(data)
            log.info(f"  Found {len(story_nodes)} posts on page {page_num}")
            log.info(f"  Next cursor: {'yes' if next_cursor else 'no'}")

            if not next_cursor and page_num == 1:
                log.info(f"  📝 DEBUG: {len(data)} data blocks received")
                for bi, block in enumerate(data):
                    keys = list(block.keys()) if isinstance(block, dict) else "not-a-dict"
                    log.info(f"  📝 Block {bi}: keys={keys}")
                    if isinstance(block, dict) and "node" in block:
                        node_keys = list(block["node"].keys()) if isinstance(block["node"], dict) else "not-a-dict"
                        log.info(f"  📝 Block {bi}.node: keys={node_keys}")

            if not story_nodes:
                log.info("  No story nodes found. Stopping.")
                break

            for node in story_nodes:
                if max_posts > 0 and len(all_posts) >= max_posts:
                    break

                post_id = extract_post_id(node)
                if not post_id:
                    import uuid
                    post_id = f"UNKNOWN_{uuid.uuid4().hex[:12]}"
                    log.debug(f"  ⚠️ Could not extract post_id — generated fallback ID: {post_id}")

                if post_id in self._seen_post_ids:
                    continue
                self._seen_post_ids.add(post_id)

                # Date filter: check if post is within range
                timestamp = extract_creation_time(node)[0]
                if timestamp:
                    # Skip posts NEWER than end_date
                    if self._end_ts and timestamp > self._end_ts:
                        self._date_skipped += 1
                        log.debug(f"  ⏭️ Skipping post {post_id} (newer than endDate)")
                        continue
                    # Stop pagination if post is OLDER than start_date
                    if self._start_ts and timestamp < self._start_ts:
                        self._date_skipped += 1
                        log.info(f"  📅 Post {post_id} is older than startDate. Stopping.")
                        # Signal to break outer loop too
                        next_cursor = None
                        break

                if not self._source_name:
                    self._source_name = extract_source_name(node, self.target_type)
                    if self._source_name:
                        log.info(f"📂 Source: {self._source_name}")

                post = await self._extract_post(node, post_id)

                # Generate unique post code
                post.post_code = f"POST_{self._total_scraped + 1:03d}_{post_id}"

                # AI analysis (optional)
                if self.ai_analyzer and post.media:
                    ai_captions = []
                    for media_item in post.media:
                        img_url = media_item.url or media_item.thumbnail_url
                        if img_url:
                            try:
                                if media_item.type in ("photo", "gif"):
                                    caption = await self.ai_analyzer.analyze_image(img_url)
                                else:
                                    # For videos/reels/live, analyze thumbnail
                                    thumb = media_item.thumbnail_url or img_url
                                    caption = await self.ai_analyzer.analyze_video_thumbnail(thumb)
                                if caption:
                                    media_item.ai_caption = caption
                                    ai_captions.append(caption)
                            except Exception as e:
                                log.warning(f"  ⚠️ AI analysis failed for {media_item.media_id}: {e}")
                    if ai_captions:
                        post.ai_analysis = " | ".join(ai_captions)

                all_posts.append(post)
                self._total_scraped += 1

                log.info(
                    f"  ✅ Post #{self._total_scraped}: {post_id} "
                    f"[{post.post_type}] "
                    f"({post.media_count} media, "
                    f"{post.comment_count} comments, "
                    f"{post.reaction_count} reactions)"
                )

                if on_post_scraped:
                    await on_post_scraped(post, len(all_posts), max_posts)

                await self.rate_limiter.on_post_scraped()

            if not next_cursor:
                log.info("🏁 No more pages (no cursor). Pagination complete.")
                break

            cursor = next_cursor
            await self.rate_limiter.pagination_delay()

        log.info(
            f"\n{'='*60}\n"
            f"🏁 Scraping complete!\n"
            f"   Total scraped: {self._total_scraped}\n"
            f"   Source: {self._source_name}\n"
            f"{'='*60}"
        )

        return all_posts

    async def _extract_post(self, node: dict, post_id: str) -> PostData:
        """Extract ALL data from a Story node into a PostData object."""
        # Basic fields
        text = extract_post_text(node)
        feedback_id = extract_feedback_id(node)
        timestamp, created_at, date_posted, time_posted = extract_creation_time(node)
        author_info = extract_author_info(node)
        permalink = extract_permalink(node)
        comment_count = extract_comment_count(node)
        share_count = extract_share_count(node)
        reaction_breakdown = extract_reaction_breakdown(node)

        # Post type detection
        post_type = detect_post_type(node)

        # Audience / privacy
        audience = extract_audience(node)

        # URLs / links / articles
        shared_urls, link_title, link_description, link_domain = extract_shared_urls(node)

        # Feeling / activity
        feeling_activity = extract_feeling_activity(node)

        # Location / check-in
        location, location_address = extract_location(node)

        # Tagged people
        tagged_people = extract_tagged_people(node)

        # Life event
        life_event, life_event_type = extract_life_event(node)

        # Shared post info (full details)
        is_shared, shared_from_name, shared_from_url, shared_details = extract_shared_post_info(node)

        # Poll data
        poll_question, poll_options = extract_poll_data(node)

        # Event data
        event_name, event_url = extract_event_data(node)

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
            date_posted=date_posted,
            time_posted=time_posted,
            post_type=post_type,
            audience=audience,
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
            shared_urls=shared_urls,
            link_title=link_title,
            link_description=link_description,
            link_domain=link_domain,
            feeling_activity=feeling_activity,
            location=location,
            location_address=location_address,
            tagged_people=tagged_people,
            life_event=life_event,
            life_event_type=life_event_type,
            is_shared_post=is_shared,
            shared_from_name=shared_from_name,
            shared_from_url=shared_from_url,
            poll_question=poll_question,
            poll_options=poll_options,
            event_name=event_name,
            event_url=event_url,
            source_type=self.target_type,
            source_name=self._source_name,
        )

        # ── SHARED POST: fetch full data by visiting the shared post URL ──
        if is_shared and shared_details:
            # First populate from stub data (URL, date, author from attached_story)
            post.shared_post_id = shared_details.get("shared_post_id", "")
            post.shared_post_url = shared_details.get("shared_post_url", "")
            post.shared_post_type = shared_details.get("shared_post_type", "")
            post.shared_post_text = shared_details.get("shared_post_text", "")
            post.shared_post_date = shared_details.get("shared_post_date", "")
            post.shared_post_time = shared_details.get("shared_post_time", "")
            post.shared_post_created_at = shared_details.get("shared_post_created_at", "")
            post.shared_post_author_name = shared_details.get("shared_post_author_name", "")
            post.shared_post_author_url = shared_details.get("shared_post_author_url", "")

            # Now fetch the FULL shared post by visiting its URL
            shared_post_url = shared_details.get("shared_post_url", "")
            if shared_post_url:
                log.info(f"  🔗 Opening shared post URL to get full data...")
                full_shared_node = await self.engine.fetch_single_post(shared_post_url)

                if full_shared_node:
                    # Re-extract ALL fields from the full Story node
                    # — this is exactly the same extraction as a regular post
                    sp_text = extract_post_text(full_shared_node)
                    sp_post_id = extract_post_id(full_shared_node)
                    sp_timestamp, sp_created_at, sp_date, sp_time = extract_creation_time(full_shared_node)
                    sp_author = extract_author_info(full_shared_node)
                    sp_permalink = extract_permalink(full_shared_node)
                    sp_comment_count = extract_comment_count(full_shared_node)
                    sp_share_count = extract_share_count(full_shared_node)
                    sp_reactions = extract_reaction_breakdown(full_shared_node)
                    sp_post_type = detect_post_type(full_shared_node)
                    sp_urls, sp_link_title, sp_link_desc, sp_link_domain = extract_shared_urls(full_shared_node)
                    sp_poll_question, sp_poll_options = extract_poll_data(full_shared_node)

                    # Overwrite with full data (only if we got something)
                    if sp_text:
                        post.shared_post_text = sp_text
                    if sp_post_id:
                        post.shared_post_id = sp_post_id
                    if sp_created_at:
                        post.shared_post_created_at = sp_created_at
                        post.shared_post_date = sp_date
                        post.shared_post_time = sp_time
                    if sp_author.get("name"):
                        post.shared_post_author_name = sp_author["name"]
                        post.shared_post_author_url = sp_author.get("profile_url", "")
                        post.shared_from_name = sp_author["name"]
                        post.shared_from_url = sp_author.get("profile_url", "")
                    if sp_permalink:
                        post.shared_post_url = sp_permalink
                    if sp_post_type:
                        post.shared_post_type = sp_post_type

                    # Engagement — always overwrite (the full node has the real numbers)
                    post.shared_post_reactions.total = sp_reactions.get("total", 0)
                    post.shared_post_reactions.like = sp_reactions.get("like", 0)
                    post.shared_post_reactions.love = sp_reactions.get("love", 0)
                    post.shared_post_reactions.haha = sp_reactions.get("haha", 0)
                    post.shared_post_reactions.wow = sp_reactions.get("wow", 0)
                    post.shared_post_reactions.sad = sp_reactions.get("sad", 0)
                    post.shared_post_reactions.angry = sp_reactions.get("angry", 0)
                    post.shared_post_reactions.care = sp_reactions.get("care", 0)
                    post.shared_post_comment_count = sp_comment_count
                    post.shared_post_share_count = sp_share_count

                    # Links
                    if sp_link_title:
                        post.shared_post_link_title = sp_link_title
                    if sp_link_domain:
                        post.shared_post_link_domain = sp_link_domain

                    # Poll
                    if sp_poll_question:
                        post.shared_post_poll_question = sp_poll_question
                        post.shared_post_poll_options = " | ".join(sp_poll_options) if sp_poll_options else ""

                    # Extract media from the full shared post
                    if self.include_media:
                        sp_media_items = await self.media_handler.extract_media(
                            full_shared_node, f"shared_{post_id}"
                        )
                        if sp_media_items:
                            post.shared_post_media = sp_media_items
                            post.shared_post_media_count = len(sp_media_items)
                            post.shared_post_media_urls = ", ".join(
                                m.url for m in sp_media_items if m.url
                            )

                    log.info(
                        f"  ✅ Shared post fully scraped: "
                        f"{post.shared_post_reactions.total} reactions, "
                        f"{post.shared_post_comment_count} comments, "
                        f"{post.shared_post_share_count} shares, "
                        f"{post.shared_post_media_count} media"
                    )
                else:
                    log.warning(f"  ⚠️ Could not fetch full shared post data from URL")
                    # Keep the stub data we already have from attached_story
                    post.shared_post_reactions.total = shared_details.get("shared_post_reaction_count", 0)
                    post.shared_post_comment_count = shared_details.get("shared_post_comment_count", 0)
                    post.shared_post_share_count = shared_details.get("shared_post_share_count", 0)
                    post.shared_post_media_count = shared_details.get("shared_post_media_count", 0)
                    post.shared_post_media_urls = shared_details.get("shared_post_media_urls", "")
                    post.shared_post_link_title = shared_details.get("shared_post_link_title", "")
                    post.shared_post_link_domain = shared_details.get("shared_post_link_domain", "")
                    post.shared_post_poll_question = shared_details.get("shared_post_poll_question", "")
                    post.shared_post_poll_options = shared_details.get("shared_post_poll_options", "")
                    sp_media = shared_details.get("shared_post_media", [])
                    post.shared_post_media = [
                        MediaItem(
                            media_id=m.get("media_id", ""),
                            type=m.get("type", "photo"),
                            url=m.get("url", ""),
                            thumbnail_url=m.get("thumbnail_url", ""),
                            width=m.get("width"),
                            height=m.get("height"),
                        ) for m in sp_media
                    ]

                # Small delay to avoid rate limiting after fetching shared post
                import asyncio
                await asyncio.sleep(0.5)

        # Extract ALL media (photos, videos, reels, live, GIFs)
        if self.include_media:
            post.media = await self.media_handler.extract_media(node, post_id)

        # Fetch comments
        if self.include_comments and feedback_id:
            post.comments = await self.comment_scraper.fetch_comments(feedback_id)

        return post

    def get_source_name(self) -> str:
        return self._source_name

    def get_stats(self) -> dict:
        stats = {
            "total_scraped": self._total_scraped,
            "source_name": self._source_name,
            "target_type": self.target_type,
            "rate_limiter": self.rate_limiter.get_stats(),
            "media": self.media_handler.get_stats(),
        }
        if self.comment_scraper:
            stats["comments"] = self.comment_scraper.get_stats()
        return stats
