#!/usr/bin/env python3
"""
generar_datos_powermeter.py — Teksar Ingeniería SRL

Descarga los datos de un medidor Powermeter desde la API privada de Powermate
(api.powermeter.io) y arma:

  data.json                      lo que lee index.html
  historico/mediciones_AAAA-MM.csv  P, Q, V e I por fase cada 5 min, acumulado
  historico/mediciones.json      últimos 31 días de lo anterior, para index.html
  historico/diario.csv           energía y demanda máxima por día, acumulada

El plan Inicial de Powermate guarda solo 7 días de datos instantáneos, así que
este script va guardando su propio histórico en cada corrida.

Uso:
  python generar_datos_powermeter.py
      corre contra la API. Necesita las variables de entorno
      POWERMETER_EMAIL y POWERMETER_PASSWORD (secrets de GitHub Actions).

  python generar_datos_powermeter.py --guardar-crudos crudos/
      igual que arriba, y además guarda cada respuesta cruda (sirve para depurar).

  python generar_datos_powermeter.py --desde-archivos crudos/
      no llama a la API: arma data.json desde respuestas guardadas.

La configuración (endpoints, medidor, ruta de login) está en powermeter_config.json.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent
CONFIG = RAIZ / "powermeter_config.json"
SALIDA = RAIZ / "data.json"
HIST = RAIZ / "historico"

# Variables de instant-v2 (cada 5 min): potencia, reactiva, tensión y corriente por fase.
VARIABLES = ["P", "Q", "P_R", "P_S", "P_T", "Q_R", "Q_S", "Q_T",
             "V_R", "V_S", "V_T", "I_R", "I_S", "I_T"]
DIAS_MEDICIONES_JSON = 31   # cuántos días de mediciones de 5 min lleva historico/mediciones.json

ENDPOINTS_DE_DATOS = [
    "mediciones_7d",
    "energia_diaria_mes",
    "energia_mensual_anio",
    "energia_por_fase",
    "proyeccion_mes",
    "cos_fi_mes",
]


def log(msg: str) -> None:
    print(f"[powermeter] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Cliente de la API
# ---------------------------------------------------------------------------

class ClientePowermate:
    """Login + GET autenticado contra api.powermeter.io.

    El token de acceso dura ~15 minutos; como cada corrida hace login de nuevo,
    no hace falta manejar el refresh.
    """

    ESQUEMAS = ["Bearer", "JWT", "Token"]

    def __init__(self, cfg: dict, email: str, password: str):
        import requests  # import acá para que --desde-archivos no lo necesite

        self.requests = requests
        self.base = cfg["api_base"].rstrip("/")
        self.cfg = cfg
        self.s = requests.Session()
        self.s.headers.update({
            "Accept": "application/json",
            "Origin": "https://powermate.powermeter.io",
            "Referer": "https://powermate.powermeter.io/",
            "User-Agent": "teksar-powermeter-pipeline/1.0",
        })
        self.token = self._login(email, password)
        self.esquema = None

    def _url(self, ruta_o_url: str) -> str:
        if ruta_o_url.startswith("http"):
            return ruta_o_url
        return self.base + "/" + ruta_o_url.lstrip("/")

    def _login(self, email: str, password: str) -> str:
        url = self._url(self.cfg["login_path"])
        # Mismo cuerpo que manda Powermate al iniciar sesión (POST /auth/login/).
        r = self.s.post(url, json={"email": email, "password": password}, timeout=30)
        if r.status_code >= 400:
            raise SystemExit(
                f"Login rechazado ({r.status_code}) en {url}. Revisá POWERMETER_EMAIL / "
                f"POWERMETER_PASSWORD y que 'login_path' en powermeter_config.json coincida "
                f"con el POST que hace Powermate al iniciar sesión."
            )
        cuerpo = r.json()
        # El token puede venir en la raíz o un nivel adentro (ej. {"tokens": {"access": ...}}).
        lugares = [("", cuerpo)] + [(f"{k}.", v) for k, v in cuerpo.items() if isinstance(v, dict)]
        for prefijo, d in lugares:
            for clave in ("access", "access_token", "token", "key"):
                if isinstance(d.get(clave), str) and d[clave]:
                    log(f"Login OK (campo '{prefijo}{clave}').")
                    return d[clave]
        raise SystemExit(f"El login respondió sin token reconocible. Campos: {sorted(cuerpo)}")

    def get(self, ruta_o_url: str):
        url = self._url(ruta_o_url)
        preferido = self.cfg.get("auth_scheme", "auto")
        if self.esquema:
            esquemas = [self.esquema]
        elif preferido != "auto":
            esquemas = [preferido]
        else:
            # Un JWT tiene 3 partes separadas por puntos; un token DRF clásico no.
            esquemas = self.ESQUEMAS if self.token.count(".") == 2 else ["Token", "Bearer"]
        ultimo = None
        for esquema in esquemas:
            r = self.s.get(url, headers={"Authorization": f"{esquema} {self.token}"}, timeout=60)
            if r.status_code in (401, 403) and not self.esquema:
                ultimo = r
                continue
            r.raise_for_status()
            if not self.esquema:
                self.esquema = esquema
                log(f"Autenticación con esquema '{esquema}'.")
            return r.json()
        raise RuntimeError(f"Sin autorización en {url} ({ultimo.status_code if ultimo else '?'})")


# ---------------------------------------------------------------------------
# Normalización de respuestas
# ---------------------------------------------------------------------------

def _primer_nodo(resp):
    """Las respuestas de energía vienen como [{node, medidores, tags, data}]."""
    if isinstance(resp, list) and resp and isinstance(resp[0], dict) and "data" in resp[0]:
        return resp[0]
    if isinstance(resp, dict) and "data" in resp:
        return resp
    raise ValueError("formato inesperado (no hay 'data')")


def _serie(resp, clave):
    data = _primer_nodo(resp)["data"]
    if not isinstance(data, dict) or clave not in data:
        raise ValueError(f"falta data.{clave}")
    return [(p["timestamp"], p["valor"]) for p in data[clave] if p.get("valor") is not None]


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def normalizar_fases(resp):
    """Dos formatos conviven en la misma respuesta:
    meses sin datos -> {"fecha_", "kwh_r", "kwh_s", "kwh_t"}
    meses con datos -> [{"kwh", "fase__envio_id", "fecha_"}, ...]"""
    filas = []
    for item in _primer_nodo(resp)["data"]:
        if isinstance(item, list):
            if not item:
                continue
            por_fase = {x.get("fase__envio_id"): x.get("kwh") or 0 for x in item}
            filas.append([item[0]["fecha_"], *(round(por_fase.get(f, 0), 2) for f in "RST")])
        elif isinstance(item, dict) and "fecha_" in item:
            filas.append([item["fecha_"], *(round(item.get(f"kwh_{f}", 0) or 0, 2) for f in "rst")])
    return filas


def info_medidor(resp, cfg):
    try:
        n = _primer_nodo(resp)
        m = (n.get("medidores") or [{}])[0]
        nodo = n.get("node", {})
        return {
            "id": m.get("id", cfg.get("medidor_id")),
            "nombre": m.get("nombre"),
            "producto": m.get("nombre_producto"),
            "fases": m.get("count_phases"),
            "online": m.get("online"),
            "nodo_id": nodo.get("id", cfg.get("nodo_id")),
            "nodo": nodo.get("nombre"),
            "descripcion": nodo.get("descripcion"),
            "empresa": m.get("empresa"),
            "zona": m.get("zona"),
        }
    except Exception:
        return {"id": cfg.get("medidor_id"), "nodo_id": cfg.get("nodo_id")}


def normalizar_tiempo_real(resp):
    # La respuesta también trae un token para el websocket en vivo: no se guarda.
    ld = resp.get("last_data") or {}
    fases = []
    for letra, f in zip("RST", ld.get("f") or []):
        fases.append({
            "fase": letra,
            "v": _r(f.get("v"), 1),
            "i": _r(f.get("i"), 1),
            "p_kw": _r((f.get("p") or 0) / 1000, 2),
            "q_kvar": _r((f.get("q") or 0) / 1000, 2),
            "cos_fi": _r(f.get("cos_fi"), 2),
        })
    p = sum(f["p_kw"] or 0 for f in fases)
    q = sum(f["q_kvar"] or 0 for f in fases)
    s = (p * p + q * q) ** 0.5
    return {
        "t": ld.get("t"),
        "fases": fases,
        "total": {"p_kw": _r(p, 2), "q_kvar": _r(q, 2), "cos_fi": _r(p / s, 2) if s else None},
    }


def _r(x, n):
    return None if x is None else round(float(x), n)


# ---------------------------------------------------------------------------
# Histórico propio
# ---------------------------------------------------------------------------

def guardar_mediciones(filas: dict):
    """filas: {ts_utc_iso: {variable: valor}}. Agrega a historico/mediciones_AAAA-MM.csv sin duplicar."""
    HIST.mkdir(exist_ok=True)
    por_mes = defaultdict(dict)
    for ts, vals in filas.items():
        por_mes[ts[:7]][ts] = vals
    for mes, nuevas in sorted(por_mes.items()):
        ruta = HIST / f"mediciones_{mes}.csv"
        existentes = {}
        if ruta.exists():
            with ruta.open(newline="") as fh:
                for fila in csv.DictReader(fh):
                    existentes[fila["ts_utc"]] = {v: float(fila[v]) for v in VARIABLES}
        antes = len(existentes)
        existentes.update(nuevas)
        with ruta.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["ts_utc", *VARIABLES])
            for ts in sorted(existentes):
                w.writerow([ts, *(_fmt_var(v, existentes[ts][v]) for v in VARIABLES)])
        log(f"{ruta.name}: {len(existentes) - antes} mediciones nuevas ({len(existentes)} en total).")


def _fmt_var(nombre, valor):
    # W y VAr enteros; V y A con un decimal.
    return int(round(valor)) if nombre[0] in "PQ" else round(valor, 1)


def leer_mediciones(desde_utc: datetime):
    """[(datetime_utc, {variable: valor})] desde la fecha indicada, ordenado."""
    salida = []
    for ruta in sorted(HIST.glob("mediciones_*.csv")):
        mes = ruta.stem.split("_", 1)[1]
        if mes < desde_utc.strftime("%Y-%m"):
            continue
        with ruta.open(newline="") as fh:
            for fila in csv.DictReader(fh):
                t = _parse_ts(fila["ts_utc"])
                if t >= desde_utc:
                    salida.append((t, {v: float(fila[v]) for v in VARIABLES}))
    salida.sort(key=lambda x: x[0])
    return salida


def escribir_mediciones_json(mediciones, tz, dispositivo):
    """historico/mediciones.json: formato columnar compacto que lee index.html."""
    HIST.mkdir(exist_ok=True)
    salida = {
        "generado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "zona_horaria": str(tz),
        "dispositivo": dispositivo,
        "unidades": {"P": "W", "Q": "VAr", "V": "V", "I": "A"},
        "t": [int(t.timestamp()) for t, _ in mediciones],
    }
    for v in VARIABLES:
        salida[v] = [_fmt_var(v, m[v]) for _, m in mediciones]
    ruta = HIST / "mediciones.json"
    ruta.write_text(json.dumps(salida, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"mediciones.json: {len(mediciones)} registros ({ruta.stat().st_size / 1024:.0f} kB).")


def actualizar_diario(energia_diaria, muestras, tz):
    """historico/diario.csv: fecha, kwh (de Powermate), kw_max (de la potencia de 5 min)."""
    HIST.mkdir(exist_ok=True)
    ruta = HIST / "diario.csv"
    filas = {}
    if ruta.exists():
        with ruta.open(newline="") as fh:
            for f in csv.DictReader(fh):
                filas[f["fecha"]] = {"kwh": f["kwh"], "kw_max": f["kw_max"]}
    hoy = datetime.now(tz).date().isoformat()
    for fecha, kwh in energia_diaria or []:
        if fecha <= hoy:
            filas.setdefault(fecha, {"kwh": "", "kw_max": ""})["kwh"] = round(kwh, 2)
    maximos = defaultdict(float)
    for t, w in muestras:
        d = t.astimezone(tz).date().isoformat()
        maximos[d] = max(maximos[d], w / 1000)
    for d, kw in maximos.items():
        fila = filas.setdefault(d, {"kwh": "", "kw_max": ""})
        previo = float(fila["kw_max"]) if fila["kw_max"] not in ("", None) else 0
        fila["kw_max"] = round(max(previo, kw), 2)
    with ruta.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["fecha", "kwh", "kw_max"])
        for fecha in sorted(filas):
            w.writerow([fecha, filas[fecha]["kwh"], filas[fecha]["kw_max"]])
    salida = []
    for fecha in sorted(filas)[-400:]:
        k, m = filas[fecha]["kwh"], filas[fecha]["kw_max"]
        salida.append([fecha, float(k) if k not in ("", None) else None, float(m) if m not in ("", None) else None])
    return salida


def serie_15min(muestras, dias=8):
    """Promedio cada 15 min de los últimos `dias`, con null donde faltan datos."""
    if not muestras:
        return None
    fin = muestras[-1][0]
    primera = next(t for t, _ in muestras if t >= fin - timedelta(days=dias))
    inicio = primera.replace(second=0, microsecond=0)
    inicio = inicio - timedelta(minutes=inicio.minute % 15)
    cubetas = defaultdict(list)
    for t, w in muestras:
        if t >= inicio:
            k = int((t - inicio).total_seconds() // 900)
            cubetas[k].append(w)
    n = max(cubetas) + 1 if cubetas else 0
    kw = [round(statistics.fmean(cubetas[i]) / 1000, 2) if i in cubetas else None for i in range(n)]
    return {"inicio": inicio.strftime("%Y-%m-%dT%H:%M:%SZ"), "paso_min": 15, "kw": kw}


# ---------------------------------------------------------------------------
# Armado de data.json
# ---------------------------------------------------------------------------

def construir(respuestas: dict, cfg: dict, previo: dict) -> dict:
    tz = ZoneInfo(cfg.get("zona_horaria", "America/Argentina/Buenos_Aires"))
    hoy = datetime.now(tz).date().isoformat()
    datos = dict(previo)  # si un endpoint falla, queda el valor de la corrida anterior
    datos["generado"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    datos["zona_horaria"] = str(tz)
    errores = []

    def bloque(nombre, fn):
        if nombre not in respuestas:
            return
        try:
            fn(respuestas[nombre])
        except Exception as e:  # noqa: BLE001
            errores.append(f"{nombre}: {e}")
            log(f"AVISO {nombre}: {e}")

    def _medidor(r):
        datos["medidor"] = info_medidor(r, cfg)

    for nombre in ENDPOINTS_DE_DATOS:
        if nombre in respuestas:
            bloque(nombre, _medidor)
            break

    def _mediciones(r):
        data = _primer_nodo(r)["data"]
        faltan = [v for v in VARIABLES if v not in data]
        if faltan:
            raise ValueError(f"faltan variables {faltan}")
        filas = defaultdict(dict)
        for v in VARIABLES:
            for p in data[v]:
                if p.get("valor") is not None:
                    filas[p["timestamp"]][v] = float(p["valor"])
        completas = {ts: f for ts, f in filas.items() if len(f) == len(VARIABLES)}
        guardar_mediciones(completas)

    bloque("mediciones_7d", _mediciones)

    mediciones = leer_mediciones(datetime.now(timezone.utc) - timedelta(days=DIAS_MEDICIONES_JSON))
    if mediciones:
        nombre = (datos.get("medidor") or {}).get("nodo") or "Medidor"
        escribir_mediciones_json(mediciones, tz, nombre)
    corte = datetime.now(timezone.utc) - timedelta(days=9)
    ultimas = [(t, m["P"]) for t, m in mediciones if t >= corte]
    if ultimas:
        datos["potencia_15min"] = serie_15min(ultimas)
        tmax, wmax = max(ultimas, key=lambda x: x[1])
        datos["potencia_max_7d"] = {"kw": round(wmax / 1000, 2), "t": tmax.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def _diaria(r):
        datos["energia_diaria_mes"] = [[ts[:10], round(v, 2)] for ts, v in _serie(r, "kwh") if ts[:10] <= hoy]

    def _mensual(r):
        datos["energia_mensual_anio"] = [[ts[:10], round(v, 2)] for ts, v in _serie(r, "kwh")]

    def _fases(r):
        datos["energia_por_fase_mes"] = normalizar_fases(r)

    def _proy(r):
        d = _primer_nodo(r)["data"]
        datos["proyeccion_mes"] = {
            "kwh_proyectado": _r(d.get("kwh_forecast"), 1),
            "kwh_mes_anterior": _r(d.get("kwh_previous"), 1),
            "variacion_pct": _r(d.get("kwh_delta"), 1),
        }

    def _cosfi(r):
        serie = _serie(r, "cos_fi")
        datos["cos_fi_mes"] = _r(serie[-1][1], 2) if serie else None

    def _rt(r):
        datos["tiempo_real"] = normalizar_tiempo_real(r)

    bloque("energia_diaria_mes", _diaria)
    bloque("energia_mensual_anio", _mensual)
    bloque("energia_por_fase", _fases)
    bloque("proyeccion_mes", _proy)
    bloque("cos_fi_mes", _cosfi)
    bloque("tiempo_real", _rt)

    datos["historico_diario"] = actualizar_diario(datos.get("energia_diaria_mes"), ultimas, tz)
    datos["avisos"] = errores
    return datos


def descargar(cfg: dict, guardar_en: Path | None) -> dict:
    email = os.environ.get("POWERMETER_EMAIL")
    password = os.environ.get("POWERMETER_PASSWORD")
    if not email or not password:
        raise SystemExit("Faltan POWERMETER_EMAIL / POWERMETER_PASSWORD en el entorno.")
    cli = ClientePowermate(cfg, email, password)
    respuestas = {}
    for nombre in ENDPOINTS_DE_DATOS:
        url = (cfg.get("endpoints") or {}).get(nombre, "")
        if not url or url.startswith("PEGAR"):
            log(f"AVISO {nombre}: sin URL en powermeter_config.json, se saltea.")
            continue
        try:
            respuestas[nombre] = cli.get(url)
            log(f"{nombre}: OK")
        except Exception as e:  # noqa: BLE001
            log(f"AVISO {nombre}: {e}")
    try:
        ruta_rt = cfg["tiempo_real_path"].format(medidor_id=cfg["medidor_id"])
        respuestas["tiempo_real"] = cli.get(ruta_rt)
        log("tiempo_real: OK")
    except Exception as e:  # noqa: BLE001
        log(f"AVISO tiempo_real: {e}")
    if guardar_en:
        guardar_en.mkdir(parents=True, exist_ok=True)
        for k, v in respuestas.items():
            if k == "tiempo_real" and isinstance(v, dict):
                v = {kk: vv for kk, vv in v.items() if kk != "token"}
            (guardar_en / f"{k}.json").write_text(json.dumps(v, ensure_ascii=False))
    return respuestas


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--desde-archivos", type=Path, help="carpeta con respuestas crudas guardadas")
    ap.add_argument("--guardar-crudos", type=Path, help="guardar las respuestas crudas en esta carpeta")
    args = ap.parse_args()

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if args.desde_archivos:
        respuestas = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in args.desde_archivos.glob("*.json")}
    else:
        respuestas = descargar(cfg, args.guardar_crudos)

    if not respuestas:
        raise SystemExit("No se obtuvo ninguna respuesta de la API.")

    previo = json.loads(SALIDA.read_text(encoding="utf-8")) if SALIDA.exists() else {}
    datos = construir(respuestas, cfg, previo)
    SALIDA.write_text(json.dumps(datos, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"data.json escrito ({SALIDA.stat().st_size / 1024:.1f} kB).")
    if len(datos["avisos"]) >= len(respuestas):
        sys.exit(1)


if __name__ == "__main__":
    main()
