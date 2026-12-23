# Видаляє програму і ярлики. Дані бекапу (список вивантаженого) і ваші фото НЕ видаляються.
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$dest = Join-Path $env:LOCALAPPDATA 'Programs\Pixel Backup'
$data = Join-Path $env:LOCALAPPDATA 'Pixel Backup'
$a = Read-Host 'Видалити програму Pixel Backup? Фото й дані бекапу залишаться. (Y/N)'
if ($a -notmatch '^[YyТтДд]') { exit 0 }
# спершу коректно зупиняємо бекап: незавершена частина зникає з телефона, його екран повертається до звичного режиму
$running = { Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains(($dest + '\run.py').ToLower()) } }
if (& $running) {
    Write-Host 'Зупиняю бекап...'
    try { Invoke-WebRequest -UseBasicParsing -Method Post -Uri 'http://127.0.0.1:8777/api/stop' -Headers @{Origin='http://127.0.0.1:8777'} -ContentType 'application/json' -Body '{}' -TimeoutSec 30 | Out-Null } catch {}
    for ($i = 0; $i -lt 40 -and (& $running); $i++) { Start-Sleep -Milliseconds 500 }
}
# вікно програми (окремий профіль Edge), щоб не лишилось порожнім
Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains(($data + '\window').ToLower()) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($dest.ToLower()) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'Pixel Backup.lnk') -ErrorAction SilentlyContinue
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Pixel Backup.lnk') -ErrorAction SilentlyContinue
Remove-Item $dest -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Програму видалено. Дані бекапу лишились у $data — їх можна видалити вручну, якщо бекап більше не потрібен."
