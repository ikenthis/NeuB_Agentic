# -*- coding: utf-8 -*-
"""Exportacion de laminas a PDF desde Revit 2022.

Este fichero se ejecuta **dentro de Revit** (via `pyrevit run`), no en el
CPython del agente. Por eso:

* sintaxis compatible con IronPython 2.7 (nada de f-strings ni pathlib),
* toda la entrada llega en un JSON cuya ruta viene en `NEUB_TASK_FILE`,
* toda la salida se escribe en `revit_result.json` junto al de entrada.

Decisiones que importan
-----------------------
**Una lamina por exportacion.** Revit solo respeta un nombre de fichero
concreto cuando `Combine = True`, asi que exportamos lamina a lamina con
`Combine = True` y un unico id de vista. Es mas lento que una llamada masiva,
pero da control total del nombre y, sobre todo, si una lamina falla sabemos
cual y las demas se salvan. En una entrega eso vale mas que los segundos.

**El modelo lo abrimos nosotros.** No se le pasa el .rvt a pyRevit para poder
controlar el desvinculado del central y la configuracion de subproyectos.

**Nada de dialogos.** Un dialogo modal en una ejecucion desatendida cuelga
Revit hasta el timeout del agente, asi que se interceptan y se cierran.
"""

import json
import os
import re
import sys
import traceback

import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from Autodesk.Revit.DB import (  # noqa: E402
    BuiltInParameter,
    ColorDepthType,
    DetachFromCentralOption,
    ElementId,
    FilteredElementCollector,
    ModelPathUtils,
    OpenOptions,
    PDFExportOptions,
    PDFExportQualityType,
    RasterQualityType,
    ViewSheet,
    ViewSheetSet,
    WorksetConfiguration,
    WorksetConfigurationOption,
)
from System.Collections.Generic import List  # noqa: E402

# Caracteres que Windows no admite en un nombre de fichero.
ILLEGAL_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')
TOKEN = re.compile(r"\{([^{}]+)\}")

QUALITY_MAP = {
    "DPI72": "DPI72",
    "DPI150": "DPI150",
    "DPI300": "DPI300",
    "DPI600": "DPI600",
    "DPI1200": "DPI1200",
}
COLOR_MAP = {
    "BlackLine": "BlackLine",
    "GrayScale": "GrayScale",
    "Color": "Color",
}
RASTER_MAP = {
    "Low": "Low",
    "Medium": "Medium",
    "High": "High",
    "Presentation": "Presentation",
}


class Reporter(object):
    """Acumula lo ocurrido para devolverselo al agente."""

    def __init__(self):
        self.sheets = []
        self.warnings = []
        self.errors = []
        self.info = {}

    def warn(self, message):
        self.warnings.append(message)
        _log("AVISO: " + message)

    def error(self, message):
        self.errors.append(message)
        _log("ERROR: " + message)

    def to_dict(self):
        data = dict(self.info)
        data["sheets"] = self.sheets
        data["warnings"] = self.warnings
        data["errors"] = self.errors
        data["exported"] = len([s for s in self.sheets if s.get("ok")])
        data["failed"] = len([s for s in self.sheets if not s.get("ok")])
        return data


