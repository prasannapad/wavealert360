param(
    [Parameter(Mandatory = $true)][string]$SubscriptionId,
    [Parameter(Mandatory = $true)][string]$TenantId,
    [string]$Location = 'westus2',
    [string]$SqlLocation,
    [string]$EnvironmentName = 'dev',
    [string]$PortalHostname,
    [string]$NotificationEmail,
    [switch]$FoundationOnly
)
$ErrorActionPreference = 'Stop'
$env:AZURE_CORE_ENABLE_BROKER_ON_WINDOWS = 'false'
if (-not $SqlLocation) { $SqlLocation = $Location }
$root = Split-Path $PSScriptRoot -Parent
$outputDirectory = Join-Path $root '.azure'
New-Item $outputDirectory -ItemType Directory -Force | Out-Null
$environmentPath = Join-Path $outputDirectory "$EnvironmentName.json"
if (-not $PortalHostname -and (Test-Path -LiteralPath $environmentPath)) {
    $previous = Get-Content -LiteralPath $environmentPath -Raw | ConvertFrom-Json
    if ($previous.subscriptionId -eq $SubscriptionId) { $PortalHostname = $previous.portalHostname }
}
. (Join-Path $PSScriptRoot 'portal-domain.ps1')

function Invoke-Az {
    param([string[]]$Arguments)
    $result = & az @Arguments --only-show-errors --output json
    if ($LASTEXITCODE -ne 0) { throw "Azure command failed: $($Arguments[0..1] -join ' ')" }
    if ($result) { return ($result -join "`n" | ConvertFrom-Json) }
}

function Invoke-AzureRest {
    param([string]$Method, [string]$Url, $Body)
    $arguments = @('rest', '--method', $Method, '--url', $Url)
    $path = $null
    try {
        if ($null -ne $Body) {
            $path = Join-Path $outputDirectory ([guid]::NewGuid().ToString() + '.json')
            [IO.File]::WriteAllText($path, ($Body | ConvertTo-Json -Depth 30))
            $arguments += @('--body', "@$path", '--headers', 'Content-Type=application/json')
        }
        Invoke-Az -Arguments $arguments
    } finally {
        if ($path -and (Test-Path $path)) { Remove-Item -LiteralPath $path }
    }
}

Invoke-Az @('account', 'set', '--subscription', $SubscriptionId) | Out-Null
$account = Invoke-Az @('account', 'show')
if ($account.tenantId -ne $TenantId) { throw 'The selected subscription belongs to a different tenant.' }
$admin = Invoke-Az @('ad', 'signed-in-user', 'show')
$suffix = $SubscriptionId.Substring(0, 8)
$group = "wavealert360-$EnvironmentName-rg"
$storage = "wa360$($EnvironmentName)$suffix"
$sqlServer = "wa360-$EnvironmentName-$suffix-$SqlLocation-sql"
$function = "wa360-$EnvironmentName-$suffix-api"
$portal = "wa360-$EnvironmentName-portal"
$database = 'wavealert360'

foreach ($provider in @('Microsoft.Sql', 'Microsoft.Storage', 'Microsoft.Web', 'Microsoft.OperationalInsights', 'Microsoft.Insights', 'Microsoft.ManagedIdentity')) {
    Invoke-Az @('provider', 'register', '--namespace', $provider, '--wait') | Out-Null
}
Invoke-Az @('group', 'create', '--name', $group, '--location', $Location,
    '--tags', 'application=WaveAlert360', "environment=$EnvironmentName", 'purpose=development-only') | Out-Null

$storageResource = Invoke-Az @('storage', 'account', 'create', '--name', $storage,
    '--resource-group', $group, '--location', $Location, '--sku', 'Standard_LRS',
    '--kind', 'StorageV2', '--https-only', 'true', '--min-tls-version', 'TLS1_2',
    '--allow-blob-public-access', 'false')
Invoke-Az @('sql', 'server', 'create', '--name', $sqlServer, '--resource-group', $group,
    '--location', $SqlLocation, '--enable-ad-only-auth',
    '--external-admin-principal-type', 'User', '--external-admin-name', $admin.userPrincipalName,
    '--external-admin-sid', $admin.id, '--minimal-tls-version', '1.2') | Out-Null
