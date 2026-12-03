"""
tests/test_profile3_factor_data.py

Unit tests for profiles/profile_3/factor_data.py's caching layer. These
NEVER make a real network call -- _download_fama_french_factors is
monkeypatched in every test, and tmp_path is used for every cache file
so the real ../data/profile_3_cache/fama_french_factors.pkl is never
touched.

Run with: pytest tests/test_profile3_factor_data.py -v
"""

import pickle

import numpy as np
import pandas as pd
import pytest

import profiles.profile_3.factor_data as factor_data_mod
from profiles.profile_3.factor_data import fetch_fama_french_factors


def _make_fake_factor_data(n_days=300):
    index = pd.bdate_range("2024-01-01", periods=n_days)
    rng = np.random.default_rng(0)
    return pd.DataFrame(
        {
            "Mkt-RF": rng.normal(0.0003, 0.008, n_days),
            "SMB": rng.normal(0.0001, 0.004, n_days),
            "HML": rng.normal(0.0001, 0.004, n_days),
            "RF": np.full(n_days, 0.00005),
        },
        index=index,
    )


def test_fetch_writes_and_then_hits_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"
    fake_data = _make_fake_factor_data()

    calls = {"count": 0}
    def fake_download(*args, **kwargs):
        calls["count"] += 1
        return fake_data

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", fake_download)

    first = fetch_fama_french_factors(cache_path=cache_path)
    assert calls["count"] == 1
    assert cache_path.exists()

    second = fetch_fama_french_factors(cache_path=cache_path)
    assert calls["count"] == 1
    pd.testing.assert_frame_equal(first, second)


def test_fetch_force_refresh_bypasses_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"
    fake_data = _make_fake_factor_data()

    calls = {"count": 0}
    def fake_download(*args, **kwargs):
        calls["count"] += 1
        return fake_data

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", fake_download)

    fetch_fama_french_factors(cache_path=cache_path)
    fetch_fama_french_factors(cache_path=cache_path, force_refresh=True)
    assert calls["count"] == 2


def test_fetch_stale_cache_triggers_redownload(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"
    fake_data = _make_fake_factor_data()
    old_timestamp = pd.Timestamp.now() - pd.Timedelta(days=30)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cache_path, "wb") as f:
        pickle.dump({"fetched_at": old_timestamp, "data": fake_data}, f)

    calls = {"count": 0}
    def fake_download(*args, **kwargs):
        calls["count"] += 1
        return fake_data

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", fake_download)

    fetch_fama_french_factors(cache_path=cache_path, max_staleness_days=7)
    assert calls["count"] == 1


def test_fetch_falls_back_to_cache_on_network_failure(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"
    fake_data = _make_fake_factor_data()
    old_timestamp = pd.Timestamp.now() - pd.Timedelta(days=30)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cache_path, "wb") as f:
        pickle.dump({"fetched_at": old_timestamp, "data": fake_data}, f)

    def failing_download(*args, **kwargs):
        raise ConnectionError("simulated network failure")

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", failing_download)

    result = fetch_fama_french_factors(cache_path=cache_path, max_staleness_days=7)
    pd.testing.assert_frame_equal(result, fake_data)


def test_fetch_raises_on_network_failure_with_no_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"

    def failing_download(*args, **kwargs):
        raise ConnectionError("simulated network failure")

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", failing_download)

    with pytest.raises(ConnectionError):
        fetch_fama_french_factors(cache_path=cache_path)


def test_corrupt_cache_file_is_treated_as_miss(tmp_path, monkeypatch):
    cache_path = tmp_path / "fama_french_factors.pkl"
    cache_path.write_bytes(b"not a valid pickle")
    fake_data = _make_fake_factor_data()

    def fake_download(*args, **kwargs):
        return fake_data

    monkeypatch.setattr(factor_data_mod, "_download_fama_french_factors", fake_download)

    result = fetch_fama_french_factors(cache_path=cache_path)
    pd.testing.assert_frame_equal(result, fake_data)


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])