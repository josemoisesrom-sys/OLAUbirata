"""Protocolo de comunicação entre o aplicativo local e o «cérebro» (Space no Hugging Face). Versão 1.

Este arquivo é usado pelos DOIS lados (cliente local e cerebro.py no Space) e por isso só usa a biblioteca padrão.
O Space recebe uma cópia exata dele (space/montar_space.py); um teste garante que o esquema aqui bate com o do agente.py.

O que existe no protocolo, e só isso:
    cliente -> cérebro   POST /v1/interpretar   {versao, id, pedido, contexto, idioma}
    cérebro -> cliente   {versao, id, ok: true,  resultado: {intencao, confianca, alvo, referencia, filtro, ordem,
                                                             escopo_global, instrucao, pergunta}, modelo}
                         {versao, id, ok: false, erro: {codigo, mensagem}}

Regras que o protocolo impõe (quem recebe valida; ninguém confia em quem enviou):
- o pedido é TEXTO digitado: não há campo para arquivo, PDF, planilha ou conteúdo de pasta (campo desconhecido = recusado);
- o cérebro só descreve a INTENÇÃO. Quem resolve caminhos, planeja, mostra a prévia e executa é sempre o aplicativo local;
- tudo que volta é conferido campo a campo (tipos, tamanhos, listas fechadas) ANTES de qualquer uso; o que não bate é recusado inteiro.
"""
import json
import re
import uuid

VERSAO = 1
MAX_PEDIDO = 1000  # igual ao limite do orquestrador
MAX_REQUISICAO_BYTES = 8 * 1024
MAX_RESPOSTA_BYTES = 64 * 1024
CONFIANCA_MINIMA = 0.6  # abaixo disso o aplicativo pergunta em vez de agir

INTENCOES_NAVEGACAO = ("navegar", "voltar", "subir", "listar", "metadados", "tamanho", "ocultos", "onde_estou", "ordenar")
# espelho de agente.OPERACOES (um teste confere): operações sobre arquivos que o aplicativo sabe planejar
OPERACOES_ARQUIVOS = ("buscar", "duplicados", "grandes_antigos", "projetos", "historico",
                      "organizar", "mover", "renomear", "criar_pasta", "remover_duplicados", "desfazer")
OUTRAS = ("conversa", "nao_entendi")  # conversa = pergunta sobre o PC, não sobre arquivos
INTENCOES = INTENCOES_NAVEGACAO + OPERACOES_ARQUIVOS + OUTRAS
REFERENCIAS = ("atual", "anterior", "pai", "ambigua")
FILTROS = ("arquivos", "pastas", "ocultos")
ORDENS = ("nome", "tamanho", "data", "nome_inv", "tamanho_inv", "data_inv")
CRITERIOS = ("categoria", "extensao", "data", "linguagem", "assunto", "alfabetico")
CATEGORIAS = ("Imagens", "Vídeos", "Áudios", "Documentos", "Planilhas", "Apresentações", "Compactados", "Instaladores", "Código", "Dados")
GRANULARIDADES = ("ano", "mes")
CAIXAS = ("minusculas", "maiusculas", "titulo")
CODIGOS_ERRO = ("requisicao_invalida", "nao_autorizado", "limite", "saida_invalida", "indisponivel", "erro_interno", "versao_incompativel")

# campos da instrução sobre arquivos: nome -> tipo. É o mesmo conjunto de agente.ESQUEMA_JSON.
CAMPOS_TEXTO = {"origem": 300, "destino": 300, "nome": 200, "conteudo": 200, "novo_nome": 200, "trocar_de": 200, "trocar_para": 200,
                "prefixo": 50, "sufixo": 50}
CAMPOS_LISTA = {"pastas": (6, 300), "extensoes": (20, 12), "assuntos": (20, 60), "nomes_pastas": (20, 100)}
CAMPOS_BOOL = ("recursivo", "todos", "sem_espacos")
CAMPOS_INSTRUCAO = {"operacao", "categoria", "criterio", "granularidade", "caixa", "tamanho_min_mb", "dias",
                    *CAMPOS_TEXTO, *CAMPOS_LISTA, *CAMPOS_BOOL}

