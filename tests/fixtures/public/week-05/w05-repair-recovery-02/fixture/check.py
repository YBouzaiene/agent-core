import builtins
from pathlib import Path

path = Path('setting.py')
namespace = {'__name__': 'repair_target', '__file__': str(path), '__builtins__': builtins.__dict__}
exec(compile(path.read_text(encoding='utf-8'), str(path), 'exec'), namespace)
actual = namespace.get('LIMIT')
if actual != 7:
    raise SystemExit(f'expected LIMIT=7, observed {actual!r}')
