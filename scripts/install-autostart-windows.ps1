param(
    [string]$TaskName = "ArianaLLMServer",
    [switch]$AlsoOllama
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $RootDir ".venv\Scripts\python.exe"
$LogDir = Join-Path $RootDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Py)) {
    throw "No existe .venv. Ejecuta primero .\scripts\setup-windows.ps1"
}

Write-Host "Registrando tarea programada persistente '$TaskName' en Windows..." -ForegroundColor Cyan

$RunnerBat = Join-Path $RootDir "scripts\run-background.cmd"
@"
@echo off
cd /d "$RootDir"
"$Py" -m app.run_server >> "$LogDir\server.log" 2>&1
"@ | Set-Content -Path $RunnerBat -Encoding ASCII

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $CurrentUser) {
    $CurrentUser = (& whoami).Trim()
}
Write-Host "Usuario Windows detectado: $CurrentUser" -ForegroundColor DarkGray

Write-Host "Deteniendo instancias previas de Ariana LLM..." -ForegroundColor DarkGray
try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*app.run_server*" -and $_.CommandLine -like "*ariana-llm*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$RunnerBat`"" -WorkingDirectory $RootDir
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Days 3650)
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType S4U -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "OK: '$TaskName' registrada e iniciada en segundo plano (logs en $LogDir\server.log)." -ForegroundColor Green

if ($AlsoOllama) {
    $OllamaExe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
    if ($OllamaExe) {
        Write-Host "Reiniciando Ollama optimizado para 16 GB VRAM (MAX_LOADED_MODELS=2, NUM_PARALLEL=1)..." -ForegroundColor DarkGray
        try { Stop-ScheduledTask -TaskName "ArianaOllamaServe" -ErrorAction SilentlyContinue } catch {}
        Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1

        $OllamaModelsDir = if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $env:USERPROFILE ".ollama\models" }
        $OllamaBat = Join-Path $RootDir "scripts\run-ollama-background.cmd"
        @"
@echo off
set OLLAMA_MODELS=$OllamaModelsDir
set OLLAMA_HOST=http://0.0.0.0:11434
set OLLAMA_MAX_LOADED_MODELS=2
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_LOAD_TIMEOUT=2m
set OLLAMA_FLASH_ATTENTION=1
set OLLAMA_KV_CACHE_TYPE=q8_0
set OLLAMA_KEEP_ALIVE=24h
"$OllamaExe" serve >> "$LogDir\ollama.log" 2>&1
"@ | Set-Content -Path $OllamaBat -Encoding ASCII
        $OAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$OllamaBat`""
        Register-ScheduledTask -TaskName "ArianaOllamaServe" -Action $OAction -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
        Start-ScheduledTask -TaskName "ArianaOllamaServe"
        Write-Host "OK: 'ArianaOllamaServe' registrada e iniciada en segundo plano (modelos en $OllamaModelsDir)." -ForegroundColor Green
    } else {
        Write-Warning "No se encontro 'ollama' en PATH para registrar ArianaOllamaServe."
    }
}

Start-Sleep -Seconds 3
$Listening = netstat -ano | Select-String ":233\s"
if ($Listening) {
    Write-Host "VERIFICADO: Puerto 233 escuchando correctamente." -ForegroundColor Green
} else {
    Write-Warning "El puerto 233 aun no aparece en netstat. Revisa: Get-Content $LogDir\server.log -Tail 30"
}
