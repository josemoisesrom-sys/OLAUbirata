"""Ferramentas novas do ABBA: arquivos, nomes, compactação, inteligência sobre arquivos, computador e programação.

Regras (as mesmas do resto do sistema):
- Aqui nada roda comando de terminal escrito por IA. São funções Python com limites fixos; ferramentas externas (7-Zip,
  PowerShell) só são chamadas com argumentos fixos, sem shell.
- Quem altera algo passa por um PLANO (a prévia) e só executa depois da confirmação. Nada é apagado de verdade:
  vai para a quarentena. Tudo que o assistente CRIA (cópias, zips, atalhos) pode ser desfeito.
- Alterações só valem em pastas autorizadas (acoes.protegido_escrita já confere isso).
- Os originais nunca são sobrescritos: nomes novos sempre vêm de _nome_livre.
"""
import ast
import difflib
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import psutil

import acoes
from acoes import _data, _extensoes_de, _info, _Limite, _msg, _norm, _percorrer

WIN = sys.platform == "win32"
NOVAS_LEITURAS = {"recentes", "temporarios", "pastas_vazias", "nomes_repetidos", "identificar", "assunto", "funcoes", "projetos_incompletos",
                  "agrupar", "versoes_antigas", "resumir_pdf", "imagens_semelhantes", "verificar_compactados", "quarentena", "espaco_disco",
                  "pastas_pesadas", "programas", "info_sistema", "processos", "config_arquivos", "estrutura_projeto", "dependencias",
                  "funcoes_nao_usadas", "erros_codigo", "bibliotecas", "comparar", "liberar_espaco", "abrir", "autorizadas"}
NOVAS_ALTERACOES = {"copiar", "apagar", "restaurar", "mesclar", "remover_pastas_vazias", "apagar_temporarios", "limpar_temp", "zip", "extrair",
                    "dividir", "atalho", "backup", "documentacao", "autorizar"}
MODOS_RENOMEAR = ("numerar", "padronizar", "limpar", "metadados")
PERIODOS = ("hoje", "ontem", "anteontem", "semana", "mes")
SUF_ARQUIVO_COMPACTADO = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}
EXT_TEMP = {".tmp", ".temp", ".bak", ".old", ".crdownload", ".part", ".partial", ".dmp", ".chk", ".swp", ".swo", ".orig"}
EXT_CONFIG = {".ini", ".cfg", ".conf", ".config", ".toml", ".yaml", ".yml", ".env", ".properties", ".editorconfig"}
NOMES_CONFIG = {"package.json", "tsconfig.json", "pyproject.toml", "requirements.txt", "dockerfile", "docker-compose.yml", "settings.json",
                "appsettings.json", "web.config", ".gitignore", "makefile", "setup.cfg", "tox.ini", ".env", "pom.xml", "build.gradle", "cargo.toml"}
EXCLUIR_BACKUP = {"node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".gradle"}
NAO_ABRIR = {".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".jar", ".scr", ".com", ".reg", ".dll",
             ".hta", ".docm", ".xlsm", ".pptm", ".lnk", ".url", ".pif", ".cpl", ".msc", ".py", ".pyw", ".sh", ".apk", ".dmg"}
PROGRAMAS_SEGUROS = {"bloco de notas": "notepad.exe", "notepad": "notepad.exe", "calculadora": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
                     "explorador de arquivos": "explorer.exe", "explorer": "explorer.exe", "gerenciador de tarefas": "taskmgr.exe"}
LIMITE_PARTES = 999
MAX_EXTRAIR = 20 * 2 ** 30  # bytes descompactados de uma vez


# ------------------------------------------------------------------ utilidades
def _b(n):
    n = n or 0
    return f"{n / 2 ** 30:.1f} GB" if n >= 2 ** 30 else f"{n / 2 ** 20:.1f} MB" if n >= 2 ** 20 else f"{n / 2 ** 10:.0f} KB"


def _raizes(p):
    """(pastas, padrao): as pastas do pedido, ou a pasta pessoal quando o usuário não disse."""
    if p.get("pastas"):
        return [acoes.resolver_pasta(x) for x in p["pastas"]], False
    return acoes.pastas_padrao(), True


def _pasta_unica(p, rotulo="a pasta"):
    ref = p.get("origem") or (p["pastas"][0] if p.get("pastas") else None)
    if not ref:
        raise ValueError(f"diga {rotulo} (ex.: Documentos/meu_projeto ou um caminho completo)")
    return acoes.resolver_pasta(ref)


def _item(p, base=None):
    return acoes.resolver_item(p, base)


def _linha(titulo, detalhe="", caminho=None):
    d = {"titulo": str(titulo), "detalhe": str(detalhe)}
    if caminho:
        d["caminho"] = str(caminho)
    return d


def _du(pasta, nivel, prof, tot, fim, estado):
    """Tamanho de uma pasta (soma recursiva, sem seguir links). Guarda o tamanho das pastas até `prof` níveis."""
    total = 0
    try:
        with os.scandir(pasta) as it:
            entradas = list(it)
    except OSError:
        return 0
    for e in entradas:
        if time.time() > fim:
            estado["incompleto"] = True
            break
        try:
            if e.is_symlink():
                continue
            st = e.stat(follow_symlinks=False)
            if acoes._e_reparse(st):
                continue
            if e.is_dir(follow_symlinks=False):
                if acoes._protegido_leitura(e.path):
                    continue
                total += _du(e.path, nivel + 1, prof, tot, fim, estado)
            else:
                total += st.st_size
        except OSError:
            continue
    if nivel <= prof:
        tot[str(pasta)] = total
    return total


def tamanho_pasta(pasta, segundos=6):
    tot, estado = {}, {"incompleto": False}
    n = _du(pasta, 0, 0, tot, time.time() + segundos, estado)
    return n, estado["incompleto"]


def _agora_arquivo(st):
    """Quando o arquivo 'chegou' ao PC: o maior entre a criação e a modificação (um download novo tem criação recente)."""
    return max(st.st_mtime, getattr(st, "st_birthtime", None) or st.st_ctime)


# ------------------------------------------------------------------ 33-40: computador
def espaco_disco():
    linhas, livre_total = [], 0
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in (part.opts or "") or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        if u.total < 512 * 2 ** 20:
            continue
        livre_total += u.free
        aviso = "  ⚠ quase cheio" if u.percent >= 90 else ""
        linhas.append(_linha(part.mountpoint, f"{_b(u.free)} livres de {_b(u.total)} ({u.percent:.0f}% em uso){aviso}", part.mountpoint))
    return {"linhas": linhas, "total": len(linhas), "livre_total": livre_total}


def pastas_pesadas(raizes, prof=2, top=15, segundos=35):
    tot, estado, fim = {}, {"incompleto": False}, time.time() + segundos
    raiz_total = {}
    for r in raizes:
        raiz_total[str(r)] = _du(r, 0, prof, tot, fim, estado)
    linhas_t = [(t, c) for c, t in tot.items() if c not in raiz_total]
    linhas_t.sort(key=lambda x:-x[0])
    base = raizes[0] if len(raizes) == 1 else None
    linhas = [_linha(os.path.relpath(c, base) if base else c, _b(t), c) for t, c in linhas_t[:top]]
    resumo_raizes = "; ".join(f"{r}: {_b(t)}" for r, t in raiz_total.items())
    return {"linhas": linhas, "total": len(linhas_t), "incompleto": estado["incompleto"], "texto": f"Tamanho total examinado — {resumo_raizes}"}


def programas_instalados():
    nomes = {}
    if WIN:
        import winreg
        chaves = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_64KEY),
                  (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_32KEY),
                  (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", 0)]
        for hive, sub, vista in chaves:
            try:
                with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | vista) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as ks:

                                def val(n):
                                    try:
                                        return winreg.QueryValueEx(ks, n)[0]
                                    except OSError:
                                        return None

                                nome = val("DisplayName")
                                if not nome or val("SystemComponent") == 1 or val("ParentKeyName"):
                                    continue
                                kb = val("EstimatedSize")
                                nomes.setdefault(str(nome).strip(), (val("DisplayVersion") or "", val("Publisher") or "", (int(kb) * 1024) if isinstance(kb, int) else 0))
                        except OSError:
                            continue
            except OSError:
                continue
    else:  # fora do Windows (útil só para testes): lista os pacotes do dpkg
        try:
            out = subprocess.run(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${Maintainer}\t${Installed-Size}\n"], capture_output=True, text=True, timeout=20).stdout
            for linha in out.splitlines():
                nome, ver, mant, kb = (linha.split("\t") + ["", "", "", "0"])[:4]
                nomes.setdefault(nome, (ver, mant, int(kb or 0) * 1024))
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    linhas = [_linha(n, " · ".join(x for x in (f"versão {v}" if v else "", pub, _b(tam) if tam else "") if x))
              for n, (v, pub, tam) in sorted(nomes.items(), key=lambda kv: kv[0].lower())]
    return {"linhas": linhas, "total": len(linhas)}


def info_sistema():
    vm, boot = psutil.virtual_memory(), datetime.fromtimestamp(psutil.boot_time())
    up = datetime.now() - boot
    linhas = [_linha("Sistema", f"{platform.system()} {platform.release()} ({platform.version()[:60]})"),
              _linha("Arquitetura", platform.machine()),
              _linha("Processador", f"{platform.processor() or 'não informado'} · {psutil.cpu_count(logical=False) or '?'} núcleos físicos / {psutil.cpu_count()} lógicos"),
              _linha("Memória RAM", f"{_b(vm.used)} em uso de {_b(vm.total)} ({vm.percent:.0f}%)"),
              _linha("Uso do processador agora", f"{psutil.cpu_percent(interval=0.4):.0f}%"),
              _linha("Ligado há", f"{up.days} dia(s) e {up.seconds // 3600} h (desde {boot:%d/%m %H:%M})"),
              _linha("Nome do computador", platform.node()),
              _linha("Python do ABBA", platform.python_version())]
    try:
        bat = psutil.sensors_battery()
        if bat:
            linhas.append(_linha("Bateria", f"{bat.percent:.0f}% ({'carregando' if bat.power_plugged else 'na bateria'})"))
    except (AttributeError, OSError):
        pass
    return {"linhas": linhas, "total": len(linhas)}


def processos(n=15):
    procs = []
    for pr in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            pr.cpu_percent(None)
            procs.append(pr)
        except psutil.Error:
            pass
    time.sleep(0.5)
    grupos, nc = {}, psutil.cpu_count() or 1
    for pr in procs:
        try:
            nome = pr.info["name"] or "?"
            ram = pr.info["memory_info"].rss if pr.info["memory_info"] else 0
            cpu = pr.cpu_percent(None) / nc
        except psutil.Error:
            continue
        g = grupos.setdefault(nome.lower(), {"nome": nome, "ram": 0, "cpu": 0.0, "n": 0})
        g["ram"] += ram
        g["cpu"] += cpu
        g["n"] += 1
    top = sorted(grupos.values(), key=lambda g:-g["ram"])[:n]
    linhas = [_linha(g["nome"], f"{_b(g['ram'])} · CPU {g['cpu']:.1f}% · {g['n']} processo(s)") for g in top]
    vm = psutil.virtual_memory()
    return {"linhas": linhas, "total": len(grupos), "texto": f"Memória: {vm.percent:.0f}% em uso ({_b(vm.used)} de {_b(vm.total)}) · {len(procs)} processos"}


# ------------------------------------------------------------------ 8-10, 5, 16, 24-25, 28-32: arquivos (só leitura)
def _intervalo(periodo, dias):
    agora = datetime.now()
    meia = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    if periodo == "hoje":
        return meia.timestamp(), None, "hoje"
    if periodo == "ontem":
        return (meia - timedelta(days=1)).timestamp(), meia.timestamp(), "ontem"
    if periodo == "anteontem":
        return (meia - timedelta(days=2)).timestamp(), (meia - timedelta(days=1)).timestamp(), "anteontem"
    d = 7 if periodo == "semana" else 30 if periodo == "mes" else (dias or 7)
    return (agora - timedelta(days=d)).timestamp(), None, f"nos últimos {d} dia(s)"


def recentes(raizes, periodo=None, dias=None, extensoes=None, categoria=None, nome=None, padrao=False, limite=200):
    ini, fim, rotulo = _intervalo(periodo, dias)
    exts, lim, achados, total = _extensoes_de(extensoes, categoria), _Limite(), [], 0
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao):
            t = _agora_arquivo(st)
            if t < ini or (fim and t >= fim):
                continue
            if (exts and os.path.splitext(e.name)[1].lower() not in exts) or not acoes._casa_nome(e.name, nome):
                continue
            total += 1
            if len(achados) < 5000:
                achados.append((t, _info(e.path, st, adicionado=_data(t))))
    achados.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in achados[:limite]], "total": total, "periodo": rotulo, "examinados": lim.n, "incompleto": lim.incompleto}


def _e_temp(nome):
    n = nome.lower()
    return os.path.splitext(n)[1] in EXT_TEMP or n.startswith("~$") or n.endswith("~") or n == "thumbs.db"


def _achar_temporarios(raizes, padrao):
    lim, achados = _Limite(), []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao, pular_projetos=True):
            if _e_temp(e.name):
                achados.append((e.path, st))
    return achados, lim


def temporarios(raizes, padrao=False, limite=200):
    achados, lim = _achar_temporarios(raizes, padrao)
    achados.sort(key=lambda x:-x[1].st_size)
    soma = sum(st.st_size for _, st in achados)
    linhas = []
    try:
        sis = acoes.tamanho_temp(2)
        if sis:
            linhas.append(_linha("Temporários do Windows (mais de 2 dias)", f"{_b(sis)} — diga «limpe os temporários do Windows» para apagá-los"))
    except Exception:
        pass
    return {"itens": [_info(p, st) for p, st in achados[:limite]], "linhas": linhas, "total": len(achados), "tamanho_total": soma,
            "examinados": lim.n, "incompleto": lim.incompleto}


def _vazias(pasta, nivel, prof, lim, achadas):
    try:
        entradas = list(os.scandir(pasta))
    except OSError:
        return False
    if nivel > 0 and acoes._marcador_projeto(entradas):
        return False  # dentro de um projeto, pastas vazias podem ser de propósito
    lim.n += 1
    vazia = True
    for e in entradas:
        try:
            if e.is_symlink():
                vazia = False
                continue
            st = e.stat(follow_symlinks=False)
            if acoes._e_reparse(st) or not e.is_dir(follow_symlinks=False):
                vazia = False
                continue
            if e.name.lower() in acoes.PASTAS_IGNORADAS or acoes._protegido_leitura(e.path) or nivel >= prof or lim.estourou():
                vazia = False
                continue
            if not _vazias(e.path, nivel + 1, prof, lim, achadas):
                vazia = False
        except OSError:
            vazia = False
    if vazia and nivel > 0:
        achadas.append(str(pasta))  # filhas entram antes das mães: dá para remover nessa ordem
    return vazia


def achar_pastas_vazias(raizes, prof=10):
    lim, achadas = _Limite(), []
    for r in raizes:
        _vazias(r, 0, prof, lim, achadas)
    return achadas, lim


def pastas_vazias(raizes):
    achadas, lim = achar_pastas_vazias(raizes)
    return {"linhas": [_linha(os.path.basename(a) or a, a, a) for a in achadas[:300]], "total": len(achadas), "examinados": lim.n, "incompleto": lim.incompleto}


def nomes_repetidos(raizes, extensoes=None, categoria=None, padrao=False):
    exts, lim, por_nome = _extensoes_de(extensoes, categoria), _Limite(), {}
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao):
            if exts and os.path.splitext(e.name)[1].lower() not in exts:
                continue
            por_nome.setdefault(e.name.lower(), []).append(_info(e.path, st))
    grupos = [{"titulo": f"«{v[0]['nome']}» aparece {len(v)} vezes", "tamanho": None, "arquivos": sorted(v, key=lambda a: a["caminho"])}
              for v in por_nome.values() if len(v) > 1]
    grupos.sort(key=lambda g:-len(g["arquivos"]))
    return {"grupos": grupos[:200], "total_grupos": len(grupos), "examinados": lim.n, "incompleto": lim.incompleto}


