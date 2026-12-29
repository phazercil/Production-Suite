"""Formulas in a work instruction's process parameters: Target, Min and Max can use the filter being run, e.g.
[Pleat height (mm)] + 1. Each [name] is a variable from the filter in the 3D viewer's part library (Quality › 3D
viewer, kept in the suite): its settings (numbers in mm, yes/no as 1 / 0, text) and the filter's size (overall length,
width, height) as the viewer works it out. The drawing is only a picture: nothing is read from it.

Conditions (Show when / Not for filters where) also compare: = <> < > <= >=, and / or / not, "text", and lists:
[Glue] = "hot melt", "PUR" is any of them; [Side A thickness (mm)] <> 2, 3 is none of them.
Only that and arithmetic are worked out: numbers, [variables], + - * / ^ (or **), brackets and round(), min(), max(),
abs(), ceil(), floor(). Nothing else is run. A formula whose variable the part doesn't have gives no value (shown as missing), never a guess."""
import ast
import math
import re
from contextlib import contextmanager
from contextvars import ContextVar

VAR = re.compile(r"\[([^\[\]]{1,80})\]")
MACHINE = ContextVar("wi_machine", default="")   # the machine the steps are worked out for (its parameters)
AS = "Asset · "   # an asset on the machine it's run on, in a step: {Asset · Glue Head LH}, {Asset · Glue pressure dial}
MP = "Machine · "   # a machine parameter as a variable: [Machine · Glue temperature], {Machine · Glue temperature}


@contextmanager
def on_machine(name):
    """Work steps and parameters out for this machine: its parameters (Maintenance › Machine parameters) are variables."""
    tok = MACHINE.set(name or "")
    try:
        yield
    finally:
        MACHINE.reset(tok)
FUNCS = {"round": round, "min": min, "max": max, "abs": abs, "ceil": math.ceil, "floor": math.floor}
MAX_LEN = 200


class FormulaError(ValueError):
    pass


def _norm(name):
    return " ".join(str(name or "").lower().split())


SIZE_VARS = [("olen", "Overall length (mm)"), ("len", "Pack length (mm)"), ("wid", "Filter width (mm)"), ("hgt", "Filter height (mm)")]


TOL_VARS = [("tol_len", "Tolerance – length"), ("tol_wid", "Tolerance – width"), ("tol_fh", "Tolerance – filter height"),
            ("tol_ph", "Tolerance – pleat height")]


def _extra_labels():
    """The rows people added to filters' information sheets (Notes-like extras), across the library: each is a
    variable (text) under "Info sheet · <label>". Read at most once a minute."""
    from django.core.cache import cache
    labels = cache.get("wi-extra-labels")
    if labels is None:
        from plant.models import FilterModel3D
        seen = {}
        try:
            for data in FilterModel3D.designs.values_list("data", flat=True):
                for r in (data or {}).get("extra") or []:
                    lbl = " ".join(str((r or {}).get("label") or "").split())[:60]
                    if lbl:
                        seen.setdefault(_norm(lbl), lbl)
        except Exception:  # noqa: BLE001 - before the first migration
            pass
        labels = sorted(seen.values(), key=str.lower)
        cache.set("wi-extra-labels", labels, 60)
    return labels


def variables():
    """Every variable a formula can use, all from the filter in the 3D viewer's library: [{name, key, src, group,
    type}], in the order they're listed. The information sheet's fields (glue, screw #, helix #, tolerances, notes…)
    are text; each tolerance also gives its two limits as numbers. (The drawing is a picture: nothing is read from it.)"""
    from hmi.snapshot import fv_columns
    out = [{"name": n, "key": f"size.{k}", "src": "3d", "group": "3D viewer · Filter size", "type": "number"} for k, n in SIZE_VARS]
    for c in fv_columns():
        if c.get("type") in ("num", "int", "bool", "enum", "text"):
            kind = {"bool": "yes/no", "enum": "text", "text": "text"}.get(c["type"], "number")
            out.append({"name": c["h"], "key": f"3d.{c['db']}", "src": "3d", "group": f"3D viewer · {c['group']}", "type": kind,
                        "path": c.get("key", "")})
    for k, lbl in TOL_VARS:
        out.append({"name": f"{lbl} plus (mm)", "key": f"tol.{k}.plus", "src": "3d", "group": "3D viewer · Tolerances as numbers", "type": "number"})
        out.append({"name": f"{lbl} minus (mm)", "key": f"tol.{k}.minus", "src": "3d", "group": "3D viewer · Tolerances as numbers", "type": "number"})
    out += [{"name": f"Info sheet · {lbl}", "key": f"extra.{_norm(lbl)}", "src": "3d", "group": "3D viewer · Info sheet rows added",
             "type": "text"} for lbl in _extra_labels()]
    from hmi.machineparams import all_names
    out += [{"name": MP + n, "key": "mp." + _norm(n), "src": "machine", "group": "Machine parameters (the machine it's run on)", "type": "number"}
            for n in all_names()]
    try:   # the machines' assets, for a step's text (by name: each machine's own asset of that name)
        from maintenance.models import Asset
        names = sorted({n.strip() for n in Asset.objects.filter(active=True, template=False, retired__isnull=True).values_list("name", flat=True)
                        if n.strip()}, key=str.lower)
    except Exception:  # noqa: BLE001 - before the first migration
        names = []
    out += [{"name": AS + n, "key": "asset." + _norm(n), "src": "asset", "group": "Assets (on the machine it's run on, in a step's text)",
             "type": "text"} for n in names]
    seen, uniq = set(), []
    for v in out:   # the first of two with the same name wins (they never should clash, but a name must mean one thing)
        if _norm(v["name"]) not in seen:
            seen.add(_norm(v["name"]))
            uniq.append(v)
    return uniq


