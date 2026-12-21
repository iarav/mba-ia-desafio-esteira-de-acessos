from __future__ import annotations

import json
import re
import unicodedata
import uuid
from typing import Any

from google.adk.runners import InMemoryRunner
from google.genai import types

from acessos.agente import PedidoExtraido, criar_agente_pedido
from acessos.diretorio import consultar_colaborador, listar_cargos, listar_times
from acessos.persistencia import (
    atualizar_pedido,
    definir_pendencia,
    obter_pedido,
    obter_trilha,
    registrar,
)
from acessos.sistemas import provisionar_admissao, revogar_acessos


async def extrair_pedido(texto: str) -> PedidoExtraido:
    runner = InMemoryRunner(agent=criar_agente_pedido(), app_name="nimbus-esteira")
    user_id = "rh"
    session_id = uuid.uuid4().hex
    final = None
    try:
        await runner.session_service.create_session(
            app_name=runner.app_name,
            user_id=user_id,
            session_id=session_id,
        )
        async for evento in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=types.Content(
                role="user",
                parts=[types.Part(text=texto)],
            ),
        ):
            if evento.is_final_response() and evento.content:
                final = evento.content
    finally:
        await runner.close()

    if final is None:
        raise RuntimeError("O agente não produziu resposta final.")
    textos = [parte.text for parte in final.parts if parte.text]
    if not textos:
        raise RuntimeError("A resposta final do agente não contém JSON.")
    return PedidoExtraido.model_validate_json("\n".join(textos))


def _normalizar(valor: str) -> str:
    texto = unicodedata.normalize("NFKD", valor.casefold().strip())
    sem_acentos = "".join(caractere for caractere in texto if not unicodedata.combining(caractere))
    return re.sub(r"[^a-z0-9]+", " ", sem_acentos).strip()


def _email_por_nome(nome: str) -> str:
    partes = re.findall(r"[a-z0-9]+", _normalizar(nome))
    if len(partes) < 2:
        raise ValueError("Informe nome e sobrenome para formar o e-mail corporativo.")
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


def _mapear_item(valor: str | None, itens: list[dict[str, Any]]) -> str | None:
    if valor is None:
        return None
    procurado = _normalizar(valor)
    for item in itens:
        identificador = _normalizar(item["id"])
        nome = _normalizar(item.get("nome", item["id"]))
        if procurado in (identificador, nome):
            return item["id"]
    return None


def _mapear_resposta_direta(
    campo: str,
    texto: str,
    pedido: PedidoExtraido,
    times: list[dict[str, Any]],
    cargos: list[dict[str, Any]],
    niveis: list[str],
) -> PedidoExtraido:
    normalizado = _normalizar(texto)
    dados = pedido.model_dump()
    if campo == "tipo":
        if any(palavra in normalizado for palavra in ("desligamento", "demissao", "desligar")):
            dados["tipo"] = "desligamento"
        elif any(palavra in normalizado for palavra in ("admissao", "contratacao", "admitir")):
            dados["tipo"] = "admissao"
    elif campo == "pessoa":
        dados["pessoa"] = texto.strip()
    elif campo == "time":
        for time in times:
            if _normalizar(time["id"]) in normalizado or _normalizar(time["nome"]) in normalizado:
                dados["time"] = time["id"]
                break
    elif campo == "cargo":
        for cargo in cargos:
            if _normalizar(cargo["id"]) in normalizado or _normalizar(cargo["nome"]) in normalizado:
                dados["cargo"] = cargo["id"]
                break
    elif campo == "nivel":
        for nivel in niveis:
            if _normalizar(nivel) in normalizado:
                dados["nivel"] = nivel
                break
    return PedidoExtraido.model_validate(dados)


def _nova_pendencia(campo: str, mensagem: str) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "tipo": "dado_faltante",
        "campo": campo,
        "mensagem": mensagem,
    }


async def _pedir_dado(
    pedido_id: str,
    pedido: PedidoExtraido,
    campo: str,
    mensagem: str,
) -> dict[str, Any]:
    dados = pedido.model_dump()
    atualizar_pedido(pedido_id, pedido=dados, situacao="aguardando_resposta")
    pendencia = _nova_pendencia(campo, mensagem)
    definir_pendencia(pedido_id, pendencia)
    registrar(pedido_id, "pergunta_rh", pendencia)
    return pendencia


