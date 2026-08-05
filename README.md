# NeuB Agentic — exportación remota de planos de Revit

Dispara la exportación a PDF de un set de planos de Revit 2022 **desde el
móvil**, con el PC de la oficina encendido, sin VPN, sin abrir puertos y sin
depender de que IT te apruebe infraestructura nueva.

```
   Móvil (Teams / OneDrive)          PC de oficina (siempre encendido)
   ─────────────────────────         ────────────────────────────────
   "exportar entrega"
        │
        ▼
   Power Automate ─────► carpeta sincronizada ◄──── el agente sondea
                          inbox/                     cada 20 s
                                                          │
                                                          ▼
                                                    pyRevit → Revit 2022
                                                          │
                          output/ ◄───────────────── PDFs + RESUMEN.md
        ▲                    │
        └────────────────────┘
        se sincronizan solos al móvil
```

## Por qué está diseñado así

**El PC no escucha, sondea.** Un equipo de oficina no puede recibir conexiones
entrantes sin abrir agujeros en la red corporativa. En vez de eso el agente
vigila una carpeta sincronizada de OneDrive/SharePoint. Eso desacopla el
disparador del ejecutor: da igual que la orden la ponga Teams, la app de
OneDrive del móvil o una regla de Outlook.

**Todo se verifica dos veces.** Que Revit devuelva código 0 no significa que
haya escrito los planos. El agente comprueba después que cada PDF existe, tiene
cabecera válida, no está truncado y que el número de láminas cuadra con lo
esperado. Un fallo silencioso en una entrega es lo peor que puede pasar.

**Revit se va a colgar alguna vez.** Está asumido: timeout duro, muerte del
árbol de procesos completo, reintentos, y supresión de diálogos modales dentro
de Revit.

**Generar ≠ emitir.** El agente produce el paquete. Emitirlo al cliente sigue
siendo una decisión humana, con el `RESUMEN.md` delante.

## Puesta en marcha

### 1. En el PC de la oficina

```powershell
git clone <este-repo> C:\Herramientas\NeuB_Agentic
cd C:\Herramientas\NeuB_Agentic
pip install -r requirements.txt

copy config\config.example.json config\config.json
notepad config\config.json          # rutas, modelo, filtro de láminas

python -m agent --config config\config.json --check
```

`--check` responde a la única pregunta que importa antes de irte a casa:
*¿esto va a funcionar esta noche?* Valida rutas, modelo, presets, y avisa si
Revit está abierto.

Necesitas además **pyRevit** instalado (tiene instalación por usuario, sin
permisos de administrador) para disponer del comando `pyrevit`.

### 2. Prueba local, sin móvil

```powershell
python -m agent --config config\config.json --submit entrega
python -m agent --config config\config.json --once -v
```

### 3. Dejarlo permanente

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-agent-task.ps1 `
    -RepoPath "C:\Herramientas\NeuB_Agentic" `
    -ConfigPath "C:\Herramientas\NeuB_Agentic\config\config.json"
```

**Imprescindible además**, y es donde falla todo el mundo:

- Inicio de sesión automático (`netplwiz`). Revit **no** funciona con la
  opción "ejecutar aunque el usuario no haya iniciado sesión": necesita
  escritorio interactivo.
- Suspensión desactivada en Opciones de energía.
- Si entras por RDP, **no cierres sesión**: desconecta con `tscon` o Revit
  pierde el contexto gráfico y las exportaciones fallan.

### 4. El disparador desde el móvil

**Opción A — Teams (la buena).** Flujo de Power Automate de tres pasos:

1. Disparador: *Cuando se publica un mensaje nuevo en un canal* (o un botón de
   tarjeta adaptable).
2. Condición: el texto contiene `exportar`.
3. Acción: *Crear archivo* en OneDrive/SharePoint, en la carpeta `inbox/`, con
   nombre `orden.json` y contenido:

```json
{ "preset": "entrega", "requested_by": "quien lo pide", "note": "desde Teams" }
```

**Opción B — sin Power Automate.** Desde la app de OneDrive del móvil, duplica
un fichero vacío en `inbox/` y renómbralo `entrega.txt`. El nombre del fichero
es el nombre del preset. Funciona igual y no depende de licencias.

Ten siempre la opción B disponible: es la vía de escape cuando el flujo falla.

### 5. Aviso de vuelta (opcional)

En `notify.webhook_url` pon la URL de un flujo de Power Automate con el
disparador *"Cuando se recibe una solicitud de webhook de Teams"*.

> Los *Office 365 connectors* clásicos de Teams (los webhooks entrantes de toda
> la vida) están retirados. Usa **Workflows / Power Automate**, no la
> documentación antigua de connectors.

## Configuración

Todo vive en `config/config.json`. Lo esencial:

| Clave | Qué hace |
|---|---|
| `watch_root` | Carpeta sincronizada que se vigila |
| `poll_seconds` | Cada cuánto se mira el inbox |
| `stable_checks` | Sondeos con tamaño idéntico antes de aceptar un fichero (evita leer órdenes a medio sincronizar) |
| `revit.timeout_seconds` | Corte duro por intento. 5400 = 1 h 30 |
| `revit.attempts` | Reintentos ante cuelgue o error |
| `revit.abort_if_revit_running` | No arranca si ya hay un Revit abierto |
| `revit.background_open` | Ver la advertencia de más abajo |

### Presets

Un preset es un perfil de exportación. Lo importante es `sheet_selection`:

```jsonc
// Por parámetro de lámina — la forma recomendada
{ "mode": "parameter", "parameter": "Estado_Emision", "value": "Para entrega" }