def _at(data, path):
    """A setting in the viewer's own document by its batch-sheet key: info.glue, P.ph, ui.side_c_on,
    band.side.0.sb, foam.0.t."""
    cfg = data.get("config") or {}
    bits = path.split(".")
    try:
        if bits[0] == "info":
            return (data.get("info") or {}).get(bits[1])
        if bits[0] == "P":
            return (cfg.get("P") or {}).get(bits[1])
        if bits[0] == "ui":
            return (cfg.get("ui") or {}).get(bits[1])
        if bits[0] == "band":
            return ((cfg.get("groups") or {}).get(bits[1]) or {}).get("bands", [])[int(bits[2])].get(bits[3])
        if bits[0] == "foam":
            return (cfg.get("foams") or [])[int(bits[1])].get(bits[2])
    except (IndexError, ValueError, AttributeError, TypeError):
        return None
    return None


def _value(v):
    """A setting as a formula sees it: yes/no as 1 / 0, numbers as numbers, the rest as text; None when blank."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if _num(v) is not None:
        return _num(v)
    t = str(v).strip()
    if t.lower() in ("yes", "true", "on", "no", "false", "off"):
        return 1.0 if t.lower() in ("yes", "true", "on") else 0.0
    return t


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _filter_values(part):
    """The variables' values for a part, from its filter in the 3D viewer's library: {normalized name: value}. Only
    what's on file: a setting the viewer still flags for review (a default nobody entered) isn't used."""
    from quality import viewer
    vals = {}
    x = viewer.find(part) if part else None
    if not x:
        return vals
    data = x.data or {}
    needs = set(data.get("needs") or [])
    flat = x.flat or {}
    off = viewer.feature_state(x)[1]   # what belongs to a feature that's switched off isn't on file for this filter
    for v in variables():
        name, key = _norm(v["name"]), v["key"]
        if key.startswith("3d."):
            if v.get("path") in needs:
                continue
            if v.get("path") in off:
                if v["type"] == "yes/no":
                    vals[name] = 0.0   # (the switch itself is known: no)
                continue
            col = key[3:]
            got = _value(flat.get(col))
            if got is None and v.get("path"):
                got = _value(_at(data, v["path"]))
            if got is not None:
                vals[name] = got
        elif key.startswith("tol."):
            _, col, side = key.split(".")
            from quality.viewer import parse_tol
            t = parse_tol((data.get("info") or {}).get(col.replace("tol_", "tol_")) or flat.get({"tol_len": "tolerance_length",
                          "tol_wid": "tolerance_width", "tol_fh": "tolerance_filter_height", "tol_ph": "tolerance_pleat_height"}[col]))
            if t:
                vals[name] = t[1] if side == "plus" else t[0]
        elif key.startswith("extra."):
            for r in data.get("extra") or []:
                if _norm((r or {}).get("label")) == key[6:]:
                    got = _value((r or {}).get("value"))
                    if got is not None:
                        vals[name] = got
    for k, v in viewer.dims(x).items():   # the size, worked out as the viewer does; None when not entered
        n = _num(v)
        if n is not None:
            vals[_norm(dict(SIZE_VARS).get(k, ""))] = n
    vals.pop("", None)
    return vals


def values_for(part):
    """The variables' values for a part (its filter in the 3D viewer's library) and, when worked out for a machine,
    that machine's parameters: {normalized name: value}."""
    vals = _filter_values(part) if part else {}
    return with_machine(vals, part)


def with_machine(vals, part):
    """The filter's values plus the parameters of the machine being worked out for (on_machine), each its target
    worked out for the filter: [Machine · Glue temperature]."""
    name = MACHINE.get()
    if not name:
        return vals
    from hmi.machineparams import params_of
    out = dict(vals)
    for p in params_of(name):
        raw = str(p.get("target") or "").strip()
        if not raw:
            continue
        v, miss, err = evaluate(raw, vals, allow_text=True)
        if v is not None and not miss and not err:
            out[_norm(MP + p["name"])] = v
    return out


