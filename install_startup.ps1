# Makes Jarvis start by itself every time you log in to Windows, then starts it now.
# It runs in the background with no window; the popup opens only on Ctrl+Space or "Jarvis".
# To undo: delete Jarvis.lnk from the Startup folder (Win+R, type shell:startup).
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup 'Jarvis.lnk'

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($link)
$s.TargetPath = Join-Path $here '.venv\Scripts\pythonw.exe'
$s.Arguments = 'start_jarvis.pyw'
$s.WorkingDirectory = $here
$s.Description = 'Start Jarvis'
$s.Save()

if (Test-Path $link) { Write-Host "Added: $link" } else { Write-Host "Could not create the shortcut." ; exit 1 }
Start-Process $link
Write-Host 'Jarvis is starting in the background. Press Ctrl+Space or say "Jarvis".'
