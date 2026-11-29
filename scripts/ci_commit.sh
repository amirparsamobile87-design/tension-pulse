#!/usr/bin/env bash
# لاگ‌ها، رویدادها، داشبورد و وضعیت اعلان را در مخزن ذخیره می‌کند (در GitHub Actions اجرا می‌شود).
set -euo pipefail
msg="${1:-data update}"

git config user.name "tension-index-bot"
git config user.email "tension-index-bot@users.noreply.github.com"

for p in logs data output/notify_state.json dashboard/index.html LOG.md; do
  if [ -e "$p" ]; then git add "$p"; fi
done

if git diff --cached --quiet; then
  echo "تغییری برای ذخیره نیست."
  exit 0
fi

git commit -q -m "$msg"
for i in 1 2 3; do
  if git pull --rebase -q && git push -q; then
    echo "ذخیره شد."
    exit 0
  fi
  echo "تلاش $i برای push ناموفق بود؛ دوباره..."
  sleep 5
done
echo "push ناموفق بود." >&2
exit 1
