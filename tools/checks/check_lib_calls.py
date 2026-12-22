# -*- coding: utf-8 -*-
"""Catch calls into the extension's own functions that cannot work.

Why this exists
---------------
DeeViz stopped opening with "pick_view() takes exactly 4 arguments (3
given)": a second pick_view had been added further down the same module.
Python lets the later def win without a word, every check passed, and it
surfaced only when the button was clicked in Revit.

So:
  1. a file may not define the same top-level function or class twice;
  2. every call into a module of lib/ (viz.pick_view(...), or a name
     brought in with "from x import y"), and every call of a function of
     the same file, must name something that exists and give arguments
     its def can accept.

Conservative, like check_self_calls.py: a decorated def, a call with
*args or **kwargs, and a name that is also a variable or a parameter
somewhere in the file are left alone rather than guessed at.

    python tools/checks/check_lib_calls.py [extension folder]

Exits non-zero if something cannot possibly work.
"""
import ast
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SKIP = (".git", ".claude", "__pycache__", "node_modules")


def python_files(root):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(dirpath, name)


def parse(path):
    try:
        with io.open(path, encoding="utf-8-sig") as handle:
            return ast.parse(handle.read())
    except (SyntaxError, ValueError):
        return None


def assigned_names(tree):
    """Every name the file binds other than by def, class or import."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
    return names


def module_info(tree):
    """(functions that can be checked, every name the module has)."""
    functions, known = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            known.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            known.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.Global):
            known.update(node.names)
    known |= assigned_names(tree)
    rebound = set(n.id for n in ast.walk(tree)
                  if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.decorator_list \
                and node.name not in rebound:
            functions[node.name] = node
    return functions, known


def wrong(call, function):
    """Why this call cannot work, or None."""
    if any(isinstance(a, ast.Starred) for a in call.args) \
            or any(k.arg is None for k in call.keywords):
        return None
    spec = function.args
    positional = [a.arg for a in getattr(spec, "posonlyargs", []) + spec.args]
    keyword_only = [a.arg for a in spec.kwonlyargs]
    given, keywords = len(call.args), [k.arg for k in call.keywords]
    if given > len(positional) and spec.vararg is None:
        return "given {0} positional arguments, takes at most {1}".format(given, len(positional))
    for name in keywords:
        if name in positional[:given]:
            return "{0} is given twice".format(name)
        if name not in positional and name not in keyword_only and spec.kwarg is None:
            return "has no parameter called {0}".format(name)
    needed = positional[:len(positional) - len(spec.defaults)]
    missing = [n for n in needed[given:] if n not in keywords]
    missing += [a.arg for a, default in zip(spec.kwonlyargs, spec.kw_defaults)
                if default is None and a.arg not in keywords]
    if missing:
        return "is not given {0}".format(", ".join(missing))
    return None


def inside(scope):
    """The nodes of a module or function, not those of functions within it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, ast.FunctionDef):
            stack.extend(ast.iter_child_nodes(node))


def imports_of(scope, library):
    """name -> (module of lib/, function or None) for what this scope imports,
    or name -> None when it is not from lib/ or could be either of two."""
    found = {}
    for node in inside(scope):
        if isinstance(node, ast.Import):
            pairs = [(a.asname or a.name.split(".")[0],
                      (a.name, None) if a.name in library else None) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            ours = node.module in library and not node.level
            pairs = [(a.asname or a.name, (node.module, a.name) if ours else None)
                     for a in node.names]
        else:
            continue
        for name, target in pairs:
            found[name] = target if found.get(name, target) == target else None
    return found


def check_file(rel, tree, library, problems):
    first = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            if node.name in first:
                problems.append((rel, node.lineno, "{0} is defined again; it replaces the one "
                                 "on line {1}".format(node.name, first[node.name])))
            first[node.name] = node.lineno

    taken = assigned_names(tree)
    # a def inside a function hides the file's own function of that name
    hidden = set(inner.name for outer in ast.walk(tree) if isinstance(outer, ast.FunctionDef)
                 for inner in ast.walk(outer)
                 if isinstance(inner, ast.FunctionDef) and inner is not outer)
    own = module_info(tree)[0]

    def check_call(call, imports):
        func, module, function = call.func, None, None
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            target = imports.get(func.value.id)
            if target is None or target[1] is not None or func.value.id in taken:
                return
            module, name = target[0], func.attr
            label = "{0}.{1}()".format(func.value.id, name)
            functions, known = library[module]
            if name not in known and not name.startswith("__"):
                problems.append((rel, call.lineno,
                                 "{0}: lib/{1}.py has no {2}".format(label, module, name)))
                return
            function = functions.get(name)
        elif isinstance(func, ast.Name) and func.id not in taken:
            label = "{0}()".format(func.id)
            if func.id in imports:
                target = imports[func.id]
                if target is not None and target[1] is not None:
                    module = target[0]
                    function = library[module][0].get(target[1])
            elif func.id not in hidden:
                function = own.get(func.id)
        if function is None:
            return
        reason = wrong(call, function)
        if reason:
            problems.append((rel, call.lineno, "{0} {1} (def on line {2}{3})".format(
                label, reason, function.lineno,
                " of lib/{0}.py".format(module) if module else "")))

    def visit(scope, outer):
        imports = dict(outer)
        imports.update(imports_of(scope, library))
        for node in inside(scope):
            if isinstance(node, ast.FunctionDef):
                visit(node, imports)
            elif isinstance(node, ast.Call):
                check_call(node, imports)

    visit(tree, {})


def main():
    root = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ROOT
    library, trees, unread = {}, [], []
    lib = os.path.join(root, "lib")
    for path in python_files(root):
        tree = parse(path)
        rel = os.path.relpath(path, root)
        if tree is None:
            unread.append(rel)
            continue
        trees.append((rel, tree))
        if os.path.dirname(path) == lib:
            library[os.path.splitext(os.path.basename(path))[0]] = module_info(tree)

    problems = []
    for rel, tree in trees:
        check_file(rel, tree, library, problems)

    print("files checked : {0}".format(len(trees)))
    for rel in unread:
        print("not checked (only IronPython can read it): {0}".format(rel))
    if problems:
        print("CALLS THAT CANNOT WORK ({0}):".format(len(problems)))
        for rel, line, message in sorted(problems):
            print("  {0}:{1}\n      {2}".format(rel, line, message))
        return 1
    print("CALLS THAT CANNOT WORK: none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
