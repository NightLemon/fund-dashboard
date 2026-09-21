"""Read-only merge gate for narrowly scoped crawler parser repairs."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


ISOLATED_BRANCH_PREFIX = "codex/repair/"
EVIDENCE_REQUIREMENTS = [
    "replay_before_after",
    "approved_source_canary",
    "risk_assessment",
    "rollback_plan",
    "human_approval",
]


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )


def _git_text(repo: Path, *args: str) -> str | None:
    result = _run_git(repo, *args)
    return result.stdout.strip() if result.returncode == 0 else None


def _default_branch(repo: Path) -> str:
    remote = _git_text(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if remote and "/" in remote:
        return remote.split("/", 1)[1]
    for candidate in ("main", "master"):
        if _run_git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{candidate}").returncode == 0:
            return candidate
    return "main"


def _protected(path: str) -> str | None:
    lowered = path.lower()
    if lowered.startswith(("backend/app/models/", "backend/app/schemas/")) or lowered == "backend/app/crawler/contracts.py":
        return "protected_model_contract_or_schema"
    if lowered.startswith(("backend/alembic/", "alembic/", "migrations/")) or "/migrations/" in lowered:
        return "protected_database_migration"
    if lowered.startswith(("infra/", ".github/workflows/", "deploy/")) or lowered in {"compose.yaml", "compose.yml", "docker-compose.yml"}:
        return "protected_infra_or_deployment"
    if lowered.startswith((".env", "config/")) or "/config/" in lowered or re.search(r"(^|/)(config|database)\.py$", lowered):
        return "protected_permissions_or_config"
    if "workflow" in lowered or "deploy" in lowered:
        return "protected_infra_or_deployment"
    return None


def _allowed(path: str) -> bool:
    return (
        path == "backend/app/crawler/adapters.py"
        or path.startswith("backend/app/crawler/parsers/")
        or bool(re.fullmatch(r"backend/tests/test_crawler_[^/]+\.py", path))
        or path.startswith("backend/tests/fixtures/crawler/")
        or path.startswith("backend/tests/fixtures/fund_nav/")
    )


def _diff_paths(repo: Path, base: str) -> tuple[list[dict[str, Any]], str | None]:
    result = _run_git(repo, "diff", "--name-status", "-z", "--find-renames", f"{base}...HEAD")
    if result.returncode != 0:
        return [], result.stderr.strip() or "无法计算与基线的变更"
    fields = result.stdout.split("\0")
    changes: list[dict[str, Any]] = []
    index = 0
    while index < len(fields) - 1:
        status = fields[index]
        index += 1
        if not status:
            continue
        paths_needed = 2 if status[0] in {"R", "C"} else 1
        paths = fields[index:index + paths_needed]
        index += paths_needed
        if len(paths) != paths_needed or not all(paths):
            return [], "git diff 返回了不完整的文件状态"
        changes.append({"scope": "branch", "status": status, "paths": paths})
    return changes, None


def _worktree_paths(repo: Path) -> tuple[list[dict[str, Any]], str | None]:
    """Parse porcelain-v1 -z without relying on locale-sensitive human output."""
    result = _run_git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if result.returncode != 0:
        return [], result.stderr.strip() or "无法读取工作树状态"
    fields = result.stdout.split("\0")
    changes: list[dict[str, Any]] = []
    index = 0
    while index < len(fields) - 1:
        entry = fields[index]
        index += 1
        if len(entry) < 4 or entry[2] != " ":
            return [], "git status 返回了不完整的文件状态"
        xy, path = entry[:2], entry[3:]
        paths = [path]
        if "R" in xy or "C" in xy:
            if index >= len(fields) - 1 or not fields[index]:
                return [], "git status 返回了不完整的重命名状态"
            paths.append(fields[index])
            index += 1
        if not all(paths):
            return [], "git status 返回了空文件路径"
        changes.append({"scope": "worktree", "status": xy.replace(" ", "") or "?", "paths": paths})
    return changes, None


def inspect_repository(repo: str | Path, base: str | None = None) -> dict[str, Any]:
    """Inspect a branch diff without changing refs, index, worktree, or remote state."""
    root = Path(repo).resolve()
    if _run_git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        raise ValueError(f"不是 Git 工作树：{root}")
    branch = _git_text(root, "branch", "--show-current") or ""
    default_branch = _default_branch(root)
    selected_base = base or default_branch
    violations: list[dict[str, str]] = []
    if not branch:
        violations.append({"code": "detached_head", "detail": "当前不是具名分支"})
    if branch in {"main", "master", default_branch}:
        violations.append({"code": "protected_branch", "detail": f"禁止在受保护分支 {branch or default_branch} 上合并"})
    elif branch and not branch.startswith(ISOLATED_BRANCH_PREFIX):
        violations.append({"code": "branch_not_isolated", "detail": f"分支必须以 {ISOLATED_BRANCH_PREFIX} 开头"})

    branch_changes, diff_error = _diff_paths(root, selected_base)
    if diff_error:
        violations.append({"code": "base_not_resolved", "detail": diff_error})
    worktree_changes, status_error = _worktree_paths(root)
    if status_error:
        violations.append({"code": "worktree_status_unavailable", "detail": status_error})
    changes = branch_changes + worktree_changes
    for change in changes:
        for path in change["paths"]:
            protected = _protected(path)
            if protected:
                violations.append({"code": protected, "detail": path})
            elif not _allowed(path):
                violations.append({"code": "path_not_allowed", "detail": path})

    violations.sort(key=lambda item: (item["code"], item["detail"]))
    status_counts = Counter(f"{change['scope']}:{change['status']}" for change in changes)
    return {
        "branch": branch or None,
        "base": selected_base,
        "default_protected_branch": default_branch,
        "allowed": not violations,
        "violations": violations,
        "diff_summary": {
            "changed_file_count": len({path for change in changes for path in change["paths"]}),
            "status_counts": dict(sorted(status_counts.items())),
            "changes": changes,
        },
        "required_evidence": EVIDENCE_REQUIREMENTS,
    }


def _arguments(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="只读检查 crawler parser 修复是否满足人工合并门禁")
    parser.add_argument("--repo", default=".", help="Git 工作树路径（默认当前目录）")
    parser.add_argument("--base", help="比较基线，默认远端默认分支或 main/master")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        report = inspect_repository(args.repo, args.base)
    except ValueError as exc:
        report = {
            "branch": None, "base": args.base, "default_protected_branch": None, "allowed": False,
            "violations": [{"code": "not_git_worktree", "detail": str(exc)}],
            "diff_summary": {"changed_file_count": 0, "status_counts": {}, "changes": []},
            "required_evidence": EVIDENCE_REQUIREMENTS,
        }
    # GitHub Actions and local Windows shells must receive the same UTF-8 JSON.
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0 if report["allowed"] else 2


if __name__ == "__main__":  # pragma: no cover - command-line entry point
    raise SystemExit(main())
