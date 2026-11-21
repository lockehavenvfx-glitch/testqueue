# Creates (or overwrites) "Test Queue.lnk" on the current user's Desktop.
# Points at scripts\launch_testqueue.cmd with the repo root as working directory.
# Idempotent; needs no admin rights.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\create_shortcut.ps1

$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$target = Join-Path $repoRoot 'scripts\launch_testqueue.cmd'
if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
    throw "Launcher not found: $target"
}

$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop 'Test Queue.lnk'

$shell = New-Object -ComObject WScript.Shell
try {
    $lnk = $shell.CreateShortcut($lnkPath)
    $lnk.TargetPath = $target
    $lnk.Arguments = ''
    $lnk.WorkingDirectory = $repoRoot
    $lnk.Description = 'Start the shared test queue (Pueue daemon, gpu/cpu lanes) and show live status'
    $lnk.IconLocation = "$env:SystemRoot\System32\cmd.exe,0"
    $lnk.WindowStyle = 1
    $lnk.Save()
}
finally {
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
}

Write-Output $lnkPath
