"""Interpretador de intenções: frase em português -> lista de Intencao.

Só entende a LINGUAGEM. Não toca no disco, não consulta o contexto e não executa nada:
- «aqui», «essa pasta», «a anterior» saem como `referencia` (quem resolve é o orquestrador, com o contexto);
- «Downloads», «C:\\Users\\...», «Projetos» saem como `alvo` em texto (quem resolve é o caminhos.py);
- pedidos sobre arquivos (organizar, mover, buscar...) saem só com o TIPO e o trecho original: os detalhes
  (extensões, datas, nomes) continuam sendo lidos pelas regras do agente.py, que já existem e já são testadas.

Várias expressões com a mesma intenção caem no mesmo tipo: «Vá para Downloads», «Entre na pasta Downloads»,
«Abra meus downloads» e «Quero ver o que tem nos Downloads» são todas `navegar`.
"""
import difflib
import re
import unicodedata
from dataclasses import dataclass, field

FAMILIA_NAVEGACAO = {"navegar", "voltar", "subir", "listar", "metadados", "tamanho", "ocultos", "onde_estou", "ordenar"}
FAMILIA_ARQUIVOS = {"organizar", "mover", "renomear", "criar_pasta", "buscar", "duplicados", "remover_duplicados", "grandes_antigos",
                    "projetos", "desfazer", "historico"}
FAMILIA_CONTROLE = {"repetir", "confirmar", "cancelar", "continuar"}


@dataclass
class Intencao:
    tipo: str  # navegar | voltar | subir | listar | metadados | tamanho | ocultos | onde_estou | organizar | mover | ... | repetir | desconhecida
    texto: str = ""  # trecho original da frase que gerou esta intenção
    alvo: str | None = None  # pasta/arquivo citado em texto: «Downloads», «C:\\x», «Projetos»
    referencia: str | None = None  # atual | anterior | pai | ambigua  (quem resolve é o contexto)
    filtro: str | None = None  # para listar: arquivos | pastas | ocultos
    escopo_global: bool = False  # «no computador todo»: não usar a pasta atual como local padrão
    ordem: str | None = None  # nome | tamanho | data (+ «_inv»): como mostrar a listagem
    correcoes: list = field(default_factory=list)  # palavras com erro de digitação que foram entendidas: ["«dowloads» como «downloads»"]
    regra: str = ""  # qual regra reconheceu (ajuda a depurar e a testar)
    confianca: float = 0.9

    @property
    def familia(self):
        return "navegacao" if self.tipo in FAMILIA_NAVEGACAO else "arquivos" if self.tipo in FAMILIA_ARQUIVOS else "controle" if self.tipo in FAMILIA_CONTROLE else "conversa"

    def dict(self):
        return {"tipo": self.tipo, "familia": self.familia, "texto": self.texto, "alvo": self.alvo, "referencia": self.referencia,
                "filtro": self.filtro, "ordem": self.ordem, "regra": self.regra}


@dataclass
class Interpretacao:
    texto: str
    intencoes: list = field(default_factory=list)

    @property
    def varias(self):
        return len(self.intencoes) > 1


# ---------------------------------------------------------------- texto: «dobrar» sem mudar o tamanho
def _nfc(s):
    return unicodedata.normalize("NFC", str(s))


def dobrar(s):
    """minúsculas e sem acentos, caractere por caractere: o resultado tem o MESMO tamanho do NFC do original,
    então um trecho achado no texto dobrado pode ser recortado do texto original (com maiúsculas e acentos)."""
    return "".join(unicodedata.normalize("NFD", c)[0].lower() for c in _nfc(s))


_ASPAS = re.compile(r'"([^"]+)"|“([^”]+)”|«([^»]+)»')
_CAM = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|?*]*|%[A-Za-z_]+%[\\/][^\s\"'<>|?*]*|~[\\/][^\s\"'<>|?*]*|(?<![\w/:.])/(?:[\w.~\-]+/?)+")


def _proteger(texto):
    """Troca caminhos e trechos entre aspas por marcadores (para não serem cortados nem confundidos com palavras)."""
    guardados = []

    def troca(m):
        guardados.append(next((g for g in m.groups() if g), None) or m.group(0))
        return f"zzcaminho{len(guardados) - 1}zz"

    t = _ASPAS.sub(troca, _nfc(texto))
    t = _CAM.sub(lambda m: troca(m), t)
    return t, guardados


