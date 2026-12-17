# Anexos privados com S3 e MinIO Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permitir envio, listagem, download e remoção de comprovantes privados em tarefas existentes (issue #3).

**Architecture:** O serviço publica metadados no PostgreSQL e delega os bytes ao S3 ou MinIO. Reservas persistentes compensam envios incompletos; uma outbox transacional garante novas tentativas de exclusão, inclusive em cascata.

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy 2, psycopg 3, PostgreSQL 17, Alembic, boto3, python-multipart, Docker Compose, Testcontainers, pytest e uv.

**Spec:** [Desenho aprovado e decisões técnicas propostas](../specs/2026-12-15-anexos-s3-minio-design.md)

## Global Constraints

- 10 MB (10.000.000 bytes) por arquivo, 10 anexos por tarefa, sem cota por conta; aceitar duplicatas e qualquer tipo, somente download.
- Autenticar antes do corpo; não expor dados recebidos em erros nem detalhes internos do armazenamento. Filtrar pelo dono da tarefa e pelo par tarefa/anexo.
- Banco e bucket descartáveis nos testes de integração; nenhum acesso a `.env`, AWS ou banco de desenvolvimento. Unitários sem Docker, banco ou rede.
- Atualizar `uv.lock` com `uv lock` ao alterar dependências. Rodar da raiz com `uv run --locked`; cobertura mínima de 95% com branches.

## Review Focus

1. Um PUT concluído e o seguinte interrompido: nenhum anexo visível; remover o que chegou ao bucket.
2. Dois uploads disputando a última vaga: somente um pode publicar; não deixar o outro objeto órfão.
3. Falha na exclusão seguida de reinício: acesso revogado, intenção durável e remoção idempotente.
4. Multipart sem `Content-Length` ou com nome malicioso: limitar bytes e não permitir injeção em cabeçalhos.
5. ID de um anexo combinado com outra tarefa válida: `404` sem ler ou excluir o objeto.

---

### Task 1: Domínio e serviço em memória

**Files:** criar `src/domain/attachment.py`, `src/services/attachment_repository.py`, `src/services/attachment_service.py`, `tests/unit/test_attachment_service.py`.

**Interfaces:** consumir `TaskNotFoundError(task_id)`. Produzir `Attachment(id: UUID, name: str, size: int)`, `Upload(name: str, size: int, stream: BinaryIO)` e `AttachmentService(repository, store)` com `upload(task_id: UUID, files: list[Upload]) -> list[Attachment]`, `list_all(task_id: UUID) -> list[Attachment]`, `download(task_id: UUID, attachment_id: UUID) -> tuple[Attachment, bytes]`, `delete(task_id: UUID, attachment_id: UUID) -> None`.

- [ ] **1.** Escrever testes com repositório e armazenamento em memória. `test_duplicate_uploads` verifica `first.id != second.id`, nomes iguais e bytes originais; `test_limits` aceita 10 e 10_000_000, rejeita 11 e 10_000_001 sem PUT. `test_invalid_name` rejeita vazio, `.` e `..`, controles, separadores e mais de 255 caracteres. `test_wrong_task` exige `TaskNotFoundError` e `store.calls == []`. `test_failed_second_put` exige `repository.visible == []` e duas reservas após erro. `test_delete` exige que a segunda remoção falhe como tarefa inexistente.
- [ ] **2.** Rodar `uv run --locked pytest tests/unit/test_attachment_service.py -q`; confirmar falha pela ausência do módulo.
- [ ] **3.** Implementar a entidade imutável e os erros de entrada, tamanho, quantidade e armazenamento. Validar lote antes dos efeitos. Definir `ObjectStore` com `put(key: UUID, stream: BinaryIO) -> None`, `get(key: UUID) -> bytes`, `delete(key: UUID) -> None`. A chave física é `attachments/{id}`; nunca derivá-la do nome.
- [ ] **4.** Definir `AttachmentRepository` por dono: `list_all(task_id: UUID) -> list[Attachment]`, `get(task_id: UUID, attachment_id: UUID) -> Attachment`, `delete(task_id: UUID, attachment_id: UUID) -> None` e `publication(task_id: UUID, items: list[Attachment]) -> AbstractContextManager[None]`. O serviço executa os PUTs dentro do contexto; sair normalmente publica o lote, erro preserva a compensação. Usar UUIDs novos por arquivo e não apagar diretamente no bloco de erro.
- [ ] **5.** Repetir o comando do passo 2; exigir todos verdes.
- [ ] **6.** Conferir o diff e criar commit `feat: define private attachment use cases and upload limits` somente com os arquivos da tarefa.

