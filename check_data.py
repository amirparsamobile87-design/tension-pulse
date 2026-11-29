"""check_data.py — تاریخ شروع و کیفیت هر سری ثابتِ لاگ‌شده و اینکه پنجره‌ی پیش از هر جنگ را پوشش می‌دهد یا نه.

اجرا (از هر جا):  python check_data.py [مسیر/config.json]
هیچ فایلی را تغییر نمی‌دهد.
"""
import json
import sys
from pathlib import Path

import pandas as pd

cfg_path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "config.json")
root = cfg_path.parent
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
need = int(cfg.get("min_baseline_days", 20))
lead = int(cfg.get("backtest", {}).get("lead_days", 7))
eps = [(e["name"], pd.Timestamp(e["start"])) for e in cfg["episodes"]]

print(f"برای ارزیابی پنجره‌ی پیش از جنگ، سری باید حداقل {need} روز قبل از «شروع جنگ − {lead} روز» شروع شده باشد.\n")
for st in cfg["streams"]:
    if not st.get("enabled", True) or st["source"] != "csv":
        continue
    p = root / st["path"]
    if not p.exists():
        print(f"{st['name']:<20} فایل نیست — هنوز --summarize اجرا نشده یا لاگی نیست")
        continue
    s = pd.read_csv(p, parse_dates=["date"]).set_index("date")["value"].astype(float).resample("D").mean()
    ok = s.dropna()
    if ok.empty:
        print(f"{st['name']:<20} فایل خالی است"); continue
    first, last = ok.index.min(), ok.index.max()
    cov = []
    for name, start in eps:
        need_from = start - pd.Timedelta(days=lead) - pd.Timedelta(days=need)
        cov.append(f"{name}: {'پوشش دارد' if first <= need_from else 'بدون داده'}")
    print(f"{st['name']:<20} dir={st.get('direction', 1):+d} از {first.date()} تا {last.date()} | obs={len(ok)} "
          f"zeros={int((s == 0).sum())} gaps={int(s.isna().sum())} min={s.min():.3g} med={s.median():.3g}")
    print(f"{'':<20} " + " | ".join(cov))