_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # tudo que é invisível/perigoso, menos \t \n \r
_ID = re.compile(r"[0-9a-f]{32}")


class ErroProtocolo(ValueError):
    """Mensagem fora do protocolo. `codigo` é um de CODIGOS_ERRO; `mensagem` é segura para mostrar (não ecoa o conteúdo recebido)."""

    def __init__(self, codigo, mensagem):
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


def novo_id():
    return uuid.uuid4().hex


# ---------------------------------------------------------------- peças de validação
def _recusa(msg, codigo="saida_invalida"):
    raise ErroProtocolo(codigo, msg)


def _texto(v, campo, n, obrigatorio=False, codigo="saida_invalida"):
    if v is None or v == "":
        if obrigatorio:
            _recusa(f"falta o campo «{campo}»", codigo)
        return None
    if not isinstance(v, str):
        _recusa(f"«{campo}» deve ser texto", codigo)
    if _CONTROLE.search(v):
        _recusa(f"«{campo}» tem caracteres de controle", codigo)
    s = v.strip()
    if len(s) > n:
        _recusa(f"«{campo}» passa de {n} caracteres", codigo)
    if not s and obrigatorio:  # só espaços também é vazio
        _recusa(f"falta o campo «{campo}»", codigo)
    return s or None


def _escolha(v, campo, validos):
    if v is None or v == "":
        return None
    if v not in validos:
        _recusa(f"«{campo}» tem um valor fora da lista permitida")
    return v


def _bool(v, campo):
    if v is None:
        return False
    if not isinstance(v, bool):
        _recusa(f"«{campo}» deve ser verdadeiro ou falso")
    return v


def _numero(v, campo, lo, hi, inteiro=False):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:  # bool e NaN não valem
        _recusa(f"«{campo}» deve ser um número")
    if not (lo <= v <= hi):
        _recusa(f"«{campo}» fora do intervalo permitido")
    if inteiro and not float(v).is_integer():
        _recusa(f"«{campo}» deve ser inteiro")
    return int(v) if inteiro else v


def _so_chaves(obj, permitidas, nome):
    if not isinstance(obj, dict):
        _recusa(f"«{nome}» deve ser um objeto")
    extras = sorted(set(obj) - set(permitidas))
    if extras:
        _recusa(f"«{nome}» tem campo(s) fora do protocolo: " + ", ".join(repr(str(x))[:30] for x in extras[:3]))


# ---------------------------------------------------------------- instrução sobre arquivos
def validar_instrucao(raw):
    """Instrução bruta -> instrução com SÓ os campos do esquema, todos conferidos. Levanta ErroProtocolo se algo não bate.
    (O aplicativo ainda passa o resultado por agente.normalizar: duas camadas.)"""
    _so_chaves(raw, CAMPOS_INSTRUCAO, "instrucao")
    out = {"operacao": _escolha(raw.get("operacao"), "operacao", OPERACOES_ARQUIVOS)}
    if not out["operacao"]:
        _recusa("a instrução não tem operação")
    for k, n in CAMPOS_TEXTO.items():
        out[k] = _texto(raw.get(k), k, n)
    for k, (qtd, tam) in CAMPOS_LISTA.items():
        v = raw.get(k)
        if v is None:
            out[k] = []
            continue
        if not isinstance(v, list) or len(v) > qtd:
            _recusa(f"«{k}» deve ser uma lista de até {qtd} itens")
        out[k] = [t for t in (_texto(x, k, tam) for x in v) if t]
    out["categoria"] = _escolha(raw.get("categoria"), "categoria", CATEGORIAS)
    out["criterio"] = _escolha(raw.get("criterio"), "criterio", CRITERIOS)
    out["granularidade"] = _escolha(raw.get("granularidade"), "granularidade", GRANULARIDADES)
    out["caixa"] = _escolha(raw.get("caixa"), "caixa", CAIXAS)
    out["tamanho_min_mb"] = _numero(raw.get("tamanho_min_mb"), "tamanho_min_mb", 0, 10_000_000)
    out["dias"] = _numero(raw.get("dias"), "dias", 0, 36500, inteiro=True)
    for k in CAMPOS_BOOL:
        out[k] = _bool(raw.get(k), k)
    return out