def _restaurar(s, guardados):
    return re.sub(r"zzcaminho(\d+)zz", lambda m: guardados[int(m.group(1))], s, flags=re.I) if s else s


# ---------------------------------------------------------------- erros de digitação
# Só palavras de COMANDO e nomes de pastas conhecidas (5+ letras) entram aqui: nomes que o usuário inventou (pastas, arquivos) nunca são mexidos,
# a não ser que estejam a 1–2 letras de uma destas palavras.
_VOCAB = tuple(sorted(set((
    "entre entra acesse acessa naveque navegue mostre mostra olhe liste exiba volte volta retorne organize organiza arrume arruma separe separa "
    "classifique agrupe categorize ordene ordena transfira renomeie renomeia procure procura busque encontre localize pesquise desfaca desfaz "
    "reverta remova apague elimine limpe repita execute confirme cancele continue calcule "
    "organizar organizando organizado organizada organizados organizadas listar apagar remover renomear separar agrupar ordenar ordenado ordenada procurar buscar "
    "encontrar acessar voltar retornar antiga antigas velhos velhas pesados pesadas grandes recente maiores contendo "
    "downloads download documentos documento imagens imagem videos musicas pasta pastas diretorio diretorios arquivo arquivos subpasta subpastas "
    "duplicado duplicados duplicada duplicadas repetido repetidos projeto projetos anterior tamanho ocultos ocultas escondidos alfabetica "
    "computador usuario usuarios recentes antigos maiores menores decrescente crescente extensao categoria desktop").split())))
_TOKEN = re.compile(r"(?<![a-z0-9])[a-z]{5,}(?![a-z0-9])")


def _corrigir(orig, dob):
    """Conserta erros de digitação em palavras de comando («dowloads» -> «downloads», «organise» -> «organize»).
    `orig` e `dob` têm o mesmo tamanho e recebem EXATAMENTE a mesma troca, então os índices continuam valendo para os dois.
    Devolve (orig, dob, [(escrito, entendido)])."""
    saida_o, saida_d, fim, corr = [], [], 0, []
    for m in _TOKEN.finditer(dob):
        w = m.group(0)
        if w in _VOCAB:
            continue
        c = difflib.get_close_matches(w, _VOCAB, n=1, cutoff=0.84)
        if not c or c[0][0] != w[0] or abs(len(c[0]) - len(w)) > 2:
            continue
        saida_o += [orig[fim:m.start()], c[0]]
        saida_d += [dob[fim:m.start()], c[0]]
        corr.append((orig[m.start():m.end()], c[0]))
        fim = m.end()
    return "".join(saida_o) + orig[fim:], "".join(saida_d) + dob[fim:], corr


# ---------------------------------------------------------------- divisão em vários pedidos
_VERBO = (r"(?:me\s+|nos\s+)?(?:va|vai|vamos|ir|entre|entra|acesse|abra|abre|mostre|mostra|veja|olhe|liste|lista|volte|volta|retorne|suba|sobe|"
          r"organize|organiza|arrume|arruma|separe|separa|classifique|agrupe|ordene|mova|move|transfira|renomeie|renomeia|crie|cria|procure|procura|"
          r"ache|acha|busque|encontre|desfaca|desfaz|remova|apague|limpe|faca|repita|quanto|quais|diga|leve|continue|conte|calcule)")
_SEQUENCIADOR = re.compile(
    r"\s*(?:;|(?<=[.!?])\s+(?=\S)|,?\s+e\s+depois\s+|,?\s+depois\s+(?:disso\s+)?|,?\s+em seguida\s+|,?\s+e\s+entao\s+|,?\s+entao\s+|,?\s+logo\s+(?:depois|apos)\s+|"
    r"\s+apos\s+isso\s+|,\s*e\s+(?=" + _VERBO + r"\b)|\s+e\s+(?=" + _VERBO + r"\b)|,\s+(?=" + _VERBO + r"\b))\s*", re.I)


