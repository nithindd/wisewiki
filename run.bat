@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py wisewiki.py serve --auto %*) || (python wisewiki.py serve --auto %*)
pause
