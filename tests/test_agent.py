"""Kiểm thử tự động hóa cho scheduler, extractor, validator, publisher và pipeline 3 môn."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as agent_main
from core.extractor import sanitize_html_strings
from core.publisher import regenerate_manifest
from core.scheduler import can_publish_today, determine_phase
from core.validator import build_exam_and_bank


class TestExamAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = json.loads((ROOT / "config" / "subjects.json").read_text(encoding="utf-8"))
        self.global_cfg = self.cfg["global"]
        self.subjects = {s["id"]: s for s in self.cfg["subjects"]}

    def test_scheduler_phases_and_deadline_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exams_dir = Path(tmp) / "exams"
            exams_dir.mkdir()
            # Ngày 2026-12-20: còn 8 ngày tới ck1 (2026-12-28) -> ưu tiên kỳ thi ck1 và bật cảnh báo (<14 ngày)
            p = determine_phase(self.subjects["hoa"], self.global_cfg, exams_dir, date(2026, 12, 20))
            self.assertIsNotNone(p)
            self.assertEqual(p.phase_type, "exam")
            self.assertEqual(p.phase_id, "ck1")
            self.assertEqual(p.quota, 10)
            self.assertTrue(p.needs_more)
            self.assertIsNotNone(p.warning_message)

            # Kiểm tra giới hạn 1 đề/ngày/web
            st = {"last_publish_date": "2026-12-20", "published_today": 1}
            self.assertFalse(can_publish_today(st, date(2026, 12, 20), 1))
            self.assertTrue(can_publish_today(st, date(2026, 12, 21), 1))

    def test_validator_sanitization_and_schema(self) -> None:
        raw = {
            "title": "Đề thử nghiệm <script>alert(1)</script>",
            "school": "THPT Test",
            "duration_minutes": 50,
            "part1": [
                {
                    "q": "Chất nào là ester? <img src=x onerror=alert(1)>",
                    "options": ["CH3COOC2H5", "CH3COOH", "C2H5OH", "HCOOH"],
                    "ans": 0,
                    "exp": "Ester có nhóm -COO-.",
                    "lessonId": "cd1-ester-lipid",
                    "level": "nhan-biet",
                    "answerFromDocument": True,
                    "needsImage": False,
                }
            ],
            "part2": [],
            "part3": [],
        }
        exams_payload, bank_payload, stats = build_exam_and_bank(
            raw=raw,
            exam_id="test-01",
            subject=self.subjects["hoa"],
            phase_id="ck1",
            source_url="https://vndethi.com/test",
            existing_fps=set(),
        )
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["flagged"], 0)
        self.assertEqual(exams_payload["type"], "exams")
        self.assertEqual(bank_payload["type"], "question_bank")
        self.assertEqual(bank_payload["questions"][0]["level"], "nb")
        self.assertEqual(bank_payload["questions"][0]["part"], 1)
        self.assertNotIn("<script>", exams_payload["exams"][0]["title"])
        self.assertNotIn("<img", exams_payload["exams"][0]["part1"][0]["q"])

    def test_sanitize_keeps_sub_sup(self) -> None:
        s = sanitize_html_strings("H<sub>2</sub>SO<sub>4</sub> <script>x</script>")
        self.assertIn("<sub>2</sub>", s)
        self.assertNotIn("<script>", s)

    def test_end_to_end_3_subjects_dry_run_mocked_llm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Tạo 1 đề mẫu cho mỗi môn trong 3 môn: hoa, vat-li, lich-su
            samples = {
                "hoa": ("cd1-ester-lipid", "Ester nào sau đây có mùi chuối chín?", ["Isoamyl acetate", "Ethyl acetate", "Methyl formate", "Benzyl acetate"]),
                "vat-li": ("cd1-vat-li-nhiet", "Đơn vị của nhiệt dung riêng là gì?", ["J/(kg.K)", "J/kg", "J/K", "W/K"]),
                "lich-su": ("cd1-the-gioi-trong-va-sau-ct-lanh", "Hội nghị I-an-ta diễn ra vào năm nào?", ["1945", "1946", "1947", "1954"]),
            }

            def fake_gemini(mime, data, prompt, model="mock"):
                if "answers" in prompt:
                    return {"answers": [{"key": "1-0", "ans": 0, "exp": "Đáp án A."}]}
                for sid, (lid, qtext, opts) in samples.items():
                    if self.subjects[sid]["name"] in prompt:
                        return {
                            "title": f"Đề test {sid}",
                            "school": "THPT Mẫu",
                            "duration_minutes": 50,
                            "part1": [
                                {
                                    "q": qtext,
                                    "options": opts,
                                    "ans": 0,
                                    "exp": "Giải thích mẫu.",
                                    "lessonId": lid,
                                    "level": "nb",
                                    "answerFromDocument": sid != "hoa",  # test AI giải lần 2 cho môn Hóa
                                    "needsImage": False,
                                }
                            ],
                            "part2": [],
                            "part3": [],
                        }
                return {"part1": [], "part2": [], "part3": []}

            orig_root = agent_main.ROOT
            try:
                agent_main.ROOT = tmp_path
                (tmp_path / "config").mkdir()
                (tmp_path / "config" / "subjects.json").write_text(
                    (orig_root / "config" / "subjects.json").read_text(encoding="utf-8"), encoding="utf-8"
                )
                for sid in samples:
                    inbox = tmp_path / "inbox" / sid
                    inbox.mkdir(parents=True)
                    (inbox / f"de_{sid}.txt").write_text(f"Câu 1: {samples[sid][1]}", encoding="utf-8")

                with patch.object(agent_main, "call_gemini", side_effect=fake_gemini), \
                     patch("core.llm.call_gemini", side_effect=fake_gemini), \
                     patch.object(sys, "argv", ["main.py", "--config", str(tmp_path / "config" / "subjects.json"), "--date", "2026-12-20", "--dry-run", "--local-only"]):
                    rc = agent_main.main()
                self.assertEqual(rc, 0)

                for sid in samples:
                    repo_data = tmp_path / "workspace_repos" / sid / "data"
                    manifest = json.loads((repo_data / "manifest.json").read_text(encoding="utf-8"))
                    self.assertEqual(len(manifest["examFiles"]), 1, f"{sid} phải có 1 file exam")
                    self.assertEqual(len(manifest["bankFiles"]), 1, f"{sid} phải có 1 file bank")
                    exam_file = repo_data / manifest["examFiles"][0]
                    exam_obj = json.loads(exam_file.read_text(encoding="utf-8"))["exams"][0]
                    if sid == "hoa":
                        self.assertIn("(Đáp án do AI giải)", exam_obj["part1"][0]["exp"])
            finally:
                agent_main.ROOT = orig_root


if __name__ == "__main__":
    unittest.main(verbosity=2)
