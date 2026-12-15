@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title PROJECT
where py >nul 2>nul
if %errorlevel%==0 (py -3 project.py) else (python project.py)
pause
