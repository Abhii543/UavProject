#Requires -Version 5.1
. (Join-Path $PSScriptRoot '_sentinel.ps1')
Invoke-Sentinel 'setup' @args
exit $LASTEXITCODE
