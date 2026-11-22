import re
import tomllib
from pathlib import Path

import pytest

SCRIPTS = sorted(p for p in (Path(__file__).resolve().parent.parent / "scripts").glob("*.py")
                 if p.read_text().startswith("# /// script"))


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_pep723_header_parses(path):
    # uv reads this block as TOML; a stray line in it stops the script from running at all
    m = re.match(r"# /// script\n((?:#.*\n)*?)# ///\n", path.read_text())
    assert m, "unterminated script block"
    body = "".join(line[2:] if line.startswith("# ") else line[1:] for line in m.group(1).splitlines(True))
    meta = tomllib.loads(body)
    assert "dependencies" in meta
