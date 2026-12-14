"""Generate a private, self-contained dashboard and a rolling seven-day report."""

import argparse
import hashlib
import html
import json
import tempfile
from pathlib import Path

import pandas as pd

import build_dashboard
import insights

ROOT = Path(__file__).parent


def weekly(days, sm, mode):
    week = list(days.items())[-8:-1]
    valid = [
        r["score"]
        for d, r in week
        if r["coverage"] >= sm["status"]["min_coverage"] and r["score"] is not None
    ]
    change = f"{valid[-1]-valid[0]:+.1f}" if len(valid) > 1 else "نامشخص"
    failed = "، ".join(sm["status"]["failed_sources"]) or "هیچ‌کدام"
    rows = ""
    for day, r in week:
        score = "—" if r["score"] is None else f"{r['score']:.1f}"
        rows += f'<tr><td>{day}</td><td>{score}</td><td>{r["coverage"]:.0%}</td><td>{r["quality"]:.0f}</td><td>{r["stability"]:.0%}</td><td>{"، ".join(r["flags"]) or "—"}</td></tr>'
    return f"""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>هفته‌نامه نبض تنش</title>
    <style>@page{{size:A4 landscape;margin:12mm}}body{{font:14px/1.7 DejaVu Sans,sans-serif;color:#163d40;margin:2%}}
    table{{border-collapse:collapse;width:100%}}td,th{{padding:7px;border-bottom:1px solid #ccc;text-align:right}}
    th{{background:#12645b;color:white}}td:first-child{{direction:ltr;white-space:nowrap}}</style>
    <h1>نبض تنش · گزارش هفتگی</h1>{mode} · از {week[0][0]} تا {week[-1][0]}
    <p>تغییر بین اولین و آخرین روز معتبر <b dir="ltr">{change}</b> واحد · {len(valid)} روز معتبر از ۷ روز</p>
    <div style="overflow:auto"><table><tr><th>روز</th><th>امتیاز</th><th>پوشش</th><th>کیفیت</th><th>پایداری</th><th>نشانه‌ها</th></tr>{rows}</table></div>
    <p>خطای دریافت در آخرین اجرا · {html.escape(failed)}</p>
    <p>پایداری از سهم وزنی روزهای دارای مشاهده در ۱۴ روز اخیر محاسبه می‌شود. افت پوشش به معنی آرامش نیست.</p></html>"""


def assets(dest, version, pdf):
    from PIL import Image, ImageDraw

    icons = []
    for n in (192, 512):
        name = f"pulse{n}.png"
        img = Image.new("RGB", (n, n), "#083d3d")
        ImageDraw.Draw(img).line(
            [
                (int(x * n), int(y * n))
                for x, y in [
                    (0.12, 0.53),
                    (0.33, 0.53),
                    (0.43, 0.2),
                    (0.56, 0.78),
                    (0.66, 0.44),
                    (0.74, 0.53),
                    (0.88, 0.53),
                ]
            ],
            fill="#84efd2",
            width=n // 19,
        )
        img.save(dest / name)
        icons.append(dict(src=name, sizes=f"{n}x{n}", type="image/png"))
    manifest = dict(
        name="نبض تنش",
        short_name="نبض",
        start_url="./index.html",
        display="standalone",
        dir="rtl",
        lang="fa",
        icons=icons,
        theme_color="#083d3d",
        background_color="#f4f6f5",
    )
    (dest / "app.webmanifest").write_text(json.dumps(manifest), encoding="utf-8")
    files = [
        "index.html",
        "weekly.html",
        "app.webmanifest",
        "pulse192.png",
        "pulse512.png",
    ]
    if pdf:
        files.append("weekly.pdf")
    worker = (
        (ROOT / "worker.js")
        .read_text()
        .replace("VERSION", version)
        .replace("FILES", json.dumps(files))
    )
    (dest / "sw.js").write_text(worker)


def build(src, dest, pdf=True):
    sm = json.loads((src / "summary.json").read_text(encoding="utf-8"))
    data = json.loads((src / "analysis.json").read_text(encoding="utf-8"))
    if sm.get("analysis_error") or (data["input_hash"], data["generated"]) != (
        sm["input_hash"],
        sm["generated_utc"],
    ):
        raise ValueError("خروجی‌های اجرا متفاوت هستند")
    table = pd.read_csv(src / "scores.csv", index_col="date", parse_dates=True)
    days = insights.analyze(data, sm, table)
    mode = {
        "SYNTHETIC_TEST": "داده‌ی ساختگی",
        "REPLAY": "بازپخش",
        "REAL_DATA": "اجرای واقعی",
    }.get(data["mode"], "نامشخص")
    dest.mkdir(parents=True, exist_ok=True)
    report = weekly(days, sm, mode)
    build_dashboard.assert_no_secrets(report)
    (dest / "weekly.html").write_text(report, encoding="utf-8")
    if pdf:
        from weasyprint import HTML

        HTML(string=report).write_pdf(dest / "weekly.pdf")
    meta = {
        k: sm[k]
        for k in (
            "input_hash",
            "provenance",
            "weights",
            "data_mode",
            "generated_tehran",
            "run_id",
        )
    }
    meta.update(
        settings=data["settings"],
        sources=data["sources"],
        previous=data["previous"],
        delays=sm["receipt_delay"]["sources"],
        reference=sm["reference_day"],
        coverage_minimum=sm["status"]["min_coverage"],
        calculation="سهم هر منبع برابر وزن نسبی ضرب در بخش مثبت انحراف تعدیل‌شده است. مجموع سهم‌ها با تابع لجستیک و پارامترهای score به امتیاز تبدیل می‌شود.",
        experimental="وزن یکسان برای همه‌ی منابع",
        state=sm["status"]["label"],
    )
    payload = json.dumps(
        dict(days=days, meta=meta), ensure_ascii=False, allow_nan=False
    ).replace("<", "\\u003c")
    page = (
        (ROOT / "studio.html")
        .read_text(encoding="utf-8")
        .replace("MODE_LABEL", mode)
        .replace("PDF_LINK", '<a href="weekly.pdf">PDF</a>' if pdf else "")
        .replace("EXPLAIN", build_dashboard.explanations(sm))
        .replace("DATA_JSON", payload)
    )
    build_dashboard.assert_no_secrets(page)
    (dest / "index.html").write_text(page, encoding="utf-8")
    assets(dest, hashlib.sha256((page + report).encode()).hexdigest()[:16], pdf)
    pd.DataFrame.from_dict(days, orient="index")[
        ["score", "experimental", "difference"]
    ].to_csv(dest / "comparison.csv", index_label="date")
    return days


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--src", type=Path, default=ROOT / "output")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-pdf", action="store_true")
    args = parser.parse_args()
    dest = args.out or ROOT / ("studio-demo" if args.demo else "studio-private")
    if args.demo:
        import demo

        with tempfile.TemporaryDirectory() as temp:
            demo.card(1, Path(temp), studio=True)
            build(Path(temp) / "out", dest, not args.no_pdf)
    else:
        build(args.src, dest, not args.no_pdf)
    print(dest / "index.html")
