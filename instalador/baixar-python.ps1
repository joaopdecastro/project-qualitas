# Baixa o Python oficial (python.org), confere a integridade e descompacta em <Destino>\python
param([string]$Destino)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$url  = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embeddable-amd64.zip'
$hash = '156C7EEA90D58CD7E91A23F28A0056616B13E9F4CF4901B7B99B837B7848C6DA'
$zip  = Join-Path $env:TEMP 'project-python-3.12.10.zip'
try {
  Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
  $h = (Get-FileHash $zip -Algorithm SHA256).Hash
  if ($h -ne $hash) { Remove-Item $zip -Force; exit 2 }
  $alvo = Join-Path $Destino 'python'
  if (Test-Path $alvo) { Remove-Item $alvo -Recurse -Force }
  Expand-Archive -Path $zip -DestinationPath $alvo -Force
  Remove-Item $zip -Force
  exit 0
} catch {
  exit 1
}
