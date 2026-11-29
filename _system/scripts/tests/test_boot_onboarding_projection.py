"""The boot row retains its badge; the complete onboarding record stays lazy."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_dashboard_shards as shards


def test_onboarding_detail_survives_full_ticker_shard_without_boot_duplication(tmp_path):
    original = {"ticker": "TEST", "onboard": {"phase": "downloading", "updated": "2026-11-17T18:00:00Z", "error": None, "download_detail": "complete source inventory", "deep_dive_pending": True}}
    before = copy.deepcopy(original)
    boot = shards.slim_ticker_row(original)
    assert boot["onboard"] == {"phase": "downloading", "deep_dive_pending": True}
    assert original == before
    shards.write_ticker_shards({"tickers": [original]}, tmp_path)
    complete = json.loads((tmp_path / "tickers/TEST.json").read_text())
    assert complete == before
    assert {**boot, **complete}["onboard"] == before["onboard"]


def test_document_store_link_stays_in_boot_and_storage_details_remain_lazy(tmp_path):
    full = {
        "ticker": "TEST",
        "pdf_store": {"drive_folder_url": "https://example.test/folder", "drive_folder_path": "company/archive",
                      "drive_folder_id": "archive-id", "count": 24},
        "download_script": "download_company.py",
    }
    boot = shards.slim_ticker_row(full)
    assert boot["pdf_store"] == {"drive_folder_url": full["pdf_store"]["drive_folder_url"]}
    assert "download_script" not in boot
    shards.write_ticker_shards({"tickers": [full]}, tmp_path)
    detail = json.loads((tmp_path / "tickers/TEST.json").read_text(encoding="utf-8"))
    assert detail == full


@pytest.mark.parametrize("phase", ["complete", "queued", "failed", "", None])
def test_boot_preserves_the_exact_onboarding_badge_value(phase):
    row = {"ticker": "TEST", "onboard": {"phase": phase, "error": "detail only"}}
    assert shards.slim_ticker_row(row)["onboard"] == {"phase": phase}


def test_unrecorded_phase_is_not_invented():
    assert shards.slim_ticker_row({"ticker": "TEST", "onboard": {"updated": "2026-11-17"}})["onboard"] == {}


@pytest.mark.parametrize("value", [None, "unavailable", []])
def test_non_mapping_onboarding_values_are_preserved(value):
    assert shards.slim_ticker_row({"ticker": "TEST", "onboard": value})["onboard"] == value


@pytest.mark.parametrize("pending", [False, True, None])
def test_deploy_consistency_check_keeps_its_exact_completion_flag(pending):
    row = {"ticker": "TEST", "onboard": {"phase": "complete", "deep_dive_pending": pending, "error": "detail only"}}
    boot = shards.slim_ticker_row(row)
    assert boot["onboard"]["deep_dive_pending"] is pending
