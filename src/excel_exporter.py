"""Multi-sheet Excel exporter with photo support.

Exports scraped post data to Excel format with:
- Auto-sheet splitting when rows exceed Excel's 1,048,576 limit
- Photo URLs as clickable hyperlinks or embedded thumbnails
- Formatted headers with auto-column-width
- Optional comments sub-sheet
"""

from __future__ import annotations

import io
import logging
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from .constants import EXCEL_MAX_ROWS_PER_SHEET, EXCEL_SHEET_PREFIX
from .models import PostData, EXCEL_HEADERS

log = logging.getLogger(__name__)

# Header styling
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
HEADER_FILL = PatternFill(start_color="1877F2", end_color="1877F2", fill_type="solid")
HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
HEADER_BORDER = Border(
    bottom=Side(style="thin", color="000000"),
    right=Side(style="thin", color="CCCCCC"),
)

# Data styling
DATA_ALIGNMENT = Alignment(vertical="top", wrap_text=True)
LINK_FONT = Font(color="1155CC", underline="single")


class ExcelExporter:
    """Exports Facebook post data to Excel with multi-sheet support."""

    def __init__(self, photo_mode: str = "hyperlinks"):
        """
        Args:
            photo_mode: How to handle photos in Excel.
                - "hyperlinks": Photo URLs as clickable links
                - "embedded": Download and embed thumbnails (slower)
                - "none": No photos in Excel
        """
        self.photo_mode = photo_mode
        self._workbook = Workbook()
        self._current_sheet = None
        self._current_sheet_num = 1
        self._current_row = 0
        self._total_rows = 0

        # Initialize first sheet
        self._init_sheet()

    def _init_sheet(self) -> None:
        """Initialize a new sheet with headers."""
        if self._current_sheet_num == 1:
            # Use the default sheet for the first one
            self._current_sheet = self._workbook.active
            self._current_sheet.title = f"{EXCEL_SHEET_PREFIX}_1"
        else:
            self._current_sheet = self._workbook.create_sheet(
                f"{EXCEL_SHEET_PREFIX}_{self._current_sheet_num}"
            )

        # Write headers
        for col_idx, header in enumerate(EXCEL_HEADERS, 1):
            cell = self._current_sheet.cell(row=1, column=col_idx, value=header)
            cell.font = HEADER_FONT
            cell.fill = HEADER_FILL
            cell.alignment = HEADER_ALIGNMENT
            cell.border = HEADER_BORDER

        # Set column widths
        column_widths = {
            1: 18,   # Post ID
            2: 40,   # Post URL
            3: 20,   # Author Name
            4: 35,   # Author Profile URL
            5: 60,   # Post Text
            6: 22,   # Created At
            7: 14,   # Total Reactions
            8: 10,   # Like
            9: 10,   # Love
            10: 10,  # Haha
            11: 10,  # Wow
            12: 10,  # Sad
            13: 10,  # Angry
            14: 10,  # Care
            15: 14,  # Comment Count
            16: 12,  # Share Count
            17: 12,  # Photo Count
            18: 12,  # Video Count
            19: 60,  # Media URLs
            20: 12,  # Source Type
            21: 25,  # Source Name
        }
        for col, width in column_widths.items():
            self._current_sheet.column_dimensions[
                get_column_letter(col)
            ].width = width

        # Freeze header row
        self._current_sheet.freeze_panes = "A2"

        self._current_row = 1  # Header is row 1
        log.info(f"📊 Initialized sheet: {EXCEL_SHEET_PREFIX}_{self._current_sheet_num}")

    def add_post(self, post: PostData) -> None:
        """Add a post to the Excel workbook.
        
        Automatically creates a new sheet if the current one is full.
        """
        # Check if we need a new sheet
        if self._current_row >= EXCEL_MAX_ROWS_PER_SHEET:
            self._current_sheet_num += 1
            self._init_sheet()
            log.info(
                f"📑 Sheet limit reached. Created new sheet: "
                f"{EXCEL_SHEET_PREFIX}_{self._current_sheet_num}"
            )

        self._current_row += 1
        self._total_rows += 1
        row_data = post.to_excel_row()

        for col_idx, value in enumerate(row_data, 1):
            cell = self._current_sheet.cell(
                row=self._current_row, column=col_idx, value=value
            )
            cell.alignment = DATA_ALIGNMENT

        # Add hyperlinks for URLs
        # Post URL (column 2)
        if post.post_url:
            cell = self._current_sheet.cell(row=self._current_row, column=2)
            try:
                cell.hyperlink = post.post_url
                cell.font = LINK_FONT
            except Exception:
                pass

        # Author Profile URL (column 4)
        if post.author.profile_url:
            cell = self._current_sheet.cell(row=self._current_row, column=4)
            try:
                cell.hyperlink = post.author.profile_url
                cell.font = LINK_FONT
            except Exception:
                pass

        # Media URLs as hyperlinks (if mode is hyperlinks)
        if self.photo_mode == "hyperlinks" and post.media:
            media_cell = self._current_sheet.cell(row=self._current_row, column=19)
            # Add individual photo hyperlinks in extra columns
            for i, media_item in enumerate(post.media[:10]):  # Max 10 media links
                extra_col = len(EXCEL_HEADERS) + 1 + i
                cell = self._current_sheet.cell(
                    row=self._current_row,
                    column=extra_col,
                    value=media_item.url,
                )
                try:
                    cell.hyperlink = media_item.url
                    cell.font = LINK_FONT
                except Exception:
                    pass

                # Add header for the extra column if on first data row of sheet
                header_cell = self._current_sheet.cell(row=1, column=extra_col)
                if not header_cell.value:
                    header_cell.value = f"Media {i + 1} URL"
                    header_cell.font = HEADER_FONT
                    header_cell.fill = HEADER_FILL
                    header_cell.alignment = HEADER_ALIGNMENT
                    self._current_sheet.column_dimensions[
                        get_column_letter(extra_col)
                    ].width = 50

    def add_comments_sheet(self, posts: list[PostData]) -> None:
        """Add a separate sheet for comments data."""
        posts_with_comments = [p for p in posts if p.comments]
        if not posts_with_comments:
            return

        sheet = self._workbook.create_sheet("Comments")
        headers = [
            "Post ID", "Comment Author", "Comment Text",
            "Reactions", "Reply Author", "Reply Text", "Reply Reactions",
        ]
        for col_idx, header in enumerate(headers, 1):
            cell = sheet.cell(row=1, column=col_idx, value=header)
            cell.font = HEADER_FONT
            cell.fill = HEADER_FILL
            cell.alignment = HEADER_ALIGNMENT

        row = 1
        for post in posts_with_comments:
            for comment in post.comments:
                row += 1
                sheet.cell(row=row, column=1, value=post.post_id)
                sheet.cell(row=row, column=2, value=comment.author_name)
                sheet.cell(row=row, column=3, value=comment.text)
                sheet.cell(row=row, column=4, value=comment.reaction_count)

                for reply in comment.replies:
                    reply_data = reply if isinstance(reply, dict) else reply.to_dict() if hasattr(reply, 'to_dict') else {}
                    if isinstance(reply, CommentData):
                        sheet.cell(row=row, column=5, value=reply.author_name)
                        sheet.cell(row=row, column=6, value=reply.text)
                        sheet.cell(row=row, column=7, value=reply.reaction_count)
                    elif isinstance(reply_data, dict):
                        sheet.cell(row=row, column=5, value=reply_data.get("author_name", ""))
                        sheet.cell(row=row, column=6, value=reply_data.get("text", ""))
                        sheet.cell(row=row, column=7, value=reply_data.get("reaction_count", ""))
                    row += 1

        # Set column widths
        widths = [18, 20, 60, 12, 20, 60, 12]
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = width

        sheet.freeze_panes = "A2"
        log.info(f"📊 Added Comments sheet with {row - 1} rows")

    def save_to_bytes(self) -> bytes:
        """Save the workbook to bytes for storage."""
        buffer = io.BytesIO()
        self._workbook.save(buffer)
        buffer.seek(0)
        return buffer.read()

    def get_stats(self) -> dict:
        """Return exporter statistics."""
        return {
            "total_rows": self._total_rows,
            "total_sheets": self._current_sheet_num,
            "photo_mode": self.photo_mode,
        }
