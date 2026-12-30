<#
.SYNOPSIS
Check for Python and set up a local model for proofread (Windows).

.DESCRIPTION
Needs Python 3.11 or newer. Runs "proofread setup-models" right from this checkout. The app
itself is the portable proofread.exe, see contrib\windows\README.md. Both use the same
config.json.

.PARAMETER SetupModels
Set up a local model. Asks before it installs, downloads or writes anything.

.PARAMETER Backend
ollama (default), or gguf for llama-server.

.PARAMETER Variant
Size of Gemma 4: e2b (default) or the larger e4b.

.PARAMETER Yes
Answer every question with yes.

.PARAMETER DryRun
Only show what would happen.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -SetupModels -DryRun
#>
[CmdletBinding()]
param(
    [switch]$SetupModels,

    [ValidateSet('ollama', 'gguf')]
    [string]$Backend = 'ollama',

    [ValidateSet('e2b', 'e4b')]
    [string]$Variant = 'e2b',

    [switch]$Yes,

    [switch]$DryRun
)

# Keep this file ASCII-only: Windows PowerShell 5.1 misreads UTF-8 files without a BOM.
$ErrorActionPreference = 'Stop'

function Stop-Install([string]$Message) {
    [Console]::Error.WriteLine("Error: $Message")
    exit 1
}

# Returns the path and version of the interpreter, or $null if it does not run.
# The Microsoft Store "python" placeholder exists on PATH but prints no JSON.
function Get-PythonInfo([string]$Command, [string[]]$Prefix) {
    if (-not (Get-Command $Command -CommandType Application -ErrorAction SilentlyContinue)) { return $null }
    $code = 'import json, sys; print(json.dumps(dict(exe=sys.executable, major=sys.version_info[0], minor=sys.version_info[1])))'
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Command @Prefix -c $code 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $output) { return $null }
        return ($output | Out-String | ConvertFrom-Json)
    } catch {
        return $null
    }
}

$python = $null
$tooOld = $null
foreach ($candidate in @(
        @{ Command = 'python'; Prefix = @() },
        @{ Command = 'py'; Prefix = @('-3') },
        @{ Command = 'python3'; Prefix = @() }
    )) {
    $info = Get-PythonInfo $candidate.Command $candidate.Prefix
    if (-not $info) { continue }
    if ($info.major -eq 3 -and $info.minor -ge 11) {
        $python = $info.exe
        break
    }
    $tooOld = "$($info.major).$($info.minor)"
}
if (-not $python) {
    $found = if ($tooOld) { "found only Python $tooOld" } else { 'Python was not found' }
    Stop-Install @"
Python 3.11 or newer is required, but $found.
Install it with:
  winget install -e --id Python.Python.3.13
or from https://www.python.org/downloads/windows/, then open a new terminal.
"@
}
Write-Host "Python: $python"

if (-not $SetupModels) {
    Write-Host @'

To set up a local model, run this script again with -SetupModels:
  -SetupModels -DryRun                      only shows what would happen
  -SetupModels                              Ollama with gemma4:e2b
  -SetupModels -Backend gguf -Variant e4b   the weights of Gemma 4 E4B for llama-server

The app itself is the portable proofread.exe, see contrib\windows\README.md.
'@
    exit 0
}

$arguments = @('-m', 'proofread', 'setup-models', '--backend', $Backend, '--variant', $Variant)
if ($Yes) { $arguments += '--yes' }
if ($DryRun) { $arguments += '--dry-run' }

$srcDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'src'
$previous = $env:PYTHONPATH
$env:PYTHONPATH = if ($previous) { $srcDir + [IO.Path]::PathSeparator + $previous } else { $srcDir }
# A message on stderr must not end the script, only the exit code counts.
$ErrorActionPreference = 'Continue'
try {
    & $python @arguments
    $code = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previous
}
exit $code
