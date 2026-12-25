"""B13 #216：全模块跨模块 import 守卫脚本测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_imports.py"


def _load_check_imports() -> ModuleType:
    module_name = "cw_check_imports"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_repository_modules_have_zero_cross_module_violations() -> None:
    module = _load_check_imports()
    violations = module.find_violations(module.MODULES_ROOT)
    assert violations == [], "\n".join(str(item) for item in violations)


def test_find_violations_flags_models_and_repository_imports(tmp_path: Path) -> None:
    module = _load_check_imports()
    root = tmp_path / "modules"
    _write(root / "alpha" / "__init__.py", "")
    _write(root / "alpha" / "models.py", "class AlphaModel:\n    pass\n")
    _write(root / "alpha" / "repository.py", "class AlphaRepo:\n    pass\n")
    _write(root / "alpha" / "service.py", "class AlphaService:\n    pass\n")
    _write(root / "alpha" / "tests" / "test_alpha.py", "from app.modules.beta.models import X\n")

    _write(root / "beta" / "__init__.py", "")
    _write(root / "beta" / "models.py", "class BetaModel:\n    pass\n")
    _write(root / "beta" / "repository.py", "class BetaRepo:\n    pass\n")
    _write(
        root / "beta" / "service.py",
        "\n".join(
            [
                "from app.modules.beta.models import BetaModel",
                "from app.modules.alpha.models import AlphaModel",
                "from app.modules.alpha.repository import AlphaRepo",
                "from app.modules.alpha import models as alpha_models",
                "from app.modules.alpha.service import AlphaService",
                "from httpx import models as httpx_models",
                "import foo.models",
            ]
        ),
    )
    _write(
        root / "beta" / "tests" / "test_beta.py",
        "from app.modules.alpha.models import AlphaModel\n",
    )

    violations = module.find_violations(root)
    assert [(item.module, item.target, item.line) for item in violations] == [
        ("beta", "app.modules.alpha.models", 2),
        ("beta", "app.modules.alpha.repository", 3),
        ("beta", "app.modules.alpha", 4),
    ]
    assert all(item.path.name == "service.py" for item in violations)


def test_find_violations_handles_relative_escape_to_other_module(tmp_path: Path) -> None:
    module = _load_check_imports()
    root = tmp_path / "modules"
    _write(root / "alpha" / "__init__.py", "")
    _write(root / "alpha" / "models.py", "class AlphaModel:\n    pass\n")
    _write(root / "beta" / "__init__.py", "")
    _write(root / "beta" / "service.py", "from ..alpha.models import AlphaModel\n")

    violations = module.find_violations(root)
    assert len(violations) == 1
    assert violations[0].module == "beta"
    assert violations[0].target == "app.modules.alpha.models"


def test_main_exit_success_and_failure(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    module = _load_check_imports()
    root = tmp_path / "modules"
    _write(root / "alpha" / "__init__.py", "")
    _write(root / "alpha" / "service.py", "VALUE = 1\n")
    assert module.main([str(root)]) == 0
    captured = capsys.readouterr()
    assert "模块边界检查通过" in captured.out

    _write(root / "alpha" / "models.py", "class M:\n    pass\n")
    _write(root / "beta" / "__init__.py", "")
    _write(root / "beta" / "service.py", "from app.modules.alpha.models import M\n")
    assert module.main([str(root)]) == 1
    captured = capsys.readouterr()
    assert "跨模块 import" in captured.out
    assert "违规" in captured.err
