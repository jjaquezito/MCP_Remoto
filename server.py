#!/usr/bin/env python3
# Football Live MCP - servidor MCP remoto sobre HTTP.
#
# Mismo protocolo JSON-RPC 2.0 que el servidor local, pero por transporte
# HTTP en lugar de stdio, y sin usar ningun SDK de MCP.
#
#     POST /mcp    recibe un mensaje JSON-RPC y devuelve la respuesta
#                  las notificaciones (sin 'id') responden 202 sin cuerpo
#     GET  /       health check para la plataforma de despliegue
#
# Consulta API-Football en vivo para la temporada en curso. La base historica
# 2010-2025 la sirve el MCP local; aqui solo vive lo volatil: calendario,
# resultados recientes, clasificacion al momento, lesiones y marcadores.
#
# Este archivo es autonomo a proposito: no importa nada del proyecto para
# poder desplegarse solo en la nube.

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any, Callable

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "football-live"
SERVER_VERSION = "0.1.0"

API_BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
# Temporada en curso segun la nomenclatura de API-Football (ano de inicio).
TEMPORADA_ACTUAL = int(os.getenv("TEMPORADA_ACTUAL", "2026"))

LIGAS = {
    39: "Premier League", 140: "La Liga", 135: "Serie A", 78: "Bundesliga",
    61: "Ligue 1", 94: "Primeira Liga", 2: "UEFA Champions League",
}

METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

app = FastAPI(title="Football Live MCP")


# ---------------------------------------------------------------------------
# Acceso a API-Football
# ---------------------------------------------------------------------------

async def api_get(endpoint: str, params: dict[str, Any]) -> list[dict]:
    # Una sola puerta hacia API-Football, con timeout y errores explicitos.
    if not API_KEY:
        raise RuntimeError("Falta API_FOOTBALL_KEY en el entorno del servidor")
    async with httpx.AsyncClient(timeout=20) as cliente:
        r = await cliente.get(
            f"{API_BASE}/{endpoint}",
            params=params,
            headers={"x-apisports-key": API_KEY},
        )
        r.raise_for_status()
        datos = r.json()
    if datos.get("errors"):
        raise RuntimeError(f"API-Football: {datos['errors']}")
    return datos.get("response") or []


def resumen_fixture(f: dict) -> dict:
    # Reduce el payload de API-Football a lo que el modelo necesita leer.
    fx, eq, goles = f.get("fixture", {}), f.get("teams", {}), f.get("goals", {})
    liga, estado = f.get("league", {}), (fx.get("status") or {})
    return {
        "fixture_id": fx.get("id"),
        "fecha": fx.get("date"),
        "liga": liga.get("name"),
        "jornada": liga.get("round"),
        "local": (eq.get("home") or {}).get("name"),
        "visita": (eq.get("away") or {}).get("name"),
        "goles_local": goles.get("home"),
        "goles_visita": goles.get("away"),
        "estado": estado.get("long"),
        "minuto": estado.get("elapsed"),
        "sede": (fx.get("venue") or {}).get("name"),
    }


# ---------------------------------------------------------------------------
# Herramientas
# ---------------------------------------------------------------------------

async def get_upcoming_matches(league_id: int, days: int = 7) -> Any:
    hoy = date.today()
    datos = await api_get("fixtures", {
        "league": league_id, "season": TEMPORADA_ACTUAL,
        "from": hoy.isoformat(), "to": (hoy + timedelta(days=days)).isoformat(),
    })
    return {
        "liga": LIGAS.get(league_id, str(league_id)),
        "desde": hoy.isoformat(),
        "hasta": (hoy + timedelta(days=days)).isoformat(),
        "partidos": [resumen_fixture(f) for f in datos],
    }


