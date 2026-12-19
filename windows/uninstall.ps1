# Видаляє програму і ярлики. Дані бекапу (список вивантаженого) і ваші фото НЕ видаляються.
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$dest = Join-Path $env:LOCALAPPDATA 'Programs\Pixel Backup'
$data = Join-Path $env:LOCALAPPDATA 'Pixel Backup'
$a = Read-Host 'Видалити програму Pixel Backup? Фото й дані бекапу залишаться. (Y/N)'
if ($a -notmatch '^[YyТтДд]') { exit 0 }
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -like "*$dest*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'Pixel Backup.lnk') -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Pixel Backup.lnk') -ErrorAction SilentlyContinue
Remove-Item $dest -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Програму видалено. Дані бекапу лишились у $data — їх можна видалити вручну, якщо бекап більше не потрібен."