// Por conjunto de planos guardado en el modelo
{ "mode": "sheet_set", "name": "REVISION INTERNA" }

// Por lista explícita
{ "mode": "list", "sheet_numbers": ["A101", "A102"] }

// Todas las láminas que no sean marcador de posición
{ "mode": "all" }
```

**Usa `parameter`.** Un parámetro de proyecto en la categoría Planos es la
única fuente de verdad de qué entra en la entrega, se ve en el listado de
planos y lo controlas desde Revit sin tocar la configuración del agente.

`naming_template` acepta cualquier parámetro entre llaves; busca primero en la
lámina y luego en la información del proyecto:

```
"{Project Number}-{Sheet Number}-{Sheet Name}-Rev{Current Revision}"
```

Si dos láminas generan el mismo nombre, la segunda recibe un sufijo `_2` y
queda registrado como aviso: nunca se machaca un PDF en silencio.

## Qué te encuentras en la carpeta

```
inbox/             órdenes pendientes
processing/        trabajo en curso (se vacía solo)
output/<id>/       PDFs + RESUMEN.md + resultado.json
done/<id>.json     informe de trabajos correctos
failed/<id>.json   informe de trabajos fallidos + motivo
logs/              salida de Revit y log rotado del agente
status/agent.json  latido: desde el móvil ves si el agente está vivo
```

`RESUMEN.md` está pensado para leerse en la pantalla del móvil: cuántas
láminas, cuáles, cuánto tardó y qué falló.

## Advertencia importante antes de confiarle la entrega

`revit.background_open` está en `false` a propósito. Abrir el modelo en segundo
plano (`OpenDocumentFile`) es más rápido, pero el exportador PDF de Revit tiene
raíces en el motor de impresión y **no está garantizado que funcione sin
interfaz**. Por defecto se abre el modelo en la UI, que es lo fiable.

**Haz una prueba real con tu modelo antes de depender de esto para la entrega.**
Es lo primero que deberías validar, no lo último. Si en tu equipo el modo
segundo plano funciona, ponlo a `true` y ganarás bastante tiempo.

## Desarrollo

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

71 tests, sin Revit: `run_revit` se sustituye por un doble que escribe los
mismos ficheros que el script real, así que todo el resto del ciclo (reserva de
la orden, verificación, informes, archivado, recuperación tras corte) es código
de producción sin tocar.

`revit/export_sheets.py` no se puede probar aquí: se ejecuta dentro de Revit con
IronPython 2.7. Por eso está escrito a la defensiva —cada propiedad de
`PDFExportOptions` se asigna con comprobación previa y degrada a aviso— y por
eso deja siempre `revit_result.json` con el detalle lámina a lámina.

## Estructura

```
agent/
  config.py      carga y validación (falla al arrancar, no a las 3 AM)
  jobs.py        formatos de orden + detección de ficheros a medio sincronizar
  locking.py     instancia única, con reclamación de cerrojos huérfanos
  runner.py      lanzamiento de Revit: timeout, kill del árbol, reintentos
  pdftools.py    verificación de la salida y unión de PDFs
  reporting.py   latido, RESUMEN.md, webhook
  watcher.py     bucle principal
revit/
  export_sheets.py   corre dentro de Revit (IronPython 2.7)
scripts/
  install-agent-task.ps1
```
