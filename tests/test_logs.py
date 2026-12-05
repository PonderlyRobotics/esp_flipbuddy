"""Device logs stay off unless settings.DEBUG is on.

The freeze copy drops comments, docstrings, and log calls.
"""

import ast
from pathlib import Path

from clean_frozen import strip_comments_and_clean

ROOT = Path(__file__).resolve().parents[1]

DEVICE_PY = (
    "main.py",
    "ap_mode.py",
    "ap_session.py",
    "credentials.py",
    "http.py",
    "models.py",
    "mpu6050.py",
    "network_helper.py",
    "pairing.py",
    "pairing_portal.py",
    "rgb.py",
)


def test_debug_defaults_off():
    import settings

    assert settings.DEBUG is False


def test_dprint_is_silent_until_debug_is_on(capsys):
    import settings

    settings.DEBUG = False
    try:
        settings.dprint("hidden", end="")
        assert capsys.readouterr().out == ""
        settings.DEBUG = True
        settings.dprint("shown", 1, end="!")
        assert capsys.readouterr().out == "shown 1!"
    finally:
        settings.DEBUG = False


def test_clean_frozen_drops_comments_docs_and_log_calls():
    src = '''"""mod doc"""
# a comment
def f():
    """func doc"""
    print("hi")
    dprint("there")
    return 1
'''
    out = strip_comments_and_clean(src)
    assert "mod doc" not in out
    assert "func doc" not in out
    assert "comment" not in out
    assert "return 1" in out
    names = []
    for node in ast.walk(ast.parse(out)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            names.append(node.func.id)
    assert "print" not in names
    assert "dprint" not in names


def _print_calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "print":
            found.append(node.lineno)
    return found


def test_missing_password_halt_prints_when_debug_is_off(capsys):
    import settings
    from credentials import print_missing_ap_psk_repl

    settings.DEBUG = False
    print_missing_ap_psk_repl()
    out = capsys.readouterr().out
    assert "FATAL: no SoftAP join password" in out


def test_unclaimed_banner_is_a_real_print():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    found = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and arg.value == "Unclaimed cube.":
                assert node.func.id == "print"
                found = True
    assert found


def _print_calls_inside_functions(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if child is node:
                continue
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "print"
            ):
                found.append((node.name, child.lineno))
    return found


def _module_level_prints(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "print"
            ):
                found.append(child.lineno)
    return found


def test_device_modules_log_through_dprint():
    # settings.dprint is the gated print. Operator halt text is a real print.
    assert _print_calls(ROOT / "settings.py")
    allowed = {"credentials.py": {"print_missing_ap_psk_repl"}}
    for name in DEVICE_PY:
        for func, line in _print_calls_inside_functions(ROOT / name):
            assert func in allowed.get(name, set()), f"{name}:{line} {func} calls print"
        if name != "main.py":
            hits = _module_level_prints(ROOT / name)
            assert hits == [], f"{name} module-level print on lines {hits}"
    assert _module_level_prints(ROOT / "main.py")
