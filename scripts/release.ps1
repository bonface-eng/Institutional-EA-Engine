[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [string] $Version,

  [string] $Notes,

  [switch] $Android,

  [string] $AndroidApkPath,

  [switch] $DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$CompanionManifest = "companion/package.json"
$RootLockfile = "package-lock.json"
$ReleaseHelper = Join-Path $RepoRoot "scripts/release-helpers.js"
$MobileManifest = "apps/mobile/package.json"
$MobileAppConfig = "apps/mobile/app.json"
$MobileVersionSource = "apps/mobile/src/version.ts"
$Tag = "v$Version"
$VersionFiles = @($CompanionManifest, $RootLockfile)

function Invoke-CheckedCommand {
  param(
    [Parameter(Mandatory = $true)][string] $Command,
    [Parameter(Mandatory = $true)][string[]] $Arguments,
    [Parameter(Mandatory = $true)][string] $FailureMessage
  )

  & $Command @Arguments
  if ($LASTEXITCODE -ne 0) {
    throw $FailureMessage
  }
}

function Read-JsonFile {
  param([Parameter(Mandatory = $true)][string] $RelativePath)
  $path = Join-Path $RepoRoot $RelativePath
  if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
    throw "Required version file is missing: $RelativePath"
  }
  try {
    return Get-Content -LiteralPath $path -Raw | ConvertFrom-Json -ErrorAction Stop
  } catch {
    throw "Could not parse $RelativePath as JSON: $($_.Exception.Message)"
  }
}

function Set-JsonStringField {
  param(
    [Parameter(Mandatory = $true)][string] $RelativePath,
    [Parameter(Mandatory = $true)][string] $FieldName,
    [Parameter(Mandatory = $true)][string] $Value
  )
  $path = Join-Path $RepoRoot $RelativePath
  $null = Read-JsonFile -RelativePath $RelativePath
  $bytes = [System.IO.File]::ReadAllBytes($path)
  $hasUtf8Bom = $bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF
  $readEncoding = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList $false
  $writeEncoding = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList ([bool]$hasUtf8Bom)
  $text = [System.IO.File]::ReadAllText($path, $readEncoding)
  $pattern = '(?m)^([ \t]*"' + [regex]::Escape($FieldName) + '"[ \t]*:[ \t]*)"[^"\r\n]*"([ \t]*,?[ \t]*)(\r?)$'
  $matches = [regex]::Matches($text, $pattern)
  if ($matches.Count -ne 1) {
    throw "Expected one JSON string field '$FieldName' in $RelativePath; found $($matches.Count)."
  }
  $replacement = '$1"' + $Value + '"$2$3'
  $updated = [regex]::Replace($text, $pattern, $replacement, 1)
  [System.IO.File]::WriteAllText($path, $updated, $writeEncoding)
}

function Get-WorkspaceLockVersion {
  param(
    [Parameter(Mandatory = $true)][string] $RelativePath,
    [Parameter(Mandatory = $true)][string] $Workspace,
    [Parameter(Mandatory = $true)][string] $ExpectedName
  )
  $result = & node $ReleaseHelper "read-workspace-version" (Join-Path $RepoRoot $RelativePath) $Workspace $ExpectedName
  if ($LASTEXITCODE -ne 0) {
    throw "Could not read workspace '$Workspace' from $RelativePath."
  }
  return ([string]$result).Trim()
}

function Set-WorkspaceLockVersion {
  param(
    [Parameter(Mandatory = $true)][string] $RelativePath,
    [Parameter(Mandatory = $true)][string] $Workspace,
    [Parameter(Mandatory = $true)][string] $ExpectedName,
    [Parameter(Mandatory = $true)][string] $NewVersion
  )
  Invoke-CheckedCommand -Command "node" -Arguments @($ReleaseHelper, "set-workspace-version", (Join-Path $RepoRoot $RelativePath), $Workspace, $ExpectedName, $NewVersion) -FailureMessage "Could not update workspace '$Workspace' version in $RelativePath."
}

