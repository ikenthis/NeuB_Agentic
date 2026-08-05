"""Pruebas de extremo a extremo del ciclo completo, con Revit simulado.

Revit no se puede ejecutar en CI, asi que se sustituye `run_revit` por un
doble que escribe los mismos ficheros que escribiria el script real. Todo lo
demas (reserva de la orden, verificacion, informes, archivado) es codigo de
produccion sin tocar.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent import watcher as watcher_module
from agent.jobs import Job
from agent.runner import RunResult
from agent.watcher import Watcher
from conftest import make_pdf


def fake_run(sheets=3, ok=True, message="Revit termino correctamente", vacio=False):
    """Fabrica un doble de `run_revit` que simula una ejecucion de Revit."""

    def _run(config, script_path, task_file, log_dir, on_event=None):
        task = json.loads(Path(task_file).read_text(encoding="utf-8"))
        salida = Path(task["output_dir"])
        salida.mkdir(parents=True, exist_ok=True)

        registros = []
        for indice in range(sheets):
            numero = "A{0}".format(101 + indice)
            nombre = "{0} - Planta {1}.pdf".format(numero, indice)
            if vacio:
                (salida / nombre).write_bytes(b"")
            else:
                make_pdf(salida / nombre)
            registros.append(
                {"number": numero, "name": "Planta {0}".format(indice), "file": nombre, "ok": True}
            )

        Path(task["result_file"]).write_text(
            json.dumps(
                {
                    "sheets": registros,
                    "warnings": [],
                    "errors": [] if ok else ["Fallo simulado dentro de Revit"],
                    "selected": sheets,
                }
            ),
            encoding="utf-8",
        )

        return RunResult(
            ok=ok,
            returncode=0 if ok else 1,
            timed_out=False,
            attempts=1,
            duration_seconds=12.0,
            command="fake",
            stdout_path=None,
            stderr_path=None,
            message=message,
        )

    return _run


@pytest.fixture
def agente(config, monkeypatch):
    """Vigilante con Revit simulado y script fingido en disco."""
    script = config.watch_root / "export_sheets.py"
    script.write_text("# script simulado", encoding="utf-8")
    monkeypatch.setattr(watcher_module, "run_revit", fake_run())
    return Watcher(config, script_path=script)


def encolar(config, nombre="entrega.txt", contenido=""):
    ruta = config.inbox / nombre
    ruta.write_text(contenido, encoding="utf-8")
    return ruta


# --- Camino feliz --------------------------------------------------------


def test_ciclo_completo_correcto(agente, config):
    encolar(config)
    assert agente.run_once() == 1

    assert list(config.inbox.iterdir()) == []
    assert list(config.processing.iterdir()) == []

    archivados = list(config.done.glob("*.json"))
    assert len(archivados) == 1

    informe = json.loads(archivados[0].read_text(encoding="utf-8"))
    assert informe["ok"] is True
    assert informe["pdf_count"] == 3
    assert informe["preset"] == "entrega"
    assert agente.jobs_ok == 1


def test_se_escriben_los_pdfs_y_el_resumen(agente, config):
    encolar(config)
    agente.run_once()

    carpetas = list(config.output.iterdir())
    assert len(carpetas) == 1
    salida = carpetas[0]

    assert len(list(salida.glob("*.pdf"))) == 3
    assert (salida / "resultado.json").is_file()

    resumen = (salida / "RESUMEN.md").read_text(encoding="utf-8")
    assert "OK" in resumen
    assert "A101" in resumen
    assert "Revisa el PDF antes de emitirlo" in resumen


def test_la_orden_json_transporta_quien_la_pidio(agente, config):
    encolar(
        config,
        "orden.json",
        json.dumps({"preset": "entrega", "requested_by": "sergio", "note": "urgente"}),
    )
    agente.run_once()
    informe = json.loads(next(config.done.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["requested_by"] == "sergio"
    assert informe["note"] == "urgente"


def test_el_latido_registra_el_estado(agente, config):
    encolar(config)
    agente.run_once()
    agente._heartbeat()

    estado = json.loads(config.state_file.read_text(encoding="utf-8"))
    assert estado["jobs_ok"] == 1
    assert estado["last_job"]["ok"] is True
    assert "entrega" in estado["presets"]


# --- Fallos --------------------------------------------------------------


def test_preset_inexistente_va_a_failed(agente, config):
    encolar(config, "inventado.txt")
    agente.run_once()

    assert list(config.inbox.iterdir()) == []
    motivos = list(config.failed.glob("*.motivo.txt"))
    assert len(motivos) == 1
    assert "inventado" in motivos[0].read_text(encoding="utf-8")
    assert agente.jobs_failed == 1


def test_modelo_inexistente_no_lanza_revit(config, monkeypatch):
    """Fallar en 2 segundos en vez de esperar el timeout de hora y media."""
    Path(config.presets["entrega"].model).unlink()
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")

    llamadas = []
    monkeypatch.setattr(
        watcher_module,
        "run_revit",
        lambda *a, **k: llamadas.append(1) or fake_run()(*a, **k),
    )
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    assert llamadas == []
    informe = json.loads(next(config.failed.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is False
    assert any("No se encuentra el modelo" in p for p in informe["problems"])


def test_revit_falla_y_se_archiva_en_failed(config, monkeypatch):
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")
    monkeypatch.setattr(
        watcher_module, "run_revit", fake_run(ok=False, message="Timeout de Revit")
    )
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    informe = json.loads(next(config.failed.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is False
    assert any("Timeout de Revit" in p for p in informe["problems"])


def test_pdfs_vacios_se_detectan_aunque_revit_diga_que_todo_fue_bien(config, monkeypatch):
    """El fallo silencioso: codigo de salida 0 pero ficheros inservibles."""
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")
    monkeypatch.setattr(watcher_module, "run_revit", fake_run(ok=True, vacio=True))
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    informe = json.loads(next(config.failed.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is False
    assert any("vacio o truncado" in p for p in informe["problems"])


def test_faltan_laminas_respecto_al_minimo(config, monkeypatch):
    config.presets["entrega"].__dict__  # frozen dataclass: se reconstruye abajo
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")
    monkeypatch.setattr(watcher_module, "run_revit", fake_run(sheets=2))

    from dataclasses import replace

    config.presets["entrega"] = replace(config.presets["entrega"], min_expected_sheets=80)
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    informe = json.loads(next(config.failed.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is False
    assert any("80" in p for p in informe["problems"])


def test_una_excepcion_inesperada_no_tumba_el_agente(config, monkeypatch):
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")

    def explota(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(watcher_module, "run_revit", explota)
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()  # no debe propagar

    informe = json.loads(next(config.failed.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is False
    assert any("boom" in p for p in informe["problems"])
    assert list(config.processing.iterdir()) == []


# --- Robustez del inbox --------------------------------------------------


def test_los_ficheros_de_sincronizacion_se_ignoran(agente, config):
    encolar(config, "~temporal.json")
    encolar(config, "orden.tmp")
    assert agente.run_once() == 0
    assert agente.jobs_ok == 0
    assert agente.jobs_failed == 0


def test_varias_ordenes_se_procesan_todas(agente, config):
    encolar(config, "entrega.txt")
    encolar(config, "entrega2.json", json.dumps({"preset": "entrega"}))
    assert agente.run_once() == 2
    assert agente.jobs_ok == 2
    assert len(list(config.output.iterdir())) == 2


def test_los_trabajos_interrumpidos_se_reencolan(agente, config):
    """Corte de luz a media exportacion: al arrancar, la orden vuelve."""
    huerfano = config.processing / "20260101-000000-entrega-abc123"
    huerfano.mkdir(parents=True)
    (huerfano / "orden.original").write_text(
        json.dumps({"preset": "entrega"}), encoding="utf-8"
    )

    agente.recover_orphans()

    assert list(config.processing.iterdir()) == []
    assert len(list(config.inbox.iterdir())) == 1

    agente.run_once()
    assert agente.jobs_ok == 1


def test_la_misma_orden_no_se_procesa_dos_veces(agente, config):
    """El fichero se saca del inbox al reservarlo, antes de exportar nada."""
    ruta = encolar(config)
    reservado = agente.claim(ruta)
    assert reservado is not None
    assert not ruta.exists()
    assert agente.run_once() == 0


def test_los_nombres_de_lamina_con_acentos_sobreviven(config, monkeypatch):
    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")

    def acentos(config_, script_, task_file, log_dir, on_event=None):
        task = json.loads(Path(task_file).read_text(encoding="utf-8"))
        salida = Path(task["output_dir"])
        salida.mkdir(parents=True, exist_ok=True)
        make_pdf(salida / "A101 - Distribución Sótano.pdf")
        Path(task["result_file"]).write_text(
            json.dumps(
                {
                    "sheets": [
                        {
                            "number": "A101",
                            "name": "Distribución Sótano",
                            "file": "A101 - Distribución Sótano.pdf",
                            "ok": True,
                        }
                    ],
                    "warnings": [],
                    "errors": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return RunResult(True, 0, False, 1, 1.0, "fake", None, None, "ok")

    monkeypatch.setattr(watcher_module, "run_revit", acentos)
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    informe = json.loads(next(config.done.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is True
    assert informe["sheets"][0]["name"] == "Distribución Sótano"


# --- Union de PDFs -------------------------------------------------------


def test_el_pdf_unido_se_genera_cuando_se_pide(config, monkeypatch):
    from dataclasses import replace

    script = config.watch_root / "export_sheets.py"
    script.write_text("#", encoding="utf-8")
    config.presets["entrega"] = replace(
        config.presets["entrega"], combine_pdf=True, combined_name="{preset}_{date}.pdf"
    )

    def con_pdfs_reales(config_, script_, task_file, log_dir, on_event=None):
        from pypdf import PdfWriter

        task = json.loads(Path(task_file).read_text(encoding="utf-8"))
        salida = Path(task["output_dir"])
        salida.mkdir(parents=True, exist_ok=True)
        for indice in range(3):
            writer = PdfWriter()
            writer.add_blank_page(width=595, height=842)
            # Relleno para superar el minimo de bytes de la verificacion: una
            # lamina real con cajetin pesa cientos de KB, una pagina en blanco
            # de pypdf no llega a 500 bytes.
            writer.add_metadata({"/Comentario": "x" * 2000})
            with open(salida / "A10{0}.pdf".format(indice), "wb") as handle:
                writer.write(handle)
        Path(task["result_file"]).write_text(
            json.dumps({"sheets": [], "warnings": [], "errors": []}), encoding="utf-8"
        )
        return RunResult(True, 0, False, 1, 1.0, "fake", None, None, "ok")

    monkeypatch.setattr(watcher_module, "run_revit", con_pdfs_reales)
    agente = Watcher(config, script_path=script)

    encolar(config)
    agente.run_once()

    informe = json.loads(next(config.done.glob("*.json")).read_text(encoding="utf-8"))
    assert informe["ok"] is True
    assert informe["combined_pdf"].startswith("entrega_")

    unido = Path(informe["output_dir"]) / informe["combined_pdf"]
    from pypdf import PdfReader

    assert len(PdfReader(str(unido)).pages) == 3
