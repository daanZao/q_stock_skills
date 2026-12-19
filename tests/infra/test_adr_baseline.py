import re
from pathlib import Path

import pytest

from tests.support.fixtures import REPO_ROOT


ADR_DIR = REPO_ROOT / "docs" / "adr"
ADR_PATHS = sorted(ADR_DIR.glob("[0-9][0-9][0-9][0-9]-*.md"))


@pytest.mark.parametrize("path", ADR_PATHS, ids=lambda path: path.name)
def test_adr_rc1_baseline(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    assert lines[0].startswith("# ADR "), path.name
    assert lines[1] == "", path.name
    status = lines[2]

    if status == "Status: Accepted":
        assert lines[3] == "Baseline: 0.1.0rc1", path.name
        assert lines.count("Status: Accepted") == 1, path.name
        assert lines.count("Baseline: 0.1.0rc1") == 1, path.name
        for section in ("## Context", "## Decision", "## Consequences"):
            assert section in lines, f"{path.name}: missing {section}"
        assert "## Evidence" not in lines, path.name
        assert not re.search(
            r"^#{2,6} .*(?:修订|补记|时点说明|当前事实|交付流水|执行证据)",
            text,
            re.MULTILINE,
        ), path.name
        assert not re.search(
            r"^20\d{2}-\d{2}-\d{2}.*(?:修订|补记|时点|交付|实现)",
            text,
            re.MULTILINE,
        ), path.name
        assert not re.search(r"\b\d+ passed\b", text), path.name
        assert not re.search(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", text), path.name
    else:
        assert re.fullmatch(r"Status: Superseded by ADR \d{4}", status), path.name
        assert not re.search(r"^Baseline:", text, re.MULTILINE), path.name
