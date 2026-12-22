@echo off
rem AutoData - set up the organization input-form server (double-click)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_server.ps1" %*