### Task 2: Persistência, concorrência e outbox

**Files:** criar `migrations/versions/0004_add_task_attachments.py`, `src/adapters/persistence/attachment_repository.py`, `src/adapters/persistence/attachment_outbox.py`, `tests/integration/test_attachment_repository.py`; alterar `migrations/env.py`, `tests/integration/conftest.py`, `tests/integration/test_migrations.py`.

**Interfaces:** implementar o protocolo da tarefa 1 em `SqlAlchemyAttachmentRepository(session: Session, *, owner_id: UUID)`. Produzir `AttachmentOutbox(session_factory, store).drain(task_id: UUID | None = None) -> int`, retornando a quantidade de intenções resolvidas.

- [ ] **1.** Testar `test_alembic_0004` com `head == '0004'`, `command.check`, upgrade/downgrade online e offline, recusa de downgrade com metadados ou pendências. Fixar os testes históricos de `0003` em `0003`, não `head`. Em `test_last_slot_race`, usar duas sessões e uma barreira antes de publicar: `assert sorted(results) == ['limit', 'published']` e `len(repo.list_all(task_id)) == 10`. `test_cascade_rollback` exige zero intenções após rollback e uma por arquivo após commit. `test_stale_reservation` verifica que uma reserva já consumida impede PUT. `test_drain_retry` simula erro seguido de nova instância e comprova que outra chave não fica bloqueada.
- [ ] **2.** Rodar `uv run --locked pytest tests/integration/test_{migrations,attachment_repository}.py -q`; confirmar falhas pelo novo head/repositório ausente.
- [ ] **3.** Criar `task_attachments(id UUID PK, task_id UUID FK ON DELETE CASCADE, name VARCHAR(255), size INTEGER)` com índice por tarefa e check de tamanho; `attachment_outbox(id UUID PK, task_id UUID, due_at TIMESTAMPTZ)` sem FK e com índice por vencimento. Trigger `AFTER DELETE` nos anexos grava `OLD.id`, `OLD.task_id` e hora atual inclusive na cascata. Mapear tabelas no ORM, importar em `migrations/env.py` e incluir ambas no `TRUNCATE` de testes. Proteger downgrade antes de remover trigger, função e tabelas.
- [ ] **4.** Filtrar consultas por `TaskRow.owner_id` e `task_id`, sem carregar passos. Na entrada de `publication`, conferir acesso e vagas, persistir reservas com vencimento em 5 minutos, travá-las por ID em nova transação e exigir o conjunto completo antes do `yield`. Na saída, travar a tarefa do dono com `FOR UPDATE`, contar em nova consulta READ COMMITTED e inserir metadados removendo as reservas no mesmo commit. Rollback não remove reservas. A listagem ordena por ID; `delete` exige linha do dono e faz commit.
- [ ] **5.** Implementar `drain` em sessões próprias: no máximo 10 intenções vencidas por rodada, uma por transação, em ordem de vencimento com `FOR UPDATE SKIP LOCKED`. Confirmar a remoção da intenção só após DELETE idempotente; em indisponibilidade reagendar para 30 segundos depois. Não consumir reservas futuras. Não fazer chamadas ao storage dentro da transação de exclusão da tarefa.
- [ ] **6.** Repetir o comando do passo 2 e rodar `uv run --locked pytest tests/integration/test_task_repository.py`; exigir sucesso e nenhuma diferença no Alembic.
- [ ] **7.** Criar commit `feat: persist attachment batches and durable cleanup intents` com os arquivos da tarefa.

