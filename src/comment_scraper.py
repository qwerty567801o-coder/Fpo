"""Comment and reply scraper.

Uses GraphQL API to fetch all comments and nested replies for a post.
Comments use cursor-based pagination via CommentsListComponentsPaginationQuery.
Replies use expansion tokens via Depth1CommentsListPaginationQuery.
"""

from __future__ import annotations

import logging
from typing import Optional

from .constants import DOC_IDS, FRIENDLY_NAMES
from .models import CommentData

log = logging.getLogger(__name__)


class CommentScraper:
    """Fetches comments and replies for Facebook posts."""

    def __init__(self, graphql_engine, rate_limiter=None):
        self.engine = graphql_engine
        self.rate_limiter = rate_limiter
        self._total_comments = 0
        self._total_replies = 0

    async def fetch_comments(
        self, feedback_id: str, max_comments: int = 0
    ) -> list[CommentData]:
        """Fetch all comments for a post using its feedback_id.
        
        Args:
            feedback_id: The feedback ID from the post node
            max_comments: Maximum comments to fetch (0 = unlimited)
            
        Returns:
            List of CommentData with nested replies
        """
        if not feedback_id:
            return []

        comments = []
        cursor = None
        page_num = 0

        while True:
            page_num += 1
            variables = {
                "commentsAfterCount": -1,
                "commentsAfterCursor": cursor,
                "commentsIntentToken": "REVERSE_CHRONOLOGICAL_UNFILTERED_INTENT_V1",
                "feedLocation": "DEDICATED_COMMENTING_SURFACE",
                "focusCommentID": None,
                "scale": 2,
                "useDefaultActor": False,
                "id": feedback_id,
            }

            response = await self.engine.request_json(
                doc_id=DOC_IDS["COMMENTS"],
                variables=variables,
                friendly_name=FRIENDLY_NAMES["COMMENTS"],
            )

            if not response:
                break

            # Extract comments from response
            comments_block = (
                response.get("data", {})
                .get("node", {})
                .get("comment_rendering_instance_for_feed_location", {})
                .get("comments", {})
            )

            edges = comments_block.get("edges", [])
            if not edges:
                break

            for edge in edges:
                node = edge.get("node", {})
                fb = node.get("feedback", {})

                # Extract reaction count
                reactors = fb.get("reactors", {})
                total_reactions = reactors.get("count_reduced", "0")

                comment = CommentData(
                    text=(node.get("body") or {}).get("text", ""),
                    author_name=(node.get("author", {}) or {}).get("name", ""),
                    reaction_count=str(total_reactions),
                    feedback_id=fb.get("id", ""),
                    expansion_token=(
                        fb.get("expansion_info", {}).get("expansion_token", "")
                    ),
                )

                # Fetch replies for this comment
                if comment.feedback_id and comment.expansion_token:
                    comment.replies = await self._fetch_replies(comment)

                comments.append(comment)
                self._total_comments += 1

                if max_comments > 0 and len(comments) >= max_comments:
                    break

            if max_comments > 0 and len(comments) >= max_comments:
                break

            # Get next cursor
            cursor = (
                comments_block.get("page_info", {}).get("end_cursor")
            )
            if not cursor:
                break

            if self.rate_limiter:
                await self.rate_limiter.media_delay()

        log.info(
            f"  💬 Fetched {len(comments)} comments, "
            f"{self._total_replies} replies"
        )
        return comments

    async def _fetch_replies(self, comment: CommentData) -> list[CommentData]:
        """Fetch replies for a single comment."""
        variables = {
            "clientKey": None,
            "expansionToken": comment.expansion_token,
            "feedLocation": "POST_PERMALINK_DIALOG",
            "focusCommentID": None,
            "scale": 2,
            "useDefaultActor": False,
            "id": comment.feedback_id,
        }

        response = await self.engine.request_json(
            doc_id=DOC_IDS["REPLIES"],
            variables=variables,
            friendly_name=FRIENDLY_NAMES["REPLIES"],
        )

        if not response:
            return []

        replies = []
        edges = (
            response.get("data", {})
            .get("node", {})
            .get("replies_connection", {})
            .get("edges", [])
        )

        for edge in edges:
            node = edge.get("node", {})
            fb = node.get("feedback", {})

            reactors = fb.get("reactors", {})
            total_reactions = reactors.get("count_reduced", "0")

            reply = CommentData(
                text=(node.get("body") or {}).get("text", ""),
                author_name=(node.get("author", {}) or {}).get("name", ""),
                reaction_count=str(total_reactions),
            )
            replies.append(reply)
            self._total_replies += 1

        return replies

    def get_stats(self) -> dict:
        """Return comment scraper statistics."""
        return {
            "total_comments": self._total_comments,
            "total_replies": self._total_replies,
        }
