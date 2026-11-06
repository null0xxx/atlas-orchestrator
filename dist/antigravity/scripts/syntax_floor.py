"""Consolidated Syntax and AST verification floor (ADR-0003).

Deep module encapsulating:
  * Python AST parsing and compilation (ast.parse, compile)
  * Python AST semantic analysis (undefined names, unused imports)
  * Multi-language syntax dispatch for Go, Bash, Ruby, PHP
  * Explicit never-false-block policy for JavaScript / TypeScript
  * Strict config validation (package.json, pyproject.toml, Cargo.toml, etc.)
  * Hermetic sandboxed subprocess execution via nativefloor

Public Seams:
  - SyntaxFloor.check(paths, options=None) -> list[dict]
  - SyntaxFloor.check_syntax(paths, options=None) -> list[dict]
"""
from __future__ import annotations

import ast
import builtins
import json
import os
import tomllib
from typing import Any, Sequence

from scripts import langfloor, nativefloor
import scripts.astlens as _astlens
import scripts.syntaxlens as _syntaxlens

_DOES_IT_RUN = "DOES-IT-RUN"
_CODE_QUALITY = "CODE-QUALITY"

# Basename -> parser, for config files whose format is GUARANTEED strict.
_STRICT_CONFIG: dict[str, str] = {
    "package.json": "json",
    "composer.json": "json",
    "package-lock.json": "json",
    "composer.lock": "json",
    "pyproject.toml": "toml",
    "Cargo.toml": "toml",
    "Cargo.lock": "toml",
    "poetry.lock": "toml",
}

_CONFIG_MAX_BYTES = 1_000_000
_BOM = "\ufeff"

# Names always available without a binding: Python builtins + module dunders
_BUILTINS: frozenset[str] = frozenset(dir(builtins)) | {
    "__name__", "__file__", "__doc__", "__builtins__", "__spec__", "__loader__",
    "__package__", "__all__", "__annotations__", "__dict__", "__path__", "__cached__",
    "__class__",
}
_DYNAMIC_NS: frozenset[str] = frozenset({"exec", "eval", "globals", "locals", "vars"})


def _d(did: str, category: str, severity: str, location: str, fix: str) -> dict:
    """Build one defect in the canonical {id, category, severity, location, fix} shape."""
    return {
        "id": did,
        "category": category,
        "severity": severity,
        "location": location,
        "fix": fix,
    }


def _normalize_paths(
    paths: dict[str, str] | Sequence[str] | str, cwd: str = "."
) -> dict[str, str]:
    """Normalize paths input into a {rel_path: content_str} dictionary."""
    if isinstance(paths, dict):
        return {
            str(k): str(v)
            for k, v in paths.items()
            if isinstance(k, str) and isinstance(v, str)
        }
    if isinstance(paths, str):
        paths = [paths]
    result: dict[str, str] = {}
    for p in paths:
        if not isinstance(p, str):
            continue
        full_path = p if os.path.isabs(p) else os.path.join(cwd, p)
        try:
            if os.path.isfile(full_path):
                with open(full_path, "r", encoding="utf-8", errors="replace") as fh:
                    result[p] = fh.read()
        except OSError:
            pass
    return result


def _loads_json_bom(text: str) -> Any:
    """json.loads after stripping a single leading UTF-8 BOM (npm/node parity)."""
    fn = getattr(_syntaxlens, "_loads_json_bom", None)
    if fn is not None:
        return fn(text)
    return json.loads(text[1:] if text.startswith(_BOM) else text)


def _check_config(
    basename: str, location: str, parser: str, text: str, *, legacy: bool = False
) -> dict | None:
    """Return a defect if a strict config fails to parse, else None."""
    if not isinstance(text, str):
        return None
    if len(text.encode("utf-8", errors="replace")) > _CONFIG_MAX_BYTES:
        return None
    try:
        if parser == "json":
            _loads_json_bom(text)
        else:
            tomllib.loads(text)
    except (ValueError, RecursionError, MemoryError) as exc:
        category = _DOES_IT_RUN if legacy else _CODE_QUALITY
        severity = "HIGH"
        did = f"config-{basename}"
        if legacy:
            fix = (
                f"{basename} is not valid {parser.upper()} ({exc}); the build cannot "
                f"read it, so nothing downstream can run — fix the syntax error."
            )
        else:
            fix = (
                f"{basename} contains invalid {parser.upper()} syntax ({exc}); "
                f"fix the syntax error in {location}."
            )
        return _d(did, category, severity, location, fix)
    return None


