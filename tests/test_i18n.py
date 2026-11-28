"""Translations: every tr() source string has an Italian entry, placeholders match, no Italian
text is left outside the catalogs, tr() is never called at import time.

Static checks (AST, no app started), plus a smoke test of ``soundboard.i18n.tr`` in both
languages. Warnings (unused catalog entries, non-canonical JSON formatting, placeholders with no
keyword arguments) are printed but do not fail the test.
"""
from __future__ import annotations

import ast
import json
import os
import re
import string

from _util import PROJECT, check, summary

PKG = os.path.join(PROJECT, "soundboard")
LOCALES = os.path.join(PKG, "locales")
IT_DIR = os.path.join(LOCALES, "it")

# Literals that look Italian on purpose: (path relative to the project, exact literal) -> reason.
ALLOWED_ITALIAN = {
    ("soundboard/i18n.py", "Italiano"): "language name, always shown in its own language",
}

_ACCENTS = re.compile(r"[àèéìòùÀÈÉÌÒÙ]")
# Common Italian words that do not occur in the app's English text ("non" only as a word on its
# own: "non-zero" is English).
_IT_WORDS = re.compile(
    r"(?<![\w-])(non|suono|suoni|scorciatoia|scorciatoie|microfono|impostazioni|impossibile|"
    r"errore|nessun|nessuna|della|delle|degli|riproduci|ferma|annulla|salva|elimina|aggiungi|"
    r"cartella|scarica|ascolto|predefinito|avvio|esci|mostra|anteprima|modifica|attenzione|"
    r"riprova|chiudi|apri|scegli|sposta|rinomina|italiano)(?![\w-])",
    re.IGNORECASE)

_warnings: list[str] = []


def warn(msg: str) -> None:
    _warnings.append(msg)
    print("WARN " + msg, flush=True)


def rel(path: str) -> str:
    return os.path.relpath(path, PROJECT).replace(os.sep, "/")


def py_files() -> list[str]:
    out = []
    for root, dirs, files in os.walk(PKG):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "locales"))
        out += [os.path.join(root, f) for f in sorted(files) if f.endswith(".py")]
    return out


def placeholders(text: str) -> set[str] | None:
    """Base names of the str.format fields of `text` ({name}, {name!r}, {name:>3}); None if the
    format string is malformed."""
    names = set()
    try:
        for _lit, field, _spec, _conv in string.Formatter().parse(text):
            if field is None:
                continue
            base = re.split(r"[.\[]", field, maxsplit=1)[0]
            names.add(base)
    except ValueError:
        return None
    return names


def is_tr_call(node: ast.Call) -> bool:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id == "tr"
    # i18n.tr(...) / soundboard.i18n.tr(...), never Qt's self.tr()
    return (isinstance(f, ast.Attribute) and f.attr == "tr" and isinstance(f.value, ast.Name)
            and f.value.id == "i18n")


class Scanner(ast.NodeVisitor):
    """Collects tr() calls and flags the ones evaluated at import time (module/class level or
    in default arguments / decorators)."""

    def __init__(self, path: str):
        self.path = path
        self.depth = 0           # >0 inside a function or lambda body
        self.calls: list[tuple[int, ast.Call, bool]] = []   # (line, call, at_import_time)

    def _function(self, node, body):
        for d in getattr(node, "decorator_list", []):
            self.visit(d)
        args = node.args
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            self.visit(d)
        self.depth += 1
        for stmt in (body if isinstance(body, list) else [body]):
            self.visit(stmt)
        self.depth -= 1

    def visit_FunctionDef(self, node):
        self._function(node, node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        self._function(node, node.body)

    def visit_Call(self, node):
        if is_tr_call(node):
            self.calls.append((node.lineno, node, self.depth == 0))
        self.generic_visit(node)


def docstring_nodes(tree) -> set[int]:
    """ids of string constants that are docstrings or bare string statements."""
    ids = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for stmt in body:
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) \
                        and isinstance(stmt.value.value, str):
                    ids.add(id(stmt.value))
    return ids


