Set-Location $PSScriptRoot
$ErrorActionPreference = "Continue"

New-Item -ItemType Directory -Force logs | Out-Null

$log = ".\logs\auto_resume_$(Get-Date -Format 'yyyyMMdd_HHmmss').log"

"Started: $(Get-Date)" | Out-File $log

& powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File ".\continuous_research_v6.ps1" 2>&1 |
    Out-File $log -Append

$rc = $LASTEXITCODE

"Finished: $(Get-Date) | Exit code: $rc" |
    Out-File $log -Append

exit $rc