class _ListCompare(ast.NodeTransformer):
    """[Glue] = "hot melt", "PUR" means any of them (and <> means none of them): Python reads the commas as a tuple
    whose first item is the comparison, so it becomes a membership test of the value against the whole list."""
    def visit_Tuple(self, node):
        self.generic_visit(node)
        first, rest = node.elts[0] if node.elts else None, node.elts[1:]
        if (isinstance(first, ast.Compare) and len(first.ops) == 1 and isinstance(first.ops[0], (ast.Eq, ast.NotEq)) and rest
                and all(_literal(e) for e in rest)):
            op = ast.In() if isinstance(first.ops[0], ast.Eq) else ast.NotIn()
            return ast.copy_location(ast.Compare(left=first.left, ops=[op],
                                                 comparators=[ast.Tuple(elts=[first.comparators[0], *rest], ctx=ast.Load())]), node)
        raise FormulaError("A comma only lists values after = or <>, e.g. [Glue] = \"hot melt\", \"PUR\".")


def _literal(e):
    return isinstance(e, ast.Constant) or (isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.USub) and isinstance(e.operand, ast.Constant))


def _lists(tree):
    """Comma lists in a condition (see _ListCompare). Commas inside round(…, 1) or max(…, …) are left alone."""
    class Skip(_ListCompare):
        def visit_Call(self, node):
            node.args = [self.visit(a) if not isinstance(a, ast.Tuple) else a for a in node.args]
            return node
    return ast.fix_missing_locations(Skip().visit(tree))


def _parse(expr):
    """The formula as a checked expression tree, with [names] replaced by placeholders: (tree, {placeholder: name})."""
    s = str(expr or "").strip()
    if len(s) > MAX_LEN:
        raise FormulaError(f"{MAX_LEN} characters at most.")
    known = {_norm(v["name"]) for v in variables()}
    slots = {}

    def repl(m):
        name = _norm(m.group(1))
        if name not in known:
            raise FormulaError(f'There is no variable [{m.group(1).strip()}]. Pick one from the Insert variable list.')
        key = f"v{len(slots)}"
        slots[key] = name
        return f" {key} "

    py = VAR.sub(repl, s).replace("^", "**")
    py = re.sub(r"(?<![<>=!])=(?!=)", "==", py)                   # "=" means equal to
    py = re.sub(r"<>", "!=", py)
    py = re.sub(r"\b(AND|And)\b", "and", py)
    py = re.sub(r"\b(OR|Or)\b", "or", py)
    py = re.sub(r"\b(NOT|Not)\b", "not", py)
    py = py.strip()
    if "[" in py or "]" in py:
        raise FormulaError("A [ without its ] (variables are written [Pleat height (mm)]).")
    try:
        tree = ast.parse(py, mode="eval")
    except SyntaxError:
        raise FormulaError("That isn't a formula the suite can work out (numbers, [variables], + - * / ^ and brackets).") from None
    tree = _lists(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Load, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod, ast.BitAnd,
                             ast.USub, ast.UAdd, ast.Not, ast.BoolOp, ast.And, ast.Or, ast.Compare, ast.Eq, ast.NotEq,
                             ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Tuple)):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)) and not isinstance(node.value, bool):
            continue
        if isinstance(node, ast.Name) and (node.id in slots or node.id in FUNCS):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS and not node.keywords:
            continue
        raise FormulaError("Only numbers, \"text\", [variables], + - * / ^, & (joins text), = < > <= >= <>, and / or / not, brackets and "
                           "round(), min(), max(), abs(), ceil(), floor().")
    return tree, slots


def is_formula(text):
    s = str(text or "").strip()
    return bool(s) and _num(s) is None


def check(expr):
    """Raise FormulaError if the formula can't be worked out for any part (a typo, an unknown variable)."""
    _parse(expr)


def used(expr):
    """The variables a formula uses (their names as written in the list)."""
    try:
        _, slots = _parse(expr)
    except FormulaError:
        return []
    byname = {_norm(v["name"]): v["name"] for v in variables()}
    return [byname.get(n, n) for n in dict.fromkeys(slots.values())]