def config_arquivos(raizes, padrao=False, limite=200):
    lim, achados = _Limite(), []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 6, lim, padrao):
            n = e.name.lower()
            if n in NOMES_CONFIG or os.path.splitext(n)[1] in EXT_CONFIG:
                achados.append((st.st_mtime, _info(e.path, st)))
    achados.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in achados[:limite]], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto}


# ---- 24: identificar pelo conteúdo (primeiros bytes), não pela extensão
_ASSINATURAS = [(b"%PDF", "PDF", {".pdf"}), (b"\x89PNG", "imagem PNG", {".png"}), (b"\xff\xd8\xff", "imagem JPEG", {".jpg", ".jpeg", ".jpe"}),
                (b"GIF8", "imagem GIF", {".gif"}), (b"BM", "imagem BMP", {".bmp"}), (b"Rar!", "compactado RAR", {".rar"}),
                (b"7z\xbc\xaf", "compactado 7Z", {".7z"}), (b"\x1f\x8b", "compactado GZIP", {".gz", ".tgz"}), (b"MZ", "programa/executável do Windows", {".exe", ".dll", ".scr", ".sys", ".msi"}),
                (b"SQLite format 3", "banco SQLite", {".db", ".sqlite", ".sqlite3"}), (b"\xd0\xcf\x11\xe0", "documento antigo do Office", {".doc", ".xls", ".ppt", ".msi"}),
                (b"ID3", "áudio MP3", {".mp3"}), (b"OggS", "áudio/vídeo OGG", {".ogg", ".opus", ".ogv"}), (b"fLaC", "áudio FLAC", {".flac"}),
                (b"\x7fELF", "programa Linux", {"", ".so", ".bin"})]
_ZIP_FAMILIA = {".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".jar", ".apk", ".epub", ".docm", ".xlsm", ".pptm", ".whl", ".xpi", ".aar"}


def detectar(caminho):
    """(rótulo do conteúdo real, extensões que combinam com ele) ou (None, None) se não reconheço."""
    try:
        with open(caminho, "rb") as f:
            ini = f.read(4096)
    except OSError:
        return None, None
    if ini[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(caminho) as z:
                nomes = z.namelist()[:300]
            if any(n.startswith("word/") for n in nomes):
                return "documento Word (.docx)", {".docx", ".docm"}
            if any(n.startswith("xl/") for n in nomes):
                return "planilha Excel (.xlsx)", {".xlsx", ".xlsm"}
            if any(n.startswith("ppt/") for n in nomes):
                return "apresentação PowerPoint (.pptx)", {".pptx", ".pptm"}
            if "AndroidManifest.xml" in nomes:
                return "aplicativo Android", {".apk"}
            if "META-INF/MANIFEST.MF" in nomes:
                return "pacote Java", {".jar", ".war"}
            return "compactado ZIP", _ZIP_FAMILIA
        except (zipfile.BadZipFile, OSError):
            return "ZIP danificado", _ZIP_FAMILIA
    if ini[:4] == b"RIFF" and ini[8:12] == b"WEBP":
        return "imagem WebP", {".webp"}
    if ini[:4] == b"RIFF" and ini[8:12] == b"WAVE":
        return "áudio WAV", {".wav"}
    if ini[4:8] == b"ftyp":
        return "vídeo/áudio MP4", {".mp4", ".m4a", ".m4v", ".mov", ".3gp", ".heic"}
    if ini[:4] == b"\x1aE\xdf\xa3":
        return "vídeo Matroska/WebM", {".mkv", ".webm"}
    for sig, rot, exts in _ASSINATURAS:
        if ini.startswith(sig):
            return rot, exts
    if ini[:2] == b"\xff\xfb" or ini[:2] == b"\xff\xf3":
        return "áudio MP3", {".mp3"}
    if ini and b"\x00" not in ini:
        try:
            ini.decode("utf-8")
            texto = ini.lstrip()[:1]
            rot = "HTML" if ini.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")) else "JSON" if texto in (b"{", b"[") and caminho.lower().endswith(".json") else "texto"
            return rot, None  # None = texto: qualquer extensão de texto combina
        except UnicodeDecodeError:
            return "texto", None
    return None, None


def _combina(suf, rot, exts):
    if exts is None:
        return suf in acoes.EXT_TEXTO or suf in (".html", ".htm", ".json", ".xml", ".svg", ".yml", ".yaml", ".sql", ".srt", ".ini", ".log", "")
    return suf in exts


def identificar(raizes=None, arquivo=None, padrao=False, limite=200):
    if arquivo:
        rot, exts = detectar(str(arquivo))
        suf = os.path.splitext(str(arquivo))[1].lower()
        det = rot or "tipo não reconhecido"
        ok = "" if rot is None or _combina(suf, rot, exts) else f" — mas a extensão é {suf or '(nenhuma)'}: não combina"
        return {"linhas": [_linha(os.path.basename(str(arquivo)), f"parece ser {det}{ok}", str(arquivo))], "total": 1}
    lim, achados = _Limite(), []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 6, lim, padrao):
            if st.st_size == 0 or lim.n > 20000:
                continue
            suf = os.path.splitext(e.name)[1].lower()
            rot, exts = detectar(e.path)
            if rot and not _combina(suf, rot, exts) and rot not in ("texto",):
                achados.append(_info(e.path, st, tipo=f"parece {rot}" + (f", extensão {suf}" if suf else ", sem extensão")))
    return {"itens": achados[:limite], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto}


# ---- 25: documentos sobre um assunto (nome + conteúdo, com nota de relevância)
_STOP = set("de da do das dos e a o as os um uma uns umas para por com sem em no na nos nas ao aos que sobre acerca tema assunto the of and to in".split())


def buscar_assunto(raizes, assunto, extensoes=None, categoria=None, padrao=False, limite=100):
    termos = [t for t in re.split(r"\W+", _norm(assunto)) if t and t not in _STOP and len(t) > 1]
    if not termos:
        raise ValueError("diga o assunto (ex.: «documentos sobre orçamento»)")
    exts = _extensoes_de(extensoes, categoria) or (acoes.CATEGORIAS["Documentos"] | acoes.CATEGORIAS["Planilhas"] | acoes.CATEGORIAS["Apresentações"])
    lim, achados = _Limite(40), []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao, pular_projetos=True):
            suf = os.path.splitext(e.name)[1].lower()
            if suf not in exts or st.st_size > 60 * 2 ** 20:
                continue
            nome_n, nota, trecho = _norm(e.name), 0, None
            nota += 8 * sum(1 for t in termos if t in nome_n)
            texto = acoes._ler_texto(e.path, suf, st.st_size, 25)
            if texto:
                tn = _norm(texto)
                for t in termos:
                    c = tn.count(t)
                    nota += min(c, 15)
                if any(t in tn for t in termos):
                    trecho = acoes._trecho(texto, next(t for t in termos if t in tn))
            if nota > 0:
                achados.append((nota, _info(e.path, st, relevancia=nota, **({"trecho": trecho} if trecho else {}))))
    achados.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in achados[:limite]], "total": len(achados), "termos": termos, "examinados": lim.n, "incompleto": lim.incompleto}


# ---- 29, 28: versões antigas e agrupamento por projeto (pelos nomes)
_MARC_VERSAO = re.compile(r"(?:^|[\s_\-.(\[])(?:v|ver|versao|rev|r)\s*\d+(?:[.\-]\d+)*|\(\d+\)|\b(?:final|finalissimo|copia|copy|old|antigo|antiga|novo|nova|atual|backup|bkp|rascunho|draft)\b|\d{4}[-_.]\d{2}[-_.]\d{2}|\d{2}[-_.]\d{2}[-_.]\d{4}")


def _base_nome(nome):
    stem = _norm(os.path.splitext(nome)[0])
    stem = _MARC_VERSAO.sub(" ", stem)
    stem = re.sub(r"[^a-z0-9]+", " ", stem)
    return " ".join(stem.split())


def versoes_antigas(raizes, extensoes=None, categoria=None, padrao=False):
    exts = _extensoes_de(extensoes, categoria) or (acoes.CATEGORIAS["Documentos"] | acoes.CATEGORIAS["Planilhas"] | acoes.CATEGORIAS["Apresentações"])
    lim, grupos = _Limite(), {}
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao, pular_projetos=True):
            suf = os.path.splitext(e.name)[1].lower()
            base = _base_nome(e.name)
            if suf in exts and len(base) >= 3:
                grupos.setdefault((base, suf), []).append((st.st_mtime, e.path, st))
    saida = []
    for (base, suf), lista in grupos.items():
        if len(lista) < 2:
            continue
        lista.sort(key=lambda x:-x[0])
        arqs = [_info(p, st, tipo="mais recente (provável versão atual)" if i == 0 else "provável versão antiga") for i, (_, p, st) in enumerate(lista)]
        saida.append({"titulo": f"«{base}» ({suf}): {len(lista)} versões", "tamanho": None, "arquivos": arqs})
    saida.sort(key=lambda g:-len(g["arquivos"]))
    return {"grupos": saida[:200], "total_grupos": len(saida), "examinados": lim.n, "incompleto": lim.incompleto}


def agrupar(raizes, padrao=False):
    """Arquivos do mesmo projeto/assunto: nomes que começam igual (ex.: relatorio_fisica_v1, relatorio_fisica_final, fisica-grafico)."""
    lim, por_chave = _Limite(), {}
    for raiz in raizes:
        for e, st in _percorrer(raiz, 3, lim, padrao, pular_projetos=True):
            toks = [t for t in _base_nome(e.name).split() if len(t) >= 3 and not t.isdigit() and t not in acoes._PARADAS]
            if toks:
                por_chave.setdefault(" ".join(toks[:2]) if len(toks) > 1 else toks[0], []).append(_info(e.path, st))
    grupos = [{"titulo": f"Grupo «{k}» ({len(v)} arquivos)", "tamanho": None, "arquivos": v[:40]} for k, v in por_chave.items() if len(v) >= 2]
    grupos.sort(key=lambda g:-len(g["arquivos"]))
    proj = acoes.achar_projetos(raizes, padrao=padrao)
    linhas = [_linha(f"Projeto de código: {i['nome']}", f"{i['tipo']} · {i['pasta']}", i["caminho"]) for i in proj["itens"][:30]]
    return {"grupos": grupos[:100], "linhas": linhas, "total_grupos": len(grupos), "examinados": lim.n, "incompleto": lim.incompleto}


# ---- 32: imagens parecidas (hash perceptual dHash, só com Pillow)
def _dhash(caminho):
    from PIL import Image
    with Image.open(caminho) as im:
        try:
            im.draft("L", (64, 64))
        except Exception:
            pass
        px = im.convert("L").resize((9, 8)).tobytes()
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (px[y * 9 + x] > px[y * 9 + x + 1])
    return bits


def imagens_semelhantes(raizes, padrao=False, distancia=6, maximo=3000):
    try:
        import PIL  # noqa: F401
    except ImportError:
        raise ValueError("para comparar imagens preciso da biblioteca gratuita Pillow: rode  pip install pillow  e peça de novo")
    exts, lim, fim, imgs = acoes.CATEGORIAS["Imagens"] - {".svg", ".psd", ".raw", ".heic"}, _Limite(45), time.time() + 45, []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao):
            if os.path.splitext(e.name)[1].lower() in exts and 0 < st.st_size < 40 * 2 ** 20:
                try:
                    imgs.append((_dhash(e.path), _info(e.path, st)))
                except Exception:
                    continue
                if len(imgs) >= maximo or time.time() > fim:
                    lim.incompleto = True
                    break
        if lim.incompleto:
            break
    pai = list(range(len(imgs)))

    def raiz_de(i):
        while pai[i] != i:
            pai[i] = pai[pai[i]]
            i = pai[i]
        return i

    for i in range(len(imgs)):
        for j in range(i + 1, len(imgs)):
            if bin(imgs[i][0] ^ imgs[j][0]).count("1") <= distancia:
                pai[raiz_de(j)] = raiz_de(i)
    cl = {}
    for i in range(len(imgs)):
        cl.setdefault(raiz_de(i), []).append(imgs[i][1])
    grupos = [{"titulo": f"{len(v)} imagens parecidas", "tamanho": None, "arquivos": v} for v in cl.values() if len(v) > 1]
    grupos.sort(key=lambda g:-len(g["arquivos"]))
    return {"grupos": grupos[:100], "total_grupos": len(grupos), "examinados": len(imgs), "incompleto": lim.incompleto}


# ---- 31: resumo de PDF (extrativo, sem IA e sem internet)
_STOP_RESUMO = _STOP | set("é são foi ser ter tem há mais muito como mas se já também ainda isso este esta estes estas esse essa seu sua seus suas pelo pela entre sobre quando onde porque pois ou nos nas foram será pode podem is are was be as it that this for on with by from at".split())


def resumir_texto(texto, n_frases=6):
    texto = re.sub(r"\s+", " ", texto)
    frases = [f.strip() for f in re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9])", texto) if 40 <= len(f.strip()) <= 400]
    if len(frases) <= n_frases:
        return frases, []
    palavras = [w for w in re.findall(r"[a-záéíóúâêôãõç]{4,}", texto.lower()) if w not in _STOP_RESUMO]
    freq = Counter(palavras)
    top = [w for w, _ in freq.most_common(8)]
    pontos = []
    for i, f in enumerate(frases):
        ws = [w for w in re.findall(r"[a-záéíóúâêôãõç]{4,}", f.lower()) if w not in _STOP_RESUMO]
        if len(ws) >= 5:
            pontos.append((sum(freq[w] for w in ws) / (len(ws) ** 0.8), i))
    melhores = sorted(sorted(pontos, reverse=True)[:n_frases], key=lambda x: x[1])
    return [frases[i] for _, i in melhores], top


def resumir_pdf(arquivo):
    p = Path(arquivo)
    if p.suffix.lower() != ".pdf" or not p.is_file():
        raise ValueError("diga qual PDF resumir (nome ou endereço)")
    if p.stat().st_size > 80 * 2 ** 20:
        raise ValueError("o PDF é grande demais para eu resumir aqui (mais de 80 MB)")
    try:
        from pypdf import PdfReader
        leitor = PdfReader(str(p))
        paginas = len(leitor.pages)
        texto = "\n".join((pg.extract_text() or "") for pg in leitor.pages[:80])
        titulo = (leitor.metadata.title if leitor.metadata else None) or p.stem
    except ImportError:
        raise ValueError("para ler PDF preciso da biblioteca gratuita pypdf: rode  pip install pypdf")
    except Exception as e:
        raise ValueError(f"não consegui abrir o PDF ({type(e).__name__}); pode estar protegido ou danificado")
    if len(texto.strip()) < 200:
        raise ValueError("esse PDF quase não tem texto selecionável (talvez seja imagem escaneada); eu não faço OCR")
    frases, chaves = resumir_texto(texto)
    linhas = [_linha("Título", titulo, str(p)), _linha("Páginas", f"{paginas}" + (" (li as 80 primeiras)" if paginas > 80 else "")),
              _linha("Palavras-chave", ", ".join(chaves) or "—")]
    return {"linhas": linhas, "texto": "Resumo (frases mais importantes do texto):\n\n" + "\n\n".join("• " + f for f in frases), "total": 1}


# ---- 23: verificar compactados
def _ferramenta_7z():
    for n in ("7z", "7za", "7zr", "7zz"):
        if (x := shutil.which(n)):
            return x
    if WIN:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if base and (Path(base) / "7-Zip" / "7z.exe").is_file():
                return str(Path(base) / "7-Zip" / "7z.exe")
    return None


def _ferramenta_unrar():
    return shutil.which("unrar") or shutil.which("unrar-free")


def _ferramenta_bsdtar():
    t = shutil.which("bsdtar") or (shutil.which("tar") if WIN else None)  # o tar do Windows 10+ é bsdtar e lê 7z/rar
    return t


