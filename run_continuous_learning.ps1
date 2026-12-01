$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root
$logdir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force $logdir | Out-Null
$log = Join-Path $logdir ('continuous_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.log')
if ((Get-ScheduledTask -TaskName 'AI-Trading Autonomous Research' -ErrorAction SilentlyContinue).State -eq 'Running') {
    'Nightly research is already running; daily learning skipped to avoid memory contention.' | Out-File -FilePath $log
    exit 2
}
$record = Get-Content (Join-Path $root 'config\alpaca_dpapi.json') -Raw | ConvertFrom-Json
function Decode($value) {
    $secure = ConvertTo-SecureString $value
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}
try {
    $env:AI_ALPACA_KEY = Decode $record.Key
    $env:AI_ALPACA_SECRET = Decode $record.Secret
    # Keep credentials out of arguments, source, logs and Git.
    $ErrorActionPreference = 'Continue'
    & "$root\.venv\Scripts\python.exe" -u "$root\continuous_learning.py" 2>&1 | Out-File -FilePath $log -Encoding utf8
    $rc = $LASTEXITCODE
} finally {
    Remove-Item Env:AI_ALPACA_KEY,Env:AI_ALPACA_SECRET -ErrorAction SilentlyContinue
}
Write-Host "Continuous learning log: $log"
exit $rc
