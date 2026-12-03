import json
from pathlib import Path

universe_path = sorted(Path("../data").glob("universe_*.json"))[-1]
data = json.loads(universe_path.read_text())
tickers = data.get("tickers") or list(data.get("sectors", {}).keys())

suffixes = {}
for t in tickers:
    suf = t.split(".")[-1] if "." in t else ("CARET" if t.startswith("^") else "NONE")
    suffixes.setdefault(suf, []).append(t)

for suf, tks in sorted(suffixes.items()):
    print(f"{suf}: {len(tks)}  e.g. {tks[:3]}")
