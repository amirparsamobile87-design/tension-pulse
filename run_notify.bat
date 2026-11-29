@echo off
cd /d "%~dp0"
call venv\Scripts\activate
python adsb_logger.py --summarize
python ais_logger.py --summarize
python notify.py
