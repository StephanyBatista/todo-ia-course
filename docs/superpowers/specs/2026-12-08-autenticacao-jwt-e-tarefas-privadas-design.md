# Autenticação JWT e tarefas privadas

## Objetivo e escopo

Permitir que qualquer pessoa crie a própria conta com e-mail e senha, obtenha um token e gerencie apenas suas tarefas. Cadastro e login são as únicas operações públicas. Não há administradores, compartilhamento de tarefas, confirmação de e-mail, recuperação de senha, refresh token nem logout nesta entrega. O JWT comprova autenticação na API, não a titularidade da caixa de e-mail.

## Abordagens

- **Token opaco no PostgreSQL:** validação por consulta a uma tabela de sessões; facilita revogação individual, mas exige persistir e expirar sessões.
- **JWT assinado (opção escolhida):** permite verificar assinatura e validade sem tabela de sessões e sem persistir o token. Exige uma chave bem protegida; não há revogação individual do JWT nesta entrega. A identidade ainda é consultada no banco para confirmar que a conta existe.

Para as tarefas, o repositório fica vinculado ao usuário autenticado na composição da requisição. Filtrar em SQL em cada operação evita carregar dados de outros usuários para depois decidir se a operação deveria ser permitida. Não dependeremos de estado de sessão do PostgreSQL ou de Row-Level Security nesta entrega.

## Contrato HTTP

| Rota | Autenticação | Resultado |
| --- | --- | --- |
| `POST /users` | Pública | Recebe JSON `email` e `password`; responde `201` com `id` e `email`. E-mail já cadastrado retorna `409`, inclusive em tentativas simultâneas. Não emite token. |
| `POST /login` | Pública | Recebe JSON `email` e `password`; retorna `200` com `access_token` e `token_type: "bearer"`, e `Cache-Control: no-store`. E-mail inexistente e senha incorreta retornam o mesmo `401`. |
| Rotas `/tasks` e `/tasks/{task_id}…` | `Authorization: Bearer <token>` | Mantêm payloads, respostas e regras atuais. Cada operação só enxerga tarefas do titular do token. |

Tokens ausentes, inválidos, expirados ou vinculados a uma conta inexistente retornam `401` com `WWW-Authenticate: Bearer` nas rotas protegidas. Toda operação autenticada sobre tarefa de outro usuário, inclusive atualização de passo, retorna o mesmo `404` de uma tarefa inexistente. Na criação, a API define o dono pelo token; o cliente não pode atribuir nem transferir a propriedade. Não expor `owner_id` no contrato de tarefas. Uma conta nova começa com lista vazia. Aplicar autenticação no roteador inteiro de tarefas antes de decodificar ou validar o corpo: um pedido sem token válido recebe `401` mesmo com JSON malformado. Após autenticar, preservar a ordem atual: corpo ou parâmetros inválidos retornam `422` antes da busca; uma requisição válida sobre tarefa alheia ou inexistente retorna `404`. Manter cadastro e login em roteador público separado. Desabilitar as rotas automáticas `/docs`, `/redoc` e `/openapi.json`.

Validar e normalizar e-mail da mesma forma no cadastro e no login (remover espaços nas pontas e tornar toda a identificação insensível à caixa). E-mails inválidos e senhas fora dos limites retornam `422`. A política desta entrega é de 15–128 caracteres no cadastro; no login, aceitar de 1 a 128 para checar a credencial. Não normalizar nem truncar senhas. Nunca devolver senha/hash nem reproduzir valores recebidos ou o corpo do cadastro e login em erros de validação. O conflito `409` no cadastro informa que um e-mail já está em uso; o login não diferencia motivos da rejeição.

## Autenticação e configuração

Usar Argon2id via biblioteca mantida, com salt gerado pela biblioteca, e verificar um hash fictício quando o e-mail não existir para reduzir diferenças de tempo no login. Persistir só o hash de senha. Não registrar senhas, tokens ou a chave em logs.

Usar PyJWT com `HS256` fixado no emissor e no validador, `sub` com o UUID da conta, `iat`, `exp`, `iss` e `aud` obrigatórios e verificados. Usar `iss` e `aud` fixos para esta API e validade de 30 minutos, sem renovação automática. Exigir `TODO_JWT_SECRET` na inicialização sem fallback; documentar geração com 32 bytes aleatórios (64 caracteres hexadecimais) e avaliar o formato sem imprimir o valor. A chave é específica por ambiente; trocar a chave invalida todos os tokens emitidos com a anterior. Usar HTTPS fora de desenvolvimento local. Limitação de tentativas e proteção contra abuso de cadastro são pré-requisitos externos para uma exposição pública. Esta entrega documenta essa condição, mas não configura nem testa proxy/gateway e não inclui limitador na aplicação.

## Persistência e migração

- Adicionar `users` com UUID, e-mail normalizado único e hash da senha. Garantir a unicidade via banco e traduzir somente a violação desse vínculo em `409`.
- Adicionar `tasks.owner_id` como chave estrangeira obrigatória para `users.id`, indexada. Os passos herdam a proteção pelo vínculo existente com a tarefa. Aplicar o filtro pelo dono no `SELECT`, na aquisição de lock, na atualização e na exclusão; gravar sempre o dono fornecido pelo contexto autenticado. Preservar a semântica atual de lock das atualizações de passos.
- A migration `0003` sucede `0002`, sem alterá-la. Não há dados de produção a migrar. Se o banco ainda tiver tarefas antigas sem dono, abortar a migration transacionalmente, sem atribuir dono nem excluir dados. No downgrade para `0002`, recusar quando houver tarefas ou contas, para não tornar tarefas privadas compartilhadas nem apagar credenciais silenciosamente; documentar as condições de migração e downgrade.

## Arquitetura e aceitação

Manter casos de uso de identidade em `src/services/`, entidade de usuário em `src/domain/` e adaptadores de banco, hash, JWT e HTTP fora do domínio. Autenticar antes que o FastAPI leia o corpo, com uma classe de rota do roteador protegido. Consultar a conta em uma sessão curta, fora do loop assíncrono, e disponibilizar somente o UUID autenticado ao processamento da requisição. Preservar a sessão por requisição existente para as operações de tarefas. O domínio e o formato HTTP de `Task` permanecem independentes da identidade; a instância do repositório de tarefas recebe o UUID autenticado e o usa em todos os métodos. Atualizar `AGENTS.md`, `.env.example`, dependências e `uv.lock`. Bibliotecas e nomes internos, salvo decisões explícitas acima, ficam a cargo da implementação.

- Testes unitários sem banco para cadastro, login, validação de token/configuração e casos de uso com repositórios em memória.
- Testes de integração PostgreSQL/Testcontainers para cadastro, login, ausência de senha em resposta/armazenamento seguro, duplicidade, Bearer obrigatório em **todas** as rotas de tarefas, expiração, assinatura inválida, precedência de `401` com JSON malformado e de `422` após autenticar, e uso de duas contas para comprovar isolamento na listagem, criação, consulta, atualização de tarefa/passo e exclusão. Verificar que uma tentativa cruzada não modifica dados.
- Testar migration em banco vazio, recusa transacional com tarefas antigas e recusa de downgrade com dados; manter os testes de `0002`. Executar a suíte completa.
