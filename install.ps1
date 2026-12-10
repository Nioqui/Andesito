# Andesito installer for Windows.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Nioqui/Andesito/main/install.ps1 | iex"
#
# Installs uv (https://docs.astral.sh/uv/) when it is missing, then Andesito as an isolated uv tool.
# No Python is needed beforehand: uv downloads one for Andesito when the machine has none.
# Run it again to update. ANDESITO_INSTALL_SOURCE overrides what is installed (a wheel, a folder or a
# git URL), for testing a build before it is published. UV_NO_MODIFY_PATH leaves the user PATH alone.

function Install-Andesito {
    $ErrorActionPreference = "Stop"
    $source = if ($env:ANDESITO_INSTALL_SOURCE) { $env:ANDESITO_INSTALL_SOURCE } else { "andesito" }

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Installing uv, the tool that installs and updates Andesito..."
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        # The uv installer updates the user PATH for new windows; this window needs it too.
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + $env:Path
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw "uv was installed but is not on PATH yet. Open a new PowerShell window and run this installer again."
        }
    }

    Write-Host "Installing Andesito..."
    # The tray extra adds the status dot in the system tray (andesito tray).
    uv tool install --upgrade --with "pystray>=0.19" --with "Pillow>=10" $source
    if ($LASTEXITCODE -ne 0) { throw "uv could not install Andesito (exit code $LASTEXITCODE)." }
    if (-not $env:UV_NO_MODIFY_PATH) {
        uv tool update-shell *> $null  # puts uv's tool folder on PATH for new windows; harmless when it already is
    }

    $toolBin = (uv tool dir --bin).Trim()
    if (-not (($env:Path -split ";") -contains $toolBin)) { $env:Path = "$toolBin;$env:Path" }

    Write-Host ""
    Write-Host "Andesito is installed: $((andesito --version) -join ' ')"
    Write-Host ""
    Write-Host "Next steps (in this window, or in a new one):"
    Write-Host "  1. In ComfyUI, export your workflow: Workflow > Export (API)"
    Write-Host "  2. andesito init --workflow <the exported .json>"
    Write-Host "  3. andesito doctor"
    Write-Host "  4. Close Bionic, then: andesito connect bionic   (or claude, or cursor)"
}

try {
    Install-Andesito
} catch {
    Write-Host "Andesito was not installed: $($_.Exception.Message)" -ForegroundColor Red
}
