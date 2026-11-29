"""Resolução e validação de caminhos (só LEITURA do sistema: nada aqui cria, move ou apaga).

- usuario()/perfil(): quem está na frente do PC. Nenhum nome de usuário fixo: vem do Windows (ou do sistema).
  Se o servidor foi reaberto como administrador por OUTRA conta (UAC), o perfil certo é o de quem abriu o Explorer,
  não o da conta elevada.
- pastas_conhecidas(): Downloads, Documentos, Área de Trabalho... onde o Windows realmente guarda (inclusive OneDrive).
- resolver(): texto do usuário -> caminho real (apelido, absoluto, ~, %VARIAVEL%, subpasta da pasta atual).
- validar(): confere existência, tipo e permissão de um caminho já resolvido.

Tudo devolve ResultadoCaminho (ok/codigo/erro) em vez de levantar exceção, e as consultas ao registro ficam em cache
por alguns segundos (consultar o registro e listar processos a cada pedido seria lento à toa).
"""
import getpass
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

WIN = sys.platform == "win32"
TTL_S = 30

ALIAS = {"downloads": ("downloads", "download", "baixados"), "documentos": ("documentos", "documents", "meus documentos"),
         "area de trabalho": ("area de trabalho", "desktop", "ambiente de trabalho"), "imagens": ("imagens", "pictures", "minhas imagens"),
         "videos": ("videos", "meus videos"), "musicas": ("musicas", "music", "minhas musicas")}
NOMES_REAIS = {"downloads": ["Downloads"], "documentos": ["Documents", "Documentos"], "area de trabalho": ["Desktop", "Área de Trabalho"],
               "imagens": ["Pictures", "Imagens"], "videos": ["Videos", "Vídeos"], "musicas": ["Music", "Músicas"]}
_REGISTRO = {"downloads": "{374DE290-123F-4565-9164-39C4925E467B}", "documentos": "Personal", "area de trabalho": "Desktop",
             "imagens": "My Pictures", "videos": "My Video", "musicas": "My Music"}
_SHELL = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def norm(s):
    """Minúsculas e sem acentos (para comparar nomes)."""
    return "".join(c for c in unicodedata.normalize("NFD", str(s)) if not unicodedata.combining(c)).lower().strip()


@dataclass
class ResultadoCaminho:
    ok: bool
    caminho: Path | None = None
    codigo: str | None = None  # nao_existe | nao_e_diretorio | sem_permissao | ambigua | invalido | vazio | erro_leitura
    erro: str | None = None
    opcoes: list = field(default_factory=list)  # candidatos quando o nome é ambíguo
    origem: str = ""  # absoluto | apelido | pasta_atual | pessoal
    existe: bool = True
    pode_escrever: bool = False
    protecao: str | None = None  # motivo pelo qual o assistente NÃO alteraria este lugar (ler continua permitido)

    def __bool__(self):
        return self.ok


def _falha(codigo, erro, caminho=None, **kw):
    return ResultadoCaminho(False, Path(caminho) if caminho else None, codigo, erro, **kw)


# ---------------------------------------------------------------- cache curto
_cache = {}


def _cacheado(chave, fn):
    t, v = _cache.get(chave, (0, None))
    if time.time() - t > TTL_S:
        v = fn()
        _cache[chave] = (time.time(), v)
    return v


def limpar_cache():
    _cache.clear()


# ---------------------------------------------------------------- usuário
def _perfil_interativo_win():
    """(perfil, sid) de quem está usando o PC, quando o processo roda elevado por OUTRA conta. None se for a mesma conta."""
    try:
        import psutil
        import winreg
        eu = (getpass.getuser() or "").lower()
        dono = next((p.info["username"] for p in psutil.process_iter(["name", "username"])
                     if (p.info["name"] or "").lower() == "explorer.exe" and p.info["username"]), None)
        nome = (dono or "").split("\\")[-1].lower()
        if not nome or nome == eu:
            return None
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList") as k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                sid = winreg.EnumKey(k, i)
                try:
                    with winreg.OpenKey(k, sid) as sk:
                        img = Path(os.path.expandvars(winreg.QueryValueEx(sk, "ProfileImagePath")[0]))
                except OSError:
                    continue
                if img.name.lower() == nome and img.is_dir():
                    return img, sid
    except Exception:
        pass
    return None


