"""Chuẩn hóa JSON theo schema chung, kiểm tra hợp lệ và chống trùng lặp."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from .extractor import sanitize_html_strings

LEVEL_MAP = {
    "nb": "nb",
    "nhan-biet": "nb",
    "nhận biết": "nb",
    "th": "th",
    "thong-hieu": "th",
    "thông hiểu": "th",
    "vd": "vd",
    "van-dung": "vd",
    "vận dụng": "vd",
    "vdc": "vdc",
    "van-dung-cao": "vdc",
    "vận dụng cao": "vdc",
}


def normalize_level(raw: Any) -> str:
    s = unicodedata.normalize("NFKC", str(raw or "")).strip().lower()
    s_ascii = unicodedata.normalize("NFD", s)
    s_ascii = "".join(c for c in s_ascii if unicodedata.category(c) != "Mn").replace("đ", "d")
    s_key = re.sub(r"\s+", "-", s_ascii)
    return LEVEL_MAP.get(s, LEVEL_MAP.get(s_key, ""))


def norm_text(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower().replace("\\ce", "")
    return re.sub(r"[\W_]+", "", s)


def question_fingerprint(q: dict[str, Any]) -> str:
    extra = q.get("options") or [s.get("text", "") for s in (q.get("statements") or [])]
    return norm_text(q.get("q", "")) + "|" + "|".join(sorted(norm_text(x) for x in extra))


def collect_existing_fingerprints(*folders: Path) -> set[str]:
    seen: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if "q" in obj:
                seen.add(question_fingerprint(obj))
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for folder in folders:
        if not folder.exists():
            continue
        for f in folder.glob("*.json"):
            try:
                walk(json.loads(f.read_text(encoding="utf-8-sig")))
            except Exception:
                pass
    return seen


def clean_options(opts: Any) -> Any:
    """Làm sạch tiền tố A./B./C./D. và loại bỏ phương án lặp nếu AI sinh dư."""
    if not isinstance(opts, list):
        return opts
    cleaned: list[str] = []
    seen_norm: set[str] = set()
    for o in opts:
        s = re.sub(r"^[A-Da-d][\.\):]\s*", "", str(o or "").strip()).strip()
        n = norm_text(s)
        if s and n not in seen_norm:
            seen_norm.add(n)
            cleaned.append(s)
    return cleaned[:4] if len(cleaned) >= 4 else cleaned


def validate_question(q: dict[str, Any], part: int, lessons: dict[str, str]) -> list[str]:
    issues: list[str] = []
    if not str(q.get("q", "")).strip():
        issues.append("thiếu nội dung câu")
    if part == 1:
        q["options"] = clean_options(q.get("options"))
        opts = q.get("options")
        if not isinstance(opts, list) or len(opts) != 4 or len({str(o).strip() for o in opts}) != 4:
            issues.append("không đủ 4 phương án khác nhau")
        if type(q.get("ans")) is not int or not (0 <= q["ans"] <= 3):
            issues.append("đáp án phần 1 không hợp lệ (cần 0-3)")
    elif part == 2:
        st = q.get("statements")
        if not isinstance(st, list) or len(st) != 4 or any(not isinstance(s.get("ans"), bool) for s in st):
            issues.append("phần 2 cần đúng 4 ý đúng/sai (boolean)")
    else:
        if not str(q.get("ans", "")).strip():
            issues.append("thiếu đáp án ngắn phần 3")

    if lessons and q.get("lessonId") not in lessons:
        issues.append("chưa phân loại được lessonId")
    if q.get("level") not in {"nb", "th", "vd", "vdc"}:
        issues.append("level không hợp lệ (nb/th/vd/vdc)")
    if q.get("answerFromDocument") is not True:
        issues.append("chưa có đáp án xác thực")
    if q.get("needsImage") and not q.get("image") and not q.get("images"):
        issues.append("câu phụ thuộc hình ảnh cần kiểm tra")
    return issues


def build_exam_and_bank(
    raw: dict[str, Any],
    exam_id: str,
    subject: dict[str, Any],
    phase_id: str,
    source_url: str,
    existing_fps: set[str],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
    """Chuẩn hóa thành payload exams và question_bank theo schema mục 4."""
    raw = sanitize_html_strings(raw)
    lessons = subject.get("lessons", {})
    exam: dict[str, Any] = {
        "id": exam_id,
        "title": raw.get("title") or exam_id,
        "school": raw.get("school", ""),
        "subject": subject["name"],
        "phaseId": phase_id,
        "source": source_url,
        "duration_minutes": raw.get("duration_minutes") or 50,
    }

    total = dup = flagged = added_bank = 0
    bank_questions: list[dict[str, Any]] = []

    for part in (1, 2, 3):
        items: list[dict[str, Any]] = []
        for idx, q in enumerate(raw.get(f"part{part}") or [], 1):
            if not isinstance(q, dict):
                continue
            total += 1
            q["level"] = normalize_level(q.get("level"))
            if question_fingerprint(q) in existing_fps:
                dup += 1
            issues = validate_question(q, part, lessons)
            if "_lanGiai2" in q:
                issues.append(f"hai lần giải AI không khớp (lần 2: {q.pop('_lanGiai2')})")

            q.pop("answerFromDocument", None)
            q.pop("needsImage", None)
            q["id"] = f"{exam_id}-p{part}-{idx:02d}"
            q["lessonName"] = lessons.get(q.get("lessonId"), q.get("lessonName", ""))
            if issues:
                q["_canKiemTra"] = issues
                flagged += 1
            else:
                fp = question_fingerprint(q)
                if fp not in existing_fps:
                    existing_fps.add(fp)
                    added_bank += 1
                    bank_q = dict(q, id=f"{q['id']}-nh", part=part, source=exam["title"])
                    bank_questions.append(bank_q)
            items.append(q)
        exam[f"part{part}"] = items

    exam["total_questions"] = total
    exams_payload = {"type": "exams", "exams": [exam]}
    bank_payload = {"type": "question_bank", "questions": bank_questions}
    stats = {"total": total, "dup": dup, "flagged": flagged, "added_bank": added_bank}
    return exams_payload, bank_payload, stats
