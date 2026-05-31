"""Facebook Posts Scraper — Apify Actor entry point.

Scrapes Facebook posts from pages, groups, and profiles (including private)
with no limit. Uses GraphQL API for maximum speed and reliability.
Features random cooldowns to avoid detection.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone

from apify import Actor

from .constants import TargetType
from .graphql_engine import GraphQLEngine
from .post_scraper import PostScraper
from .proxy_manager import ProxyManager
from .rate_limiter import RateLimiter
from .excel_exporter import ExcelExporter
from .response_parser import parse_target_url, parse_cookies

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fb-scraper")


async def main() -> None:
    """Main actor function."""
    async with Actor:
        # =================================================================
        # 1. Parse Input
        # =================================================================
        actor_input = await Actor.get_input() or {}

        target_url = actor_input.get("targetUrl", "").strip()
        cookie_str = actor_input.get("cookies", "").strip()
        fb_dtsg = actor_input.get("fbDtsg", "").strip()
        max_posts = actor_input.get("maxPosts", 0)
        include_comments = actor_input.get("includeComments", False)
        include_media = actor_input.get("includeMedia", True)
        media_quality = actor_input.get("mediaQuality", "high")
        min_cooldown = actor_input.get("minCooldownSeconds", 3)
        max_cooldown = actor_input.get("maxCooldownSeconds", 15)
        min_batch = actor_input.get("minBatchSize", 1)
        max_batch = actor_input.get("maxBatchSize", 5)
        skip_reels = actor_input.get("skipReels", True)
        proxy_url = actor_input.get("proxyUrl", "").strip() or None
        excel_export = actor_input.get("excelExport", True)
        excel_photo_mode = actor_input.get("excelPhotoMode", "hyperlinks")

        # Validate required fields
        if not target_url:
            log.error("❌ targetUrl is required")
            await Actor.fail(status_message="targetUrl is required")
            return
        if not cookie_str:
            log.error("❌ cookies is required")
            await Actor.fail(status_message="cookies is required — see README for how to get them")
            return
        if not fb_dtsg:
            log.error("❌ fbDtsg is required")
            await Actor.fail(status_message="fbDtsg is required — see README for how to get it")
            return

        # Parse cookies
        cookies = parse_cookies(cookie_str)
        if "c_user" not in cookies:
            log.error("❌ cookies must contain 'c_user'")
            await Actor.fail(
                status_message="Cookie string must contain 'c_user'. Check your cookie format."
            )
            return

        log.info(f"🔑 Authenticated as user: {cookies.get('c_user')}")

        # Parse target URL
        target_type, entity_id, cleaned_url = parse_target_url(target_url)
        log.info(f"🎯 Target: {target_type} — {cleaned_url}")
        log.info(f"   Entity ID/username: {entity_id}")

        # =================================================================
        # 2. Initialize Components
        # =================================================================

        # Proxy
        proxy_manager = ProxyManager(proxy_url=proxy_url)

        # Rate limiter
        rate_limiter = RateLimiter(
            min_batch=min_batch,
            max_batch=max_batch,
            min_delay=min_cooldown,
            max_delay=max_cooldown,
        )

        # GraphQL engine
        engine = GraphQLEngine(
            cookies=cookies,
            fb_dtsg=fb_dtsg,
            proxy_manager=proxy_manager,
        )

        # Resolve entity ID if needed (vanity URLs)
        if not entity_id.isdigit():
            log.info(f"🔍 Resolving vanity URL to numeric ID...")
            resolved_id = await engine.resolve_entity_id(cleaned_url)
            if resolved_id:
                log.info(f"✅ Resolved: {entity_id} → {resolved_id}")
                entity_id = resolved_id
            else:
                log.warning(
                    f"⚠️ Could not resolve numeric ID. Trying with '{entity_id}' directly..."
                )

        # Excel exporter
        excel_exporter = ExcelExporter(photo_mode=excel_photo_mode) if excel_export else None

        # =================================================================
        # 3. Scrape Posts
        # =================================================================

        scraper = PostScraper(
            graphql_engine=engine,
            rate_limiter=rate_limiter,
            target_type=target_type,
            entity_id=entity_id,
            include_comments=include_comments,
            include_media=include_media,
            skip_reels=skip_reels,
        )

        all_posts = []

        async def on_post_scraped(post, total, limit):
            """Callback for each scraped post — push to dataset immediately."""
            all_posts.append(post)
            await Actor.push_data(post.to_dataset_dict())

            # Add to Excel
            if excel_exporter:
                excel_exporter.add_post(post)

            # Update status
            limit_str = str(limit) if limit > 0 else "∞"
            await Actor.set_status_message(
                f"Scraped {total}/{limit_str} posts from {scraper.get_source_name() or target_type}"
            )

        posts = await scraper.scrape(
            max_posts=max_posts,
            on_post_scraped=on_post_scraped,
        )

        # =================================================================
        # 4. Export to Excel
        # =================================================================

        if excel_exporter and all_posts:
            log.info(f"\n📊 Generating Excel file...")

            # Add comments sheet if applicable
            if include_comments:
                excel_exporter.add_comments_sheet(all_posts)

            # Save to key-value store
            excel_bytes = excel_exporter.save_to_bytes()
            source_name = scraper.get_source_name() or entity_id
            safe_name = "".join(
                c for c in source_name if c.isalnum() or c in (" ", "-", "_")
            ).strip() or "facebook_posts"
            
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            filename = f"{safe_name}_{timestamp}.xlsx"

            kvs = await Actor.open_key_value_store()
            await kvs.set_value(
                filename,
                excel_bytes,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

            log.info(f"✅ Excel saved: {filename} ({len(excel_bytes) / 1024:.1f} KB)")
            log.info(f"   Rows: {excel_exporter.get_stats()['total_rows']}")
            log.info(f"   Sheets: {excel_exporter.get_stats()['total_sheets']}")

        # =================================================================
        # 5. Final Stats
        # =================================================================

        stats = scraper.get_stats()
        engine_stats = engine.get_stats()
        proxy_stats = proxy_manager.get_stats()

        log.info(
            f"\n{'='*60}\n"
            f"📊 FINAL STATISTICS\n"
            f"{'='*60}\n"
            f"  Posts scraped:     {stats['total_scraped']}\n"
            f"  Posts skipped:     {stats['total_skipped']}\n"
            f"  Source:            {stats['source_name']}\n"
            f"  Target type:       {stats['target_type']}\n"
            f"  Photos extracted:  {stats['media']['total_photos_extracted']}\n"
            f"  Videos extracted:  {stats['media']['total_videos_extracted']}\n"
            f"  API requests:      {engine_stats['total_requests']}\n"
            f"  Success rate:      {engine_stats['success_rate']}\n"
            f"  Blocks detected:   {proxy_stats['blocks_detected']}\n"
            f"  Cooldowns:         {stats['rate_limiter']['total_cooldowns']}\n"
            f"  Cooldown time:     {stats['rate_limiter']['total_cooldown_time_seconds']}s\n"
            f"{'='*60}"
        )

        if "comments" in stats:
            log.info(
                f"  Comments:          {stats['comments']['total_comments']}\n"
                f"  Replies:           {stats['comments']['total_replies']}"
            )

        await Actor.set_status_message(
            f"Done! Scraped {stats['total_scraped']} posts from {stats['source_name']}"
        )

        # Close engine
        await engine.close()
