# Prazos UTC nas tarefas — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permitir definir, trocar e remover `due_at` e listar primeiro as pendências mais urgentes da conta.

**Architecture:** `Task` normaliza o instante; `TaskService` distingue omissão de remoção sob o bloqueio existente. O adaptador HTTP valida o formato e o PostgreSQL ordena as tarefas do dono.

**Tech Stack:** Python 3.14, FastAPI, Pydantic 2, SQLAlchemy 2, psycopg 3, PostgreSQL 17, Alembic, pytest e Testcontainers.

**Spec:** [Design aprovado](../specs/2026-12-15-prazos-utc-design.md)

## Global Constraints

- Usar `uv sync --locked` na raiz. Sem dependências novas. Integração exclusivamente no PostgreSQL 17 descartável de `tests/integration/conftest.py`, sem `.env`.
- ISO 8601 com fuso explícito, resposta UTC ou `null`; aceitar passado. Sem cálculo de status, filtros ou mudanças na conclusão por passos.
- Preservar autenticação antes da validação, isolamento por dono, atomicidade e ordem dos passos. Não repetir o prazo em erros. Cobertura mínima de 95%.

## Review Focus

1. Um offset cruza a meia-noite: normalizar também o dia (tarefa 1).
2. Editar título ou passo em paralelo ao prazo não deve apagá-lo (tarefas 1 e 2).
3. Dois offsets representam o mesmo instante: desempatar por UUID, inclusive após nova consulta (tarefa 2).
4. Timestamp numérico ou em string não deve passar pela coerção do Pydantic (tarefa 3).
5. Um erro em outro campo pode ecoar o corpo inteiro, inclusive um prazo válido (tarefa 3).

---

### Task 1: Entidade e casos de uso

**Files:** `src/domain/task.py`, `src/services/task_service.py`, `tests/unit/test_task.py`, `tests/unit/test_task_service.py`.

**Interfaces:** Consumir `TaskRepository.get_for_update(task_id)` sem mudar o protocolo. Adicionar `due_at: datetime | None = None` ao fim de `Task` e a `TaskService.create`. Em `Task.update` e `TaskService.update` adicionar o argumento nomeado `due_at: datetime | None | EllipsisType = ...` (`types.EllipsisType`); retornos continuam `Self` e `Task`.

- [ ] Escrever `test_task_normalizes_due_at`, `test_service_updates_due_at` e `test_invalid_deadline_is_atomic` com o repositório em memória. Incluir conclusão manual, conclusão/reabertura por passo e conflito `TaskCompletionControlledByStepsError` ao combinar prazo e conclusão manual com passos. Asserções centrais:

```python
past = datetime.fromisoformat('2001-07-20T23:30:00-03:00')
task = service.create(title='Ler', due_at=past)
assert task.due_at is not None and task.due_at.tzinfo is UTC
assert task.due_at.isoformat() == '2001-07-21T02:30:00+00:00'
assert service.update(task.id, title='Reler').due_at == past
assert service.update(task.id, completed=True).due_at == past
assert service.update(task.id, due_at=None).due_at is None
assert service.update(task.id, due_at=past).due_at == past
before = service.get(task.id)
with pytest.raises(ValueError):
    service.update(task.id, title='Descartar', due_at=datetime(2026, 7, 20))
assert service.get(task.id) == before
```

- [ ] Rodar `uv run --locked pytest tests/unit/test_task{,_service}.py`; confirmar falha pelo argumento ausente.
- [ ] Em `Task.__post_init__`, rejeitar `utcoffset() is None` para instantes e converter com `astimezone(UTC)`. No `replace` de `Task.update`, manter o prazo só se `due_at is ...`. Repassar o argumento no serviço sem leituras adicionais.
- [ ] Repetir o comando anterior; todos os testes devem passar.
- [ ] Commit: `git commit -m 'feat: support optional UTC deadlines on tasks' -- src/domain/task.py src/services/task_service.py tests/unit/test_task{,_service}.py`.

### Task 2: Migration, persistência e ordenação

**Files:** criar `migrations/versions/0004_add_task_due_at.py`; alterar `src/adapters/persistence/task_repository.py`, `tests/integration/test_migrations.py`, `tests/integration/test_task_repository.py`.

**Interfaces:** Consumir `Task.due_at`. Mapear `TaskRow.due_at: Mapped[datetime | None]`; manter `SqlAlchemyTaskRepository.list_all() -> list[Task]`.

- [ ] Em `test_alembic_0004_preserves_existing_tasks`, inserir conta e tarefa na `0003`, migrar para `0004`, verificar `assert row.due_at is None` e `assert row.owner_id == owner_id`. Voltar a `0003`, verificar `assert 'due_at' not in {c['name'] for c in inspect(engine).get_columns('tasks')}` e que a tarefa continua lá. Esperar `assert head == '0004'` no teste de head; fixar os testes específicos da `0003` nessa revisão, inclusive intervalos offline, sem remover verificações de rollback.
- [ ] Adicionar `test_repository_orders_tasks_by_completion_deadline_and_id` com UUIDs fixos em ordem inversa, dois prazos equivalentes (`2026-07-20T15:00:00-03:00` e `2026-07-20T18:00:00Z`), um posterior e nulos nos dois grupos. Estender o teste de bloqueio: a primeira sessão também define `due_at=deadline`; a segunda conclui um passo.