def _check_py_syntax(path: str, text: str, *, legacy: bool = False) -> dict | None:
    """Parse and compile Python text; return defect if invalid."""
    try:
        ast.parse(text, filename=path)
    except SyntaxError as exc:
        lineno = exc.lineno or 0
        cat = _DOES_IT_RUN if legacy else _CODE_QUALITY
        did = "astlens-syntax" if legacy else "syntax-python"
        fix = (
            f"syntax/parse error: {exc.msg}; the module cannot be imported or run."
            if legacy
            else f"syntax/parse error: {exc.msg}; fix the Python syntax error."
        )
        return _d(did, cat, "HIGH", f"{path}:{lineno}", fix)
    except ValueError as exc:
        cat = _DOES_IT_RUN if legacy else _CODE_QUALITY
        did = "astlens-syntax" if legacy else "syntax-python"
        fix = (
            f"syntax/parse error: {exc}; the module cannot be imported or run."
            if legacy
            else f"syntax/parse error: {exc}; fix the Python syntax error."
        )
        return _d(did, cat, "HIGH", f"{path}:0", fix)
    try:
        compile(text, path, "exec")
    except (SyntaxError, ValueError) as exc:
        lineno = getattr(exc, "lineno", 0) or 0
        cat = _DOES_IT_RUN if legacy else _CODE_QUALITY
        did = "astlens-compile" if legacy else "compile-python"
        fix = (
            f"compile (py_compile) error: {exc}; the module cannot be imported or run."
            if legacy
            else f"compile (py_compile) error: {exc}; fix the Python compilation error."
        )
        return _d(did, cat, "HIGH", f"{path}:{lineno}", fix)
    return None


