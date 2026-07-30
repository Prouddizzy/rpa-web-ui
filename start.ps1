[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONPATH = Join-Path $PSScriptRoot "src"
Set-Location $PSScriptRoot
python -m kydw.cli serve

