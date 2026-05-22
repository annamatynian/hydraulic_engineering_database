@echo off
chcp 65001 > nul

call D:\hydraulic_engineering_database\.venv\Scripts\activate.bat

set HF_HOME=D:\hydraulic_engineering_database\.cache\huggingface
set HUGGINGFACE_HUB_CACHE=D:\hydraulic_engineering_database\.cache\huggingface\hub
set TORCH_HOME=D:\hydraulic_engineering_database\.cache\torch
set XDG_CACHE_HOME=D:\hydraulic_engineering_database\.cache
set DOCLING_ARTIFACTS_PATH=D:\hydraulic_engineering_database\.cache\docling
set TMPDIR=D:\hydraulic_engineering_database\.cache\tmp
set TEMP=D:\hydraulic_engineering_database\.cache\tmp
set TMP=D:\hydraulic_engineering_database\.cache\tmp
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

if not exist "D:\hydraulic_engineering_database\.cache\huggingface\hub" mkdir "D:\hydraulic_engineering_database\.cache\huggingface\hub"
if not exist "D:\hydraulic_engineering_database\.cache\torch" mkdir "D:\hydraulic_engineering_database\.cache\torch"
if not exist "D:\hydraulic_engineering_database\.cache\docling" mkdir "D:\hydraulic_engineering_database\.cache\docling"
if not exist "D:\hydraulic_engineering_database\.cache\tmp" mkdir "D:\hydraulic_engineering_database\.cache\tmp"

echo [OK] venv activated
echo [OK] ML caches redirected to D:
echo      HF_HOME    = %HF_HOME%
echo      TORCH_HOME = %TORCH_HOME%
echo      TEMP/TMP   = %TEMP%
echo.
set GEMINI_API_KEY=AIzaSyAIA8zcVOXbA_z4B9sLTitqq-cNFIVCZ-w
echo [OK] GEMINI_API_KEY set
echo.

cmd /k
