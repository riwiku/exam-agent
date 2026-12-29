"""Tìm kiếm và tải đề từ nguồn tin cậy, tôn trọng robots.txt, hỗ trợ cả inbox cục bộ."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from pathlib import Path

from .extractor import page_exam

MAX_BYTES = 14 * 1024 * 1024
UA = "ExamAgent12/1.0 (+https://github.com/riwiku)"
_ROBOTS_CACHE: dict[str, urllib.robotparser.RobotFileParser] = {}


def fetch_url(url: str) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(MAX_BYTES + 1), r.headers.get_content_type(), r.geturl()


def allowed_by_robots(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https"):
        return False
    root = f"{p.scheme}://{p.netloc}"
    if root not in _ROBOTS_CACHE:
        rp = urllib.robotparser.RobotFileParser()
        try:
            body, _, _ = fetch_url(root + "/robots.txt")
            rp.parse(body.decode("utf-8", "ignore").splitlines())
        except urllib.error.HTTPError as e:
            rp.parse([] if e.code == 404 else ["User-agent: *", "Disallow: /"])
        except Exception:
            rp.parse(["User-agent: *", "Disallow: /"])
        _ROBOTS_CACHE[root] = rp
    return _ROBOTS_CACHE[root].can_fetch(UA, url)


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def is_trusted_domain(url: str, trusted_domains: list[str]) -> bool:
    if not trusted_domains:
        return True
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d.lower() or host.endswith("." + d.lower()) for d in trusted_domains)


def _url_priority(url: str) -> tuple[int, int]:
    """Ưu tiên file .pdf/.docx/.doc và các tên miền vndethi.com, thuvienhoclieu.com."""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    is_not_doc = 0 if parsed.path.lower().endswith((".pdf", ".docx", ".doc")) else 1
    if "vndethi.com" in host or "thuvienhoclieu.com" in host:
        domain_rank = 0
    elif host.endswith(".edu.vn") or host == "edu.vn":
        domain_rank = 1
    else:
        domain_rank = 2
    return (domain_rank, is_not_doc)


def tavily_search(query: str, api_key: str, trusted_domains: list[str]) -> list[str]:
    body: dict[str, object] = {"query": query, "max_results": 12, "search_depth": "basic"}
    if trusted_domains:
        body["include_domains"] = trusted_domains
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        json.dumps(body).encode("utf-8"),
        {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        results = json.load(r).get("results", [])
    urls = [x["url"] for x in results if x.get("url")]
    urls.sort(key=_url_priority)
    return urls


def _localize_html_images(txt: str, page_url: str, images_dir: Path | None, prefix: str) -> str:
    """Tải ảnh trong bài viết HTML về data/images/ và thay URL bằng tên file cục bộ."""
    if not images_dir:
        return txt
    images_dir.mkdir(parents=True, exist_ok=True)
    url_map: dict[str, str] = {}

    def repl(m: re.Match[str]) -> str:
        raw_src = m.group(1).strip()
        abs_url = urllib.parse.urljoin(page_url, raw_src)
        if any(skip in abs_url.lower() for skip in ("logo", "avatar", "icon", "banner", "ads", ".svg")):
            return ""
        if abs_url in url_map:
            return f" [hình: {url_map[abs_url]}] "
        try:
            if not allowed_by_robots(abs_url):
                return " [hình] "
            img_bytes, _, final_img = fetch_url(abs_url)
            if len(img_bytes) < 1024 or len(img_bytes) > 5 * 1024 * 1024:
                return ""
            ext = Path(urllib.parse.urlsplit(final_img).path).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
                ext = ".png"
            fname = f"{prefix}_{len(url_map)+1:02d}{ext}"
            (images_dir / fname).write_bytes(img_bytes)
            url_map[abs_url] = fname
            return f" [hình: {fname}] "
        except Exception:
            return " [hình] "

    return re.sub(r"\s*\[hình:\s*([^\]]+)\]\s*", repl, txt)


def collect_candidates(
    subject_id: str,
    keywords: list[str],
    sources: list[str],
    trusted_domains: list[str],
    inbox_dir: Path,
    seen_urls: set[str],
    max_candidates: int = 5,
    local_only: bool = False,
    images_dir: Path | None = None,
) -> list[tuple[Path, str]]:
    """Trả về danh sách (đường dẫn file trong inbox, source_url)."""
    inbox_dir.mkdir(parents=True, exist_ok=True)
    candidates: list[tuple[Path, str]] = []

    # 1. Ưu tiên file đã có sẵn trong inbox/<subject_id>/
    for p in sorted(inbox_dir.iterdir()):
        if p.is_file() and p.suffix.lower() in {".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg", ".txt"}:
            candidates.append((p, f"local://{p.name}"))

    if local_only or len(candidates) >= max_candidates:
        return candidates[:max_candidates]

    # 2. Tìm theo từ khóa giai đoạn bằng Tavily (nếu có TAVILY_API_KEY)
    candidate_urls: list[str] = []
    tavily_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if tavily_key and keywords:
        for kw in keywords[:2]:  # tối đa 2 từ khóa/lần để tiết kiệm credit
            try:
                for u in tavily_search(kw, tavily_key, trusted_domains):
                    if u not in seen_urls and is_trusted_domain(u, trusted_domains) and u not in candidate_urls:
                        candidate_urls.append(u)
            except Exception as e:
                print(f"  [{subject_id}] Lỗi Tavily '{kw}': {e}")

    # 3. Nếu chưa đủ, lấy thêm từ trang danh mục sources
    if len(candidate_urls) < max_candidates:
        for src_url in sources:
            if len(candidate_urls) >= max_candidates * 2:
                break
            try:
                if not allowed_by_robots(src_url):
                    continue
                body, ctype, final = fetch_url(src_url)
                if "html" in (ctype or ""):
                    parser = _LinkParser()
                    parser.feed(body.decode("utf-8", "ignore"))
                    host = urllib.parse.urlsplit(final).netloc
                    for h in parser.hrefs:
                        u = urllib.parse.urljoin(final, h).split("#")[0]
                        p = urllib.parse.urlsplit(u)
                        if p.netloc == host and u not in seen_urls and u not in candidate_urls:
                            if Path(p.path).suffix.lower() in {".pdf", ".docx", ".doc"} or (
                                "/chuyen-muc/" not in p.path and p.path != urllib.parse.urlsplit(final).path
                            ):
                                candidate_urls.append(u)
            except Exception as e:
                print(f"  [{subject_id}] Lỗi đọc nguồn {src_url}: {e}")

    # 4. Sắp xếp lại theo độ ưu tiên tên miền + file PDF/Word rồi tải tối đa max_candidates
    candidate_urls.sort(key=_url_priority)
    for u in candidate_urls:
        if len(candidates) >= max_candidates:
            break
        try:
            if not allowed_by_robots(u):
                print(f"  [{subject_id}] Bỏ qua theo robots.txt: {u}")
                continue
            body, ctype, final = fetch_url(u)
            if len(body) > MAX_BYTES:
                continue
            ext = Path(urllib.parse.urlsplit(final).path).suffix.lower()
            if ext in {".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg"}:
                safe_name = hashlib.sha1(final.encode()).hexdigest()[:10] + ext
                dest = inbox_dir / safe_name
                dest.write_bytes(body)
                candidates.append((dest, final))
            elif "html" in (ctype or ""):
                html = body.decode("utf-8", "ignore")
                parser = _LinkParser()
                parser.feed(html)
                file_links = [
                    urllib.parse.urljoin(final, h)
                    for h in parser.hrefs
                    if Path(urllib.parse.urlsplit(urllib.parse.urljoin(final, h)).path).suffix.lower() in {".pdf", ".docx", ".doc"}
                ]
                if file_links:
                    f_url = file_links[0]
                    if allowed_by_robots(f_url):
                        f_data, _, f_final = fetch_url(f_url)
                        if len(f_data) <= MAX_BYTES:
                            f_ext = Path(urllib.parse.urlsplit(f_final).path).suffix.lower()
                            dest = inbox_dir / (hashlib.sha1(f_final.encode()).hexdigest()[:10] + f_ext)
                            dest.write_bytes(f_data)
                            candidates.append((dest, f_final))
                else:
                    txt = page_exam(html)
                    if txt:
                        prefix = hashlib.sha1(final.encode()).hexdigest()[:10]
                        txt = _localize_html_images(txt, final, images_dir, f"web_{subject_id}_{prefix[:6]}")
                        dest = inbox_dir / (prefix + ".txt")
                        dest.write_text(txt, encoding="utf-8")
                        candidates.append((dest, final))
            time.sleep(1)
        except Exception as e:
            print(f"  [{subject_id}] Lỗi tải {u}: {e}")

    return candidates
