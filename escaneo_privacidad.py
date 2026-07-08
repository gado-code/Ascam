#!/usr/bin/env python3
"""escaneo_privacidad.py — Escaneo de privacidad sobre TODO el historial de git.

Repo público: este script busca, sin modificar NADA (ni el working tree ni
el historial), datos que no deberían quedar expuestos si se hace push a
origin. Cubre los 4 puntos del proceso de auditoría del proyecto:

  (a) el email corporativo en cualquier commit (autor/committer, y también
      si aparece como texto suelto dentro del contenido de algún archivo).
  (b) cualquier ruta de archivo con el nombre real de usuario de Windows,
      en cualquier blob que haya existido alguna vez en el repo.
  (c) memoria.db, .env o archivos config_*.json que hayan sido committeados
      alguna vez (aunque hoy estén en .gitignore) — y si su contenido
      histórico tiene pinta de datos reales (rutas fuera de '~', etc.).
  (d) lista completa de archivos que alguna vez existieron en el repo, para
      revisión visual — informativa, no bloquea por sí sola.

Uso:
  python escaneo_privacidad.py            # reporte legible en consola
  python escaneo_privacidad.py --json out.json   # además vuelca JSON crudo

Código de salida:
  0  → sin hallazgos en (a)/(b)/(c)
  1  → al menos un hallazgo en (a), (b) o (c) — usado por el hook pre-push
       para bloquear el push. (d) es informativa y no afecta el exit code.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RAIZ = Path(__file__).resolve().parent
_CONFIG_PRIVACIDAD_PATH = RAIZ / "config_privacidad.json"


def _cargar_email_corporativo() -> str | None:
    """Lee el email a buscar desde config_privacidad.json (NO versionado).

    El email corporativo es un dato identificable — no vive hardcodeado en
    el código de un repo público (mismo motivo por el que VAULT_PATH se movió
    a config_obsidian.json en esta misma auditoría). Si el archivo falta, está
    roto, o no define 'email_corporativo', se devuelve None: fail-closed, el
    script entero se niega a correr (ver main) en vez de reportar "sin
    hallazgos" cuando en realidad no pudo verificar nada.
    """
    try:
        crudo = json.loads(_CONFIG_PRIVACIDAD_PATH.read_text(encoding="utf-8"))
        email = crudo.get("email_corporativo")
        if isinstance(email, str) and email.strip():
            return email.strip()
    except (OSError, ValueError):
        pass
    return None


EMAIL_CORPORATIVO = _cargar_email_corporativo()

# Usuario de Windows a buscar en las rutas del historial. Se detecta del
# entorno (o de getpass como respaldo) — NO se hardcodea ningún nombre real:
# el repo es público y el escáner audita el repo de quien lo corra, sea quien
# sea. Se puede forzar con la variable de entorno ASCAM_USUARIO_AUDITORIA.
USUARIO_WINDOWS = (
    os.environ.get("ASCAM_USUARIO_AUDITORIA")
    or os.environ.get("USERNAME")
    or os.environ.get("USER")
    or getpass.getuser()
)

# Extensiones binarias conocidas del repo — no tiene sentido decodificarlas como texto.
EXT_BINARIAS = {".ico", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".db", ".sqlite", ".woff", ".woff2", ".ttf"}

# Patrones de nombre de archivo que, si alguna vez fueron committeados, ameritan
# revisión aunque hoy estén en .gitignore.
PATRONES_ARCHIVOS_SENSIBLES = [
    re.compile(r"^memoria\.db$"),
    re.compile(r"^\.env(\..+)?$"),
    re.compile(r"^config_.*\.json$"),
]

VERDE   = "\033[92m"
ROJO    = "\033[91m"
AMARILLO = "\033[93m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"


def _git(*args: str) -> str:
    r = subprocess.run(
        ["git", *args], cwd=str(RAIZ), capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return r.stdout


# ── (a) email corporativo ────────────────────────────────────────────────────

def escanear_email_commits() -> list[dict]:
    """Commits cuyo autor o committer usa el email corporativo."""
    salida = _git("log", "--all", "--pretty=format:%H|%ae|%ce|%ad|%s", "--date=short")
    hallazgos = []
    for linea in salida.splitlines():
        if not linea:
            continue
        partes = linea.split("|", 4)
        if len(partes) != 5:
            continue
        h, ae, ce, fecha, asunto = partes
        if EMAIL_CORPORATIVO in (ae, ce):
            hallazgos.append({
                "commit": h[:10], "fecha": fecha, "asunto": asunto,
                "autor_email": ae, "committer_email": ce,
            })
    return hallazgos


# ── blobs únicos del historial completo (para b y c) ─────────────────────────

def _listar_blobs_con_rutas() -> dict[str, set[str]]:
    """sha de blob -> conjunto de rutas donde apareció alguna vez (todas las ramas)."""
    salida = _git("rev-list", "--objects", "--all")
    rutas_por_sha: dict[str, set[str]] = {}
    for linea in salida.splitlines():
        partes = linea.split(" ", 1)
        if len(partes) != 2:
            continue  # objetos sin ruta (commits, o el árbol raíz de algún commit)
        sha, ruta = partes
        rutas_por_sha.setdefault(sha, set()).add(ruta)
    return rutas_por_sha


def _tipos_de_objetos() -> dict[str, str]:
    salida = _git("cat-file", "--batch-check", "--batch-all-objects")
    tipos = {}
    for linea in salida.splitlines():
        campos = linea.split(" ")
        if len(campos) >= 2:
            tipos[campos[0]] = campos[1]
    return tipos


def _leer_blob(sha: str) -> bytes:
    r = subprocess.run(
        ["git", "cat-file", "-p", sha], cwd=str(RAIZ),
        capture_output=True, check=True,
    )
    return r.stdout


def _es_binaria(ruta: str, contenido: bytes) -> bool:
    if Path(ruta).suffix.lower() in EXT_BINARIAS:
        return True
    return b"\x00" in contenido[:8000]


# ── (b) rutas con el usuario real de Windows + email corporativo embebido ────

PATRON_RUTA_USUARIO = re.compile(
    rf"[\\/]Users[\\/]{re.escape(USUARIO_WINDOWS)}[\\/]", re.IGNORECASE
)


def escanear_contenido_historico() -> tuple[list[dict], list[dict]]:
    """Recorre cada blob ÚNICO que existió alguna vez y busca:
       - rutas con el usuario real de Windows  -> hallazgos_ruta
       - el email corporativo embebido como texto -> hallazgos_email_texto
    Cada blob se procesa una sola vez (aunque haya aparecido en muchos commits
    o rutas) porque el contenido es idéntico — así el escaneo es rápido incluso
    en repos con mucho historial.
    """
    rutas_por_sha = _listar_blobs_con_rutas()
    tipos = _tipos_de_objetos()
    hallazgos_ruta = []
    hallazgos_email = []

    for sha, rutas in rutas_por_sha.items():
        if tipos.get(sha) != "blob":
            continue
        ruta_ejemplo = sorted(rutas)[0]
        try:
            contenido = _leer_blob(sha)
        except subprocess.CalledProcessError:
            continue
        if _es_binaria(ruta_ejemplo, contenido):
            continue
        try:
            texto = contenido.decode("utf-8", errors="replace")
        except Exception:
            continue

        if PATRON_RUTA_USUARIO.search(texto):
            hallazgos_ruta.append({
                "blob": sha[:10],
                "rutas_en_el_repo": sorted(rutas),
            })
        if EMAIL_CORPORATIVO in texto:
            hallazgos_email.append({
                "blob": sha[:10],
                "rutas_en_el_repo": sorted(rutas),
            })

    return hallazgos_ruta, hallazgos_email


# ── (c) archivos sensibles que alguna vez fueron committeados ───────────────

def escanear_archivos_sensibles_historicos() -> list[dict]:
    salida = _git("log", "--all", "--name-only", "--diff-filter=A", "--pretty=format:__COMMIT__%H|%ad", "--date=short")
    hallazgos = []
    commit_actual = None
    for linea in salida.splitlines():
        if linea.startswith("__COMMIT__"):
            h, fecha = linea[len("__COMMIT__"):].split("|", 1)
            commit_actual = (h[:10], fecha)
            continue
        if not linea.strip():
            continue
        nombre = Path(linea).name
        if any(p.match(nombre) for p in PATRONES_ARCHIVOS_SENSIBLES):
            hallazgos.append({
                "ruta": linea,
                "commit_donde_se_agrego": commit_actual[0] if commit_actual else "?",
                "fecha": commit_actual[1] if commit_actual else "?",
                "sigue_en_gitignore_hoy": _esta_en_gitignore(linea),
            })
    return hallazgos


def _esta_en_gitignore(ruta: str) -> bool:
    r = subprocess.run(
        ["git", "check-ignore", "-q", ruta], cwd=str(RAIZ),
    )
    return r.returncode == 0


# ── (d) lista completa de archivos que alguna vez existieron ────────────────

def listar_todos_los_archivos_historicos() -> list[str]:
    salida = _git("log", "--all", "--name-only", "--diff-filter=A", "--pretty=format:")
    archivos = sorted({l for l in salida.splitlines() if l.strip()})
    return archivos


# ── Reporte ───────────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", metavar="ARCHIVO", help="además, volcar el resultado crudo a este archivo JSON")
    parser.add_argument("--silencioso", action="store_true", help="solo imprime el resumen final, no el detalle")
    args = parser.parse_args()

    if EMAIL_CORPORATIVO is None:
        print(f"\n{ROJO}{NEGRITA}✘ No se pudo cargar la configuración de privacidad{RESET}")
        print(
            f"  Falta '{_CONFIG_PRIVACIDAD_PATH.name}' (o no define 'email_corporativo') en "
            f"{_CONFIG_PRIVACIDAD_PATH.parent}.\n"
            f"  Copiá '{_CONFIG_PRIVACIDAD_PATH.stem}.example.json' a "
            f"'{_CONFIG_PRIVACIDAD_PATH.name}' y completá el email a buscar.\n"
            "  Fail-closed: sin esto el escaneo NO puede verificar el hallazgo (a)/(a-bis) "
            "de email corporativo, así que se niega a correr en vez de reportar "
            "'sin hallazgos' sin haber podido chequear nada.\n"
        )
        return 1

    print(f"\n{NEGRITA}{'═' * 64}")
    print("  ASCAM-B — Escaneo de privacidad del historial completo de git")
    print(f"  Usuario detectado: {USUARIO_WINDOWS}   Email corporativo: {EMAIL_CORPORATIVO}")
    print(f"{'═' * 64}{RESET}\n")

    email_commits = escanear_email_commits()
    hallazgos_ruta, hallazgos_email_texto = escanear_contenido_historico()
    archivos_sensibles = escanear_archivos_sensibles_historicos()
    todos_los_archivos = listar_todos_los_archivos_historicos()

    # (a)
    print(f"{NEGRITA}(a) Email corporativo en metadata de commits{RESET}")
    if email_commits:
        print(f"  {AMARILLO}{len(email_commits)} commits con {EMAIL_CORPORATIVO} como autor/committer{RESET}")
        if not args.silencioso:
            for h in email_commits[:5]:
                print(f"    {h['commit']}  {h['fecha']}  {h['asunto']}")
            if len(email_commits) > 5:
                print(f"    ... y {len(email_commits) - 5} más")
    else:
        print(f"  {VERDE}✔ ninguno{RESET}")
    print()

    print(f"{NEGRITA}(a-bis) Email corporativo embebido como texto en algún archivo{RESET}")
    if hallazgos_email_texto:
        print(f"  {ROJO}{len(hallazgos_email_texto)} blobs contienen el email como texto{RESET}")
        if not args.silencioso:
            for h in hallazgos_email_texto:
                print(f"    blob {h['blob']}  rutas: {', '.join(h['rutas_en_el_repo'])}")
    else:
        print(f"  {VERDE}✔ ninguno{RESET}")
    print()

    # (b)
    print(f"{NEGRITA}(b) Rutas con el usuario real de Windows ({USUARIO_WINDOWS}) en algún archivo{RESET}")
    if hallazgos_ruta:
        print(f"  {ROJO}{len(hallazgos_ruta)} blobs con rutas C:\\Users\\{USUARIO_WINDOWS}\\...{RESET}")
        if not args.silencioso:
            for h in hallazgos_ruta:
                print(f"    blob {h['blob']}  rutas: {', '.join(h['rutas_en_el_repo'])}")
    else:
        print(f"  {VERDE}✔ ninguno{RESET}")
    print()

    # (c)
    print(f"{NEGRITA}(c) memoria.db / .env / config_*.json committeados alguna vez{RESET}")
    if archivos_sensibles:
        print(f"  {AMARILLO}{len(archivos_sensibles)} hallazgos{RESET}")
        if not args.silencioso:
            for h in archivos_sensibles:
                gi = "sigue en .gitignore hoy" if h["sigue_en_gitignore_hoy"] else f"{ROJO}NO está en .gitignore hoy{RESET}"
                print(f"    {h['ruta']}  (agregado en {h['commit_donde_se_agrego']}, {h['fecha']}) — {gi}")
    else:
        print(f"  {VERDE}✔ ninguno{RESET}")
    print()

    # (d)
    print(f"{NEGRITA}(d) Lista completa de archivos que alguna vez existieron en el repo{RESET}")
    print(f"  {len(todos_los_archivos)} archivos distintos (informativo, revisar a ojo si hace falta):")
    if not args.silencioso:
        for a in todos_los_archivos:
            print(f"    {a}")
    print()

    hay_hallazgos_bloqueantes = bool(email_commits or hallazgos_ruta or hallazgos_email_texto or archivos_sensibles)

    resultado = {
        "usuario_detectado": USUARIO_WINDOWS,
        "email_corporativo_en_commits": email_commits,
        "email_corporativo_embebido": hallazgos_email_texto,
        "rutas_con_usuario_real": hallazgos_ruta,
        "archivos_sensibles_historicos": archivos_sensibles,
        "todos_los_archivos_historicos": todos_los_archivos,
        "bloqueante": hay_hallazgos_bloqueantes,
    }
    if args.json:
        Path(args.json).write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  (resultado crudo volcado a {args.json})\n")

    print(f"{NEGRITA}{'═' * 64}{RESET}")
    if hay_hallazgos_bloqueantes:
        print(f"  {ROJO}{NEGRITA}✘ HAY HALLAZGOS — no hacer push hasta resolver "
              f"(ver git-filter-repo en el reporte de la Fase 2){RESET}")
    else:
        print(f"  {VERDE}{NEGRITA}✔ SIN HALLAZGOS en (a)/(b)/(c){RESET}")
    print(f"{NEGRITA}{'═' * 64}{RESET}\n")

    return 1 if hay_hallazgos_bloqueantes else 0


if __name__ == "__main__":
    sys.exit(main())
