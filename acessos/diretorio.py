from __future__ import annotations

import json
import os
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL_DIRETORIO = os.getenv("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")


async def consultar(ferramenta: str, argumentos: dict[str, Any] | None = None) -> Any:
    async with streamablehttp_client(URL_DIRETORIO) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            resultado = await sessao.call_tool(ferramenta, argumentos or {})

    if resultado.isError:
        raise RuntimeError(f"Consulta MCP {ferramenta} falhou.")
    if resultado.structuredContent is not None:
        return resultado.structuredContent
    for bloco in resultado.content:
        texto = getattr(bloco, "text", None)
        if texto is not None:
            return json.loads(texto)
    raise RuntimeError(f"Consulta MCP {ferramenta} não retornou conteúdo estruturado.")


async def listar_times() -> list[dict[str, Any]]:
    resultado = await consultar("listar_times")
    return resultado["times"]


async def listar_cargos() -> tuple[list[dict[str, Any]], list[str]]:
    resultado = await consultar("listar_cargos")
    return resultado["cargos"], resultado["niveis"]


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any] | None:
    resultado = await consultar(
        "consultar_colaborador",
        {"nome_ou_email": nome_ou_email},
    )
    if not resultado.get("encontrado"):
        return None
    return resultado
