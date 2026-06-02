"""Gmail notification module for Google Drive full alerts.

Sends email alerts when a Google Drive account runs out of storage,
so the user knows to free up space for the scraper to reuse the account.
"""

from __future__ import annotations

import base64
import logging
from email.mime.text import MIMEText
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

log = logging.getLogger(__name__)

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"


class GmailNotifier:
    """Sends Gmail alerts when a Google Drive account is full.

    Uses a Google service account with domain-wide delegation (or the
    ``gmail.send`` scope) to dispatch notification emails via the
    Gmail API.

    Args:
        credentials: A Google service account credential dict (the same
            JSON key object used for Drive access).
    """

    def __init__(self, credentials: dict) -> None:
        self._credentials = credentials

    def _build_service(self, delegate_email: str) -> Any:
        """Build an authorised Gmail API service delegated to *delegate_email*.

        The service account impersonates the target user so that the
        email appears to come from their own mailbox.
        """
        creds = Credentials.from_service_account_info(
            self._credentials,
            scopes=[GMAIL_SEND_SCOPE],
        )
        delegated_creds = creds.with_subject(delegate_email)
        return build("gmail", "v1", credentials=delegated_creds)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def send_full_alert(self, email: str, source_name: str) -> None:
        """Send a 'Drive is full' notification email.

        Args:
            email: Recipient (and sender) email address — the Google
                Workspace user whose Drive storage is exhausted.
            source_name: The Facebook source that was being scraped when
                the storage limit was hit.
        """
        subject = "⚠️ Google Drive Full — Facebook Scraper"
        body = (
            f"Your Google Drive storage for {email} is full.\n\n"
            f'The Facebook scraper was uploading data from "{source_name}" '
            f"and has automatically switched to the next account.\n\n"
            f"Please delete old scraper files to free up space so this "
            f"account can be reused."
        )

        try:
            service = self._build_service(email)

            message = MIMEText(body)
            message["to"] = email
            message["from"] = email
            message["subject"] = subject

            raw = base64.urlsafe_b64encode(
                message.as_bytes()
            ).decode("ascii")

            service.users().messages().send(
                userId="me",
                body={"raw": raw},
            ).execute()

            log.info(f"📧 Drive-full alert sent to {email}")

        except Exception as exc:
            log.warning(
                f"⚠️ Failed to send Drive-full alert to {email}: {exc}"
            )
