# Instalacao automatizada de uma nova loja local

Este fluxo cria uma instalacao independente do ABGest em um computador Windows.
Ele nao copia banco, clientes, estoque, caixa, anexos ou configuracoes de outra loja.

## Resultado

- sistema instalado em `C:\ABGest\assistencia`;
- PostgreSQL proprio, com banco e usuario exclusivos;
- ambiente virtual Python e dependencias preparados;
- migracoes e arquivos estaticos aplicados;
- primeiro administrador criado;
- sistema iniciado automaticamente com o Windows;
- acesso local em `http://sistema.abtechservice.com.br/`;
- firewall limitado a computadores da rede local;
- backup diario habilitado para 23:00;
- atalho `ABGest` na area de trabalho.

O endereco funciona localmente porque cada computador recebe uma entrada no arquivo
`hosts` apontando o dominio para o IP do servidor daquela loja. Duas lojas em redes
diferentes podem usar o mesmo nome e manter bancos totalmente separados.

## Antes de comecar

1. Use Windows 10 ou 11 atualizado.
2. Conecte o futuro servidor por cabo de rede, se possivel.
3. Copie ou clone somente o codigo do projeto para o computador novo.
4. Garanta acesso a internet durante a primeira instalacao.
5. Nao copie `.env.local`, `.env.postgres.local`, `media`, `backups`, `db.sqlite3`
   ou `pgdata_codex` da outra loja.

O instalador tenta instalar Python 3.12 e PostgreSQL 16 pelo `winget` quando eles
nao estiverem presentes. O instalador oficial do PostgreSQL e executado em modo
nao interativo.

## Instalar o servidor

Abra o PowerShell na pasta que contem `manage.py` e execute:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\instalar_loja_local.ps1
```

O Windows pedira permissao de administrador. Durante o processo, o instalador pode
pedir:

- a senha atual do usuario `postgres`, se o PostgreSQL ja estava instalado;
- a senha que sera usada pelo administrador inicial `admin`.

Se nenhum e-mail de administrador for informado por parametro, o instalador usa o
endereco tecnico local `admin@abgest.local` para concluir a criacao do usuario.

Ao terminar, o navegador abre em:

```text
http://sistema.abtechservice.com.br/
```

Entre com `admin` e conclua o assistente da empresa. O resumo da instalacao fica em:

```text
C:\ABGest\INSTALACAO-CONCLUIDA.txt
```

As chaves tecnicas e de recuperacao ficam em
`C:\ABGest\CREDENCIAIS-RECUPERACAO.txt`. O instalador restringe esse arquivo ao
SYSTEM e aos administradores do Windows. Guarde tambem uma copia segura fora do
computador, pois ela pode ser necessaria em uma recuperacao de emergencia.

## Configurar outro computador da loja

No servidor, descubra o IP registrado no arquivo de resumo. No computador cliente,
copie `configurar_cliente_loja.ps1` e execute:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\configurar_cliente_loja.ps1 `
  -IpServidor 192.168.1.50
```

O script pede permissao de administrador, registra o endereco, cria um atalho na
area de trabalho e abre o navegador.

## Passo manual obrigatorio no roteador

Reserve o IP do servidor no DHCP do roteador. Sem essa reserva, o IP pode mudar e os
atalhos dos computadores clientes deixarao de localizar o sistema. O IP exato aparece
no resumo da instalacao.

## Atualizar uma instalacao existente

Depois de colocar codigo novo na pasta de origem, execute conscientemente:

```powershell
powershell.exe -ExecutionPolicy Bypass -File .\instalar_loja_local.ps1 -AtualizarExistente
```

Esse modo preserva banco, senha do banco, chave secreta e chave de recuperacao. Sem
`-AtualizarExistente`, o instalador aborta ao encontrar uma instalacao ou banco ja
existente.

Se a primeira execucao for interrompida na criacao da senha do administrador, baixe
a versao atual do instalador e execute novamente com `-AtualizarExistente`. A retomada
valida o banco pelas credenciais ja gravadas e nao pede a senha tecnica do PostgreSQL.

## Diagnostico

- tarefa do servidor: `ABGestServidorLocal`;
- tarefa de backup: `ABGestBackupDiario`;
- log do servidor: `C:\ABGest\assistencia\logs\servidor-loja.log`;
- saida do Waitress: `C:\ABGest\assistencia\logs\servidor-loja-saida.log`;
- diagnostico do Waitress: `C:\ABGest\assistencia\logs\servidor-loja-erro.log`;
- configuracao local: `C:\ABGest\assistencia\.env.local`;
- credenciais tecnicas: `C:\ABGest\CREDENCIAIS-RECUPERACAO.txt`;
- backup do arquivo `hosts`: `C:\Windows\System32\drivers\etc\hosts.abgest.bak`.

O acesso usa HTTP somente dentro da rede local. Nao encaminhe a porta 80 no roteador
e nao exponha diretamente esse servidor na internet.
