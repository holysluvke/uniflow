#!/bin/bash
set -eu
cd "$HOME/uniflow"
exec venv/bin/python - <<'PY'
import json
from pathlib import Path
from dotenv import load_dotenv
from uniflow.mail_state import scan

load_dotenv(Path.home() / ".hermes" / ".env", override=True)
try:
    print(json.dumps({"wakeAgent": scan()}))
except Exception as exc:
    import sys
    print("Ошибка проверки почты:", type(exc).__name__, file=sys.stderr)
    print('{"wakeAgent":false}')
PY
