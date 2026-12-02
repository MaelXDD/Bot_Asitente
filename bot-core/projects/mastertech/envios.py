"""Lectura (solo lectura) de las tablas de envío de Master Tech y cálculo de la entrega estimada.

Igual que SpecsReader: Spring no expone estas tablas al bot, así que se leen de Postgres con el pool que ya existe.
Si la consulta falla devuelve None y la herramienta responde con un error amable (nunca inventa datos).
"""
from __future__ import annotations

import logging
from datetime import date, time, timedelta, datetime

log = logging.getLogger("projects.mastertech.envios")

# Días que cuentan como hábiles. AJUSTA ESTO igual que lo hace Spring al calcular ventas.fecha_estimada_entrega
# (0 = lunes ... 6 = domingo). Aquí se asume lunes a viernes.
DIAS_HABILES = {0, 1, 2, 3, 4}


def _f(x) -> float | None:
    return None if x is None else float(x)


class EnviosReader:
    def __init__(self) -> None:
        self.pool = None

    async def _filas(self, sql: str, params: tuple = ()) -> list[tuple] | None:
        if self.pool is None:
            return None
        try:
            async with self.pool.connection() as c:
                cur = await c.execute(sql, params)
                return await cur.fetchall()
        except Exception:                           # noqa: BLE001
            log.warning("No se pudo leer la información de envíos", exc_info=True)
            return None

    async def tarifas(self) -> list[dict] | None:
        rows = await self._filas(
            """select nombre, distancia_desde_km, distancia_hasta_km, costo, envio_gratis_desde,
                      dias_entrega_min, dias_entrega_max
               from public.tarifas_envio where activo order by distancia_desde_km""")
        if rows is None:
            return None
        return [{"nombre": n, "desde_km": _f(d), "hasta_km": _f(h), "costo": _f(c), "gratis_desde": _f(g),
                 "dias_min": int(dm or 0), "dias_max": int(dx or 0)} for n, d, h, c, g, dm, dx in rows]

    async def config(self) -> dict | None:
        rows = await self._filas(
            "select hora_corte, dias_preparacion, zona_horaria from public.config_envio order by id limit 1")
        if not rows:
            return None
        hora, prep, zona = rows[0]
        return {"hora_corte": hora if isinstance(hora, time) else time(17, 0),
                "dias_preparacion": int(prep or 0), "zona_horaria": zona or "America/Lima"}

    async def no_laborables(self, desde: date) -> set[date]:
        rows = await self._filas("select fecha from public.dias_no_laborables where fecha >= %s", (desde,))
        return {r[0] for r in rows or []}

    async def puntos_recojo(self) -> list[dict] | None:
        rows = await self._filas(
            "select nombre, direccion from public.puntos_reparto where activo and permite_recojo order by nombre")
        if rows is None:
            return None
        return [{"nombre": n, "direccion": d} for n, d in rows]


# ----------------------------------------------------------------------------- lógica pura
def sumar_dias_habiles(inicio: date, n: int, feriados: set[date]) -> date:
    d = inicio
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() in DIAS_HABILES and d not in feriados:
            n -= 1
    return d


def estimar(ahora: datetime, cfg: dict, tarifa: dict, feriados: set[date]) -> tuple[date, date]:
    """(fecha mínima, fecha máxima) de entrega si el cliente compra `ahora`.

    Si ya pasó la hora de corte, o hoy no es día hábil, el conteo arranca el siguiente día hábil."""
    base = ahora.date()
    if ahora.time() >= cfg["hora_corte"] or base.weekday() not in DIAS_HABILES or base in feriados:
        base = sumar_dias_habiles(base, 1, feriados)
    listo = sumar_dias_habiles(base, cfg["dias_preparacion"], feriados)
    return (sumar_dias_habiles(listo, tarifa["dias_min"], feriados),
            sumar_dias_habiles(listo, tarifa["dias_max"], feriados))