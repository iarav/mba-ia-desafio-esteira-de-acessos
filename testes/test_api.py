from fastapi.testclient import TestClient
import pytest

from acessos import api as api_modulo
from acessos import persistencia
from acessos.agente import PedidoExtraido


@pytest.fixture
def banco_temporario(monkeypatch, tmp_path):
    caminho = tmp_path / "pedidos.sqlite3"
    monkeypatch.setattr(persistencia, "CAMINHO_BANCO", caminho)
    persistencia.inicializar()
    return caminho


@pytest.fixture
def cliente_api(banco_temporario):
    with TestClient(api_modulo.app) as cliente:
        yield cliente


def test_pedido_inexistente_e_pendencia_invalida_retorna_404_ou_409(cliente_api):
    resposta = cliente_api.get("/pedidos/id-inexistente")
    assert resposta.status_code == 404

    trilha = cliente_api.get("/pedidos/id-inexistente/trilha")
    assert trilha.status_code == 404

    resposta = cliente_api.post(
        "/pedidos/id-inexistente/respostas",
        json={"pendencia_id": "qualquer", "resposta": {"texto": "Dados"}},
    )
    assert resposta.status_code == 404


def test_pendencia_de_dado_aguarda_validacao_e_nada_e_criado(
    cliente_api,
    monkeypatch,
):
    async def iniciar_pedido(pedido_id, texto):
        pedido = PedidoExtraido(
            tipo="admissao",
            pessoa="Rodrigo Salles",
            time=None,
            cargo="analista-de-produto",
            nivel="pleno",
        )
        persistencia.atualizar_pedido(
            pedido_id,
            pedido=pedido.model_dump(),
            situacao="aguardando_resposta",
        )
        pendencia = {
            "id": "pendencia-rodrigo",
            "tipo": "dado_faltante",
            "campo": "time",
            "mensagem": "Qual é o time do Rodrigo Salles?",
        }
        persistencia.definir_pendencia(pedido_id, pendencia)
        persistencia.registrar(pedido_id, "pergunta_rh", pendencia)

    async def continuar_com_pedido(pedido_id, pedido):
        persistencia.atualizar_pedido(
            pedido_id,
            pedido=pedido.model_dump(),
            situacao="concluido",
            acessos={
                "criados": ["email: conta", "github: time dados"],
                "revogados": [],
            },
        )
        persistencia.definir_pendencia(pedido_id, None)
        persistencia.registrar(pedido_id, "pedido_concluido", {"tipo": "admissao"})

    async def extrair_resposta_dado(pedido_id, pendencia, resposta):
        pedido = PedidoExtraido(
            tipo="admissao",
            pessoa="Rodrigo Salles",
            time="dados",
            cargo="analista-de-produto",
            nivel="pleno",
        )
        return pedido

    monkeypatch.setattr(api_modulo, "iniciar_pedido", iniciar_pedido)
    monkeypatch.setattr(api_modulo, "continuar_com_pedido", continuar_com_pedido)
    monkeypatch.setattr(api_modulo, "extrair_resposta_dado", extrair_resposta_dado)

    abertura = cliente_api.post(
        "/pedidos",
        json={"texto": "Admissão do Rodrigo Salles como analista de produto pleno"},
    )
    assert abertura.status_code == 201
    corpo = abertura.json()
    pedido_id = corpo["pedido_id"]
    assert corpo["situacao"] == "aguardando_resposta"
    assert corpo["pendencia"]["tipo"] == "dado_faltante"
    assert corpo["acessos"]["criados"] == []

    resposta_invalida = cliente_api.post(
        f"/pedidos/{pedido_id}/respostas",
        json={"pendencia_id": "pendencia-rodrigo", "resposta": {}},
    )
    assert resposta_invalida.status_code == 422

    resposta_valida = cliente_api.post(
        f"/pedidos/{pedido_id}/respostas",
        json={
            "pendencia_id": "pendencia-rodrigo",
            "resposta": {"texto": "É do time de Dados"},
        },
    )
    assert resposta_valida.status_code == 200
    assert resposta_valida.json()["situacao"] == "concluido"
    assert resposta_valida.json()["pendencia"] is None
    assert resposta_valida.json()["pedido"]["time"] == "dados"

    trilha = cliente_api.get(f"/pedidos/{pedido_id}/trilha")
    assert trilha.status_code == 200
    etapas = [item["etapa"] for item in trilha.json()]
    assert "pergunta_rh" in etapas
    assert "resposta_rh" in etapas
    assert "pedido_concluido" in etapas