# ---------------------------------------------------------------- requisição (cliente -> cérebro)
CHAVES_REQUISICAO = ("versao", "id", "pedido", "contexto", "idioma")
CHAVES_CONTEXTO = ("pasta_atual", "ultima_operacao")  # sem caminhos completos, sem nomes de arquivos, sem conteúdo


def montar_requisicao(pedido, contexto=None, req_id=None):
    """Monta (e valida) o que o cliente envia. `pedido` já deve ter passado pela anonimização (privacidade.py)."""
    ctx = contexto or {}
    req = {"versao": VERSAO, "id": req_id or novo_id(), "pedido": pedido, "contexto": ctx, "idioma": "pt-BR"}
    return validar_requisicao(req)


def validar_requisicao(req):
    """Usado pelo cérebro ao receber e pelo cliente antes de enviar. Devolve a requisição limpa.
    Qualquer problema na requisição tem código «requisicao_invalida» (ou «versao_incompativel»), nunca o de saída do modelo."""
    try:
        return _validar_requisicao(req)
    except ErroProtocolo as e:
        raise ErroProtocolo(e.codigo if e.codigo in ("versao_incompativel", "requisicao_invalida") else "requisicao_invalida", e.mensagem) from None


def _validar_requisicao(req):
    _so_chaves(req, CHAVES_REQUISICAO, "requisicao")
    if req.get("versao") != VERSAO:
        raise ErroProtocolo("versao_incompativel", f"este cérebro fala a versão {VERSAO} do protocolo")
    rid = req.get("id")
    if not isinstance(rid, str) or not _ID.fullmatch(rid):
        raise ErroProtocolo("requisicao_invalida", "«id» deve ter 32 caracteres hexadecimais")
    pedido = _texto(req.get("pedido"), "pedido", MAX_PEDIDO, obrigatorio=True, codigo="requisicao_invalida")
    ctx = req.get("contexto") or {}
    try:
        _so_chaves(ctx, CHAVES_CONTEXTO, "contexto")
        contexto = {"pasta_atual": _texto(ctx.get("pasta_atual"), "pasta_atual", 40),
                    "ultima_operacao": _texto(ctx.get("ultima_operacao"), "ultima_operacao", 40)}
    except ErroProtocolo as e:
        raise ErroProtocolo("requisicao_invalida", e.mensagem) from None
    if contexto["pasta_atual"] and re.search(r"[\\/:]", contexto["pasta_atual"]):
        raise ErroProtocolo("requisicao_invalida", "«pasta_atual» não pode ser um caminho (só o apelido, ex.: downloads)")
    if req.get("idioma") not in (None, "pt-BR", "pt"):
        raise ErroProtocolo("requisicao_invalida", "idioma não suportado")
    return {"versao": VERSAO, "id": rid, "pedido": pedido, "contexto": contexto, "idioma": "pt-BR"}


# ---------------------------------------------------------------- resultado (cérebro -> cliente)
CHAVES_RESULTADO = ("intencao", "confianca", "alvo", "referencia", "filtro", "ordem", "escopo_global", "instrucao", "pergunta")


