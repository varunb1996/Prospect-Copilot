import pytest
from pydantic import ValidationError

from prospect_copilot.config import (
    ICPConfig,
    available_configs,
    dump_config,
    load_config,
    parse_config,
)
from prospect_copilot.paths import DEFAULT_CONFIG

MINIMAL = """
seller:
  name: Acme
  description: We sell widgets.
  value_proposition: Cheaper widgets.
segments: [manufacturers, insurers]
countries: [India]
scoring_rubric:
  - {criterion: Multi-site, weight: 50}
  - {criterion: Segment fit, weight: 50}
"""


def test_default_config_loads():
    cfg = load_config(DEFAULT_CONFIG)
    assert isinstance(cfg, ICPConfig)
    assert [s.name for s in cfg.segments] == [
        "Multi-site hospital groups",
        "Agribusinesses",
        "Manufacturers",
        "Insurers",
    ]
    assert cfg.countries == ["India", "New Zealand", "US"]
    assert cfg.rubric_total == 100
    assert cfg.min_score_for_outreach == 60
    assert cfg.targets_per_segment == 10


@pytest.mark.parametrize("path", list(available_configs().values()))
def test_all_shipped_configs_valid(path):
    cfg = load_config(path)
    assert cfg.seller.name and cfg.segments and cfg.countries


def test_string_segments_and_defaults():
    cfg = parse_config(MINIMAL)
    assert cfg.segments[0].name == "manufacturers"
    assert cfg.segments[0].keywords == ["manufacturers"]
    assert cfg.min_score_for_outreach == 60
    assert cfg.discovery.query_templates  # defaults filled


def test_roundtrip_dump_parse():
    cfg = parse_config(MINIMAL)
    again = parse_config(dump_config(cfg))
    assert again == cfg


def test_missing_seller_rejected():
    with pytest.raises(ValidationError):
        parse_config("segments: [a]\ncountries: [b]\nscoring_rubric: [{criterion: x, weight: 1}]")


def test_empty_segments_rejected():
    bad = MINIMAL.replace("segments: [manufacturers, insurers]", "segments: []")
    with pytest.raises(ValidationError):
        parse_config(bad)


def test_bad_score_range_rejected():
    with pytest.raises(ValidationError):
        parse_config(MINIMAL + "\nmin_score_for_outreach: 150\n")


def test_non_mapping_rejected():
    with pytest.raises(ValueError):
        parse_config("- just\n- a list\n")
