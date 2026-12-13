param(
    [string]$Dominio = "sistema.abtechservice.com.br",
    [string]$DiretorioInstalacao = "C:\ABGest\assistencia",
    [string]$NomeBanco = "abgest_loja",
    [string]$UsuarioBanco = "abgest_app",
    [int]$PortaPostgres = 5432,
    [string]$IpServidor = "",
    [string]$UsuarioAdministrador = "admin",
    [string]$EmailAdministrador = "",
    [switch]$AtualizarExistente,
    [switch]$NaoInstalarPreRequisitos
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$script:InstallerBoundParameters = @{} + $PSBoundParameters

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-Argument {
    param([string]$Value)
    return '"' + ($Value -replace '"', '\"') + '"'
}

function Restart-Elevated {
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Quote-Argument $PSCommandPath))
    foreach ($entry in $script:InstallerBoundParameters.GetEnumerator()) {
        if ($entry.Value -is [System.Management.Automation.SwitchParameter]) {
            if ($entry.Value.IsPresent) { $arguments += "-$($entry.Key)" }
        } else {
            $arguments += "-$($entry.Key)"
            $arguments += (Quote-Argument ([string]$entry.Value))
        }
    }
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $arguments | Out-Null
}

function New-RandomSecret {
    param([int]$Bytes = 32)
    $buffer = New-Object byte[] $Bytes
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return ([Convert]::ToBase64String($buffer).TrimEnd("=") -replace '\+', '-' -replace '/', '_')
}

function ConvertFrom-SecureValue {
    param([Security.SecureString]$Value)
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

function Read-ConfirmedAdminPassword {
    param([string]$UserName)

    while ($true) {
        $firstSecure = Read-Host "Crie a senha inicial do usuario '$UserName' (minimo de 8 caracteres)" -AsSecureString
        $first = ConvertFrom-SecureValue $firstSecure
        if ($first.Length -lt 8) {
            Write-Warning "A senha nao pode ficar vazia e precisa ter pelo menos 8 caracteres. Tente novamente."
            continue
        }

        $confirmSecure = Read-Host "Digite a mesma senha novamente para confirmar" -AsSecureString
        $confirm = ConvertFrom-SecureValue $confirmSecure
        if ($first -cne $confirm) {
            Write-Warning "As senhas nao coincidem. Tente novamente."
            $first = $null
            $confirm = $null
            continue
        }

        $confirm = $null
        return $first
    }
}

function Invoke-Checked {
    param([string]$FilePath, [string[]]$Arguments, [string]$FailureMessage)
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$FailureMessage (codigo $LASTEXITCODE)."
    }
}

function Protect-SensitiveFile {
    param([string]$Path)
    & icacls.exe $Path "/inheritance:r" "/grant:r" "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Nao foi possivel restringir as permissoes do arquivo sensivel '$Path'."
    }
}

function Find-Python312 {
    $candidates = @(
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:LocalAppData "Programs\Python\Python312\python.exe")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) { return $candidate }
    }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        $resolvedPython = (& $py.Source -3.12 -c "import sys; print(sys.executable)" 2>$null | Select-Object -Last 1)
        if ($LASTEXITCODE -eq 0 -and $resolvedPython -and (Test-Path -LiteralPath $resolvedPython.Trim())) {
            return $resolvedPython.Trim()
        }
    }
    return $null
}

function Find-Psql {
    $command = Get-Command psql.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $items = @(Get-ChildItem -Path "C:\Program Files\PostgreSQL\*\bin\psql.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)
    if ($items.Count) { return $items[0].FullName }
    return $null
}

function Install-Prerequisite {
    param([string[]]$Arguments, [string]$Description)
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "$Description nao encontrado e o winget nao esta disponivel para instala-lo automaticamente."
    }
    Write-Host "Instalando $Description..."
    Invoke-Checked -FilePath $winget.Source -Arguments $Arguments -FailureMessage "Falha ao instalar $Description"
}

function Get-ServerIPv4 {
    $defaultRoutes = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Sort-Object RouteMetric)
    foreach ($route in $defaultRoutes) {
        $address = Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike "169.254.*" -and $_.IPAddress -notlike "127.*" } |
            Select-Object -First 1
        if ($address) { return $address.IPAddress }
    }
    return $null
}

