@echo off
title Edge Live Translator Backend
cd /d "%~dp0"
if not defined HF_ENDPOINT set "HF_ENDPOINT=https://hf-mirror.com"
if not defined HF_HUB_DISABLE_XET set "HF_HUB_DISABLE_XET=1"
if not defined HF_HUB_DOWNLOAD_TIMEOUT set "HF_HUB_DOWNLOAD_TIMEOUT=300"
".venv\Scripts\python.exe" server\server.py
