$ErrorActionPreference = "Stop"
$runtimeFile = Join-Path $env:TEMP "mantis-runtime.json"
if (-not (Test-Path $runtimeFile)) { Write-Host "No Mantis startup session was recorded. No process was stopped."; exit 0 }
$runtime = Get-Content -LiteralPath $runtimeFile -Raw | ConvertFrom-Json
foreach ($property in @("backend_pid", "frontend_pid")) {
    $processId = [int]$runtime.$property
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    $prefix = if ($property -eq "backend_pid") { "backend" } else { "frontend" }
    $expectedPath = [string]$runtime."${prefix}_path"
    $expectedStart = [DateTime]::Parse([string]$runtime."${prefix}_start_time").ToUniversalTime()
    $isOwned = $null -ne $process -and $process.Path -eq $expectedPath
    if ($isOwned) {
        $actualStart = $process.StartTime.ToUniversalTime()
        $isOwned = [Math]::Abs(($actualStart - $expectedStart).TotalSeconds) -lt 3
    }
    if ($isOwned) { Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue; Write-Host "Stopped Mantis $property ($processId)." }
    elseif ($null -ne $process) { Write-Warning "Did not stop PID $processId because it no longer matches the recorded Mantis process." }
}
Remove-Item -LiteralPath $runtimeFile -Force -ErrorAction SilentlyContinue