function Test-TcpPort {
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1200)
    $client = New-Object Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch { return $false } finally { $client.Dispose() }
}

function Copy-Application {
    param([string]$Source, [string]$Destination)
    $sourceFull = [IO.Path]::GetFullPath($Source).TrimEnd('\')
    $destinationFull = [IO.Path]::GetFullPath($Destination).TrimEnd('\')
    if ($sourceFull -ieq $destinationFull) { return }

    New-Item -ItemType Directory -Path $destinationFull -Force | Out-Null
    $excludedDirs = @(".git", ".venv", ".venv_codex", "__pycache__", "backups", "logs", "media", "staticfiles", "pgdata_codex", ".run")
    $excludedFiles = @(".env", ".env.*", "db.sqlite3", "db.sqlite3-*", "*.log", "codex_run_local_launcher.ps1")
    $arguments = @($sourceFull, $destinationFull, "/E", "/R:2", "/W:2", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/XD") + $excludedDirs + @("/XF") + $excludedFiles
    & robocopy.exe @arguments
    if ($LASTEXITCODE -gt 7) { throw "Falha ao copiar o sistema para '$destinationFull' (robocopy $LASTEXITCODE)." }
}

function Import-EnvFile {
    param([string]$Path)
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { return }
        $parts = $line.Split("=", 2)
        [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim().Trim("'").Trim('"'), "Process")
    }
}

if (-not (Test-Administrator)) {
    Restart-Elevated
    exit 0
}

if ($Dominio -notmatch '^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$') {
    throw "Dominio invalido: '$Dominio'. Informe somente o nome, sem http:// ou barras."
}
foreach ($dbIdentifier in @($NomeBanco, $UsuarioBanco)) {
    if ($dbIdentifier -notmatch '^[a-z][a-z0-9_]{2,62}$') {
        throw "Nome de banco/usuario invalido: '$dbIdentifier'. Use letras minusculas, numeros e sublinhado."
    }
}
if ($UsuarioAdministrador -notmatch '^[A-Za-z0-9_.@+-]{3,150}$') {
    throw "Usuario administrador invalido."
}

$sourceRoot = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot "manage.py"))) {
    throw "Execute este instalador a partir da pasta raiz do projeto, onde esta o manage.py."
}

$installRoot = [IO.Path]::GetFullPath($DiretorioInstalacao)
$existingEnv = Join-Path $installRoot ".env.local"
if ((Test-Path -LiteralPath $existingEnv) -and -not $AtualizarExistente) {
    throw "Ja existe uma instalacao em '$installRoot'. Para atualiza-la conscientemente, use -AtualizarExistente. Nenhum dado foi alterado."
}
if ((Test-Path -LiteralPath (Join-Path $installRoot "manage.py")) -and -not $AtualizarExistente -and ([IO.Path]::GetFullPath($sourceRoot) -ine $installRoot)) {
    throw "A pasta '$installRoot' ja contem um sistema. Use outra pasta ou -AtualizarExistente."
}

$existingSettings = @{}
if ((Test-Path -LiteralPath $existingEnv) -and $AtualizarExistente) {
    Get-Content -LiteralPath $existingEnv | ForEach-Object {
        if ($_ -match '^([^#=]+)=(.*)$') { $existingSettings[$matches[1].Trim()] = $matches[2].Trim() }
    }
    if ($existingSettings["DJANGO_DB_NAME"]) { $NomeBanco = $existingSettings["DJANGO_DB_NAME"] }
    if ($existingSettings["DJANGO_DB_USER"]) { $UsuarioBanco = $existingSettings["DJANGO_DB_USER"] }
    if ($existingSettings["DJANGO_DB_PORT"]) { $PortaPostgres = [int]$existingSettings["DJANGO_DB_PORT"] }
}
$resumeWithAppCredentials = (
    $AtualizarExistente -and
    $existingSettings["DJANGO_DB_NAME"] -and
    $existingSettings["DJANGO_DB_USER"] -and
    $existingSettings["DJANGO_DB_PASSWORD"]
)
foreach ($dbIdentifier in @($NomeBanco, $UsuarioBanco)) {
    if ($dbIdentifier -notmatch '^[a-z][a-z0-9_]{2,62}$') {
        throw "Nome de banco/usuario salvo e invalido: '$dbIdentifier'."
    }
}

