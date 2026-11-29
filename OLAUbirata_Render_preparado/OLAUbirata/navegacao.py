"""Navegação real pelo sistema de arquivos: abrir, listar, consultar metadados, ocultos, tamanhos, voltar.

Só LEITURA: nada aqui cria, move ou apaga. Cada função recebe um caminho JÁ RESOLVIDO (veja caminhos.py) e devolve
um dict estruturado com o mesmo envelope:

    {"ok": True|False, "operacao": "...", "codigo": None|"nao_existe"|"sem_permissao"|..., "erro": None|"texto", ...dados}

O agente (e o LLM) só pode afirmar o que está nesses dados. Os textos em português saem de descrever(), que é
código determinístico, então a frase mostrada ao usuário nunca contém um número que as funções não devolveram.
"""
import os
import stat
import sys
import time
from datetime import datetime
from pathlib import Path

import caminhos

MAX_ENTRADAS = 50_000  # entradas lidas de UMA pasta (pastas gigantes são cortadas e marcadas como incompletas)
LIMITE_ITENS = 200  # itens devolvidos por padrão (o total real vem em "contagem")
ATTR_SOMENTE_LEITURA, ATTR_OCULTO, ATTR_SISTEMA, ATTR_REPARSE = 0x1, 0x2, 0x4, 0x400


# ---------------------------------------------------------------- utilidades
def formatar_tamanho(b):
    b = b or 0
    return f"{b / 2 ** 30:.1f} GB" if b >= 2 ** 30 else f"{b / 2 ** 20:.1f} MB" if b >= 2 ** 20 else f"{b / 2 ** 10:.0f} KB" if b >= 2 ** 10 else f"{b} B"


def _data(ts):
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M") if ts else None


def _win(win):
    return sys.platform == "win32" if win is None else win


def _ok(operacao, **dados):
    return {"ok": True, "operacao": operacao, "codigo": None, "erro": None, **dados}


def _erro(operacao, caminho, codigo, msg, **extra):
    return {"ok": False, "operacao": operacao, "codigo": codigo, "erro": msg, "caminho": str(caminho) if caminho else None, **extra}


def _erro_os(operacao, caminho, e):
    if isinstance(e, FileNotFoundError):
        return _erro(operacao, caminho, "nao_existe", f"«{caminho}» não existe (talvez tenha sido movida ou apagada)")
    if isinstance(e, PermissionError):
        return _erro(operacao, caminho, "sem_permissao", f"sem permissão para acessar «{caminho}»")
    if isinstance(e, NotADirectoryError):
        return _erro(operacao, caminho, "nao_e_diretorio", f"«{caminho}» não é uma pasta")
    return _erro(operacao, caminho, "erro_leitura", f"não consegui ler «{caminho}»: {getattr(e, 'strerror', None) or e}")


def flags(st, nome, win=None):
    """(oculto, sistema, somente_leitura, link) de uma entrada. `st` é um os.stat_result (ou algo com os mesmos campos).
    No Windows vale o atributo do arquivo; nos outros sistemas, nome começando com ponto."""
    attrs = getattr(st, "st_file_attributes", 0)
    if _win(win):
        return (bool(attrs & ATTR_OCULTO), bool(attrs & ATTR_SISTEMA), bool(attrs & ATTR_SOMENTE_LEITURA),
                bool(attrs & ATTR_REPARSE) or stat.S_ISLNK(st.st_mode))
    return nome.startswith("."), False, False, stat.S_ISLNK(st.st_mode)


def _entrada(e, win):
    caminho, nome = e.path, e.name
    base = {"nome": nome, "caminho": caminho, "pasta": os.path.dirname(caminho)}
    try:
        st = e.stat(follow_symlinks=False)
    except OSError as x:
        return {**base, "tipo": "desconhecido", "tamanho": None, "modificado": None, "modificado_ts": None, "oculto": nome.startswith(".") and not win,
                "sistema": False, "ilegivel": True, "erro": getattr(x, "strerror", None) or str(x), "extensao": ""}
    oculto, sistema, _, link = flags(st, nome, win)
    tipo = "link" if link else "pasta" if stat.S_ISDIR(st.st_mode) else "arquivo"
    return {**base, "tipo": tipo, "tamanho": None if tipo == "pasta" else st.st_size, "modificado": _data(st.st_mtime), "modificado_ts": st.st_mtime,
            "oculto": oculto, "sistema": sistema, "ilegivel": False, "extensao": os.path.splitext(nome)[1].lower() if tipo == "arquivo" else ""}


