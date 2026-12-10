import json
from pathlib import Path

from app.main import app


if __name__ == "__main__":
    artifact = Path(__file__).resolve().parents[1] / "openapi.json"
    artifact.write_text(json.dumps(app.openapi(), sort_keys=True, indent=2) + "\n")
