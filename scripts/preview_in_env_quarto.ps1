#!/usr/bin/env pwsh
param(
    [string]$ReportPath = "treasury-cashflow-simulation/report.qmd"
)

# Activate env_quarto and run Quarto preview with QUARTO_PYTHON set.
. "$PSScriptRoot\conda_helpers.ps1"
Enable-CondaEnv -EnvName env_quarto
quarto preview $ReportPath
