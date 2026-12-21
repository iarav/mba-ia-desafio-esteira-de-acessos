from __future__ import annotations

import os
from typing import Literal

from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams
from pydantic import BaseModel, Field

load_dotenv()


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None,
        description="admissao ou desligamento",
    )
    pessoa: str | None = Field(default=None, description="Nome completo da pessoa")
    time: str | None = Field(default=None, description="ID do time no diretório")
    cargo: str | None = Field(default=None, description="ID do cargo no diretório")
    nivel: str | None = Field(default=None, description="ID do nível no diretório")


def criar_agente_pedido() -> Agent:
    diretorio_url = os.getenv(
        "NIMBUS_DIRETORIO_URL",
        "http://localhost:8765/mcp",
    )
    diretorio = McpToolset(
        connection_params=StreamableHTTPConnectionParams(url=diretorio_url),
        tool_filter=[
            "listar_times",
            "consultar_time",
            "listar_cargos",
            "consultar_colaborador",
        ],
    )
    return Agent(
        name="leitor_pedido_nimbus",
        model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        description="Extrai o pedido de RH em texto livre.",
        instruction="""Você interpreta pedidos de admissão e desligamento da Nimbus.

Use o diretório MCP para confirmar nomes, times, cargos, níveis e colaboradores.
Nunca leia arquivos ou invente dados.

Extraia somente os dados presentes ou confirmados no diretório.
Para admissão, informe tipo="admissao", pessoa, time, cargo e nivel.
Para desligamento, informe tipo="desligamento" e pessoa.
Quando houver dado ausente ou não encontrado no diretório, use null.
Não transforme cargo ou nível em outro valor sem confirmação no diretório.
Se receber uma conversa com respostas do RH, preserve os dados já informados
e use a resposta mais recente para completar ou corrigir o campo solicitado.
""",
        tools=[diretorio],
        output_schema=PedidoExtraido,
    )


agente_pedido = criar_agente_pedido()