def testar_compactado(caminho, tamanho_max=4 * 2 ** 30):
    """(ok, texto): True íntegro, False danificado, None não deu para verificar."""
    p = Path(caminho)
    suf = p.suffix.lower()
    try:
        if p.stat().st_size > tamanho_max:
            return None, "grande demais para verificar aqui"
        if suf == ".zip":
            with zipfile.ZipFile(p) as z:
                ruim = z.testzip()
                return (ruim is None), (f"íntegro ({len(z.namelist())} itens)" if ruim is None else f"danificado: «{ruim}» está corrompido")
        if suf in (".tar", ".gz", ".tgz", ".bz2", ".xz"):
            with tarfile.open(p) as t:
                n = 0
                for m in t:
                    n += 1
                    if m.isfile():
                        f = t.extractfile(m)
                        while f and f.read(1 << 20):
                            pass
            return True, f"íntegro ({n} itens)"
        if suf in (".7z", ".rar"):
            ex = _ferramenta_7z() or (_ferramenta_unrar() if suf == ".rar" else None)
            if not ex:
                return None, "preciso do 7-Zip (gratuito) para verificar esse tipo"
            args = [ex, "t", "-y", str(p)] if "unrar" not in os.path.basename(ex).lower() else [ex, "t", "-y", str(p)]
            r = subprocess.run(args, capture_output=True, text=True, timeout=300)
            return (r.returncode == 0), ("íntegro" if r.returncode == 0 else "danificado ou protegido por senha")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError, subprocess.SubprocessError) as e:
        return False, f"danificado: {type(e).__name__}"
    return None, "tipo não suportado"


def verificar_compactados(raizes=None, arquivo=None, padrao=False):
    alvos = []
    if arquivo:
        alvos = [(str(arquivo), Path(arquivo).stat())]
    else:
        lim = _Limite()
        for raiz in raizes:
            for e, st in _percorrer(raiz, 8, lim, padrao):
                if os.path.splitext(e.name)[1].lower() in SUF_ARQUIVO_COMPACTADO:
                    alvos.append((e.path, st))
    fim, linhas, ruins = time.time() + 60, [], 0
    for caminho, st in alvos[:300]:
        if time.time() > fim:
            linhas.append(_linha("(parei por limite de tempo)", "peça de novo numa pasta menor"))
            break
        ok, txt = testar_compactado(caminho)
        ruins += ok is False
        linhas.append(_linha(("✔ " if ok else "✖ " if ok is False else "? ") + os.path.basename(caminho), f"{txt} · {_b(st.st_size)}", caminho))
    linhas.sort(key=lambda d: (not d["titulo"].startswith("✖"), d["titulo"].startswith("✔")))
    return {"linhas": linhas, "total": len(alvos), "danificados": ruins}


# ---- 3: quarentena (ver e restaurar um por um)
def itens_quarentena():
    out = []
    for e in acoes._ler_log():
        d = e.get("desfazer") or {}
        if e.get("desfeito") or d.get("tipo") not in ("quarentena", "quarentena_lote"):
            continue
        lista = d["itens"] if d["tipo"] == "quarentena_lote" else [{"guardado": d["guardado"], "original": d["original"]}]
        for i, it in enumerate(lista):
            if os.path.lexists(it["guardado"]):
                out.append({"eid": e["id"], "idx": i, "guardado": it["guardado"], "original": it["original"], "quando": e["quando"]})
    return out


def listar_quarentena():
    itens = itens_quarentena()
    linhas = [_linha(os.path.basename(i["original"]), f"estava em {os.path.dirname(i['original'])} · isolado em {i['quando']}") for i in itens[:300]]
    return {"linhas": linhas, "total": len(itens)}


# ---- 9, 10, 33: «libere espaço»: uma passada só juntando as pistas
def liberar_espaco(raizes, padrao=False):
    lim, temp, soma_temp, grandes, soma_grandes = _Limite(35), 0, 0, 0, 0
    for raiz in raizes:
        for e, st in _percorrer(raiz, 8, lim, padrao, pular_projetos=True):
            if _e_temp(e.name):
                temp, soma_temp = temp + 1, soma_temp + st.st_size
            elif st.st_size >= 500 * 2 ** 20:
                grandes, soma_grandes = grandes + 1, soma_grandes + st.st_size
    try:
        sis = acoes.tamanho_temp(2)
    except Exception:
        sis = 0
    disco = espaco_disco()
    linhas = list(disco["linhas"])
    sug = []
    if sis:
        linhas.append(_linha("Temporários do Windows", f"{_b(sis)} para limpar"))
        sug.append("limpe os temporários do Windows")
    if temp:
        linhas.append(_linha("Arquivos temporários seus (.tmp, .bak, .crdownload...)", f"{temp} arquivo(s) · {_b(soma_temp)}"))
        sug.append("apague os arquivos temporários")
    if grandes:
        linhas.append(_linha("Arquivos com mais de 500 MB", f"{grandes} arquivo(s) · {_b(soma_grandes)}"))
        sug.append("mostre arquivos com mais de 500 MB")
    linhas.append(_linha("Duplicados", "não verifico aqui porque demora; peça abaixo se quiser"))
    sug += ["ache arquivos duplicados em Downloads", "quais pastas ocupam mais espaço?", "encontre pastas vazias"]
    estimado = sis + soma_temp
    return {"linhas": linhas, "sugestoes": sug, "total": len(linhas), "estimado": estimado, "examinados": lim.n, "incompleto": lim.incompleto,
            "texto": f"Dá para liberar facilmente cerca de {_b(estimado)} (temporários), sem tocar nos seus arquivos. Os arquivos grandes e os duplicados você decide."}


# ------------------------------------------------------------------ 26-27, 41-50: inteligência para programação
CODIGO = acoes.CATEGORIAS["Código"]
_DEF_RX = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(def|function\*?|func|fn|class|interface|struct|sub|fun)\s+([A-Za-z_$][\w$]*)")
_JSVAR_RX = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)")
_METODO_RX = re.compile(r"^\s*(?:(?:public|private|protected|static|final|virtual|override|inline|async|abstract|synchronized)\s+)*[\w<>\[\],.:*&?]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:\{|$)")
_CTRL = {"if", "for", "while", "switch", "catch", "return", "else", "elif", "with", "print", "sizeof", "function", "def", "new"}
_ALIAS_PIP = {"pil": "pillow", "cv2": "opencv-python", "sklearn": "scikit-learn", "yaml": "pyyaml", "bs4": "beautifulsoup4", "dateutil": "python-dateutil",
              "fitz": "pymupdf", "llama_cpp": "llama-cpp-python", "sentence_transformers": "sentence-transformers", "dotenv": "python-dotenv",
              "docx": "python-docx", "pptx": "python-pptx", "win32com": "pywin32", "win32api": "pywin32", "win32con": "pywin32", "pythoncom": "pywin32",
              "serial": "pyserial", "jwt": "pyjwt", "skimage": "scikit-image", "attr": "attrs", "git": "gitpython", "psycopg2": "psycopg2-binary",
              "multipart": "python-multipart", "usb": "pyusb", "magic": "python-magic"}
_STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}


def _ler_codigo(path, limite=1_500_000):
    try:
        with open(path, "rb") as f:
            dados = f.read(limite)
    except OSError:
        return None
    try:
        return dados.decode("utf-8")
    except UnicodeDecodeError:
        return dados.decode("cp1252", errors="replace")


def _arquivos_codigo(pasta, exts=None, maximo=4000, segundos=25):
    lim, out = _Limite(segundos, maximo), []
    for e, st in _percorrer(pasta, 10, lim):
        suf = os.path.splitext(e.name)[1].lower()
        if (suf in exts) if exts else (suf in CODIGO or suf in (".json", ".md", ".txt")):
            out.append((e.path, st, suf))
    return out, lim


def achar_funcoes(raizes, nome, extensoes=None, categoria=None, padrao=False, limite=150):
    if not nome:
        raise ValueError("diga o nome da função ou classe (ex.: «função chamada buscar»)")
    alvo, exts = nome.strip().lower(), (_extensoes_de(extensoes, categoria) or CODIGO)
    lim, achados = _Limite(), []
    for raiz in raizes:
        for e, st in _percorrer(raiz, 10, lim, padrao):
            suf = os.path.splitext(e.name)[1].lower()
            if suf not in exts or st.st_size > 2 * 2 ** 20:
                continue
            texto = _ler_codigo(e.path)
            if not texto or alvo not in texto.lower():
                continue
            for n, linha in enumerate(texto.splitlines(), 1):
                if alvo not in linha.lower():
                    continue
                m, achou, tipo = _DEF_RX.match(linha), None, None
                if m:
                    achou, tipo = m.group(2), "classe" if m.group(1) in ("class", "struct", "interface") else "função"
                elif (m := _JSVAR_RX.match(linha)):
                    achou, tipo = m.group(1), "função"
                elif suf in (".java", ".c", ".h", ".cpp", ".hpp", ".cc", ".cs") and (m := _METODO_RX.match(linha)) and m.group(1) not in _CTRL:
                    achou, tipo = m.group(1), "função/método"
                if achou and alvo in achou.lower():
                    exato = achou.lower() == alvo
                    achados.append((2 if exato else 1, st.st_mtime, _info(e.path, st, tipo=f"{tipo} {achou}" + ("" if exato else " (nome parecido)"),
                                                                           trecho=f"linha {n}: {linha.strip()[:140]}")))
    achados.sort(key=lambda x: (-x[0], -x[1]))
    return {"itens": [i for _, _, i in achados[:limite]], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto}


def _rel(caminho, base):
    try:
        return os.path.relpath(caminho, base)
    except ValueError:
        return caminho


def _analisar_projeto(pasta):
    arqs, _ = _arquivos_codigo(pasta, CODIGO, 800, 8)
    topo = {e.name.lower() for e in os.scandir(pasta)} if os.path.isdir(pasta) else set()
    sinais, pontos = [], 0
    if not any(n.startswith("readme") for n in topo):
        sinais.append("sem README")
        pontos += 1
    tem_teste = any(n in ("tests", "test", "__tests__", "spec") for n in topo) or any(re.search(r"(^test_|_test\.|\.test\.|\.spec\.)", os.path.basename(p).lower()) for p, _, _ in arqs)
    if not tem_teste and len(arqs) >= 3:
        sinais.append("sem testes")
        pontos += 1
    vazios = sum(1 for p, st, _ in arqs if st.st_size == 0 and os.path.basename(p) != "__init__.py")
    if vazios:
        sinais.append(f"{vazios} arquivo(s) de código vazio(s)")
        pontos += 2
    todos, erros = 0, 0
    for p, st, suf in arqs[:300]:
        if st.st_size > 400_000:
            continue
        t = _ler_codigo(p)
        if not t:
            continue
        todos += len(re.findall(r"\b(?:TODO|FIXME|XXX)\b", t))
        if suf == ".py":
            try:
                ast.parse(t)
            except (SyntaxError, ValueError):
                erros += 1
    if erros:
        sinais.append(f"{erros} arquivo(s) Python com erro de sintaxe")
        pontos += 3
    if todos >= 5:
        sinais.append(f"{todos} marcas TODO/FIXME")
        pontos += 2
    elif todos:
        sinais.append(f"{todos} marca(s) TODO/FIXME")
        pontos += 1
    if arqs and time.time() - max(st.st_mtime for _, st, _ in arqs) > 180 * 86400:
        sinais.append("sem alterações há mais de 6 meses")
        pontos += 1
    return sinais, pontos, len(arqs)


def projetos_incompletos(raizes, padrao=False):
    proj = acoes.achar_projetos(raizes, padrao=padrao)
    linhas = []
    for i in proj["itens"][:80]:
        sinais, pontos, n = _analisar_projeto(i["caminho"])
        if pontos >= 3:
            linhas.append((pontos, _linha(f"{i['nome']} ({i['tipo']})", "; ".join(sinais) + f" · {n} arquivo(s) de código", i["caminho"])))
    linhas.sort(key=lambda x:-x[0])
    return {"linhas": [l for _, l in linhas], "total": len(linhas), "examinados": proj["examinados"], "incompleto": proj["incompleto"],
            "texto": f"Examinei {min(proj['total'], 80)} projeto(s). Marquei como incompletos os que juntaram pelo menos 3 pontos de alerta (erro de sintaxe, arquivos vazios, TODOs, sem README/testes, parado)."}


