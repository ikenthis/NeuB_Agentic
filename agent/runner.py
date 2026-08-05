"""Lanzamiento de Revit y control del proceso.

Aqui esta la parte fea: Revit es una aplicacion de escritorio que a veces se
cuelga en un dialogo modal o se queda pensando para siempre. El agente asume
que eso pasara y lo trata como un caso normal, no como una excepcion:

* timeout duro por intento,
* muerte del arbol de procesos completo (Revit deja hijos),
* reintentos con espera entre medias,
* deteccion de una instancia de Revit previa antes de arrancar otra.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Config, Preset

REVIT_PROCESS_NAME = "Revit.exe"


@dataclass
class RunResult:
    """Resultado de una ejecucion de Revit."""

    ok: bool
    returncode: int | None
    timed_out: bool
    attempts: int
    duration_seconds: float
    command: str
    stdout_path: Path | None
    stderr_path: Path | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "attempts": self.attempts,
            "duration_seconds": round(self.duration_seconds, 1),
            "command": self.command,
            "stdout_path": str(self.stdout_path) if self.stdout_path else None,
            "stderr_path": str(self.stderr_path) if self.stderr_path else None,
            "message": self.message,
        }


def revit_is_running() -> bool:
    """True si ya hay un Revit abierto en esta maquina."""
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {REVIT_PROCESS_NAME}", "/NH"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        # Sin informacion fiable preferimos no arrancar nada.
        return True
    return REVIT_PROCESS_NAME.lower() in result.stdout.lower()


def kill_process_tree(pid: int) -> None:
    """Mata el proceso y todos sus descendientes.

    `Popen.kill()` no basta: Revit arranca procesos auxiliares que sobreviven
    al padre y dejan el modelo bloqueado.
    """
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        return
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def build_command(config: Config, script_path: Path, task_file: Path) -> list[str]:
    """Construye la linea de comandos segun el runner configurado.

    El script de Revit lee **todo** lo que necesita del fichero de tarea, cuya
    ruta viaja en la variable de entorno `NEUB_TASK_FILE`. Por eso el comando
    no cambia entre presets: solo cambia el contenido del fichero de tarea.
    """
    revit = config.revit

    if revit.runner == "pyrevit":
        # Deliberadamente NO le pasamos el modelo a pyrevit: queremos que sea
        # nuestro script quien lo abra, para controlar detach y worksets.
        return [
            revit.pyrevit_cli,
            "run",
            str(script_path),
            f"--revit={revit.version}",
        ]

    if revit.runner == "rbp":
        return [
            "BatchRvt.exe",
            "--script",
            str(script_path),
            "--revit_version",
            revit.version,
            "--task_data",
            str(task_file),
        ]

    template = revit.command_template or ""
    rendered = template.format(
        script=str(script_path),
        task_file=str(task_file),
        revit_version=revit.version,
    )
    return shlex.split(rendered, posix=(os.name != "nt"))


def write_task_file(
    directory: Path,
    preset: Preset,
    config: Config,
    job_id: str,
    output_dir: Path,
) -> Path:
    """Serializa la tarea que leera el script dentro de Revit."""
    directory.mkdir(parents=True, exist_ok=True)
    task = preset.to_task_dict()
    task.update(
        {
            "job_id": job_id,
            "output_dir": str(output_dir),
            "result_file": str(directory / "revit_result.json"),
            "background_open": config.revit.background_open,
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    task_file = directory / "revit_task.json"
    task_file.write_text(json.dumps(task, indent=2, ensure_ascii=False), encoding="utf-8")
    return task_file


def run_revit(
    config: Config,
    script_path: Path,
    task_file: Path,
    log_dir: Path,
    on_event: Callable[[str], None] | None = None,
) -> RunResult:
    """Ejecuta Revit con timeout y reintentos. No lanza excepciones."""
    log = on_event or (lambda _message: None)
    log_dir.mkdir(parents=True, exist_ok=True)

    command = build_command(config, script_path, task_file)
    printable = " ".join(command)

    env = dict(os.environ)
    env["NEUB_TASK_FILE"] = str(task_file)
    # IronPython dentro de Revit escribe acentos en los nombres de lamina.
    env["PYTHONIOENCODING"] = "utf-8"

    started = time.monotonic()
    last_message = "sin ejecutar"
    returncode: int | None = None
    timed_out = False
    stdout_path: Path | None = None
    stderr_path: Path | None = None

    for attempt in range(1, config.revit.attempts + 1):
        if config.revit.abort_if_revit_running and revit_is_running():
            return RunResult(
                ok=False,
                returncode=None,
                timed_out=False,
                attempts=attempt - 1,
                duration_seconds=time.monotonic() - started,
                command=printable,
                stdout_path=None,
                stderr_path=None,
                message=(
                    "Hay una instancia de Revit abierta en el equipo. El agente no "
                    "arranca otra para no corromper el modelo. Cierra Revit y vuelve "
                    "a enviar la orden."
                ),
            )

        stdout_path = log_dir / f"revit_attempt{attempt}.out.log"
        stderr_path = log_dir / f"revit_attempt{attempt}.err.log"
        log(f"Intento {attempt}/{config.revit.attempts}: {printable}")

        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            popen_kwargs["start_new_session"] = True

        try:
            with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
                process = subprocess.Popen(
                    command, stdout=out, stderr=err, env=env, **popen_kwargs
                )
                try:
                    returncode = process.wait(timeout=config.revit.timeout_seconds)
                    timed_out = False
                except subprocess.TimeoutExpired:
                    timed_out = True
                    log(
                        f"Timeout de {config.revit.timeout_seconds}s alcanzado; "
                        "matando el arbol de procesos de Revit"
                    )
                    kill_process_tree(process.pid)
                    try:
                        returncode = process.wait(timeout=120)
                    except subprocess.TimeoutExpired:
                        returncode = None
        except FileNotFoundError:
            return RunResult(
                ok=False,
                returncode=None,
                timed_out=False,
                attempts=attempt,
                duration_seconds=time.monotonic() - started,
                command=printable,
                stdout_path=None,
                stderr_path=None,
                message=(
                    f"No se encuentra el ejecutable '{command[0]}'. Revisa "
                    "'revit.runner' y el PATH del usuario que corre el agente."
                ),
            )
        except OSError as exc:
            last_message = f"Error del sistema al lanzar Revit: {exc}"
            log(last_message)
            returncode = None
            timed_out = False
        else:
            if timed_out:
                last_message = (
                    f"Revit no termino en {config.revit.timeout_seconds}s "
                    "(probablemente un dialogo modal). Proceso terminado a la fuerza."
                )
            elif returncode == 0:
                return RunResult(
                    ok=True,
                    returncode=0,
                    timed_out=False,
                    attempts=attempt,
                    duration_seconds=time.monotonic() - started,
                    command=printable,
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                    message="Revit termino correctamente",
                )
            else:
                last_message = f"Revit termino con codigo {returncode}"
            log(last_message)

        if attempt < config.revit.attempts and config.revit.retry_backoff_seconds:
            log(f"Esperando {config.revit.retry_backoff_seconds}s antes de reintentar")
            time.sleep(config.revit.retry_backoff_seconds)

    return RunResult(
        ok=False,
        returncode=returncode,
        timed_out=timed_out,
        attempts=config.revit.attempts,
        duration_seconds=time.monotonic() - started,
        command=printable,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        message=last_message,
    )


def read_revit_result(task_file: Path) -> dict[str, Any] | None:
    """Lee el informe que deja el script dentro de Revit, si existe."""
    result_file = task_file.parent / "revit_result.json"
    try:
        return json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
