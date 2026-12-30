$ErrorActionPreference="Stop"
$target=Join-Path $PSScriptRoot "target"
New-Item -ItemType Directory -Force -Path $target | Out-Null
foreach($pkg in "microsoft.windows.sdk.cpp.x64","microsoft.windows.sdk.cpp"){
    $v="10.0.26100.3916"
    $file=Join-Path $target "$pkg.zip"
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/$pkg/$v/$pkg.$v.nupkg" -OutFile $file
    Expand-Archive -LiteralPath $file -DestinationPath (Join-Path $target $pkg) -Force
}
