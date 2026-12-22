[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$OutputFolder)
$ErrorActionPreference="Stop"
$compiler=Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (!(Test-Path -LiteralPath $compiler)) { throw "Microsoft .NET Framework x64 compiler required" }
$folder=[System.IO.Directory]::CreateDirectory($OutputFolder).FullName
$mark=Join-Path $folder Mark.exe
$icon=Join-Path $folder Nexus.ico
$file=Join-Path $folder Nexus.exe
if (Test-Path -LiteralPath $file) { throw "Use a new build folder" }
& $compiler /nologo /codepage:65001 /target:exe /platform:x64 /optimize+ /r:System.Drawing.dll "/out:$mark" (Join-Path $PSScriptRoot Mark.cs)
if ($LASTEXITCODE) { throw "Icon compiler failed" }
& $mark $icon
if ($LASTEXITCODE) { throw "Icon build failed" }
& $compiler /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /r:System.Drawing.dll /r:System.Windows.Forms.dll "/win32icon:$icon" "/out:$file" (Join-Path $PSScriptRoot Nexus.cs)
if ($LASTEXITCODE) { throw "Launcher compiler failed" }
Get-FileHash -Algorithm SHA256 -LiteralPath $file
