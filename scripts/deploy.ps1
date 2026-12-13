<#
.SYNOPSIS
    Build and deploy one Tessera stack with SAM (and, for the frontend, upload the app).

.DESCRIPTION
    Services upload their code to the artifacts bucket from the shared stack. Its name contains
    the AWS account ID, so it isn't committed in samconfig.toml: this script reads it from SSM
    (/tessera/<env>/artifacts/bucket-name) and passes it to `sam deploy`.

    The hosted frontend URL (/tessera/<env>/frontend/url, written by the frontend stack) is
    passed to the shared stack as Cognito callback/logout URLs and to the APIs as an allowed
    CORS origin, next to the Vite dev server (http://localhost:5173). Before the frontend
    stack exists, only localhost is passed. So the first time: shared, catalogue, frontend,
    then shared and the services again.

    `frontend` deploys the hosting stack, writes frontend/.env.local from SSM, builds the app
    and uploads it to the site bucket: hashed files under assets/ cached for a year, everything
    else (index.html) "no-cache", so a new deploy shows up without clearing CloudFront's cache.

    Everything else (stack name, region) comes from each folder's samconfig.toml, and
    `sam deploy` still shows the change set and asks before applying it.

.EXAMPLE
    $env:AWS_PROFILE = "tessera-dev"
    .\scripts\deploy.ps1 shared       # infra/shared (only inline code, so no build or bucket needed)
    .\scripts\deploy.ps1 catalogue    # services/catalogue: sam build, then sam deploy
    .\scripts\deploy.ps1 reservation  # services/reservation (after catalogue: reads its URL from SSM)
    .\scripts\deploy.ps1 mock-payment # services/mock-payment (internal: IAM-signed calls only, no CORS)
    .\scripts\deploy.ps1 frontend     # infra/frontend + build and upload the React app
    .\scripts\deploy.ps1 catalogue -SkipBuild   # settings-only change: reuse the last sam build
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("shared", "catalogue", "reservation", "mock-payment", "frontend")]
    [string]$Stack,

    [ValidateSet("dev")]
    [string]$Environment = "dev",

    # Services only: deploy the previous `sam build` output (.aws-sam/build) instead of building
    # again. The unchanged package keeps its fingerprint, so a settings-only change (e.g. CORS
    # origins) doesn't update the function. Refused if src/ or template.yaml changed since.
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
if ($SkipBuild -and $Stack -in @("shared", "frontend")) {
    throw "-SkipBuild only applies to services with a sam build step (e.g. catalogue)."
}
$repo = Split-Path -Parent $PSScriptRoot
$devServer = "http://localhost:5173"

function Invoke-Checked {
    # Run a native command and stop if it fails ($ErrorActionPreference doesn't cover exe exit codes).
    param([string]$Description, [scriptblock]$Command)
    Write-Host "==> $Description" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$Description failed (exit code $LASTEXITCODE)" }
}

function Get-OptionalParameter {
    # SSM parameter value, or $null if it doesn't exist. `get-parameters` (plural) lists missing
    # names instead of failing, so nothing is written to stderr.
    param([string]$Name)
    $value = aws ssm get-parameters --names $Name --query "Parameters[0].Value" --output text
    if ($LASTEXITCODE -ne 0) { throw "Reading SSM parameter $Name failed" }
    if (-not $value -or $value -eq "None") { return $null }
    return $value
}

function Get-SiteOrigins {
    # Browser origins of the app: the dev server, plus the hosted site once it is deployed.
    $origins = @($devServer)
    $site = Get-OptionalParameter "/tessera/$Environment/frontend/url"
    if ($site) { $origins += $site } else { Write-Host "    (frontend not deployed yet: localhost only)" }
    return $origins
}

Invoke-Checked "Checking AWS identity" { aws sts get-caller-identity --query Arn --output text }

if ($Stack -eq "shared") {
    $origins = Get-SiteOrigins
    # --parameter-overrides replaces samconfig's list entirely, so Env is passed again.
    $overrides = @(
        "Env=$Environment"
        "CallbackUrls=$(($origins | ForEach-Object { "$_/auth/callback" }) -join ',')"
        "LogoutUrls=$(($origins | ForEach-Object { "$_/" }) -join ',')"
    )
    Push-Location (Join-Path $repo "infra\shared")
    try { Invoke-Checked "sam deploy (shared)" { sam deploy --parameter-overrides @overrides } }
    finally { Pop-Location }
    return
}

