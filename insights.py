"""Read-only analysis of a scored run. Never consumed by notification decisions."""

import json
from pathlib import Path

import pandas as pd

import scoring


def records(frame):
    frame = frame.copy()
    frame.index = frame.index.strftime("%Y-%m-%d")
    return json.loads(frame.to_json(orient="index", double_precision=14))


def capture(out, summary, cfg, z, raws):
    """Preserve the exact directed inputs, including missing columns, for the local studio."""
    path = Path(out) / "analysis.json"
    end = pd.Timestamp(summary["date"])
    idx = pd.date_range(end - pd.Timedelta(days=729), end)
    raw = pd.DataFrame({name: pair[0] for name, pair in raws.items()}).reindex(idx)
    data = dict(
        mode=summary["data_mode"],
        raw=records(raw),
        z=records(z.reindex(idx)),
        settings={k: cfg[k] for k in ("score", "baseline_days", "min_baseline_days")},
        sources={
            s["name"]: {
                k: s[k]
                for k in (
                    "direction",
                    "transform",
                    "smooth",
                    "group",
                    "baseline",
                    "min_scale",
                )
                if k in s
            }
            for s in cfg["streams"]
            if s.get("enabled", True)
        },
        input_hash=summary["input_hash"],
        generated=summary["generated_utc"],
        revisions={},
        previous=False,
    )
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old["mode"] == data["mode"]:
                data["previous"] = True
                for d, row in data["raw"].items():
                    prior = old["raw"].get(d, {})
                    changes = [
                        n
                        for n, v in row.items()
                        if v is not None and prior.get(n) is not None and prior[n] != v
                    ]
                    if changes:
                        data["revisions"][d] = changes
        except (ValueError, KeyError, TypeError, OSError):
            pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def analyze(data, sm, table):
    weights = sm["weights"]
    names = list(weights)
    z = (
        pd.DataFrame.from_dict(data["z"], orient="index")
        .reindex(columns=names)
        .astype(float)
    )
    z.index = pd.to_datetime(z.index)
    z = z.sort_index()
    scale = data["settings"]["score"]

    def score(w):
        return scoring.to_score(
            scoring.composite(z, w), scale["center"], scale["steepness"]
        )

    official = table.score_all.reindex(z.index)
    rebuilt = score(weights)
    if (official.isna() != rebuilt.isna()).any() or (official - rebuilt).abs().gt(
        1e-7
    ).any():
        raise ValueError("امتیاز بازسازی‌شده با خروجی رسمی سازگار نیست")
    alt = score(dict.fromkeys(names, 1.0))
    cov = table.coverage_all.reindex(z.index).fillna(0)
    valid = official.where(cov >= sm["status"]["min_coverage"])
    previous = valid.shift()
    stats = pd.DataFrame(
        dict(
            score=official,
            coverage=cov,
            experimental=alt,
            difference=alt - official,
            mean30=previous.rolling(30, min_periods=1).mean(),
            percentile=scoring.percentile_rank(valid),
            comparable=previous.rolling(365, min_periods=1).count(),
        )
    )
    present = z.notna()
    # Four independent dimensions, all normalized against active source weight.
    w = pd.Series({s["name"]: s["weight"] for s in sm["active_sources"]})
    raw = pd.DataFrame.from_dict(data["raw"], orient="index").reindex(columns=w.index)
    raw.index = pd.to_datetime(raw.index)
    seen = raw.reindex(z.index).notna()

    def fraction(mask):
        return mask.mul(w, axis=1).sum(axis=1) / w.sum()

    stats["freshness"] = fraction(seen.rolling(4, min_periods=1).max())
    stats["history"] = fraction(
        seen.shift().rolling(365, min_periods=1).sum()
        >= data["settings"]["min_baseline_days"]
    )
    stats["stability"] = fraction(seen.rolling(14, min_periods=1).mean())
    stats["quality"] = 100 * stats[
        ["coverage", "freshness", "history", "stability"]
    ].mean(axis=1)
    stats["delta"] = official.diff()
    stats["coverage_delta"] = cov.diff()
    stats["jump"] = stats.delta.abs() >= 10
    days = records(stats.tail(365))
    lost = present.shift(fill_value=False) & ~present
    back = ~present.shift(fill_value=False) & present
    for date, row in days.items():
        day = pd.Timestamp(date)
        flags = []
        row["lost"] = list(z.columns[lost.loc[day]])
        row["returned"] = list(z.columns[back.loc[day]])
        if row["lost"]:
            flags.append("قطع داده")
        if row["returned"]:
            flags.append("بازگشت داده")
        if row["coverage_delta"]:
            flags.append("تغییر پوشش")
        row["revised"] = data["revisions"].get(date, [])
        if row["revised"]:
            flags.append("اصلاح مقدار قبلی")
        row["late"] = [
            name
            for name, receipt in sm["receipt_delay"]["sources"].items()
            if receipt.get("day") == date and receipt["state"] == "late"
        ]
        if row["late"]:
            flags.append("دریافت دیرهنگام")
        row["flags"] = flags
        row["inputs"] = {name: data["raw"][date].get(name) for name in w.index}
        row["complete"] = date < sm["date"]
        row["z"] = data["z"][date]
        row["contributions"] = scoring.contributions(z, weights, day)["contrib"]
        if row["score"] is None:
            text = "برای این روز امتیازی ثبت نشده است."
        elif row["delta"] is None:
            text = "روز قبل امتیاز ندارد."
        else:
            change = row["delta"]
            text = (
                f"امتیاز نسبت به دیروز {abs(change):.1f} واحد {'بیشتر' if change>0 else 'کمتر'} شد."
                if abs(change) >= 0.05
                else "امتیاز نسبت به دیروز ثابت ماند."
            )
        if row["coverage"] < sm["status"]["min_coverage"]:
            text += " پوشش کافی نیست و این روز در مقایسه‌های تاریخی شمرده نمی‌شود."
        if flags:
            text += " نشانه‌های کیفیت داده شامل " + "، ".join(flags) + " است."
        if row["jump"]:
            text += (
                " جهش ممکن است منشأ فنی داشته باشد." if flags else " علت جهش مشخص نیست."
            )
        row["description"] = text
    return days
