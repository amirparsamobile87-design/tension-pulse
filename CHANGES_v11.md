# تغییرات v11 — منابع جدید، اعلان هوشمند، ضربان‌سنج و داشبورد

**امتیاز اصلی (`score_all`، `score_hist`) و رفتار پیش‌فرض اعلان تلگرام تا زمان روشن‌کردن گزینه‌های جدید بدون تغییر مانده‌اند.**

## قابلیت‌های چهار بخش مرحله‌ی ۳ (v11)

1. **بخش ۳الف — کاوش منابع (`scripts/probe_sources.py`):**
   - بررسی GDELT با `timespan=24m` و `startdatetime=20250101000000` (با وقفه‌ی ۶ ثانیه)، ویکی‌پدیای فارسی و عبری (`--fa-article` / `--he-article`)، و نمادهای Yahoo (`^OVX`، `FRO`، `STNG`، `DHT`، `ELAL.TA`، `^GSPC`، `CL=F`) و ذخیره‌ی خروجی در `output/probe_report.md`.
2. **بخش ۳ب — منابع جدید (همگی به‌صورت پیش‌فرض `"enabled": false`):**
   - خواندن `timespan` و `use_startdatetime` در `gdelt_series` و پاس دادن `project` در `wikipedia_series`.
   - افزودن تبدیل `"spread_vs"` با کلید `"vs_symbol"` برای سری‌های تفاضلی (`tel_aviv_vs_sp500` منهای `^GSPC` و `brent_vs_wti` منهای `CL=F`).
   - افزودن `prediction_market_series` (با `market_id: "TODO"` تا زمان تعیین قرارداد مشخص).
   - افزودن `suggest_events_from_feeds` برای استخراج پیشنهاد رویدادهای غیرعددی به `data/events_pending.csv` (با پارسر سخت‌گیر USNI که در صورت ابهام قالب، خطا می‌دهد و هیچ ردیفی نمی‌نویسد).
   - اسکریپت `scripts/new_source_report.py` برای مقایسه‌ی بک‌تست و `lead_lag` قبل و بعد از افزودن هر منبع.
   - **پیشنهاد برای پنج منبع رسانه‌ی GDELT:** پس از اجرای `probe_sources.py` و تأیید بازگشت تاریخچه، می‌توانی در `config.json` برای پنج منبع `gdelt_*` مقدار `"history": true` و `"timespan": "24m"` بگذاری تا در مقایسه‌ی تاریخی هم شرکت کنند.
3. **بخش ۳پ و ۳ت — اعلان هوشمند، سیم تله، `/ev`، ضربان‌سنج و تک‌مسیر لاگ:**
   - حالت `change_mode` در `notify_config.json` با هیسترزیس (`enter: 70`، `exit: 60`، `jump: 10`، `breadth_jump: 2`، `min_interval_hours: 12`) — پیش‌فرض `"enabled": false`.
   - بخش **«چرا امروز؟»** در پیام تلگرام برای نمایش ۳ منبع با بیشترین تغییر z-score نسبت به اعلان قبلی.
   - فهرست `tripwires` برای هشدار فوری هواپیماهای خاص (`WC135`، `E4B`، `E3_AWACS`) با `cooldown_hours`.
   - دستور تلگرامی `/ev <1..3> <نوع> <توضیح>` (فقط از `chat_id` مجاز با ثبت `update_offset`) برای افزودن مستقیم رویداد به `data/events.csv`.
   - ضربان‌سنج بیرونی با متغیر محیطی `HEARTBEAT_URL` (پینگ GET در موفقیت و `/fail` در شکست، بدون ثبت آدرس در لاگ‌ها).
   - محافظ تک‌مسیر لاگ‌گیری (`logging.primary` در `notify_config.json` و متغیر `LOG_ORIGIN` در `adsb_logger.py` و `ais_logger.py` با پرچم `--force`).
4. **بخش ۳ث — داشبورد HTML مستقل (`build_dashboard.py`):**
   - تولید `dashboard/index.html` تک‌فایلی، راست‌به‌چپ و فارسی با تم روشن/تیره، نمودار امتیاز و صدک (Chart.js نسخه‌ی دقیق `4.4.1`)، خطوط عمودی روی جنگ‌ها و رویدادهای اضافه، هیت‌مپ گروه‌ها، نوار پوشش و جدول سلامت منابع؛ بارگذاری به‌عنوان Artifact در `notify.yml` (سازگار با مخزن Private).

## کارهای دستی من
1. اجرای `python scripts/probe_sources.py --fa-article "تنگه_هرمز" --he-article "איראן"` و بررسی `output/probe_report.md`.
2. تست منابع جدید با `python scripts/new_source_report.py <نام_منبع>` و روشن‌کردن (`"enabled": true`) موارد مفید.
3. ساخت Secret به نام `HEARTBEAT_URL` در تنظیمات GitHub Actions (مثلاً از Healthchecks.io با بازه‌ی ۱۲ ساعته).
4. روشن‌کردن `"change_mode": {"enabled": true}` در `notify_config.json` در صورت تمایل به کاهش پیام‌های تکراری.
