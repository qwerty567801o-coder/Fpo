"""Data models for the Facebook Posts Scraper."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional


@dataclass
class MediaItem:
    """Represents a photo, video, reel, live video, or GIF attachment."""
    media_id: str = ""
    type: str = "photo"  # "photo", "video", "reel", "live_video", "gif"
    url: str = ""
    thumbnail_url: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    accessibility_caption: str = ""
    ai_caption: str = ""  # AI-generated description (more accurate than accessibility_caption)
    video_transcript: str = ""  # Transcript/captions for videos if available
    duration_seconds: Optional[float] = None
    view_count: Optional[int] = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v}


@dataclass
class ReactionBreakdown:
    """Reaction counts broken down by type."""
    total: int = 0
    like: int = 0
    love: int = 0
    haha: int = 0
    wow: int = 0
    sad: int = 0
    angry: int = 0
    care: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CommentData:
    """Represents a comment on a post."""
    text: str = ""
    author_name: str = ""
    reaction_count: str = "0"
    feedback_id: str = ""
    expansion_token: str = ""
    replies: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "author_name": self.author_name,
            "reaction_count": self.reaction_count,
            "replies": [r.to_dict() if hasattr(r, 'to_dict') else r for r in self.replies],
        }


@dataclass
class AuthorInfo:
    """Post author information."""
    name: str = ""
    profile_url: str = ""
    user_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PostData:
    """Represents a complete Facebook post with ALL extracted data."""
    post_code: str = ""  # Unique identifier: POST_001_1527152642793320 (matches GDrive folder name)
    post_id: str = ""
    feedback_id: str = ""
    post_url: str = ""
    author: AuthorInfo = field(default_factory=AuthorInfo)
    text: str = ""
    created_at: str = ""  # Full ISO datetime
    created_timestamp: int = 0
    date_posted: str = ""  # Date only: "2024-01-15"
    time_posted: str = ""  # Time only: "14:30:00"

    # Post type classification
    post_type: str = ""  # status, photo, video, reel, live_video, link, poll, event, album, gif, shared_post, life_event, cover_photo, profile_picture, fundraiser, marketplace, note

    # Post audience / privacy
    audience: str = ""  # "Public", "Friends", "Friends of friends", "Only me", "Custom", "Group members"

    # Engagement metrics
    reactions: ReactionBreakdown = field(default_factory=ReactionBreakdown)
    comment_count: int = 0
    share_count: int = 0

    # Media (photos, videos, reels, live videos, GIFs)
    media: list = field(default_factory=list)

    # URLs found in the post
    shared_urls: list = field(default_factory=list)
    link_title: str = ""
    link_description: str = ""
    link_domain: str = ""

    # Post context / status decorations
    feeling_activity: str = ""  # "feeling happy", "watching Netflix"
    location: str = ""  # Check-in location name
    location_address: str = ""
    tagged_people: list = field(default_factory=list)
    life_event: str = ""
    life_event_type: str = ""

    # Shared/reposted content
    is_shared_post: bool = False
    shared_from_name: str = ""
    shared_from_url: str = ""

    # Shared post detailed data (populated when is_shared_post=True)
    shared_post_id: str = ""
    shared_post_url: str = ""
    shared_post_type: str = ""
    shared_post_text: str = ""
    shared_post_date: str = ""
    shared_post_time: str = ""
    shared_post_created_at: str = ""
    shared_post_author_name: str = ""
    shared_post_author_url: str = ""
    shared_post_reactions: ReactionBreakdown = field(default_factory=ReactionBreakdown)
    shared_post_comment_count: int = 0
    shared_post_share_count: int = 0
    shared_post_media_count: int = 0
    shared_post_media_urls: str = ""
    shared_post_media: list = field(default_factory=list)
    shared_post_link_title: str = ""
    shared_post_link_domain: str = ""
    shared_post_poll_question: str = ""
    shared_post_poll_options: str = ""

    # Poll data
    poll_question: str = ""
    poll_options: list = field(default_factory=list)

    # Event data
    event_name: str = ""
    event_url: str = ""

    # Comments (optional)
    comments: list = field(default_factory=list)

    # AI Analysis (optional)
    ai_analysis: str = ""  # Combined AI description of all media in the post

    # GDrive
    gdrive_folder_link: str = ""  # Link to the post's folder in Google Drive
    gdrive_screenshot_names: str = ""  # Comma-separated filenames saved to GDrive (POST_001_xxx_img1.jpg, ...)
    gdrive_path: str = ""  # Full GDrive folder path: [Page] ABS-CBN News/POST_001_xxx/
    gdrive_account: str = ""  # Gmail/service account email used for this upload
    gdrive_upload_time: str = ""  # ISO datetime when upload completed

    # Metadata
    source_type: str = ""
    source_name: str = ""
    scraped_at: str = ""

    def __post_init__(self):
        if not self.scraped_at:
            self.scraped_at = datetime.now(timezone.utc).isoformat()

    @property
    def author_name(self) -> str:
        return self.author.name

    @property
    def author_url(self) -> str:
        return self.author.profile_url

    @property
    def reaction_count(self) -> int:
        return self.reactions.total

    @property
    def shared_post_reaction_count(self) -> int:
        return self.shared_post_reactions.total

    @property
    def media_urls(self) -> str:
        return ", ".join(m.url for m in self.media if m.url)

    @property
    def media_count(self) -> int:
        return len(self.media)

    @property
    def photo_count(self) -> int:
        return sum(1 for m in self.media if m.type == "photo")

    @property
    def video_count(self) -> int:
        return sum(1 for m in self.media if m.type == "video")

    @property
    def reel_count(self) -> int:
        return sum(1 for m in self.media if m.type == "reel")

    @property
    def live_video_count(self) -> int:
        return sum(1 for m in self.media if m.type == "live_video")

    @property
    def gif_count(self) -> int:
        return sum(1 for m in self.media if m.type == "gif")

    @property
    def album_count(self) -> int:
        """1 if this post is an album, else 0."""
        return 1 if self.post_type == "album" else 0

    @property
    def poll_count(self) -> int:
        """1 if this post has a poll, else 0."""
        return 1 if self.poll_question else 0

    @property
    def link_count(self) -> int:
        """1 if this post has an external link attachment, else 0."""
        return 1 if self.post_type == "link" or self.link_domain else 0

    @property
    def has_shared_post(self) -> str:
        """'Yes' if this post is a shared post, 'No' otherwise."""
        return "Yes" if self.is_shared_post else "No"

    @property
    def tagged_people_str(self) -> str:
        return ", ".join(self.tagged_people) if self.tagged_people else ""
        
    @property
    def video_transcripts_str(self) -> str:
        transcripts = [m.video_transcript for m in self.media if getattr(m, 'video_transcript', '')]
        return " | ".join(transcripts) if transcripts else ""

    @property
    def shared_urls_str(self) -> str:
        return ", ".join(self.shared_urls) if self.shared_urls else ""

    @property
    def poll_options_str(self) -> str:
        return " | ".join(self.poll_options) if self.poll_options else ""

    @property
    def hashtags(self) -> str:
        """Extract hashtags from post text."""
        import re
        tags = re.findall(r'#\w+', self.text) if self.text else []
        return ", ".join(tags) if tags else ""

    @property
    def mentions(self) -> str:
        """Extract @mentions from post text."""
        import re
        ments = re.findall(r'@[\w.]+', self.text) if self.text else []
        return ", ".join(ments) if ments else ""

    @property
    def source_type_label(self) -> str:
        """Formatted source type label: Page, Group, or Profile."""
        labels = {"page": "Page", "group": "Group", "profile": "Profile"}
        return labels.get(self.source_type, self.source_type.capitalize() if self.source_type else "")

    def to_dataset_dict(self) -> dict:
        """Convert to a flat dictionary suitable for Apify Dataset.
        
        Columns are organized in logical groups:
        1. Source Info (what FB link type is being scraped)
        2. Post Identity (unique IDs and URL)
        3. Content (text, type, audience)
        4. Date & Time
        5. Author
        6. Engagement (reactions, comments, shares)
        7. Media (counts and URLs)
        8. AI Analysis
        9. Location & Tags
        10. Links & URLs
        11. Shared Post Info
        12. Special Content (polls, events, life events)
        13. GDrive
        14. Comments
        15. Scraped metadata
        """
        return {
            # ── 1. SOURCE INFO ──
            "source_type": self.source_type_label,
            "source_name": self.source_name,
            "has_shared_post": self.has_shared_post,

            # ── 2. POST IDENTITY ──
            "post_code": self.post_code,
            "post_id": self.post_id,
            "feedback_id": self.feedback_id,
            "post_url": self.post_url,

            # ── 3. CONTENT ──
            "post_type": self.post_type or "No Post Type",
            "text": self.text or "No Post Text",
            "audience": self.audience or "No Audience",
            "hashtags": self.hashtags or "No Hashtags",
            "mentions": self.mentions or "No Mentions",

            # ── 4. DATE & TIME ──
            "date_posted": self.date_posted or "No Date Posted",
            "time_posted": self.time_posted or "No Time Posted",
            "created_at": self.created_at or "No Created At",
            "created_timestamp": self.created_timestamp,

            # ── 5. AUTHOR ──
            "author_name": self.author.name or "No Author Name",
            "author_id": self.author.user_id or "No Author ID",
            "author_profile_url": self.author.profile_url or "No Author Profile URL",

            # ── 6. ENGAGEMENT ──
            "reaction_count": self.reactions.total,
            "reactions_like": self.reactions.like,
            "reactions_love": self.reactions.love,
            "reactions_haha": self.reactions.haha,
            "reactions_wow": self.reactions.wow,
            "reactions_sad": self.reactions.sad,
            "reactions_angry": self.reactions.angry,
            "reactions_care": self.reactions.care,
            "comment_count": self.comment_count,
            "share_count": self.share_count,

            # ── 7. MEDIA & CONTENT COUNTS ──
            "media_count": self.media_count,
            "photo_count": self.photo_count,
            "video_count": self.video_count,
            "reel_count": self.reel_count,
            "live_video_count": self.live_video_count,
            "gif_count": self.gif_count,
            "album_count": self.album_count,
            "poll_count": self.poll_count,
            "link_count": self.link_count,
            "media_urls": self.media_urls or "No Media URLs",
            "media": [m.to_dict() for m in self.media],

            # ── 8. AI ANALYSIS ──
            "ai_analysis": self.ai_analysis or "No AI Analysis",

            # ── 9. LOCATION & TAGS ──
            "location": self.location or "No Location",
            "location_address": self.location_address or "No Location Address",
            "tagged_people": self.tagged_people,
            "feeling_activity": self.feeling_activity or "No Feeling / Activity",

            # ── 10. LINKS & URLS ──
            "shared_urls": self.shared_urls,
            "link_title": self.link_title or "No Link Title",
            "link_description": self.link_description or "No Link Description",
            "link_domain": self.link_domain or "No Link Domain",

            # ── 11. SHARED POST DETAILS ──
            "shared_from_name": self.shared_from_name or "No Shared From Name",
            "shared_from_url": self.shared_from_url or "No Shared From URL",
            "shared_post_id": self.shared_post_id or "No Shared Post ID",
            "shared_post_url": self.shared_post_url or "No Shared Post URL",
            "shared_post_type": self.shared_post_type or "No Shared Post Type",
            "shared_post_text": self.shared_post_text or "No Shared Post Text",
            "shared_post_date": self.shared_post_date or "No Shared Post Date",
            "shared_post_time": self.shared_post_time or "No Shared Post Time",
            "shared_post_created_at": self.shared_post_created_at or "No Shared Post Created At",
            "shared_post_author_name": self.shared_post_author_name or "No Shared Post Author Name",
            "shared_post_author_url": self.shared_post_author_url or "No Shared Post Author URL",
            "shared_post_reaction_count": self.shared_post_reactions.total,
            "shared_post_reactions_like": self.shared_post_reactions.like,
            "shared_post_reactions_love": self.shared_post_reactions.love,
            "shared_post_reactions_haha": self.shared_post_reactions.haha,
            "shared_post_reactions_wow": self.shared_post_reactions.wow,
            "shared_post_reactions_sad": self.shared_post_reactions.sad,
            "shared_post_reactions_angry": self.shared_post_reactions.angry,
            "shared_post_reactions_care": self.shared_post_reactions.care,
            "shared_post_comment_count": self.shared_post_comment_count,
            "shared_post_share_count": self.shared_post_share_count,
            "shared_post_media_count": self.shared_post_media_count,
            "shared_post_media_urls": self.shared_post_media_urls or "No Shared Post Media URLs",
            "shared_post_media": [m.to_dict() for m in self.shared_post_media],
            "shared_post_link_title": self.shared_post_link_title or "No Shared Post Link Title",
            "shared_post_link_domain": self.shared_post_link_domain or "No Shared Post Link Domain",
            "shared_post_poll_question": self.shared_post_poll_question or "No Shared Post Poll Question",
            "shared_post_poll_options": self.shared_post_poll_options or "No Shared Post Poll Options",

            # ── 12. SPECIAL CONTENT ──
            "poll_question": self.poll_question or "No Poll Question",
            "poll_options": self.poll_options,
            "event_name": self.event_name or "No Event Name",
            "event_url": self.event_url or "No Event URL",
            "life_event": self.life_event or "No Life Event",
            "life_event_type": self.life_event_type or "No Life Event Type",

            # ── 13. GDRIVE ──
            "gdrive_folder_link": self.gdrive_folder_link or "No GDrive Folder Link",
            "gdrive_screenshot_names": self.gdrive_screenshot_names or "No GDrive Screenshot Names",
            "gdrive_path": self.gdrive_path or "No GDrive Folder Path",
            "gdrive_account": self.gdrive_account or "No GDrive Account Used",
            "gdrive_upload_time": self.gdrive_upload_time or "No GDrive Upload Time",

            # ── 14. COMMENTS ──
            "comments": [c.to_dict() for c in self.comments] if self.comments else [],

            # ── 15. META ──
            "scraped_at": self.scraped_at,
        }

    def to_excel_row(self) -> list:
        """Convert to a flat list for Excel row.
        
        Column order matches EXCEL_HEADERS — grouped logically.
        """
        return [
            # ── SOURCE INFO ──
            self.has_shared_post,
            self.source_type_label,
            self.source_name,
            # ── POST IDENTITY ──
            self.post_code,
            self.post_id,
            self.feedback_id or "No Feedback ID",
            self.post_url,
            # ── CONTENT ──
            self.post_type or "No Post Type",
            self.text or "No Post Text",
            self.audience or "No Audience",
            self.hashtags or "No Hashtags",
            self.mentions or "No Mentions",
            # ── DATE & TIME ──
            self.date_posted or "No Date Posted",
            self.time_posted or "No Time Posted",
            self.created_at or "No Created At",
            # ── AUTHOR ──
            self.author.name or "No Author Name",
            self.author.user_id or "No Author ID",
            self.author.profile_url or "No Author Profile URL",
            # ── ENGAGEMENT ──
            self.reactions.total,
            self.reactions.like,
            self.reactions.love,
            self.reactions.haha,
            self.reactions.wow,
            self.reactions.sad,
            self.reactions.angry,
            self.reactions.care,
            self.comment_count,
            self.share_count,
            # ── MEDIA & CONTENT COUNTS ──
            self.media_count,
            self.photo_count,
            self.video_count,
            self.reel_count,
            self.live_video_count,
            self.gif_count,
            self.album_count,
            self.poll_count,
            self.link_count,
            self.media_urls or "No Media URLs",
            self.video_transcripts_str or "No Video Transcript",
            # ── AI ANALYSIS ──
            self.ai_analysis or "No AI Analysis",
            # ── LOCATION & TAGS ──
            self.location or "No Location",
            self.location_address or "No Location Address",
            self.tagged_people_str or "No Tagged People",
            self.feeling_activity or "No Feeling / Activity",
            # ── LINKS ──
            self.shared_urls_str or "No Shared URLs",
            self.link_title or "No Link Title",
            self.link_description or "No Link Description",
            self.link_domain or "No Link Domain",
            # ── SHARED POST ──
            self.shared_from_name or "No Shared From Name",
            self.shared_from_url or "No Shared From URL",
            self.shared_post_id or "No Shared Post ID",
            self.shared_post_url or "No Shared Post URL",
            self.shared_post_type or "No Shared Post Type",
            self.shared_post_text or "No Shared Post Text",
            self.shared_post_date or "No Shared Post Date",
            self.shared_post_time or "No Shared Post Time",
            self.shared_post_created_at or "No Shared Post Created At",
            self.shared_post_author_name or "No Shared Post Author Name",
            self.shared_post_author_url or "No Shared Post Author URL",
            self.shared_post_reactions.total,
            self.shared_post_reactions.like,
            self.shared_post_reactions.love,
            self.shared_post_reactions.haha,
            self.shared_post_reactions.wow,
            self.shared_post_reactions.sad,
            self.shared_post_reactions.angry,
            self.shared_post_reactions.care,
            self.shared_post_comment_count,
            self.shared_post_share_count,
            self.shared_post_media_count,
            self.shared_post_media_urls or "No Shared Post Media URLs",
            self.shared_post_link_title or "No Shared Post Link Title",
            self.shared_post_link_domain or "No Shared Post Link Domain",
            self.shared_post_poll_question or "No Shared Post Poll Question",
            self.shared_post_poll_options or "No Shared Post Poll Options",
            # ── SPECIAL CONTENT ──
            self.poll_question or "No Poll Question",
            self.poll_options_str or "No Poll Options",
            self.event_name or "No Event Name",
            self.event_url or "No Event URL",
            self.life_event or "No Life Event",
            self.life_event_type or "No Life Event Type",
            # ── GDRIVE ──
            self.gdrive_folder_link or "No GDrive Folder Link",
            self.gdrive_screenshot_names or "No GDrive Screenshot Names",
            self.gdrive_path or "No GDrive Folder Path",
            self.gdrive_account or "No GDrive Account Used",
            self.gdrive_upload_time or "No GDrive Upload Time",
        ]


# Excel header row matching to_excel_row() order — grouped logically
EXCEL_HEADERS = [
    # ── SOURCE INFO ──
    "Has Shared Post",       # Yes / No
    "Source Type",           # Page / Group / Profile
    "Source Name",           # ABS-CBN News, etc.
    # ── POST IDENTITY ──
    "Post Code",             # POST_001_xxx (matches GDrive folder)
    "Post ID",
    "Feedback ID",
    "Post URL",
    # ── CONTENT ──
    "Post Type",             # photo, video, reel, album, etc.
    "Post Text",
    "Audience",              # Public, Friends, Group members, etc.
    "Hashtags",              # #news, #trending
    "Mentions",              # @username
    # ── DATE & TIME ──
    "Date Posted",
    "Time Posted",
    "Created At (ISO)",
    # ── AUTHOR ──
    "Author Name",
    "Author ID",
    "Author Profile URL",
    # ── ENGAGEMENT ──
    "Total Reactions",
    "👍 Like",
    "❤️ Love",
    "😂 Haha",
    "😮 Wow",
    "😢 Sad",
    "😡 Angry",
    "🤗 Care",
    "Comment Count",
    "Share Count",
    # ── MEDIA & CONTENT COUNTS ──
    "Media Count",
    "Photo Count",
    "Video Count",
    "Reel Count",
    "Live Video Count",
    "GIF Count",
    "Album Count",
    "Poll Count",
    "Link Count",
    "Media URLs",
    "Video Transcript",
    # ── AI ANALYSIS ──
    "AI Analysis",           # AI-generated description of media
    # ── LOCATION & TAGS ──
    "Location",
    "Location Address",
    "Tagged People",
    "Feeling / Activity",
    # ── LINKS ──
    "Shared URLs",
    "Link Title",
    "Link Description",
    "Link Domain",
    # ── SHARED POST ──
    "Shared From Name",
    "Shared From URL",
    "Shared Post ID",
    "Shared Post URL",
    "Shared Post Type",
    "Shared Post Text",
    "Shared Post Date",
    "Shared Post Time",
    "Shared Post Created At",
    "Shared Post Author",
    "Shared Post Author URL",
    "Shared Post Total Reactions",
    "Shared Post 👍 Like",
    "Shared Post ❤️ Love",
    "Shared Post 😂 Haha",
    "Shared Post 😮 Wow",
    "Shared Post 😢 Sad",
    "Shared Post 😡 Angry",
    "Shared Post 🤗 Care",
    "Shared Post Comments",
    "Shared Post Shares",
    "Shared Post Media Count",
    "Shared Post Media URLs",
    "Shared Post Link Title",
    "Shared Post Link Domain",
    "Shared Post Poll Question",
    "Shared Post Poll Options",
    # ── SPECIAL CONTENT ──
    "Poll Question",
    "Poll Options",
    "Event Name",
    "Event URL",
    "Life Event",
    "Life Event Type",
    # ── GDRIVE ──
    "GDrive Folder Link",
    "GDrive Screenshot Names",   # POST_001_xxx_img1.jpg, POST_001_xxx_img2.jpg
    "GDrive Folder Path",        # [Page] ABS-CBN News/POST_001_xxx/
    "GDrive Account Used",       # service-account@project.iam.gserviceaccount.com
    "GDrive Upload Time",        # 2026-06-03T08:10:00Z
]

