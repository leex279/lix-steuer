@echo off
chcp 65001 >nul
title Steuer-Assistent
if not exist "%~dp0scripts\bootstrap.ps1" goto unvollstaendig
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1"
set ergebnis=%ERRORLEVEL%
goto ende

:unvollstaendig
echo Es fehlen Dateien. Bitte zuerst den ganzen Ordner entpacken und start.cmd dort doppelklicken.
set ergebnis=1

:ende
echo.
pause
exit /b %ergebnis%
