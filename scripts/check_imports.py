#!/usr/bin/env python3
"""跨模块模块边界静态检查（B13 #216）。

只依赖标准库：使用 AST 扫描 `services/api/app/modules` 下全部业务模块，
禁止一个模块 import 另一个模块的 `.models` 或 `.repository`。
跨模块读取必须走对方 service 暴露的只读方法。

退出码：0 通过；1 发现违规；2 路径错误。
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULES_ROOT = REPO_ROOT / "services" / "api" / "app" / "modules"
FORBIDDEN_SUBMODULES = frozenset({"models", "repository"})


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    module: str
    target: str
    names: tuple[str, ...] = ()

    def __str__(self) -> str:
        try:
            display = self.path.relative_to(REPO_ROOT)
        except ValueError:
            display = self.path
        suffix = f" ({', '.join(self.names)})" if self.names else ""
        return f"{display}:{self.line}: 模块 {self.module} 跨模块 import {self.target}{suffix}"


def _module_dirs(modules_root: Path) -> list[Path]:
    return sorted(
        d
        for d in modules_root.iterdir()
        if d.is_dir() and d.name != "__pycache__" and not d.name.startswith(".")
    )


def _iter_imports(
    file_path: Path, modules_root: Path
) -> list[tuple[int, str, tuple[str, ...]]]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    rel = file_path.relative_to(modules_root).with_suffix("")
    pkg_parts = list(rel.parts[:-1])

    found: list[tuple[int, str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name, ()))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
                target = ".".join([*base, node.module] if node.module else base)
                target = f"app.modules.{target}" if target else "app.modules"
            else:
                target = node.module or ""
            names = tuple(alias.name for alias in node.names)
            found.append((node.lineno, target, names))
    return found


def _is_violation(current_module: str, target: str, names: tuple[str, ...]) -> bool:
    if target == "app.modules":
        # `from app.modules import routes` 只是拿到模块本身；具体子模块看 names。
        return any(name in FORBIDDEN_SUBMODULES for name in names)
    if not target.startswith("app.modules."):
        return False
    candidate = target[len("app.modules.") :]
    parts = [part for part in candidate.split(".") if part]
    if not parts:
        return any(name in FORBIDDEN_SUBMODULES for name in names)
    target_module = parts[0]
    if target_module == current_module:
        return False
    submodule = parts[1] if len(parts) >= 2 else None
    if submodule in FORBIDDEN_SUBMODULES:
        return True
    return any(name in FORBIDDEN_SUBMODULES for name in names)


def find_violations(modules_root: Path = MODULES_ROOT) -> list[Violation]:
    root = modules_root.resolve()
    violations: list[Violation] = []
    for module_dir in _module_dirs(root):
        module = module_dir.name
        for file_path in sorted(module_dir.rglob("*.py")):
            relative_parts = file_path.relative_to(root).parts
            if "tests" in relative_parts or "__pycache__" in relative_parts:
                continue
            for lineno, target, names in _iter_imports(file_path, root):
                if _is_violation(module, target, names):
                    violations.append(
                        Violation(
                            path=file_path,
                            line=lineno,
                            module=module,
                            target=target,
                            names=names,
                        )
                    )
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查跨模块 models/repository 导入违规")
    parser.add_argument(
        "modules_root",
        nargs="?",
        type=Path,
        default=MODULES_ROOT,
        help="待检查的模块根目录（默认 services/api/app/modules）",
    )
    args = parser.parse_args(argv)
    root = args.modules_root.resolve()
    if not root.is_dir():
        print(f"模块目录不存在：{root}", file=sys.stderr)
        return 2

    violations = find_violations(root)
    for violation in violations:
        print(violation)
    if violations:
        print(
            f"检测到 {len(violations)} 处跨模块 models/repository 导入违规；"
            "请改为调用对方模块的 service 只读方法。",
            file=sys.stderr,
        )
        return 1
    module_count = len(_module_dirs(root))
    print(f"模块边界检查通过：{module_count} 个模块，0 处违规")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
