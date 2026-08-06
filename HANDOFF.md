# Seraphin — documento de traspaso

> Este fichero existe para que una sesión nueva pueda arrancar **en frío** sin
> perder nada de lo razonado. Léelo entero antes de tocar código.

---

## 1. El problema

Sergio es BIM modeller en una compañía de ingeniería. Tiene que entregar un
conjunto de planos **dentro de un mes**. Los planos ya están revisados, con
metadatos y cajetín listos: **solo falta exportarlos a PDF**.

Quiere poder **disparar esa exportación de forma remota desde el móvil**, por
Teams o por un flujo automatizado.

Datos confirmados por él:

- Revit **2022**.
- Su **ordenador estará encendido**; se cuenta con ello.
- **Tiene pyRevit instalado.**
- Los planos ya están listos, no hay trabajo de modelado pendiente.

## 2. Restricciones duras (no negociables, condicionan todo)

1. **Revit no es headless.** Necesita Windows, licencia y una **sesión
   interactiva con escritorio**. No existe un "servidor Revit".
2. Por lo anterior, la tarea programada **no puede** usar "ejecutar aunque el
   usuario no haya iniciado sesión". Hace falta autologon y sesión viva.
3. Si se entra por RDP y se cierra sesión, Revit **pierde el contexto gráfico**
   y las exportaciones fallan. Hay que desconectar con `tscon`.
4. **El PC de oficina no puede recibir conexiones entrantes.** Nada de abrir
   puertos ni VPN.
5. Plazo de un mes: descartado todo lo que requiera desarrollo largo
   (p. ej. Design Automation for Revit en APS).

## 3. Arquitectura elegida y por qué

```
Móvil (Teams / OneDrive)  →  carpeta sincronizada  ←  el PC sondea cada 20 s
                                 inbox/                      ↓
                                                       Revit 2022
                                                             ↓
                              output/  ←──────────  PDFs + RESUMEN.md
                                 ↓
                        se sincroniza solo al móvil
```

**El PC sondea, no escucha.** Es lo que hace innecesarios los puertos, la VPN y
la aprobación de IT. El agente vigila una carpeta de OneDrive/SharePoint.

**El disparador está desacoplado del ejecutor.** El agente solo sabe de
"ficheros que aparecen en una carpeta". Quién los pone es intercambiable:
Teams vía Power Automate, la app de OneDrive del móvil, o una regla de Outlook.
Esto es deliberado: **siempre hay vía de escape** si el flujo de Power Automate
falla o si no hay licencia. Se aceptan dos formatos de orden:

- JSON: `{"preset": "entrega", "requested_by": "sergio"}`
- Nombre de fichero: `entrega.txt` → preset `entrega` (para hacerlo a mano
  desde el móvil duplicando un fichero vacío).

**Generar ≠ emitir.** El agente produce el paquete; emitirlo al cliente sigue
siendo decisión humana. No se automatiza el envío al cliente: nadie revisa 80
láminas en la pantalla de un móvil.

**Se verifica la salida al margen de lo que diga Revit.** Código de salida 0 no
prueba que los planos existan. Un fallo silencioso (exportar 78 de 80) es el
peor escenario posible en una entrega.

## 4. Qué está construido

```
agent/
  config.py      carga y validación; falla al arrancar, no a las 3 AM
  jobs.py        formatos de orden + detección de ficheros a medio sincronizar
  locking.py     instancia única, con reclamación de cerrojos huérfanos
  runner.py      lanzamiento de Revit: timeout, kill del árbol, reintentos
  pdftools.py    verificación de la salida y unión de PDFs
  reporting.py   latido, RESUMEN.md, webhook
  watcher.py     bucle principal
revit/
  export_sheets.py   corre DENTRO de Revit (IronPython 2.7, vía pyRevit)
scripts/
  install-agent-task.ps1
config/config.example.json
tests/            71 tests
```

### Decisiones concretas y su motivo

| Decisión | Motivo |
|---|---|
| Exportar **una lámina por llamada** (`Combine=True` + un solo id de vista) | Es lo único que hace que Revit respete un nombre de fichero exacto. Y si una lámina falla, sabes cuál y las otras 79 se salvan. |
| El **script abre el modelo**, no pyRevit | Para controlar el desvinculado del central y la configuración de subproyectos. |
| Abrir **desvinculado, preservando subproyectos** | Descartarlos vaciaría las vistas y los planos saldrían en blanco. Además nunca se escribe en el central: solo lectura. |
| **Supresión de diálogos** dentro de Revit | Un solo diálogo modal cuelga Revit hasta el timeout. |
| **Timeout duro + matar el árbol de procesos** | `kill()` a secas no basta: Revit deja hijos que bloquean el modelo. |
| **Verificación independiente** (cabecera PDF, tamaño, nº de láminas) | Detecta el fallo silencioso. Umbral de 1 KB por PDF: una lámina real con cajetín nunca baja de ahí. |
| **Cerrojo de instancia única** con reclamación de huérfanos | Dos Revit a la vez corrompen el modelo; y un apagón deja el cerrojo puesto. |
| **Estabilidad de fichero** antes de aceptar una orden | OneDrive escribe por partes; sin esto se leen órdenes a medias. |
| Cada propiedad de `PDFExportOptions` se asigna **con comprobación previa** | Esos nombres han cambiado entre versiones de Revit; una opción cosmética no debe abortar una entrega. |
| Nombres duplicados → sufijo `_2` + aviso | Nunca machacar un PDF en silencio. |

