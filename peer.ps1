# Invoked in a temporary Windows Orca terminal. Never echo links or CLI output.
$ErrorActionPreference = 'Stop'
$web = New-Object Net.WebClient
$web.Proxy = $null
$web.Encoding = [Text.Encoding]::UTF8
$orca = if ($env:ORCA_CLI_COMMAND) { $env:ORCA_CLI_COMMAND } else { 'orca' }
Remove-Item Env:ORCA_ENVIRONMENT,Env:ORCA_PAIRING_CODE -ErrorAction SilentlyContinue
try {
    $p = $web.DownloadString($requestUrl) | ConvertFrom-Json
    $self = (& $orca status --json | ConvertFrom-Json).result.runtime.runtimeId
    if (!$self -or $self -ne $p.runtime) { throw 'Wrong runtime' }
    $out = @{}
    if ($p.action -eq 'issue') {
        $out.code = (& $orca pair --address $p.ip --json | ConvertFrom-Json).result.pairingUrl
    } else {
        $list = & $orca environment list --json | ConvertFrom-Json
        if (!$list.ok -or $null -eq $list.result.environments) { throw 'List failed' }
        $rows = @($list.result.environments)
        if ($p.action -eq 'add') {
            if ($rows | Where-Object { $_.name -eq $p.name -or $_.installationId -eq $p.target }) {
                throw 'Already registered'
            }
            $code = $web.DownloadString($p.link)
            $out.added = (& $orca environment add --name $p.name --pairing-code $code --json |
                ConvertFrom-Json).ok
        } elseif ($p.action -eq 'scan') {
            $out.rows = @()
            foreach ($r in $rows) {
                if (!$r) { continue }
                $v = $null
                if ($p.targets -contains $r.installationId -or $p.names -contains $r.name) {
                    $v = (& $orca status --environment $r.id --json | ConvertFrom-Json).result.runtime
                }
                $out.rows += @{name=$r.name; installation=$r.installationId; runtime=$v.runtimeId;
                    ok=($v.reachable -and $v.connectionState -eq 'connected');
                    urls=@($r.endpoints | ForEach-Object { $_.endpoint })}
            }
        } else { throw 'Invalid action' }
    }
} catch {
    $out = @{failed=$true}
}
[void]$web.UploadString($responseUrl, ($out | ConvertTo-Json -Compress -Depth 5))
