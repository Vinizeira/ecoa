<#
.SYNOPSIS
  Copies a release from the source repo (Vinizeira/ecoa) to the releases-only repo the updater reads.
.DESCRIPTION
  Downloads Ecoa-Setup-<version>.exe from the private release, verifies its sha256 against the
  digest GitHub reports for that asset, and creates the same release (tag, notes, asset) in the
  public repo. Uses the logged-in `gh` CLI; no token is stored anywhere.
.EXAMPLE
  .\packaging\publish_public_release.ps1 -Tag v0.1.5
#>
param(
    [Parameter(Mandatory)][string]$Tag,
    [string]$Source = 'Vinizeira/ecoa',
    [string]$Target = 'Vinizeira/ecoa-releases'
)
$ErrorActionPreference = 'Stop'
if ($Tag -notmatch '^v\d+(\.\d+){1,3}$') { throw "Tag must look like v1.2.3 (got '$Tag')." }
$version = $Tag.TrimStart('v')
$asset = "Ecoa-Setup-$version.exe"

$work = Join-Path ([IO.Path]::GetTempPath()) ("ecoa-publish-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $rel = gh release view $Tag -R $Source --json body,assets | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Release $Tag not found in $Source." }
    $meta = $rel.assets | Where-Object { $_.name -eq $asset } | Select-Object -First 1
    if (-not $meta) { throw "Asset $asset not found in $Source $Tag." }
    if ($meta.digest -notmatch '^sha256:([0-9a-f]{64})$') { throw "No sha256 digest reported for $asset." }
    $expected = $Matches[1]

    gh release download $Tag -R $Source -p $asset -D $work
    if ($LASTEXITCODE -ne 0) { throw 'Download failed.' }
    $file = Join-Path $work $asset
    $actual = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLower()
    if ($actual -ne $expected) { throw "sha256 mismatch: expected $expected, got $actual." }
    Write-Host "sha256 OK: $actual" -ForegroundColor Green

    gh release view $Tag -R $Target 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { throw "$Target already has release $Tag; nothing done." }

    $notes = Join-Path $work 'notes.md'
    $body = ($rel.body | Out-String).Trim()
    Set-Content -Path $notes -Value ($body + "`n`n**SHA-256:** ``$actual``") -Encoding utf8
    gh release create $Tag $file -R $Target --title "Ecoa $version" --notes-file $notes
    if ($LASTEXITCODE -ne 0) { throw 'Creating the public release failed.' }
    Write-Host "Published: https://github.com/$Target/releases/tag/$Tag" -ForegroundColor Green
}
finally {
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
