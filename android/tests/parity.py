"""From repo root: python android/tests/parity.py /path/to/json.jar"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import os

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import features
import scoring

cfg = json.loads(Path("config.json").read_text(encoding="utf-8"))
weights, z = {}, {}
for i, s in enumerate(cfg["streams"]):
    if not s.get("enabled", True):
        continue
    name = s["name"]
    weights[name] = s["weight"]
    if s["source"] == "csv":
        continue
    sample = pd.Series(100.0 + np.arange(90) * (i + 1) % 13)
    if name.endswith("_vol"):
        sample[88] = np.nan
    sample[89] += 16 * s["direction"]
    z[name] = features.directed_z(sample, s, cfg["baseline_days"], cfg["min_baseline_days"])
frame = pd.DataFrame(z).reindex(columns=list(weights))
score = scoring.to_score(scoring.composite(frame, weights), cfg["score"]["center"], cfg["score"]["steepness"])
expected = np.column_stack((score, scoring.coverage(frame, weights)))
with tempfile.TemporaryDirectory() as tmp:
    jar = sys.argv[1]
    sources = ["LocalScore", "PublicFeeds", "PhoneRun", "tests/Compare"]
    subprocess.run(["java", "com.sun.tools.javac.Main", "-cp", jar, "-d", tmp,
                    *[f"android/{s}.java" for s in sources]], check=True)
    data = subprocess.check_output(["java", "-cp", jar + os.pathsep + tmp,
                                    "app.tensionpulse.mobile.Compare"], text=True)
    np.testing.assert_allclose(np.loadtxt(data.splitlines()), expected, rtol=1e-10)
    print("90 daily scores and coverage values matched")
