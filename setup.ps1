# Knowledge Vault setup. Safe to run again: finished downloads and the virtual environment are kept.
$ErrorActionPreference = 'Stop'
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$Source = $PSScriptRoot
$Vault = 'E:\KnowledgeVault'
$Py312 = 'C:\Users\micha\AppData\Local\Programs\Python\Python312\python.exe'

function Write-Log([string]$Message) {
    $dir = Join-Path $Vault 'logs'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -Path (Join-Path $dir 'setup.log') -Value $line -Encoding utf8
    Write-Host $line
}

function Invoke-Robo([string]$From, [string]$To, [string[]]$Extra) {
    if (-not (Test-Path $From)) { return }
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    & robocopy.exe $From $To /E /XD .venv __pycache__ @Extra /NFL /NDL /NJH /NJS /nc /ns /np | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed from $From ($LASTEXITCODE)" }
}

Write-Log 'preflight'
$disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='E:'"
if (-not $disk) { throw 'Drive E: is not available. The vault was not moved to C:.' }
$freeGb = [math]::Round($disk.FreeSpace / 1GB, 1)
Write-Log "E: free ${freeGb} GB"
if ($disk.FreeSpace -lt 45GB) { throw 'E: has under 45 GB free. Setup stopped before writing more data.' }
New-Item -ItemType Directory -Force -Path $Vault, "$Vault\logs", "$Vault\models", "$Vault\archives", "$Vault\library", "$Vault\installers", "$Vault\dependencies\wheelhouse" | Out-Null

if ((Resolve-Path $Source).Path -ne (Resolve-Path $Vault).Path) {
    Write-Log "sync source to $Vault"
    Invoke-Robo (Join-Path $Source 'app') (Join-Path $Vault 'app')
    Invoke-Robo (Join-Path $Source 'scripts') (Join-Path $Vault 'scripts')
    Invoke-Robo (Join-Path $Source 'portable') (Join-Path $Vault 'portable')
    Invoke-Robo (Join-Path $Source 'docs') (Join-Path $Vault 'docs')
    Invoke-Robo (Join-Path $Source 'drivers') (Join-Path $Vault 'drivers')
    foreach ($name in @('setup.ps1', 'config.json', 'README.md', 'RUN.bat', 'START.bat', 'STOP.bat', 'REPAIR.bat', 'VERIFY.bat', 'BACKUP.bat', 'RESTORE.bat', 'RESUME.bat', 'SETUP.bat', 'KIWIX.bat')) {
        $file = Join-Path $Source $name
        if (Test-Path $file) { Copy-Item $file (Join-Path $Vault $name) -Force }
    }
    $guide = Join-Path $Source 'Knowledge_Vault_Setup_Guide_v2.md'
    if (Test-Path $guide) { Copy-Item $guide (Join-Path $Vault 'docs\Knowledge_Vault_Setup_Guide_v2.md') -Force }
}

$lock = Join-Path $Vault 'logs\setup.lock'
if (Test-Path $lock) {
    $info = Get-Content -Raw $lock | ConvertFrom-Json
    $old = Get-Process -Id ([int]$info.pid) -ErrorAction SilentlyContinue
    if ($old) { Write-Log "setup already running ($($info.pid))"; exit 0 }
    Remove-Item $lock -Force
}
@{ pid = $PID; started = (Get-Date).ToString('o') } | ConvertTo-Json | Set-Content $lock -Encoding utf8