### Task 3: Adaptador S3 e MinIO real

**Files:** criar `src/adapters/storage/__init__.py`, `src/adapters/storage/s3.py`, `tests/unit/test_s3.py`, `tests/integration/test_s3_minio.py`; modificar `tests/integration/conftest.py`, `pyproject.toml`, `uv.lock`, `.env.example`, `docker-compose.yml`, `scripts/dev.sh`.

**Interfaces:** consumir `ObjectStore` e o erro de armazenamento da tarefa 1. Produzir `S3ObjectStore(client, bucket: str)` e `create_s3_store() -> S3ObjectStore`; fixtures `s3_client`, `bucket_name`, `object_store` para inspeção direta e injeção.

- [ ] **1.** Escrever `test_private_roundtrip` com `get_object(...)["Body"].read() == payload`, GET anônimo recusado, dois DELETEs bem-sucedidos e `list_objects_v2(...)["KeyCount"] == 0`. `test_s3_configuration` exige configuração local explícita, AWS sem endpoint customizado e sem credenciais fixas; `test_s3_errors` exige erro genérico sem URL/chaves e fechamento de `Body`, inclusive na falha de leitura.
- [ ] **2.** Rodar `uv run --locked pytest tests/unit/test_s3.py tests/integration/test_s3_minio.py -q`; confirmar ausência do adaptador.
- [ ] **3.** Adicionar `boto3` com `uv add --no-sync boto3`, executar `uv lock` e `uv sync --locked`. Criar fixtures com `DockerContainer` do Testcontainers, imagem MinIO fixada em tag de release também usada no Compose, porta 9000 dinâmica, espera HTTP de prontidão, credenciais sintéticas explícitas, bucket privado exclusivo e limpeza por teste. Não usar `.env` nem fallback para a AWS nos testes.
- [ ] **4.** Implementar PUT simples, GET limitado a 10_000_001 bytes e DELETE via SDK com timeouts e retries finitos; traduzir erros sem expor resposta interna. `TODO_S3_BUCKET` e `TODO_S3_REGION` explícitos; `TODO_S3_ENDPOINT_URL`, `TODO_S3_ACCESS_KEY_ID` e `TODO_S3_SECRET_ACCESS_KEY` para MinIO com path-style. Na AWS usar credenciais da role. Sem criação de bucket em produção.
- [ ] **5.** No Compose publicar MinIO só em `127.0.0.1:9000`, com volume e healthcheck. Em `scripts/dev.sh`, limpar variáveis herdadas de storage, iniciar Compose com `--wait` e inicializar o bucket de modo idempotente apenas no endpoint local via SDK antes do Uvicorn. Adicionar campos locais ao exemplo, sem segredos reais.
- [ ] **6.** Repetir o comando do passo 2; exigir MinIO real e nenhum skip. Validar `sh -n scripts/dev.sh` e `docker compose --env-file .env.example config --quiet` com valores sintéticos para os campos obrigatórios vazios, sem imprimir credenciais.
- [ ] **7.** Criar commit `feat: use private S3 storage with disposable MinIO integration tests` com os arquivos da tarefa.

### Task 4: API protegida, limpeza automática e verificação final

**Files:** criar `src/adapters/http/attachment_routes.py`, `src/adapters/http/attachment_upload.py`, `src/adapters/http/attachment_cleanup.py`, `tests/unit/test_attachment_http.py`, `tests/integration/test_attachments_api.py`; alterar `src/adapters/http/app.py`, `src/adapters/http/routes.py`, `tests/integration/conftest.py`, `tests/unit/test_database_config.py`, `pyproject.toml`, `uv.lock`, `AGENTS.md`.

**Interfaces:** compor tarefas 1–3 via `create_app(database_url: str | None = None, *, jwt_secret: str | None = None, object_store: ObjectStore | None = None) -> FastAPI`. Injetar armazenamento nos testes, não criar clientes reais na importação. `read_uploads(request: Request) -> AsyncIterator[list[Upload]]` gerencia a vida dos temporários. `run_cleanup(outbox: AttachmentOutbox) -> None` é a rotina assíncrona periódica.

