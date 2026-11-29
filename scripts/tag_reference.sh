#!/usr/bin/env bash
# ایجاد تگ مرجع برای ثبت پیش‌دستانه‌ی تنظیمات و کد فعلی: ref-YYYYMMDD
set -euo pipefail

TAG_NAME="ref-$(date -u +%Y%m%d)"
git tag -a "$TAG_NAME" -m "Reference snapshot $TAG_NAME"
echo "تگ مرجع ثبت شد: $TAG_NAME"
