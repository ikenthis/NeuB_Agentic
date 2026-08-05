<#
.SYNOPSIS
    Registra el agente como tarea programada que arranca al iniciar sesion.

.DESCRIPTION
    Revit NO funciona con la opcion "Ejecutar aunque el usuario no haya
    iniciado sesion": necesita una sesion interactiva con escritorio. Por eso
    la tarea se registra con disparador AtLogon y se apoya en el inicio de
    sesion automatico del equipo.

    La tarea se reinicia sola si el agente muere, y se ejecuta este con o sin
    corriente alterna para que un portatil no la suspenda.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install-agent-task.ps1 `
        -RepoPath "C:\Herramientas\NeuB_Agentic" `
        -ConfigPath "C:\Herramientas\NeuB_Agentic\config\config.json"
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RepoPath,
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [string]$TaskName = "NeuB Revit Export Agent",
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $RepoPath))   { throw "No existe RepoPath: $RepoPath" }
if (-not (Test-Path $ConfigPath)) { throw "No existe ConfigPath: $ConfigPath" }

Write-Host "Validando la configuracion antes de registrar la tarea..." -ForegroundColor Cyan
& $PythonExe -m agent --config $ConfigPath --check
if ($LASTEXITCODE -ne 0) {
    throw "La comprobacion fallo (codigo $LASTEXITCODE). Corrige la configuracion y repite."
}

$action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m agent --config `"$ConfigPath`"" `
    -WorkingDirectory $RepoPath

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

# StartWhenAvailable + RestartCount: si el equipo se reinicia por parches de
# Windows, el agente vuelve solo sin que nadie toque nada.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 2) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0)

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Eliminando la tarea anterior..." -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Vigila la carpeta sincronizada y exporta laminas de Revit a PDF." | Out-Null

Write-Host ""
Write-Host "Tarea '$TaskName' registrada." -ForegroundColor Green
Write-Host ""
Write-Host "Queda por hacer, y es imprescindible:" -ForegroundColor Yellow
Write-Host "  1. Activar el inicio de sesion automatico del equipo (netplwiz)."
Write-Host "  2. Desactivar la suspension: Panel de control > Opciones de energia."
Write-Host "  3. Si te conectas por RDP, NO cierres sesion: desconecta con 'tscon'"
Write-Host "     o Revit perdera el contexto grafico y las exportaciones fallaran."
Write-Host ""
Write-Host "Arrancarla ahora:  Start-ScheduledTask -TaskName '$TaskName'"