def _log(message):
    """Escribe en stdout; el agente lo captura en revit_attemptN.out.log."""
    try:
        sys.stdout.write("[export_sheets] " + str(message) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Nombres de fichero
# ---------------------------------------------------------------------------


def sanitize(value):
    """Convierte cualquier texto en un nombre de fichero valido en Windows."""
    if value is None:
        value = ""
    cleaned = ILLEGAL_CHARS.sub("-", unicode(value) if str is bytes else str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "sin-nombre"


def param_value(element, name):
    """Valor de un parametro como texto, o None si no existe."""
    if element is None:
        return None
    try:
        parameter = element.LookupParameter(name)
    except Exception:
        parameter = None
    if parameter is None:
        return None
    try:
        text = parameter.AsString()
        if text:
            return text
        text = parameter.AsValueString()
        if text:
            return text
        if parameter.StorageType.ToString() == "Integer":
            return str(parameter.AsInteger())
        if parameter.StorageType.ToString() == "Double":
            return str(parameter.AsDouble())
    except Exception:
        return None
    return None


def resolve_token(sheet, doc, token):
    """Resuelve un `{token}` de la plantilla de nombre.

    Orden de busqueda: campos propios de la lamina, luego parametros de la
    lamina, luego informacion del proyecto. Asi `{Project Number}` funciona
    sin que el modelador tenga que saber donde vive cada parametro.
    """
    key = token.strip()
    lowered = key.lower()

    if lowered in ("sheet number", "numero", "numero de plano"):
        return sheet.SheetNumber
    if lowered in ("sheet name", "nombre", "nombre de plano"):
        return sheet.Name
    if lowered in ("current revision", "revision"):
        value = None
        try:
            parameter = sheet.get_Parameter(BuiltInParameter.SHEET_CURRENT_REVISION)
            if parameter is not None:
                value = parameter.AsString()
        except Exception:
            value = None
        return value or ""

    value = param_value(sheet, key)
    if value is not None:
        return value

    try:
        value = param_value(doc.ProjectInformation, key)
    except Exception:
        value = None
    if value is not None:
        return value

    return None


def build_filename(sheet, doc, template, reporter, seen):
    """Aplica la plantilla y garantiza que el nombre es unico."""
    missing = []

    def replace(match):
        token = match.group(1)
        value = resolve_token(sheet, doc, token)
        if value is None:
            missing.append(token)
            return ""
        return str(value)

    name = sanitize(TOKEN.sub(replace, template))

    if missing:
        reporter.warn(
            "Lamina {0}: parametro(s) no encontrado(s) en la plantilla: {1}".format(
                sheet.SheetNumber, ", ".join(sorted(set(missing)))
            )
        )

    # Dos laminas no pueden compartir fichero: la segunda machacaria a la
    # primera y la entrega saldria incompleta sin avisar.
    base = name
    counter = 2
    while name.lower() in seen:
        name = "{0}_{1}".format(base, counter)
        counter += 1
    seen.add(name.lower())
    return name


# ---------------------------------------------------------------------------
# Seleccion de laminas
# ---------------------------------------------------------------------------


def all_sheets(doc):
    collector = FilteredElementCollector(doc).OfClass(ViewSheet)
    sheets = []
    for sheet in collector:
        try:
            if sheet.IsPlaceholder:
                continue
        except Exception:
            pass
        sheets.append(sheet)
    return sheets


def select_sheets(doc, selection, reporter):
    """Devuelve las laminas a exportar segun el modo configurado."""
    mode = selection.get("mode", "all")
    sheets = all_sheets(doc)

    if mode == "all":
        chosen = sheets

    elif mode == "parameter":
        name = selection.get("parameter")
        expected = selection.get("value")
        expected_text = "" if expected is None else str(expected).strip().lower()
        chosen = []
        never_found = True
        for sheet in sheets:
            value = param_value(sheet, name)
            if value is not None:
                never_found = False
            if value is not None and str(value).strip().lower() == expected_text:
                chosen.append(sheet)
        if never_found:
            reporter.error(
                "Ninguna lamina tiene el parametro '{0}'. Comprueba que es un "
                "parametro de proyecto asignado a la categoria Planos.".format(name)
            )

    elif mode == "sheet_set":
        wanted = selection.get("name")
        chosen = []
        found_set = False
        for sheet_set in FilteredElementCollector(doc).OfClass(ViewSheetSet):
            if sheet_set.Name != wanted:
                continue
            found_set = True
            for view in sheet_set.Views:
                if isinstance(view, ViewSheet):
                    chosen.append(view)
        if not found_set:
            reporter.error(
                "No existe el conjunto de planos '{0}' en el modelo.".format(wanted)
            )

    elif mode == "list":
        wanted = set([str(n).strip().lower() for n in selection.get("sheet_numbers", [])])
        by_number = {}
        for sheet in sheets:
            by_number[sheet.SheetNumber.strip().lower()] = sheet
        chosen = []
        for number in selection.get("sheet_numbers", []):
            key = str(number).strip().lower()
            if key in by_number:
                chosen.append(by_number[key])
            else:
                reporter.error("No existe la lamina '{0}' en el modelo.".format(number))

    else:
        reporter.error("Modo de seleccion desconocido: {0}".format(mode))
        chosen = []

    chosen.sort(key=lambda s: s.SheetNumber)
    return chosen


# ---------------------------------------------------------------------------
# Opciones de exportacion
# ---------------------------------------------------------------------------


def _try_set(options, attribute, value, reporter):
    """Asigna una propiedad si existe en esta version de la API.

    Los nombres de las propiedades de `PDFExportOptions` han cambiado entre
    versiones de Revit; fallar por una opcion cosmetica no debe abortar una
    entrega, asi que se avisa y se sigue.
    """
    if not hasattr(options, attribute):
        reporter.warn(
            "La API de Revit no expone 'PDFExportOptions.{0}'; se ignora.".format(
                attribute
            )
        )
        return False
    try:
        setattr(options, attribute, value)
        return True
    except Exception as exc:
        reporter.warn(
            "No se pudo aplicar '{0}' = {1}: {2}".format(attribute, value, exc)
        )
        return False


def _enum(enum_type, name, fallback, reporter, label):
    try:
        return getattr(enum_type, name)
    except AttributeError:
        reporter.warn(
            "Valor '{0}' no valido para {1}; se usa '{2}'.".format(name, label, fallback)
        )
        return getattr(enum_type, fallback)


def build_options(settings, reporter):
    """Construye las `PDFExportOptions` a partir del preset."""
    options = PDFExportOptions()

    quality = QUALITY_MAP.get(str(settings.get("quality", "DPI600")), "DPI600")
    color = COLOR_MAP.get(str(settings.get("color", "Color")), "Color")
    raster = RASTER_MAP.get(str(settings.get("raster_quality", "High")), "High")

    _try_set(
        options,
        "ExportQuality",
        _enum(PDFExportQualityType, quality, "DPI600", reporter, "quality"),
        reporter,
    )
    _try_set(
        options,
        "ColorDepth",
        _enum(ColorDepthType, color, "Color", reporter, "color"),
        reporter,
    )
    _try_set(
        options,
        "RasterQuality",
        _enum(RasterQualityType, raster, "High", reporter, "raster_quality"),
        reporter,
    )

    _try_set(options, "HideCropBoundaries", bool(settings.get("hide_crop_boundaries", True)), reporter)
    _try_set(options, "HideScopeBoxes", bool(settings.get("hide_scope_boxes", True)), reporter)
    _try_set(options, "HideReferencePlane", bool(settings.get("hide_reference_planes", True)), reporter)
    _try_set(
        options,
        "HideUnreferencedViewTags",
        bool(settings.get("hide_unreferenced_view_tags", True)),
        reporter,
    )
    _try_set(options, "MaskCoincidentLines", bool(settings.get("mask_coincident_lines", True)), reporter)
    _try_set(options, "ViewLinksInBlue", bool(settings.get("view_links_in_blue", False)), reporter)
    _try_set(
        options,
        "ReplaceHalftoneWithThinLines",
        bool(settings.get("replace_halftone_with_thin_lines", False)),
        reporter,
    )
    _try_set(options, "AlwaysUseRaster", bool(settings.get("always_use_raster", False)), reporter)
    # StopOnError en False: preferimos exportar 79 de 80 laminas y saber cual
    # falta, antes que quedarnos sin nada.
    _try_set(options, "StopOnError", bool(settings.get("stop_on_error", False)), reporter)

    return options


# ---------------------------------------------------------------------------
# Apertura del modelo
# ---------------------------------------------------------------------------


def open_model(uiapp, task, reporter):
    """Abre el modelo con la configuracion mas segura para lote."""
    path = task["model"]
    app = uiapp.Application
    model_path = ModelPathUtils.ConvertUserVisiblePathToModelPath(path)

    options = OpenOptions()
    if task.get("audit"):
        try:
            options.Audit = True
        except Exception:
            reporter.warn("No se pudo activar la auditoria del modelo.")

    if task.get("detach", True):
        try:
            # Preservamos subproyectos: descartarlos vaciaria las vistas y los
            # planos saldrian en blanco.
            options.DetachFromCentralOption = (
                DetachFromCentralOption.DetachAndPreserveWorksets
            )
        except Exception as exc:
            reporter.warn(
                "El modelo no parece compartido; se abre sin desvincular ({0}).".format(exc)
            )

    try:
        options.SetOpenWorksetsConfiguration(
            WorksetConfiguration(WorksetConfigurationOption.OpenAllWorksets)
        )
    except Exception:
        reporter.warn("No se pudo forzar la apertura de todos los subproyectos.")

    if task.get("background_open"):
        _log("Abriendo en segundo plano: " + path)
        return app.OpenDocumentFile(model_path, options)

    _log("Abriendo en la interfaz: " + path)
    uidoc = uiapp.OpenAndActivateDocument(model_path, options, False)
    return uidoc.Document


def suppress_dialogs(uiapp, reporter):
    """Cierra automaticamente cualquier dialogo modal.

    Sin esto, un unico aviso de vinculo no encontrado deja Revit parado hasta
    que salta el timeout del agente.
    """

    def on_dialog(sender, args):
        try:
            reporter.warn("Dialogo interceptado: {0}".format(args.DialogId))
        except Exception:
            pass
        try:
            args.OverrideResult(1)  # IDOK
        except Exception:
            pass

    def on_failure(sender, args):
        try:
            accessor = args.GetFailuresAccessor()
            accessor.DeleteAllWarnings()
        except Exception:
            pass

    try:
        uiapp.DialogBoxShowing += on_dialog
    except Exception as exc:
        reporter.warn("No se pudo instalar el supresor de dialogos: {0}".format(exc))
    try:
        uiapp.Application.FailuresProcessing += on_failure
    except Exception as exc:
        reporter.warn("No se pudo instalar el gestor de fallos: {0}".format(exc))

    return on_dialog, on_failure


# ---------------------------------------------------------------------------
# Exportacion
# ---------------------------------------------------------------------------


def export(doc, sheets, output_dir, template, options, reporter):
    """Exporta lamina a lamina, registrando cada resultado."""
    if not os.path.isdir(output_dir):
        os.makedirs(output_dir)

    seen = set()
    for index, sheet in enumerate(sheets, start=1):
        filename = build_filename(sheet, doc, template, reporter, seen)
        record = {
            "number": sheet.SheetNumber,
            "name": sheet.Name,
            "file": filename + ".pdf",
            "ok": False,
        }

        try:
            # Combine=True con un solo id es lo unico que hace que Revit
            # respete el nombre de fichero que le damos.
            options.Combine = True
            options.FileName = filename

            ids = List[ElementId]()
            ids.Add(sheet.Id)

            _log("[{0}/{1}] {2} -> {3}.pdf".format(index, len(sheets), sheet.SheetNumber, filename))
            doc.Export(output_dir, ids, options)

            target = os.path.join(output_dir, filename + ".pdf")
            if os.path.isfile(target) and os.path.getsize(target) > 0:
                record["ok"] = True
                record["bytes"] = os.path.getsize(target)
            else:
                record["error"] = "Revit no reporto error pero el PDF no existe o esta vacio"
                reporter.error(
                    "Lamina {0}: {1}".format(sheet.SheetNumber, record["error"])
                )
        except Exception as exc:
            record["error"] = str(exc)
            reporter.error("Lamina {0} fallo: {1}".format(sheet.SheetNumber, exc))

        reporter.sheets.append(record)

    return reporter


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------


def load_task():
    path = os.environ.get("NEUB_TASK_FILE")
    if not path:
        raise RuntimeError(
            "Falta la variable de entorno NEUB_TASK_FILE. Este script lo lanza "
            "el agente, no se ejecuta a mano."
        )
    handle = open(path, "r")
    try:
        return json.loads(handle.read()), path
    finally:
        handle.close()


def write_result(task, reporter):
    target = task.get("result_file")
    if not target:
        return
    payload = json.dumps(reporter.to_dict(), indent=2)
    handle = open(target, "w")
    try:
        handle.write(payload)
    finally:
        handle.close()
    _log("Informe escrito en " + target)


def main():
    reporter = Reporter()
    task = None
    doc = None
    uiapp = None
    handlers = None

    try:
        task, task_path = load_task()
        reporter.info["task_file"] = task_path
        reporter.info["job_id"] = task.get("job_id")
        reporter.info["model"] = task.get("model")

        uiapp = __revit__  # noqa: F821  (lo inyecta pyRevit)
        handlers = suppress_dialogs(uiapp, reporter)

        doc = open_model(uiapp, task, reporter)
        if doc is None:
            raise RuntimeError("Revit no devolvio documento al abrir el modelo")

        sheets = select_sheets(doc, task.get("sheet_selection", {"mode": "all"}), reporter)
        reporter.info["selected"] = len(sheets)
        _log("Laminas seleccionadas: {0}".format(len(sheets)))

        if not sheets:
            reporter.error(
                "La seleccion no devolvio ninguna lamina; no hay nada que exportar."
            )
        else:
            options = build_options(task.get("export", {}), reporter)
            export(
                doc,
                sheets,
                task["output_dir"],
                task.get("naming_template", "{Sheet Number} - {Sheet Name}"),
                options,
                reporter,
            )

    except Exception as exc:
        reporter.error("Fallo general: {0}".format(exc))
        reporter.info["traceback"] = traceback.format_exc()
        _log(traceback.format_exc())

    finally:
        if doc is not None:
            try:
                doc.Close(False)
            except Exception as exc:
                reporter.warn("No se pudo cerrar el documento: {0}".format(exc))
        if uiapp is not None and handlers is not None:
            try:
                uiapp.DialogBoxShowing -= handlers[0]
                uiapp.Application.FailuresProcessing -= handlers[1]
            except Exception:
                pass
        if task is not None:
            try:
                write_result(task, reporter)
            except Exception as exc:
                _log("No se pudo escribir el informe: {0}".format(exc))

    # Codigo de salida distinto de 0 si algo fallo: el agente lo usa para
    # decidir si reintenta.
    return 1 if reporter.errors else 0


if __name__ == "__main__":
    sys.exit(main())
