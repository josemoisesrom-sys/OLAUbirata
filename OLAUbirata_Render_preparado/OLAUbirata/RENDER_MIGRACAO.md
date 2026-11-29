# OLAUbiratã — implantação do cérebro no Render

## Separação de responsabilidades

O Render hospeda **somente** `cerebro.py` + `protocolo.py`. O `server.py` principal continua no computador da escola: ele acessa arquivos, PDFs, planilhas, biblioteca, histórico e executa operações locais. Não publique `server.py` no Render.

O protocolo continua aceitando apenas pedido textual anonimizado e contexto limitado. Não há campos para upload de arquivos, PDFs, planilhas ou caminhos locais. A resposta é JSON validado; o computador local continua responsável por confirmar e executar.

## Arquivos adicionados para Render

- `Dockerfile`: imagem leve para teste/Render Free; não instala nem baixa GGUF.
- `requirements-render.txt`: dependências HTTP mínimas.
- `render.yaml`: Blueprint com health check e secrets não sincronizados.
- `Dockerfile.render-gguf` + `requirements-render-gguf.txt`: variante opcional para hospedar o GGUF em plano pago com RAM e disco adequados.
- `cerebro.py`: adiciona `/healthz`, readiness autenticada em `/v1/saude`, log sem IP e `CEREBRO_CTX` configurável.

## Importante: plano gratuito e GGUF

O plano Free de Web Service do Render tem **512 MB de RAM e 0,1 CPU**. Ele suspende após 15 minutos sem tráfego, leva aproximadamente um minuto para acordar e perde o filesystem local ao suspender/reiniciar/reimplantar. É adequado para validar a API, não para servir este GGUF em produção.

O modelo configurado no projeto é `Qwen/Qwen2.5-1.5B-Instruct-GGUF`, arquivo `qwen2.5-1.5b-instruct-q4_k_m.gguf`. O arquivo Q4_K_M publicado no repositório oficial tem cerca de **1,12 GB**. Só o arquivo já excede os 512 MB de RAM do Render Free; a inferência ainda precisa de memória para runtime, contexto/KV cache e buffers. Portanto, **não é viável carregar esse GGUF no plano gratuito**. Nem a quantização Q2_K (~753 MB) cabe integralmente nos 512 MB.

`llama-cpp-python` é compatível com GGUF e com Linux/CPU quando compilado com CMake; o Dockerfile opcional inclui compiladores e `CMAKE_ARGS="-DGGML_NATIVE=OFF"`. Isso resolve a compatibilidade de build, não a falta de RAM. Não foi feito benchmark real de inicialização/inferência neste ambiente.

### Opções recomendadas

1. **Render Free para validar a infraestrutura:** mantenha `CEREBRO_BACKEND=eco`. A API sobe sem baixar modelo, mas `eco` sempre responde `nao_entendi`; não é um cérebro funcional.
2. **Render Free + inferência externa:** configure `CEREBRO_BACKEND=api`, `HF_TOKEN` como Secret e `CEREBRO_MODELO_API` com um modelo que esteja efetivamente disponível no provedor Hugging Face escolhido. O custo, quota e disponibilidade são do provedor externo, não do Render; não há garantia de uso gratuito.
3. **GGUF dentro do Render:** use `Dockerfile.render-gguf`, escolha uma instância paga com RAM suficiente e configure um disco persistente montado em `/var/data` para cache do modelo. Para Q4_K_M, 2 GB é apertado; planeje pelo menos 4 GB para testes e margem de operação. O tempo de download/carregamento deve ser medido no serviço real. A variante GGUF não é o Dockerfile padrão.

## Implantar no Render

1. Envie o projeto para um repositório Git (sem tokens, arquivos GGUF, `.env` ou dados escolares).
2. No Render, escolha **New → Blueprint** e selecione o repositório que contém `render.yaml`; ou crie um Web Service com Runtime **Docker** e Dockerfile `./Dockerfile`.
3. O Blueprint cria o serviço `olaubirata-cerebro` com `healthCheckPath: /healthz`.
4. Em Environment, defina `CEREBRO_TOKENS` como Secret. Gere um valor aleatório longo, por exemplo localmente com:
   `python -c "import secrets; print(secrets.token_urlsafe(48))"`
