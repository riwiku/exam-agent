"""Đọc tài liệu (Word/PDF/HTML/ảnh), trích xuất hình ảnh và lọc HTML độc hại."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


class PageText(HTMLParser):
    """Trích xuất văn bản đề thi từ HTML, giữ chỉ số trên/dưới và đánh dấu vị trí ảnh."""

    SKIP = {"script", "style", "nav", "header", "footer", "aside", "form", "noscript", "iframe"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.depth = 0
        self.images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.depth += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.out.append("\n")
        elif tag in ("sub", "sup"):
            self.out.append(f"<{tag}>")
        elif tag == "img":
            src = dict(attrs).get("src") or ""
            if src:
                self.images.append(src)
                self.out.append(f" [hình: {src}] ")
            else:
                self.out.append(" [hình] ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.depth = max(0, self.depth - 1)
        elif tag in ("sub", "sup"):
            self.out.append(f"</{tag}>")
        elif tag == "td":
            self.out.append(" | ")

    def handle_data(self, data: str) -> None:
        if not self.depth:
            self.out.append(data)


def page_exam(html: str) -> str | None:
    parser = PageText()
    parser.feed(html)
    text = re.sub(r"\n\s*\n+", "\n", unicodedata.normalize("NFC", "".join(parser.out))).strip()
    numbers = set(re.findall(r"Câu\s*(\d+)", text))
    return text[:200000] if len(numbers) >= 8 else None


def extract_docx_images(docx_path: Path, out_dir: Path, prefix: str) -> list[str]:
    """Trích xuất ảnh nhúng trong file .docx (word/media/*) sang thư mục out_dir."""
    saved: list[str] = []
    if docx_path.suffix.lower() != ".docx":
        return saved
    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            media = sorted(n for n in zf.namelist() if n.startswith("word/media/") and not n.endswith("/"))
            if media:
                out_dir.mkdir(parents=True, exist_ok=True)
            for idx, name in enumerate(media, 1):
                ext = Path(name).suffix.lower() or ".png"
                if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
                    continue
                fname = f"{prefix}_img{idx:02d}{ext}"
                (out_dir / fname).write_bytes(zf.read(name))
                saved.append(fname)
    except Exception:
        pass
    return saved


def as_model_input(path: Path) -> tuple[str, bytes]:
    """Chuyển đổi file tài liệu (.doc/.docx/.pdf/.png/.jpg/.txt) sang mime + bytes cho Gemini."""
    ext = path.suffix.lower()
    if ext in (".doc", ".docx"):
        office = shutil.which("soffice") or shutil.which("libreoffice")
        if not office:
            # Fallback cho Windows nếu cài LibreOffice ở đường dẫn mặc định
            for cand in (
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            ):
                if Path(cand).exists():
                    office = cand
                    break
        if not office:
            raise RuntimeError("Cần cài LibreOffice (soffice) để đọc file Word (.doc/.docx)")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                [office, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(path)],
                check=True,
                capture_output=True,
                timeout=180,
            )
            pdf_file = next(Path(tmp).glob("*.pdf"))
            return "application/pdf", pdf_file.read_bytes()
    mime = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".txt": "text/plain",
    }.get(ext, "image/jpeg")
    return mime, path.read_bytes()


def sanitize_html_strings(obj: Any) -> Any:
    """Chặn mã HTML/JS lạ từ tài liệu trên mạng (chỉ giữ <sub>, <sup>, <br>)."""
    if isinstance(obj, str):
        return re.sub(r"<(?!(?:br|/?su[bp])\s*/?>)(?=[A-Za-z/!?])", "&lt;", obj)
    if isinstance(obj, list):
        return [sanitize_html_strings(x) for x in obj]
    if isinstance(obj, dict):
        return {k: sanitize_html_strings(v) for k, v in obj.items()}
    return obj
