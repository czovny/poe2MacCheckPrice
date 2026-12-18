#!/bin/zsh
# Sobe tudo: overlay de preço (Cmd/Ctrl+C no item) + barra do baú.
#   ./start.sh          os dois juntos neste terminal (Ctrl+C fecha os dois)
#   ./start.sh price    só o overlay de preço
#   ./start.sh stash    só a barra do baú
#   ./start.sh scan     varre o baú uma vez e imprime a tabela (sem overlay)
#   ./start.sh offline  barra do baú com dados de exemplo, sem tocar na API
cd "$(dirname "$0")"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "Os overlays só funcionam no macOS. No Linux/Windows use: python3 stash_pricer.py"; exit 1
fi
if [[ ! -f config.json ]]; then
  cp config.example.json config.json && chmod 600 config.json
  echo "Criei o config.json. Preencha os campos marcados PREENCHA (veja o README) e rode de novo."
  exit 1
fi
if grep -q '"PREENCHA' config.json; then
  echo "O config.json ainda tem campos PREENCHA. Veja a seção Configuração do README."; exit 1
fi

[[ -d .venv ]] || python3 -m venv .venv
if ! .venv/bin/python -c "import objc, AppKit, Quartz, ApplicationServices" 2>/dev/null; then
  echo "Instalando dependências (só na primeira vez)…"
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt || exit 1
fi
PY=.venv/bin/python

case "${1:-all}" in
  price)   exec $PY price_overlay.py ;;
  stash)   exec $PY stash_overlay.py "${@:2}" ;;
  scan)    exec $PY stash_pricer.py "${@:2}" ;;
  offline) exec $PY stash_overlay.py --offline ;;
  all)
    $PY price_overlay.py & P1=$!
    sleep 1
    $PY stash_overlay.py & P2=$!
    trap 'kill $P1 $P2 2>/dev/null; wait; exit 0' INT TERM
    echo "Overlay de preço e barra do baú rodando. Ctrl+C fecha os dois."
    wait $P1 $P2
    kill $P1 $P2 2>/dev/null ;;
  *) echo "uso: ./start.sh [all|price|stash|scan|offline]"; exit 1 ;;
esac
