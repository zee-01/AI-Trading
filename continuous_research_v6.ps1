$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root
$mutex = New-Object System.Threading.Mutex($false, 'Local\AITradingAdaptiveV2')
$locked = $false
try {
    $locked = $mutex.WaitOne(0)
    if (-not $locked) { throw 'Research controller is already running.' }
    $names = @('AI-Trading Autonomous Research','AI-Trading Continuous Learning')
    $tasks = Get-ScheduledTask | Where-Object { $_.TaskName -in $names }
    if ($tasks | Where-Object { $_.State -eq 'Running' }) { throw 'Existing task is running. Stop or finish it first.' }
    # STARTUP_PERMISSION_FIX
    if ($tasks | Where-Object { $_.State -ne 'Disabled' }) {
        throw 'Legacy tasks must be disabled before V2 starts.'
    }
    New-Item -ItemType Directory -Force logs | Out-Null
    $nextRetry = [datetime]::MinValue
    $cycle = 0
    function ResearchState {
        $p = '.\results\adaptive_research_v5\summary.json'
        if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json).completed | ConvertTo-Json -Compress }
        return 'EMPTY'
    }
    while (-not (Test-Path ".\logs\pause_research.flag")) {
        $cycle++
        Write-Host "`n=== ADAPTIVE RESEARCH CYCLE $cycle | $(Get-Date) ==="
        $ny = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::Now,'Eastern Standard Time')
        # AUTO_CATCHUP_V3
        $due = $ny.Date

        if ($ny.Hour -lt 17) {
            $due = $due.AddDays(-1)
        }

        while ($due.DayOfWeek -in @('Saturday','Sunday')) {
            $due = $due.AddDays(-1)
        }

        $day = $due.ToString('yyyy-MM-dd')
        $marker = ".\logs\learning_$day.done"

        if (-not (Test-Path $marker) -and (Get-Date) -ge $nextRetry) {
            Write-Host "Checking missed market update: $day"
            & powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File '.\run_continuous_learning.ps1'
            if ($LASTEXITCODE -eq 0) { Get-Date | Set-Content $marker }
            else { Write-Warning 'Daily update failed; retry after 15 minutes.'; $nextRetry = (Get-Date).AddMinutes(15) }
        }
        $before = ResearchState
        & '.\.venv\Scripts\python.exe' -u adaptive_research_v5.py --forward-only

if ($LASTEXITCODE -ne 0) {
    Write-Warning 'V5 forward update failed.'
}

& '.\.venv\Scripts\python.exe' -u adaptive_research_v5.py --research-only --trials 5 --minutes 25
        $rc = $LASTEXITCODE
        $after = ResearchState
        if (-not (Test-Path ".\logs\pause_research.flag")) {
            Write-Host "`n=== V6 SHORT-HORIZON RESEARCH | $(Get-Date) ==="
            & '.\.venv\Scripts\python.exe' -u adaptive_research_v6.py --trials 5 --minutes 25
            $v6rc = $LASTEXITCODE
            if ($v6rc -ne 0) { Write-Warning "V6 failed ($v6rc); V5 retained." }
        }
        if ($rc -ne 0) { Write-Warning "Research failed ($rc). Retrying in 60 seconds."; Start-Sleep 60 }
        elseif ($before -eq $after) { Write-Host 'No new results. Retrying in 15 minutes.'; Start-Sleep 900 }
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}