# ------------------------------------------------------------------ 1. scan the sources
sources: dict[str, list[str]] = {}          # English source text -> ["file:line", ...]
bad_calls: list[str] = []                   # non-literal first argument / wrong shape
import_time: list[str] = []
kwarg_mismatch: list[str] = []
italian_left: list[str] = []
used_allow: set[tuple[str, str]] = set()

for path in py_files():
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src, filename=path)
    sc = Scanner(path)
    sc.visit(tree)
    where_file = rel(path)
    for line, call, at_import in sc.calls:
        where = f"{where_file}:{line}"
        if at_import:
            import_time.append(where)
        if not call.args or not (isinstance(call.args[0], ast.Constant)
                                 and isinstance(call.args[0].value, str)):
            bad_calls.append(f"{where}: first argument is not a string literal")
            continue
        if len(call.args) > 1 or any(isinstance(a, ast.Starred) for a in call.args):
            bad_calls.append(f"{where}: extra positional arguments")
        text = call.args[0].value
        sources.setdefault(text, []).append(where)
        names = placeholders(text)
        kw = [k.arg for k in call.keywords]
        if None in kw:           # tr("...", **values): cannot check statically
            continue
        if names is None:
            kwarg_mismatch.append(f"{where}: malformed format string {text!r}")
        elif kw and names != set(kw):
            kwarg_mismatch.append(f"{where}: placeholders {sorted(names)} != keywords {sorted(kw)}")
        elif not kw and names:
            warn(f"{where}: {text!r} has placeholders but no keyword arguments "
                 "(formatted later with .format()?)")

    docs = docstring_nodes(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in docs:
            continue
        lit = node.value
        if not (_ACCENTS.search(lit) or _IT_WORDS.search(lit)):
            continue
        key = (where_file, lit)
        if key in ALLOWED_ITALIAN:
            used_allow.add(key)
            continue
        italian_left.append(f"{where_file}:{node.lineno}: {lit!r}")

check("tr() calls found", len(sources) > 0, f"{len(sources)} source strings")
check("every tr() has a literal first argument", not bad_calls, "; ".join(bad_calls))
check("no tr() at import time", not import_time, ", ".join(import_time))
check("tr() keywords match the placeholders", not kwarg_mismatch, "; ".join(kwarg_mismatch))
check("no Italian text left outside the catalogs", not italian_left,
      (f"{len(italian_left)} literal(s):\n    " + "\n    ".join(italian_left)) if italian_left else "")
for key in sorted(set(ALLOWED_ITALIAN) - used_allow):
    warn(f"allow-list entry not needed any more: {key}")

# ------------------------------------------------------------------ 2. the Italian catalogs
catalog: dict[str, str] = {}
origin: dict[str, str] = {}
dup_in_file: list[str] = []
conflicts: list[str] = []
conflicting: set[str] = set()
bad_files: list[str] = []
files = sorted(f for f in os.listdir(IT_DIR) if f.endswith(".json")) if os.path.isdir(IT_DIR) else []
check("Italian catalog files exist", files, ", ".join(files))
for name in files:
    path = os.path.join(IT_DIR, name)
    raw = open(path, encoding="utf-8").read()

    def pairs_hook(pairs, name=name):
        seen = {}
        for k, v in pairs:
            if k in seen and seen[k] != v:
                dup_in_file.append(f"{name}: {k!r}")
            seen[k] = v
        return seen

    try:
        data = json.loads(raw, object_pairs_hook=pairs_hook)
    except ValueError as exc:
        bad_files.append(f"{name}: {exc}")
        continue
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                             for k, v in data.items()):
        bad_files.append(f"{name}: not a flat {{string: string}} object")
        continue
    canonical = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if raw != canonical and raw.rstrip("\n") != canonical.rstrip("\n"):
        warn(f"{name} is not canonical JSON (sorted keys, indent 2, ensure_ascii=False)")
    for k, v in data.items():
        if k in catalog and catalog[k] != v:
            conflicts.append(f"{k!r}: {origin[k]}={catalog[k]!r} vs {name}={v!r}")
            conflicting.add(k)
            continue
        catalog[k] = v
        origin.setdefault(k, name)

