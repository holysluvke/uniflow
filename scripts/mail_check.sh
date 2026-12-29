#!/bin/bash
set -eu
cd "$HOME/uniflow"
exec venv/bin/python - <<'PY'
import json
import sys
from pathlib import Path
from dotenv import load_dotenv
from uniflow.mail_state import scan

load_dotenv(Path.home() / ".hermes" / ".env", override=True, interpolate=False)
try:
    print(json.dumps({"wakeAgent": scan()}))
except Exception as exc:
    print("Ошибка проверки почты:", type(exc).__name__, file=sys.stderr)
    print('{"wakeAgent":false}')
PY
