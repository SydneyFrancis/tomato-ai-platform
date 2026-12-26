import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "mcp-service"))
os.environ["TOMATO_INTERNAL_TOKEN"] = "secret"
os.environ["TOMATO_DATABASE_URL"] = "postgresql://not-used"