async def get_recent_results(league_id: int, days: int = 7) -> Any:
    hoy = date.today()
    datos = await api_get("fixtures", {
        "league": league_id, "season": TEMPORADA_ACTUAL,
        "from": (hoy - timedelta(days=days)).isoformat(), "to": hoy.isoformat(),
        "status": "FT",
    })
    return {
        "liga": LIGAS.get(league_id, str(league_id)),
        "ultimos_dias": days,
        "resultados": [resumen_fixture(f) for f in datos],
    }


async def get_current_standings(league_id: int) -> Any:
    datos = await api_get("standings", {"league": league_id, "season": TEMPORADA_ACTUAL})
    if not datos:
        return {"nota": f"Sin clasificacion publicada para {LIGAS.get(league_id)} {TEMPORADA_ACTUAL}"}
    tabla = []
    for grupo in (datos[0].get("league") or {}).get("standings") or []:
        for fila in grupo:
            tabla.append({
                "posicion": fila.get("rank"),
                "equipo": (fila.get("team") or {}).get("name"),
                "puntos": fila.get("points"),
                "jugados": (fila.get("all") or {}).get("played"),
                "ganados": (fila.get("all") or {}).get("win"),
                "empatados": (fila.get("all") or {}).get("draw"),
                "perdidos": (fila.get("all") or {}).get("lose"),
                "diferencia": fila.get("goalsDiff"),
                "racha": fila.get("form"),
            })
    return {"liga": LIGAS.get(league_id), "temporada": TEMPORADA_ACTUAL, "tabla": tabla}


async def get_current_injuries(team_id: int) -> Any:
    datos = await api_get("injuries", {"team": team_id, "season": TEMPORADA_ACTUAL})
    return {
        "team_id": team_id,
        "lesionados": [{
            "jugador": (i.get("player") or {}).get("name"),
            "tipo": (i.get("player") or {}).get("type"),
            "razon": (i.get("player") or {}).get("reason"),
            "fecha": (i.get("fixture") or {}).get("date"),
        } for i in datos],
    }


async def get_live_matches() -> Any:
    datos = await api_get("fixtures", {"live": "all"})
    partidos = [resumen_fixture(f) for f in datos
                if (f.get("league") or {}).get("id") in LIGAS]
    return {"en_vivo": partidos, "total": len(partidos)}


async def search_team_live(query: str) -> Any:
    datos = await api_get("teams", {"search": query})
    return [{
        "team_id": (d.get("team") or {}).get("id"),
        "nombre": (d.get("team") or {}).get("name"),
        "pais": (d.get("team") or {}).get("country"),
    } for d in datos[:10]]


async def get_current_squad(team_id: int) -> Any:
    datos = await api_get("players/squads", {"team": team_id})
    if not datos:
        return {"team_id": team_id, "jugadores": []}
    entrada = datos[0]
    equipo = entrada.get("team") or {}
    return {
        "team_id": team_id,
        "equipo": equipo.get("name"),
        "escudo": equipo.get("logo"),
        "jugadores": [{
            "player_id": j.get("id"),
            "nombre": j.get("name"),
            "edad": j.get("age"),
            "dorsal": j.get("number"),
            "posicion": j.get("position"),
            "foto": j.get("photo"),
        } for j in entrada.get("players") or []],
    }


HANDLERS: dict[str, Callable] = {
    "get_upcoming_matches": get_upcoming_matches,
    "get_recent_results": get_recent_results,
    "get_current_standings": get_current_standings,
    "get_current_injuries": get_current_injuries,
    "get_live_matches": get_live_matches,
    "search_team_live": search_team_live,
    "get_current_squad": get_current_squad,
}

LIGAS_DESC = ", ".join(f"{k}={v}" for k, v in LIGAS.items())