5. Faça o deploy. A primeira verificação deve ser:
   `https://SEU-SERVICO.onrender.com/healthz`
   Deve responder `{"ok":true}`. Essa rota é pública e não revela modelo nem estado operacional.
6. Para a rota autenticada:
   `GET https://SEU-SERVICO.onrender.com/v1/saude`
   envie o header `X-Cerebro-Token: SEU_TOKEN`. Ela informa o backend e retorna 503 se o backend não estiver pronto.
7. Para usar inferência real com API externa, altere `CEREBRO_BACKEND=api`, configure `HF_TOKEN` em Secrets e confirme que `CEREBRO_MODELO_API` está disponível para sua conta/provedor. Reimplante.

O servidor escuta `0.0.0.0:$PORT`; o padrão local é 10000. O Render injeta `PORT`, portanto não fixe a porta 7860 usada pelo Hugging Face Spaces.

## Configuração do aplicativo local

No computador do professor, configure o endereço do serviço e o mesmo token:

```bash
python cerebro_cliente.py configurar --url https://SEU-SERVICO.onrender.com --autorizar
```

O comando solicita o token sem exibi-lo e o salva na configuração local. Alternativamente, configure `OLAUBIRATA_CEREBRO_URL` e `OLAUBIRATA_TOKEN` no ambiente. Não compartilhe o token entre escolas sem política de rotação/revogação. A autorização local continua desligada por padrão.

## Variáveis de ambiente

| Variável | Uso |
|---|---|
| `PORT` | Porta HTTP fornecida pelo Render (padrão do container: 10000) |
| `CEREBRO_TOKENS` | **Secret obrigatório**; tokens de clientes separados por vírgula para rotação |
| `CEREBRO_BACKEND` | `eco`, `api` ou `llama_cpp` |
| `CEREBRO_LIMITE_POR_MIN` | Limite por token (padrão 30) |
| `HF_TOKEN` | Secret opcional/necessário conforme o acesso ao provedor/modelo |
| `CEREBRO_MODELO_API` | Modelo usado no backend `api` |
| `CEREBRO_REPO` | Repositório do GGUF no backend `llama_cpp` |
| `CEREBRO_ARQUIVO` | Nome exato do arquivo GGUF |
| `CEREBRO_CTX` | Contexto do llama.cpp (padrão 2048) |
| `HF_HOME` | Cache do Hugging Face; na variante paga use `/var/data/huggingface` com disco persistente |

Nunca grave tokens em `render.yaml`, no código, em `config.json` versionado, no README ou nos logs.

## Endpoints

- `GET /` — identificação básica do serviço.
- `GET /healthz` — health check público e mínimo, para Render.
- `GET /v1/saude` — estado autenticado; requer `X-Cerebro-Token`.
- `POST /v1/interpretar` — pedido textual dentro do protocolo; requer `X-Cerebro-Token`.

`/docs` e `/redoc` continuam desativados. Os limites de tamanho, listas permitidas e validação da saída continuam no `protocolo.py`.

## Privacidade e disponibilidade

- O Render recebe somente pedidos autorizados e anonimizados; não recebe documentos nem conteúdo de pastas.
- O servidor remoto não tem acesso ao disco do computador da escola e não executa ações.
- Os logs não registram pedido, resposta do modelo, token nem IP do cliente; registram eventos técnicos mínimos.
- `/healthz` confirma que o processo HTTP está vivo, não que o modelo esteja pronto. Use `/v1/saude` autenticado para readiness.
- O cliente local já tem timeout, tentativas limitadas e disjuntor; se o Render dormir, o primeiro pedido pode demorar e o aplicativo deve continuar usando as regras locais quando o cérebro falhar.
- O plano Free não é recomendado para uso escolar crítico ou produção: há suspensão por inatividade, cold start, reinícios possíveis, limite mensal de horas e filesystem efêmero.

## Testes

Na pasta do projeto:

```bash
python -m unittest discover -s tests -t .
```

Os testes automatizados cobrem o contrato, autenticação, anonimização, fallback e endpoints lógicos. Eles não substituem um deploy real, teste de carga, medição de RAM ou teste do provedor de inferência.
