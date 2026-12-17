param(
    [int]$BackendPort = 8001
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:supervisorMutex = New-Object System.Threading.Mutex($false, "Local\MantisA06StartupSupervisor")
$script:supervisorMutexOwned = $false
try {
    try { $script:supervisorMutexOwned = $script:supervisorMutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $script:supervisorMutexOwned = $true }
    if (-not $script:supervisorMutexOwned) {
        $script:supervisorMutex.Dispose()
        throw "Another Mantis backend supervisor is already running. Stop it before starting a new one."
    }
} catch {
    if ($null -ne $script:supervisorMutex) { $script:supervisorMutex.Dispose() }
    throw
}

$root = (Resolve-Path (Join-Path $PSScriptRoot "..\")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$runtimeFile = Join-Path $env:TEMP "mantis-runtime.json"
$runtimeRegistryFile = if ($env:MANTIS_RUNTIME_REGISTRY_PATH) { $env:MANTIS_RUNTIME_REGISTRY_PATH } else { Join-Path (Join-Path $env:LOCALAPPDATA "Mantis") "runtime-registry.json" }
$script:runtimeId = [guid]::NewGuid().ToString()
$env:MANTIS_RUNTIME_INSTANCE_ID = $script:runtimeId
$env:MANTIS_RUNTIME_PROTOCOL_VERSION = "1"
$backendLog = Join-Path $env:TEMP "mantis-backend.log"
$backendErrorLog = Join-Path $env:TEMP "mantis-backend-error.log"

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python 3.12 virtual environment not found at $python. Run: py -3.12 -m venv .venv"
}
function Test-ListeningPort([int]$port) {
    return @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).Count -gt 0
}
if (Test-ListeningPort $BackendPort) {
    throw "Port $BackendPort is already in use. Inspect it before starting Mantis; no process was stopped."
}

function Write-RuntimeRegistry {
    $directory = Split-Path -Parent $runtimeRegistryFile
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $document = @{ version = 1; runtimes = @() }
    if (Test-Path -LiteralPath $runtimeRegistryFile) {
        try {
            $loaded = Get-Content -LiteralPath $runtimeRegistryFile -Raw | ConvertFrom-Json
            if ($loaded.version -eq 1 -and $null -ne $loaded.runtimes) { $document.runtimes = @($loaded.runtimes) }
        } catch { }
    }
    $document.runtimes = @($document.runtimes | Where-Object { $_.runtimeId -ne $script:runtimeId })
    $document.runtimes += [pscustomobject]@{
        runtimeId = $script:runtimeId; ownerPid = $PID; ownerType = "startup-script"
        backendPid = $script:backend.Id; servingPid = $script:backend.Id
        backendStartedAt = $script:backend.StartTime.ToUniversalTime().ToString("o")
        port = $BackendPort; url = "http://127.0.0.1:$BackendPort"; backendVersion = "0.1.0"
        installationDirectory = $root; pythonPath = $python
        offlineMode = ([string]$env:MANTIS_OFFLINE_MODE -eq "1"); protocolVersion = "1"
        createdAt = $script:backend.StartTime.ToUniversalTime().ToString("o")
        startupAt = $script:backend.StartTime.ToUniversalTime().ToString("o")
        lastHeartbeat = (Get-Date).ToUniversalTime().ToString("o"); lifecycleState = "healthy"
        restartCount = 0; leases = @{}
    }
    $temporary = "$runtimeRegistryFile.$PID.tmp"
    $document | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $runtimeRegistryFile -Force
}

function Remove-RuntimeRegistry {
    if (-not (Test-Path -LiteralPath $runtimeRegistryFile)) { return }
    try {
        $loaded = Get-Content -LiteralPath $runtimeRegistryFile -Raw | ConvertFrom-Json
        $remaining = @($loaded.runtimes | Where-Object { $_.runtimeId -ne $script:runtimeId })
        if ($remaining.Count -eq 0) { Remove-Item -LiteralPath $runtimeRegistryFile -Force -ErrorAction SilentlyContinue; return }
        @{ version = 1; runtimes = $remaining } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath "$runtimeRegistryFile.$PID.tmp" -Encoding UTF8
        Move-Item -LiteralPath "$runtimeRegistryFile.$PID.tmp" -Destination $runtimeRegistryFile -Force
    } catch { }
}

function Start-MantisBackend {
    $script:backend = Start-Process -FilePath $python -WorkingDirectory $root -ArgumentList @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "$BackendPort") -RedirectStandardOutput $backendLog -RedirectStandardError $backendErrorLog -PassThru
    Write-RuntimeRegistry
    @{ backend_pid = $script:backend.Id; backend_path = $python; backend_start_time = $script:backend.StartTime.ToUniversalTime().ToString("o"); backend_port = $BackendPort } | ConvertTo-Json | Set-Content -LiteralPath $runtimeFile -Encoding UTF8
}

function Stop-MantisBackend {
    if ($null -ne $script:backend -and -not $script:backend.HasExited) {
        & taskkill.exe /PID $script:backend.Id /T /F *> $null
    }
}

function Test-HttpReady([string]$url) {
    try { return (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 }
    catch { return $false }
}

try {
    Start-MantisBackend
    $healthy = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($script:backend.HasExited) { throw "Mantis backend exited with code $($script:backend.ExitCode). See $backendErrorLog" }
        if (Test-HttpReady "http://127.0.0.1:$BackendPort/health") { $healthy = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $healthy) { throw "Mantis backend did not become healthy. See $backendLog and $backendErrorLog" }
    Write-Host "Mantis backend is running at http://127.0.0.1:$BackendPort"
    Write-Host "Health: http://127.0.0.1:$BackendPort/health"
    Write-Host "Logs: $backendLog, $backendErrorLog"
    Write-Host "Stop only this owned process tree with: .\scripts\stop-mantis.ps1"
    while ($true) {
        if (-not (Test-Path -LiteralPath $runtimeFile)) { break }
        if ($script:backend.HasExited) { throw "Mantis backend exited with code $($script:backend.ExitCode). See $backendErrorLog" }
        Start-Sleep -Seconds 2
    }
}
finally {
    if (Test-Path -LiteralPath $runtimeFile) { Remove-Item -LiteralPath $runtimeFile -Force -ErrorAction SilentlyContinue }
    Stop-MantisBackend
    Remove-RuntimeRegistry
    if ($script:supervisorMutexOwned) { $script:supervisorMutex.ReleaseMutex(); $script:supervisorMutex.Dispose() }
}
