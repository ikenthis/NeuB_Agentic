"""La configuracion es la primera linea de defensa: un error aqui debe salir
al arrancar, no a las 3 de la madrugada en mitad de una exportacion."""

from __future__ import annotations

import pytest

from agent.config import ConfigError, load_config, parse_config
from conftest import base_config_dict


def test_config_valida_se_carga(config_file):
    config = load_config(config_file)
    assert "entrega" in config.presets
    assert config.revit.version == "2022"
    assert config.inbox.name == "inbox"


def test_watch_root_es_obligatorio():
    with pytest.raises(ConfigError, match="watch_root"):
        parse_config({"presets": {}})


def test_hace_falta_al_menos_un_preset(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"] = {}
    with pytest.raises(ConfigError, match="al menos un preset"):
        parse_config(data)


def test_preset_sin_modelo_falla(tmp_path):
    data = base_config_dict(tmp_path)
    del data["presets"]["entrega"]["model"]
    with pytest.raises(ConfigError, match="model"):
        parse_config(data)


def test_modo_de_seleccion_desconocido_falla(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"]["entrega"]["sheet_selection"] = {"mode": "telepatia"}
    with pytest.raises(ConfigError, match="sheet_selection.mode"):
        parse_config(data)


def test_modo_parameter_exige_nombre_de_parametro(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"]["entrega"]["sheet_selection"] = {"mode": "parameter", "value": "x"}
    with pytest.raises(ConfigError, match="'parameter'"):
        parse_config(data)


def test_modo_list_exige_numeros(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"]["entrega"]["sheet_selection"] = {"mode": "list", "sheet_numbers": []}
    with pytest.raises(ConfigError, match="sheet_numbers"):
        parse_config(data)


def test_plantilla_de_nombre_sin_parametros_falla(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"]["entrega"]["naming_template"] = "plano"
    with pytest.raises(ConfigError, match="naming_template"):
        parse_config(data)


def test_runner_custom_exige_comando(tmp_path):
    data = base_config_dict(tmp_path)
    data["revit"]["runner"] = "custom"
    with pytest.raises(ConfigError, match="command_template"):
        parse_config(data)


def test_webhook_debe_ser_https(tmp_path):
    data = base_config_dict(tmp_path)
    data["notify"] = {"webhook_url": "http://inseguro.example"}
    with pytest.raises(ConfigError, match="https"):
        parse_config(data)


def test_los_valores_por_defecto_se_rellenan(tmp_path):
    """Un preset minimo debe heredar todos los defaults sin quejarse."""
    data = base_config_dict(tmp_path)
    data["presets"]["minimo"] = {"model": str(tmp_path / "otro.rvt")}
    config = parse_config(data)
    preset = config.presets["minimo"]
    assert preset.sheet_selection == {"mode": "all"}
    assert preset.export["quality"] == "DPI600"
    assert preset.detach is True


def test_los_valores_del_usuario_ganan_a_los_defaults(tmp_path):
    data = base_config_dict(tmp_path)
    data["presets"]["entrega"]["export"] = {"quality": "DPI150"}
    config = parse_config(data)
    preset = config.presets["entrega"]
    assert preset.export["quality"] == "DPI150"
    # Y las claves no mencionadas siguen ahi.
    assert preset.export["hide_crop_boundaries"] is True


def test_fichero_inexistente(tmp_path):
    with pytest.raises(ConfigError, match="No existe"):
        load_config(tmp_path / "no_existe.json")


def test_json_malformado(tmp_path):
    path = tmp_path / "roto.json"
    path.write_text("{esto no es json", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON invalido"):
        load_config(path)
