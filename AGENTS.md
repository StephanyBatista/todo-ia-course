# Instruções do projeto Todo List

API REST em Python 3.14 com FastAPI, PostgreSQL, SQLAlchemy 2 e psycopg 3. Use `uv` para instalar dependências e execute os comandos abaixo a partir da raiz do projeto. Ao alterar dependências, atualize `uv.lock` com `uv lock`.

## Desenvolvimento local

Pré-requisitos: `uv` com Python 3.14 disponível, Docker em execução e Docker Compose v2 com suporte a `up --wait`. A porta local 5432 precisa estar livre para o PostgreSQL.

```bash
uv sync --locked
cp .env.example .env                     # ajuste as credenciais locais, se necessário
uv run --locked python -c 'import secrets; print(secrets.token_hex(32))'
# Preencha TODO_JWT_SECRET no .env com a chave gerada antes de iniciar.
./scripts/dev.sh
```

`TODO_JWT_SECRET` não tem valor padrão: o exemplo contém um campo vazio. Gere uma chave diferente para cada ambiente (32 bytes aleatórios, representados por 64 caracteres hexadecimais). Gere-a em um terminal privado e não registre senhas, tokens ou a chave em logs. Trocar a chave invalida todos os tokens assinados com a anterior.

O script carrega `.env` explicitamente no Compose e no `uv`, sem herdar a chave JWT nem as credenciais do PostgreSQL de outro ambiente. Aguarda o PostgreSQL 17 local ficar pronto, aplica as migrations e só então inicia o Uvicorn. A porta do PostgreSQL só está publicada em `127.0.0.1`. Interrompa o Uvicorn com `Ctrl+C` e use `docker compose --env-file .env stop` para parar o banco sem apagar seu volume.

Mantenha `POSTGRES_USER`, `POSTGRES_PASSWORD` e `POSTGRES_DB` de acordo com `TODO_DATABASE_URL` em `.env`. As variáveis `POSTGRES_*` inicializam o volume vazio; trocar o arquivo não altera as credenciais de um volume já inicializado. Use uma URL `postgresql+psycopg://` com nome do banco e aplique percent-encoding aos caracteres reservados nas credenciais da URL (ex.: `@` → `%40`, `%` → `%25`); a senha `POSTGRES_PASSWORD` continua em texto literal, como no exemplo. Não versione `.env` nem exponha a URL em logs.

## Cadastro, login e tarefas privadas

- `POST /users` é público e recebe JSON com `email` e `password` (15 a 128 caracteres). Retorna `201` com `id` e `email`, sem token. E-mail já cadastrado retorna `409`.
- `POST /login` é público e recebe JSON com `email` e `password` (1 a 128 caracteres). Retorna `200` com `access_token` e `token_type: "bearer"`, com `Cache-Control: no-store`. E-mail não cadastrado e senha incorreta retornam o mesmo `401`. Nos dois endpoints, o e-mail é validado sem distinguir maiúsculas de minúsculas e sem considerar espaços nas pontas; a senha não é normalizada nem truncada. Erros de validação não repetem o corpo nem os valores recebidos.
- Envie `Authorization: Bearer <token>` em todas as operações de tarefas. O token vale 30 minutos, sem renovação automática, e não comprova titularidade do e-mail. A API atribui o dono na criação, não expõe `owner_id` e só permite acesso às tarefas da conta autenticada; uma conta nova começa com a lista vazia.
- Nas rotas de tarefas, um token ausente, inválido, expirado ou de conta inexistente retorna `401` com `WWW-Authenticate: Bearer` antes de ler o corpo, mesmo se o JSON estiver malformado. Depois de autenticar, corpo ou parâmetros inválidos retornam `422` antes da busca; um pedido válido para tarefa alheia ou inexistente retorna o mesmo `404`, inclusive na atualização de passo.

A documentação interativa e o esquema OpenAPI não são publicados pela API (`/docs`, `/redoc` e `/openapi.json` desabilitados).

### Prazos das tarefas