### Estado de verificación — importante

- **71 tests pasan.** Cubren el ciclo completo con Revit sustituido por un
  doble que escribe los mismos ficheros que el script real. Todo lo demás
  (reserva de la orden, verificación, informes, archivado, recuperación tras
  corte) es código de producción sin tocar.
- **`--check`, `--submit` y `--once` probados de verdad** en Linux.
- **NADA se ha probado contra Revit.** No había Revit en el entorno. Es la
  primera validación pendiente y no debe dejarse para el final.

## 5. Trabajo pendiente — el add-in DLL

**Última petición de Sergio:** prefiere un **DLL propio** en vez de depender de
pyRevit, con la condición de que **instalarlo en Revit 2022 no pida contraseña
de administrador**.

Se puede cumplir por completo. Esto es lo ya resuelto:

### Instalación sin administrador

- Add-in por usuario: copiar `.addin` + `.dll` a
  **`%APPDATA%\Autodesk\Revit\Addins\2022\`** → **no pide administrador**.
- (La ruta `C:\ProgramData\Autodesk\Revit\Addins\2022\` sí lo pediría. No usarla.)

### Compilación sin administrador

- Windows **ya trae un compilador de C#**:
  `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`.
  No hay que instalar Visual Studio ni el SDK de .NET. Cero admin.
- **Limita la sintaxis a C# 5**: nada de interpolación de cadenas (`$"..."`),
  ni `?.`, ni miembros con cuerpo de expresión, ni `nameof`.
- Referencias: `RevitAPI.dll` y `RevitAPIUI.dll` de la carpeta de instalación de
  Revit 2022, más `System.Web.Extensions.dll` para `JavaScriptSerializer`
  (permite leer y escribir JSON sin dependencias externas).
- Objetivo: .NET Framework 4.8 (el que usa Revit 2022).

### Cómo se ejecuta desatendido

- `IExternalApplication.OnStartup` **no sirve** para abrir documentos: Revit aún
  no está listo. Hay que suscribirse a
  `ControlledApplication.ApplicationInitialized`.
- Dentro del evento: `UIApplication uiapp = new UIApplication(sender as Application);`
- El agente lanza **`Revit.exe` directamente** (sin pyRevit) con la variable de
  entorno `NEUB_TASK_FILE` apuntando al fichero de tarea.

### GUARDA CRÍTICA — no olvidar

El add-in **solo debe actuar si `NEUB_TASK_FILE` está definida y el fichero
existe**. Si no, debe retornar inmediatamente sin hacer nada.

Sin esta guarda, cada vez que Sergio abriese Revit para trabajar el add-in
lanzaría una exportación y cerraría Revit. Sería un fallo grave.

### Dos fricciones conocidas de la primera vez

1. **Diálogo de add-in sin firmar.** Revit muestra "Security - Unsigned Add-in".
   Es modal → mortal en desatendido. Solución: **el primer arranque hay que
   hacerlo a mano y elegir "Siempre cargar"**. Queda guardado en HKCU (registro
   del usuario, sin admin) y ya no vuelve a aparecer.
2. **Mark of the Web.** Si el DLL se descarga de internet, Windows lo marca y
   Revit lo rechaza. Hay que hacer `Unblock-File` sobre él.

### Salida del proceso

- No hay API limpia para cerrar Revit. El patrón habitual en herramientas de
  lote es: escribir el informe **primero** y después matar el proceso.
- Como se abre desvinculado y nunca se guarda, matar es seguro.
- **Consecuencia: el código de salida deja de ser fiable con este runner.**

### Cambios necesarios en el agente (aún no hechos)

1. `config.py`: nuevo `revit.runner = "addin"`, con un campo `executable`
   (ruta a `Revit.exe`). Validar que existe en `--check`.
2. `runner.py`, `build_command`: para `"addin"` el comando es simplemente
   `[executable]`, sin argumentos. El add-in lo lee todo de `NEUB_TASK_FILE`.
3. `runner.py`, **importante**: `revit_result.json` pasa a ser **la fuente de
   verdad**, por encima del código de salida.
   - Borrar el `revit_result.json` anterior **antes de cada intento** (si no, un
     informe rancio se toma por bueno).
   - Después de cada intento, si el informe existe y dice `errors == []` y
     `exported > 0`, considerar éxito **aunque el código de salida sea distinto
     de 0**. Sin esto, el agente reintentaría una exportación que ya salió bien.
   - Este cambio mejora también el runner de pyRevit, no solo el del add-in.
4. Portar la lógica de `revit/export_sheets.py` a C#. Las llamadas a la API de
   Revit son idénticas, así que el trabajo está acotado: selección de láminas
   (`all` / `parameter` / `sheet_set` / `list`), plantilla de nombre,
   `PDFExportOptions`, exportación lámina a lámina, informe JSON.

Se sugirió esta estructura: `revit-addin/NeuBExport.cs`, `NeuBExport.addin`,
`build.ps1` (que localice `csc.exe` y los DLL de Revit, compile y despliegue a
`%APPDATA%`).

**Conservar `revit/export_sheets.py`**: Sergio tiene pyRevit, así que sirve como
camino alternativo y como referencia de la lógica al portarla.

## 6. Riesgos abiertos

1. **`background_open` está en `false` a propósito.** Abrir el modelo en segundo
   plano (`OpenDocumentFile`) es más rápido, pero el exportador PDF de Revit
   tiene raíces en el motor de impresión y **no está garantizado que funcione
   sin interfaz**. Hay que probarlo con el modelo real. Si funciona, ponerlo a
   `true` y se gana bastante tiempo.
2. **El autologon es probablemente la mayor pega de IT**, más que el add-in. Una
   máquina que arranca ya autenticada y sin bloquear es una preocupación de
   seguridad legítima. Argumento a favor: el agente **solo lee** el modelo
   (apertura desvinculada), nunca escribe en el central, y no expone red
   entrante.
3. **Los *Office 365 connectors* de Teams están retirados.** El aviso de vuelta
   va por un flujo de Power Automate con disparador de webhook. No seguir la
   documentación antigua de connectors.
4. **Nada probado contra Revit todavía.** Es la validación número uno.

## 7. Preparación del modelo (lo que más importa)

La automatización es la parte fácil. Lo que la hace o la rompe:

- Un **parámetro de proyecto en la categoría Planos** (p. ej. `Estado_Emision`)
  como única fuente de verdad de qué se exporta. Es el modo `parameter` del
  preset. Se ve en el listado de planos y se controla desde Revit sin tocar la
  configuración del agente.
- **Nomenclatura construida por parámetros**, no a mano:
  `{Project Number}-{Sheet Number}-{Sheet Name}-Rev{Current Revision}`.
- Revisiones y cajetín bien montados: el script los lee.

Sergio dice que esto ya está hecho. Conviene confirmarlo con una ejecución real
antes de darlo por bueno.

## 8. Orden de trabajo recomendado

1. **Probar el camino de pyRevit contra el modelo real.** Ya está escrito y él
   tiene pyRevit. Es la forma más rápida de validar que la exportación PDF
   funciona y de resolver el punto abierto de `background_open`. **No saltarse
   este paso**: valida toda la lógica de dominio antes de reescribirla en C#.
2. Construir el add-in DLL con los cambios del apartado 5.
3. Aplicar los cambios del agente (fuente de verdad = informe, runner `addin`).
4. Dejarlo permanente con la tarea programada.
5. Montar el flujo de Teams al final. Es lo menos crítico: la opción B (dejar un
   fichero desde la app de OneDrive) ya funciona sin él.

## 9. Preguntas sin responder

- ¿Cuántas láminas tiene la entrega? Determina si el timeout de 5400 s es
  suficiente. Con el modelo real conviene medir una exportación y ajustar.
- ¿El modelo es compartido (central) o unipersonal? El código soporta ambos,
  pero no se ha confirmado cuál es.
- ¿La entrega final sale por ACC, correo, o una plataforma tipo Aconex/Procore?
  Quedó sin responder y afecta a la última milla, no a la exportación.
- ¿La empresa tiene Power Automate premium? Solo afecta a la comodidad del
  disparador desde Teams, no al funcionamiento.

---

## Cómo arrancar la sesión nueva

```bash
cd Seraphin
pip install -r requirements-dev.txt
python -m pytest -q          # deben pasar 71
```

Y para el agente:

```powershell
copy config\config.example.json config\config.json
notepad config\config.json
python -m agent --config config\config.json --check
```

El `README.md` tiene la puesta en marcha completa, la configuración de presets
y el detalle del flujo de Power Automate.
