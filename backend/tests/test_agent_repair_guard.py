import importlib.util
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "agent_repair_guard.py"
SPEC = importlib.util.spec_from_file_location("agent_repair_guard", SCRIPT)
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = guard
SPEC.loader.exec_module(guard)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _write(repo: Path, path: str, content: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "guard-test")
    _git(repo, "config", "user.email", "guard@example.test")
    _write(repo, "README.md", "baseline\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "baseline")
    return repo


def _commit(repo: Path, path: str, content: str) -> None:
    _write(repo, path, content)
    _git(repo, "add", path)
    _git(repo, "commit", "-m", f"change {path}")


def test_allows_isolated_adapter_repair_without_changing_git_state(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "codex/repair/nav-parser")
    _commit(repo, "backend/app/crawler/adapters.py", "# repair\n")
    _commit(repo, "backend/tests/test_crawler_core.py", "# regression\n")
    before = _git(repo, "status", "--porcelain=v1")
    report = guard.inspect_repository(repo, "main")
    after = _git(repo, "status", "--porcelain=v1")
    assert before == after == ""
    assert report["allowed"] is True
    assert report["branch"] == "codex/repair/nav-parser" and report["base"] == "main"
    assert report["diff_summary"]["changed_file_count"] == 2
    assert report["required_evidence"] == [
        "replay_before_after", "approved_source_canary", "risk_assessment", "rollback_plan", "human_approval",
    ]


def test_rejects_protected_branch(tmp_path):
    repo = _repo(tmp_path)
    report = guard.inspect_repository(repo, "main")
    assert report["allowed"] is False
    assert {item["code"] for item in report["violations"]} == {"protected_branch"}


def test_rejects_protected_paths_on_an_isolated_branch(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "codex/repair/forbidden-model")
    _commit(repo, "backend/app/models/crawler.py", "# forbidden\n")
    report = guard.inspect_repository(repo, "main")
    assert report["allowed"] is False
    assert {item["code"] for item in report["violations"]} == {"protected_model_contract_or_schema"}


def test_rejects_non_isolated_branch_and_unapproved_path(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "repair/nav")
    _commit(repo, "backend/app/crawler/quality.py", "# outside parser surface\n")
    report = guard.inspect_repository(repo, "main")
    assert report["allowed"] is False
    assert {item["code"] for item in report["violations"]} == {"branch_not_isolated", "path_not_allowed"}
    assert report["violations"] == sorted(report["violations"], key=lambda item: (item["code"], item["detail"]))


def test_reports_allowed_uncommitted_adapter_without_changing_git_state(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "codex/repair/uncommitted-adapter")
    _write(repo, "backend/app/crawler/adapters.py", "# uncommitted repair\n")
    before = _git(repo, "status", "--porcelain=v1")
    report = guard.inspect_repository(repo, "main")
    after = _git(repo, "status", "--porcelain=v1")
    assert before == after
    assert report["allowed"] is True
    assert report["diff_summary"]["changed_file_count"] == 1
    assert report["diff_summary"]["changes"] == [{
        "scope": "worktree", "status": "??", "paths": ["backend/app/crawler/adapters.py"],
    }]


def test_rejects_uncommitted_forbidden_config_and_model(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "codex/repair/uncommitted-forbidden")
    _write(repo, "backend/app/config.py", "# forbidden config\n")
    _write(repo, "backend/app/models/crawler.py", "# forbidden model\n")
    before = _git(repo, "status", "--porcelain=v1")
    report = guard.inspect_repository(repo, "main")
    after = _git(repo, "status", "--porcelain=v1")
    assert before == after
    assert report["allowed"] is False
    assert {item["code"] for item in report["violations"]} == {
        "protected_permissions_or_config", "protected_model_contract_or_schema",
    }


def test_checks_both_paths_of_a_staged_rename(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "backend/app/crawler/adapters.py", "# baseline adapter\n")
    _git(repo, "checkout", "-b", "codex/repair/rename-bypass")
    _git(repo, "mv", "backend/app/crawler/adapters.py", "backend/app/config.py")
    before = _git(repo, "status", "--porcelain=v1")
    report = guard.inspect_repository(repo, "main")
    after = _git(repo, "status", "--porcelain=v1")
    assert before == after
    assert report["allowed"] is False
    assert {item["code"] for item in report["violations"]} == {"protected_permissions_or_config"}
    change = report["diff_summary"]["changes"][0]
    assert change["scope"] == "worktree" and change["status"] == "R"
    assert set(change["paths"]) == {"backend/app/crawler/adapters.py", "backend/app/config.py"}
