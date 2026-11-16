"""Offline tests for the Agent 2 (Site Resolver) stub.

    python -m pytest agent2/testing -q
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent2.models import SiteRequest, SiteResult
from agent2.resolver import DEMO_ENTRIES, demo_table, resolve_site
from agent2.settings import load_settings

FEEDER = "C:/feeders/123Bus/IEEE123Master.dss"
S = load_settings(ieee123_model_file=FEEDER)


def dev(**kw) -> SiteResult:
    return resolve_site(SiteRequest(run_id="r", mode="developer", **kw), S)


def demo(name) -> SiteResult:
    return resolve_site(SiteRequest(run_id="r", mode="demo", demo_location=name), S)


def test_developer_mode_passes_the_bus_through():
    r = dev(bus=" 60 ", model_file=FEEDER)
    assert (r.status, r.bus, r.model_file, r.match_confidence, r.source) == ("ok", "60", FEEDER, "exact",
                                                                              "developer_input")
    assert r.coordinates is None


@pytest.mark.parametrize("kw,why", [(dict(model_file=FEEDER), "no bus"), (dict(bus="", model_file=FEEDER), "no bus"),
                                    (dict(bus="60"), "no model file")])
def test_developer_mode_missing_input_cannot_parse(kw, why):
    r = dev(**kw)
    assert r.status == "cannot_parse" and why in r.reason and r.source == "developer_input"


@pytest.mark.parametrize("name,bus", [("demo_site_a", "60"), ("demo_site_b", "26"), ("DEMO_SITE_A", "60")])
def test_demo_entries(name, bus):
    r = demo(name)
    assert (r.status, r.bus, r.model_file, r.match_confidence, r.source) == ("ok", bus, FEEDER, "illustrative",
                                                                              "demo_table")


@pytest.mark.parametrize("name", [None, "", "   "])
def test_demo_missing_input_cannot_parse(name):
    r = demo(name)
    assert r.status == "cannot_parse" and r.source == "demo_table"


def test_demo_unknown_name_is_outside_coverage():
    r = demo("demo_site_z")
    assert r.status == "outside_coverage" and "demo_site_z is not in the demo table" in r.reason


def test_demo_feeder_not_configured():
    r = resolve_site(SiteRequest(run_id="r", mode="demo", demo_location="demo_site_a"),
                     load_settings(ieee123_model_file=None))
    assert r.status == "outside_coverage" and "AGENT2_IEEE123_MODEL_FILE" in r.reason


def test_demo_table_entries_are_invented_names_on_one_feeder():
    table = demo_table(S)
    assert [(e.name, e.bus) for e in table] == [("demo_site_a", "60"), ("demo_site_b", "26")]
    assert all(e.model_file == FEEDER and e.note for e in table) and len(DEMO_ENTRIES) == 2


def test_relative_feeder_path_resolves_against_root():
    import config
    s = load_settings(ieee123_model_file="feeders/IEEE123Master.dss")
    assert s.ieee123_model_file == config.ROOT / "feeders" / "IEEE123Master.dss"


def test_site_result_needs_its_fields():
    with pytest.raises(ValidationError, match="requires: bus"):
        SiteResult(status="ok", source="demo_table", model_file=FEEDER, match_confidence="illustrative")
    with pytest.raises(ValidationError, match="requires a reason"):
        SiteResult(status="cannot_parse", source="demo_table")
    r = demo("demo_site_a")
    assert SiteResult.model_validate(r.model_dump(mode="json")) == r
