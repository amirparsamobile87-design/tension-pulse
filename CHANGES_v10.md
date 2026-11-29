# تغییرات v10 — اعتبارسنجی، استحکام آماری و سلامت منابع

**امتیاز اصلی (`score_all`، `score_hist`) و همه‌ی کلیدهای قبلی `summary.json` و ستون‌های قبلی `scores.csv` بدون تغییر مانده‌اند.** تمام قابلیت‌های تازه در کنار خروجی‌های قبلی اضافه شده‌اند.

## قابلیت‌های جدید

| گام | قابلیت | فایل‌ها و کلیدهای جدید |
|---|---|---|
| الف | **جدول زمان‌بندی گروه‌ها (`lead_lag.py`)**: اولین روز عبور هر گروه (`grp_*`) از آستانه در ۶۰ روز پیش از شروع جنگ، فاصله تا شروع جنگ و نرخ پایه در روزهای غیرجنگی (با تفکیک «هرگز» و «داده نبود») | `lead_lag.py`، `output/lead_lag.csv`، بخش ۳ در `backtest.py` |
| ب | **بک‌تست بدون آستانه**: رتبه‌ی صدکی میانگین ۷ روز پیش از جنگ نسبت به پنجره‌های غیرجنگی + آزمون `placebo` (`n=1000`، `seed=0`) با تذکر ثابت توصیفی بودن نتیجه | `backtest.py` (`threshold_free` در `backtest.json`) |
| پ | **رویدادهای بیرون‌نمونه و پیشنهاد کنترل منفی**: ارزیابی رویدادهای ۲۰۲۴ بدون شرکت در انتخاب آستانه (با برچسب «تاریخ تأییدنشده») + تابع `suggest_controls` برای پیشنهاد بازه‌های آرام ۶۰ روز دور از هر رویداد | `config.json -> extra_events`، `backtest.py` (`suggest_controls`) |
| ت | **دفتر منجمد و پیش‌ثبت**: ثبت `git_sha` و `config_hash` در `logs/history.csv` و `summary.json` + محاسبه خودکار `reference_is_preregistered` از روی تگ `ref-YYYYMMDD` | `provenance.py`، `scripts/tag_reference.sh`، `backtest.reference_tag` |
| ث | **سلامت منابع و روز مرجع**: جدول آخرین تاریخ داده، کهنگی و هشدار ⚠️ برای تأخیر بیشتر از `health.stale_days` + تعریف `reference_day` بر اساس حداقل پوشش `health.min_coverage` | `main.py` (`summary.json -> health, reference_day`)، `config.json -> health` |
| ج | **کنترل کیفیت ADS-B**: تشخیص افت شدید ترافیک هوایی نسبت به میانه‌ی ۱۴ روز اخیر به‌عنوان «مشکوک به خاموشی گیرنده» و تبدیل مقدار روز به `NaN` به جای صفر | `adsb_logger.py`، `adsb_config.json -> qc.min_ratio`، `logs/adsb_quality.csv` |
| چ | **اعتبارسنجی پیکربندی**: بررسی صحت `direction`، `group`، `source`، `weight`، یکتایی نام، تاریخ‌ها و مسیر فایل‌های CSV با خطاها و هشدارهای فارسی | `config_check.py` (فراخوانی در `main.run` و `backtest.py`) |
| ح | **فیکسچر و پایش هفتگی ساختار API**: ذخیره‌ی نمونه پاسخ APIها، تست آفلاین پارسرهای `collectors.py` و پایش هفتگی تغییر ساختار در GitHub Actions | `scripts/save_fixtures.py`، `tests/test_parsers.py`، `.github/workflows/canary.yml` |
