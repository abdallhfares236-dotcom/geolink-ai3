from pathlib import Path

from agent_skill_spec import discover_agent_skills, parse_agent_skill


def test_engineering_execution_skill_is_valid_and_non_privileged():
    root = Path(__file__).resolve().parent / "custom_skills"
    manifest = parse_agent_skill(
        root / "engineering-execution",
        root_dir=root,
        include_instructions=True,
    )

    assert manifest.name == "engineering-execution"
    assert manifest.allowed_tools == ()
    assert manifest.metadata["geolink.roles"] == "planner, researcher, coder, tester, general"
    assert "Required work cycle" in manifest.instructions
    assert "Teach every relevant institutional role" in manifest.instructions
    assert "Merge only when explicitly authorized" in manifest.instructions
    assert "Never infer a later state from an earlier one" in manifest.instructions
    assert "Schema migration compatibility" in manifest.instructions
    assert "Shell and workflow interpolation" in manifest.instructions
    assert "Expired lease and competing recovery workers" in manifest.instructions
    assert "Permanent continuous-learning obligation" in manifest.instructions
    charter = Path(__file__).resolve().parent / "docs" / "institution" / "CONTINUOUS_LEARNING_CHARTER.md"
    charter_text = charter.read_text(encoding="utf-8")
    assert "Permanent operating principle" in charter_text
    assert "Every engineering round" in charter_text
    assert "effectiveness" in charter_text.lower()
    assert "digest-bind" in charter_text.lower()

    discovered = discover_agent_skills(root)
    assert discovered["errors"] == []
    assert any(item["name"] == "engineering-execution" for item in discovered["skills"])
