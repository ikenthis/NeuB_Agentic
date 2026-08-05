"""Verificacion y union de los PDF exportados.

La verificacion importa mas que la union: que Revit devuelva codigo 0 no
significa que haya escrito los planos. Un PDF de 0 bytes o un set con menos
laminas de las esperadas es un fallo silencioso, y un fallo silencioso en una
entrega es exactamente lo que no queremos.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

# Cabecera de un PDF valido. No validamos mas a fondo a proposito: solo
# queremos descartar ficheros truncados o vacios.
PDF_MAGIC = b"%PDF-"
MIN_PDF_BYTES = 1024


@dataclass
class Verification:
    ok: bool
    pdf_count: int
    total_bytes: int
    problems: list[str]


def list_pdfs(directory: Path) -> list[Path]:
    """PDFs del directorio, en orden alfabetico (= orden de lamina)."""
    if not directory.is_dir():
        return []
    return sorted(
        (path for path in directory.glob("*.pdf") if path.is_file()),
        key=lambda path: path.name.lower(),
    )


def verify_output(directory: Path, min_expected: int) -> Verification:
    """Comprueba que la exportacion produjo ficheros utilizables."""
    problems: list[str] = []
    pdfs = list_pdfs(directory)

    if not pdfs:
        return Verification(
            ok=False,
            pdf_count=0,
            total_bytes=0,
            problems=[f"No se genero ningun PDF en {directory}"],
        )

    total = 0
    for pdf in pdfs:
        size = pdf.stat().st_size
        total += size
        if size < MIN_PDF_BYTES:
            problems.append(f"'{pdf.name}' pesa {size} bytes: PDF vacio o truncado")
            continue
        try:
            with open(pdf, "rb") as handle:
                if not handle.read(len(PDF_MAGIC)).startswith(PDF_MAGIC):
                    problems.append(f"'{pdf.name}' no tiene cabecera PDF valida")
        except OSError as exc:
            problems.append(f"No se pudo leer '{pdf.name}': {exc}")

    if len(pdfs) < min_expected:
        problems.append(
            f"Se esperaban al menos {min_expected} laminas y solo hay {len(pdfs)}. "
            "Revisa el filtro de seleccion de planos del preset."
        )

    return Verification(
        ok=not problems, pdf_count=len(pdfs), total_bytes=total, problems=problems
    )


def render_combined_name(template: str, preset: str, job_id: str) -> str:
    """Resuelve la plantilla del nombre del PDF unido."""
    today = date.today()
    name = template.format(
        preset=preset,
        job_id=job_id,
        date=today.strftime("%Y%m%d"),
        year=today.strftime("%Y"),
        month=today.strftime("%m"),
        day=today.strftime("%d"),
    )
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def combine_pdfs(pdfs: list[Path], destination: Path) -> tuple[bool, str]:
    """Une los PDFs en uno solo. Devuelve (exito, mensaje).

    Requiere `pypdf`. Si no esta instalado no es un error fatal: los PDFs por
    lamina siguen siendo la entrega valida, asi que se avisa y se sigue.
    """
    if not pdfs:
        return False, "No hay PDFs que unir"

    try:
        from pypdf import PdfWriter
    except ImportError:
        return False, (
            "pypdf no esta instalado, no se genero el PDF unido. "
            "Instalalo con 'pip install pypdf' si lo necesitas."
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    try:
        for pdf in pdfs:
            writer.append(str(pdf))
        with open(destination, "wb") as handle:
            writer.write(handle)
    except Exception as exc:  # pypdf lanza excepciones muy variadas
        return False, f"Fallo al unir los PDFs: {exc}"
    finally:
        writer.close()

    return True, f"PDF unido con {len(pdfs)} laminas: {destination.name}"