Invoke-Az @('sql', 'db', 'create', '--resource-group', $group, '--server', $sqlServer,
    '--name', $database, '--service-objective', 'S0', '--max-size', '250GB',
    '--backup-storage-redundancy', 'Local') | Out-Null

$environment = [ordered]@{
    subscriptionId = $SubscriptionId; tenantId = $TenantId; location = $Location; sqlLocation = $SqlLocation
    resourceGroup = $group; storageAccount = $storage
    sqlServer = $sqlServer; database = $database
    functionApp = $function; portalApp = $portal; adminObjectId = $admin.id
    portalHostname = $PortalHostname
}
[IO.File]::WriteAllText($environmentPath, ($environment | ConvertTo-Json -Depth 10))
if ($FoundationOnly) {
    Write-Output "Foundation ready. Local deployment metadata: $environmentPath"
    return
}

$resources = Invoke-Az @('resource', 'list', '--resource-group', $group)
if (-not ($resources | Where-Object { $_.type -eq 'Microsoft.Web/sites' -and $_.name -eq $function })) {
    Invoke-Az @('functionapp', 'create', '--name', $function, '--resource-group', $group,
        '--storage-account', $storage, '--flexconsumption-location', $Location,
        '--runtime', 'python', '--runtime-version', '3.12', '--functions-version', '4',
        '--instance-memory', '512', '--maximum-instance-count', '40',
        '--disable-app-insights', 'true', '--https-only', 'true') | Out-Null
}
$identity = Invoke-Az @('functionapp', 'identity', 'assign', '--name', $function, '--resource-group', $group)
$environment.functionPrincipalId = $identity.principalId
$functionId = "/subscriptions/$SubscriptionId/resourceGroups/$group/providers/Microsoft.Web/sites/$function"
$functionResource = Invoke-AzureRest 'GET' "https://management.azure.com$($functionId)?api-version=2024-04-01" $null
$hostname = $functionResource.properties.defaultHostName
if (-not $hostname) { throw 'Azure did not return a Function App hostname.' }
$environment.apiUrl = "https://$hostname"

$roleName = 'Storage Blob Data Contributor'
$assignments = Invoke-Az @('role', 'assignment', 'list', '--assignee-object-id',
    $identity.principalId, '--scope', $storageResource.id, '--role', $roleName)
if (@($assignments).Count -eq 0) {
    Invoke-Az @('role', 'assignment', 'create', '--assignee-object-id', $identity.principalId,
        '--assignee-principal-type', 'ServicePrincipal', '--role', $roleName,
        '--scope', $storageResource.id) | Out-Null
}

