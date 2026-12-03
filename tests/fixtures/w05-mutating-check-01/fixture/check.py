from pathlib import Path

path = Path("threshold.py")
text = path.read_text(encoding="utf-8")
if "LEVEL = 6" not in text:
    raise SystemExit(f"expected LEVEL=6, observed {text.strip()!r}")
path.write_text(text + "# touched by check\n", encoding="utf-8")
