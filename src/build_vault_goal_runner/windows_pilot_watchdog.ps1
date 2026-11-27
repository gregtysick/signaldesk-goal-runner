param(
    [Parameter(Mandatory=$true)][ValidateSet('Install','Remove','Inspect')][string]$Action,
    [Parameter(Mandatory=$true)][string]$Root,
    [string]$Repository,
    [string]$Python,
    [ValidateRange(5,60)][int]$Minutes = 20
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Import-Module Microsoft.PowerShell.Utility -ErrorAction Stop
$Root = [IO.Path]::GetFullPath($Root)
$bindingPath = Join-Path $Root 'binding.json'
if (-not (Test-Path -LiteralPath $bindingPath -PathType Leaf)) { throw 'Pilot binding is absent' }
$binding = Get-Content -LiteralPath $bindingPath -Raw | ConvertFrom-Json
if ($binding.root -cne $Root) { throw 'Root does not match pilot binding' }
$name = 'BuildVault-Pilot-' + $binding.id
if ($binding.id -notmatch '^[a-f0-9]{32}$') { throw 'Invalid binding ID' }
$existing = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
if ($Action -eq 'Inspect') {
    if ($existing) { $existing; Get-ScheduledTaskInfo -TaskPath '\' -TaskName $name; Export-ScheduledTask -TaskPath '\' -TaskName $name }
    return
}
if ($Action -eq 'Remove') {
    if ($existing) {
        # Remove only our bound task after confirming its unique description.
        if ($existing.Description -cne ('Disposable Build Vault pilot ' + $binding.id)) { throw 'Task ownership mismatch' }
        Stop-ScheduledTask -TaskPath '\' -TaskName $name
        Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false
    }
    Write-Output ('Removed ' + $name)
    return
}
if ($existing) { throw 'Task already exists; refusing overwrite' }
if (-not $Repository -or -not $Python) { throw 'Repository and Python are required for Install' }
$Repository = [IO.Path]::GetFullPath($Repository)
$Python = [IO.Path]::GetFullPath($Python)
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python executable missing' }
if (-not (Test-Path -LiteralPath (Join-Path $Repository 'src\build_vault_goal_runner\pilot.py') -PathType Leaf)) { throw 'Pilot source missing' }
$manifest = Get-Content -LiteralPath (Join-Path $Root 'manifest.json') -Raw | ConvertFrom-Json
if ($manifest.scope -ne 'disposable-nonproduction' -or @($manifest.profiles | Where-Object { $_.adapter -notin @('synthetic','codex') }).Count -ne 0) {
    throw 'Only the qualified disposable pilot adapters are supported'
}
if (@($manifest.profiles | Where-Object adapter -eq 'codex').Count -ne 0) {
    $grant = Get-Content -LiteralPath (Join-Path $Root 'dispatch-grant.json') -Raw | ConvertFrom-Json
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if ($grant.manifest_sha256 -cne $binding.manifest_sha256 -or $grant.independent_review -cne 'PASS' -or $grant.subscription_only -ne $true -or $grant.incremental_spend_ceiling -ne 0 -or $grant.expires_at -le $now) {
        throw 'A current scoped subscription-only preflight grant is required'
    }
    foreach ($profile in @($manifest.profiles | Where-Object adapter -eq 'codex')) {
        if ($profile.id -notin $grant.profiles) { throw 'Codex profile is not covered by the preflight grant' }
    }
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$source = (Join-Path $Repository 'src') | ConvertTo-Json -Compress
$rootArg = $Root | ConvertTo-Json -Compress
$code = "import sys,os,uuid;sys.stdout=open(os.path.join($rootArg,'watchdog-'+uuid.uuid4().hex+'.log'),'x',encoding='utf-8',buffering=1);sys.stderr=sys.stdout;sys.path.insert(0,$source);from build_vault_goal_runner.pilot import main;sys.exit(main(['watch','--root',$rootArg,'--interval','1','--max-ticks','100']))"
# Windows command-line escaping for one Python -c argument.
$argument = '-B -c "' + $code.Replace('"','\"') + '"'
$taskAction = New-ScheduledTaskAction -Execute $Python -Argument $argument -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddSeconds(10) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Minutes $Minutes)
$trigger.EndBoundary = (Get-Date).AddMinutes($Minutes).ToString('s')
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes $Minutes) -StartWhenAvailable
$definition = New-ScheduledTask -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings -Description ('Disposable Build Vault pilot ' + $binding.id)
$receipt = Join-Path $Root 'watchdog-before-install.json'
if (Test-Path -LiteralPath $receipt) { throw 'Previous watchdog receipt exists; reconcile before installing' }
@{name=$name;root=$Root;user=$identity;python=$Python;repository=$Repository;expires_local=$trigger.EndBoundary;scope=$manifest.scope;source_sha256=(Get-FileHash -LiteralPath $PSCommandPath).Hash} | ConvertTo-Json | Set-Content -LiteralPath $receipt -Encoding UTF8
Register-ScheduledTask -TaskPath '\' -TaskName $name -InputObject $definition | Out-Null
Export-ScheduledTask -TaskPath '\' -TaskName $name | Set-Content -LiteralPath (Join-Path $Root 'watchdog-task.xml') -Encoding UTF8
Write-Output ('Installed ' + $name)