def _arvore(pasta, prof=3, max_linhas=80):
    linhas = []

    def rec(p, prefixo, nivel):
        try:
            entradas = sorted(os.scandir(p), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            return
        entradas = [e for e in entradas if not (e.is_dir(follow_symlinks=False) and e.name.lower() in acoes.PASTAS_IGNORADAS)]
        for i, e in enumerate(entradas):
            if len(linhas) >= max_linhas:
                return
            ultimo = i == len(entradas) - 1
            eh_dir = e.is_dir(follow_symlinks=False) and not e.is_symlink()
            linhas.append(prefixo + ("└── " if ultimo else "├── ") + e.name + ("/" if eh_dir else ""))
            if eh_dir and nivel < prof:
                rec(e.path, prefixo + ("    " if ultimo else "│   "), nivel + 1)

    rec(str(pasta), "", 1)
    if len(linhas) >= max_linhas:
        linhas.append("… (estrutura cortada; use uma subpasta para ver mais)")
    return linhas


def estrutura_projeto(pasta):
    pasta = Path(pasta)
    arqs, lim = _arquivos_codigo(pasta, None, 6000, 20)
    por_ling, linhas_total = Counter(), Counter()
    for p, st, suf in arqs:
        ling = acoes._linguagem_de(suf)
        if ling:
            por_ling[ling] += 1
            if st.st_size < 600_000:
                try:
                    with open(p, "rb") as f:
                        linhas_total[ling] += f.read().count(b"\n") + 1
                except OSError:
                    pass
    entradas = {"main.py", "app.py", "server.py", "index.html", "index.js", "main.js", "manage.py", "__main__.py", "main.go", "main.rs", "program.cs"}
    achou_entrada = sorted({os.path.basename(p) for p, _, _ in arqs if os.path.basename(p).lower() in entradas})
    deps = sorted({os.path.basename(p) for p, _, _ in arqs if os.path.basename(p).lower() in ("requirements.txt", "pyproject.toml", "package.json", "pom.xml", "cargo.toml", "go.mod")})
    ls = [_linha(l, f"{n} arquivo(s) · ~{linhas_total[l]} linhas") for l, n in por_ling.most_common()]
    ls.append(_linha("Arquivos de entrada prováveis", ", ".join(achou_entrada) or "não identifiquei"))
    ls.append(_linha("Arquivos de dependências", ", ".join(deps) or "nenhum (considere criar um requirements.txt/package.json)"))
    return {"linhas": ls, "texto": pasta.name + "/\n" + "\n".join(_arvore(pasta)), "total": len(arqs), "incompleto": lim.incompleto}


def _imports_python(pasta):
    """({módulo: nº de arquivos}, módulos locais, arquivos com erro de sintaxe)"""
    arqs, _ = _arquivos_codigo(pasta, {".py", ".pyw"}, 3000, 20)
    locais = {os.path.splitext(os.path.basename(p))[0] for p, _, _ in arqs}
    locais |= {os.path.basename(os.path.dirname(p)) for p, _, _ in arqs if os.path.exists(os.path.join(os.path.dirname(p), "__init__.py"))}
    usos, erros = Counter(), []
    for p, st, _ in arqs:
        t = _ler_codigo(p) if st.st_size < 1_500_000 else None
        if not t:
            continue
        try:
            arv = ast.parse(t)
        except (SyntaxError, ValueError):
            erros.append(p)
            continue
        mods = set()
        for n in ast.walk(arv):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                mods.add(n.module.split(".")[0])
        for m in mods:
            usos[m] += 1
    return usos, locais, erros


def _imports_js(pasta):
    arqs, _ = _arquivos_codigo(pasta, {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}, 2000, 15)
    usos = Counter()
    rx = re.compile(r"""(?:from\s+|import\s+|require\(\s*)['"]([^'"./][^'"]*)['"]""")
    for p, st, _ in arqs:
        t = _ler_codigo(p) if st.st_size < 1_000_000 else None
        for m in {x.group(1) for x in rx.finditer(t or "")}:
            usos[m.split("/")[0] if not m.startswith("@") else "/".join(m.split("/")[:2])] += 1
    return usos


def _instalado(mod):
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _pip(mod):
    return _ALIAS_PIP.get(mod.lower(), mod)


def _requirements(pasta):
    for nome in ("requirements.txt", "requirements-dev.txt"):
        f = Path(pasta) / nome
        if f.is_file():
            t = _ler_codigo(f) or ""
            return {re.split(r"[<>=!~\[;@ ]", l.strip())[0].lower().replace("_", "-") for l in t.splitlines() if l.strip() and not l.strip().startswith(("#", "-"))}
    return None


def _versao_dist(nome):
    try:
        from importlib import metadata
        return metadata.version(nome)
    except Exception:
        return None


def dependencias(pasta):
    usos, locais, erros = _imports_python(pasta)
    terceiros = {m: n for m, n in usos.items() if m not in _STDLIB and m not in locais and not m.startswith("_")}
    faltam = sorted(m for m in terceiros if not _instalado(m))
    req = _requirements(pasta)
    linhas = []
    if faltam:
        linhas.append(_linha("Importadas, mas NÃO instaladas neste Python", ", ".join(faltam) + "  →  pip install " + " ".join(sorted({_pip(m) for m in faltam}))))
    else:
        linhas.append(_linha("Importadas e instaladas", "tudo que o código Python importa está disponível neste Python"))
    if req is None:
        if terceiros:
            linhas.append(_linha("Sem requirements.txt", "o projeto não lista suas dependências; posso gerar a lista a partir dos imports (peça «gere a documentação»)"))
    else:
        fora = sorted(m for m in terceiros if _pip(m).lower().replace("_", "-") not in req and m.lower().replace("_", "-") not in req)
        if fora:
            linhas.append(_linha("Importadas, mas não listadas no requirements.txt", ", ".join(fora)))
        nunca = sorted(r for r in req if r not in {_pip(m).lower().replace("_", "-") for m in terceiros} and r not in {m.lower().replace("_", "-") for m in terceiros})
        if nunca:
            linhas.append(_linha("Listadas no requirements.txt e não importadas (podem ser dependências indiretas)", ", ".join(nunca)))
    pj = Path(pasta) / "package.json"
    if pj.is_file():
        try:
            dados = json.loads(_ler_codigo(pj) or "{}")
            decl = {**dados.get("dependencies", {}), **dados.get("devDependencies", {})}
            sem_nm = sorted(d for d in decl if not (Path(pasta) / "node_modules" / d).exists())
            linhas.append(_linha("package.json", f"{len(decl)} dependência(s) declarada(s)" + (f"; faltam em node_modules: {', '.join(sem_nm[:15])}" if sem_nm else "; todas instaladas")))
            js = _imports_js(pasta)
            usadas_sem_decl = sorted(m for m in js if m not in decl and m not in ("fs", "path", "http", "https", "os", "util", "events", "crypto", "stream", "url", "child_process"))
            if usadas_sem_decl:
                linhas.append(_linha("JavaScript importa sem declarar no package.json", ", ".join(usadas_sem_decl[:20])))
        except ValueError:
            linhas.append(_linha("package.json", "arquivo inválido (JSON com erro)", str(pj)))
    if erros:
        linhas.append(_linha("Arquivos Python que não consegui ler (erro de sintaxe)", ", ".join(os.path.basename(e) for e in erros[:8])))
    return {"linhas": linhas, "total": len(faltam), "texto": "Conferi contra o Python que roda o ABBA; se o projeto usa outro ambiente (venv), o resultado pode diferir."}


def bibliotecas(pasta):
    usos, locais, _ = _imports_python(pasta)
    terceiros = sorted(((m, n) for m, n in usos.items() if m not in _STDLIB and m not in locais and not m.startswith("_")), key=lambda x:-x[1])
    padrao = sorted(((m, n) for m, n in usos.items() if m in _STDLIB), key=lambda x:-x[1])
    linhas = []
    for m, n in terceiros:
        v = _versao_dist(_pip(m)) or _versao_dist(m)
        linhas.append(_linha(m, f"usada em {n} arquivo(s)" + (f" · versão {v}" if v else "") + ("" if _instalado(m) else " · não instalada neste Python")))
    if padrao:
        linhas.append(_linha("Biblioteca padrão do Python", ", ".join(f"{m} ({n})" for m, n in padrao[:25])))
    js = _imports_js(pasta)
    for m, n in js.most_common(20):
        linhas.append(_linha(f"{m} (JavaScript)", f"usada em {n} arquivo(s)"))
    if not linhas:
        raise ValueError("não encontrei imports de bibliotecas nessa pasta")
    return {"linhas": linhas, "total": len(terceiros) + len(js)}


def funcoes_nao_usadas(pasta, limite=120):
    arqs, lim = _arquivos_codigo(pasta, {".py", ".pyw", ".js", ".mjs", ".ts", ".html", ".htm"}, 3000, 25)
    defs, usados, textos_js = [], set(), []
    for p, st, suf in arqs:
        t = _ler_codigo(p) if st.st_size < 1_500_000 else None
        if not t:
            continue
        if suf in (".py", ".pyw"):
            try:
                arv = ast.parse(t)
            except (SyntaxError, ValueError):
                continue
            em_classe = {id(f) for c in ast.walk(arv) if isinstance(c, ast.ClassDef) for f in c.body}
            for n in ast.walk(arv):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs.append((n.name, p, n.lineno, bool(n.decorator_list), id(n) in em_classe))
                elif isinstance(n, ast.Name):
                    usados.add(n.id)
                elif isinstance(n, ast.Attribute):
                    usados.add(n.attr)
                elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier():
                    usados.add(n.value)
                elif isinstance(n, ast.alias):
                    usados.add(n.name.split(".")[-1])
        else:
            textos_js.append((p, t))
            for m in re.finditer(r"\bfunction\s+([A-Za-z_$][\w$]*)", t):
                defs.append((m.group(1), p, t[:m.start()].count("\n") + 1, False, False))
    todo_js = "\n".join(t for _, t in textos_js)
    seguros = {"main", "run", "setup", "teardown", "handle", "get", "post", "put", "delete", "dispatch", "default", "close", "start", "stop"}
    achados = []
    for nome, p, linha, deco, metodo in defs:
        if deco or nome.startswith("__") or nome.startswith("test") or nome.lower() in seguros:
            continue
        if nome in usados:
            continue
        if p.lower().endswith((".js", ".mjs", ".ts", ".html", ".htm")):
            if len(re.findall(r"\b" + re.escape(nome) + r"\b", todo_js)) > 1:
                continue
        elif re.search(r"\b" + re.escape(nome) + r"\b", todo_js):
            continue  # um Python chamado de dentro do HTML/JS
        achados.append(_linha(f"{nome}()" + (" (método)" if metodo else ""), f"{_rel(p, pasta)}:{linha}", p))
    return {"linhas": achados[:limite], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto,
            "texto": "São funções que não vi sendo chamadas em lugar nenhum do projeto. «Aparentemente» porque chamadas dinâmicas (getattr, nomes em texto, plugins) podem enganar a análise."}


def erros_codigo(pasta, limite=200):
    arqs, lim = _arquivos_codigo(pasta, {".py", ".pyw", ".json"}, 3000, 25)
    achados = []
    for p, st, suf in arqs:
        if st.st_size > 1_500_000:
            continue
        t = _ler_codigo(p)
        if t is None:
            continue
        rel = _rel(p, pasta)
        if suf == ".json":
            try:
                json.loads(t)
            except ValueError as e:
                achados.append((0, _linha("JSON inválido", f"{rel}: {e}", p)))
            continue
        try:
            arv = ast.parse(t)
        except SyntaxError as e:
            achados.append((0, _linha(f"Erro de sintaxe: {e.msg}", f"{rel}:{e.lineno}", p)))
            continue
        except ValueError as e:
            achados.append((0, _linha(f"Arquivo ilegível: {e}", rel, p)))
            continue
        usados = {n.id for n in ast.walk(arv) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(arv) if isinstance(n, ast.Attribute)}
        texto_strs = " ".join(n.value for n in ast.walk(arv) if isinstance(n, ast.Constant) and isinstance(n.value, str))
        linhas_src = t.splitlines()
        for n in ast.walk(arv):
            if isinstance(n, ast.ExceptHandler) and n.type is None:
                achados.append((1, _linha("except sem tipo (esconde erros reais)", f"{rel}:{n.lineno}", p)))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                for d in [*n.args.defaults, *[x for x in n.args.kw_defaults if x]]:
                    if isinstance(d, (ast.List, ast.Dict, ast.Set)):
                        achados.append((1, _linha("argumento padrão mutável (a lista/dicionário é compartilhado entre chamadas)", f"{rel}:{d.lineno}", p)))
            elif isinstance(n, ast.Compare) and any(isinstance(o, (ast.Eq, ast.NotEq)) for o in n.ops) and any(isinstance(c, ast.Constant) and c.value is None for c in n.comparators):
                achados.append((3, _linha("compara com None usando == (prefira «is None»)", f"{rel}:{n.lineno}", p)))
            elif isinstance(n, ast.Call):
                f = n.func
                nome = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                if nome in ("eval", "exec") and isinstance(f, ast.Name):
                    achados.append((2, _linha(f"uso de {nome}() (risco de segurança)", f"{rel}:{n.lineno}", p)))
                elif nome == "system" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
                    achados.append((2, _linha("os.system() (prefira subprocess sem shell)", f"{rel}:{n.lineno}", p)))
                elif any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in n.keywords):
                    achados.append((2, _linha("subprocess com shell=True (risco de injeção de comando)", f"{rel}:{n.lineno}", p)))
        if os.path.basename(p) != "__init__.py":
            for n in arv.body:
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    ln = linhas_src[n.lineno - 1] if n.lineno - 1 < len(linhas_src) else ""
                    if "noqa" in ln:
                        continue
                    for a in n.names:
                        nome = (a.asname or a.name).split(".")[0]
                        if nome != "*" and nome not in usados and nome not in texto_strs:
                            achados.append((3, _linha(f"import não usado: {nome}", f"{rel}:{n.lineno}", p)))
    achados.sort(key=lambda x: x[0])
    return {"linhas": [l for _, l in achados[:limite]], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto,
            "texto": "Análise estática simples (Python e JSON): erros de sintaxe, except sem tipo, argumentos mutáveis, imports não usados, riscos de segurança. Não substitui testes."}


def _hash_arq(path):
    return acoes._hash(path)


def comparar(a, b):
    a, b = Path(a), Path(b)
    if a.is_file() and b.is_file():
        ta, tb = _ler_codigo(a, 3_000_000), _ler_codigo(b, 3_000_000)
        if ta is None or tb is None or "\x00" in ta[:4000] or "\x00" in tb[:4000]:
            igual = a.stat().st_size == b.stat().st_size and _hash_arq(a) == _hash_arq(b)
            return {"linhas": [_linha("Arquivos binários", "idênticos" if igual else "diferentes (não comparo linha a linha)")], "total": 1}
        diff = list(difflib.unified_diff(ta.splitlines(), tb.splitlines(), a.name, b.name, n=2, lineterm=""))
        add = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
        rem = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
        if not diff:
            return {"linhas": [_linha("Resultado", "os dois arquivos têm o mesmo texto")], "total": 0}
        corte = diff[:150]
        return {"linhas": [_linha("Linhas acrescentadas", f"{add} (em {b.name})"), _linha("Linhas removidas", f"{rem} (de {a.name})")],
                "texto": "\n".join(corte) + (f"\n… (+{len(diff) - 150} linhas de diferença)" if len(diff) > 150 else ""), "total": add + rem}
    if a.is_dir() and b.is_dir():

        def mapa(raiz):
            m = {}
            lim = _Limite(20, 8000)
            for e, st in _percorrer(raiz, 12, lim):
                m[os.path.relpath(e.path, raiz)] = (e.path, st.st_size)
            return m

        ma, mb = mapa(a), mapa(b)
        so_a, so_b = sorted(set(ma) - set(mb)), sorted(set(mb) - set(ma))
        difere = []
        for rel in sorted(set(ma) & set(mb)):
            if ma[rel][1] != mb[rel][1] or _hash_arq(ma[rel][0]) != _hash_arq(mb[rel][0]):
                difere.append(rel)
        linhas = [_linha(f"Só em {a.name}", f"{len(so_a)} arquivo(s)" + (": " + ", ".join(so_a[:12]) if so_a else "")),
                  _linha(f"Só em {b.name}", f"{len(so_b)} arquivo(s)" + (": " + ", ".join(so_b[:12]) if so_b else ""))]
        for rel in difere[:40]:
            ta, tb = _ler_codigo(ma[rel][0], 1_000_000), _ler_codigo(mb[rel][0], 1_000_000)
            det = "diferente"
            if ta is not None and tb is not None and "\x00" not in ta[:2000]:
                d = list(difflib.unified_diff(ta.splitlines(), tb.splitlines(), lineterm="", n=0))
                det = f"+{sum(1 for l in d if l.startswith('+') and not l.startswith('+++'))} / -{sum(1 for l in d if l.startswith('-') and not l.startswith('---'))} linhas"
            linhas.append(_linha(rel, det, mb[rel][0]))
        return {"linhas": linhas, "total": len(so_a) + len(so_b) + len(difere), "texto": f"{len(difere)} arquivo(s) existem nos dois lados com conteúdo diferente."}
    raise ValueError("preciso de dois arquivos ou de duas pastas para comparar")


# ---- 46: documentação automática (Python em detalhe; outras linguagens por listagem)
def _assinatura(n):
    try:
        return f"{n.name}({ast.unparse(n.args)})"
    except Exception:
        return f"{n.name}(...)"


def _primeira_linha(doc):
    return (doc or "").strip().splitlines()[0].strip() if doc and doc.strip() else ""


def gerar_markdown(pasta):
    pasta = Path(pasta)
    arqs, _ = _arquivos_codigo(pasta, CODIGO, 400, 20)
    arqs.sort(key=lambda x: x[0].lower())
    out, n_mod, n_fun, outros = [f"# Documentação de {pasta.name}", "", f"_Gerada pelo ABBA em {datetime.now():%d/%m/%Y %H:%M}. Descrições vêm dos docstrings do código._", ""], 0, 0, []
    deps = _requirements(pasta)
    out += ["## Estrutura", "", "```", pasta.name + "/", *_arvore(pasta, 2, 50), "```", ""]
    if deps:
        out += ["## Dependências (requirements.txt)", "", *[f"- {d}" for d in sorted(deps)], ""]
    for p, st, suf in arqs:
        rel = _rel(p, pasta).replace("\\", "/")
        t = _ler_codigo(p) if st.st_size < 1_000_000 else None
        if not t:
            continue
        if suf not in (".py", ".pyw"):
            nomes = [m.group(2) for l in t.splitlines() if (m := _DEF_RX.match(l))][:30]
            if nomes:
                outros.append(f"- `{rel}`: {', '.join(nomes)}")
            continue
        try:
            arv = ast.parse(t)
        except (SyntaxError, ValueError):
            out += [f"## `{rel}`", "", "_Não consegui ler (erro de sintaxe)._", ""]
            continue
        n_mod += 1
        out += [f"## `{rel}`", ""]
        if (d := ast.get_docstring(arv)):
            out += [d.strip(), ""]
        for no in arv.body:
            if isinstance(no, ast.ClassDef):
                out += [f"### class `{no.name}`", ""]
                if (d := ast.get_docstring(no)):
                    out += [_primeira_linha(d), ""]
                for m in no.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_"):
                        n_fun += 1
                        out.append(f"- `{_assinatura(m)}`" + (f" — {_primeira_linha(ast.get_docstring(m))}" if ast.get_docstring(m) else ""))
                out.append("")
            elif isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)) and not no.name.startswith("_"):
                n_fun += 1
                out.append(f"- `{_assinatura(no)}`" + (f" — {_primeira_linha(ast.get_docstring(no))}" if ast.get_docstring(no) else ""))
        out.append("")
    if outros:
        out += ["## Outros arquivos de código", "", *outros, ""]
    return "\n".join(out), n_mod, n_fun


# ------------------------------------------------------------------ planos (prévia): nada muda no disco aqui
def _plano(itens, novas=None, ign=None, avisos=None, lim=None, importante=False, executor="mover", **extra):
    r = acoes._resultado_plano(itens, novas or [], ign or {}, list(avisos or []), lim, importante)
    r["executor"] = executor
    r.update(extra)
    return r


