param(
    [Parameter(Mandatory = $true)]
    [string]$IpServidor,
    [string]$Dominio = "sistema.abtechservice.com.br",
    [switch]$NaoAbrirNavegador
)

$ErrorActionPreference = "Stop"

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-Argument {
    param([string]$Value)
    return '"' + ($Value -replace '"', '\"') + '"'
}

if (-not (Test-Administrator)) {
    $argsElevated = @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Quote-Argument $PSCommandPath),
        "-IpServidor", (Quote-Argument $IpServidor), "-Dominio", (Quote-Argument $Dominio)
    )
    if ($NaoAbrirNavegador) { $argsElevated += "-NaoAbrirNavegador" }
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argsElevated | Out-Null
    exit 0
}

$parsedIp = $null
if (-not [Net.IPAddress]::TryParse($IpServidor, [ref]$parsedIp) -or $parsedIp.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) {
    throw "IP do servidor invalido: '$IpServidor'."
}
if ($Dominio -notmatch '^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$') {
    throw "Dominio invalido: '$Dominio'. Informe somente o nome, sem http:// ou barras."
}

$hostsPath = Join-Path $env:SystemRoot "System32\drivers\etc\hosts"
$backupPath = "$hostsPath.abgest.bak"
if (-not (Test-Path -LiteralPath $backupPath)) {
    Copy-Item -LiteralPath $hostsPath -Destination $backupPath
}

$keptLines = @(Get-Content -LiteralPath $hostsPath | Where-Object {
    $activePart = ($_ -split "#", 2)[0].Trim()
    $tokens = @($activePart -split "\s+" | Where-Object { $_ })
    -not ($tokens.Count -gt 1 -and ($tokens[1..($tokens.Count - 1)] -contains $Dominio))
})
$keptLines += "$IpServidor`t$Dominio`t# ABGest Local"
$keptLines | Set-Content -LiteralPath $hostsPath -Encoding ASCII

ipconfig.exe /flushdns | Out-Null

$publicDesktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
$shortcutPath = Join-Path $publicDesktop "ABGest.url"
@(
    "[InternetShortcut]",
    "URL=http://$Dominio/",
    "IconFile=$env:SystemRoot\System32\SHELL32.dll",
    "IconIndex=220"
) | Set-Content -LiteralPath $shortcutPath -Encoding ASCII

$reachable = Test-NetConnection -ComputerName $IpServidor -Port 80 -InformationLevel Quiet -WarningAction SilentlyContinue
Write-Host ""
Write-Host "Acesso configurado neste computador."
Write-Host "Endereco: http://$Dominio/"
Write-Host "Atalho: $shortcutPath"
if (-not $reachable) {
    Write-Warning "O servidor ainda nao respondeu na porta 80. Confirme que ele esta ligado e na mesma rede."
}

if (-not $NaoAbrirNavegador) {
    Start-Process "http://$Dominio/"
}