def dividir(texto):
    """Quebra a frase em pedidos (com o trecho original de cada um). «Vá para Downloads e organize» -> 2 trechos."""
    protegido, guardados = _proteger(texto.strip())
    dob = dobrar(protegido)
    protegido, dob, corr = _corrigir(protegido, dob)
    partes, ini = [], 0
    for m in _SEQUENCIADOR.finditer(dob):
        if m.start() > ini:
            partes.append((protegido[ini:m.start()], dob[ini:m.start()]))
        ini = m.end()
    partes.append((protegido[ini:], dob[ini:]))
    return [(_restaurar(o, guardados).strip(" ,;."), o.strip(" ,;."), d.strip(" ,;."), guardados, corr) for o, d in partes if d.strip(" ,;.")]


# ---------------------------------------------------------------- vocabulário
_FILTRO_ARQUIVO = re.compile(
    r"\.\w{2,5}\b|\b(?:pdf|docx?|xlsx?|pptx?|txt|csv|jpe?g|png|zip|rar|mp3|mp4|exe)s?\b|\b(?:planilhas?|fotos?|musicas?|apresentacoes|instaladores|codigos?|scripts?)\b|"
    r"\d+\s*(?:kb|mb|gb|giga|gigas|mega|megas)\b|\b(?:maiores|pesad\w+|grandes|antig\w+|velh\w+|esquecid\w+)\b|\b(?:contendo|que contenha|que fal\w+|chamad[oa]s?)\b|"
    r"\bduplicad\w*|\brepetid\w*|\bprojetos?\b|\brepositorios?\b")
_GLOBAL = re.compile(r"\b(?:no|em todo o?|em todo) (?:computador|pc)\b|\b(?:computador|pc) (?:todo|inteiro)\b|\bem tudo\b|\bpor todo\b")
_PREPS = r"(?:(?:para|pra|em|na|no|nas|nos|a|ao|aos|as|ate|dentro|de|do|da|dos|das)\s+)*"
_ARTIGOS = re.compile(r"^(?:(?:o|os|as|um|uma|meu|meus|minha|minhas|pasta|diretorio|arquivo|a pasta|o diretorio|para|pra|em|na|no|nas|nos|ao|de|do|da|dos|das|ate)\s+)+", re.I)
_SOBRA = re.compile(r"\s+(?:por favor|agora|pra mim|para mim|ai|la)$", re.I)
_SEM_ALVO = {"aqui", "ai", "la", "dentro", "isso", "isto", "ela", "esta", "essa", "o", "a", "", "tudo", "pasta", "diretorio"}

_REF_ATUAL = re.compile(r"\b(?:ness[ae]|nest[ae]|dess[ae]|dest[ae]|ess[ae]|est[ae])\s+(?:pasta|diretorio|local|lugar)\b|\baqui(?:\s+dentro)?\b|\bpasta atual\b|\bdiretorio atual\b|"
                        r"\b(?:esses|estes|nesses|nestes|desses|destes)\s+(?:arquivos|itens)\b|\bos arquivos daqui\b|\bonde (?:eu )?estou\b|\bonde estamos\b")
_REF_ANTERIOR = re.compile(r"\b(?:a|na|da|para a|pra a|pra|para|pro)?\s*(?:pasta\s+|diretorio\s+)?anterior\b|\bpasta de antes\b|\bonde (?:eu )?estava\b|\bde volta\b|\ba de antes\b")
_REF_PAI = re.compile(r"\bpasta (?:de cima|pai|superior|acima)\b|\bum nivel acima\b|\bdiretorio pai\b")
_REF_AMBIGUA = re.compile(r"\baquel[ae]\s+(?:pasta|diretorio)\b|\ba outra\s+(?:pasta|diretorio)\b|\bessa outra\b|\baquela\b")


def referencia_em(dob):
    """Referência a um lugar da CONVERSA («aqui», «essa pasta», «a anterior»...). None se o texto não tem nenhuma."""
    if _REF_PAI.search(dob):
        return "pai"
    if _REF_AMBIGUA.search(dob):
        return "ambigua"
    if _REF_ANTERIOR.search(dob):
        return "anterior"
    if _REF_ATUAL.search(dob):
        return "atual"
    return None


_ENCHIMENTO = {"a", "o", "as", "os", "de", "da", "do", "das", "dos", "na", "no", "nas", "nos", "em", "para", "pra", "pro", "pasta", "diretorio", "meu", "minha", "para a", "de volta"}