function ConvertTo-Version {
  param([Parameter(Mandatory = $true)][string] $Value)
  if ($Value -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$') {
    throw "Version '$Value' must use numeric major.minor.patch format, for example 1.3.9."
  }
  try {
    return [version]::Parse($Value)
  } catch {
    throw "Version '$Value' is not a valid numeric major.minor.patch version."
  }
}

function Get-AndroidVersionCode {
  param([Parameter(Mandatory = $true)][version] $ParsedVersion)
  if ($ParsedVersion.Major -gt 99 -or $ParsedVersion.Minor -gt 999 -or $ParsedVersion.Build -gt 999) {
    throw "Version $ParsedVersion cannot be represented by the Android versionCode scheme."
  }
  $code = ([long]$ParsedVersion.Major * 1000000) + ([long]$ParsedVersion.Minor * 1000) + [long]$ParsedVersion.Build
  if ($code -gt [int]::MaxValue) {
    throw "Version $ParsedVersion exceeds Android's supported versionCode range."
  }
  return [int]$code
}

function Assert-ReleaseArtifacts {
  param([Parameter(Mandatory = $true)][string] $ExpectedVersion)

  $releaseDir = Join-Path $RepoRoot "companion/release"
  $installerName = "InstitutionalEA-Setup.exe"
  $checksumName = "InstitutionalEA-Setup.exe.sha256"
  $metadataName = "latest.yml"
  $installerPath = Join-Path $releaseDir $installerName
  $checksumPath = Join-Path $releaseDir $checksumName
  $metadataPath = Join-Path $releaseDir $metadataName

  foreach ($path in @($installerPath, $checksumPath, $metadataPath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
      throw "Release verification failed: required artifact is missing: $path"
    }
  }

  $installer = Get-Item -LiteralPath $installerPath
  if ($installer.Length -le 0) {
    throw "Release verification failed: installer is empty: $installerPath"
  }
  $sha256 = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
  $sha512Hex = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA512).Hash
  $sha512Bytes = New-Object byte[] ($sha512Hex.Length / 2)
  for ($i = 0; $i -lt $sha512Bytes.Length; $i++) {
    $sha512Bytes[$i] = [Convert]::ToByte($sha512Hex.Substring($i * 2, 2), 16)
  }
  $sha512 = [Convert]::ToBase64String($sha512Bytes)

  $checksumText = Get-Content -LiteralPath $checksumPath -Raw
  $checksumMatch = [regex]::Match($checksumText, '(?im)^\s*([a-f0-9]{64})\s+InstitutionalEA-Setup\.exe\s*$')
  if (-not $checksumMatch.Success -or $checksumMatch.Groups[1].Value.ToLowerInvariant() -ne $sha256) {
    throw "Release verification failed: $checksumName does not match $installerName."
  }

  $metadata = Get-Content -LiteralPath $metadataPath -Raw
  $metadataVersion = [regex]::Match($metadata, '(?m)^version:\s*([^\r\n]+)\s*$')
  $metadataSize = [regex]::Match($metadata, '(?m)^\s{4}size:\s*(\d+)\s*$')
  $metadataAssetHash = [regex]::Match($metadata, '(?m)^\s{4}sha512:\s*(\S+)\s*$')
  $metadataHash = [regex]::Match($metadata, '(?m)^sha512:\s*(\S+)\s*$')
  $metadataAssetUrl = [regex]::Match($metadata, '(?m)^\s{2}- url:\s*InstitutionalEA-Setup\.exe\s*$')

  if (-not $metadataVersion.Success -or $metadataVersion.Groups[1].Value -ne $ExpectedVersion) {
    throw "Release verification failed: latest.yml version does not match $ExpectedVersion."
  }
  if (-not $metadataSize.Success -or [long]$metadataSize.Groups[1].Value -ne $installer.Length) {
    throw "Release verification failed: latest.yml size does not match $installerName."
  }
  if (-not $metadataAssetHash.Success -or $metadataAssetHash.Groups[1].Value -ne $sha512 -or
      -not $metadataHash.Success -or $metadataHash.Groups[1].Value -ne $sha512) {
    throw "Release verification failed: latest.yml SHA-512 does not match $installerName."
  }
  if (-not $metadataAssetUrl.Success) {
    throw "Release verification failed: latest.yml does not reference the stable installer filename."
  }

  return [pscustomobject]@{
    InstallerPath = $installerPath
    ChecksumPath = $checksumPath
    MetadataPath = $metadataPath
    Size = $installer.Length
    Sha256 = $sha256
  }
}

