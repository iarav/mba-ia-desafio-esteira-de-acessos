from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator

RAIZ = Path(__file__).resolve().parents[1]
CAMINHO_BANCO = Path(
    os.environ.get("NIMBUS_BANCO", str(RAIZ / "var" / "pedidos.sqlite3"))
)


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def conectar() -> Generator[sqlite3.Connection, None, None]:
    CAMINHO_BANCO.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(CAMINHO_BANCO, timeout=30)
    conexao.row_factory = sqlite3.Row
    conexao.execute("PRAGMA foreign_keys = ON")
    try:
        yield conexao
        conexao.commit()
    except Exception:
        conexao.rollback()
        raise
    finally:
        conexao.close()


def inicializar() -> None:
    with conectar() as conexao:
        conexao.executescript(
            """
            CREATE TABLE IF NOT EXISTS pedidos (
                id TEXT PRIMARY KEY,
                criado_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL,
                situacao TEXT NOT NULL,
                texto TEXT NOT NULL,
                pedido_json TEXT,
                pendencia_json TEXT,
                acessos_json TEXT NOT NULL,
                falha TEXT
            );
            CREATE TABLE IF NOT EXISTS trilha (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                pedido_id TEXT NOT NULL REFERENCES pedidos(id),
                horario TEXT NOT NULL,
                etapa TEXT NOT NULL,
                detalhe_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_trilha_pedido_seq
                ON trilha(pedido_id, seq);
            CREATE TABLE IF NOT EXISTS operacoes (
                pedido_id TEXT NOT NULL REFERENCES pedidos(id),
                sistema TEXT NOT NULL,
                acao TEXT NOT NULL,
                recurso TEXT NOT NULL,
                situacao TEXT NOT NULL,
                PRIMARY KEY (pedido_id, sistema, acao, recurso)
            );
            """
        )


def criar_pedido(pedido_id: str, texto: str) -> None:
    horario = agora()
    with conectar() as conexao:
        conexao.execute(
            """
            INSERT INTO pedidos
                (id, criado_em, atualizado_em, situacao, texto, acessos_json)
            VALUES (?, ?, ?, 'aguardando_resposta', ?, ?)
            """,
            (pedido_id, horario, horario, texto, json.dumps({"criados": [], "revogados": []})),
        )


def obter_pedido(pedido_id: str) -> dict[str, Any] | None:
    with conectar() as conexao:
        linha = conexao.execute(
            "SELECT * FROM pedidos WHERE id = ?", (pedido_id,)
        ).fetchone()
    if linha is None:
        return None
    return {
        "pedido_id": linha["id"],
        "situacao": linha["situacao"],
        "pendencia": json.loads(linha["pendencia_json"]) if linha["pendencia_json"] else None,
        "pedido": json.loads(linha["pedido_json"]) if linha["pedido_json"] else None,
        "acessos": json.loads(linha["acessos_json"]),
        "texto": linha["texto"],
        "falha": linha["falha"],
    }


def atualizar_pedido(
    pedido_id: str,
    *,
    situacao: str | None = None,
    pedido: dict[str, Any] | None = None,
    pendencia: dict[str, Any] | None = None,
    acessos: dict[str, list[str]] | None = None,
    falha: str | None = None,
) -> None:
    campos: list[str] = ["atualizado_em = ?"]
    valores: list[Any] = [agora()]
    if situacao is not None:
        campos.append("situacao = ?")
        valores.append(situacao)
    if pedido is not None:
        campos.append("pedido_json = ?")
        valores.append(json.dumps(pedido, ensure_ascii=False))
    if pendencia is not None:
        campos.append("pendencia_json = ?")
        valores.append(json.dumps(pendencia, ensure_ascii=False))
    if acessos is not None:
        campos.append("acessos_json = ?")
        valores.append(json.dumps(acessos, ensure_ascii=False))
    if falha is not None:
        campos.append("falha = ?")
        valores.append(falha)
    valores.append(pedido_id)
    with conectar() as conexao:
        conexao.execute(
            f"UPDATE pedidos SET {', '.join(campos)} WHERE id = ?",
            valores,
        )


def definir_pendencia(pedido_id: str, pendencia: dict[str, Any] | None) -> None:
    valor = json.dumps(pendencia, ensure_ascii=False) if pendencia is not None else None
    with conectar() as conexao:
        conexao.execute(
            "UPDATE pedidos SET pendencia_json = ?, atualizado_em = ? WHERE id = ?",
            (valor, agora(), pedido_id),
        )


def registrar(pedido_id: str, etapa: str, detalhe: dict[str, Any]) -> None:
    with conectar() as conexao:
        conexao.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe_json) VALUES (?, ?, ?, ?)",
            (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False)),
        )


def obter_trilha(pedido_id: str) -> list[dict[str, Any]]:
    with conectar() as conexao:
        linhas = conexao.execute(
            "SELECT horario, etapa, detalhe_json FROM trilha WHERE pedido_id = ? ORDER BY seq",
            (pedido_id,),
        ).fetchall()
    return [
        {
            "horario": linha["horario"],
            "etapa": linha["etapa"],
            "detalhe": json.loads(linha["detalhe_json"]),
        }
        for linha in linhas
    ]


def operacao_concluida(
    pedido_id: str, sistema: str, acao: str, recurso: str
) -> bool:
    with conectar() as conexao:
        linha = conexao.execute(
            """
            SELECT situacao FROM operacoes
            WHERE pedido_id = ? AND sistema = ? AND acao = ? AND recurso = ?
            """,
            (pedido_id, sistema, acao, recurso),
        ).fetchone()
    return linha is not None and linha["situacao"] == "concluida"


def concluir_operacao(
    pedido_id: str,
    sistema: str,
    acao: str,
    recurso: str,
    descricao_acesso: str,
) -> None:
    with conectar() as conexao:
        conexao.execute(
            """
            INSERT INTO operacoes (pedido_id, sistema, acao, recurso, situacao)
            VALUES (?, ?, ?, ?, 'concluida')
            ON CONFLICT (pedido_id, sistema, acao, recurso)
            DO UPDATE SET situacao = 'concluida'
            """,
            (pedido_id, sistema, acao, recurso),
        )
        linha = conexao.execute(
            "SELECT acessos_json FROM pedidos WHERE id = ?", (pedido_id,)
        ).fetchone()
        if linha is not None:
            acessos = json.loads(linha["acessos_json"])
            chave = "criados" if acao == "criar" else "revogados"
            if descricao_acesso not in acessos[chave]:
                acessos[chave].append(descricao_acesso)
            conexao.execute(
                "UPDATE pedidos SET acessos_json = ?, atualizado_em = ? WHERE id = ?",
                (json.dumps(acessos, ensure_ascii=False), agora(), pedido_id),
            )


def concluir_pendencia(pedido_id: str, pendencia_id: str) -> bool:
    with conectar() as conexao:
        conexao.execute("BEGIN IMMEDIATE")
        linha = conexao.execute(
            "SELECT pendencia_json, situacao FROM pedidos WHERE id = ?",
            (pedido_id,),
        ).fetchone()
        if linha is None or linha["situacao"] != "aguardando_resposta":
            conexao.rollback()
            return False
        pendencia = json.loads(linha["pendencia_json"]) if linha["pendencia_json"] else None
        if pendencia is None or pendencia["id"] != pendencia_id:
            conexao.rollback()
            return False
        conexao.execute(
            "UPDATE pedidos SET pendencia_json = NULL, atualizado_em = ? WHERE id = ?",
            (agora(), pedido_id),
        )
        return True
