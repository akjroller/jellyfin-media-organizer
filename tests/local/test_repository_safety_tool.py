from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools import check_repository_safety as safety


def _without_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(safety, "_reachable_commit_messages", lambda: ())


@pytest.mark.parametrize(
    "suffix",
    [".py", ".ps1", ".sh", ".bat", ".cmd", ".ini", ".cfg"],
)
def test_repository_safety_scans_source_script_and_config_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    suffix: str,
) -> None:
    relative = Path(f"sample{suffix}")
    private_path = "C:" + "\\" + "Users" + "\\" + "PrivateProfile" + "\\" + "state"
    (tmp_path / relative).write_text(private_path, encoding="utf-8")
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: (relative,))
    _without_history(monkeypatch)

    with pytest.raises(SystemExit, match="machine-specific user-profile path"):
        safety.main()


def test_repository_safety_scans_source_for_assistant_attribution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    relative = Path("sample.py")
    attribution = "".join(("Chat", "GPT"))
    (tmp_path / relative).write_text(attribution, encoding="utf-8")
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: (relative,))
    _without_history(monkeypatch)

    with pytest.raises(SystemExit, match="development-assistant attribution"):
        safety.main()


def test_repository_safety_keeps_documented_example_profile_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    relative = Path("example.ps1")
    example_path = "C:" + "\\" + "Users" + "\\" + "ExampleUser" + "\\" + "state"
    (tmp_path / relative).write_text(example_path, encoding="utf-8")
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: (relative,))
    _without_history(monkeypatch)

    safety.main()

    assert "repository safety gate passed" in capsys.readouterr().out


def test_repository_safety_scans_reachable_commit_messages_for_profile_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    private_path = "C:" + "\\" + "Users" + "\\" + "PrivateProfile" + "\\" + "state"
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: ())
    monkeypatch.setattr(safety, "_reachable_commit_messages", lambda: (private_path,))

    with pytest.raises(SystemExit, match="reachable commit message"):
        safety.main()


def test_repository_safety_scans_reachable_commit_messages_for_attribution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    attribution = "".join(("Chat", "GPT"))
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: ())
    monkeypatch.setattr(safety, "_reachable_commit_messages", lambda: (attribution,))

    with pytest.raises(SystemExit, match="reachable commit message"):
        safety.main()


def test_repository_safety_allows_clean_reachable_commit_messages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "_tracked_paths", lambda: ())
    monkeypatch.setattr(
        safety,
        "_reachable_commit_messages",
        lambda: ("Harden deterministic audit reporting", "Improve recovery tests"),
    )

    safety.main()

    assert "repository safety gate passed" in capsys.readouterr().out


def _git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_only_messages_after_the_published_history_are_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "Published")
    published = _git(tmp_path, "rev-parse", "HEAD")
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "CHECKED_SINCE", published)
    assert safety._reachable_commit_messages() == ()

    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "Second", "-m", "Body")
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "Third")
    assert safety._reachable_commit_messages() == ("Third", "Second\n\nBody")


def test_every_message_is_checked_when_the_published_commit_is_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "Only commit")
    monkeypatch.setattr(safety, "ROOT", tmp_path)
    monkeypatch.setattr(safety, "CHECKED_SINCE", "0" * 40)

    assert safety._reachable_commit_messages() == ("Only commit",)