```python
expected = [tie_low, tie_high, later, undated, done_early, done_late, done_undated]
assert repository.list_all() == expected
assert repository.list_all() == expected
assert updated_task.due_at == deadline  # no teste de bloqueio
```

- [ ] Rodar `uv run --locked pytest tests/integration/test_{migrations,task_repository}.py`; confirmar falha por revisão ausente ou prazo não persistido.
- [ ] Adicionar `sa.Column('due_at', sa.DateTime(timezone=True), nullable=True)` em `upgrade() -> None`, remover só essa coluna em `downgrade() -> None` (a volta descarta prazos). Usar o mesmo tipo no ORM, mapear `add`, `update` e `to_entity`. Ordenar por `TaskRow.completed`, `TaskRow.due_at.asc().nulls_last()`, `TaskRow.id` depois do filtro por dono.
- [ ] Repetir os testes da etapa, incluindo `command.check`; esperar sucesso.
- [ ] Commit: `git add -- migrations/versions/0004_add_task_due_at.py && git commit -m 'feat: persist and order private tasks by deadline' -- migrations/versions/0004_add_task_due_at.py src/adapters/persistence/task_repository.py tests/integration/test_{migrations,task_repository}.py`.

### Task 3: Contrato HTTP, documentação e validação final

**Files:** `src/adapters/http/{schemas,routes,task_auth}.py`, `tests/unit/test_task_schemas.py`, `tests/integration/test_{tasks_api,task_access}.py`, `AGENTS.md`, `.pi/agents/reviewer-business.md`.

**Interfaces:** Consumir os argumentos da tarefa 1 e a ordem da tarefa 2. `TaskCreate` e `TaskUpdate` recebem `due_at` opcional e anulável; `TaskResponse` sempre inclui `due_at: datetime | None`.

- [ ] Estender o teste de OpenAPI para `assert {'type': 'null'} in schema['properties']['due_at']['anyOf']` e verificar `format: date-time`. Em `test_invalid_due_at`, parametrizar data simples, hora sem fuso, data impossível, `1234567890`, `'1234567890'` e `'0001-01-01T00:00:00+02:00'`. Para POST e PATCH exigir `assert response.status_code == 422` e `assert str(value) not in response.text`. Testar também `completed: null` junto a prazo válido sem ecoá-lo nem salvar.
- [ ] Em `test_due_at_lifecycle`, testar criação omitida, nula e com offset, troca, omissão e remoção, reordenação após remoção, conclusão e reabertura. Atualizar as respostas exatas de CRUD e reinício. No teste de passos, editar o prazo e confirmar que `409` não o altera. No teste de duas contas, usar tarefa com prazo e PATCH alheio com `due_at: null`.

```python
assert created.json()['due_at'] == '2026-07-20T18:00:00Z'
assert client.patch(path, json={'title': 'Reler'}).json()['due_at'] == '2026-07-20T18:00:00Z'
assert client.patch(path, json={'due_at': None}).json()['due_at'] is None
assert client.get(path).json()['due_at'] is None
assert client.get('/tasks').json() == [still_dated, cleared]
assert foreign_patch.status_code == 404
assert anonymous_client.get(path_a, headers=headers_a).json() == task_a
```

- [ ] Rodar `uv run --locked pytest tests/unit/test_task_schemas.py tests/integration/test_{tasks_api,task_access}.py`; confirmar falha por campo ausente ou rejeitado.
- [ ] Em `schemas.py`, validar strings ISO com hora e offset antes de coerção numérica, rejeitar instantes não representáveis em UTC como erro de validação. Permitir `None` explícito só para `due_at` no `TaskUpdate.validate_changes`. Em `routes.py` passar o campo ao criar e usar `payload.model_fields_set` no PATCH para enviar `...` quando omitido. Em `ProtectedTaskRoute`, tratar `RequestValidationError` após autenticar, sem devolver valores de entrada ou corpo em `422`.
- [ ] Repetir os testes anteriores; esperar sucesso. Documentar no `AGENTS.md` o contrato, classificação local, ordem e perda dos prazos no downgrade. Atualizar RN-02 a RN-05, RN-07 e RN-08 do revisor somente nas regras aprovadas.
- [ ] Executar `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked pyright`, `uv run --locked pyright --project .agents` e `uv run --locked pytest --cov=src --cov-report=term-missing --cov-fail-under=95`. Exigir saída zero e cobertura ≥ 95%. Se necessário no Docker Desktop, prefixar apenas o pytest com `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock`.
- [ ] Conferir `git diff --check` e fazer commit: `git commit -m 'feat: expose UTC task deadlines and document ordering' -- src/adapters/http/{schemas,routes,task_auth}.py tests/unit/test_task_schemas.py tests/integration/test_{tasks_api,task_access}.py AGENTS.md .pi/agents/reviewer-business.md`.
