"""Multi-sheet Excel exporter with full post data support.

Exports ALL scraped post data to Excel format with:
- Auto-sheet splitting when rows exceed Excel's 1,048,576 limit
- Photo/media URLs as clickable hyperlinks
- Formatted headers with auto-column-width
- All post types, audience, feeling/activity, location, tags, etc.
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
from .models import PostData, CommentData, EXCEL_HEADERS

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
        self.photo_mode = photo_mode
        self._workbook = Workbook()
        self._current_sheet = None
        self._current_sheet_num = 1
        self._current_row = 0
        self._total_rows = 0
        self._init_sheet()

    def _init_sheet(self) -> None:
        """Initialize a new sheet with headers."""
        if self._current_sheet_num == 1:
            self._current_sheet = self._workbook.active
            self._current_sheet.title = f"{EXCEL_SHEET_PREFIX}_1"
        else:
            self._current_sheet = self._workbook.create_sheet(
                f"{EXCEL_SHEET_PREFIX}_{self._current_sheet_num}"
            )

        for col_idx, header in enumerate(EXCEL_HEADERS, 1):
            cell = self._current_sheet.cell(row=1, column=col_idx, value=header)
            cell.font = HEADER_FONT
            cell.fill = HEADER_FILL
            cell.alignment = HEADER_ALIGNMENT
            cell.border = HEADER_BORDER

        # Set column widths for all columns
        column_widths = {
            1: 18,   # Post ID
            2: 40,   # Post URL
            3: 14,   # Post Type
            4: 14,   # Audience
            5: 20,   # Author Name
            6: 35,   # Author Profile URL
            7: 60,   # Post Text
            8: 14,   # Date Posted
            9: 12,   # Time Posted
            10: 22,  # Created At (ISO)
            11: 14,  # Total Reactions
            12: 10,  # Like
            13: 10,  # Love
            14: 10,  # Haha
            15: 10,  # Wow
            16: 10,  # Sad
            17: 10,  # Angry
            18: 10,  # Care
            19: 14,  # Comment Count
            20: 12,  # Share Count
            21: 12,  # Media Count
            22: 12,  # Photo Count
            23: 12,  # Video Count
            24: 10,  # Reel Count
            25: 14,  # Live Video Count
            26: 10,  # GIF Count
            27: 60,  # Media URLs
            28: 50,  # Shared URLs
            29: 30,  # Link Title
            30: 18,  # Link Domain
            31: 25,  # Feeling / Activity
            32: 25,  # Location / Check-in
            33: 30,  # Tagged People
            34: 30,  # Life Event
            35: 14,  # Is Shared Post
            36: 20,  # Shared From
            37: 30,  # Poll Question
            38: 40,  # Poll Options
            39: 25,  # Event Name
            40: 12,  # Source Type
            41: 25,  # Source Name
        }
        for col, width in column_widths.items():
            if col <= len(EXCEL_HEADERS):
                self._current_sheet.column_dimensions[
                    get_column_letter(col)
                ].width = width

        self._current_sheet.freeze_panes = "A2"
        self._current_row = 1
        log.info(f"📊 Initialized sheet: {EXCEL_SHEET_PREFIX}_{self._current_sheet_num}")

    def add_post(self, post: PostData) -> None:
        """Add a post to the Excel workbook."""
        if self._current_row >= EXCEL_MAX_ROWS_PER_SHEET:
            self._current_sheet_num += 1
            self._init_sheet()
            log.info(
                f"📑 Sheet limit reached. Created: "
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

        # Add hyperlinks for Post URL (column 2)
        if post.post_url:
            cell = self._current_sheet.cell(row=self._current_row, column=2)
            try:
                cell.hyperlink = post.post_url
                cell.font = LINK_FONT
            except Exception:
                pass

        # Author Profile URL (column 6)
        if post.author.profile_url:
            cell = self._current_sheet.cell(row=self._current_row, column=6)
            try:
                cell.hyperlink = post.author.profile_url
                cell.font = LINK_FONT
            except Exception:
                pass

        # Media URLs as individual hyperlink columns
        if self.photo_mode == "hyperlinks" and post.media:
            for i, media_item in enumerate(post.media[:10]):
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

                header_cell = self._current_sheet.cell(row=1, column=extra_col)
                if not header_cell.value:
                    type_label = media_item.type.replace("_", " ").title()
                    header_cell.value = f"Media {i + 1} ({type_label})"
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
                    if isinstance(reply, CommentData):
                        sheet.cell(row=row, column=5, value=reply.author_name)
                        sheet.cell(row=row, column=6, value=reply.text)
                        sheet.cell(row=row, column=7, value=reply.reaction_count)
                    elif isinstance(reply, dict):
                        sheet.cell(row=row, column=5, value=reply.get("author_name", ""))
                        sheet.cell(row=row, column=6, value=reply.get("text", ""))
                        sheet.cell(row=row, column=7, value=reply.get("reaction_count", ""))
                    row += 1

        widths = [18, 20, 60, 12, 20, 60, 12]
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = width

        sheet.freeze_panes = "A2"
        log.info(f"📊 Added Comments sheet with {row - 1} rows")

    def save_to_bytes(self) -> bytes:
        buffer = io.BytesIO()
        self._workbook.save(buffer)
        buffer.seek(0)
        return buffer.read()

    def get_stats(self) -> dict:
        return {
            "total_rows": self._total_rows,
            "total_sheets": self._current_sheet_num,
            "photo_mode": self.photo_mode,
        }
