from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG_PATH = ROOT / "CHANGELOG.md"
AUTOMATION_COMMIT_SUBJECT = "docs: update changelog [skip ci]"


@dataclass(frozen=True)
class Commit:
    hash: str
    committed_at: str
    author: str
    subject: str
    parents: tuple[str, ...]
    files: tuple[str, ...]


def parse_git_log(output: str) -> list[Commit]:
    commits = []
    for record in output.split("\x1e"):
        if not record.strip():
            continue
        lines = record.lstrip("\r\n").splitlines()
        fields = lines[0].split("\x1f", 4)
        if len(fields) != 5:
            raise ValueError(f"無法解析 Git 提交紀錄：{lines[0]}")
        commit_hash, committed_at, author, subject, parents = fields
        if subject == AUTOMATION_COMMIT_SUBJECT:
            continue
        files = tuple(line for line in lines[1:] if line.strip())
        commits.append(
            Commit(commit_hash, committed_at, author, subject, tuple(parents.split()), files)
        )
    return commits


def read_commits() -> list[Commit]:
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "log",
            "--format=%x1e%H%x1f%cI%x1f%an%x1f%s%x1f%P",
            "--name-only",
            "--no-renames",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    commits = parse_git_log(result.stdout)
    for index, commit in enumerate(commits):
        if commit.files or len(commit.parents) < 2:
            continue
        merge_diff = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "--no-renames",
                "-r",
                commit.parents[0],
                commit.hash,
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        files = tuple(line for line in merge_diff.stdout.splitlines() if line.strip())
        commits[index] = Commit(
            commit.hash,
            commit.committed_at,
            commit.author,
            commit.subject,
            commit.parents,
            files,
        )
    return commits


def render_changelog(commits: list[Commit]) -> str:
    lines = [
        "# 更新日誌",
        "",
        "此檔案由 GitHub Actions 根據推送至 `main` 的 Git 提交自動產生。",
        "每筆紀錄包含提交日期與時間（台灣時間，UTC+08:00）、提交者、提交訊息與異動檔案。",
        "",
    ]
    current_date = None
    for commit in commits:
        committed_at = datetime.fromisoformat(commit.committed_at).astimezone(
            timezone(timedelta(hours=8))
        )
        commit_date = committed_at.strftime("%Y-%m-%d")
        if commit_date != current_date:
            current_date = commit_date
            lines.extend((f"## {current_date}", ""))
        lines.append(
            f"- **{committed_at.strftime('%H:%M')}** — **{commit.subject}** — "
            f"{commit.author} (`{commit.hash[:7]}`)"
        )
        if commit.files:
            escaped_paths = [path.replace("`", "\\`") for path in commit.files]
            paths = ", ".join(f"`{path}`" for path in escaped_paths)
            lines.append(f"  - 異動檔案：{paths}")
        else:
            lines.append("  - 異動檔案：無")
    if not commits:
        lines.append("尚無提交紀錄。")
    return "\n".join(lines) + "\n"


def main() -> None:
    CHANGELOG_PATH.write_text(render_changelog(read_commits()), encoding="utf-8")


if __name__ == "__main__":
    main()
