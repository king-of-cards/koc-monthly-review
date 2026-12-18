from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent
CONFIG_FILE = BACKEND_DIR / "config" / "kpis.yaml"
OUTPUT_DIR = BACKEND_DIR / "output"
TEMPLATE_FILE = REPO_DIR / "frontend" / "dist" / "index.html"
SAMPLE_DATA_FILE = REPO_DIR / "frontend" / "src" / "sample-data.json"
ENV_FILE = REPO_DIR / ".env"
TOKEN_CACHE_FILE = BACKEND_DIR / ".token_cache.json"   # git-ignored (backend/.token_cache*)
DISCOVERY_DIR = OUTPUT_DIR / "discovery"               # git-ignored (backend/output/*)