try {
    $env:OLLAMA_HOST = '127.0.0.1:11434'
    $env:OLLAMA_MODELS = Join-Path $Vault 'models'
    $env:OLLAMA_NO_CLOUD = '1'
    $env:KV_ROOT = $Vault
    [Environment]::SetEnvironmentVariable('OLLAMA_HOST', $env:OLLAMA_HOST, 'User')
    [Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $env:OLLAMA_MODELS, 'User')
    [Environment]::SetEnvironmentVariable('OLLAMA_NO_CLOUD', '1', 'User')
    foreach ($name in @('Ollama', 'Ollama App')) {
        Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $name -ErrorAction SilentlyContinue
    }

    $venvPy = Join-Path $Vault 'app\.venv\Scripts\python.exe'
    if (-not (Test-Path $venvPy)) {
        if (-not (Test-Path $Py312)) { throw "Python 3.12 was not found at $Py312" }
        Write-Log 'create virtual environment'
        & $Py312 -m venv (Join-Path $Vault 'app\.venv')
    }
    Write-Log 'install Python packages'
    & $venvPy -m pip install --disable-pip-version-check --upgrade pip
    & $venvPy -m pip install --disable-pip-version-check -r (Join-Path $Vault 'app\requirements.txt')
    & $venvPy -m pip freeze | Set-Content -Path (Join-Path $Vault 'app\requirements.lock') -Encoding utf8
    & $venvPy -m pip download --disable-pip-version-check -r (Join-Path $Vault 'app\requirements.lock') -d (Join-Path $Vault 'dependencies\wheelhouse')

    Write-Log 'selftest'
    & $venvPy (Join-Path $Vault 'scripts\selftest.py')
    if ($LASTEXITCODE -ne 0) { throw 'selftest failed' }

    Write-Log 'download the first working set (this can take a while and can be resumed)'
    & $venvPy (Join-Path $Vault 'scripts\acquire.py') --profile g1
    if ($LASTEXITCODE -ne 0) { Write-Log "acquire g1 exit $LASTEXITCODE" }

    $ollamaSetup = Join-Path $Vault 'installers\OllamaSetup.exe'
    $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ollamaCmd -and (Test-Path $ollamaSetup)) {
        Write-Log 'install Ollama silently for the current user'
        Unblock-File $ollamaSetup
        $proc = Start-Process -FilePath $ollamaSetup -ArgumentList '/VERYSILENT','/NORESTART','/SUPPRESSMSGBOXES' -Wait -PassThru
        Write-Log "Ollama installer exit $($proc.ExitCode)"
        $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
    }

    foreach ($pair in @(
            @{ Zip = 'kiwix-tools*.zip'; Dest = 'dependencies\kiwix-tools' },
            @{ Zip = 'kiwix-desktop*.zip'; Dest = 'dependencies\kiwix-desktop' }
        )) {
        $zip = Get-ChildItem (Join-Path $Vault 'installers') -Filter $pair.Zip -ErrorAction SilentlyContinue | Select-Object -First 1
        $dest = Join-Path $Vault $pair.Dest
        if ($zip -and -not (Get-ChildItem $dest -Recurse -Filter *.exe -ErrorAction SilentlyContinue | Select-Object -First 1)) {
            Write-Log "extract $($zip.Name)"
            Expand-Archive -Path $zip.FullName -DestinationPath $dest -Force
        }
    }

    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ollama) {
        $candidate = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
        if (Test-Path $candidate) { $env:Path = (Split-Path $candidate) + ';' + $env:Path }
    }
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Get-Process ollama, 'ollama app' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
        Write-Log 'pull and test the first chat model'
        & $venvPy (Join-Path $Vault 'scripts\pull_models.py') --only 'qwen3.5:9b' --skip-tested
    } else {
        Write-Log 'Ollama is not on PATH yet. Model pull was skipped.'
    }

    $desktop = [Environment]::GetFolderPath('Desktop')
    $shortcut = Join-Path $desktop 'Knowledge Vault.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($shortcut)
    $link.TargetPath = Join-Path $Vault 'START.bat'
    $link.WorkingDirectory = $Vault
    $link.Description = 'Open the local Knowledge Vault'
    $link.Save()
    Set-Content -Path (Join-Path $Vault 'logs\shortcut.txt') -Value $shortcut -Encoding utf8
    Write-Log "shortcut $shortcut"

    & $venvPy (Join-Path $Vault 'scripts\report.py')
    Write-Log 'start local services'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Vault 'scripts\service.ps1') -Action start
    if (Test-Path $venvPy) {
        Start-Process -FilePath $venvPy -ArgumentList "`"$(Join-Path $Vault 'scripts\continue_setup.py')`"" -WorkingDirectory $Vault -WindowStyle Hidden -RedirectStandardOutput (Join-Path $Vault 'logs\continue.out.log') -RedirectStandardError (Join-Path $Vault 'logs\continue.err.log')
        Write-Log 'remaining models and archives continue in the background. RESUME.bat starts that work again if it stops.'
    }
} finally {
    if (Test-Path $lock) { Remove-Item $lock -Force -ErrorAction SilentlyContinue }
}
