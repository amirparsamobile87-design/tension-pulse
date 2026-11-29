"""بررسی چرخه‌ی هفتگی یک سری خام: python tools/weekday_check.py output/raw_airspace_traffic.csv

میانگین و میانه‌ی مقدار را به تفکیک روز هفته چاپ می‌کند و نسبت «آخر هفته به میان‌هفته» را می‌دهد.
اگر چرخه‌ی هفتگی واقعی بود، در config.json برای همان منبع "baseline": "same_weekday" بگذار.
(پیش‌فرض همه‌ی منابع خاموش است و این ابزار چیزی را خودکار عوض نمی‌کند.)
"""
import argparse
import sys

import pandas as pd

NAMES = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]  # pandas: 0=Mon


def analyze(s, weekend=(5, 6), days=120, tol=0.10):
    """s: سری روزانه. weekend: شماره‌ی روزها (۰=دوشنبه … ۶=یکشنبه). برمی‌گرداند دیکشنری نتیجه."""
    s = s.dropna()
    s = s[s.index >= s.index.max() - pd.Timedelta(days=days)]
    if len(s) < 28:
        return {"ok": False, "reason": f"فقط {len(s)} روز داده هست؛ حداقل ۲۸ روز لازم است"}
    by = s.groupby(s.index.dayofweek).agg(["mean", "median", "count"])
    we = s[s.index.dayofweek.isin(weekend)]
    wk = s[~s.index.dayofweek.isin(weekend)]
    ratio = float(we.median() / wk.median()) if wk.median() else float("nan")
    return {"ok": True, "by_day": by, "ratio": ratio, "significant": bool(abs(ratio - 1) > tol), "n": len(s)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", help="فایل raw_*.csv با ستون‌های date,value")
    ap.add_argument("--weekend", default="5,6", help="روزهای آخر هفته؛ 0=دوشنبه … 6=یکشنبه (پیش‌فرض شنبه و یکشنبه؛ برای جمعه و شنبه 4,5)")
    ap.add_argument("--days", type=int, default=120, help="فقط این‌قدر روز اخیر")
    ap.add_argument("--tol", type=float, default=0.10, help="اختلاف نسبی که معنی‌دار حساب می‌شود")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    df = pd.read_csv(a.csv, parse_dates=["date"])
    s = df.set_index("date")["value"].astype(float).sort_index()
    r = analyze(s, tuple(int(x) for x in a.weekend.split(",")), a.days, a.tol)
    if not r["ok"]:
        print(r["reason"])
        return
    print(f"{r['n']} روز اخیر")
    for d, row in r["by_day"].iterrows():
        print(f"  {NAMES[d]:<10} میانگین {row['mean']:10.2f}  میانه {row['median']:10.2f}  (n={int(row['count'])})")
    print(f"\nنسبت میانه‌ی آخر هفته به میان‌هفته: {r['ratio']:.2f}")
    if r["significant"]:
        print(f"چرخه‌ی هفتگی معنی‌دار است (اختلاف بیشتر از {100 * a.tol:.0f}٪). پیشنهاد: \"baseline\": \"same_weekday\" برای این منبع.")
    else:
        print("چرخه‌ی هفتگی معنی‌دار نیست؛ خط پایه‌ی عادی کافی است.")


if __name__ == "__main__":
    main()
