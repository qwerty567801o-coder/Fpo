"""Google Drive uploader with multi-account rotation.

Uploads scraped Facebook media (photos, videos, reels) and Excel reports
to Google Drive using service account credentials. Supports multiple
accounts with automatic rotation when storage quota is exceeded.

Folder hierarchy:
    [Page] ABS-CBN News/          ← root folder (per source)
        post_abc123/              ← subfolder per post
            photo_1.jpg
            video_1.mp4
        posts_export.xlsx         ← Excel report

Part numbering on quota exhaustion:
    Account 1:  [Page] ABS-CBN News → renamed to [Page] ABS-CBN News - Part 1
    Account 2:  [Page] ABS-CBN News - Part 2  (new root)
"""

from __future__ import annotations

import asyncio
import io
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

import httpx
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
DRIVE_FILE_LINK = "https://drive.google.com/file/d/{file_id}/view"
DRIVE_FOLDER_LINK = "https://drive.google.com/drive/folders/{folder_id}"
FOLDER_MIME = "application/vnd.google-apps.folder"
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Characters illegal in Google Drive folder names (Windows-style list)
_SANITIZE_RE = re.compile(r'[\\/:*?"<>|]')

# Max folder name length including the "[Type] " prefix
MAX_FOLDER_NAME_LENGTH = 100

# Retry settings for transient errors
MAX_UPLOAD_RETRIES = 3
RETRY_BASE_DELAY = 2.0  # seconds

# httpx timeout for downloading media from Facebook CDN
DOWNLOAD_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class AccountState:
    """Tracks state for a single Google service account."""

    credentials_dict: dict
    service: object = None  # googleapiclient Resource
    email: str = ""
    root_folder_id: str = ""
    bytes_uploaded: int = 0
    files_uploaded: int = 0
    is_full: bool = False


@dataclass
class UploadStats:
    """Aggregate upload statistics across all accounts."""

    total_files: int = 0
    total_bytes: int = 0
    total_posts: int = 0
    accounts_used: int = 0
    accounts_exhausted: int = 0
    failed_uploads: int = 0
    current_account_email: str = ""
    current_part: int = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sanitize_folder_name(name: str) -> str:
    """Remove illegal characters from a folder name.

    Args:
        name: Raw folder/source name.

    Returns:
        Sanitised string safe for Google Drive.
    """
    sanitized = _SANITIZE_RE.sub("", name).strip()
    # Collapse multiple spaces left by removed characters
    sanitized = re.sub(r"\s{2,}", " ", sanitized)
    return sanitized or "Untitled"


def _build_root_folder_name(
    source_name: str,
    source_type: str,
    part: Optional[int] = None,
) -> str:
    """Build the root folder name with type prefix and optional part suffix.

    Examples:
        >>> _build_root_folder_name("ABS-CBN News", "page")
        '[Page] ABS-CBN News'
        >>> _build_root_folder_name("ABS-CBN News", "page", part=2)
        '[Page] ABS-CBN News - Part 2'

    Args:
        source_name: Human-readable source name.
        source_type: One of 'page', 'group', 'profile'.
        part: Optional part number for multi-account splits.

    Returns:
        Formatted folder name, truncated to MAX_FOLDER_NAME_LENGTH.
    """
    type_labels = {
        "page": "Page",
        "group": "Group",
        "profile": "Profile",
    }
    label = type_labels.get(source_type.lower(), source_type.capitalize())
    prefix = f"[{label}] "

    suffix = f" - Part {part}" if part else ""
    max_name_len = MAX_FOLDER_NAME_LENGTH - len(prefix) - len(suffix)

    clean_name = _sanitize_folder_name(source_name)
    if len(clean_name) > max_name_len:
        clean_name = clean_name[:max_name_len].rstrip()
        log.warning(f"✂️ Folder name truncated to fit {MAX_FOLDER_NAME_LENGTH} chars")

    return f"{prefix}{clean_name}{suffix}"


def _guess_extension(url: str, content_type: str = "") -> str:
    """Guess file extension from URL path or Content-Type header.

    Args:
        url: The source URL.
        content_type: Optional MIME type from response headers.

    Returns:
        Extension including leading dot, e.g. '.jpg'.
    """
    # Try Content-Type first
    if content_type:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if ext:
            return ext

    # Fall back to URL path
    path = url.split("?")[0]
    dot_pos = path.rfind(".")
    if dot_pos != -1:
        ext = path[dot_pos:]
        if 2 <= len(ext) <= 6:
            return ext

    return ".bin"