if ($Stack -eq "frontend") {
    Push-Location (Join-Path $repo "infra\frontend")
    try { Invoke-Checked "sam deploy (frontend hosting)" { sam deploy } }
    finally { Pop-Location }

    $bucket = Get-OptionalParameter "/tessera/$Environment/frontend/bucket-name"
    if (-not $bucket) { throw "Site bucket parameter not found: did the frontend stack deploy?" }

    & (Join-Path $repo "scripts\frontend-env.ps1") -Environment $Environment
    $dist = Join-Path $repo "frontend\dist"
    Push-Location (Join-Path $repo "frontend")
    try { Invoke-Checked "npm run build" { npm run build } }
    finally { Pop-Location }

    # Content types are set explicitly: on Windows the AWS CLI guesses them from the registry,
    # which can say text/plain for .js, and browsers refuse module scripts served like that.
    $year = "public, max-age=31536000, immutable" # file names contain a content hash
    $types = [ordered]@{
        "*.js"   = "text/javascript"
        "*.css"  = "text/css"
        "*.html" = "text/html; charset=utf-8"
        "*.svg"  = "image/svg+xml"
        "*.woff2" = "font/woff2"
        "*.woff" = "font/woff"
    }
    foreach ($entry in $types.GetEnumerator()) {
        Invoke-Checked "upload assets/$($entry.Key)" {
            aws s3 sync "$dist\assets" "s3://$bucket/assets" --exclude "*" --include $entry.Key `
                --content-type $entry.Value --cache-control $year --only-show-errors
        }
        Invoke-Checked "upload $($entry.Key) outside assets/" {
            aws s3 sync $dist "s3://$bucket" --exclude "*" --include $entry.Key --exclude "assets/*" `
                --content-type $entry.Value --cache-control "no-cache" --only-show-errors
        }
    }
    # Any other file type with the CLI's guessed content type, then remove files from older
    # builds that aren't in this one.
    $otherTypes = @($types.Keys | ForEach-Object { "--exclude"; $_ })
    Invoke-Checked "upload other files in assets/" {
        aws s3 sync "$dist\assets" "s3://$bucket/assets" @otherTypes --cache-control $year --only-show-errors
    }
    Invoke-Checked "upload other files outside assets/" {
        aws s3 sync $dist "s3://$bucket" @otherTypes --exclude "assets/*" --cache-control "no-cache" `
            --only-show-errors
    }
    Invoke-Checked "delete files from older builds" {
        aws s3 sync $dist "s3://$bucket" --delete --only-show-errors
    }
    $site = Get-OptionalParameter "/tessera/$Environment/frontend/url"
    Write-Host "Frontend live at $site" -ForegroundColor Green
    Write-Host "(First deploy? Redeploy shared, catalogue and reservation so sign-in and API calls accept this URL.)"
    return
}

$bucket = aws ssm get-parameter --name "/tessera/$Environment/artifacts/bucket-name" `
    --query Parameter.Value --output text
if ($LASTEXITCODE -ne 0 -or -not $bucket) {
    throw "Artifacts bucket parameter not found: deploy the shared stack first (.\scripts\deploy.ps1 shared)"
}

$overrides = @("Env=$Environment")
if ($Stack -in @("catalogue", "reservation")) {
    $overrides += "AllowedOrigins=$((Get-SiteOrigins) -join ',')"
}

$service = Join-Path $repo "services\$Stack"
if ($SkipBuild) {
    # Refuse to deploy code older than the source: compare the last build with every source file.
    $built = Join-Path $service ".aws-sam\build\template.yaml"
    if (-not (Test-Path $built)) { throw "No previous build for ${Stack}: run without -SkipBuild." }
    $builtAt = (Get-Item $built).LastWriteTime
    $newer = @(Get-ChildItem -Recurse -File (Join-Path $service "src")) + @(Get-Item (Join-Path $service "template.yaml")) |
        Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.LastWriteTime -gt $builtAt }
    if ($newer) {
        throw "Changed since the last build ($($newer[0].Name) and $($newer.Count - 1) more): run without -SkipBuild."
    }
    Write-Host "==> Reusing the build from $builtAt" -ForegroundColor Cyan
}

Push-Location $service
try {
    if (-not $SkipBuild) { Invoke-Checked "sam build ($Stack; Docker must be running)" { sam build } }
    Invoke-Checked "sam deploy ($Stack -> s3://$bucket)" {
        sam deploy --s3-bucket $bucket --parameter-overrides @overrides
    }
}
finally { Pop-Location }
