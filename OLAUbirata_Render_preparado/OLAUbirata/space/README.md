---
title: OLAUbiratã - Cérebro
emoji: 🧠
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# OLAUbiratã — cérebro remoto

Este Space interpreta pedidos de texto e devolve instruções JSON. Ele **não** acessa o computador dos professores, não recebe PDFs/planilhas e não executa operações locais.

## Secrets obrigatórios

Em **Settings → Variables and secrets → Secrets**, crie:

- `CEREBRO_TOKENS`: token longo e aleatório usado pelo aplicativo local. Pode conter mais de um token separados por vírgula durante uma rotação.

Não coloque esse valor no README, no código ou em repositórios públicos.

## Configuração do modelo

O padrão usa `llama.cpp` e baixa um GGUF do Hub quando o Space inicia. As variáveis podem ser definidas em **Settings → Variables**:

- `CEREBRO_BACKEND=llama_cpp` (padrão)
- `CEREBRO_REPO=Qwen/Qwen2.5-1.5B-Instruct-GGUF`
- `CEREBRO_ARQUIVO=qwen2.5-1.5b-instruct-q4_k_m.gguf`
- `CEREBRO_LIMITE_POR_MIN=30`

Confira se o nome do arquivo GGUF existe no repositório escolhido. Para usar outro modelo, altere `CEREBRO_REPO` e `CEREBRO_ARQUIVO`.

Também existe `CEREBRO_BACKEND=api`, que usa `HF_TOKEN` (Secret) e `CEREBRO_MODELO_API` com a Inference API. Essa opção depende da disponibilidade e dos limites/créditos do provedor; não é garantidamente gratuita.

## Teste inicial sem modelo

Para testar apenas a API, autenticação e protocolo, defina temporariamente `CEREBRO_BACKEND=eco`. O modo `eco` sempre responde `nao_entendi`; ele **não** é o cérebro funcional. Depois volte para `llama_cpp`.

## Rotas

- `GET /` — identificação simples do serviço.
- `GET /v1/saude` — estado do backend (requer `X-Cerebro-Token`).
- `POST /v1/interpretar` — recebe somente o pedido textual anonimizado.

A documentação automática `/docs` fica desativada. O protocolo rejeita campos extras, limites de tamanho e instruções fora da lista permitida.

## Privacidade e segurança

- O cliente local deve pedir autorização antes de enviar pedidos.
- O protocolo não possui campos para arquivos, PDFs, planilhas, listas de pastas ou conteúdo documental.
- O Space valida a saída do modelo antes de responder.
- O token do aplicativo é enviado no header `X-Cerebro-Token`; nunca o coloque na URL.
- Use um Space privado se a política da escola exigir controle de acesso adicional. O aplicativo suporta `HF_TOKEN` para Space privado.
- A limitação por minuto é em memória e por processo; não substitui quotas no gateway/provedor.

## Limitações

Spaces gratuitos podem suspender por inatividade, demorar para iniciar e ter recursos de CPU/RAM limitados. A primeira inicialização pode baixar o modelo e demorar. Teste o modelo e a concorrência com a infraestrutura real da escola antes de distribuir.
