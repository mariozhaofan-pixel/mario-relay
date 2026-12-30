param(
    [switch]$SkipDownload,
    [ValidatePattern('^\d+\.\d+\.\d+\.\d+$')]
    [string]$WebView2Version = '1.0.4402.50'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$studioRoot = Join-Path $repoRoot 'studio'
$shellRoot = Join-Path $studioRoot 'studio_shell'
$probeRoot = Join-Path $studioRoot 'wgc-probe'
$buildRoot = Join-Path $studioRoot 'build'
$sdkRoot = Join-Path $studioRoot '.cache\webview2'
$packageName = "Microsoft.Web.WebView2.$WebView2Version.nupkg"
$packagePath = Join-Path $sdkRoot $packageName
$compiler = Join-Path $env:windir 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'

if (-not (Test-Path -LiteralPath $compiler)) {
    throw "64-bit .NET Framework C# compiler not found at $compiler"
}
if (-not (Test-Path -LiteralPath $shellRoot) -or -not (Test-Path -LiteralPath $probeRoot)) {
    throw 'studio source directories are missing'
}
$readScript = Join-Path $shellRoot 'ReadChatFields.ps1'
$utf8Strict = New-Object System.Text.UTF8Encoding($false, $true)
try { $readScriptText = $utf8Strict.GetString([System.IO.File]::ReadAllBytes($readScript)) }
catch { throw 'ReadChatFields.ps1 is not valid UTF-8' }
$nonAsciiMarker = -join @([char]0x67E5, [char]0x770B, [char]0x539F, [char]0x56FE)
if ($readScriptText.Contains([char]0xfffd) -or -not $readScriptText.Contains($nonAsciiMarker)) {
    throw 'ReadChatFields.ps1 lost its non-ASCII text encoding'
}

New-Item -ItemType Directory -Force -Path $sdkRoot, $buildRoot | Out-Null
if (-not (Test-Path -LiteralPath $packagePath)) {
    $externalCache = $env:WEBVIEW2_NUGET_DIR
    if ($externalCache) {
        $externalPackage = Join-Path $externalCache $packageName
        if (Test-Path -LiteralPath $externalPackage) { $packagePath = $externalPackage }
    }
}
if (-not (Test-Path -LiteralPath $packagePath)) {
    $nugetCache = Join-Path $env:USERPROFILE ".nuget\packages\microsoft.web.webview2\$WebView2Version"
    $cachedCore = Join-Path $nugetCache 'lib\net462\Microsoft.Web.WebView2.Core.dll'
    if (-not (Test-Path -LiteralPath $cachedCore)) {
        $cachedCore = Join-Path $nugetCache 'lib\net45\Microsoft.Web.WebView2.Core.dll'
    }
    if (Test-Path -LiteralPath $cachedCore) {
        $packagePath = $nugetCache
    } elseif ($SkipDownload) {
        throw "WebView2 $WebView2Version is not available in the local cache"
    } else {
        $uri = "https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/$WebView2Version"
        Write-Host "Downloading the fixed WebView2 SDK $WebView2Version from nuget.org"
        Invoke-WebRequest -Uri $uri -OutFile $packagePath -UseBasicParsing
    }
}

$sdk = $packagePath
if ($packagePath.EndsWith('.nupkg', [StringComparison]::OrdinalIgnoreCase)) {
    $expanded = Join-Path $sdkRoot "Microsoft.Web.WebView2.$WebView2Version"
    $expandedCore = Join-Path $expanded 'lib\net462\Microsoft.Web.WebView2.Core.dll'
    if (-not (Test-Path -LiteralPath $expandedCore)) {
        $expandedCore = Join-Path $expanded 'lib\net45\Microsoft.Web.WebView2.Core.dll'
    }
    if (-not (Test-Path -LiteralPath $expandedCore)) {
        if (Test-Path -LiteralPath $expanded) {
            throw "WebView2 cache is incomplete at $expanded; remove that cache directory manually and retry"
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($packagePath, $expanded)
    }
    $sdk = $expanded
}

$desktopLib = Join-Path $sdk 'lib\net462'
if (-not (Test-Path -LiteralPath $desktopLib)) { $desktopLib = Join-Path $sdk 'lib\net45' }
$core = Join-Path $desktopLib 'Microsoft.Web.WebView2.Core.dll'
$winforms = Join-Path $desktopLib 'Microsoft.Web.WebView2.WinForms.dll'
if (-not (Test-Path -LiteralPath $core) -or -not (Test-Path -LiteralPath $winforms)) {
    throw "WebView2 $WebView2Version does not contain the net462/net45 desktop assemblies"
}

$shellOut = Join-Path $buildRoot 'studio_shell'
$probeOut = Join-Path $buildRoot 'wgc-probe'
New-Item -ItemType Directory -Force -Path $shellOut, $probeOut | Out-Null

$shellArgs = @('/nologo','/optimize+','/target:winexe','/platform:x64','/codepage:65001',
    "/out:$shellOut\MarioStudio.exe", "/reference:System.Windows.Forms.dll",
    "/reference:System.Drawing.dll", "/reference:$core", "/reference:$winforms",
    (Join-Path $shellRoot 'Studio.cs'))
& $compiler @shellArgs
if ($LASTEXITCODE) { throw 'Mario Studio shell build failed' }
$coreOut = Join-Path $shellOut 'Microsoft.Web.WebView2.Core.dll'
$winformsOut = Join-Path $shellOut 'Microsoft.Web.WebView2.WinForms.dll'
Copy-Item -LiteralPath $core -Destination $coreOut -Force
Copy-Item -LiteralPath $winforms -Destination $winformsOut -Force
Copy-Item -LiteralPath $readScript -Destination $shellOut -Force
$loader = Join-Path $sdk 'build\native\x64\WebView2Loader.dll'
if (-not (Test-Path -LiteralPath $loader)) { throw "WebView2Loader.dll is missing from the fixed SDK $WebView2Version" }
Copy-Item -LiteralPath $loader -Destination (Join-Path $shellOut 'WebView2Loader.dll') -Force

$metadata = Join-Path $env:windir 'System32\WinMetadata'
$dynamicRefs = @('/r:System.Runtime.dll','/r:System.Runtime.InteropServices.WindowsRuntime.dll','/r:System.Runtime.WindowsRuntime.dll')
foreach ($name in 'Foundation','Graphics','Storage','System') {
    $dynamicRefs += "/r:$metadata\Windows.$name.winmd"
}
$dynamicArgs = @('/nologo','/codepage:65001','/optimize+','/platform:x64') + $dynamicRefs +
    @("/out:$probeOut\StudioDynamic.exe", (Join-Path $probeRoot 'StudioDynamic.cs'))
& $compiler @dynamicArgs
if ($LASTEXITCODE) { throw 'WGC dynamic capture build failed' }

foreach ($output in $coreOut, $winformsOut, (Join-Path $shellOut 'WebView2Loader.dll')) {
    if (-not (Test-Path -LiteralPath $output)) { throw "Required WebView2 output is missing: $output" }
}

Write-Host "Built MarioStudio.exe and StudioDynamic.exe with WebView2 $WebView2Version"
Write-Host "Outputs are under studio\build and are ignored by git"
