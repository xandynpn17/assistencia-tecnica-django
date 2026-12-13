Set-Location -LiteralPath $PSScriptRoot
& (Join-Path $PSScriptRoot "run_local.ps1") *>> (Join-Path $PSScriptRoot "codex_run_local_launcher.log")