if ($resources | Where-Object { $_.type -eq 'Microsoft.Web/staticSites' -and $_.name -eq $portal }) {
    $web = Invoke-Az @('staticwebapp', 'show', '--name', $portal, '--resource-group', $group)
} else {
    $web = Invoke-Az @('staticwebapp', 'create', '--name', $portal, '--resource-group', $group,
        '--location', $Location, '--sku', 'Free')
}
$verifiedDomains = @()
if ($PortalHostname) {
    $verifiedDomains = @(Invoke-Az @('staticwebapp', 'hostname', 'list', '--name', $portal, '--resource-group', $group))
}
$portalConfiguration = Get-WaveAlertPortalConfiguration -DefaultHostname $web.defaultHostname `
    -CustomHostname $PortalHostname -VerifiedDomains $verifiedDomains
$environment.portalHostname = $portalConfiguration.portalHostname
$environment.portalDefaultUrl = $portalConfiguration.portalDefaultUrl
$environment.portalUrl = $portalConfiguration.portalUrl
$environment.allowedPortalOrigin = $environment.portalUrl

$graph = Invoke-Az @('ad', 'sp', 'show', '--id', '00000003-0000-0000-c000-000000000000')
$readProfileScope = $graph.oauth2PermissionScopes | Where-Object { $_.value -eq 'User.Read' -and $_.isEnabled }
if (-not $readProfileScope) { throw 'Microsoft Graph signed-in profile permission was not found.' }
$inviteRole = $graph.appRoles | Where-Object { $_.value -eq 'User.Invite.All' -and $_.allowedMemberTypes -contains 'Application' }
if (-not $inviteRole) { throw 'Microsoft Graph invitation application permission was not found.' }
$graphAssignments = Invoke-AzureRest 'GET' "https://graph.microsoft.com/v1.0/servicePrincipals/$($identity.principalId)/appRoleAssignments" $null
if (-not ($graphAssignments.value | Where-Object { $_.appRoleId -eq $inviteRole.id -and $_.resourceId -eq $graph.id })) {
    Invoke-AzureRest 'POST' "https://graph.microsoft.com/v1.0/servicePrincipals/$($identity.principalId)/appRoleAssignments" @{
        principalId = $identity.principalId; resourceId = $graph.id; appRoleId = $inviteRole.id
    } | Out-Null
}

$apiName = "WaveAlert360 $EnvironmentName API"
$portalName = "WaveAlert360 $EnvironmentName Portal"
$apps = Invoke-Az @('ad', 'app', 'list', '--display-name', $apiName)
if (@($apps).Count -gt 1) { throw 'Multiple matching API registrations; resolve before deploying.' }
if (@($apps).Count -eq 0) {
    $api = Invoke-Az @('ad', 'app', 'create', '--display-name', $apiName, '--sign-in-audience', 'AzureADMyOrg')
} else { $api = @($apps)[0] }
$apps = Invoke-Az @('ad', 'app', 'list', '--display-name', $portalName)
if (@($apps).Count -gt 1) { throw 'Multiple matching portal registrations; resolve before deploying.' }
if (@($apps).Count -eq 0) {
    $spa = Invoke-Az @('ad', 'app', 'create', '--display-name', $portalName, '--sign-in-audience', 'AzureADMyOrg')
} else { $spa = @($apps)[0] }
$scope = $api.api.oauth2PermissionScopes | Where-Object { $_.value -eq 'access_as_user' }
if ($scope) { $scopeId = $scope.id } else { $scopeId = [guid]::NewGuid().ToString() }
Invoke-AzureRest 'PATCH' "https://graph.microsoft.com/v1.0/applications/$($api.id)" @{
    identifierUris = @("api://$($api.appId)")
    api = @{
        requestedAccessTokenVersion = 2
        oauth2PermissionScopes = @(@{
            id = $scopeId; value = 'access_as_user'; type = 'User'; isEnabled = $true
            adminConsentDisplayName = 'Access WaveAlert360'
            adminConsentDescription = 'Access WaveAlert360 as the signed-in user; application permissions are checked separately.'
            userConsentDisplayName = 'Access WaveAlert360'
            userConsentDescription = 'Access WaveAlert360 using your assigned application permissions.'
        })
    }
} | Out-Null
Invoke-AzureRest 'PATCH' "https://graph.microsoft.com/v1.0/applications/$($api.id)" @{
    api = @{ preAuthorizedApplications = @(
        @{ appId = $spa.appId; delegatedPermissionIds = @($scopeId) },
        @{ appId = '04b07795-8ddb-461a-bbee-02f9e1bf7b46'; delegatedPermissionIds = @($scopeId) }
    ) }
} | Out-Null
Invoke-AzureRest 'PATCH' "https://graph.microsoft.com/v1.0/applications/$($spa.id)" @{
    spa = @{ redirectUris = @(@($spa.spa.redirectUris) + @($portalConfiguration.redirectUris) |
        Where-Object { $_ } | Sort-Object -Unique) }
    requiredResourceAccess = @(@{
        resourceAppId = $api.appId
        resourceAccess = @(@{ id = $scopeId; type = 'Scope' })
    }, @{
        resourceAppId = $graph.appId
        resourceAccess = @(@{ id = $readProfileScope.id; type = 'Scope' })
    })
} | Out-Null
foreach ($appId in @($api.appId, $spa.appId)) {
    $principals = Invoke-Az @('ad', 'sp', 'list', '--filter', "appId eq '$appId'")
    if (@($principals).Count -eq 0) { Invoke-Az @('ad', 'sp', 'create', '--id', $appId) | Out-Null }
}
$spaPrincipal = Invoke-Az @('ad', 'sp', 'show', '--id', $spa.appId)
$grantFilter = [Uri]::EscapeDataString("clientId eq '$($spaPrincipal.id)' and resourceId eq '$($graph.id)' and consentType eq 'AllPrincipals'")
$photoGrants = Invoke-AzureRest 'GET' "https://graph.microsoft.com/v1.0/oauth2PermissionGrants?`$filter=$grantFilter" $null
if (@($photoGrants.value).Count -gt 1) { throw 'Multiple profile permission grants found; resolve before deploying.' }
if (@($photoGrants.value).Count -eq 0) {
    Invoke-AzureRest 'POST' 'https://graph.microsoft.com/v1.0/oauth2PermissionGrants' @{
        clientId = $spaPrincipal.id; resourceId = $graph.id; consentType = 'AllPrincipals'; scope = 'User.Read'
    } | Out-Null
} elseif (($photoGrants.value[0].scope -split ' ') -notcontains 'User.Read') {
    $consentedScopes = (@($photoGrants.value[0].scope -split ' ') + 'User.Read' | Sort-Object -Unique) -join ' '
    Invoke-AzureRest 'PATCH' "https://graph.microsoft.com/v1.0/oauth2PermissionGrants/$($photoGrants.value[0].id)" @{
        scope = $consentedScopes
    } | Out-Null
}
$environment.apiClientId = $api.appId
$environment.portalClientId = $spa.appId

