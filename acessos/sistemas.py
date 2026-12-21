from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from acessos.persistencia import (
    atualizar_pedido,
    concluir_operacao,
    definir_pendencia,
    operacao_concluida,
    registrar,
)
from acessos.politica import acessos_sensiveis, calcular_acessos, carregar_politica, todos_recursos
from acessos.diretorio import listar_times

URL_SISTEMAS = os.getenv("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
PAUSA_RETENTATIVA = 0.25
PAUSA_MAXIMA = 5.0


def _descricao(sistema: str, recurso: str) -> str:
    if sistema == "email":
        return "email: conta"
    if sistema == "github":
        return f"github: time {recurso}"
    if sistema == "chat":
        return f"chat: canal {recurso}"
    return f"nuvem: papel {recurso}"


def _completar(
    pedido_id: str,
    sistema: str,
    acao: str,
    recurso: str,
    descricao_acesso: str | None = None,
) -> None:
    concluir_operacao(
        pedido_id,
        sistema,
        acao,
        recurso,
        descricao_acesso or _descricao(sistema, recurso),
    )
    registrar(
        pedido_id,
        "acesso_concluido",
        {"sistema": sistema, "acao": acao, "recurso": recurso},
    )


async def _requisicao(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    sistema: str,
    metodo: str,
    caminho: str,
    *,
    params: dict[str, str] | None = None,
    corpo: dict[str, Any] | None = None,
    cabecalhos: dict[str, str] | None = None,
) -> httpx.Response:
    url = f"{URL_SISTEMAS}{caminho}"
    tentativa = 0
    while True:
        try:
            resposta = await cliente.request(
                metodo,
                url,
                params=params,
                json=corpo,
                headers=cabecalhos,
            )
        except httpx.RequestError as erro:
            registrar(
                pedido_id,
                "chamada_sistema",
                {
                    "sistema": sistema,
                    "metodo": metodo,
                    "url": url,
                    "params": params,
                    "corpo": corpo,
                    "resultado": "erro_rede",
                    "erro": str(erro),
                },
            )
            if metodo == "GET":
                await _esperar(tentativa)
                tentativa += 1
                continue
            raise

        try:
            resultado: Any = resposta.json()
        except ValueError:
            resultado = resposta.text[:500]
        registrar(
            pedido_id,
            "chamada_sistema",
            {
                "sistema": sistema,
                "metodo": metodo,
                "url": str(resposta.url),
                "corpo": corpo,
                "status": resposta.status_code,
                "resultado": resultado,
            },
        )
        if metodo == "GET" and resposta.status_code >= 500:
            await _esperar(tentativa)
            tentativa += 1
            continue
        return resposta


async def _esperar(tentativa: int) -> None:
    await asyncio.sleep(min(PAUSA_RETENTATIVA * (2 ** min(tentativa, 5)), PAUSA_MAXIMA))


async def _listar_nuvem(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    email: str,
) -> list[dict[str, Any]]:
    resposta = await _requisicao(
        cliente,
        pedido_id,
        "nuvem",
        "GET",
        "/nuvem/papeis",
        params={"email": email},
    )
    if resposta.status_code != 200:
        raise RuntimeError(f"Consulta de papéis na nuvem retornou {resposta.status_code}.")
    return resposta.json()["atribuicoes"]


async def _criar_email(cliente: httpx.AsyncClient, pedido_id: str, email: str) -> None:
    recurso = email
    if operacao_concluida(pedido_id, "email", "criar", recurso):
        return
    tentativa = 0
    while True:
        contas = await _requisicao(cliente, pedido_id, "email", "GET", "/email/contas")
        if contas.status_code != 200:
            raise RuntimeError(f"Consulta de contas retornou {contas.status_code}.")
        if email in contas.json()["contas"]:
            _completar(pedido_id, "email", "criar", recurso)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "email",
                "POST",
                "/email/contas",
                corpo={"email": email},
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code in (201, 409):
            _completar(pedido_id, "email", "criar", recurso)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Criação de conta retornou {resposta.status_code}.")


async def _criar_github(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    time: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "github", "criar", time):
        return
    tentativa = 0
    membro_url = f"/github/times/{quote(time, safe='')}/membros"
    while True:
        membros = await _requisicao(
            cliente,
            pedido_id,
            "github",
            "GET",
            membro_url,
        )
        if membros.status_code != 200:
            raise RuntimeError(f"Consulta de membros do GitHub retornou {membros.status_code}.")
        if email in membros.json()["membros"]:
            _completar(pedido_id, "github", "criar", time)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "github",
                "PUT",
                f"{membro_url}/{quote(email, safe='')}",
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code == 200:
            _completar(pedido_id, "github", "criar", time)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Adição ao GitHub retornou {resposta.status_code}.")


async def _criar_chat(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    canal: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "chat", "criar", canal):
        return
    tentativa = 0
    membros_url = f"/chat/canais/{quote(canal, safe='')}/membros"
    while True:
        membros = await _requisicao(
            cliente,
            pedido_id,
            "chat",
            "GET",
            membros_url,
        )
        if membros.status_code != 200:
            raise RuntimeError(f"Consulta de membros do chat retornou {membros.status_code}.")
        if any(registro["email"] == email for registro in membros.json()["registros"]):
            _completar(pedido_id, "chat", "criar", canal)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "chat",
                "POST",
                membros_url,
                corpo={"email": email},
                cabecalhos={"Idempotency-Key": f"nimbus:chat:{canal}:{email}"},
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code in (200, 201):
            _completar(pedido_id, "chat", "criar", canal)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Adição ao chat retornou {resposta.status_code}.")


async def _criar_papel_nuvem(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    papel: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "nuvem", "criar", papel):
        return
    tentativa = 0
    while True:
        atribuicoes = await _listar_nuvem(cliente, pedido_id, email)
        if any(a["papel"] == papel for a in atribuicoes):
            _completar(pedido_id, "nuvem", "criar", papel)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "nuvem",
                "POST",
                "/nuvem/papeis",
                corpo={"email": email, "papel": papel},
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code == 201:
            _completar(pedido_id, "nuvem", "criar", papel)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Atribuição de papel retornou {resposta.status_code}.")


async def _revogar_email(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "email", "revogar", email):
        return
    tentativa = 0
    while True:
        contas = await _requisicao(cliente, pedido_id, "email", "GET", "/email/contas")
        if contas.status_code != 200:
            raise RuntimeError(f"Consulta de contas retornou {contas.status_code}.")
        if email not in contas.json()["contas"]:
            _completar(pedido_id, "email", "revogar", email)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "email",
                "DELETE",
                f"/email/contas/{quote(email, safe='')}",
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code in (204, 404):
            _completar(pedido_id, "email", "revogar", email)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Remoção de conta retornou {resposta.status_code}.")


async def _revogar_github(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    time: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "github", "revogar", time):
        return
    tentativa = 0
    membros_url = f"/github/times/{quote(time, safe='')}/membros"
    while True:
        membros = await _requisicao(cliente, pedido_id, "github", "GET", membros_url)
        if membros.status_code != 200:
            raise RuntimeError(f"Consulta de membros do GitHub retornou {membros.status_code}.")
        if email not in membros.json()["membros"]:
            _completar(pedido_id, "github", "revogar", time)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "github",
                "DELETE",
                f"{membros_url}/{quote(email, safe='')}",
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code == 204:
            _completar(pedido_id, "github", "revogar", time)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Remoção do GitHub retornou {resposta.status_code}.")


async def _revogar_chat(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    canal: str,
    email: str,
) -> None:
    if operacao_concluida(pedido_id, "chat", "revogar", canal):
        return
    tentativa = 0
    membros_url = f"/chat/canais/{quote(canal, safe='')}/membros"
    while True:
        membros = await _requisicao(cliente, pedido_id, "chat", "GET", membros_url)
        if membros.status_code != 200:
            raise RuntimeError(f"Consulta de membros do chat retornou {membros.status_code}.")
        if not any(r["email"] == email for r in membros.json()["registros"]):
            _completar(pedido_id, "chat", "revogar", canal)
            return
        try:
            resposta = await _requisicao(
                cliente,
                pedido_id,
                "chat",
                "DELETE",
                f"{membros_url}/{quote(email, safe='')}",
            )
        except httpx.RequestError:
            await _esperar(tentativa)
            tentativa += 1
            continue
        if resposta.status_code == 204:
            _completar(pedido_id, "chat", "revogar", canal)
            return
        if resposta.status_code in (503, 504):
            await _esperar(tentativa)
            tentativa += 1
            continue
        raise RuntimeError(f"Remoção do chat retornou {resposta.status_code}.")


async def _revogar_nuvem(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    email: str,
) -> None:
    tentativa = 0
    conhecidos: dict[str, str] = {}
    while True:
        atribuicoes = await _listar_nuvem(cliente, pedido_id, email)
        atuais = {atribuicao["id"] for atribuicao in atribuicoes}
        for atribuicao in atribuicoes:
            conhecidos[atribuicao["id"]] = atribuicao["papel"]
        for id_atribuicao, papel in conhecidos.items():
            if (
                id_atribuicao not in atuais
                and not operacao_concluida(pedido_id, "nuvem", "revogar", id_atribuicao)
            ):
                _completar(
                    pedido_id,
                    "nuvem",
                    "revogar",
                    id_atribuicao,
                    f"nuvem: {papel}",
                )
        pendentes = atribuicoes
        if not pendentes:
            return
        for atribuicao in pendentes:
            id_atribuicao = atribuicao["id"]
            if operacao_concluida(pedido_id, "nuvem", "revogar", id_atribuicao):
                continue
            try:
                resposta = await _requisicao(
                    cliente,
                    pedido_id,
                    "nuvem",
                    "DELETE",
                    f"/nuvem/papeis/{quote(id_atribuicao, safe='')}",
                )
            except httpx.RequestError:
                await _esperar(tentativa)
                tentativa += 1
                break
            if resposta.status_code in (204, 404):
                _completar(
                    pedido_id,
                    "nuvem",
                    "revogar",
                    id_atribuicao,
                    f"nuvem: {atribuicao['papel']}",
                )
                continue
            if resposta.status_code in (503, 504):
                await _esperar(tentativa)
                tentativa += 1
                break
            raise RuntimeError(
                f"Remoção de papel na nuvem retornou {resposta.status_code}."
            )


async def _verificar_estado(
    cliente: httpx.AsyncClient,
    pedido_id: str,
    email: str,
    esperados: dict[str, Any] | None,
) -> None:
    resposta = await _requisicao(
        cliente,
        pedido_id,
        "admin",
        "GET",
        "/admin/estado",
        params={"email": email},
    )
    if resposta.status_code != 200:
        raise RuntimeError(f"Verificação final retornou {resposta.status_code}.")
    estado = resposta.json()
    if esperados is None:
        conforme = not estado["email"] and not estado["times_github"] and not estado["canais"] and not estado["papeis_nuvem"]
    else:
        times = set(esperados["times_github"])
        canais = set(esperados["canais"])
        papeis = set(esperados["papeis_nuvem"])
        conforme = (
            estado["email"] is esperados["email"]
            and set(estado["times_github"]) == times
            and {r["canal"]: r["registros"] for r in estado["canais"]}
            == {canal: 1 for canal in canais}
            and {r["papel"]: r["atribuicoes"] for r in estado["papeis_nuvem"]}
            == {papel: 1 for papel in papeis}
        )
    if not conforme:
        raise RuntimeError(f"Estado final divergente: {estado}")
    registrar(pedido_id, "verificacao_final", {"estado": estado, "conforme": True})


async def provisionar_admissao(
    pedido_id: str,
    pedido: dict[str, Any],
    *,
    decisao_sensivel: bool | None,
) -> dict[str, Any] | None:
    politica = carregar_politica()
    acessos = calcular_acessos(politica, pedido["time"], pedido["nivel"])
    email = pedido["email"]
    sensiveis = acessos_sensiveis(politica)
    aguardando = {
        chave: sorted(set(acessos[chave]) & sensiveis[chave])
        for chave in sensiveis
    }
    provisao = {
        chave: [
            recurso
            for recurso in acessos[chave]
            if recurso not in sensiveis[chave]
            or decisao_sensivel is True
        ]
        for chave in sensiveis
    }
    email_incluido = bool(acessos["email"])

    async with httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=10) as cliente:
        ramos: list[Awaitable[None]] = [
            _criar_email(cliente, pedido_id, email)
            if email_incluido
            else asyncio.sleep(0)
        ]
        ramos.append(
            _executar_lista(
                provisao["times_github"],
                lambda recurso: _criar_github(cliente, pedido_id, recurso, email),
            )
        )
        ramos.append(
            _executar_lista(
                provisao["canais"],
                lambda recurso: _criar_chat(cliente, pedido_id, recurso, email),
            )
        )
        ramos.append(
            _executar_lista(
                provisao["papeis_nuvem"],
                lambda recurso: _criar_papel_nuvem(cliente, pedido_id, recurso, email),
            )
        )
        await asyncio.gather(*ramos)

        if decisao_sensivel is None and any(aguardando.values()):
            estado_parcial = {
                "email": email_incluido,
                "times_github": provisao["times_github"],
                "canais": provisao["canais"],
                "papeis_nuvem": provisao["papeis_nuvem"],
            }
            await _verificar_estado(cliente, pedido_id, email, estado_parcial)
            time = await _obter_time(pedido["time"])
            pendencia = {
                "id": uuid.uuid4().hex,
                "tipo": "aprovacao",
                "mensagem": f"Aguardar aprovação de {time['gestor']['nome']} para os acessos sensíveis.",
                "gestor": time["gestor"],
                "acessos_sensiveis": {
                    "times_github": aguardando["times_github"],
                    "canais": aguardando["canais"],
                    "papeis_nuvem": aguardando["papeis_nuvem"],
                },
            }
            atualizar_pedido(pedido_id, situacao="aguardando_resposta")
            definir_pendencia(pedido_id, pendencia)
            registrar(pedido_id, "aprovacao_solicitada", pendencia)
            return pendencia

        estado_final = {"email": email_incluido, **provisao}
        await _verificar_estado(cliente, pedido_id, email, estado_final)
    return None


