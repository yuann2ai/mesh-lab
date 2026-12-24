# Per-user installation. No Orca settings, firewall rules, or scheduled tasks.
$ErrorActionPreference = 'Stop'
$w = New-Object Net.WebClient
$w.Proxy = $null
$w.Encoding = [Text.Encoding]::UTF8
$mode = '__ACTION__'
$result = @{ok=$false;phase='preflight'}
try {
    $root = Join-Path $env:LOCALAPPDATA 'OrcaMesh'
    $shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'Orca Mesh.lnk'
    $exe = Join-Path $root 'OrcaMesh.exe'
    $config = Join-Path $root 'desktop.conf'
    if (!(Test-Path -LiteralPath $config) -and (Test-Path -LiteralPath (Join-Path $root 'desktop.json'))) {
        $config = Join-Path $root 'desktop.json'
    }
    $orca = (Get-Command orca.exe).Source
    $commands = 'Select-Object','New-Object','ConvertFrom-Json','ConvertTo-Json','Get-FileHash','Get-Command','Get-Process','Test-Path','Start-Process','New-Item','Join-Path','Where-Object','Out-Null','ForEach-Object','Add-Member'
    if (@(Get-Command -All -Name $commands | Where-Object {$_.CommandType -eq 'Alias'}).Count -gt 0) {throw 'alias'}
    $sha = [Security.Cryptography.SHA256]::Create()
    function Get-OrcaMeshDigest([string]$Text) {
        [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text))).Replace('-','').ToLowerInvariant()
    }
    $local=(& $orca worktree ps --limit 1 --json | ConvertFrom-Json).result.installationId
    $result.pinned = ((Get-OrcaMeshDigest $local) -eq '__ORIGIN__')
    $result.user = ([Security.Principal.WindowsIdentity]::GetCurrent().Name.Split('\')[-1] -eq $env:USERNAME -and $HOME -eq $env:USERPROFILE)
    $result.orca = [bool](& $orca status --json | ConvertFrom-Json).result.runtime.reachable
    $envs = (& $orca environment list --json | ConvertFrom-Json).result.environments
    $result.count = @($envs).Count
    $result.folder = Test-Path -LiteralPath $root
    $result.shortcut = Test-Path -LiteralPath $shortcut
    $result.before = @(Get-Process -Name OrcaMesh -ErrorAction SilentlyContinue).Count
    if (!$result.pinned -or !$result.user -or !$result.orca) {throw 'profile'}
    $cfg = $w.DownloadString('__CONFIG_URL__') | ConvertFrom-Json
    if ($mode -eq 'inspect' -or $mode -eq 'install') {
        $result.phase='check'
        if ($result.folder -or $result.shortcut -or $result.before -ne 0) {throw 'exists'}
        if ($result.count -ne $cfg.baseline.Count) {throw 'review names'}
        $ids = @($envs | ForEach-Object { Get-OrcaMeshDigest $_.installationId })
        foreach($key in $cfg.baseline){if($ids -notcontains $key){throw 'baseline'}}
        $result.baseline=$true
    }
    if ($mode -eq 'install') {
        $result.phase='package'
        $payload=$w.DownloadData('__BINARY__')
        if ([BitConverter]::ToString($sha.ComputeHash($payload)).Replace('-','') -ne '__DIGEST__'){throw 'hash'}
        New-Item -ItemType Directory -Path $root | Out-Null
        $cfg | Add-Member -NotePropertyName orca -NotePropertyValue $orca
        [IO.File]::WriteAllText($config,($cfg | ConvertTo-Json -Depth 4),[Text.UTF8Encoding]::new($false))
        [IO.File]::WriteAllBytes($exe,$payload)
        if ((Get-FileHash -LiteralPath $exe).Hash -ne '__DIGEST__'){throw 'copy'}
        $result.verified=$true
        $result.saved=([IO.File]::ReadAllText($config)|ConvertFrom-Json).fingerprint -eq '__ORIGIN__'
        if(!$result.saved){throw 'settings'}
    }
    if ($mode -eq 'login') {
        $result.phase='login'
        if((Test-Path -LiteralPath $shortcut) -or (Get-FileHash -LiteralPath $exe).Hash -ne '__DIGEST__'){throw 'conflict'}
        if(([IO.File]::ReadAllText($config)|ConvertFrom-Json).fingerprint -ne '__ORIGIN__'){throw 'configuration'}
        $ws=New-Object -ComObject WScript.Shell
        $lnk=$ws.CreateShortcut($shortcut)
        $lnk.TargetPath=$exe
        $lnk.WorkingDirectory=$root
        $lnk.Description='Orca Mesh desktop companion'
        $lnk.Save()
    }
    if ($mode -eq 'check' -or $mode -eq 'login') {
        $result.phase='verify'
        $ws=New-Object -ComObject WScript.Shell
        $lnk=$ws.CreateShortcut($shortcut)
        $result.startup=((Test-Path -LiteralPath $shortcut) -and $lnk.TargetPath -eq $exe -and $lnk.WorkingDirectory -eq $root)
        $result.verified=((Get-FileHash -LiteralPath $exe).Hash -eq '__DIGEST__')
        $result.running=@(Get-Process -Name OrcaMesh -ErrorAction SilentlyContinue|Where-Object {$_.Path -eq $exe}).Count
        $result.saved=([IO.File]::ReadAllText($config)|ConvertFrom-Json).fingerprint -eq '__ORIGIN__'
        $result.preserved=((& $orca environment list --json|ConvertFrom-Json).result.environments.Count -eq $result.count)
        if (!$result.startup -or !$result.verified -or !$result.saved -or !$result.preserved){throw 'verification'}
        if ($mode -eq 'check' -and $result.running -ne 1){throw 'not running'}
    }
    $result.phase='done'
    $result.ok=$true
} catch {
    $result.line=$_.InvocationInfo.ScriptLineNumber
    $result.reason=$_.Exception.GetType().Name
}
Write-Output ('OrcaMeshResult ' + ($result | ConvertTo-Json -Compress))
