# Runs every check of this project and prints a PASS/FAIL table. Usage: scripts\verify.ps1 [-Quick]
param([switch]$Quick)
$flags = @(); if ($Quick) { $flags += '--quick' }
$python = if (Get-Command python -ErrorAction SilentlyContinue) { 'python' } else { 'py' }
& $python (Join-Path $PSScriptRoot 'verify.py') @flags
exit $LASTEXITCODE
