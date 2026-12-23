# Встановлення Pixel Backup для Windows (для поточного користувача, без прав адміністратора).
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$src  = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = Join-Path $env:LOCALAPPDATA 'Programs\Pixel Backup'
Write-Host ''
Write-Host 'Pixel Backup — встановлення' -ForegroundColor Magenta
Write-Host ''

function Find-Python {
    $cands = @()
    foreach ($c in @(@('py', '-3'), @('python'), @('python3'))) {
        try {
            $exe = & $c[0] $c[1..9] -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe -and ($exe -notlike '*WindowsApps*')) { $cands += $exe.Trim() }
        } catch {}
    }
    foreach ($d in (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending)) {
        $p = Join-Path $d.FullName 'python.exe'
        if (Test-Path $p) { $cands += $p }
    }
    return ($cands | Select-Object -First 1)
}

$py = Find-Python
if (-not $py) {
    Write-Host 'Для роботи потрібен Python 3 (безкоштовний).' -ForegroundColor Yellow
    $hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
    if ($hasWinget) {
        $a = Read-Host 'Встановити Python 3.12 зараз через winget? Буде прийнято ліцензію Python. (Y/N)'
        if ($a -match '^[YyТтДд]') {
            winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            $py = Find-Python
        }
    }
    if (-not $py) {
        Write-Host 'Встановіть Python з https://www.python.org/downloads/ (галочка «Add python.exe to PATH») і запустіть «Встановити» ще раз.'
        Start-Process 'https://www.python.org/downloads/windows/'
        exit 1
    }
}
$pyw = Join-Path (Split-Path -Parent $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = $py }
Write-Host "Python: $py"

# якщо програма вже працює — зупиняємо лише помічник і сервер (бекап продовжиться після запуску)
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($dest.ToLower()) -and $_.CommandLine -notlike '*run.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500

Write-Host "Копіюю програму в $dest ..."
New-Item -ItemType Directory -Force -Path $dest | Out-Null
Copy-Item -Path (Join-Path $src '*') -Destination $dest -Recurse -Force

Write-Host 'Встановлюю бібліотеки для превʼю фото (Pillow, HEIC)...'
& $py -m pip install --user --quiet --disable-pip-version-check pillow pillow-heif 2>$null
if ($LASTEXITCODE -ne 0) { Write-Host '  не вдалося — програма працюватиме без превʼю фото.' -ForegroundColor Yellow }

$ws = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'Pixel Backup.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Pixel Backup.lnk')
)
foreach ($t in $targets) {
    $l = $ws.CreateShortcut($t)
    $l.TargetPath = $pyw
    $l.Arguments = '"' + (Join-Path $dest 'PixelBackup.pyw') + '"'
    $l.WorkingDirectory = $dest
    $l.IconLocation = (Join-Path $dest 'icon.ico')
    $l.Description = 'Бекап фото й відео через Google Pixel у Google Фото'
    $l.Save()
}
Write-Host ''
Write-Host 'Готово. Ярлик «Pixel Backup» — на робочому столі й у меню «Пуск».' -ForegroundColor Green
Write-Host 'Якщо Windows запитає, чи дозволити Python доступ до мережі, дозвольте: без цього не працюватиме перегляд із телефона.'
Write-Host 'Далі: підключіть Pixel кабелем і дозвольте налагодження USB на телефоні.'
Start-Process -FilePath $pyw -ArgumentList ('"' + (Join-Path $dest 'PixelBackup.pyw') + '"') -WorkingDirectory $dest
