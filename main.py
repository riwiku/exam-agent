#!/usr/bin/env python3
"""Agent thống nhất tự động cập nhật đề thi lớp 12 cho các web GitHub Pages."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.crawler import collect_candidates
from core.extractor import as_model_input, extract_docx_images
from core.llm import ai_double_check, build_extract_prompt, call_gemini
from core.publisher import prepare_repo_dir, push_repo_changes, regenerate_manifest, save_json
from core.scheduler import can_publish_today, determine_phase
from core.validator import build_exam_and_bank, collect_existing_fingerprints

ROOT = Path(__file__).resolve().parent


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def publish_reviewed(
    review_dir: Path,
    exams_dir: Path,
    bank_dir: Path,
    data_dir: Path,
    repo_dir: Path,
    subject: dict[str, Any],
    dry_run: bool,
) -> int:
    """Xuất bản các đề trong review/<sid>/ đã được người dùng xóa cờ _canKiemTra."""
    if not review_dir.exists():
        return 0
    published = 0
    for f in sorted(review_dir.glob("*.json")):
        try:
            payload = json.loads(f.read_text(encoding="utf-8-sig"))
            exam = payload["exams"][0]
        except Exception:
            continue
        qs = [q for p in ("part1", "part2", "part3") for q in (exam.get(p) or [])]
        if not qs or any("_canKiemTra" in q for q in qs):
            continue
        save_json(exams_dir / f.name, payload)
        bank_qs = []
        for part in (1, 2, 3):
            for q in exam.get(f"part{part}") or []:
                bank_qs.append(dict(q, id=f"{q['id']}-nh", part=part, source=exam.get("title", "")))
        if bank_qs:
            save_json(bank_dir / f.name, {"type": "question_bank", "questions": bank_qs})
        regenerate_manifest(data_dir)
        push_repo_changes(repo_dir, subject, f"Robot: xuất đề đã duyệt {exam.get('id', f.stem)}", dry_run=dry_run)
        f.unlink()
        published += 1
        print(f"  [{subject['id']}] Đã xuất đề đã duyệt {f.name} -> data/exams/")
    return published


def process_subject(
    subject: dict[str, Any],
    global_cfg: dict[str, Any],
    state: dict[str, Any],
    today: date,
    args: argparse.Namespace,
) -> dict[str, Any]:
    sid = subject["id"]
    subj_state = state.setdefault(sid, {"processed_hashes": {}, "seen_urls": [], "last_publish_date": "", "published_today": 0})
    max_per_day = args.max_per_web if args.max_per_web is not None else int(global_cfg.get("max_exams_per_web_per_day", 1))

    repo_dir = prepare_repo_dir(subject, ROOT / "workspace_repos", dry_run=args.dry_run)
    data_dir = repo_dir / "data"
    exams_dir = data_dir / "exams"
    bank_dir = data_dir / "bank"
    images_dir = data_dir / "images"
    review_dir = ROOT / "review" / sid
    publish_reviewed(review_dir, exams_dir, bank_dir, data_dir, repo_dir, subject, args.dry_run)

    phase = determine_phase(subject, global_cfg, exams_dir, today)
    if not phase:
        print(f"[{sid}] Không nằm trong giai đoạn học/thi nào tại ngày {today}.")
        return {"subject": sid, "status": "idle", "warning": None}

    print(f"[{sid}] Giai đoạn: {phase.phase_name} ({phase.current_count}/{phase.quota} đề)")
    if phase.warning_message:
        print(f"  CẢNH BÁO: {phase.warning_message}")

    if not phase.needs_more:
        print(f"[{sid}] Đã đủ chỉ tiêu giai đoạn '{phase.phase_name}', dừng tìm để đợi giai đoạn sau.")
        return {"subject": sid, "status": "quota_met", "warning": phase.warning_message}

    if not can_publish_today(subj_state, today, max_per_day):
        print(f"[{sid}] Đã đạt giới hạn {max_per_day} đề/ngày ({today}), bỏ qua.")
        return {"subject": sid, "status": "daily_limit_reached", "warning": phase.warning_message}

    seen_urls = set(subj_state.get("seen_urls", []))
    inbox_dir = ROOT / "inbox" / sid
    candidates = collect_candidates(
        subject_id=sid,
        keywords=phase.keywords,
        sources=subject.get("sources", []),
        trusted_domains=global_cfg.get("trusted_domains", []),
        inbox_dir=inbox_dir,
        seen_urls=seen_urls,
        max_candidates=5,
        local_only=args.local_only,
        images_dir=images_dir,
    )

    if not candidates:
        print(f"[{sid}] Không tìm thấy đề mới phù hợp.")
        return {"subject": sid, "status": "no_candidates", "warning": phase.warning_message}

    existing_fps = collect_existing_fingerprints(exams_dir, bank_dir, review_dir)
    processed_hashes = subj_state.setdefault("processed_hashes", {})

    for file_path, src_url in candidates:
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        if digest in processed_hashes:
            continue

        print(f"[{sid}] Đang xử lý: {file_path.name} (nguồn: {src_url})")
        try:
            exam_id = f"auto-{sid}-{digest[:8]}"
            extract_docx_images(file_path, images_dir, exam_id)

            mime, data = as_model_input(file_path)
            prompt = build_extract_prompt(subject)
            raw = call_gemini(mime, data, prompt)
            ai_double_check(raw, mime, data, subject)

            exams_payload, bank_payload, stats = build_exam_and_bank(
                raw=raw,
                exam_id=exam_id,
                subject=subject,
                phase_id=phase.phase_id,
                source_url=src_url,
                existing_fps=existing_fps,
            )
        except Exception as e:
            print(f"  [{sid}] Bỏ qua file {file_path.name} do lỗi: {e}")
            processed_hashes[digest] = f"lỗi: {e}"
            if src_url.startswith("http"):
                seen_urls.add(src_url)
                subj_state["seen_urls"] = sorted(seen_urls)
            continue

        if stats["total"] == 0:
            processed_hashes[digest] = "không có câu hỏi hợp lệ"
            continue
        if stats["dup"] / stats["total"] >= 0.8:
            processed_hashes[digest] = f"trùng đề ({stats['dup']}/{stats['total']})"
            continue

        if src_url.startswith("http"):
            seen_urls.add(src_url)
            subj_state["seen_urls"] = sorted(seen_urls)

        if stats["flagged"] > 0:
            save_json(review_dir / f"{exam_id}.json", exams_payload)
            if bank_payload["questions"]:
                save_json(bank_dir / f"{exam_id}.json", bank_payload)
            regenerate_manifest(data_dir)
            msg = f"{stats['total']} câu, {stats['flagged']} câu cần duyệt -> review/{sid}/"
            processed_hashes[digest] = msg
            print(f"  [{sid}] {msg} (thử tiếp nguồn khác...)")
            continue

        save_json(exams_dir / f"{exam_id}.json", exams_payload)
        if bank_payload["questions"]:
            save_json(bank_dir / f"{exam_id}.json", bank_payload)
        regenerate_manifest(data_dir)
        pushed = push_repo_changes(repo_dir, subject, f"Robot: thêm đề {exam_id} ({phase.phase_name})", dry_run=args.dry_run)

        today_str = today.isoformat()
        if subj_state.get("last_publish_date") != today_str:
            subj_state["last_publish_date"] = today_str
            subj_state["published_today"] = 0
        subj_state["published_today"] += 1
        msg = f"đã xuất {stats['total']} câu -> data/exams/, {stats['added_bank']} câu mới -> data/bank/ (pushed={pushed})"
        processed_hashes[digest] = msg
        print(f"  [{sid}] {msg}")
        return {"subject": sid, "status": "published", "detail": msg, "warning": phase.warning_message}

    return {"subject": sid, "status": "no_new_valid_exam", "warning": phase.warning_message}


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified Grade 12 Exam Agent")
    parser.add_argument("--config", default=str(ROOT / "config" / "subjects.json"))
    parser.add_argument("--subject", help="Chỉ chạy 1 môn theo id (vd: hoa, vat-li, lich-su)")
    parser.add_argument("--date", help="Giả lập ngày chạy YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="Không push lên GitHub, chỉ lưu cục bộ")
    parser.add_argument("--local-only", action="store_true", help="Chỉ đọc file từ inbox/, không gọi mạng tìm kiếm")
    parser.add_argument("--max-per-web", type=int, default=None, help="Ghi đè số đề tối đa mỗi web/ngày")
    args = parser.parse_args()

    cfg = load_json(Path(args.config), {})
    global_cfg = cfg.get("global", {})
    subjects = [s for s in cfg.get("subjects", []) if s.get("enabled", True)]
    if args.subject:
        subjects = [s for s in subjects if s["id"] == args.subject]
        if not subjects:
            print(f"Không tìm thấy môn '{args.subject}' trong cấu hình.", file=sys.stderr)
            return 1

    # Sắp xếp môn chính (main) chạy trước môn phụ (sub)
    subjects.sort(key=lambda s: 0 if s.get("tier") == "main" else 1)
    today = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else date.today()

    state_path = ROOT / "state" / "agent_state.json"
    state = load_json(state_path, {})
    results = []
    warnings = []
    had_error = False

    for subj in subjects:
        try:
            res = process_subject(subj, global_cfg, state, today, args)
            results.append(res)
            if res.get("warning"):
                warnings.append(res["warning"])
        except Exception as e:
            had_error = True
            err_msg = f"[{subj['id']}] LỖI (không làm dừng môn khác): {e}"
            print(err_msg, file=sys.stderr)
            results.append({"subject": subj["id"], "status": "error", "error": str(e)})

    save_json(state_path, state)
    report_path = ROOT / "reports" / f"run_{today.isoformat()}.json"
    save_json(report_path, {"date": today.isoformat(), "results": results, "warnings": warnings})
    print(f"\nHoàn tất. Báo cáo lưu tại: {report_path}")
    return 1 if had_error and all(r.get("status") == "error" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
