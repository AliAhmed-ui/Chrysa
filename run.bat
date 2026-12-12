@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Chrysa Windows launcher. All application setup remains in run.sh.
title Chrysa - Setup and launcher
color 0B
echo.
echo   ================================================
echo                  C H R Y S A
echo             Windows setup and launcher
echo   ================================================
echo.
call :stage "------------------------------" "0%   (0/10) Checking project files"
pushd "%~dp0" || goto :bad_directory
if not exist "run.sh" goto :missing_script

call :stage "###---------------------------" "10%  (1/10) Checking Git Bash"
call :find_bash
if defined BASH goto :launch

where.exe winget.exe >nul 2>&1
if errorlevel 1 goto :missing_git
echo   Installing Git for Windows - live installer progress follows.
winget install --id Git.Git --exact --source winget --silent --accept-package-agreements --accept-source-agreements
rem Check again even if winget reports an existing installation.
call :find_bash
if not defined BASH goto :missing_git

:launch
echo   Validating setup script...
rem Convert CRLF only if present, keeping the original script path for BASH_SOURCE.
"%BASH%" --noprofile --norc -c "if grep -q $'\r$' run.sh; then sed -i 's/\r$//' run.sh || exit 1; fi; bash -n run.sh"
if errorlevel 1 goto :bad_script

rem run.sh continues the same overall progress bar.
set "CHRYSA_WINDOWS_WRAPPER=1"
rem Keep pip output live; do not redirect the child process or hide installer errors.
set "PIP_PROGRESS_BAR=on"
set "PYTHONUNBUFFERED=1"
rem Preserve CLI arguments and let run.sh handle dependencies and shortcuts.
"%BASH%" --noprofile --norc run.sh %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo Chrysa exited with error code %RC%.
    pause
)

popd
endlocal & exit /b %RC%

:stage
echo.
echo   [%~1]  %~2
echo.
exit /b 0

:find_bash
set "BASH="
for %%P in ("%ProgramW6432%\Git\bin\bash.exe" "%ProgramFiles%\Git\bin\bash.exe" "%ProgramFiles(x86)%\Git\bin\bash.exe" "%LocalAppData%\Programs\Git\bin\bash.exe") do (
    if not defined BASH if exist "%%~P" set "BASH=%%~P"
)
if defined BASH exit /b 0
rem Discover custom Git installations from git.exe, not Windows/WSL bash.exe.
for /f "delims=" %%G in ('where.exe git.exe 2^>nul') do (
    for %%P in ("%%~dpG..\bin\bash.exe" "%%~dpGbash.exe") do (
        if not defined BASH if exist "%%~fP" set "BASH=%%~fP"
    )
)
exit /b 0

:missing_script
echo ERROR: run.sh is missing. Keep run.bat in the Chrysa project folder.
goto :failure
:missing_git
echo ERROR: Git Bash could not be found or installed.
echo Install Git for Windows from https://git-scm.com/download/win and retry.
goto :failure
:bad_script
echo ERROR: run.sh could not be prepared or failed Bash syntax validation.
goto :failure
:bad_directory
echo ERROR: Could not open the Chrysa project directory.
pause
endlocal & exit /b 1
:failure
pause
popd
endlocal & exit /b 1
