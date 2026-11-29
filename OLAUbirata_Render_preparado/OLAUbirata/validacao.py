"""Validação dos resultados: o que as funções devolveram é coerente? O disco confirma? O texto só diz o que os dados dizem?

Nada aqui altera arquivos. Cada função devolve uma lista de problemas (vazia = tudo certo) ou um relatório.
A ideia central: o LLM nunca é fonte de fatos. Ele só pode reformular dados reais, e checar_narracao() recusa
qualquer número ou caminho que não esteja nesses dados.
"""
import os
import re

import navegacao

OPS_LISTAGEM = {"abrir_diretorio", "navegar", "voltar", "subir", "listar_entradas", "listar_arquivos", "listar_subdiretorios", "arquivos_ocultos"}


# ---------------------------------------------------------------- 1) resultado de navegação
def validar_navegacao(r):
    """Estrutura e contas do resultado de uma função de navegacao.py. Lista de problemas (vazia = válido)."""
    if not isinstance(r, dict):
        return ["o resultado não é um dicionário"]
    p = [f"falta o campo «{k}»" for k in ("ok", "operacao") if k not in r]
    if p:
        return p
    if r["ok"] is False:
        return [] if r.get("codigo") and r.get("erro") else ["falha sem «codigo» e «erro»"]
    op = r["operacao"]
    if op in OPS_LISTAGEM:
        p += [f"falta o campo «{k}»" for k in ("caminho", "contagem", "itens", "correspondentes", "truncado") if k not in r]
        if p:
            return p
        c = r["contagem"]
        if c["total"] != c["arquivos"] + c["pastas"] + c["links"] + c["ilegiveis"]:
            p.append("a contagem total não bate com arquivos + pastas + links + ilegíveis")
        if len(r["itens"]) > r["correspondentes"]:
            p.append("há mais itens listados do que correspondentes")
        if r["truncado"] != (len(r["itens"]) < r["correspondentes"]):
            p.append("o aviso de lista cortada não bate com a quantidade de itens")
        if any(not all(k in i for k in ("nome", "caminho", "tipo")) for i in r["itens"]):
            p.append("há item sem nome, caminho ou tipo")
    elif op == "metadados":
        p += [f"falta o campo «{k}»" for k in ("caminho", "nome", "tipo", "modificado") if k not in r]
    elif op == "tamanho":
        p += [f"falta o campo «{k}»" for k in ("caminho", "bytes", "legivel", "incompleto") if k not in r]
        if not p and (r["bytes"] < 0 or r["legivel"] != navegacao.formatar_tamanho(r["bytes"])):
            p.append("o tamanho legível não corresponde ao número de bytes")
    return p


# ---------------------------------------------------------------- 2) o plano usa a pasta selecionada?
def _sob(p, raiz):
    p, raiz = os.path.normcase(os.path.abspath(p)), os.path.normcase(os.path.abspath(raiz))
    return p == raiz or p.startswith(raiz.rstrip(os.sep) + os.sep)


def plano_dentro_da_pasta(calc, pasta, destino=None):
    """Confere se TUDO que o plano toca está na pasta escolhida (origem) e na pasta/destino esperados (resultado).
    Protege contra um plano que, por qualquer erro de resolução, mexeria em outro lugar."""
    if not calc or not pasta:
        return []
    p, alvo = [], destino or pasta
    for i in calc.get("itens", []):
        if not _sob(i["de"], pasta):
            p.append(f"«{i['de']}» não está dentro de {pasta}")
        if i["para"] != "(quarentena)" and not _sob(i["para"], alvo):
            p.append(f"«{i['para']}» ficaria fora de {alvo}")
    p += [f"a pasta nova «{n}» ficaria fora de {alvo}" for n in calc.get("pastas_novas", []) if not _sob(n, alvo)]
    return p[:5]


# ---------------------------------------------------------------- 3) o disco confirma o que foi executado?
def conferir_execucao(itens, pastas_novas, resposta):
    """Depois de executar um lote: olha o DISCO. Cada item que não foi relatado como falha não pode mais estar na origem,
    e a conta tem que bater com o que a execução relatou."""
    falhas_total = resposta.get("total_falhas", len(resposta.get("falhas", [])))
    movendo = [i for i in itens if os.path.normcase(os.path.abspath(i["de"])) != os.path.normcase(os.path.abspath(i["para"]))]
    ainda = [i["de"] for i in movendo if os.path.lexists(i["de"])]
    div = []
    if len(ainda) > falhas_total:
        div.append(f"{len(ainda) - falhas_total} arquivo(s) continuam na origem sem terem sido registrados como falha")
    feitos_reais = len(movendo) - len(ainda)
    if movendo and feitos_reais != resposta.get("feitos", feitos_reais):
        div.append(f"a execução relatou {resposta.get('feitos')} movido(s), mas o disco mostra {feitos_reais}")
    falhou = {f.get("caminho") for f in resposta.get("falhas", [])}
    for n in pastas_novas:
        if n not in falhou and not os.path.isdir(n):
            div.append(f"a pasta «{n}» deveria existir e não existe")
    return {"ok": not div, "esperados": len(movendo), "confirmados_no_disco": feitos_reais, "relatados": resposta.get("feitos"),
            "pastas_conferidas": len(pastas_novas), "divergencias": div}


# ---------------------------------------------------------------- 4) o texto só diz o que os dados dizem
_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_CAMINHO = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s,;()«»\"']+")


def _coletar(d, nums, textos):
    if isinstance(d, bool) or d is None:
        return
    if isinstance(d, (int, float)):
        nums.add(str(int(d)) if float(d).is_integer() else f"{d:.1f}")
    elif isinstance(d, str):
        textos.append(d)
        nums.update(_NUM.findall(d))
    elif isinstance(d, dict):
        for v in d.values():
            _coletar(v, nums, textos)
    elif isinstance(d, (list, tuple, set)):
        for v in d:
            _coletar(v, nums, textos)


def checar_narracao(texto, dados):
    """(ok, problemas). Todo número e todo caminho citado no `texto` tem que existir nos `dados` reais das funções."""
    nums, textos = set(), []
    _coletar(dados, nums, textos)
    problemas = []
    for n in dict.fromkeys(_NUM.findall(texto)):
        if n not in nums and n.replace(",", ".") not in nums:
            problemas.append(f"o número {n} não está nos dados")
    base = "\n".join(textos)
    for c in dict.fromkeys(_CAMINHO.findall(texto)):
        if c.rstrip(".") not in base:
            problemas.append(f"o caminho {c} não está nos dados")
    return not problemas, problemas