def _interativo():
    return _cacheado("interativo", _perfil_interativo_win) if WIN else None


def perfil():
    """Pasta pessoal de quem está usando o PC."""
    i = _interativo()
    return i[0] if i else Path.home()


def usuario():
    i = _interativo()
    p = perfil()
    return {"nome": p.name, "perfil": str(p), "conta_do_processo": getpass.getuser(), "elevado_por_outra_conta": bool(i)}


_SISTEMA = {"public", "default", "default user", "all users", "defaultuser0", "wsiaccount"}


def usuarios():
    """Nomes das contas que têm pasta de perfil em C:\\Users (sem as de sistema). Só leitura."""
    try:
        return sorted(p.name for p in perfil().parent.iterdir() if p.is_dir() and p.name.lower() not in _SISTEMA)
    except OSError:
        return []


def perfis_temporarios():
    """Quantas pastas «defaultuser*» (perfis temporários do Windows, não são contas de pessoas) há ao lado do perfil. Só leitura."""
    try:
        return sum(1 for p in perfil().parent.iterdir() if p.is_dir() and p.name.lower().startswith("defaultuser"))
    except OSError:
        return 0


def perfil_de(nome):
    """Pasta de perfil da conta `nome` (maiúsculas e acentos não importam). None se não existir."""
    alvo = norm(nome)
    return next((perfil().parent / u for u in usuarios() if norm(u) == alvo), None)


def _bases(h):
    """O perfil e as pastas OneDrive* dele."""
    try:
        return [h, *sorted(x for x in Path(h).glob("OneDrive*") if x.is_dir())]
    except OSError:
        return [h]


def pasta_do_perfil(base, chave):
    """Pasta conhecida («imagens», «documentos»...) dentro do perfil `base`, inclusive no OneDrive dele."""
    for b in _bases(base):
        for n in NOMES_REAIS.get(chave, []):
            if (Path(b) / n).is_dir():
                return Path(b) / n
    return Path(base) / NOMES_REAIS.get(chave, [chave])[0]


# ---------------------------------------------------------------- pastas conhecidas
def _expandir(v, home):
    return os.path.expandvars(re.sub(r"%USERPROFILE%", lambda _: str(home), v, flags=re.I))


def _pastas_windows():
    """Pastas reais do usuário (o Windows pode ter movido Documentos/Desktop para o OneDrive)."""
    import winreg
    i = _interativo()
    raiz, sub = (winreg.HKEY_USERS, f"{i[1]}\\{_SHELL}") if i else (winreg.HKEY_CURRENT_USER, _SHELL)
    out = {}
    try:
        with winreg.OpenKey(raiz, sub) as k:
            for chave, nome in _REGISTRO.items():
                try:
                    p = Path(_expandir(winreg.QueryValueEx(k, nome)[0], perfil()))
                    if p.is_dir():
                        out[chave] = p
                except OSError:
                    pass
    except OSError:
        pass
    return out


def _descobrir_pastas():
    h = perfil()
    out = _pastas_windows() if WIN else {}
    bases = _bases(h)
    for chave, nomes in NOMES_REAIS.items():
        for b in bases:
            for n in nomes:
                if chave not in out and (b / n).is_dir():
                    out[chave] = b / n
    return out


def pastas_conhecidas():
    return dict(_cacheado("pastas", _descobrir_pastas))


def apelido(nome):
    """Chave da pasta conhecida («downloads», «documentos»...) se `nome` for um apelido dela, senão None."""
    n = norm(nome)
    return next((k for k, nomes in ALIAS.items() if n in nomes), None)