def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise FormulaError(f"{node.id} needs brackets: {node.id}(…).")
        return env[node.id]
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env)
        if isinstance(node.op, ast.Not):
            return 0.0 if _truth(v) else 1.0
        _need_num(v)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BoolOp):
        vals = [_truth(_eval(v, env)) for v in node.values]
        return 1.0 if (all(vals) if isinstance(node.op, ast.And) else any(vals)) else 0.0
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)) and isinstance(node.comparators[0], ast.Tuple):
            hit = any(_compare(ast.Eq(), left, _eval(e, env)) for e in node.comparators[0].elts)
            return 1.0 if hit == isinstance(node.ops[0], ast.In) else 0.0
        for op, right_node in zip(node.ops, node.comparators):
            right = _eval(right_node, env)
            if not _compare(op, left, right):
                return 0.0
            left = right
        return 1.0
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, env), _eval(node.right, env)
        # text: + joins with a space ([Pleat height (mm)] + [Media type] → "23 Particulate"), & joins as it is
        # ([Pleat height (mm)] & "mm" → "23mm"); text that is a number ("8.1") still adds as one
        if isinstance(node.op, ast.BitAnd):
            return _as_text(a) + _as_text(b)
        if isinstance(node.op, ast.Add) and (_text_only(a) or _text_only(b)):
            return " ".join(t for t in (_as_text(a).strip(), _as_text(b).strip()) if t)
        a, b = _as_num(a), _as_num(b)
        _need_num(a)
        _need_num(b)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.Div):
            return a / b
        if isinstance(node.op, ast.Mod):
            return a % b
        if abs(b) > 10 or abs(a) > 1e6:
            raise FormulaError("That power is too big.")
        return a ** b
    if isinstance(node, ast.Call):
        args = [_eval(a, env) for a in node.args]
        for a in args:
            _need_num(a)
        if node.func.id == "round":
            return float(round(args[0], int(args[1]) if len(args) > 1 else 0))
        return float(FUNCS[node.func.id](*args))
    raise FormulaError("Not a formula.")


def _as_text(v):
    return v if isinstance(v, str) else fmt(v)


def _as_num(v):
    """Text that is a number ("8.1", " 24 ") counts as that number."""
    if isinstance(v, str):
        n = _num(v.strip())
        return v if n is None else n
    return v


def _text_only(v):
    return isinstance(v, str) and _num(v.strip()) is None


def _need_num(v):
    if isinstance(v, str):
        raise FormulaError(f"\"{v}\" is text: text works with + or & (to join it) and = or <> (to compare it).")


def _truth(v):
    return bool(v.strip()) if isinstance(v, str) else bool(v)


def _compare(op, a, b):
    """= and <> compare numbers (to the nearest thousandth) or text (any letter case); < > <= >= only numbers."""
    if isinstance(a, str) or isinstance(b, str):
        if not isinstance(op, (ast.Eq, ast.NotEq)):
            raise FormulaError("Text can only be compared with = or <>.")
        ta = a if isinstance(a, str) else fmt(a)   # a number-looking setting (Screw # 8.1) compares with "8.1" too
        tb = b if isinstance(b, str) else fmt(b)
        same = ta.strip().lower() == tb.strip().lower()
        return same if isinstance(op, ast.Eq) else not same
    if isinstance(op, ast.Eq):
        return abs(a - b) < 1e-3
    if isinstance(op, ast.NotEq):
        return abs(a - b) >= 1e-3
    return {ast.Lt: a < b, ast.LtE: a <= b + 1e-9, ast.Gt: a > b, ast.GtE: a >= b - 1e-9}[type(op)]


def condition(expr, vals):
    """A Show when condition for a filter: (True / False, or None when it can't be checked, [missing names], error)."""
    if not str(expr or "").strip():
        return True, [], ""
    try:
        tree, slots = _parse(expr)
    except FormulaError as e:
        return None, [], str(e)
    missing = [n for n in dict.fromkeys(slots.values()) if n not in vals]
    if missing:
        byname = {_norm(v["name"]): v["name"] for v in variables()}
        return None, [byname.get(m, m) for m in missing], ""
    try:
        return _truth(_eval(tree, {k: vals[n] for k, n in slots.items()})), [], ""
    except FormulaError as e:
        return None, [], str(e)
    except (ZeroDivisionError, OverflowError, ValueError, TypeError) as e:
        return None, [], f"Can't be checked ({e})."


def evaluate(expr, vals, allow_text=False):
    """(number or None, [missing variable names], error or ""): a plain number is itself. With allow_text, a formula
    that comes out as text (a parameter set to [Helix #], "24/32") gives that text."""
    n = _num(str(expr or "").strip())
    if n is not None:
        return n, [], ""
    try:
        tree, slots = _parse(expr)
    except FormulaError as e:
        return None, [], str(e)
    missing = [n for n in dict.fromkeys(slots.values()) if n not in vals]
    if missing:
        byname = {_norm(v["name"]): v["name"] for v in variables()}
        return None, [byname.get(m, m) for m in missing], ""
    try:
        v = _eval(tree, {k: vals[n] for k, n in slots.items()})
        if isinstance(v, str) and allow_text:
            return v, [], ""
        if isinstance(v, str):
            raise FormulaError(f"Works out to text (\"{v}\"), not a number.")
    except FormulaError as e:
        return None, [], str(e)
    except (ZeroDivisionError, OverflowError, ValueError, TypeError) as e:
        return None, [], "Can't be worked out for this part (" + ("divides by zero" if isinstance(e, ZeroDivisionError) else str(e) or "out of range") + ")."
    if not math.isfinite(v):
        return None, [], "Can't be worked out for this part."
    return v, [], ""


