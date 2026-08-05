"""Las ordenes llegan desde el movil y desde Power Automate, en formatos
distintos y a veces a medio sincronizar. Aqui se comprueba que ninguna de esas
formas rompe el agente."""

from __future__ import annotations

import pytest

from agent.jobs import (
    JobError,
    StabilityTracker,
    is_ignorable,
    new_job_id,
    parse_job_file,
    slugify,
)

PRESETS = {"entrega", "revision-rapida"}


def test_orden_json_completa(tmp_path):
    path = tmp_path / "orden.json"
    path.write_text(
        '{"preset": "entrega", "requested_by": "sergio", "note": "set completo"}',
        encoding="utf-8",
    )
    job = parse_job_file(path, PRESETS)
    assert job.preset == "entrega"
    assert job.requested_by == "sergio"
    assert job.note == "set completo"


def test_orden_por_nombre_de_fichero(tmp_path):
    """El caso 'duplico un fichero en la app de OneDrive y lo renombro'."""
    path = tmp_path / "entrega.txt"
    path.write_text("", encoding="utf-8")
    job = parse_job_file(path, PRESETS)
    assert job.preset == "entrega"
    assert job.requested_by == "desconocido"


def test_el_json_manda_sobre_el_nombre(tmp_path):
    path = tmp_path / "entrega.json"
    path.write_text('{"preset": "revision-rapida"}', encoding="utf-8")
    assert parse_job_file(path, PRESETS).preset == "revision-rapida"


def test_bom_de_windows_no_rompe_el_json(tmp_path):
    """Power Automate y el Bloc de notas escriben UTF-8 con BOM."""
    path = tmp_path / "orden.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"preset": "entrega"}')
    assert parse_job_file(path, PRESETS).preset == "entrega"


def test_preset_inexistente_da_error_con_las_opciones(tmp_path):
    path = tmp_path / "inventado.txt"
    path.write_text("", encoding="utf-8")
    with pytest.raises(JobError) as excinfo:
        parse_job_file(path, PRESETS)
    assert "inventado" in str(excinfo.value)
    assert "entrega" in str(excinfo.value)


def test_json_roto_da_error(tmp_path):
    path = tmp_path / "entrega.json"
    path.write_text('{"preset": "entrega"', encoding="utf-8")
    with pytest.raises(JobError, match="JSON invalido"):
        parse_job_file(path, PRESETS)


def test_binario_ilegible_cae_al_nombre(tmp_path):
    """Un fichero binario no debe tumbar nada: vale el nombre."""
    path = tmp_path / "entrega.dat"
    path.write_bytes(b"\x00\x01\x02\xff\xfe")
    assert parse_job_file(path, PRESETS).preset == "entrega"


def test_campos_extra_se_conservan(tmp_path):
    path = tmp_path / "orden.json"
    path.write_text('{"preset": "entrega", "urgencia": "alta"}', encoding="utf-8")
    assert parse_job_file(path, PRESETS).extra == {"urgencia": "alta"}


@pytest.mark.parametrize(
    "nombre",
    ["~temporal.json", ".oculto.json", "_borrador.json", "orden.tmp", "algo.crdownload"],
)
def test_ruido_de_sincronizacion_se_ignora(tmp_path, nombre):
    assert is_ignorable(tmp_path / nombre)


def test_orden_normal_no_se_ignora(tmp_path):
    assert not is_ignorable(tmp_path / "entrega.json")


def test_slugify_quita_acentos_y_simbolos():
    assert slugify("Revisión Rápida / Fase 2") == "revision_rapida_fase_2"


def test_los_ids_son_unicos_y_ordenables():
    ids = [new_job_id("entrega") for _ in range(50)]
    assert len(set(ids)) == 50
    assert sorted(ids) == sorted(ids, key=str)


# --- Estabilidad de ficheros --------------------------------------------


def test_un_fichero_recien_creado_no_esta_estable(tmp_path):
    tracker = StabilityTracker(required_checks=2)
    path = tmp_path / "orden.json"
    path.write_text("{}", encoding="utf-8")
    assert tracker.is_stable(path) is False


def test_se_estabiliza_tras_las_comprobaciones_requeridas(tmp_path):
    tracker = StabilityTracker(required_checks=2)
    path = tmp_path / "orden.json"
    path.write_text("{}", encoding="utf-8")
    assert tracker.is_stable(path) is False
    assert tracker.is_stable(path) is True


def test_si_el_fichero_crece_el_contador_se_reinicia(tmp_path):
    """Justo el caso de OneDrive escribiendo el fichero por partes."""
    tracker = StabilityTracker(required_checks=2)
    path = tmp_path / "orden.json"
    path.write_text("{}", encoding="utf-8")
    tracker.is_stable(path)

    path.write_text('{"preset": "entrega", "note": "mas contenido"}', encoding="utf-8")
    assert tracker.is_stable(path) is False
    assert tracker.is_stable(path) is True


def test_un_fichero_que_desaparece_no_esta_estable(tmp_path):
    tracker = StabilityTracker(required_checks=1)
    path = tmp_path / "fantasma.json"
    assert tracker.is_stable(path) is False


def test_prune_olvida_lo_que_ya_no_esta(tmp_path):
    tracker = StabilityTracker(required_checks=2)
    path = tmp_path / "orden.json"
    path.write_text("{}", encoding="utf-8")
    tracker.is_stable(path)
    tracker.prune(set())
    # Tras olvidarlo, vuelve a necesitar dos comprobaciones.
    assert tracker.is_stable(path) is False
