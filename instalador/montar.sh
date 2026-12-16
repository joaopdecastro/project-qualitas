#!/usr/bin/env bash
# Monta o PROJECT-Instalador.exe (roda em Linux com makensis, ou no Git Bash do Windows com NSIS instalado).
#   ./instalador/montar.sh              -> instalador que baixa o Python oficial durante a instalação
#   PYTHON_ZIP=python-3.12.10-embeddable-amd64.zip ./instalador/montar.sh
#                                       -> instalador completo, com o Python dentro (funciona sem internet)
set -euo pipefail
AQUI="$(cd "$(dirname "$0")" && pwd)"; RAIZ="$(dirname "$AQUI")"; B="$AQUI/build"
rm -rf "$B"; mkdir -p "$B/stage/lib" "$B/wheels"
cp -r "$RAIZ/pagina" "$RAIZ/project.py" "$RAIZ/painel.py" "$RAIZ/PROJECT.pyw" "$RAIZ/PROJECT.ico" "$RAIZ/LEIA-ME.txt" "$B/stage/"
cp "$RAIZ/config.exemplo.ini" "$B/stage/config.exemplo.ini"
# janela própria (pywebview + WebView2) e dependências, para Windows 64 bits / Python 3.12
pip download --no-deps --only-binary=:all: --platform win_amd64 --python-version 3.12 --implementation cp -d "$B/wheels" \
  "pywebview==6.2.1" "pythonnet==3.2.1" "clr_loader==0.3.1" "cffi==2.1.1" "pycparser" "bottle" "typing_extensions"
pip download --no-deps -d "$B/wheels" "proxy_tools==0.1.0"
( cd "$B/stage/lib" && for w in "$B"/wheels/*.whl; do unzip -qo "$w"; done \
  && tar xzf "$B"/wheels/proxy_tools-0.1.0.tar.gz && mv proxy_tools-0.1.0/proxy_tools . && rm -rf proxy_tools-0.1.0 )
if [ -n "${PYTHON_ZIP:-}" ]; then
  echo "156c7eea90d58cd7e91a23f28a0056616b13e9f4cf4901b7b99b837b7848c6da  $PYTHON_ZIP" | sha256sum -c -
  mkdir -p "$B/stage/python" && unzip -qo "$PYTHON_ZIP" -d "$B/stage/python"
fi
VERSAO="$(sed -n 's/^VERSAO = "\(.*\)"/\1/p' "$RAIZ/project.py")"
makensis -V2 -DVERSAO="$VERSAO" -DSTAGE="$B/stage" -DSAIDA="$B/PROJECT-Instalador.exe" "$AQUI/PROJECT.nsi"
echo "Pronto: $B/PROJECT-Instalador.exe (versão $VERSAO)"
