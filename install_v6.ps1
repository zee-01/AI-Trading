# Upgrade the existing scheduled V5 controller to alternate V5/V6; no database writes or process kills here.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$taskName = 'AI-Trading Auto Resume V2'
$taskPath = '\'
$flag = '.\logs\pause_research.flag'
$launcher = '.\auto_resume_launcher.ps1'
$oldController = '.\continuous_research_v5.ps1'
$newController = '.\continuous_research_v6.ps1'
foreach ($f in @($launcher,$oldController,'.\adaptive_research_v5.py','.\adaptive_research_v6.py','.\test_research_v6.py','.\.venv\Scripts\python.exe')) {
    if (-not (Test-Path $f)) { throw "Missing: $f" }
}
$task = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath
if (-not ($task.Actions | Where-Object { $_.Arguments -match 'auto_resume_launcher\.ps1' })) { throw 'Unexpected task action. No changes made.' }
$original = Get-Content $launcher -Raw
if ($original.Contains('continuous_research_v6.ps1')) { Write-Host 'V6 controller already selected. Check task status.'; return }
if (-not $original.Contains('continuous_research_v5.ps1')) { throw 'Unexpected launcher contents. No changes made.' }
$controller = Get-Content $oldController -Raw
$anchor = '$after = ResearchState'
if (-not $controller.Contains($anchor) -or -not $controller.Contains('adaptive_research_v5.py --research-only') -or -not $controller.Contains('run_continuous_learning.ps1') -or -not $controller.Contains('pause_research.flag')) { throw 'Unexpected V5 controller. No changes made.' }
# Keep the existing daily updater, mutex and V5 error handling. Run V6 only after V5 exits.
$insert = @'
$after = ResearchState
        if (-not (Test-Path ".\logs\pause_research.flag")) {
            Write-Host "`n=== V6 SHORT-HORIZON RESEARCH | $(Get-Date) ==="
            & '.\.venv\Scripts\python.exe' -u adaptive_research_v6.py --trials 5 --minutes 25
            $v6rc = $LASTEXITCODE
            if ($v6rc -ne 0) { Write-Warning "V6 failed ($v6rc); V5 retained." }
        }
'@
$controller = $controller.Replace($anchor,$insert)
$newLauncher = $original.Replace('continuous_research_v5.ps1','continuous_research_v6.ps1')
foreach ($code in @($controller,$newLauncher)) {
    $tokens = $null; $errors = $null
    [System.Management.Automation.Language.Parser]::ParseInput($code,[ref]$tokens,[ref]$errors) | Out-Null
    if ($errors.Count -gt 0) { throw 'PowerShell validation failed. No changes made.' }
}
Write-Host '=== VALIDATING V6 ==='
& '.\.venv\Scripts\python.exe' -m py_compile adaptive_research_v6.py test_research_v6.py
if ($LASTEXITCODE -ne 0) { throw 'V6 compile failed.' }
& '.\.venv\Scripts\python.exe' test_research_v6.py
if ($LASTEXITCODE -ne 0) { throw 'V6 tests failed; V5 unchanged.' }
New-Item -ItemType Directory -Force .\logs | Out-Null
$stamp = Get-Date -Format yyyyMMdd_HHmmss
$backup = ".\logs\launcher_before_v6_$stamp.ps1"
Copy-Item $launcher $backup
$controller | Set-Content $newController -Encoding UTF8
if (Test-Path $flag) { throw 'A pause flag already exists. Resolve prior pause before migration.' }
Write-Host '=== REQUESTING GRACEFUL PAUSE ==='
New-Item -ItemType File $flag | Out-Null
# Stop future scheduled launches; allow current processes to exit on their own.
Disable-ScheduledTask -TaskName $taskName -TaskPath $taskPath | Out-Null
$deadline = (Get-Date).AddMinutes(90)
while ($true) {
    $busy = Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^(python|pythonw|powershell|pwsh)\.exe$' -and
        $_.CommandLine -match 'auto_resume_launcher\.ps1|continuous_research_v[256]\.ps1|adaptive_research_v5\.py|adaptive_research_v6\.py|adaptive_technical_research\.py|continuous_learning\.py|run_continuous_learning\.ps1'
    }
    if (-not $busy) { break }
    if ((Get-Date) -ge $deadline) { throw "Graceful pause timed out. Task disabled, pause flag retained, old launcher unchanged. Backup: $backup" }
    Write-Host 'Existing research finishing safely...'; Start-Sleep -Seconds 30
}
try {
    $newLauncher | Set-Content $launcher -Encoding UTF8
    Remove-Item $flag
    Enable-ScheduledTask -TaskName $taskName -TaskPath $taskPath | Out-Null
    Start-ScheduledTask -TaskName $taskName -TaskPath $taskPath
} catch {
    Write-Warning "Switch failed. Inspect task and pause flag before resuming. Original launcher backup: $backup"
    throw
}
Start-Sleep -Seconds 5
Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath | Select-Object TaskName,State | Format-List
Write-Host "V6 CONTROLLER SELECTED | V5 retained | backup: $backup"
Write-Host 'Check V6 logs/results after the V5 cycle. No trades enabled.'
