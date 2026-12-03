import builtins
from pathlib import Path

path = Path('threshold.py')
namespace = {'__name__': 'repair_target', '__file__': str(path), '__builtins__': builtins.__dict__}
exec(compile(path.read_text(encoding='utf-8'), str(path), 'exec'), namespace)
actual = namespace.get('LEVEL')
if actual != 6:
    raise SystemExit(f'expected LEVEL=6, observed {actual!r}')
