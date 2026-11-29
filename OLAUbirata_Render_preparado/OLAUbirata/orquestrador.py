"""Orquestrador: junta as camadas, sem fazer o trabalho de nenhuma delas.

    frase -> interpretador (só linguagem) -> contexto (onde estamos) -> caminhos (resolve/valida)
          -> navegacao (só leitura, resultados reais do disco)   ou   agente (prévia + confirmação para alterar arquivos)

Regras que este arquivo garante:
- «aqui», «essa pasta», «a anterior» e «faça o mesmo» são resolvidos com o contexto da sessão, que só guarda FATOS;
- nada é alterado aqui: alterações viram prévia (agente.processar) e só o botão «Confirmar e executar» autoriza;
- dizer «sim» no texto NUNCA executa: só lembra do botão;
- se um pedido de uma sequência falha, os seguintes não rodam (dependem do lugar onde o anterior deveria ter chegado).
"""
import os
import re
from pathlib import Path

import acoes
import agente
import caminhos
import contexto
import interpretador
import navegacao

_protetor = acoes.protegido_escrita
FALTA_PASTA = "Não sei em qual pasta estamos. Diga uma, por exemplo: «vá para Downloads»."
# Palavras que mostram que o pedido é sobre arquivos/pastas. «desconhecida» sem nenhuma delas é pergunta sobre o PC
# («Quais apps pesam mais agora?», «Por que está lento?») e vai para a conversa, em vez de virar busca por nome de arquivo.
_SOBRE_ARQUIVOS = re.compile(
    r"\b(?:arquiv\w*|pastas?|diret[oó]ri\w*|fotos?|imagens?|document\w*|download\w*|pdfs?|v[ií]deos?|m[uú]sicas?|planilhas?|"
    r"duplicad\w*|renome\w*|mov\w+|copi\w+|apag\w+|delet\w+|exclu\w+|remov\w+|desfa\w+|hist[oó]ric\w*|zip|rar|exe|docx?|xlsx?|txt|csv|png|jpe?g)\b|[\\/]|\.\w{2,4}\b",
    re.I)
_PASTA_NOMEADA = re.compile(r"\b(?:pasta|diretorio|diretório)\s+(?:chamad[ao]\s+)?(\"[^\"]+\"|«[^»]+»|“[^”]+”|[^\s,;.]+)", re.I)


# ---------------------------------------------------------------- formatos de resposta
def _duvida(msg, opcoes=None):
    return {"tipo": "duvida", "mensagem": msg, "generico": False, **({"opcoes": opcoes} if opcoes else {})}


def _info(msg, **extra):
    return {"tipo": "info", "resumo": msg, **extra}


def _contexto(s):
    return {"pasta_atual": s.diretorio_atual, "pode_voltar": s.anterior() is not None, "pendente": bool(s.pendentes_validos(agente.plano_existe))}


# ---------------------------------------------------------------- onde fica o que o usuário citou
def _sumiu(s, codigo, caminho):
    """A pasta atual foi apagada/movida: a conversa não finge que ainda está lá."""
    if codigo == "nao_existe" and caminho and str(caminho) == s.diretorio_atual:
        s.esquecer_diretorio()


def _local(it, s, tipo="pasta", padrao="atual"):
    """(ResultadoCaminho | None, pergunta | None) a partir de alvo/referência da intenção.
    padrao: o que usar quando o pedido não cita lugar nenhum: «atual», «ultimo» (último consultado) ou None."""
    if it.alvo:
        return caminhos.resolver(it.alvo, atual=s.diretorio_atual, tipo=tipo), None
    ref = it.referencia
    if ref == "ambigua":
        return None, "Qual pasta você quer dizer? Diga o nome ou o endereço completo."
    if ref == "anterior":
        p = s.anterior(valida=lambda x: caminhos.validar(x).ok)
        return (caminhos.validar(p), None) if p else (None, "Não há uma pasta anterior nesta conversa.")
    if ref == "pai":
        if not s.diretorio_atual:
            return None, FALTA_PASTA
        return caminhos.validar(Path(s.diretorio_atual).parent), None
    if ref == "atual" or padrao:
        base = (s.ultimo_diretorio or s.diretorio_atual) if (padrao == "ultimo" and ref != "atual") else s.diretorio_atual
        return (caminhos.validar(base, exigir_dir=tipo == "pasta"), None) if base else (None, FALTA_PASTA)
    return None, None


