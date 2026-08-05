"""Bucle principal del agente.

Modelo *pull*, nunca *push*: el PC de la oficina no puede recibir conexiones
entrantes, asi que sondea una carpeta sincronizada. Cualquier cosa capaz de
dejar un fichero ahi (Teams via Power Automate, la app de OneDrive del movil,
una regla de Outlook) sirve como disparador.

Ciclo de vida de una orden::

    inbox/entrega.txt
      -> processing/<job_id>/orden.json     (reservada, ya no se puede duplicar)
      -> output/<job_id>/*.pdf              (resultado)
      -> done/<job_id>.json | failed/<job_id>.json
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .jobs import Job, JobError, StabilityTracker, is_ignorable, parse_job_file
from .pdftools import combine_pdfs, list_pdfs, render_combined_name, verify_output
from .reporting import (
    build_card,
    notify_webhook,
    write_agent_state,
    write_job_report,
    write_summary,
)
from .runner import read_revit_result, run_revit, write_task_file

LOGGER = logging.getLogger("neub.watcher")

# Ruta al script que se ejecuta dentro de Revit, relativa a la raiz del repo.
REVIT_SCRIPT = Path(__file__).resolve().parent.parent / "revit" / "export_sheets.py"


class Watcher:
    """Vigila el inbox y procesa las ordenes de una en una."""

    def __init__(self, config: Config, script_path: Path | None = None) -> None:
        self.config = config
        self.script_path = script_path or REVIT_SCRIPT
        self.tracker = StabilityTracker(config.stable_checks)
        self.started_utc = datetime.now(timezone.utc)
        self.jobs_ok = 0
        self.jobs_failed = 0
        self.last_report: dict[str, Any] | None = None
        self._running = False

    # -- utilidades -------------------------------------------------------

    def _free_disk_mb(self) -> int:
        try:
            return shutil.disk_usage(self.config.watch_root).free // (1024 * 1024)
        except OSError:
            return -1

    def _state(self, activity: str) -> dict[str, Any]:
        return {
            "activity": activity,
            "agent_started_utc": self.started_utc.isoformat(timespec="seconds"),
            "jobs_ok": self.jobs_ok,
            "jobs_failed": self.jobs_failed,
            "free_disk_mb": self._free_disk_mb(),
            "presets": sorted(self.config.presets),
            "last_job": self.last_report,
        }

    def _heartbeat(self, activity: str = "esperando ordenes") -> None:
        write_agent_state(self.config.state_file, self._state(activity))

    def scan_inbox(self) -> list[Path]:
        """Ficheros del inbox que ya estan estables y listos para procesar."""
        try:
            candidates = [
                path
                for path in sorted(self.config.inbox.iterdir())
                if path.is_file() and not is_ignorable(path)
            ]
        except OSError as exc:
            LOGGER.warning("No se pudo leer el inbox: %s", exc)
            return []

        self.tracker.prune(set(candidates))
        return [path for path in candidates if self.tracker.is_stable(path)]

    # -- procesamiento ----------------------------------------------------

    def _reject(self, path: Path, reason: str) -> None:
        """Aparta una orden ilegible sin dejarla dando vueltas en el inbox."""
        LOGGER.error("Orden rechazada (%s): %s", path.name, reason)
        self.config.failed.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        destination = self.config.failed / f"{stamp}-{path.name}"
        try:
            path.replace(destination)
        except OSError:
            destination.write_text("(orden original ilegible)", encoding="utf-8")
            path.unlink(missing_ok=True)
        (self.config.failed / f"{stamp}-{path.stem}.motivo.txt").write_text(
            reason, encoding="utf-8"
        )
        self.tracker.forget(path)
        self.jobs_failed += 1

    def claim(self, path: Path) -> tuple[Job, Path] | None:
        """Valida la orden y la mueve a `processing/` de forma atomica.

        Mover el fichero fuera del inbox es lo que impide que la misma orden se
        procese dos veces si el sondeo se solapa con una resincronizacion.
        """
        try:
            job = parse_job_file(path, set(self.config.presets))
        except JobError as exc:
            self._reject(path, str(exc))
            return None

        job_dir = self.config.processing / job.job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            path.replace(job_dir / "orden.original")
        except OSError as exc:
            LOGGER.warning("No se pudo reservar '%s': %s", path.name, exc)
            shutil.rmtree(job_dir, ignore_errors=True)
            return None

        (job_dir / "orden.json").write_text(
            json.dumps(job.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        self.tracker.forget(path)
        return job, job_dir

    def process(self, job: Job, job_dir: Path) -> dict[str, Any]:
        """Ejecuta un trabajo completo y devuelve el informe."""
        preset = self.config.presets[job.preset]
        output_dir = self.config.output / job.job_id
        output_dir.mkdir(parents=True, exist_ok=True)
        log_dir = self.config.logs / job.job_id

        started = time.monotonic()
        started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        problems: list[str] = []
        warnings: list[str] = []

        report: dict[str, Any] = {
            "ok": False,
            "job_id": job.job_id,
            "preset": job.preset,
            "requested_by": job.requested_by,
            "note": job.note,
            "model": preset.model,
            "started_utc": started_utc,
            "output_dir": str(output_dir),
            "pdf_count": 0,
            "problems": problems,
            "warnings": warnings,
            "sheets": [],
        }

        self._heartbeat(f"exportando '{job.preset}' ({job.job_id})")

        # Comprobaciones previas: fallar aqui cuesta segundos, fallar dentro de
        # Revit cuesta la hora y media del timeout.
        free_mb = self._free_disk_mb()
        if 0 <= free_mb < self.config.min_free_disk_mb:
            problems.append(
                f"Solo quedan {free_mb} MB libres (minimo {self.config.min_free_disk_mb} MB)"
            )
        if not Path(preset.model).is_file():
            problems.append(f"No se encuentra el modelo: {preset.model}")
        if not self.script_path.is_file():
            problems.append(f"No se encuentra el script de Revit: {self.script_path}")

        if problems:
            report["headline"] = "Fallo antes de arrancar Revit"
            report["duration_seconds"] = round(time.monotonic() - started, 1)
            return report

        task_file = write_task_file(job_dir, preset, self.config, job.job_id, output_dir)

        if self.config.notify.webhook_url and self.config.notify.on_start:
            notify_webhook(
                self.config.notify.webhook_url,
                {
                    "status": "started",
                    "preset": job.preset,
                    "jobId": job.job_id,
                    "requestedBy": job.requested_by,
                },
                self.config.notify.timeout_seconds,
            )

        run = run_revit(
            self.config,
            self.script_path,
            task_file,
            log_dir,
            on_event=lambda message: LOGGER.info("[%s] %s", job.job_id, message),
        )
        report["run"] = run.to_dict()

        # El informe del script de Revit es mas util que el codigo de salida:
        # dice que laminas salieron y cuales fallaron.
        revit_result = read_revit_result(task_file)
        if revit_result:
            report["sheets"] = revit_result.get("sheets", [])
            warnings.extend(revit_result.get("warnings", []))
            problems.extend(revit_result.get("errors", []))
            report["revit"] = {
                key: value
                for key, value in revit_result.items()
                if key not in {"sheets", "warnings", "errors"}
            }
        elif run.ok:
            warnings.append(
                "Revit termino bien pero no dejo informe (revit_result.json). "
                "Los PDFs se verifican igualmente."
            )

        if not run.ok:
            problems.append(run.message)

        # La verificacion se hace siempre, incluso si Revit dijo que fue bien.
        verification = verify_output(output_dir, preset.min_expected_sheets)
        report["pdf_count"] = verification.pdf_count
        problems.extend(verification.problems)

        if preset.combine_pdf and verification.pdf_count:
            combined = output_dir / render_combined_name(
                preset.combined_name, job.preset, job.job_id
            )
            merged, message = combine_pdfs(list_pdfs(output_dir), combined)
            if merged:
                report["combined_pdf"] = combined.name
            else:
                warnings.append(message)

        report["ok"] = not problems
        report["duration_seconds"] = round(time.monotonic() - started, 1)
        report["headline"] = (
            f"{verification.pdf_count} laminas exportadas en "
            f"{report['duration_seconds']}s"
            if report["ok"]
            else (problems[0] if problems else "Fallo desconocido")
        )
        return report

    def finish(self, job: Job, job_dir: Path, report: dict[str, Any]) -> None:
        """Persiste el informe, avisa y archiva la carpeta de trabajo."""
        output_dir = Path(report["output_dir"])
        write_job_report(output_dir, report)
        write_summary(output_dir, report)

        archive = (self.config.done if report["ok"] else self.config.failed)
        archive.mkdir(parents=True, exist_ok=True)
        try:
            (archive / f"{job.job_id}.json").write_text(
                json.dumps(report, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as exc:
            LOGGER.warning("No se pudo archivar el informe: %s", exc)

        shutil.rmtree(job_dir, ignore_errors=True)

        if report["ok"]:
            self.jobs_ok += 1
            LOGGER.info("[%s] %s", job.job_id, report["headline"])
        else:
            self.jobs_failed += 1
            LOGGER.error("[%s] %s", job.job_id, report["headline"])

        self.last_report = {
            "job_id": job.job_id,
            "preset": job.preset,
            "ok": report["ok"],
            "headline": report.get("headline"),
            "pdf_count": report.get("pdf_count", 0),
            "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

        notify = self.config.notify
        should_notify = notify.on_success if report["ok"] else notify.on_failure
        if notify.webhook_url and should_notify:
            notify_webhook(notify.webhook_url, build_card(report), notify.timeout_seconds)

    def handle(self, path: Path) -> None:
        claimed = self.claim(path)
        if claimed is None:
            return
        job, job_dir = claimed
        LOGGER.info("[%s] Orden aceptada: preset '%s'", job.job_id, job.preset)
        try:
            report = self.process(job, job_dir)
        except Exception as exc:  # el bucle nunca puede morir por un trabajo
            LOGGER.exception("[%s] Error inesperado", job.job_id)
            report = {
                "ok": False,
                "job_id": job.job_id,
                "preset": job.preset,
                "requested_by": job.requested_by,
                "output_dir": str(self.config.output / job.job_id),
                "problems": [f"Error inesperado del agente: {exc}"],
                "headline": "Error inesperado del agente",
                "pdf_count": 0,
            }
        self.finish(job, job_dir, report)

    # -- mantenimiento ----------------------------------------------------

    def cleanup(self) -> None:
        """Borra resultados antiguos para no llenar el OneDrive."""
        if not self.config.keep_done_days:
            return
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.config.keep_done_days)
        for root in (self.config.output, self.config.logs):
            if not root.is_dir():
                continue
            for child in root.iterdir():
                try:
                    modified = datetime.fromtimestamp(
                        child.stat().st_mtime, tz=timezone.utc
                    )
                except OSError:
                    continue
                if modified < cutoff:
                    LOGGER.info("Limpiando antiguo: %s", child.name)
                    shutil.rmtree(child, ignore_errors=True) if child.is_dir() else (
                        child.unlink(missing_ok=True)
                    )

    def recover_orphans(self) -> None:
        """Devuelve al inbox los trabajos que quedaron a medias tras un corte."""
        if not self.config.processing.is_dir():
            return
        for job_dir in self.config.processing.iterdir():
            if not job_dir.is_dir():
                continue
            original = job_dir / "orden.original"
            LOGGER.warning(
                "Trabajo interrumpido detectado (%s); se reencola", job_dir.name
            )
            if original.is_file():
                try:
                    original.replace(self.config.inbox / f"reintento-{job_dir.name}.json")
                except OSError:
                    pass
            shutil.rmtree(job_dir, ignore_errors=True)

    # -- bucle ------------------------------------------------------------

    def run_once(self) -> int:
        """Procesa todo lo pendiente. Devuelve cuantas ordenes atendio."""
        pending = self.scan_inbox()
        for path in pending:
            self.handle(path)
        return len(pending)

    def stop(self) -> None:
        self._running = False

    def run_forever(self) -> None:
        self.config.ensure_dirs()
        self.recover_orphans()
        self._running = True
        last_heartbeat = 0.0
        last_cleanup = 0.0

        LOGGER.info("Agente en marcha. Vigilando %s", self.config.inbox)
        LOGGER.info("Presets disponibles: %s", ", ".join(sorted(self.config.presets)))
        self._heartbeat("arrancando")

        while self._running:
            try:
                processed = self.run_once()

                now = time.monotonic()
                if processed or now - last_heartbeat >= self.config.heartbeat_seconds:
                    self._heartbeat()
                    last_heartbeat = now
                if now - last_cleanup >= 6 * 3600:
                    self.cleanup()
                    last_cleanup = now
            except Exception:
                # Un fallo del ciclo (OneDrive desconectado, disco lleno) no
                # puede tumbar el agente: se registra y se reintenta.
                LOGGER.exception("Error en el ciclo de vigilancia; se continua")

            time.sleep(self.config.poll_seconds)

        self._heartbeat("detenido")
        LOGGER.info("Agente detenido")
