<#
.SYNOPSIS
    Adds or removes the silent DayPulse Desktop Task Widget shortcut in shell:startup.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action enable
    powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action disable
    powershell -ExecutionPolicy Bypass -File .\setup_startup.ps1 -Action status
#>
param(
    [ValidateSet("enable", "disable", "status")]
    [string]$Action = "enable"
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EntryPyw = Join-Path $ProjectDir "app.pyw"
$StartupDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
$ShortcutPath = Join-Path $StartupDir "DayPulse.lnk"
$IconPath = Join-Path $ProjectDir "data\daypulse.ico"

$RunRegPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RunRegName = "DayPulse"

function Resolve-PythonW {
    $localBin = Join-Path $env:LOCALAPPDATA "Python\bin\pythonw.exe"
    if (Test-Path $localBin) { return $localBin }

    $candidates = Get-Command pythonw.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and ($_.Source -notmatch "WindowsApps") }
    if ($candidates) { return $candidates[0].Source }

    throw "Could not locate pythonw.exe outside WindowsApps. Install Python 3.10+ from python.org."
}

switch ($Action) {
    "status" {
        $regVal = (Get-ItemProperty -Path $RunRegPath -Name $RunRegName -ErrorAction SilentlyContinue).$RunRegName
        if ($regVal) {
            Write-Host "ENABLED (fast Run key): $regVal" -ForegroundColor Green
        } elseif (Test-Path $ShortcutPath) {
            Write-Host "ENABLED (Startup folder - delayed): $ShortcutPath" -ForegroundColor Yellow
        } else {
            Write-Host "DISABLED: Not registered for Windows startup" -ForegroundColor Yellow
        }
    }
    "disable" {
        if ((Get-ItemProperty -Path $RunRegPath -Name $RunRegName -ErrorAction SilentlyContinue).$RunRegName) {
            Remove-ItemProperty -Path $RunRegPath -Name $RunRegName -ErrorAction SilentlyContinue
            Write-Host "Removed HKCU Run startup entry." -ForegroundColor Green
        }
        if (Test-Path $ShortcutPath) {
            Remove-Item -Path $ShortcutPath -Force
            Write-Host "Removed startup shortcut: $ShortcutPath" -ForegroundColor Green
        }
    }
    "enable" {
        $PythonW = Resolve-PythonW
        $Cmd = "`"$PythonW`" `"$EntryPyw`""
        New-ItemProperty -Path $RunRegPath -Name $RunRegName -Value $Cmd -PropertyType String -Force | Out-Null
        if (Test-Path $ShortcutPath) {
            Remove-Item -Path $ShortcutPath -Force
        }
        Write-Host "Enabled fast silent Windows startup!" -ForegroundColor Green
        Write-Host "Run key: $RunRegPath\$RunRegName"
        Write-Host "Command: $Cmd"
    }
}
