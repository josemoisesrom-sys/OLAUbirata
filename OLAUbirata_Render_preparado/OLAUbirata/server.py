import base64
import json
import os
import pickle
import re
import sys
import threading
import agente
import caminhos
import contexto
import cerebro_cliente
import integracao_cerebro
import armazenamento
import orquestrador
import numpy as np
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from llama_cpp import Llama
from pydantic import BaseModel
from pypdf import PdfReader
from sentence_transformers import SentenceTransformer

import minigpt
import organizador as org
import sistema
import visual

# primeiro de tudo: cria %APPDATA%\OLAUbirata e COPIA (sem apagar nada) o que existia ao lado do código
_migracao = armazenamento.preparar()
if _migracao["copiados"] or _migracao["falhas"]:
    print(f"Dados em {armazenamento.PASTA}: {len(_migracao['copiados'])} item(ns) copiado(s) das versões anteriores; originais mantidos.")
    for f in _migracao["falhas"]:
        print("  não consegui copiar", f["item"], "-", f["erro"])

app = FastAPI()
# só páginas de localhost podem chamar a API (o servidor lê pastas do seu PC)
app.add_middleware(CORSMiddleware, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?", allow_methods=["*"], allow_headers=["*"])

emb = SentenceTransformer("paraphrase-multilingual-MiniLM-L12-v2")
# troque por um 3B/7B via variável de ambiente: MODELO=Qwen2.5-7B-Instruct.Q4_K_M.gguf python server.py
modelo = Llama(model_path=os.getenv("MODELO", "Qwen2.5-1.5B-Instruct.Q4_K_M.gguf"),
               n_ctx=int(os.getenv("CTX", 8192)), verbose=False)

ARQ = str(armazenamento.caminho(armazenamento.ARQ_BIBLIOTECA))
trechos = pickle.load(open(ARQ, "rb")) if os.path.exists(ARQ) else []  # {livro, pagina, texto, vec}
minigpt.carregar()
org.monitor_iniciar()  # o antivírus fica vigiando enquanto o servidor estiver de pé
sistema.iniciar()  # vigia o computador todo (processos, rede, inicialização) sem precisar de pasta
cache = {}  # matriz de vetores, refeita só quando a biblioteca muda
hist = []  # histórico: só pergunta pura e resposta (sem o contexto dos livros)
pc_hist = []  # conversa sobre o computador (o relatório entra a cada pergunta, não no histórico)
dados = threading.Lock()  # protege trechos/cache
trava = threading.Lock()  # llama.cpp não é thread-safe: uma geração por vez

GERAL = re.compile(r"resum|conceitos?[- ]chave|principal|vis[ãa]o geral|revis[ãa]o|t[óo]picos|sobre o que", re.I)

SISTEMA = ("Você é um assistente de escrita em português. Os trechos dos livros são só material de apoio (critérios, dados, ideias): "
           "nunca resuma, comente ou avalie os trechos como se fossem o texto pedido. "
           "Quando pedirem um texto (redação, artigo, resumo), escreva você mesmo o texto completo, em prosa. "
           "Para redação dissertativo-argumentativa use 4 parágrafos: introdução com tese; dois de desenvolvimento com argumentos e exemplos concretos; "
           "conclusão com proposta de intervenção (quem faz, o que faz, como e para quê). Evite repetir ideias e frases. "
           "Se não souber, diga que não encontrou. "
           "Seja educado e natural: responda 'de nada' a agradecimentos, cumprimente de volta, peça desculpas ao errar e trate a pessoa com respeito. "
           "Em conversas simples (cumprimentos, agradecimentos), responda curto, sem usar os livros.")


def salvar():
    with open(ARQ, "wb") as f:
        pickle.dump(trechos, f)


def matriz():
    if "M" not in cache:
        cache["M"] = np.array([t["vec"] for t in trechos])
    return cache["M"]


def texto_livros():
    with dados:
        return "\n".join(t["texto"] for t in trechos)


def gerar(msgs, temp=0.7, max_tokens=800):
    r = modelo.create_chat_completion(messages=msgs, max_tokens=max_tokens, temperature=temp)
    return r["choices"][0]["message"]["content"]


def votar(msgs, n):
    """Gera n respostas e devolve a mais central: a que mais se parece com todas as outras."""
    if n <= 1:
        return gerar(msgs)
    textos = [gerar(msgs, temp=0.8) for _ in range(n)]
    v = emb.encode(textos, normalize_embeddings=True)
    return textos[int((v @ v.T).sum(axis=1).argmax())]


def mmr(q, vecs, k=4, lam=0.7):
    """Reordena os trechos por relevância à pergunta e diversidade entre si."""
    rel = vecs @ q
    esc = [int(rel.argmax())]
    while len(esc) < min(k, len(vecs)):
        redund = (vecs @ vecs[esc].T).max(axis=1)
        nota = lam * rel - (1 - lam) * redund
        nota[esc] = -np.inf
        esc.append(int(nota.argmax()))
    return esc


def pedacos(texto, n=800, o=100):
    """Pedaços de ~n caracteres, cortados em espaços, com sobreposição de ~o."""
    t = " ".join(texto.split())
    out, i = [], 0
    while i < len(t):
        j = min(i + n, len(t))
        if j < len(t) and (s := t.rfind(" ", i + n // 2, j)) != -1:
            j = s
        out.append(t[i:j])
        if j >= len(t):
            break
        i = max(j - o, i + 1)
        if (s := t.find(" ", i, j)) != -1:
            i = s + 1
    return out


def buscar(msg, k_geral=6):
    """Pedidos genéricos (resumo, revisão...) pegam trechos espalhados; os demais, busca semântica."""
    if not trechos:
        return []
    if GERAL.search(msg):
        idx = sorted(set(np.linspace(0, len(trechos) - 1, k_geral).astype(int)))
        return [trechos[i] for i in idx]
    # mensagens curtas ("e o segundo ponto?") herdam o assunto da pergunta anterior
    consulta = f"{hist[-2]['content']} {msg}" if hist and len(msg) < 60 else msg
    q = emb.encode(consulta, normalize_embeddings=True)
    vecs = matriz()
    return [trechos[i] for i in mmr(q, vecs) if vecs[i] @ q > 0.3]


@app.get("/")
def inicio():
    return FileResponse("index.html")


@app.post("/livros")
def enviar(arquivo: UploadFile):
    try:
        pdf = PdfReader(arquivo.file)
        novos = [(p + 1, c) for p, pg in enumerate(pdf.pages) for c in pedacos(pg.extract_text() or "")]
    except Exception as e:
        return JSONResponse({"erro": f"PDF inválido: {type(e).__name__}"}, status_code=422)
    if not novos:
        return JSONResponse({"erro": "PDF sem texto (escaneado?)"}, status_code=422)
    vecs = emb.encode([c for _, c in novos], normalize_embeddings=True)
    with dados:
        trechos[:] = [t for t in trechos if t["livro"] != arquivo.filename]
        trechos.extend({"livro": arquivo.filename, "pagina": p, "texto": c, "vec": v} for (p, c), v in zip(novos, vecs))
        cache.clear()
        salvar()
    minigpt.iniciar(texto_livros)  # o mini-GPT aprende com cada livro novo
    return {"nome": arquivo.filename, "trechos": len(novos)}


@app.get("/livros")
def livros():
    cont = {}
    with dados:
        for t in trechos:
            cont[t["livro"]] = cont.get(t["livro"], 0) + 1
    return [{"nome": n, "trechos": c} for n, c in cont.items()]


@app.delete("/livros/{nome}")
def remover(nome: str):
    with dados:
        trechos[:] = [t for t in trechos if t["livro"] != nome]
        cache.clear()
        salvar()
    return {"ok": True}


def fluxo(msgs, fontes, votos, pergunta, h=hist):
    yield json.dumps({"fontes": fontes}) + "\n"
    resp = ""
    try:
        with trava:
            if votos > 1:
                resp = votar(msgs, votos)
                yield json.dumps({"texto": resp}) + "\n"
            else:
                for c in modelo.create_chat_completion(messages=msgs, max_tokens=800, temperature=0.7, stream=True):
                    if t := c["choices"][0]["delta"].get("content"):
                        resp += t
                        yield json.dumps({"texto": t}) + "\n"
            h.extend([{"role": "user", "content": pergunta}, {"role": "assistant", "content": resp}])
    except Exception as e:
        print("ERRO NO CHAT:", repr(e))
        yield json.dumps({"erro": f"{type(e).__name__}: {e}"}) + "\n"


class Pergunta(BaseModel):
    mensagem: str
    votos: int = 1


@app.post("/chat")
def chat(p: Pergunta):
    with dados:
        achados = buscar(p.mensagem)
    ctx = "\n\n".join(f"[{t['livro']}, p. {t['pagina']}] {t['texto']}" for t in achados)
    atual = (f"Material de apoio (não é o texto pedido):\n{ctx}\n\nPedido: {p.mensagem}\n\nResponda ao pedido com suas próprias palavras."
             if ctx else p.mensagem)
    msgs = [{"role": "system", "content": SISTEMA}, *hist[-6:], {"role": "user", "content": atual}]
    fontes = [{"livro": t["livro"], "pagina": t["pagina"]} for t in achados]
    return StreamingResponse(fluxo(msgs, fontes, p.votos, p.mensagem), media_type="application/x-ndjson")


@app.delete("/chat")
def nova_conversa():
    with trava:
        hist.clear()
    return {"ok": True}


@app.post("/treinar")
def iniciar_treino():
    if not trechos:
        return JSONResponse({"erro": "envie livros primeiro"}, status_code=422)
    minigpt.iniciar(texto_livros)
    return {"ok": True}


@app.get("/treino")
def status_treino():
    return minigpt.estado


class Gera(BaseModel):
    inicio: str = ""
    tamanho: int = 300
    temp: float = 0.8


@app.post("/gerar")
def gerar_texto(p: Gera):
    try:
        return {"texto": minigpt.gerar(p.inicio, min(p.tamanho, 1000), p.temp)}
    except RuntimeError as e:
        return JSONResponse({"erro": str(e)}, status_code=422)


def erro(e, codigo=422):
    return JSONResponse({"erro": str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"}, status_code=codigo)


# ---------- pastas e segurança ----------
@app.get("/pastas")
def pastas(caminho: str, profundidade: int=2):
    try:
        return org.analisar_pasta(caminho, min(max(profundidade, 0), 4))
    except Exception as e:
        return erro(e)


@app.get("/pastas/seguranca")
def pastas_seguranca(caminho: str):
    try:
        return org.verificar(caminho)
    except Exception as e:
        return erro(e)


@app.get("/pastas/explicar")
def pastas_explicar(caminho: str):
    try:
        msgs = org.prompt_pasta(caminho)
        with trava:
            return {"texto": gerar(msgs, temp=0.3, max_tokens=200)}
    except Exception as e:
        return erro(e)


# ---------- monitor de segurança em tempo real ----------
@app.get("/monitor")
def api_monitor():
    return org.monitor_estado()


@app.get("/monitor/eventos")
def api_monitor_eventos(desde: int=0):
    return org.monitor_eventos(desde)


@app.get("/monitor/stream")
def api_monitor_stream(desde: int=0):
    """Server-Sent Events: cada alerta chega no navegador no instante em que acontece."""

    def gen():
        ultimo = desde
        while True:
            novos = org.monitor_esperar(ultimo)
            if not novos:
                yield ": ping\n\n"  # mantém a conexão viva
                continue
            for e in novos:
                ultimo = e["id"]
                yield f"id: {e['id']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class PastaMonitor(BaseModel):
    caminho: str


@app.post("/monitor/pastas")
def api_monitor_add(p: PastaMonitor):
    try:
        return org.monitor_adicionar(p.caminho)
    except Exception as e:
        return erro(e)


@app.delete("/monitor/pastas")
def api_monitor_del(caminho: str):
    return org.monitor_remover(caminho)


# ---------- meu computador ----------
SISTEMA_PC = ("Você é o consultor de segurança e desempenho do computador do usuário. Responda em português, simples e curto. "
              "Use SÓ o relatório fornecido; se algo não estiver nele, diga que não sabe, sem inventar. "
              "'Suspeito' não significa 'vírus': explique o motivo do alerta e como conferir (pasta do programa, assinatura digital, "
              "SHA-256 no virustotal.com). O campo 'verificacao' do raio-x vem de checagens reais feitas pelo código (assinatura digital, SHA-256, Windows Defender, MalwareBazaar, VirusTotal): assinatura válida de fabricante conhecido e 0 detecções = confirme que é seguro; sem esses dados, diga que não deu para verificar. Processo com muita RAM ou vários processos (navegador, VS Code) é normal, não é sinal de malware. Nunca mande desativar o antivírus nem apagar arquivos do Windows. "
              "Quando fizer sentido, dê no máximo 3 recomendações concretas e priorizadas. "
              "Responda SÓ o que foi perguntado: nunca copie nem repita o relatório ou o contexto na resposta. "
              "Pastas «defaultuser*» em C:\\Users são perfis temporários do Windows, não contas de pessoas. "
              "Nunca diga que é seguro apagar pastas de C:\\Users: o assistente não apaga pastas de usuário, e fazer isso à mão pode quebrar contas. "
              "Se o relatório trouxer 'Contexto da conversa sobre arquivos', ele é o que o assistente de arquivos JÁ FEZ nesta conversa: "
              "use-o para responder perguntas sobre os resultados anteriores («como você chegou a isso?», «você viu o conteúdo?»). "
              "Como o assistente de arquivos trabalha: só lê nomes, tamanhos e datas; duplicados são achados por tamanho, depois pelos "
              "primeiros 64 KB e por fim pelo SHA-256 do arquivo inteiro (então ele LÊ o conteúdo, mas só dos que têm o mesmo tamanho); "
              "nunca altera nada sem o usuário clicar em «Confirmar e executar».")


@app.get("/pc/apps")
def pc_apps():
    return [{**a, "conexoes": len(a["conexoes"]), "ram_mb": round(a["ram_mb"]), "cpu": round(a["cpu"], 1), "motivos": sorted(set(a["motivos"]))}
            for a in sistema.apps()[:25]]


@app.get("/pc/app")
def pc_app(nome: str):
    try:
        return sistema.inspecionar(nome)
    except Exception as e:
        return erro(e)


@app.post("/pc/chat")
def pc_chat(p: Pergunta, sessao: str="padrao"):
    fatos = contexto.obter(sessao).texto_para_llm()
    if re.search(r"usu[aá]rios?|contas?\b|perfis", p.mensagem, re.I):  # fato real do disco, não palpite do modelo
        u, i = caminhos.usuarios(), caminhos.usuario()
        t = caminhos.perfis_temporarios()
        fatos += (f"\nContas com pasta de perfil em C:\\Users: {', '.join(u[:30]) or 'nenhuma'} (total: {len(u)}); "
                  f"fora essas, há {t} pasta(s) «defaultuser*», perfis temporários do Windows que não são contas. "
                  f"O servidor roda na conta «{i['conta_do_processo']}»; quem está usando o PC: «{i['nome']}».")
    sistema_msg = SISTEMA_PC + (f"\n\nFatos da conversa sobre arquivos (use só se ajudar):\n{fatos}" if fatos else "")
    msgs = [{"role": "system", "content": sistema_msg}, *pc_hist[-6:],
            {"role": "user", "content": f"Relatório do computador agora:\n{sistema.contexto(p.mensagem)}\n\nPergunta: {p.mensagem}"}]
    return StreamingResponse(fluxo(msgs, [], 1, p.mensagem, pc_hist), media_type="application/x-ndjson")


@app.delete("/pc/chat")
def pc_nova_conversa():
    with trava:
        pc_hist.clear()
    return {"ok": True}


# ---------- tabelas ----------
@app.post("/tabelas/excel")
def tabela_excel(arquivo: UploadFile):
    try:
        dados, rel = org.melhorar_xlsx(arquivo.file.read())
    except Exception as e:
        return erro(ValueError(f"não consegui abrir a planilha ({type(e).__name__}). Use um .xlsx"))
    return {"nome": "melhorado_" + arquivo.filename, "relatorio": rel, "b64": base64.b64encode(dados).decode()}


@app.post("/tabelas/html")
def tabela_html(arquivo: UploadFile | None=File(None), codigo: str=Form(""), tema: str=Form("azul")):
    try:
        if arquivo:
            return {"html": org.html_de_planilha(arquivo.filename, arquivo.file.read(), tema)}
        return {"html": org.melhorar_html(codigo, tema)}
    except Exception as e:
        return erro(e)

# ---------- agente de segurança do PC ----------


@app.get("/agente/estado")
def agente_estado():
    return agente.estado


@app.get("/agente/achados")
def agente_achados():
    return agente.listar()


@app.post("/agente/varrer")
def agente_varrer():
    try:
        iniciou = agente.varrer()
        return {
            "ok": True,
            "iniciou": iniciou,
            "mensagem": (
                "Varredura iniciada."
                if iniciou
                else "Já existe uma varredura em andamento."
            ),
        }
    except Exception as e:
        return erro(e)


class ResolverAchado(BaseModel):
    id: str
    confirmar: bool = False


@app.post("/agente/resolver")
def agente_resolver(p: ResolverAchado):
    if not p.confirmar:
        return JSONResponse(
            {"erro": "Confirme a ação antes de executar."},
            status_code=409
        )

    try:
        return agente.resolver(p.id)
    except ValueError as e:
        return erro(e, 422)
    except Exception as e:
        return erro(e, 500)


# ---------- comandos por prompt (arquivos do PC) ----------
def llm_json(msgs):
    """Fallback remoto: o cérebro interpreta; o agente local valida, planeja e executa."""
    return integracao_cerebro.llm_json(msgs)


@app.get("/cerebro/estado")
def cerebro_estado():
    """Estado sem segredos: nunca devolve tokens nem pedidos enviados."""
    return cerebro_cliente.estado()


@app.post("/cerebro/testar")
def cerebro_testar():
    """Testa somente GET /v1/saude; não envia pedido do professor."""
    return cerebro_cliente.testar()


@app.post("/assistente/pedido")
def assistente_pedido(p: Pergunta, so_regras: bool=False, sessao: str="padrao"):
    """Navegação e pedidos sobre arquivos, com a memória da conversa (`sessao`): pasta atual, «aqui», «faça o mesmo»..."""
    try:
        return orquestrador.processar(p.mensagem, sessao, None if so_regras else llm_json)
    except Exception as e:
        return erro(e)


@app.get("/assistente/contexto")
def assistente_contexto(sessao: str="padrao"):
    return orquestrador.contexto_atual(sessao)


@app.delete("/assistente/contexto")
def assistente_contexto_limpar(sessao: str="padrao"):
    return orquestrador.limpar(sessao)


class Execucao(BaseModel):
    plano_id: str
    confirmar: bool = False
    confirmar_forte: bool = False


@app.post("/assistente/executar")
def assistente_executar(p: Execucao):
    try:
        return agente.executar_plano(p.plano_id, p.confirmar, p.confirmar_forte)
    except agente.FaltaConfirmacao as e:
        return JSONResponse({"erro": str(e)}, status_code=409)
    except Exception as e:
        return erro(e)


@app.delete("/assistente/plano/{plano_id}")
def assistente_cancelar(plano_id: str):
    agente.cancelar_plano(plano_id)
    return {"ok": True}


class AbrirResultado(BaseModel):
    plano_id: str
    caminho: str


@app.post("/assistente/abrir")
def assistente_abrir(p: AbrirResultado):
    try:
        return agente.abrir_resultado(p.plano_id, p.caminho)
    except Exception as e:
        return erro(e)


@app.get("/assistente/historico")
def assistente_historico():
    return agente.historico()


class Desfazer(BaseModel):
    id: str
    confirmar: bool = False


@app.post("/assistente/desfazer")
def assistente_desfazer(p: Desfazer):
    try:
        return agente.desfazer_operacao(p.id, p.confirmar)
    except agente.FaltaConfirmacao as e:
        return JSONResponse({"erro": str(e)}, status_code=409)
    except Exception as e:
        return erro(e)


# ---------- estúdio visual ----------
@app.post("/visual/gerar")
def visual_gerar(arquivo: UploadFile | None=File(None), imagem: UploadFile | None=File(None), prompt: str=Form(""),
                 formato: str=Form("html"), humor: str=Form(""), modo: str=Form(""), variacao: int=Form(0), cores: str=Form("")):
    try:
        return visual.criar(modelo, trava, arquivo.filename if arquivo else None, arquivo.file.read() if arquivo else None,
                            imagem.file.read() if imagem else None, prompt, cores, formato, humor or None, modo or None, variacao)
    except Exception as e:
        return erro(e)


if __name__ == "__main__":
    if sys.platform == "win32" and not sistema.admin():  # pede o UAC uma vez e reabre como administrador
        import ctypes
        ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, " ".join(f'"{a}"' for a in sys.argv), os.getcwd(), 1)
        sys.exit()
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
