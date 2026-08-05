"""Utilidades compartidas por los tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config, parse_config  # noqa: E402


def base_config_dict(watch_root: Path, **overrides) -> dict:
    data = {
        "watch_root": str(watch_root),
        "poll_seconds": 5,
        "stable_checks": 1,
        "heartbeat_seconds": 10,
        "min_free_disk_mb": 0,
        "revit": {"version": "2022", "runner": "pyrevit", "timeout_seconds": 60},
        "presets": {
            "entrega": {
                "model": str(watch_root / "modelo.rvt"),
                "sheet_selection": {
                    "mode": "parameter",
                    "parameter": "Estado_Emision",
                    "value": "Para entrega",
                },
                "naming_template": "{Sheet Number} - {Sheet Name}",
                "combine_pdf": False,
                "min_expected_sheets": 1,
            }
        },
    }
    data.update(overrides)
    return data


@pytest.fixture
def config(tmp_path: Path) -> Config:
    root = tmp_path / "sync"
    root.mkdir()
    (root / "modelo.rvt").write_bytes(b"fake revit model")
    cfg = parse_config(base_config_dict(root))
    cfg.ensure_dirs()
    return cfg


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    root = tmp_path / "sync"
    root.mkdir()
    (root / "modelo.rvt").write_bytes(b"fake revit model")
    path = tmp_path / "config.json"
    path.write_text(json.dumps(base_config_dict(root)), encoding="utf-8")
    return path


def make_pdf(path: Path, size: int = 4096) -> Path:
    """Crea un fichero que pasa la verificacion de PDF del agente."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.7\n" + b"0" * size)
    return path
