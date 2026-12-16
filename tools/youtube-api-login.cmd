@echo off
rem One-time YouTube login for the owner. Uploads nothing. See docs/YOUTUBE_API.md
chcp 65001 >nul
python -X utf8 "%~dp0setup_youtube_api.py" %*
pause
