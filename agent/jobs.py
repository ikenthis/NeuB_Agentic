"""Lectura y validacion de las ordenes de trabajo que llegan al inbox.

Se aceptan dos formatos, a proposito:

1. **JSON** (lo que escribe Power Automate desde Teams)::

       {"preset": "entrega", "requested_by": "sergio", "note": "set completo"}

2. **Nombre de fichero** (lo que puedes hacer a mano desde la app de OneDrive
   del movil: duplicar un fichero vacio y renombrarlo). El nombre del fichero,
   sin extension, es el nombre del preset::

       entrega.txt  ->  preset "entrega"

El segundo formato existe porque escribir JSON en el movil es incomodo y
porque es la via de escape cuando Power Automate falla.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Extensiones que OneDrive / Windows usan para ficheros a medio sincronizar.
IGNORED_SUFFIXES = {".tmp", ".partial", ".crdownload", ".laccdb", ".download"}
IGNORED_PREFIXES = ("~", ".", "_")


class JobError(Exception):
    """La orden de trabajo no es utilizable."""


@dataclass(frozen=True)
class Job:
    """Una peticion de exportacion ya validada."""

    job_id: str
    preset: str
    source_name: str
    requested_by: str
    note: str
    created_utc: str
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "preset": self.preset,
            "source_name": self.source_name,
            "requested_by": self.requested_by,
            "note": self.note,
            "created_utc": self.created_utc,
            "extra": self.extra,
        }


def is_ignorable(path: Path) -> bool:
    """True si el fichero es ruido de sincronizacion y no una orden."""
    name = path.name
    if name.startswith(IGNORED_PREFIXES):
        return True
    if path.suffix.lower() in IGNORED_SUFFIXES:
        return True
    return False


def slugify(value: str) -> str:
    """Normaliza un texto libre a un identificador seguro para nombres."""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_only).strip("._-")
    return cleaned.lower()


def new_job_id(preset: str, when: datetime | None = None) -> str:
    """Identificador ordenable cronologicamente y unico."""
    stamp = (when or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{slugify(preset) or 'job'}-{uuid.uuid4().hex[:6]}"


def parse_job_file(path: Path, valid_presets: set[str]) -> Job:
    """Convierte un fichero del inbox en un `Job` validado.

    Lanza `JobError` si el preset no existe o el contenido es ilegible, de
    forma que el vigilante pueda moverlo a `failed/` con un motivo claro.
    """
    raw_text = ""
    try:
        raw_text = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        # Un binario o un fichero bloqueado: nos quedamos con el nombre.
        raw_text = ""

    payload: dict[str, Any] = {}
    if raw_text.startswith("{"):
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise JobError(f"JSON invalido en '{path.name}': {exc}") from exc
        if not isinstance(parsed, dict):
            raise JobError(f"El contenido de '{path.name}' debe ser un objeto JSON")
        payload = parsed

    preset = payload.get("preset") or path.stem
    if not isinstance(preset, str) or not preset.strip():
        raise JobError(f"No se pudo determinar el preset de '{path.name}'")
    preset = preset.strip()

    if preset not in valid_presets:
        raise JobError(
            f"El preset '{preset}' no existe. Presets disponibles: "
            f"{', '.join(sorted(valid_presets)) or '(ninguno)'}"
        )

    requested_by = str(payload.get("requested_by") or "desconocido").strip()
    note = str(payload.get("note") or "").strip()

    known = {"preset", "requested_by", "note"}
    extra = {key: value for key, value in payload.items() if key not in known}

    return Job(
        job_id=new_job_id(preset),
        preset=preset,
        source_name=path.name,
        requested_by=requested_by,
        note=note,
        created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        extra=extra,
    )


class StabilityTracker:
    """Evita procesar ficheros que OneDrive todavia esta sincronizando.

    Un fichero solo se considera listo cuando su tamano y su fecha de
    modificacion se repiten identicos durante `required_checks` sondeos
    consecutivos. Sin esto se leen ordenes a medio escribir.
    """

    def __init__(self, required_checks: int = 2) -> None:
        if required_checks < 1:
            raise ValueError("required_checks debe ser >= 1")
        self.required_checks = required_checks
        self._seen: dict[str, tuple[tuple[int, int], int]] = {}

    def is_stable(self, path: Path) -> bool:
        """Registra una observacion y dice si el fichero ya esta estable."""
        try:
            stat = path.stat()
        except OSError:
            self._seen.pop(str(path), None)
            return False

        signature = (stat.st_size, int(stat.st_mtime))
        key = str(path)
        previous = self._seen.get(key)

        if previous is not None and previous[0] == signature:
            count = previous[1] + 1
        else:
            count = 1
        self._seen[key] = (signature, count)

        return count >= self.required_checks

    def forget(self, path: Path) -> None:
        self._seen.pop(str(path), None)

    def prune(self, existing: set[Path]) -> None:
        """Olvida ficheros que ya no estan en el inbox."""
        keep = {str(path) for path in existing}
        for key in list(self._seen):
            if key not in keep:
                del self._seen[key]
