#!/usr/bin/env pwsh
param(
    [string]$ReportPath = "treasury-cashflow-simulation/report.qmd",
    [switch]$Execute
)

# Activate env_quarto and run Quarto render with QUARTO_PYTHON set.
. "$PSScriptRoot\conda_helpers.ps1"
Enable-CondaEnv -EnvName env_quarto
# Non-interactive matplotlib backend: avoids native crashes during renders (see docs-internal/ENV_HARDENING.md).
$env:MPLBACKEND = 'Agg'
if ($Execute) {
    quarto render $ReportPath --execute
} else {
    quarto render $ReportPath
}
