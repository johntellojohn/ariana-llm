param(
    [int]$Port = 233
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

Write-Host "=== Setup nativo Windows para Ariana LLM ===" -ForegroundColor Cyan

function Resolve-RealPython {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "C:\Program Files\Python312\python.exe",
        "C:\python3.12\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "C:\Program Files\Python313\python.exe",
        "C:\python3.13\python.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            return $c
        }
    }
    $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($ver in @("-3.12", "-3.13")) {
            try {
                $resolved = & $pyLauncher.Source $ver -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $resolved -and (Test-Path $resolved.Trim())) {
                    return $resolved.Trim()
                }
            } catch {}
        }
    }
    $cmd = Get-Command "python" -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") {
        return $cmd.Source
    }
    throw "No se encontro Python 3.12/3.13 real (se detecto el alias de Microsoft Store). Instala Python 3.12+."
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    $SystemPython = Resolve-RealPython
    Write-Host "[1/4] Creando entorno virtual .venv aislado con $SystemPython..."
    & $SystemPython -m venv .venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".venv\Scripts\python.exe")) {
        throw "Fallo la creacion de .venv con $SystemPython."
    }
} else {
    Write-Host "[1/4] Entorno .venv ya existe."
}

$Py = Join-Path $RootDir ".venv\Scripts\python.exe"

Write-Host "[2/4] Actualizando pip e instalando dependencias livianas (sin CUDA en Python)..."
& $Py -m pip install --upgrade pip
& $Py -m pip install -r requirements.txt

Write-Host "[3/4] Preparando carpetas data/, logs/ y nginx/certs/..."
New-Item -ItemType Directory -Force -Path ".\data", ".\logs", ".\nginx\certs" | Out-Null

Write-Host "[4/4] Configurando .env..."
if (-not (Test-Path ".env")) {
    $envContent = Get-Content ".env.example" -Raw
    $envContent = $envContent -replace "PORT=3004", "PORT=$Port"
    $envContent = $envContent -replace "HOST_PORT=233", "HOST_PORT=$Port"
    $envContent = $envContent -replace "DATA_DIR=/app/data", "DATA_DIR=./data"
    [System.IO.File]::WriteAllText((Join-Path $RootDir ".env"), $envContent, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Archivo .env creado con PORT=$Port. Edita ADMIN_BOOTSTRAP_PASSWORD en .env antes de iniciar." -ForegroundColor Yellow
} else {
    Write-Host "Archivo .env ya existe (se conserva)."
}

Write-Host ""
Write-Host "Listo! Siguientes pasos:" -ForegroundColor Green
Write-Host "  1. Edita .env (cambia ADMIN_BOOTSTRAP_PASSWORD y verifica PUBLIC_BASE_URL)."
Write-Host "  2. Copia fullchain.pem y key.pem a .\nginx\certs\ (puedes reutilizar los de ariana-vozlab)."
Write-Host "  3. Verifica que Ollama este activo en http://127.0.0.1:11434."
Write-Host "  4. Ejecuta: .\scripts\start-windows.ps1"
