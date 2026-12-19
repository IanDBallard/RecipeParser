<#
.SYNOPSIS
Run the Help answer test once against the code in production, as the owner's weekly scheduled task
does (Cayenne spec docs/superpowers/specs/2026-12-19-help-drift-cheap-steps-design.md, Change 2).

.DESCRIPTION
Moves the worktree .claude/worktrees/help-weekly to origin/master, runs scripts/help_answers.py from it
at medium effort against the live guide, and exits with what the report says:

  0  the verdict is exactly PASSES
  1  any other verdict (DOES NOT PASS, INCOMPLETE RUN ..., or one this script does not know)
  2  a step failed, Python exited non-zero, or the report or its summary line is missing

help_answers.py exits 0 whatever its verdict, so the verdict is read from the report. It costs about
$3.50 a run. The key is read from the main checkout's .env and never printed. Never run in CI.

.PARAMETER ReportOnly
Skip every step but reading the verdict from this report.

.PARAMETER DryRun
Run every step but withhold --yes, so help_answers.py prints its plan and makes no call to the API.
It always ends with exit 2, since help_answers.py exits 2 without --yes.

.PARAMETER SkipFetch
Leave the worktree where it is (for tests): the run is then not of origin/master.
#>
param(
    [string]$ReportOnly,
    [string]$Python,
    [string]$Worktree,
    [switch]$SkipFetch,
    [switch]$DryRun
)

# Every native command's exit code is checked by hand: under 'Stop', PowerShell 5.1 would end the
# run on any line a native command writes to stderr, such as a warning.
$ErrorActionPreference = 'Continue'

function Stop-Run([string]$Message) {
    [Console]::Error.WriteLine("help_answers_weekly: $Message")
    Write-Output 'exit: 2'
    exit 2
}

function Get-Verdict([string]$Report) {
    if (-not (Test-Path -LiteralPath $Report -PathType Leaf)) { Stop-Run "no report at $Report" }
    Write-Output "report: $Report"
    $line = Select-String -LiteralPath $Report -Pattern '^## Summary at effort medium: (.+)$' | Select-Object -First 1
    if ($null -eq $line) { Stop-Run "the report has no '## Summary at effort medium:' line" }
    $verdict = $line.Matches[0].Groups[1].Value.Trim()
    Write-Output "verdict: $verdict"
    if ($verdict -ceq 'PASSES') { Write-Output 'exit: 0'; exit 0 }
    Write-Output 'exit: 1'
    exit 1
}

if ($ReportOnly) { Get-Verdict $ReportOnly }

# The main checkout, wherever this copy of the script lives: its .env and .venv are there.
$commonDir = git -C $PSScriptRoot rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -ne 0) { Stop-Run 'cannot find the RecipeParser repository' }
$repoRoot = Split-Path -Parent $commonDir
if (-not $Python) { $Python = Join-Path $repoRoot '.venv\Scripts\python.exe' }
if (-not $Worktree) { $Worktree = Join-Path $repoRoot '.claude\worktrees\help-weekly' }

if (-not $SkipFetch) {
    git -C $repoRoot fetch origin --quiet
    if ($LASTEXITCODE -ne 0) { Stop-Run 'git fetch failed' }
    if (Test-Path -LiteralPath (Join-Path $Worktree '.git')) {
        # Discard any edit or stray file, so nothing but origin/master is imported.
        git -C $Worktree checkout --quiet --force --detach origin/master
        if ($LASTEXITCODE -eq 0) { git -C $Worktree clean --quiet -fdx }
    } else {
        git -C $repoRoot worktree add --quiet --detach $Worktree origin/master
    }
    if ($LASTEXITCODE -ne 0) { Stop-Run "cannot move $Worktree to origin/master" }
    $head = git -C $Worktree rev-parse HEAD
    $master = git -C $repoRoot rev-parse origin/master
    $dirty = git -C $Worktree status --porcelain --untracked-files=all
    if ($head -ne $master -or $dirty) { Stop-Run "$Worktree is not a clean origin/master" }
    Write-Output "commit: $($head.Substring(0, 7))"
}

# Help's code must come from the worktree, not from the venv's editable install of the main checkout.
# Python puts the current folder first on sys.path, so work from the worktree.
if (-not (Test-Path -LiteralPath $Worktree -PathType Container)) { Stop-Run "no worktree at $Worktree" }
Set-Location -LiteralPath $Worktree
$env:PYTHONPATH = if ($env:PYTHONPATH) { $Worktree + [System.IO.Path]::PathSeparator + $env:PYTHONPATH } else { $Worktree }
$imported = & $Python -c 'import recipeparser, os; print(os.path.realpath(recipeparser.__file__))' 2>$null
if ($LASTEXITCODE -ne 0 -or -not $imported) { Stop-Run 'cannot import recipeparser' }
$imported = ($imported | Select-Object -Last 1).Trim()
Write-Output "recipeparser: $imported"
$root = [System.IO.Path]::GetFullPath($Worktree).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
if (-not ([System.IO.Path]::GetFullPath($imported)).StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
    Stop-Run "recipeparser is not inside the worktree $Worktree"
}

$envFile = Join-Path $repoRoot '.env'
$keyLine = if (Test-Path -LiteralPath $envFile) {
    Select-String -LiteralPath $envFile -Pattern '^\s*ANTHROPIC_API_KEY\s*=\s*(.+)$' | Select-Object -First 1
}
if ($null -eq $keyLine) { Stop-Run "ANTHROPIC_API_KEY is not in $envFile" }
$env:ANTHROPIC_API_KEY = $keyLine.Matches[0].Groups[1].Value.Trim().Trim('"', "'")

$reports = Join-Path $repoRoot 'reports\help-answers'
New-Item -ItemType Directory -Force -Path $reports | Out-Null
$report = Join-Path $reports ((Get-Date -Format 'yyyy-MM-dd') + '.md')
$arguments = @(
    (Join-Path $Worktree 'scripts\help_answers.py'),
    '--corpus', 'https://cayennerecipe.com/help-corpus.json',
    '--effort', 'medium',
    '--out', $report
)
if (-not $DryRun) { $arguments += '--yes' }
& $Python @arguments
if ($LASTEXITCODE -ne 0) { Stop-Run "help_answers.py exited $LASTEXITCODE" }
Get-Verdict $report