def _so_referencia(d):
    """True se o texto é só uma referência («dessa pasta», «a pasta anterior», «aqui»), sem nome de pasta junto."""
    resto = d
    for rx in (_REF_PAI, _REF_AMBIGUA, _REF_ANTERIOR, _REF_ATUAL):
        resto = rx.sub(" ", resto)
    return all(p in _ENCHIMENTO for p in resto.split())


def _alvo(orig, dob, ini, fim, guardados):
    """Recorta o alvo do texto ORIGINAL (mantendo maiúsculas/acentos) e tira artigos e enfeites. (alvo, referencia)."""
    bruto = orig[ini:fim].strip(" ?!.,;:")
    bruto = _SOBRA.sub("", _ARTIGOS.sub("", bruto)).strip(" ?!.,;:")
    d = dobrar(bruto)
    if d in _SEM_ALVO:
        return None, ("atual" if d in ("aqui", "ai", "dentro", "esta", "essa") else None)
    ref = referencia_em(d)
    if ref and _so_referencia(d):
        return None, ref
    return _restaurar(bruto, guardados) or None, None


def _intencao(tipo, orig, regra, alvo=None, ref=None, filtro=None, conf=0.9, glob=False):
    return Intencao(tipo, texto=orig, alvo=alvo, referencia=ref, filtro=filtro, escopo_global=glob, regra=regra, confianca=conf)


# ---------------------------------------------------------------- reconhecimento de UM pedido
_CONFIRMAR = re.compile(r"^(?:sim|ok|okay|pode|pode sim|confirmo|confirmar|confirma|pode executar|pode fazer|executa|execute|isso mesmo|manda ver)$")
_CANCELAR = re.compile(r"^(?:cancela|cancele|cancelar|deixa|deixa pra la|deixa isso|esquece|esqueca|desiste|desista|nao|nao faca|nao quero|para|pare)$")
_CONTINUAR = re.compile(r"^(?:continue|continua|continuar|prossiga|segue|pode continuar|proximo|proxima|o proximo|e depois|o resto)$")
_REPETIR = re.compile(r"\b(?:faca|fazer|repita|repetir|execute|rode|rodar|aplique|aplicar)\s+(?:o\s+mesmo|a\s+mesma\s+coisa|isso|igual)\b|\b(?:de novo|novamente|outra vez)\b|\bo mesmo\b")
_DESFAZER = re.compile(r"\b(?:desfa[zc]\w*|reverta?|reverter|volt\w+ atras)\b")
_HISTORICO = re.compile(r"\b(?:historico|o que (?:voce )?(?:ja )?fez|ultimas (?:operacoes|acoes))\b")
_VOLTAR = re.compile(r"\b(?:volt\w+|retorn\w+)\b(?:\s+(?:para|pra|a|ao|na|no))*\s*(?P<alvo>.*)$")
_SUBIR = re.compile(r"\b(?:suba|subir|sobe)\b|\bpasta (?:de cima|pai|superior|acima)\b|\bum nivel acima\b|\b(?:saia|sair)\s+d[aeo]\s+(?:pasta|diretorio)\b")
_SOBRE_RESPOSTA = re.compile(r"^(?:se nao (?:viu|leu|abriu|olhou)\b|voce (?:viu|leu|abriu|olhou|sabe|checou|verificou|conferiu|analisou)\b|"
                             r"(?:onde|aonde|de onde)\s+(?:voce\s+)?(?:tirou|viu|achou|sabe)\b|como (?:voce )?(?:sabe|descobriu|chegou|achou|viu)\b|"
                             r"por que\b|porque\b|por qual motivo\b)")
_HIPOTESE = re.compile(r"^(?:se eu\b|se a gente\b|e se\b|o que (?:acontece|aconteceria|vai acontecer|pode acontecer)\b|posso\b|devo\b|e seguro\b|e perigoso\b|e arriscado\b|"
                       r"tem problema\b|da problema\b|vai dar problema\b|corro (?:algum )?risco\b|qual (?:o )?risco\b)")
