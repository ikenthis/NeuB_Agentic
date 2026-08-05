"""Dos agentes lanzando Revit a la vez corrompen el modelo. El cerrojo no es
una optimizacion, es correccion."""

from __future__ import annotations

import json
import os

import pytest

from agent.locking import LockBusy, SingleInstanceLock


def test_se_toma_y_se_suelta(tmp_path):
    ruta = tmp_path / "agente.lock"
    cerrojo = SingleInstanceLock(ruta)
    cerrojo.acquire()
    assert ruta.exists()
    cerrojo.release()
    assert not ruta.exists()


def test_funciona_como_context_manager(tmp_path):
    ruta = tmp_path / "agente.lock"
    with SingleInstanceLock(ruta):
        assert ruta.exists()
    assert not ruta.exists()


def test_el_cerrojo_guarda_el_pid(tmp_path):
    ruta = tmp_path / "agente.lock"
    with SingleInstanceLock(ruta):
        assert json.loads(ruta.read_text())["pid"] == os.getpid()


def test_un_segundo_agente_vivo_es_rechazado(tmp_path):
    ruta = tmp_path / "agente.lock"
    primero = SingleInstanceLock(ruta)
    primero.acquire()
    try:
        # PID 1 existe siempre y no es este proceso.
        ruta.write_text(json.dumps({"pid": 1, "since": "2026-01-01T00:00:00+00:00"}))
        with pytest.raises(LockBusy, match="Ya hay un agente"):
            SingleInstanceLock(ruta).acquire()
    finally:
        primero.release()


def test_un_cerrojo_huerfano_se_reclama(tmp_path):
    """Si el PC se apago de golpe, el cerrojo queda pero su proceso no."""
    ruta = tmp_path / "agente.lock"
    ruta.write_text(json.dumps({"pid": 999999, "since": "2026-01-01T00:00:00+00:00"}))
    cerrojo = SingleInstanceLock(ruta)
    cerrojo.acquire()  # no debe lanzar
    assert json.loads(ruta.read_text())["pid"] == os.getpid()
    cerrojo.release()


def test_un_cerrojo_corrupto_se_reclama(tmp_path):
    ruta = tmp_path / "agente.lock"
    ruta.write_text("basura no json")
    cerrojo = SingleInstanceLock(ruta)
    cerrojo.acquire()
    assert json.loads(ruta.read_text())["pid"] == os.getpid()
    cerrojo.release()


def test_reentrante_para_el_mismo_proceso(tmp_path):
    ruta = tmp_path / "agente.lock"
    primero = SingleInstanceLock(ruta)
    primero.acquire()
    SingleInstanceLock(ruta).acquire()  # mismo PID: no debe lanzar
    primero.release()


def test_release_sin_acquire_no_borra_nada(tmp_path):
    ruta = tmp_path / "agente.lock"
    ruta.write_text(json.dumps({"pid": 1, "since": "x"}))
    SingleInstanceLock(ruta).release()
    assert ruta.exists()
