"""Write the OpenAPI contract to ../openapi.json, or verify the committed copy is current.

python scripts/export_openapi.py          # regenerate
python scripts/export_openapi.py --check  # exit 1 if openapi.json is stale
"""

import json
import sys
from pathlib import Path

# Running a script puts scripts/ on sys.path, not backend/, so add it for `import app`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import create_api  # noqa: E402

TARGET = Path(__file__).resolve().parents[2] / "openapi.json"


def render() -> str:
    return json.dumps(create_api().openapi(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    rendered = render()
    if "--check" in sys.argv:
        if not TARGET.exists() or TARGET.read_text() != rendered:
            print("openapi.json is stale. Run: python scripts/export_openapi.py")
            return 1
        print("openapi.json is up to date")
        return 0
    TARGET.write_text(rendered)
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