def _tam(caminho):
    p = Path(caminho)
    if p.is_dir() and not p.is_symlink():
        return tamanho_pasta(p, 4)[0]
    try:
        return p.lstat().st_size
    except OSError:
        return 0


def _selecionar(p):
    """(caminhos, lim): o arquivo/pasta indicado em `origem`, ou os arquivos que casam com os filtros dentro da pasta."""
    pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
    if p.get("origem"):
        return [_item(p["origem"], pasta)], None
    if not pasta:
        raise ValueError("diga de qual pasta ou arquivo (ex.: «copie o arquivo relatorio.pdf de Documentos para Downloads»)")
    cands, lim, _ = acoes._escolher_arquivos(pasta, p.get("nome"), p.get("extensoes"), p.get("categoria"), p.get("conteudo"), p.get("recursivo"), p.get("todos"))
    return [Path(c) for c, _ in cands], lim


def _pastas_intocaveis():
    return {os.path.normcase(str(x.resolve())) for x in [*acoes.pastas_conhecidas().values(), *acoes.autorizadas()] if x.exists()}


def _espaco_livre(dest):
    existente = next((x for x in [Path(dest), *Path(dest).parents] if x.exists()), Path(dest))
    return shutil.disk_usage(existente).free


# ---- 1: copiar
def planejar_copiar(p):
    fontes, lim = _selecionar(p)
    if p.get("destino"):
        dest = acoes.resolver_pasta(p["destino"], False, fontes[0].parent)
        if dest.exists() and not dest.is_dir():
            raise ValueError("o destino é um arquivo, não uma pasta")
        mesma = False
    else:
        if len(fontes) != 1:
            raise ValueError("para onde devo copiar? (ex.: «copie os PDFs de Downloads para Documentos/PDFs»)")
        dest, mesma = fontes[0].parent, True
    acoes._checar_pasta_alteravel(dest, "a pasta de destino")
    itens, reserv, total, ign = [], set(), 0, {"ja_no_lugar": 0, "dentro_de_si": 0, "protegidos": 0}
    for src in fontes:
        if src.is_symlink():
            ign["protegidos"] += 1
            continue
        eh_dir = src.is_dir()
        if eh_dir and acoes._sob(dest, src):
            ign["dentro_de_si"] += 1
            continue
        existente = dest / src.name
        if not mesma and src.is_file() and existente.is_file() and existente.stat().st_size == src.stat().st_size and acoes._hash(src) == acoes._hash(existente):
            ign["ja_no_lugar"] += 1  # evita copiar o que já está lá igualzinho
            continue
        nome = src.name
        if mesma:
            stem, suf = (nome, "") if eh_dir else os.path.splitext(nome)
            nome = f"{stem} - cópia{suf}"
        final = acoes._nome_livre(dest, nome, reserv)
        tam = _tam(src)
        total += tam
        itens.append({"de": str(src), "para": str(dest / final), "tipo": "pasta" if eh_dir else "arquivo", "tamanho": tam})
    if not itens:
        raise ValueError("não há nada para copiar (já existe igual no destino, ou foi ignorado)")
    livre = _espaco_livre(dest)
    if total * 1.05 > livre:
        raise ValueError(f"não há espaço no destino: a cópia precisa de {_b(total)} e há só {_b(livre)} livres")
    avisos = [f"A cópia ocupa {_b(total)} a mais. Os originais não são alterados."]
    return _plano(itens, acoes._pastas_a_criar([dest]), ign, avisos, lim, importante=total > 2 ** 30, executor="copiar")


def _copiar_um(src, final):
    tmp = final.with_name(final.name + ".assistente.part")
    try:
        if src.is_dir():
            shutil.copytree(src, tmp, symlinks=True)
        else:
            shutil.copy2(src, tmp)
            if tmp.stat().st_size != src.stat().st_size:
                raise OSError("a cópia saiu incompleta")
        os.rename(tmp, final)
    except BaseException:
        try:
            if tmp.is_dir():
                shutil.rmtree(tmp, ignore_errors=True)
            elif tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _resposta(e, feitos, criadas, falhas, desfazer=True):
    return {"id": e["id"], "texto": e["texto"], "feitos": feitos, "pastas_criadas": len(criadas), "falhas": falhas[:50], "total_falhas": len(falhas), "pode_desfazer": desfazer}


def _criar_pastas(pastas_novas, falhas):
    criadas = []
    for d in pastas_novas:
        try:
            if (m := acoes.protegido_escrita(d)):
                raise ValueError(f"não mexo: {m}")
            criadas += acoes._criar_pasta_rastreada(d)
        except (OSError, ValueError) as e:
            falhas.append({"caminho": str(d), "erro": _msg(e)})
    return criadas


