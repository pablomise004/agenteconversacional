"""El registro de actividad del servidor con cuentas: entrenamientos y ratos de mucho gasto."""

import json
import threading
import time

from fastapi.testclient import TestClient

from app.server import create_app
from app.watch import EVERY, REMIND, Watch, running_code


def apuntes(watch):
    return [json.loads(x) for x in watch.path.read_text(encoding="utf-8").splitlines()]


def test_apagado_no_escribe(tmp_path):
    w = Watch(tmp_path)
    w.note("algo")
    w.hit("GET", "/api/x")
    assert not w.path.exists() and not w._hits


def test_entrenamiento_con_su_duenio(tmp_path, capsys):
    app = create_app(tmp_path, accounts=True)
    app.state.watch.on = True
    c = TestClient(app, headers={"user-agent": "prueba/1"})
    h = {"X-Space-Key": c.post("/api/accounts", json={"user": "ana", "password": "contraseña-larga"}).json()["spaceKey"]}
    pid = c.post("/api/ml/projects", json={"name": "p", "example": "pinguinos"}, headers=h).json()["id"]
    r = c.post(f"/api/ml/projects/{pid}/jobs", headers=h, json={
        "task": "classification", "target": "especie", "mode": "custom", "algorithm": "bayes", "folds": 0})
    assert r.status_code == 202
    for _ in range(300):
        if apuntes(app.state.watch)[-1]["what"] == "entrenamiento: fin":
            break
        time.sleep(0.05)
    notas = apuntes(app.state.watch)
    assert [n["what"] for n in notas] == ["entrenamiento: pedido", "entrenamiento: empieza", "entrenamiento: fin"]
    assert all(n["de"] == "ana" and n["algoritmo"] == "bayes" for n in notas)
    assert notas[0]["programa"] == "prueba/1" and notas[2]["estado"] == "done"
    assert not app.state.watch.jobs
    salida = capsys.readouterr().out
    assert "[actividad]" in salida and h["X-Space-Key"] not in salida + app.state.watch.path.read_text(encoding="utf-8")
    assert app.state.watch._hits["POST /api/ml/projects/{pid}/jobs"] == 1


def test_gasto_alto_empieza_sigue_y_acaba(tmp_path):
    w = Watch(tmp_path)
    w.on = True
    w.jobs["j1"] = "j1 de ana"
    t = 1000.0
    w.measure(3, t)
    assert not w.path.exists()  # un pico suelto no cuenta
    w.measure(0.1, t := t + EVERY)
    n = int(REMIND / EVERY) + 4
    for _ in range(n):
        w.hit("POST", "/api/x")
        w.measure(2.9, t := t + EVERY)
    for _ in range(2):
        w.measure(0.0, t := t + EVERY)
    notas = apuntes(w)
    assert [x["what"] for x in notas] == ["gasto alto: empieza", "gasto alto: sigue", "gasto alto: fin"]
    assert notas[0]["entrenamientos"] == ["j1 de ana"] and notas[0]["peticiones"] == ["2× POST /api/x"]
    assert notas[2]["horas"] == round((n + 2) * EVERY / 3600, 2) and notas[2]["nucleos"] > 2.5


def test_al_arrancar_repite_lo_de_antes(tmp_path, capsys):
    w = Watch(tmp_path)
    w.on = True
    w.note("entrenamiento: fin", de="ana")
    capsys.readouterr()
    Watch(tmp_path)._replay()
    assert "[actividad, de antes]" in capsys.readouterr().out


def test_dice_la_funcion_que_corre(tmp_path):
    w = Watch(tmp_path)
    w.on = True
    with w._lock:  # `hit` se queda esperando el candado: un hilo parado dentro de código de Lince
        t = threading.Thread(target=w.hit, args=("GET", "/api/x"), name="ml_0")
        t.start()
        time.sleep(0.2)
        code = running_code()
    t.join()
    assert "ml_0: watch.py:hit" in code
