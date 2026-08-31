@echo off
rem Local wrapper for Forge CLI (see CLAUDE.md, section 8).
rem ASCII only: cmd.exe reads .cmd files in the OEM codepage, so Cyrillic here breaks parsing.
rem PYTHONIOENCODING is required - rich crashes printing Cyrillic to a Windows console otherwise.
setlocal
set PYTHONIOENCODING=utf-8

rem Sibling checkout first; "where forge" would match this very file in the cwd.
set "FORGE_EXE=%~dp0..\forge\.venv\bin\forge.exe"
if exist "%FORGE_EXE%" (
    "%FORGE_EXE%" %*
    exit /b %ERRORLEVEL%
)

rem Fall back to a globally installed forge.
where /q forge.exe
if %ERRORLEVEL% equ 0 (
    forge.exe %*
    exit /b %ERRORLEVEL%
)

echo Forge not found: neither at "%FORGE_EXE%" nor as forge.exe in PATH
echo Install it: pip install -e ^<path to the forge repository^>
exit /b 1