check("catalogs are valid flat JSON objects", not bad_files, "; ".join(bad_files))
check("no conflicting duplicate keys in one file", not dup_in_file, "; ".join(dup_in_file))
check("no conflicting keys across files", not conflicts, "; ".join(conflicts))

missing = sorted(s for s in sources if s not in catalog)
check("every source string has an Italian entry", not missing,
      (f"{len(missing)} missing:\n    " + "\n    ".join(
          f"{s!r}  ({sources[s][0]})" for s in missing)) if missing else "")

ph_bad = []
ph_bad_keys: set[str] = set()
for k, v in catalog.items():
    pk, pv = placeholders(k), placeholders(v)
    if pk is None or pv is None or pk != pv:
        ph_bad.append(f"{origin[k]}: {k!r} {sorted(pk or [])} -> {v!r} {sorted(pv or [])}")
        ph_bad_keys.add(k)
check("placeholders identical in key and translation", not ph_bad, "; ".join(ph_bad))
empty = [f"{origin[k]}: {k!r}" for k, v in catalog.items() if not v.strip()]
check("no empty translations", not empty, "; ".join(empty))

unused = sorted(k for k in catalog if k not in sources)
for k in unused:
    warn(f"unused catalog entry ({origin[k]}): {k!r}")

# ------------------------------------------------------------------ 3. tr() at runtime
from soundboard import i18n  # noqa: E402

saved = os.environ.get("SOUNDBOARD_LANG")
try:
    os.environ["SOUNDBOARD_LANG"] = "en"
    check("SOUNDBOARD_LANG=en -> English", i18n.init("it") == "en" and i18n.current() == "en")
    wrong = []
    for s in sources:
        names = placeholders(s) or set()
        args = {n: f"<{n}>" for n in names}
        got = i18n.tr(s, **args)
        if got != (s.format(**args) if args else s):
            wrong.append(s)
    check("English: tr() returns the source text", not wrong, "; ".join(map(repr, wrong[:5])))

    os.environ["SOUNDBOARD_LANG"] = "it"
    check("SOUNDBOARD_LANG=it -> Italian", i18n.init("en") == "it")
    wrong = []
    for k, v in catalog.items():
        if k in conflicting or k in ph_bad_keys:     # already reported above
            continue
        names = placeholders(k) or set()
        args = {n: f"<{n}>" for n in names}
        if i18n.tr(k, **args) != (v.format(**args) if args else v):
            wrong.append(k)
    check("Italian: tr() returns every catalog translation", not wrong,
          "; ".join(map(repr, wrong[:5])))
    samples = {
        "Stop all sounds": "Ferma tutti i suoni",
        "Play: {name}": "Riproduci: {name}",
        "Audio file not found: {path}": "File audio non trovato: {path}",
    }
    for k, v in samples.items():
        if k in catalog:
            check(f"Italian sample {k!r}", i18n.tr(k, name="X", path="X") == v.format(name="X", path="X"))
    check("unknown text falls back to the source",
          i18n.tr("No such string {n}", n=1) == "No such string 1")
finally:
    if saved is None:
        os.environ.pop("SOUNDBOARD_LANG", None)
    else:
        os.environ["SOUNDBOARD_LANG"] = saved
    i18n.init(None)

print(f"\n{len(sources)} source strings, {len(catalog)} catalog entries in {len(files)} file(s), "
      f"{len(unused)} unused, {len(_warnings)} warning(s)")
raise SystemExit(summary())
