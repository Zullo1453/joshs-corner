
param(
    [Parameter(Mandatory=$true)][string]$Root,
    [string]$Checkout = $Root,
    [string]$ManualVerifiedSha
)
$ErrorActionPreference = 'Stop'
$secretFile = Join-Path $Root 'backups/stage9/production-backup.dpapi.json'
$logFolder = Join-Path $Root 'backups/joshs-corner-production-cloud/logs'
New-Item -ItemType Directory -Path $logFolder -Force | Out-Null
$logFile = Join-Path $logFolder 'backup.log'
$utc = [DateTime]::UtcNow.ToString('o')
try {
    $encrypted = Get-Content -LiteralPath $secretFile -Raw | ConvertFrom-Json
    $credentials = @{}
    foreach ($name in @('JC_PRODUCTION_ADMIN_DATABASE_URL','JC_PRODUCTION_OWNER_EMAIL','JC_PRODUCTION_OWNER_PASSWORD')) {
        $secure = ConvertTo-SecureString -String $encrypted.$name
        $credentials[$name] = [System.Net.NetworkCredential]::new('', $secure).Password
    }
    if ($ManualVerifiedSha) { $credentials["JC_MANUAL_VERIFIED_SHA"] = $ManualVerifiedSha }
    $env:JC_BACKUP_PC_ROOT = $Root
    $python = Join-Path $Root '.venv/Scripts/python.exe'
    Push-Location -LiteralPath $Checkout
    try {
        $output = $credentials | ConvertTo-Json -Compress | & $python -m scripts.production_backup 2>$null
        $result = $LASTEXITCODE
    } finally { Pop-Location }
    # Only record generic status. Python writes an atomic health summary.
    if ($result -ne 0) { throw 'Production backup returned a nonzero exit code' }
    Add-Content -LiteralPath $logFile -Value "$utc SUCCESS production backup"
    exit 0
} catch {
    Add-Content -LiteralPath $logFile -Value "$utc FAILED production backup"
    exit 1
}