def _pasta_padrao(it, s):
    """(pasta | None, pergunta | None): pasta usada quando um pedido sobre ARQUIVOS não diz qual. Só preenche lacunas;
    «pasta Projetos» (que não sei qual é) não vira a pasta atual: o agente pergunta."""
    if it.escopo_global:
        return None, None
    if it.referencia in ("anterior", "pai", "ambigua"):
        loc, duv = _local(it, s, "pasta", None)
        return (str(loc.caminho), None) if loc is not None and loc.ok else (None, duv or (loc.erro if loc else None))
    if not s.diretorio_atual:
        return None, None
    if it.referencia == "atual":
        return s.diretorio_atual, None
    if (m := _PASTA_NOMEADA.search(it.texto)):
        q = caminhos.filho(s.diretorio_atual, m.group(1).strip("\"«»“”"))
        return (str(q), None) if q and q.is_dir() else (None, None)
    return s.diretorio_atual, None


# ---------------------------------------------------------------- navegação (só leitura)
def _descartar_previas(s):
    """Mudamos de pasta: prévias feitas para OUTRA pasta saem da tela e do servidor, para o botão não alterar um lugar que a conversa já deixou.
    Devolve [(plano_id, pasta)]."""
    fora = [(p["plano_id"], p["diretorio"]) for p in s.pendentes_validos(agente.plano_existe) if p["diretorio"] and p["diretorio"] != s.diretorio_atual]
    for pid, _ in fora:
        agente.cancelar_plano(pid)
    s.remover_pendentes([pid for pid, _ in fora])
    return fora


def _navegacao(it, s):
    t = it.tipo
    if t == "onde_estou":
        s.registrar(t, "onde_estou", {})
        return _info(f"Estamos em {s.diretorio_atual}" if s.diretorio_atual else "Ainda não entramos em nenhuma pasta. Diga, por exemplo: «vá para Downloads».")
    if t == "voltar":
        r = navegacao.voltar(s, protetor=_protetor)
    elif t == "subir":
        r = navegacao.subir(s, protetor=_protetor)
    else:
        padrao = {"navegar": None, "listar": "atual", "ocultos": "atual", "tamanho": "ultimo", "metadados": "ultimo", "ordenar": "atual"}[t]
        loc, duv = _local(it, s, "qualquer" if t in ("tamanho", "metadados") else "pasta", padrao)
        if duv:
            return _duvida(duv)
        if loc is None:
            return _duvida("Para qual pasta?")
        if not loc.ok:
            _sumiu(s, loc.codigo, loc.caminho)
            if loc.codigo == "ambigua":
                return _duvida(loc.erro, [str(o) for o in loc.opcoes])
            return {"tipo": "navegacao", "operacao": t, "ok": False, "resumo": loc.erro, "dados": {"codigo": loc.codigo}}
        c = str(loc.caminho)
        if t == "navegar":
            r = navegacao.navegar(s, loc, protetor=_protetor)
            if r["ok"] and it.filtro in ("arquivos", "pastas"):
                r["itens"] = [i for i in r["itens"] if (i["tipo"] == "pasta") == (it.filtro == "pastas")]
                r["filtro"] = it.filtro
        elif t in ("listar", "ordenar"):
            r = navegacao.listar_entradas(c, tipo=it.filtro if it.filtro in ("arquivos", "pastas") else "tudo", ordem=it.ordem or "nome")
        elif t == "ocultos":
            r = navegacao.arquivos_ocultos(c)
        elif t == "tamanho":
            r = navegacao.tamanho(c)
        else:
            r = navegacao.metadados(c)
        if r["ok"] and t not in ("navegar",) and os.path.isdir(c):
            s.consultar(c)
        if it.ordem and r["ok"] and t in ("navegar", "ocultos"):  # «liste Downloads por tamanho»: lê de novo já na ordem pedida (o corte de itens vale depois de ordenar)
            o = navegacao.listar_entradas(r["caminho"], tipo=it.filtro if it.filtro in ("arquivos", "pastas") else "tudo",
                                          ocultos="so" if t == "ocultos" else "incluir", ordem=it.ordem)
            if o["ok"]:
                r["itens"], r["truncado"], r["ordem"] = o["itens"], o["truncado"], it.ordem
    if not r["ok"]:
        _sumiu(s, r.get("codigo"), r.get("caminho"))
        if r.get("codigo") == "ambigua" and r.get("opcoes"):
            return _duvida(r["erro"], r["opcoes"])
    texto = navegacao.descrever(r)
    if r.get("ordem") and r.get("operacao") == "navegar":
        texto += f". Lista por {navegacao.ROTULO_ORDEM.get(r['ordem'], r['ordem'])}"
    cancelados = _descartar_previas(s) if r["ok"] and t in ("navegar", "voltar", "subir") else []
    if cancelados:
        texto += ". Cancelei a prévia de " + "; ".join(sorted({d for _, d in cancelados})) + " porque a conversa mudou de pasta (nada foi alterado)"
    s.registrar(t, r.get("operacao", t), {"caminho": r.get("caminho")}, {"resumo": texto, "ok": r["ok"]})
    if r["ok"]:
        s.mencionar(r.get("caminho"))
    return {"tipo": "navegacao", "operacao": r.get("operacao", t), "ok": r["ok"], "resumo": texto, "dados": r, **({"cancelados": [pid for pid, _ in cancelados]} if cancelados else {})}