def _executar_copiar(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas, feitos, reserv = [], [], set()
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        for it in calc["itens"]:
            src, dst = Path(it["de"]), Path(it["para"])
            try:
                if not os.path.lexists(src):
                    raise ValueError("o original não está mais lá")
                if (m := acoes.protegido_escrita(dst.parent)):
                    raise ValueError(f"não mexo: {m}")
                if not dst.parent.is_dir():
                    raise ValueError("a pasta de destino não existe")
                final = dst.parent / acoes._nome_livre(dst.parent, dst.name, reserv)
                _copiar_um(src, final)
                feitos.append(str(final))
            except (OSError, ValueError, shutil.Error) as e:
                falhas.append({"caminho": str(src), "erro": _msg(e)})
        if not feitos and not criadas:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = acoes._registrar(tipo_log or "copiar", texto.format(n=len(feitos)), {"tipo": "criados", "itens": feitos, "pastas_criadas": criadas}, n=len(feitos))
        return _resposta(e, len(feitos), criadas, falhas)


# ---- 2, 9: apagar (= quarentena) e temporários
def planejar_apagar(p):
    fontes, lim = _selecionar(p)
    intocaveis, itens, ign = _pastas_intocaveis(), [], {"protegidos": 0}
    for s in fontes:
        if s.is_symlink() or os.path.normcase(str(s.resolve())) in intocaveis or acoes.protegido_escrita(s):
            ign["protegidos"] += 1
            continue
        itens.append({"de": str(s), "para": "(quarentena)", "tipo": "pasta" if s.is_dir() else "arquivo", "tamanho": _tam(s)})
    if not itens:
        raise ValueError("não há nada que eu possa apagar com esse pedido (sistema, pastas pessoais e fora das pastas autorizadas ficam de fora)")
    avisos = ["Nada é apagado de verdade: os itens vão para a quarentena. Para trazer um de volta: «restaure NOME»; para desfazer tudo: «desfaça a última operação»."]
    return _plano(itens, [], ign, avisos, lim, importante=True, executor="quarentena", rotulo="item(ns) apagado(s) a pedido", tipo_log="apagar")


def planejar_apagar_temporarios(p):
    raizes, padrao = _raizes(p)
    achados, lim = _achar_temporarios(raizes, padrao)
    itens, ign = [], {"protegidos": 0}
    for caminho, st in sorted(achados, key=lambda x:-x[1].st_size):
        if acoes.protegido_escrita(caminho):
            ign["protegidos"] += 1
            continue
        itens.append({"de": caminho, "para": "(quarentena)", "tipo": "arquivo", "tamanho": st.st_size})
    if not itens:
        raise ValueError("não achei arquivos temporários seus (.tmp, .bak, .crdownload...) nessas pastas")
    avisos = ["Vão para a quarentena (dá para restaurar): arquivos .tmp, .bak, .old, .crdownload, .part, ~$ do Office e Thumbs.db."]
    return _plano(itens, [], ign, avisos, lim, importante=True, executor="quarentena", rotulo="temporário(s)", tipo_log="temporarios")


def planejar_limpar_temp(p):
    tam = acoes.tamanho_temp(2)
    if not tam:
        raise ValueError("não há temporários do Windows com mais de 2 dias para limpar")
    itens = [{"de": d, "para": "(apagar de verdade)", "tipo": "pasta", "tamanho": None} for d in acoes.pastas_temp()]
    avisos = [f"Libera cerca de {_b(tam)}. ATENÇÃO: estes são apagados de verdade (são temporários do Windows com mais de 2 dias que nenhum programa está usando); "
              "não há como desfazer. Seus arquivos pessoais não são tocados."]
    return _plano(itens, [], {}, avisos, None, importante=True, executor="limpar_temp")


def _executar_quarentena(calc, texto, tipo_log):
    return acoes.quarentenar_lote([i["de"] for i in calc["itens"]], tipo_log or "", calc.get("rotulo", "duplicado(s)"), tipo_log or "duplicados")


def _executar_limpar_temp(calc, texto, tipo_log):
    e = acoes.limpar_temp(2)
    return {"id": e["id"], "texto": e["texto"], "feitos": 1, "pastas_criadas": 0, "falhas": [], "total_falhas": 0, "pode_desfazer": False}


# ---- 3: restaurar um por um
def planejar_restaurar(p):
    todos_q = itens_quarentena()
    if not todos_q:
        raise ValueError("a quarentena está vazia")
    nome = p.get("nome")
    if not nome and not p.get("todos"):
        raise ValueError("qual arquivo devo restaurar? Diga parte do nome (ex.: «restaure relatorio.pdf») — «o que está na quarentena?» mostra a lista")
    sel = [i for i in todos_q if (not nome) or acoes._casa_nome(os.path.basename(i["original"]), nome)]
    if not sel:
        raise ValueError(f"não achei «{nome}» na quarentena")
    itens, reserv, ign, novas, renomeados = [], set(), {"protegidos": 0}, set(), 0
    for i in sel:
        orig = Path(i["original"])
        if acoes.protegido_escrita(orig.parent):
            ign["protegidos"] += 1
            continue
        final = orig.parent / acoes._nome_livre(orig.parent, orig.name, reserv)
        renomeados += final.name != orig.name
        eh_dir = os.path.isdir(i["guardado"])
        if not orig.parent.exists():
            novas.add(str(orig.parent))
        itens.append({"de": i["guardado"], "para": str(final), "tipo": "pasta" if eh_dir else "arquivo", "tamanho": None if eh_dir else os.path.getsize(i["guardado"]),
                      "rotulo_de": "(quarentena) " + orig.name, "eid": i["eid"], "idx": i["idx"]})
    if not itens:
        raise ValueError("não posso restaurar esses itens (a pasta original está protegida ou fora das autorizadas)")
    avisos = ["Já existe algo com o mesmo nome no lugar original: restauro com um número no nome (ex.: «arquivo (2).pdf»)."] if renomeados else []
    return _plano(itens, sorted(novas), ign, avisos, None, importante=len(itens) > 20, executor="restaurar")


def _tirar_da_quarentena(feitos):
    por_eid = {}
    for f in feitos:
        por_eid.setdefault(f["eid"], set()).add(f["de"])
    with acoes._lock:
        lista = acoes._ler_log()
        for e in lista:
            if e["id"] in por_eid and e.get("desfazer"):
                d = e["desfazer"]
                if d["tipo"] == "quarentena_lote":
                    d["itens"] = [i for i in d["itens"] if i["guardado"] not in por_eid[e["id"]]]
                    if not d["itens"]:
                        e["desfeito"] = True
                else:
                    e["desfeito"] = True
        acoes._gravar_log(lista)


def _executar_restaurar(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas, feitos, reserv = [], [], set()
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        for it in calc["itens"]:
            g, para = Path(it["de"]), Path(it["para"])
            try:
                if not os.path.lexists(g):
                    raise ValueError("o item já não está na quarentena")
                if (m := acoes.protegido_escrita(para.parent)):
                    raise ValueError(f"não mexo: {m}")
                final = para.parent / acoes._nome_livre(para.parent, para.name, reserv)
                acoes._mover_seguro(g, final)
                feitos.append({"de": str(g), "para": str(final), "eid": it["eid"]})
            except (OSError, ValueError, shutil.Error) as e:
                falhas.append({"caminho": para.name, "erro": _msg(e)})
        if not feitos:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        _tirar_da_quarentena(feitos)
        e = acoes._registrar("restaurar", texto.format(n=len(feitos)), {"tipo": "mover_lote", "itens": [{"de": f["de"], "para": f["para"]} for f in feitos], "pastas_criadas": criadas}, n=len(feitos))
        return _resposta(e, len(feitos), criadas, falhas)


# ---- 4: mesclar duas pastas
def planejar_mesclar(p):
    if not p.get("origem") or not p.get("destino"):
        raise ValueError("diga as duas pastas: «mescle a pasta A com a pasta B» (o conteúdo de A passa para B)")
    A, B = acoes.resolver_pasta(p["origem"]), acoes.resolver_pasta(p["destino"])
    if os.path.normcase(str(A)) == os.path.normcase(str(B)):
        raise ValueError("são a mesma pasta")
    if acoes._sob(A, B) or acoes._sob(B, A):
        raise ValueError("uma pasta está dentro da outra; não dá para mesclar assim")
    acoes._checar_pasta_alteravel(A, "a primeira pasta")
    acoes._checar_pasta_alteravel(B, "a pasta de destino")
    if os.path.normcase(str(A)) in _pastas_intocaveis():
        raise ValueError("não mescla pastas pessoais do Windows (como Downloads ou Documentos) para dentro de outra; escolha subpastas")
    lim, arquivos = _Limite(25, 30000), []
    for e, st in _percorrer(A, 30, lim):
        arquivos.append((Path(e.path), st))
    if not arquivos:
        raise ValueError("a primeira pasta não tem arquivos para mesclar")
    itens, reserv, novas, ign, identicos = [], set(), set(), {"protegidos": 0, "ocultos_ou_sistema": 0}, 0
    for f, st in sorted(arquivos, key=lambda x: str(x[0]).lower()):
        if acoes.protegido_escrita(f):
            ign["protegidos"] += 1
            continue
        rel = f.relative_to(A)
        alvo = B / rel
        if alvo.is_file() and alvo.stat().st_size == st.st_size and acoes._hash(f) == acoes._hash(alvo):
            identicos += 1
            itens.append({"de": str(f), "para": "(quarentena)", "tipo": "arquivo", "tamanho": st.st_size, "mantido": str(alvo)})
            continue
        final = acoes._nome_livre(alvo.parent, alvo.name, reserv)
        if not alvo.parent.exists():
            novas.add(str(alvo.parent))
        itens.append({"de": str(f), "para": str(alvo.parent / final), "tipo": "arquivo", "tamanho": st.st_size})
    avisos = [f"O conteúdo de «{A.name}» passa para «{B.name}». Arquivos idênticos ({identicos}) vão para a quarentena (não se perdem); nomes iguais com conteúdo diferente ficam os dois "
              "(um ganha número no nome). Depois a pasta de origem é removida se ficar vazia."]
    if lim.incompleto:
        avisos.append("A pasta é grande: examinei só uma parte; rode de novo para o restante")
    return _plano(itens, acoes._pastas_a_criar(novas), ign, avisos, lim, importante=True, executor="mesclar", origem_raiz=str(A))


def _executar_mesclar(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas, feitos, reserv, lote = [], [], set(), acoes._novo_id()
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        acoes.QUAR.mkdir(exist_ok=True)
        for i, it in enumerate(calc["itens"]):
            de, para = Path(it["de"]), it["para"]
            try:
                if not os.path.lexists(de):
                    raise ValueError("o arquivo não está mais lá")
                if (m := acoes.protegido_escrita(de)):
                    raise ValueError(f"não mexo: {m}")
                if para == "(quarentena)":
                    destino = acoes.QUAR / f"{lote}-{i:04d}.quarentena"
                    acoes._mover_seguro(de, destino)
                    feitos.append({"guardado": str(destino), "original": str(de)})
                    continue
                para = Path(para)
                if (m := acoes.protegido_escrita(para.parent)):
                    raise ValueError(f"não mexo: {m}")
                if not para.parent.is_dir():
                    raise ValueError("a pasta de destino não existe")
                final = para.parent / acoes._nome_livre(para.parent, para.name, reserv)
                acoes._mover_seguro(de, final)
                feitos.append({"de": str(de), "para": str(final)})
            except (OSError, ValueError, shutil.Error) as e:
                falhas.append({"caminho": str(de), "erro": _msg(e)})
        removidas = []
        if not falhas and not calc.get("restantes"):
            raiz = Path(calc["origem_raiz"])
            for dp, dns, fns in os.walk(raiz, topdown=False, followlinks=False):
                try:
                    os.rmdir(dp)
                    removidas.append(dp)
                except OSError:
                    pass
        if not feitos:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = acoes._registrar("mesclar", texto.format(n=len(feitos)), {"tipo": "mover_lote", "itens": feitos, "pastas_criadas": criadas, "pastas_removidas": removidas}, n=len(feitos))
        return _resposta(e, len(feitos), criadas, falhas)


# ---- 5: pastas vazias
def planejar_remover_pastas_vazias(p):
    raizes, _ = _raizes(p)
    achadas, lim = achar_pastas_vazias(raizes)
    intocaveis, itens, ign = _pastas_intocaveis(), [], {"protegidos": 0}
    for d in achadas:
        if os.path.normcase(str(Path(d).resolve())) in intocaveis or acoes.protegido_escrita(d):
            ign["protegidos"] += 1
            continue
        itens.append({"de": d, "para": "(remover pasta vazia)", "tipo": "pasta", "tamanho": 0})
    if not itens:
        raise ValueError("não encontrei pastas vazias que eu possa remover")
    avisos = ["Só saem pastas totalmente vazias (sem nenhum arquivo dentro, em nenhum nível). Dá para desfazer: elas voltam vazias."]
    return _plano(itens, [], ign, avisos, lim, importante=len(itens) > 100, executor="pastas_vazias")


def _executar_pastas_vazias(calc, texto, tipo_log):
    with acoes._op_lock:
        removidas, falhas = [], []
        for it in sorted(calc["itens"], key=lambda i:-len(Path(i["de"]).parts)):
            d = Path(it["de"])
            try:
                if (m := acoes.protegido_escrita(d)):
                    raise ValueError(f"não mexo: {m}")
                os.rmdir(d)  # só remove se estiver vazia mesmo
                removidas.append(str(d))
            except (OSError, ValueError) as e:
                falhas.append({"caminho": str(d), "erro": "não está mais vazia" if isinstance(e, OSError) else _msg(e)})
        if not removidas:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = acoes._registrar("pastas_vazias", texto.format(n=len(removidas)), {"tipo": "mover_lote", "itens": [], "pastas_criadas": [], "pastas_removidas": removidas}, n=len(removidas))
        return _resposta(e, len(removidas), [], falhas)


# ---- 11-17: renomeação inteligente (numerar, padronizar, limpar caracteres, metadados)
def _natural(nome):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", nome)]


def _sem_acentos(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _stem_padronizado(stem):
    s = re.sub(r"[\s\-]+", "_", stem.strip())
    s = re.sub(r"[^\w.()]", "", s, flags=re.UNICODE)
    return re.sub(r"_+", "_", s).strip("_.").lower() or stem


def _stem_limpo(stem, sem_acentos):
    s = stem.replace("&", " e ")
    if sem_acentos:
        s = _sem_acentos(s)
    s = re.sub(r"[^\w\s\-.()\[\]]", "", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip(" .-_") or stem


def _meta_nome(path, suf, stem):
    """Novo nome (sem extensão) tirado dos metadados do arquivo, ou None."""
    try:
        if suf in (".jpg", ".jpeg", ".tif", ".tiff", ".png", ".webp"):
            from PIL import Image
            with Image.open(path) as im:
                ex = im.getexif()
                dt = ex.get_ifd(0x8769).get(36867) or ex.get(306)
            if dt and re.match(r"\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}", str(dt)):
                data = str(dt)[:19].replace(":", "-", 2).replace(":", ".")
                return stem if stem.startswith(data) else f"{data} {stem}"
        elif suf == ".pdf":
            from pypdf import PdfReader
            t = (PdfReader(path).metadata or {}).get("/Title")
            if t and len(str(t).strip()) >= 3:
                return re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(t)).strip()[:120]
        elif suf == ".docx":
            with zipfile.ZipFile(path) as z:
                xml = z.read("docProps/core.xml").decode("utf-8", "replace")
            m = re.search(r"<dc:title>([^<]{3,})</dc:title>", xml)
            if m:
                return re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", m.group(1)).strip()[:120]
    except Exception:
        return None
    return None


def planejar_renomear_modo(p):
    modo = p["modo"]
    if not p.get("pastas"):
        raise ValueError("em qual pasta devo renomear os arquivos?")
    pasta = acoes.resolver_pasta(p["pastas"][0])
    if (m := acoes.protegido_escrita(pasta)):
        raise ValueError(f"não vou mexer nessa pasta: {m}")
    cands, lim, oc = acoes._escolher_arquivos(pasta, p.get("nome"), p.get("extensoes"), p.get("categoria"), p.get("conteudo"), p.get("recursivo"), True if not any(
        [p.get("nome"), p.get("extensoes"), p.get("categoria"), p.get("conteudo")]) else p.get("todos"))
    ign = {"protegidos": 0, "sem_mudanca": 0, "nome_invalido": 0, "ocultos_ou_sistema": oc, "sem_metadados": 0}
    por_pasta = {}
    for caminho, st in cands:
        por_pasta.setdefault(os.path.dirname(caminho), []).append((Path(caminho), st))
    itens, reserv, avisos = [], set(), []
    pref = (p.get("prefixo") or "")
    if modo == "numerar" and pref and pref[-1] not in " _-":
        pref += " "
    for pai, lista in por_pasta.items():
        lista.sort(key=lambda x: _natural(x[0].name))
        largura = max(3, len(str(len(lista))))
        for n, (f, st) in enumerate(lista, 1):
            if acoes.protegido_escrita(f):
                ign["protegidos"] += 1
                continue
            stem, suf = os.path.splitext(f.name)
            if modo == "numerar":
                novo_stem = f"{pref}{n:0{largura}d}" if pref else f"{n:0{largura}d} - {stem}"
            elif modo == "padronizar":
                novo_stem, suf = _stem_padronizado(stem), suf.lower()
            elif modo == "limpar":
                novo_stem = _stem_limpo(stem, p.get("sem_acentos"))
            else:  # metadados
                novo_stem = _meta_nome(str(f), suf.lower(), stem)
                if not novo_stem:
                    ign["sem_metadados"] += 1
                    continue
            try:
                novo = acoes.validar_nome(novo_stem + suf)
            except ValueError:
                ign["nome_invalido"] += 1
                continue
            if novo == f.name:
                ign["sem_mudanca"] += 1
                continue
            if os.path.normcase(novo) == os.path.normcase(f.name):
                reserv.add(os.path.normcase(str(f.with_name(novo))))
                final = novo
            else:
                final = acoes._nome_livre(f.parent, novo, reserv)
            itens.append({"de": str(f), "para": str(f.with_name(final)), "tipo": "arquivo", "tamanho": st.st_size})
    if not itens:
        raise ValueError("nenhum arquivo mudaria de nome" + (" (não achei metadados utilizáveis: fotos precisam de data EXIF, PDFs/Word de título)" if modo == "metadados" else ""))
    regra = {"numerar": "Numeração sequencial (ordem natural dos nomes: 2 antes de 10).", "padronizar": "Padrão: minúsculas, sem espaços (viram _), sem símbolos estranhos, extensão minúscula.",
             "limpar": "Remove caracteres especiais" + (" e acentos" if p.get("sem_acentos") else " (acentos ficam; diga «sem acentos» para tirá-los)") + ".",
             "metadados": "Nome vindo dos metadados: data da foto (EXIF) ou título do PDF/Word."}[modo]
    avisos.append(regra + " A extensão original é preservada.")
    if lim.incompleto:
        avisos.append("A pasta é grande: examinei só uma parte")
    return _plano(itens, [], ign, avisos, lim, executor="mover")


# ---- 18-23: compactação
def _nome_zip_unico(dest, nome, reserv):
    return acoes._nome_livre(dest, nome, reserv)


def _fontes_zip(p):
    pastas = [acoes.resolver_pasta(x) for x in p.get("pastas", [])]
    filtro = any(p.get(k) for k in ("nome", "extensoes", "categoria", "conteudo")) or p.get("todos")
    if p.get("origem"):
        return [_item(p["origem"], pastas[0] if pastas else None)], None
    if filtro and pastas:
        cands, lim, _ = acoes._escolher_arquivos(pastas[0], p.get("nome"), p.get("extensoes"), p.get("categoria"), p.get("conteudo"), p.get("recursivo"), p.get("todos"))
        return [Path(c) for c, _ in cands], lim
    if pastas:
        return pastas, None
    raise ValueError("diga o que compactar (ex.: «compacte a pasta Documentos/projeto»)")


def planejar_zip(p, nome_fixo=None, excluir=(), rotulo_log="Compactei"):
    fontes, lim = _fontes_zip(p)
    if not fontes:
        raise ValueError("não achei nada para compactar com esse pedido")
    dest = acoes.resolver_pasta(p["destino"], False, fontes[0].parent) if p.get("destino") else fontes[0].parent
    acoes._checar_pasta_alteravel(dest, "a pasta de destino")
    for s in fontes:
        if s.is_dir() and acoes._sob(dest, s) and not nome_fixo:
            raise ValueError("a pasta de destino está dentro da pasta que será compactada; escolha outro destino")
        if s.is_symlink():
            raise ValueError(f"«{s.name}» é um atalho/link; compacte a pasta de verdade")
    grupos = [[s] for s in fontes] if (p.get("cada") and len(fontes) > 1) else [fontes]
    itens, reserv, avisos = [], set(), []
    for g in grupos:
        if nome_fixo:
            nome = nome_fixo
        elif len(g) == 1:
            nome = g[0].name + ".zip" if g[0].is_dir() else os.path.splitext(g[0].name)[0] + ".zip"
        else:
            nome = f"{g[0].parent.name or 'arquivos'}_{datetime.now():%Y-%m-%d}.zip"
        total = sum(_tam(s) for s in g)
        final = _nome_zip_unico(dest, nome, reserv)
        itens.append({"de": g[0].name if len(g) == 1 else f"{len(g)} itens de {g[0].parent}", "para": str(dest / final), "tipo": "zip", "tamanho": total,
                      "fontes": [str(s) for s in g], "excluir": sorted(excluir)})
    soma = sum(i["tamanho"] for i in itens)
    livre = _espaco_livre(dest)
    if soma > livre:
        raise ValueError(f"não há espaço para compactar: {_b(soma)} de dados e {_b(livre)} livres no destino")
    avisos.append(f"Cria {len(itens)} arquivo(s) .zip. Os originais não são alterados. Confiro a integridade do zip depois de criar." + (f" Fora do zip: {', '.join(sorted(excluir))}." if excluir else ""))
    return _plano(itens, acoes._pastas_a_criar([dest]), {}, avisos, lim, importante=soma > 2 ** 30, executor="zip", rotulo_log=rotulo_log)


def _zipar(fontes, tmp, excluir):
    puladas = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True, strict_timestamps=False) as z:
        for s in map(Path, fontes):
            if s.is_file():
                z.write(s, s.name)
                continue
            for dp, dns, fns in os.walk(s, followlinks=False):
                dns[:] = [d for d in dns if d.lower() not in excluir and not os.path.islink(os.path.join(dp, d))]
                rel = os.path.relpath(dp, s.parent)
                if not fns and not dns:
                    z.write(dp, rel + "/")
                for fn in fns:
                    f = os.path.join(dp, fn)
                    if os.path.islink(f) or os.path.abspath(f) == os.path.abspath(tmp):
                        continue
                    try:
                        z.write(f, os.path.join(rel, fn))
                    except OSError:
                        puladas += 1
    return puladas


def _executar_zip(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas, feitos, reserv = [], [], set()
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        extra = ""
        for it in calc["itens"]:
            dst = Path(it["para"])
            tmp = None
            try:
                if (m := acoes.protegido_escrita(dst.parent)):
                    raise ValueError(f"não mexo: {m}")
                for f in it["fontes"]:
                    if not os.path.lexists(f):
                        raise ValueError(f"«{os.path.basename(f)}» não está mais lá")
                final = dst.parent / acoes._nome_livre(dst.parent, dst.name, reserv)
                tmp = final.with_name(final.name + ".assistente.part")
                puladas = _zipar(it["fontes"], tmp, {x.lower() for x in it.get("excluir", [])})
                with zipfile.ZipFile(tmp) as z:
                    if z.testzip() is not None:
                        raise ValueError("o zip saiu com erro; descartei")
                os.rename(tmp, final)
                feitos.append(str(final))
                if puladas:
                    falhas.append({"caminho": str(final), "erro": f"{puladas} arquivo(s) em uso ficaram de fora"})
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                falhas.append({"caminho": it["de"], "erro": _msg(e)})
                if tmp and tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        if not feitos:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = acoes._registrar("compactar", calc.get("rotulo_log", "Compactei") + f" {len(feitos)} arquivo(s) .zip" + extra, {"tipo": "criados", "itens": feitos, "pastas_criadas": criadas}, n=len(feitos))
        return _resposta(e, len(feitos), criadas, falhas)


def _nome_entrada_seguro(nome):
    n = nome.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n) or ".." in n.split("/") or "\x00" in n:
        return False
    if WIN and ":" in n:
        return False
    return True


def _listar_compactado(arq):
    """[(nome, tamanho_descompactado, é_pasta)], tamanho do arquivo compactado. Levanta ValueError se não consigo ou se parece perigoso."""
    suf = arq.suffix.lower()
    nome_l = arq.name.lower()
    ent = []
    if suf == ".zip":
        try:
            with zipfile.ZipFile(arq) as z:
                ent = [(i.filename, i.file_size, i.is_dir()) for i in z.infolist()]
        except zipfile.BadZipFile:
            raise ValueError("o zip está danificado ou não é um zip de verdade")
    elif nome_l.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".gz", ".bz2", ".xz")):
        if suf in (".gz", ".bz2", ".xz") and not nome_l.endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
            return [(arq.stem, arq.stat().st_size * 3, False)], arq.stat().st_size
        try:
            with tarfile.open(arq) as t:
                ent = [(m.name, m.size if m.isfile() else 0, m.isdir()) for m in t.getmembers() if m.isfile() or m.isdir()]
        except tarfile.TarError:
            raise ValueError("o arquivo tar está danificado")
    elif suf in (".7z", ".rar"):
        ex = _ferramenta_7z()
        if not ex:
            raise ValueError(f"para extrair {suf} preciso do 7-Zip (gratuito, https://www.7-zip.org). Instale e peça de novo")
        r = subprocess.run([ex, "l", "-slt", "-y", "--", str(arq)], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, errors="replace")
        if r.returncode not in (0, 1):
            raise ValueError("não consegui ler o arquivo (danificado ou com senha)")
        bloco, depois = {}, False
        for linha in r.stdout.splitlines():
            if linha.startswith("----------"):
                depois = True
                continue
            if not depois:
                continue
            if not linha.strip():
                if bloco.get("Path"):
                    ent.append((bloco["Path"], int(bloco.get("Size") or 0), "D" in bloco.get("Attributes", "") and bloco.get("Folder") == "+" or bloco.get("Folder") == "+"))
                bloco = {}
            elif " = " in linha:
                k, v = linha.split(" = ", 1)
                bloco[k.strip()] = v.strip()
        if bloco.get("Path"):
            ent.append((bloco["Path"], int(bloco.get("Size") or 0), bloco.get("Folder") == "+"))
    else:
        raise ValueError("não conheço esse tipo de arquivo compactado (aceito .zip, .tar/.gz/.bz2/.xz, .7z e .rar)")
    if any(not _nome_entrada_seguro(n) for n, _, _ in ent):
        raise ValueError("o arquivo compactado tem caminhos suspeitos (tentaria gravar fora da pasta de destino); não vou extrair")
    return ent, arq.stat().st_size


def planejar_extrair(p):
    if not p.get("origem"):
        raise ValueError("qual arquivo compactado devo extrair? (ex.: «extraia o arquivo fotos.zip de Downloads»)")
    pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
    arq = _item(p["origem"], pasta)
    if not arq.is_file():
        raise ValueError("isso não é um arquivo compactado")
    ent, comp = _listar_compactado(arq)
    total = sum(t for _, t, _ in ent)
    if total > MAX_EXTRAIR or (total > 2 ** 30 and total / max(comp, 1) > 200):
        raise ValueError(f"recuso extrair: o conteúdo seria de {_b(total)} (parece um «zip bomba» ou é grande demais)")
    base = acoes.resolver_pasta(p["destino"], False, arq.parent) if p.get("destino") else arq.parent
    acoes._checar_pasta_alteravel(base, "a pasta de destino")
    nome = arq.name
    for suf in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if nome.lower().endswith(suf):
            nome = nome[:-len(suf)]
            break
    else:
        nome = os.path.splitext(nome)[0]
    final = base / acoes._nome_livre(base, nome or "extraido", set())
    livre = _espaco_livre(base)
    if total * 1.05 > livre:
        raise ValueError(f"não há espaço: precisa de {_b(total)} e há só {_b(livre)} livres")
    n_arqs = sum(1 for _, _, d in ent if not d)
    avisos = [f"Vou extrair {n_arqs} arquivo(s) ({_b(total)}) para uma pasta NOVA «{final.name}»: nada se mistura com o que já existe. O compactado original fica onde está."]
    return _plano([{"de": str(arq), "para": str(final), "tipo": "pasta", "tamanho": total}], acoes._pastas_a_criar([base]), {}, avisos, None, importante=total > 2 ** 30, executor="extrair")


def _extrair_zip(arq, tmp):
    with zipfile.ZipFile(arq) as z:
        try:
            for i in z.infolist():
                if not _nome_entrada_seguro(i.filename):
                    raise ValueError("caminho suspeito dentro do zip")
                z.extract(i, tmp)
        except RuntimeError:
            raise ValueError("o arquivo está protegido por senha; não consigo extrair")


def _extrair_tar(arq, tmp):
    if arq.suffix.lower() in (".gz", ".bz2", ".xz") and not arq.name.lower().endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        import bz2
        import gzip
        import lzma
        abre = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}[arq.suffix.lower()]
        with abre(arq, "rb") as o, open(tmp / arq.stem, "wb") as d:
            shutil.copyfileobj(o, d)
        return
    with tarfile.open(arq) as t:
        for m in t:
            if not _nome_entrada_seguro(m.name):
                raise ValueError("caminho suspeito dentro do arquivo")
            alvo = tmp / m.name
            if m.isdir():
                alvo.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                alvo.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(m) as o, open(alvo, "wb") as d:
                    shutil.copyfileobj(o, d)


