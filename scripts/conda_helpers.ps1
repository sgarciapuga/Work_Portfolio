# Shared helpers for locating conda and activating an env.
# Dot-source from other scripts:  . "$PSScriptRoot\conda_helpers.ps1"

function Find-CondaRoot {
    <#
    Returns the conda install root (folder containing shell\condabin\conda-hook.ps1).
    Search order:
      1. $env:CONDA_ROOT (manual override)
      2. $env:CONDA_EXE (set when conda is already initialised)
      3. conda / conda.exe on PATH
      4. Common install folders (user profile, LocalAppData, ProgramData)
    #>
    $candidates = @()

    if ($env:CONDA_ROOT) { $candidates += $env:CONDA_ROOT }

    # CONDA_EXE is <root>\Scripts\conda.exe
    if ($env:CONDA_EXE) { $candidates += (Split-Path (Split-Path $env:CONDA_EXE -Parent) -Parent) }

    # conda on PATH may be <root>\condabin\conda.bat or <root>\Scripts\conda.exe
    foreach ($cmd in (Get-Command conda, conda.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        $candidates += (Split-Path (Split-Path $cmd.Source -Parent) -Parent)
    }

    $distros = 'miniconda3', 'anaconda3', 'miniforge3', 'mambaforge'
    $bases = @($env:USERPROFILE, $env:LOCALAPPDATA, $env:ProgramData, 'C:\') | Where-Object { $_ }
    foreach ($base in $bases) {
        foreach ($d in $distros) { $candidates += (Join-Path $base $d) }
    }

    foreach ($root in $candidates) {
        if ($root -and (Test-Path (Join-Path $root 'shell\condabin\conda-hook.ps1'))) {
            return (Resolve-Path $root).Path
        }
    }

    throw ("Could not find a conda installation. Checked: {0}. " +
           "Set `$env:CONDA_ROOT to your conda folder (e.g. C:\Users\<you>\miniconda3).") -f (($candidates | Select-Object -Unique) -join '; ')
}

function Enable-CondaEnv {
    <#
    Activates the given conda env in the current session and sets QUARTO_PYTHON
    to that env's python.exe. Throws if activation fails.
    #>
    param([Parameter(Mandatory)][string]$EnvName)

    $root = Find-CondaRoot
    & (Join-Path $root 'shell\condabin\conda-hook.ps1') | Out-Null
    conda activate $EnvName
    if ($env:CONDA_DEFAULT_ENV -ne $EnvName) {
        throw "Could not activate conda environment '$EnvName' (conda root: $root)."
    }

    $python = Join-Path $env:CONDA_PREFIX 'python.exe'
    if (-not (Test-Path $python)) {
        throw "python.exe not found in conda env '$EnvName' ($env:CONDA_PREFIX)."
    }
    $env:QUARTO_PYTHON = $python
    Write-Host "Using conda env '$EnvName' ($env:CONDA_PREFIX)" -ForegroundColor DarkGray
}
