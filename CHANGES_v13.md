# تغییرات v13 — فاز صفر (زیرساخت بی‌خطر)

**به منطق امتیاز، صدک‌ها، منابع و پیام تلگرام دست نخورده است.** امتیاز اصلی با و بدون این تغییرات یکسان است (تست `test_phase0_mode_and_target`). مبنای کار: v12 خودت.

| تغییر | فایل |
|---|---|
| حذف `output/backtest.txt` و `backtest.json` (خروجی ساختگی داخل zip) | `output/` |
| برچسب `MODE: REAL_DATA \| SYNTHETIC_TEST \| UNKNOWN` در `report.txt`، `backtest.txt`، `backtest.json`، `lead_lag.csv` (ستون `mode`)؛ `main.run` فایل `output/run_meta.json` می‌نویسد و `backtest.py` آن را می‌خواند | `main.py`، `backtest.py` |
| فایل جدای رویداد هدف و وضعیت `ACTIVE_CONFLICT` (قاعده‌ی ۱۴ روز؛ فقط برچسب در گزارش و کلید `active_conflict` در `summary.json`) | `target.py`، `data/target_events.csv` |
| دستورهای تلگرام `/target [تاریخ] توضیح` و `/miss تاریخ توضیح` (فقط از chat مجاز) | `notify.py`، `README_TELEGRAM.md` |
| بلوک `target` در config (`horizon_days: 3`، `conflict_calm_days: 14`) و اعتبارسنجی آن | `config.json`، `config_check.py` |
| سند مصوبه‌ها و مسائل باز | `PROTOCOL.md` |

## کارهای دستی تو
1. `python scripts/probe_sources.py --fa-article "تنگه_هرمز" --he-article "איראן"` و فرستادن `output/probe_report.md`.
2. `python main.py` (واقعی) و بعد `python backtest.py`؛ در بالای خروجی باید `MODE: REAL_DATA` باشد.
3. شمارش شلیک قاعده‌های tripwire از `logs/sightings.csv` (قبل از اعتماد به قرمز).
4. رویدادهای هدف گذشته را در `data/target_events.csv` وارد کن (فقط تبادل مستقیم آتش).

## محدودیت‌ها
- هیچ‌کدام از این تغییرات روی داده‌ی زنده اجرا نشده؛ تست‌ها با داده‌ی ساختگی‌اند.
- `/miss` فعلاً فقط ثبت می‌کند؛ گزارش recall هنوز ساخته نشده.
- سطح‌های زرد/نارنجی/قرمز و کلید قطع‌کننده فقط در `PROTOCOL.md` طراحی شده‌اند، پیاده نشده‌اند.

## ارسال برای چند نفر
`TELEGRAM_CHAT_ID` اکنون می‌تواند چند شناسه با ویرگول باشد؛ همه پیام را می‌گیرند و خرابی یکی بقیه را نمی‌اندازد. فقط شناسه‌ی اول دستور می‌دهد. (`notify.py`)
