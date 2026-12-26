[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$commands = 'Get-Command','Get-Item','Test-Path','New-Item','Join-Path','Start-Process','Push-Location','Pop-Location','Where-Object','Get-FileHash','go.exe'
if (@(Get-Command -All -Name $commands | Where-Object { $_.CommandType -eq 'Alias' }).Count) { throw 'Command name conflict' }
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Select a new, empty destination.' }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw '.NET Framework x64 compiler required.' }
$target = (New-Item -ItemType Directory -Path $OutputDirectory).FullName
$core = Join-Path $target 'MeshCore.exe'
$app = Join-Path $target 'OrcaMesh.exe'
$oldOS, $oldArch, $oldCGO = $env:GOOS, $env:GOARCH, $env:CGO_ENABLED
Push-Location -LiteralPath (Join-Path $PSScriptRoot '..\..')
try {
    $env:GOOS = 'windows'
    $env:GOARCH = 'amd64'
    $env:CGO_ENABLED = '0'
    go.exe test ./distributed
    if ($LASTEXITCODE) { throw 'MeshCore tests failed.' }
    go.exe build -trimpath -buildvcs=false -ldflags="-s -w" -o $core ./distributed
    if ($LASTEXITCODE) { throw 'MeshCore build failed.' }
    & $compiler /nologo /target:winexe /codepage:65001 /optimize+ /reference:System.Windows.Forms.dll /reference:System.Drawing.dll /reference:System.Web.Extensions.dll /out:"$app" clients\windows\OrcaMesh.cs
    if ($LASTEXITCODE) { throw 'Tray build failed.' }
    $check = Start-Process -FilePath $app -WorkingDirectory $target -ArgumentList '--check' -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode -ne 0) { throw 'Tray smoke test failed.' }
    Get-FileHash -Algorithm SHA256 -LiteralPath $core,$app
} finally {
    Pop-Location
    $env:GOOS, $env:GOARCH, $env:CGO_ENABLED = $oldOS, $oldArch, $oldCGO
}