def _extrair_7z(arq, tmp):
    ex = _ferramenta_7z()
    if not ex:
        raise ValueError("preciso do 7-Zip (gratuito) para extrair esse tipo")
    r = subprocess.run([ex, "x", "-y", f"-o{tmp}", "--", str(arq)], capture_output=True, text=True, timeout=3600, stdin=subprocess.DEVNULL, errors="replace",
                       **({"creationflags": 0x08000000} if WIN else {}))
    if r.returncode not in (0, 1):
        raise ValueError("o 7-Zip não conseguiu extrair (arquivo danificado ou com senha)")


def _conferir_extraido(tmp):
    raiz = os.path.realpath(tmp)
    for dp, dns, fns in os.walk(tmp):
        for n in [*dns, *fns]:
            f = os.path.join(dp, n)
            if os.path.islink(f) or not os.path.realpath(f).startswith(raiz + os.sep):
                raise ValueError("a extração criou atalhos/links suspeitos; descartei tudo")


def _executar_extrair(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas, feitos = [], []
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        it = calc["itens"][0]
        arq, dst = Path(it["de"]), Path(it["para"])
        tmp = Path(str(dst) + ".assistente.part")
        try:
            if not arq.is_file():
                raise ValueError("o arquivo compactado não está mais lá")
            if (m := acoes.protegido_escrita(dst.parent)):
                raise ValueError(f"não mexo: {m}")
            final = dst.parent / acoes._nome_livre(dst.parent, dst.name, set())
            tmp.mkdir()
            suf = arq.suffix.lower()
            if suf == ".zip":
                _extrair_zip(arq, tmp)
            elif suf in (".7z", ".rar"):
                _extrair_7z(arq, tmp)
            else:
                _extrair_tar(arq, tmp)
            _conferir_extraido(tmp)
            os.rename(tmp, final)
            feitos.append(str(final))
        except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError, subprocess.SubprocessError) as e:
            falhas.append({"caminho": arq.name, "erro": _msg(e)})
            if str(tmp).endswith(".assistente.part") and tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        if not feitos:
            raise ValueError(falhas[0]["erro"])
        e = acoes._registrar("extrair", f"Extraí {arq.name} para {feitos[0]}", {"tipo": "criados", "itens": feitos, "pastas_criadas": criadas}, n=1)
        return _resposta(e, 1, criadas, falhas)


def planejar_dividir(p):
    if not p.get("origem"):
        raise ValueError("qual arquivo devo dividir? (ex.: «divida backup.zip em partes de 100 MB»)")
    mb = p.get("parte_mb")
    if not mb or mb < 1:
        raise ValueError("em partes de quantos MB? (ex.: «divida backup.zip em partes de 100 MB»)")
    pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
    arq = _item(p["origem"], pasta)
    if not arq.is_file():
        raise ValueError("só divido arquivos (não pastas): compacte a pasta primeiro")
    tam = arq.stat().st_size
    parte = int(mb * 2 ** 20)
    n = -(-tam // parte)
    if n < 2:
        raise ValueError(f"o arquivo tem {_b(tam)}, menor que uma parte de {mb:g} MB")
    if n > LIMITE_PARTES:
        raise ValueError(f"seriam {n} partes; o máximo é {LIMITE_PARTES}. Use partes maiores")
    acoes._checar_pasta_alteravel(arq.parent, "a pasta do arquivo")
    final = arq.parent / acoes._nome_livre(arq.parent, arq.name + "_partes", set())
    if _espaco_livre(arq.parent) < tam * 1.05:
        raise ValueError("não há espaço livre suficiente para as partes")
    avisos = [f"Divide em {n} partes de até {mb:g} MB numa pasta nova «{final.name}» ({arq.name}.001, .002...). O original não é alterado. "
              "Para juntar depois: abra a .001 no 7-Zip (se for zip/7z) ou use «copy /b» no Windows."]
    return _plano([{"de": str(arq), "para": str(final), "tipo": "pasta", "tamanho": tam, "parte": parte, "partes": n}], [], {}, avisos, None, executor="dividir")


def _executar_dividir(calc, texto, tipo_log):
    with acoes._op_lock:
        it = calc["itens"][0]
        arq, dst, parte = Path(it["de"]), Path(it["para"]), it["parte"]
        tmp = Path(str(dst) + ".assistente.part")
        try:
            if not arq.is_file():
                raise ValueError("o arquivo não está mais lá")
            if (m := acoes.protegido_escrita(dst.parent)):
                raise ValueError(f"não mexo: {m}")
            final = dst.parent / acoes._nome_livre(dst.parent, dst.name, set())
            tmp.mkdir()
            n = 0
            with open(arq, "rb") as f:
                while True:
                    restante, n = parte, n + 1
                    escreveu = False
                    with open(tmp / f"{arq.name}.{n:03d}", "wb") as o:
                        while restante > 0:
                            bloco = f.read(min(8 * 2 ** 20, restante))
                            if not bloco:
                                break
                            o.write(bloco)
                            restante -= len(bloco)
                            escreveu = True
                    if not escreveu:
                        (tmp / f"{arq.name}.{n:03d}").unlink()
                        n -= 1
                        break
            os.rename(tmp, final)
        except (OSError, ValueError) as e:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
            raise ValueError(_msg(e))
        e = acoes._registrar("dividir", f"Dividi {arq.name} em {n} partes", {"tipo": "criados", "itens": [str(final)], "pastas_criadas": []}, n=n)
        return _resposta(e, n, [], [])


# ---- 38: atalhos
def planejar_atalho(p):
    if not p.get("origem"):
        raise ValueError("de qual arquivo, pasta ou programa devo criar o atalho?")
    pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
    alvo = _item(p["origem"], pasta)
    onde = acoes.resolver_pasta(p["destino"], False, alvo.parent) if p.get("destino") else acoes.pastas_conhecidas().get("area de trabalho")
    if not onde:
        raise ValueError("não achei a Área de Trabalho; diga em qual pasta criar o atalho")
    acoes._checar_pasta_alteravel(onde, "a pasta do atalho")
    nome = (alvo.stem if alvo.is_file() else alvo.name) + (".lnk" if WIN else "")
    final = onde / acoes._nome_livre(onde, nome, set())
    avisos = ["Cria só o atalho; o original não é alterado." + ("" if WIN else " (fora do Windows crio um link simbólico)")]
    return _plano([{"de": str(alvo), "para": str(final), "tipo": "arquivo", "tamanho": None}], acoes._pastas_a_criar([onde]), {}, avisos, None, executor="atalho")


def _executar_atalho(calc, texto, tipo_log):
    with acoes._op_lock:
        falhas = []
        criadas = _criar_pastas(calc["pastas_novas"], falhas)
        it = calc["itens"][0]
        alvo, lnk = Path(it["de"]), Path(it["para"])
        if not os.path.lexists(alvo):
            raise ValueError("o original não está mais lá")
        if (m := acoes.protegido_escrita(lnk.parent)):
            raise ValueError(f"não mexo: {m}")
        final = lnk.parent / acoes._nome_livre(lnk.parent, lnk.name, set())
        if WIN:
            script = "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ABBA_LNK);$s.TargetPath=$env:ABBA_ALVO;$s.WorkingDirectory=$env:ABBA_DIR;$s.Save()"
            env = {**os.environ, "ABBA_LNK": str(final), "ABBA_ALVO": str(alvo), "ABBA_DIR": str(alvo if alvo.is_dir() else alvo.parent)}
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=30, env=env, creationflags=0x08000000)
            if r.returncode != 0 or not final.exists():
                raise ValueError("o Windows não deixou criar o atalho")
        else:
            os.symlink(alvo, final)
        e = acoes._registrar("atalho", f"Criei o atalho {final.name} em {final.parent}", {"tipo": "criados", "itens": [str(final)], "pastas_criadas": criadas}, n=1)
        return _resposta(e, 1, criadas, falhas)


