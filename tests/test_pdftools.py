"""Verificacion de la salida.

Que Revit devuelva 0 no significa que haya escrito los planos. Estos tests
cubren los fallos silenciosos, que son los peligrosos en una entrega."""

from __future__ import annotations

from agent.pdftools import (
    combine_pdfs,
    list_pdfs,
    render_combined_name,
    verify_output,
)
from conftest import make_pdf


def test_carpeta_vacia_es_fallo(tmp_path):
    resultado = verify_output(tmp_path, min_expected=1)
    assert resultado.ok is False
    assert resultado.pdf_count == 0
    assert "No se genero ningun PDF" in resultado.problems[0]


def test_carpeta_inexistente_es_fallo(tmp_path):
    assert verify_output(tmp_path / "nada", min_expected=1).ok is False


def test_set_correcto_pasa(tmp_path):
    for numero in ("A101", "A102", "A103"):
        make_pdf(tmp_path / f"{numero}.pdf")
    resultado = verify_output(tmp_path, min_expected=3)
    assert resultado.ok is True
    assert resultado.pdf_count == 3


def test_pdf_vacio_se_detecta(tmp_path):
    make_pdf(tmp_path / "A101.pdf")
    (tmp_path / "A102.pdf").write_bytes(b"")
    resultado = verify_output(tmp_path, min_expected=2)
    assert resultado.ok is False
    assert any("A102" in problema for problema in resultado.problems)


def test_pdf_truncado_se_detecta(tmp_path):
    make_pdf(tmp_path / "A101.pdf")
    (tmp_path / "A102.pdf").write_bytes(b"%PDF-1.7")  # cabecera pero sin cuerpo
    resultado = verify_output(tmp_path, min_expected=2)
    assert resultado.ok is False


def test_fichero_sin_cabecera_pdf_se_detecta(tmp_path):
    (tmp_path / "A101.pdf").write_bytes(b"esto no es un pdf" + b"0" * 4096)
    resultado = verify_output(tmp_path, min_expected=1)
    assert resultado.ok is False
    assert any("cabecera" in problema for problema in resultado.problems)


def test_faltan_laminas_se_detecta(tmp_path):
    """El fallo mas caro: exporta menos planos de los que debia y nadie lo ve."""
    for numero in ("A101", "A102"):
        make_pdf(tmp_path / f"{numero}.pdf")
    resultado = verify_output(tmp_path, min_expected=80)
    assert resultado.ok is False
    assert any("80" in problema for problema in resultado.problems)


def test_los_pdfs_salen_ordenados(tmp_path):
    for numero in ("A103", "A101", "A102"):
        make_pdf(tmp_path / f"{numero}.pdf")
    assert [p.stem for p in list_pdfs(tmp_path)] == ["A101", "A102", "A103"]


def test_plantilla_de_nombre_unido():
    nombre = render_combined_name("{preset}_{date}_ENTREGA.pdf", "entrega", "job-1")
    assert nombre.startswith("entrega_")
    assert nombre.endswith("_ENTREGA.pdf")


def test_se_anade_la_extension_si_falta():
    assert render_combined_name("{preset}", "entrega", "job-1") == "entrega.pdf"


def test_union_real_de_pdfs(tmp_path):
    """Se unen PDFs de verdad con pypdf y se comprueba el numero de paginas."""
    from pypdf import PdfWriter

    origenes = []
    for indice in range(3):
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        destino = tmp_path / f"A10{indice}.pdf"
        with open(destino, "wb") as handle:
            writer.write(handle)
        origenes.append(destino)

    unido = tmp_path / "unido.pdf"
    ok, mensaje = combine_pdfs(origenes, unido)
    assert ok is True, mensaje
    assert unido.is_file()

    from pypdf import PdfReader

    assert len(PdfReader(str(unido)).pages) == 3


def test_unir_sin_ficheros_no_revienta(tmp_path):
    ok, mensaje = combine_pdfs([], tmp_path / "unido.pdf")
    assert ok is False
    assert "No hay PDFs" in mensaje
