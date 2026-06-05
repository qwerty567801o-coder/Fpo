**Facebook Content Harvester — Apify Actor**

🚀 Powerful, unrestricted extractor for Facebook posts across pages, communities, and personal profiles — including restricted and private access.

Leverages Facebook’s native GraphQL endpoints through direct HTTP requests for lightning-fast performance and rock-solid stability. Built-in random delays help maintain stealth during extended runs.

✨ Key Capabilities

- Truly unlimited scraping — pull thousands of posts using smart cursor pagination
- Private & restricted access — works with authenticated sessions to view member-only groups and profiles
- Universal targeting — automatically handles Pages, Groups, and Profiles from any valid link
- Premium media — pulls original high-resolution photos, including full albums
- Detailed reactions — breaks down counts for Like, Love, Haha, Wow, Sad, Angry, and Care
- Optional deep comments — fetch comments and threaded replies when needed
- Clean Excel output — multi-tab spreadsheet with automatic file splitting for large datasets
- Stealth features — randomized pauses (1–5 posts) to minimize blocking risk
- Proxy ready — supports custom HTTP proxies
- Lightweight — pure API calls, no browser or heavy resources required

🔑 Obtaining Your Session Data

**Extracting Cookies**
1. Log into Facebook in Chrome
2. Open DevTools (F12)
3. Navigate to Application → Cookies → www.facebook.com
4. Copy these values:
   - `c_user` (your user ID)
   - `xs` (session token)
   - `datr` (device identifier)
   - `fr` (tracking token)
5. Combine them as: `c_user=123456; xs=abc123; datr=def456; fr=ghi789`

**Getting the fb_dtsg Token**
1. Keep DevTools open and switch to the Network tab
2. Interact with Facebook (scroll or refresh)
3. Filter requests by “graphql”
4. Open any POST request → Payload section
5. Copy the `fb_dtsg` value

📋 Compatible Link Formats

| Type     | Example Links                              | Private Access |
|----------|--------------------------------------------|----------------|
| Page     | `https://www.facebook.com/PageName`        | Yes            |
| Page     | `https://www.facebook.com/PageName/posts`  | Yes            |
| Group    | `https://www.facebook.com/groups/123456`   | Yes (if member)|
| Group    | `https://www.facebook.com/groups/name`     | Yes (if member)|
| Profile  | `https://www.facebook.com/profile.php?id=123` | Yes (if friend)|
| Profile  | `https://www.facebook.com/username`        | Yes (if friend)|

> **Note**: Private content is accessible as long as the account tied to your cookies has permission to view it.

⚙️ Input Parameters

| Field              | Required | Default      | Description |
|--------------------|----------|--------------|-----------|
| targetUrl          | Yes      | —            | Facebook page/group/profile link |
| cookies            | Yes      | —            | Full cookie string from your browser |
| fbDtsg             | Yes      | —            | CSRF token (`fb_dtsg`) |
| maxPosts           | No       | 0 (unlimited)| Maximum number of posts to collect |
| includeComments    | No       | false        | Enable full comment + reply scraping |
| includeMedia       | No       | true         | Download photo and video URLs |

Ready to extract rich Facebook data at scale with maximum reliability and minimal footprint| `skipReels` | ❌ | `true` | Skip reel/video posts |
| `minBatchSize` | ❌ | `1` | Min posts before cooldown |
| `maxBatchSize` | ❌ | `5` | Max posts before cooldown |
| `minCooldownSeconds` | ❌ | `3` | Min cooldown duration |
| `maxCooldownSeconds` | ❌ | `15` | Max cooldown duration |
| `proxyUrl` | ❌ | — | Custom proxy URL |
| `excelExport` | ❌ | `true` | Export to Excel file |
| `excelPhotoMode` | ❌ | `hyperlinks` | Photo handling in Excel |

## 📊 Output Format

### Dataset (JSON)

Each post is stored as a dataset item with these fields:

```json
{
  "post_id": "123456789",
  "post_url": "https://www.facebook.com/123456789",
  "author_name": "John Doe",
  "author_profile_url": "https://www.facebook.com/johndoe",
  "text": "Hello world! This is my post.",
  "created_at": "2024-01-15T14:30:00+00:00",
  "created_timestamp": 1705325400,
  "reaction_count": 42,
  "reactions_like": 30,
  "reactions_love": 5,
  "reactions_haha": 3,
  "reactions_wow": 2,
  "reactions_sad": 1,
  "reactions_angry": 0,
  "reactions_care": 1,
  "comment_count": 15,
  "share_count": 3,
  "photo_count": 2,
  "video_count": 0,
  "media_urls": "https://scontent.fbkk22-5.fna.fbcdn.net/..., ...",
  "media": [
    { "media_id": "111", "type": "photo", "url": "https://..." }
  ],
  "source_type": "page",
  "source_name": "Example Page",
  "scraped_at": "2024-01-20T10:00:00Z"
}
```

### Excel Export

- Multi-sheet: auto-creates new sheets when rows exceed 1,048,575
- Photo URLs as clickable hyperlinks
- Styled headers with auto-column-width
- Optional Comments sheet (if `includeComments` is enabled)

## 🛡️ Anti-Detection

The scraper uses multiple techniques to avoid Facebook's rate limiting:

1. **Random batch cooldowns**: Pauses for 3-15 seconds after every 1-5 posts (configurable)
2. **±25% jitter**: Adds randomness to delay durations
3. **Realistic headers**: Full Chrome-like headers including `sec-ch-ua`, `sec-fetch-*`
4. **Rate-limited pagination**: 1-2.5 second delays between page fetches
5. **Block detection**: Auto-detects HTTP 403/429/503 and checkpoint pages
6. **Retry with backoff**: Exponential retry on failures

## ⚠️ Disclaimer

This tool is provided for educational and research purposes. Scraping Facebook may violate their Terms of Service. Use responsibly and at your own risk. The author is not responsible for any consequences of using this tool.

## 📝 License

MIT License
