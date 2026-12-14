# AiPASS Bridge — Windows toast notification (WinRT built-in, no external modules)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File notify.ps1 "Title" "Body"
# Logs every attempt to <repo>\.system\notify.log so firing can be verified
# even when Windows suppresses the toast (focus assist / quiet hours).
param(
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$Body
)
$ErrorActionPreference = "Stop"
$logDir = Join-Path $PSScriptRoot "..\.system"
$logFile = Join-Path $logDir "notify.log"
try {
    if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $t = [System.Security.SecurityElement]::Escape($Title)
    $b = [System.Security.SecurityElement]::Escape($Body)
    $template = @"
<toast duration="long">
  <visual>
    <binding template="ToastGeneric">
      <text>$t</text>
      <text>$b</text>
    </binding>
  </visual>
</toast>
"@
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml($template)
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("AiPASS Bridge")
    $notifier.Show($xml)
    Add-Content -Path $logFile -Value ("{0}`tOK`t{1}`t{2}" -f (Get-Date -Format "s"), $Title, $Body) -Encoding UTF8
    exit 0
}
catch {
    try {
        if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
        Add-Content -Path $logFile -Value ("{0}`tFAIL`t{1}`t{2}" -f (Get-Date -Format "s"), $Title, $_.Exception.Message) -Encoding UTF8
    } catch { }
    exit 1
}