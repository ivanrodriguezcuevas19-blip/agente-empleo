# Agente de búsqueda de empleo — guía de uso

Cada día busca ofertas en Indeed y LinkedIn (opcional; en España también Glassdoor) según tu perfil, le pide a Gemini (la IA de
Google, gratis) que puntúe cuánto encaja cada una con tu CV y te deja un resumen ordenado por prioridad, con
borradores de carta para las mejores. Funciona para México, USA y España.

**Solo Mac.** Tiempo de instalación: unos 10 minutos.

## 1. Lo que necesitas

- Las **herramientas de línea de comandos** de Apple (traen `git`). Abre la app Terminal y escribe
  `xcode-select --install`; acepta y espera a que termine (si dice que ya están instaladas, perfecto).
- **Python 3.11 o superior**. Compruébalo con `python3 --version`. Si sale una versión menor (el Mac trae la 3.9),
  instálalo desde <https://www.python.org/downloads/> y **abre una ventana nueva de Terminal** antes de seguir.
- Una **clave gratuita de Gemini**: entra con tu cuenta de Google en <https://aistudio.google.com/apikey> y pulsa
  «Create API key». No la compartas con nadie.
- Tu **CV** en `.pdf`, `.md` o `.txt`.

Tus datos (`.env`, `perfil.yaml`, tu CV, `results/`) se guardan dentro de la carpeta del agente, pero git los ignora:
nunca se suben a GitHub ni se pierden al actualizar.

## 2. Instalación

1. En la Terminal, descarga el agente en tu carpeta personal:

   ```bash
   cd ~
   git clone https://github.com/ivanrodriguezcuevas19-blip/agente-empleo.git
   cd agente-empleo
   ```

2. Lanza el asistente:

   ```bash
   python3 setup.py
   ```

3. El asistente te hace preguntas; entre corchetes sale la respuesta por defecto (`[S/n]` = Enter es «sí»,
   `[s/N]` = Enter es «no»). En orden:
   - crea un entorno aislado (`.venv`) y pregunta si instala lo necesario: pulsa Enter (necesita internet y tarda
     unos minutos);
   - te pide la clave de Gemini (no se ve al pegarla) y la guarda en `.env`;
   - te pide tu nombre y la ruta de tu CV (puedes arrastrar el archivo a la Terminal). Crea `cv_para_gemini.md`
     **sin tu nombre, email, teléfono ni enlaces** y se detiene: ábrelo, borra lo que no quieras enviar a Google
     (dirección, empresa actual…) y pulsa Enter. Solo ese archivo de tu CV se envía a Gemini;
   - te pide un contacto para las cartas (p. ej. `email · teléfono`). Es opcional: si lo dejas vacío, las cartas
     llevarán `[CONTACTO]` para que lo rellenes tú;
   - para cada búsqueda: prácticas o empleo, país, ciudades, puesto, salario mínimo y deseado **al mes** y horas
     máximas (Enter = sin límite). Después propone variantes del puesto (sinónimos, en inglés…); si no te
     convencen, responde `n` y las vuelve a proponer (o edítalas luego en `perfil.yaml`);
   - pregunta si buscas también en LinkedIn (lee el aviso del apartado 7) y crea `perfil.yaml`;
   - al final pregunta si comprueba que todo funciona: pulsa Enter. Si todas las líneas salen con ✅, ya está listo.
     Si alguna sale con ❌, el mensaje dice qué falta (mira también el apartado 6).

## 3. Uso diario

Desde la carpeta del agente:

| Qué quieres | Comando |
|---|---|
| Buscar ofertas ahora | `.venv/bin/python run.py` |
| Comprobar que todo funciona | `.venv/bin/python run.py --check` |
| Gastar menos cuota de Gemini | `.venv/bin/python run.py --max-evals 15` |
| Buscar sin LinkedIn | `.venv/bin/python run.py --no-linkedin` |
| Barrido de los últimos 30 días (de vez en cuando) | `.venv/bin/python run.py --sweep` |
| Que se ejecute solo cada día | `.venv/bin/python run.py --programar` |
| Quitar la ejecución diaria | `.venv/bin/python run.py --desprogramar` |

Una búsqueda tarda de 2 a 10 minutos (hace pausas a propósito para no saturar las webs). Si termina bien, se abre
el resumen.

**Ejecución diaria (`--programar`)**: pide confirmación (escribe `s` y Enter). Después se lanza sola una vez al
día, a partir de las 9:00, con el Mac encendido y tu sesión iniciada; si a esa hora estaba apagado o dormido, se
ejecuta al encenderlo o despertarlo. Si lo activas después de las 9:00, la búsqueda de hoy empieza en ese momento.
En modo automático, desde las 22:00 no abre el resumen (queda en `results/`). Si algo falla, mira
`results/launchd.log`. **Si mueves la carpeta**, ejecuta `--desprogramar` antes y `--programar` desde la nueva
ubicación.

## 4. Dónde están los resultados