$taskName = "ABGestServidorLocal"
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $stopDeadline = (Get-Date).AddSeconds(15)
    while ((Test-TcpPort -HostName "127.0.0.1" -Port 80) -and (Get-Date) -lt $stopDeadline) {
        Start-Sleep -Milliseconds 500
    }
}
$port80Owner = @(Get-NetTCPConnection -LocalPort 80 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
if ($port80Owner.Count) {
    throw "A porta 80 ja esta em uso pelo processo PID $($port80Owner -join ', '). Libere a porta antes de instalar o ABGest."
}

$postgresAdminPassword = $null
$postgresAdminPasswordGenerated = ""
$python = Find-Python312
if (-not $python) {
    if ($NaoInstalarPreRequisitos) { throw "Python 3.12 nao encontrado." }
    Install-Prerequisite -Description "Python 3.12" -Arguments @(
        "install", "--id", "Python.Python.3.12", "--exact", "--silent", "--scope", "machine",
        "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"
    )
    $python = Find-Python312
    if (-not $python) { throw "Python 3.12 foi instalado, mas nao foi localizado. Reinicie o computador e execute o instalador novamente." }
}

$psql = Find-Psql
if (-not $psql) {
    if ($NaoInstalarPreRequisitos) { throw "PostgreSQL 16 nao encontrado." }
    $postgresAdminPassword = New-RandomSecret -Bytes 30
    $postgresAdminPasswordGenerated = $postgresAdminPassword
    $override = "--mode unattended --unattendedmodeui none --superpassword `"$postgresAdminPassword`" --serverport $PortaPostgres --servicename postgresql-x64-16 --enable-components server,commandlinetools"
    Install-Prerequisite -Description "PostgreSQL 16" -Arguments @(
        "install", "--id", "PostgreSQL.PostgreSQL.16", "--exact", "--silent", "--scope", "machine",
        "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity", "--override", $override
    )
    $psql = Find-Psql
    if (-not $psql) { throw "PostgreSQL foi instalado, mas o psql.exe nao foi localizado. Reinicie o computador e execute novamente." }
}

$postgresService = Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "postgresql*" } | Sort-Object Name -Descending | Select-Object -First 1
if (-not $postgresService) { throw "Servico do PostgreSQL nao encontrado." }
Set-Service -Name $postgresService.Name -StartupType Automatic
if ($postgresService.Status -ne "Running") { Start-Service -Name $postgresService.Name }

$deadline = (Get-Date).AddSeconds(60)
while (-not (Test-TcpPort -HostName "127.0.0.1" -Port $PortaPostgres)) {
    if ((Get-Date) -ge $deadline) { throw "PostgreSQL nao respondeu na porta $PortaPostgres." }
    Start-Sleep -Seconds 2
}

$appDbPassword = if ($existingSettings["DJANGO_DB_PASSWORD"]) {
    $existingSettings["DJANGO_DB_PASSWORD"]
} else { New-RandomSecret -Bytes 30 }

if ($resumeWithAppCredentials) {
    $env:PGPASSWORD = $appDbPassword
    try {
        $resumeOutput = & $psql -h 127.0.0.1 -p $PortaPostgres -U $UsuarioBanco -d $NomeBanco -tAc "SELECT 1" 2>&1
        if ($LASTEXITCODE -ne 0 -or (($resumeOutput | Out-String).Trim() -ne "1")) {
            throw "A instalacao existente foi encontrada, mas o banco nao aceitou as credenciais salvas. Nenhum dado foi alterado."
        }
        Write-Host "Instalacao existente validada. Retomando sem solicitar a senha tecnica do PostgreSQL..."
    } finally {
        Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    }
} else {
    if (-not $postgresAdminPassword) {
        $secureAdminPassword = Read-Host "Digite a senha do usuario postgres criada na instalacao do PostgreSQL" -AsSecureString
        $postgresAdminPassword = ConvertFrom-SecureValue $secureAdminPassword
        if (-not $postgresAdminPassword) { throw "A senha do PostgreSQL e obrigatoria." }
    }

    $env:PGPASSWORD = $postgresAdminPassword
    try {
        $testOutput = & $psql -h 127.0.0.1 -p $PortaPostgres -U postgres -d postgres -tAc "SELECT 1" 2>&1
        if ($LASTEXITCODE -ne 0 -or (($testOutput | Out-String).Trim() -ne "1")) {
            throw "Nao foi possivel autenticar no PostgreSQL como usuario postgres. Confira a senha."
        }

        $roleExists = (& $psql -h 127.0.0.1 -p $PortaPostgres -U postgres -d postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='$UsuarioBanco'" 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Falha ao consultar usuarios do PostgreSQL." }
        $dbExists = (& $psql -h 127.0.0.1 -p $PortaPostgres -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$NomeBanco'" 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Falha ao consultar bancos do PostgreSQL." }
        if (-not $AtualizarExistente -and ($roleExists -eq "1" -or $dbExists -eq "1")) {
            throw "O banco ou usuario '$NomeBanco/$UsuarioBanco' ja existe. Nada foi sobrescrito. Use nomes diferentes ou -AtualizarExistente."
        }

        if ($roleExists -eq "1") {
            Invoke-Checked -FilePath $psql -Arguments @("-h", "127.0.0.1", "-p", "$PortaPostgres", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "ALTER ROLE `"$UsuarioBanco`" WITH LOGIN PASSWORD '$appDbPassword'") -FailureMessage "Falha ao atualizar o usuario do banco"
        } else {
            Invoke-Checked -FilePath $psql -Arguments @("-h", "127.0.0.1", "-p", "$PortaPostgres", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "CREATE ROLE `"$UsuarioBanco`" LOGIN PASSWORD '$appDbPassword'") -FailureMessage "Falha ao criar o usuario do banco"
        }

        if ($dbExists -ne "1") {
            Invoke-Checked -FilePath $psql -Arguments @("-h", "127.0.0.1", "-p", "$PortaPostgres", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "CREATE DATABASE `"$NomeBanco`" OWNER `"$UsuarioBanco`"") -FailureMessage "Falha ao criar o banco"
        }
        Invoke-Checked -FilePath $psql -Arguments @("-h", "127.0.0.1", "-p", "$PortaPostgres", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "ALTER DATABASE `"$NomeBanco`" OWNER TO `"$UsuarioBanco`"") -FailureMessage "Falha ao definir o proprietario do banco"
    } finally {
        Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
        $postgresAdminPassword = $null
    }
}

