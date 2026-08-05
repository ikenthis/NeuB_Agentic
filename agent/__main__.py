"""Punto de entrada del agente.

    python -m agent --config config/config.json            # bucle continuo
    python -m agent --config config/config.json --once     # una pasada
    python -m agent --config config/config.json --check    # solo validar
    python -m agent --config config/config.json --submit entrega   # encolar
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import Config, ConfigError, load_config
from .locking import LockBusy, SingleInstanceLock
from .runner import revit_is_running
from .watcher import REVIT_SCRIPT, Watcher


def setup_logging(config: Config, verbose: bool) -> None:
    """Log a consola y a fichero rotado dentro de la carpeta vigilada."""
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    try:
        config.logs.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            config.logs / "agente.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as exc:
        root.warning("No se pudo abrir el log en fichero: %s", exc)


def cmd_check(config: Config) -> int:
    """Diagnostico previo: contesta '¿esto va a funcionar esta noche?'."""
    print("Comprobacion de la instalacion")
    print("=" * 60)
    problems: list[str] = []

    print(f"Carpeta vigilada : {config.watch_root}")
    if config.watch_root.is_dir():
        print("  [ok] existe")
    else:
        problems.append(f"La carpeta vigilada no existe: {config.watch_root}")
        print("  [FALLO] no existe")

    config.ensure_dirs()
    print(f"Subcarpetas      : {', '.join(p.name for p in config.all_dirs())}")

    print(f"Script de Revit  : {REVIT_SCRIPT}")
    print("  [ok] encontrado" if REVIT_SCRIPT.is_file() else "  [FALLO] no encontrado")
    if not REVIT_SCRIPT.is_file():
        problems.append(f"Falta el script de Revit: {REVIT_SCRIPT}")

    print(f"Runner           : {config.revit.runner} (Revit {config.revit.version})")
    print(f"Timeout          : {config.revit.timeout_seconds}s, "
          f"{config.revit.attempts} intento(s)")
    print(f"Revit abierto    : {'SI (bloquearia la ejecucion)' if revit_is_running() else 'no'}")

    print(f"\nPresets ({len(config.presets)}):")
    for name, preset in sorted(config.presets.items()):
        exists = Path(preset.model).is_file()
        mark = "ok " if exists else "FALLO"
        print(f"  [{mark}] {name}")
        print(f"          modelo    : {preset.model}")
        print(f"          seleccion : {preset.sheet_selection}")
        print(f"          nombre    : {preset.naming_template}")
        if not exists:
            problems.append(f"Preset '{name}': no se encuentra el modelo {preset.model}")

    print(f"\nWebhook Teams    : {'configurado' if config.notify.webhook_url else 'sin configurar'}")

    try:
        import pypdf  # noqa: F401

        print("pypdf            : instalado (se generara el PDF unido)")
    except ImportError:
        print("pypdf            : NO instalado (no habra PDF unido; los PDF por lamina si)")

    print("=" * 60)
    if problems:
        print(f"\n{len(problems)} problema(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nTodo listo.")
    return 0


def cmd_submit(config: Config, preset: str, note: str) -> int:
    """Encola una orden desde el propio PC (util para probar sin el movil)."""
    if preset not in config.presets:
        print(f"El preset '{preset}' no existe. Disponibles: {', '.join(sorted(config.presets))}")
        return 1
    config.ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = config.inbox / f"{stamp}-{preset}.json"
    target.write_text(
        json.dumps(
            {"preset": preset, "requested_by": "cli-local", "note": note},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Orden encolada: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent",
        description="Agente de exportacion remota de planos de Revit a PDF",
    )
    parser.add_argument("--config", required=True, help="Ruta al config.json")
    parser.add_argument("--once", action="store_true", help="Una pasada y salir")
    parser.add_argument("--check", action="store_true", help="Validar la instalacion y salir")
    parser.add_argument("--submit", metavar="PRESET", help="Encolar una orden y salir")
    parser.add_argument("--note", default="", help="Nota para --submit")
    parser.add_argument("-v", "--verbose", action="store_true", help="Log detallado")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuracion invalida: {exc}", file=sys.stderr)
        return 2

    if args.check:
        return cmd_check(config)
    if args.submit:
        return cmd_submit(config, args.submit, args.note)

    setup_logging(config, args.verbose)
    logger = logging.getLogger("neub")

    try:
        with SingleInstanceLock():
            watcher = Watcher(config)

            def shutdown(signum, _frame):
                logger.info("Senal %s recibida: parando tras el ciclo actual", signum)
                watcher.stop()

            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    signal.signal(sig, shutdown)
                except (ValueError, OSError):
                    pass

            if args.once:
                config.ensure_dirs()
                watcher.recover_orphans()
                processed = watcher.run_once()
                logger.info("Ordenes procesadas: %s", processed)
                return 0

            watcher.run_forever()
    except LockBusy as exc:
        print(f"{exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
