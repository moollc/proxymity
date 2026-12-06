"""Import every Proxymity module as Windows would see it: IS_WINDOWS forced true and the modules Windows does not have (fcntl, resource,
termios, pwd, grp, tty) blocked. Prints `imported N modules` and exits 0, or lists each module that failed and exits 1.

    python tools/import_all_windows.py

Modules that need Resolve itself (DaVinciResolveScript) or a third-party package this Python lacks are reported separately as "needs ...";
that is not an operating-system difference. Nothing is run: a module is only imported.
"""
import importlib
import importlib.abc
import pkgutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCKED = {'fcntl', 'resource', 'termios', 'pwd', 'grp', 'tty'}   # not available on Windows


class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split('.')[0] in BLOCKED:
            raise ImportError(f'{name} is not available on Windows (blocked for this check)')
        return None


def main() -> int:
    sys.meta_path.insert(0, Block())
    for name in BLOCKED:
        sys.modules.pop(name, None)
    sys.path[:0] = [str(ROOT), str(ROOT / 'native')]
    from proxymity import osdeps
    osdeps.IS_WINDOWS = True
    import proxymity
    names = ['proxymity']
    names += [m.name for m in pkgutil.walk_packages(proxymity.__path__, 'proxymity.')]
    names += sorted(p.stem for p in (ROOT / 'native').glob('*.py'))
    failed, needs_resolve, count = [], [], 0
    for name in names:
        try:
            importlib.import_module(name)
            count += 1
        except ImportError as exc:
            text = str(exc)
            missing = getattr(exc, 'name', None) or ''
            if 'DaVinciResolveScript' in text:
                needs_resolve.append(f'{name}: {text}')
            elif isinstance(exc, ModuleNotFoundError) and missing.split('.')[0] not in BLOCKED | {'proxymity'} and not (ROOT / 'native' / (missing + '.py')).exists():
                needs_resolve.append(f'{name}: third-party package {missing!r} is not installed in this Python (not an OS difference)')
            else:
                failed.append(f'{name}: {text}')
        except Exception as exc:   # an import that raises something else is a failure too
            failed.append(f'{name}: {type(exc).__name__}: {exc}')
    leaked = sorted(m for m in BLOCKED if m in sys.modules)
    print(f'imported {count} modules with IS_WINDOWS forced and {", ".join(sorted(BLOCKED))} blocked')
    for line in needs_resolve:
        print('needs something else (not an OS difference):', line)
    for line in failed:
        print('FAILED', line)
    if leaked:
        print('FAILED a blocked module was imported anyway:', leaked)
    return 1 if failed or leaked else 0


if __name__ == '__main__':
    raise SystemExit(main())