# ---- 37: abrir programas e documentos (só alvos seguros, executa na hora)
def _pastas_menu_iniciar():
    out = []
    for v in ("ProgramData", "APPDATA"):
        if os.environ.get(v):
            out.append(Path(os.environ[v]) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [x for x in out if x.is_dir()]


def _abrir_caminho(c):
    if WIN:
        os.startfile(str(c))  # noqa
    else:
        subprocess.Popen(["xdg-open", str(c)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def abrir_alvo(ref):
    alvo = _norm(ref).strip()
    if alvo in PROGRAMAS_SEGUROS:
        if not WIN:
            raise ValueError("esse programa só existe no Windows")
        subprocess.Popen([PROGRAMAS_SEGUROS[alvo]], creationflags=0x08000000)
        return f"Abri {ref}"
    try:
        c = acoes.resolver_item(ref)
    except ValueError:
        c = None
    if c is not None:
        if c.is_dir():
            _abrir_caminho(c)
            return f"Abri a pasta {c}"
        if c.suffix.lower() in NAO_ABRIR:
            raise ValueError(f"por segurança não abro arquivos {c.suffix} direto; use o botão «Abrir local» e abra você mesmo")
        _abrir_caminho(c)
        return f"Abri {c.name}"
    achados = {}
    for base in _pastas_menu_iniciar():
        for lnk in base.rglob("*.lnk"):
            n = _norm(lnk.stem)
            if n == alvo or (len(alvo) >= 3 and re.search(r"\b" + re.escape(alvo) + r"\b", n)):
                achados[lnk.stem] = lnk
    if len(achados) == 1:
        _abrir_caminho(next(iter(achados.values())))
        return f"Abri {next(iter(achados))}"
    if len(achados) > 1:
        exato = [l for n, l in achados.items() if _norm(n) == alvo]
        if len(exato) == 1:
            _abrir_caminho(exato[0])
            return f"Abri {exato[0].stem}"
        raise ValueError("há mais de um programa com esse nome: " + ", ".join(sorted(achados)[:8]) + ". Diga o nome completo")
    raise ValueError(f"não achei um programa ou arquivo chamado «{ref}». Diga o nome como aparece no menu Iniciar ou o endereço completo")


# ---- 49: backup de projeto
def planejar_backup(p):
    pasta = _pasta_unica(p, "o projeto ou pasta")
    nome = f"{pasta.name}_backup_{datetime.now():%Y-%m-%d_%H%M}.zip"
    if p.get("destino"):
        dest = acoes.resolver_pasta(p["destino"], False, pasta.parent)
    else:
        docs = acoes.pastas_conhecidas().get("documentos")
        dest = (docs or pasta.parent) / "Backups ABBA"
    if acoes._sob(dest, pasta):
        raise ValueError("o destino do backup não pode ficar dentro da própria pasta; escolha outro")
    acoes._checar_pasta_alteravel(dest, "a pasta de backup")
    tam = tamanho_pasta(pasta, 8)[0]
    if tam > _espaco_livre(dest):
        raise ValueError(f"não há espaço para o backup ({_b(tam)} de dados)")
    final = dest / acoes._nome_livre(dest, nome, set())
    itens = [{"de": pasta.name, "para": str(final), "tipo": "zip", "tamanho": tam, "fontes": [str(pasta)], "excluir": sorted(EXCLUIR_BACKUP)}]
    avisos = [f"Backup compactado de «{pasta.name}» ({_b(tam)} antes de compactar) em «{dest}». Fica de fora só o que se recria sozinho ({', '.join(sorted(EXCLUIR_BACKUP))}); o histórico .git entra. "
              "Confiro a integridade depois."]
    return _plano(itens, acoes._pastas_a_criar([dest]), {}, avisos, None, executor="zip", rotulo_log="Fiz backup:")


# ---- 46: documentação (cria um arquivo novo na pasta do projeto)
def planejar_documentacao(p):
    pasta = _pasta_unica(p, "o projeto")
    acoes._checar_pasta_alteravel(pasta, "a pasta do projeto")
    md, n_mod, n_fun = gerar_markdown(pasta)
    if n_mod == 0 and "Outros arquivos de código" not in md:
        raise ValueError("não encontrei código nessa pasta para documentar")
    final = pasta / acoes._nome_livre(pasta, "DOCUMENTACAO.md", set())
    avisos = [f"Crio um arquivo novo «{final.name}» na pasta do projeto: {n_mod} módulo(s) Python e {n_fun} função(ões)/método(s) públicos, com descrições tiradas dos docstrings. Nada do seu código é alterado.",
              "Início do texto: " + " ".join(md.split())[:260] + "…"]
    return _plano([{"de": str(pasta), "para": str(final), "tipo": "arquivo", "tamanho": len(md.encode("utf-8"))}], [], {}, avisos, None, executor="documentacao", conteudo=md)


def _executar_documentacao(calc, texto, tipo_log):
    with acoes._op_lock:
        it = calc["itens"][0]
        dst = Path(it["para"])
        if (m := acoes.protegido_escrita(dst.parent)):
            raise ValueError(f"não mexo: {m}")
        final = dst.parent / acoes._nome_livre(dst.parent, dst.name, set())
        with open(final, "x", encoding="utf-8") as f:
            f.write(calc["conteudo"])
        e = acoes._registrar("documentacao", f"Gerei a documentação {final.name} em {final.parent}", {"tipo": "criados", "itens": [str(final)], "pastas_criadas": []}, n=1)
        return _resposta(e, 1, [], [])


# ---- pastas autorizadas
def planejar_autorizar(p):
    ref = p.get("origem") or (p["pastas"][0] if p.get("pastas") else None)
    if not ref:
        raise ValueError("qual pasta devo autorizar? (ex.: «autorize a pasta D:\\Projetos\\App»)")
    pasta = acoes.resolver_pasta(ref)
    if pasta.parent == pasta:
        raise ValueError("não autorizo um disco inteiro; escolha uma pasta")
    if acoes.dentro_autorizadas(pasta):
        raise ValueError("essa pasta já está autorizada (ela fica dentro da sua pasta pessoal ou de uma pasta já liberada)")
    if (m := acoes._protegido_escrita_base(pasta)) and m != "é a raiz de um disco":
        raise ValueError(f"não posso autorizar essa pasta: {m}")
    avisos = ["Depois disso o ABBA poderá copiar, mover, renomear e mandar para a quarentena arquivos dessa pasta e das de dentro dela (sempre com prévia e confirmação). Dá para desfazer."]
    return _plano([{"de": str(pasta), "para": "(autorizar pasta)", "tipo": "pasta", "tamanho": None}], [], {}, avisos, None, importante=True, executor="autorizar")


def _executar_autorizar(calc, texto, tipo_log):
    e = acoes.autorizar_pasta(calc["itens"][0]["de"])
    return {"id": e["id"], "texto": e["texto"], "feitos": 1, "pastas_criadas": 0, "falhas": [], "total_falhas": 0, "pode_desfazer": True}


# ------------------------------------------------------------------ despachantes usados pelo agente.py
_PLANOS = {"copiar": (planejar_copiar, "Copiar {n} item(ns)", "Copiei {n} item(ns)", "copiar"),
           "apagar": (planejar_apagar, "Enviar {n} item(ns) para a quarentena", None, "apagar"),
           "restaurar": (planejar_restaurar, "Restaurar {n} item(ns) da quarentena", "Restaurei {n} item(ns) da quarentena", "restaurar"),
           "mesclar": (planejar_mesclar, "Mesclar pastas ({n} arquivo(s))", "Mesclei pastas ({n} arquivo(s))", "mesclar"),
           "remover_pastas_vazias": (planejar_remover_pastas_vazias, "Remover {n} pasta(s) vazia(s)", "Removi {n} pasta(s) vazia(s)", "pastas_vazias"),
           "apagar_temporarios": (planejar_apagar_temporarios, "Enviar {n} arquivo(s) temporário(s) para a quarentena", None, "temporarios"),
           "limpar_temp": (planejar_limpar_temp, "Limpar temporários do Windows", None, "limpeza"),
           "zip": (planejar_zip, "Compactar em {n} arquivo(s) .zip", "Compactei {n} arquivo(s) .zip", "compactar"),
           "extrair": (planejar_extrair, "Extrair arquivo compactado", None, "extrair"),
           "dividir": (planejar_dividir, "Dividir arquivo em partes", None, "dividir"),
           "atalho": (planejar_atalho, "Criar atalho", None, "atalho"),
           "backup": (planejar_backup, "Fazer backup compactado", "Fiz backup {n}", "compactar"),
           "documentacao": (planejar_documentacao, "Gerar documentação do projeto", None, "documentacao"),
           "autorizar": (planejar_autorizar, "Autorizar pasta", None, "autorizacao")}
_EXECUTORES = {"copiar": _executar_copiar, "quarentena": _executar_quarentena, "restaurar": _executar_restaurar, "mesclar": _executar_mesclar,
               "pastas_vazias": _executar_pastas_vazias, "limpar_temp": _executar_limpar_temp, "zip": _executar_zip, "extrair": _executar_extrair,
               "dividir": _executar_dividir, "atalho": _executar_atalho, "documentacao": _executar_documentacao, "autorizar": _executar_autorizar}


def planejar(p):
    """Instrução validada -> {"resumo", "calc", "texto_log", "tipo_log"} (como agente._planejar). Nada muda no disco."""
    op = p["operacao"]
    if op == "renomear" and p.get("modo"):
        calc = planejar_renomear_modo(p)
        return {"resumo": f"Renomear {len(calc['itens'])} item(ns) ({p['modo']})", "calc": calc, "texto_log": "Renomeei {n} item(ns)", "tipo_log": "renomear"}
    fn, rot, texto_log, tipo = _PLANOS[op]
    calc = fn(p)
    n = len(calc["itens"]) or len(calc["pastas_novas"])
    return {"resumo": rot.format(n=n), "calc": calc, "texto_log": texto_log, "tipo_log": tipo}


def executar(calc, texto_log, tipo_log):
    """Executa um plano JÁ APROVADO de uma operação nova (agente.executar_plano chama aqui)."""
    ex = calc.get("executor", "mover")
    if ex == "mover":
        return acoes.executar_lote(calc["itens"], calc["pastas_novas"], texto_log, tipo_log)
    return _EXECUTORES[ex](calc, texto_log or "{n} item(ns)", tipo_log)


def eh_operacao_nova(op):
    return op in NOVAS_LEITURAS or op in NOVAS_ALTERACOES


def ler(p, texto=""):
    """Operações novas que só olham: {"resumo", "resultado"} (como agente._ler; o agente acrescenta os caminhos)."""
    op = p["operacao"]
    if op == "espaco_disco":
        r = espaco_disco()
        return {"resumo": f"Espaço livre: {_b(r['livre_total'])} somando {r['total']} unidade(s)", "resultado": r}
    if op == "info_sistema":
        return {"resumo": "Informações do computador", "resultado": info_sistema()}
    if op == "processos":
        r = processos()
        return {"resumo": "Programas que mais consomem agora (agrupados por nome)", "resultado": r}
    if op == "programas":
        r = programas_instalados()
        return {"resumo": f"Programas instalados: {r['total']}", "resultado": r}
    if op == "quarentena":
        r = listar_quarentena()
        return {"resumo": f"Na quarentena: {r['total']} item(ns). Para trazer um de volta: «restaure NOME»", "resultado": r}
    if op == "autorizadas":
        ls = [_linha(str(x), "autorizada") for x in acoes.autorizadas()]
        return {"resumo": "Pastas onde o ABBA pode alterar arquivos (sempre com prévia e confirmação)", "resultado": {"linhas": ls, "total": len(ls)}}
    if op == "abrir":
        if not p.get("origem"):
            raise ValueError("o que devo abrir? Diga o nome do programa, do arquivo ou o endereço da pasta")
        if texto and _norm(p["origem"]) not in _norm(texto):
            raise ValueError("não entendi o que abrir; diga o nome do programa ou o endereço completo")
        msg = abrir_alvo(p["origem"])
        return {"resumo": msg, "resultado": {"linhas": [], "total": 0}}
    if op == "comparar":
        if not (p.get("origem") and p.get("destino")):
            raise ValueError("diga os dois arquivos ou pastas: «compare A com B»")
        pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
        r = comparar(_item(p["origem"], pasta), _item(p["destino"], pasta))
        return {"resumo": f"Comparação de {p['origem']} com {p['destino']}", "resultado": r}
    if op in ("estrutura_projeto", "dependencias", "bibliotecas", "funcoes_nao_usadas", "erros_codigo"):
        pasta = _pasta_unica(p, "o projeto")
        fn = {"estrutura_projeto": estrutura_projeto, "dependencias": dependencias, "bibliotecas": bibliotecas, "funcoes_nao_usadas": funcoes_nao_usadas, "erros_codigo": erros_codigo}[op]
        r = fn(pasta)
        rot = {"estrutura_projeto": "Estrutura de", "dependencias": "Dependências de", "bibliotecas": "Bibliotecas usadas em", "funcoes_nao_usadas": "Funções aparentemente não usadas em",
               "erros_codigo": "Possíveis erros em"}[op]
        return {"resumo": f"{rot} {pasta.name}: {r.get('total', 0)} item(ns)" if op not in ("estrutura_projeto", "bibliotecas") else f"{rot} {pasta.name}", "resultado": r}
    if op == "resumir_pdf":
        pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
        if p.get("origem"):
            arq = _item(p["origem"], pasta)
        elif p.get("nome"):
            raizes, padrao = _raizes(p)
            r = acoes.buscar_arquivos(raizes, p["nome"], ["pdf"], padrao=padrao)
            if not r["itens"]:
                raise ValueError(f"não achei um PDF com «{p['nome']}» no nome")
            if len(r["itens"]) > 1:
                return {"resumo": f"Achei {len(r['itens'])} PDFs com esse nome; diga o endereço completo do que quer resumir", "resultado": r}
            arq = Path(r["itens"][0]["caminho"])
        else:
            raise ValueError("qual PDF devo resumir? Diga o nome ou o endereço")
        return {"resumo": f"Resumo de {arq.name}", "resultado": resumir_pdf(arq)}
    if op == "identificar":
        if p.get("origem") and not os.path.isdir(os.path.expandvars(p["origem"])):
            pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
            arq = _item(p["origem"], pasta)
            return {"resumo": f"Identificação de {arq.name}", "resultado": identificar(arquivo=arq)}
        raizes, padrao = _raizes({"pastas": p.get("pastas") or ([p["origem"]] if p.get("origem") else [])})
        r = identificar(raizes, padrao=padrao)
        return {"resumo": f"Arquivos cujo conteúdo não combina com a extensão: {r['total']}", "resultado": r}
    if op == "verificar_compactados":
        if p.get("origem"):
            pasta = acoes.resolver_pasta(p["pastas"][0]) if p.get("pastas") else None
            arq = _item(p["origem"], pasta)
            if arq.is_file():
                r = verificar_compactados(arquivo=arq)
                return {"resumo": f"Verificação de {arq.name}", "resultado": r}
        raizes, padrao = _raizes(p)
        r = verificar_compactados(raizes, padrao=padrao)
        return {"resumo": f"Arquivos compactados verificados: {r['total']} ({r['danificados']} com problema)", "resultado": r}
    # as demais precisam de pastas (ou usam a pessoal)
    raizes, padrao = _raizes(p)
    onde = ", ".join(map(str, raizes)) if not padrao else f"sua pasta pessoal ({raizes[0]})"
    if op == "recentes":
        r = recentes(raizes, p.get("periodo"), p.get("dias"), p.get("extensoes"), p.get("categoria"), p.get("nome"), padrao)
        filtro = ", ".join(x for x in [("tipo " + "/".join("." + e for e in p["extensoes"])) if p.get("extensoes") else "", ("categoria " + p["categoria"]) if p.get("categoria") else ""] if x)
        return {"resumo": f"Arquivos {filtro + ' ' if filtro else ''}que chegaram ou mudaram {r['periodo']} em {onde}: {r['total']}", "resultado": r}
    if op == "temporarios":
        r = temporarios(raizes, padrao)
        return {"resumo": f"Arquivos temporários em {onde}: {r['total']} ({_b(r['tamanho_total'])})", "resultado": r}
    if op == "pastas_vazias":
        r = pastas_vazias(raizes)
        return {"resumo": f"Pastas vazias em {onde}: {r['total']}. Para removê-las: «remova as pastas vazias»", "resultado": r}
    if op == "nomes_repetidos":
        r = nomes_repetidos(raizes, p.get("extensoes"), p.get("categoria"), padrao)
        return {"resumo": f"Nomes de arquivo repetidos em {onde}: {r['total_grupos']} nome(s)", "resultado": r}
    if op == "config_arquivos":
        r = config_arquivos(raizes, padrao)
        return {"resumo": f"Arquivos de configuração em {onde}: {r['total']}", "resultado": r}
    if op == "assunto":
        r = buscar_assunto(raizes, p.get("conteudo") or p.get("nome"), p.get("extensoes"), p.get("categoria"), padrao)
        return {"resumo": f"Documentos sobre «{' '.join(r['termos'])}» em {onde}: {r['total']}", "resultado": r}
    if op == "funcoes":
        r = achar_funcoes(raizes, p.get("nome"), p.get("extensoes"), p.get("categoria"), padrao)
        return {"resumo": f"Funções/classes «{p['nome']}» em {onde}: {r['total']}", "resultado": r}
    if op == "projetos_incompletos":
        r = projetos_incompletos(raizes, padrao)
        return {"resumo": f"Projetos que parecem incompletos em {onde}: {r['total']}", "resultado": r}
    if op == "agrupar":
        r = agrupar(raizes, padrao)
        return {"resumo": f"Arquivos agrupados por nome/projeto em {onde}: {r['total_grupos']} grupo(s)", "resultado": r}
    if op == "versoes_antigas":
        r = versoes_antigas(raizes, p.get("extensoes"), p.get("categoria"), padrao)
        return {"resumo": f"Documentos com várias versões em {onde}: {r['total_grupos']} grupo(s)", "resultado": r}
    if op == "imagens_semelhantes":
        r = imagens_semelhantes(raizes, padrao)
        return {"resumo": f"Grupos de imagens parecidas em {onde}: {r['total_grupos']}", "resultado": r}
    if op == "pastas_pesadas":
        r = pastas_pesadas(raizes)
        return {"resumo": f"Pastas que mais ocupam espaço em {onde}", "resultado": r}
    if op == "liberar_espaco":
        r = liberar_espaco(raizes if not padrao else [x for x in acoes.pastas_conhecidas().values()] or raizes, False)
        return {"resumo": "Onde dá para liberar espaço", "resultado": r}
    raise ValueError("não sei fazer isso ainda")


def faltando(p):
    """Pergunta que falta responder para as operações novas, ou None."""
    op = p["operacao"]
    tem_filtro = bool(p.get("nome") or p.get("extensoes") or p.get("categoria") or p.get("conteudo"))
    ref = p.get("origem") or p.get("pastas")
    if op == "copiar":
        if not ref:
            return "O que devo copiar? Diga o arquivo ou a pasta (ex.: «copie a pasta Documentos/meu_projeto»)."
        if not p.get("origem") and not (tem_filtro or p.get("todos")):
            return "Quais arquivos? Diga um tipo (ex.: PDFs), parte do nome, ou «todos os arquivos»."
    if op == "apagar":
        if not ref:
            return "O que devo apagar (mandar para a quarentena)? Diga o arquivo, ou a pasta e o tipo (ex.: «apague os .tmp de Downloads»)."
        if not p.get("origem") and not (tem_filtro or p.get("todos")):
            return "Quais arquivos? Diga um tipo, parte do nome, ou «todos os arquivos»."
    if op == "restaurar" and not (p.get("nome") or p.get("origem") or p.get("todos")):
        return "Qual arquivo devo restaurar da quarentena? Diga parte do nome (ex.: «restaure relatorio.pdf»)."
    if op == "mesclar" and not (p.get("origem") and p.get("destino")):
        return "Quais pastas devo mesclar? Diga as duas (ex.: «mescle a pasta Fotos 2023 com a pasta Fotos»: o conteúdo da primeira passa para a segunda)."
    if op == "zip" and not (p.get("origem") or p.get("pastas")):
        return "O que devo compactar? Diga a pasta ou os arquivos (ex.: «compacte a pasta Documentos/projeto»)."
    if op == "extrair" and not p.get("origem"):
        return "Qual arquivo compactado devo extrair? (ex.: «extraia fotos.zip de Downloads»)."
    if op == "dividir":
        if not p.get("origem"):
            return "Qual arquivo devo dividir? (ex.: «divida backup.zip em partes de 100 MB»)."
        if not p.get("parte_mb"):
            return "Em partes de quantos MB? (ex.: «em partes de 100 MB»)."
    if op == "atalho" and not p.get("origem"):
        return "De qual arquivo, pasta ou programa devo criar o atalho?"
    if op in ("backup", "documentacao", "estrutura_projeto", "dependencias", "bibliotecas", "funcoes_nao_usadas", "erros_codigo") and not ref:
        return "De qual projeto/pasta? (ex.: «Documentos/meu_projeto» ou um caminho completo)."
    if op == "funcoes" and not p.get("nome"):
        return "Qual o nome da função ou classe? (ex.: «função chamada buscar»)."
    if op == "assunto" and not (p.get("conteudo") or p.get("nome")):
        return "Sobre qual assunto? (ex.: «documentos sobre orçamento»)."
    if op == "comparar" and not (p.get("origem") and p.get("destino")):
        return "Quais dois arquivos ou pastas devo comparar? (ex.: «compare versao1.py com versao2.py»)."
    if op == "resumir_pdf" and not (p.get("origem") or p.get("nome")):
        return "Qual PDF devo resumir? Diga o nome ou o endereço."
    if op == "abrir" and not p.get("origem"):
        return "O que devo abrir? Diga o nome do programa, do arquivo ou da pasta."
    if op == "autorizar" and not ref:
        return "Qual pasta devo autorizar? (ex.: «autorize a pasta D:\\Projetos»)."
    if op == "renomear" and p.get("modo") and not p.get("pastas"):
        return "Em qual pasta devo renomear os arquivos?"
    if op == "renomear" and p.get("modo") == "numerar" and not p.get("pastas"):
        return "Em qual pasta devo numerar os arquivos?"
    return None