_ONDE = re.compile(r"\bonde\b.*\b(?:estou|estamos)\b|\b(?:qual|que)\b.*\b(?:pasta|diretorio)\b.*\batual\b|\bem que (?:pasta|diretorio)\b|^(?:pasta|diretorio) atual$")
_ORGANIZAR = re.compile(r"\b(?:organiz\w+|arrum\w+|separ\w+|classific\w+|agrup\w+|categoriz\w+|orden\w+)\b")
_MOVER = re.compile(r"\b(?:mov[ae]\w*|transfir\w+|jog[ue]\w*)\b")
_RENOMEAR = re.compile(r"\b(?:renome\w+|(?:mude|troque|altere) o nome)\b")
_CRIAR = re.compile(r"\bcri(?:e|ar|a|ando)\b.*\bpastas?\b")
_DUPL = re.compile(r"\b(?:duplicad\w*|repetid\w*|copias? (?:iguais|identicas)|arquivos iguais)\b")
_APAGAR = re.compile(r"\b(?:remov\w+|apag\w+|exclu\w+|delet\w+|elimin\w+|limp\w+|livr\w+|junt\w+)\b")
_PROJ = re.compile(r"\b(?:projetos?|repositorios?)\b")
_GRANDE = re.compile(r"\b(?:grand\w+|pesad\w+|maiores|gigante\w*|enorme\w*|antig\w+|velh\w+|esquecid\w+|parad\w+)\b|\d+\s*(?:kb|mb|gb|giga|gigas|mega|megas)\b|ocupa\w* (?:muito )?(?:espaco|disco)")
_BUSCAR = re.compile(r"\b(?:procur\w+|ach[ae]\w*|encontr\w+|busc\w+|localiz\w+|pesquis\w+)\b")
_OCULTOS = re.compile(r"\b(?:ocult[oa]s?|escondid[oa]s?)\b")
_TAMANHO = re.compile(r"\bquanto\b.*\b(?:pesa|pesam|ocupa|ocupam|espaco|tamanho)\b|\b(?:qual|que)\b.*\btamanho\b|\btamanho\s+(?:d[aeo]s?|dess[ae]|dest[ae])\b|\bpeso d")
_METADADOS = re.compile(r"\b(?:informac\w+|detalhes?|propriedades|metadados)\b\s*(?:sobre|d[aeo]s?)?\s*(?P<alvo>.*)$|\bquando (?:foi )?(?:criad\w+|modificad\w+|alterad\w+|editad\w+)\s*(?P<alvo2>.*)$")
_VER_O_QUE_TEM = re.compile(r"\bo que (?:tem|ha|existe|esta|ficou)\b" + r"\s*(?:" + _PREPS + r")(?P<alvo>.*)$")
_QUAIS = re.compile(r"\bquais?\s+(?P<obj>arquivos?|pastas?|subpastas?|diretorios?|itens)\b(?:\s+(?:tem|ha|existem?|estao|ficam))?\s*(?:" + _PREPS + r")(?P<alvo>.*)$")
_LISTAR = re.compile(r"\b(?:liste|lista|listar|exiba|exibir|mostre|mostra|mostrar|veja|ver|olhe|olha|visualiz\w+)\b\s*(?:(?:me|todos|todas|tudo)\s+)*(?:(?:o|os|a|as)\s+)?"
                     r"(?P<obj>arquivos?|pastas?|subpastas?|diretorios?|itens|conteudo|tudo)?\s*(?:" + _PREPS + r")(?P<alvo>.*)$")
_IR = re.compile(r"\b(?:va(?:mos)?|vai|ir|entre|entra|entrar|acesse|acessa|acessar|naveg\w+|mude|muda|troque|troca|me leve|leve|abra|abre|abrir|quero (?:ir|entrar|abrir|acessar))\b"
                 r"\s*(?:" + _PREPS + r")(?P<alvo>.*)$")
_IR_VAI = re.compile(r"\b(?:va(?:mos)?|vai|ir|entre|entra|entrar|acesse|acessa|acessar|naveg\w+|mude|muda|troque|troca|me leve|leve|quero (?:ir|entrar|acessar))\b")
_IR_ABRE = re.compile(r"\b(?:abra|abre|abrir|quero abrir)\b")
_REPETIR_ALVO = re.compile(r"\b(?:n[oa]s?|em|para|pra)\s+(?P<alvo>.+)$")
_SO_ALVO = re.compile(r"^(?:(?:em|na|no|nos|nas|para|pra)\s+)?(?:meus?\s+|minhas?\s+)?(?:downloads?|baixados|documentos|documents|desktop|area de trabalho|imagens|pictures|videos|musicas|music)$|^zzcaminho\d+zz$")

