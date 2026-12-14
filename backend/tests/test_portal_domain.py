import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def configurations():
    root = Path(__file__).resolve().parents[2]
    script = r"""
    $ErrorActionPreference = 'Stop'
    . (Join-Path $env:WA360_DOMAIN_TEST_ROOT 'infra\portal-domain.ps1')
    $ready = @([pscustomobject]@{domainName='dev.wavealert360.com';status='Ready'})
    $default = Get-WaveAlertPortalConfiguration -DefaultHostname 'example.azurestaticapps.net'
    $custom = Get-WaveAlertPortalConfiguration -DefaultHostname 'example.azurestaticapps.net' `
        -CustomHostname 'DEV.WAVEALERT360.COM.' -VerifiedDomains $ready `
        -ExistingRedirectUris @('https://existing.example.test/', 'http://localhost:4280/')
    $invalid = @()
    foreach ($hostname in @('https://dev.wavealert360.com', 'dev.wavealert360.com/path',
        'dev.wavealert360.com:443', 'localhost', 'other.wavealert360.com')) {
        try {
            Get-WaveAlertPortalConfiguration -DefaultHostname 'example.azurestaticapps.net' `
                -CustomHostname $hostname -VerifiedDomains $ready | Out-Null
            $invalid += $false
        } catch { $invalid += $true }
    }
    $pendingRejected = $false
    try {
        Get-WaveAlertPortalConfiguration -DefaultHostname 'example.azurestaticapps.net' `
            -CustomHostname 'dev.wavealert360.com' -VerifiedDomains @(
                [pscustomobject]@{domainName='dev.wavealert360.com';status='Validating'}
            ) | Out-Null
    } catch { $pendingRejected = $true }
    @{default=$default;custom=$custom;invalid=$invalid;pendingRejected=$pendingRejected} |
        ConvertTo-Json -Depth 10 -Compress
    """
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell, "PowerShell is required to verify portal-domain configuration."
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "WA360_DOMAIN_TEST_ROOT": str(root)},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def test_default_portal_retains_azure_and_local_signin(configurations):
    settings = configurations["default"]
    assert settings["portalUrl"] == "https://example.azurestaticapps.net"
    assert set(settings["allowedOrigins"]) == {
        "https://example.azurestaticapps.net",
        "http://localhost:4280",
    }


def test_custom_domain_preserves_original_origin_and_existing_redirects(configurations):
    settings = configurations["custom"]
    assert settings["portalHostname"] == "dev.wavealert360.com"
    assert settings["portalUrl"] == "https://dev.wavealert360.com"
    assert settings["portalDefaultUrl"] == "https://example.azurestaticapps.net"
    assert set(settings["allowedOrigins"]) == {
        "https://dev.wavealert360.com",
        "https://example.azurestaticapps.net",
        "http://localhost:4280",
    }
    assert set(settings["redirectUris"]) == {
        "https://dev.wavealert360.com/",
        "https://example.azurestaticapps.net/",
        "http://localhost:4280/",
        "https://existing.example.test/",
    }


def test_invalid_or_unverified_domains_are_not_made_canonical(configurations):
    assert all(configurations["invalid"])
    assert configurations["pendingRejected"]
