# Esteira de acessos Nimbus

## Arquitetura

`acessos.api` expõe a API HTTP na porta 8000. Cada pedido e sua trilha ficam em
SQLite (`var/pedidos.sqlite3`, configurável por `NIMBUS_BANCO`), para que uma
pendência humana sobreviva ao reinício do processo.

`acessos.agente.agente_pedido` usa Google ADK e Gemini com `PedidoExtraido`
como output schema. O agente tem somente ferramentas MCP de consulta ao
diretório. `acessos.diretorio.consultar` também faz as validações determinísticas
pelo servidor MCP; nenhuma parte da solução importa o pacote `nimbus` ou lê
`dados/diretorio.json`.

`acessos.orquestracao` valida os dados, pergunta ao RH quando algo falta ou não
existe, deriva o e-mail corporativo e roteia admissão ou desligamento.
`acessos.politica` calcula os acessos a partir de `dados/politica.json`.
O fluxo não aceita sugestões de acesso vindas do modelo.

Na admissão, `acessos.sistemas.provisionar_admissao` separa acessos sensíveis
dos demais. Os não sensíveis são processados por quatro ramos assíncronos
(e-mail, GitHub, chat e nuvem), iniciados juntos com `asyncio.gather` e unidos
antes da resposta. O gestor é consultado via pendência da API enquanto os
acessos não sensíveis são criados. A decisão é persistida e a resposta repetida
é recusada com `409`. A execução do agente termina antes da espera humana; a
API retoma a etapa determinística a partir do estado SQLite, em vez de manter
uma execução em memória. No desligamento, os quatro ramos removem os recursos
definidos pela política sem tocar em outras pessoas.

`acessos.persistencia` registra cada chamada e resultado em ordem na trilha,
além de manter um registro único por operação. As rotinas de sistema consultam
o estado antes de operações sem chave de idempotência e reutilizam a mesma
`Idempotency-Key` no chat. Falhas transitórias de escrita são repetidas até
concluir; ao final, o consolidado é verificado.

### Grafo do workflow e agente

O grafo de controle é implementado pelas corrotinas Python de
`acessos.orquestracao` e `acessos.sistemas`; o Google ADK é usado na etapa de
interpretação. O fluxo segue estas etapas:

1. **Receber e persistir.** `acessos.api.abrir_pedido` cria o pedido no SQLite
   antes de iniciar qualquer provisionamento, para que haja um identificador e
   uma trilha durável desde o início.
2. **Interpretar.** `acessos.orquestracao.extrair_pedido` executa o único
   agente, `leitor_pedido_nimbus`, com `InMemoryRunner`. O agente em
   `acessos.agente` usa Gemini, `PedidoExtraido` e ferramentas MCP somente de
   leitura. Sua responsabilidade é compreender o texto livre, não validar
   permissões nem escolher acessos.
3. **Validar e completar.** `_validar_e_continuar` consulta times, cargos,
   níveis e colaboradores pelo MCP. Se faltar um dado ou ele não existir,
   cria uma pendência para o RH e não provisiona nada; a resposta volta pela
   API e os dados são validados novamente.
4. **Decidir pela política e rotear.** Em admissões,
   `acessos.politica.calcular_acessos` aplica os blocos da política. Em
   desligamentos, o fluxo resolve a pessoa pelo diretório e segue diretamente
   para revogação. Essa separação mantém as decisões de acesso determinísticas.
5. **Executar os ramos.** `provisionar_admissao` inicia juntos os ramos de
   e-mail, GitHub, chat e nuvem com `asyncio.gather`. Recursos sensíveis ficam
   fora desses ramos até a aprovação; se houver pendência, o estado parcial é
   verificado antes de aguardar. `revogar_acessos` usa os mesmos quatro ramos
   para remover os recursos conhecidos e depois verifica que não sobrou
   nenhum.
