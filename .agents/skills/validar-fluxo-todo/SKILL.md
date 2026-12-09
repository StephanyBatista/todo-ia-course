---
name: validar-fluxo-todo
description: >-
  Valida um fluxo ou regra do sistema todo list (API FastAPI + domínio + PostgreSQL)
  apoiando-se nos testes pytest já existentes e reportando quais testes rodaram,
  o resultado e o tempo de cada um. Use quando o pedido for confirmar se um
  comportamento funciona (ex.: "valide se ao concluir X acontece Y"), quando
  quiser evidência por testes sem escrever código novo, ou quando precisar
  localizar a cobertura existente de um fluxo antes de mudar algo.
---

# Validar fluxo (todo-ia-course)

Objetivo: dada uma regra ou fluxo descrito em linguagem natural, provar com os testes **já existentes** se o sistema se comporta como descrito. O padrão é investigar → selecionar testes → executar → reportar. Nunca escrever código de produção.

## Regras rígidas

- **Não altere os arquivos do projeto.** Use operações de leitura e execução de testes, sem editar código nem criar testes. Se o fluxo não tiver cobertura, reporte a lacuna e pare.
- Rode tudo a partir da raiz do projeto com `uv run ...` (`uv sync --locked` se as dependências faltarem).
- **Nunca** rode testes contra um banco de desenvolvimento ou produção. A integração usa um PostgreSQL 17 descartável via Testcontainers e Alembic, sem Compose nem `.env`. Requer Docker em execução; se estiver indisponível, reporte a falha de infraestrutura, não redirecione para outro banco.
- Se o Ryuk falhar ao montar o socket no Docker Desktop, use `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock uv run --locked pytest ...` apenas no comando de teste. Não exporte a variável globalmente nem desative o Ryuk.
- Prefira pytest direcionado (`nó::teste`) em vez da suíte inteira; a suíte completa só no final, se o usuário pedir.
- Rode a suíte completa antes de concluir quando o pedido envolver mudança de código — aqui não há mudança, logo não é necessário.

## Passo 1 — Traduzir o pedido em termos do domínio

Separe o enunciado em afirmações verificáveis, uma por asserção:

- Ex.: "ao concluir a última etapa pendente, conclui a tarefa" → (a) com etapas parcialmente concluídas, `task.completed` é `False`; (b) quando todas as etapas ficam concluídas, `task.completed` é `True`.
- Ex.: "se reabrir uma das etapas, reabre a tarefa" → (c) `completed=False` em qualquer etapa derruba `task.completed` para `False`; (d) o estado persiste (sobrevive a restart / `GET`).

Se o pedido tiver apenas uma afirmação, procure também o efeito inverso e a persistência — é onde bugs costumam aparecer.

## Passo 2 — Localizar a implementação (para saber onde a regra vive)

```bash
rg -n "<termo do fluxo>" src/domain src/services src/adapters
rg -n "def <nome_do_caso_de_uso>|class <Entidade>" src
```

Leia o trecho encontrado com a ferramenta de leitura de arquivos do agente ou, se não houver uma, com um comando de shell que apenas leia o arquivo. Identifique:

1. A invariante no domínio (`src/domain/`) — normalmente em `__post_init__` ou em um método `update_*`.
2. O caso de uso que chama a invariante (`src/services/`).
3. A rota/contrato HTTP que expõe o fluxo (`src/adapters/http/`).

Anote `arquivo:linha` de cada camada: isso vira a seção "como o comportamento é garantido" do relatório.

## Passo 3 — Encontrar os testes existentes que cobrem o fluxo

```bash
# nomes de testes (a forma mais confiável de achar cobertura)
rg -n "def test" tests/unit tests/integration

# cobertura por palavra-chave, incluindo nomes de testes
rg -l "<termo>|reopen|reabr|completed|persist" tests
rg -n "<termo>" tests/unit tests/integration
```

Escolha, por asserção do Passo 1, o teste mais direto. Priorize:

- `tests/unit/` — regra de negócio e caso de uso com repositório em memória (rápido, isola a regra).
- `tests/integration/` — contrato HTTP + PostgreSQL + restart (prova persistência e serialização).

Leia os testes selecionados e confirme que eles realmente afirmam o comportamento — nome de teste não é prova. Se N=0, ou se o teste só toca o assunto de passagem, trate como lacuna.

## Passo 4 — Executar somente os testes relevantes

```bash
uv run pytest \
  "tests/unit/test_arquivo.py::test_nome" \
  "tests/unit/test_outro.py::test_parametrizado" \
  "tests/integration/test_api.py::test_nome" \
  -v
```

Para medir tempo por teste, reexecute com durações (é preciso `-vv` para revelar tempos < 0,005s):

```bash
uv run pytest <mesmos nós> -vv --durations=0
```

Dicas que funcionaram:

- Testes parametrizados: cite o nó sem parâmetro (roda todas as variantes) ou com `[False]`/`[True]` para escolher uma — o relatório deve listar cada variante executada.
- Passe os nós entre aspas; nunca `cd tests/`.
- `--durations=0` lista também `setup`/`teardown`/`call`; use o tempo de `call` no relatório.
- Se um fixture/caminho não resolver, confira `testpaths`/`pythonpath` em `pyproject.toml` antes de mexer em qualquer coisa.

## Passo 5 — Interpretar o resultado

- **Passou**: cite a asserção exata que prova cada afirmação do Passo 1 (arquivo:linha + trecho curto).
- **Falhou**: NÃO corrija. Rode novamente apenas o teste que falhou com `-vv` para capturar a mensagem, e reporte: teste, asserção que quebrou (`arquivo:linha`), esperado vs. obtido, e a camada suspeita (domínio/serviço/HTTP/persistência).
- **Lacuna**: liste qual afirmação não tem teste, o arquivo onde a regra vive e onde o teste deveria entrar (`tests/unit/` para regra/caso de uso, `tests/integration/` para contrato). Pergunte antes de escrever qualquer teste.

## Passo 6 — Reportar

Sem preâmbulo longo. Estrutura fixa:

1. Veredito em uma linha (ex.: "Comportamento confirmado pelos testes existentes; nenhum arquivo alterado.").
2. O comando exato executado (bloco de código) e o resumo do pytest (`N passed in Xs`).
3. Tabela por teste executado:

| # | Teste | O que faz | Resultado | Tempo (call) |
|---|-------|-----------|-----------|--------------|
| 1 | `tests/unit/test_x.py::test_y` | ... | PASSED | 0.00s |

4. "Como o comportamento é garantido" — lista `arquivo:linha` → regra, uma linha por camada.
5. Lacunas (só se houver).

Se o usuário pedir "só a tabela", entregue apenas a tabela do item 3, sem nenhum texto em volta.
