"""Safe Markdown summary rendering for skill-effectiveness human reviews."""
from __future__ import annotations

import math
from typing import Any


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    return str(value).replace("|", r"\|").replace("`", r"\`").replace("\r", " ").replace("\n", " ")


def _number(value: Any, *, percent: bool = False) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value:.1%}" if percent else f"{value:+.4f}"


def render_review_summary(result: dict[str, Any]) -> str:
    """Render evidence fields already matched to immutable persisted evaluations."""
    lines = ["## GeoLink skill effectiveness review", ""]
    requests = result.get("requests")
    if isinstance(requests, list):
        lines.append(f"- Pending review requests: {len(requests)}")
        if not requests:
            lines.append("- No pending skill effectiveness reviews.")
        else:
            lines.extend([
                "",
                "| Request | Evaluation | Benchmark | Candidate revision | Win rate | Mean delta | Verification | Expires (epoch) |",
                "|---|---|---|---|---:|---:|---|---:|",
            ])
            for row in requests:
                lines.append(
                    "| " + " | ".join((
                        f"`{_cell(row.get('request_id'))}`",
                        f"`{_cell(row.get('evaluation_id'))}`",
                        _cell(row.get("benchmark_id")),
                        f"`{_cell(row.get('candidate_revision'))}`",
                        _number(row.get("candidate_win_rate"), percent=True),
                        _number(row.get("mean_score_delta")),
                        _cell(row.get("verification_status")),
                        _cell(row.get("expires_at")),
                    )) + " |"
                )
    else:
        lines.append(f"- Decision result: {_cell(result.get('status', 'unknown'))}")
        lines.append("- Skill activation: not performed.")
        lines.append("- Worker permissions changed: not performed.")
    return "\n".join(lines) + "\n"