def fmt(v):
    if v is None:
        return ""
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def resolve_params(params, part):
    """A revision's parameters worked out for a part: each with value/min/max as numbers (text), the formulas as
    written, and what's missing. [{name, desc, unit, target, min, max, f_target, f_min, f_max, missing, err}]."""
    vals = values_for(part) if any(is_formula(p.get(k)) for p in params for k in ("target", "min", "max")) else {}
    out = []
    for p in params:
        row = {"name": p.get("name") or "", "desc": p.get("desc") or "", "unit": p.get("unit") or "", "missing": [], "err": ""}
        for k in ("target", "min", "max"):
            raw = str(p.get(k) or "").strip()
            if not raw:
                row[k], row["f_" + k] = "", ""
                continue
            if k == "target" and re.fullmatch(r"\d+ ?/ ?\d+", raw):   # a size typed as a fraction (a 24/32 helix), not a sum to work out
                row[k], row["f_" + k] = raw, ""
                continue
            v, miss, err = evaluate(raw, vals, allow_text=True)   # a setting can be text: [Helix #] → 24/32
            row[k] = v if isinstance(v, str) else fmt(v)
            row["f_" + k] = raw if is_formula(raw) else ""
            row["missing"] += [m for m in miss if m not in row["missing"]]
            row["err"] = row["err"] or err
        out.append(row)
    return out


# Parameters, the filter's data and formulas inside a step's text: "Set the screws to {Screw height}" shows
# "Set the screws to 31.5 mm". {Name} is a parameter's target with its unit, or the filter's own value for one of the
# variables ({Screw #}); {Name:min}, {Name:max} and {Name:range} a parameter's limits; {Name:was} the value for the
# filter the machine is changing from; {[Pleat height (mm)] + 1} works a formula out on the spot (a number, no unit).
PLACE = re.compile(r"\{([^{}\n]{1,200})\}")
PARTS = {"target": "target", "min": "min", "max": "max", "range": "range", "name": "name"}   # name: {Asset · X:name}


def _split(ref):
    """{Name:range:was} → ("Name", "range", True). A colon that isn't one of these stays part of the name."""
    bits = [b.strip() for b in ref.split(":")]
    flags = [b.lower() for b in bits[1:]]
    if bits[1:] and all(f in PARTS or f == "was" for f in flags):
        return bits[0], next((PARTS[f] for f in flags if f in PARTS), "target"), "was" in flags
    return ref.strip(), "target", False


def closest_name(name, param_names):
    """A mistyped parameter or filter value name corrected to the one meant: "Hlix #" → "Helix #", "screw#" →
    "Screw #". None when it's already right, or when nothing is close enough or two names are equally close (no guessing)."""
    import difflib
    known = {}
    for n in [*(param_names or []), *(v["name"] for v in variables())]:
        if n:
            known.setdefault(_norm(n), n)
    k = _norm(name)
    if not k or k in known:
        return None
    squash = lambda s: re.sub(r"[\s_\-]+", "", s)   # noqa: E731  (spaces, dashes and underscores don't count)
    same = [v for kk, v in known.items() if squash(kk) == squash(k)]
    if len(same) == 1:
        return same[0]
    scored = sorted(((difflib.SequenceMatcher(None, k, kk).ratio(), v) for kk, v in known.items()), key=lambda t: -t[0])
    if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
        return scored[0][1]
    return None


def correct_text(text, param_names, fixes=None):
    """A step's text with each mistyped name in {…} (and in [ ] inside a {formula}) corrected; fixes gets
    (as typed, corrected) for each change."""
    def fix(name):
        c = closest_name(name, param_names)
        if c and fixes is not None and (name, c) not in fixes:
            fixes.append((name.strip(), c))
        return c

    def place(m):
        ref = m.group(1)
        if "[" in ref:
            return "{" + VAR.sub(lambda v: "[" + (fix(v.group(1)) or v.group(1)) + "]", ref) + "}"
        name, _, _ = _split(ref)
        c = fix(name)
        return "{" + (c + ref.strip()[len(name):] if c else ref) + "}"
    return PLACE.sub(place, str(text or ""))


def correct_formula(expr, fixes=None):
    """A formula or condition with each mistyped [name] corrected to the filter value meant ([Pleat hieght (mm)] →
    [Pleat height (mm)]); fixes gets (as typed, corrected)."""
    def one(m):
        c = closest_name(m.group(1), [])
        if c and fixes is not None and (m.group(1).strip(), c) not in fixes:
            fixes.append((m.group(1).strip(), c))
        return "[" + (c or m.group(1)) + "]"
    return VAR.sub(one, str(expr or ""))


def check_text(text, param_names):
    """Raise FormulaError for a {…} in a step that isn't a parameter, one of the filter's variables or a formula."""
    names = {_norm(n) for n in param_names if n} | {_norm(v["name"]) for v in variables()}
    for m in PLACE.finditer(str(text or "")):
        ref = m.group(1)
        if "[" in ref:
            check(ref)
            continue
        name, _, _ = _split(ref)
        if _norm(name) not in names:
            raise FormulaError(f"{{{ref}}}: there's no parameter or filter value called {name}. Use Insert variable to pick one, "
                               "e.g. {" + (sorted(param_names)[0] if param_names else "Screw #") + "}.")


