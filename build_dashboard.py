"""ساخت داشبورد HTML مستقل (تک‌فایلی، راست‌به‌چپ و فارسی، بدون درخواست شبکه جز CDN مشخص).

اجرا:
    python build_dashboard.py
    python build_dashboard.py --selftest
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

BASE = Path(__file__).parent
CHART_JS_CDN = "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"

SENSITIVE_ENV_VARS = [
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "HEARTBEAT_URL",
    "AISSTREAM_API_KEY",
    "FIRMS_MAP_KEY",
]


def assert_no_secrets(html_text: str, extra_forbidden: list[str] | None = None) -> None:
    """اطمینان از اینکه هیچ توکن، شناسه‌ی چت یا آدرس ضربان‌سنجی وارد HTML نشده است."""
    if re.search(r"bot\d+:[A-Za-z0-9_-]{10,}", html_text):
        raise ValueError("خطای امنیتی: الگوی توکن ربات تلگرام در HTML داشبورد پیدا شد!")

    forbidden = list(extra_forbidden or [])
    for var in SENSITIVE_ENV_VARS:
        val = os.environ.get(var, "").strip()
        if val and len(val) >= 4:
            forbidden.append(val)

    for secret in forbidden:
        if secret and secret in html_text:
            raise ValueError("خطای امنیتی: داده‌ی محرمانه در HTML داشبورد پیدا شد!")


def _clean_list(series: pd.Series) -> list[float | None]:
    out: list[float | None] = []
    for v in series:
        if v is None or (isinstance(v, float) and np.isnan(v)):
            out.append(None)
        else:
            out.append(round(float(v), 2))
    return out


def build_dashboard(
    scores_path: Path | None = None,
    summary_path: Path | None = None,
    cfg_path: Path | None = None,
    out_path: Path | None = None,
    extra_forbidden: list[str] | None = None,
) -> Path:
    sp = Path(scores_path) if scores_path else BASE / "output" / "scores.csv"
    smp = Path(summary_path) if summary_path else BASE / "output" / "summary.json"
    cp = Path(cfg_path) if cfg_path else BASE / "config.json"
    op = Path(out_path) if out_path else BASE / "dashboard" / "index.html"

    if not sp.exists():
        raise FileNotFoundError(f"فایل {sp} وجود ندارد؛ ابتدا main.py را اجرا کن.")

    scores = pd.read_csv(sp, parse_dates=["date"]).sort_values("date")
    summary: dict[str, Any] = json.loads(smp.read_text(encoding="utf-8")) if smp.exists() else {}
    cfg: dict[str, Any] = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {}

    # محدود کردن نمودار اصلی به ۳۶۵ روز اخیر برای سبکی و خوانایی
    recent = scores.tail(365).copy()
    dates = recent["date"].dt.strftime("%Y-%m-%d").tolist()

    grp_cols = [c for c in recent.columns if c.startswith("grp_")]
    heat_df = recent.tail(45)
    heat_dates = heat_df["date"].dt.strftime("%m-%d").tolist()
    heatmap_rows = []
    for col in grp_cols:
        gname = col.replace("grp_", "", 1)
        vals = _clean_list(heat_df[col])
        heatmap_rows.append({"group": gname, "values": vals})

    markers = []
    date_set = set(dates)
    for ep in cfg.get("episodes") or []:
        d = str(ep.get("start") or "")
        if d in date_set:
            markers.append({"date": d, "label": str(ep.get("name", d)), "kind": "war"})
    for ev in cfg.get("extra_events") or []:
        d = str(ev.get("date") or ev.get("start") or "")
        if d in date_set:
            markers.append({"date": d, "label": str(ev.get("name", d)), "kind": "extra"})

    health_clean = []
    for h in summary.get("health") or []:
        health_clean.append({
            "name": str(h.get("name", "")),
            "group": str(h.get("group", "")),
            "status": str(h.get("status", "")),
            "last_date": str(h.get("last_date") or "—"),
            "stale_days": h.get("stale_days"),
            "n_obs": h.get("n_obs", 0),
            "stale": bool(h.get("stale", False)),
        })

    payload = {
        "meta": {
            "date": str(summary.get("date") or (dates[-1] if dates else "—")),
            "reference_day": str(summary.get("reference_day") or summary.get("last_day") or "—"),
            "score_all": summary.get("score_all"),
            "level_all": str(summary.get("level_all") or "—"),
            "score_hist": summary.get("score_hist"),
            "score_peacetime": summary.get("score_peacetime"),
            "breadth_all": summary.get("breadth_all"),
            "breadth_cascade_3d": summary.get("breadth_cascade_3d"),
            "n_groups_all": summary.get("n_groups_all"),
            "coverage_all": summary.get("coverage_all"),
            "coverage_hist": summary.get("coverage_hist"),
            "threshold": float((cfg.get("breadth") or {}).get("group_threshold", 1.5)),
        },
        "series": {
            "dates": dates,
            "score_all": _clean_list(recent["score_all"]) if "score_all" in recent else [],
            "pct_all": _clean_list(recent["pct_all"]) if "pct_all" in recent else [],
            "score_peacetime": _clean_list(recent["score_peacetime"]) if "score_peacetime" in recent else [],
        },
        "markers": markers,
        "heatmap": {
            "dates": heat_dates,
            "rows": heatmap_rows,
        },
        "health": health_clean,
    }

    embedded_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    html_doc = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>داشبورد شاخص تنش ایران–آمریکا–اسرائیل</title>
  <script src="{html.escape(CHART_JS_CDN)}"></script>
  <style>
    :root {{
      --bg: #f8fafc;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #475569;
      --border: #e2e8f0;
      --accent: #2563eb;
      --warn: #d97706;
      --danger: #dc2626;
      --ok: #16a34a;
    }}
    body.dark {{
      --bg: #0f172a;
      --card: #1e293b;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --border: #334155;
      --accent: #60a5fa;
      --warn: #fbbf24;
      --danger: #f87171;
      --ok: #4ade80;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 20px;
      font-family: Tahoma, Vazirmatn, system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
    }}
    .container {{ max-width: 1200px; margin: 0 auto; }}
    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 20px;
      padding-bottom: 12px;
      border-bottom: 1px solid var(--border);
    }}
    h1 {{ font-size: 1.35rem; margin: 0; }}
    .subtitle {{ color: var(--muted); font-size: 0.9rem; margin-top: 4px; }}
    button.theme-btn {{
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      padding: 8px 14px;
      border-radius: 8px;
      cursor: pointer;
      font-family: inherit;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      margin-bottom: 20px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 18px;
    }}
    .kpi-title {{ color: var(--muted); font-size: 0.85rem; }}
    .kpi-val {{ font-size: 1.6rem; font-weight: bold; margin-top: 4px; }}
    .cov-bar-bg {{
      width: 100%;
      height: 12px;
      background: var(--border);
      border-radius: 6px;
      overflow: hidden;
      margin-top: 8px;
    }}
    .cov-bar-fill {{
      height: 100%;
      background: var(--accent);
      transition: width 0.3s;
    }}
    .heatmap-wrap {{ overflow-x: auto; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.85rem;
    }}
    th, td {{
      padding: 8px 10px;
      border-bottom: 1px solid var(--border);
      text-align: right;
    }}
    .hm-cell {{
      width: 18px;
      height: 18px;
      border-radius: 3px;
      display: inline-block;
      margin: 1px;
    }}
    .badge-ok {{ color: var(--ok); font-weight: bold; }}
    .badge-warn {{ color: var(--warn); font-weight: bold; }}
    .badge-err {{ color: var(--danger); font-weight: bold; }}
    .chart-box {{ position: relative; height: 340px; width: 100%; }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>شاخص تنش ایران–آمریکا–اسرائیل</h1>
        <div class="subtitle">این شاخص «غیرعادی بودن فعالیت» است، نه احتمال جنگ. | روز مرجع: <span id="refDay">—</span></div>
      </div>
      <button class="theme-btn" id="themeToggle">تغییر حالت روشن / تیره</button>
    </header>

    <div class="grid">
      <div class="card">
        <div class="kpi-title">امتیاز کل (همه‌ی منابع)</div>
        <div class="kpi-val" id="kpiScoreAll">—</div>
        <div class="subtitle" id="kpiLevelAll">—</div>
      </div>
      <div class="card">
        <div class="kpi-title">امتیاز منابع دارای سابقه / لنگر صلح</div>
        <div class="kpi-val" id="kpiScoreHist">—</div>
        <div class="subtitle" id="kpiPeace">لنگر صلح: —</div>
      </div>
      <div class="card">
        <div class="kpi-title">گستردگی (هم‌زمان / آبشاری ۳روزه)</div>
        <div class="kpi-val" id="kpiBreadth">—</div>
        <div class="subtitle" id="kpiCascade">آبشاری ۳روزه: —</div>
      </div>
      <div class="card">
        <div class="kpi-title">پوشش وزن داده‌ها</div>
        <div class="kpi-val" id="kpiCov">—</div>
        <div class="cov-bar-bg"><div class="cov-bar-fill" id="covFill" style="width: 0%"></div></div>
      </div>
    </div>

    <div class="card">
      <h2 style="font-size:1.05rem; margin-top:0;">روند امتیاز کل، صدک و لنگر صلح در طول زمان (خطوط عمودی = شروع جنگ‌ها و رویدادهای اضافه)</h2>
      <div class="chart-box"><canvas id="scoreChart"></canvas></div>
    </div>

    <div class="card">
      <h2 style="font-size:1.05rem; margin-top:0;">هیت‌مپ گروه‌ها در ۴۵ روز اخیر (ستون‌های grp_*)</h2>
      <div class="heatmap-wrap" id="heatmapBox"></div>
    </div>

    <div class="card">
      <h2 style="font-size:1.05rem; margin-top:0;">جدول سلامت منابع فعال</h2>
      <table>
        <thead>
          <tr>
            <th>نام منبع</th>
            <th>گروه</th>
            <th>وضعیت</th>
            <th>آخرین تاریخ</th>
            <th>تأخیر (روز)</th>
            <th>تعداد مشاهده</th>
          </tr>
        </thead>
        <tbody id="healthBody"></tbody>
      </table>
    </div>
  </div>

  <script>
    const DATA = {embedded_json};

    document.getElementById("themeToggle").addEventListener("click", () => {{
      document.body.classList.toggle("dark");
    }});

    const m = DATA.meta;
    document.getElementById("refDay").textContent = m.reference_day || "—";
    document.getElementById("kpiScoreAll").textContent = m.score_all != null ? Math.round(m.score_all) + "/100" : "—";
    document.getElementById("kpiLevelAll").textContent = m.level_all || "—";
    document.getElementById("kpiScoreHist").textContent = m.score_hist != null ? Math.round(m.score_hist) + "/100" : "—";
    document.getElementById("kpiPeace").textContent = "لنگر صلح: " + (m.score_peacetime != null ? Math.round(m.score_peacetime) + "/100" : "—");
    document.getElementById("kpiBreadth").textContent = (m.breadth_all != null ? Math.round(m.breadth_all) : "—") + " از " + (m.n_groups_all || "—");
    document.getElementById("kpiCascade").textContent = "آبشاری ۳روزه: " + (m.breadth_cascade_3d != null ? Math.round(m.breadth_cascade_3d) : "—");

    const covPct = m.coverage_all != null ? Math.round(m.coverage_all * 100) : 0;
    document.getElementById("kpiCov").textContent = covPct + "٪";
    document.getElementById("covFill").style.width = Math.min(100, Math.max(0, covPct)) + "%";

    // پلاگین خطوط عمودی روی شروع جنگ‌ها و رویدادهای اضافه
    const markerPlugin = {{
      id: "episodeMarkers",
      afterDatasetsDraw(chart) {{
        const {{ ctx, chartArea: {{ top, bottom }}, scales: {{ x }} }} = chart;
        if (!x || !DATA.markers) return;
        ctx.save();
        DATA.markers.forEach(mk => {{
          const idx = DATA.series.dates.indexOf(mk.date);
          if (idx === -1) return;
          const xPos = x.getPixelForValue(idx);
          ctx.beginPath();
          ctx.setLineDash([5, 4]);
          ctx.strokeStyle = mk.kind === "war" ? "#dc2626" : "#d97706";
          ctx.lineWidth = 1.5;
          ctx.moveTo(xPos, top);
          ctx.lineTo(xPos, bottom);
          ctx.stroke();
          ctx.fillStyle = mk.kind === "war" ? "#dc2626" : "#d97706";
          ctx.font = "11px Tahoma, sans-serif";
          ctx.fillText(mk.label, xPos + 4, top + 14);
        }});
        ctx.restore();
      }}
    }};

    if (typeof Chart !== "undefined") {{
      new Chart(document.getElementById("scoreChart"), {{
        type: "line",
        data: {{
          labels: DATA.series.dates,
          datasets: [
            {{
              label: "امتیاز کل (score_all)",
              data: DATA.series.score_all,
              borderColor: "#2563eb",
              backgroundColor: "rgba(37,99,235,0.12)",
              tension: 0.2,
              pointRadius: 0,
              borderWidth: 2
            }},
            {{
              label: "صدک سالانه (pct_all)",
              data: DATA.series.pct_all,
              borderColor: "#16a34a",
              tension: 0.2,
              pointRadius: 0,
              borderWidth: 1.5
            }},
            {{
              label: "لنگر صلح (score_peacetime)",
              data: DATA.series.score_peacetime,
              borderColor: "#d97706",
              borderDash: [4, 4],
              tension: 0.2,
              pointRadius: 0,
              borderWidth: 1.5
            }}
          ]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          scales: {{ y: {{ min: 0, max: 100 }} }}
        }},
        plugins: [markerPlugin]
      }});
    }}

    // هیت‌مپ گروه‌ها
    const hmBox = document.getElementById("heatmapBox");
    if (DATA.heatmap && DATA.heatmap.rows.length) {{
      let htmlHm = "<table><thead><tr><th>گروه</th><th>۴۵ روز اخیر (قدیمی‌ترین ← جدیدترین)</th></tr></thead><tbody>";
      DATA.heatmap.rows.forEach(r => {{
        const cells = r.values.map((v, idx) => {{
          const dt = DATA.heatmap.dates[idx] || "";
          if (v == null) return `<span class="hm-cell" style="background:#cbd5e1" title="${{dt}}: بدون داده"></span>`;
          const ratio = Math.min(1, Math.max(0, v / 3.0));
          const bg = v >= m.threshold ? `rgba(220,38,38,${{0.4 + 0.6 * ratio}})` : `rgba(37,99,235,${{0.15 + 0.5 * ratio}})`;
          return `<span class="hm-cell" style="background:${{bg}}" title="${{dt}}: ${{v}}"></span>`;
        }}).join("");
        htmlHm += `<tr><td><strong>${{r.group}}</strong></td><td>${{cells}}</td></tr>`;
      }});
      htmlHm += "</tbody></table>";
      hmBox.innerHTML = htmlHm;
    }} else {{
      hmBox.textContent = "داده‌ای برای هیت‌مپ موجود نیست.";
    }}

    // جدول سلامت منابع
    const hb = document.getElementById("healthBody");
    (DATA.health || []).forEach(h => {{
      const tr = document.createElement("tr");
      let stHtml = '<span class="badge-ok">✓ سالم</span>';
      if (h.status === "rejected") stHtml = '<span class="badge-err">❌ رد شد</span>';
      else if (h.stale) stHtml = '<span class="badge-warn">⚠️ کهنه</span>';
      tr.innerHTML = `<td>${{h.name}}</td><td>${{h.group}}</td><td>${{stHtml}}</td><td>${{h.last_date}}</td><td>${{h.stale_days ?? "—"}}</td><td>${{h.n_obs}}</td>`;
      hb.appendChild(tr);
    }});
  </script>
</body>
</html>
"""

    assert_no_secrets(html_doc, extra_forbidden=extra_forbidden)
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(html_doc, encoding="utf-8")
    return op


