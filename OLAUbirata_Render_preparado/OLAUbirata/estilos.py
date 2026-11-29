"""Gerador de estilos por combinação: a paleta do usuário decide as cores e sorteia
os eixos de design (fundo, superfície, forma, fonte, cabeçalho, linhas, decoração).
Mesma paleta + mesma variação = mesmo estilo."""
import colorsys
import hashlib
import io
import random
import re

# ---------------------------------------------------------------- cor


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _hex(r, g, b):
    return "#%02x%02x%02x" % tuple(round(max(0, min(1, v)) * 255) for v in (r, g, b))


def hls(h):
    return colorsys.rgb_to_hls(*_rgb(h))


def de_hls(h, l, s):
    return _hex(*colorsys.hls_to_rgb(h % 1, max(0, min(1, l)), max(0, min(1, s))))


def lum(h):
    r, g, b = _rgb(h)
    return .2126 * r + .7152 * g + .0722 * b


def texto_sobre(bg):
    return "#0b0b12" if lum(bg) > .55 else "#f8f8ff"


def misturar(a, b, t):
    """t=0 -> a, t=1 -> b."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(*(x + (y - x) * t for x, y in zip(ra, rb)))


def hex_valido(c):
    return isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) is not None


def paleta_da_imagem(dados: bytes, n=5):
    """Cores dominantes de uma imagem (Pillow, sem IA). Mais saturadas e frequentes primeiro."""
    from PIL import Image
    im = Image.open(io.BytesIO(dados)).convert("RGB").resize((120, 120))
    q = im.quantize(colors=n, method=Image.MEDIANCUT)
    pal = q.getpalette()[:n * 3]
    cont = sorted(q.getcolors(), reverse=True)  # [(qtd, indice)]
    cores = [f"#{pal[i * 3]:02x}{pal[i * 3 + 1]:02x}{pal[i * 3 + 2]:02x}" for _, i in cont]
    return sorted(cores, key=lambda c:-hls(c)[2])  # mais colorida primeiro


# ---------------------------------------------------------------- eixos
HARMONIAS = {"analoga": (.08, -.08), "complementar": (.5, .56), "triade": (1 / 3, 2 / 3),
             "split": (.42, .58), "mono": (0, 0)}
FUNDOS = ["solido", "linear", "radial", "mesh", "aurora", "grade", "pontos", "listras", "duotone"]
SUPERFICIES = ["vidro", "neon", "neumorfico", "plano", "brutalista", "contorno", "elevado", "gradborda"]
RAIOS = [0, 4, 8, 14, 22, 32]
FONTES = [("Inter", "Inter, system-ui, sans-serif"), ("Space Grotesk", "'Space Grotesk', sans-serif"),
          ("Playfair Display", "'Playfair Display', Georgia, serif"), ("JetBrains Mono", "'JetBrains Mono', monospace"),
          ("Sora", "Sora, sans-serif"), ("DM Serif Display", "'DM Serif Display', Georgia, serif")]
CABECALHOS = ["cheio", "translucido", "sublinhado", "minusculo-caps", "gradiente"]
LINHAS = ["zebra", "divisoria", "cartoes", "limpa"]
DECORACOES = ["nenhuma", "blobs", "brilho-topo", "grao"]

# o humor só restringe os eixos; o resultado continua variando
HUMOR = {
    "futurista": {"superficie": ["neon", "vidro", "gradborda"], "fundo": ["mesh", "grade", "aurora"], "fonte": [1, 3, 4]},
    "elegante": {"superficie": ["plano", "elevado", "contorno"], "fundo": ["solido", "linear", "duotone"], "fonte": [2, 5, 0]},
    "ousado": {"superficie": ["brutalista", "neon", "gradborda"], "fundo": ["listras", "pontos", "duotone"], "fonte": [1, 4]},
    "suave": {"superficie": ["neumorfico", "vidro", "elevado"], "fundo": ["radial", "aurora", "solido"], "fonte": [0, 4]},
    "retro": {"superficie": ["brutalista", "contorno", "plano"], "fundo": ["pontos", "listras", "grade"], "fonte": [3, 2]},
}


def _paleta(cores, rnd):
    cores = [c.lower() for c in cores if hex_valido(c)] or ["#6366f1"]
    h, l, s = hls(max(cores, key=lambda c: hls(c)[2]))
    nome = rnd.choice(list(HARMONIAS))
    for o in HARMONIAS[nome]:
        if len(cores) < 3:
            cores.append(de_hls(h + o, min(max(l, .45), .65), max(s, .5)))
    return cores, nome


def gerar_estilo(cores, variacao=0, modo=None, humor=None):
    """modo: 'claro' | 'escuro' | None (sorteia). humor: chave de HUMOR ou None."""
    cores = [c for c in (cores or []) if hex_valido(c)] or ["#6366f1"]
    chave = ",".join(sorted(c.lower() for c in cores)) + f"|{variacao}|{humor}|{modo}"
    rnd = random.Random(int(hashlib.md5(chave.encode()).hexdigest()[:8], 16))
    pal, harmonia = _paleta(cores, rnd)
    a1, a2, a3 = pal[:3]
    escuro = (modo == "escuro") if modo in ("claro", "escuro") else rnd.random() < .55
    h, _, s = hls(a1)
    bg = de_hls(h, rnd.uniform(.06, .13) if escuro else rnd.uniform(.94, .98), min(s, .4) * rnd.uniform(.3, 1))
    sup = de_hls(h, .17, min(s, .35)) if escuro else "#ffffff"
    txt = texto_sobre(bg)
    pref = HUMOR.get(humor, {})

    def escolha(lst, k):
        return rnd.choice([x for x in lst if x in pref.get(k, lst)] or lst)

    fonte = FONTES[rnd.choice(pref.get("fonte", range(len(FONTES))))]
    fundo, superficie = escolha(FUNDOS, "fundo"), escolha(SUPERFICIES, "superficie")
    # combinações que ficam feias
    if superficie == "neumorfico" and fundo not in ("solido", "radial"):
        fundo = "solido"
    if superficie == "vidro" and fundo in ("solido", "grade", "pontos"):
        fundo = "mesh"
    hb, lb, _ = hls(bg)
    return {
        "paleta": pal, "harmonia": harmonia, "escuro": escuro,
        "bg": bg, "sup": sup, "txt": txt, "mudo": de_hls(hls(txt)[0], .6 if escuro else .38, .08),
        "accent": a1, "accent2": a2, "accent3": a3, "texto_accent": texto_sobre(a1),
        "sombra_escura": de_hls(hb, max(lb - .12, 0), min(s, .3)),
        "sombra_clara": de_hls(hb, min(lb + .1, 1), min(s, .3)),
        "fundo": fundo, "superficie": superficie,
        "raio": rnd.choice(RAIOS), "fonte": fonte[0], "fonte_css": fonte[1],
        "cabecalho": rnd.choice(CABECALHOS), "linhas": rnd.choice(LINHAS), "decoracao": rnd.choice(DECORACOES),
        "angulo": rnd.choice([90, 120, 135, 160, 200]),
    }


# ---------------------------------------------------------------- CSS
def _fundo(e):
    a, b, c, bg, ang = e["accent"], e["accent2"], e["accent3"], e["bg"], e["angulo"]
    return {
        "solido": bg,
        "linear": f"linear-gradient({ang}deg,{bg},color-mix(in srgb,{a} 35%,{bg}))",
        "radial": f"radial-gradient(circle at 30% 20%,color-mix(in srgb,{a} 40%,{bg}),{bg} 65%)",
        "mesh": f"radial-gradient(at 20% 10%,{a}88 0,transparent 50%),radial-gradient(at 85% 0%,{b}88 0,transparent 50%),radial-gradient(at 50% 100%,{c}77 0,transparent 55%),{bg}",
        "aurora": f"linear-gradient({ang}deg,{bg},color-mix(in srgb,{b} 55%,{bg}),color-mix(in srgb,{c} 60%,{bg}))",
        "grade": f"linear-gradient(color-mix(in srgb,var(--txt) 7%,transparent) 1px,transparent 1px) 0 0/34px 34px,linear-gradient(90deg,color-mix(in srgb,var(--txt) 7%,transparent) 1px,transparent 1px) 0 0/34px 34px,{bg}",
        "pontos": f"radial-gradient(color-mix(in srgb,var(--txt) 16%,transparent) 1px,transparent 1.5px) 0 0/20px 20px,{bg}",
        "listras": f"repeating-linear-gradient(45deg,{bg} 0 16px,color-mix(in srgb,{a} 7%,{bg}) 16px 32px)",
        "duotone": f"linear-gradient({ang}deg,color-mix(in srgb,{a} 22%,{bg}) 0 50%,color-mix(in srgb,{b} 22%,{bg}) 50% 100%)",
    }[e["fundo"]]


SUP_CSS = {
    "vidro": "background:color-mix(in srgb,var(--sup) 16%,transparent);backdrop-filter:blur(16px) saturate(1.4);border:1px solid color-mix(in srgb,var(--txt) 22%,transparent)",
    "neon": "background:var(--sup);border:1px solid var(--accent);box-shadow:0 0 22px color-mix(in srgb,var(--accent) 45%,transparent),inset 0 0 12px color-mix(in srgb,var(--accent) 25%,transparent)",
    "neumorfico": "background:var(--bg);border:none;box-shadow:8px 8px 18px var(--sombra-escura),-8px -8px 18px var(--sombra-clara)",
    "plano": "background:var(--sup);border:none",
    "brutalista": "background:var(--sup);border:3px solid var(--txt);box-shadow:6px 6px 0 var(--accent)",
    "contorno": "background:transparent;border:1.5px solid var(--accent)",
    "elevado": "background:var(--sup);border:none;box-shadow:0 24px 50px -14px rgba(0,0,0,.4)",
    "gradborda": "background:linear-gradient(var(--sup),var(--sup)) padding-box,linear-gradient(135deg,var(--accent),var(--accent2)) border-box;border:2px solid transparent",
}

CAB_CSS = {
    "cheio": "background:var(--accent);color:var(--texto-accent)",
    "translucido": "background:color-mix(in srgb,var(--accent) 20%,transparent);color:var(--txt)",
    "sublinhado": "background:transparent;color:var(--txt);border-bottom:3px solid var(--accent)",
    "minusculo-caps": "background:transparent;color:var(--mudo);text-transform:uppercase;letter-spacing:.12em;font-size:.72rem;border-bottom:1px solid var(--mudo)",
    "gradiente": "background:linear-gradient(90deg,var(--accent),var(--accent2));color:var(--texto-accent)",
}

LIN_CSS = {
    "zebra": "tbody tr:nth-child(even){background:color-mix(in srgb,var(--accent) 7%,transparent)}",
    "divisoria": "td{border-bottom:1px solid color-mix(in srgb,var(--txt) 12%,transparent)}",
    "cartoes": "table{border-spacing:0 8px;border-collapse:separate}tbody tr{background:color-mix(in srgb,var(--sup) 70%,transparent)}td:first-child{border-radius:var(--raio) 0 0 var(--raio)}td:last-child{border-radius:0 var(--raio) var(--raio) 0}",
    "limpa": "",
}

DEC_CSS = {
    "nenhuma": "",
    "blobs": "body::before,body::after{content:'';position:fixed;width:42vmax;height:42vmax;border-radius:50%;filter:blur(90px);opacity:.35;z-index:-1}"
             "body::before{background:var(--accent);top:-15vmax;left:-10vmax}body::after{background:var(--accent2);bottom:-15vmax;right:-10vmax}",
    "brilho-topo": "body::before{content:'';position:fixed;inset:0 0 auto 0;height:40vh;background:radial-gradient(ellipse at 50% 0,color-mix(in srgb,var(--accent) 35%,transparent),transparent 70%);z-index:-1}",
    "grao": "body::after{content:'';position:fixed;inset:0;opacity:.07;pointer-events:none;background-image:url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence baseFrequency='.9'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E\")}",
}


def css(e):
    return f""":root{{--bg:{e['bg']};--sup:{e['sup']};--txt:{e['txt']};--mudo:{e['mudo']};--accent:{e['accent']};--accent2:{e['accent2']};
--accent3:{e['accent3']};--texto-accent:{e['texto_accent']};--raio:{e['raio']}px;--sombra-escura:{e['sombra_escura']};--sombra-clara:{e['sombra_clara']}}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;padding:clamp(16px,4vw,48px);font-family:{e['fonte_css']};color:var(--txt);background:{_fundo(e)};background-attachment:fixed}}
.card{{border-radius:var(--raio);padding:clamp(14px,2.5vw,28px);overflow-x:auto;margin-bottom:24px;{SUP_CSS[e['superficie']]}}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:.7rem 1rem;text-align:left}}
th{{{CAB_CSS[e['cabecalho']]}}}th:first-child{{border-top-left-radius:var(--raio)}}th:last-child{{border-top-right-radius:var(--raio)}}
{LIN_CSS[e['linhas']]}
{DEC_CSS[e['decoracao']]}"""


def link_fonte(e):
    return f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family={e["fonte"].replace(" ", "+")}:wght@400;600;700&display=swap">'
