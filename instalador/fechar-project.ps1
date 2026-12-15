# Fecha o PROJECT se estiver aberto a partir desta pasta (para poder atualizar os arquivos)
param([string]$Pasta)
Get-Process pythonw, python -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($Pasta, [StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force -ErrorAction SilentlyContinue
exit 0
