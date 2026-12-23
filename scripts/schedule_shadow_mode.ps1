# Регистрирует задания Планировщика Windows для теневого режима Predix Weather.
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1 -Remove
# Задачи запускают wscript.exe с .vbs-обёрткой: консольное окно не появляется на экране.
# Путь с пробелами и кириллицей передаётся объектом ScheduledTasks (Register-ScheduledTask).
param([switch]$Remove, [string]$Prefix = "PredixWeather")

$root = Split-Path -Parent $PSScriptRoot
$tasks = @(
    @{ Name = "$Prefix-Intraday"; Script = "shadow_intraday.vbs"; Mode = "minute"; Interval = 5 },
    @{ Name = "$Prefix-Prices";   Script = "shadow_prices.vbs";   Mode = "minute"; Interval = 10 },
    @{ Name = "$Prefix-Daily";    Script = "shadow_daily.vbs";    Mode = "daily";  Time = "06:00" }
)

foreach ($t in $tasks) {
    if ($Remove) {
        Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false -ErrorAction SilentlyContinue
        Write-Output "removed: $($t.Name)"
        continue
    }
    $scriptPath = Join-Path $root "scripts\$($t.Script)"
    if (-not (Test-Path -LiteralPath $scriptPath)) { throw "script not found: $scriptPath" }
    $action = New-ScheduledTaskAction -Execute "wscript.exe" `
        -Argument "//B //Nologo `"$scriptPath`"" -WorkingDirectory $root
    if ($t.Mode -eq "minute") {
        # Без RepetitionDuration повторение действует бессрочно (Windows 10/11).
        $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
            -RepetitionInterval (New-TimeSpan -Minutes $t.Interval)
    } else {
        $trigger = New-ScheduledTaskTrigger -Daily -At $t.Time
    }
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Output "registered (hidden): $($t.Name) -> wscript.exe `"$scriptPath`""
}
