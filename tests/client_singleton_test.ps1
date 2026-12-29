param([Parameter(Mandatory=$true)][string]$Client)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$clientPath = (Resolve-Path -LiteralPath $Client).Path
$testDir = Join-Path $root ('build\singleton-native-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $testDir
$copy = Join-Path $testDir 'RenamedClient.exe'
Copy-Item -LiteralPath $clientPath -Destination $copy
$mutex = $null
# A developer PC may have the service installed for another copy; the duplicates
# under test must not stop at the "update the installed program?" question.
$env:DAF_UPDATE_PROMPT = '0'
try {
    $env:DAF_NO_DIALOGS = '1'
    # Same product identity as the legacy and native clients. This guard creates
    # no client window/hook and holds no ownership lock; it models a live client.
    $mutex = [Threading.Mutex]::new($false, 'Global\DNFAutoFire.Client.{B797BFB2-305A-44DC-9E06-76D6CC424419}')
    foreach ($path in @($clientPath, $copy)) {
        # Use CreateProcess (UseShellExecute=$false): ShellExecuteEx from Start-Process can block
        # inside Windows SmartScreen/zone checks before $process is ever returned.
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $path
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $process = [System.Diagnostics.Process]::Start($psi)
        if ($null -eq $process) { throw "Failed to start duplicate client: $path" }
        if (!$process.WaitForExit(8000)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
            $null = $process.WaitForExit(5000)
            throw "Duplicate native client did not exit: $path"
        }
        if ($process.ExitCode -ne 0) { throw "Duplicate exit code: $($process.ExitCode)" }
    }
    Write-Output 'PASS: native original and renamed cross-directory copies exit before elevation when product mutex exists.'
} finally {
    Remove-Item Env:DAF_NO_DIALOGS -ErrorAction SilentlyContinue
    Remove-Item Env:DAF_UPDATE_PROMPT -ErrorAction SilentlyContinue
    if ($mutex) { $mutex.Dispose() }
    Remove-Item -LiteralPath $testDir -Recurse -Force -ErrorAction SilentlyContinue
}
