"""Facebook Posts Scraper — Apify Actor entry point.

Scrapes ALL Facebook posts from pages, groups, and profiles (including private)
with no limit. Extracts every detail: type, audience, media (photos/videos/reels/
live/GIFs), URLs, feeling/activity, location, tagged people, life events, polls,
events, shared posts. Uses random cooldowns to avoid detection.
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("fb-scraper")


async def scrape_single_target(
    target_url: str,
    url_index: int,
    total_urls: int,
    engine: "GraphQLEngine",
    cookies: dict,
    fb_dtsg: str,
    actor_input: dict,
    grand_total_posts: list,
    excel_exporter=None,
    gdrive_uploader=None,
) -> None:
    """Scrape a single Facebook URL (page/group/profile).
    
    This is called once per URL when doing bulk scraping.
    """
    max_posts = actor_input.get("maxPosts", 0)
    include_comments = actor_input.get("includeComments", False)
    include_media = actor_input.get("includeMedia", True)
    min_cooldown = actor_input.get("minCooldownSeconds", 3)
    max_cooldown = actor_input.get("maxCooldownSeconds", 15)
    min_batch = actor_input.get("minBatchSize", 1)
    max_batch = actor_input.get("maxBatchSize", 5)
    excel_export = actor_input.get("excelExport", True)
    excel_photo_mode = actor_input.get("excelPhotoMode", "hyperlinks")
    save_screenshots = actor_input.get("saveScreenshots", False)
    start_date = actor_input.get("startDate", "").strip()
    end_date = actor_input.get("endDate", "").strip()
    enable_ai = actor_input.get("enableAIAnalysis", False)
    ai_provider = actor_input.get("aiProvider", "gemini")
    ai_api_key = actor_input.get("aiApiKey", "").strip()
    ai_api_url = actor_input.get("aiApiUrl", "").strip()
    gdrive_upload_videos = actor_input.get("gdriveUploadVideos", False)
    proxy_url = actor_input.get("proxyUrl", "").strip() or None

    # Auto-fix swapped dates
    if start_date and end_date and start_date > end_date:
        log.warning(
            f"⚠️ startDate ({start_date}) is AFTER endDate ({end_date}) — swapping them automatically!"
        )
        start_date, end_date = end_date, start_date

    log.info(
        f"\n{'='*60}\n"
        f"🔗 URL {url_index}/{total_urls}: {target_url}\n"
        f"{'='*60}"
    )

    # Parse target URL
    target_type, entity_id, cleaned_url = parse_target_url(target_url)
    log.info(f"🎯 Target: {target_type} — {cleaned_url}")
    log.info(f"   Entity ID/username: {entity_id}")

    if not entity_id:
        log.warning(
            f"⚠️ Skipping URL {url_index}/{total_urls}: Could not extract page/group/profile name from '{target_url}'"
        )
        return

    # Resolve entity ID if needed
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

    proxy_manager = ProxyManager(proxy_url=proxy_url)

    rate_limiter = RateLimiter(
        min_batch=min_batch,
        max_batch=max_batch,
        min_delay=min_cooldown,
        max_delay=max_cooldown,
    )

    # Initialize AI analyzer (optional)
    ai_analyzer = None
    if enable_ai and ai_api_key:
        try:
            from .ai_analyzer import AIAnalyzer
            ai_analyzer = AIAnalyzer(
                provider=ai_provider,
                api_key=ai_api_key,
                api_url=ai_api_url,
            )
            log.info(f"🤖 AI analysis enabled (provider: {ai_provider})")
        except Exception as e:
            log.warning(f"⚠️ Could not initialize AI analyzer: {e}")
    elif enable_ai and not ai_api_key:
        log.warning("⚠️ AI analysis enabled but no API key provided. Skipping.")

    # Update GDrive source name for this URL
    if gdrive_uploader:
        gdrive_uploader._source_name = entity_id
        gdrive_uploader._source_name_updated = False

    # =================================================================
    # Scrape Posts for this URL
    # =================================================================
    scraper = PostScraper(
        graphql_engine=engine,
        rate_limiter=rate_limiter,
        target_type=target_type,
        entity_id=entity_id,
        include_comments=include_comments,
        include_media=include_media,
        start_date=start_date,
        end_date=end_date,
        ai_analyzer=ai_analyzer,
    )

    all_posts = []

    async def on_post_scraped(post, total, limit):
        """Callback — push to dataset + add to Excel + save images + upload to GDrive."""
        all_posts.append(post)
        grand_total_posts.append(post)
        await Actor.push_data(post.to_dataset_dict())

        if excel_exporter:
            excel_exporter.add_post(post)

        # Save post images to key-value store (optional)
        if save_screenshots and post.media:
            kvs = await Actor.open_key_value_store()
            for idx, m in enumerate(post.media, start=1):
                img_url = m.url or m.thumbnail_url
                if not img_url or m.type in ("video", "reel", "live_video"):
                    continue  # Only save images, not full videos
                try:
                    import httpx as _httpx
                    async with _httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                        resp = await client.get(img_url)
                        resp.raise_for_status()
                        content_type = resp.headers.get("content-type", "image/jpeg")
                        key = f"{post.post_code}_img{idx}"
                        await kvs.set_value(key, resp.content, content_type=content_type)
                        log.debug(f"  📸 Saved {key}")
                except Exception as e:
                    log.debug(f"  ⚠️ Could not save image {idx} for {post.post_code}: {e}")

        # Upload post media to Google Drive
        if gdrive_uploader and post.media:
            try:
                # Update source name if we have it now
                if scraper.get_source_name() and not gdrive_uploader._source_name_updated:
                    gdrive_uploader.update_source_name(scraper.get_source_name())
                    gdrive_uploader._source_name_updated = True

                media_urls = []
                screenshot_names = []
                for idx, m in enumerate(post.media, start=1):
                    url = m.url or m.thumbnail_url
                    if not url:
                        continue
                    # Skip video files unless upload_videos is enabled
                    if m.type in ("video", "reel", "live_video") and not gdrive_upload_videos:
                        # Still upload the thumbnail if available
                        if m.thumbnail_url:
                            media_urls.append(m.thumbnail_url)
                            screenshot_names.append(f"{post.post_code}_thumb{idx}")
                        continue
                    media_urls.append(url)
                    ext = "jpg" if m.type in ("photo", "gif") else "mp4"
                    screenshot_names.append(f"{post.post_code}_img{idx}.{ext}")

                if media_urls:
                    folder_link = await gdrive_uploader.upload_post_media(
                        post_code=post.post_code,
                        media_urls=media_urls,
                    )
                    if folder_link:
                        post.gdrive_folder_link = folder_link
                        post.gdrive_screenshot_names = ", ".join(screenshot_names)
                        # Build the full path: [Page] Source Name/POST_001_xxx/
                        root_name = gdrive_uploader._source_name or entity_id
                        type_label = {"page": "Page", "group": "Group", "profile": "Profile"}.get(target_type, target_type)
                        post.gdrive_path = f"[{type_label}] {root_name}/{post.post_code}/"
                        post.gdrive_account = gdrive_uploader.current_email
                        post.gdrive_upload_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except Exception as e:
                log.warning(f"⚠️ GDrive upload failed for {post.post_code}: {e}")

        limit_str = str(limit) if limit > 0 else "∞"
        await Actor.set_status_message(
            f"[{url_index}/{total_urls}] Scraped {total}/{limit_str} posts from {scraper.get_source_name() or target_type}"
        )

    posts = await scraper.scrape(
        max_posts=max_posts,
        on_post_scraped=on_post_scraped,
    )

    # =================================================================
    # Per-URL Stats
    # =================================================================
    stats = scraper.get_stats()
    media_stats = stats["media"]

    log.info(
        f"\n{'='*60}\n"
        f"📊 STATS FOR URL {url_index}/{total_urls}: {scraper.get_source_name() or target_url}\n"
        f"{'='*60}\n"
        f"  Posts scraped:     {stats['total_scraped']}\n"
        f"  Photos:            {media_stats['total_photos']}\n"
        f"  Videos:            {media_stats['total_videos']}\n"
        f"  Reels:             {media_stats['total_reels']}\n"
        f"  Live videos:       {media_stats['total_live_videos']}\n"
        f"  GIFs:              {media_stats['total_gifs']}\n"
        f"  Total media:       {media_stats['total_media']}\n"
        f"{'='*60}"
    )

    if "comments" in stats:
        log.info(
            f"  Comments:          {stats['comments']['total_comments']}\n"
            f"  Replies:           {stats['comments']['total_replies']}"
        )

    # AI stats
    if ai_analyzer:
        ai_stats = ai_analyzer.get_stats()
        log.info(
            f"  AI analyzed:       {ai_stats['total_analyzed']}\n"
            f"  AI failed:         {ai_stats['total_failed']}\n"
            f"  AI skipped:        {ai_stats['total_skipped']}"
        )

    # GDrive stats
    if gdrive_uploader:
        gd_stats = gdrive_uploader.get_stats()
        log.info(
            f"  GDrive uploads:    {gd_stats.get('total_uploads', 0)}\n"
            f"  GDrive account:    {gd_stats.get('current_account', 'N/A')}\n"
            f"  GDrive rotations:  {gd_stats.get('total_rotations', 0)}"
        )


async def main() -> None:
    """Main actor function."""
    async with Actor:
        # =================================================================
        # 1. Parse Input & Build URL List
        # =================================================================
        actor_input = await Actor.get_input() or {}

        cookie_str = actor_input.get("cookies", "").strip()

        # ── Collect URLs from BOTH fields ──
        # Bulk textarea (one URL per line)
        bulk_text = actor_input.get("targetUrls", "").strip()
        # Single textfield (backwards compatible)
        single_url = actor_input.get("targetUrl", "").strip()

        url_list = []

        # Parse bulk textarea: split on newlines, filter blanks
        if bulk_text:
            for line in bulk_text.splitlines():
                line = line.strip()
                if line and line.startswith("http"):
                    url_list.append(line)

        # Append single URL if not already in the list
        if single_url and single_url != "https://www.facebook.com/" and single_url not in url_list:
            url_list.append(single_url)

        # Deduplicate while preserving order
        seen = set()
        unique_urls = []
        for u in url_list:
            if u not in seen:
                seen.add(u)
                unique_urls.append(u)
        url_list = unique_urls

        # ── Validate ──
        if not url_list:
            log.error("❌ No Facebook URLs provided. Use 'Facebook URLs (Bulk Input)' or 'Facebook URL (Single)' field.")
            await Actor.fail(status_message="No Facebook URLs provided — paste URLs into the bulk input or single URL field.")
            return
        if not cookie_str:
            log.error("❌ cookies is required")
            await Actor.fail(status_message="cookies is required — see README for how to get them")
            return

        # Parse cookies (supports Netscape, JSON array, JSON object, header string)
        cookies = parse_cookies(cookie_str)
        if "c_user" not in cookies:
            log.error("❌ cookies must contain 'c_user'")
            await Actor.fail(
                status_message="Cookie string must contain 'c_user'. Check your cookie format."
            )
            return

        log.info(f"🔑 Authenticated as user: {cookies.get('c_user')}")
        log.info(f"📋 {len(url_list)} URL(s) to scrape:")
        for i, u in enumerate(url_list, 1):
            log.info(f"   {i}. {u}")

        # =================================================================
        # 2. Initialize Shared Components (engine + fb_dtsg + excel + gdrive)
        # =================================================================
        proxy_url = actor_input.get("proxyUrl", "").strip() or None
        proxy_manager = ProxyManager(proxy_url=proxy_url)
        fb_dtsg = actor_input.get("fbDtsg", "").strip()
        excel_export = actor_input.get("excelExport", True)
        excel_photo_mode = actor_input.get("excelPhotoMode", "hyperlinks")
        include_comments = actor_input.get("includeComments", False)
        gdrive_enabled = actor_input.get("gdriveEnabled", False)
        gdrive_creds_str = actor_input.get("gdriveCredentials", "").strip()

        engine = GraphQLEngine(
            cookies=cookies,
            fb_dtsg=fb_dtsg or "",
            proxy_manager=proxy_manager,
        )

        # Auto-fetch fb_dtsg if not provided
        if not fb_dtsg:
            log.info("ℹ️ No fb_dtsg provided — auto-fetching from Facebook...")
            fetched_token = await engine.auto_fetch_fb_dtsg()
            if not fetched_token:
                log.error("❌ Could not auto-fetch fb_dtsg. Please provide it manually.")
                await Actor.fail(
                    status_message="Could not auto-fetch fb_dtsg. Please provide it manually — see README."
                )
                await engine.close()
                return
            fb_dtsg = fetched_token
        else:
            log.info("🔑 Using provided fb_dtsg token")

        # Shared Excel exporter (ONE file for ALL URLs)
        excel_exporter = ExcelExporter(photo_mode=excel_photo_mode) if excel_export else None

        # Shared GDrive uploader (ONE instance for ALL URLs)
        gdrive_uploader = None
        if gdrive_enabled and gdrive_creds_str:
            try:
                from .gdrive_uploader import GDriveUploader
                gdrive_creds_list = json.loads(gdrive_creds_str)
                if isinstance(gdrive_creds_list, dict):
                    gdrive_creds_list = [gdrive_creds_list]
                gdrive_uploader = GDriveUploader(
                    credentials_list=gdrive_creds_list,
                    source_name="bulk_scrape",
                    source_type="page",
                )
                await gdrive_uploader.initialize()
                log.info(f"☁️ Google Drive upload enabled ({len(gdrive_creds_list)} account(s))")
            except json.JSONDecodeError:
                log.warning("⚠️ Invalid gdriveCredentials JSON. Skipping Drive upload.")
            except Exception as e:
                log.warning(f"⚠️ Could not initialize GDrive uploader: {e}")

        # =================================================================
        # 3. Scrape Each URL Sequentially
        # =================================================================
        grand_total_posts = []

        for url_idx, url in enumerate(url_list, 1):
            try:
                await scrape_single_target(
                    target_url=url,
                    url_index=url_idx,
                    total_urls=len(url_list),
                    engine=engine,
                    cookies=cookies,
                    fb_dtsg=fb_dtsg,
                    actor_input=actor_input,
                    grand_total_posts=grand_total_posts,
                    excel_exporter=excel_exporter,
                    gdrive_uploader=gdrive_uploader,
                )
            except Exception as e:
                log.error(f"❌ Error scraping URL {url_idx}/{len(url_list)} ({url}): {e}")
                log.info(f"⏭️ Skipping to next URL...")
                continue

        # =================================================================
        # 4. Export Combined Excel (ONE file for ALL URLs)
        # =================================================================
        if excel_exporter and grand_total_posts:
            log.info(f"\n📊 Generating combined Excel file for all {len(url_list)} URL(s)...")

            if include_comments:
                excel_exporter.add_comments_sheet(grand_total_posts)

            excel_bytes = excel_exporter.save_to_bytes()

            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            if len(url_list) == 1:
                # Single URL — use source name for filename
                source_name = grand_total_posts[0].source_name if grand_total_posts else "facebook_posts"
                safe_name = source_name.replace(" ", "_")
                safe_name = "".join(
                    c for c in safe_name if c.isalnum() or c in ("-", "_", ".", "'", "(", ")", "!")
                ).strip() or "facebook_posts"
            else:
                safe_name = f"bulk_{len(url_list)}_pages"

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

            # Upload combined Excel to GDrive
            if gdrive_uploader:
                try:
                    excel_link = await gdrive_uploader.upload_excel(
                        excel_bytes=excel_bytes,
                        filename=filename,
                    )
                    if excel_link:
                        log.info(f"☁️ Excel uploaded to GDrive: {excel_link}")
                except Exception as e:
                    log.warning(f"⚠️ Failed to upload Excel to GDrive: {e}")

        # =================================================================
        # 5. Grand Total Summary
        # =================================================================
        engine_stats = engine.get_stats()
        proxy_stats = proxy_manager.get_stats()

        log.info(
            f"\n{'='*60}\n"
            f"📊 GRAND TOTAL — ALL {len(url_list)} URLs\n"
            f"{'='*60}\n"
            f"  Total URLs:        {len(url_list)}\n"
            f"  Total posts:       {len(grand_total_posts)}\n"
            f"  API requests:      {engine_stats['total_requests']}\n"
            f"  Success rate:      {engine_stats['success_rate']}\n"
            f"  Blocks detected:   {proxy_stats['blocks_detected']}\n"
            f"{'='*60}"
        )

        await Actor.set_status_message(
            f"Done! Scraped {len(grand_total_posts)} posts from {len(url_list)} URL(s)"
        )

        await engine.close()


# This is what actually runs when `python -m src` is executed
asyncio.run(main())
