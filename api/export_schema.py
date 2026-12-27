import json
from pathlib import Path

from app.main import app

path = Path(__file__).resolve().parents[1] / "web" / "openapi.json"
path.write_text(json.dumps(app.openapi(), indent=2) + "\n", encoding="utf-8")
