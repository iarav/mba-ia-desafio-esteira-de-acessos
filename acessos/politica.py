from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CAMINHO_POLITICA = Path(__file__).resolve().parents[1] / "dados" / "politica.json"


def carregar_politica() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def calcular_acessos(
    politica: dict[str, Any],
    time: str,
    nivel: str,
) -> dict[str, Any]:
    camadas = (
        politica.get("todos", {}),
        politica.get("por_time", {}).get(time, {}),
        politica.get("por_nivel", {}).get(nivel, {}),
    )
    return {
        "email": any(camada.get("email", False) for camada in camadas),
        "times_github": list(
            dict.fromkeys(item for camada in camadas for item in camada.get("times_github", []))
        ),
        "canais": list(
            dict.fromkeys(item for camada in camadas for item in camada.get("canais", []))
        ),
        "papeis_nuvem": list(
            dict.fromkeys(item for camada in camadas for item in camada.get("papeis_nuvem", []))
        ),
    }


def acessos_sensiveis(politica: dict[str, Any]) -> dict[str, set[str]]:
    sensiveis = politica.get("sensiveis", {})
    return {
        "times_github": set(sensiveis.get("times_github", [])),
        "canais": set(sensiveis.get("canais", [])),
        "papeis_nuvem": set(sensiveis.get("papeis_nuvem", [])),
    }


def todos_recursos(politica: dict[str, Any]) -> dict[str, set[str]]:
    recursos = {"times_github": set(), "canais": set(), "papeis_nuvem": set()}
    for bloco in (politica.get("todos", {}), *politica.get("por_time", {}).values(),
                  *politica.get("por_nivel", {}).values()):
        for chave in recursos:
            recursos[chave].update(bloco.get(chave, []))
    return recursos
