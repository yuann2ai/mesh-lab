$ErrorActionPreference='Stop'
$web=New-Object Net.WebClient
$web.Proxy=$null
$web.Encoding=[Text.Encoding]::UTF8
$o=if($env:ORCA_CLI_COMMAND){$env:ORCA_CLI_COMMAND}else{'orca'}
Remove-Item Env:ORCA_ENVIRONMENT,Env:ORCA_PAIRING_CODE -ErrorAction SilentlyContinue
function Invoke-OrcaMeshLocal {
 $j=& $o @args --json|ConvertFrom-Json
 if(!$j.ok){throw ('Orca '+$j.error.code)}
 $j.result
}
try {
 $p=$web.DownloadString($requestUrl)|ConvertFrom-Json
 if((Invoke-OrcaMeshLocal status).runtime.runtimeId -ne $p.runtime){throw 'identity'}
 $rows=(Invoke-OrcaMeshLocal environment list).environments
 if($p.action -eq 'registrations'){
  $out=@{rows=@()}
  foreach($r in $rows){
   $out.rows+=@{id=$r.id;name=$r.name;installationId=$r.installationId;hostPlatform=$r.hostPlatform;runtimeId=$r.runtimeId;
     preferredEndpointId=$r.preferredEndpointId;endpoints=@($r.endpoints|Select-Object id,endpoint)}
  }
 }elseif($p.action -eq 'details'){
  $id=$p.id
  $w=Invoke-OrcaMeshLocal worktree ps --environment $id
  $t=$w.worktrees|Where-Object {$_.hostId -eq 'local' -and $_.address -and !$_.isArchived}|Select-Object -First 1
  $out=@{hostPlatform=$t.terminalPlatform;installationId=$w.installationId;runtimeId=(Invoke-OrcaMeshLocal status --environment $id).runtime.runtimeId}
 }elseif($p.action -eq 'forward'){
  $a=@($rows|Where-Object {$_.id -eq $p.id -and $_.installationId -eq $p.installation})
  if($a.Count -ne 1){throw 'registration'}
  $id=$a[0].id
  $w=Invoke-OrcaMeshLocal worktree ps --environment $id
  if($w.installationId -ne $p.installation){throw 'identity'}
  $t=$w.worktrees|Where-Object {$_.address -and $_.hostId -eq 'local' -and !$_.isArchived -and $_.terminalPlatform -eq $p.platform}|Select-Object -First 1
  if(!$t){throw 'workspace'}
  $rt=(Invoke-OrcaMeshLocal status --environment $id).runtime
  if(!$rt.reachable -or $rt.runtimeId -ne $p.expected){throw 'runtime'}
  $h=(Invoke-OrcaMeshLocal terminal create --environment $id --worktree $t.address.worktree --title "Orca mesh introduction" --command $p.cmd).terminal.handle
  if(!$h){throw 'handle'}
  try {$out=@{done=($web.DownloadString($p.ack) -eq 'ok')}}
  finally {$null=Invoke-OrcaMeshLocal terminal close --environment $id --terminal $h}
 }else{throw 'action'}
}catch{$out=@{failed=$true;line=$_.InvocationInfo.ScriptLineNumber;kind=$_.Exception.GetType().Name}}
[void]$web.UploadString($responseUrl,($out|ConvertTo-Json -Depth 6 -Compress))
