param(
    [string]$EnvPath = ".env.local",
    [int]$PortaHttp = 80,
    [int]$EsperaBancoSegundos = 120
)

$ErrorActionPreference = "Stop"

function Import-EnvFile {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Arquivo de ambiente nao encontrado: $Path"
    }

    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) {
            return
        }
        $parts = $line.Split("=", 2)
        [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim().Trim("'").Trim('"'), "Process")
    }
}

function Test-TcpPort {
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1000)

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            return $false
        }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

$projectRoot = $PSScriptRoot
$envFile = Join-Path $projectRoot $EnvPath
$waitress = Join-Path $projectRoot ".venv\Scripts\waitress-serve.exe"
$logsDir = Join-Path $projectRoot "logs"
$logFile = Join-Path $logsDir "servidor-loja.log"
$stdoutLog = Join-Path $logsDir "servidor-loja-saida.log"
$stderrLog = Join-Path $logsDir "servidor-loja-erro.log"

New-Item -ItemType Directory -Path $logsDir -Force | Out-Null
if ((Test-Path -LiteralPath $logFile) -and (Get-Item -LiteralPath $logFile).Length -gt 10MB) {
    Move-Item -LiteralPath $logFile -Destination (Join-Path $logsDir "servidor-loja-anterior.log") -Force
}

Import-EnvFile -Path $envFile

if (-not (Test-Path -LiteralPath $waitress)) {
    throw "Waitress nao encontrado em '$waitress'. Execute novamente o instalador da loja."
}

$dbHost = if ($env:DJANGO_DB_HOST) { $env:DJANGO_DB_HOST } else { "127.0.0.1" }
$dbPort = if ($env:DJANGO_DB_PORT) { [int]$env:DJANGO_DB_PORT } else { 5432 }
$deadline = (Get-Date).AddSeconds($EsperaBancoSegundos)
while (-not (Test-TcpPort -HostName $dbHost -Port $dbPort)) {
    if ((Get-Date) -ge $deadline) {
        throw "PostgreSQL nao respondeu em ${dbHost}:$dbPort apos $EsperaBancoSegundos segundos."
    }
    Start-Sleep -Seconds 3
}

Set-Location -LiteralPath $projectRoot
"[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Iniciando ABGest na porta $PortaHttp." | Add-Content -LiteralPath $logFile
$waitressArgs = @(
    "--listen=0.0.0.0:$PortaHttp",
    "--threads=8",
    "--channel-timeout=120",
    "assistencia.wsgi:application"
)

# O Waitress registra mensagens INFO no stderr. Start-Process mantem esse canal
# separado, evitando que o Windows PowerShell 5.1 trate uma mensagem normal de
# inicializacao como NativeCommandError e encerre o servidor.
$serverProcess = Start-Process `
    -FilePath $waitress `
    -ArgumentList $waitressArgs `
    -WorkingDirectory $projectRoot `
    -NoNewWindow `
    -Wait `
    -PassThru `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog

exit $serverProcess.ExitCode
