"""Xuất bản JSON, ảnh và cập nhật data/manifest.json lên repo cục bộ hoặc GitHub."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def regenerate_manifest(data_dir: Path) -> Path:
    """Quét data/theory/, data/exams/, data/bank/ và cập nhật data/manifest.json."""
    def rel_list(sub: str) -> list[str]:
        folder = data_dir / sub
        if not folder.exists():
            return []
        return [f"{sub}/{p.name}" for p in sorted(folder.glob("*.json"))]

    manifest = {
        "theoryFiles": rel_list("theory"),
        "examFiles": rel_list("exams"),
        "bankFiles": rel_list("bank"),
    }
    out = data_dir / "manifest.json"
    save_json(out, manifest)
    return out


def prepare_repo_dir(subject: dict[str, Any], repos_root: Path, dry_run: bool) -> Path:
    """Trả về thư mục repo cục bộ. Nếu không dry_run và có GH_PAT thì clone/pull từ GitHub."""
    repo_slug = subject["repo"]
    local_dir = repos_root / subject["id"]
    token = os.environ.get("GH_PAT", "").strip()
    branch = subject.get("branch", "main")

    if dry_run or not token:
        for sub in ("theory", "exams", "bank", "images"):
            (local_dir / "data" / sub).mkdir(parents=True, exist_ok=True)
        return local_dir

    remote_url = f"https://x-access-token:{token}@github.com/{repo_slug}.git"
    if (local_dir / ".git").exists():
        subprocess.run(["git", "-C", str(local_dir), "fetch", "origin", branch], check=True)
        subprocess.run(["git", "-C", str(local_dir), "checkout", branch], check=True)
        subprocess.run(["git", "-C", str(local_dir), "pull", "--rebase", "origin", branch], check=True)
    else:
        local_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--branch", branch, "--depth", "1", remote_url, str(local_dir)],
            check=True,
        )
    for sub in ("theory", "exams", "bank", "images"):
        (local_dir / "data" / sub).mkdir(parents=True, exist_ok=True)
    return local_dir


def push_repo_changes(local_dir: Path, subject: dict[str, Any], commit_msg: str, dry_run: bool) -> bool:
    """Commit và push thay đổi lên GitHub nếu có GH_PAT và không phải dry_run."""
    if dry_run or not os.environ.get("GH_PAT", "").strip() or not (local_dir / ".git").exists():
        return False

    subprocess.run(["git", "-C", str(local_dir), "add", "-A", "data"], check=True)
    diff = subprocess.run(["git", "-C", str(local_dir), "diff", "--cached", "--quiet"])
    if diff.returncode == 0:
        return False

    branch = subject.get("branch", "main")
    subprocess.run(["git", "-C", str(local_dir), "config", "user.name", "exam-agent[bot]"], check=True)
    subprocess.run(
        ["git", "-C", str(local_dir), "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"],
        check=True,
    )
    subprocess.run(["git", "-C", str(local_dir), "commit", "-m", commit_msg], check=True)
    subprocess.run(["git", "-C", str(local_dir), "push", "origin", f"HEAD:{branch}"], check=True)
    return True
