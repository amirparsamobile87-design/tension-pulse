"""تبدیل سری خام به «امتیاز غیرعادی بودن» نسبت به خط پایه‌ی اخیر."""
import warnings

import numpy as np
import pandas as pd


def transform(s, kind="none", vs_series=None):
    if kind == "pct_change_5d":
        return s / s.shift(5) - 1.0
    if kind == "spread_vs":
        if vs_series is None:
            return s
        vs_aligned = vs_series.reindex(s.index).ffill()
        return (s / s.shift(5) - 1.0) - (vs_aligned / vs_aligned.shift(5) - 1.0)
    return s


def _mad(x):
    return np.nanmedian(np.abs(x - np.nanmedian(x)))


def _mean_ad(x):
    return np.nanmean(np.abs(x - np.nanmedian(x)))


def robust_z(s, window=60, min_periods=20, clip=(-6.0, 10.0), min_scale=0.0):
    """z-score مقاوم: median و MAD روی window روز قبل (خودِ امروز در خط پایه نیست).

    برای سری‌های شمارشی که بیشتر روزها صفر یا ثابت‌اند، MAD صفر می‌شود و هر مقدار غیرصفر
    z=10 می‌گرفت. حالا اگر MAD صفر بود از میانگین قدرمطلق انحراف استفاده می‌شود و کفِ
    ثابت `min_scale` (از config هر منبع) هم می‌تواند جلوی مقیاس خیلی کوچک را بگیرد.
    """
    base = s.shift(1)
    roll = base.rolling(window, min_periods=min_periods)
    med = roll.median()
    mad = 1.4826 * roll.apply(_mad, raw=True)
    mean_ad = 1.2533 * roll.apply(_mean_ad, raw=True)
    spread = mad.where(mad > 0, mean_ad).fillna(0.0)
    floor = np.maximum(0.05 * med.abs().fillna(0.0), max(float(min_scale), 1e-6))
    scale = np.maximum(spread, floor)
    z = (s - med) / scale
    return z.clip(*clip)


def robust_z_weekday(s, weeks=9, min_obs=4, clip=(-6.0, 10.0), min_scale=0.0):
    """z-score مقاوم با خط پایه‌ی «همان روز هفته» در `weeks` هفته‌ی قبل (نه ۶۰ روز پیاپی).
    برای سری‌هایی که چرخه‌ی هفتگی دارند (مثل ترافیک هوایی). روزهایی که کمتر از `min_obs`
    مشاهده‌ی هم‌روز دارند NaN می‌شوند؛ directed_z برای آن‌ها به خط پایه‌ی عادی برمی‌گردد."""
    d = s.asfreq("D")
    stack = np.column_stack([d.shift(7 * k).values for k in range(1, weeks + 1)])
    n = (~np.isnan(stack)).sum(axis=1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        med = np.nanmedian(stack, axis=1)
        dev = np.abs(stack - med[:, None])
        mad = 1.4826 * np.nanmedian(dev, axis=1)
        mean_ad = 1.2533 * np.nanmean(dev, axis=1)
    spread = np.where(mad > 0, mad, mean_ad)
    spread = np.nan_to_num(spread, nan=0.0)
    floor = np.maximum(0.05 * np.abs(np.nan_to_num(med, nan=0.0)), max(float(min_scale), 1e-6))
    scale = np.maximum(spread, floor)
    z = (d.values - med) / scale
    z = np.where(n >= min_obs, z, np.nan)
    return pd.Series(z, index=d.index).clip(*clip).reindex(s.index)


def directed_z(series, stream, window, min_periods):
    """direction=+1: بالا رفتن مقدار یعنی تنش بیشتر. direction=-1: پایین آمدن مقدار یعنی تنش بیشتر.
    `window` و `min_periods` از بیرون داده می‌شوند (خط پایه‌ی کوتاه یا بلند).
    گزینه‌ی اختیاری stream["baseline"] == "same_weekday": خط پایه‌ی هم‌روز هفته (پیش‌فرض خاموش)."""
    kind = stream.get("transform", "none")
    if kind == "spread_vs" and stream.get("_spread_precomputed"):
        s = series
    else:
        s = transform(series, kind)
    k = int(stream.get("smooth", 1))
    if k > 1:
        s = s.rolling(k, min_periods=1).mean()
    ms = float(stream.get("min_scale", 0.0))
    z = robust_z(s, window, min_periods, min_scale=ms)
    if stream.get("baseline") == "same_weekday":
        zw = robust_z_weekday(s, min_scale=ms)
        z = zw.where(zw.notna(), z)
    return z * float(stream.get("direction", 1))
