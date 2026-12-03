"""
profiles/profile_3/factor_data.py

Fetches and caches the Fama-French 3-factor daily dataset (Mkt-RF, SMB,
HML, RF) from Kenneth French's Data Library. This is the factor return
series Costa & Kwon's (2018) regime-switching factor model is built on
-- profiles/profile_3/sizing.py fits a joint 2-state regime model on
these three factors, then regresses each held asset's returns on them
to get the factor loadings behind the regime-conditional covariance
matrices.

Caching: the dataset updates at most daily and rarely needs more than a
periodic refresh, so this follows the same disk-cache convention as
factors.py's momentum-portfolio cache -- cached under
../data/profile_3_cache/, refreshed at most weekly by default, with
force_refresh available and a safe fallback to a (possibly stale) cache
if the network fetch fails, rather than failing the whole run.
"""

import pickle
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import requests


FAMA_FRENCH_DAILY_URL = (
    "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    "F-F_Research_Data_Factors_daily_CSV.zip"
)

FACTOR_CACHE_FILE = Path("../data/profile_3_cache/fama_french_factors.pkl")
FACTOR_CACHE_MAX_STALENESS_DAYS = 7


def _download_fama_french_factors(url=FAMA_FRENCH_DAILY_URL, timeout=30):
    """Downloads and parses Kenneth French's daily 3-factor CSV. Returns
    a DataFrame indexed by date (DatetimeIndex) with columns
    ["Mkt-RF", "SMB", "HML", "RF"], values converted from percent to
    decimal. Raises on any network/parsing failure -- callers should
    catch and fall back to a cached copy.

    Kenneth French's CSV files have a few header lines of descriptive
    text before the data table and a text footer/disclaimer after it.
    Rather than hardcoding an exact row count for the footer (fragile if
    the file format shifts slightly), this locates the header row by
    content, then drops any row whose date index fails to parse as an
    8-digit YYYYMMDD integer -- which strips the footer regardless of
    its exact wording or length.
    """
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()

    with ZipFile(BytesIO(response.content)) as zf:
        csv_name = next(name for name in zf.namelist() if name.lower().endswith(".csv"))
        with zf.open(csv_name) as f:
            raw_text = f.read().decode("utf-8", errors="replace")

    lines = raw_text.splitlines()
    header_idx = None
    for i, line in enumerate(lines):
        stripped = line.strip().lower()
        if stripped.startswith(",mkt-rf") or stripped.startswith("date,mkt-rf"):
            header_idx = i
            break
    if header_idx is None:
        header_idx = 3  # canonical file layout: 3 description lines, then header

    data_text = "\n".join(lines[header_idx:])
    df = pd.read_csv(StringIO(data_text), index_col=0)
    df.index = pd.to_numeric(df.index, errors="coerce")
    df = df[df.index.notna()]
    df.index = pd.to_datetime(df.index.astype(int).astype(str), format="%Y%m%d")

    df.columns = [c.strip() for c in df.columns]
    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(how="all")

    return df / 100.0  # Kenneth French's values are in percent


def _load_factor_cache(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        with open(path, "rb") as f:
            payload = pickle.load(f)
        if "fetched_at" not in payload or "data" not in payload:
            return None
        return payload
    except (pickle.PickleError, EOFError, OSError, ValueError, AttributeError):
        return None


def _save_factor_cache(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump({"fetched_at": pd.Timestamp.now(), "data": data}, f)


def fetch_fama_french_factors(cache_path=FACTOR_CACHE_FILE,
                               max_staleness_days=FACTOR_CACHE_MAX_STALENESS_DAYS,
                               force_refresh=False):
    """Cache-aware fetch of the Fama-French 3-factor daily dataset.

    Returns a DataFrame indexed by date with columns
    ["Mkt-RF", "SMB", "HML", "RF"] (decimal, not percent). On a network
    failure, falls back to a cached copy if one exists (even if stale --
    better to size with slightly-stale factor data than to fail the
    whole sizing step), and only raises if there is no cache at all.
    """
    cached = _load_factor_cache(cache_path)

    if not force_refresh and cached is not None:
        staleness = (pd.Timestamp.now() - cached["fetched_at"]).days
        if staleness < max_staleness_days:
            return cached["data"]

    try:
        data = _download_fama_french_factors()
        _save_factor_cache(cache_path, data)
        return data
    except Exception:
        if cached is not None:
            return cached["data"]
        raise