def _varrer(caminho, win):
    """Todas as entradas de uma pasta: (lista, incompleto)."""
    out, inc = [], False
    with os.scandir(caminho) as it:
        for e in it:
            if len(out) >= MAX_ENTRADAS:
                inc = True
                break
            out.append(_entrada(e, win))
    return out, inc


ROTULO_ORDEM = {"nome": "nome (A→Z)", "nome_inv": "nome (Z→A)", "tamanho": "tamanho (maiores primeiro)", "tamanho_inv": "tamanho (menores primeiro)",
                "data": "data (mais recentes primeiro)", "data_inv": "data (mais antigos primeiro)"}


def _ordenar(itens, ordem):
    """Pastas sempre primeiro. `ordem`: nome | tamanho | data (padrão: A→Z, maiores, mais recentes); com sufixo «_inv» inverte."""
    ordem = ordem if ordem in ROTULO_ORDEM else "nome"
    base, inv = ordem.replace("_inv", ""), ordem.endswith("_inv")
    chave = {"tamanho": lambda i:-(i["tamanho"] or 0), "data": lambda i:-(i["modificado_ts"] or 0)}.get(base, lambda i: caminhos.norm(i["nome"]))
    return sorted(sorted(itens, key=chave, reverse=inv), key=lambda i: i["tipo"] != "pasta")  # 2ª ordenação é estável: mantém a ordem dentro de cada grupo


def _contagem(itens):
    return {"total": len(itens), "arquivos": sum(i["tipo"] == "arquivo" for i in itens), "pastas": sum(i["tipo"] == "pasta" for i in itens),
            "links": sum(i["tipo"] == "link" for i in itens), "ocultos": sum(bool(i["oculto"]) for i in itens),
            "sistema": sum(bool(i["sistema"]) for i in itens), "ilegiveis": sum(bool(i["ilegivel"]) for i in itens)}


# ---------------------------------------------------------------- abrir e listar
def listar_entradas(caminho, tipo="tudo", ocultos="incluir", ordem="nome", limite=LIMITE_ITENS, win=None, operacao="listar_entradas"):
    """Lista o conteúdo direto de uma pasta.
    tipo: tudo | arquivos | pastas.  ocultos: incluir | so | excluir.  ordem: nome | tamanho | data.
    `contagem` descreve a pasta INTEIRA; `itens` é o que passou nos filtros (cortado em `limite`; `truncado` avisa)."""
    win = _win(win)
    p = Path(caminho)
    try:
        todos, incompleto = _varrer(p, win)
    except OSError as e:
        return _erro_os(operacao, p, e)
    sel = [i for i in todos if (tipo == "tudo" or (tipo == "arquivos" and i["tipo"] in ("arquivo", "link")) or (tipo == "pastas" and i["tipo"] == "pasta"))
           and (ocultos == "incluir" or (ocultos == "so") == bool(i["oculto"] or i["sistema"]))]
    sel = _ordenar(sel, ordem)
    return _ok(operacao, caminho=str(p), filtro={"tipo": tipo, "ocultos": ocultos, "ordem": ordem}, contagem=_contagem(todos), correspondentes=len(sel),
               itens=sel[:limite], truncado=len(sel) > limite, incompleto=incompleto)


def listar_arquivos(caminho, **kw):
    return listar_entradas(caminho, tipo="arquivos", operacao="listar_arquivos", **kw)


def listar_subdiretorios(caminho, **kw):
    return listar_entradas(caminho, tipo="pastas", operacao="listar_subdiretorios", **kw)


def arquivos_ocultos(caminho, **kw):
    """Itens ocultos ou de sistema (no Windows pelo atributo; nos outros sistemas, nomes com ponto)."""
    return listar_entradas(caminho, ocultos="so", operacao="arquivos_ocultos", **kw)


def abrir_diretorio(caminho, protetor=None, limite=LIMITE_ITENS, win=None):
    """«Abre» uma pasta: confere existência e permissão e devolve o resumo e as primeiras entradas.
    `protetor(caminho)->motivo|None` informa se o assistente se recusaria a ALTERAR esta pasta (ler continua permitido)."""
    v = caminhos.validar(caminho, protetor=protetor)
    if not v.ok:
        return _erro("abrir_diretorio", caminho, v.codigo, v.erro)
    r = listar_entradas(v.caminho, limite=limite, win=win, operacao="abrir_diretorio")
    if not r["ok"]:
        return r
    r.update(nome=v.caminho.name or str(v.caminho), pai=str(v.caminho.parent) if v.caminho.parent != v.caminho else None,
             pode_escrever=v.pode_escrever, protecao=v.protecao)
    return r