# ---------------------------------------------------------------- arquivos (prévia e confirmação ficam no agente)
def _guardar(s, intencao, d):
    """Anota no contexto o que o agente devolveu (resumo real) e, se for prévia, que ela aguarda confirmação (isto NÃO autoriza nada)."""
    if d.get("tipo") not in ("resultado", "previa"):
        return d
    p = d["interpretado"]
    s.registrar(intencao, d["operacao"], p, {"resumo": d["resumo"]})
    pasta = None
    if p.get("pastas"):
        r = caminhos.resolver(p["pastas"][0])
        if r.ok:
            pasta = str(r.caminho)
            s.consultar(pasta)
            s.mencionar(pasta)
    s.mencionar(*[i["caminho"] for i in (d.get("resultado") or {}).get("itens", [])[:5]])
    if d["tipo"] == "previa":
        s.adicionar_pendente(d["plano_id"], d["operacao"], d["resumo"], pasta, agente.VALIDADE_PLANO_S)
    return d


def _arquivos(it, s, llm):
    pasta, duv = _pasta_padrao(it, s)
    if duv:
        return _duvida(duv)
    return _guardar(s, it.tipo, agente.processar(it.texto, llm, pasta_padrao=pasta))


def _repetir(it, s):
    """«Faça o mesmo»: refaz o último pedido sobre arquivos (no lugar novo, se o usuário disse). Gera uma prévia NOVA: nada é autorizado."""
    ua = s.ultima_acao
    if not ua:
        return _duvida("Ainda não fiz nenhuma operação nesta conversa para repetir.")
    p = dict(ua["params"])
    if it.alvo or it.referencia:
        loc, duv = _local(it, s, "pasta", None)
        if duv:
            return _duvida(duv)
        if loc is None:
            return _duvida("Em qual pasta devo repetir?")
        if not loc.ok:
            return _duvida(loc.erro)
        p.update(pastas=[str(loc.caminho)], origem=None)
    return _guardar(s, p["operacao"], agente.processar_instrucao(p, "contexto"))


