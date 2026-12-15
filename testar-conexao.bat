@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title PROJECT - teste de conexão
where py >nul 2>nul
if %errorlevel%==0 (py -3 project.py --teste) else (python project.py --teste)
pause
