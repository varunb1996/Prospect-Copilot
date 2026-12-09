import pytest

from prospect_copilot.dedupe import dedupe, names_match, normalize_domain, normalize_name
from prospect_copilot.ledger import Ledger
from prospect_copilot.models import Candidate


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://www.apollohospitals.com/about-us?x=1", "apollohospitals.com"),
        ("http://WWW.ApolloHospitals.com/", "apollohospitals.com"),
        ("apollohospitals.com", "apollohospitals.com"),
        ("careers.apollohospitals.com/jobs", "apollohospitals.com"),
        ("https://shop.example.co.in/path", "example.co.in"),
        ("https://www.fonterra.co.nz", "fonterra.co.nz"),
        ("https://user:pw@www.example.com:8443/a", "example.com"),
        ("  https://Example.COM  ", "example.com"),
        ("", ""),
        ("not a domain", ""),
        ("localhost", ""),
    ],
)
def test_normalize_domain(raw, expected):
    assert normalize_domain(raw) == expected


def test_normalize_name_strips_legal_suffixes():
    assert normalize_name("Apollo Hospitals Enterprise Ltd.") == "apollo hospitals enterprise"
    assert normalize_name("Tata Steel Limited") == "tata steel"
    assert normalize_name("Smith & Sons Pvt. Ltd") == "smith and sons"


def test_names_match_fuzzy():
    assert names_match("Fonterra Co-operative Group Ltd", "Fonterra Co-operative Group")
    assert names_match("Apollo Hospitals Enterprise Limited", "Apollo Hospitals Enterprise")
    assert not names_match("Apollo Hospitals", "Apollo Tyres")
    assert not names_match("", "Anything")


def c(name, domain):
    return Candidate(name=name, domain=domain, segment="s", country="India")


def test_dedupe_within_batch_and_against_ledger():
    cands = [
        c("Apollo Hospitals", "https://www.apollohospitals.com/"),
        c("Apollo Hospitals Group", "apollohospitals.com/contact"),  # same domain
        c("Fortis Healthcare", "fortishealthcare.com"),  # in ledger by domain
        c("Max Healthcare Ltd", "maxhealthcare.in"),
        c("Max Healthcare", "max-hospitals.example.com"),  # fuzzy name dup
        c("Broken", "not a domain"),
    ]
    kept, skipped = dedupe(cands, existing_domains=["www.fortishealthcare.com"], existing_names=[])
    assert [k.domain for k in kept] == ["apollohospitals.com", "maxhealthcare.in"]
    reasons = {s.name: r for s, r in skipped}
    assert reasons["Apollo Hospitals Group"] == "duplicate domain"
    assert reasons["Fortis Healthcare"] == "already in ledger"
    assert reasons["Max Healthcare"].startswith("name matches")
    assert reasons["Broken"] == "invalid domain"


def test_dedupe_skips_names_already_in_ledger():
    kept, skipped = dedupe([c("Fonterra Ltd", "fonterra.com")], existing_names=["Fonterra"])
    assert not kept and skipped[0][1].startswith("name matches")


def test_ledger_insert_is_idempotent(tmp_path):
    led = Ledger(tmp_path / "t.db")
    assert led.add_candidate(c("A", "a.com")) is not None
    assert led.add_candidate(c("A again", "a.com")) is None
    led.update("a.com", icp_score=70, status="scored")
    m = led.metrics()
    assert m["discovered"] == 1 and m["scored"] == 1 and m["avg_score"] == 70
    with pytest.raises(ValueError):
        led.update("a.com", status="bogus")