def test_aprovacao_sobrevive_ao_reinicio_e_repeticao_retorna_409(
    banco_temporario,
    monkeypatch,
):
    async def iniciar_pedido(pedido_id, texto):
        pedido = {
            "tipo": "admissao",
            "pessoa": "Tiago Prado",
            "time": "plataforma",
            "cargo": "engenheiro-de-software",
            "nivel": "senior",
            "email": "tiago.prado@nimbus.dev",
        }
        persistencia.atualizar_pedido(
            pedido_id,
            pedido=pedido,
            situacao="aguardando_resposta",
        )
        pendencia = {
            "id": "pendencia-tiago",
            "tipo": "aprovacao",
            "mensagem": "Aguardar aprovação de Sofia Arantes.",
            "gestor": {
                "id": "g3",
                "nome": "Sofia Arantes",
                "email": "sofia.arantes@nimbus.dev",
            },
            "acessos_sensiveis": {
                "times_github": ["infraestrutura"],
                "canais": [],
                "papeis_nuvem": ["deploy-producao"],
            },
        }
        persistencia.definir_pendencia(pedido_id, pendencia)
        persistencia.atualizar_pedido(
            pedido_id,
            acessos={
                "criados": [
                    "email: conta",
                    "github: time plataforma",
                    "chat: canal geral",
                ],
                "revogados": [],
            },
        )
        persistencia.registrar(pedido_id, "pedido_estruturado", pedido)
        persistencia.registrar(pedido_id, "aprovacao_solicitada", pendencia)

    async def aprovar_sensiveis(pedido_id, aprovado):
        persistencia.registrar(
            pedido_id,
            "decisao_gestor",
            {"aprovado": aprovado},
        )
        persistencia.atualizar_pedido(
            pedido_id,
            situacao="concluido",
            acessos={
                "criados": [
                    "email: conta",
                    "github: time plataforma",
                    "github: time infraestrutura",
                    "chat: canal geral",
                    "nuvem: papel deploy-producao",
                ],
                "revogados": [],
            },
        )
        persistencia.definir_pendencia(pedido_id, None)
        persistencia.registrar(
            pedido_id,
            "pedido_concluido",
            {"tipo": "admissao", "aprovado": aprovado},
        )

    monkeypatch.setattr(api_modulo, "iniciar_pedido", iniciar_pedido)
    monkeypatch.setattr(api_modulo, "aprovar_sensiveis", aprovar_sensiveis)

    with TestClient(api_modulo.app) as cliente:
        abertura = cliente.post(
            "/pedidos",
            json={"texto": "Admissão do Tiago Prado no time de Plataforma"},
        )
    assert abertura.status_code == 201
    pedido_id = abertura.json()["pedido_id"]

    with TestClient(api_modulo.app) as cliente_reiniciado:
        consulta = cliente_reiniciado.get(f"/pedidos/{pedido_id}")
        assert consulta.status_code == 200
        assert consulta.json()["situacao"] == "aguardando_resposta"
        assert consulta.json()["pendencia"]["gestor"]["nome"] == "Sofia Arantes"
        assert "infraestrutura" in consulta.json()["pendencia"]["acessos_sensiveis"]["times_github"]

        aprovacao = cliente_reiniciado.post(
            f"/pedidos/{pedido_id}/respostas",
            json={
                "pendencia_id": "pendencia-tiago",
                "resposta": {"aprovado": True},
            },
        )
        assert aprovacao.status_code == 200
        assert aprovacao.json()["situacao"] == "concluido"
        assert aprovacao.json()["pendencia"] is None

        repeticao = cliente_reiniciado.post(
            f"/pedidos/{pedido_id}/respostas",
            json={
                "pendencia_id": "pendencia-tiago",
                "resposta": {"aprovado": True},
            },
        )
        assert repeticao.status_code == 409

        trilha = cliente_reiniciado.get(f"/pedidos/{pedido_id}/trilha")
        etapas = [item["etapa"] for item in trilha.json()]
        assert "pedido_estruturado" in etapas
        assert "aprovacao_solicitada" in etapas
        assert "decisao_gestor" in etapas
        assert "pedido_concluido" in etapas
