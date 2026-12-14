#!/usr/bin/env python3
"""Strict SPDX AND/OR dependency license audit (zero GPL / AGPL / LGPL / MPL)."""

from __future__ import annotations

import argparse
import importlib.metadata as meta
import json
import re
import sys
import tomllib
from pathlib import Path

ALLOWED_SPDX = {
    "MIT",
    "MIT-0",
    "APACHE-2.0",
    "APACHE 2.0",
    "BSD",
    "BSD-2-CLAUSE",
    "BSD-3-CLAUSE",
    "ISC",
    "PSF-2.0",
    "PYTHON-2.0",
    "POSTGRESQL",
    "0BSD",
    "UNLICENSE",
    "CC0-1.0",
    "ZLIB",
    "BLUEOAK-1.0.0",
}

FORBIDDEN_TOKENS = ("GPL", "AGPL", "LGPL", "MPL", "SSPL", "CPAL", "EPL")
TOKEN_RE = re.compile(r"\(|\)|\bAND\b|\bOR\b|[^()\s]+", re.IGNORECASE)


def _normalize_atom(atom: str) -> str:
    cleaned = atom.strip().strip('"').strip("'").upper()
    if cleaned.endswith(" LICENSE"):
        cleaned = cleaned[:-8].strip()
    aliases = {
        "APACHE": "APACHE-2.0",
        "APACHE-2": "APACHE-2.0",
        "APACHE SOFTWARE LICENSE": "APACHE-2.0",
        "MIT LICENSE": "MIT",
        "BSD LICENSE": "BSD",
        "BSD 3-CLAUSE": "BSD-3-CLAUSE",
        "BSD 2-CLAUSE": "BSD-2-CLAUSE",
        "3-CLAUSE BSD": "BSD-3-CLAUSE",
        "2-CLAUSE BSD": "BSD-2-CLAUSE",
        "PYTHON SOFTWARE FOUNDATION LICENSE": "PSF-2.0",
        "PSF": "PSF-2.0",
    }
    return aliases.get(cleaned, cleaned)


def _is_atom_allowed(atom: str) -> bool:
    norm = _normalize_atom(atom)
    if not norm or norm == "UNKNOWN":
        return False
    if any(bad in norm for bad in FORBIDDEN_TOKENS):
        return False
    return norm in ALLOWED_SPDX


def evaluate_spdx(expr: str) -> bool:
    if not expr or not expr.strip():
        return False
    s = expr.strip()
    if re.search(r"\b(AND|OR)\b", s, re.IGNORECASE) is None and "(" not in s and ")" not in s:
        return _is_atom_allowed(s)

    tokens = TOKEN_RE.findall(s)
    merged: list[str] = []
    for tok in tokens:
        up = tok.upper()
        if up in ("(", ")", "AND", "OR"):
            merged.append(up)
        elif merged and merged[-1] not in ("(", ")", "AND", "OR"):
            merged[-1] = f"{merged[-1]} {tok}"
        else:
            merged.append(tok)

    pos = 0

    def parse_or() -> bool:
        nonlocal pos
        val = parse_and()
        while pos < len(merged) and merged[pos] == "OR":
            pos += 1
            rhs = parse_and()
            val = val or rhs
        return val

    def parse_and() -> bool:
        nonlocal pos
        val = parse_atom()
        while pos < len(merged) and merged[pos] == "AND":
            pos += 1
            rhs = parse_atom()
            val = val and rhs
        return val

    def parse_atom() -> bool:
        nonlocal pos
        if pos >= len(merged):
            return False
        tok = merged[pos]
        if tok == "(":
            pos += 1
            val = parse_or()
            if pos >= len(merged) or merged[pos] != ")":
                return False
            pos += 1
            return val
        pos += 1
        return _is_atom_allowed(tok)

    res = parse_or()
    return res and pos == len(merged)


def _extract_pkg_license(dist: meta.Distribution) -> str:
    md = dist.metadata
    spdx = (md.get("License-Expression") or "").strip()
    if spdx:
        return spdx
    lic = (md.get("License") or "").strip()
    if lic and lic.upper() != "UNKNOWN" and len(lic) <= 120:
        return lic
    classifiers = md.get_all("Classifier") or []
    found: list[str] = []
    for c in classifiers:
        if c.startswith("License :: "):
            leaf = c.split(" :: ")[-1].strip()
            if leaf == "OSI Approved":
                continue
            found.append(leaf)
    if found:
        return " AND ".join(found)
    return "UNKNOWN"