_OBJ_FILTRO = {"arquivo": "arquivos", "arquivos": "arquivos", "pasta": "pastas", "pastas": "pastas", "subpasta": "pastas", "subpastas": "pastas",
               "diretorio": "pastas", "diretorios": "pastas", "itens": None, "conteudo": None, "tudo": None}

_ORDEM_PEDIDO = re.compile(r"\b(?:ordem|orden(?:e|a|ar|ado|ada|ados|adas)|do (?:mais )?(?:maior|menor|antig\w+|velh\w+|nov\w+|recent\w+|pesad\w+|leve\w*)|mais (?:recentes?|novos?|antigos?|velhos?|pesados?|leves?)\s+primeiro|"
                           r"maiores primeiro|menores primeiro|de a a z|de z a a|a-z|z-a|decrescente|crescente)\b")
_OUTRO_VERBO = re.compile(r"\b(?:organiz\w+|arrum\w+|separ\w+|agrup\w+|categoriz\w+|classific\w+|mov[ae]\w*|renome\w+|transfir\w+|jog[ue]\w*)\b")
_CRITERIO_EXPLICITO = re.compile(r"alfabet|\bnomes?\b|tamanho|\bdata\b|maior|menor|recente|antig|velh|pesad|leve|a-z|z-a|\ba a z\b|\bz a a\b")
_VOCAB_ORDEM = set(("ordem ordene ordena ordenar ordenado ordenada ordenados ordenadas alfabetica alfabetico nome nomes tamanho data datas maior maiores menor menores "
                    "para pra o a os as em por de do da dos das primeiro mais recentes recente novos novo antigos antigo velhos velho pesados pesado leves leve "
                    "decrescente crescente inversa reversa contrario ao z az za arquivos pastas itens tudo lista favor pode poderia quero agora ai aqui essa esta "
                    "pasta tambem so mesma isso e ou com").split())

_FRASE_ORDEM = re.compile(r"\s+(?:(?:em|por|na|de)\s+)?(?:ordem\s+)?(?:(?:de|por)\s+)?(?:alfabetica|nomes?|tamanho|datas?)\b.*$|\s+(?:em\s+)?ordem\b.*$|"
                          r"\s+do\s+(?:mais\s+)?(?:maior|menor|antig\w+|velh\w+|nov\w+|recent\w+|pesad\w+|leve\w*)\b.*$|"
                          r"\s+(?:mais\s+\w+\s+primeiro|maiores primeiro|menores primeiro|decrescente|crescente)\b.*$")


def _criterio_ordem(d):
    """nome | tamanho | data, com «_inv» quando o pedido é o contrário do padrão (A→Z, maiores, mais recentes primeiro)."""
    if (m := re.search(r"\b(?:maior\w*|menor\w*|pesad\w+|leve\w*)", d)) or re.search(r"\btamanho\b", d):
        inv = bool(m and m.group(0).startswith(("menor", "leve"))) or bool(re.search(r"\bcrescente\b", d))
        return "tamanho_inv" if inv else "tamanho"
    if (m := re.search(r"\b(?:recente\w*|novo\w*|antig\w+|velh\w+)", d)) or re.search(r"\b(?:data|modifica\w+)\b", d):
        inv = bool(m and m.group(0).startswith(("antig", "velh"))) or bool(re.search(r"\bcrescente\b", d))
        return "data_inv" if inv else "data"
    return "nome_inv" if re.search(r"\bz a a\b|\bz-a\b|\bdecrescente\b|inversa|reversa|contrari", d) else "nome"


