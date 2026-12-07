"""Asistente para instalar y configurar el agente. Uso: python3 setup.py

Fase 1 (solo biblioteca estándar, con cualquier Python): comprueba la versión, crea .venv, instala requirements.txt
y se relanza con el Python del .venv. Fase 2 (`--continuar`): clave de Gemini, CV sin datos personales, búsquedas
y perfil.yaml. Nunca sobrescribe .env, perfil.yaml ni cv_para_gemini.md sin preguntar, y antes guarda una copia.
"""
from __future__ import annotations

import datetime as dt
import getpass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent
PREVIA_CV = 1500   # caracteres del CV anonimizado que se enseñan en pantalla
RESUMEN_CV = 3000  # caracteres del CV que van en el prompt de variaciones

Preguntar = Callable[[str], str]


def _si(preguntar: Preguntar, texto: str, defecto: bool) -> bool:
    r = preguntar(f"{texto} [{'S/n' if defecto else 's/N'}]: ").strip().lower()
    return defecto if not r else r.startswith(("s", "y"))


def _copia(ruta: Path) -> None:
    """Copia `ruta` a `ruta.bak_AAAAMMDD` (o `_2`, `_3`… si ya hay copia de hoy) antes de reemplazarla."""
    if not ruta.exists():
        return
    base = f"{ruta.name}.bak_{dt.date.today():%Y%m%d}"
    destino, n = ruta.with_name(base), 2
    while destino.exists():
        destino, n = ruta.with_name(f"{base}_{n}"), n + 1
    shutil.copy2(ruta, destino)   # copy2 conserva los permisos (0600 en .env)
    print(f"  Copia de seguridad: {destino.name}")


# ---------------- Fase 1: Python, .venv y dependencias ----------------
def fase1(base: Path = BASE_DIR) -> int:
    if sys.version_info < (3, 11):
        print(f"Necesitas Python 3.11 o superior (tienes {sys.version.split()[0]}). Descárgalo en "
              "https://www.python.org/downloads/ y vuelve a ejecutar: python3 setup.py")
        return 1
    venv = base / ".venv"
    py = venv / "bin" / "python"
    nuevo = not py.exists()
    if nuevo:
        print("Creando el entorno virtual (.venv)...")
        if subprocess.run([sys.executable, "-m", "venv", str(venv)]).returncode:
            print("No pude crear .venv. En Linux puede faltar el paquete python3-venv.")
            return 1
    # si una instalación anterior falló, .venv existe pero sin dependencias: entonces Enter también instala
    faltan = nuevo or subprocess.run([str(py), "-c", "import jobspy, google.genai, yaml, dotenv"],
                                     capture_output=True).returncode != 0
    if _si(input, "¿Instalo ahora las dependencias (requirements.txt)? Necesita internet y tarda unos minutos", faltan):
        if subprocess.run([str(py), "-m", "pip", "install", "-r", str(base / "requirements.txt")]).returncode:
            print("Falló la instalación de dependencias: revisa la conexión y vuelve a ejecutar python3 setup.py.")
            return 1
    return subprocess.run([str(py), str(base / "setup.py"), "--continuar"]).returncode


# ---------------- Fase 2: configuración ----------------
def _texto(preguntar: Preguntar, prompt: str) -> str:
    while not (r := preguntar(prompt).strip()):
        print("  Hace falta una respuesta.")
    return r


def _opcion(preguntar: Preguntar, prompt: str, opciones: dict[str, str], defecto: str) -> str:
    while True:
        r = preguntar(prompt).strip().lower() or defecto
        if r in opciones:
            return opciones[r]
        print(f"  Responde {', '.join(opciones)}.")


def _numero(preguntar: Preguntar, prompt: str) -> int | None:
    # shortcut: se quedan solo los dígitos ("15,000", "$15.000" → 15000); un "1500.50" saldría mal, raro en sueldos
    while True:
        r = preguntar(prompt).strip()
        if not r:
            return None
        if digitos := re.sub(r"\D", "", r):
            return int(digitos)
        print("  Escribe solo el número, o Enter para dejarlo en blanco.")


