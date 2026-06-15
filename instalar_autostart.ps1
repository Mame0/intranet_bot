# ============================================================================
#  Instala el Monitor de Atenea para que arranque solo al iniciar sesion en
#  Windows (Programador de tareas). No requiere permisos de administrador:
#  crea una tarea para el usuario actual que se dispara al iniciar sesion.
#
#  Uso:
#    - Clic derecho > "Ejecutar con PowerShell", o
#    - En una consola:  powershell -ExecutionPolicy Bypass -File instalar_autostart.ps1
#
#  Para QUITARLO:
#    Unregister-ScheduledTask -TaskName "MonitorAtenea" -Confirm:$false
# ============================================================================

$ErrorActionPreference = "Stop"
$carpeta = Split-Path -Parent $MyInvocation.MyCommand.Definition
$bat = Join-Path $carpeta "iniciar_monitor.bat"

if (-not (Test-Path $bat)) {
    Write-Host "[ERROR] No se encontro iniciar_monitor.bat en $carpeta" -ForegroundColor Red
    exit 1
}

$accion  = New-ScheduledTaskAction -Execute $bat -WorkingDirectory $carpeta
$trigger = New-ScheduledTaskTrigger -AtLogOn
# Que no se detenga por estar en bateria ni por tiempo limite.
$ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName "MonitorAtenea" -Action $accion -Trigger $trigger -Settings $ajustes -Description "Monitor de ofertas de Atenea" -Force | Out-Null

Write-Host "[OK] Tarea 'MonitorAtenea' creada. Arrancara sola al iniciar sesion." -ForegroundColor Green
Write-Host "     Para quitarla:  Unregister-ScheduledTask -TaskName 'MonitorAtenea' -Confirm:`$false"
