"""Cartões gráficos do chat do computador. Tudo é calculado pelo código (nada inventado pelo LLM):
o servidor manda os cartões junto com a resposta e o index.html desenha."""
import io
import os
import re
import sys
from pathlib import Path

import psutil

import estilos
import organizador as org
import sistema

IMG = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
DOC = {".pdf", ".docx", ".txt", ".md", ".csv"}
ATALHOS = {"download": "Downloads", "documento": "Documents", "desktop": "Desktop", "área de trabalho": "Desktop",
           "imagens": "Pictures", "fotos": "Pictures"}


def _achar_pasta(msg):
    """Pasta citada na pergunta: caminho completo (C:\\...) ou atalho (downloads, documentos...)."""
    if m := re.search(r'[A-Za-z]:\\[^"<>|?*\n]*', msg):
        palavras = m.group().split(" ")
        for i in range(len(palavras), 0, -1):  # tira palavras do fim até sobrar uma pasta que existe
            p = Path(" ".join(palavras[:i]).rstrip(".,;"))
            if p.is_dir():
                return p
    for k, nome in ATALHOS.items():
        if k in msg.lower() and (p := Path.home() / nome).is_dir():
            return p


def _app(nome):
    i = sistema.inspecionar(nome)
    total = psutil.virtual_memory().total / 2 ** 20
    return {"tipo": "app", **{k: i.get(k) for k in ("app", "processos", "ram_mb", "cpu", "exe", "motivos", "conexoes", "verificacao", "aberto_por")},
            "ram_pct": round(100 * i["ram_mb"] / total, 1)}


def _pasta(p):
    a = org.analisar_pasta(str(p), 1, 5000)
    filhas = sorted(a["filhas"], key=lambda f:-f["tamanho"])[:8]
    return {"tipo": "pasta", "caminho": a["caminho"], "arquivos": a["arquivos"], "tamanho": a["tamanho"], "tipos": a["tipos"],
            "filhas": [{k: f[k] for k in ("nome", "caminho", "tamanho")} for f in filhas]}


def _arquivos(p):
    try:
        itens = sorted((e for e in os.scandir(p) if e.is_file()), key=lambda e:-e.stat().st_mtime)
        imgs = [e.path for e in itens if Path(e.name).suffix.lower() in IMG][:12]
        docs = [{"nome": e.name, "tamanho": e.stat().st_size, "previa": org._texto(Path(e.path), 160)}
                for e in itens if Path(e.name).suffix.lower() in DOC][:6]
    except OSError:
        return None
    return {"tipo": "arquivos", "caminho": str(p), "imagens": imgs, "docs": docs} if imgs or docs else None


def _resumo():
    m, d = psutil.virtual_memory(), psutil.disk_usage(os.path.abspath(os.sep))
    return {"tipo": "resumo", "cpu": psutil.cpu_percent(0.2), "ram": m.percent, "disco": d.percent,
            "apps": [{"app": a["app"], "ram_mb": round(a["ram_mb"])} for a in sistema.apps()[:6]]}


def _inicio():
    return {"tipo": "inicio", "itens": [{"nome": k, "comando": v[:120], "incomum": bool(sistema.INCOMUM.search(v))}
                                        for k, v in list(sistema._s["inicio"].items())[:15]]}


def montar(msg):
    """Escolhe os cartões que ajudam a entender a pergunta."""
    m, c = msg.lower(), []
    for a in sistema.apps():
        if len(a["app"]) > 3 and a["app"] in m and sum(x["tipo"] == "app" for x in c) < 2:
            try:
                c.append(_app(a["app"]))
            except (ValueError, psutil.Error):
                pass
    if re.search(r"inicia|ligam|startup|boot", m):
        c.append(_inicio())
    if pasta := _achar_pasta(msg):
        try:
            c += [_pasta(pasta)] + ([f] if (f := _arquivos(pasta)) else [])
        except ValueError:
            pass
    if not c or re.search(r"lent|mem[óo]ria|\bram\b|cpu|disco|espa[çc]o|pesa", m):
        c.insert(0, _resumo())
    return c


def texto(cartoes):
    """O que está nos cartões, em texto, para o LLM falar sobre eles."""
    l = ["O usuário vê, abaixo da sua resposta, cartões gráficos com estes dados; aponte para eles em vez de repetir os números."]
    for x in cartoes:
        if x["tipo"] == "pasta":
            l.append(f"Pasta {x['caminho']}: {x['arquivos']} arquivos, {x['tamanho'] / 2**20:.0f} MB; tipos: {x['tipos']}; maiores subpastas: "
                     +", ".join(f"{f['nome']} ({f['tamanho'] / 2**20:.0f} MB)" for f in x["filhas"][:5]))
        elif x["tipo"] == "arquivos":
            l.append("Imagens na pasta: " + ", ".join(Path(i).name for i in x["imagens"]) + ". Documentos: " + ", ".join(d["nome"] for d in x["docs"]))
    return "\n".join(l)


def miniatura(caminho, lado=260):
    p = Path(caminho)
    if p.suffix.lower() not in IMG or not p.is_file():
        raise ValueError("só imagens (jpg, png, gif, bmp, webp)")
    from PIL import Image
    im = Image.open(p)
    im.thumbnail((lado, lado))
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=80)
    return b.getvalue()


# ---------------------------------------------------------------- aparência do PC
_tema = {}


def _ler_tema():
    """Cores do papel de parede + modo claro/escuro do Windows, passadas pelo gerador de estilos."""
    if sys.platform != "win32":
        return None
    import winreg

    def reg(sub, nome):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                return winreg.QueryValueEx(k, nome)[0]
        except OSError:
            return None

    claro = reg(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "AppsUseLightTheme") != 0
    cores = []
    for img in (reg(r"Control Panel\Desktop", "WallPaper"), os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Themes\TranscodedWallpaper")):
        try:
            cores = estilos.paleta_da_imagem(open(img, "rb").read(), 3)
            break
        except (OSError, TypeError, ValueError):
            continue
    if not cores and (v := reg(r"Software\Microsoft\Windows\DWM", "AccentColor")):  # formato ABGR
        cores = ["#%02x%02x%02x" % (v & 255, v >> 8 & 255, v >> 16 & 255)]
    e = estilos.gerar_estilo(cores or ["#6366f1"], modo="claro" if claro else "escuro")
    return {k: e[k] for k in ("bg", "sup", "txt", "mudo", "accent", "accent2", "texto_accent", "raio")}


def tema():
    if "t" not in _tema:
        try:
            _tema["t"] = _ler_tema()
        except Exception:
            _tema["t"] = None
    return _tema["t"]