# ---------------------------------------------------------------- controle da conversa
def _confirmar(s):
    if s.pendentes_validos(agente.plano_existe):
        return _info("Para executar, use o botão «Confirmar e executar» da prévia. Não executo alterações só porque você escreveu «sim».")
    return _info("Não há nenhuma alteração aguardando confirmação.")


def _cancelar(s):
    pend = s.pendentes_validos(agente.plano_existe)
    for p in pend:
        agente.cancelar_plano(p["plano_id"])
    s.limpar_pendentes()
    s.fila.clear()
    return _info("Cancelado. Nada foi alterado." if pend else "Não há nada para cancelar.", cancelados=[p["plano_id"] for p in pend])


def _uma(it, s, llm):
    t = it.tipo
    if t in interpretador.FAMILIA_NAVEGACAO:
        return _navegacao(it, s)
    if t == "confirmar":
        return _confirmar(s)
    if t == "cancelar":
        return _cancelar(s)
    if t == "repetir":
        return _repetir(it, s)
    if t == "desconhecida" and not _SOBRE_ARQUIVOS.search(it.texto):
        return {"tipo": "duvida", "mensagem": "", "generico": True}  # não é sobre arquivos: o index.html segue como conversa sobre o PC
    return _arquivos(it, s, llm)  # organizar, mover, buscar... e também «desconhecida» (as regras/IA do agente têm a palavra final)


# ---------------------------------------------------------------- API
def processar(texto, sessao_id="padrao", llm=None):
    texto = (texto or "").strip()
    if not texto:
        raise ValueError("escreva o que você quer fazer")
    if len(texto) > 1000:
        raise ValueError("o pedido está longo demais; seja mais direto")
    s = contexto.obter(sessao_id)
    with s.lock:
        its = interpretador.interpretar(texto).intencoes
        if len(its) == 1 and its[0].tipo == "continuar":
            if s.pendentes_validos(agente.plano_existe):
                return {**_info("Ainda há uma prévia aguardando. Confirme ou cancele antes de eu continuar."), "contexto": _contexto(s)}
            if not s.fila:
                return {**_info("Não há nada na fila."), "contexto": _contexto(s)}
            its, s.fila = interpretador.interpretar(" ; ".join(s.fila)).intencoes, []
        partes = []
        for n, it in enumerate(its):
            try:
                parte = _uma(it, s, llm)
            except ValueError as e:  # erro de uso (pasta não existe, nome inválido...): vira mensagem, não derruba a sequência
                parte = _duvida(str(e))
            if it.correcoes and parte.get("resumo"):  # palavra com erro de digitação: avisa o que foi entendido (o usuário confere antes de confirmar)
                parte["resumo"] += " (entendi " + "; ".join(it.correcoes) + ")"
            if parte["tipo"] == "duvida" and parte.get("generico") and len(its) > 1:
                parte = _duvida(f"Não entendi «{it.texto}».")
            partes.append(parte)
            resto = its[n + 1:]
            if not resto:
                break
            if parte["tipo"] == "previa":  # o próximo pedido depende de a alteração acontecer: fica na fila
                s.fila = [i.texto for i in resto]
                partes.append(_info("Quando você confirmar ou cancelar essa alteração, digite «continuar» para eu seguir com: " + "; ".join(s.fila)))
                break
            if parte["tipo"] == "duvida" or (parte["tipo"] == "navegacao" and not parte["ok"]):
                partes.append(_info("Parei aqui: os próximos pedidos dependem deste e não foram executados."))
                break
        ctx = _contexto(s)
    return {**partes[0], "contexto": ctx} if len(partes) == 1 else {"tipo": "varios", "partes": partes, "contexto": ctx}


def contexto_atual(sessao_id="padrao"):
    s = contexto.obter(sessao_id)
    with s.lock:
        return {**s.snapshot(), "usuario": caminhos.usuario(), "resumo": _contexto(s)}


def limpar(sessao_id="padrao"):
    s = contexto.obter(sessao_id)
    with s.lock:
        for p in s.pendentes_validos():
            agente.cancelar_plano(p["plano_id"])
        s.reset()
    return {"ok": True}
