"""Onde o OLAUbiratã guarda os dados do professor, e a configuração do programa.

Tudo que é do professor (biblioteca de PDFs, histórico de ações, quarentena, pastas vigiadas, Mini-GPT, config) fica em
    %APPDATA%\\OLAUbirata        (no Windows)
e NUNCA dentro da pasta do programa: atualizar, reinstalar ou trocar o OLAUbirata.exe não apaga nada daqui.
Nada neste arquivo apaga ou sobrescreve dados: a migração só COPIA do lugar antigo (os originais ficam onde estão).

Este módulo não importa nenhum outro do projeto (todos os outros é que importam este).
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

NOME = "OLAUbirata"
VERSAO_DADOS = 1

ARQ_BIBLIOTECA = "biblioteca.pkl"
ARQ_MINIGPT = "minigpt.pt"
ARQ_MONITOR = "monitor.json"
ARQ_LOG = "acoes.json"
ARQ_CONFIG = "config.json"
ARQ_MIGRACAO = "migracao.json"
PASTA_QUARENTENA = "quarentena"
# arquivos soltos que existiam ao lado do código (ou da pasta onde o servidor era aberto) e passam a viver na pasta de dados
ARQUIVOS_ANTIGOS = (ARQ_BIBLIOTECA, ARQ_MINIGPT, ARQ_MONITOR, ARQ_LOG)


def _base():
    env = os.environ.get("OLAUBIRATA_DADOS")  # para testes e instalações portáteis
    if env:
        return Path(env)
    if sys.platform == "win32" or os.environ.get("APPDATA"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / NOME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / NOME


PASTA = _base()


def caminho(nome):
    """Endereço de um arquivo dentro da pasta de dados (não cria nada)."""
    return PASTA / nome


def quarentena():
    return PASTA / PASTA_QUARENTENA


def pasta_programa():
    """Onde está o programa: a pasta do OLAUbirata.exe quando empacotado, senão a pasta do código."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


# ---------------------------------------------------------------- arquivos JSON (escrita sempre atômica)
def _ler_json(p):
    """(conteúdo, erro). Arquivo inexistente não é erro: (None, None)."""
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig")), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        return None, f"não consegui ler {Path(p).name}: {getattr(e, 'strerror', None) or e}"


def _gravar_json(p, obj, privado=False):
    p = Path(p)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    if privado and os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


# ---------------------------------------------------------------- configuração
CONFIG_PADRAO = {
    "versao": 1,
    "cerebro": {"url": "", "token": "", "hf_token": "", "autorizado": False, "timeout_s": 30, "tentativas": 2},
    # nunca = nada vai à nuvem além do pedido digitado; perguntar = conteúdo de arquivos só com autorização a cada envio
    "privacidade": {"enviar_conteudo": "perguntar"},
}


