$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root
$mutex = New-Object System.Threading.Mutex($false, 'Local\AITradingAdaptiveV2')
$locked = $false
try {
    $locked = $mutex.WaitOne(0)
    if (-not $locked) { throw 'V2 is already running.' }
    $names = @('AI-Trading Autonomous Research','AI-Trading Continuous Learning')
    $tasks = Get-ScheduledTask | Where-Object { $_.TaskName -in $names }
    if ($tasks | Where-Object { $_.State -eq 'Running' }) { throw 'Existing task is running. Stop or finish it first.' }
    $tasks | Disable-ScheduledTask | Out-Null
    New-Item -ItemType Directory -Force logs | Out-Null
    $nextRetry = [datetime]::MinValue
    $cycle = 0
    function ResearchState {
        $p = '.\results\adaptive_research\summary.json'
        if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json).counts | ConvertTo-Json -Compress }
        return 'EMPTY'
    }
    while ($true) {
        $cycle++
        Write-Host "`n=== ADAPTIVE RESEARCH CYCLE $cycle | $(Get-Date) ==="
        $ny = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::Now,'Eastern Standard Time')
        $day = $ny.ToString('yyyy-MM-dd')
        $marker = ".\logs\learning_$day.done"
        if ($ny.DayOfWeek -notin @('Saturday','Sunday') -and $ny.Hour -ge 17 -and -not (Test-Path $marker) -and (Get-Date) -ge $nextRetry) {
            & powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File '.\run_continuous_learning.ps1'
            if ($LASTEXITCODE -eq 0) { Get-Date | Set-Content $marker }
            else { Write-Warning 'Daily update failed; retry after 15 minutes.'; $nextRetry = (Get-Date).AddMinutes(15) }
        }
        $before = ResearchState
        & '.\.venv\Scripts\python.exe' -u adaptive_research.py --trials 10 --minutes 30
        $rc = $LASTEXITCODE
        $after = ResearchState
        if ($rc -ne 0) { Write-Warning "Research failed ($rc). Retrying in 60 seconds."; Start-Sleep 60 }
        elseif ($before -eq $after) { Write-Host 'No new results. Retrying in 15 minutes.'; Start-Sleep 900 }
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
