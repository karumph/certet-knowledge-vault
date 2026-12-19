param(
    [ValidateSet('start', 'stop', 'repair', 'verify', 'backup', 'restore')]
    [string]$Action = 'start',
    [string]$Destination = '',
    [string]$Source = ''
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path $PSScriptRoot -Parent
$ConfigPath = Join-Path $Here 'config.json'
if (-not (Test-Path $ConfigPath)) { $ConfigPath = 'E:\KnowledgeVault\config.json' }
$Config = Get-Content -Raw -Path $ConfigPath | ConvertFrom-Json
$Vault = $Config.vault_root
$Python = Join-Path $Vault 'app\.venv\Scripts\python.exe'
$LogDir = Join-Path $Vault 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$PidFile = Join-Path $LogDir 'pids.json'

function Write-Log([string]$Message) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -Path (Join-Path $LogDir 'service.log') -Value $line -Encoding utf8
    Write-Host $line
}

function Read-Pids {
    if (-not (Test-Path $PidFile)) { return @{} }
    try { return (Get-Content -Raw $PidFile | ConvertFrom-Json) } catch { return @{} }
}

function Write-Pids($Obj) {
    $Obj | ConvertTo-Json | Set-Content -Path $PidFile -Encoding utf8
}

function Test-Port([int]$Port) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(400, $false)
        if (-not $ok) { $client.Close(); return $false }
        $client.EndConnect($iar)
        $client.Close()
        return $true
    } catch { return $false }
}

function Wait-Http([string]$Url, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) { return $true }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Set-VaultEnv {
    $models = Join-Path $Vault 'models'
    New-Item -ItemType Directory -Force -Path $models | Out-Null
    foreach ($pair in @{
            OLLAMA_HOST     = '127.0.0.1:11434'
            OLLAMA_MODELS   = $models
            OLLAMA_NO_CLOUD = '1'
        }.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($pair.Key, [string]$pair.Value, 'User')
        Set-Item -Path "Env:$($pair.Key)" -Value ([string]$pair.Value)
    }
    $env:KV_ROOT = $Vault
}

function Get-OllamaExe {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $local = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path $local) { return $local }
    return $null
}

function Start-Vault {
    if (-not (Test-Path $Python)) {
        Write-Log 'Python environment is missing. Run SETUP.bat first.'
        exit 1
    }
    Set-VaultEnv
    $owned = @{}
    $ollama = Get-OllamaExe
    if ($ollama -and -not (Test-Port 11434)) {
        $proc = Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $LogDir 'ollama.out.log') -RedirectStandardError (Join-Path $LogDir 'ollama.err.log')
        $owned.ollama = @{ pid = $proc.Id; owned = $true }
        Write-Log "started ollama $($proc.Id)"
    } elseif (Test-Port 11434) {
        Write-Log 'Ollama is already listening on 127.0.0.1:11434'
    } else {
        Write-Log 'Ollama is not installed yet. The library can still open.'
    }

    $serve = Get-ChildItem -Path (Join-Path $Vault 'dependencies\kiwix-tools') -Filter kiwix-serve.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    $zims = @(Get-ChildItem -Path (Join-Path $Vault 'archives') -Filter *.zim -ErrorAction SilentlyContinue)
    if ($serve -and $zims.Count -gt 0 -and -not (Test-Port 8081)) {
        $arg = '--address=127.0.0.1 --port=8081 ' + (($zims | ForEach-Object { '"' + $_.FullName + '"' }) -join ' ')
        $proc = Start-Process -FilePath $serve.FullName -ArgumentList $arg -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $LogDir 'kiwix.out.log') -RedirectStandardError (Join-Path $LogDir 'kiwix.err.log')
        $owned.kiwix = @{ pid = $proc.Id; owned = $true }
        Write-Log "started kiwix-serve $($proc.Id) with $($zims.Count) archive(s)"
    } elseif (-not $serve) {
        Write-Log 'kiwix-serve is not extracted yet.'
    } elseif ($zims.Count -eq 0) {
        Write-Log 'No finished ZIM files yet. Kiwix was not started.'
    }

    if (-not (Test-Port 8765)) {
        $proc = Start-Process -FilePath $Python -ArgumentList 'run.py' -WorkingDirectory (Join-Path $Vault 'app') -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $LogDir 'app.out.log') -RedirectStandardError (Join-Path $LogDir 'app.err.log')
        $owned.app = @{ pid = $proc.Id; owned = $true }
        Write-Log "started app $($proc.Id)"
    }
    Write-Pids $owned
    if (Wait-Http 'http://127.0.0.1:8765/api/health' 40) {
        Start-Process 'http://127.0.0.1:8765/'
        Write-Log 'Knowledge Vault is open at http://127.0.0.1:8765/'
        exit 0
    }
    Write-Log 'The app did not answer on port 8765. See logs\app.err.log'
    exit 1
}

function Stop-Owned {
    $owned = Read-Pids
    foreach ($name in @('app', 'kiwix', 'ollama')) {
        $entry = $owned.$name
        if (-not $entry) { continue }
        if (-not $entry.owned) { Write-Log "leaving $name running because this vault did not start it"; continue }
        $procId = [int]$entry.pid
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if (-not $proc) { continue }
        Write-Log "stopping $name $procId"
        & taskkill.exe /PID $procId /T /F | Out-Null
    }
    Write-Log 'Stop does not cancel a download. Pause that from the System page or leave RESUME.bat for later.'
}