# ---------------------------------------------------------------- validar (caminho já resolvido)
def validar(caminho, protetor=None, exigir_dir=True):
    """Confere se existe, se é do tipo certo e se dá para ler. `protetor(caminho)->motivo|None` diz se alterar seria recusado."""
    try:
        p = Path(caminho)
    except TypeError:
        return _falha("invalido", "endereço inválido")
    if not p.is_absolute():
        return _falha("invalido", f"«{caminho}» não é um endereço completo", p)
    try:
        if not p.exists():
            return _falha("nao_existe", f"«{p}» não existe (talvez tenha sido movida ou apagada)", p)
        e_dir = p.is_dir()
    except OSError as e:
        return _falha("erro_leitura", f"não consegui acessar «{p}»: {getattr(e, 'strerror', None) or e}", p)
    if exigir_dir and not e_dir:
        return _falha("nao_e_diretorio", f"«{p}» não é uma pasta", p)
    if e_dir:
        try:
            with os.scandir(p):
                pass
        except PermissionError:
            return _falha("sem_permissao", f"sem permissão para acessar «{p}»", p)
        except OSError as e:
            return _falha("erro_leitura", f"não consegui ler «{p}»: {getattr(e, 'strerror', None) or e}", p)
    prot = protetor(p) if protetor else None
    return ResultadoCaminho(True, p, pode_escrever=prot is None and os.access(p, os.W_OK), protecao=prot)


# ---------------------------------------------------------------- resolver (texto -> caminho)
def filho(base, nome):
    """base/nome, aceitando diferença de maiúsculas e acentos. None se não existir."""
    q = Path(base) / nome
    if q.exists():
        return q
    try:
        with os.scandir(base) as it:
            alvo = norm(nome)
            return next((Path(e.path) for e in it if norm(e.name) == alvo), None)
    except OSError:
        return None


def _descer(base, partes):
    for x in partes:
        base = filho(base, x)
        if base is None:
            return None
    return base


def _texto_limpo(ref):
    t = str(ref or "").strip().strip("\"'“”«»").strip()
    t = _expandir(t, perfil())
    if t.startswith("~"):
        t = str(perfil()) + t[1:]
    return t


def resolver(ref, atual=None, tipo="pasta", existir=True, base_relativa=None):
    """Texto do usuário -> ResultadoCaminho.
    tipo: «pasta» (precisa ser pasta) ou «qualquer» (arquivo ou pasta).  existir=False aceita um destino que ainda será criado
    (cai em base_relativa/atual).  `atual` é a pasta da conversa: nomes simples são procurados nela primeiro."""
    t = _texto_limpo(ref)
    if not t:
        return _falha("vazio", "não entendi qual pasta")
    nome_tipo = "a pasta" if tipo == "pasta" else "o item"
    origem = "pessoal"
    if Path(t).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith("\\\\"):
        base, origem = Path(t), "absoluto"
    else:
        partes = [x for x in re.split(r"[\\/]+", t) if x]
        conhecidas = pastas_conhecidas()
        chave = apelido(partes[0]) if partes else None
        achado = None
        if chave and chave in conhecidas:
            achado, origem = _descer(conhecidas[chave], partes[1:]) or conhecidas[chave].joinpath(*partes[1:]), "apelido"
        elif atual and (q := _descer(Path(atual), partes)):
            achado, origem = q, "pasta_atual"
        else:
            achados = {}
            for c in [perfil(), *conhecidas.values()]:
                if (q := _descer(c, partes)):
                    achados[str(q.resolve())] = q.resolve()
            if len(achados) > 1:
                return _falha("ambigua", f"há mais de uma pasta «{t}»: " + "; ".join(achados) + ". Diga o endereço completo", opcoes=list(achados.values()))
            if achados:
                achado = next(iter(achados.values()))
            elif not existir and (base_relativa or atual):
                achado = Path(base_relativa or atual) / t
            else:
                return _falha("nao_existe", f"não encontrei {nome_tipo} «{t}». Diga o endereço completo (ex.: C:\\Users\\...)")
        base = achado
    try:
        base = base.resolve()
    except OSError:
        return _falha("invalido", f"endereço inválido: {t}")
    if not existir:
        return ResultadoCaminho(True, base, origem=origem, existe=base.exists())
    r = validar(base, exigir_dir=tipo == "pasta")
    r.origem = origem
    return r
