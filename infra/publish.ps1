param([string]$EnvironmentName = 'dev', [switch]$SkipMigration)
$ErrorActionPreference = 'Stop'
$env:AZURE_CORE_ENABLE_BROKER_ON_WINDOWS = 'false'
$root = Split-Path $PSScriptRoot -Parent
$environmentPath = Join-Path $root ".azure\$EnvironmentName.json"
$environment = Get-Content -LiteralPath $environmentPath -Raw | ConvertFrom-Json
$apiUri = $null
if (-not [Uri]::TryCreate($environment.apiUrl, [UriKind]::Absolute, [ref]$apiUri) -or
    $apiUri.Scheme -ne 'https' -or -not $apiUri.Host) { throw 'Deployment metadata has no valid HTTPS API URL.' }
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Create backend\.venv and install requirements-dev.txt first.' }
& $python (Join-Path $root 'tools\verify.py') --environment $environmentPath
if ($LASTEXITCODE -ne 0) { throw 'Release verification failed. Nothing will be deployed.' }

function Invoke-CheckedAz {
    param([string[]]$Arguments)
    $result = & az @Arguments --only-show-errors --output json
    if ($LASTEXITCODE -ne 0) { throw "Azure command failed: $($Arguments[0..1] -join ' ')" }
    if ($result) { return ($result -join "`n" | ConvertFrom-Json) }
}
Invoke-CheckedAz @('account', 'set', '--subscription', $environment.subscriptionId) | Out-Null
if (-not $SkipMigration) {
    $ip = (Invoke-RestMethod 'https://api.ipify.org?format=json').ip
    if (-not [Net.IPAddress]::TryParse($ip, [ref]([Net.IPAddress]::None))) { throw 'Could not determine a valid migration client IP.' }
    Invoke-CheckedAz @('sql', 'server', 'firewall-rule', 'create', '--resource-group', $environment.resourceGroup,
        '--server', $environment.sqlServer, '--name', 'WaveAlertLocalBootstrap',
        '--start-ip-address', $ip, '--end-ip-address', $ip) | Out-Null
    try {
        & $python (Join-Path $root 'backend\tools\migrate.py') --environment $environmentPath
        if ($LASTEXITCODE -ne 0) { throw 'SQL migration failed.' }
    } finally {
        Invoke-CheckedAz @('sql', 'server', 'firewall-rule', 'delete', '--resource-group', $environment.resourceGroup,
            '--server', $environment.sqlServer, '--name', 'WaveAlertLocalBootstrap') | Out-Null
    }
}
Push-Location (Join-Path $root 'backend')
try {
    & $python (Join-Path $root 'tools\verify.py') --assert-candidate
    if ($LASTEXITCODE -ne 0) { throw 'Verified candidate changed. Nothing will be published.' }
    & func azure functionapp publish $environment.functionApp --python --build remote
    if ($LASTEXITCODE -ne 0) { throw 'Function deployment failed.' }
} finally { Pop-Location }

Push-Location (Join-Path $root 'portal')
try {
    & $python (Join-Path $root 'tools\verify.py') --assert-candidate
    if ($LASTEXITCODE -ne 0) { throw 'Verified portal candidate changed. Portal will not be published.' }
    $deployment = Invoke-CheckedAz @('staticwebapp', 'secrets', 'list',
        '--name', $environment.portalApp, '--resource-group', $environment.resourceGroup)
    $env:SWA_CLI_DEPLOYMENT_TOKEN = $deployment.properties.apiKey
    & '.\node_modules\.bin\swa.cmd' deploy '.\dist' --env production
    if ($LASTEXITCODE -ne 0) { throw 'Portal deployment failed.' }
} finally {
    Remove-Item Env:\SWA_CLI_DEPLOYMENT_TOKEN -ErrorAction SilentlyContinue
    Pop-Location
}
Invoke-RestMethod "$($environment.apiUrl)/api/health/live" | ConvertTo-Json
Write-Output "Portal: $($environment.portalUrl)"