def _reconhecer(orig, dob, guardados):
    """Pedido de ORDEM («em ordem alfabética», «do maior para o menor») só muda a ordem da listagem: nunca vira «organizar»."""
    pedido = bool(_ORDEM_PEDIDO.search(dob)) and not _OUTRO_VERBO.search(dob)
    if pedido:
        ordem = _criterio_ordem(dob)
        if not [w for w in re.findall(r"[a-z0-9]+", dob) if w not in _VOCAB_ORDEM]:  # só a ordem, nenhum lugar citado: reordena a pasta atual
            i = _intencao("ordenar", orig, "ordenar", ref=referencia_em(dob))
            i.ordem = ordem
            return i
        # o trecho da ordem vira espaços (mesmo tamanho: os índices do texto original continuam valendo) para não entrar no nome da pasta;
        # «ordene Downloads por tamanho»: «ordene» aqui é «liste»
        limpo, orig_limpo = dob, orig
        if (mo := _FRASE_ORDEM.search(dob)):
            branco = " " * (mo.end() - mo.start())
            limpo, orig_limpo = dob[:mo.start()] + branco + dob[mo.end():], orig[:mo.start()] + branco + orig[mo.end():]
        if _CRITERIO_EXPLICITO.search(dob):
            limpo = re.sub(r"\bordene\b", "liste ", re.sub(r"\bordena\b", "lista ", re.sub(r"\bordenar\b", "listar ", limpo)))
        i = _reconhecer_base(orig_limpo, limpo, guardados)
        if i.tipo in ("navegar", "listar", "ocultos"):
            i.ordem = ordem
        return i
    return _reconhecer_base(orig, dob, guardados)