def _is_quota_exceeded(error: Exception) -> bool:
    """Check whether an error indicates Drive storage quota exhaustion.

    Args:
        error: The caught exception.

    Returns:
        True if the error signals 'storageQuotaExceeded'.
    """
    error_str = str(error).lower()
    return "storagequotaexceeded" in error_str or "storage quota" in error_str


# ---------------------------------------------------------------------------
# Main uploader class
# ---------------------------------------------------------------------------

class GDriveUploader:
    """Google Drive uploader with multi-account rotation.

    Uploads media files and Excel reports to Google Drive, organising them
    into per-source folders with per-post subfolders. When a service account
    runs out of storage, the uploader automatically renames the current root
    folder to "Part N" and creates a new root on the next account.

    Args:
        credentials_list: List of Google service account credential dicts.
        source_name: Human-readable name of the Facebook source (page/group/profile).
        source_type: One of ``'page'``, ``'group'``, or ``'profile'``.
    """

    def __init__(
        self,
        credentials_list: list[dict],
        source_name: str,
        source_type: str,
    ) -> None:
        if not credentials_list:
            raise ValueError("credentials_list must contain at least one credential dict")
        if source_type.lower() not in ("page", "group", "profile"):
            raise ValueError(f"source_type must be 'page', 'group', or 'profile', got '{source_type}'")

        self._credentials_list = credentials_list
        self._source_name = source_name
        self._source_type = source_type.lower()

        # Account pool
        self._accounts: list[AccountState] = []
        self._current_index: int = 0
        self._current_part: int = 1

        # Stats
        self._stats = UploadStats()
        self._initialized = False

        # Optional callback when an account fills up: fn(email: str) -> None
        self.on_account_full_callback: Optional[Callable[[str], None]] = None

        # Shared httpx client for downloading media from CDN
        self._http_client: Optional[httpx.AsyncClient] = None

        # Flag for lazy source name update (set from __main__.py once source name is known)
        self._source_name_updated: bool = False

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def _current_account(self) -> AccountState:
        """Return the currently active account state."""
        return self._accounts[self._current_index]

    @property
    def current_email(self) -> str:
        """Email of the currently active service account."""
        if not self._accounts:
            return ""
        return self._current_account.email

    @property
    def current_folder_id(self) -> str:
        """Root folder ID on the current account."""
        if not self._accounts:
            return ""
        return self._current_account.root_folder_id

    # ------------------------------------------------------------------
    # Source name update
    # ------------------------------------------------------------------

    def update_source_name(self, source_name: str) -> None:
        """Update the source name used for folder naming.

        Called once the scraper has resolved the real page/group/profile name.
        Note: this does NOT rename already-created folders.

        Args:
            source_name: The resolved human-readable name.
        """
        self._source_name = source_name
        self._source_name_updated = True
        log.info(f"📁 GDrive source name updated: {source_name}")

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """Create Drive services for all accounts and set up the root folder.

        Builds ``google.oauth2`` credentials and ``googleapiclient`` service
        objects for each credential dict, then creates the root folder on the
        first account.

        Raises:
            RuntimeError: If no valid accounts could be initialised.
        """
        log.info("📁 Initialising Google Drive uploader...")

        for idx, cred_dict in enumerate(self._credentials_list):
            try:
                creds = Credentials.from_service_account_info(
                    cred_dict, scopes=DRIVE_SCOPES
                )
                # Build the Drive service in a thread to avoid blocking the loop
                service = await asyncio.to_thread(
                    build, "drive", "v3", credentials=creds, cache_discovery=False
                )
                email = cred_dict.get("client_email", f"account-{idx}")

                account = AccountState(
                    credentials_dict=cred_dict,
                    service=service,
                    email=email,
                )
                self._accounts.append(account)
                log.info(f"  ✅ Account #{idx + 1} ready: {email}")

            except Exception as exc:
                log.error(f"  ❌ Failed to initialise account #{idx + 1}: {exc}")

        if not self._accounts:
            raise RuntimeError("No valid Google Drive service accounts could be initialised")

        self._stats.accounts_used = 1
        self._stats.current_account_email = self._current_account.email

        # Create root folder on first account
        await self._create_root_folder()

        # Initialise shared HTTP client
        self._http_client = httpx.AsyncClient(
            timeout=DOWNLOAD_TIMEOUT,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

        self._initialized = True
        log.info(
            f"📁 Drive uploader ready — {len(self._accounts)} account(s), "
            f"root folder: {self._current_account.root_folder_id}"
        )

    async def _create_root_folder(self, part: Optional[int] = None) -> str:
        """Create the root folder on the current account.

        Args:
            part: Optional part number (used after rotation).

        Returns:
            The Google Drive folder ID of the newly created root.
        """
        folder_name = _build_root_folder_name(
            self._source_name, self._source_type, part=part
        )
        account = self._current_account

        metadata = {
            "name": folder_name,
            "mimeType": FOLDER_MIME,
        }

        result = await asyncio.to_thread(
            account.service.files()
            .create(body=metadata, fields="id")
            .execute
        )
        folder_id = result["id"]
        account.root_folder_id = folder_id

        # Make the folder publicly readable so links work without auth
        await self._share_folder(folder_id)

        log.info(f"  📂 Created root folder: {folder_name} ({folder_id})")
        return folder_id

    async def _share_folder(self, folder_id: str) -> None:
        """Make a folder publicly viewable via link.

        Args:
            folder_id: The Google Drive folder ID to share.
        """
        account = self._current_account
        permission = {
            "type": "anyone",
            "role": "reader",
        }
        try:
            await asyncio.to_thread(
                account.service.permissions()
                .create(fileId=folder_id, body=permission, fields="id")
                .execute
            )
        except HttpError as exc:
            log.warning(f"  ⚠️ Could not set public sharing on {folder_id}: {exc}")

    # ------------------------------------------------------------------
    # Upload: post media
    # ------------------------------------------------------------------

    async def upload_post_media(
        self, post_code: str, media_urls: list[str]
    ) -> str:
        """Download media from Facebook CDN and upload to a per-post subfolder.

        Creates a subfolder named ``post_code`` under the root folder,
        downloads each URL, then uploads the binary content to Drive.

        Args:
            post_code: Unique identifier for the post (used as subfolder name).
            media_urls: List of direct media URLs to download and re-upload.

        Returns:
            Public link to the post subfolder on Google Drive.
        """
        if not self._initialized:
            raise RuntimeError("GDriveUploader.initialize() must be called first")

        if not media_urls:
            log.debug(f"  ⏭️ No media URLs for post {post_code}, skipping")
            return ""

        # Create post subfolder
        subfolder_id = await self._create_subfolder(post_code)
        uploaded = 0

        for idx, url in enumerate(media_urls, start=1):
            try:
                file_bytes, content_type = await self._download_media(url)
                if not file_bytes:
                    continue

                ext = _guess_extension(url, content_type)
                filename = f"media_{idx}{ext}"
                mime = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"

                await self.upload_file(file_bytes, filename, mime, subfolder_id)
                uploaded += 1

            except Exception as exc:
                log.warning(f"  ⚠️ Failed to upload media #{idx} for {post_code}: {exc}")
                self._stats.failed_uploads += 1

        self._stats.total_posts += 1
        log.info(
            f"  📤 Post {post_code}: uploaded {uploaded}/{len(media_urls)} files → "
            f"{DRIVE_FOLDER_LINK.format(folder_id=subfolder_id)}"
        )
        return DRIVE_FOLDER_LINK.format(folder_id=subfolder_id)

    async def _create_subfolder(self, name: str) -> str:
        """Create a subfolder inside the current root folder.

        Args:
            name: Subfolder name (typically the post code).

        Returns:
            The Google Drive folder ID.
        """
        account = self._current_account
        metadata = {
            "name": _sanitize_folder_name(name),
            "mimeType": FOLDER_MIME,
            "parents": [account.root_folder_id],
        }
        result = await asyncio.to_thread(
            account.service.files()
            .create(body=metadata, fields="id")
            .execute
        )
        return result["id"]

    async def _download_media(self, url: str) -> tuple[bytes, str]:
        """Download media bytes from a Facebook CDN URL.

        Args:
            url: Direct URL to the media file.

        Returns:
            Tuple of (file_bytes, content_type). Returns (b'', '') on failure.
        """
        if not self._http_client:
            return b"", ""

        try:
            response = await self._http_client.get(url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            return response.content, content_type

        except httpx.HTTPStatusError as exc:
            log.warning(f"  ⚠️ HTTP {exc.response.status_code} downloading {url[:80]}...")
            return b"", ""
        except httpx.TimeoutException:
            log.warning(f"  ⏱️ Timeout downloading {url[:80]}...")
            return b"", ""
        except Exception as exc:
            log.warning(f"  ⚠️ Download error: {exc}")
            return b"", ""

    # ------------------------------------------------------------------
    # Upload: single file
    # ------------------------------------------------------------------

    async def upload_file(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        parent_folder_id: str,
    ) -> str:
        """Upload a single file to Google Drive with automatic quota rotation.

        If a ``storageQuotaExceeded`` error occurs, the uploader rotates to
        the next service account and retries the upload.

        Args:
            file_bytes: Raw file content.
            filename: Target filename on Drive.
            mime_type: MIME type of the file.
            parent_folder_id: Drive folder ID to upload into.

        Returns:
            Public link to the uploaded file.

        Raises:
            RuntimeError: If all accounts are exhausted or upload fails
                after retries.
        """
        for attempt in range(MAX_UPLOAD_RETRIES):
            try:
                file_link = await self._upload_file_impl(
                    file_bytes, filename, mime_type, parent_folder_id
                )
                return file_link

            except HttpError as exc:
                if _is_quota_exceeded(exc):
                    log.warning(
                        f"  💾 Storage quota exceeded on {self.current_email}, "
                        f"rotating account..."
                    )
                    rotated = await self.rotate_account()
                    if not rotated:
                        raise RuntimeError(
                            "All Google Drive accounts exhausted — no storage remaining"
                        )
                    # After rotation, parent folder changed — use the new root
                    parent_folder_id = self._current_account.root_folder_id
                    continue

                # Transient Drive API error — retry with backoff
                if attempt < MAX_UPLOAD_RETRIES - 1:
                    delay = RETRY_BASE_DELAY * (2 ** attempt)
                    log.warning(
                        f"  🔄 Upload error (attempt {attempt + 1}), "
                        f"retrying in {delay:.0f}s: {exc}"
                    )
                    await asyncio.sleep(delay)
                else:
                    raise

            except Exception as exc:
                if _is_quota_exceeded(exc):
                    log.warning(
                        f"  💾 Storage quota exceeded on {self.current_email}, "
                        f"rotating account..."
                    )
                    rotated = await self.rotate_account()
                    if not rotated:
                        raise RuntimeError(
                            "All Google Drive accounts exhausted — no storage remaining"
                        )
                    parent_folder_id = self._current_account.root_folder_id
                    continue
                raise

        raise RuntimeError(f"Failed to upload {filename} after {MAX_UPLOAD_RETRIES} attempts")

    async def _upload_file_impl(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        parent_folder_id: str,
    ) -> str:
        """Internal: perform the actual Drive API upload.

        Args:
            file_bytes: Raw file content.
            filename: Target filename.
            mime_type: MIME type.
            parent_folder_id: Parent folder Drive ID.

        Returns:
            Public link to the uploaded file.
        """
        account = self._current_account

        metadata = {
            "name": filename,
            "parents": [parent_folder_id],
        }
        media = MediaIoBaseUpload(
            io.BytesIO(file_bytes),
            mimetype=mime_type,
            resumable=len(file_bytes) > 5 * 1024 * 1024,  # resumable for >5 MB
        )

        result = await asyncio.to_thread(
            account.service.files()
            .create(body=metadata, media_body=media, fields="id,size")
            .execute
        )

        file_id = result["id"]
        file_size = int(result.get("size", len(file_bytes)))

        # Update stats
        account.bytes_uploaded += file_size
        account.files_uploaded += 1
        self._stats.total_files += 1
        self._stats.total_bytes += file_size

        return DRIVE_FILE_LINK.format(file_id=file_id)

    # ------------------------------------------------------------------
    # Upload: Excel
    # ------------------------------------------------------------------

    async def upload_excel(self, excel_bytes: bytes, filename: str) -> str:
        """Upload an Excel workbook to the root folder.

        Args:
            excel_bytes: Raw .xlsx file content.
            filename: Target filename (e.g. ``'posts_export.xlsx'``).

        Returns:
            Public link to the uploaded Excel file.
        """
        log.info(f"  📊 Uploading Excel report: {filename}")
        link = await self.upload_file(
            excel_bytes, filename, EXCEL_MIME, self._current_account.root_folder_id
        )
        log.info(f"  ✅ Excel uploaded → {link}")
        return link

    # ------------------------------------------------------------------
    # Quota & account rotation
    # ------------------------------------------------------------------

    async def check_quota(self) -> int:
        """Return remaining storage bytes on the current account.

        Queries the Drive ``about`` endpoint for storage quota information.

        Returns:
            Remaining bytes available, or ``-1`` if the query fails.
        """
        account = self._current_account
        try:
            about = await asyncio.to_thread(
                account.service.about()
                .get(fields="storageQuota")
                .execute
            )
            quota = about.get("storageQuota", {})
            limit = int(quota.get("limit", 0))
            usage = int(quota.get("usage", 0))

            remaining = limit - usage if limit > 0 else -1
            log.info(
                f"  💾 Quota for {account.email}: "
                f"{usage / 1e9:.2f} GB used / {limit / 1e9:.2f} GB total "
                f"({remaining / 1e9:.2f} GB remaining)"
            )
            return remaining

        except Exception as exc:
            log.warning(f"  ⚠️ Could not check quota for {account.email}: {exc}")
            return -1

    async def rotate_account(self) -> bool:
        """Switch to the next available service account.

        Renames the current root folder to include a "Part N" suffix, marks
        the current account as full, advances to the next account, and
        creates a new root folder there with "Part N+1".

        Returns:
            True if rotation succeeded, False if all accounts are exhausted.
        """
        current = self._current_account
        current.is_full = True
        self._stats.accounts_exhausted += 1

        log.warning(f"  🔄 Account full: {current.email}")

        # Rename current folder to "Part N"
        await self._rename_folder_with_part(current, self._current_part)

        # Notify via callback if set
        if self.on_account_full_callback:
            try:
                self.on_account_full_callback(current.email)
            except Exception as exc:
                log.warning(f"  ⚠️ Account-full callback error: {exc}")

        # Find next available account
        next_index = self._current_index + 1
        while next_index < len(self._accounts):
            if not self._accounts[next_index].is_full:
                break
            next_index += 1

        if next_index >= len(self._accounts):
            log.error("  ❌ All Google Drive accounts exhausted!")
            return False

        self._current_index = next_index
        self._current_part += 1
        self._stats.accounts_used += 1
        self._stats.current_part = self._current_part
        self._stats.current_account_email = self._current_account.email

        # Create new root folder on the new account with part number
        await self._create_root_folder(part=self._current_part)

        log.info(
            f"  ✅ Rotated to account #{next_index + 1}: {self._current_account.email} "
            f"(Part {self._current_part})"
        )
        return True

    async def _rename_folder_with_part(
        self, account: AccountState, part: int
    ) -> None:
        """Rename an existing root folder to include a part number.

        Args:
            account: The account whose root folder to rename.
            part: The part number to append.
        """
        new_name = _build_root_folder_name(
            self._source_name, self._source_type, part=part
        )
        try:
            await asyncio.to_thread(
                account.service.files()
                .update(fileId=account.root_folder_id, body={"name": new_name})
                .execute
            )
            log.info(f"  📝 Renamed folder → {new_name}")
        except HttpError as exc:
            log.warning(f"  ⚠️ Could not rename folder: {exc}")

    # ------------------------------------------------------------------
    # Stats
    # ------------------------------------------------------------------

    def get_stats(self) -> dict:
        """Return upload statistics across all accounts.

        Returns:
            Dictionary with aggregate upload metrics.
        """
        return {
            "total_uploads": self._stats.total_files,
            "total_files": self._stats.total_files,
            "total_bytes": self._stats.total_bytes,
            "total_bytes_human": _format_bytes(self._stats.total_bytes),
            "total_posts": self._stats.total_posts,
            "accounts_used": self._stats.accounts_used,
            "accounts_exhausted": self._stats.accounts_exhausted,
            "total_rotations": self._stats.accounts_exhausted,
            "accounts_total": len(self._accounts),
            "current_account": self._stats.current_account_email,
            "current_part": self._stats.current_part,
            "failed_uploads": self._stats.failed_uploads,
            "per_account": [
                {
                    "email": a.email,
                    "files_uploaded": a.files_uploaded,
                    "bytes_uploaded": a.bytes_uploaded,
                    "bytes_uploaded_human": _format_bytes(a.bytes_uploaded),
                    "is_full": a.is_full,
                    "root_folder_id": a.root_folder_id,
                }
                for a in self._accounts
            ],
        }

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    async def close(self) -> None:
        """Close the HTTP client and release resources."""
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
            log.info("📁 Drive uploader closed")


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def _format_bytes(num_bytes: int) -> str:
    """Format a byte count as a human-readable string.

    Args:
        num_bytes: Number of bytes.

    Returns:
        Formatted string, e.g. ``'1.23 GB'``.
    """
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num_bytes) < 1024.0:
            return f"{num_bytes:.2f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.2f} PB"