def _ruta(texto: str) -> Path:
    """Ruta escrita o arrastrada a la terminal, sin comillas ni escapes."""
    texto = texto.strip()
    return Path(re.sub(r"\\(.)", r"\1", texto.strip("'\""))).expanduser()   # macOS: Mi\ CV\ \(2026\).pdf


def _clave_nueva(preguntar_secreto: Preguntar) -> str:
    print("Crea tu clave gratis en https://aistudio.google.com/apikey (botón «Create API key»).")
    while True:
        clave = preguntar_secreto("Pega tu clave de Gemini (no se verá al escribir) y pulsa Enter: ").strip()
        if clave and not re.search(r"\s", clave):
            return clave
        print("  La clave está vacía o tiene espacios: cópiala de nuevo.")


def _cv(preguntar: Preguntar, carpeta: Path, nombre: str) -> str | None:
    """Genera cv_para_gemini.md si hace falta. Devuelve la ruta del CV original (None si no se pidió)."""
    from jobagent.asistente import anonimizar_cv, extraer_texto_cv

    destino = carpeta / "cv_para_gemini.md"
    if destino.exists() and not _si(preguntar, "Ya tienes cv_para_gemini.md. ¿Lo genero de nuevo desde tu CV?", False):
        return None
    while True:
        ruta = _ruta(_texto(preguntar, "Ruta de tu CV (.md, .txt o .pdf; puedes arrastrar el archivo aquí): "))
        try:
            texto = extraer_texto_cv(ruta)
            break
        except FileNotFoundError:
            print(f"  No encuentro {ruta}. Comprueba la ruta.")
        except (OSError, ValueError) as exc:
            print(f"  {exc}")
    _copia(destino)
    destino.write_text(anonimizar_cv(texto, nombre), encoding="utf-8")
    print(f"\nGuardado {destino} sin tu nombre, email, teléfono ni enlaces. Así empieza:\n")
    print(destino.read_text(encoding="utf-8")[:PREVIA_CV])
    print("\nSolo este archivo se envía a Gemini. Ábrelo y borra lo que no quieras enviar (dirección, empresa "
          "actual…).")
    preguntar("Pulsa Enter cuando lo hayas revisado: ")
    _cv_legible(preguntar, destino)
    return str(ruta)


def _cv_legible(preguntar: Preguntar, ruta: Path) -> str:
    """Texto de cv_para_gemini.md; si el usuario lo dejó vacío o en otra codificación, pide corregirlo."""
    while True:
        try:
            if texto := ruta.read_text(encoding="utf-8-sig").strip():
                return texto
            print(f"  {ruta.name} está vacío: escribe tu experiencia en él.")
        except UnicodeDecodeError:
            print(f"  {ruta.name} no está guardado en UTF-8. Ábrelo y guárdalo como UTF-8 "
                  "(TextEdit: Formato → Convertir a texto sin formato; al guardar, codificación Unicode (UTF-8)).")
        preguntar("Pulsa Enter cuando lo hayas corregido: ")


def _gemini_variaciones(client_factory, clave: str, prompt: str) -> dict:
    from pydantic import BaseModel

    from jobagent.asistente import parse_respuesta_llm
    from jobagent.evaluador import DEFAULT_MODEL, FALLBACK_MODEL, generate_structured

    class Variaciones(BaseModel):
        titulos: list[str]
        palabras_practicas: list[str] = []
        excluir: list[str] = []

    if client_factory is None:
        from jobagent.pipeline import cliente_gemini as client_factory
    modelo = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    r = generate_structured(client_factory(clave), prompt, Variaciones, modelo, FALLBACK_MODEL, temperature=0.3)
    return parse_respuesta_llm(r.model_dump_json())   # mismas reglas que el modo B (deduplicar, títulos no vacíos)