def _reconhecer_base(orig, dob, guardados):
    ref_geral = referencia_em(dob)
    glob = bool(_GLOBAL.search(dob))

    def com_alvo(m, tipo, regra, grupo="alvo", filtro=None):
        a, r = _alvo(orig, dob, m.start(grupo), m.end(grupo), guardados)
        return _intencao(tipo, orig, regra, a, r, filtro, glob=glob)

    # --- controle da conversa (frases curtas)
    d = dob.strip(" ?!.,")
    if _CONFIRMAR.match(d):
        return _intencao("confirmar", orig, "confirmar")
    if _CANCELAR.match(d):
        return _intencao("cancelar", orig, "cancelar")
    if _CONTINUAR.match(d):
        return _intencao("continuar", orig, "continuar")
    if _REPETIR.search(dob):
        m = _REPETIR_ALVO.search(dob, _REPETIR.search(dob).end())
        a, r = _alvo(orig, dob, m.start("alvo"), m.end("alvo"), guardados) if m else (None, None)
        return _intencao("repetir", orig, "repetir", a, r or (ref_geral if not a else None), glob=glob)
    # --- pergunta sobre o que o assistente acabou de dizer: vai para a conversa (que enxerga o contexto), não executa nada
    if _SOBRE_RESPOSTA.match(d):
        return _intencao("desconhecida", orig, "pergunta_sobre_resposta", conf=0.0)
    # --- «se eu apagar isso, o que acontece?»: pergunta/hipótese, não é um comando (e muito menos «vai» = «vá para»)
    if _HIPOTESE.match(d):
        return _intencao("desconhecida", orig, "pergunta_hipotetica", conf=0.0)
    # --- pedidos sobre arquivos com verbo próprio
    if _DESFAZER.search(dob):
        return _intencao("desfazer", orig, "desfazer")
    if _HISTORICO.search(dob):
        return _intencao("historico", orig, "historico")
    # --- navegação específica
    if _ONDE.search(dob):
        return _intencao("onde_estou", orig, "onde_estou")
    if _SUBIR.search(dob):
        return _intencao("subir", orig, "subir", ref="pai")
    if (m := _VOLTAR.search(dob)) and not _ORGANIZAR.search(dob):
        a, r = _alvo(orig, dob, m.start("alvo"), m.end("alvo"), guardados)
        if not a or r == "anterior":
            return _intencao("voltar", orig, "voltar", ref="anterior")
        return _intencao("navegar", orig, "voltar_para", a, r)
    if re.fullmatch(r"(?:a\s+)?(?:pasta\s+)?anterior", d):
        return _intencao("voltar", orig, "anterior", ref="anterior")
    # --- pedidos sobre arquivos com verbo próprio (a interpretação fina é do agente.py)
    for rx, tipo in ((_CRIAR, "criar_pasta"), (_RENOMEAR, "renomear"), (_MOVER, "mover"), (_ORGANIZAR, "organizar")):
        if rx.search(dob):
            return _intencao(tipo, orig, tipo, ref=ref_geral, glob=glob)
    if re.search(r"\borganizac\w+", dob):
        return _intencao("organizar", orig, "organizacao", ref=ref_geral, glob=glob)
    tem_filtro = bool(_FILTRO_ARQUIVO.search(dob))
    if _IR_VAI.search(dob) or (_IR_ABRE.search(dob) and (not tem_filtro or re.search(r"\b(?:pasta|diretorio)\b", dob))):
        m = _IR.search(dob)
        if m:
            i = com_alvo(m, "navegar", "ir_para")
            if i.alvo or i.referencia:
                return i
    if _DUPL.search(dob):
        return _intencao("remover_duplicados" if _APAGAR.search(dob) else "duplicados", orig, "duplicados", ref=ref_geral, glob=glob)
    if _PROJ.search(dob) and not re.search(r"\bpasta\s+(?:d[eao]s?\s+)?projetos?\b", dob):
        return _intencao("projetos", orig, "projetos", ref=ref_geral, glob=glob)
    if _GRANDE.search(dob):
        return _intencao("grandes_antigos", orig, "grandes_antigos", ref=ref_geral, glob=glob)
    if _BUSCAR.search(dob) or (tem_filtro and re.search(r"\b(?:mostr\w+|list\w+|ver|veja|quais|onde)\b", dob)):
        return _intencao("buscar", orig, "buscar", ref=ref_geral, glob=glob)
    # --- consultas sobre uma pasta/arquivo
    if _OCULTOS.search(dob):
        m = re.search(r"\b(?:em|de|d[aeo]s?|n[aoe]s?)\s+(?P<alvo>.+)$", dob)
        a, r = _alvo(orig, dob, m.start("alvo"), m.end("alvo"), guardados) if m else (None, None)
        return _intencao("ocultos", orig, "ocultos", a, r or (ref_geral if not a else None), "ocultos")
    if _TAMANHO.search(dob):
        m = (re.search(r"\b(?:pesa|pesam|ocupa|ocupam)\s+(?:em disco\s+)?(?P<alvo>.+)$", dob)
             or re.search(r"\btamanho\s+(?:d[aeo]s?|dess[ae]|dest[ae])\s+(?P<alvo>.+)$", dob)
             or re.search(r"\btamanho\s+(?P<alvo>(?:dess[ae]|dest[ae])\s+.+)$", dob))
        a, r = _alvo(orig, dob, m.start("alvo"), m.end("alvo"), guardados) if m else (None, None)
        return _intencao("tamanho", orig, "tamanho", a, r or (ref_geral if not a else None))
    if (m := _METADADOS.search(dob)):
        g = "alvo" if m.group("alvo") is not None else "alvo2"
        return com_alvo(m, "metadados", "metadados", g)
    if (m := _VER_O_QUE_TEM.search(dob)):
        i = com_alvo(m, "navegar", "o_que_tem")
        return i if i.alvo or i.referencia in ("anterior", "pai", "ambigua") else _intencao("listar", orig, "o_que_tem_aqui", ref="atual")
    if (m := _QUAIS.search(dob)):
        i = com_alvo(m, "navegar", "quais", filtro=_OBJ_FILTRO[m.group("obj")])
        return i if i.alvo or i.referencia in ("anterior", "pai", "ambigua") else _intencao("listar", orig, "quais_aqui", ref="atual", filtro=i.filtro)
    if (m := _IR.search(dob)):
        i = com_alvo(m, "navegar", "ir_para")
        if i.alvo or i.referencia:
            return i
    if (m := _LISTAR.search(dob)):
        filtro = _OBJ_FILTRO.get(m.group("obj") or "", None)
        i = com_alvo(m, "navegar", "listar_alvo", filtro=filtro)
        return i if i.alvo or i.referencia in ("anterior", "pai", "ambigua") else _intencao("listar", orig, "listar_aqui", ref="atual", filtro=filtro)
    if _SO_ALVO.match(d):
        a, r = _alvo(orig, dob, 0, len(dob), guardados)
        return _intencao("navegar", orig, "so_alvo", a, r, conf=0.6)
    return _intencao("desconhecida", orig, "nenhuma", conf=0.0)


def interpretar(texto):
    """Frase -> Interpretacao com uma ou mais Intencao, na ordem em que o usuário falou."""
    texto = _nfc(texto or "").strip()
    intencoes = []
    for restaurado, protegido, dob, g, corr in dividir(texto) if texto else []:
        i = _reconhecer(protegido, dob, g)
        i.texto = restaurado
        i.correcoes = [f"«{a}» como «{b}»" for a, b in corr if re.search(rf"\b{b}\b", dob)]
        intencoes.append(i)
    return Interpretacao(texto, intencoes)