- [ ] **1.** Em `test_pdf_lifecycle`, exigir `201`, `set(item) == {'id', 'name', 'size'}`, lista com o PDF, `response.content == payload`, cabeçalhos seguros, bytes reais no MinIO, `204`, `404` e `KeyCount == 0`. `test_delete_task` apaga dois objetos e preserva outra tarefa. `test_foreign_and_mismatched_ids` compara o JSON ao `404` de tarefa para todas as operações. `test_auth_before_body` usa fluxo que falha se lido sem token. `test_chunked_and_unsafe_names` verifica `413` com limite, `422` sem eco, Unicode seguro e fechamento de temporários. `test_multipart_limits` exige sucesso para 10.000.000 bytes, `413` para 10.000.001 sem `Content-Length` e `409` para 11 partes, sem novos objetos nos casos recusados. `test_task_list_unchanged` compara SQL e JSON antes/depois e proíbe acesso ao bucket.
- [ ] **2.** Em `test_partial_put_recovery`, falhar no segundo PUT após gravar o primeiro no MinIO, exigir `503` sem detalhes, lista vazia e bucket vazio após vencer reservas e processar a fila. Em `test_delete_retry_after_restart`, simular erro só no DELETE, exigir `204`, `404`, objeto ainda presente, reiniciar aplicação sobre o mesmo banco/bucket e confirmar remoção periódica sem nova requisição, com prazo limitado. Testar também GET indisponível e concorrência pela última vaga verificando a contagem final no MinIO.
- [ ] **3.** Rodar `uv run --locked pytest tests/unit/test_attachment_http.py tests/integration/test_attachments_api.py -q`; confirmar falha pelo contrato ausente.
- [ ] **4.** Adicionar `python-multipart` via `uv add --no-sync python-multipart`, `uv lock` e `uv sync --locked`. Usar `ProtectedTaskRoute`, parser multipart incremental com limite total de 100_000_000 + 65_536 bytes, no máximo 10 partes `files`, limite real de 10_000_000 por arquivo e temporários fechados no erro. Não confiar em `Content-Length`, MIME ou nome do cliente. Aplicar `401/422/409/413/404/503` conforme desenho e executar I/O síncrono fora do event loop.
- [ ] **5.** Registrar o router em `/tasks/{task_id}/attachments`; POST `201`, GET lista `200`, GET `/{attachment_id}` `200` com `filename*` UTF-8 codificado e cabeçalhos do desenho, DELETE `/{attachment_id}` `204`. Após commit dos dois tipos de DELETE tentar `drain(task_id)` sem transformar falha de limpeza em falha da operação já confirmada.
- [ ] **6.** No lifespan preparar armazenamento e outbox, iniciar a rotina com espera inicial de 30 segundos, repetir após falhas transitórias e parar antes de descartar o engine. Usar thread para `drain` e intervalo reduzido injetado nos testes. Não conectar ao banco no startup. Injetar store em memória nos unitários e MinIO nas fixtures HTTP de integração.
- [ ] **7.** Repetir o comando do passo 3. Exigir sucesso e evidência de leitura e remoção diretamente no MinIO, não apenas do HTTP da aplicação.
- [ ] **8.** Atualizar `AGENTS.md` com contrato e exemplo multipart, variáveis, portas, bucket privado sem versionamento nem retenção, permissões IAM no prefixo, migração `0004`, exclusão eventual, recuperação e comandos de teste com Docker.
- [ ] **9.** Rodar `uv sync --locked`, `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked pyright`, `uv run --locked pyright --project .agents`, `uv run --locked pytest --cov=src --cov-report=term-missing --cov-fail-under=95` e `git diff --check`. Exigir todos verdes e cobertura ≥95%. Se Ryuk não montar o socket no Docker Desktop, usar somente no comando de testes o override documentado em `AGENTS.md`.
- [ ] **10.** Criar commit `feat: expose protected attachment endpoints and retry object cleanup` com os arquivos da tarefa. Conferir status e diff do branch sem versionar `.env`.
