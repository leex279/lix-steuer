# Only what must happen before Python can run: find, install and start Docker Desktop, Ollama and uv.
# Runs in Windows PowerShell 5.1, which reads umlauts only from a file saved as UTF-8 with BOM.

$Programs = @(
    @{ Name = 'Docker Desktop'; Id = 'Docker.DockerDesktop'; Command = 'docker'; Web = 'https://www.docker.com/products/docker-desktop'
       Apps = "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe", "$env:LOCALAPPDATA\Programs\DockerDesktop\Docker Desktop.exe" },
    @{ Name = 'Ollama'; Id = 'Ollama.Ollama'; Command = 'ollama'; Web = 'https://ollama.com/download'
       Apps = "$env:LOCALAPPDATA\Programs\Ollama\ollama app.exe", "$env:ProgramFiles\Ollama\ollama app.exe" },
    @{ Name = 'uv'; Id = 'astral-sh.uv'; Command = 'uv'; Web = 'https://docs.astral.sh/uv'
       Apps = @() }
)

function Find-App($program) {
    $program.Apps | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

function Get-MissingPrograms {
    $Programs | Where-Object { -not (Get-Command $_.Command -ErrorAction SilentlyContinue) -and -not (Find-App $_) }
}

function Update-SearchPath {
    # This window keeps its old search path after an installation.
    $places = $env:Path, [Environment]::GetEnvironmentVariable('Path', 'Machine'),
        [Environment]::GetEnvironmentVariable('Path', 'User'),
        "$env:ProgramFiles\Docker\Docker\resources\bin", "$env:USERPROFILE\.local\bin"
    $env:Path = ($places | Where-Object { $_ }) -join ';'
}

function Test-Docker {
    # Through cmd, because Windows PowerShell turns every message of a program into an error of its own.
    cmd /c 'docker ps >nul 2>&1'
    $LASTEXITCODE -eq 0
}

function Test-Ollama {
    try { $null = Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 3; $true } catch { $false }
}

function Wait-Until([scriptblock]$Test, [string]$Text, [int]$Minutes) {
    Write-Host $Text -NoNewline
    $end = (Get-Date).AddMinutes($Minutes)
    while ((Get-Date) -lt $end) {
        if (& $Test) { Write-Host ' bereit.'; return $true }
        Write-Host '.' -NoNewline
        Start-Sleep -Seconds 3
    }
    Write-Host ''
    return $false
}

# Loaded with a dot, for example by a test, the file only provides the functions above.
if ($MyInvocation.InvocationName -eq '.') { return }

Update-SearchPath
$missing = @(Get-MissingPrograms)
if ($missing) {
    Write-Host 'Diese kostenlosen Programme fehlen noch:'
    $missing | ForEach-Object { Write-Host "  - $($_.Name)  ($($_.Web))" }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host 'Bitte von diesen Seiten installieren und start.cmd danach noch einmal öffnen.'
        exit 1
    }
    if ((Read-Host 'Jetzt installieren? (j/n)') -notmatch '^\s*(j|ja|y|yes)\s*$') {
        Write-Host 'Es wurde nichts installiert. Ohne diese Programme kann der Steuer-Assistent nicht starten.'
        exit 1
    }
    foreach ($program in $missing) { winget install --id $program.Id --exact --source winget }
    Update-SearchPath
    $missing = @(Get-MissingPrograms)
    if ($missing) {
        Write-Host "Das hat nicht geklappt: $($missing.Name -join ', ')."
        Write-Host 'Bitte von Hand installieren und start.cmd danach noch einmal öffnen.'
        exit 1
    }
}

if (-not (Test-Docker)) {
    $app = Find-App $Programs[0]
    if ($app) { Start-Process -FilePath $app }
    Write-Host 'Docker Desktop fragt beim ersten Mal nach den Nutzungsbedingungen. Bitte dort bestätigen.'
    if (-not (Wait-Until { Test-Docker } 'Docker Desktop startet, das kann einige Minuten dauern ' 10)) {
        Write-Host 'Docker Desktop ist nicht bereit. Wurde es gerade erst installiert, bitte den PC neu starten,'
        Write-Host 'Docker Desktop einmal öffnen und danach start.cmd noch einmal doppelklicken.'
        exit 1
    }
}

if (-not (Test-Ollama)) {
    $app = Find-App $Programs[1]
    if ($app) { Start-Process -FilePath $app }
    if (-not (Wait-Until { Test-Ollama } 'Ollama startet ' 2)) {
        Write-Host 'Ollama antwortet nicht. Bitte Ollama über das Startmenü öffnen und start.cmd noch einmal doppelklicken.'
        exit 1
    }
}

Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
uv run steuer up
exit $LASTEXITCODE
