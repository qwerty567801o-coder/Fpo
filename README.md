# Facebook Posts Scraper — Apify Actor

🚀 **Unlimited** Facebook post scraper that works with **pages**, **groups**, and **profiles** — including **private** ones.

Uses Facebook's internal GraphQL API (pure HTTP, no browser) for maximum speed and reliability, with **random cooldowns** to avoid detection.

## ✨ Features

- **No post limit** — scrape thousands of posts with cursor-based pagination
- **Private content** — access private groups/profiles via authenticated cookies
- **All target types** — Pages, Groups, Profiles (auto-detected from URL)
- **High-res photos** — extracts full-resolution images including albums with 5+ photos
- **Reaction breakdown** — Like, Love, Haha, Wow, Sad, Angry, Care counts
- **Comments & replies** — optional deep comment scraping with nested replies
- **Excel export** — multi-sheet Excel with auto-splitting at row limits
- **Anti-detection** — random cooldowns every 1-5 posts to avoid rate limiting
- **Proxy support** — works with custom HTTP proxies
- **No browser needed** — pure HTTP/GraphQL API, minimal resource usage

## 🔑 How to Get Your Credentials

### Getting Cookies

1. Open **Facebook** in Chrome and log in
2. Press `F12` to open DevTools
3. Go to **Application** tab → **Cookies** → `www.facebook.com`
4. Copy these cookie values:
   - `c_user` — your numeric user ID
   - `xs` — session token
   - `datr` — device token
   - `fr` — tracking token
5. Paste in this format: `c_user=123456; xs=abc123; datr=def456; fr=ghi789`

### Getting fb_dtsg Token

1. With DevTools open, go to **Network** tab
2. Click anything on Facebook (or refresh the page)
3. Filter by `graphql` in the search bar
4. Click any POST request → **Payload** tab
5. Find `fb_dtsg` in the form data and copy its value

## 📋 Supported URL Formats

| Type | URL Format | Private? |
|------|-----------|----------|
| Page | `https://www.facebook.com/PageName` | ✅ |
| Page | `https://www.facebook.com/PageName/posts` | ✅ |
| Group | `https://www.facebook.com/groups/123456` | ✅ (if member) |
| Group | `https://www.facebook.com/groups/groupname` | ✅ (if member) |
| Profile | `https://www.facebook.com/profile.php?id=123` | ✅ (if friend) |
| Profile | `https://www.facebook.com/username` | ✅ (if friend) |

> **Private content**: Works as long as the account whose cookies you provide has access to that page/group/profile.

## ⚙️ Input Configuration

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `targetUrl` | ✅ | — | Facebook page/group/profile URL |
| `cookies` | ✅ | — | Cookie string from browser |
| `fbDtsg` | ✅ | — | CSRF token from Facebook |
| `maxPosts` | ❌ | `0` (unlimited) | Max posts to scrape |
| `includeComments` | ❌ | `false` | Scrape comments + replies |
| `includeMedia` | ❌ | `true` | Extract photo/video URLs |
| `skipReels` | ❌ | `true` | Skip reel/video posts |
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