Copy-Application -Source $sourceRoot -Destination $installRoot
New-Item -ItemType Directory -Path (Join-Path $installRoot "backups"), (Join-Path $installRoot "media"), (Join-Path $installRoot "logs") -Force | Out-Null

if (-not $IpServidor) { $IpServidor = Get-ServerIPv4 }
$parsedIp = $null
if (-not $IpServidor -or -not [Net.IPAddress]::TryParse($IpServidor, [ref]$parsedIp)) {
    throw "Nao foi possivel identificar o IP local. Execute novamente com -IpServidor 192.168.x.x."
}

$secretKey = if ($existingSettings["DJANGO_SECRET_KEY"]) { $existingSettings["DJANGO_SECRET_KEY"] } else { New-RandomSecret -Bytes 50 }
$recoveryKey = if ($existingSettings["DJANGO_LOCAL_RECOVERY_KEY"]) { $existingSettings["DJANGO_LOCAL_RECOVERY_KEY"] } else { New-RandomSecret -Bytes 24 }
$appPasswordFinal = if ($existingSettings["DJANGO_DB_PASSWORD"]) { $existingSettings["DJANGO_DB_PASSWORD"] } else { $appDbPassword }
$envPath = Join-Path $installRoot ".env.local"
@(
    "# Instalacao local da loja - nao compartilhar",
    "DJANGO_DEBUG=0",
    "DJANGO_LOCAL_NETWORK_MODE=1",
    "DJANGO_ENVIRONMENT=Loja local",
    "DJANGO_SECRET_KEY=$secretKey",
    "DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost,$IpServidor,$Dominio",
    "DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1,http://localhost,http://$IpServidor,http://$Dominio",
    "DJANGO_DB_ENGINE=postgres",
    "DJANGO_DB_NAME=$NomeBanco",
    "DJANGO_DB_USER=$UsuarioBanco",
    "DJANGO_DB_PASSWORD=$appPasswordFinal",
    "DJANGO_DB_HOST=127.0.0.1",
    "DJANGO_DB_PORT=$PortaPostgres",
    "DJANGO_DB_CONN_MAX_AGE=60",
    "DJANGO_DB_CONNECT_TIMEOUT=5",
    "DJANGO_DB_SSLMODE=disable",
    "DJANGO_TENANT_CONTEXT_ENABLED=1",
    "DJANGO_SETUP_GATE_ENABLED=1",
    "DJANGO_LOCAL_RECOVERY_KEY=$recoveryKey",
    "DJANGO_SESSION_COOKIE_AGE=28800",
    "DJANGO_SESSION_EXPIRE_AT_BROWSER_CLOSE=1",
    "DJANGO_CLEAR_SESSIONS_ON_SERVER_START=0"
) | Set-Content -LiteralPath $envPath -Encoding UTF8
Protect-SensitiveFile -Path $envPath