# ---------------------------------------------------------------- metadados e tamanhos
def metadados(caminho, win=None):
    """Informações de um arquivo ou pasta."""
    win = _win(win)
    p = Path(caminho)
    try:
        st = p.lstat()
    except OSError as e:
        return _erro_os("metadados", p, e)
    oculto, sistema, so_leitura, link = flags(st, p.name, win)
    e_pasta = stat.S_ISDIR(st.st_mode)
    criado = st.st_ctime if win else getattr(st, "st_birthtime", None)  # fora do Windows não há data de criação confiável
    dados = {"caminho": str(p), "nome": p.name or str(p), "pasta": str(p.parent), "tipo": "link" if link else "pasta" if e_pasta else "arquivo",
             "extensao": p.suffix.lower() if not e_pasta else "", "tamanho": None if e_pasta else st.st_size, "criado": _data(criado),
             "modificado": _data(st.st_mtime), "acessado": _data(st.st_atime), "oculto": oculto, "sistema": sistema,
             "somente_leitura": so_leitura or not os.access(p, os.W_OK)}
    if e_pasta:
        try:
            dados["contagem"] = _contagem(_varrer(p, win)[0])
        except OSError as e:
            dados["contagem"] = None
            dados["aviso"] = _erro_os("metadados", p, e)["erro"]
    return _ok("metadados", **dados)


def tamanho(caminho, segundos=6.0, max_itens=300_000, win=None):
    """Tamanho (lógico) de um arquivo ou de uma pasta inteira, com limite de tempo. Não segue links nem junções.
    `incompleto=True` significa que o limite estourou: o total é um MÍNIMO, não o valor exato."""
    win = _win(win)
    p = Path(caminho)
    try:
        st = p.lstat()
    except OSError as e:
        return _erro_os("tamanho", p, e)
    if not stat.S_ISDIR(st.st_mode):
        return _ok("tamanho", caminho=str(p), tipo="arquivo", bytes=st.st_size, legivel=formatar_tamanho(st.st_size), arquivos=1, pastas=0,
                   incompleto=False, maiores=[], pulados=0)
    fim, total, arqs, pastas, pulados, inc, por_filho = time.time() + segundos, 0, 0, 0, 0, False, {}
    pilha = [(p, None)]
    while pilha and not inc:
        pasta, topo = pilha.pop()
        try:
            with os.scandir(pasta) as it:
                for e in it:
                    if arqs + pastas >= max_itens or time.time() > fim:
                        inc = True
                        break
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        pulados += 1
                        continue
                    if flags(s, e.name, win)[3]:
                        pulados += 1
                        continue
                    t = topo or e.name
                    if stat.S_ISDIR(s.st_mode):
                        pastas += 1
                        pilha.append((Path(e.path), t))
                        por_filho.setdefault(t, 0)
                    else:
                        arqs += 1
                        total += s.st_size
                        por_filho[t] = por_filho.get(t, 0) + s.st_size
        except OSError:
            pulados += 1
    maiores = [{"nome": n, "bytes": b, "legivel": formatar_tamanho(b)} for n, b in sorted(por_filho.items(), key=lambda x:-x[1])[:5] if b]
    return _ok("tamanho", caminho=str(p), tipo="pasta", bytes=total, legivel=formatar_tamanho(total), arquivos=arqs, pastas=pastas, incompleto=inc,
               maiores=maiores, pulados=pulados)


# ---------------------------------------------------------------- navegar entre diretórios (usam a sessão)
def navegar(sessao, destino, protetor=None, win=None):
    """Entra em `destino` (um ResultadoCaminho já resolvido, ou um caminho). A conversa passa a estar nessa pasta."""
    if isinstance(destino, caminhos.ResultadoCaminho):
        if not destino.ok:
            return _erro("navegar", destino.caminho, destino.codigo, destino.erro, opcoes=[str(o) for o in destino.opcoes])
        destino = destino.caminho
    r = abrir_diretorio(destino, protetor=protetor, win=win)
    if not r["ok"]:
        return {**r, "operacao": "navegar"}
    de = sessao.diretorio_atual
    sessao.entrar(r["caminho"])
    sessao.mencionar(r["caminho"])
    return {**r, "operacao": "navegar", "de": de}


