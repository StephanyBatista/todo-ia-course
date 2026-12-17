# Prazos em UTC nas tarefas — issue #4

Cada conta deve ver primeiro as pendências mais urgentes, sem precisar abrir cada tarefa. O prazo é opcional e não interfere na conclusão manual ou por passos.

## Abordagens

- **Instante em UTC (aprovado)**: permite distinguir horários no mesmo dia. Um offset explícito identifica o instante mesmo quando o usuário viaja. Só uma data seria mais simples, mas perderia a hora e exigiria definir quando termina o dia.
- **Classificação no cliente (aprovada)**: a API entrega o instante; o cliente compara com o relógio e o calendário local. Calcular “hoje” no servidor exigiria conhecer o fuso do usuário ou impor um fuso global. Não haverá status calculado, contagem de dias, filtros, notificações nem interface nesta entrega.

## Contrato aprovado

`due_at` aceita data e hora ISO 8601 com `Z` ou offset explícito, inclusive no passado. Exemplo: `2026-07-20T15:00:00-03:00` vira `2026-07-20T18:00:00Z`. Toda resposta de tarefa inclui `due_at` em UTC ou `null`; passos não têm prazo. Entrada sem fuso, só data ou timestamp numérico retorna `422`, sem repetir o prazo na mensagem. A autenticação continua antes da validação e o isolamento entre contas não muda.

No `POST /tasks`, omissão ou `null` significa sem prazo. No `PATCH /tasks/{task_id}`, omissão preserva, `null` remove e um instante define ou substitui o prazo. Só `due_at` pode ser nulo. É possível editar o prazo com passos, mas enviar `completed` nesse caso continua gerando `409` sem alteração parcial. Concluir e reabrir preservam o prazo.

`GET /tasks` deixa de ordenar apenas por ID. Pendentes vêm antes das concluídas; em cada grupo, prazos crescentes, depois tarefas sem prazo. O UUID crescente desempata. Uma pendência está atrasada se `due_at` é anterior ao instante atual. Para “hoje”, o cliente converte o instante para seu fuso e compara as datas locais.

## Implementação e validação

Manter Python 3.14, FastAPI, SQLAlchemy 2 e PostgreSQL 17. A revisão Alembic `0005` (posterior à `0004` de anexos) adiciona `tasks.due_at` como `timestamptz` anulável, sem preencher tarefas antigas. O repositório ordena no SQL mantendo o filtro por dono. A distinção entre omissão e remoção deve sobreviver até a atualização da tarefa sob bloqueio. A representação interna dessa distinção e o validador ficam a cargo da implementação.

Validar domínio e serviços em memória, contrato HTTP, migração, ordenação determinística e persistência no PostgreSQL descartável. Atualizar `AGENTS.md` e o contrato do revisor com os testes. Exigir Ruff, Pyright e suíte completa com cobertura mínima de 95%.
