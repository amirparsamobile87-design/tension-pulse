"""Generate a small, read-only result for GitHub Actions."""

import json
import os
from pathlib import Path

import instant
import public_data


def report(result):
    value = result["score"]
    score = "نامشخص" if value is None else f"{value:.1f} از ۱۰۰"
    period = "روز ناقص" if result["partial"] else "روز کامل"
    lines = [
        "## نبض تنش · نتیجه‌ی ساعتی",
        "",
        f"**امتیاز {score}**",
        "",
        f"- تاریخ داده {result['day']} · {period}",
        f"- پوشش {result['coverage']:.1%} · خطای دریافت {result['failed']} منبع",
        f"- وضعیت {result['status']}",
        f"- زمان محاسبه {result['finished']}",
    ]
    if result["reference"] is None:
        lines.append("- روز معتبر در دسترس نیست")
    elif result["reference"] != result["day"]:
        lines.append(
            f"- آخرین امتیاز با پوشش کافی {result['reference_score']:.1f} در {result['reference']}"
        )
    labels = {
        "missing_file": "فایل موجود نیست",
        "timeout": "پایان مهلت",
        "connection": "خطای اتصال",
        "invalid_data": "پاسخ نامعتبر",
        "prior_day": "تا روز قبل",
        "incomplete_day": "روز ناقص",
        "insufficient_history": "سابقه ناکافی",
        "stale": "کهنه",
        "ok": "سالم",
        "failed": "دریافت ناموفق",
        "fetch_error": "خطای پردازش",
    }
    for provider, counts in sorted(result.get("diagnostics", {}).items()):
        details = "، ".join(
            f"{labels.get(code, code)} ({n})" for code, n in sorted(counts.items())
        )
        lines.append(f"- {provider} — {details}")
    if result.get("public_context"):
        lines.extend(["", "### داده‌های عمومی مکمل · خارج از امتیاز و پوشش", ""])
        lines.extend(
            "- " + public_data.display(row) for row in result["public_context"]
        )
    return "\n".join(lines) + "\n"


def run(out, summary_path=None):
    result = instant.calculate(lambda done, total: None, budget=420, gdelt_interval=30)
    if result["mode"] != "REAL_DATA":
        raise ValueError("خروجی آزمایشی قابل انتشار نیست")
    # Keep raw values, source identifiers and local inputs out of the artifact.
    result.pop("raw_score", None)
    text = report(result)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as file:
            file.write(text)
    print(text)


if __name__ == "__main__":
    run(Path("output/hourly.json"), os.environ.get("GITHUB_STEP_SUMMARY"))
