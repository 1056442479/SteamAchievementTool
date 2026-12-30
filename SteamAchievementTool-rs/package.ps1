$ErrorActionPreference='Stop'
Push-Location $PSScriptRoot
try {
    & .\cargo-local.cmd test --release --locked -- --nocapture
    if ($LASTEXITCODE) { throw 'Rust tests failed' }
    node ui-test.cjs
    if ($LASTEXITCODE) { throw 'UI tests failed' }
    & .\cargo-local.cmd build --release --locked
    if ($LASTEXITCODE) { throw 'Build failed' }
    New-Item -ItemType Directory -Force dist | Out-Null
    Copy-Item -LiteralPath target\release\steam-achievement-tool.exe -Destination dist -Force
    Copy-Item -LiteralPath README.md -Destination dist -Force
    Compress-Archive -LiteralPath dist\steam-achievement-tool.exe,dist\README.md -DestinationPath Nexus-HUD-Windows-x64.zip -Force
} finally { Pop-Location }