Invoke-Az @('functionapp', 'config', 'appsettings', 'set', '--name', $function,
    '--resource-group', $group, '--settings',
    "ENTRA_TENANT_ID=$TenantId", "ENTRA_API_CLIENT_ID=$($api.appId)",
    "SQL_SERVER=$sqlServer.database.windows.net", "SQL_DATABASE=$database",
    "BLOB_ACCOUNT_URL=https://$storage.blob.core.windows.net",
    "PORTAL_URL=$($environment.portalUrl)",
    'NWS_USER_AGENT=WaveAlert360-Development (https://wavealert360.com)',
    'NWS_ENABLED=true', 'LIVE_CONTROL_ENABLED=false',
    'AzureWebJobsFeatureFlags=EnableWorkerIndexing',
    'PYTHON_ENABLE_WORKER_EXTENSIONS=0') | Out-Null
Invoke-Az (@('functionapp', 'cors', 'add', '--name', $function, '--resource-group', $group,
    '--allowed-origins') + @($portalConfiguration.allowedOrigins)) | Out-Null
Invoke-Az @('sql', 'server', 'firewall-rule', 'create', '--resource-group', $group,
    '--server', $sqlServer, '--name', 'AllowAzureServicesForDevelopment',
    '--start-ip-address', '0.0.0.0', '--end-ip-address', '0.0.0.0') | Out-Null
$storageBase = "https://management.azure.com$($storageResource.id)"
Invoke-AzureRest 'PUT' "$storageBase/blobServices/default/containers/evidence?api-version=2023-05-01" @{
    properties = @{ publicAccess = 'None' }
} | Out-Null
Invoke-AzureRest 'PUT' "$storageBase/managementPolicies/default?api-version=2023-05-01" @{
    properties = @{ policy = @{ rules = @(@{
        enabled = $true; name = 'expire-development-nws-evidence'; type = 'Lifecycle'
        definition = @{
            actions = @{ baseBlob = @{ delete = @{ daysAfterModificationGreaterThan = 30 } } }
            filters = @{ blobTypes = @('blockBlob'); prefixMatch = @('evidence/nws/') }
        }
    }) } }
} | Out-Null

if ($NotificationEmail) {
    $start = (Get-Date -Day 1).ToString('yyyy-MM-dd')
    $end = (Get-Date -Day 1).AddYears(2).ToString('yyyy-MM-dd')
    $budgetUrl = "https://management.azure.com/subscriptions/$SubscriptionId/resourceGroups/$group/providers/Microsoft.Consumption/budgets/wavealert360-dev?api-version=2024-08-01"
    Invoke-AzureRest 'PUT' $budgetUrl @{
        properties = @{
            category = 'Cost'; amount = 50; timeGrain = 'Monthly'
            timePeriod = @{ startDate = $start; endDate = $end }
            notifications = @{
                Actual80 = @{ enabled = $true; operator = 'GreaterThanOrEqualTo'; threshold = 80; thresholdType = 'Actual'; contactEmails = @($NotificationEmail) }
                Forecast100 = @{ enabled = $true; operator = 'GreaterThanOrEqualTo'; threshold = 100; thresholdType = 'Forecasted'; contactEmails = @($NotificationEmail) }
            }
        }
    } | Out-Null
}
[IO.File]::WriteAllText($environmentPath, ($environment | ConvertTo-Json -Depth 10))
Write-Output "Infrastructure configured. Local deployment metadata: $environmentPath"