async def _obter_time(time_id: str) -> dict[str, Any]:
    for time in await listar_times():
        if time["id"] == time_id:
            return time
    raise RuntimeError(f"Time {time_id} não encontrado no diretório.")


async def _executar_lista(
    recursos: list[str],
    executar: Callable[[str], Awaitable[None]],
) -> None:
    for recurso in recursos:
        await executar(recurso)


async def revogar_acessos(pedido_id: str, email: str) -> None:
    recursos = todos_recursos(carregar_politica())
    async with httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=10) as cliente:
        await asyncio.gather(
            _revogar_email(cliente, pedido_id, email),
            _executar_lista(
                sorted(recursos["times_github"]),
                lambda recurso: _revogar_github(cliente, pedido_id, recurso, email),
            ),
            _executar_lista(
                sorted(recursos["canais"]),
                lambda recurso: _revogar_chat(cliente, pedido_id, recurso, email),
            ),
            _revogar_nuvem(cliente, pedido_id, email),
        )
        await _verificar_estado(cliente, pedido_id, email, None)


async def verificar_admissao_final(
    pedido_id: str,
    pedido: dict[str, Any],
) -> None:
    politica = carregar_politica()
    acessos = calcular_acessos(politica, pedido["time"], pedido["nivel"])
    sensiveis = acessos_sensiveis(politica)
    esperados = {
        chave: [recurso for recurso in acessos[chave] if recurso not in sensiveis[chave]]
        for chave in sensiveis
    }
    esperados["email"] = bool(acessos["email"])
    async with httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=10) as cliente:
        await _verificar_estado(cliente, pedido_id, pedido["email"], esperados)
