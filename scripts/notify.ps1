# AiPASS Bridge — desktop notification: popup window (primary) + WinRT toast (fallback)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File notify.ps1 "Title" "Body" ["ActionPath"]
# Popup: dark card, bottom-right, topmost, auto-closes after 10s; click opens ActionPath folder.
# Logs each attempt to <repo>\.system\notify.log (OK-popup / OK-toast / FAIL).
param(
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$Body,
    [string]$ActionPath = ""
)
$ErrorActionPreference = "Stop"
$logDir = Join-Path $PSScriptRoot "..\.system"
$logFile = Join-Path $logDir "notify.log"

function Write-Log([string]$status) {
    try {
        if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
        Add-Content -Path $logFile -Value ("{0}`t{1}`t{2}`t{3}" -f (Get-Date -Format "s"), $status, $Title, $Body) -Encoding UTF8
    } catch { }
}

function Show-Toast([string]$t, [string]$b) {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $et = [System.Security.SecurityElement]::Escape($t)
    $eb = [System.Security.SecurityElement]::Escape($b)
    $template = @"
<toast duration="long">
  <visual>
    <binding template="ToastGeneric">
      <text>$et</text>
      <text>$eb</text>
    </binding>
  </visual>
</toast>
"@
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml($template)
    $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("AiPASS Bridge")
    $notifier.Show($xml)
}

function Show-Popup([string]$t, [string]$b, [string]$act) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $w = 420; $h = 150; $m = 20
    $form = New-Object System.Windows.Forms.Form
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
    $form.TopMost = $true
    $form.ShowInTaskbar = $false
    $form.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
    $form.Location = New-Object System.Drawing.Point(($wa.Right - $w - $m), ($wa.Bottom - $h - $m))
    $form.ClientSize = New-Object System.Drawing.Size($w, $h)
    $form.BackColor = [System.Drawing.Color]::FromArgb(24, 24, 36)

    if ($t.Contains("❌") -or $t.Contains("⛔")) { $accentColor = [System.Drawing.Color]::FromArgb(224, 82, 82) }
    elseif ($t.Contains("🔐")) { $accentColor = [System.Drawing.Color]::FromArgb(235, 186, 66) }
    else { $accentColor = [System.Drawing.Color]::FromArgb(86, 196, 126) }

    $accent = New-Object System.Windows.Forms.Panel
    $accent.Location = New-Object System.Drawing.Point(0, 0)
    $accent.Size = New-Object System.Drawing.Size(5, $h)
    $accent.BackColor = $accentColor

    $lblTitle = New-Object System.Windows.Forms.Label
    $lblTitle.Text = $t
    $lblTitle.Font = New-Object System.Drawing.Font("Leelawadee UI", 11, [System.Drawing.FontStyle]::Bold)
    $lblTitle.ForeColor = [System.Drawing.Color]::White
    $lblTitle.Location = New-Object System.Drawing.Point(16, 12)
    $lblTitle.Size = New-Object System.Drawing.Size(($w - 30), 26)

    $lblBody = New-Object System.Windows.Forms.Label
    $lblBody.Text = $b
    $lblBody.Font = New-Object System.Drawing.Font("Leelawadee UI", 9)
    $lblBody.ForeColor = [System.Drawing.Color]::FromArgb(205, 205, 215)
    $lblBody.Location = New-Object System.Drawing.Point(16, 44)
    $lblBody.Size = New-Object System.Drawing.Size(($w - 30), 62)

    $lblHint = New-Object System.Windows.Forms.Label
    $lblHint.Text = "(คลิกเพื่อเปิดโฟลเดอร์ผล · ปิดอัตโนมัติใน 10 วิ)"
    $lblHint.Font = New-Object System.Drawing.Font("Leelawadee UI", 8)
    $lblHint.ForeColor = [System.Drawing.Color]::FromArgb(130, 130, 145)
    $lblHint.Location = New-Object System.Drawing.Point(16, ($h - 28))
    $lblHint.Size = New-Object System.Drawing.Size(($w - 30), 18)

    $form.Controls.Add($accent)
    $form.Controls.Add($lblTitle)
    $form.Controls.Add($lblBody)
    $form.Controls.Add($lblHint)

    $script:ActPath = $act
    $clickHandler = {
        if ($script:ActPath -and (Test-Path $script:ActPath)) {
            Start-Process $script:ActPath
        }
        $form.Close()
    }
    $form.Add_Click($clickHandler)
    $lblTitle.Add_Click($clickHandler)
    $lblBody.Add_Click($clickHandler)
    $lblHint.Add_Click($clickHandler)
    $accent.Add_Click($clickHandler)

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 10000
    $timer.Add_Tick({ $timer.Stop(); $form.Close() })
    $form.Add_Shown({ $form.Activate() })
    $timer.Start()
    [void]$form.ShowDialog()
    $form.Dispose()
}

try {
    try {
        Show-Popup $Title $Body $ActionPath
        Write-Log "OK-popup"
    } catch {
        Show-Toast $Title $Body
        Write-Log "OK-toast(fallback)"
    }
    exit 0
} catch {
    Write-Log "FAIL"
    exit 1
}