class Filled:
    """A filter's worked-out values for steps: its parameters (resolved) and its own data (vals)."""
    def __init__(self, params, part):
        self.part = part or ""
        self.resolved = resolve_params(params, self.part) if self.part else resolve_params(params, "")
        self._vals = None
        self.by = {_norm(p["name"]): p for p in self.resolved}

    @property
    def vals(self):
        if self._vals is None:
            self._vals = values_for(self.part)   # (with no part: the machine's parameters only)
        return self._vals

    def raw(self, name):
        """The value to compare (a parameter's target, else the filter's value): None when unknown."""
        p = self.by.get(_norm(name))
        if p is not None:
            return None if p.get("missing") or p.get("err") or not p.get("target") else (_num(p["target"]) if _num(p["target"]) is not None else p["target"])
        return self.vals.get(_norm(name))


def _asset(name, how, part):
    """{Asset · Name} in a step: the machine's asset of that name, with its number, or its setting for the filter
    being run when it has settings by filter (Maintenance › Assets). {Asset · Name:name} always names it."""
    label = name.strip()[len(AS):].strip()
    machine = MACHINE.get()
    if not machine:
        return f"{label} (on the machine it's run on)"
    from maintenance.models import Asset
    a = (Asset.objects.filter(machine=machine, name__iexact=label, template=False, retired__isnull=True).order_by("-active", "pk").first())
    if not a:
        return f"({label}: no asset of that name on {machine})"
    named = a.name + (f" ({a.tag})" if a.tag else "")
    if how == "name":
        return named
    from maintenance.assetsettings import get, value_for
    if not get(a.pk):
        return named
    v, unit = value_for(a, part)
    if v is None:
        return f"({named}: no setting for {part or 'this filter'})"
    return f"{v}{' ' + unit if unit else ''}"


def _show(name, part, f):
    """One {Name…} for one filter, as text."""
    if _norm(name).startswith(_norm(AS)):
        return _asset(name, part, f.part if f.part != "x" else "")
    p = f.by.get(_norm(name))
    if p is not None:
        unit = f" {p['unit']}" if p.get("unit") else ""
        if p.get("missing"):
            return f"(not on file: {', '.join(p['missing'])})"
        if part == "range":
            lo, hi = p.get("min"), p.get("max")
            val = f"{lo}–{hi}" if lo and hi else f"≥ {lo}" if lo else f"≤ {hi}" if hi else ""
        else:
            val = p.get(part) or ""
        return f"{val}{unit}" if val else f"({p['name']}: no {('value' if part == 'target' else part)} set)"
    byname = {_norm(x["name"]): x["name"] for x in variables()}
    mp = _norm(name).startswith(_norm(MP))   # a machine parameter: known without a filter, with its unit
    if (not f.part and not mp) or _norm(name) not in byname:
        return None   # not a parameter or one of the filter's values: left as written
    v = f.vals.get(_norm(name))
    if mp and v is not None:
        from hmi.machineparams import params_of
        unit = next((p.get("unit") for p in params_of(MACHINE.get()) if _norm(MP + p["name"]) == _norm(name)), "")
        return (fmt(v) if not isinstance(v, str) else v) + (f" {unit}" if unit else "")
    if v is None:
        return f"(not on file: {byname[_norm(name)]})"
    return fmt(v) if not isinstance(v, str) else v


def fill_text(text, resolved, vals=None, old=None, now=None):
    """A step's text with each {…} replaced by its value for the part. A value the part doesn't have reads "(not on
    file: …)": the step still shows, never a guessed number. {Name:was} is the value for the filter changed from (old)."""
    if now is None:   # called with resolved params and vals directly
        now = Filled([], "")
        now.resolved, now.by, now._vals = resolved or [], {_norm(p["name"]): p for p in resolved or []}, vals if vals is not None else {}
        now.part = "x" if vals else ""

    def one(m):
        ref = m.group(1)
        if "[" in ref:
            v, missing, err = evaluate(ref, now.vals, allow_text=True)   # {[Pleat height (mm)] + [Media type]} → 23 Particulate
            if missing:
                return f"(not on file: {', '.join(missing)})"
            return v if isinstance(v, str) else fmt(v) if v is not None else f"({err or 'can’t be worked out'})"
        name, part, was = _split(ref)
        if was:
            if old is None or not old.part:
                return "(the filter before isn't known)"
            got = _show(name, part, old)
        else:
            got = _show(name, part, now)
        return m.group(0) if got is None else got
    return PLACE.sub(one, str(text or ""))


def same_value(name, now, old):
    """Is this parameter / filter value the same for the new filter and the one before? None when either isn't known."""
    a, b = now.raw(name), old.raw(name) if old else None
    if a is None or b is None:
        return None
    try:
        return _compare(ast.Eq(), a, b)
    except FormulaError:
        return None


