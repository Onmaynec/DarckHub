#!/bin/sh
set -eu
cd "$(dirname "$0")"
if ! python3 -c "import cryptography.fernet, waitress" >/dev/null 2>&1; then
  echo "Установите зависимости: python3 -m pip install -r requirements.txt" >&2
  exit 1
fi
exec python3 -m darckhub serve "$@"