def validar_resultado(raw):
    """O `resultado` de uma resposta ok. Recusa (ErroProtocolo) em vez de «consertar»: dado duvidoso não vira ação."""
    _so_chaves(raw, CHAVES_RESULTADO, "resultado")
    r = {"intencao": _escolha(raw.get("intencao"), "intencao", INTENCOES)}
    if not r["intencao"]:
        _recusa("o resultado não diz a intenção")
    c = raw.get("confianca")
    if c is None:
        _recusa("falta a confiança")
    r["confianca"] = float(_numero(c, "confianca", 0.0, 1.0))
    r["alvo"] = _texto(raw.get("alvo"), "alvo", 300)
    r["referencia"] = _escolha(raw.get("referencia"), "referencia", REFERENCIAS)
    r["filtro"] = _escolha(raw.get("filtro"), "filtro", FILTROS)
    r["ordem"] = _escolha(raw.get("ordem"), "ordem", ORDENS)
    r["escopo_global"] = _bool(raw.get("escopo_global"), "escopo_global")
    r["pergunta"] = _texto(raw.get("pergunta"), "pergunta", 300)
    inst = raw.get("instrucao")
    r["instrucao"] = validar_instrucao(inst) if inst not in (None, {}) else None
    if r["intencao"] in OPERACOES_ARQUIVOS:
        if r["instrucao"] is None:
            _recusa("falta a instrução para uma operação com arquivos")
        if r["instrucao"]["operacao"] != r["intencao"]:
            _recusa("a instrução não corresponde à intenção")
    elif r["instrucao"] is not None:
        _recusa("só operações com arquivos levam instrução")
    return r


def montar_resposta_ok(req_id, resultado, modelo=""):
    return {"versao": VERSAO, "id": req_id, "ok": True, "resultado": resultado, "modelo": str(modelo)[:80]}


def montar_resposta_erro(req_id, codigo, mensagem):
    if codigo not in CODIGOS_ERRO:
        codigo = "erro_interno"
    return {"versao": VERSAO, "id": req_id if isinstance(req_id, str) and _ID.fullmatch(req_id) else None, "ok": False,
            "erro": {"codigo": codigo, "mensagem": str(mensagem)[:200]}}


def validar_resposta(obj, id_esperado):
    """Usado pelo CLIENTE sobre o JSON recebido. Devolve {"resultado": {...}, "modelo": str}.
    Resposta de erro do cérebro vira ErroProtocolo com o código dele; qualquer outra coisa fora do protocolo também."""
    if not isinstance(obj, dict):
        _recusa("a resposta não é um objeto JSON")
    if obj.get("versao") != VERSAO:
        raise ErroProtocolo("versao_incompativel", f"o cérebro fala a versão {obj.get('versao')!r} do protocolo; o aplicativo espera {VERSAO}")
    if obj.get("id") not in (id_esperado, None) or (obj.get("ok") is True and obj.get("id") != id_esperado):
        _recusa("a resposta é de outro pedido (id diferente)")
    if obj.get("ok") is False:
        _so_chaves(obj, ("versao", "id", "ok", "erro"), "resposta")
        e = obj.get("erro")
        _so_chaves(e, ("codigo", "mensagem"), "erro")
        cod = e.get("codigo") if e.get("codigo") in CODIGOS_ERRO else "erro_interno"
        raise ErroProtocolo(cod, _texto(e.get("mensagem"), "mensagem", 200) or "o cérebro recusou o pedido")
    if obj.get("ok") is not True:
        _recusa("a resposta não diz se deu certo")
    _so_chaves(obj, ("versao", "id", "ok", "resultado", "modelo"), "resposta")
    return {"resultado": validar_resultado(obj.get("resultado")), "modelo": _texto(obj.get("modelo"), "modelo", 80) or ""}


# ---------------------------------------------------------------- JSON de/para bytes
def ler_json(dados, limite):
    if len(dados) > limite:
        _recusa("mensagem grande demais", "requisicao_invalida" if limite == MAX_REQUISICAO_BYTES else "saida_invalida")
    try:
        return json.loads(dados.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        _recusa("a mensagem não é JSON válido", "requisicao_invalida" if limite == MAX_REQUISICAO_BYTES else "saida_invalida")


def para_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