class SyntaxFloor:
    """Consolidated syntax and AST verification floor (ADR-0003).

    Atomic evaluation seam replacing ad-hoc coordination between astlens,
    syntaxlens, and nativefloor.
    """

    @classmethod
    def check(
        cls,
        paths: dict[str, str] | Sequence[str] | str,
        options: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Run comprehensive syntax and AST verification over the given paths.

        Encapsulates Python AST parsing (syntax, undefined names, unused imports),
        multi-language dispatch (Go, Bash, Ruby, PHP), safe handling of JS/TS,
        and strict config file verification.

        Args:
            paths: Map of {path: content} or list/sequence of path strings.
            options: Optional configuration dictionary. Supported options:
                - cwd: Root directory for relative path resolution (default: ".")
                - legacy: If True, preserves legacy defect IDs, categories, and severities
                - python_only: If True, restricts evaluation to Python source files
                - facade: Name of calling facade ("astlens", "syntaxlens") for ID formatting

        Returns:
            List of canonical defect dicts: {id, category, severity, location, fix}.
        """
        opts = options or {}
        cwd = opts.get("cwd", ".")
        legacy = bool(opts.get("legacy", False))
        python_only = bool(opts.get("python_only", False))
        facade = opts.get("facade", "")

        files = _normalize_paths(paths, cwd=cwd)

        # Facade passthrough for backward compatibility
        if facade == "astlens" and legacy:
            return _astlens._lint_impl(files)

        defects: list[dict] = []

        # 1. Python AST parsing and semantic linting
        py_files = {p: text for p, text in files.items() if p.endswith(".py")}
        for path in sorted(py_files):
            text = py_files[path]
            syn = _check_py_syntax(path, text, legacy=legacy)
            if syn is not None:
                defects.append(syn)
                continue  # Syntax failure blocks deeper AST inspection

            bound, imported, loaded, used, star_import, dunder_all = _astlens._analyze_module(text)
            dynamic = star_import or bool(_DYNAMIC_NS & set(loaded))
            if not dynamic:
                for name in sorted(loaded):
                    if name not in bound and name not in _BUILTINS:
                        cat = _DOES_IT_RUN if legacy else _CODE_QUALITY
                        fix = (
                            f"undefined name {name!r} is used but never bound in this module "
                            f"(runtime NameError); import it, define it, or fix the typo."
                            if legacy
                            else f"undefined name {name!r} is used but never bound in this module; "
                                 f"import it, define it, or fix the typo."
                        )
                        defects.append(_d("undefined", cat, "HIGH", f"{path}:{loaded[name]}", fix))
            for name in sorted(imported):
                if name not in used and name not in dunder_all:
                    cat = _CODE_QUALITY
                    sev = "MEDIUM" if legacy else "HIGH"
                    fix = (
                        f"imported name {name!r} is never used; remove the dead import."
                        if legacy
                        else f"imported name {name!r} is never used; remove the unused import."
                    )
                    defects.append(_d("unused-import", cat, sev, f"{path}:{imported[name]}", fix))

        # If python_only is requested, finalize and return
        if python_only:
            return cls._finalize_defects(defects, legacy=legacy, facade=facade)

        # 2. Strict configs & multi-language source checking
        syntax_defects = cls._check_non_python(files, cwd=cwd, legacy=legacy)
        defects.extend(syntax_defects)

        return cls._finalize_defects(defects, legacy=legacy, facade=facade)

    @classmethod
    def check_syntax(
        cls,
        paths: dict[str, str] | Sequence[str] | str,
        options: dict[str, Any] | None = None,
    ) -> list[dict]:
        """Run syntax-only verification over the given paths (no AST linting).

        Used by syntaxlens facade and callers needing fast syntax verification
        without semantic passes (unused imports, undefined names).

        Args:
            paths: Map of {path: content} or list/sequence of path strings.
            options: Optional configuration dictionary.
        """
        opts = options or {}
        cwd = opts.get("cwd", ".")
        legacy = bool(opts.get("legacy", False))
        facade = opts.get("facade", "")

        files = _normalize_paths(paths, cwd=cwd)

        # Facade passthrough for backward compatibility
        if facade == "syntaxlens" and legacy:
            return _syntaxlens._check_impl(files, cwd)

        defects: list[dict] = []

        # If called from syntaxlens facade, syntaxlens specifically skips .py
        # because .py is handled by astlens. Otherwise, check Python syntax.
        if facade != "syntaxlens":
            py_files = {p: text for p, text in files.items() if p.endswith(".py")}
            for path in sorted(py_files):
                text = py_files[path]
                syn = _check_py_syntax(path, text, legacy=legacy)
                if syn is not None:
                    defects.append(syn)

        # Non-Python strict configs & source files
        syntax_defects = cls._check_non_python(files, cwd=cwd, legacy=legacy)
        defects.extend(syntax_defects)

        return cls._finalize_defects(defects, legacy=legacy, facade=facade)

    @classmethod
    def _check_non_python(
        cls, files: dict[str, str], cwd: str, *, legacy: bool
    ) -> list[dict]:
        """Evaluate strict config files and nativefloor-dispatched sources."""
        defects: list[dict] = []
        source_jobs: list[dict] = []

        for rel, text in files.items():
            if not isinstance(rel, str):
                continue
            basename = os.path.basename(rel)
            ext = os.path.splitext(basename)[1].lower()

            # 1. Configs checked first
            if basename in _STRICT_CONFIG:
                defect = _check_config(
                    basename, rel, _STRICT_CONFIG[basename], text, legacy=legacy
                )
                if defect is not None:
                    defects.append(defect)
                continue

            # Non-strict .json / .toml (tsconfig.json, lockfiles, data) are skipped
            if ext in (".json", ".toml"):
                continue

            # 2. Source files with syntax runners in langfloor.SYNTAX_ARGV
            # JS (.js/.mjs/.cjs) and TS (.ts/.tsx/.jsx) have no entry -> never dispatched
            argv = langfloor.SYNTAX_ARGV.get(ext)
            if argv is None:
                continue

            source_jobs.append({
                "rel": rel,
                "text": text,
                "argv": argv,
                "ext": ext,
            })

        if source_jobs:
            results = nativefloor.run(source_jobs)
            for job, result in zip(source_jobs, results):
                if result.get("signature_matched"):
                    rel = job["rel"]
                    src_ext = job["ext"].lstrip(".")
                    tool = (job["argv"] or [""])[0]
                    cat = _DOES_IT_RUN if legacy else _CODE_QUALITY
                    sev = "HIGH"
                    if legacy:
                        fix = (
                            f"{tool} reported a syntax error; the file cannot be parsed, so "
                            f"it cannot be imported or run — fix the syntax error."
                        )
                    else:
                        fix = (
                            f"{tool} reported a syntax error in {rel}; "
                            f"fix the syntax error."
                        )
                    defects.append(_d(f"syntax-{src_ext}", cat, sev, rel, fix))

        return defects

    @staticmethod
    def _finalize_defects(
        defects: list[dict], *, legacy: bool, facade: str
    ) -> list[dict]:
        """Sort defects deterministically by location and mint unique canonical IDs."""
        defects.sort(key=lambda d: d["location"])

        for index, defect in enumerate(defects, start=1):
            raw_id = defect["id"]
            if legacy:
                if facade == "astlens":
                    defect["id"] = f"AST{index}-{raw_id}"
                elif facade == "syntaxlens":
                    defect["id"] = f"SYN{index}-{raw_id}"
                else:
                    defect["id"] = f"SF{index}-{raw_id}"
            else:
                defect["id"] = f"SF{index}-{raw_id}"
                # In non-legacy mode, ensure category is strictly CODE-QUALITY
                # and severity is HIGH or CRITICAL
                defect["category"] = _CODE_QUALITY
                if defect["severity"] not in ("HIGH", "CRITICAL"):
                    defect["severity"] = "HIGH"

        return defects
