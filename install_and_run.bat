@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Pocket Option AI Signals V2.2.2
echo ==========================================
echo   Pocket Option AI Signals V2.2.2
echo ==========================================
echo.
set "PYTHON="
py -3.15 --version >nul 2>nul
if not errorlevel 1 set "PYTHON=py -3.15"
if not defined PYTHON (
  py -3.12 --version >nul 2>nul
  if not errorlevel 1 set "PYTHON=py -3.12"
)
if not defined PYTHON (
  py -3.11 --version >nul 2>nul
  if not errorlevel 1 set "PYTHON=py -3.11"
)
if not defined PYTHON (
  echo Python 3.15, 3.12 or 3.11 was not found.
  pause
  exit /b 1
)
%PYTHON% -m pip install --only-binary=numpy,pandas -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed.
  pause
  exit /b 1
)
%PYTHON% main.py
if errorlevel 1 (
  echo Application stopped with an error.
  pause
)
