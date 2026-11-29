# OLAUbiratã — Etapa 2 (cérebro remoto)

## O que foi integrado

- `protocolo.py`: contrato JSON compartilhado entre o cliente Windows e o Space.
- `privacidade.py`: anonimiza dados reconhecíveis no pedido antes do envio.
- `cerebro_cliente.py`: HTTP seguro, autorização explícita, validação, timeout, tentativas e disjuntor.
- `integracao_cerebro.py`: adapta a resposta remota ao formato esperado pelo `agente.py`.
- `cerebro.py`: API do Space; não possui acesso ao disco do professor.
- `space/`: Dockerfile, dependências, README e cópias do cérebro/protocolo para publicar como Hugging Face Space.
- `server.py`: usa o cérebro remoto como fallback da interpretação de arquivos e expõe `/cerebro/estado` e `/cerebro/testar`.

As regras locais continuam sendo tentadas primeiro. O cérebro remoto só é chamado quando `agente.py` precisa da interpretação por IA. A resposta é validada pelo protocolo e novamente pelo `agente.normalizar`; o agente local calcula a prévia. O cérebro nunca executa ações.

## Publicar no Hugging Face

1. Crie um Space novo escolhendo **Docker**.
2. Envie o conteúdo da pasta `space/` para a raiz do repositório do Space.
3. Em **Settings → Variables and secrets → Secrets**, crie `CEREBRO_TOKENS` com um token aleatório longo. Guarde-o: ele também será digitado na configuração local.
4. Confira `CEREBRO_REPO` e `CEREBRO_ARQUIVO` no README da pasta `space/`; o arquivo GGUF precisa existir exatamente com esse nome no repositório do modelo.
5. Aguarde o build e teste `GET /`.

Para primeiro teste da API sem baixar modelo, configure temporariamente `CEREBRO_BACKEND=eco`. Esse modo só testa autenticação/protocolo e sempre responde `nao_entendi`; depois volte para `llama_cpp`.

## Configurar no computador do professor

No ambiente Python do projeto, execute:

```bash
python cerebro_cliente.py configurar --url https://SEU-USUARIO-NOME-DO-SPACE.hf.space --autorizar
```

O token é solicitado sem aparecer na tela e salvo em `%APPDATA%\\OLAUbirata\\config.json`. Não coloque token no código, no GitHub ou no executável. Para desligar o envio de pedidos:

```bash
python cerebro_cliente.py desligar
```

Para verificar a configuração e testar a rota de saúde:

```bash
python cerebro_cliente.py estado
python cerebro_cliente.py testar
```

A configuração começa com `autorizado: false`; nenhum pedido é enviado até a autorização explícita. O endpoint de teste de saúde não envia o texto de uma solicitação.

## Testes locais

Na pasta do projeto:

```bash
python -m unittest discover -s tests -t .
```

Os testes da Etapa 2 usam um servidor HTTP local e um backend falso. Eles não dependem de Hugging Face nem provam que o modelo real foi baixado ou inicializado.

## Limites importantes desta etapa

- O `server.py` original ainda carrega o modelo local, SentenceTransformer, Mini-GPT e os demais componentes usados pelas abas de chat/RAG/PC/visual. Esta etapa substitui somente o fallback de interpretação dos pedidos de arquivos. Não transforma ainda o aplicativo inteiro em um cliente leve nem cria um `professor.py` independente.
- O RAG dos PDFs, chat sobre o PC e estúdio visual continuam no servidor local. Isso preserva os dados privados no computador, mas mantém as dependências locais atuais.
- O Space pode suspender por inatividade e o primeiro pedido pode demorar enquanto o modelo é carregado.
- O build Docker, o download do GGUF, o Windows, o UAC e o executável não foram testados neste ambiente.
- A anonimização detecta padrões comuns (e-mail, CPF/CNPJ, telefone, usuário do perfil, tokens etc.), mas não identifica com certeza todo nome de aluno ou pessoa. O pedido digitado só sai após autorização do professor.
- Não distribua um único token global sem avaliar o risco. Para uso real, prefira credenciais por instalação/escola, com rotação e revogação.


## Migração para Render

A pasta principal agora inclui uma implantação Render separada do aplicativo local:

- `Dockerfile` + `requirements-render.txt`: API leve, porta `$PORT`, sem GGUF (perfil seguro para plano Free/teste).
- `render.yaml`: Blueprint com `/healthz` e `CEREBRO_TOKENS` como Secret não sincronizado.
- `RENDER_MIGRACAO.md`: passo a passo, variáveis, endpoints e avaliação do GGUF.
- `Dockerfile.render-gguf` + `requirements-render-gguf.txt`: alternativa para instância paga com RAM e disco persistente.

O `server.py` continua local. O Render não recebe nem executa operações de arquivos.