- `POST /tasks` aceita `due_at` opcional com data e hora ISO 8601 e `Z` ou offset explícito. Por exemplo, `2026-07-20T15:00:00-03:00` é devolvido como `2026-07-20T18:00:00Z`. Omitir ou enviar `null` cria uma tarefa sem prazo. Prazos no passado são permitidos. Data sem hora, horário sem fuso e timestamp numérico retornam `422`; erros de validação de tarefas não repetem dados recebidos.
- No `PATCH /tasks/{task_id}`, omita `due_at` para manter o prazo, envie `null` para removê-lo ou envie um novo instante para substituí-lo. Tarefas com passos também podem ter o prazo editado, mas enviar `completed` nelas continua retornando `409` sem salvar nenhuma alteração. Concluir ou reabrir uma tarefa mantém seu prazo.
- Toda resposta de tarefa inclui `due_at` em UTC ou `null`. `GET /tasks` lista pendentes antes das concluídas. Dentro de cada grupo, lista por prazo crescente, com tarefas sem prazo ao final e UUID crescente como desempate. Essa ordem substitui a ordenação anterior, que usava apenas o UUID. A API não calcula status: para mostrar uma pendência atrasada, compare seu prazo ao instante atual; para mostrar o que vence hoje, compare as datas no fuso escolhido pelo usuário.

## Migrations e deploy/CI

A API exige `TODO_DATABASE_URL` e `TODO_JWT_SECRET` explícitas e validadas ao iniciar e não cria tabelas. Antes de iniciar ou atualizar a aplicação em outro ambiente, injete a URL, as credenciais do PostgreSQL de destino e a chave JWT pelo ambiente/gerenciador de segredos. Execute `uv run alembic upgrade head` em uma única etapa separada do deploy, não em cada réplica. A CLI do Alembic não lê `.env` por conta própria. As revisões ficam em `migrations/versions/` e são a fonte do DDL. Arquivos SQLite antigos não são lidos, importados nem removidos.

Use HTTPS fora do desenvolvimento local. Antes de expor a API publicamente, configure limitação de tentativas de login e proteção contra abuso de cadastro (rate limiting no gateway). Essas proteções são requisitos externos: esta entrega não configura nem testa o gateway e não inclui limitador na aplicação.

A revisão `0002` guarda os títulos de tarefas e passos em `BYTEA` com UTF-8 para preservar `U+0000`. O downgrade para `0001` é reversível para títulos representáveis em `VARCHAR(200)`. Se algum título contiver `U+0000`, o PostgreSQL aborta o downgrade inteiro sem modificar os títulos nem a versão do esquema.

A revisão `0003` exige um dono para cada tarefa. O upgrade a partir de `0002` recusa um banco com tarefas antigas sem dono: não atribui donos nem exclui dados. O downgrade de `0003` para `0002` só é permitido sem tarefas nem contas, para não tornar tarefas privadas compartilhadas nem apagar credenciais. Se uma dessas verificações falhar, a transação é abortada sem mudar dados, esquema ou versão. Preserve os dados e avalie o destino deles separadamente antes de tentar outra migração; não automatize a exclusão para contornar a recusa.

A revisão `0004` adiciona `tasks.due_at` como `timestamptz` anulável. Tarefas existentes ficam sem prazo. O downgrade para `0003` preserva tarefas, passos e contas, mas elimina os prazos armazenados.

## Observabilidade com Sentry

A integração FastAPI é ativada na inicialização da aplicação quando `SENTRY_DSN` está preenchida. Configure o DSN do seu projeto no `.env` local ou injete a variável no ambiente do deploy. Use `SENTRY_ENVIRONMENT` para distinguir ambientes. O SDK envia erros e amostra 10% das transações por padrão; ajuste `SENTRY_TRACES_SAMPLE_RATE` entre `0` (só erros) e `1` (todas as transações). A coleta de corpos HTTP, cabeçalhos de requisição, cookies, parâmetros de URL e variáveis locais de exceções está desativada.

Os testes em `tests/unit/test_sentry.py` verificam a captura de erros e transações sem enviar eventos ao Sentry.

## Qualidade de código e CI

