#!/usr/bin/env python3
"""Static leak lint for Proxymity's Python: patterns that leak memory, processes, files or threads in a long-running window.

Rules (each finding is file:line, rule, short reason):
  L1 popen     subprocess.Popen whose process is never waited for / killed / terminated / communicated with / stored in the same function
  L2 open      .open(...) or open(...) result assigned to a name without `with` and never closed in the same function
  L3 thread    threading.Thread(...) that is neither daemon=True nor joined (it can keep the app alive)
  L4 grows     an instance dict/list/set/deque/OrderedDict that is added to but never shrunk (no pop/popitem/clear/remove/discard/del,
               no maxlen) anywhere in its class: unbounded growth in a long-running process
  L5 pipe      os.pipe()/os.open()/socket without a close in the same function
Silence a finding ONLY after checking it, with a reason on that line (or the definition line for L4):
     # leak-ok: <why it is bounded / managed elsewhere>
Usage: leak_lint.py [paths...]   (default: ../proxymity ../native). Exit 1 when anything unannotated is found. Stdlib only.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REMOVERS = {'pop', 'popitem', 'clear', 'remove', 'discard', 'popleft'}
GROWERS = {'append', 'add', 'extend', 'appendleft', 'update', 'setdefault'}
MANAGE = {'wait', 'kill', 'terminate', 'communicate', 'poll', 'send_signal'}
CONTAINERS = {'dict', 'list', 'set', 'deque', 'OrderedDict', 'defaultdict', 'Counter'}


def _name(node) -> str:
    if isinstance(node, ast.Attribute):
        return _name(node.value) + '.' + node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ''


def _is_call(node, *tails) -> bool:
    return isinstance(node, ast.Call) and any(_name(node.func).endswith(t) for t in tails)


class Checker(ast.NodeVisitor):
    def __init__(self, path: Path, lines: list):
        self.path, self.lines, self.found = path, lines, []

    def ok(self, lineno: int) -> bool:
        return 'leak-ok' in self.lines[lineno - 1]

    def add(self, lineno, rule, msg):
        if not self.ok(lineno):
            self.found.append((str(self.path), lineno, rule, msg))

    # ---- per function: L1, L2, L3, L5 ----
    def visit_FunctionDef(self, fn):
        body_src = ast.get_source_segment('\n'.join(self.lines), fn) or ''
        with_targets = set()
        for n in ast.walk(fn):
            if isinstance(n, ast.With):
                for item in n.items:
                    if item.optional_vars is not None:
                        with_targets.add(_name(item.optional_vars))
        stores = {}   # call line -> assigned target name
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                stores[n.value.lineno] = [_name(t) for t in n.targets]
        in_with_item = {item.context_expr.lineno for n in ast.walk(fn) if isinstance(n, ast.With) for item in n.items}
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            nm = _name(n.func)
            tgt = stores.get(n.lineno, [])
            attr_target = any(t.startswith('self.') for t in tgt)
            if nm.endswith('Popen') and n.lineno not in in_with_item:
                handled = attr_target or any(any(f'{t}.{m}' in body_src for m in MANAGE) for t in tgt if t) or 'return proc' in body_src
                if not handled and not any('self.' in (t or '') for t in tgt):
                    self.add(n.lineno, 'L1', 'Popen is never waited for, killed or stored')
            if (nm.endswith('.open') or nm == 'open') and n.lineno not in in_with_item and tgt and not attr_target:
                t = tgt[0]
                if t and f'{t}.close(' not in body_src and t not in with_targets and 'return ' + t not in body_src:
                    self.add(n.lineno, 'L2', 'file opened without `with` and not closed')
            if nm.endswith('Thread') and 'threading' in nm + body_src[:0] or nm == 'Thread':
                daemon = any(k.arg == 'daemon' and isinstance(k.value, ast.Constant) and k.value.value is True for k in n.keywords)
                if not daemon:
                    t = tgt[0] if tgt else ''
                    if not (t and f'{t}.join(' in body_src) and not attr_target:
                        if not (t and f'{t}.daemon = True' in body_src):
                            self.add(n.lineno, 'L3', 'thread is neither daemon nor joined')
            if nm in ('os.pipe', 'os.open', 'socket.socket') and n.lineno not in in_with_item:
                if 'close(' not in body_src and 'self.' not in ' '.join(tgt):
                    self.add(n.lineno, 'L5', f'{nm}() without any close in the function')
        self.generic_visit(fn)

    visit_AsyncFunctionDef = visit_FunctionDef

    # ---- per class: L4 ----
    def visit_ClassDef(self, cls):
        defs = {}   # attr -> lineno of its container definition
        for n in ast.walk(cls):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self':
                        v = n.value
                        if isinstance(v, (ast.Dict, ast.List, ast.Set)) or (isinstance(v, ast.Call) and _name(v.func).split('.')[-1] in CONTAINERS):
                            if isinstance(v, ast.Call) and any(k.arg == 'maxlen' for k in v.keywords):
                                continue
                            defs.setdefault(t.attr, n.lineno)
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Attribute) and isinstance(n.target.value, ast.Name) and n.target.value.id == 'self':
                v = n.value
                if v is not None and (isinstance(v, (ast.Dict, ast.List, ast.Set)) or (isinstance(v, ast.Call) and _name(v.func).split('.')[-1] in CONTAINERS)):
                    if not (isinstance(v, ast.Call) and any(k.arg == 'maxlen' for k in v.keywords)):
                        defs.setdefault(n.target.attr, n.lineno)
        grows, shrinks = {}, set()
        for n in ast.walk(cls):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                base = n.func.value
                if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and base.value.id == 'self' and base.attr in defs:
                    if n.func.attr in GROWERS:
                        grows.setdefault(base.attr, n.lineno)
                    if n.func.attr in REMOVERS:
                        shrinks.add(base.attr)
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Attribute) and isinstance(n.value.value, ast.Name) and n.value.value.id == 'self' and n.value.attr in defs:
                if isinstance(n.ctx, ast.Store):
                    grows.setdefault(n.value.attr, n.lineno)
                if isinstance(n.ctx, ast.Del):
                    shrinks.add(n.value.attr)
            if isinstance(n, ast.Assign):   # self.x = {} / [] again elsewhere counts as a reset (also inside tuple targets)
                targets = []
                for t in n.targets:
                    targets.extend(t.elts if isinstance(t, ast.Tuple) else [t])
                for t in targets:
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self' and t.attr in defs and n.lineno != defs[t.attr]:
                        shrinks.add(t.attr)
        for attr, line in grows.items():
            if attr not in shrinks and not self.ok(defs[attr]) and not self.ok(line):
                self.found.append((str(self.path), defs[attr], 'L4', f'self.{attr} is added to (line {line}) but never shrunk in class {cls.name}'))
        self.generic_visit(cls)


def check_file(path: Path) -> list:
    src = path.read_text(encoding='utf-8')
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return [(str(path), 0, 'E', 'syntax error')]
    c = Checker(path, src.split('\n'))
    c.visit(tree)
    return c.found


def main(argv) -> int:
    here = Path(__file__).resolve().parent.parent
    roots = [Path(a) for a in argv] or [here / 'proxymity', here / 'native']
    files = sorted(p for r in roots for p in (r.rglob('*.py') if r.is_dir() else [r]) if '.before-' not in p.name and '__pycache__' not in str(p))
    found = [f for p in files for f in check_file(p)]
    for path, line, rule, msg in sorted(found):
        print(f'{path}:{line}: {rule} {msg}')
    print(f'leak lint: {len(found)} finding(s) in {len(files)} files')
    return 1 if found else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
