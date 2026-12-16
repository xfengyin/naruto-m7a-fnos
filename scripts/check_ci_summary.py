#!/usr/bin/env python3
"""CI Summary 必须汇总所有 job：防止新加 job 被静默漏掉（假绿）。

解析 `.github/workflows/ci.yml`，找出所有 job id 与 `summary` job 的 `needs`
列表，断言「除 summary 外的每个 job 都在 needs 里」。不依赖 PyYAML（只用标准库，
也不在宿主/CI 安装额外包）。

用法：
    python3 scripts/check_ci_summary.py
    python3 scripts/check_ci_summary.py --file path/to/ci.yml
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CI = ROOT / ".github" / "workflows" / "ci.yml"
SUMMARY_JOB = "summary"

JOB_LINE = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
NEEDS_LINE = re.compile(r"^\s+needs:\s*(.+)$")
NEEDS_ITEM = re.compile(r"[A-Za-z0-9_-]+")


def parse_jobs(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """返回 (job 列表, job -> needs 列表)。"""
    jobs: list[str] = []
    needs: dict[str, list[str]] = {}
    lines = text.splitlines()
    in_jobs = False
    current: str | None = None
    for index, line in enumerate(lines):
        if line.startswith("jobs:"):
            in_jobs = True
            continue
        if not in_jobs:
            continue
        match = JOB_LINE.match(line)
        if match:
            current = match.group(1)
            jobs.append(current)
            needs.setdefault(current, [])
            continue
        if current is None:
            continue
        need = NEEDS_LINE.match(line)
        if need:
            raw = need.group(1).strip()
            if raw.startswith("["):
                items = NEEDS_ITEM.findall(raw.strip("[]"))
            else:
                items = []
                for follow in lines[index + 1 :]:
                    stripped = follow.strip()
                    if stripped.startswith("- "):
                        items.extend(NEEDS_ITEM.findall(stripped[2:]))
                    elif stripped and not stripped.startswith("#"):
                        break
            needs[current].extend(items)
    return jobs, needs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 CI Summary 汇总所有 job")
    parser.add_argument("--file", default=str(DEFAULT_CI))
    args = parser.parse_args(argv)

    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        print(f"CI-SUMMARY: 找不到工作流文件 {path}")
        return 1

    jobs, needs = parse_jobs(text)
    if not jobs:
        print("CI-SUMMARY: 解析不到任何 job（工作流结构变了？）")
        return 1
    if SUMMARY_JOB not in jobs:
        print(f"CI-SUMMARY: 没有 {SUMMARY_JOB} job（分支保护的必需检查依赖它）")
        return 1

    declared = needs.get(SUMMARY_JOB, [])
    missing = [job for job in jobs if job != SUMMARY_JOB and job not in declared]
    unknown = [job for job in declared if job not in jobs]
    print(f"CI-SUMMARY: jobs={jobs}")
    print(f"CI-SUMMARY: {SUMMARY_JOB}.needs={declared}")
    if missing:
        print(f"CI-SUMMARY: FAIL 以下 job 没被 summary 汇总（新加 job 会静默漏检）：{missing}")
        return 1
    if unknown:
        print(f"CI-SUMMARY: FAIL needs 里引用了不存在的 job：{unknown}")
        return 1
    print("CI-SUMMARY: OK（所有 job 都被汇总）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
