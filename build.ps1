param(
    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string]$Version = '1.0.0',
    [string]$Python = (Join-Path $PSScriptRoot '.venv\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$Python = (Resolve-Path -LiteralPath $Python).Path
$iscc = @(
    (Join-Path ([Environment]::GetEnvironmentVariable('ProgramFiles(x86)')) 'Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $iscc) {
    throw 'Inno Setup 6 (ISCC.exe) was not found.'
}

$dist = Join-Path $root "dist\$Version"
$work = Join-Path $root "build\$Version"
if (Test-Path -LiteralPath $dist) {
    throw "Output already exists: $dist"
}
New-Item -ItemType Directory -Path $dist, $work -Force | Out-Null

$data = Join-Path $work 'demo-data'
$publicAssets = @(
    'my_icon.ico',
    'kkt\base.csv',
    'printer_images\demo-print.png',
    'scanner_images\demo-datamatrix.png',
    'scanner_images\demo-ean13.png',
    'scanner_images\demo-pdf417.png',
    'scanner_images\demo-qr.png',
    'warranty\example.ini'
)
foreach ($asset in $publicAssets) {
    $destination = Join-Path $data $asset
    New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $root "device_hub_core\data\$asset") -Destination $destination
}
$icon = Join-Path $data 'my_icon.ico'
$portable = Join-Path $dist 'portable'
$common = @('--noconfirm', '--windowed', '--icon', $icon, '--distpath', $portable, '--specpath', $work)

$hubArgs = @(
    '--onedir', '--contents-directory', 'device_hub_core', '--name', 'MultiToolHubEngineers',
    '--workpath', (Join-Path $work 'hub'),
    '--add-data', "$data;data",
    '--add-data', "$(Join-Path $root 'device_hub_core\templates');templates",
    '--collect-submodules', 'pystray',
    (Join-Path $root 'main.py')
)
& $Python -m PyInstaller @common @hubArgs
if ($LASTEXITCODE -ne 0) { throw 'MultiTool Hub build failed.' }

$connectArgs = @(
    '--onefile', '--name', 'EngineersConnect', '--workpath', (Join-Path $work 'connect'),
    '--add-data', "$icon;.", (Join-Path $root 'connect_app\main.py')
)
& $Python -m PyInstaller @common @connectArgs
if ($LASTEXITCODE -ne 0) { throw 'Connect build failed.' }

Copy-Item -LiteralPath (Join-Path $root 'README.md') -Destination $portable
Copy-Item -LiteralPath (Join-Path $root 'connect_app\README.md') -Destination (Join-Path $portable 'README_Connect.md')
& $iscc "/DEngineersVersion=$Version" "/DBundleDir=$portable" "/DReleaseDir=$dist" (Join-Path $root 'installer.iss')
if ($LASTEXITCODE -ne 0) { throw 'Installer build failed.' }