def _parse_req_name(req_str: str) -> str | None:
    s = req_str.split(";", 1)[0].strip()
    m = re.match(r"^([A-Za-z0-9_.-]+)", s)
    return m.group(1).lower().replace("_", "-") if m else None


def _marker_applies(req_str: str) -> bool:
    if ";" not in req_str:
        return True
    marker = req_str.split(";", 1)[1].strip()
    if "extra" in marker:
        return False
    m_lt = re.search(r'python(?:_full)?_version\s*<\s*["\'](\d+)\.(\d+)', marker)
    if m_lt:
        target = (int(m_lt.group(1)), int(m_lt.group(2)))
        if (sys.version_info.major, sys.version_info.minor) >= target:
            return False
    m_le = re.search(r'python(?:_full)?_version\s*<=\s*["\'](\d+)\.(\d+)', marker)
    if m_le:
        target = (int(m_le.group(1)), int(m_le.group(2)))
        if (sys.version_info.major, sys.version_info.minor) > target:
            return False
    if "sys_platform" in marker and "win32" in marker and sys.platform != "win32":
        return False
    return True


def _collect_prod_closure(pyproject_path: Path) -> tuple[set[str], list[str]]:
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    roots = data.get("project", {}).get("dependencies", [])
    queue: list[str] = []
    for r in roots:
        if not _marker_applies(r):
            continue
        name = _parse_req_name(r)
        if name:
            queue.append(name)

    visited: set[str] = set()
    missing: list[str] = []
    while queue:
        pkg = queue.pop(0)
        if pkg in visited:
            continue
        try:
            dist = meta.distribution(pkg)
        except meta.PackageNotFoundError:
            missing.append(pkg)
            continue
        visited.add(pkg)
        for dep in dist.requires or []:
            if not _marker_applies(dep):
                continue
            dep_name = _parse_req_name(dep)
            if dep_name and dep_name not in visited:
                queue.append(dep_name)
    return visited, missing


def check_python_packages(min_count: int, prod_pyproject: Path | None, all_installed: bool) -> list[str]:
    violations: list[str] = []
    if prod_pyproject is not None and not all_installed:
        names, missing = _collect_prod_closure(prod_pyproject)
        for m in missing:
            violations.append(f"MISSING_PROD_DEPENDENCY: {m}")
        dists = [meta.distribution(n) for n in sorted(names)]
        mode = "prod-graph"
    else:
        dists = sorted(meta.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower())
        mode = "all-installed"

    checked = 0
    for d in dists:
        name = d.metadata.get("Name") or "<unknown>"
        if name.lower().replace("_", "-") == "rider-recruit-management-cockpit":
            continue
        checked += 1
        expr = _extract_pkg_license(d)
        if not evaluate_spdx(expr):
            violations.append(f"DISALLOWED_PYTHON_LICENSE: {name} -> {expr}")

    print(f"Python license audit ({mode}) checked {checked} packages; violations={len(violations)}")
    if checked < min_count:
        violations.append(f"TOO_FEW_PACKAGES_CHECKED: {checked} < {min_count}")
    return violations


def check_npm_lockfile(lock_path: Path, min_count: int = 10) -> list[str]:
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    packages = data.get("packages", {})
    violations: list[str] = []
    checked = 0
    for pkg_path, info in packages.items():
        if not pkg_path:
            continue
        if info.get("dev"):
            continue
        checked += 1
        lic = info.get("license") or "UNKNOWN"
        if not evaluate_spdx(str(lic)):
            violations.append(f"DISALLOWED_NPM_LICENSE: {pkg_path} -> {lic}")
    print(f"NPM production license audit checked {checked} packages; violations={len(violations)}")
    if checked < min_count:
        violations.append(f"TOO_FEW_NPM_PACKAGES_CHECKED: {checked} < {min_count}")
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Strict SPDX dependency license audit.")
    parser.add_argument("--prod-from", type=Path, default=None)
    parser.add_argument("--all-installed", action="store_true")
    parser.add_argument("--npm-lock", type=Path, default=None)
    parser.add_argument("--min-count", type=int, default=10)
    args = parser.parse_args()

    violations = check_python_packages(
        min_count=args.min_count,
        prod_pyproject=args.prod_from,
        all_installed=args.all_installed,
    )
    if args.npm_lock is not None:
        violations.extend(check_npm_lockfile(args.npm_lock, min_count=10))
    if violations:
        for v in violations:
            print(f"VIOLATION: {v}", file=sys.stderr)
        return 1
    print("OK: All checked dependencies satisfy MIT / Apache-2.0 / BSD / ISC / PSF / PostgreSQL policy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