6. **Aguardar e retomar.** Uma aprovação pendente fica no SQLite, não em uma
   sessão do `InMemoryRunner`: esse runner é fechado após a extração. A API
   retoma a etapa determinística após resposta do gestor, inclusive depois de
   reiniciar. Aprovação provisiona os sensíveis; recusa verifica e conclui
   somente com os acessos não sensíveis.
7. **Reconciliar e auditar.** Cada ramo repete chamadas transitórias e
   reconcilia operações cujo resultado ficou incerto. A verificação final
   compara o estado real com a política, e `acessos.persistencia` registra
   etapas, decisões e resultados para consulta posterior.

## Garantias

1. **A política decide os acessos.** `acessos/politica.py::calcular_acessos`
   soma `todos`, `por_time` e `por_nivel`, removendo repetições. O agente apenas
   extrai dados; ele não escolhe recursos.
2. **Acesso sensível só após aprovação.** `acessos/sistemas.py` exclui os
   recursos sensíveis até receber aprovação; `acessos/orquestracao.py` consulta
   o gestor do time pelo MCP e cria a pendência. Recusa conclui com os acessos
   não sensíveis.
3. **Sem efeitos duplicados.** `acessos/sistemas.py` consulta antes de criar
   e revogar, usa chave estável no chat e verifica o efeito após timeout na
   nuvem. `acessos/persistencia.py::operacao_concluida` e
   `concluir_operacao` guardam o progresso de cada recurso.
4. **Quatro sistemas em paralelo.** As quatro tarefas de sistema são reunidas
   com `asyncio.gather` em `acessos/sistemas.py`; o pedido só avança após a
   junção. Cada ramo tem sua própria política de repetição e reconciliação.
5. **Desligamento sem sobra.** `acessos.sistemas.revogar_acessos` percorre os
   recursos conhecidos na política, verifica a ausência e não remove acessos
   de outra pessoa.

**Auditoria e retomada:** `acessos/persistencia.py` mantém pedido, pendência,
acessos e trilha no SQLite; `acessos/api.py` valida respostas e devolve `409`
para uma pendência inexistente ou já consumida. A trilha inclui extração,
perguntas e respostas do RH, aprovação e resultados de chamadas.

## Como rodar

Pré-requisitos: Python 3.12+, `uv`, chave do Google AI Studio e acesso ao
modelo Gemini definido em `GEMINI_MODEL`.

1. Copie `.env.example` para `.env` e preencha `GOOGLE_API_KEY`. O `.env` é
   ignorado pelo Git. `GEMINI_MODEL` e `NIMBUS_DIRETORIO_URL` podem ser
   configurados no mesmo arquivo.
2. Instale as dependências:

   ```powershell
   uv sync
   ```

3. Em terminais separados, iniciados na raiz do repositório, rode:

   ```powershell
   uv run nimbus-sistemas
   ```

   ```powershell
   uv run nimbus-diretorio
   ```

   ```powershell
   uv run nimbus-api
   ```

   A API fica em `http://localhost:8000`, os sistemas em
   `http://localhost:8100` e o MCP do diretório em
   `http://localhost:8765/mcp`. As consultas MCP são registradas em
   `var/diretorio-consultas.log`.

Teste a extração do agente (faz uma chamada ao Gemini):

```powershell
uv run nimbus-testar-agente "Admissão da Carla Mendes, engenheira de software plena no time de Risco"
```

Exemplo de abertura de pedido:

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/pedidos `
  -ContentType application/json `
  -Body '{"texto":"Admissão da Carla Mendes, engenheira de software plena no time de Risco"}'
```

Use `GET /pedidos/{pedido_id}` para consultar a situação e pendência,
`POST /pedidos/{pedido_id}/respostas` para responder e
`GET /pedidos/{pedido_id}/trilha` para auditar. Em pendências de dados, envie
`{"pendencia_id":"...","resposta":{"texto":"É do time de Dados"}}`; em aprovação,
envie `{"pendencia_id":"...","resposta":{"aprovado":true}}`.

Rode a suíte preservada do projeto base com:

```powershell
uv run pytest -q
```
