@echo off
title PromptDesk
chcp 65001 >nul
python "%~dp0app.py" %*
if errorlevel 1 pause
