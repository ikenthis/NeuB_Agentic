"""Carga y validacion de la configuracion del agente."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """La configuracion es invalida y el agente no debe arrancar."""


# Ajustes por defecto. Cualquier clave del fichero de configuracion los
# sobreescribe; las que no aparezcan se quedan con estos valores.
DEFAULTS: dict[str, Any] = {
    "watch_root": None,
    "poll_seconds": 20,
    "stable_checks": 2,
    "heartbeat_seconds": 60,
    "keep_done_days": 30,
    "min_free_disk_mb": 2048,
    "revit": {
        "version": "2022",
        "runner": "pyrevit",
        "pyrevit_cli": "pyrevit",
        "command_template": None,
        "abort_if_revit_running": True,
        "timeout_seconds": 5400,
        "attempts": 2,
        "retry_backoff_seconds": 120,
        "background_open": False,
    },
    "notify": {
        "webhook_url": None,
        "on_start": False,
        "on_success": True,
        "on_failure": True,
        "timeout_seconds": 20,
    },
    "presets": {},
}

# Valores por defecto de cada preset de exportacion.
PRESET_DEFAULTS: dict[str, Any] = {
    "model": None,
    "detach": True,
    "audit": False,
    "sheet_selection": {"mode": "all"},
    "naming_template": "{Sheet Number} - {Sheet Name}",
    "export": {
        "quality": "DPI600",
        "color": "Color",
        "raster_quality": "High",
        "hide_crop_boundaries": True,
        "hide_scope_boxes": True,
        "hide_reference_planes": True,
        "hide_unreferenced_view_tags": True,
        "mask_coincident_lines": True,
        "stop_on_error": False,
    },
    "combine_pdf": True,
    "combined_name": "{preset}_{date}.pdf",
    "min_expected_sheets": 1,
}

_VALID_SELECTION_MODES = {"all", "parameter", "sheet_set", "list"}
_VALID_RUNNERS = {"pyrevit", "rbp", "custom"}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Fusiona `override` sobre `base` sin mutar ninguno de los dos."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


@dataclass(frozen=True)
class Preset:
    """Un perfil de exportacion: que modelo, que laminas y como nombrarlas."""

    name: str
    model: str
    detach: bool
    audit: bool
    sheet_selection: dict[str, Any]
    naming_template: str
    export: dict[str, Any]
    combine_pdf: bool
    combined_name: str
    min_expected_sheets: int

    def to_task_dict(self) -> dict[str, Any]:
        """Representacion que consume el script que corre dentro de Revit."""
        return {
            "preset": self.name,
            "model": self.model,
            "detach": self.detach,
            "audit": self.audit,
            "sheet_selection": self.sheet_selection,
            "naming_template": self.naming_template,
            "export": self.export,
        }


@dataclass(frozen=True)
class RevitConfig:
    version: str
    runner: str
    pyrevit_cli: str
    command_template: str | None
    abort_if_revit_running: bool
    timeout_seconds: int
    attempts: int
    retry_backoff_seconds: int
    background_open: bool


@dataclass(frozen=True)
class NotifyConfig:
    webhook_url: str | None
    on_start: bool
    on_success: bool
    on_failure: bool
    timeout_seconds: int


@dataclass(frozen=True)
class Config:
    watch_root: Path
    poll_seconds: int
    stable_checks: int
    heartbeat_seconds: int
    keep_done_days: int
    min_free_disk_mb: int
    revit: RevitConfig
    notify: NotifyConfig
    presets: dict[str, Preset] = field(default_factory=dict)

    # --- Carpetas de trabajo, todas colgando de watch_root ---------------

    @property
    def inbox(self) -> Path:
        return self.watch_root / "inbox"

    @property
    def processing(self) -> Path:
        return self.watch_root / "processing"

    @property
    def done(self) -> Path:
        return self.watch_root / "done"

    @property
    def failed(self) -> Path:
        return self.watch_root / "failed"

    @property
    def output(self) -> Path:
        return self.watch_root / "output"

    @property
    def logs(self) -> Path:
        return self.watch_root / "logs"

    @property
    def status(self) -> Path:
        return self.watch_root / "status"

    @property
    def state_file(self) -> Path:
        return self.watch_root / "status" / "agent.json"

    def all_dirs(self) -> list[Path]:
        return [
            self.inbox,
            self.processing,
            self.done,
            self.failed,
            self.output,
            self.logs,
            self.status,
        ]

    def ensure_dirs(self) -> None:
        for directory in self.all_dirs():
            directory.mkdir(parents=True, exist_ok=True)


def _positive_int(raw: dict[str, Any], key: str, minimum: int = 1) -> int:
    value = raw.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ConfigError(f"'{key}' debe ser un entero >= {minimum} (recibido: {value!r})")
    return value


def _parse_preset(name: str, raw: dict[str, Any]) -> Preset:
    if not isinstance(raw, dict):
        raise ConfigError(f"El preset '{name}' debe ser un objeto")

    merged = _deep_merge(PRESET_DEFAULTS, raw)

    model = merged.get("model")
    if not model or not isinstance(model, str):
        raise ConfigError(f"El preset '{name}' necesita 'model' con la ruta al .rvt")

    selection = merged["sheet_selection"]
    if not isinstance(selection, dict):
        raise ConfigError(f"'sheet_selection' del preset '{name}' debe ser un objeto")
    mode = selection.get("mode")
    if mode not in _VALID_SELECTION_MODES:
        raise ConfigError(
            f"'sheet_selection.mode' del preset '{name}' debe ser uno de "
            f"{sorted(_VALID_SELECTION_MODES)} (recibido: {mode!r})"
        )
    if mode == "parameter":
        if not selection.get("parameter") or not isinstance(selection.get("parameter"), str):
            raise ConfigError(
                f"El preset '{name}' usa mode='parameter' y necesita 'parameter'"
            )
        if "value" not in selection:
            raise ConfigError(f"El preset '{name}' usa mode='parameter' y necesita 'value'")
    elif mode == "sheet_set":
        if not selection.get("name") or not isinstance(selection.get("name"), str):
            raise ConfigError(
                f"El preset '{name}' usa mode='sheet_set' y necesita 'name' "
                "con el nombre del conjunto de vistas/planos"
            )
    elif mode == "list":
        numbers = selection.get("sheet_numbers")
        if not isinstance(numbers, list) or not numbers:
            raise ConfigError(
                f"El preset '{name}' usa mode='list' y necesita 'sheet_numbers' no vacio"
            )
        if not all(isinstance(item, str) for item in numbers):
            raise ConfigError(f"'sheet_numbers' del preset '{name}' debe contener cadenas")

    naming = merged["naming_template"]
    if not isinstance(naming, str) or "{" not in naming:
        raise ConfigError(
            f"'naming_template' del preset '{name}' debe ser una plantilla con al menos "
            "un parametro entre llaves, p.ej. '{Sheet Number} - {Sheet Name}'"
        )

    min_sheets = merged["min_expected_sheets"]
    if not isinstance(min_sheets, int) or isinstance(min_sheets, bool) or min_sheets < 0:
        raise ConfigError(f"'min_expected_sheets' del preset '{name}' debe ser un entero >= 0")

    return Preset(
        name=name,
        model=model,
        detach=bool(merged["detach"]),
        audit=bool(merged["audit"]),
        sheet_selection=selection,
        naming_template=naming,
        export=merged["export"],
        combine_pdf=bool(merged["combine_pdf"]),
        combined_name=str(merged["combined_name"]),
        min_expected_sheets=min_sheets,
    )


def parse_config(raw: dict[str, Any]) -> Config:
    """Valida un diccionario de configuracion y devuelve un `Config`."""
    if not isinstance(raw, dict):
        raise ConfigError("La configuracion debe ser un objeto JSON")

    merged = _deep_merge(DEFAULTS, raw)

    watch_root = merged.get("watch_root")
    if not watch_root or not isinstance(watch_root, str):
        raise ConfigError(
            "'watch_root' es obligatorio: la carpeta sincronizada que vigila el agente"
        )

    revit_raw = merged["revit"]
    runner = revit_raw.get("runner")
    if runner not in _VALID_RUNNERS:
        raise ConfigError(
            f"'revit.runner' debe ser uno de {sorted(_VALID_RUNNERS)} (recibido: {runner!r})"
        )
    if runner == "custom" and not revit_raw.get("command_template"):
        raise ConfigError("Con runner='custom' hay que definir 'revit.command_template'")

    revit = RevitConfig(
        version=str(revit_raw["version"]),
        runner=runner,
        pyrevit_cli=str(revit_raw["pyrevit_cli"]),
        command_template=revit_raw.get("command_template"),
        abort_if_revit_running=bool(revit_raw["abort_if_revit_running"]),
        timeout_seconds=_positive_int(revit_raw, "timeout_seconds", minimum=60),
        attempts=_positive_int(revit_raw, "attempts"),
        retry_backoff_seconds=_positive_int(revit_raw, "retry_backoff_seconds", minimum=0),
        background_open=bool(revit_raw["background_open"]),
    )

    notify_raw = merged["notify"]
    webhook = notify_raw.get("webhook_url")
    if webhook is not None and not str(webhook).startswith("https://"):
        raise ConfigError("'notify.webhook_url' debe ser https:// o null")
    notify = NotifyConfig(
        webhook_url=webhook,
        on_start=bool(notify_raw["on_start"]),
        on_success=bool(notify_raw["on_success"]),
        on_failure=bool(notify_raw["on_failure"]),
        timeout_seconds=_positive_int(notify_raw, "timeout_seconds", minimum=1),
    )

    presets_raw = merged["presets"]
    if not isinstance(presets_raw, dict) or not presets_raw:
        raise ConfigError("Hay que definir al menos un preset en 'presets'")
    presets = {name: _parse_preset(name, value) for name, value in presets_raw.items()}

    return Config(
        watch_root=Path(watch_root),
        poll_seconds=_positive_int(merged, "poll_seconds", minimum=5),
        stable_checks=_positive_int(merged, "stable_checks"),
        heartbeat_seconds=_positive_int(merged, "heartbeat_seconds", minimum=10),
        keep_done_days=_positive_int(merged, "keep_done_days", minimum=0),
        min_free_disk_mb=_positive_int(merged, "min_free_disk_mb", minimum=0),
        revit=revit,
        notify=notify,
        presets=presets,
    )


def load_config(path: str | Path) -> Config:
    """Lee y valida el fichero de configuracion JSON."""
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigError(f"No existe el fichero de configuracion: {config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON invalido en {config_path}: {exc}") from exc
    return parse_config(raw)
