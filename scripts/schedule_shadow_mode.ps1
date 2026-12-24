# Регистрирует задания Планировщика Windows для теневого режима Predix Weather.
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1 -Remove
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1 -DryRun
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_shadow_mode.ps1 -NoWake
#
# Задачи запускают wscript.exe с .vbs-обёрткой: консольное окно не появляется на экране.
# Путь с пробелами и кириллицей передаётся объектом ScheduledTasks (Register-ScheduledTask).
#
# Пробуждение ПК для своевременной дозаписи eve-выпуска к T-1 18:00 local:
#   Задача PredixWeather-ForecastWake (создаётся, если не передан -NoWake) запускает
#   shadow_prices.vbs с WakeToRun и ежедневными триггерами на UTC-часы 21:00..01:00
#   (в локальном времени ПК это время + смещение пояса; для +05:00 — 02:00..06:00).
#   В эти часы местное время одной из US-станций равно 17:00 — час дозаписи
#   prices.forecast_retry_hour_local; набор из 5 часов покрывает и зимнее, и летнее
#   время (EDT/CDT/MDT/PDT: 17:00 local = 21:00Z..00:00Z; EST/CST/MST/PST: 22:00Z..01:00Z).
#   Отдельная задача используется вместо WakeToRun на PredixWeather-Prices, чтобы
#   не будить ПК каждые 10 минут всю ночь.
#
#   Что нужно от пользователя:
#   - в электропитании Windows разрешить таймеры пробуждения:
#     Панель управления -> Электропитание -> Настройка схемы -> Дополнительные параметры ->
#     Сон -> Разрешить использование таймеров пробуждения = Включить
#     (или: powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1;
#            powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1; powercfg /S SCHEME_CURRENT);
#   - ПК должен быть в режиме сна/гибернации, а НЕ выключен: WakeToRun не запускает
#     компьютер из полного выключения (S5);
#   - сеанс пользователя должен оставаться активным (заблокированный экран — можно):
#     задачи регистрируются в контексте текущего пользователя и при завершении сеанса не идут;
#   - железо/BIOS должно поддерживать пробуждение по таймеру RTC (на части плат — «Resume by Alarm»).
#   Проверка: powercfg /waketimers и Get-ScheduledTaskInfo -TaskName PredixWeather-ForecastWake.
param(
    [switch]$Remove,
    [string]$Prefix = "PredixWeather",
    [switch]$NoWake,
    [switch]$DryRun,
    [string[]]$WakeUtcTimes = @("21:00", "22:00", "23:00", "00:00", "01:00")
)

$root = Split-Path -Parent $PSScriptRoot

function Convert-UtcTimeToLocalTimeOfDay {
    param([Parameter(Mandatory = $true)][string]$UtcHHmm)
    $parts = $UtcHHmm.Split(":")
    if ($parts.Count -ne 2) { throw "bad UTC time: $UtcHHmm (expected HH:mm)" }
    $utc = [DateTime]::SpecifyKind(
        [DateTime]::UtcNow.Date.AddHours([int]$parts[0]).AddMinutes([int]$parts[1]),
        [DateTimeKind]::Utc
    )
    $local = [TimeZoneInfo]::ConvertTimeFromUtc($utc, [TimeZoneInfo]::Local)
    return $local.ToString("HH:mm")
}

$tasks = @(
    @{ Name = "$Prefix-Intraday"; Script = "shadow_intraday.vbs"; Mode = "minute"; Interval = 5 },
    @{ Name = "$Prefix-Prices";   Script = "shadow_prices.vbs";   Mode = "minute"; Interval = 10 },
    @{ Name = "$Prefix-Daily";    Script = "shadow_daily.vbs";    Mode = "daily";  Time = "06:00" }
)

# Задача пробуждения создаётся при обычной регистрации (если не -NoWake) и всегда удаляется при -Remove.
if ($Remove -or -not $NoWake) {
    $wakeLocalTimes = @()
    foreach ($utcTime in $WakeUtcTimes) {
        $wakeLocalTimes += Convert-UtcTimeToLocalTimeOfDay -UtcHHmm $utcTime
    }
    $wakeLocalTimes = @($wakeLocalTimes | Select-Object -Unique)
    $tasks += @{
        Name = "$Prefix-ForecastWake"; Script = "shadow_prices.vbs"; Mode = "wake";
        Times = $wakeLocalTimes; UtcTimes = $WakeUtcTimes
    }
}

foreach ($t in $tasks) {
    if ($Remove) {
        if ($DryRun) {
            Write-Output "would remove: $($t.Name)"
        } else {
            Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false -ErrorAction SilentlyContinue
            Write-Output "removed: $($t.Name)"
        }
        continue
    }
    $scriptPath = Join-Path $root "scripts\$($t.Script)"
    if (-not (Test-Path -LiteralPath $scriptPath)) { throw "script not found: $scriptPath" }
    if ($t.Mode -eq "minute") {
        # Без RepetitionDuration повторение действует бессрочно (Windows 10/11).
        $triggers = @(New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
            -RepetitionInterval (New-TimeSpan -Minutes $t.Interval))
    } elseif ($t.Mode -eq "wake") {
        # Ежедневные триггеры на локальные часы, соответствующие UTC 21:00..01:00.
        $triggers = @()
        foreach ($hm in $t.Times) {
            $triggers += New-ScheduledTaskTrigger -Daily -At $hm
        }
    } else {
        $triggers = @(New-ScheduledTaskTrigger -Daily -At $t.Time)
    }
    if ($t.Mode -eq "wake") {
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun
    } else {
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    }
    if ($DryRun) {
        $times = @($triggers | ForEach-Object {
            if ($_.PSObject.Properties["StartBoundary"] -and $_.StartBoundary) { $_.StartBoundary } else { "repeat" }
        }) -join ", "
        $wakeFlag = if ($t.Mode -eq "wake") { " WakeToRun=True" } else { "" }
        Write-Output "dry-run: $($t.Name) -> wscript.exe `"$scriptPath`" triggers: $times$wakeFlag"
        continue
    }
    $action = New-ScheduledTaskAction -Execute "wscript.exe" `
        -Argument "//B //Nologo `"$scriptPath`"" -WorkingDirectory $root
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $triggers -Settings $settings -Force | Out-Null
    $wakeSuffix = if ($t.Mode -eq "wake") { " (WakeToRun)" } else { "" }
    Write-Output "registered (hidden): $($t.Name) -> wscript.exe `"$scriptPath`"$wakeSuffix"
}
