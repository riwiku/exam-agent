"""Lập lịch giai đoạn học, kiểm tra chỉ tiêu, giới hạn 1 đề/web/ngày và cảnh báo trễ hạn."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any


@dataclass
class PhaseStatus:
    phase_type: str  # "chapter" | "exam" | "thpt"
    phase_id: str
    phase_name: str
    deadline: date | None
    quota: int
    current_count: int
    keywords: list[str]
    needs_more: bool
    warning_message: str | None = None


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()


def count_phase_exams(exams_dir: Path, phase_id: str, phase_type: str) -> int:
    """Đếm số đề đã xuất bản thuộc giai đoạn hiện tại."""
    if not exams_dir.exists():
        return 0
    count = 0
    for f in exams_dir.glob("*.json"):
        try:
            payload = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        exams = payload.get("exams") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        for ex in exams or []:
            if not isinstance(ex, dict):
                continue
            ex_phase = str(ex.get("phaseId", "")).lower()
            title = str(ex.get("title", "")).lower()
            if ex_phase == phase_id.lower():
                count += 1
            elif not ex_phase:
                if phase_type == "exam" and phase_id.lower() in title:
                    count += 1
                elif phase_type == "thpt" and ("thpt" in title or "tốt nghiệp" in title):
                    count += 1
                elif phase_type == "chapter" and any(
                    str(q.get("lessonId", "")).lower() == phase_id.lower()
                    for p in ("part1", "part2", "part3")
                    for q in (ex.get(p) or [])
                ):
                    count += 1
    return count


def determine_phase(subject: dict[str, Any], global_cfg: dict[str, Any], exams_dir: Path, today: date) -> PhaseStatus | None:
    """Xác định giai đoạn ưu tiên hiện tại cho một môn học.
    Ưu tiên: Kỳ kiểm tra sắp tới (trong vòng 28 ngày trước ngày thi) -> Ôn THPT -> Chương đang học.
    """
    tier = subject.get("tier", "sub")
    quotas = subject.get("quotas") or global_cfg.get("quotas", {}).get(tier, {"chapter": 2, "exam": 5, "thpt": 15})
    warn_days = int(global_cfg.get("deadline_warning_days", 14))
    sched = subject.get("schedule", {})

    # 1. Kiểm tra các kỳ thi giữa kỳ / cuối kỳ sắp tới (ưu tiên trước kỳ thi 28 ngày, phải đủ trước 14 ngày)
    upcoming_exams = []
    for ex in sched.get("exams", []):
        ex_date = parse_date(ex.get("exam_date"))
        if not ex_date:
            continue
        days_left = (ex_date - today).days
        if 0 <= days_left <= 28:
            upcoming_exams.append((days_left, ex_date, ex))

    if upcoming_exams:
        upcoming_exams.sort(key=lambda x: x[0])
        days_left, ex_date, ex = upcoming_exams[0]
        quota = int(ex.get("quota") or quotas.get("exam", 5))
        cur = count_phase_exams(exams_dir, ex["id"], "exam")
        warn = None
        if days_left <= warn_days and cur < quota:
            warn = (
                f"[{subject['name']}] Sắp tới kỳ '{ex['name']}' (còn {days_left} ngày, hạn {ex_date}), "
                f"mới có {cur}/{quota} đề (thiếu {quota - cur} đề)!"
            )
        return PhaseStatus(
            phase_type="exam",
            phase_id=ex["id"],
            phase_name=ex["name"],
            deadline=ex_date,
            quota=quota,
            current_count=cur,
            keywords=ex.get("keywords", []),
            needs_more=cur < quota,
            warning_message=warn,
        )

    # 2. Giai đoạn ôn thi THPT
    thpt = sched.get("thpt") or {}
    thpt_start = parse_date(thpt.get("start_date"))
    thpt_end = parse_date(thpt.get("exam_date"))
    if thpt_start and thpt_end and thpt_start <= today <= thpt_end:
        days_left = (thpt_end - today).days
        quota = int(thpt.get("quota") or quotas.get("thpt", 15))
        cur = count_phase_exams(exams_dir, "thpt", "thpt")
        warn = None
        if days_left <= warn_days and cur < quota:
            warn = (
                f"[{subject['name']}] Sắp thi THPT (còn {days_left} ngày, hạn {thpt_end}), "
                f"mới có {cur}/{quota} đề (thiếu {quota - cur} đề)!"
            )
        return PhaseStatus(
            phase_type="thpt",
            phase_id="thpt",
            phase_name="Ôn thi tốt nghiệp THPT",
            deadline=thpt_end,
            quota=quota,
            current_count=cur,
            keywords=thpt.get("keywords", []),
            needs_more=cur < quota,
            warning_message=warn,
        )

    # 3. Giai đoạn học theo chương
    for ch in sched.get("chapters", []):
        s_date = parse_date(ch.get("start_date"))
        e_date = parse_date(ch.get("end_date"))
        if s_date and e_date and s_date <= today <= e_date:
            quota = int(ch.get("quota") or quotas.get("chapter", 2))
            cur = count_phase_exams(exams_dir, ch["id"], "chapter")
            days_left = (e_date - today).days
            warn = None
            if days_left <= warn_days and cur < quota:
                warn = (
                    f"[{subject['name']}] Chương '{ch['name']}' sắp kết thúc (còn {days_left} ngày), "
                    f"mới có {cur}/{quota} đề!"
                )
            return PhaseStatus(
                phase_type="chapter",
                phase_id=ch["id"],
                phase_name=ch["name"],
                deadline=e_date,
                quota=quota,
                current_count=cur,
                keywords=ch.get("keywords", []),
                needs_more=cur < quota,
                warning_message=warn,
            )

    return None


def can_publish_today(subject_state: dict[str, Any], today: date, max_per_day: int) -> bool:
    """Đảm bảo mỗi web chỉ thêm tối đa max_per_day đề mỗi ngày."""
    today_str = today.isoformat()
    if subject_state.get("last_publish_date") != today_str:
        return True
    return int(subject_state.get("published_today", 0)) < max_per_day