$venvPython = Join-Path $installRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    if ((Split-Path -Leaf $python) -ieq "py.exe") {
        Invoke-Checked -FilePath $python -Arguments @("-3.12", "-m", "venv", (Join-Path $installRoot ".venv")) -FailureMessage "Falha ao criar o ambiente Python"
    } else {
        Invoke-Checked -FilePath $python -Arguments @("-m", "venv", (Join-Path $installRoot ".venv")) -FailureMessage "Falha ao criar o ambiente Python"
    }
}

Invoke-Checked -FilePath $venvPython -Arguments @("-m", "pip", "install", "--upgrade", "pip") -FailureMessage "Falha ao atualizar o pip"
Invoke-Checked -FilePath $venvPython -Arguments @("-m", "pip", "install", "-r", (Join-Path $installRoot "requirements.txt")) -FailureMessage "Falha ao instalar as dependencias"

Import-EnvFile -Path $envPath
Push-Location $installRoot
try {
    Invoke-Checked -FilePath $venvPython -Arguments @("manage.py", "migrate", "--noinput") -FailureMessage "Falha nas migracoes"
    Invoke-Checked -FilePath $venvPython -Arguments @("manage.py", "collectstatic", "--noinput") -FailureMessage "Falha ao preparar arquivos estaticos"
    Invoke-Checked -FilePath $venvPython -Arguments @("manage.py", "check") -FailureMessage "Falha na validacao do Django"
    Invoke-Checked -FilePath $venvPython -Arguments @("manage.py", "check_postgres_ready", "--check-connection") -FailureMessage "Falha na validacao do PostgreSQL"

    $adminExists = (& $venvPython manage.py shell -c "from django.contrib.auth import get_user_model; print(int(get_user_model().objects.filter(username='$UsuarioAdministrador').exists()))" 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Falha ao verificar o administrador inicial." }
    if ($adminExists -ne "1") {
        $adminPassword = Read-ConfirmedAdminPassword -UserName $UsuarioAdministrador
        $adminEmailFinal = if ($EmailAdministrador) { $EmailAdministrador } else { "admin@abgest.local" }
        $env:DJANGO_SUPERUSER_PASSWORD = $adminPassword
        $env:DJANGO_SUPERUSER_EMAIL = $adminEmailFinal
        try {
            Invoke-Checked -FilePath $venvPython -Arguments @("manage.py", "createsuperuser", "--noinput", "--username", $UsuarioAdministrador, "--email", $adminEmailFinal) -FailureMessage "Falha ao criar o administrador"
        } finally {
            Remove-Item Env:DJANGO_SUPERUSER_PASSWORD -ErrorAction SilentlyContinue
            Remove-Item Env:DJANGO_SUPERUSER_EMAIL -ErrorAction SilentlyContinue
            $adminPassword = $null
        }
    }

    Invoke-Checked -FilePath $venvPython -Arguments @(
        "manage.py", "shell", "-c",
        "from datetime import time; from configuracoes.models import PoliticaBackup; PoliticaBackup.objects.update_or_create(pk=1, defaults={'ativo': True, 'horario': time(23, 0)})"
    ) -FailureMessage "Falha ao ativar o backup diario"
} finally {
    Pop-Location
}

$serverScript = Join-Path $installRoot "iniciar_servidor_loja.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$serverScript`"" -WorkingDirectory $installRoot
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

$backupInstaller = Join-Path $installRoot "instalar_backup_agendado.ps1"
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $backupInstaller -TaskName "ABGestBackupDiario"
if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar a rotina de backup." }

$firewallName = "ABGest Local HTTP"
if (-not (Get-NetFirewallRule -DisplayName $firewallName -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $firewallName -Direction Inbound -Action Allow -Protocol TCP -LocalPort 80 -Profile Any -RemoteAddress LocalSubnet | Out-Null
} else {
    Enable-NetFirewallRule -DisplayName $firewallName | Out-Null
}

& (Join-Path $installRoot "configurar_cliente_loja.ps1") -IpServidor $IpServidor -Dominio $Dominio -NaoAbrirNavegador

Start-ScheduledTask -TaskName $taskName
$deadline = (Get-Date).AddSeconds(60)
while (-not (Test-TcpPort -HostName "127.0.0.1" -Port 80)) {
    if ((Get-Date) -ge $deadline) {
        $logPath = Join-Path $installRoot "logs\servidor-loja.log"
        throw "O sistema nao respondeu na porta 80. Consulte o log: $logPath"
    }
    Start-Sleep -Seconds 2
}

$installBase = Split-Path $installRoot -Parent
$credentialsPath = Join-Path $installBase "CREDENCIAIS-RECUPERACAO.txt"
if (-not (Test-Path -LiteralPath $credentialsPath)) {
    $credentialLines = @(
        "ABGest - credenciais tecnicas de recuperacao",
        "NAO COMPARTILHE ESTE ARQUIVO.",
        "Chave de recuperacao local: $recoveryKey",
        "Banco: $NomeBanco",
        "Usuario tecnico do banco: $UsuarioBanco",
        "Senha tecnica do banco: $appPasswordFinal"
    )
    if ($postgresAdminPasswordGenerated) {
        $credentialLines += "Senha do administrador postgres: $postgresAdminPasswordGenerated"
    }
    $credentialLines | Set-Content -LiteralPath $credentialsPath -Encoding UTF8
    Protect-SensitiveFile -Path $credentialsPath
}

$summaryPath = Join-Path $installBase "INSTALACAO-CONCLUIDA.txt"
@(
    "ABGest - instalacao local concluida",
    "Data: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
    "Endereco: http://$Dominio/",
    "IP do servidor: $IpServidor",
    "Usuario administrador: $UsuarioAdministrador",
    "Banco independente: $NomeBanco",
    "Pasta do sistema: $installRoot",
    "Credenciais de recuperacao (somente administradores): $credentialsPath",
    "Script para os outros PCs: $(Join-Path $installRoot 'configurar_cliente_loja.ps1')",
    "IMPORTANTE: reserve o IP $IpServidor no roteador para ele nao mudar."
) | Set-Content -LiteralPath $summaryPath -Encoding UTF8

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "ABGest instalado com sucesso." -ForegroundColor Green
Write-Host "Endereco: http://$Dominio/"
Write-Host "Administrador: $UsuarioAdministrador"
Write-Host "IP que deve ser reservado no roteador: $IpServidor"
Write-Host "Resumo: $summaryPath"
Write-Host "Credenciais de recuperacao: $credentialsPath"
Write-Host "============================================================" -ForegroundColor Green
Start-Process "http://$Dominio/"
