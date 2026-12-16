# Ruff, Pyright e workflow `build`

O objetivo é detectar problemas de lint, formatação, tipos e regressões em pull requests sem mudar o contrato da API.

## Abordagem

Usar as dependências de desenvolvimento do `uv` e o mesmo lockfile em desenvolvimento e no CI. O perfil `standard` do Pyright cobre todo o código Python versionado sem exigir a refatoração de tipos que uma adoção imediata de `strict` traria. O Ruff organiza imports, faz lint e valida a formatação (100 colunas). Ambos usam Python 3.14.

Antes de criar o workflow, lint, formatação, tipagem e suíte completa precisam passar localmente com cobertura de pelo menos 95%. O workflow `build` repete as verificações em três jobs independentes no Ubuntu, na abertura, reabertura ou atualização de PRs. Os testes de integração usam o Docker do runner e PostgreSQL descartável. Não faz parte da mudança configurar a proteção da branch no GitHub.
