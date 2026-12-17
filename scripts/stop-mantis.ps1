$ErrorActionPreference = "Stop"
$runtimeFile = Join-Path $env:TEMP "mantis-runtime.json"
if (-not (Test-Path -LiteralPath $runtimeFile)) {
    Write-Host "No Mantis backend startup session was recorded. No process was stopped."
    exit 0
}
$runtime = Get-Content -LiteralPath $runtimeFile -Raw | ConvertFrom-Json
$processId = [int]$runtime.backend_pid
$process = Get-Process -Id $processId -ErrorAction SilentlyContinue
$expectedPath = [string]$runtime.backend_path
$expectedStart = [DateTime]::Parse([string]$runtime.backend_start_time).ToUniversalTime()
$isOwned = $null -ne $process -and $process.Path -eq $expectedPath
if ($isOwned) { $isOwned = [Math]::Abs(($process.StartTime.ToUniversalTime() - $expectedStart).TotalSeconds) -lt 3 }
if ($isOwned) {
    & taskkill.exe /PID $processId /T /F *> $null
    Write-Host "Stopped Mantis backend ($processId) and its owned child tree."
} elseif ($null -ne $process) {
    Write-Warning "Did not stop PID $processId because it no longer matches the recorded Mantis process."
}
Remove-Item -LiteralPath $runtimeFile -Force -ErrorAction SilentlyContinue
