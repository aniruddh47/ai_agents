param(
    [string]$Database = "mantis",
    [string]$ApplicationUser = "mantis",
    [string]$AdminUser = "postgres",
    [int]$Port = 5432
)

$ErrorActionPreference = "Stop"

$psql = Get-Command psql.exe -ErrorAction SilentlyContinue
if (-not $psql) {
    $postgresRoot = Get-ChildItem -LiteralPath "C:\Program Files\PostgreSQL" -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        Select-Object -First 1
    $candidate = if ($postgresRoot) { Join-Path $postgresRoot.FullName "bin\psql.exe" } else { $null }
    if ($candidate -and (Test-Path -LiteralPath $candidate)) {
        $psql = Get-Item -LiteralPath $candidate
    }
}
if (-not $psql) {
    throw "PostgreSQL client tools were not found. Install PostgreSQL 16 or 17 and reopen PowerShell."
}

$applicationPassword = Read-Host "Enter a new password for the '$ApplicationUser' database user" -AsSecureString
$adminPassword = Read-Host "Enter the '$AdminUser' PostgreSQL administrator password" -AsSecureString

$applicationPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($applicationPassword)
)
$adminPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($adminPassword)
)

$escapedApplicationPassword = $applicationPlain.Replace("'", "''")
$sql = @"
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', '$ApplicationUser', '$escapedApplicationPassword')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$ApplicationUser')\gexec
ALTER ROLE "$ApplicationUser" WITH LOGIN PASSWORD '$escapedApplicationPassword';
SELECT format('CREATE DATABASE %I OWNER %I', '$Database', '$ApplicationUser')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '$Database')\gexec
"@

$env:PGPASSWORD = $adminPlain
try {
    $sql | & $psql.Source --host 127.0.0.1 --port $Port --username $AdminUser --dbname postgres --set ON_ERROR_STOP=1
    if ($LASTEXITCODE -ne 0) {
        throw "PostgreSQL setup failed with exit code $LASTEXITCODE."
    }
} finally {
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    $applicationPlain = $null
    $adminPlain = $null
}

Write-Host "PostgreSQL database '$Database' is ready."
Write-Host "Add MANTIS_DB_PASSWORD=<the application password you entered> to .env."
Write-Host "Tables and indexes are created automatically when Mantis starts."
