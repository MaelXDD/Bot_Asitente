"""Herramientas nuevas del asistente de Master Tech: envíos, tiempos de entrega, recojo y estado del pedido.

Se registran desde project.py con register_envios(). Todas son de LECTURA.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Optional
from zoneinfo import ZoneInfo

from bot_core.tools import ToolContext, ToolError, ToolRegistry

from . import catalog as cat
from .envios import EnviosReader, estimar

Km = Annotated[float, "distancia en km desde la tienda hasta la dirección de entrega"]
Monto = Annotated[float, "monto de la compra en soles (S/)"]
NumeroOrden = Annotated[str, "número de orden del pedido, tal como aparece en mis_compras"]


def _fmt(d) -> str:
    return d.strftime("%d/%m/%Y")


def register_envios(reg: ToolRegistry, api, envios: EnviosReader) -> None:

    # ----------------------------------------------------------------- públicas (sin sesión)
    @reg.tool("Tarifas de envío, envío gratis y fecha ESTIMADA de entrega, calculada con la hora actual, el día de "
              "preparación y los días no laborables. Si das la distancia en km devuelve la tarifa que corresponde; "
              "si no, lista todas las tarifas por rango de distancia. Con 'monto_compra' indica si el envío sería gratis.",
              guest=True)
    async def consultar_envio(ctx: ToolContext, distancia_km: Optional[Km] = None,
                              monto_compra: Optional[Monto] = None) -> dict:
        tarifas, cfg = await envios.tarifas(), await envios.config()
        if not tarifas or cfg is None:
            raise ToolError("No pude consultar la información de envíos ahora mismo. Inténtalo en un momento.")
        ahora = datetime.now(ZoneInfo(cfg["zona_horaria"]))
        feriados = await envios.no_laborables(ahora.date())

        def armar(t: dict) -> dict:
            gratis = bool(monto_compra and t["gratis_desde"] and monto_compra >= t["gratis_desde"])
            desde, hasta = estimar(ahora, cfg, t, feriados)
            out = {
                "zona": t["nombre"],
                "rango_km": f"{t['desde_km']:g} a {t['hasta_km']:g} km" if t["hasta_km"] is not None
                else f"desde {t['desde_km']:g} km",
                "costo": "Gratis" if gratis else cat.soles(t["costo"]),
                "dias_de_entrega": f"{t['dias_min']} a {t['dias_max']} días hábiles",
                "entrega_estimada": f"entre el {_fmt(desde)} y el {_fmt(hasta)}",
            }
            if t["gratis_desde"] and not gratis:
                out["envio_gratis_desde"] = cat.soles(t["gratis_desde"])
            return out

        if distancia_km is None:
            return {"tarifas": [armar(t) for t in tarifas],
                    "nota": "La fecha es una estimación si compra hoy. La tarifa depende de la distancia a la dirección de entrega."}
        t = next((t for t in tarifas if t["desde_km"] <= distancia_km and
                  (t["hasta_km"] is None or distancia_km <= t["hasta_km"])), None)
        if t is None:
            raise ToolError("Esa distancia está fuera de las zonas de envío. Para más información: soporte@mastertech.pe.")
        return {"envio": armar(t)}

    @reg.tool("Puntos donde el cliente puede recoger su compra (nombre y dirección).", guest=True)
    async def puntos_de_recojo(ctx: ToolContext) -> dict:
        puntos = await envios.puntos_recojo()
        if puntos is None:
            raise ToolError("No pude consultar los puntos de recojo ahora mismo.")
        if not puntos:
            return {"puntos": [], "nota": "Por ahora no hay puntos de recojo habilitados."}
        return {"puntos": puntos}

    # ----------------------------------------------------------------- privada (requiere sesión)
    @reg.tool("Estado y fecha estimada de entrega de UN pedido del cliente en sesión, con su tipo de comprobante. "
              "Si no das 'numero_orden' usa el pedido más reciente.")
    async def estado_de_mi_pedido(ctx: ToolContext, numero_orden: Optional[NumeroOrden] = None) -> dict:
        pedidos = sorted(await api.pedidos(ctx.token), key=lambda v: str(v.get("fecha") or ""), reverse=True)
        if not pedidos:
            return {"nota": "El cliente aún no tiene compras."}
        v = next((p for p in pedidos if numero_orden and str(p.get("numeroOrden")) == numero_orden.strip()), None) \
            if numero_orden else pedidos[0]
        if v is None:
            raise ToolError("No encontré ese número de orden entre tus compras.")
        # Campos tomados de VentaDTO. No se devuelven RUC, dirección, teléfono ni correo.
        costo = v.get("costoEnvio")
        out = {
            "numero_orden": v.get("numeroOrden"), "fecha": cat.fecha_corta(v.get("fecha")),
            "estado": v.get("estado"), "tipo_entrega": v.get("tipoEntrega"),
            "costo_envio": cat.soles(costo) if costo is not None else None,
            "punto_de_recojo": v.get("puntoRepartoNombre"),
            "fecha_estimada_entrega": cat.fecha_corta(v.get("fechaEstimadaEntrega")) or None,
            "fecha_entrega_real": cat.fecha_corta(v.get("fechaEntregaReal")) or None,
            "comprobante": v.get("tipoComprobante"),
            "fecha_anulacion": cat.fecha_corta(v.get("fechaAnulacion")) or None,
            "motivo_anulacion": v.get("motivoAnulacion"),
        }
        return {k: val for k, val in out.items() if val}

    @reg.tool("Pedidos del cliente en sesión que aún no se han entregado ni anulado, con estado, tipo de entrega "
              "(domicilio o recojo), punto de recojo y fecha estimada, ordenados del que llega primero al que llega "
              "después. Úsala cuando pregunte cuál de sus pedidos llega primero o cuáles tiene pendientes.")
    async def mis_entregas_pendientes(ctx: ToolContext) -> dict:
        pedidos = await api.pedidos(ctx.token)
        cerrados = {"entregado", "anulado", "cancelado", "reembolsado"}
        pendientes = [v for v in pedidos
                      if str(v.get("estado") or "").lower() not in cerrados
                      and not v.get("fechaEntregaReal") and not v.get("fechaAnulacion")]
        if not pendientes:
            return {"entregas": [], "nota": "El cliente no tiene pedidos pendientes de entrega."}
        # primero los que tienen fecha estimada (de la más próxima a la más lejana); sin fecha, al final
        pendientes.sort(key=lambda v: (not v.get("fechaEstimadaEntrega"), str(v.get("fechaEstimadaEntrega") or "")))
        return {"total_pendientes": len(pendientes),
                "entregas": [_limpio({
                    "numero_orden": v.get("numeroOrden"), "estado": v.get("estado"),
                    "tipo_entrega": v.get("tipoEntrega"), "punto_de_recojo": v.get("puntoRepartoNombre"),
                    "fecha_estimada": cat.fecha_corta(v.get("fechaEstimadaEntrega")) or None,
                }) for v in pendientes[:10]]}

    # Estas dos usan endpoints que Spring YA tiene en MeRestController: /me/reembolsos y /me/pedidos/{id}/seguimiento
    # (api.reembolsos y api.seguimiento, métodos nuevos de backend.py con caché por token).
    @reg.tool("Solicitudes de reembolso del cliente en sesión: pedido, estado (pendiente, aprobada o rechazada), "
              "motivo y fechas. Solo consulta: el bot no puede pedir ni resolver reembolsos; el cliente los pide "
              "desde su historial de compras en la web.")
    async def mis_reembolsos(ctx: ToolContext) -> dict:
        datos = await api.reembolsos(ctx.token)
        if not datos:
            return {"solicitudes": [], "nota": "El cliente no tiene solicitudes de reembolso."}
        # Nombres de campo supuestos de SolicitudReembolsoDTO; si alguno no existe, simplemente no aparece.
        # No se devuelve la nota interna del administrador.
        return {"solicitudes": [_limpio({
            "pedido": s.get("numeroOrden") or s.get("ventaId"),
            "estado": s.get("estado"), "motivo": s.get("motivo"),
            "fecha_solicitud": _fecha_hora(s.get("fechaSolicitud")),
            "fecha_resolucion": _fecha_hora(s.get("fechaResolucion")),
        }) for s in datos]}

    @reg.tool("Seguimiento de UN pedido del cliente en sesión: por qué estados pasó y cuándo. "
              "Si no das 'numero_orden' usa el pedido más reciente.")
    async def seguimiento_de_mi_pedido(ctx: ToolContext, numero_orden: Optional[NumeroOrden] = None) -> dict:
        pedidos = sorted(await api.pedidos(ctx.token), key=lambda v: str(v.get("fecha") or ""), reverse=True)
        if not pedidos:
            return {"nota": "El cliente aún no tiene compras."}
        v = next((p for p in pedidos if str(p.get("numeroOrden")) == numero_orden.strip()), None) \
            if numero_orden else pedidos[0]
        if v is None:
            raise ToolError("No encontré ese número de orden entre tus compras.")
        eventos = await api.seguimiento(ctx.token, v["id"])
        # No se devuelven el usuario ni la nota interna de cada evento.
        return {"numero_orden": v.get("numeroOrden"), "estado_actual": v.get("estado"),
                "eventos": [_limpio({"estado": e.get("estado"), "fecha": _fecha_hora(e.get("fecha"))})
                            for e in eventos]}


def _limpio(d: dict) -> dict:
    return {k: val for k, val in d.items() if val}


def _fecha_hora(iso) -> str | None:
    try:
        return datetime.fromisoformat(str(iso)[:19]).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return None