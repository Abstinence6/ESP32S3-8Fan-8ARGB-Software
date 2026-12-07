$ErrorActionPreference = 'Stop'
$scripts = $input | Out-String | ConvertFrom-Json
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$expectedUser = $identity.Name
$bare = $identity.Name.Split('\')[-1]
$target = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'FanARGBControl\SensorHelper'
$exe = Join-Path $target 'SensorHelper.exe'
$taskFixture = [pscustomobject]@{
    TaskPath = '\'; TaskName = 'FanARGB Sensor Helper'; State = 'Ready'
    Actions = @([pscustomobject]@{Execute = $exe; Arguments = ''; WorkingDirectory = $target})
    Principal = [pscustomobject]@{UserId = $bare; LogonType = 'Interactive'; RunLevel = 'Highest'}
    Settings = [pscustomobject]@{MultipleInstances = 'IgnoreNew'}
    Triggers = @([pscustomobject]@{UserId = $bare; CimClass = @{CimClassName = 'MSFT_TaskLogonTrigger'}})
}

function Get-ScheduledTask { $taskFixture }
function Test-Path { param($LiteralPath, $PathType) $LiteralPath -eq $exe }
function Stop-ScheduledTask { throw 'Unexpected task operation' }
function Start-ScheduledTask { throw 'Unexpected task operation' }
function Register-ScheduledTask { throw 'Unexpected task operation' }
function Unregister-ScheduledTask { throw 'Unexpected task operation' }
function Remove-Item { throw 'Unexpected file operation' }

$status = [scriptblock]::Create($scripts.status)
$guard = [scriptblock]::Create($scripts.guard)
function Check-Ownership($label, $owned) {
    $actual = & $status
    $expected = if ($owned) {'Ready'} else {'mismatch'}
    if ($actual -cne $expected) { throw "$label status: expected $expected, got $actual" }
    $accepted = $true
    try { & $guard } catch {
        if ($_.Exception.Message -cne 'Existing helper task does not match this user and installation') { throw }
        $accepted = $false
    }
    if ($accepted -ne $owned) { throw "$label elevated guard: expected accepted=$owned, got $accepted" }
}

# A nonlocal runner may have an ambiguous bare account. Do not claim it owns that alias.
try { $bareSid = [Security.Principal.NTAccount]::new($bare).Translate([Security.Principal.SecurityIdentifier]).Value }
catch { $bareSid = $null }
Check-Ownership 'bare principal and trigger' ($bareSid -eq $identity.User.Value)
$taskFixture.Principal.UserId = $identity.Name
$taskFixture.Triggers[0].UserId = $identity.User.Value
Check-Ownership 'qualified principal and SID trigger' $true
$taskFixture.Principal.UserId = 'S-1-5-18'
Check-Ownership 'foreign principal SID' $false
$taskFixture.Principal.UserId = $identity.User.Value
$taskFixture.Triggers[0].UserId = 'NT AUTHORITY\SYSTEM'
Check-Ownership 'foreign trigger account' $false
$taskFixture.Triggers[0].UserId = [guid]::NewGuid().ToString('N')
Check-Ownership 'unresolved trigger' $false
$taskFixture.Triggers[0].UserId = ''
Check-Ownership 'empty trigger' $false
$taskFixture.Triggers[0].UserId = $identity.Name
$taskFixture.Actions[0].Arguments = '--foreign'
Check-Ownership 'foreign arguments with matching identities' $false
$taskFixture.Actions[0].Arguments = ''
$taskFixture.Principal.RunLevel = 'Limited'
Check-Ownership 'wrong run level with matching identities' $false
$taskFixture.Principal.RunLevel = 'Highest'

$rejected = $false
try { & ([scriptblock]::Create($scripts.remove)) } catch {
    if (!$_.Exception.Message.StartsWith('UAC')) { throw }
    $rejected = $true
}
if (!$rejected) { throw 'Different elevation identity was not rejected' }
'Helper task ownership cases passed with stub Task Scheduler.'