@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -u app.py > crosschat.out.log 2> crosschat.err.log