def watch_names(text):
    """The names a step compares ("Helix #, Screw #"): [name]."""
    return [n for n in (" ".join(x.replace("[", "").replace("]", "").replace("{", "").replace("}", "").split()) for x in str(text or "").split(","))
            if n]


def _says(names, one, many):
    """"Screw # stays" / "Helix # and Screw # stay"."""
    names = [str(n).strip() for n in names]
    return (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]) + " " + (one if len(names) == 1 else many)


def changes_pick(s, now, old, why=None, go=None):
    """What an "only if it changes" step says for this changeover: None for its own text, "skip" to leave it out, or
    the other wording. Its cases are checked in order (each: these stay the same and these change); then, when
    everything it compares stays the same, its "same" wording (blank: skip). A value that isn't known for either
    filter can't be compared: the step's own text. why (a list): the reason is added to it, for the note under the
    step ("case 2: Helix # stays the same and Screw # changes"). go (a list): where the case that fits goes next
    ("step:<step id>", "wi:<WI number>"), when it says."""
    names = watch_names(s.get("watch"))
    cache = {}

    def same(n):
        k = _norm(n)
        if k not in cache:
            cache[k] = same_value(n, now, old)
        return cache[k]
    for i, c in enumerate(s.get("cases") or [], 1):
        need_same, need_changed = watch_names(c.get("same")), watch_names(c.get("changed"))
        if not (need_same or need_changed):
            continue
        if all(same(n) is True for n in need_same) and all(same(n) is False for n in need_changed):
            if why is not None:
                why.append(f"case {i}: " + " and ".join(x for x in (need_same and _says(need_same, "stays the same", "stay the same"),
                                                                       need_changed and _says(need_changed, "changes", "change")) if x))
            if go is not None and c.get("go"):
                go.append(c["go"])
            t = str(c.get("text") or "").strip()
            return t or "skip"
    if names and all(same(n) is True for n in names):
        if why is not None:
            why.append(_says(names, "is the same", "are all the same"))
        t = str(s.get("same") or "").strip()
        return t or "skip"
    return None


MAX_FILLED = 400   # steps after working out every answer to the questions (each answer's steps are kept)


def fill_steps(steps, params, part, old_part=None, cards=True, _seen=None):
    """Steps worked out for a part (and the one before it, when changing over), and the parameters: (steps, resolved).
    - {…} filled in;
    - a special card step shows its card here only when the filter meets the card's conditions (or they can't be
      checked: shown, marked), else it's left out;
    - a step set to "only if it changes" uses its other wording (or is left out) when the value is the same;
    - a case can then go to a later step (the steps between are left out) or carry on in another work instruction
      (its approved steps, worked out the same way, in place of the rest of this one; "from" marks its first step);
    - a yes/no question ("ask") is answered at the kiosk: the steps for each answer are all here, each with "gate",
      the answers it needs ([[index of the question in this list, "yes" or "no"], ...]), and "when" in words. A step
      whose question isn't answered yet isn't shown. Each answer can carry on, go to a later step, carry on in another
      work instruction, or skip the rest of this one ("end")."""
    out, extra = [], []
    first = _Wi(steps, params, part, old_part)

    def emit(row, gate):
        if len(out) < MAX_FILLED:
            out.append({**row, **({"gate": [list(g) for g in gate]} if gate else {})})
            return True
        return False

    def follow(w, target, i, gate, seen, label_into=None):
        """Carry on from step i of w as target says."""
        if target == "end":
            return
        if target.startswith("step:") and w.pos.get(target[5:], -1) > i:
            walk(w, w.pos[target[5:]], gate, seen)
        elif target.startswith("wi:") and target[3:] not in seen and len(seen) < 5:
            other = _other_wi(target[3:])
            if other:
                x, r = other
                o = _Wi(r.steps, r.params, part, old_part)
                extra.extend(q for q in o.now.resolved if _norm(q.get("name")) not in {_norm(e.get("name")) for e in first.now.resolved + extra})
                n0 = len(out)
                walk(o, 0, gate, seen | {target[3:]})
                if len(out) > n0:
                    out[n0] = {**out[n0], "from": f"{x.doc_no} · {x.title}"}
            else:
                walk(w, i + 1, gate, seen)
        else:
            walk(w, i + 1, gate, seen)

    def says(w, target, i):
        if target == "end":
            return "skip the rest of this instruction"
        if target.startswith("step:") and w.pos.get(target[5:], -1) > i:
            return f"go to step {w.pos[target[5:]] + 1}"
        if target.startswith("wi:"):
            other = _other_wi(target[3:])
            return f"carry on in {other[0].doc_no} · {other[0].title}" if other else "carry on"
        return "carry on"

    def walk(w, i, gate, seen):
        now, old = w.now, w.old
        while i < len(w.steps):
            s = w.steps[i]
            if s.get("ask"):   # a yes/no question: both answers' steps, each kept for its answer
                yes, no = str(s.get("yes") or ""), str(s.get("no") or "")
                if not emit({"id": s.get("id"), "ask": True, "text": fill_text(s.get("text"), None, old=old, now=now), "caution": "", "media": [],
                             "yesSays": says(w, yes, i), "noSays": says(w, no, i)}, gate):
                    return
                qi = len(out) - 1
                if yes == no:   # both answers go the same way
                    follow(w, yes, i, gate + [[qi, "any"]], seen)
                else:
                    follow(w, yes, i, gate + [[qi, "yes"]], seen)
                    follow(w, no, i, gate + [[qi, "no"]], seen)
                return
            if s.get("card"):
                if cards:
                    c = card_step(s["card"], part, old_part) if part else None
                    if c and not emit({**c, "media": c.get("media") or []}, gate):
                        return
                i += 1
                continue
            s = dict(s)
            go = []
            shown = True
            if s.get("watch") and old is not None:
                why = []
                pick = changes_pick(s, now, old, why, go)
                if pick is not None and pick != "skip":
                    s["text"], s["caution"], s["unchanged"] = pick, "", (why[0] if why else True)
                    s.pop("tr", None)   # its translation is of the step's own text, not of this case's wording
                shown = pick != "skip"
            tr = s.get("tr")
            if tr:   # the second language, filled in the same way (instructions/translate.py)
                tr = {**tr, "text": fill_text(tr.get("text"), None, old=old, now=now), "caution": fill_text(tr.get("caution"), None, old=old, now=now)}
            if shown and not emit({**s, "text": fill_text(s.get("text"), None, old=old, now=now),
                                   "caution": fill_text(s.get("caution"), None, old=old, now=now), **({"tr": tr} if tr else {})}, gate):
                return
            jump = go[0] if go else ""
            if jump.startswith("step:") and w.pos.get(jump[5:], -1) > i:
                t = w.pos[jump[5:]]
                if shown:
                    out[-1]["then"] = f"then on to step {t + 1}" + (f" (step{'s' if t - i > 2 else ''} {i + 2}{'–' + str(t) if t - i > 2 else ''} left out)" if t - i > 1 else "")
                i = t
                continue
            if jump.startswith("wi:") and jump[3:] not in seen and len(seen) < 5 and _other_wi(jump[3:]):
                x, _ = _other_wi(jump[3:])
                if shown:
                    out[-1]["then"] = f"then carries on in {x.doc_no} · {x.title}"
                follow(w, jump, i, gate, seen)
                return
            i += 1

    walk(first, 0, [], set(_seen or ()))
    for row in out:   # in words: which answers a step needs
        if row.get("gate"):
            row["when"] = " and ".join(f"{'Yes' if a == 'yes' else 'No' if a == 'no' else 'either answer'} to “{out[q]['text']}”"
                                       for q, a in row["gate"] if q < len(out))
    return out, first.now.resolved + extra


