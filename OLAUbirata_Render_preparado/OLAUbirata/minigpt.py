import os
import threading

import torch
import torch.nn as nn
import torch.nn.functional as F

import armazenamento

DEV = "cuda" if torch.cuda.is_available() else "cpu"
ARQ = str(armazenamento.caminho(armazenamento.ARQ_MINIGPT))
B, D, H, L = 128, 128, 4, 4  # contexto (letras), dimensão, cabeças, camadas

# vocabulário fixo = os 256 bytes do UTF-8: livros novos nunca mudam o tamanho do modelo
V = 256
estado = {"rodando": False, "passo": 0, "total": 0, "perda": None, "erro": None, "pendente": False}
_m = {}  # {"modelo"}


class Bloco(nn.Module):

    def __init__(s):
        super().__init__()
        s.n1, s.n2 = nn.LayerNorm(D), nn.LayerNorm(D)
        s.qkv, s.o = nn.Linear(D, 3 * D), nn.Linear(D, D)
        s.mlp = nn.Sequential(nn.Linear(D, 4 * D), nn.GELU(), nn.Linear(4 * D, D))

    def forward(s, x):
        b, t, _ = x.shape
        q, k, v = s.qkv(s.n1(x)).view(b, t, 3, H, D // H).permute(2, 0, 3, 1, 4)  # cada um: (b, H, t, D/H)
        a = F.scaled_dot_product_attention(q, k, v, is_causal=True)  # cada letra só olha o passado
        x = x + s.o(a.transpose(1, 2).reshape(b, t, D))
        return x + s.mlp(s.n2(x))


class GPT(nn.Module):

    def __init__(s):
        super().__init__()
        s.tok, s.pos = nn.Embedding(V, D), nn.Embedding(B, D)
        s.blocos = nn.Sequential(*[Bloco() for _ in range(L)])
        s.norm, s.saida = nn.LayerNorm(D), nn.Linear(D, V)

    def forward(s, x):  # x: (b, t) -> (b, t, V)
        h = s.tok(x) + s.pos(torch.arange(x.shape[1], device=x.device))
        return s.saida(s.norm(s.blocos(h)))


def _treino(texto_fn, passos, lr=3e-4, bs=32):
    while True:
        try:
            dados = torch.tensor(list(texto_fn().encode("utf-8")), device=DEV)
            if len(dados) <= B + 1:
                raise ValueError("texto curto demais, envie mais livros")
            m = _m.get("modelo") or GPT().to(DEV)  # continua de onde parou
            opt = torch.optim.AdamW(m.parameters(), lr=lr)
            estado.update(passo=0, total=passos, perda=None, erro=None)
            for p in range(passos):
                ix = torch.randint(len(dados) - B - 1, (bs, 1), device=DEV) + torch.arange(B, device=DEV)
                loss = F.cross_entropy(m(dados[ix]).flatten(0, 1), dados[ix + 1].flatten())  # prever o próximo byte
                opt.zero_grad()
                loss.backward()
                opt.step()
                estado.update(passo=p + 1, perda=round(loss.item(), 3))
            torch.save(m.state_dict(), ARQ)
            _m["modelo"] = m.eval()
        except Exception as e:
            estado["erro"] = f"{type(e).__name__}: {e}"
        if not estado["pendente"]:
            break
        estado["pendente"], passos = False, 500  # chegou livro novo durante o treino: treina de novo
    estado["rodando"] = False


def iniciar(texto_fn, passos=None):
    """Treina com o texto de todos os livros. Se já estiver treinando, agenda uma nova rodada."""
    if estado["rodando"]:
        estado["pendente"] = True
        return
    passos = passos or (500 if _m else 2000)  # primeira vez: do zero; depois: refinamento curto
    estado.update(rodando=True, passo=0, total=passos, perda=None, erro=None)
    threading.Thread(target=_treino, args=(texto_fn, passos), daemon=True).start()


def carregar():
    if os.path.exists(ARQ):
        try:
            m = GPT().to(DEV)
            m.load_state_dict(torch.load(ARQ, map_location=DEV))
            _m["modelo"] = m.eval()
        except Exception as e:
            print("minigpt.pt incompatível, apague o arquivo e treine de novo:", e)


@torch.no_grad()
def gerar(inicio="", n=300, temp=0.8):
    if not _m:
        raise RuntimeError("treine o mini-GPT primeiro")
    m = _m["modelo"]
    x = torch.tensor([list(inicio.encode("utf-8")) or [32]], device=DEV)
    for _ in range(n):
        p = F.softmax(m(x[:, -B:])[:, -1] / temp, -1)
        x = torch.cat([x, torch.multinomial(p, 1)], 1)
    return bytes(x[0].tolist()).decode("utf-8", errors="replace")
