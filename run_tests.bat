@echo off
rem ---------------------------------------------------------------------------
rem Run every tests_*.py and print one summary line per file.
rem ASCII only on purpose: a stray Chinese byte in a .bat turns into mojibake
rem (or a bogus command) on the wrong console code page.
rem ---------------------------------------------------------------------------
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [!] .venv not found - run setup.bat first.
  pause
  exit /b 1
)

set "PY=.venv\Scripts\python.exe"
set "OUT=%TEMP%\zones_run_tests.txt"
set "LOG=runtime\last_tests.txt"
set "PASSED="
set "FAILED="
set "SKIPPED="
set "COUNT=0"

if not exist "runtime" mkdir "runtime"
> "%LOG%" echo run_tests %DATE% %TIME%

rem PYTHONIOENCODING keeps the console output UTF-8 even when the code page is
rem reset by something else; PYTHONUNBUFFERED so a hanging test shows progress.
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1

for %%F in (tests_*.py) do (
  set /a COUNT+=1
  echo.
  echo === %%F
  "%PY%" "%%F" > "%OUT%" 2>&1
  set "RC=!ERRORLEVEL!"
  type "%OUT%"
  >> "%LOG%" echo.
  >> "%LOG%" echo === %%F
  type "%OUT%" >> "%LOG%"

  rem Exit code alone is not enough: several scripts are informational and
  rem always exit 0, so also scan the output for the word FAIL.
  set "BAD=0"
  set "SKIPFLAG=0"
  if not "!RC!"=="0" set "BAD=1"
  findstr /C:"FAIL" "%OUT%" >nul && set "BAD=1"
  findstr /C:"SKIPPED" "%OUT%" >nul && set "SKIPFLAG=1"

  if "!BAD!"=="1" (
    set "FAILED=!FAILED! %%F"
  ) else (
    if "!SKIPFLAG!"=="1" (
      set "SKIPPED=!SKIPPED! %%F"
    ) else (
      set "PASSED=!PASSED! %%F"
    )
  )
)

echo.
echo ============================================================
echo  %COUNT% test files
if defined PASSED  echo  PASS :!PASSED!
if defined SKIPPED echo  SKIP :!SKIPPED!
if defined FAILED  echo  FAIL :!FAILED!
echo ============================================================
>> "%LOG%" echo.
>> "%LOG%" echo PASS :!PASSED!
>> "%LOG%" echo SKIP :!SKIPPED!
>> "%LOG%" echo FAIL :!FAILED!

del "%OUT%" >nul 2>&1

if defined FAILED (
  echo  ^>^> full output saved to runtime\last_tests.txt
  if "%~1"=="" pause
  exit /b 1
)
echo  all good
if "%~1"=="" pause
exit /b 0
