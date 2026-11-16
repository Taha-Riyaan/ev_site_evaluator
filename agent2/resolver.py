"""Agent 2 (Site Resolver) stub: SiteRequest -> SiteResult. Pure apart from reading settings.

- developer mode: the bus (and model file) pass straight through; match_confidence 'exact'.
- demo mode: the name is looked up in the demo table; match_confidence 'illustrative'.
  Every demo answer is an illustrative mapping, not real geography.
- Missing or empty input -> cannot_parse. An unknown demo name -> outside_coverage.
"""

from __future__ import annotations

from typing import Optional

from agent2.models import DemoLocation, SiteRequest, SiteResult
from agent2.settings import Agent2Settings, load_settings

# The demo table (confirmed 2026-11-09): (name, feeder setting, bus, note). Each entry's model file comes
# from the named setting, so nothing machine-specific is written here.
DEMO_ENTRIES = (
    ("demo_site_a", "ieee123_model_file", "60", "three-phase bus, the reference test case"),
    ("demo_site_b", "ieee123_model_file", "26", "two-phase bus, which shows phase_mismatch"),
)


def demo_table(settings: Agent2Settings) -> list[DemoLocation]:
    """The demo entries whose feeder is configured."""
    out = []
    for name, setting, bus, note in DEMO_ENTRIES:
        path = getattr(settings, setting)
        if path is not None:
            out.append(DemoLocation(name=name, model_file=path.as_posix(), bus=bus, note=note))
    return out


def resolve_site(request: SiteRequest, settings: Optional[Agent2Settings] = None) -> SiteResult:
    if request.mode == "developer":
        bus = (request.bus or "").strip()
        if not bus:
            return SiteResult(status="cannot_parse", source="developer_input", reason="no bus was given")
        if not (request.model_file or "").strip():
            return SiteResult(status="cannot_parse", source="developer_input", reason="no model file was given")
        return SiteResult(status="ok", bus=bus, model_file=request.model_file, match_confidence="exact",
                          source="developer_input")

    settings = settings or load_settings()
    name = (request.demo_location or "").strip()
    if not name:
        return SiteResult(status="cannot_parse", source="demo_table", reason="no demo location was given")
    known = [n for n, *_ in DEMO_ENTRIES]
    entry = next((e for e in demo_table(settings) if e.name.lower() == name.lower()), None)
    if entry is not None:
        return SiteResult(status="ok", bus=entry.bus, model_file=entry.model_file, match_confidence="illustrative",
                          source="demo_table")
    if name.lower() in known:
        setting = next(s for n, s, *_ in DEMO_ENTRIES if n == name.lower())
        return SiteResult(status="outside_coverage", source="demo_table",
                          reason=f"{name}'s feeder isn't configured (set AGENT2_{setting.upper()})")
    return SiteResult(status="outside_coverage", source="demo_table",
                      reason=f"{name} is not in the demo table (known: {', '.join(known)})")
