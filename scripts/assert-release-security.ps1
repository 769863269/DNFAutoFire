[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$PolicyFile = (Join-Path $PSScriptRoot 'release-security.json'),
    [string]$EvidenceFile = (Join-Path $PSScriptRoot '..\docs\security\evidence\vendor-evidence.json')
)
$ErrorActionPreference = 'Stop'
$policy = Get-Content -LiteralPath $PolicyFile -Raw | ConvertFrom-Json
if ($policy.schemaVersion -ne 1 -or !$policy.PSObject.Properties['blockedArtifacts']) {
    throw 'Invalid release security policy'
}
$blocked = @{}
foreach ($artifact in $policy.blockedArtifacts) {
    if ($artifact.sha256 -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'Invalid SHA256 in release security policy'
    }
    $blocked[$artifact.sha256.ToUpperInvariant()] = $true
}
# Every vendor detection recorded in the evidence file must be present in the
# denylist, otherwise a newly recorded detection could be silently re-published.
if (Test-Path -LiteralPath $EvidenceFile) {
    $evidence = Get-Content -LiteralPath $EvidenceFile -Raw | ConvertFrom-Json
    foreach ($event in $evidence) {
        if ($event.event -ne 'detection') { continue }
        if ($event.sha256 -notmatch '^[0-9a-fA-F]{64}$') {
            throw 'Invalid SHA256 in vendor evidence'
        }
        if (!$blocked.ContainsKey($event.sha256.ToUpperInvariant())) {
            throw ("Release policy incomplete: evidence detection {0} ({1}) is not listed in {2}." -f
                $event.sha256, $event.fileName, (Split-Path -Leaf $PolicyFile))
        }
    }
}
$hash = (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash.ToUpperInvariant()
foreach ($artifact in $policy.blockedArtifacts) {
    if ($artifact.sha256.ToUpperInvariant() -eq $hash) {
        throw ("Release blocked: {0} detected this exact artifact as {1}. Status: {2}. Evidence: {3}." -f
            $artifact.vendor, $artifact.detection, $artifact.status, $artifact.evidence)
    }
}
# This check prevents re-publishing a known detected artifact. Passing it is not
# an antivirus scan or a statement that a new, different binary is safe.
Write-Output ('Release denylist check passed: ' + $hash)
