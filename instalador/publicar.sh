#!/usr/bin/env bash
# Publica uma versão nova do PROJECT no repositório público de versões.
#   1. Suba o número em project.py (VERSAO = "x.y.z").
#   2. Escreva o que mudou em instalador/NOTAS.txt (uma linha por item).
#   3. ./instalador/publicar.sh
# Os PROJECTs instalados veem a versão nova ao abrir (ou em até 6 horas) e instalam com um clique.
set -euo pipefail
AQUI="$(cd "$(dirname "$0")" && pwd)"; RAIZ="$(dirname "$AQUI")"
VERSOES="${VERSOES_DIR:-$(dirname "$RAIZ")/project-qualitas-versoes}"
REPO_URL="${VERSOES_URL:-https://github.com/joaopdecastro/project-qualitas-versoes}"
RAW="${VERSOES_RAW:-https://raw.githubusercontent.com/joaopdecastro/project-qualitas-versoes/main}"
VERSAO="$(sed -n 's/^VERSAO = "\(.*\)"/\1/p' "$RAIZ/project.py")"
[[ "$VERSAO" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "VERSAO inválida em project.py: '$VERSAO'"; exit 1; }
[ -s "$AQUI/NOTAS.txt" ] || { echo "Escreva o que mudou em instalador/NOTAS.txt"; exit 1; }
[ -d "$VERSOES/.git" ] || { echo "Clone o repositório de versões em $VERSOES (ou defina VERSOES_DIR)"; exit 1; }
if [ -f "$VERSOES/versao.json" ]; then
  ATUAL="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["versao"])' "$VERSOES/versao.json")"
  python3 - "$VERSAO" "$ATUAL" <<'PY' || { echo "A versão $VERSAO não é maior que a publicada ($ATUAL). Suba o número em project.py."; exit 1; }
import re,sys
t=lambda v: tuple(int(x) for x in re.findall(r"\d+", v))
sys.exit(0 if t(sys.argv[1]) > t(sys.argv[2]) else 1)
PY
fi
"$AQUI/montar.sh"
EXE="PROJECT-Instalador-$VERSAO.exe"
( cd "$VERSOES" && git pull -q --ff-only 2>/dev/null || true; rm -f PROJECT-Instalador-*.exe )
cp "$AQUI/build/PROJECT-Instalador.exe" "$VERSOES/$EXE"
cp "$AQUI/build/PROJECT-Instalador.exe" "$VERSOES/PROJECT-Instalador.exe"
SHA="$(sha256sum "$VERSOES/$EXE" | cut -d' ' -f1)"
python3 - "$VERSAO" "$RAW/$EXE" "$SHA" "$AQUI/NOTAS.txt" "$VERSOES/versao.json" <<'PY'
import json, sys, datetime
versao, url, sha, notas, saida = sys.argv[1:]
itens = [l.strip().lstrip("-•* ").strip() for l in open(notas, encoding="utf-8") if l.strip()]
json.dump({"versao": versao, "data": datetime.date.today().strftime("%d/%m/%Y"), "instalador": url, "sha256": sha, "notas": itens},
          open(saida, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PY
cat > "$VERSOES/README.md" <<MD
# PROJECT · versões

Instaladores do PROJECT (Qualitas Estrutural). O código fica em outro repositório, privado.

**Versão atual: $VERSAO** — [baixar o instalador]($REPO_URL/raw/main/PROJECT-Instalador.exe)

Quem já tem o PROJECT instalado não precisa baixar: o próprio programa avisa da versão nova e instala com um clique.
MD
cd "$VERSOES"
git add -A
git -c user.name="${GIT_NOME:-João}" -c user.email="${GIT_EMAIL:-joaopdecastro@users.noreply.github.com}" commit -qm "PROJECT $VERSAO"
git -c push.negotiate=true push -q -u origin main
echo "Publicada a versão $VERSAO ($SHA)"
