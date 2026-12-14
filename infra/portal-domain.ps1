function Get-WaveAlertPortalConfiguration {
    param(
        [Parameter(Mandatory = $true)][string]$DefaultHostname,
        [string]$CustomHostname,
        [object[]]$VerifiedDomains = @(),
        [string[]]$ExistingRedirectUris = @()
    )
    if ([Uri]::CheckHostName($DefaultHostname) -ne [UriHostNameType]::Dns) {
        throw 'Azure returned an invalid portal hostname.'
    }
    $defaultUrl = "https://$($DefaultHostname.ToLowerInvariant())"
    $portalUrl = $defaultUrl
    if ($CustomHostname) {
        $CustomHostname = $CustomHostname.Trim().TrimEnd('.').ToLowerInvariant()
        if ([Uri]::CheckHostName($CustomHostname) -ne [UriHostNameType]::Dns -or
            -not $CustomHostname.Contains('.')) {
            throw 'PortalHostname must be a DNS hostname, not a URL, port or path.'
        }
        $ready = @($VerifiedDomains | Where-Object {
            $_.domainName -eq $CustomHostname -and $_.status -eq 'Ready'
        })
        if ($ready.Count -ne 1) {
            throw 'The custom portal hostname must have a Ready Azure Static Web Apps binding first.'
        }
        $portalUrl = "https://$CustomHostname"
    }
    $origins = @($portalUrl, $defaultUrl, 'http://localhost:4280' | Sort-Object -Unique)
    $redirects = @(@($ExistingRedirectUris) + @($origins | ForEach-Object { "$_/" }) |
        Where-Object { $_ } | Sort-Object -Unique)
    [pscustomobject]@{
        portalHostname = $CustomHostname
        portalUrl = $portalUrl
        portalDefaultUrl = $defaultUrl
        allowedOrigins = $origins
        redirectUris = $redirects
    }
}
