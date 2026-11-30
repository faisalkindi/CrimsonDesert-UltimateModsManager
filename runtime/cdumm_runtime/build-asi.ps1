# Release build of the plugin, renamed to CdummRuntime.asi in dist\, with its size and sha256.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
cargo build --release --offline
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
New-Item -ItemType Directory -Force dist | Out-Null
Copy-Item -LiteralPath target\release\cdumm_runtime.dll -Destination dist\CdummRuntime.asi -Force
$f = Get-Item dist\CdummRuntime.asi
$h = (Get-FileHash -Algorithm SHA256 -LiteralPath $f.FullName).Hash.ToLower()
"{0}  {1} bytes  sha256 {2}" -f $f.FullName, $f.Length, $h
