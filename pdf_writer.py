"""Minimal PDF writer (stdlib only) for saving plain-text/draft emails as PDF files."""

from pathlib import Path

PAGE_WIDTH = 595.28  # A4 in points
PAGE_HEIGHT = 841.89
MARGIN_X = 56
MARGIN_TOP = 56
MARGIN_BOTTOM = 56

# Standard Helvetica glyph widths in 1/1000 em, for ASCII 32..126.
HELVETICA_WIDTHS = [
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 469, 556,
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
]


def normalize(text: str) -> str:
    """Replace typographic characters unsupported by WinAnsi where needed."""
    return (
        text.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2026", "...")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\t", "    ")
    )


def text_width(text: str, size: float, bold: bool = False) -> float:
    total = 0
    for ch in text:
        code = ord(ch)
        width = HELVETICA_WIDTHS[code - 32] if 32 <= code <= 126 else 556
        total += width
    return total / 1000.0 * size * (1.05 if bold else 1.0)


def wrap(text: str, size: float, max_width: float, bold: bool = False) -> list[str]:
    lines = []
    for paragraph in normalize(text).split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if text_width(candidate, size, bold) <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def pdf_escape(text: str) -> bytes:
    cleaned = normalize(text).encode("latin-1", errors="replace").decode("latin-1")
    cleaned = cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return cleaned.encode("latin-1")


class Page:
    def __init__(self):
        self.ops: list[bytes] = []

    def text(self, x: float, y: float, value: str, size: float, bold: bool = False):
        font = "/F2" if bold else "/F1"
        self.ops.append(
            f"BT {font} {size:g} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ".encode("ascii")
            + b"(" + pdf_escape(value) + b") Tj ET"
        )

    def rule(self, y: float):
        self.ops.append(
            f"0.12 0.23 0.37 RG 0.8 w {MARGIN_X} {y:.2f} m "
            f"{PAGE_WIDTH - MARGIN_X} {y:.2f} l S".encode("ascii")
        )

    def stream(self) -> bytes:
        return b"\n".join(self.ops) + b"\n"


def write_pdf(
    path: Path,
    title: str,
    header_lines: list[tuple[str, str]],
    body: str,
    footer: str = "",
) -> Path:
    """Write a multi-page PDF with a title, labeled header lines, and wrapped body text."""
    width = PAGE_WIDTH - 2 * MARGIN_X
    pages: list[Page] = []
    page = Page()
    y = PAGE_HEIGHT - MARGIN_TOP
    pages.append(page)

    def new_page():
        nonlocal page, y
        page = Page()
        y = PAGE_HEIGHT - MARGIN_TOP
        pages.append(page)

    def draw(text: str, size: float, bold: bool = False, leading: float = None, gap: float = 0):
        nonlocal y
        step = leading or size * 1.45
        for line in wrap(text, size, width, bold):
            if y - step < MARGIN_BOTTOM:
                new_page()
            y -= step
            if line:
                page.text(MARGIN_X, y, line, size, bold)
        y -= gap

    draw(title, 16, bold=True, leading=22, gap=6)
    for label, value in header_lines:
        draw(f"{label}: {value}", 10.5, leading=15)
    y -= 6
    page.rule(y)
    y -= 14

    for paragraph in normalize(body).split("\n"):
        if not paragraph.strip():
            y -= 10
            continue
        draw(paragraph, 11, leading=16, gap=8)

    if footer:
        y -= 8
        if y - 20 < MARGIN_BOTTOM:
            new_page()
            y -= 10
        page.rule(y)
        draw(footer, 8.5, leading=12)

    # Object layout: 1=Catalog, 2=Pages, 3=F1, 4=F2,
    # 5..(4+n)=Page objects, (5+n)..=Content streams.
    n = len(pages)
    first_page_obj = 5
    first_content_obj = 5 + n
    objects: list[bytes] = [b""] * (first_content_obj + n)

    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{first_page_obj + i} 0 R" for i in range(n))
    objects[1] = f"<< /Type /Pages /Kids [ {kids} ] /Count {n} >>".encode("ascii")
    objects[2] = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    objects[3] = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )

    for i, pg in enumerate(pages):
        stream = pg.stream()
        objects[first_page_obj + i - 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [ 0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f} ] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {first_content_obj + i} 0 R >>"
        ).encode("ascii")
        objects[first_content_obj + i - 1] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )

    path.write_bytes(bytes(out))
    return path
