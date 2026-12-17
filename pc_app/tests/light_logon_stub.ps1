# Executes generated scripts with in-memory Task Scheduler stubs, never the actual scheduler.
$ErrorActionPreference = 'Stop'
$inputData = ConvertFrom-Json ([Console]::In.ReadToEnd())
$exe = 'C:\Apps\FanARGBLight.exe'
$parent = 'C:\Apps'
$user = 'PC\TestUser'
$sid = 'S-1-5-21-1000'
# On Windows use real account/SID resolution (never real scheduler calls).
if ($env:OS -eq 'Windows_NT') {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $user = $identity.Name
    $sid = $identity.User.Value
}
$name = "FanARGB Light - $sid"

function Check($condition, $message) { if (!$condition) { throw $message } }
function Split-Path([switch]$Parent, $Path) { $script:parent }
function Test-Path($LiteralPath, $PathType) { $LiteralPath -ceq $script:exe -and $PathType -eq 'Leaf' }
function Get-ScheduledTask { $script:fixture }
function New-ScheduledTaskAction($Execute, $Argument, $WorkingDirectory) {
    [pscustomobject]@{ Execute=$Execute; Arguments=$Argument; WorkingDirectory=$WorkingDirectory }
}
function New-ScheduledTaskPrincipal($UserId, $LogonType, $RunLevel) {
    [pscustomobject]@{ UserId=$UserId; LogonType=$LogonType; RunLevel=$RunLevel }
}
function New-ScheduledTaskTrigger([switch]$AtLogOn, $User) {
    Check $AtLogOn 'unexpected trigger'
    [pscustomobject]@{ UserId=$User; CimClass=[pscustomobject]@{ CimClassName='MSFT_TaskLogonTrigger' } }
}
function New-ScheduledTaskSettingsSet([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries,
                                      $ExecutionTimeLimit, $MultipleInstances, [switch]$StartWhenAvailable) {
    [pscustomobject]@{ MultipleInstances=$MultipleInstances }
}
function Register-ScheduledTask($TaskPath, $TaskName, $Action, $Trigger, $Principal, $Settings) {
    Check (!$script:fixture) 'registration replaced existing fixture'
    $script:fixture = [pscustomobject]@{ TaskPath=$TaskPath; TaskName=$TaskName; Actions=@($Action);
        Triggers=@($Trigger); Principal=$Principal; Settings=$Settings; State='Ready' }
    $script:writes += 'register'
}
function Set-ScheduledTask($TaskPath, $TaskName, $Action) {
    Check ($TaskPath -ceq '\' -and $TaskName -ceq $script:name) 'updated wrong task'
    $script:fixture.Actions = @($Action)
    $script:writes += 'set_action'
}
function Enable-ScheduledTask($InputObject) {
    Check ($InputObject -eq $script:fixture) 'enabled wrong task'
    $InputObject.State = 'Ready'
    $script:writes += 'enable'
}
function Start-ScheduledTask { $script:writes += 'start' }
function Unregister-ScheduledTask($InputObject, $Confirm) {
    Check ($InputObject -eq $script:fixture) 'removed wrong task'
    $script:fixture = $null
    $script:writes += 'remove'
}

function Run($mode, $action) {
    $source = $inputData.scripts[$mode].($action)
    # Parse the unmodified production script, then replace only Windows identity acquisition.
    [void][scriptblock]::Create($source)
    $identitySource = '$identity=[Security.Principal.WindowsIdentity]::GetCurrent();$user=$identity.Name;$sid=$identity.User.Value;'
    Check ($source.Contains($identitySource)) 'unexpected Windows identity seam'
    $source = $source.Replace($identitySource, '$user=$script:user;$sid=$script:sid;')
    & ([scriptblock]::Create($source))
}
function MustRefuse($mode, $action, $expected) {
    try { Run $mode $action } catch {
        Check ($_.Exception.Message -like "*$expected*") $_.Exception.Message
        return
    }
    throw "$action unexpectedly accepted"
}

foreach ($old in 0..3) {
    foreach ($new in 0..3) {
        $script:fixture = $null
        $script:writes = @()
        Check ((Run $old status) -eq 'not_configured') 'unexpected initial status'
        Run $old enable
        Check ($script:fixture.Actions[0].Arguments -ceq $inputData.args[$old]) 'wrong initial args'
        Check (($script:writes -join ',') -eq 'register') 'unexpected registration action'
        $script:writes = @()
        foreach ($isDisabled in @($false, $true)) {
            $script:fixture.Actions[0].Arguments = $inputData.args[$old]
            $script:fixture.State = if ($isDisabled) { 'Disabled' } else { 'Ready' }
            $script:writes = @()
            $status = if ($old -ne $new) { 'arguments_changed' } elseif ($isDisabled) { 'disabled' } else { 'Ready' }
            Check ((Run $new status) -ceq $status) "unexpected pre-change status $old->$new"
            if ($old -ne $new -or $isDisabled) { MustRefuse $new test 'is not ready' }
            Check ($script:writes.Count -eq 0) 'status or refused test mutated task'
            Run $new enable
            $expected = @()
            if ($old -ne $new) { $expected += 'set_action' }
            if ($isDisabled) { $expected += 'enable' }
            Check (($script:writes -join ',') -ceq ($expected -join ',')) "unexpected writes $old->$new"
            Check ($script:fixture.Actions[0].Arguments -ceq $inputData.args[$new]) 'wrong reconciled args'
            Check ((Run $new status) -ceq 'Ready') 'unexpected reconciled state'
        }
        $script:writes = @()
        Run $new test
        Run $new remove
        Check (($script:writes -join ',') -ceq 'start,remove') 'unexpected test/remove writes'
    }
}
# Windows may normalize the principal to the unqualified username on readback.
# Test the actual SID resolver on Windows, including foreign/unresolvable names.
if ($env:OS -eq 'Windows_NT') {
    $bare = $user.Split('\')[-1]
    try { $bareSid = [Security.Principal.NTAccount]::new($bare).Translate([Security.Principal.SecurityIdentifier]).Value }
    catch { $bareSid = $null }
    $script:fixture = $null
    Run 0 enable
    $script:fixture.Principal.UserId = $bare
    $script:fixture.Triggers[0].UserId = $user
    $script:fixture.State = 'Disabled'
    $script:writes = @()
    if ($bareSid -eq $sid) {
        Check ((Run 0 status) -ceq 'disabled') 'bare current-user principal was rejected'
        Run 0 enable
        Check ((Run 0 status) -ceq 'Ready') 'bare current-user principal did not enable'
        Check (($script:writes -join ',') -ceq 'enable') 'bare principal did not enable in place'
        $script:fixture.Triggers[0].UserId = $bare
        Check ((Run 0 status) -ceq 'Ready') 'bare current-user trigger was rejected'
        Run 0 remove
    } else {
        Check ((Run 0 status) -ceq 'mismatch') 'ambiguous bare principal was accepted'
        MustRefuse 0 enable 'does not match'
        Check ($script:writes.Count -eq 0) 'mutated ambiguous principal'
    }
}
foreach ($foreign in @('principal', 'principal_sid', 'principal_unknown', 'exe', 'argument', 'trigger', 'directory', 'instances')) {
    $script:fixture = $null
    Run 3 enable
    switch ($foreign) {
        principal { $script:fixture.Principal.RunLevel = 'Highest' }
        principal_sid { $script:fixture.Principal.UserId = 'S-1-5-18' }
        principal_unknown { $script:fixture.Principal.UserId = [guid]::NewGuid().ToString('N') }
        exe { $script:fixture.Actions[0].Execute = 'C:\Foreign\FanARGBLight.exe' }
        argument { $script:fixture.Actions[0].Arguments = '--start-in-tray --openrgb-sdk --unknown' }
        trigger { $script:fixture.Triggers[0].UserId = 'OTHER' }
        directory { $script:fixture.Actions[0].WorkingDirectory = 'C:\Foreign' }
        instances { $script:fixture.Settings.MultipleInstances = 'Parallel' }
    }
    $script:writes = @()
    Check ((Run 3 status) -ceq 'mismatch') "did not detect foreign $foreign"
    MustRefuse 3 enable 'does not match'
    MustRefuse 3 remove 'does not match'
    MustRefuse 3 test 'is not ready'
    Check ($script:writes.Count -eq 0) "mutated foreign $foreign"
}
'Autostart transitions passed with stub Task Scheduler.'
