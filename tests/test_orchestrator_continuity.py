from institutional_continuity import InstitutionalContinuity
from geolink_orchestrator import GeoLinkOrchestrator
import pytest


def _orchestrator_with_store(tmp_path):
    orchestrator = GeoLinkOrchestrator.__new__(GeoLinkOrchestrator)
    orchestrator.continuity = InstitutionalContinuity(
        str(tmp_path / "institutional-continuity.sqlite3")
    )
    return orchestrator


def test_orchestrator_exposes_institutional_handoff(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    briefing = orchestrator.get_continuity_briefing()

    assert "# GeoLink Institutional Handoff" in briefing
    assert "GeoLink independent AI organization" in briefing
    assert "does not authorize repository writes" in briefing


def test_orchestrator_records_planned_progress(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    result = orchestrator.record_continuity_event(
        "progress",
        "Integrate session continuity",
        "The orchestrator can now load the institutional briefing.",
        status="planned",
    )

    assert result["ok"] is True
    briefing = orchestrator.get_continuity_briefing()
    assert "Integrate session continuity" in briefing
    assert "| progress | planned]" in briefing


def test_orchestrator_cannot_mark_progress_verified_without_evidence(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    with pytest.raises(ValueError, match="evidence reference"):
        orchestrator.record_continuity_event(
            "verification",
            "Claim CI passed",
            "This claim has no attached evidence.",
            status="verified",
        )
