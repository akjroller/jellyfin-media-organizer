"""Exercise the shell examples without launching a shell or a provider."""

from pathlib import Path

import pytest

from jellyfin_show_organizer.cli import build_parser

pytestmark = pytest.mark.local


@pytest.mark.parametrize("executable", ["./.venv/bin/jmo", r".\.venv\Scripts\jmo.exe"])
def test_documented_help_commands(executable: str) -> None:
    guide = Path(__file__).resolve().parents[2] / "docs" / "getting-started.md"
    section = (
        guide.read_text(encoding="utf-8")
        .split("## Find commands without shell completion\n", 1)[1]
        .split("\n## ", 1)[0]
    )
    examples = [
        line.split()[1:]
        for line in section.splitlines()
        if line.startswith(executable + " ")
    ]
    assert examples, f"No help examples for {executable}"
    parser = build_parser()
    for args in examples:
        assert args[-1] == "--help"
        with pytest.raises(SystemExit) as result:
            parser.parse_args(args)
        assert result.value.code == 0, args
