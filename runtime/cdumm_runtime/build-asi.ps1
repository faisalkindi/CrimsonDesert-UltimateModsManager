# Release build of the plugin, renamed to CdummRuntime.asi in dist\, with its size and sha256.
# The git commit is compiled in (CDUMM_RUNTIME_GIT_COMMIT, read with option_env!) and logged by the
# plugin at every start, so a runtime.log names the source it came from. "-dirty" marks a build
# made with uncommitted changes under runtime\cdumm_runtime.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$commit = 'unknown'
try {
    $c = (& git rev-parse --short=12 HEAD 2>$null)
    if ($LASTEXITCODE -eq 0 -and $c) {
        $commit = $c.Trim()
        $dirty = (& git status --porcelain -- . 2>$null)
        if ($dirty) { $commit = "$commit-dirty" }
    }
} catch {
    $commit = 'unknown'
}
$env:CDUMM_RUNTIME_GIT_COMMIT = $commit
cargo build --release --offline
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { 'target' }
New-Item -ItemType Directory -Force dist | Out-Null
Copy-Item -LiteralPath (Join-Path $target 'release\cdumm_runtime.dll') -Destination dist\CdummRuntime.asi -Force
$f = Get-Item dist\CdummRuntime.asi
$h = (Get-FileHash -Algorithm SHA256 -LiteralPath $f.FullName).Hash.ToLower()
"{0}  {1} bytes  sha256 {2}  git {3}" -f $f.FullName, $f.Length, $h, $commit