def voltar(sessao, protetor=None, win=None):
    """Volta para a pasta anterior que ainda existe e pode ser aberta. Pastas que sumiram no meio do caminho são puladas e avisadas."""
    de = sessao.diretorio_atual
    destino, puladas = sessao.voltar(valida=lambda p: caminhos.validar(p).ok)
    if not destino:
        return _erro("voltar", de, "sem_historico", "não há uma pasta anterior no histórico desta conversa", puladas=puladas)
    r = abrir_diretorio(destino, protetor=protetor, win=win)
    return {**r, "operacao": "voltar", "de": de, "puladas": puladas}


def subir(sessao, protetor=None, win=None):
    """Vai para a pasta que contém a pasta atual."""
    atual = sessao.diretorio_atual
    if not atual:
        return _erro("subir", None, "sem_contexto", "não sei em qual pasta estamos")
    pai = Path(atual).parent
    if str(pai) == atual:
        return _erro("subir", atual, "na_raiz", "já estamos na raiz do disco: não há pasta acima")
    r = navegar(sessao, pai, protetor=protetor, win=win)
    return {**r, "operacao": "subir"}


# ---------------------------------------------------------------- texto (determinístico) a partir dos dados
def _plural(n, um, varios):
    return f"{n} {um if n == 1 else varios}"


def descrever(r):
    """Frase em português feita SÓ com os números que a função devolveu."""
    if not r.get("ok"):
        return r.get("erro") or "não consegui concluir"
    op = r["operacao"]
    if op in ("navegar", "abrir_diretorio", "voltar", "subir"):
        c = r["contagem"]
        verbo = {"navegar": "Estou em", "voltar": "Voltei para", "subir": "Subi para"}.get(op, "Abri")
        links = ", " + _plural(c["links"], "link", "links") if c["links"] else ""
        ocultos = f", {c['ocultos']} oculto(s)" if c["ocultos"] else ""
        s = f"{verbo} {r['caminho']}: {_plural(c['arquivos'], 'arquivo', 'arquivos')} e {_plural(c['pastas'], 'subpasta', 'subpastas')}{links}{ocultos}"
        if r.get("protecao"):
            s += f". Só consulto esta pasta: não altero ({r['protecao']})"
        return s + (". A pasta é muito grande: li só parte dela" if r.get("incompleto") else "")
    if op in ("listar_entradas", "listar_arquivos", "listar_subdiretorios", "arquivos_ocultos"):
        f = r["filtro"]
        o = {"listar_arquivos": "arquivo(s)", "listar_subdiretorios": "subpasta(s)", "arquivos_ocultos": "item(ns) oculto(s)"}.get(op, "item(ns)")
        s = f"Em {r['caminho']}: {r['correspondentes']} {o}"
        s += f", por {ROTULO_ORDEM.get(f['ordem'], f['ordem'])}" if isinstance(f, dict) and f.get("ordem") else ""
        if r["truncado"]:
            s += f" (mostrando os primeiros {len(r['itens'])})"
        return s + (". A pasta é muito grande: li só parte dela" if r.get("incompleto") else "")
    if op == "metadados":
        t = {"pasta": "Pasta", "arquivo": "Arquivo", "link": "Atalho/link"}[r["tipo"]]
        s = f"{t} {r['nome']}: modificado em {r['modificado']}"
        if r["tamanho"] is not None:
            s += f", {formatar_tamanho(r['tamanho'])}"
        if r.get("contagem"):
            s += f", com {r['contagem']['total']} item(ns)"
        return s + (", oculto" if r["oculto"] else "") + (", somente leitura" if r["somente_leitura"] else "")
    if op == "tamanho":
        s = f"{r['caminho']} ocupa {r['legivel']}"
        if r["tipo"] == "pasta":
            s += f" ({_plural(r['arquivos'], 'arquivo', 'arquivos')} em {_plural(r['pastas'], 'subpasta', 'subpastas')})"
        if r["maiores"]:
            s += ". Maiores: " + ", ".join(f"{m['nome']} ({m['legivel']})" for m in r["maiores"][:3])
        return s + (". O tempo acabou antes de terminar: o tamanho real é maior ou igual a esse" if r["incompleto"] else "")
    return op
