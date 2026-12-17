# Anexos privados de tarefas — issue #3

Guardar comprovantes junto à tarefa, sem mudar o custo da leitura das tarefas. Só a conta dona da tarefa pode enviar, listar, baixar ou apagar arquivos. A API não oferece links públicos, compartilhamento, execução, preview, renomeação, busca, antivírus, lixeira, cota por conta nem cobrança.

## Abordagens

- **PostgreSQL com BYTEA:** simplifica transações e backup, mas os arquivos passam a pesar no banco. A escolha aprovada foi **S3 em produção e MinIO local**, com a mesma implementação `boto3` e testes de integração contra MinIO real. O PostgreSQL guarda os metadados e as exclusões pendentes, nunca os bytes.
- **Excluir diretamente no S3** antes do commit pode perder um arquivo válido; depois do commit, uma falha pode deixar um objeto sem referência. Usar **Transactional Outbox**, com tentativa imediata após o commit e repetição automática. O acesso acaba no commit; recuperar espaço pode demorar se o armazenamento estiver indisponível.
- **Download pela API** em vez de URL pré-assinada ou exibição inline: a autenticação vale a cada acesso e nenhum conteúdo enviado é servido como código. Aceitar qualquer tipo, inclusive arquivos repetidos como anexos independentes.

## Contrato proposto para implementar as decisões

Todas as rotas usam `ProtectedTaskRoute`: autenticação antes da leitura do corpo (`401`), validação antes da busca, e o mesmo `404` de `TaskNotFoundError(task_id)` para tarefa alheia, ausente, anexo ausente ou de outra tarefa. Nunca ecoar dados binários, credenciais, chaves internas, URLs do storage ou mensagens do SDK nos erros.

Em `/tasks/{task_id}/attachments`:

- `POST` multipart, campo `files` repetível, um ou mais arquivos. `201` com uma lista de `{id, name, size}` na ordem de envio, tamanho em bytes. Publicação do lote inteiro ou de nenhum anexo. Até 10 MB (10.000.000 bytes) por arquivo e 10 anexos por tarefa. Erros claros: `413` por tamanho, `409` por quantidade, `422` por entrada inválida. Limitar o fluxo recebido mesmo sem `Content-Length`, validar o tamanho real e fechar temporários. Usar nome simples de até 255 caracteres, sem caminho nem controles.
- `GET` retorna apenas a lista de metadados, inclusive `[]`. Não alterar as respostas, consultas nem o carregamento de passos de `GET /tasks` e `GET /tasks/{task_id}`.
- `GET /{attachment_id}` entrega os bytes como `application/octet-stream`, `Content-Disposition: attachment` com nome codificado, `X-Content-Type-Options: nosniff` e `Cache-Control: private, no-store`. Erros de armazenamento no envio ou leitura retornam `503` genérico.
- `DELETE /{attachment_id}` ou `DELETE /tasks/{task_id}` retorna `204` após remoção lógica definitiva. Sem falhas, o objeto também sai do bucket nessa operação. Uma nova consulta retorna `404` mesmo se a limpeza estiver pendente.

## Integridade e operação

A implementação seguirá a arquitetura existente: domínio para metadados e limites, serviços com interfaces de persistência e de objetos, adaptadores HTTP, SQLAlchemy e S3. Usar Python 3.14, FastAPI, PostgreSQL 17, Alembic e `uv` com `uv.lock`. Chaves opacas e únicas, sem nome original. Bucket privado dedicado, sem versionamento nem retenção, para que `DeleteObject` não crie somente um marcador. A AWS usa a cadeia de credenciais do SDK e permissões mínimas; o endpoint e as credenciais locais são explícitos. Compose e `scripts/dev.sh` devem disponibilizar o MinIO e o bucket local sem afetar a AWS.

Detalhes técnicos propostos: reservar uma intenção durável de limpeza por objeto antes do primeiro PUT. Bloquear as reservas durante o envio; se a limpeza já as consumiu, não enviar. Revalidar a tarefa e contar sob trava da tarefa antes de publicar o lote na mesma transação que remove as reservas. Falha ou interrupção deixa as reservas disponíveis para limpeza; nunca apagar por suposição após um commit incerto. Adiar a primeira tentativa de compensação para acomodar PUTs em trânsito. A exclusão de metadados, inclusive por cascata, gera uma intenção por objeto na própria transação. Processar com operações idempotentes, sem concorrência sobre a mesma intenção, com tentativas limitadas por rodada e reagendamento de falhas. O processamento periódico deve sobreviver à reinicialização da API e não bloquear o loop HTTP.

## Verificação

Cobrir regras em memória e contratos HTTP com PostgreSQL e MinIO descartáveis via Testcontainers, sem usar `.env`, serviços locais de desenvolvimento nem AWS. Verificar bytes e ausência física diretamente no bucket, isolamento entre contas, limites e concorrência, falhas parciais, repetição após interrupção e ausência de consultas extras na listagem. Documentar configuração, limites, semântica de exclusão, migração e execução no `AGENTS.md`. Manter Ruff, Pyright e suíte completa com cobertura mínima de 95%.
