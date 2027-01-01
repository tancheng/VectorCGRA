#!/usr/bin/env python3
"""
VectorCGRA Architecture Extractor & PR Diff Tool
================================================
Parses VectorCGRA PyMTL3 RTL sources via Python's standard `ast` module
(zero PyMTL3 / Verilator dependencies) to emit:
  - Machine-readable `arch_spec.json` (for the 2D Explorer, UIs, and AI Agents)
  - Full AST-derived per-module schematics: ports (including inherited base
    ports), parameters, subcomponents, real `//=` structural connections
    (including field-level, ternary, dict-alias, and helper-function wiring),
    ordered FSM states, `@update`/`@update_ff` blocks with full read/write sets,
    parent reverse-links, external library components, and `doc/figures/` links.
  - Optional PR Architecture Diff (`--diff <git-ref>`) and Markdown summary.

Usage:
  python3 doc/arch-explorer/extract_arch.py
  python3 doc/arch-explorer/extract_arch.py --diff origin/master --markdown /tmp/arch_diff.md
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


SCHEMA_VERSION = "2.1.0"

RTL_SCAN_DIRS = [
    "multi_cgra",
    "cgra",
    "controller",
    "tile",
    "mem",
    "noc",
    "rf",
    "fu",
]

# Non-*RTL.py base classes whose construct() defines inherited ports for subclasses
BASE_CLASS_FILES = [
    "fu/basic/Fu.py",
    "fu/basic/TwoPrlCombo.py",
    "fu/basic/TwoSeqCombo.py",
    "fu/basic/ThreeCombo.py",
    "fu/basic/FourCombo.py",
    "lib/basic/val_rdy/queues.py",
]

PORT_CONSTRUCTORS = {
    "InPort": ("in", "port"),
    "OutPort": ("out", "port"),
}


def classify_port_constructor(callee: Optional[str]) -> Optional[Tuple[str, str]]:
    """Recognize built-in ports and any *RecvIfc* / *SendIfc* interface automatically."""
    if not callee:
        return None
    if callee in PORT_CONSTRUCTORS:
        return PORT_CONSTRUCTORS[callee]
    if callee.endswith(("RecvIfcRTL", "RecvIfc")):
        return ("in", "credit_recv" if "Credit" in callee else "val_rdy_recv")
    if callee.endswith(("SendIfcRTL", "SendIfc")):
        return ("out", "credit_send" if "Credit" in callee else "val_rdy_send")
    return None


KNOWN_COMPONENT_CONSTRUCTORS = {
    "RegisterFile",
    "FunctionUnit",
    "FuList",
    "Mux",
    "Encoder",
    "AddFN",
    "MulFN",
    "Div",
    "SumUnit",
    "ReduceMulUnit",
}


def is_component_callee(callee: Optional[str], extra_classes: Set[str]) -> bool:
    if not callee or classify_port_constructor(callee) or callee in ("Wire", "Bits", "PhysicalDimension"):
        return False
    return callee.endswith("RTL") or callee in KNOWN_COMPONENT_CONSTRUCTORS or callee in extra_classes

LEVEL_BY_CATEGORY = {
    "multi_cgra": "L0",
    "noc": "L2",
    "cgra": "L1",
    "controller": "L1",
    "tile": "L2",
    "mem": "L2",
    "rf": "L2",
    "fu": "L3",
    "lib": "L2",
}

# Only pin modules whose architectural root level differs from their directory
# (e.g. top-level system wrappers stored under cgra/ or mem/). All shared noc/
# and mem/ subcomponents automatically inherit their level from the instantiation graph.
LEVEL_OVERRIDES = {
    "IntegratedCgraWithDmaRTL": "L0",
    "IntegratedIm2ColWithCgraRTL": "L0",
    "DmaEngineRTL": "L0",
    "Im2colEngineRTL": "L0",
    "FlexibleFuRTL": "L2",
    "FuOutMuxRTL": "L2",
}

# Optional additive hints for raster figures (.png) whose filenames do not embed
# an RTL class name. All .svg figures and named .png figures auto-link via text/name scan.
FIGURE_MODULE_MAP: Dict[str, List[str]] = {
    "doc/figures/multi_cgra_coordinate_and_storage_way.png": ["MeshMultiCgraTemplateRTL", "MeshMultiCgraRTL"],
    "doc/figures/preload_data_into_SRAM_banks.png": ["DataMemControllerRTL", "DataMemWrapperRTL"],
    "doc/figures/multi_cgra_weight_stationary_systolic_array.png": ["MeshMultiCgraTemplateRTL"],
    "doc/figures/weight_stationary_systolic_array.png": ["CgraTemplateRTL"],
}


def run_git(repo_root: Path, args: List[str]) -> Optional[str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root)] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return None


def safe_unparse(node: Optional[ast.AST]) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def run_git_strict(repo_root: Path, args: List[str]) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo_root)] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if res.returncode != 0:
        err = res.stderr.strip() or f"git {' '.join(args)} failed with exit code {res.returncode}"
        raise RuntimeError(err)
    return res.stdout


class SourceProvider:
    """Reads files either from the working tree or a specific git ref."""

    def __init__(self, repo_root: Path, git_ref: Optional[str] = None):
        self.repo_root = repo_root
        self.git_ref = git_ref
        if self.git_ref:
            # Validate ref upfront so unresolved refs fail loudly instead of looking like an empty repo
            run_git_strict(self.repo_root, ["rev-parse", "--verify", f"{self.git_ref}^{{commit}}"])

    def list_files(self, predicate) -> List[str]:
        if self.git_ref:
            out = run_git_strict(self.repo_root, ["ls-tree", "-r", "--name-only", self.git_ref])
            return sorted(rel.strip() for rel in out.splitlines() if predicate(rel.strip()))

        matched: List[str] = []
        for p in self.repo_root.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(self.repo_root).as_posix()
            if rel.startswith(".git/"):
                continue
            if predicate(rel):
                matched.append(rel)
        return sorted(matched)

    def list_rtl_files(self) -> List[str]:
        def pred(rel: str) -> bool:
            if not rel.endswith("RTL.py"):
                return False
            parts = rel.split("/")
            if not parts or parts[0] not in RTL_SCAN_DIRS:
                return False
            if "test" in parts or "translate" in parts:
                return False
            return True
        return self.list_files(pred)

    def list_figures(self) -> List[str]:
        def pred(rel: str) -> bool:
            return rel.startswith("doc/figures/") and rel.lower().endswith((".svg", ".png"))
        return self.list_files(pred)

    def read_text(self, rel_path: str, required: bool = False) -> Optional[str]:
        if self.git_ref:
            res = subprocess.run(
                ["git", "-C", str(self.repo_root), "show", f"{self.git_ref}:{rel_path}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if res.returncode != 0:
                if required:
                    raise RuntimeError(f"git show {self.git_ref}:{rel_path} failed: {res.stderr.strip()}")
                return None
            return res.stdout
        full = self.repo_root / rel_path
        if not full.exists():
            if required:
                raise RuntimeError(f"File not found: {full}")
            return None
        return full.read_text(encoding="utf-8", errors="replace")


def classify_module(rel_path: str, class_name: str) -> Tuple[str, str, str]:
    parts = rel_path.split("/")
    category = parts[0] if parts else "other"
    sub_category = parts[1] if len(parts) > 2 else category
    level = LEVEL_OVERRIDES.get(class_name, LEVEL_BY_CATEGORY.get(category, "L2"))
    return category, sub_category, level


def extract_call_info(expr: ast.AST) -> Tuple[Optional[str], List[str], bool]:
    is_array = False
    target = expr
    if isinstance(expr, ast.ListComp):
        is_array = True
        target = expr.elt
        if isinstance(target, ast.ListComp):
            target = target.elt
    elif isinstance(expr, ast.List) and expr.elts:
        is_array = True
        target = expr.elts[0]

    if not isinstance(target, ast.Call):
        return None, [], is_array

    func = target.func
    callee: Optional[str] = None
    if isinstance(func, ast.Name):
        callee = func.id
    elif isinstance(func, ast.Attribute):
        callee = func.attr

    args = [safe_unparse(a) for a in target.args]
    args += [f"{kw.arg}={safe_unparse(kw.value)}" for kw in target.keywords if kw.arg]
    return callee, args, is_array


def collect_imports(tree: ast.Module) -> Tuple[Dict[str, str], List[str]]:
    """Returns ({local_name: module_path}, [ordered_imported_names])."""
    imp: Dict[str, str] = {}
    ordered: List[str] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            mod = ("." * node.level) + (node.module or "")
            for alias in node.names:
                local = alias.asname or alias.name
                imp[local] = f"{mod}.{alias.name}"
                ordered.append(local)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name
                imp[local] = alias.name
                ordered.append(local)
    return imp, ordered


def unwrap_attr_chain(node: ast.AST, aliases: Dict[str, List[str]]) -> Optional[List[str]]:
    """Convert AST like `s.controller.cgra_id`, `ctrl.ni.send_ctrl[v]`, `getattr(s.recv[i].msg, name)`, or `x if c else x[v]` -> ['controller', 'cgra_id']."""
    if isinstance(node, ast.IfExp):
        return unwrap_attr_chain(node.body, aliases) or unwrap_attr_chain(node.orelse, aliases)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 1
    ):
        return unwrap_attr_chain(node.args[0], aliases)
    parts: List[str] = []
    cur = node
    while True:
        if isinstance(cur, ast.Subscript):
            cur = cur.value
        elif isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        elif isinstance(cur, ast.Name):
            if cur.id in ("s", "self"):
                parts.reverse()
                return parts
            if cur.id in aliases:
                parts.reverse()
                return aliases[cur.id] + parts
            return None
        else:
            return None


def extract_numeric_state(expr: ast.AST) -> Optional[int]:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, int):
        return int(expr.value)
    if isinstance(expr, ast.Call) and expr.args and isinstance(expr.args[0], ast.Constant) and isinstance(expr.args[0].value, int):
        return int(expr.args[0].value)
    return None


def parse_rtl_file(
    rel_path: str,
    source: str,
    common_state_order: Dict[str, int],
    include_non_rtl_classes: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing {rel_path}:{exc.lineno}: {exc.msg}") from exc

    imports, ordered_imports = collect_imports(tree)
    file_doc = (ast.get_docstring(tree) or "").strip()
    file_stem = Path(rel_path).stem

    # Collect same-file Component / VerilogPlaceholder helper classes (e.g. Div, SumUnit, ReduceMulUnit)
    same_file_components: Set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.ClassDef):
            bnames = {safe_unparse(b) for b in n.bases}
            if bnames & {"Component", "VerilogPlaceholder", "Fu"} or n.name.endswith("RTL"):
                same_file_components.add(n.name)

    # Module-level FSM state constants with numeric order
    file_fsm_states: List[Tuple[int, str]] = []
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            nm = n.targets[0].id
            if re.match(r"^(STATE_|CCU_STATE_|S_[A-Z])", nm):
                num = extract_numeric_state(n.value)
                file_fsm_states.append((num if num is not None else len(file_fsm_states), nm))

    modules: List[Dict[str, Any]] = []

    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if not include_non_rtl_classes and not node.name.endswith("RTL"):
            continue

        bases = [safe_unparse(b) for b in node.bases]
        cls_doc = (ast.get_docstring(node) or "").strip()
        # Only fall back to file docstring for the primary class matching the filename
        summary = cls_doc or (file_doc if node.name == file_stem else "")
        summary_lines = [
            ln.strip()
            for ln in summary.splitlines()
            if ln.strip() and not set(ln.strip()) <= {"=", "-", "#", "+"}
        ]
        if summary_lines and summary_lines[0].endswith(".py"):
            summary_lines = summary_lines[1:]
        summary_lines = [ln for ln in summary_lines if not ln.startswith(("Author", "Date"))]
        clean_doc = "\n".join(summary_lines[:6])

        params: List[Dict[str, Optional[str]]] = []
        ports: List[Dict[str, Any]] = []
        subcomponents: List[Dict[str, Any]] = []
        wires: List[Dict[str, Any]] = []
        fsm_pairs: List[Tuple[int, str]] = list(file_fsm_states)
        raw_connections: List[Tuple[List[str], List[str], int]] = []
        update_blocks: List[Dict[str, Any]] = []
        calls_super = False

        seen_ports: Dict[str, Dict[str, Any]] = {}
        seen_subs: Dict[Tuple[str, str], Dict[str, Any]] = {}
        seen_wires: Set[str] = set()

        construct_fn = None
        for item in node.body:
            if isinstance(item, ast.FunctionDef) and item.name == "construct":
                construct_fn = item
                break

        if construct_fn is not None:
            args_list = construct_fn.args.args
            defaults = construct_fn.args.defaults
            num_no_default = len(args_list) - len(defaults)
            for idx, arg in enumerate(args_list):
                if idx == 0 and arg.arg in ("s", "self"):
                    continue
                default_val = safe_unparse(defaults[idx - num_no_default]) if idx >= num_no_default else None
                params.append({"name": arg.arg, "default": default_val})

            local_component_vars: Dict[str, Tuple[str, List[str], bool, int]] = {}
            local_class_aliases: Dict[str, List[str]] = {}
            local_attr_aliases: Dict[str, List[str]] = {}
            helper_defs: Dict[str, ast.FunctionDef] = {}

            for p in params:
                if p["default"] and is_component_callee(p["default"], same_file_components):
                    local_class_aliases[p["name"]] = [p["default"]]

            def extract_rtl_class_names(expr: ast.AST) -> List[str]:
                names: List[str] = []
                if isinstance(expr, ast.Name) and is_component_callee(expr.id, same_file_components):
                    names.append(expr.id)
                elif isinstance(expr, ast.IfExp):
                    names.extend(extract_rtl_class_names(expr.body))
                    names.extend(extract_rtl_class_names(expr.orelse))
                return list(dict.fromkeys(names))

            # Pass 1: collect local aliases, class aliases, dict aliases, helper defs, FSM states
            for stmt in ast.walk(construct_fn):
                if isinstance(stmt, ast.FunctionDef) and stmt is not construct_fn:
                    decs = [safe_unparse(d) for d in stmt.decorator_list]
                    if not any(d in ("update", "update_ff") for d in decs):
                        helper_defs[stmt.name] = stmt
                if isinstance(stmt, ast.Call) and isinstance(stmt.func, ast.Attribute) and stmt.func.attr == "construct":
                    if isinstance(stmt.func.value, ast.Call) and isinstance(stmt.func.value.func, ast.Name) and stmt.func.value.func.id == "super":
                        calls_super = True
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                    tgt = stmt.targets[0]
                    if isinstance(tgt, ast.Name):
                        nm = tgt.id
                        if re.match(r"^(STATE_|CCU_STATE_|S_[A-Z])", nm):
                            num = extract_numeric_state(stmt.value)
                            if not any(existing == nm for _, existing in fsm_pairs):
                                fsm_pairs.append((num if num is not None else len(fsm_pairs), nm))
                        cls_names = extract_rtl_class_names(stmt.value)
                        if cls_names:
                            local_class_aliases[nm] = cls_names
                            continue
                        callee, call_args, is_array = extract_call_info(stmt.value)
                        if is_component_callee(callee, same_file_components):
                            local_component_vars[nm] = (callee, call_args, is_array, stmt.lineno)
                        elif isinstance(stmt.value, ast.DictComp):
                            vchain = unwrap_attr_chain(stmt.value.value, local_attr_aliases)
                            if vchain:
                                local_attr_aliases[nm] = vchain
                        else:
                            chain = unwrap_attr_chain(stmt.value, local_attr_aliases)
                            if chain:
                                local_attr_aliases[nm] = chain
                    elif (
                        isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id in ("s", "self")
                        and isinstance(stmt.value, ast.Name)
                        and stmt.value.id in local_component_vars
                    ):
                        # e.g., `s.mesh = mesh` -> alias `mesh` to ['mesh'] for wire tracing
                        local_attr_aliases[stmt.value.id] = [tgt.attr]
                # Track `setattr(s, f'...', xbar)` so `xbar` resolves to the subcomponent attr
                if (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Name)
                    and stmt.value.func.id == "setattr"
                    and len(stmt.value.args) == 3
                    and isinstance(stmt.value.args[0], ast.Name)
                    and stmt.value.args[0].id in ("s", "self")
                    and isinstance(stmt.value.args[2], ast.Name)
                    and stmt.value.args[2].id in local_component_vars
                ):
                    raw_label = safe_unparse(stmt.value.args[1])
                    attr_label = re.sub(r"^[fFrRuUbB]?['\"]|['\"]$", "", raw_label)
                    local_attr_aliases[stmt.value.args[2].id] = [attr_label]
                # Track `routers.append(router)` so `routers[i].send //= ...` resolves to `router_{i}`
                if (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Attribute)
                    and stmt.value.func.attr == "append"
                    and isinstance(stmt.value.func.value, ast.Name)
                    and len(stmt.value.args) == 1
                    and isinstance(stmt.value.args[0], ast.Name)
                    and stmt.value.args[0].id in local_attr_aliases
                ):
                    local_attr_aliases[stmt.value.func.value.id] = local_attr_aliases[stmt.value.args[0].id]

            # Track `for cid, cgra_inst in cgra_by_id.items():` loop variable aliases
            for stmt in ast.walk(construct_fn):
                if isinstance(stmt, ast.For):
                    iter_chain = unwrap_attr_chain(
                        stmt.iter.func.value if (isinstance(stmt.iter, ast.Call) and isinstance(stmt.iter.func, ast.Attribute)) else stmt.iter,
                        local_attr_aliases,
                    )
                    if iter_chain:
                        if isinstance(stmt.target, ast.Name):
                            local_attr_aliases[stmt.target.id] = iter_chain
                        elif isinstance(stmt.target, ast.Tuple) and len(stmt.target.elts) >= 2 and isinstance(stmt.target.elts[-1], ast.Name):
                            local_attr_aliases[stmt.target.elts[-1].id] = iter_chain

            # Pass 2: walk construct statements (including inlining helper calls for `//=`)
            def record_conns_in_stmts(stmts: List[ast.stmt], aliases: Dict[str, List[str]]) -> None:
                for st in stmts:
                    if isinstance(st, ast.FunctionDef):
                        continue
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        ch = unwrap_attr_chain(st.value, aliases)
                        if ch:
                            aliases = dict(aliases)
                            aliases[st.targets[0].id] = ch
                    if isinstance(st, ast.AugAssign) and isinstance(st.op, ast.FloorDiv):
                        lhs = unwrap_attr_chain(st.target, aliases)
                        rhs = unwrap_attr_chain(st.value, aliases)
                        if lhs and rhs:
                            raw_connections.append((lhs, rhs, st.lineno))
                    if (
                        isinstance(st, ast.Expr)
                        and isinstance(st.value, ast.Call)
                        and isinstance(st.value.func, ast.Name)
                        and st.value.func.id == "connect"
                        and len(st.value.args) == 2
                    ):
                        lhs = unwrap_attr_chain(st.value.args[0], aliases)
                        rhs = unwrap_attr_chain(st.value.args[1], aliases)
                        if lhs and rhs:
                            raw_connections.append((lhs, rhs, st.lineno))
                    for child_list_name in ("body", "orelse"):
                        child_stmts = getattr(st, child_list_name, None)
                        if isinstance(child_stmts, list):
                            record_conns_in_stmts(child_stmts, aliases)

            def walk_construct_stmts(stmts: List[ast.stmt]) -> None:
                for stmt in stmts:
                    if isinstance(stmt, ast.FunctionDef):
                        decs = [safe_unparse(d) for d in stmt.decorator_list]
                        if any(d in ("update", "update_ff") for d in decs):
                            kind = "ff" if "update_ff" in decs else "comb"
                            writes: Set[str] = set()
                            write_target_ids: Set[int] = set()
                            for sub in ast.walk(stmt):
                                if isinstance(sub, ast.AugAssign) and isinstance(sub.op, (ast.MatMult, ast.LShift)):
                                    wchain = unwrap_attr_chain(sub.target, local_attr_aliases)
                                    if wchain:
                                        writes.add(wchain[0])
                                    for tnode in ast.walk(sub.target):
                                        write_target_ids.add(id(tnode))
                            reads: Set[str] = set()
                            for sub in ast.walk(stmt):
                                if id(sub) in write_target_ids:
                                    continue
                                if isinstance(sub, ast.Attribute):
                                    rchain = unwrap_attr_chain(sub, local_attr_aliases)
                                    if rchain and rchain[0] not in ("reset", "clk"):
                                        reads.add(rchain[0])
                            update_blocks.append(
                                {
                                    "name": stmt.name,
                                    "kind": kind,
                                    "line": stmt.lineno,
                                    "reads": sorted(reads),
                                    "writes": sorted(writes),
                                }
                            )
                        continue

                    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                        tgt = stmt.targets[0]
                        if (
                            isinstance(tgt, ast.Attribute)
                            and isinstance(tgt.value, ast.Name)
                            and tgt.value.id in ("s", "self")
                        ):
                            attr_name = tgt.attr
                            callee, call_args, is_array = extract_call_info(stmt.value)
                            if not callee and isinstance(stmt.value, ast.Name) and stmt.value.id in local_component_vars:
                                callee, call_args, is_array, _ = local_component_vars[stmt.value.id]

                            # Dynamic FU list instantiation in FlexibleFuRTL: `s.fu = [fu(...) for fu in FuList]`
                            if (
                                isinstance(stmt.value, ast.ListComp)
                                and isinstance(stmt.value.elt, ast.Call)
                                and isinstance(stmt.value.elt.func, ast.Name)
                            ):
                                loop_var = stmt.value.elt.func.id
                                if callee == loop_var and any(
                                    isinstance(g.target, ast.Name) and g.target.id == loop_var
                                    for g in stmt.value.generators
                                ):
                                    callee = "FuList"
                                    is_array = True

                            port_info = classify_port_constructor(callee)
                            if port_info is not None:
                                direction, kind = port_info
                                if attr_name not in seen_ports:
                                    pobj = {
                                        "name": attr_name,
                                        "direction": direction,
                                        "kind": kind,
                                        "type": call_args[0] if call_args else "",
                                        "is_array": is_array,
                                        "line": stmt.lineno,
                                    }
                                    seen_ports[attr_name] = pobj
                                    ports.append(pobj)
                                elif is_array:
                                    seen_ports[attr_name]["is_array"] = True
                            elif callee == "Wire":
                                if attr_name not in seen_wires:
                                    seen_wires.add(attr_name)
                                    wires.append(
                                        {
                                            "name": attr_name,
                                            "type": call_args[0] if call_args else "",
                                            "is_array": is_array,
                                            "line": stmt.lineno,
                                        }
                                    )
                            elif callee and (
                                is_component_callee(callee, same_file_components)
                                or callee in local_class_aliases
                            ):
                                resolved = local_class_aliases.get(callee, [callee])
                                for mod_cls in resolved:
                                    key = (attr_name, mod_cls)
                                    if key not in seen_subs:
                                        sobj = {
                                            "attr": attr_name,
                                            "module": mod_cls,
                                            "is_array": is_array,
                                            "line": stmt.lineno,
                                        }
                                        seen_subs[key] = sobj
                                        subcomponents.append(sobj)

                    # Detect setattr(s, 'name', var_holding_component)
                    if (
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Name)
                        and stmt.value.func.id == "setattr"
                        and len(stmt.value.args) == 3
                        and isinstance(stmt.value.args[0], ast.Name)
                        and stmt.value.args[0].id in ("s", "self")
                    ):
                        val_arg = stmt.value.args[2]
                        callee, _, is_array = extract_call_info(val_arg)
                        if not callee and isinstance(val_arg, ast.Name) and val_arg.id in local_component_vars:
                            callee, _, is_array, _ = local_component_vars[val_arg.id]
                        if callee and (is_component_callee(callee, same_file_components) or callee in local_class_aliases):
                            raw_label = safe_unparse(stmt.value.args[1])
                            attr_label = re.sub(r"^[fFrRuUbB]?['\"]|['\"]$", "", raw_label)
                            key = (attr_label, callee)
                            if key not in seen_subs:
                                sobj = {"attr": attr_label, "module": callee, "is_array": is_array, "line": stmt.lineno}
                                seen_subs[key] = sobj
                                subcomponents.append(sobj)

                    # Inline helper calls like `_wire_mesh_node(nid, cgra_inst.recv_..., cgra_inst.send_...)`
                    if (
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Name)
                        and stmt.value.func.id in helper_defs
                    ):
                        hfn = helper_defs[stmt.value.func.id]
                        h_aliases = dict(local_attr_aliases)
                        for formal, actual in zip(hfn.args.args, stmt.value.args):
                            ach = unwrap_attr_chain(actual, local_attr_aliases)
                            if ach:
                                h_aliases[formal.arg] = ach
                        record_conns_in_stmts(hfn.body, h_aliases)

                    # Direct `//=` and `connect(a, b)` structural connections
                    if isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.FloorDiv):
                        lhs = unwrap_attr_chain(stmt.target, local_attr_aliases)
                        rhs = unwrap_attr_chain(stmt.value, local_attr_aliases)
                        if lhs and rhs:
                            raw_connections.append((lhs, rhs, stmt.lineno))
                    if (
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Call)
                        and isinstance(stmt.value.func, ast.Name)
                        and stmt.value.func.id == "connect"
                        and len(stmt.value.args) == 2
                    ):
                        lhs = unwrap_attr_chain(stmt.value.args[0], local_attr_aliases)
                        rhs = unwrap_attr_chain(stmt.value.args[1], local_attr_aliases)
                        if lhs and rhs:
                            raw_connections.append((lhs, rhs, stmt.lineno))

                    for child_list_name in ("body", "orelse"):
                        child_stmts = getattr(stmt, child_list_name, None)
                        if isinstance(child_stmts, list):
                            walk_construct_stmts(child_stmts)

            walk_construct_stmts(construct_fn.body)

        # Normalize raw_connections using complete port_names and sub_attrs
        sub_attrs = {sc["attr"] for sc in subcomponents}
        port_names = {p["name"] for p in ports}

        def split_endpoint(chain: List[str]) -> Tuple[str, str]:
            if len(chain) == 1:
                return ("self", chain[0])
            if chain[0] in port_names and chain[0] not in sub_attrs:
                return ("self", ".".join(chain))
            return (chain[0], ".".join(chain[1:]))

        valid_connections: List[Dict[str, Any]] = []
        seen_conns: Set[Tuple[str, str, str, str]] = set()
        for lhs, rhs, lineno in raw_connections:
            so, sp = split_endpoint(lhs)
            do, dp = split_endpoint(rhs)
            s_ok = (so == "self" and sp.split(".")[0] in port_names) or (so in sub_attrs)
            d_ok = (do == "self" and dp.split(".")[0] in port_names) or (do in sub_attrs)
            if not (s_ok and d_ok):
                continue
            if so == do and (so != "self" or sp.split(".")[0] == dp.split(".")[0]):
                continue
            ckey = (so, sp, do, dp)
            if ckey not in seen_conns:
                seen_conns.add(ckey)
                valid_connections.append(
                    {"src_owner": so, "src_port": sp, "dst_owner": do, "dst_port": dp, "line": lineno}
                )

        # Imported FSM states (preserve logical numeric order from common.py)
        for imp_name in ordered_imports:
            if re.match(r"^(STATE_|CCU_STATE_)", imp_name) and not any(existing == imp_name for _, existing in fsm_pairs):
                fsm_pairs.append((common_state_order.get(imp_name, 1000 + len(fsm_pairs)), imp_name))
        fsm_pairs.sort(key=lambda x: x[0])
        fsm_states = [nm for _, nm in fsm_pairs]

        category, sub_category, level = classify_module(rel_path, node.name)
        modules.append(
            {
                "class_name": node.name,
                "file": rel_path,
                "line": node.lineno,
                "bases": bases,
                "calls_super": calls_super,
                "inherited_from": None,
                "category": category,
                "sub_category": sub_category,
                "level": level,
                "doc": clean_doc,
                "params": params,
                "ports": ports,
                "subcomponents": subcomponents,
                "wires": wires,
                "fsm_states": fsm_states,
                "connections": valid_connections,
                "update_blocks": update_blocks,
                "used_by": [],
                "figures": [],
                "_imports": imports,
            }
        )

    return modules, imports


def parse_fu_map(provider: SourceProvider) -> Dict[str, Optional[str]]:
    src = provider.read_text("cgra/CgraTemplateRTL.py")
    if not src:
        return {}
    try:
        tree = ast.parse(src, filename="cgra/CgraTemplateRTL.py")
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing cgra/CgraTemplateRTL.py:{exc.lineno}: {exc.msg}") from exc
    result: Dict[str, Optional[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "fu_map" and isinstance(node.value, ast.Dict):
                    for k, v in zip(node.value.keys, node.value.values):
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            result[k.value] = None if (isinstance(v, ast.Constant) and v.value is None) else safe_unparse(v)
    return result


def classify_cmd(name: str) -> str:
    if name.startswith("CMD_DMA_"):
        return "DMA"
    if name.startswith("CMD_IM2COL_"):
        return "Im2col"
    if name.startswith("CMD_LC_") or "LOOP" in name or "COUNTER" in name:
        return "Loop Controller / DCU"
    if "GLOBAL_REDUCE" in name:
        return "Global Reduce"
    if "STREAMING_LD" in name or name in ("CMD_LOAD_REQUEST", "CMD_LOAD_RESPONSE", "CMD_STORE_REQUEST"):
        return "Memory / Streaming"
    if "PROLOGUE" in name or "CONFIG" in name or name in ("CMD_CONST", "CMD_RECORD_PHI_ADDR", "CMD_PRESERVE"):
        return "Config & Prologue"
    return "Execution Lifecycle"


def parse_commands(provider: SourceProvider) -> Dict[str, Any]:
    src = provider.read_text("lib/cmd_type.py")
    if not src:
        return {"num_cmds": 0, "items": []}
    lines = src.splitlines()
    try:
        tree = ast.parse(src, filename="lib/cmd_type.py")
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing lib/cmd_type.py:{exc.lineno}: {exc.msg}") from exc

    num_cmds = 0
    cmd_values: List[Tuple[str, int, int]] = []
    symbol_map: Dict[str, str] = {}

    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name == "NUM_CMDS" and isinstance(node.value, ast.Constant):
            num_cmds = int(node.value.value)
        elif name == "CMD_SYMBOL_DICT" and isinstance(node.value, ast.Dict):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Name) and isinstance(v, ast.Constant):
                    symbol_map[k.id] = str(v.value)
        elif name.startswith("CMD_") and isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
            cmd_values.append((name, int(node.value.value), node.lineno))

    items = []
    for name, cid, lineno in sorted(cmd_values, key=lambda x: x[1]):
        raw_line = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
        comment = raw_line.split("#", 1)[1].strip() if "#" in raw_line else ""
        items.append({"name": name, "id": cid, "symbol": symbol_map.get(name, ""), "group": classify_cmd(name), "comment": comment, "line": lineno})
    return {"num_cmds": num_cmds or len(items), "items": items}


def classify_opt(name: str) -> str:
    if name.startswith("OPT_VEC_"):
        return "Vector / SIMD"
    if name.startswith(("OPT_FADD", "OPT_FSUB", "OPT_FINC", "OPT_FMUL")):
        return "Floating Point"
    if "GEP" in name:
        return "Address / GEP"
    if any(k in name for k in ("LD", "STR", "STREAM")):
        return "Memory"
    if any(k in name for k in ("LOOP", "PHI", "GRT", "SEL", "RET", "EXTRACT_PREDICATE", "START", "NAH", "PAS", "CONST")):
        return "Control / Dataflow"
    if any(k in name for k in ("EQ", "NE", "LT", "GT", "LTE", "GTE")):
        return "Compare"
    if any(k in name for k in ("DIV", "REM")):
        return "Division / Rem"
    if any(k in name for k in ("AND", "OR", "XOR", "NOT", "LLS", "LRS")):
        return "Bitwise / Shift"
    return "Scalar Arithmetic"


def parse_operations(provider: SourceProvider) -> Dict[str, Any]:
    src = provider.read_text("lib/opt_type.py")
    if not src:
        return {"num_opts": 0, "items": []}
    try:
        tree = ast.parse(src, filename="lib/opt_type.py")
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing lib/opt_type.py:{exc.lineno}: {exc.msg}") from exc

    num_opts = 0
    opt_values: List[Tuple[str, int, int]] = []
    symbol_map: Dict[str, str] = {}

    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name == "NUM_OPTS" and isinstance(node.value, ast.Constant):
            num_opts = int(node.value.value)
        elif name == "OPT_SYMBOL_DICT" and isinstance(node.value, ast.Dict):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Name) and isinstance(v, ast.Constant):
                    symbol_map[k.id] = str(v.value)
        elif name.startswith("OPT_"):
            val = extract_numeric_state(node.value)
            if val is not None:
                opt_values.append((name, val, node.lineno))

    items = [
        {"name": name, "opcode": opcode, "symbol": symbol_map.get(name, ""), "group": classify_opt(name), "line": lineno}
        for name, opcode, lineno in sorted(opt_values, key=lambda x: x[1])
    ]
    return {"num_opts": num_opts or len(items), "items": items}


def parse_messages(provider: SourceProvider) -> List[Dict[str, Any]]:
    src = provider.read_text("lib/messages.py")
    if not src:
        return []
    try:
        tree = ast.parse(src, filename="lib/messages.py")
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing lib/messages.py:{exc.lineno}: {exc.msg}") from exc

    attr_map: Dict[str, str] = {}
    attr_src = provider.read_text("lib/util/data_struct_attr.py")
    if attr_src:
        try:
            atree = ast.parse(attr_src, filename="lib/util/data_struct_attr.py")
            for n in atree.body:
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                        attr_map[n.targets[0].id] = n.value.value
        except SyntaxError as exc:
            raise RuntimeError(f"SyntaxError while parsing lib/util/data_struct_attr.py:{exc.lineno}: {exc.msg}") from exc

    messages: List[Dict[str, Any]] = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("mk_"):
            continue
        args_list = node.args.args
        defaults = node.args.defaults
        num_no_default = len(args_list) - len(defaults)
        params = [
            {"name": arg.arg, "default": safe_unparse(defaults[idx - num_no_default]) if idx >= num_no_default else None}
            for idx, arg in enumerate(args_list)
        ]

        fields: List[Dict[str, str]] = []
        seen_fields: Set[str] = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign) and len(sub.targets) == 1:
                t = sub.targets[0]
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == "field_dict":
                    key_raw = safe_unparse(t.slice)
                    key_name = attr_map.get(key_raw, key_raw.strip("'\""))
                    if key_name not in seen_fields:
                        seen_fields.add(key_name)
                        fields.append({"name": key_name, "type": safe_unparse(sub.value)})
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "mk_bitstruct":
                if len(sub.args) >= 2 and isinstance(sub.args[1], ast.Dict):
                    for k, v in zip(sub.args[1].keys, sub.args[1].values):
                        key_raw = safe_unparse(k)
                        key_name = attr_map.get(key_raw, key_raw.strip("'\""))
                        if key_name not in seen_fields:
                            seen_fields.add(key_name)
                            fields.append({"name": key_name, "type": safe_unparse(v)})

        messages.append({"name": node.name, "file": "lib/messages.py", "line": node.lineno, "params": params, "fields": fields})
    return messages


def parse_constants(provider: SourceProvider) -> Tuple[Dict[str, Any], Dict[str, int]]:
    src = provider.read_text("lib/util/common.py")
    if not src:
        return {}, {}
    try:
        tree = ast.parse(src, filename="lib/util/common.py")
    except SyntaxError as exc:
        raise RuntimeError(f"SyntaxError while parsing lib/util/common.py:{exc.lineno}: {exc.msg}") from exc
    consts: Dict[str, Any] = {}
    state_order: Dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if not (name.isupper() or name.startswith("k")):
                continue
            consts[name] = node.value.value if isinstance(node.value, ast.Constant) else safe_unparse(node.value)
            if name.startswith("STATE_"):
                num = extract_numeric_state(node.value)
                if num is not None:
                    state_order[name] = num
    return consts, state_order


def extract_snapshot(repo_root: Path, git_ref: Optional[str] = None) -> Dict[str, Any]:
    provider = SourceProvider(repo_root, git_ref)
    constants, common_state_order = parse_constants(provider)

    # Parse base classes (Fu, TwoPrlCombo, ..., local queues) for inheritance resolution
    base_classes: Dict[str, Dict[str, Any]] = {}
    for rel in BASE_CLASS_FILES:
        src = provider.read_text(rel)
        if not src:
            continue
        bmods, _ = parse_rtl_file(rel, src, common_state_order, include_non_rtl_classes=True)
        for bm in bmods:
            base_classes[bm["class_name"]] = bm

    modules_by_name: Dict[str, Dict[str, Any]] = {}
    for rel in provider.list_rtl_files():
        src = provider.read_text(rel, required=True)
        mods, _ = parse_rtl_file(rel, src, common_state_order)
        for mod in mods:
            modules_by_name[mod["class_name"]] = mod

    # Also promote local repo queue RTLs (`lib/basic/val_rdy/queues.py`) if instantiated
    local_lib_rtls = {k: v for k, v in base_classes.items() if k.endswith("RTL") and v["file"].startswith("lib/")}

    # Resolve single-level inheritance for subclasses calling super().construct(...)
    all_lookup = {**base_classes, **modules_by_name}
    for mod in modules_by_name.values():
        if not mod["calls_super"]:
            continue
        for base_name in mod["bases"]:
            if base_name in all_lookup and base_name != mod["class_name"]:
                parent_cls = all_lookup[base_name]
                mod["inherited_from"] = base_name
                existing_port_names = {p["name"] for p in mod["ports"]}
                for bp in parent_cls["ports"]:
                    if bp["name"] not in existing_port_names:
                        mod["ports"].append({**bp, "inherited": True})
                        existing_port_names.add(bp["name"])
                if not mod["subcomponents"] and parent_cls["subcomponents"]:
                    mod["subcomponents"] = [{**sc, "inherited": True} for sc in parent_cls["subcomponents"]]
                if not mod["connections"] and parent_cls["connections"]:
                    mod["connections"] = [{**c, "inherited": True} for c in parent_cls["connections"]]
                break

    # Discover local lib RTLs (fixed-point promotion so nested queue helpers are also zoomable)
    # and external library modules referenced as subcomponents.
    external_modules: Dict[str, Dict[str, Any]] = {}
    processed_parents: Set[str] = set()
    while True:
        new_parents = [p for p in list(modules_by_name.keys()) if p not in processed_parents]
        if not new_parents:
            break
        for parent_name in new_parents:
            processed_parents.add(parent_name)
            parent = modules_by_name[parent_name]
            parent_imps = parent.get("_imports", {})
            for sc in parent["subcomponents"]:
                m = sc["module"]
                if m == "FuList":
                    continue
                if m in modules_by_name:
                    if parent_name not in modules_by_name[m]["used_by"]:
                        modules_by_name[m]["used_by"].append(parent_name)
                    continue
                imp_path = parent_imps.get(m, "")
                is_same_local_file = parent["file"].startswith("lib/") and m in local_lib_rtls
                if m in local_lib_rtls and (is_same_local_file or imp_path.startswith(".") or "lib.basic" in imp_path):
                    if m not in modules_by_name:
                        modules_by_name[m] = dict(local_lib_rtls[m])
                        modules_by_name[m]["used_by"] = []
                    if parent_name not in modules_by_name[m]["used_by"]:
                        modules_by_name[m]["used_by"].append(parent_name)
                    continue

                if m not in external_modules:
                    clean_imp = imp_path or "external"
                    top_pkg = clean_imp.lstrip(".").split(".")[0] or "pymtl3"
                    external_modules[m] = {
                        "class_name": m,
                        "external": True,
                        "import_path": clean_imp,
                        "category": "external",
                        "sub_category": top_pkg,
                        "level": "L0" if "Network" in m else "L2",
                        "doc": f"External library component imported from `{clean_imp}`.",
                        "used_by": [],
                        "figures": [],
                    }
                elif imp_path and not imp_path.startswith(".") and external_modules[m]["import_path"].startswith("."):
                    external_modules[m]["import_path"] = imp_path
                    external_modules[m]["sub_category"] = imp_path.split(".")[0]
                    external_modules[m]["doc"] = f"External library component imported from `{imp_path}`."
                if parent_name not in external_modules[m]["used_by"]:
                    external_modules[m]["used_by"].append(parent_name)

    for m in modules_by_name.values():
        m.pop("_imports", None)
        m["used_by"].sort()
    for m in external_modules.values():
        m["used_by"].sort()

    # Automatically infer architectural level (L0/L1/L2/L3) for shared noc/ and mem/
    # modules from the instantiation hierarchy so newly added modules never require
    # manual LEVEL_OVERRIDES updates.
    level_rank = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}
    rank_level = {0: "L0", 1: "L1", 2: "L2", 3: "L3"}
    for _ in range(len(modules_by_name) + 1):
        changed = False
        for name, mod in modules_by_name.items():
            if name in LEVEL_OVERRIDES:
                continue
            cat = mod["category"]
            if cat not in ("noc", "mem"):
                continue
            parent_ranks = [
                level_rank[modules_by_name[p]["level"]]
                for p in mod["used_by"]
                if p in modules_by_name and modules_by_name[p]["level"] in level_rank
            ]
            if not parent_ranks:
                continue
            inferred_rank = min(parent_ranks)
            # Memory modules inside cgra/mem sit at L1 or deeper (never L0 unless pinned).
            if cat == "mem":
                inferred_rank = max(inferred_rank, 1)
            new_level = rank_level[inferred_rank]
            if mod["level"] != new_level:
                mod["level"] = new_level
                changed = True
        if not changed:
            break

    # Resolve true signal-flow direction (producer -> consumer) for every `//=` connection
    def infer_port_role(owner_mod: Optional[Dict[str, Any]], owner_is_self: bool, port_expr: str) -> Optional[str]:
        base = port_expr.split(".")[0]
        if owner_mod and not owner_mod.get("external"):
            for p in owner_mod.get("ports", []):
                if p["name"] == base:
                    if owner_is_self:
                        return "src" if p["direction"] == "in" else "dst"
                    return "src" if p["direction"] == "out" else "dst"
        # Heuristic for external library components (pymtl3_net / pymtl3.stdlib)
        low = base.lower()
        if any(low.startswith(k) for k in ("send", "out", "rdata", "resp_out")) or low.endswith(("_out", "_outport", "outport", "done")):
            return "dst" if owner_is_self else "src"
        if any(low.startswith(k) for k in ("recv", "in", "raddr", "waddr", "wdata", "sel", "en", "wen", "clear")) or low.endswith(("_in", "_inport", "inport", "_id", "addr")):
            return "src" if owner_is_self else "dst"
        return None

    for mod in modules_by_name.values():
        attr_to_cls = {}
        for sc in mod["subcomponents"]:
            attr_to_cls.setdefault(sc["attr"], sc["module"])
        for c in mod["connections"]:
            so, sp, do, dp = c["src_owner"], c["src_port"], c["dst_owner"], c["dst_port"]
            s_mod = mod if so == "self" else modules_by_name.get(attr_to_cls.get(so, ""))
            d_mod = mod if do == "self" else modules_by_name.get(attr_to_cls.get(do, ""))
            s_role = infer_port_role(s_mod, so == "self", sp)
            d_role = infer_port_role(d_mod, do == "self", dp)
            if (s_role == "dst" and d_role == "src") or (s_role == "dst" and d_role is None) or (s_role is None and d_role == "src"):
                c["src_owner"], c["src_port"], c["dst_owner"], c["dst_port"] = do, dp, so, sp
                c["directed"] = True
            elif s_role == "src" or d_role == "dst":
                c["directed"] = True
            else:
                c["directed"] = False

    # Scan and auto-attach doc/figures/*.svg and *.png to referenced RTL modules
    known_mod_names = set(modules_by_name.keys()) | set(external_modules.keys())
    snake_to_mod: Dict[str, str] = {}
    for mname in known_mod_names:
        base = mname[:-3] if mname.endswith("RTL") else mname
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", base).lower()
        if len(snake) >= 5:
            snake_to_mod[snake] = mname

    figures_list = []
    for rel_fig in provider.list_figures():
        linked_set: Set[str] = {m for m in FIGURE_MODULE_MAP.get(rel_fig, []) if m in known_mod_names}
        ext = Path(rel_fig).suffix.lstrip(".").lower()
        stem = Path(rel_fig).stem
        stem_low = stem.lower()

        # 1. Exact RTL class name or whole-token snake_case module name embedded in figure filename
        for mname in known_mod_names:
            if re.search(rf"(?<![a-z0-9]){re.escape(mname.lower())}(?![a-z0-9])", stem_low):
                linked_set.add(mname)
        for snake, mname in snake_to_mod.items():
            if re.search(rf"(?<![a-z0-9]){re.escape(snake)}(?![a-z0-9])", stem_low):
                linked_set.add(mname)

        # 2. For SVG figures, scan embedded text/title/desc for any known RTL module name
        if ext == "svg":
            svg_text = provider.read_text(rel_fig) or ""
            for token in set(re.findall(r"\b[A-Z][A-Za-z0-9_]*RTL\b", svg_text)):
                if token in known_mod_names:
                    linked_set.add(token)

        linked_mods = sorted(linked_set)
        title = stem.replace("_", " ").title()
        fig_obj = {
            "path": rel_fig,
            "rel_from_explorer": "../" + rel_fig[len("doc/"):],
            "title": title,
            "ext": ext,
            "modules": linked_mods,
        }
        figures_list.append(fig_obj)
        for m in linked_mods:
            if m in modules_by_name:
                modules_by_name[m]["figures"].append(fig_obj["path"])
            elif m in external_modules:
                external_modules[m]["figures"].append(fig_obj["path"])

    fu_map = parse_fu_map(provider)
    commands = parse_commands(provider)
    operations = parse_operations(provider)
    messages = parse_messages(provider)

    rtl_to_aliases: Dict[str, List[str]] = {}
    for alias, rtl_cls in fu_map.items():
        if rtl_cls:
            rtl_to_aliases.setdefault(rtl_cls, []).append(alias)
    for mod in modules_by_name.values():
        mod["fu_aliases"] = sorted(rtl_to_aliases.get(mod["class_name"], []))

    ref_arg = git_ref or "HEAD"
    sha = run_git(repo_root, ["rev-parse", ref_arg]) or "unknown"
    short_sha = run_git(repo_root, ["rev-parse", "--short", ref_arg]) or "unknown"
    branch = run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"]) if not git_ref else git_ref
    date = run_git(repo_root, ["show", "-s", "--format=%cI", ref_arg]) or ""
    subject = run_git(repo_root, ["show", "-s", "--format=%s", ref_arg]) or ""

    return {
        "schema_version": SCHEMA_VERSION,
        "meta": {
            "repo": "tancheng/VectorCGRA",
            "github_base": "https://github.com/tancheng/VectorCGRA/blob",
            "commit": sha,
            "short_commit": short_sha,
            "branch": branch or "",
            "commit_date": date,
            "commit_subject": subject,
        },
        "stats": {
            "total_rtl_modules": len(modules_by_name),
            "external_modules": len(external_modules),
            "fu_modules": sum(1 for m in modules_by_name.values() if m["category"] == "fu"),
            "fu_map_implemented": sum(1 for v in fu_map.values() if v is not None),
            "fu_map_total": len(fu_map),
            "commands": len(commands["items"]),
            "operations": len(operations["items"]),
            "messages": len(messages),
            "figures": len(figures_list),
        },
        "modules": dict(sorted(modules_by_name.items())),
        "external_modules": dict(sorted(external_modules.items())),
        "figures": figures_list,
        "fu_map": fu_map,
        "commands": commands,
        "operations": operations,
        "messages": messages,
        "constants": constants,
    }


def compute_diff(base: Dict[str, Any], head: Dict[str, Any], base_ref: str) -> Dict[str, Any]:
    base_mods = base["modules"]
    head_mods = head["modules"]

    added_mods = sorted(set(head_mods) - set(base_mods))
    removed_mods = sorted(set(base_mods) - set(head_mods))
    modified_mods: Dict[str, Any] = {}

    for name in sorted(set(head_mods) & set(base_mods)):
        bm, hm = base_mods[name], head_mods[name]
        b_ports = {p["name"]: f"{p['direction']}:{p['kind']}({p['type']})" + ("[]" if p["is_array"] else "") for p in bm["ports"]}
        h_ports = {p["name"]: f"{p['direction']}:{p['kind']}({p['type']})" + ("[]" if p["is_array"] else "") for p in hm["ports"]}
        ports_added = sorted(set(h_ports) - set(b_ports))
        ports_removed = sorted(set(b_ports) - set(h_ports))
        ports_changed = sorted(k for k in set(b_ports) & set(h_ports) if b_ports[k] != h_ports[k])

        b_params = {p["name"]: p["default"] for p in bm["params"]}
        h_params = {p["name"]: p["default"] for p in hm["params"]}
        params_added = sorted(set(h_params) - set(b_params))
        params_removed = sorted(set(b_params) - set(h_params))
        params_changed = sorted(k for k in set(b_params) & set(h_params) if b_params[k] != h_params[k])

        b_subs = {(s["attr"], s["module"]) for s in bm["subcomponents"]}
        h_subs = {(s["attr"], s["module"]) for s in hm["subcomponents"]}
        subs_added = sorted(f"{a}:{m}" for (a, m) in (h_subs - b_subs))
        subs_removed = sorted(f"{a}:{m}" for (a, m) in (b_subs - h_subs))

        if any([ports_added, ports_removed, ports_changed, params_added, params_removed, params_changed, subs_added, subs_removed]):
            modified_mods[name] = {
                "file": hm["file"],
                "level": hm["level"],
                "ports_added": ports_added,
                "ports_removed": ports_removed,
                "ports_changed": [{"name": k, "before": b_ports[k], "after": h_ports[k]} for k in ports_changed],
                "params_added": params_added,
                "params_removed": params_removed,
                "params_changed": [{"name": k, "before": b_params[k], "after": h_params[k]} for k in params_changed],
                "subcomponents_added": subs_added,
                "subcomponents_removed": subs_removed,
            }

    b_cmds = {c["name"]: c["id"] for c in base["commands"]["items"]}
    h_cmds = {c["name"]: c["id"] for c in head["commands"]["items"]}
    commands_changed = [
        {"name": k, "before": b_cmds[k], "after": h_cmds[k]}
        for k in sorted(set(b_cmds) & set(h_cmds))
        if b_cmds[k] != h_cmds[k]
    ]

    b_opts = {o["name"]: o["opcode"] for o in base["operations"]["items"]}
    h_opts = {o["name"]: o["opcode"] for o in head["operations"]["items"]}
    operations_changed = [
        {"name": k, "before": b_opts[k], "after": h_opts[k]}
        for k in sorted(set(b_opts) & set(h_opts))
        if b_opts[k] != h_opts[k]
    ]

    fu_map_changes = [
        {"alias": k, "before": base["fu_map"].get(k), "after": head["fu_map"].get(k)}
        for k in sorted(set(base["fu_map"]) | set(head["fu_map"]))
        if base["fu_map"].get(k) != head["fu_map"].get(k)
    ]

    b_msgs = {m["name"]: m for m in base["messages"]}
    h_msgs = {m["name"]: m for m in head["messages"]}
    msg_changes = []
    for k in sorted(set(b_msgs) | set(h_msgs)):
        bm, hm = b_msgs.get(k), h_msgs.get(k)
        bfields = {f["name"]: f["type"] for f in bm["fields"]} if bm else {}
        hfields = {f["name"]: f["type"] for f in hm["fields"]} if hm else {}
        bparams = {p["name"]: p["default"] for p in bm["params"]} if bm else {}
        hparams = {p["name"]: p["default"] for p in hm["params"]} if hm else {}

        f_added = sorted(set(hfields) - set(bfields))
        f_removed = sorted(set(bfields) - set(hfields))
        f_changed = [
            {"name": fn, "before": bfields[fn], "after": hfields[fn]}
            for fn in sorted(set(bfields) & set(hfields))
            if bfields[fn] != hfields[fn]
        ]
        p_added = sorted(set(hparams) - set(bparams))
        p_removed = sorted(set(bparams) - set(hparams))
        p_changed = [
            {"name": pn, "before": bparams[pn], "after": hparams[pn]}
            for pn in sorted(set(bparams) & set(hparams))
            if bparams[pn] != hparams[pn]
        ]
        if any([f_added, f_removed, f_changed, p_added, p_removed, p_changed]) or (bm is None) != (hm is None):
            msg_changes.append(
                {
                    "name": k,
                    "status": "added" if bm is None else ("removed" if hm is None else "modified"),
                    "fields_added": f_added,
                    "fields_removed": f_removed,
                    "fields_changed": f_changed,
                    "params_added": p_added,
                    "params_removed": p_removed,
                    "params_changed": p_changed,
                }
            )

    return {
        "base_ref": base_ref,
        "base_commit": base["meta"]["short_commit"],
        "base_subject": base["meta"]["commit_subject"],
        "head_commit": head["meta"]["short_commit"],
        "head_subject": head["meta"]["commit_subject"],
        "modules_added": added_mods,
        "modules_removed": removed_mods,
        "modules_modified": modified_mods,
        "commands_added": sorted(set(h_cmds) - set(b_cmds)),
        "commands_removed": sorted(set(b_cmds) - set(h_cmds)),
        "commands_changed": commands_changed,
        "operations_added": sorted(set(h_opts) - set(b_opts)),
        "operations_removed": sorted(set(b_opts) - set(h_opts)),
        "operations_changed": operations_changed,
        "fu_map_changes": fu_map_changes,
        "message_changes": msg_changes,
    }


def render_diff_markdown(diff: Dict[str, Any]) -> str:
    lines = [
        f"## VectorCGRA Architecture Diff (`{diff['base_commit']}` → `{diff['head_commit']}`)",
        "",
        f"- **Base**: `{diff['base_ref']}` (`{diff['base_commit']}`) — {diff['base_subject']}",
        f"- **Head**: `{diff['head_commit']}` — {diff['head_subject']}",
        "",
    ]
    if diff["modules_added"]:
        lines.append("### Added RTL Modules")
        for m in diff["modules_added"]:
            lines.append(f"- `+{m}`")
        lines.append("")
    if diff["modules_removed"]:
        lines.append("### Removed RTL Modules")
        for m in diff["modules_removed"]:
            lines.append(f"- `-{m}`")
        lines.append("")
    if diff["modules_modified"]:
        lines.append("### Modified RTL Modules")
        for m, info in diff["modules_modified"].items():
            parts = []
            if info["ports_added"]:
                parts.append(f"ports +{', '.join(info['ports_added'])}")
            if info["ports_removed"]:
                parts.append(f"ports -{', '.join(info['ports_removed'])}")
            if info["ports_changed"]:
                parts.append(f"ports ~{', '.join(c['name'] for c in info['ports_changed'])}")
            if info["params_added"]:
                parts.append(f"params +{', '.join(info['params_added'])}")
            if info["params_removed"]:
                parts.append(f"params -{', '.join(info['params_removed'])}")
            if info["params_changed"]:
                parts.append(f"params ~{', '.join(c['name'] for c in info['params_changed'])}")
            if info["subcomponents_added"]:
                parts.append(f"subs +{', '.join(info['subcomponents_added'])}")
            if info["subcomponents_removed"]:
                parts.append(f"subs -{', '.join(info['subcomponents_removed'])}")
            lines.append(f"- **`{m}`** (`{info['file']}`): " + "; ".join(parts))
        lines.append("")
    if diff["commands_added"] or diff["commands_removed"] or diff.get("commands_changed"):
        lines.append("### Control Commands (`lib/cmd_type.py`)")
        for c in diff["commands_added"]:
            lines.append(f"- `+{c}`")
        for c in diff["commands_removed"]:
            lines.append(f"- `-{c}`")
        for c in diff.get("commands_changed", []):
            lines.append(f"- `~{c['name']}`: `{c['before']}` → `{c['after']}`")
        lines.append("")
    if diff["operations_added"] or diff["operations_removed"] or diff.get("operations_changed"):
        lines.append("### FU Operations (`lib/opt_type.py`)")
        for o in diff["operations_added"]:
            lines.append(f"- `+{o}`")
        for o in diff["operations_removed"]:
            lines.append(f"- `-{o}`")
        for o in diff.get("operations_changed", []):
            lines.append(f"- `~{o['name']}`: `{o['before']}` → `{o['after']}`")
        lines.append("")
    if diff["fu_map_changes"]:
        lines.append("### `fu_map` Changes (`cgra/CgraTemplateRTL.py`)")
        for ch in diff["fu_map_changes"]:
            lines.append(f"- `{ch['alias']}`: `{ch['before']}` → `{ch['after']}`")
        lines.append("")
    if diff["message_changes"]:
        lines.append("### Packet / Bitstruct Changes (`lib/messages.py`)")
        for ch in diff["message_changes"]:
            parts = []
            if ch.get("fields_added"):
                parts.append(f"fields +{', '.join(ch['fields_added'])}")
            if ch.get("fields_removed"):
                parts.append(f"fields -{', '.join(ch['fields_removed'])}")
            if ch.get("fields_changed"):
                parts.append("fields ~" + ", ".join(f"{f['name']}({f['before']}→{f['after']})" for f in ch["fields_changed"]))
            if ch.get("params_added"):
                parts.append(f"params +{', '.join(ch['params_added'])}")
            if ch.get("params_removed"):
                parts.append(f"params -{', '.join(ch['params_removed'])}")
            if ch.get("params_changed"):
                parts.append("params ~" + ", ".join(f"{p['name']}({p['before']}→{p['after']})" for p in ch["params_changed"]))
            lines.append(f"- **`{ch['name']}`** ({ch.get('status', 'modified')}): " + ("; ".join(parts) or "layout updated"))
        lines.append("")
    if len(lines) <= 5:
        lines.append("_No structural RTL module, port, parameter, command, operation, or packet schema changes detected._")
    return "\n".join(lines) + "\n"


def embed_into_html(html_path: Path, spec: Dict[str, Any]) -> None:
    content = html_path.read_text(encoding="utf-8")
    # Escape '<' as '\u003c' so embedded docstrings can never match HTML comments or </script> tags
    payload = json.dumps(spec, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    marker_start = "<!-- ARCH_SPEC_START -->"
    marker_end = "<!-- ARCH_SPEC_END -->"
    replacement = f'{marker_start}\n<script id="arch-spec-data" type="application/json">{payload}</script>\n{marker_end}'
    pattern = re.compile(re.escape(marker_start) + r".*?" + re.escape(marker_end), re.DOTALL)
    if not pattern.search(content):
        raise RuntimeError(f"Could not find {marker_start}..{marker_end} markers in {html_path}")
    html_path.write_text(pattern.sub(lambda _: replacement, content), encoding="utf-8")


def main() -> int:
    default_root = Path(__file__).resolve().parents[2]
    default_dir = Path(__file__).resolve().parent

    parser = argparse.ArgumentParser(description="Extract VectorCGRA RTL architecture spec & PR diff.")
    parser.add_argument("--repo", type=Path, default=default_root, help="Path to VectorCGRA git repository")
    parser.add_argument("--out", type=Path, default=default_dir / "arch_spec.json", help="Output JSON path")
    parser.add_argument("--embed-html", type=Path, default=None, help="Embed JSON spec into explorer HTML file")
    parser.add_argument("--diff", type=str, default=None, help="Git ref to compute architecture diff against")
    parser.add_argument("--markdown", type=Path, default=None, help="Write PR diff summary as Markdown")
    args = parser.parse_args()

    try:
        head_spec = extract_snapshot(args.repo, git_ref=None)
        if args.diff:
            base_spec = extract_snapshot(args.repo, git_ref=args.diff)
            head_spec["diff"] = compute_diff(base_spec, head_spec, args.diff)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.diff and args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(render_diff_markdown(head_spec["diff"]), encoding="utf-8")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(head_spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.embed_html:
        embed_into_html(args.embed_html, head_spec)

    s = head_spec["stats"]
    print(
        f"Extracted VectorCGRA ({head_spec['meta']['short_commit']}): "
        f"{s['total_rtl_modules']} RTL modules + {s['external_modules']} external "
        f"({s['fu_modules']} FUs), {s['commands']} CMDs, {s['operations']} OPTs, "
        f"{s['messages']} messages, {s['figures']} figures -> {args.out}"
    )
    if "diff" in head_spec:
        d = head_spec["diff"]
        print(
            f"Diff vs {d['base_ref']} ({d['base_commit']}): "
            f"+{len(d['modules_added'])} -{len(d['modules_removed'])} ~{len(d['modules_modified'])} modules"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
