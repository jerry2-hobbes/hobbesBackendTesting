#!/usr/bin/env pwsh
<#
.SYNOPSIS
    Helper script to run Python scripts with the correct virtual environment.

.DESCRIPTION
    This script ensures that Python commands are run using the project's
    virtual environment Python interpreter, even if the venv is not activated.

.EXAMPLE
    .\run-with-venv.ps1 -m scripts.sync_prompts_to_langfuse --sync
    
.EXAMPLE
    .\run-with-venv.ps1 -c "import langfuse; print('Langfuse installed')"
#>

param(
    [Parameter(ValueFromRemainingArguments=$true)]
    [string[]]$PythonArgs
)

# Determine project root (one level up from backend)
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

# Check if venv Python exists
if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment Python not found at: $VenvPython"
    Write-Host "Please create the virtual environment first:" -ForegroundColor Yellow
    Write-Host "  python -m venv .venv" -ForegroundColor Yellow
    Write-Host "  .\.venv\Scripts\Activate.ps1" -ForegroundColor Yellow
    Write-Host "  pip install -e ." -ForegroundColor Yellow
    exit 1
}

# Change to backend directory for proper imports
Set-Location (Join-Path $ProjectRoot "backend")

# Run Python with the provided arguments
& $VenvPython @PythonArgs
