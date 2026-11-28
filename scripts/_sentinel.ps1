function Get-SentinelUv($ToolsDir, [version]$MinimumVersion) {
    $localUv = Join-Path $ToolsDir 'uv.exe'
    $systemUv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $candidates = @($localUv)
    if ($systemUv) { $candidates += $systemUv.Source }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            $reported = & $candidate --version 2>$null
            if ($LASTEXITCODE -eq 0 -and $reported -match '^uv (\d+\.\d+\.\d+)(\s|$)' -and
                [version]$Matches[1] -ge $MinimumVersion) {
                return $candidate
            }
        }
    }
    return $null
}

function Install-SentinelUv($ToolsDir, $Version) {
    $nativeArch = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $nativeArch = $env:PROCESSOR_ARCHITEW6432 }
    # SHA-256 values from the immutable upstream uv 0.11.25 release.
    switch ($nativeArch) {
        'AMD64' {
            $arch = 'x86_64'
            $checksum = '15bfd1423b7eaa7aae949922d4712ebaac2bb44a81af64ab59bbe007090cb0d0'
        }
        'ARM64' {
            $arch = 'aarch64'
            $checksum = '40d65c29c4d97db6a0993df665d3727700bb799b3618992ce9a4dc533c6d1a31'
        }
        default { throw "Install uv $Version or newer for $nativeArch, then rerun setup." }
    }
    [IO.Directory]::CreateDirectory($ToolsDir) | Out-Null
    $unique = [Guid]::NewGuid().ToString('N')
    $download = Join-Path $ToolsDir "uv-$unique.zip"
    $extracted = Join-Path $ToolsDir "uv-$unique.exe"
    $asset = "uv-$arch-pc-windows-msvc.zip"
    Write-Host "Downloading uv $Version into $ToolsDir"
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://releases.astral.sh/github/uv/releases/download/$Version/$asset" -OutFile $download -ErrorAction Stop
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $download).Hash -ne $checksum) {
            throw 'Downloaded uv failed SHA-256 verification.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($download)
        try {
            $entries = @($zip.Entries | Where-Object { $_.Name -eq 'uv.exe' })
            if ($entries.Count -ne 1) { throw 'Expected one uv.exe in the uv release archive.' }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entries[0], $extracted)
        } finally {
            $zip.Dispose()
        }
        Move-Item -LiteralPath $extracted -Destination (Join-Path $ToolsDir 'uv.exe') -Force -ErrorAction Stop
    } finally {
        foreach ($temp in @($download, $extracted)) {
            if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp }
        }
    }
}

function Invoke-Sentinel($Action) {
    $arguments = @($args)
    $global:LASTEXITCODE = 0
    if ($arguments.Count -eq 1 -and $arguments[0] -in @('--help', '-h')) {
        Write-Host "Usage: .\scripts\$Action.ps1"
        return
    }
    if ($Action -eq 'console' -or ($arguments.Count -eq 1 -and $arguments[0] -eq 'sitl')) {
        Write-Host 'Signed ArduCopter SITL and the interactive MAVProxy console require Ubuntu/WSL2. Use bash scripts/setup.sh sitl, bash scripts/start.sh sitl, and bash scripts/console.sh there.'
        $global:LASTEXITCODE = 2
        return
    }
    if ($arguments.Count -gt 0) {
        Write-Host "Invalid arguments. Run .\scripts\$Action.ps1 --help."
        $global:LASTEXITCODE = 2
        return
    }

    $repo = Split-Path -Parent $PSScriptRoot
    $toolsDir = Join-Path $repo '.sentinel-tools/windows'
    $projectEnv = Join-Path $repo '.venv-sentinel-windows'
    $appPython = Join-Path $projectEnv 'Scripts/python.exe'
    $uvRelease = '0.11.25'
    $uv = Get-SentinelUv $toolsDir $uvRelease
    $previous = @{}
    foreach ($name in @('UV_PROJECT_ENVIRONMENT', 'UV_PYTHON_INSTALL_DIR', 'UV_PYTHON_DOWNLOADS',
            'UV_CACHE_DIR', 'SENTINEL_APP_PYTHON', 'SENTINEL_UV')) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name)
    }

    Push-Location -LiteralPath $repo
    try {
        if ($Action -eq 'setup') {
            if (-not $uv) {
                Install-SentinelUv $toolsDir $uvRelease
                $uv = Join-Path $toolsDir 'uv.exe'
            }
            $env:UV_PROJECT_ENVIRONMENT = $projectEnv
            $env:UV_PYTHON_INSTALL_DIR = Join-Path $toolsDir 'python'
            if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $toolsDir 'cache' }
            $pin = (Get-Content -LiteralPath '.python-version' -Raw).Trim()
            $interpreter = & $uv python find $pin --system --no-python-downloads 2>$null
            if ($LASTEXITCODE -ne 0) {
                try {
                    $env:UV_PYTHON_DOWNLOADS = 'manual'
                    & $uv python install $pin --no-bin --no-registry
                } finally {
                    $env:UV_PYTHON_DOWNLOADS = $previous['UV_PYTHON_DOWNLOADS']
                }
                if ($LASTEXITCODE -ne 0) { return }
                $interpreter = & $uv python find $pin --system --no-python-downloads
                if ($LASTEXITCODE -ne 0) { return }
            }
            & $uv sync --locked --extra ml --no-dev --python $interpreter
            if ($LASTEXITCODE -ne 0) { return }
        }

        if (-not (Test-Path -LiteralPath $appPython -PathType Leaf)) {
            if ($Action -eq 'doctor') {
                if ($uv) { Write-Host "uv ${uvRelease} or newer: $uv" }
                else { Write-Host "uv ${uvRelease} or newer: missing" }
                Write-Host "Project Python environment: missing ($projectEnv)"
            }
            Write-Host 'Run .\scripts\setup.ps1 first.'
            $global:LASTEXITCODE = 1
            return
        }
        $env:SENTINEL_UV = $uv
        $env:SENTINEL_APP_PYTHON = $appPython
        & $appPython (Join-Path $PSScriptRoot 'sentinel.py') $Action @arguments
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
        $global:LASTEXITCODE = 1
    } finally {
        Pop-Location
        foreach ($name in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previous[$name])
        }
    }
}
