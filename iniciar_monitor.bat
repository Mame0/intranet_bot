@echo off
REM Lanzador del monitor de Atenea (doble clic para iniciar).
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
echo ================================================
echo   MONITOR DE ATENEA
echo   - Se abrira una ventana de Chrome.
echo   - Inicia sesion y resuelve el captcha UNA vez.
echo   - Luego revisa cada 30 min. Cierra esta ventana
echo     (o pulsa Ctrl+C) para detenerlo.
echo ================================================
echo.
python main.py
echo.
echo El monitor se detuvo. Pulsa una tecla para cerrar.
pause >nul
