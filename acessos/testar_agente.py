from __future__ import annotations

import argparse
import asyncio
import os

from dotenv import load_dotenv
from google.adk.runners import InMemoryRunner
from google.genai import types

from acessos.agente import agente_pedido

load_dotenv()


async def executar(texto: str) -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        raise RuntimeError(
            "GOOGLE_API_KEY não configurada. Copie .env.example para .env e preencha a chave."
        )

    runner = InMemoryRunner(agent=agente_pedido)
    user_id = "teste-local"
    session_id = "teste-agente"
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

    for parte in final.parts:
        if parte.text:
            print(parte.text)


def main() -> None:
    parser = argparse.ArgumentParser(description="Testa a extração de pedidos pelo agente.")
    parser.add_argument(
        "texto",
        nargs="?",
        default=(
            "Admissão da Carla Mendes, engenheira de software plena "
            "no time de Risco, início em 10/03."
        ),
    )
    args = parser.parse_args()
    asyncio.run(executar(args.texto))


if __name__ == "__main__":
    main()
