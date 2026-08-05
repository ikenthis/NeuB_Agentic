"""Cerrojo de instancia unica.

Solo puede haber un agente ejecutando Revit a la vez. Dos instancias de Revit
sobre el mismo modelo se pisan y dejan ficheros de bloqueo huerfanos, asi que
esto no es una optimizacion: es un requisito de correccion.

El cerrojo se guarda **fuera** de la carpeta sincronizada (por defecto en el
directorio temporal local) porque OneDrive replicaria el fichero a otras
maquinas y el PID de otro equipo no significa nada aqui.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType


class LockBusy(Exception):
    """Otro proceso tiene el cerrojo."""


def _process_alive(pid: int) -> bool:
    """Comprueba si el PID sigue vivo, en Windows y en POSIX."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import subprocess

        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            # Si no podemos comprobarlo, asumimos vivo: es el lado seguro.
            return True
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def default_lock_path() -> Path:
    return Path(tempfile.gettempdir()) / "neub_revit_agent.lock"


class SingleInstanceLock:
    """Cerrojo basado en fichero con deteccion de cerrojos huerfanos."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_lock_path()
        self._acquired = False

    def _read(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def acquire(self) -> None:
        if self.path.exists():
            data = self._read()
            holder = int(data.get("pid", -1)) if data else -1
            if data is None:
                # Cerrojo corrupto: no sabemos de quien es, lo reclamamos.
                self.path.unlink(missing_ok=True)
            elif holder == os.getpid():
                self._acquired = True
                return
            elif _process_alive(holder):
                since = data.get("since", "?")
                raise LockBusy(
                    f"Ya hay un agente en marcha (PID {holder}, desde {since}). "
                    f"Cerrojo: {self.path}"
                )
            else:
                # El proceso murio sin soltar el cerrojo. Lo reclamamos.
                self.path.unlink(missing_ok=True)

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": os.getpid(),
            "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        # O_EXCL para que dos arranques simultaneos no se cuelen a la vez.
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise LockBusy(f"Otro agente acaba de tomar el cerrojo: {self.path}") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        self._acquired = True

    def release(self) -> None:
        if not self._acquired:
            return
        data = self._read()
        if data is None or int(data.get("pid", -1)) == os.getpid():
            self.path.unlink(missing_ok=True)
        self._acquired = False

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