def _pegado(preguntar: Preguntar) -> str:
    """Lee lo pegado hasta una línea vacía que cierre un JSON válido, o dos seguidas: los LLM dejan líneas en
    blanco antes del bloque ```json y dentro de él. Enter sin pegar nada devuelve ""."""
    from jobagent.asistente import parse_respuesta_llm

    lineas: list[str] = []
    while True:
        if (linea := preguntar("")).strip():
            lineas.append(linea)
            continue
        if not lineas or lineas[-1] == "":
            break
        try:
            parse_respuesta_llm("\n".join(lineas))
            break
        except ValueError:
            lineas.append("")
    return "\n".join(lineas).strip()


def _variaciones(preguntar: Preguntar, b: dict[str, Any], resumen: str, clave: str, client_factory) -> dict:
    from jobagent.asistente import parse_respuesta_llm, prompt_variaciones

    prompt = prompt_variaciones(b["pais"], b["tipo"], b["puesto"], b["ciudades"], resumen)
    while True:
        modo = _opcion(preguntar, "Variaciones del puesto: A) las propone Gemini  B) pego la respuesta de otro LLM "
                                  "(ChatGPT, Claude…) [A]: ", {"a": "A", "b": "B"}, "a")
        if modo == "A":
            print("  Preguntando a Gemini...")
            try:
                v = _gemini_variaciones(client_factory, clave, prompt)
            except Exception as exc:   # sin red, clave mala, cuota…: el modo B siempre funciona
                print(f"  No pude usar Gemini ({type(exc).__name__}). Prueba la opción B.")
                continue
        else:
            print("\nCopia este texto en tu LLM:\n" + "-" * 60 + f"\n{prompt}" + "-" * 60)
            while True:
                print("Pega aquí su respuesta y pulsa Enter en una línea vacía:")
                try:
                    v = parse_respuesta_llm(_pegado(preguntar))
                    break
                except ValueError as exc:
                    print(f"  {exc}")
        print(f"\n  Títulos: {', '.join(v['titulos'])}")
        if b["tipo"] != "empleo":
            print(f"  Palabras de prácticas: {', '.join(v['palabras_practicas']) or '(las del país)'}")
        print(f"  Excluir: {', '.join(v['excluir']) or '(nada)'}")
        if _si(preguntar, "¿Te sirven estos términos?", True):
            return v


def _busqueda(preguntar: Preguntar, resumen: str, clave: str, client_factory) -> dict[str, Any]:
    from jobagent.asistente import sugerencia_salario

    b: dict[str, Any] = {
        "tipo": _opcion(preguntar, "¿Qué buscas? 1) prácticas  2) empleo  3) ambos [2]: ",
                        {"1": "practicas", "2": "empleo", "3": "ambos"}, "2"),
        "pais": _opcion(preguntar, "País: 1) México  2) Estados Unidos  3) España [1]: ",
                        {"1": "mx", "2": "us", "3": "es"}, "1"),
    }
    while not (ciudades := [c.strip() for c in _texto(preguntar, "Ciudades separadas por comas (o «remoto»): ")
                            .split(",") if c.strip()]):
        print("  Escribe al menos una ciudad (o «remoto»).")
    b["ciudades"] = ciudades
    b["puesto"] = _texto(preguntar, "Puesto que buscas (p. ej. analista de datos): ")
    if (sug := sugerencia_salario(b["pais"], b["tipo"])) is not None:
        print(f"  Referencia: unos {sug:,.0f} al mes (orientativa, sin verificar).")
    b["salario_minimo"] = _numero(preguntar, "Salario mínimo mensual (Enter = sin mínimo): ")
    b["salario_objetivo"] = _numero(preguntar, "Salario que te gustaría al mes (Enter = sin objetivo): ")
    b["horas_max_semana"] = _numero(preguntar, "Horas máximas por semana (Enter = sin límite): ")
    return b | _variaciones(preguntar, b, resumen, clave, client_factory)


