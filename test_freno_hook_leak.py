#!/usr/bin/env python3
"""test_freno_hook_leak.py — Regresión puntual del leak de hook del freno de
emergencia (I.1) cuando UNO de los dos SetWindowsHookExW falla.

Escenario auditado: `_FrenoEmergencia._bucle` instala dos hooks globales
(WH_MOUSE_LL y WH_KEYBOARD_LL). Si uno se instala bien pero el otro falla,
el camino de error debe desinstalar el que SÍ quedó — de lo contrario queda
un hook global vivo sin message loop que lo bombee (leak), y como
`__enter__` lanza RuntimeError, `__exit__` no corre para limpiarlo.

Este test NO instala hooks reales ni inyecta input físico (lección del
proyecto: nunca simular input propio en las piezas de C.3/I.1/I.4). Sustituye
`herramientas_cursor._user32` por un doble que registra qué se instaló y qué
se desinstaló, y fuerza que una de las dos instalaciones devuelva 0 (fallo).
Se verifican los DOS órdenes posibles (falla el de mouse / falla el de teclado).

100% headless. Ejecución:  python test_freno_hook_leak.py
"""

import sys

if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import herramientas_cursor as hc

VERDE   = "\033[92m"
ROJO    = "\033[91m"
NEGRITA = "\033[1m"
RESET   = "\033[0m"

_resultados: list[tuple[str, bool, str]] = []


def check(nombre: str, condicion: bool, detalle: str = ""):
    _resultados.append((nombre, condicion, detalle))
    marca = f"{VERDE}✔{RESET}" if condicion else f"{ROJO}✘{RESET}"
    print(f"  {marca} {nombre}")
    if not condicion and detalle:
        print(f"      → {detalle}")


class _FakeUser32:
    """Doble de _user32 para el camino de instalación de hooks.

    `fallar_en` es el índice (0-based) de la llamada a SetWindowsHookExW que
    devuelve 0 (fallo). Las demás devuelven un handle ficticio distinto de
    cero. Registra cada handle instalado y cada handle desinstalado.
    """

    def __init__(self, fallar_en: int):
        self.fallar_en = fallar_en
        self.n_set = 0
        self.instalados: list[int] = []
        self.desinstalados: list[int] = []
        self._siguiente_handle = 1000

    def SetWindowsHookExW(self, id_hook, proc, hmod, tid):
        idx = self.n_set
        self.n_set += 1
        if idx == self.fallar_en:
            return 0
        self._siguiente_handle += 1
        self.instalados.append(self._siguiente_handle)
        return self._siguiente_handle

    def UnhookWindowsHookEx(self, handle):
        self.desinstalados.append(handle)
        return 1

    # Message loop: no se alcanza en el camino de fallo, pero se definen por
    # las dudas para que un uso inesperado no reviente con AttributeError.
    def GetMessageW(self, *a):        return 0
    def TranslateMessage(self, *a):   return 0
    def DispatchMessageW(self, *a):   return 0
    def CallNextHookEx(self, *a):     return 0


def _correr_escenario(nombre_caso: str, fallar_en: int):
    """Instala el doble, corre __enter__ esperando el RuntimeError fail-closed,
    e inspecciona qué se instaló y qué se desinstaló."""
    real = hc._user32
    fake = _FakeUser32(fallar_en=fallar_en)
    hc._user32 = fake
    lanzo_runtimeerror = False
    try:
        freno = hc._FrenoEmergencia()
        try:
            freno.__enter__()
        except RuntimeError:
            lanzo_runtimeerror = True
        finally:
            # El hilo del freno ya terminó (retornó tras _instalado.set());
            # unir con timeout para poder inspeccionar sin carrera.
            if freno._hilo is not None:
                freno._hilo.join(timeout=2.0)
    finally:
        hc._user32 = real

    check(f"[{nombre_caso}] __enter__ lanza RuntimeError (fail-closed)",
          lanzo_runtimeerror,
          "no lanzó: el freno debería negarse a operar si un hook no se instaló")

    # Exactamente un hook se instaló con éxito (el que no era el que falla).
    check(f"[{nombre_caso}] exactamente 1 hook se instaló con éxito",
          len(fake.instalados) == 1, f"instalados={fake.instalados}")

    # Y ese hook exitoso quedó desinstalado (el fix): sin fuga.
    fuga = [h for h in fake.instalados if h not in fake.desinstalados]
    check(f"[{nombre_caso}] el hook instalado SÍ se desinstaló (sin leak)",
          not fuga,
          f"quedó(aron) sin desinstalar: {fuga} (instalados={fake.instalados}, "
          f"desinstalados={fake.desinstalados})")

    # No se intenta desinstalar el que nunca se instaló (handle 0).
    check(f"[{nombre_caso}] no se desinstala un handle nulo (0)",
          0 not in fake.desinstalados, f"desinstalados={fake.desinstalados}")


def main():
    print(f"\n{NEGRITA}{'═' * 60}")
    print("  ASCAM-B — Leak de hook del freno de emergencia (I.1)")
    print("  Doble de _user32, sin hooks reales ni input físico")
    print(f"{'═' * 60}{RESET}\n")

    # Orden real en _bucle: primero WH_MOUSE_LL (índice 0), luego WH_KEYBOARD_LL
    # (índice 1). Se cubren los dos casos: falla el segundo (mouse quedó vivo)
    # y falla el primero (teclado quedó vivo).
    _correr_escenario("falla teclado, mouse quedó instalado", fallar_en=1)
    print()
    _correr_escenario("falla mouse, teclado quedó instalado", fallar_en=0)

    total = len(_resultados)
    passed = sum(1 for _, ok_, _ in _resultados if ok_)
    print(f"\n{'═' * 60}")
    print(f"  {NEGRITA}RESUMEN: {passed}/{total} checks{RESET}")
    if passed == total:
        print(f"  {VERDE}{NEGRITA}✔ TODO OK — el hook exitoso se desinstala en el camino de error{RESET}")
    else:
        print(f"  {ROJO}{NEGRITA}✘ HAY FALLOS — el freno filtra un hook al fallar la instalación{RESET}")
        for nombre, ok_, _ in _resultados:
            if not ok_:
                print(f"    ✘ {nombre}")
    print(f"{'═' * 60}\n")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
