# Átrio ERP

Sistema de gestão empresarial em desenvolvimento, construído com Python, FastAPI, SQLAlchemy, SQLite e uma interface web em HTML, CSS e JavaScript. Esta versão é destinada a estudos e demonstração; ainda não está pronta para uso comercial.

## Demonstração online

[Experimente a demonstração do Átrio ERP](https://lucasr-creator.github.io/atrio-erp/). Os dados são fictícios e ficam apenas no navegador. A demonstração não utiliza a API ou banco de dados do sistema completo.

## O que esta versão oferece

- Cadastro de empresas e autenticação com senhas protegidas por Argon2.
- Painel com indicadores e atividades recentes.
- Cadastro de produtos, movimentação de estoque e registro de vendas com um produto por venda na interface.
- Lançamentos financeiros e cadastro de clientes e fornecedores.
- API com rotas adicionais para filiais, relatórios e outros registros. Algumas dessas rotas ainda não possuem telas nesta nova interface.

A interface foi recriada porque os arquivos originais não estavam no repositório. O módulo fiscal registra informações, mas não emite nem transmite notas fiscais oficiais.

## Executar no Windows

Instale Python 3.11 ou superior e Git. No terminal:

```powershell
git clone https://github.com/LucasR-creator/atrio-erp.git atrio-erp
cd atrio-erp
.\iniciar_windows.bat
```

Ou execute manualmente:

```powershell
python -m venv .venv
.\.venv\Scripts\activate
python -m pip install -r requirements.txt
python migrate_database.py
python -m uvicorn main:app --reload
```

Abra http://127.0.0.1:8000. Para o painel, crie uma conta e entre em http://127.0.0.1:8000/painel. A documentação da API fica em http://127.0.0.1:8000/docs fora do ambiente de produção.

No Linux ou macOS, ative o ambiente com `source .venv/bin/activate` e execute os demais comandos equivalentes.

## Testes

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Os testes usam um banco SQLite temporário e verificam autenticação, limite de tentativas compartilhado, permissões, validação, estoque, vendas simultâneas, idempotência, relatórios, migrações, restauração e isolamento entre empresas.

O GitHub Actions executa a suíte em SQLite e PostgreSQL a cada push ou pull request. Para rodar localmente contra PostgreSQL, defina `ATRIO_TEST_POSTGRES_URL` com uma conexão destinada exclusivamente a testes e um banco chamado `atrio_test`. Os testes eliminam e recriam as tabelas desse banco de testes.

### Integridade das vendas e do estoque

- Uma venda baixa o saldo com um `UPDATE` condicional e atômico. Se o estoque não for suficiente, a API devolve HTTP 409. Ajustes manuais usam a mesma regra; entradas simultâneas somam o saldo por meio de `ON CONFLICT DO UPDATE`.
- Estoque, itens, venda, movimentos, financeiro e atividade são gravados na mesma transação. Uma falha em qualquer item desfaz toda a operação.
- A regressão de dez vendas simultâneas para uma unidade verifica que apenas uma venda é registrada e que o financeiro recebe apenas uma entrada.
- `POST /api/sales` requer o cabeçalho `Idempotency-Key` (16 a 128 caracteres, letras, números, hífen ou sublinhado). O navegador gera uma chave por tentativa, mantém a mesma chave após falha de comunicação e descarta a reserva local depois de confirmar a venda. Os clientes da API devem seguir a mesma regra. Reenviar a mesma chave e conteúdo devolve o pedido original; reutilizar com conteúdo diferente retorna HTTP 409. Uma venda rejeitada desfaz a reserva da chave.
- As exportações CSV incluem todos os registros da empresa. As listagens recentes continuam limitadas a 300 vendas e 500 lançamentos para preservar a interface.
- A baixa de contas pendentes registra a data efetiva da liquidação. Para lançamentos já pagos na versão anterior, a data original da baixa é desconhecida; o painel usa a criação como aproximação. O resultado operacional combina receita e custo de vendas com despesas pagas no mês; não substitui uma demonstração contábil por competência.
- As métricas são calculadas com agregações SQL; a série mostra meses com vendas nos oito meses de calendário recentes.
- O painel calcula dia, mês e ano em `America/Bahia` por padrão, mas armazena as datas em UTC. Configure a variável de ambiente `BUSINESS_TIMEZONE` para outro fuso IANA; o Docker Compose também aceita essa configuração.
- As colunas monetárias atuais são inteiros em centavos. Para manter compatibilidade com SQLite e PostgreSQL sem alterar bancos existentes, valores novos e totais de venda são limitados a R$ 21.474.836,47. Uma migração para colunas de maior capacidade poderá ampliar esse limite.
- A correção evita novas baixas inconsistentes pela API. Ela não tenta reconciliar vendas ou saldos históricos; faça backup e confira movimentações anteriores, se houver.

## Segurança e limitações

O limite de login permite cinco tentativas por endereço de rede em uma janela de 15 minutos iniciada na primeira tentativa, incluindo logins bem-sucedidos. O contador é persistido no banco e compartilhado entre processos. Configure corretamente proxies confiáveis e HTTPS antes de exposição pública. Sessões expiradas são removidas em novos logins.

Administradores e proprietários podem gerenciar produtos, estoque, finanças, relatórios e fornecedores. O papel `employee` permite consultar produtos sem custo, registrar e consultar vendas sem custo, e gerenciar clientes. Ainda não existe interface de administração de usuários; o cadastro público cria um proprietário em sua própria empresa.

A documentação interativa em desenvolvimento inclui o cabeçalho de segurança nas operações e usa uma política CSP limitada aos recursos necessários ao Swagger. A interface normal mantém sua política restritiva.

O SQLite habilita as chaves estrangeiras declaradas em cada conexão. Bancos históricos devem ser auditados antes de uso real, pois a ativação não repara referências órfãs anteriores. Algumas relações legadas continuam verificadas pela API.

Não publique bancos reais, credenciais, tokens ou backups. Antes de implantação comercial, valide carga, PostgreSQL, autenticação, recuperação e permissões em ambiente real. O Docker Compose em modo produção exige HTTPS por proxy para que o cookie seguro funcione.

## Migrações e recuperação

Antes de atualizar um banco existente, pare o servidor e faça um backup. Com as dependências instaladas, execute:

```bash
python migrate_database.py
```

O comando aplica migrations Alembic em bancos versionados, cria bancos novos e adota bancos legados compatíveis, sem apagar dados. Se o esquema legado tiver diferenças não previstas, o processo é interrompido para revisão. Use `alembic current` e `alembic check` para conferir a revisão. O início normal da aplicação ainda cria tabelas ausentes para manter compatibilidade com a execução local anterior; use a migração para instalar os índices em bases já existentes.

Para restaurar um backup SQLite, sempre escolha um destino novo:

```bash
python restaurar_backup.py "copia.db" "data/atrio-restaurado.db"
```

A ferramenta verifica integridade e referências declaradas e recusa sobrescrever o destino. Faça a troca do banco apenas após conferir a cópia restaurada. Para PostgreSQL, use os utilitários nativos de backup e restauração, testados fora do banco de produção.


## Estrutura

- `main.py`: rotas da API e regras de negócio.
- `stock_service.py`: regras de movimentação atômica de estoque.
- `transaction_service.py`: idempotência e limite compartilhado de login.
- `dashboard_service.py`: agregações do painel no banco.
- `migrations/` e `migrate_database.py`: histórico de esquema e adoção de bancos existentes.
- `restaurar_backup.py`: recuperação SQLite em arquivo novo.
- `.github/workflows/tests.yml`: testes automáticos em SQLite e PostgreSQL.
- `models.py`: modelos e tabelas do banco de dados.
- `schemas.py`: validação dos dados recebidos pela API.
- `static/`: páginas e recursos da interface.
- `tests/`: testes automatizados da API.
- `backup_automatico.py`: utilitário de backup.
- `Dockerfile` e `docker-compose.yml`: configuração de contêiner.

## Arquitetura

O navegador carrega a interface em `static/`, que conversa com as rotas da API FastAPI. Os modelos de entrada validam as requisições; o SQLAlchemy usa os modelos de banco para persistir os dados. A demonstração online é estática e usa dados locais fictícios.

```mermaid
flowchart LR
    A[Interface web] --> B[API FastAPI]
    B --> C[Validação Pydantic]
    B --> D[SQLAlchemy]
    D --> E[Banco de dados]
```

## Interface

Painel da demonstração online com dados fictícios:

![Painel da demonstração Átrio ERP](painel-demo.jpg)

## Autor

Lucas Rocha da Cruz — [LucasR-creator](https://github.com/LucasR-creator).