function Prepare-AndroidArtifact {
  param([Parameter(Mandatory = $true)][string] $SourcePath, [Parameter(Mandatory = $true)][string] $ExpectedVersion)
  $source = (Resolve-Path -LiteralPath $SourcePath -ErrorAction Stop).Path
  $sourceItem = Get-Item -LiteralPath $source
  if ($sourceItem.PSIsContainer -or $sourceItem.Length -le 0) {
    throw "Android APK path must identify a non-empty file: $SourcePath"
  }
  if ([System.IO.Path]::GetExtension($source) -ine ".apk") {
    throw "Android APK path must end in .apk: $SourcePath"
  }

  $sdkRoot = if ($env:ANDROID_SDK_ROOT) { $env:ANDROID_SDK_ROOT } else { $env:ANDROID_HOME }
  if ([string]::IsNullOrWhiteSpace($sdkRoot)) { throw "Set ANDROID_SDK_ROOT or ANDROID_HOME to validate APK metadata and signature." }
  $toolDirs = @(Get-ChildItem -LiteralPath (Join-Path $sdkRoot "build-tools") -Directory | Sort-Object Name -Descending)
  $aapt = $null
  $apksigner = $null
  foreach ($toolDir in $toolDirs) {
    if (-not $aapt -and (Test-Path (Join-Path $toolDir.FullName "aapt.exe"))) { $aapt = Join-Path $toolDir.FullName "aapt.exe" }
    if (-not $apksigner -and (Test-Path (Join-Path $toolDir.FullName "apksigner.bat"))) { $apksigner = Join-Path $toolDir.FullName "apksigner.bat" }
  }
  if (-not $aapt -or -not $apksigner) { throw "Android SDK build-tools must include aapt.exe and apksigner.bat to accept an APK." }
  $badging = & $aapt dump badging $source
  if ($LASTEXITCODE -ne 0) { throw "Could not inspect the supplied APK manifest." }
  $packageLine = [regex]::Match(($badging -join "`n"), "(?m)^package: name='([^']+)' versionCode='([^']+)' versionName='([^']+)'")
  if (-not $packageLine.Success) { throw "Could not read APK application ID, versionName, or versionCode." }
  $expectedCode = Get-AndroidVersionCode (ConvertTo-Version $ExpectedVersion)
  if ($packageLine.Groups[1].Value -ne "com.institutionalea.monitor") { throw "APK package ID does not match com.institutionalea.monitor." }
  if ($packageLine.Groups[2].Value -ne [string]$expectedCode -or $packageLine.Groups[3].Value -ne $ExpectedVersion) {
    throw "APK embedded version metadata does not match requested version $ExpectedVersion ($expectedCode)."
  }
  $signatureOutput = & $apksigner verify --verbose --print-certs $source 2>&1
  if ($LASTEXITCODE -ne 0 -or (($signatureOutput -join "`n") -notmatch "Verifies")) { throw "APK signature verification failed." }
  if (($signatureOutput -join "`n") -match "(?i)CN\s*=\s*Android Debug") { throw "APK is signed with the Android debug certificate; production signing is required." }

  $releaseDir = Join-Path $RepoRoot "companion/release"
  $apkName = "InstitutionalEA-Monitor.apk"
  $apkPath = Join-Path $releaseDir $apkName
  $checksumPath = "$apkPath.sha256"
  New-Item -ItemType Directory -Path $releaseDir -Force | Out-Null
  $sourceHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant()
  Copy-Item -LiteralPath $source -Destination $apkPath -Force
  $item = Get-Item -LiteralPath $apkPath
  if ($item.Length -le 0) { throw "Android APK copy is empty: $apkPath" }
  $sha256 = (Get-FileHash -LiteralPath $apkPath -Algorithm SHA256).Hash.ToLowerInvariant()
  $utf8NoBom = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList $false
  [System.IO.File]::WriteAllText($checksumPath, "$sha256  $apkName`r`n", $utf8NoBom)
  $verifiedHash = (Get-FileHash -LiteralPath $apkPath -Algorithm SHA256).Hash.ToLowerInvariant()
  $checksum = Get-Content -LiteralPath $checksumPath -Raw
  if ($item.Length -ne $sourceItem.Length -or $verifiedHash -ne $sourceHash -or $checksum -notmatch ('(?m)^' + [regex]::Escape($sha256) + '\s+' + [regex]::Escape($apkName) + '\s*$')) {
    throw "Android APK size or SHA-256 verification failed."
  }
  return [pscustomobject]@{ ApkPath = $apkPath; ChecksumPath = $checksumPath; Size = $item.Length; Sha256 = $sha256; PackageId = $packageLine.Groups[1].Value; VersionName = $packageLine.Groups[3].Value; VersionCode = [int]$packageLine.Groups[2].Value }
}

