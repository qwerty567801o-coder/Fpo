"""Data models for the Facebook Posts Scraper."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional


@dataclass
class MediaItem:
    """Represents a photo or video attachment."""
    media_id: str = ""
    type: str = "photo"  # "photo" or "video"
    url: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    accessibility_caption: str = ""
    saved_filename: str = ""
    kvs_key: str = ""  # Key-value store key for downloaded file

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
    feedback_id: str = ""  # Internal: for fetching replies
    expansion_token: str = ""  # Internal: for fetching replies
    replies: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {
            "text": self.text,
            "author_name": self.author_name,
            "reaction_count": self.reaction_count,
            "replies": [r.to_dict() if hasattr(r, 'to_dict') else r for r in self.replies],
        }
        return d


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
    """Represents a complete Facebook post with all extracted data."""
    post_id: str = ""
    feedback_id: str = ""
    post_url: str = ""
    author: AuthorInfo = field(default_factory=AuthorInfo)
    text: str = ""
    created_at: str = ""  # ISO format datetime string
    created_timestamp: int = 0  # Unix timestamp

    # Engagement metrics
    reactions: ReactionBreakdown = field(default_factory=ReactionBreakdown)
    comment_count: int = 0
    share_count: int = 0

    # Media
    media: list = field(default_factory=list)

    # Comments (optional)
    comments: list = field(default_factory=list)

    # Metadata
    source_type: str = ""  # "page", "group", "profile"
    source_name: str = ""  # Page/group/profile name
    scraped_at: str = ""  # ISO format datetime string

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
    def media_urls(self) -> str:
        """Comma-separated media URLs for Excel export."""
        return ", ".join(m.url for m in self.media if m.url)

    @property
    def photo_count(self) -> int:
        return sum(1 for m in self.media if m.type == "photo")

    @property
    def video_count(self) -> int:
        return sum(1 for m in self.media if m.type == "video")

    def to_dataset_dict(self) -> dict:
        """Convert to a flat dictionary suitable for Apify Dataset."""
        return {
            "post_id": self.post_id,
            "post_url": self.post_url,
            "author_name": self.author.name,
            "author_profile_url": self.author.profile_url,
            "text": self.text,
            "created_at": self.created_at,
            "created_timestamp": self.created_timestamp,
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
            "photo_count": self.photo_count,
            "video_count": self.video_count,
            "media_urls": self.media_urls,
            "media": [m.to_dict() for m in self.media],
            "comments": [c.to_dict() for c in self.comments] if self.comments else [],
            "source_type": self.source_type,
            "source_name": self.source_name,
            "scraped_at": self.scraped_at,
        }

    def to_excel_row(self) -> list:
        """Convert to a flat list for Excel row."""
        return [
            self.post_id,
            self.post_url,
            self.author.name,
            self.author.profile_url,
            self.text,
            self.created_at,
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
            self.photo_count,
            self.video_count,
            self.media_urls,
            self.source_type,
            self.source_name,
        ]


# Excel header row matching to_excel_row() order
EXCEL_HEADERS = [
    "Post ID",
    "Post URL",
    "Author Name",
    "Author Profile URL",
    "Post Text",
    "Created At",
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
    "Photo Count",
    "Video Count",
    "Media URLs",
    "Source Type",
    "Source Name",
]