function Repair-Vault {
    Set-VaultEnv
    $wheel = Join-Path $Vault 'dependencies\wheelhouse'
    $lock = Join-Path $Vault 'app\requirements.lock'
    if ((Test-Path $Python) -and (Test-Path $wheel) -and (Test-Path $lock)) {
        & $Python -m pip install --disable-pip-version-check --no-index --find-links $wheel -r $lock
    } elseif (Test-Path $Python) {
        & $Python -m pip install --disable-pip-version-check -r (Join-Path $Vault 'app\requirements.txt')
    }
    $zip = Get-ChildItem (Join-Path $Vault 'installers') -Filter 'kiwix-tools*.zip' -ErrorAction SilentlyContinue | Select-Object -First 1
    $serve = Get-ChildItem (Join-Path $Vault 'dependencies\kiwix-tools') -Filter kiwix-serve.exe -Recurse -ErrorAction SilentlyContinue
    if ($zip -and -not $serve) {
        Expand-Archive -Path $zip.FullName -DestinationPath (Join-Path $Vault 'dependencies\kiwix-tools') -Force
    }
    if (Test-Path $Python) {
        & $Python -c "import sys; sys.path.insert(0, r'$Vault\app'); from kvpkg.indexer import index_library; print(index_library())"
    }
    Write-Log 'Repair finished. Library files, models, and chats were not deleted.'
}

function Verify-Vault {
    if (-not (Test-Path $Python)) { Write-Log 'Cannot verify without the Python environment.'; exit 1 }
    & $Python (Join-Path $Vault 'scripts\selftest.py')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $health = Wait-Http 'http://127.0.0.1:8765/api/health' 8
    $zimOk = $false
    $zim = Get-ChildItem (Join-Path $Vault 'archives') -Filter *.zim -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($zim) {
        $bytes = [System.IO.File]::ReadAllBytes($zim.FullName)[0..3]
        $text = [System.Text.Encoding]::ASCII.GetString($bytes)
        $zimOk = $text.StartsWith('ZIM')
    }
    $pdf = @(Get-ChildItem (Join-Path $Vault 'library') -Recurse -Filter *.pdf -ErrorAction SilentlyContinue).Count
    $report = @{
        time        = (Get-Date).ToString('s')
        health      = $health
        zim_magic   = $zimOk
        pdf_count   = $pdf
        core_passed = $false
        blocked     = $false
        network_isolation = 'pending manual test: disconnect Ethernet and Wi-Fi, reboot, then open the desktop shortcut'
        devices     = 'PREPARED_NOT_TESTED'
    }
    $report | ConvertTo-Json | Set-Content (Join-Path $LogDir 'verify-report.json') -Encoding utf8
    & $Python (Join-Path $Vault 'scripts\report.py')
    Write-Log "health=$health zim=$zimOk pdfs=$pdf"
}

function Backup-Vault {
    if (-not $Destination) { $Destination = Read-Host 'Backup destination folder (nothing is deleted)' }
    if (-not $Destination) { Write-Log 'No destination. Backup cancelled.'; exit 1 }
    $destPath = [System.IO.Path]::GetFullPath($Destination)
    if ($destPath.StartsWith($Vault, [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Log 'Refusing to back up the vault into itself.'
        exit 1
    }
    $bytes = 0L
    Get-ChildItem $Vault -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $bytes += $_.Length }
    $drive = Split-Path -Qualifier $destPath
    if ($drive) {
        $disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$drive'"
        if ($disk -and ($disk.FreeSpace -lt ($bytes + 1GB))) {
            Write-Log "Not enough free space on $drive. Need about $([math]::Round($bytes/1GB,1)) GB plus 1 GB."
            exit 1
        }
    }
    Write-Log "Copying about $([math]::Round($bytes/1GB,2)) GB to $destPath"
    New-Item -ItemType Directory -Force -Path $destPath | Out-Null
    & robocopy.exe $Vault $destPath /E /XJ /R:1 /W:1 /NFL /NDL
    if ($LASTEXITCODE -ge 8) { Write-Log "robocopy failed ($LASTEXITCODE)"; exit 1 }
    Write-Log 'Backup copy finished. This is not a format or a mirror; extra files at the destination were left in place.'
}

function Restore-Vault {
    if (-not $Source) { $Source = Read-Host 'Folder that contains the backup' }
    if (-not $Destination) { $Destination = Read-Host 'Restore into this folder (type the live vault path only if you intend to replace it)' }
    if (-not (Test-Path $Source)) { Write-Log 'Backup folder was not found.'; exit 1 }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    & robocopy.exe $Source $Destination /E /XJ /R:1 /W:1
    if ($LASTEXITCODE -ge 8) { exit 1 }
    Write-Log "Restored into $Destination without deleting unrelated files."
}

switch ($Action) {
    'start' { Start-Vault }
    'stop' { Stop-Owned }
    'repair' { Repair-Vault }
    'verify' { Verify-Vault }
    'backup' { Backup-Vault }
    'restore' { Restore-Vault }
}