function Write-LandingPageHashLocation {
  $relativePath = "apps/web/src/pages/LandingPage.tsx"
  $path = Join-Path $RepoRoot $relativePath
  if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
    Write-Host "Landing page source was not found; no landing-page update location is available."
    return
  }
  $lines = Get-Content -LiteralPath $path
  $displayLine = 0
  $metadataLine = 0
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($displayLine -eq 0 -and $lines[$i] -match 'sha256\?:\s*string') {
      $displayLine = $i + 1
    }
    if ($metadataLine -eq 0 -and $lines[$i] -match 'setRelease\(\{') {
      $metadataLine = $i + 1
    }
  }
  if ($displayLine -gt 0) {
    Write-Host "Landing page SHA-256 display field: ${relativePath}:$displayLine"
  }
  if ($metadataLine -gt 0) {
    Write-Host "Landing page release metadata mapping (populate ReleaseInfo.sha256 here): ${relativePath}:$metadataLine"
  }
}

function Restore-VersionFiles {
  param([Parameter(Mandatory = $true)][hashtable] $OriginalBytes)
  foreach ($relativePath in $OriginalBytes.Keys) {
    [System.IO.File]::WriteAllBytes((Join-Path $RepoRoot $relativePath), $OriginalBytes[$relativePath])
  }
}

$OriginalBytes = @{}
$VersionFilesChanged = $false
$VersionFilesRestored = $false
$VersionCommitCreated = $false
$ReleaseArtifacts = $null
$AndroidArtifact = $null

