"""ساخت وظایف Task Scheduler ویندوز: لاگ‌گیری هر ۱۵ دقیقه و ۸ اعلان روزانه.

python setup_tasks.py              فقط دستورها را چاپ کن
python setup_tasks.py --apply      وظایف را بساز (فقط ویندوز)
python setup_tasks.py --remove     همه‌ی وظایف را پاک کن
python setup_tasks.py --with-ais   لاگ‌گیری AIS (کلید AISSTREAM_API_KEY لازم است) را هم اضافه کن
ساعت اعلان‌ها و فاصله‌ی لاگ‌گیری در notify_config.json است.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).parent


def python_path():
    venv = BASE / "venv" / "Scripts" / "python.exe"
    return str(venv) if venv.exists() else sys.executable


def build(with_ais):
    cfg = json.loads((BASE / "notify_config.json").read_text(encoding="utf-8"))
    py = python_path()
    items = [("TI_AdsbLog", ["/sc", "minute", "/mo", str(cfg.get("log_every_minutes", 15))],
              f'"{py}" "{BASE / "adsb_logger.py"}" --once')]
    if with_ais:
        items.append(("TI_AisLog", ["/sc", "minute", "/mo", str(cfg.get("log_every_minutes", 15))],
                      f'"{py}" "{BASE / "ais_logger.py"}" --once'))
    for t in cfg["times"]:
        hh, mm = t.split(":")
        items.append((f"TI_Notify_{hh}{mm}", ["/sc", "daily", "/st", f"{int(hh):02d}:{int(mm):02d}"],
                      f'"{BASE / "run_notify.bat"}"'))
    cmds = [["schtasks", "/create", "/f", "/tn", name, *sched, "/tr", tr] for name, sched, tr in items]
    return [n for n, _, _ in items], cmds


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--with-ais", action="store_true")
    args = ap.parse_args()
    names, cmds = build(args.with_ais)
    if args.remove:
        cmds = [["schtasks", "/delete", "/f", "/tn", n] for n in names]
    for c in cmds:
        print(subprocess.list2cmdline(c))
        if args.apply or args.remove:
            if not sys.platform.startswith("win"):
                print("  (اجرا فقط روی ویندوز ممکن است)")
                continue
            r = subprocess.run(c, capture_output=True, text=True)
            print("  ", (r.stdout or r.stderr).strip())
    if not (args.apply or args.remove):
        print("\nاین‌ها فقط چاپ شدند. برای ساختن وظایف:  python setup_tasks.py --apply")


if __name__ == "__main__":
    main()
