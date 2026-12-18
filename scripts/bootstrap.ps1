# Only what must happen before Python can run: find, install and start Docker Desktop, Ollama and uv.
# Runs in Windows PowerShell 5.1, which reads umlauts only from a file saved as UTF-8 with BOM.
# start.cmd calls it without a switch. The desktop program cannot answer questions and uses the switches.
param(
    [switch]$Missing,  # only list the programs as JSON
    [switch]$Install   # install and start without a question, then end
)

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
    # Each folder once: cmd finds nothing any more when the path gets longer than 8191 characters.
    $env:Path = (($places -join ';').Split(';') | Where-Object { $_ } | Select-Object -Unique) -join ';'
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

function Install-Program($program) {
    if (-not $Install) {
        winget install --id $program.Id --exact --source winget
        return
    }
    # Nobody sees this window. The person has agreed to the terms in the desktop program. The messages of winget go to
    # the error output, so that only the sentences of this script are left for the person.
    cmd /c "winget install --id $($program.Id) --exact --source winget --silent --accept-source-agreements --accept-package-agreements --disable-interactivity 1>&2"
    if ($RebootCodes -contains $LASTEXITCODE) { $script:Reboot = $true }
}

function Stop-With([int]$Code, [string[]]$Text) {
    # The desktop program shows everything after the last empty line.
    Write-Host ''
    $Text | ForEach-Object { Write-Host $_ }
    exit $Code
}

$Failed, $NeedsReboot = 1, 3  # exit codes, src/steuer/program.py knows them too
$RebootCodes = -1978334967, -1978334966, -1978334965  # winget: to finish, before installing, already started
$Reboot = $false

# Loaded with a dot, for example by a test, the file only provides the functions above.
if ($MyInvocation.InvocationName -eq '.') { return }

if ($Missing -or $Install) { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false }
Update-SearchPath
$absent = @(Get-MissingPrograms)
if ($Missing) {
    ConvertTo-Json -Compress @($Programs | ForEach-Object { @{ name = $_.Name; web = $_.Web; there = $absent.Name -notcontains $_.Name } })
    exit 0
}
if ($absent) {
    Write-Host 'Diese kostenlosen Programme fehlen noch:'
    $absent | ForEach-Object { Write-Host "  - $($_.Name)  ($($_.Web))" }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Stop-With $Failed "Es fehlt noch: $($absent.Name -join ', ').",
            "Bitte von Hand installieren ($($absent.Web -join ', ')) und start.cmd danach noch einmal öffnen."
    }
    if (-not $Install -and (Read-Host 'Jetzt installieren? (j/n)') -notmatch '^\s*(j|ja|y|yes)\s*$') {
        Stop-With $Failed 'Es wurde nichts installiert. Ohne diese Programme kann der Steuer-Assistent nicht starten.'
    }
    foreach ($program in $absent) { Install-Program $program }
    if ($Reboot) { Stop-With $NeedsReboot 'Die Programme sind installiert. Windows muss dafür einmal neu starten.' }
    Update-SearchPath
    $absent = @(Get-MissingPrograms)
    if ($absent) {
        Stop-With $Failed "Das hat nicht geklappt: $($absent.Name -join ', ').",
            "Bitte von Hand installieren ($($absent.Web -join ', ')) und start.cmd danach noch einmal öffnen."
    }
    $fresh = $true
}

if (-not (Test-Docker)) {
    $app = Find-App $Programs[0]
    if ($app) { Start-Process -FilePath $app }
    Write-Host 'Docker Desktop fragt beim ersten Mal nach den Nutzungsbedingungen. Bitte dort bestätigen.'
    if (-not (Wait-Until { Test-Docker } 'Docker Desktop startet, das kann einige Minuten dauern ' 10)) {
        Stop-With $(if ($fresh) { $NeedsReboot } else { $Failed }) (
            'Docker Desktop ist nicht bereit. Wurde es gerade erst installiert, bitte den PC neu starten,'),
            'Docker Desktop einmal öffnen und danach start.cmd noch einmal doppelklicken.'
    }
}

if (-not (Test-Ollama)) {
    $app = Find-App $Programs[1]
    if ($app) { Start-Process -FilePath $app }
    if (-not (Wait-Until { Test-Ollama } 'Ollama startet ' 2)) {
        Stop-With $Failed 'Ollama antwortet nicht. Bitte Ollama über das Startmenü öffnen und start.cmd noch einmal doppelklicken.'
    }
}

if ($Install) { exit 0 }

Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if (Test-Path -LiteralPath '.venv') {
    # The running start page uses the files in .venv. An update that needs another Python could not replace them.
    cmd /c 'uv run --no-sync steuer startseite --stop >nul 2>&1'
}
uv run steuer up
exit $LASTEXITCODE
