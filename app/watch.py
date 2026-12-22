"""Registro de actividad del servidor con cuentas: quién entrena y en qué se va el procesador.

Cada entrenamiento deja una línea al empezar y otra al acabar. Además, cada medio minuto se mira cuánto
procesador gasta Lince: si es mucho durante un rato, se apunta qué funciones están corriendo y qué se ha
pedido a la API, aunque no sea un entrenamiento. Sale por la consola (los registros del contenedor) y se
guarda en `<datos>/actividad.jsonl`; al arrancar se repite lo último, así que un despliegue no lo borra.

No se guardan direcciones IP, ni llaves, ni datos de los proyectos. En la instalación local no se enciende.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path

EVERY = 30           # segundos entre medidas
HIGH = 0.8           # núcleos ocupados a partir de los que se considera mucho
PATIENCE = 2         # medidas seguidas por encima (o por debajo) para darlo por empezado (o acabado)
REMIND = 30 * 60     # mientras dura, se vuelve a apuntar cada media hora
MAX_BYTES = 1_000_000
REPLAY = 60          # líneas que se repiten al arrancar


def running_code(skip: int | None = None) -> list[str]:
    """Qué está haciendo cada hilo: las tres funciones de Lince más internas («ml/cnn.py:fit»). Los hilos que
    no están en código de Lince (los que esperan peticiones) no salen."""
    here = Path(__file__).parent
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        if ident == skip:
            continue
        calls = []
        while frame is not None and len(calls) < 3:
            file = Path(frame.f_code.co_filename)
            if file.is_relative_to(here) and file.name != "__main__.py":
                calls.append(f"{file.relative_to(here).as_posix()}:{frame.f_code.co_name}")
            frame = frame.f_back
        if calls:
            out.append(f"{names.get(ident, 'hilo')}: {' < '.join(calls)}")
    return out


class Watch:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "actividad.jsonl"
        self.on = False
        self.jobs: dict[str, str] = {}
        self._hits: Counter[str] = Counter()
        self._recent: deque[Counter[str]] = deque(maxlen=PATIENCE + 1)  # (una más: la que lo desencadena llega justo antes)
        self._lock = threading.Lock()
        self._above = self._below = 0
        self._since: float | None = None  # desde cuándo gasta mucho
        self._told = 0.0
        self._cpu = 0.0

    def start(self) -> None:
        self.on = True
        self._replay()
        self.note("arranque")
        threading.Thread(target=self._loop, name="actividad", daemon=True).start()

    # ------------------------------------------------------------ apuntar
    @staticmethod
    def line(e: dict) -> str:
        rest = " · ".join(f"{k}={v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                          for k, v in e.items() if k not in ("at", "what"))
        return f"[actividad] {e['at']} {e['what']}" + (f" · {rest}" if rest else "")

    def note(self, what: str, **data) -> None:
        """Nunca falla: que no se pueda apuntar algo no puede estropear un entrenamiento."""
        if not self.on:
            return
        e = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "what": what, **data}
        try:
            with self._lock:
                if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                    self.path.replace(self.path.with_suffix(".jsonl.1"))
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            print(self.line(e), flush=True)
        except (OSError, ValueError):
            pass

    def _replay(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-REPLAY:]
            for text in lines:
                print(self.line(json.loads(text)).replace("[actividad]", "[actividad, de antes]", 1))
        except (OSError, ValueError, KeyError):
            pass

    def hit(self, method: str, route: str) -> None:
        """Una petición a la API (la ruta sin sus datos: «/api/ml/projects/{pid}/jobs»)."""
        if self.on and route != "/api/info":  # (la comprobación de salud, cada medio minuto)
            with self._lock:
                self._hits[f"{method} {route}"] += 1

    # ------------------------------------------------------------ medir
    def measure(self, cores: float, now: float, seconds: float = EVERY) -> None:
        """Una medida: `cores` núcleos ocupados de media en los últimos `seconds` segundos."""
        with self._lock:
            self._recent.append(self._hits)
            self._hits = Counter()
        self._above, self._below = (self._above + 1, 0) if cores >= HIGH else (0, self._below + 1)
        if self._since is None:
            if self._above < PATIENCE:
                return
            self._since, self._cpu = now - PATIENCE * seconds, cores * seconds * (PATIENCE - 1)
        self._cpu += cores * seconds
        if self._below >= PATIENCE:
            took = now - self._since
            self.note("gasto alto: fin", horas=round(took / 3600, 2), nucleos=round(self._cpu / took, 1))
            self._since, self._told = None, 0.0
        elif cores >= HIGH and (not self._told or now - self._told >= REMIND):
            asked = sum(self._recent, Counter()).most_common(5)
            self.note("gasto alto: sigue" if self._told else "gasto alto: empieza", nucleos=round(cores, 1),
                      haciendo=running_code(threading.get_ident()), entrenamientos=list(self.jobs.values()),
                      peticiones=[f"{n}× {r}" for r, n in asked])
            self._told = now

    def _loop(self) -> None:
        cpu, at = time.process_time(), time.monotonic()
        while True:
            time.sleep(EVERY)
            cpu2, at2 = time.process_time(), time.monotonic()
            try:
                self.measure((cpu2 - cpu) / (at2 - at), at2, at2 - at)
            except Exception as e:  # noqa: BLE001 - el vigilante no se puede parar por un fallo suyo
                self.note("fallo del registro", error=repr(e))
            cpu, at = cpu2, at2
