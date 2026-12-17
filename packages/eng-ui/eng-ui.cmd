@echo off
rem Eng-Agent desktop app. Double-click this file to start it.
rem No gateway option is passed: the app chooses automatically. The first time it asks for the
rem workspace folder (the folder that holds harness.toml); after that it opens there on its own.
rem Or choose the demo data on that first screen.
setlocal

rem Go to the repository root: this script lives in packages\eng-ui, two folders below the root.
cd /d "%~dp0..\.."

rem uv must be on PATH. If it is missing, say so plainly and stop.
where uv >nul 2>nul
if errorlevel 1 goto missing_uv

rem Bring the environment up to date with the locked versions, quietly.
uv sync --locked --all-packages --extra native >nul 2>nul
if errorlevel 1 goto sync_failed

rem Start the app in its native window, with no gateway option (automatic).
uv run --locked --no-sync --package eng-ui --extra native eng-ui
if errorlevel 1 goto app_failed
exit /b 0

:missing_uv
echo.
echo uv was not found on this computer, so the app cannot start.
echo Install uv from https://docs.astral.sh/uv/getting-started/installation/ and double-click this file again.
pause
exit /b 1

:sync_failed
echo.
echo Setting up the app failed (uv sync did not finish).
echo Open PowerShell in the repository folder and run: uv sync --locked --all-packages --extra native
echo It prints why it failed. Fix that, then double-click this file again.
pause
exit /b 1

:app_failed
echo.
echo The app stopped with an error. The message above says why.
pause
exit /b 1