TOOLS = [
    {
        "name": "get_upcoming_matches",
        "description": (
            f"Proximos partidos de una liga en los siguientes dias, desde "
            f"API-Football en vivo. Temporada actual {TEMPORADA_ACTUAL}-"
            f"{TEMPORADA_ACTUAL+1}. Ligas: {LIGAS_DESC}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "league_id": {"type": "integer"},
                "days": {"type": "integer", "default": 7},
            },
            "required": ["league_id"],
        },
    },
    {
        "name": "get_recent_results",
        "description": (
            "Resultados finalizados de los ultimos dias en una liga. Datos "
            "actuales, no historicos."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "league_id": {"type": "integer"},
                "days": {"type": "integer", "default": 7},
            },
            "required": ["league_id"],
        },
    },
    {
        "name": "get_current_standings",
        "description": "Clasificacion actualizada al momento de la temporada en curso.",
        "inputSchema": {
            "type": "object",
            "properties": {"league_id": {"type": "integer"}},
            "required": ["league_id"],
        },
    },
    {
        "name": "get_current_injuries",
        "description": "Jugadores lesionados o sancionados de un equipo en la temporada actual.",
        "inputSchema": {
            "type": "object",
            "properties": {"team_id": {"type": "integer"}},
            "required": ["team_id"],
        },
    },
    {
        "name": "get_live_matches",
        "description": "Partidos jugandose en este momento en las siete competiciones cubiertas.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "search_team_live",
        "description": (
            "Busca un equipo en API-Football y devuelve su team_id actual. "
            "Usar cuando se necesite un id para las herramientas en vivo."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_current_squad",
        "description": (
            "Plantilla actual completa de un equipo, jugador por jugador, "
            "con dorsal, posicion, edad y foto. Siempre devuelve la "
            "plantilla vigente ahora mismo, no hace falta indicar "
            "temporada."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"team_id": {"type": "integer"}},
            "required": ["team_id"],
        },
    },
]


# ---------------------------------------------------------------------------
# Capa JSON-RPC sobre HTTP
# ---------------------------------------------------------------------------

def ok(rid: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def err(rid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


@app.get("/")
async def health() -> dict:
    # La plataforma de despliegue consulta esto para saber si el servicio vive.
    return {
        "servidor": SERVER_NAME,
        "version": SERVER_VERSION,
        "protocolo": PROTOCOL_VERSION,
        "endpoint_mcp": "/mcp",
        "herramientas": len(TOOLS),
        "api_key_configurada": bool(API_KEY),
    }


@app.post("/mcp")
async def mcp(request: Request) -> Response:
    try:
        mensaje = await request.json()
    except Exception:
        return JSONResponse(err(None, -32700, "JSON invalido"), status_code=400)

    metodo = mensaje.get("method")
    rid = mensaje.get("id")

    # Notificacion: sin 'id' y sin respuesta. 202 es lo que indica el
    # transporte HTTP de MCP para un mensaje aceptado sin cuerpo.
    if rid is None:
        return Response(status_code=202)

    if metodo == "initialize":
        return JSONResponse(ok(rid, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }))

    if metodo == "ping":
        return JSONResponse(ok(rid, {}))

    if metodo == "tools/list":
        return JSONResponse(ok(rid, {"tools": TOOLS}))

    if metodo == "tools/call":
        params = mensaje.get("params") or {}
        nombre = params.get("name")
        handler = HANDLERS.get(nombre)
        if handler is None:
            return JSONResponse(ok(rid, {
                "content": [{"type": "text", "text": f"Herramienta desconocida: {nombre}"}],
                "isError": True,
            }))
        try:
            import json as _json
            resultado = await handler(**(params.get("arguments") or {}))
            texto = _json.dumps(resultado, ensure_ascii=False, indent=2, default=str)
            return JSONResponse(ok(rid, {"content": [{"type": "text", "text": texto}]}))
        except TypeError as exc:
            return JSONResponse(ok(rid, {
                "content": [{"type": "text", "text": f"Argumentos invalidos: {exc}"}],
                "isError": True,
            }))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(ok(rid, {
                "content": [{"type": "text", "text": f"Error en {nombre}: {exc}"}],
                "isError": True,
            }))

    return JSONResponse(err(rid, METHOD_NOT_FOUND, f"Metodo no soportado: {metodo}"))


if __name__ == "__main__":
    import uvicorn
    # Render entrega el puerto en la variable PORT.
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
