from prospect_copilot.config import Segment
from prospect_copilot.discover import (
    build_queries,
    candidates_from_csv,
    company_name_from_title,
    result_to_candidate,
)


def test_build_queries():
    seg = Segment(name="Insurers", keywords=["insurance company"])
    qs = build_queries(seg, "India", ["{keyword} {country}", "largest {keyword} companies in {country}"])
    assert qs == ["insurance company India", "largest insurance company companies in India"]


def test_filters_directories_news_and_listicles():
    def r(href, title="X"):
        return result_to_candidate({"href": href, "title": title}, "s", "India")[0]

    assert r("https://en.wikipedia.org/wiki/List_of_hospitals") is None
    assert r("https://www.linkedin.com/company/foo") is None
    assert r("https://www.naukri.com/jobs") is None
    assert r("https://health.economictimes.indiatimes.com/news/x") is None
    assert r("https://www.somehealthnews.com/") is None
    assert r("https://www.blog.example.com/top-10", "Top 10 hospital chains in India") is None
    assert r("/go/v1/relative-redirect") is None
    ok = r("https://www.hcghospitals.com/", "HCG Hospitals | Cancer Care")
    assert ok and ok.domain == "hcghospitals.com" and ok.name == "HCG Hospitals"


def test_company_name_from_title_fallback():
    assert company_name_from_title("Welcome | Home", "acme-foods.co.nz") == "Acme Foods"


def test_csv_import_apollo_columns():
    data = "Company,Website,Industry,Company Country\nFonterra,https://www.fonterra.com,Dairy,New Zealand\nNo site,,X,Y\n"
    cands = candidates_from_csv(data.encode("utf-8-sig"))
    assert len(cands) == 1
    c = cands[0]
    assert (c.name, c.domain, c.segment, c.country, c.source) == ("Fonterra", "fonterra.com", "Dairy", "New Zealand", "csv")