def selftest() -> None:
    import main
    import test_offline

    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        out_dir = td / "output"
        dash_html = td / "dashboard" / "index.html"
        cfg = main.load_config()
        main.run(cfg, fetcher=test_offline.fake_fetcher, outdir=out_dir)

        fake_tok = "987654:SECRET_BOT_TOKEN_XYZ"
        fake_hb = "https://hc-ping.com/secret-hb-12345"
        os.environ["TELEGRAM_BOT_TOKEN"] = fake_tok
        os.environ["HEARTBEAT_URL"] = fake_hb
        try:
            res_path = build_dashboard(
                scores_path=out_dir / "scores.csv",
                summary_path=out_dir / "summary.json",
                out_path=dash_html,
                extra_forbidden=[fake_tok, fake_hb],
            )
        finally:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            os.environ.pop("HEARTBEAT_URL", None)

        assert res_path.exists()
        content = res_path.read_text(encoding="utf-8")
        assert 'dir="rtl"' in content
        assert CHART_JS_CDN in content and "latest" not in content
        assert fake_tok not in content and fake_hb not in content
    print("OK: build_dashboard selftest passed.")


def main_cli() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="ساخت داشبورد HTML مستقل")
    ap.add_argument("--scores", default=None)
    ap.add_argument("--summary", default=None)
    ap.add_argument("--config", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return 0

    out_file = build_dashboard(
        scores_path=Path(args.scores) if args.scores else None,
        summary_path=Path(args.summary) if args.summary else None,
        cfg_path=Path(args.config) if args.config else None,
        out_path=Path(args.out) if args.out else None,
    )
    print(f"داشبورد ساخته شد: {out_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
