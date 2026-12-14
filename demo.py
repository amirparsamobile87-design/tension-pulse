"""Generate a self-contained, synthetic comparison with the production pipeline."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

import build_dashboard as dashboard
import main

ROOT = Path(__file__).parent
TITLES = ["روز عادی", "جهش امتیاز", "قطع چند منبع"]


def card(scenario, directory, studio=False):
    groups = ["بازار", "توجه", "رسانه", "ارتباطات"]
    cfg = main.load_config()
    cfg["streams"] = [dict(name=f"demo{i}", group=g, weight=1, direction=1,
                           source="csv", path="synthetic", history=True)
                      for i, g in enumerate(groups)]
    if studio:
        cfg["streams"][0]["weight"] = 1.8
    cfg["civil_cancellations"] = dict(enabled=True, path="demo/synthetic_flights.csv")

    def synthetic(stream, start, end):
        index = pd.date_range(start, end - pd.Timedelta(days=1))
        i = groups.index(stream["group"])
        values = np.random.default_rng(i).normal(100, 2, len(index))
        if studio:
            values[-365:-1] += 9 * np.maximum(0, np.sin(np.arange(364) / 8))
            values[-140:-137] = np.nan
            if i:
                values[-5] = np.nan
            values[-25] = 120
        values[-1] = 100 + i / 2
        if scenario == 1:
            values[-1] += 28 if i == 0 else 13
        if scenario == 2 and i:
            values[-1] = np.nan
        return pd.Series(values, index=index)

    out = directory / "out"
    main.run(cfg, fetcher=synthetic, today="2026-11-18", outdir=out, record=False,
             data_dir=directory, logdir=directory, prev_summary={})
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    scores = pd.read_csv(out / "scores.csv").score_all.tail(30)
    points = " ".join(f"{i*10},{100-v:.2f}" for i, v in enumerate(scores))
    return f"""<article><h2>{TITLES[scenario]}</h2>
    <b>{s['score_all']:.1f}</b> از ۱۰۰
    <svg viewBox="0 0 290 105" role="img" aria-label="روند سی روزه از چپ به راست">
    <polyline fill="none" stroke="currentColor" stroke-width="3" points="{points}"/></svg>
    <section>{dashboard.score_details(s)}</section>{dashboard.explanations(s)}</article>"""


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        cards = "".join(card(i, Path(tmp)) for i in range(3))
    page = """<!doctype html><html dir="rtl" lang="fa"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>نبض تنش | داده‌ی ساختگی</title><style>
    body{background:#f1f5f8;color:#193349;font:16px/1.95 Tahoma,sans-serif;margin:4% auto;width:92%;max-width:1220px}
    main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:18px}
    article{--ink:#08695f;border-top:5px solid var(--ink);background:white;border-radius:16px;padding:24px}
    article:nth-child(2){--ink:#b63827}article:last-child{--ink:#855504}
    b,h2,svg{color:var(--ink)}b{font: bold 48px Arial}h2{margin:0 0 14px}
    svg{display:block;width:100%;margin:12px 0;background:linear-gradient(transparent 49%,#dde6ed 50%,transparent 51%)}
    section{background:#f1f5f8;padding:12px;border-radius:9px;font-size:14px}
    span{background:#ffdf91;padding:6px 12px;border-radius:8px;font-weight:bold}
    </style><span>داده‌ی ساختگی</span><h1>نبض تنش</h1>
    <p>فاصله از خط پایه در سه سناریو · روند ۳۰ روزه از چپ به راست · افت پوشش به معنی آرامش نیست.</p>
    <main>""" + cards + "</main></html>"
    dashboard.assert_no_secrets(page)
    (ROOT / "demo/index.html").write_text(page, encoding="utf-8")
