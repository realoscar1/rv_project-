#!/bin/bash
# MobiLink launcher for macOS (Finder or Terminal).
cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

echo "MobiLink - Lab Operations Center"
if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    echo "Python 3.10+ necessario para o backend: https://www.python.org/downloads/macos/"
    echo "A abrir apenas a demonstracao visual (sem backend)."
    open index.html
    exit $?
fi

echo "A selecionar uma porta livre. O navegador abre automaticamente."
echo "Para terminar, prime Ctrl+C."
python3 web_dashboard.py --port 0 --open-browser "$@"
status=$?
if [ "$status" -ne 0 ]; then
    echo "O servidor terminou com codigo $status."
    if [ -t 0 ]; then
        read -r -p "Prime Enter para sair..." _
    fi
fi
exit "$status"
