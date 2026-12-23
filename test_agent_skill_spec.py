from __future__ import annotations

from pathlib import Path

import pytest

from agent_skill_spec import discover_agent_skills, parse_agent_skill


def _write_skill(root: Path, name: str = "data-analysis", frontmatter: str | None = None, body: str = "Use approved tools only."):
    folder = root / name
    folder.mkdir(parents=True)
    metadata = frontmatter or (
        f"name: {name}\ndescription: Analyze structured data and produce verified reports."
    )
    (folder / "SKILL.md").write_text(f"---\n{metadata}\n---\n\n{body}\n", encoding="utf-8")
    return folder


def test_parse_minimal_portable_skill():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root)
        manifest = parse_agent_skill(folder, root_dir=root)
        assert manifest.name == "data-analysis"
        assert manifest.instructions == "Use approved tools only."
        assert manifest.allowed_tools == ()


def test_parse_optional_fields_and_metadata_without_granting_permissions():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(
            root,
            frontmatter=(
                "name: data-analysis\n"
                "description: Analyze data and validate source quality.\n"
                "license: Apache-2.0\n"
                "compatibility: Requires Python 3.12.\n"
                "metadata:\n  owner: geolink\n  version: '1.2'\n"
                "allowed-tools: 'Read Search'"
            ),
        )
        manifest = parse_agent_skill(folder, root_dir=root)
        assert manifest.license == "Apache-2.0"
        assert manifest.metadata == {"owner": "geolink", "version": "1.2"}
        assert manifest.allowed_tools == ("Read", "Search")
        # This is descriptive metadata only; the parser does not authorize tools.


@pytest.mark.parametrize("name", ["PDF-Processing", "-bad", "bad-", "two--hyphens", "bad_name"])
def test_reject_invalid_skill_names(name):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root, name=name)
        with pytest.raises(ValueError):
            parse_agent_skill(folder, root_dir=root)


def test_reject_parent_directory_name_mismatch():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root, frontmatter="name: another-skill\ndescription: A valid description.")
        with pytest.raises(ValueError, match="match its parent"):
            parse_agent_skill(folder, root_dir=root)


def test_reject_missing_description_and_unknown_fields():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root, frontmatter="name: data-analysis")
        with pytest.raises(ValueError, match="description"):
            parse_agent_skill(folder, root_dir=root)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root, frontmatter="name: data-analysis\ndescription: Valid description.\nunknown: value")
        with pytest.raises(ValueError, match="unsupported frontmatter"):
            parse_agent_skill(folder, root_dir=root)


def test_reject_malformed_yaml_and_unclosed_frontmatter():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(root, frontmatter="name: [unterminated\ndescription: bad")
        with pytest.raises(ValueError, match="invalid YAML"):
            parse_agent_skill(folder, root_dir=root)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "data-analysis"
        folder.mkdir()
        (folder / "SKILL.md").write_text("---\nname: data-analysis\n", encoding="utf-8")
        with pytest.raises(ValueError, match="not closed"):
            parse_agent_skill(folder, root_dir=root)


def test_discovery_loads_metadata_only_and_reports_invalid_directories():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        valid = _write_skill(root)
        invalid = root / "broken"
        invalid.mkdir()
        result = discover_agent_skills(root)
        assert len(result["skills"]) == 1
        assert "instructions" not in result["skills"][0]
        assert len(result["errors"]) == 1
        assert result["errors"][0]["directory"] == "broken"


def test_reject_skill_directory_escape():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
        root = Path(tmp)
        external = _write_skill(Path(outside), name="outside-skill")
        link = root / "outside-skill"
        try:
            link.symlink_to(external, target_is_directory=True)
        except OSError:
            pytest.skip("symlink creation is unavailable")
        with pytest.raises(ValueError, match="escapes"):
            parse_agent_skill(link, root_dir=root)

def test_skill_names_may_contain_lowercase_digits():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = _write_skill(
            root,
            name="pdf2text-v2",
            frontmatter=(
                "name: pdf2text-v2\n"
                "description: Convert PDF files into validated text."
            ),
        )
        manifest = parse_agent_skill(folder, root_dir=root)
        assert manifest.name == "pdf2text-v2"


def test_parse_agent_skill_content_without_local_directory():
    from agent_skill_spec import parse_agent_skill_content

    content = (
        "---\\n"
        "name: durable-research\\n"
        "description: Research sources and preserve evidence.\\n"
        "metadata:\\n  geolink.roles: researcher\\n"
        "---\\n\\n"
        "Prefer primary sources and identify uncertainty.\\n"
    )
    manifest = parse_agent_skill_content(
        content, expected_name="durable-research", include_instructions=True,
    )
    assert manifest.name == "durable-research"
    assert manifest.skill_dir == ""
    assert manifest.metadata == {"geolink.roles": "researcher"}
    assert manifest.instructions == "Prefer primary sources and identify uncertainty."