Push-Location $RepoRoot
try {
  $requestedVersion = ConvertTo-Version $Version
  $gh = Get-Command gh -ErrorAction SilentlyContinue
  if (-not $gh) {
    throw "GitHub CLI (gh) is not installed or is not on PATH. Install it and retry."
  }
  $previousErrorAction = $ErrorActionPreference
  try {
    $ErrorActionPreference = "SilentlyContinue"
    & gh auth status *> $null
    $ghAuthExitCode = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $previousErrorAction
  }
  if ($ghAuthExitCode -ne 0) {
    throw "GitHub CLI authentication check failed. Run 'gh auth login' and confirm github.com is reachable, then retry."
  }

  $gitRootOutput = (& git rev-parse --show-toplevel 2>$null)
  if ($LASTEXITCODE -ne 0) {
    throw "Run this script from within the Institutional EA Git repository."
  }
  $gitRoot = [System.IO.Path]::GetFullPath(([string]$gitRootOutput).Trim()).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
  $expectedRoot = [System.IO.Path]::GetFullPath($RepoRoot).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
  if (-not [string]::Equals($gitRoot, $expectedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Run this script from within the Institutional EA Git repository."
  }
  if (-not (Test-Path -LiteralPath $ReleaseHelper -PathType Leaf)) {
    throw "Required release helper is missing: $ReleaseHelper"
  }
  $status = @(& git status --porcelain --untracked-files=all)
  if ($LASTEXITCODE -ne 0) {
    throw "Could not read Git working-tree status."
  }
  if ($status.Count -gt 0) {
    throw "Git working tree must be clean before release. Commit or remove changes and retry."
  }

  $branch = (& git branch --show-current).Trim()
  if ($LASTEXITCODE -ne 0 -or $branch -ne "main") {
    throw "Release must run from branch main; current branch is '$branch'."
  }
  Invoke-CheckedCommand -Command "git" -Arguments @("fetch", "origin") -FailureMessage "Could not fetch origin/main. Check network access and retry."
  $head = (& git rev-parse HEAD).Trim()
  $originMain = (& git rev-parse origin/main).Trim()
  if ($LASTEXITCODE -ne 0 -or $head -ne $originMain) {
    throw "Branch main must exactly match origin/main before release. Pull or push pending commits, then retry."
  }

  $companion = Read-JsonFile $CompanionManifest
  $currentVersion = ConvertTo-Version ([string]$companion.version)
  $androidPrepared = $false
  if ($Android -and $requestedVersion -eq $currentVersion) {
    $canonical = Read-JsonFile "release-version.json"
    $mobilePackage = Read-JsonFile $MobileManifest
    $mobileApp = Read-JsonFile $MobileAppConfig
    $newVersionCode = Get-AndroidVersionCode $requestedVersion
    $gradlePath = Join-Path $RepoRoot "apps/mobile/android/app/build.gradle"
    $gradleText = if (Test-Path -LiteralPath $gradlePath -PathType Leaf) { Get-Content -LiteralPath $gradlePath -Raw } else { "" }
    $mobileVersionText = Get-Content -LiteralPath (Join-Path $RepoRoot $MobileVersionSource) -Raw
    $namePattern = 'versionName\s+["'']' + [regex]::Escape($Version) + '["'']'
    $sourceVersionPattern = 'MOBILE_APP_VERSION\s*=\s*["'']' + [regex]::Escape($Version) + '["'']'
    if ([string]$canonical.version -ne $Version -or [string]$mobilePackage.version -ne $Version -or
        [string]$mobileApp.expo.version -ne $Version -or [int]$mobileApp.expo.android.versionCode -ne $newVersionCode -or
        ($gradleText -and ($gradleText -notmatch ('versionCode\s+' + $newVersionCode + '\b') -or $gradleText -notmatch $namePattern)) -or
        $mobileVersionText -notmatch $sourceVersionPattern) {
      throw "Android release metadata must be prepared and committed before compilation; run scripts/prepare_android_release.py --version $Version first."
    }
    $androidPrepared = $true
    $VersionFiles = @()
  }
  if ($requestedVersion -le $currentVersion -and -not $androidPrepared) {
    throw "Requested version $Version must be higher than companion/package.json version $($companion.version)."
  }
  $newVersionCode = $null
  if ($Android) {
    if ([string]::IsNullOrWhiteSpace($AndroidApkPath)) {
      throw "With -Android, provide the user-built APK using -AndroidApkPath. The release script does not call EAS or download build artifacts."
    }
    if (-not (Test-Path -LiteralPath $AndroidApkPath -PathType Leaf)) {
      throw "The user-provided Android APK was not found: $AndroidApkPath"
    }
    $mobilePackage = Read-JsonFile $MobileManifest
    $mobileApp = Read-JsonFile $MobileAppConfig
    if ([string]$mobilePackage.version -ne [string]$mobileApp.expo.version) {
      throw "Android release version mismatch: apps/mobile/package.json and app.json must match before release."
    }
    if (-not $androidPrepared -and $requestedVersion -le (ConvertTo-Version ([string]$mobilePackage.version))) {
      throw "With -Android, requested version $Version must also exceed the mobile version $($mobilePackage.version)."
    }
    $newVersionCode = Get-AndroidVersionCode $requestedVersion
    if (-not $androidPrepared -and $newVersionCode -le [int]$mobileApp.expo.android.versionCode) {
      throw "Computed Android versionCode $newVersionCode must be higher than the current versionCode $($mobileApp.expo.android.versionCode)."
    }
    if (-not $androidPrepared) {
      throw "Android version metadata must be prepared before APK compilation. Run scripts/prepare_android_release.py --version $Version, commit the prepared files, then build and release the APK."
    }
  }

  $localTag = @(& git tag --list $Tag)
  if ($LASTEXITCODE -ne 0 -or $localTag.Count -gt 0) {
    throw "Tag $Tag already exists locally or Git could not inspect local tags."
  }
  $remoteTag = @(& git ls-remote --tags origin "refs/tags/$Tag" "refs/tags/$Tag^{}")
  if ($LASTEXITCODE -ne 0) {
    throw "Could not check origin for tag $Tag. Check network access and retry."
  }
  if ($remoteTag.Count -gt 0) {
    throw "Tag $Tag already exists on origin."
  }

  $companionLockVersion = Get-WorkspaceLockVersion -RelativePath $RootLockfile -Workspace "companion" -ExpectedName ([string]$companion.name)
  if ($companionLockVersion -ne [string]$companion.version) {
    throw "Root package-lock.json companion workspace version does not match companion/package.json."
  }
  if ($Android) {
    $mobileLockVersion = Get-WorkspaceLockVersion -RelativePath $RootLockfile -Workspace "apps/mobile" -ExpectedName ([string]$mobilePackage.name)
    if ($mobileLockVersion -ne [string]$mobilePackage.version) {
      throw "Root package-lock.json mobile workspace version does not match apps/mobile/package.json."
    }
  }

  if (-not $androidPrepared) {
    foreach ($relativePath in $VersionFiles) {
      $OriginalBytes[$relativePath] = [System.IO.File]::ReadAllBytes((Join-Path $RepoRoot $relativePath))
    }
    $VersionFilesChanged = $true

    Set-JsonStringField -RelativePath $CompanionManifest -FieldName "version" -Value $Version
    Set-WorkspaceLockVersion -RelativePath $RootLockfile -Workspace "companion" -ExpectedName ([string]$companion.name) -NewVersion $Version
  }

  $scripts = $companion.scripts
  if ($scripts.lint) {
    Invoke-CheckedCommand -Command "npm" -Arguments @("run", "lint", "--workspace=companion") -FailureMessage "Companion lint failed. Release stopped."
  } else {
    Write-Host "No lint script is configured for the companion; skipping lint."
  }
  Invoke-CheckedCommand -Command "npm" -Arguments @("test", "--workspace=companion") -FailureMessage "Companion tests failed. Release stopped."
  Invoke-CheckedCommand -Command "npm" -Arguments @("run", "package:win", "--workspace=companion") -FailureMessage "Windows companion package build failed. Release stopped."

  $ReleaseArtifacts = Assert-ReleaseArtifacts -ExpectedVersion $Version
  if ($Android) { $AndroidArtifact = Prepare-AndroidArtifact -SourcePath $AndroidApkPath -ExpectedVersion $Version }
  $trackedChanges = @(& git diff --name-only)
  if ($LASTEXITCODE -ne 0) {
    throw "Could not inspect tracked changes after the build."
  }
  $untrackedChanges = @(& git ls-files --others --exclude-standard)
  if ($LASTEXITCODE -ne 0) {
    throw "Could not inspect untracked changes after the build."
  }
  $unexpectedChanges = @(@($trackedChanges + $untrackedChanges) | Where-Object { $_ -notin $VersionFiles })
  if ($unexpectedChanges.Count -gt 0) {
    throw "Build created unexpected working-tree changes: $($unexpectedChanges -join ', ')"
  }

  Write-Host ""
  Write-Host "Verified Windows installer: $($ReleaseArtifacts.InstallerPath)"
  Write-Host "Installer size: $($ReleaseArtifacts.Size) bytes"
  Write-Host "SHA-256: $($ReleaseArtifacts.Sha256)"
  if ($AndroidArtifact) {
    Write-Host "Verified Android APK: $($AndroidArtifact.ApkPath)"
    Write-Host "Android APK size: $($AndroidArtifact.Size) bytes"
    Write-Host "Android APK SHA-256: $($AndroidArtifact.Sha256)"
  }
  Write-LandingPageHashLocation

  if ($DryRun) {
    Write-Host "DryRun complete: tests, build, and artifact verification passed. No commit, tag, push, or upload was made."
    return
  }

  if (-not $androidPrepared) {
    Invoke-CheckedCommand -Command "git" -Arguments (@("add", "--") + $VersionFiles) -FailureMessage "Could not stage the approved version files."
    $stagedPaths = @(& git diff --cached --name-only)
    if ($LASTEXITCODE -ne 0) {
      throw "Could not verify staged release files."
    }
    $unexpectedPaths = @($stagedPaths | Where-Object { $_ -notin $VersionFiles })
    if ($unexpectedPaths.Count -gt 0) {
      throw "Refusing to commit unexpected files: $($unexpectedPaths -join ', ')"
    }
    Invoke-CheckedCommand -Command "git" -Arguments @("commit", "-m", "chore(release): v$Version") -FailureMessage "Could not commit the version bump."
    $VersionCommitCreated = $true
  } else {
    Write-Host "Android version metadata was prepared before compilation; no version files were changed after the APK build."
  }
  Invoke-CheckedCommand -Command "git" -Arguments @("tag", "-a", $Tag, "-m", "Institutional EA $Tag") -FailureMessage "Version bump committed, but tag $Tag could not be created."

  Write-Host ""
  $commitToPush = (& git rev-parse HEAD).Trim()
  Write-Host "Ready to push: main at $commitToPush and tag $Tag"
  Write-Host "Exactly these release assets will be uploaded (stable filenames):"
  Write-Host "  $($ReleaseArtifacts.InstallerPath)"
  Write-Host "  $($ReleaseArtifacts.ChecksumPath)"
  Write-Host "  $($ReleaseArtifacts.MetadataPath)"
  if ($AndroidArtifact) {
    Write-Host "  $($AndroidArtifact.ApkPath)"
    Write-Host "  $($AndroidArtifact.ChecksumPath)"
  }
  $confirmation = Read-Host "Type PUSH to push main and $Tag and create the GitHub release"
  if ($confirmation -cne "PUSH") {
    Write-Host "No push or upload performed. The local version commit and tag are retained."
    return
  }

  Invoke-CheckedCommand -Command "git" -Arguments @("push", "origin", "main") -FailureMessage "Could not push main. Tag and release were not pushed or created."
  Invoke-CheckedCommand -Command "git" -Arguments @("push", "origin", $Tag) -FailureMessage "main was pushed, but tag $Tag could not be pushed. GitHub release was not created."
  $releaseNotes = if ([string]::IsNullOrWhiteSpace($Notes)) { "Institutional EA Companion $Tag" } else { $Notes }
  $releaseTitle = "Institutional EA Companion $Tag"
  $releaseAssets = @($ReleaseArtifacts.InstallerPath, $ReleaseArtifacts.ChecksumPath, $ReleaseArtifacts.MetadataPath)
  if ($AndroidArtifact) { $releaseAssets += @($AndroidArtifact.ApkPath, $AndroidArtifact.ChecksumPath) }
  $ghArguments = @("release", "create", $Tag, "--verify-tag", "--target", "main", "--title", $releaseTitle, "--notes", $releaseNotes) + $releaseAssets
  Invoke-CheckedCommand -Command "gh" -Arguments $ghArguments -FailureMessage "main and $Tag were pushed, but GitHub release creation failed."
  Write-Host "GitHub release $Tag created with the verified Windows assets$(if ($AndroidArtifact) { ' and Android APK assets' })."
} catch {
  $failureMessage = $_.Exception.Message
  if ($VersionFilesChanged -and ($DryRun -or -not $VersionCommitCreated)) {
    Restore-VersionFiles -OriginalBytes $OriginalBytes
    $VersionFilesRestored = $true
    Write-Host "Restored version files because the release did not reach a committed state."
  }
  throw "Release failed: $failureMessage"
} finally {
  if ($DryRun -and $VersionFilesChanged -and -not $VersionFilesRestored) {
    Restore-VersionFiles -OriginalBytes $OriginalBytes
    Write-Host "Restored version files after dry run."
  }
  Pop-Location
}
