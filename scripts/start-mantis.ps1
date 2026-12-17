param(
    [switch]$NoBrowser,
    [int]$BackendPort = 0,
    [int]$FrontendPort = 5173
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:supervisorMutex = New-Object System.Threading.Mutex($false, "Local\MantisA06StartupSupervisor")
$script:supervisorMutexOwned = $false
try {
    try {
        $script:supervisorMutexOwned = $script:supervisorMutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $script:supervisorMutexOwned = $true
    }
    if (-not $script:supervisorMutexOwned) {
        $script:supervisorMutex.Dispose()
        throw "Another Mantis startup supervisor is already running. Stop it before starting a new one."
    }
} catch {
    if ($null -ne $script:supervisorMutex) { $script:supervisorMutex.Dispose() }
    throw
}
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$frontend = Join-Path $root "frontend\mantis"
$envFile = Join-Path $root ".env"
$node = (Get-Command node.exe -ErrorAction SilentlyContinue).Source
$runtimeFile = Join-Path $env:TEMP "mantis-runtime.json"
$backendLog = Join-Path $env:TEMP "mantis-backend.log"
$backendErrorLog = Join-Path $env:TEMP "mantis-backend-error.log"
$frontendLog = Join-Path $env:TEMP "mantis-frontend.log"
$frontendErrorLog = Join-Path $env:TEMP "mantis-frontend-error.log"

if (-not (Test-Path $python)) { throw "Python 3.12 virtual environment not found at $python. Run: py -3.12 -m venv .venv" }
if (-not (Test-Path (Join-Path $frontend "node_modules"))) { throw "Frontend dependencies are missing. Run: npm.cmd --prefix frontend/mantis install" }
if (-not $node) { throw "Node.js is required to run the Mantis web frontend." }
if ($BackendPort -eq 0) {
    Push-Location $root
    try {
        $configuredPort = & $python -c "from backend.core.config import get_settings; print(get_settings().port)"
        if ($LASTEXITCODE -ne 0 -or $configuredPort -notmatch '^\d+$') {
            throw "Could not read PORT from the application environment configuration."
        }
        $BackendPort = [int]$configuredPort
    }
    finally { Pop-Location }
}
function Test-ListeningPort([int]$port) { return @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).Count -gt 0 }
if (Test-ListeningPort $BackendPort) { throw "Port $BackendPort is already in use. Inspect it before starting Mantis; no process was stopped." }
if (Test-ListeningPort $FrontendPort) { throw "Port $FrontendPort is already in use. Inspect it before starting Mantis; no process was stopped." }

$env:VITE_BACKEND_URL = "http://127.0.0.1:$BackendPort"
$env:MANTIS_ALLOWED_ORIGINS = "http://127.0.0.1:$FrontendPort;http://localhost:$FrontendPort"

function Write-RuntimeFile {
    @{
        backend_pid = $script:backend.Id
        frontend_pid = $script:vite.Id
        backend_path = $python
        frontend_path = $node
        backend_start_time = $script:backend.StartTime.ToUniversalTime().ToString("o")
        frontend_start_time = $script:vite.StartTime.ToUniversalTime().ToString("o")
        backend_port = $BackendPort
        frontend_port = $FrontendPort
    } | ConvertTo-Json | Set-Content -LiteralPath $runtimeFile -Encoding UTF8
}

function Get-EnvStamp {
    if (Test-Path -LiteralPath $envFile) {
        return (Get-Item -LiteralPath $envFile).LastWriteTimeUtc.Ticks
    }
    return 0
}

function Start-MantisProcesses {
    $script:backend = Start-Process -FilePath $python -WorkingDirectory $root -ArgumentList @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "$BackendPort") -RedirectStandardOutput $backendLog -RedirectStandardError $backendErrorLog -PassThru
    $script:vite = Start-Process -FilePath $node -WorkingDirectory $frontend -ArgumentList @("node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", "$FrontendPort") -RedirectStandardOutput $frontendLog -RedirectStandardError $frontendErrorLog -PassThru
    $script:envStamp = Get-EnvStamp
    Write-RuntimeFile
}

function Stop-MantisProcesses {
    foreach ($process in @($script:vite, $script:backend)) {
        if ($null -ne $process -and -not $process.HasExited) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        }
    }
}

function Test-HttpReady([string]$url) {
    try {
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

Start-MantisProcesses

try {
    $healthy = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if (Test-HttpReady "http://127.0.0.1:$BackendPort/health") { $healthy = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $healthy) { throw "Mantis backend did not become healthy. See $backendLog" }
    $frontendReady = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if (Test-HttpReady "http://127.0.0.1:$FrontendPort/") { $frontendReady = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $frontendReady) { throw "Mantis frontend did not become ready. See $frontendLog" }
    $url = "http://127.0.0.1:$FrontendPort/"
    Write-Host "Mantis is running at $url"
    Write-Host "Backend health: http://127.0.0.1:$BackendPort/health"
    Write-Host "Logs: $backendLog, $backendErrorLog, $frontendLog and $frontendErrorLog"
    Write-Host "Stop only these owned processes with: .\scripts\stop-mantis.ps1"
    if (-not $NoBrowser) { Start-Process $url | Out-Null }
    $backendFailures = 0
    $frontendFailures = 0
    while ($true) {
        if (-not (Test-Path $runtimeFile)) { break }
        $currentEnvStamp = Get-EnvStamp
        if ($currentEnvStamp -ne $script:envStamp) {
            Add-Content -LiteralPath $backendLog -Value "[$(Get-Date -Format o)] Mantis supervisor detected .env change; reloading backend and frontend."
            Stop-MantisProcesses
            Start-Sleep -Seconds 1
            Start-MantisProcesses
            $backendFailures = 0
            $frontendFailures = 0
            continue
        }
        if ($script:backend.HasExited -or -not (Test-HttpReady "http://127.0.0.1:$BackendPort/health")) { $backendFailures++ } else { $backendFailures = 0 }
        if ($script:vite.HasExited -or -not (Test-HttpReady "http://127.0.0.1:$FrontendPort/")) { $frontendFailures++ } else { $frontendFailures = 0 }
        if ($backendFailures -ge 3 -or $frontendFailures -ge 3) {
            Add-Content -LiteralPath $backendLog -Value "[$(Get-Date -Format o)] Mantis supervisor restarting unhealthy process pair."
            Stop-MantisProcesses
            Start-Sleep -Seconds 1
            Start-MantisProcesses
            $backendFailures = 0
            $frontendFailures = 0
        }
        Start-Sleep -Seconds 2
    }
}
finally {
    if (Test-Path $runtimeFile) { Remove-Item -LiteralPath $runtimeFile -Force -ErrorAction SilentlyContinue }
    Stop-MantisProcesses
    if ($script:supervisorMutexOwned) {
        $script:supervisorMutex.ReleaseMutex()
        $script:supervisorMutex.Dispose()
    }
}
