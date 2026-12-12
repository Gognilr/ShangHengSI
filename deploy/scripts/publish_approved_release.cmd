@echo off
setlocal
py -3 "%~dp0publish_approved_release.py" --workstation
if errorlevel 1 pause