Antes de abrir um PR, valide o lint, a formatação e os tipos a partir da raiz do projeto:

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pyright
uv run --locked pyright --project .agents
```

O Ruff organiza imports e formata com largura de linha de 100 caracteres. Para aplicar os ajustes automáticos, use `uv run --locked ruff check --fix .` e `uv run --locked ruff format .`. O Pyright usa o modo `standard` no Python 3.14; a segunda execução inclui os scripts em `.agents`, que o Pyright ignora por padrão por estarem em uma pasta oculta.

O workflow `build` (`.github/workflows/build.yml`) roda na abertura, reabertura e atualização de PRs. Os jobs `Lint & Format`, `Type Check` e `Tests & Coverage` executam essas verificações e a suíte completa com cobertura mínima de 95%. Para bloquear o merge em caso de falha, configure os três checks como obrigatórios nas regras da branch `main` no GitHub.

## Comandos de teste

```bash
uv run pytest tests/unit                  # sem Docker nem banco
uv run pytest tests/integration           # requer Docker em execução
uv run pytest                             # suíte completa
uv run pytest --cov=src --cov-report=term-missing --cov-fail-under=95
```

Para rodar integração e cobertura no CI, disponibilize o Docker ao job. O Testcontainers sobe um PostgreSQL 17 descartável, aplica Alembic com a URL do próprio contêiner e limpa os dados entre os testes. Não é necessário executar Compose nem fornecer `.env` ou a URL de um banco de desenvolvimento/produção. A falta de Docker faz a integração falhar, não pular.

Se o Ryuk falhar ao montar o socket no Docker Desktop, aplique o override apenas ao comando de teste, mantendo o Ryuk habilitado:

```bash
TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock uv run --locked pytest tests/integration
```

Use o mesmo prefixo ao rodar a suíte completa com cobertura, se necessário. Não exporte a variável globalmente.

## Skills compartilhadas

Mantenha uma única cópia de cada skill em `.agents/skills/`. Pi, Codex e OpenCode descobrem as skills diretamente nessa pasta. Para o Claude Code, mantenha os links simbólicos relativos em `.claude/skills/` apontando para as pastas correspondentes. Ao versionar uma skill, inclua seus arquivos e o link, sem copiar o conteúdo.

Abra a ferramenta na raiz do projeto e peça:

- “Use a skill `validar-fluxo-todo` para validar …” para conferir um comportamento com os testes existentes.
- “Use a skill `gerar-tarefa-todo`” para gerar, com Faker, um JSON com um título e três passos para `POST /tasks`, sem cadastrar nada.

## Revisão das regras de negócio no Pi

Com `pi-subagents` instalado, abra o Pi na raiz e peça: “Execute o agent `reviewer-business` para revisar as regras de negócio.” O agente em `.pi/agents/reviewer-business.md` compara o código com o contrato de referência e reporta divergências, mesmo se os testes passarem. Ele não roda automaticamente nem corrige código. Se o Pi já estava aberto ao adicionar o agente, use `/reload`.

Atualize o contrato no agente apenas depois de aprovar explicitamente uma mudança de regra, junto com os testes correspondentes.

## Arquitetura

- `src/domain/`: entidades e invariantes de negócio. Cada entidade deve ficar em seu próprio arquivo. Não importe FastAPI nem SQLAlchemy aqui.
- `src/services/`: casos de uso e interfaces para persistência. Dependa do domínio, não dos adaptadores.
- `src/adapters/http/`: rotas, esquemas HTTP e composição das dependências da aplicação.
- `src/adapters/persistence/`: mapeamento SQLAlchemy, sessões e implementação do repositório PostgreSQL. Não exponha modelos ORM ao domínio.

## Testes e mudanças

- Ao mudar uma regra ou corrigir um bug, acrescente testes unitários em `tests/unit/`, cobrindo sucesso e falha. Teste os casos de uso com um repositório em memória, sem HTTP nem banco.
- Use `tests/integration/` para validar os contratos HTTP e a persistência com o PostgreSQL descartável do Testcontainers. Nunca execute testes contra o banco de desenvolvimento ou produção.
- Rode a suíte completa antes de concluir. Atualize este arquivo se comandos, arquitetura ou contrato da API mudarem.
