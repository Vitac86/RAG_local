@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py.exe >nul 2>&1
if errorlevel 1 (
    python.exe -B "app\Folio.pyw"
) else (
    py.exe -3 -B "app\Folio.pyw"
)
if errorlevel 1 pause
popd
endlocal