def main(preguntar: Preguntar = input, preguntar_secreto: Preguntar = getpass.getpass, carpeta: Path = BASE_DIR,
         client_factory=None) -> int:
    import yaml
    from dotenv import dotenv_values, load_dotenv

    from jobagent.asistente import construir_perfil, escribir_env
    from jobagent.check import comprobar
    from jobagent.consultas import build_consultas, ventana_dias
    from jobagent.diccionarios import load_diccionario
    from jobagent.perfil import PerfilError, load_perfil

    env, perfil_path = carpeta / ".env", carpeta / "perfil.yaml"
    print("Configuración del agente de búsqueda de empleo.\n"
          "Aviso: con la clave gratuita, Google puede usar y revisar lo que se envía a Gemini. Por eso solo se envía\n"
          "tu CV sin datos personales (cv_para_gemini.md); tu nombre y contacto se quedan en tu ordenador.\n")
    clave = None
    if not env.exists() or _si(preguntar, "Ya tienes .env con tu clave de Gemini. ¿La cambias?", False):
        clave = _clave_nueva(preguntar_secreto)
    nuevo_perfil = not perfil_path.exists() or _si(
        preguntar, "Ya tienes perfil.yaml. ¿Creo uno nuevo? (guardo una copia del actual)", False)

    respuestas: dict[str, Any] = {}
    if nuevo_perfil:
        respuestas["nombre"] = _texto(preguntar, "Tu nombre completo (no se envía a Gemini): ")
        if (cv := _cv(preguntar, carpeta, respuestas["nombre"])) is not None:
            respuestas["cv"] = cv
    if clave is not None:
        contacto = preguntar("Contacto para tus cartas, p. ej. email · teléfono (Enter = ninguno; "
                             "no se envía a Gemini): ").strip()
        _copia(env)
        escribir_env(env, clave, contacto or None)
        print(f"  Clave guardada en {env} (no se muestra).")

    if nuevo_perfil:
        clave_gemini = clave or dotenv_values(env).get("GEMINI_API_KEY") or ""
        resumen = _cv_legible(preguntar, carpeta / "cv_para_gemini.md")[:RESUMEN_CV]
        respuestas["busquedas"] = []
        while True:
            print(f"\n— Búsqueda {len(respuestas['busquedas']) + 1} —")
            respuestas["busquedas"].append(_busqueda(preguntar, resumen, clave_gemini, client_factory))
            if not _si(preguntar, "¿Añades otra búsqueda (otro puesto o país)?", False):
                break
        print("\nLinkedIn suele tener muchas ofertas, pero sus condiciones prohíben las búsquedas automáticas y puede\n"
              "bloquearte un rato (o, raramente, la cuenta). El agente busca poco y con pausas.")
        respuestas["linkedin"] = _si(preguntar, "¿Busco también en LinkedIn?", True)
        _copia(perfil_path)
        perfil_path.write_text(yaml.safe_dump(construir_perfil(respuestas), allow_unicode=True, sort_keys=False),
                               encoding="utf-8")
        try:
            perfil = load_perfil(perfil_path)
        except PerfilError as exc:
            print(f"perfil.yaml se guardó, pero tiene un problema: {exc}")
            return 1
        print(f"\nGuardado {perfil_path}. Puedes editarlo con cualquier editor de texto.")
        hoy = dt.date.today()
        _, avisos = build_consultas(perfil, {b.pais: load_diccionario(b.pais) for b in perfil.busquedas},
                                    {b.id: ventana_dias(b.antiguedad_dias, None, hoy) for b in perfil.busquedas})
        for aviso in avisos:
            print(f"  Aviso: {aviso}")

    if _si(preguntar, "\n¿Compruebo ahora que todo funciona (como .venv/bin/python run.py --check)?", True):
        load_dotenv(env, override=True)
        res = comprobar(perfil_path, carpeta, False)
        for ok, msg in res:
            print(("✅ " if ok else "❌ ") + msg)
        if not all(ok for ok, _ in res):
            return 1
    py = ".venv/bin/python"   # el Python con las dependencias
    print(f"\nListo. Para buscar ofertas: {py} run.py")
    print(f"Para que se ejecute solo una vez al día: {py} run.py --programar")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    try:
        if "--continuar" not in sys.argv[1:]:
            sys.exit(fase1())
        try:
            import jobagent.asistente  # noqa: F401
        except ImportError as exc:
            print(f"Faltan dependencias ({exc.name}): vuelve a ejecutar python3 setup.py y acepta instalarlas.")
            sys.exit(1)
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado.")
        sys.exit(1)
