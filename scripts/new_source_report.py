"""ارزیابی یک منبع جدید (حتی اگر در config خاموش باشد) با بک‌تست و lead_lag.

اجرا:
    python scripts/new_source_report.py ovx_volatility
    python scripts/new_source_report.py tanker_fro --offline   # تست با داده‌ی ساختگی
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import backtest  # noqa: E402
import lead_lag  # noqa: E402
import main  # noqa: E402


def compare_source(cfg: dict, stream_name: str, fetcher=None) -> str:
    streams = cfg.get("streams") or []
    target = next((s for s in streams if s.get("name") == stream_name), None)
    if target is None:
        available = [s.get("name") for s in streams]
        raise ValueError(f"منبع «{stream_name}» در config.json پیدا نشد. منابع موجود: {available}")

    # ۱) اجرای پایه (بدون منبع جدید)
    cfg_base = copy.deepcopy(cfg)
    for s in cfg_base["streams"]:
        if s.get("name") == stream_name:
            s["enabled"] = False

    # ۲) اجرای آزمایشی (با روشن‌کردن منبع جدید و history=True برای مقایسه در بک‌تست)
    cfg_with = copy.deepcopy(cfg)
    for s in cfg_with["streams"]:
        if s.get("name") == stream_name:
            s["enabled"] = True
            s["history"] = True

    kwargs = {"fetcher": fetcher} if fetcher is not None else {}
    with tempfile.TemporaryDirectory() as tmp:
        out_base = Path(tmp) / "base"
        out_with = Path(tmp) / "with"
        main.run(cfg_base, outdir=out_base, **kwargs)
        main.run(cfg_with, outdir=out_with, **kwargs)

        sc_base = pd.read_csv(out_base / "scores.csv", parse_dates=["date"], index_col="date").sort_index()
        sc_with = pd.read_csv(out_with / "scores.csv", parse_dates=["date"], index_col="date").sort_index()

        bt_base = backtest.run_backtest(sc_base, cfg_base)
        bt_with = backtest.run_backtest(sc_with, cfg_with)

        grp_col = f"grp_{target.get('group', stream_name)}"
        ll_str = ""
        if grp_col in sc_with.columns:
            thr = float(cfg_with.get("breadth", {}).get("group_threshold", 1.5))
            ll = lead_lag.first_crossing(sc_with[[grp_col]], cfg_with["episodes"], threshold=thr)
            ll_str = "\n".join(
                f"  • {r['جنگ']}: عبور={r['روز عبور']} | فاصله={r['فاصله']} | نرخ پایه={r['نرخ پایه']}٪"
                for _, r in ll.iterrows()
            )

    p_base = bt_base["threshold_free"]["p_value"]
    p_with = bt_with["threshold_free"]["p_value"]
    fa_base = bt_base["reference"]["fa_events"]
    fa_with = bt_with["reference"]["fa_events"]

    lines = [
        f"گزارش ارزیابی منبع جدید: {stream_name} (گروه: {target.get('group')})",
        "=" * 60,
        f"هشدار کاذب (آستانه مرجع): پایه = {fa_base} رویداد  -->  با منبع جدید = {fa_with} رویداد",
        f"آزمون placebo (p-value):   پایه = {p_base:.4f}  -->  با منبع جدید = {p_with:.4f}",
        "",
        "مقایسه اپیزودهای جنگ:",
    ]
    for rb, rw in zip(bt_base["reference"]["episode_rows"], bt_with["reference"]["episode_rows"]):
        lines.append(
            f"  • {rb['episode']}: recall پایه {rb['day_recall']:.2f} (اوج {rb['peak']:.2f}) "
            f"--> با منبع جدید {rw['day_recall']:.2f} (اوج {rw['peak']:.2f})"
        )
    if ll_str:
        lines.append("")
        lines.append(f"تقدم و تأخر گروه ({grp_col}):")
        lines.append(ll_str)
    lines.append("")
    lines.append("توجه: با ۲ رویداد این نتیجه توصیفی است و اثبات توان پیش‌بینی نیست.")
    return "\n".join(lines)


def main_cli() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="مقایسه بک‌تست و لیدلگ قبل و بعد از افزودن یک منبع جدید")
    ap.add_argument("stream_name", help="نام منبع در config.json (مثلاً ovx_volatility)")
    ap.add_argument("--config", default=None, help="مسیر config.json")
    ap.add_argument("--offline", action="store_true", help="استفاده از fake_fetcher برای تست آفلاین")
    args = ap.parse_args()

    cfg = main.load_config(args.config)
    fetcher = None
    if args.offline:
        import test_offline
        fetcher = test_offline.fake_fetcher

    print(compare_source(cfg, args.stream_name, fetcher=fetcher))
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