Todo queda en la carpeta `results/` (puedes borrar lo que tiene dentro, pero no la carpeta: la usa la ejecución
diaria):

- `latest_digest.md`: el resumen del día, con una tabla ordenada por prioridad, el motivo por el que encaja cada
  oferta, lo que te falta y el enlace para aplicar.
- `ofertas_AAAA-MM-DD.csv`: las ofertas del día en una hoja de cálculo (se abre con Numbers o Excel). Si lo
  ejecutas varias veces el mismo día, el CSV junta todas las ejecuciones; el resumen solo muestra la última.
- `cartas/`: borradores de carta de presentación para las mejores ofertas. **Revísalos antes de enviarlos.**

Cada oferta se revisa una sola vez: las que ya salieron **y también las descartadas** (senior, mal encaje, jornada,
zona…) no vuelven a salir, aunque cambies después `perfil.yaml`. Las que no se pudieron evaluar hoy (por la cuota)
quedan en cola para el día siguiente.

## 5. Ajustar tu búsqueda (`perfil.yaml`)

Ábrelo con cualquier editor de texto (TextEdit en modo texto sin formato o VS Code). Lo más útil:

```yaml
busquedas:
  - id: mx-backend
    tipo: empleo                 # empleo, practicas o ambos
    pais: mx                     # mx, us o es
    ciudades: ["Ciudad de México", "Remoto"]
    puestos: ["backend developer", "desarrollador python"]
    excluir: ["senior", "lead"]  # títulos que no quieres ver
    salario_minimo: null         # al mes, en la moneda del país (MXN, USD, EUR). No descarta ofertas:
                                 # avisa si pagan menos y cuenta para ordenar por prioridad
fuentes: auto                    # cámbialo por {linkedin: false} para no usar LinkedIn (sin repetir «fuentes:»)
cartas: {activar: true, prioridad_minima: 60, max_por_ejecucion: 2}
```

Hay un ejemplo completo y comentado en `perfil.ejemplo.yaml`. Después de cambiar algo, ejecuta
`.venv/bin/python run.py --check`: te dirá si hay algún error en el perfil. También puedes volver a lanzar
`python3 setup.py` para rehacerlo (antes guarda una copia del perfil actual).

## 6. Problemas frecuentes

| Mensaje | Qué hacer |
|---|---|
| `Necesitas Python 3.11 o superior` | Instala Python desde python.org (paso 1) y repite `python3 setup.py`. |
| `Falta la dependencia …` / `no estás usando el Python del entorno virtual` | Usa `.venv/bin/python run.py`, no `python run.py`. Si sigue, repite `python3 setup.py` y responde `s` cuando pregunte si instala las dependencias. |
| `Gemini: clave no válida` (en `--check`) o `No se pudo evaluar ninguna oferta` | Crea otra clave en AI Studio, repite `python3 setup.py` y responde `s` a «¿La cambias?». |
| `Gemini: cuota agotada` o muchos avisos `503` | Es el límite gratuito de Google. Espera a mañana o usa `--max-evals 15`. Las ofertas pendientes no se pierden. |
| `LinkedIn 429` en el resumen | LinkedIn te ha frenado un rato. Es normal: esas ofertas salen sin descripción o se reintentan otro día. Si pasa siempre, desactívalo con `fuentes: {linkedin: false}`. |
| No sale ninguna oferta | Prueba puestos más generales o en inglés, añade ciudades o «Remoto», y revisa `excluir`. |

## 7. Privacidad

- Tu clave (`.env`), tu perfil, tu CV y tus resultados **se quedan en tu Mac**.
- A Gemini le llegan `cv_para_gemini.md` (sin datos de contacto), el texto de las ofertas, tus preferencias de
  búsqueda (puestos, ciudades, salarios, horas) y la plantilla de carta sin tu nombre ni contacto. Con la clave
  gratuita, Google puede usar lo que se le envía para mejorar sus modelos: no pongas en esos archivos nada que no
  quieras compartir.
- LinkedIn prohíbe en sus condiciones las búsquedas automáticas. El agente busca poco y con pausas, pero el riesgo
  (un bloqueo temporal o, raramente, de la cuenta) es tuyo. Puedes desactivarlo en `perfil.yaml`.

## 8. Actualizar

Cuando haya una versión nueva:

```bash
cd ~/agente-empleo
git pull --ff-only
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py --check
```

Para que `git pull` no choque, no edites los archivos del agente: solo los tuyos (`perfil.yaml`, `.env`). Si quieres
otra plantilla de carta, copia `plantillas/carta.md` a `mi_carta.md`, edita la copia y añade a `perfil.yaml`
la línea `cartas: {plantilla: mi_carta.md}` (si ya tienes una línea `cartas:`, pon `plantilla: mi_carta.md` dentro).
Si `git pull` falla porque cambiaste algún archivo del agente, `git checkout -- .` deshace esos cambios (tus datos
—perfil, `.env`, CV, resultados— no se tocan) y después repite `git pull --ff-only`.