def _mesclar(base, extra):
    """base + extra (recursivo). Valor vazio ("" ou None) em `extra` conta como «não definido» e não apaga o da base."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _mesclar(out[k], v)
        elif v not in ("", None):
            out[k] = v
    return out


def _numero(v, lo, hi, inteiro=False):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi and (not inteiro or float(v).is_integer())
    return ok


def _validar_config(cfg, avisos):
    c = cfg["cerebro"]
    url = str(c.get("url") or "").strip().rstrip("/")
    seguro = url.startswith("https://") or url.startswith(("http://localhost", "http://127.0.0.1"))
    if url and not seguro:
        avisos.append("o endereço do cérebro precisa começar com https:// (o token não deve viajar sem criptografia); cérebro desligado")
        url = ""
    c["url"] = url
    c["token"] = str(c.get("token") or "").strip()
    c["hf_token"] = str(c.get("hf_token") or "").strip()
    if not isinstance(c.get("autorizado"), bool):
        avisos.append("cerebro.autorizado inválido; envio de pedidos desativado")
        c["autorizado"] = False
    if not _numero(c.get("timeout_s"), 1, 300):
        avisos.append("timeout_s inválido (use um número de 1 a 300); usando 30")
        c["timeout_s"] = CONFIG_PADRAO["cerebro"]["timeout_s"]
    if not _numero(c.get("tentativas"), 1, 5, inteiro=True):
        avisos.append("tentativas inválido (use um inteiro de 1 a 5); usando 2")
        c["tentativas"] = CONFIG_PADRAO["cerebro"]["tentativas"]
    c["tentativas"] = int(c["tentativas"])
    if cfg["privacidade"].get("enviar_conteudo") not in ("nunca", "perguntar"):
        avisos.append("privacidade.enviar_conteudo deve ser «nunca» ou «perguntar»; usando «nunca» (nada de conteúdo vai à nuvem)")
        cfg["privacidade"]["enviar_conteudo"] = "nunca"
    return cfg


def arquivos_config():
    """Onde o config.json é procurado, do mais forte para o mais fraco (valores vazios não sobrepõem os de baixo):
    1) pasta de dados do professor (%APPDATA%\\OLAUbirata) — o que ele mesmo mudou;
    2) pasta do programa — o padrão de quem distribui (endereço do cérebro); uma atualização pode trocá-lo sem tocar no (1)."""
    return [caminho(ARQ_CONFIG), pasta_programa() / ARQ_CONFIG]


def ler_config():
    """(config validada, [avisos]). Variáveis de ambiente OLAUBIRATA_CEREBRO_URL e OLAUBIRATA_TOKEN vencem os arquivos.
    Nunca levanta exceção e nunca altera arquivo: config ilegível vira aviso e valem os padrões."""
    avisos, cfg = [], json.loads(json.dumps(CONFIG_PADRAO))
    for arq in reversed(arquivos_config()):  # fraco primeiro, forte por cima
        obj, erro = _ler_json(arq)
        if erro:
            avisos.append(erro)
        elif isinstance(obj, dict):
            cfg = _mesclar(cfg, obj)
        elif obj is not None:
            avisos.append(f"{arq.name} deve conter um objeto JSON ({{...}})")
    env = {"url": os.environ.get("OLAUBIRATA_CEREBRO_URL"), "token": os.environ.get("OLAUBIRATA_TOKEN")}
    cfg["cerebro"] = _mesclar(cfg["cerebro"], env)
    return _validar_config(cfg, avisos), avisos


def config():
    return ler_config()[0]


def salvar_config(parcial):
    """Grava só o que o professor mudou em %APPDATA%\\OLAUbirata\\config.json (junta com o que já estava lá).
    Se o arquivo atual estiver corrompido, não sobrescreve: levanta ValueError para o usuário decidir."""
    alvo = caminho(ARQ_CONFIG)
    atual, erro = _ler_json(alvo)
    if erro or not isinstance(atual or {}, dict):
        raise ValueError(erro or "o config.json atual não é um objeto JSON; corrija ou apague o arquivo")
    novo = _mesclar(atual or {}, parcial)
    avisos = []
    _validar_config(_mesclar(json.loads(json.dumps(CONFIG_PADRAO)), novo), avisos)
    if avisos:
        raise ValueError("; ".join(avisos))
    PASTA.mkdir(parents=True, exist_ok=True)
    _gravar_json(alvo, novo, privado=True)
    return novo


# ---------------------------------------------------------------- migração (só copia; nunca apaga nem sobrescreve)
def _norm(p):
    return os.path.normcase(str(p))


def _reescrever(obj, antigo, novo):
    """Troca o prefixo `antigo` por `novo` em todo texto de um JSON (os caminhos guardados no histórico). (obj, quantos)."""
    a = _norm(antigo)
    if isinstance(obj, str):
        s = _norm(obj)
        if s == a or s.startswith(a + os.sep):
            return str(novo) + obj[len(str(antigo)):], 1
        return obj, 0
    if isinstance(obj, list):
        itens = [_reescrever(x, antigo, novo) for x in obj]
        return [i for i, _ in itens], sum(q for _, q in itens)
    if isinstance(obj, dict):
        itens = {k: _reescrever(v, antigo, novo) for k, v in obj.items()}
        return {k: v for k, (v, _) in itens.items()}, sum(q for _, q in itens.values())
    return obj, 0


def _copiar_arquivo(origem, destino):
    """Copia sem sobrescrever (destino não pode existir): vai para um .tmp e só então ganha o nome final."""
    tmp = destino.with_name(destino.name + ".copiando")
    shutil.copy2(origem, tmp)
    os.replace(tmp, destino)


def _origens_padrao():
    vistos, out = set(), []
    for p in (Path(__file__).resolve().parent, Path.cwd().resolve()):
        if _norm(p) not in vistos:
            vistos.add(_norm(p))
            out.append(p)
    return out


def migrar(origens=None):
    """Copia para a pasta de dados o que existia ao lado do código (versões anteriores). Idempotente.
    Regras: copia, não move (os originais ficam); nunca sobrescreve o que já está na pasta de dados; cada item é migrado
    uma vez só (se o professor apagar algo depois, não ressuscita); caminhos do histórico que apontavam para a quarentena
    antiga passam a apontar para a nova. Nunca levanta exceção: problemas vão em «falhas»."""
    destino = PASTA
    rel = {"destino": str(destino), "origens": [], "copiados": [], "preservados": [], "outras_copias": [], "falhas": [],
           "caminhos_reescritos": 0}
    marca_arq = caminho(ARQ_MIGRACAO)
    marca, erro = _ler_json(marca_arq)
    if erro or not isinstance(marca, dict):
        marca = {}
    feitos = marca.setdefault("itens", {})
    marca["versao_dados"] = VERSAO_DADOS
    antes = len(feitos)

    origens = [Path(o).resolve() for o in (origens if origens is not None else _origens_padrao())]
    origens = [o for o in origens if o.is_dir() and _norm(o) != _norm(destino) and not _norm(o).startswith(_norm(destino) + os.sep)]
    rel["origens"] = [str(o) for o in origens]
    quar_novo = quarentena()

    def mais_novo(nome):
        cands = [o / nome for o in origens if (o / nome).exists()]
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return cands

    # 1) quarentena primeiro: o histórico (acoes.json) aponta para os arquivos guardados nela
    if PASTA_QUARENTENA not in feitos:
        cands = [c for c in mais_novo(PASTA_QUARENTENA) if c.is_dir()]
        ok = True
        for pasta in cands:
            for orig in sorted(pasta.rglob("*")):
                rel_nome = orig.relative_to(pasta)
                dest = quar_novo / rel_nome
                try:
                    if orig.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    elif dest.exists():
                        rel["preservados"].append(f"{PASTA_QUARENTENA}/{rel_nome}")
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        _copiar_arquivo(orig, dest)
                        rel["copiados"].append(f"{PASTA_QUARENTENA}/{rel_nome}")
                except OSError as e:
                    ok = False
                    rel["falhas"].append({"item": f"{PASTA_QUARENTENA}/{rel_nome}", "erro": getattr(e, "strerror", None) or str(e)})
        if cands and ok:
            feitos[PASTA_QUARENTENA] = {"de": [str(c) for c in cands], "quando": time.strftime("%Y-%m-%d %H:%M:%S")}

    # 2) arquivos soltos
    for nome in ARQUIVOS_ANTIGOS:
        if nome in feitos:
            continue
        cands = mais_novo(nome)
        if not cands:
            continue
        dest = destino / nome
        if dest.exists():
            rel["preservados"].append(nome)  # já há um na pasta de dados: ele vence, o antigo fica onde está
            continue
        origem = cands[0]
        try:
            if nome == ARQ_LOG:
                texto = origem.read_bytes()
                try:
                    obj = json.loads(texto.decode("utf-8-sig"))
                except ValueError:
                    obj = None
                if obj is None:
                    _copiar_arquivo(origem, dest)  # não é JSON válido: copia igual, sem mexer
                else:
                    total = 0
                    for o in origens:
                        obj, q = _reescrever(obj, o / PASTA_QUARENTENA, quar_novo)
                        total += q
                    rel["caminhos_reescritos"] += total
                    _gravar_json(dest, obj)
                    os.utime(dest, (origem.stat().st_atime, origem.stat().st_mtime))
            else:
                _copiar_arquivo(origem, dest)
            rel["copiados"].append(nome)
            rel["outras_copias"] += [str(c) for c in cands[1:]]
            feitos[nome] = {"de": str(origem), "quando": time.strftime("%Y-%m-%d %H:%M:%S")}
        except OSError as e:
            rel["falhas"].append({"item": nome, "erro": getattr(e, "strerror", None) or str(e)})

    if len(feitos) != antes or not marca_arq.exists():
        try:
            _gravar_json(marca_arq, marca)
        except OSError as e:
            rel["falhas"].append({"item": ARQ_MIGRACAO, "erro": getattr(e, "strerror", None) or str(e)})
    return rel


def preparar(origens=None):
    """Chamar UMA vez, antes de qualquer outro módulo ler dados: cria a pasta de dados, confere que dá para gravar nela
    e migra o que existia antes. Devolve o relatório da migração. Levanta RuntimeError se não houver onde gravar."""
    try:
        PASTA.mkdir(parents=True, exist_ok=True)
        quarentena().mkdir(exist_ok=True)
        teste = PASTA / ".gravacao.tmp"
        teste.write_text("ok", encoding="utf-8")
        teste.unlink()
    except OSError as e:
        raise RuntimeError(f"não consegui gravar na pasta de dados «{PASTA}»: {getattr(e, 'strerror', None) or e}") from e
    return migrar(origens)
