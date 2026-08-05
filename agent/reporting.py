"""Como el agente cuenta lo que ha hecho.

Tres canales, en orden de fiabilidad:

1. `status/agent.json` — latido y ultimo trabajo. Se sincroniza a OneDrive, asi
   que desde el movil ves si el agente esta vivo aunque Teams falle.
2. `RESUMEN.md` dentro de la carpeta de salida — legible en el movil.
3. Webhook a Teams (opcional) — comodo, pero es el que mas se rompe, por eso
   nunca es la unica fuente de verdad.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("neub.report")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    """Escribe via fichero temporal para que OneDrive nunca vea algo a medias."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def write_agent_state(path: Path, state: dict[str, Any]) -> None:
    """Actualiza el latido del agente."""
    payload = dict(state)
    payload["updated_utc"] = _now()
    try:
        _atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False))
    except OSError as exc:
        LOGGER.warning("No se pudo escribir el estado del agente: %s", exc)


def write_job_report(output_dir: Path, report: dict[str, Any]) -> None:
    """Deja el informe completo (JSON) junto a los PDFs."""
    try:
        _atomic_write(
            output_dir / "resultado.json",
            json.dumps(report, indent=2, ensure_ascii=False),
        )
    except OSError as exc:
        LOGGER.warning("No se pudo escribir resultado.json: %s", exc)


def render_summary(report: dict[str, Any]) -> str:
    """Resumen en Markdown, pensado para leerse en la pantalla del movil."""
    ok = report.get("ok", False)
    icon = "OK" if ok else "FALLO"
    lines = [
        f"# {icon} — {report.get('preset', '?')}",
        "",
        f"- **Trabajo:** `{report.get('job_id', '?')}`",
        f"- **Pedido por:** {report.get('requested_by', '?')}",
        f"- **Inicio (UTC):** {report.get('started_utc', '?')}",
        f"- **Duracion:** {report.get('duration_seconds', '?')} s",
        f"- **Laminas exportadas:** {report.get('pdf_count', 0)}",
    ]

    if report.get("combined_pdf"):
        lines.append(f"- **PDF unido:** `{report['combined_pdf']}`")
    if report.get("note"):
        lines.append(f"- **Nota:** {report['note']}")

    problems = report.get("problems") or []
    if problems:
        lines += ["", "## Problemas", ""]
        lines += [f"- {problem}" for problem in problems]

    warnings = report.get("warnings") or []
    if warnings:
        lines += ["", "## Avisos", ""]
        lines += [f"- {warning}" for warning in warnings]

    sheets = report.get("sheets") or []
    if sheets:
        lines += ["", "## Laminas", "", "| Lamina | Nombre | Fichero |", "|---|---|---|"]
        for sheet in sheets:
            lines.append(
                f"| {sheet.get('number', '')} | {sheet.get('name', '')} "
                f"| {sheet.get('file', '')} |"
            )

    lines += [
        "",
        "---",
        "",
        "> Este resumen lo genera el agente automaticamente. "
        "Revisa el PDF antes de emitirlo al cliente.",
        "",
    ]
    return "\n".join(lines)


def write_summary(output_dir: Path, report: dict[str, Any]) -> None:
    try:
        _atomic_write(output_dir / "RESUMEN.md", render_summary(report))
    except OSError as exc:
        LOGGER.warning("No se pudo escribir RESUMEN.md: %s", exc)


def build_card(report: dict[str, Any]) -> dict[str, Any]:
    """Payload para el webhook de Teams (flujo de Power Automate).

    Se manda JSON plano en vez de una Adaptive Card completa: el flujo de
    Power Automate es quien decide como pintarlo, y asi el agente no depende
    del formato de tarjeta de turno.
    """
    return {
        "status": "ok" if report.get("ok") else "error",
        "preset": report.get("preset"),
        "jobId": report.get("job_id"),
        "requestedBy": report.get("requested_by"),
        "sheetCount": report.get("pdf_count", 0),
        "durationSeconds": report.get("duration_seconds"),
        "outputFolder": report.get("output_dir"),
        "combinedPdf": report.get("combined_pdf"),
        "problems": report.get("problems") or [],
        "summary": report.get("headline", ""),
    }


def notify_webhook(url: str, payload: dict[str, Any], timeout: int = 20) -> bool:
    """Envia el aviso. Nunca lanza: un webhook caido no invalida la entrega."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if 200 <= response.status < 300:
                return True
            LOGGER.warning("El webhook respondio %s", response.status)
            return False
    except (urllib.error.URLError, OSError, ValueError) as exc:
        LOGGER.warning("No se pudo avisar por webhook: %s", exc)
        return False
