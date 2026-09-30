"""Markdown tables in the shipped docs stay real tables, and the README names the editable seed template."""

from __future__ import annotations

import re

import pytest
from test_ai_support import REPO_ROOT

from app import constants

DOCS = [REPO_ROOT / "README.md", REPO_ROOT / "docs" / "AGENT_API.md"]
DELIMITER = re.compile(r"^\|(\s*:?-{3,}:?\s*\|)+\s*$")


def table_problems(text: str) -> list[str]:
    problems: list[str] = []
    lines = text.splitlines()
    fenced = False
    in_table = False
    for number, line in enumerate(lines, start=1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            in_table = False
            continue
        if fenced or not line.startswith("|"):
            in_table = False
            continue
        if not in_table:
            following = lines[number] if number < len(lines) else ""
            if not DELIMITER.match(following):
                problems.append(f"line {number}: table row without a header and delimiter row: {line[:60]}")
            in_table = True
    return problems


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.name)
def test_every_table_has_a_header_and_delimiter_row(path):
    assert table_problems(path.read_text(encoding="utf-8")) == []


def test_the_checker_catches_rows_stranded_outside_their_table():
    broken = "| a | b |\n|---|---|\n| 1 | 2 |\n\ntext in between\n\n| 3 | 4 |\n"
    assert len(table_problems(broken)) == 1


def test_readme_points_to_the_seed_template_and_its_categories():
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "backend/app/seed/default_template.json" in text
    assert (REPO_ROOT / "backend" / "app" / "seed" / "default_template.json").is_file()
    for category in constants.CATEGORY_KEYS:
        assert category in text, f"README should list the category {category}"