async def _validar_e_continuar(
    pedido_id: str,
    pedido: PedidoExtraido,
) -> dict[str, Any] | None:
    if pedido.tipo is None:
        return await _pedir_dado(pedido_id, pedido, "tipo", "O pedido é uma admissão ou um desligamento?")
    if not pedido.pessoa or not pedido.pessoa.strip():
        return await _pedir_dado(pedido_id, pedido, "pessoa", "Qual é o nome completo da pessoa?")

    if pedido.tipo == "admissao":
        times = await listar_times()
        cargos, niveis = await listar_cargos()
        time_id = _mapear_item(pedido.time, times)
        if time_id is None:
            nomes = ", ".join(time["nome"] for time in times)
            return await _pedir_dado(
                pedido_id,
                pedido,
                "time",
                f"Qual é o time da pessoa? Times válidos: {nomes}.",
            )
        cargo_id = _mapear_item(pedido.cargo, cargos)
        if cargo_id is None:
            nomes = ", ".join(cargo["nome"] for cargo in cargos)
            return await _pedir_dado(
                pedido_id,
                pedido,
                "cargo",
                f"Qual é o cargo da pessoa? Cargos válidos: {nomes}.",
            )
        nivel = next(
            (item for item in niveis if pedido.nivel and _normalizar(item) == _normalizar(pedido.nivel)),
            None,
        )
        if nivel is None:
            return await _pedir_dado(
                pedido_id,
                pedido,
                "nivel",
                f"Qual é o nível da pessoa? Níveis válidos: {', '.join(niveis)}.",
            )

        colaborador = await consultar_colaborador(pedido.pessoa)
        if colaborador is not None:
            return await _falhar(
                pedido_id,
                f"A pessoa {pedido.pessoa} já consta no diretório; readmissão está fora do escopo.",
            )
        email = _email_por_nome(pedido.pessoa)
        dados = pedido.model_dump()
        dados.update({"time": time_id, "cargo": cargo_id, "nivel": nivel, "email": email})
        pedido_com_email = PedidoExtraido.model_validate({k: v for k, v in dados.items() if k != "email"})
        pedido_publico = {**pedido_com_email.model_dump(), "email": email}
        atualizar_pedido(pedido_id, pedido=pedido_publico, situacao="aguardando_resposta")
        registrar(pedido_id, "pedido_estruturado", pedido_publico)
        pendencia = await provisionar_admissao(
            pedido_id,
            pedido_publico,
            decisao_sensivel=None,
        )
        if pendencia is None:
            definir_pendencia(pedido_id, None)
            atualizar_pedido(pedido_id, situacao="concluido")
            registrar(pedido_id, "pedido_concluido", {"tipo": "admissao"})
        return pendencia

    colaborador = await consultar_colaborador(pedido.pessoa)
    if colaborador is None:
        return await _pedir_dado(
            pedido_id,
            pedido,
            "pessoa",
            f"Não encontrei {pedido.pessoa} no diretório. Informe o nome ou e-mail cadastrado.",
        )
    pedido_publico = {
        "tipo": "desligamento",
        "pessoa": colaborador["nome"],
    }
    atualizar_pedido(pedido_id, pedido=pedido_publico, situacao="aguardando_resposta")
    registrar(pedido_id, "pedido_estruturado", {**pedido_publico, "email": colaborador["email"]})
    await revogar_acessos(pedido_id, colaborador["email"])
    definir_pendencia(pedido_id, None)
    atualizar_pedido(pedido_id, situacao="concluido")
    registrar(pedido_id, "pedido_concluido", {"tipo": "desligamento"})
    return None


async def _falhar(pedido_id: str, mensagem: str) -> None:
    atualizar_pedido(
        pedido_id,
        situacao="falhou",
        falha=mensagem,
    )
    definir_pendencia(pedido_id, None)
    registrar(pedido_id, "pedido_falhou", {"erro": mensagem})
    return None


async def iniciar_pedido(pedido_id: str, texto: str) -> dict[str, Any] | None:
    registrar(pedido_id, "pedido_recebido", {"texto": texto})
    extraido = await extrair_pedido(texto)
    registrar(pedido_id, "pedido_extraido", extraido.model_dump())
    return await _validar_e_continuar(pedido_id, extraido)


async def extrair_resposta_dado(
    pedido_id: str,
    pendencia: dict[str, Any],
    resposta: str,
) -> PedidoExtraido:
    pedido_salvo = obter_pedido(pedido_id)
    if pedido_salvo is None:
        raise LookupError("Pedido não encontrado.")
    anteriores = [
        item["detalhe"]["resposta"]
        for item in obter_trilha(pedido_id)
        if item["etapa"] == "resposta_rh"
    ]
    conversa = {
        "pedido_original": pedido_salvo["texto"],
        "dados_extraidos": pedido_salvo["pedido"],
        "respostas_anteriores": anteriores,
        "pergunta_atual": pendencia["mensagem"],
        "resposta_atual": resposta,
    }
    extraido = await extrair_pedido(
        "Complete os dados do pedido com esta conversa do RH:\n"
        + json.dumps(conversa, ensure_ascii=False)
    )
    times = await listar_times()
    cargos, niveis = await listar_cargos()
    extraido = _mapear_resposta_direta(
        pendencia["campo"],
        resposta,
        extraido,
        times,
        cargos,
        niveis,
    )
    return extraido


async def continuar_com_pedido(
    pedido_id: str,
    pedido: PedidoExtraido,
) -> dict[str, Any] | None:
    registrar(pedido_id, "pedido_extraido", pedido.model_dump())
    return await _validar_e_continuar(pedido_id, pedido)


async def aprovar_sensiveis(pedido_id: str, aprovado: bool) -> None:
    pedido_salvo = obter_pedido(pedido_id)
    if pedido_salvo is None or pedido_salvo["pedido"] is None:
        raise LookupError("Pedido estruturado não encontrado.")
    registrar(pedido_id, "decisao_gestor", {"aprovado": aprovado})
    if aprovado:
        pendencia = await provisionar_admissao(
            pedido_id,
            pedido_salvo["pedido"],
            decisao_sensivel=True,
        )
        if pendencia is not None:
            raise RuntimeError("O workflow retornou nova pendência após aprovação.")
    else:
        from acessos.sistemas import verificar_admissao_final

        await verificar_admissao_final(pedido_id, pedido_salvo["pedido"])
    atualizar_pedido(pedido_id, situacao="concluido")
    definir_pendencia(pedido_id, None)
    registrar(pedido_id, "pedido_concluido", {"tipo": "admissao", "aprovado": aprovado})