class _Wi:
    """One instruction's steps being worked out: its parameters for the new filter (now) and the one before (old)."""
    def __init__(self, steps, params, part, old_part):
        self.steps = list(steps or [])
        self.now = Filled(params, part)
        self.old = Filled(params, old_part) if old_part else None
        self.pos = {str(s.get("id")): i for i, s in enumerate(self.steps) if s.get("id")}


def answered(steps, answers):
    """Which of a changeover's steps show for the answers given so far ({question index: "yes"/"no"}): their indexes.
    A step shows when every question it waits on has the answer it needs ("any": any answer)."""
    got = {str(k): v for k, v in (answers or {}).items()}
    return [i for i, s in enumerate(steps) if all(got.get(str(q)) in (("yes", "no") if a == "any" else (a,)) for q, a in s.get("gate") or [])]


def _other_wi(doc):
    """A work instruction a case carries on in: (instruction, its approved revision), or None."""
    from .models import Instruction
    x = Instruction.objects.filter(doc_no=doc, active=True).exclude(kind="note").first()
    r = x.current() if x else None
    return (x, r) if r else None


def card_step(doc, part, old_part=None):
    """A special note card (by its WI number) as a step for this filter: None when it's not for it (or not approved),
    or when the card names machines and the steps are being worked out for another one (on_machine)."""
    from .cmds import _Vals, applies
    from .models import Instruction
    x = Instruction.objects.filter(doc_no=doc, kind="note", active=True).first()
    r = x.current() if x else None
    if not r:
        return None
    names = {m.name for m in x.machines.all()}
    if names and MACHINE.get() and MACHINE.get() not in names:
        return None   # the card is for other machines
    ok, missing = applies(x, part, _Vals(part))
    if ok is False:
        return None
    lines, _ = fill_steps(r.steps, r.params, part, old_part, cards=False)
    return {"text": f"Special note: {x.title}", "caption": x.title,
            "media": [m for ln in lines for m in ln.get("media") or []],
            "note": {"id": x.pk, "doc": x.doc_no, "title": x.title, "rev": r.pk, "unchecked": missing if ok is None else [],
                     "lines": [{"text": ln.get("text") or "", "caution": ln.get("caution") or ""} for ln in lines]}}
