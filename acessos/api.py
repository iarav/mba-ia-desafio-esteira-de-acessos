from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.genai.errors import APIError
import httpx
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, Field, StrictBool

load_dotenv()

from acessos.orquestracao import (  # noqa: E402
    aprovar_sensiveis,
    continuar_com_pedido,
    extrair_resposta_dado,
    iniciar_pedido,
)
from acessos.persistencia import (  # noqa: E402
    atualizar_pedido,
    concluir_pendencia,
    criar_pedido,
    definir_pendencia,
    inicializar,
    obter_pedido,
    obter_trilha,
    registrar,
)


class PedidoEntrada(BaseModel):
    texto: str = Field(min_length=1)


class RespostaEntrada(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


class Aprovacao(BaseModel):
    aprovado: StrictBool


@asynccontextmanager
async def lifespan(_: FastAPI):
    inicializar()
    yield


app = FastAPI(
    title="Esteira de acessos Nimbus",
    description="API de admissão e desligamento com política e auditoria persistentes.",
    lifespan=lifespan,
)


def _objeto_publico(registro: dict[str, Any]) -> dict[str, Any]:
    pedido = registro["pedido"]
    if pedido is not None:
        pedido = {chave: valor for chave, valor in pedido.items() if chave != "email"}
    return {
        "pedido_id": registro["pedido_id"],
        "situacao": registro["situacao"],
        "pendencia": registro["pendencia"],
        "pedido": pedido,
        "acessos": registro["acessos"],
    }


def _registrar_falha(pedido_id: str, erro: Exception) -> None:
    mensagem = f"{type(erro).__name__}: {erro}"
    atualizar_pedido(pedido_id, situacao="falhou", falha=mensagem)
    definir_pendencia(pedido_id, None)
    registrar(pedido_id, "pedido_falhou", {"erro": mensagem})


async def _executar_com_falhas_registradas(pedido_id: str, operacao: Any) -> None:
    try:
        await operacao
    except (APIError, McpError, httpx.HTTPError, RuntimeError, ValueError, LookupError) as erro:
        _registrar_falha(pedido_id, erro)


@app.post("/pedidos", status_code=201)
async def abrir_pedido(entrada: PedidoEntrada) -> dict[str, Any]:
    pedido_id = str(uuid.uuid4())
    criar_pedido(pedido_id, entrada.texto)
    await _executar_com_falhas_registradas(
        pedido_id,
        iniciar_pedido(pedido_id, entrada.texto),
    )
    registro = obter_pedido(pedido_id)
    if registro is None:
        raise HTTPException(status_code=500, detail="O pedido não foi persistido.")
    return _objeto_publico(registro)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(
    pedido_id: str,
    entrada: RespostaEntrada,
) -> dict[str, Any]:
    registro = obter_pedido(pedido_id)
    if registro is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    pendencia = registro["pendencia"]
    if pendencia is None or pendencia["id"] != entrada.pendencia_id:
        raise HTTPException(status_code=409, detail="Não existe pendência com esse id.")

    if pendencia["tipo"] == "dado_faltante":
        texto = entrada.resposta.get("texto")
        if not isinstance(texto, str) or not texto.strip():
            raise HTTPException(
                status_code=422,
                detail="A resposta à pendência de dado deve conter texto.",
            )
        try:
            pedido_extraido = await extrair_resposta_dado(
                pedido_id,
                pendencia,
                texto.strip(),
            )
        except (APIError, McpError, httpx.HTTPError, RuntimeError, ValueError) as erro:
            raise HTTPException(status_code=502, detail=str(erro)) from erro
        if not concluir_pendencia(pedido_id, entrada.pendencia_id):
            raise HTTPException(status_code=409, detail="A pendência já foi respondida.")
        registrar(
            pedido_id,
            "resposta_rh",
            {"pendencia_id": entrada.pendencia_id, "resposta": texto.strip()},
        )
        await _executar_com_falhas_registradas(
            pedido_id,
            continuar_com_pedido(pedido_id, pedido_extraido),
        )
    elif pendencia["tipo"] == "aprovacao":
        try:
            resposta = Aprovacao.model_validate(entrada.resposta)
        except ValueError as erro:
            raise HTTPException(
                status_code=422,
                detail='A resposta de aprovação deve ser {"aprovado": true|false}.',
            ) from erro
        if not concluir_pendencia(pedido_id, entrada.pendencia_id):
            raise HTTPException(status_code=409, detail="A pendência já foi respondida.")
        registrar(
            pedido_id,
            "resposta_gestor",
            {"pendencia_id": entrada.pendencia_id, "aprovado": resposta.aprovado},
        )
        await _executar_com_falhas_registradas(
            pedido_id,
            aprovar_sensiveis(pedido_id, resposta.aprovado),
        )
    else:
        raise HTTPException(status_code=409, detail="Tipo de pendência desconhecido.")

    atualizado = obter_pedido(pedido_id)
    if atualizado is None:
        raise HTTPException(status_code=500, detail="O pedido não foi persistido.")
    return _objeto_publico(atualizado)


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> dict[str, Any]:
    registro = obter_pedido(pedido_id)
    if registro is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return _objeto_publico(registro)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    if obter_pedido(pedido_id) is None:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return obter_trilha(pedido_id)


def main() -> None:
    import uvicorn

    uvicorn.run("acessos.api:app", host="127.0.0.1", port=8000)
