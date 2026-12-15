"""The owner channel can account for every requested, issuer-bound citation."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from underwriting_foreign_financials import ReferenceBudget, bounded_sources, source_budget
from underwriting_primary_references import collect_requested_documents
from underwriting_source_profiles import configure_source_budget

BASE = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/"


def setup_issuer(root, ticker="X"):
    for file, data in [
        ("config/compounder_research.json", {"companies": {ticker: {}}}),
        ("portfolio/registry.json", {"holdings": {ticker: {"download": {"cik": "0000123"}}}}),
    ]:
        p = root / "_system" / file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data), encoding="utf-8")
    configure_source_budget(root, ticker)


def collect(cik, fetch):
    links = "".join(f'<tr><td><a href="{i}.htm">Credit Agreement and covenant definitions</a></td></tr>'
                    for i in list(range(12)) + [5])
    sources = [{"source_url": BASE+"report.htm", "raw": ("<table>"+links+"</table>").encode(),
                "filed": "2026-01-01"}]
    return collect_requested_documents({"cik": cik}, "123", "2026-03-01", sources,
                                       ["credit agreement", "covenant"], fetch, require_all_citations=True)


@bounded_sources
def test_all_requested_citations_once_with_identity_and_auditable_failures(tmp_path):
    setup_issuer(tmp_path)
    calls = []
    def read(url):
        calls.append(url)
        if url.endswith("/4.htm"):
            raise OSError("Source unavailable")
        return b"<p>Cash, debt and capital. "+b"Complete operative principal, maturity and payment terms. "*30+b"</p>"
    docs, errors = collect("0000123", read)
    assert len(docs) == 11 and [e["source_url"] for e in errors] == [BASE+"4.htm"]
    assert len(calls) == 12 and set(calls) == {BASE+str(i)+".htm" for i in range(12)}
    assert collect("123", read) == (docs, errors) and len(calls) == 12
    audit = source_budget().snapshot()
    assert audit["counts"] == [12, 0] and audit["requested_citation_cik"] == "123"
    with pytest.raises(ValueError):
        ReferenceBudget().resume(audit)
    restored = ReferenceBudget()
    restored.configure_issuer_citations("123")
    restored.resume(audit)
    assert restored.snapshot() == audit
    with pytest.raises(ValueError, match="original collection scope"):
        restored.fetch(BASE+"5.htm", 0, read)
    with pytest.raises(ValueError, match="capacity"):
        restored.fetch(BASE+"other.htm", 0, read)
    audit["urls_by_layer"][0][-1] = BASE.replace("/123/", "/456/")+"other.htm"
    with pytest.raises(ValueError, match="outside"):
        restored.resume(audit)


@bounded_sources
def test_reject_wrong_submission_or_external_destination_before_download(tmp_path):
    setup_issuer(tmp_path)
    with pytest.raises(ValueError, match="issuer mismatch"):
        collect("999", lambda url: pytest.fail(url))
    for url in [BASE.replace("/123/", "/999/")+"1.htm", "https://example.org/abc.htm",
                BASE+"../1.htm", BASE+"1.htm?a=2"]:
        with pytest.raises(ValueError, match="outside"):
            source_budget().fetch(url, 0, pytest.fail, issuer_citation=True)
    assert source_budget().snapshot()["counts"] == [0, 0]
    with pytest.raises(ValueError, match="transfer"):
        source_budget().configure_issuer_citations("456")


@bounded_sources
def test_other_coverage_keeps_its_original_discovery_policy(tmp_path):
    setup_issuer(tmp_path, "ICE")
    docs, errors = collect("123", lambda url: b"Cash, financing and long-term debt. "*40)
    assert len(docs) == 8 and len(errors) == 4
    assert source_budget().snapshot()["counts"] == [4, 4]
