"""Constants and configuration for the Facebook Posts Scraper."""

import random

# =============================================================================
# GraphQL Endpoint
# =============================================================================
GRAPHQL_URL = "https://www.facebook.com/api/graphql/"

# =============================================================================
# GraphQL Document IDs
# These are Facebook's internal query identifiers for different data types.
# They may change over time as Facebook updates their frontend.
# =============================================================================
DOC_IDS = {
    # Page/Profile timeline posts
    "PROFILE_TIMELINE": "25430544756617998",  # ProfileCometTimelineFeedRefetchQuery
    
    # Group feed posts
    "GROUP_FEED": "25716860671307636",  # GroupsCometFeedRegularStoriesPaginationQuery
    
    # Comments on a post (paginated)
    "COMMENTS": "25550760954572974",  # CommentsListComponentsPaginationQuery
    
    # Replies to a comment (depth-1)
    "REPLIES": "26570577339199586",  # Depth1CommentsListPaginationQuery
    
    # Photo viewer (for albums with 5+ photos)
    "PHOTO_VIEWER": "26168653472729001",  # CometPhotoRootContentQuery
}

# =============================================================================
# GraphQL Friendly Names (for x-fb-friendly-name header)
# =============================================================================
FRIENDLY_NAMES = {
    "PROFILE_TIMELINE": "ProfileCometTimelineFeedRefetchQuery",
    "GROUP_FEED": "GroupsCometFeedRegularStoriesPaginationQuery",
    "COMMENTS": "CommentsListComponentsPaginationQuery",
    "REPLIES": "Depth1CommentsListPaginationQuery",
    "PHOTO_VIEWER": "CometPhotoRootContentQuery",
}

# =============================================================================
# Feed Location Constants
# =============================================================================
FEED_LOCATIONS = {
    "PROFILE_TIMELINE": "TIMELINE",
    "GROUP_FEED": "GROUP",
}

# =============================================================================
# Target Types
# =============================================================================
class TargetType:
    PAGE = "page"
    GROUP = "group"
    PROFILE = "profile"

# =============================================================================
# User Agent Pool
# Realistic Chrome user agents for rotation
# =============================================================================
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]


def get_random_user_agent() -> str:
    """Return a random user agent string."""
    return random.choice(USER_AGENTS)


def get_base_headers(user_agent: str | None = None, friendly_name: str | None = None) -> dict:
    """Build base headers for Facebook GraphQL requests."""
    ua = user_agent or get_random_user_agent()
    headers = {
        "user-agent": ua,
        "content-type": "application/x-www-form-urlencoded",
        "origin": "https://www.facebook.com",
        "referer": "https://www.facebook.com/",
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
    }
    if friendly_name:
        headers["x-fb-friendly-name"] = friendly_name
    return headers


# =============================================================================
# Block Detection Signals
# =============================================================================
BLOCK_STATUS_CODES = {403, 429, 503}
BLOCK_KEYWORDS = [
    "checkpoint",
    "login_required",
    "you must log in",
    "blocked",
    "temporarily blocked",
    "account has been disabled",
]

PROXY_ERROR_KEYWORDS = [
    "proxy",
    "407",
    "tunnel",
    "connection refused",
    "cannot connect to proxy",
    "eof occurred",
]

# =============================================================================
# Response Parsing
# =============================================================================
FB_RESPONSE_PREFIX = "for (;;);"

# =============================================================================
# Excel Constants
# =============================================================================
EXCEL_MAX_ROWS_PER_SHEET = 1_048_575  # Excel limit minus header row
EXCEL_SHEET_PREFIX = "Posts"

# =============================================================================
# Default Scraping Config
# =============================================================================
DEFAULT_REQUEST_TIMEOUT = 30  # seconds
DEFAULT_MAX_RETRIES = 5
DEFAULT_RETRY_BASE_DELAY = 2  # seconds (multiplied by attempt number)
DEFAULT_PAGINATION_DELAY = 1.5  # seconds between pagination requests
DEFAULT_MEDIA_DELAY = 0.5  # seconds between media downloads
MAX_IMAGES_PER_POST = 50  # safety limit for album traversal
MAX_EMPTY_RETRIES = 3  # retries for empty responses before giving up
