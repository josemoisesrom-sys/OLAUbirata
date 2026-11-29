"""Mãos do assistente: o que ele FAZ no computador quando você não quer fazer.

Regras de segurança (valem para qualquer ação):
- nada é apagado de verdade, exceto arquivos temporários velhos: arquivos vão para a quarentena e
  configurações são guardadas no histórico, então quase tudo tem "Desfazer";
- nunca encerra nem isola nada que seja do Windows ou do próprio assistente;
- quem decide o que será feito é o servidor (ele guarda os achados); o navegador só diz "ação X no achado Y".
"""
import errno
import fnmatch
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

import psutil

import armazenamento
import organizador as org

WIN = sys.platform == "win32"
BASE = Path(__file__).resolve().parent
QUAR = armazenamento.quarentena()  # %APPDATA%\OLAUbirata\quarentena: fora da pasta do programa, sobrevive a atualizações
LOG = armazenamento.caminho(armazenamento.ARQ_LOG)
TOKEN = secrets.token_urlsafe(24)  # só páginas servidas por este servidor conseguem lê-lo e agir
RAIZ_WIN = Path(os.environ.get("SystemRoot", r"C:\Windows"))
CRITICOS = {"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
            "svchost.exe", "explorer.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe", "taskhostw.exe", "ctfmon.exe",
            "audiodg.exe", "msmpeng.exe", "nissrv.exe", "securityhealthservice.exe", "searchindexer.exe", "lsm.exe"}
SEGURAS_SETTINGS = {"ms-settings:network-proxy", "ms-settings:remotedesktop", "ms-settings:startupapps", "windowsdefender:",
                    "ms-settings:privacy-webcam", "ms-settings:privacy-microphone", "ms-settings:storagesense"}
_lock = threading.Lock()


def _sob(p, raiz):
    try:
        Path(p).resolve().relative_to(Path(raiz).resolve())
        return True
    except (ValueError, OSError):
        return False


def _novo_id():
    return time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


# ------------------------------------------------------------------ proteção
def protegido_caminho(caminho):
    """Motivo para NÃO mexer neste arquivo, ou None."""
    p = Path(caminho)
    if not p.is_absolute():
        return "endereço incompleto"
    if WIN and _sob(p, RAIZ_WIN):
        return "é um arquivo do Windows"
    if _sob(p, BASE) or _sob(p, armazenamento.PASTA):
        return "é um arquivo do próprio assistente"
    if p.parent == p or len(p.parts) < 3:
        return "é a raiz de um disco"
    return None


def protegido_processo(proc):
    pais = {EU for EU in [os.getpid()]} | {x.pid for x in psutil.Process().parents()}
    if proc.pid in pais:
        return "é o próprio assistente (ou quem o abriu)"
    try:
        nome, exe = (proc.name() or "").lower(), proc.exe() or ""
    except psutil.Error:
        return "não consegui identificar o programa"
    if nome in CRITICOS and (not WIN or not exe or _sob(exe, RAIZ_WIN)):
        return "é parte do Windows"
    if WIN and exe and _sob(exe, RAIZ_WIN / "System32"):
        return "é parte do Windows"
    return None


# ------------------------------------------------------------------ histórico
def _ler_log():
    try:
        return json.loads(LOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _gravar_log(lista):
    LOG.write_text(json.dumps(lista[-500:], ensure_ascii=False, indent=1), encoding="utf-8")


def _registrar(tipo, texto, desfazer=None, **extra):
    e = {"id": _novo_id(), "quando": datetime.now().strftime("%d/%m %H:%M:%S"), "tipo": tipo, "texto": texto,
         "desfazer": desfazer, "desfeito": False, **extra}
    with _lock:
        lista = _ler_log()
        lista.append(e)
        _gravar_log(lista)
    return e


def historico():
    return [{k: e.get(k) for k in ("id", "quando", "tipo", "texto", "desfeito")} | {"pode_desfazer": bool(e.get("desfazer")) and not e.get("desfeito")}
            for e in reversed(_ler_log())][:30]


def _esquecer(eid):
    with _lock:
        _gravar_log([e for e in _ler_log() if e["id"] != eid])


# ------------------------------------------------------------------ quarentena
def quarentenar(caminho, motivo=""):
    """Move o arquivo para a quarentena (renomeado, não executa mais). Dá para restaurar."""
    p = Path(caminho)
    if not p.is_file():
        raise ValueError("o arquivo não está mais lá (talvez já tenha sido movido)")
    if (m := protegido_caminho(p)):
        raise ValueError(f"não vou mexer nisso: {m}")
    try:
        h = org._sha256(p)
    except OSError:
        h = None
    QUAR.mkdir(exist_ok=True)
    eid = _novo_id()
    destino = QUAR / f"{eid}.quarentena"
    try:
        shutil.move(str(p), str(destino))
    except PermissionError:
        raise ValueError("o arquivo está em uso por um programa aberto: use 'Fechar e isolar' para fechar o programa primeiro")
    except OSError as e:
        raise ValueError(f"não consegui mover: {e.strerror or e}")
    return _registrar("quarentena", f"Isolei {p.name} (estava em {p.parent})",
                      {"tipo": "quarentena", "guardado": str(destino), "original": str(p)}, sha256=h, motivo=motivo)


# ------------------------------------------------------------------ processos
def exes_rodando(exe):
    alvo = os.path.normcase(os.path.abspath(exe))
    for p in psutil.process_iter(["pid", "exe"]):
        try:
            if p.info["exe"] and os.path.normcase(os.path.abspath(p.info["exe"])) == alvo:
                yield p
        except (psutil.Error, OSError):
            continue


def encerrar_exe(exe):
    """Fecha todos os processos desse programa (e os filhos). Não dá para desfazer, mas só fecha."""
    procs = list(exes_rodando(exe))
    if not procs:
        raise ValueError("esse programa já não está rodando")
    alvo = []
    for p in procs:
        if (m := protegido_processo(p)):
            raise ValueError(f"não vou encerrar {Path(exe).name}: {m}")
        alvo += [p] + p.children(recursive=True)
    vistos = {p.pid: p for p in alvo}.values()
    for p in vistos:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, vivos = psutil.wait_procs(list(vistos), timeout=3)
    for p in vivos:
        try:
            p.kill()
        except psutil.Error:
            pass
    return _registrar("encerrar", f"Fechei {Path(exe).name} ({len(procs)} processo(s))")


def isolar(exe, motivo=""):
    """Fecha o programa e move o arquivo dele para a quarentena."""
    if (m := protegido_caminho(exe)):
        raise ValueError(f"não vou mexer nisso: {m}")
    try:
        encerrar_exe(exe)
    except ValueError as e:
        if "já não está rodando" not in str(e):
            raise
    time.sleep(0.5)
    return quarentenar(exe, motivo)


# ------------------------------------------------------------------ inicialização
def exe_do_comando(cmd):
    """Caminho do programa dentro de uma linha de comando (com ou sem aspas)."""
    cmd = os.path.expandvars((cmd or "").strip())
    if cmd.startswith('"'):
        fim = cmd.find('"', 1)
        return cmd[1:fim] if fim > 0 else cmd[1:]
    m = re.match(r"(.+?\.(?:exe|bat|cmd|ps1|vbs|js|lnk|com|scr|dll|msi|jar))(\s|$)", cmd, re.I)
    return m.group(1) if m else cmd.split(" ")[0]


def _pastas_inicio():
    if not WIN:
        return [Path.home() / ".config" / "autostart"]
    return [Path(os.path.expandvars(p)) for p in (r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup",
                                                   r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs\Startup")]


def listar_inicio():
    """Tudo que liga junto com o computador, com a estrutura completa (para poder desativar com segurança)."""
    itens = []
    if WIN:
        import winreg
        for hive, rn in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
            for sub in (r"Software\Microsoft\Windows\CurrentVersion\Run", r"Software\Microsoft\Windows\CurrentVersion\RunOnce"):
                for vista in ((0, "64"), (winreg.KEY_WOW64_32KEY, "32")) if rn == "HKLM" else ((0, "64"),):
                    try:
                        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | vista[0]) as k:
                            for n in range(winreg.QueryInfoKey(k)[1]):
                                nome, val, tipo = winreg.EnumValue(k, n)
                                itens.append({"origem": "reg", "raiz": rn, "sub": sub, "vista": vista[1], "nome": nome,
                                              "comando": str(val), "tipo": tipo, "caminho": exe_do_comando(str(val))})
                    except OSError:
                        pass
    for pasta in _pastas_inicio():
        if pasta.is_dir():
            for f in pasta.iterdir():
                if f.is_file() and f.name.lower() != "desktop.ini":
                    itens.append({"origem": "pasta", "nome": f.name, "comando": str(f), "caminho": str(f)})
    return itens


def desativar_inicio(item):
    """Tira o programa da inicialização (o valor fica guardado no histórico: dá para religar)."""
    if item["origem"] == "pasta":
        f = Path(item["caminho"])
        if not f.is_file():
            raise ValueError("esse item de inicialização já não existe")
        QUAR.mkdir(exist_ok=True)
        eid = _novo_id()
        destino = QUAR / f"inicio-{eid}-{f.name}.quarentena"
        try:
            shutil.move(str(f), str(destino))
        except OSError as e:
            raise ValueError(f"não consegui desativar: {e.strerror or e}")
        return _registrar("inicio", f"Tirei {f.name} da inicialização",
                          {"tipo": "inicio_pasta", "guardado": str(destino), "original": str(f)})
    import winreg
    hive = winreg.HKEY_CURRENT_USER if item["raiz"] == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    vista = winreg.KEY_WOW64_32KEY if item.get("vista") == "32" else 0
    if item["tipo"] not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        raise ValueError("esse item tem um formato incomum; prefiro não mexer")
    try:
        with winreg.OpenKey(hive, item["sub"], 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE | vista) as k:
            valor, tipo = winreg.QueryValueEx(k, item["nome"])
            e = _registrar("inicio", f"Tirei {item['nome']} da inicialização",
                           {"tipo": "inicio_reg", "raiz": item["raiz"], "sub": item["sub"], "vista": item.get("vista"),
                            "nome": item["nome"], "valor": valor, "regtipo": tipo})
            try:
                winreg.DeleteValue(k, item["nome"])
            except OSError:
                _esquecer(e["id"])
                raise
    except PermissionError:
        raise ValueError("o Windows não deixou (precisa do assistente como administrador)")
    except FileNotFoundError:
        raise ValueError("esse item de inicialização já não existe")
    return e


# ------------------------------------------------------------------ outras correções (Windows)
def _ps(script, timeout=60):
    if not WIN:
        raise ValueError("isso só funciona no Windows")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                       errors="replace", timeout=timeout, creationflags=0x08000000)
    if r.returncode:
        raise ValueError((r.stderr or r.stdout or "o Windows recusou").strip().splitlines()[0][:200])
    return r.stdout


def _aspas(s):
    return "'" + str(s).replace("'", "''") + "'"


def desativar_tarefa(caminho_tarefa):
    """Desativa (não apaga) uma tarefa agendada."""
    pasta, _, nome = caminho_tarefa.rpartition("\\")
    _ps(f"Disable-ScheduledTask -TaskPath {_aspas(pasta + chr(92))} -TaskName {_aspas(nome)} | Out-Null")
    return _registrar("tarefa", f"Desativei a tarefa agendada {nome}", {"tipo": "tarefa", "caminho": caminho_tarefa})


def remover_exclusao_defender(tipo, valor):
    """Tira uma exclusão do Windows Defender (malware costuma se adicionar lá para não ser visto)."""
    cmd = {"caminho": "ExclusionPath", "processo": "ExclusionProcess", "extensao": "ExclusionExtension"}[tipo]
    _ps(f"Remove-MpPreference -{cmd} {_aspas(valor)}")
    return _registrar("defender", f"Tirei {valor} da lista de exclusões do Defender", {"tipo": "exclusao", "campo": cmd, "valor": valor})


def corrigir_hosts(linhas_ruins):
    """Comenta no arquivo hosts as linhas suspeitas (guarda o original para desfazer)."""
    hosts = RAIZ_WIN / "System32" / "drivers" / "etc" / "hosts"
    try:
        original = hosts.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise ValueError(f"não consegui ler o hosts: {e.strerror or e}")
    ruins = {l.strip() for l in linhas_ruins}
    novo = "\n".join(("# [assistente desativou] " + l) if l.strip() in ruins else l for l in original.splitlines()) + "\n"
    try:
        hosts.write_text(novo, encoding="utf-8")
    except OSError as e:
        raise ValueError(f"o Windows não deixou alterar o hosts ({e.strerror or e}); abra o assistente como administrador")
    return _registrar("hosts", "Desativei linhas suspeitas do arquivo hosts", {"tipo": "hosts", "original": original})


def abrir_configuracao(uri):
    if uri not in SEGURAS_SETTINGS:
        raise ValueError("tela não permitida")
    if not WIN:
        raise ValueError("isso só funciona no Windows")
    os.startfile(uri)  # noqa: S606 (lista fechada acima)
    return {"aberto": uri}


# ------------------------------------------------------------------ limpeza de temporários
def pastas_temp():
    ds = {tempfile.gettempdir()}
    if WIN:
        ds |= {str(RAIZ_WIN / "Temp"), os.path.expandvars(r"%LOCALAPPDATA%\Temp")}
    return [d for d in ds if os.path.isdir(d) and len(Path(d).parts) >= 2]


def tamanho_temp(dias=2, limite_s=8):
    """Bytes de temporários com mais de `dias` dias (só olha, não mexe)."""
    corte, total, fim = time.time() - dias * 86400, 0, time.time() + limite_s
    for d in pastas_temp():
        for dp, _, fns in os.walk(d):
            for fn in fns:
                try:
                    st = os.lstat(os.path.join(dp, fn))
                    if st.st_mtime < corte:
                        total += st.st_size
                except OSError:
                    pass
            if time.time() > fim:
                return total
    return total


def limpar_temp(dias=2):
    """Apaga temporários antigos que nenhum programa está usando. Não mexe em pastas nem em links."""
    corte, liberado, n, pulados = time.time() - dias * 86400, 0, 0, 0
    for d in pastas_temp():
        for dp, dns, fns in os.walk(d, topdown=False, followlinks=False):
            for fn in fns:
                f = os.path.join(dp, fn)
                try:
                    st = os.lstat(f)
                    if st.st_mtime < corte:
                        os.remove(f)
                        liberado, n = liberado + st.st_size, n + 1
                except OSError:
                    pulados += 1
            for dn in dns:
                try:
                    os.rmdir(os.path.join(dp, dn))  # só funciona se estiver vazia
                except OSError:
                    pass
    return _registrar("limpeza", f"Limpei {n} arquivos temporários ({liberado / 2**20:.0f} MB liberados; {pulados} em uso foram deixados)")


# ------------------------------------------------------------------ desfazer
def desfazer(eid):
    e = next((x for x in _ler_log() if x["id"] == eid), None)
    if not e or not e.get("desfazer") or e.get("desfeito"):
        raise ValueError("não há o que desfazer aqui")
    d, falta = e["desfazer"], ""
    if d["tipo"] in ("quarentena", "inicio_pasta"):
        orig, guardado = Path(d["original"]), Path(d["guardado"])
        if orig.exists():
            raise ValueError("já existe um arquivo no lugar original")
        if not guardado.is_file():
            raise ValueError("o arquivo guardado sumiu da quarentena")
        orig.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(guardado), str(orig))
    elif d["tipo"] == "inicio_reg":
        import winreg
        hive = winreg.HKEY_CURRENT_USER if d["raiz"] == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        vista = winreg.KEY_WOW64_32KEY if d.get("vista") == "32" else 0
        with winreg.OpenKey(hive, d["sub"], 0, winreg.KEY_SET_VALUE | vista) as k:
            winreg.SetValueEx(k, d["nome"], 0, d["regtipo"], d["valor"])
    elif d["tipo"] == "tarefa":
        pasta, _, nome = d["caminho"].rpartition("\\")
        _ps(f"Enable-ScheduledTask -TaskPath {_aspas(pasta + chr(92))} -TaskName {_aspas(nome)} | Out-Null")
    elif d["tipo"] == "exclusao":
        _ps(f"Add-MpPreference -{d['campo']} {_aspas(d['valor'])}")
    elif d["tipo"] == "hosts":
        (RAIZ_WIN / "System32" / "drivers" / "etc" / "hosts").write_text(d["original"], encoding="utf-8")
    elif d["tipo"] in ("mover_lote", "quarentena_lote"):
        pares = [(i["para"], i["de"]) if "para" in i else (i["guardado"], i["original"]) for i in reversed(d["itens"])]
        ok = 0
        for atual, volta in pares:
            try:
                Path(volta).parent.mkdir(parents=True, exist_ok=True)
                _mover_seguro(atual, volta)
                ok += 1
            except (OSError, ValueError, shutil.Error):
                pass
        for pasta in reversed(d.get("pastas_criadas", [])):
            try:
                Path(pasta).rmdir()  # só some se ficou vazia
            except OSError:
                pass
        if not ok:
            raise ValueError("não consegui desfazer: os arquivos foram mexidos depois da operação")
        falta = f" ({len(pares) - ok} não puderam voltar)" if ok < len(pares) else ""
    with _lock:
        lista = _ler_log()
        for x in lista:
            if x["id"] == eid:
                x["desfeito"] = True
        _gravar_log(lista)
    return {"texto": "Desfeito: " + e["texto"] + falta}


# ------------------------------------------------------------------ mostrar o problema ao usuário
def abrir_local(caminho):
    """Abre o Explorer já com o arquivo selecionado (ou a pasta)."""
    p = Path(caminho)
    if '"' in str(p) or not p.is_absolute():
        raise ValueError("endereço inválido")
    alvo = p if p.exists() else next((x for x in p.parents if x.exists()), None)
    if alvo is None:
        raise ValueError("esse endereço não existe mais")
    if WIN:
        subprocess.Popen(f'explorer /select,"{alvo}"' if alvo.is_file() else f'explorer "{alvo}"')
    else:
        subprocess.Popen(["xdg-open", str(alvo if alvo.is_dir() else alvo.parent)], stderr=subprocess.DEVNULL)
    return {"aberto": str(alvo)}


def propriedades(caminho):
    """Abre a janela 'Propriedades' do Windows para o arquivo (a mesma do botão direito)."""
    p = Path(caminho)
    if not WIN:
        raise ValueError("a janela de propriedades só existe no Windows")
    if not p.exists():
        raise ValueError("esse endereço não existe mais")
    import ctypes
    from ctypes import wintypes

    class SEI(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    s = SEI()
    s.cbSize, s.fMask, s.lpVerb, s.lpFile, s.nShow = ctypes.sizeof(SEI), 0x0000000C, "properties", str(p), 5  # INVOKEIDLIST
    ok = bool(ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(s)))
    if not ok:
        abrir_local(caminho)  # plano B: abre a pasta com o arquivo selecionado (botão direito > Propriedades)
        return {"aberto": str(p), "plano_b": True}
    time.sleep(1.5)  # a janela de propriedades precisa que a thread viva um instante
    return {"aberto": str(p)}


# ------------------------------------------------------------------ arquivos do usuário
# Ferramentas que a IA pode PEDIR (agente.py valida a instrução JSON e chama estas funções). Aqui nada roda comando de
# terminal: são funções Python com limites fixos. Quem altera algo passa sempre por um PLANO (a prévia) e depois por
# executar_lote(), que revalida cada item, nunca sobrescreve e registra o que fez para poder desfazer.
LIMITE_S = 30  # tempo máximo de uma varredura (devolve o que achou até ali e avisa que ficou incompleto)
MAX_ARQUIVOS = 400_000  # arquivos examinados numa varredura
MAX_LOTE = 2000  # itens alterados de uma vez
PASTAS_IGNORADAS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode", "$recycle.bin",
                    "system volume information", ".trash", ".cache", armazenamento.PASTA.name.lower()}
_op_lock = threading.Lock()  # uma alteração de arquivos por vez

LINGUAGENS = {
    "Python": {".py", ".pyw", ".ipynb"}, "JavaScript": {".js", ".mjs", ".cjs", ".jsx"}, "TypeScript": {".ts", ".tsx"},
    "HTML e CSS": {".html", ".htm", ".css", ".scss", ".sass"}, "Java": {".java"}, "Kotlin": {".kt", ".kts"},
    "C e C++": {".c", ".h", ".cpp", ".hpp", ".cc", ".cxx"}, "C#": {".cs"}, "PHP": {".php"}, "Go": {".go"},
    "Rust": {".rs"}, "Ruby": {".rb"}, "Swift": {".swift"}, "SQL": {".sql"}, "Shell e Batch": {".sh", ".bat", ".cmd", ".ps1"},
    "Lua": {".lua"}, "R": {".r"}, "Dart": {".dart"}, "Arduino": {".ino"},
}
CATEGORIAS = {
    "Imagens": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".heic", ".tif", ".tiff", ".ico", ".raw", ".psd"},
    "Vídeos": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg"},
    "Áudios": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus"},
    "Documentos": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".epub", ".tex"},
    "Planilhas": {".xls", ".xlsx", ".xlsm", ".csv", ".ods", ".tsv"},
    "Apresentações": {".ppt", ".pptx", ".odp", ".key"},
    "Compactados": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "Instaladores": {".exe", ".msi", ".dmg", ".apk"},
    "Código": set().union(*LINGUAGENS.values()),
    "Dados": {".json", ".xml", ".yaml", ".yml", ".db", ".sqlite", ".toml", ".ini"},
    "Fontes": {".ttf", ".otf", ".woff", ".woff2"},
    "Atalhos": {".lnk", ".url"},
}
EXT_TEXTO = (CATEGORIAS["Código"] | CATEGORIAS["Dados"]
             | {".txt", ".md", ".csv", ".tsv", ".log", ".tex", ".rtf", ".cfg", ".env", ".bat", ".cmd"})
MARCADORES_PROJETO = {".git", "package.json", "pyproject.toml", "requirements.txt", "setup.py", "pom.xml", "build.gradle",
                      "build.gradle.kts", "cargo.toml", "go.mod", "composer.json", "gemfile", "cmakelists.txt", "makefile",
                      "platformio.ini", "pubspec.yaml", "manage.py"}
LING_MARCADOR = {"package.json": "JavaScript/Node", "pyproject.toml": "Python", "requirements.txt": "Python", "setup.py": "Python",
                 "manage.py": "Python", "pom.xml": "Java", "build.gradle": "Java/Kotlin", "build.gradle.kts": "Kotlin",
                 "cargo.toml": "Rust", "go.mod": "Go", "composer.json": "PHP", "gemfile": "Ruby", "cmakelists.txt": "C e C++",
                 "pubspec.yaml": "Dart", "platformio.ini": "Arduino"}
_NOMES_SISTEMA = {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt", "ntldr", "boot.ini", "ntuser.ini"}
_RESERVADOS = {"con", "prn", "aux", "nul", *{f"com{i}" for i in range(1, 10)}, *{f"lpt{i}" for i in range(1, 10)}}
_PARADAS = set("de da do das dos e a o as os um uma uns umas para por com sem em no na nos nas ao aos que final novo nova copia "
               "copy arquivo arquivos documento doc docs pdf img image imagem scan novo versao v1 v2 teste".split())


def _norm(s):
    """minúsculas e sem acentos (para comparar 'Física' com 'fisica')."""
    s = unicodedata.normalize("NFD", str(s).lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _data(ts):
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M")


def _msg(e):
    if isinstance(e, PermissionError):
        return "sem permissão, ou o arquivo está em uso por um programa aberto"
    if isinstance(e, ValueError):
        return str(e)
    return getattr(e, "strerror", None) or str(e)


# ---- pastas conhecidas e caminhos
_ALIAS = {"downloads": ("downloads", "download", "baixados"), "documentos": ("documentos", "documents", "meus documentos"),
          "area de trabalho": ("area de trabalho", "desktop", "ambiente de trabalho"), "imagens": ("imagens", "pictures", "minhas imagens"),
          "videos": ("videos", "meus videos"), "musicas": ("musicas", "music", "minhas musicas")}
_NOMES_REAIS = {"downloads": ["Downloads"], "documentos": ["Documents", "Documentos"], "area de trabalho": ["Desktop", "Área de Trabalho"],
                "imagens": ["Pictures", "Imagens"], "videos": ["Videos", "Vídeos"], "musicas": ["Music", "Músicas"]}


def _pastas_windows():
    """Pastas reais do usuário (o Windows pode ter movido Documentos/Desktop para o OneDrive)."""
    import winreg
    mapa = {"downloads": "{374DE290-123F-4565-9164-39C4925E467B}", "documentos": "Personal", "area de trabalho": "Desktop",
            "imagens": "My Pictures", "videos": "My Video", "musicas": "My Music"}
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            for chave, nome in mapa.items():
                try:
                    p = Path(os.path.expandvars(winreg.QueryValueEx(k, nome)[0]))
                    if p.is_dir():
                        out[chave] = p
                except OSError:
                    pass
    except OSError:
        pass
    return out


def pastas_conhecidas():
    h = Path.home()
    out = _pastas_windows() if WIN else {}
    bases = [h, *sorted(x for x in h.glob("OneDrive*") if x.is_dir())]
    for chave, nomes in _NOMES_REAIS.items():
        for b in bases:
            for n in nomes:
                if chave not in out and (b / n).is_dir():
                    out[chave] = b / n
    return out


def pastas_padrao():
    """Onde procurar quando o usuário não diz a pasta: a pasta pessoal (sem AppData nem pastas ocultas)."""
    return [Path.home()]


def resolver_pasta(ref, existir=True, base_relativa=None):
    """Texto do usuário -> pasta real. Aceita caminho completo, apelidos (Downloads, Documentos, Área de Trabalho...) e subpastas."""
    t = os.path.expandvars(str(ref or "").strip().strip("\"'“”«»")).strip()
    if t.startswith("~"):
        t = str(Path.home()) + t[1:]
    if not t:
        raise ValueError("não entendi qual pasta")
    conhecidas = pastas_conhecidas()
    if Path(t).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith("\\\\"):
        base = Path(t)
    else:
        partes = [x for x in re.split(r"[\\/]+", t) if x]
        chave = next((k for k, nomes in _ALIAS.items() if _norm(partes[0]) in nomes), None)
        if chave and chave in conhecidas:
            base = conhecidas[chave].joinpath(*partes[1:])
        else:
            achados = {}
            for c in [Path.home(), *conhecidas.values()]:
                q = c / t
                if q.exists():
                    achados[str(q.resolve())] = q.resolve()
            if len(achados) > 1:
                raise ValueError(f"há mais de uma pasta «{t}»: " + "; ".join(achados) + ". Diga o endereço completo")
            if achados:
                base = next(iter(achados.values()))
            elif not existir and base_relativa:
                base = Path(base_relativa) / t
            else:
                raise ValueError(f"não encontrei a pasta «{t}». Diga o endereço completo (ex.: C:\\Users\\...)")
    try:
        base = base.resolve()
    except OSError:
        raise ValueError(f"endereço inválido: {t}")
    if existir and not base.is_dir():
        raise ValueError(f"a pasta «{base}» não existe")
    return base


# ---- proteção para ALTERAR (somar à protegido_caminho de cima)
def _raizes_sistema():
    h = Path.home()
    r = [(h / ".ssh", "são chaves de acesso"), (h / ".gnupg", "são chaves de acesso")]
    if WIN:
        for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
            if os.environ.get(var):
                r.append((Path(os.environ[var]), "faz parte dos programas instalados"))
        drive = Path(RAIZ_WIN.anchor)
        r += [(drive / n, "é pasta de sistema") for n in ("$Recycle.Bin", "System Volume Information", "Recovery", "Boot", "Config.Msi")]
        r.append((h / "AppData", "é a pasta de dados dos programas"))
    else:
        r += [(Path(n), "faz parte do sistema") for n in ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/boot",
                                                          "/dev", "/proc", "/sys", "/var", "/run")]
        r.append((h / ".config", "são configurações de programas"))
    return r


def protegido_escrita(caminho):
    """Motivo para NÃO alterar (mover, renomear, criar dentro de) este caminho, ou None. Segue links: um atalho não leva a pasta protegida."""
    if str(caminho).startswith("\\\\"):
        return "é uma pasta de rede (não mexo nelas)"
    try:
        real = Path(caminho).resolve()
    except (OSError, RuntimeError):
        return "endereço inválido"
    for q in (Path(caminho), real):
        if (m := protegido_caminho(q)):
            return m
    if real == Path.home():
        return "é a sua pasta pessoal inteira"
    for raiz, motivo in _raizes_sistema():
        if _sob(real, raiz):
            return motivo
    n = real.name.lower()
    if n in _NOMES_SISTEMA or n.startswith("ntuser.dat"):
        return "é arquivo de sistema"
    if ".git" in {x.lower() for x in real.parts}:
        return "é interno de um repositório Git"
    return None


def validar_nome(nome):
    n = str(nome or "").strip()
    if not n or n in (".", ".."):
        raise ValueError("o nome está vazio")
    if len(n) > 200:
        raise ValueError("o nome é longo demais")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', n):
        raise ValueError('o nome não pode ter < > : " / \\ | ? *')
    if n.endswith((".", " ")):
        raise ValueError("o nome não pode terminar com ponto ou espaço")
    if n.split(".")[0].strip().lower() in _RESERVADOS:
        raise ValueError(f"«{n}» é um nome reservado do Windows")
    return n


def _nome_livre(pasta, nome, reservados):
    """Nome que não existe na pasta (nem foi reservado por outro item do mesmo lote): 'a.pdf' -> 'a (2).pdf'."""
    stem, suf = os.path.splitext(nome)
    cand, i = nome, 1
    while os.path.normcase(str(Path(pasta) / cand)) in reservados or os.path.lexists(Path(pasta) / cand):
        i += 1
        cand = f"{stem} ({i}){suf}"
    reservados.add(os.path.normcase(str(Path(pasta) / cand)))
    return cand


# ---- percorrer pastas (sem seguir links nem junções; com limite de tempo)
class _Limite:

    def __init__(self, segundos=LIMITE_S, max_arq=MAX_ARQUIVOS):
        self.fim, self.max, self.n, self.incompleto, self.pulados = time.time() + segundos, max_arq, 0, False, 0

    def estourou(self):
        if self.n >= self.max or time.time() > self.fim:
            self.incompleto = True
        return self.incompleto


_PREFIXOS_LEITURA = [os.path.normcase(str(RAIZ_WIN))] if WIN else ["/proc", "/sys", "/dev"]


def _protegido_leitura(path):
    n = os.path.normcase(os.path.abspath(path))
    return any(n == p or n.startswith(p + os.sep) for p in _PREFIXOS_LEITURA)


def _e_reparse(st):
    return WIN and bool(getattr(st, "st_file_attributes", 0) & 0x400)  # junção/ponto de reanálise: dá laço infinito


def _oculto(st, nome):
    if WIN:
        return bool(getattr(st, "st_file_attributes", 0) & 0x6)  # oculto ou de sistema
    return nome.startswith(".")


def _marcador_projeto(entradas):
    for e in entradas:
        n = e.name.lower()
        if n in MARCADORES_PROJETO or n.endswith((".sln", ".csproj", ".vcxproj", ".uproject")):
            return e.name
    return None


def _percorrer(raiz, prof, lim, padrao=False, pular_projetos=False):
    """Gera (DirEntry, stat) de cada arquivo. `padrao` pula AppData e pastas ocultas (varredura da pasta pessoal inteira)."""
    ignorar = PASTAS_IGNORADAS | ({"appdata"} if padrao else set())
    pilha = [(Path(raiz), 0)]
    while pilha:
        pasta, nivel = pilha.pop()
        if lim.estourou():
            return
        try:
            with os.scandir(pasta) as it:
                entradas = list(it)
        except OSError:
            continue
        if pular_projetos and nivel > 0 and _marcador_projeto(entradas):
            lim.pulados += 1
            continue
        subs = []
        for e in entradas:
            try:
                if e.is_symlink():
                    continue
                st = e.stat(follow_symlinks=False)
                if _e_reparse(st):
                    continue
                if e.is_dir(follow_symlinks=False):
                    n = e.name.lower()
                    if n in ignorar or (padrao and n.startswith(".")) or _protegido_leitura(e.path):
                        continue
                    if nivel < prof:
                        subs.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    lim.n += 1
                    yield e, st
            except OSError:
                continue
        pilha.extend((Path(s), nivel + 1) for s in reversed(subs))


def _extensoes_de(extensoes, categoria):
    exts = {"." + str(e).lower().lstrip(".") for e in (extensoes or []) if e}
    if categoria:
        exts |= CATEGORIAS.get(categoria, set())
    return exts or None


def _casa_nome(nome, filtro):
    if not filtro:
        return True
    n, f = _norm(nome), _norm(filtro)
    if "*" in f or "?" in f:
        return fnmatch.fnmatch(n, f)
    return all(t in n for t in f.split())


def _ler_texto(path, suf, tamanho, paginas=40):
    """Texto de um arquivo (texto puro, .docx, .odt, .pdf) ou None se não sei ler. Lê só o começo de arquivos grandes."""
    try:
        if suf in EXT_TEXTO:
            with open(path, "rb") as f:
                dados = f.read(5 * 2 ** 20)
            try:
                return dados.decode("utf-8")
            except UnicodeDecodeError:
                return dados.decode("cp1252", errors="replace")
        if suf in (".docx", ".odt") and tamanho < 50 * 2 ** 20:
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml" if suf == ".docx" else "content.xml").decode("utf-8", "replace")
            return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>|</text:p>", "\n", xml)))
        if suf == ".pdf" and tamanho < 50 * 2 ** 20:
            from pypdf import PdfReader
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(path).pages[:paginas])
    except Exception:  # arquivo corrompido, PDF protegido etc.: simplesmente não dá para ler
        return None
    return None


def _trecho(texto, alvo):
    if alvo not in _norm(texto):
        return None
    for linha in texto.splitlines():
        if alvo in _norm(linha):
            return " ".join(linha.split())[:160]
    return "(o texto aparece no arquivo)"


def _info(path, st, **extra):
    return {"nome": os.path.basename(path), "caminho": str(path), "pasta": os.path.dirname(path), "tamanho": st.st_size,
            "modificado": _data(st.st_mtime), **extra}


# ---- ferramentas de leitura (não alteram nada)
def buscar_arquivos(raizes, nome=None, extensoes=None, categoria=None, conteudo=None, prof=8, limite=200, padrao=False):
    """Pesquisa por nome (sem acento, várias palavras ou curinga *), extensão/categoria e/ou texto dentro do arquivo."""
    exts = _extensoes_de(extensoes, categoria)
    if not (exts or nome or conteudo):
        raise ValueError("diga o que procurar: um nome, um tipo de arquivo ou um texto")
    alvo, lim, todos, total = (_norm(conteudo) if conteudo else None), _Limite(), [], 0
    for raiz in raizes:
        for e, st in _percorrer(raiz, prof, lim, padrao):
            suf = os.path.splitext(e.name)[1].lower()
            if (exts and suf not in exts) or not _casa_nome(e.name, nome):
                continue
            trecho = None
            if alvo:
                texto = _ler_texto(e.path, suf, st.st_size)
                trecho = _trecho(texto, alvo) if texto else None
                if trecho is None:
                    continue
            total += 1
            if len(todos) < 5000:
                todos.append((st.st_mtime, _info(e.path, st, **({"trecho": trecho} if trecho else {}))))
    todos.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in todos[:limite]], "total": total, "examinados": lim.n, "incompleto": lim.incompleto}


def _hash(path, parcial=False):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if parcial:
            h.update(f.read(65536))
        else:
            for bloco in iter(lambda: f.read(1 << 20), b""):
                h.update(bloco)
    return h.hexdigest()


def achar_duplicados(raizes, extensoes=None, categoria=None, prof=8, min_bytes=1, padrao=False):
    """Arquivos com conteúdo idêntico: agrupa por tamanho, depois pelo começo, depois pelo conteúdo todo (SHA-256)."""
    exts, lim, por_tam, vistos = _extensoes_de(extensoes, categoria), _Limite(), {}, set()
    for raiz in raizes:
        for e, st in _percorrer(raiz, prof, lim, padrao):
            if st.st_size < min_bytes or (exts and os.path.splitext(e.name)[1].lower() not in exts):
                continue
            chave = (st.st_dev, st.st_ino) if st.st_ino else e.path
            if chave in vistos:  # mesmo arquivo alcançado duas vezes (ou link físico): não é duplicado
                continue
            vistos.add(chave)
            por_tam.setdefault(st.st_size, []).append((e.path, st))
    grupos = []
    for tam, itens in por_tam.items():
        if len(itens) < 2:
            continue
        parciais = {}
        for p, st in itens:
            if lim.estourou():
                break
            try:
                parciais.setdefault(_hash(p, True), []).append((p, st))
            except OSError:
                continue
        for lote in parciais.values():
            if len(lote) < 2:
                continue
            totais = {}
            for p, st in lote:
                if lim.estourou():
                    break
                try:
                    totais.setdefault(_hash(p), []).append((p, st))
                except OSError:
                    continue
            for h, iguais in totais.items():
                if len(iguais) > 1:
                    iguais.sort(key=lambda x: (x[1].st_mtime, len(x[0])))  # o mais antigo (e de caminho mais curto) é o que fica
                    grupos.append({"tamanho": tam, "hash": h[:12], "desperdicio": tam * (len(iguais) - 1),
                                   "arquivos": [_info(p, st) for p, st in iguais]})
    grupos.sort(key=lambda g:-g["desperdicio"])
    return {"grupos": grupos[:200], "total_grupos": len(grupos), "desperdicio": sum(g["desperdicio"] for g in grupos),
            "examinados": lim.n, "incompleto": lim.incompleto}


def achar_grandes_antigos(raizes, min_mb=None, dias=None, extensoes=None, categoria=None, prof=8, limite=100, padrao=False):
    """Arquivos acima de `min_mb` e/ou sem modificação há `dias` dias (a data usada é a de modificação)."""
    if not (min_mb or dias):
        raise ValueError("diga o tamanho mínimo (ex.: 500 MB) ou a idade (ex.: 2 anos)")
    exts, lim, agora, achados, total, soma = _extensoes_de(extensoes, categoria), _Limite(), time.time(), [], 0, 0
    for raiz in raizes:
        for e, st in _percorrer(raiz, prof, lim, padrao):
            if (min_mb and st.st_size < min_mb * 2 ** 20) or (dias and agora - st.st_mtime < dias * 86400):
                continue
            if exts and os.path.splitext(e.name)[1].lower() not in exts:
                continue
            total, soma = total + 1, soma + st.st_size
            achados.append((st.st_size if min_mb else -st.st_mtime, _info(e.path, st, idade_dias=int((agora - st.st_mtime) // 86400))))
            if len(achados) > 5000:
                achados.sort(key=lambda x:-x[0])
                del achados[1000:]
    achados.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in achados[:limite]], "total": total, "tamanho_total": soma, "examinados": lim.n, "incompleto": lim.incompleto}


def _linguagem_projeto(entradas, marcador):
    if marcador and marcador.lower() in LING_MARCADOR:
        return LING_MARCADOR[marcador.lower()]
    cont = {}
    for e in entradas:
        suf = os.path.splitext(e.name)[1].lower()
        for ling, exts in LINGUAGENS.items():
            if suf in exts:
                cont[ling] = cont.get(ling, 0) + 1
    if any(e.name.lower().endswith((".sln", ".csproj")) for e in entradas):
        return "C#"
    return max(cont, key=cont.get) if cont else "indefinida"


def achar_projetos(raizes, prof=4, limite=200, padrao=False):
    """Pastas que são projetos de programação (têm .git, package.json, pyproject.toml, .sln...). Não entra dentro deles."""
    lim, achados, pilha, vistos = _Limite(), [], [(Path(r), 0) for r in raizes], set()
    ignorar = PASTAS_IGNORADAS | ({"appdata"} if padrao else set())
    while pilha:
        pasta, nivel = pilha.pop()
        if lim.estourou():
            break
        try:
            with os.scandir(pasta) as it:
                entradas = list(it)
        except OSError:
            continue
        lim.n += 1
        m = _marcador_projeto(entradas)
        if m:
            chave = os.path.normcase(str(pasta))
            if chave not in vistos:
                vistos.add(chave)
                try:
                    ts = (pasta / m).stat().st_mtime
                except OSError:
                    ts = pasta.stat().st_mtime
                achados.append((ts, {"nome": pasta.name, "caminho": str(pasta), "pasta": str(pasta.parent), "tipo": _linguagem_projeto(entradas, m),
                                     "marcador": m, "modificado": _data(ts)}))
            continue
        if nivel < prof:
            for e in entradas:
                try:
                    if e.is_dir(follow_symlinks=False) and not e.is_symlink() and not _e_reparse(e.stat(follow_symlinks=False)):
                        n = e.name.lower()
                        if n not in ignorar and not (padrao and n.startswith(".")) and not _protegido_leitura(e.path):
                            pilha.append((Path(e.path), nivel + 1))
                except OSError:
                    continue
    achados.sort(key=lambda x:-x[0])
    return {"itens": [i for _, i in achados[:limite]], "total": len(achados), "examinados": lim.n, "incompleto": lim.incompleto}


# ---- planos (prévia): calculam o que SERIA feito, sem alterar nada
def _categoria_de(suf):
    return next((c for c, exts in CATEGORIAS.items() if suf in exts), "Outros")


def _linguagem_de(suf):
    return next((l for l, exts in LINGUAGENS.items() if suf in exts), None)


def _tokens_nome(nome):
    stem = os.path.splitext(nome)[0]
    return [t for t in re.split(r"[^a-z0-9]+", _norm(stem)) if len(t) >= 4 and not t.isdigit() and t not in _PARADAS]


def _assuntos_automaticos(nomes, minimo=3, maximo=12):
    """Palavras que se repetem nos nomes (>= 3 arquivos) viram assuntos. Mantém a grafia original (com acento)."""
    cont, grafia = {}, {}
    for n in nomes:
        originais = {_norm(t): t for t in re.split(r"[^\w]+", os.path.splitext(n)[0]) if t}
        for t in set(_tokens_nome(n)):
            cont[t] = cont.get(t, 0) + 1
            grafia.setdefault(t, originais.get(t, t))
    return [grafia[t].capitalize() for t, c in sorted(cont.items(), key=lambda x:-x[1])[:maximo] if c >= minimo]


def _casa_assunto(assunto, tokens_nome, texto_norm):
    palavras = [p for p in _norm(assunto).split() if p not in _PARADAS and len(p) > 1] or _norm(assunto).split()
    if not palavras:
        return 0
    no_nome = sum(1 for p in palavras if any(p in t for t in tokens_nome))
    if no_nome == len(palavras):
        return 2
    return 1 if texto_norm and all(p in texto_norm for p in palavras) else 0


def _subpasta(criterio, nome, suf, st, assuntos, granularidade, texto_fn):
    """(subpasta, motivo_de_ignorar)"""
    if criterio == "categoria":
        return _categoria_de(suf), None
    if criterio == "alfabetico":  # pasta pela letra inicial: A, B, C... («0-9» para números, «#» para o resto)
        c = _norm(nome)[:1]
        return (c.upper() if c.isalpha() else "0-9" if c.isdigit() else "#"), None
    if criterio == "extensao":
        return (suf.lstrip(".").upper() or "SEM EXTENSAO"), None
    if criterio == "data":
        d = datetime.fromtimestamp(st.st_mtime)
        return (f"{d.year}" if granularidade == "ano" else f"{d.year}-{d.month:02d}"), None
    if criterio == "linguagem":
        l = _linguagem_de(suf)
        return (l, None) if l else (None, "nao_codigo")
    if criterio == "assunto":
        toks, melhor, nota = _tokens_nome(nome), None, 0
        for a in assuntos:
            n = _casa_assunto(a, toks, None)
            if n > nota:
                melhor, nota = a, n
        if not melhor:  # não achou pelo nome: olha o começo do conteúdo
            texto = _norm(texto_fn()[:20000]) if texto_fn else ""
            for a in assuntos:
                if _casa_assunto(a, toks, texto):
                    melhor = a
                    break
        return (melhor, None) if melhor else (None, "sem_assunto")
    raise ValueError("critério desconhecido")


def _pastas_a_criar(destinos):
    return sorted({str(d) for d in destinos if not Path(d).exists()})


def _checar_pasta_alteravel(p, rotulo="essa pasta"):
    p = Path(p)
    if (m := protegido_escrita(p)):
        raise ValueError(f"não vou mexer em {rotulo}: {m}")
    existente = next((x for x in [p, *p.parents] if x.exists()), None)
    if existente is None or not os.access(existente, os.W_OK):
        raise ValueError(f"não tenho permissão para alterar {rotulo}")


def _resultado_plano(itens, novas, ign, avisos, lim=None, importante=False):
    if len(itens) > MAX_LOTE:  # lote grande: a prévia cobre só os primeiros; ao repetir o pedido, o que já foi movido sai da lista e o resto entra
        total = len(itens)
        itens = itens[:MAX_LOTE]
        novas = [n for n in novas if any(os.path.normcase(i["para"]).startswith(os.path.normcase(n) + os.sep) for i in itens)]
        avisos = [*avisos, f"São {total} arquivos; esta prévia cobre os primeiros {MAX_LOTE}. Depois de confirmar, peça de novo para continuar com o restante"]
    return {"itens": itens, "pastas_novas": novas, "ignorados": {k: v for k, v in ign.items() if v}, "avisos": avisos,
            "incompleto": bool(lim and lim.incompleto), "importante": importante or len(itens) > 200}


def planejar_organizacao(pasta, criterio, recursivo=False, assuntos=None, granularidade="mes", destino=None, extensoes=None, categoria=None):
    raiz = Path(pasta)
    if not raiz.is_dir():
        raise ValueError("a pasta não existe")
    _checar_pasta_alteravel(raiz, "essa pasta")
    with os.scandir(raiz) as it:
        if (mk := _marcador_projeto(list(it))):
            raise ValueError(f"essa pasta parece ser um projeto de programação (tem {mk}); reorganizá-la por dentro quebraria o projeto")
    base = Path(destino) if destino else raiz
    if destino:
        _checar_pasta_alteravel(base, "a pasta de destino")
    exts, lim = _extensoes_de(extensoes, categoria), _Limite(20)
    arquivos = sorted(_percorrer(raiz, 3 if recursivo else 0, lim, pular_projetos=True), key=lambda x: x[0].name.lower())
    avisos, ign = [], {"ocultos_ou_sistema": 0, "protegidos": 0, "ja_no_lugar": 0, "nao_codigo": 0, "sem_assunto": 0}
    if criterio == "assunto" and not assuntos:
        assuntos = _assuntos_automaticos([e.name for e, _ in arquivos])
        if not assuntos:
            raise ValueError("não consegui identificar assuntos pelos nomes dos arquivos; diga os assuntos "
                             "(ex.: «organize por assunto: matemática, física, história»)")
        avisos.append("Assuntos identificados pelos nomes dos arquivos: " + ", ".join(assuntos))
    itens, destinos, reserv = [], set(), set()
    for e, st in arquivos:
        suf = os.path.splitext(e.name)[1].lower()
        if e.name.lower() in ("desktop.ini", "thumbs.db", ".ds_store") or _oculto(st, e.name):
            ign["ocultos_ou_sistema"] += 1
            continue
        if exts and suf not in exts:
            continue
        if protegido_escrita(e.path):
            ign["protegidos"] += 1
            continue
        sub, motivo = _subpasta(criterio, e.name, suf, st, assuntos, granularidade, lambda p=e.path, s=suf, t=st.st_size: _ler_texto(p, s, t, 3) or "")
        if not sub:
            ign[motivo] += 1
            continue
        alvo = base / sub
        if os.path.normcase(str(alvo)) == os.path.normcase(os.path.dirname(e.path)):
            ign["ja_no_lugar"] += 1
            continue
        final = _nome_livre(alvo, e.name, reserv)
        destinos.add(alvo)
        itens.append({"de": e.path, "para": str(alvo / final), "tipo": "arquivo", "tamanho": st.st_size})
    if lim.pulados:
        avisos.append(f"{lim.pulados} pasta(s) de projeto de programação foram deixadas como estão")
    if lim.incompleto:
        avisos.append("A pasta é grande: examinei só uma parte. Rode de novo depois para pegar o restante")
    if not itens:
        raise ValueError("não há nada para organizar com esse critério (os arquivos já estão no lugar ou foram ignorados)")
    return _resultado_plano(itens, _pastas_a_criar(destinos), ign, avisos, lim)


def _escolher_arquivos(pasta, nome, extensoes, categoria, conteudo, recursivo, todos):
    """Arquivos de `pasta` que casam com os filtros (para mover/renomear em lote)."""
    exts = _extensoes_de(extensoes, categoria)
    if not (exts or nome or conteudo or todos):
        raise ValueError("diga quais arquivos (um tipo, parte do nome ou um texto) ou peça «todos os arquivos»")
    alvo, lim, out, ocultos = (_norm(conteudo) if conteudo else None), _Limite(20), [], 0
    for e, st in sorted(_percorrer(pasta, 3 if recursivo else 0, lim, pular_projetos=True), key=lambda x: x[0].name.lower()):
        suf = os.path.splitext(e.name)[1].lower()
        if (exts and suf not in exts) or not _casa_nome(e.name, nome):
            continue
        if e.name.lower() in ("desktop.ini", "thumbs.db") or _oculto(st, e.name):
            ocultos += 1
            continue
        if alvo:
            texto = _ler_texto(e.path, suf, st.st_size)
            if not texto or alvo not in _norm(texto):
                continue
        out.append((e.path, st))
    return out, lim, ocultos


def planejar_mover(destino, origem=None, pasta=None, nome=None, extensoes=None, categoria=None, conteudo=None, recursivo=False, todos=False):
    dest = Path(destino)
    if dest.exists() and not dest.is_dir():
        raise ValueError("o destino é um arquivo, não uma pasta")
    _checar_pasta_alteravel(dest, "a pasta de destino")
    avisos, ign, lim = [], {"protegidos": 0, "ja_no_lugar": 0, "dentro_de_si": 0, "entre_discos": 0, "ocultos_ou_sistema": 0}, None
    if origem:
        p = Path(origem)
        if not os.path.lexists(p):
            raise ValueError(f"«{p}» não existe")
        if (m := protegido_escrita(p)):
            raise ValueError(f"não vou mover «{p.name}»: {m}")
        cands = [(str(p), p.lstat())]
    else:
        if not pasta:
            raise ValueError("diga de qual pasta ou arquivo mover")
        if (m := protegido_escrita(pasta)):
            raise ValueError(f"não vou mexer nessa pasta: {m}")
        cands, lim, ign["ocultos_ou_sistema"] = _escolher_arquivos(pasta, nome, extensoes, categoria, conteudo, recursivo, todos)
    itens, reserv, tem_pasta = [], set(), False
    for caminho, st in cands:
        p = Path(caminho)
        eh_pasta = p.is_dir() and not p.is_symlink()
        if protegido_escrita(p):
            ign["protegidos"] += 1
            continue
        if os.path.normcase(str(p.parent.resolve())) == os.path.normcase(str(dest.resolve())):
            ign["ja_no_lugar"] += 1
            continue
        if eh_pasta and (_sob(dest, p)):
            ign["dentro_de_si"] += 1
            continue
        if eh_pasta:
            existente = next((x for x in [dest, *dest.parents] if x.exists()), dest)
            if os.stat(existente).st_dev != os.stat(p).st_dev:
                ign["entre_discos"] += 1
                continue
            tem_pasta = True
        final = _nome_livre(dest, p.name, reserv)
        itens.append({"de": str(p), "para": str(dest / final), "tipo": "pasta" if eh_pasta else "arquivo",
                      "tamanho": None if eh_pasta else st.st_size})
    if not itens:
        onde = f" em {pasta}" if pasta else ""
        raise ValueError(f"não há nada para mover{onde}: " + (f"{len(cands)} arquivo(s) casaram com o filtro, mas já estão no destino ou foram ignorados (protegidos/ocultos)" if cands else
                         "nenhum arquivo dessa pasta casou com o filtro (se estão dentro de subpastas, peça «incluindo subpastas»)"))
    if tem_pasta:
        avisos.append("Inclui pastas inteiras: elas serão movidas com tudo que há dentro")
    if lim and lim.incompleto:
        avisos.append("A pasta é grande: examinei só uma parte")
    return _resultado_plano(itens, _pastas_a_criar([dest]), ign, avisos, lim, importante=tem_pasta)


def _novo_stem(stem, prefixo, sufixo, trocar_de, trocar_para, caixa, sem_espacos):
    if trocar_de:
        stem = re.sub(re.escape(trocar_de), trocar_para or "", stem, flags=re.I)
    if sem_espacos:
        stem = re.sub(r"\s+", "_", stem.strip())
    if caixa == "minusculas":
        stem = stem.lower()
    elif caixa == "maiusculas":
        stem = stem.upper()
    elif caixa == "titulo":
        stem = stem.title()
    return f"{prefixo or ''}{stem}{sufixo or ''}"


def planejar_renomear(origem=None, novo_nome=None, pasta=None, nome=None, extensoes=None, categoria=None, conteudo=None, prefixo=None,
                      sufixo=None, trocar_de=None, trocar_para=None, caixa=None, sem_espacos=False, recursivo=False, todos=False):
    avisos, ign = [], {"protegidos": 0, "sem_mudanca": 0, "nome_invalido": 0, "ocultos_ou_sistema": 0}
    if origem and novo_nome:  # um arquivo só
        p = Path(origem)
        if not os.path.lexists(p):
            raise ValueError(f"«{p}» não existe")
        if (m := protegido_escrita(p)):
            raise ValueError(f"não vou renomear «{p.name}»: {m}")
        novo = validar_nome(novo_nome)
        if not os.path.splitext(novo)[1] and p.suffix and p.is_file():
            novo += p.suffix  # «renomeie relatorio.docx para final» mantém o .docx
        elif p.is_file() and os.path.splitext(novo)[1].lower() != p.suffix.lower():
            avisos.append(f"Atenção: a extensão muda de {p.suffix or '(nenhuma)'} para {os.path.splitext(novo)[1] or '(nenhuma)'}; o arquivo pode deixar de abrir no programa de sempre")
        if novo == p.name:
            raise ValueError("o arquivo já tem esse nome")
        alvo = p.with_name(novo)
        if os.path.lexists(alvo) and os.path.normcase(str(alvo)) != os.path.normcase(str(p)):
            raise ValueError(f"já existe «{novo}» nessa pasta; escolha outro nome")
        return _resultado_plano([{"de": str(p), "para": str(alvo), "tipo": "pasta" if p.is_dir() else "arquivo", "tamanho": None}], [], ign, avisos)
    if not pasta:
        raise ValueError("diga qual arquivo renomear e o novo nome, ou a pasta e o que mudar nos nomes")
    if not any([prefixo, sufixo, trocar_de, caixa, sem_espacos]):
        raise ValueError("diga o que mudar nos nomes (prefixo, sufixo, trocar um trecho por outro, minúsculas...)")
    if (m := protegido_escrita(pasta)):
        raise ValueError(f"não vou mexer nessa pasta: {m}")
    cands, lim, ign["ocultos_ou_sistema"] = _escolher_arquivos(pasta, nome, extensoes, categoria, conteudo, recursivo, todos)
    itens, reserv = [], set()
    for caminho, st in cands:
        p = Path(caminho)
        if protegido_escrita(p):
            ign["protegidos"] += 1
            continue
        stem, suf = os.path.splitext(p.name)
        try:
            novo = validar_nome(_novo_stem(stem, prefixo, sufixo, trocar_de, trocar_para, caixa, sem_espacos) + suf)
        except ValueError:
            ign["nome_invalido"] += 1
            continue
        if novo == p.name:
            ign["sem_mudanca"] += 1
            continue
        if os.path.normcase(novo) == os.path.normcase(p.name):  # só muda maiúscula/minúscula
            reserv.add(os.path.normcase(str(p.with_name(novo))))
            final = novo
        else:
            final = _nome_livre(p.parent, novo, reserv)
        itens.append({"de": str(p), "para": str(p.with_name(final)), "tipo": "arquivo", "tamanho": st.st_size})
    if not itens:
        raise ValueError("nenhum arquivo mudaria de nome")
    if lim.incompleto:
        avisos.append("A pasta é grande: examinei só uma parte")
    return _resultado_plano(itens, [], ign, avisos, lim)


def planejar_criar_pastas(caminhos):
    novas, avisos = [], []
    for c in caminhos:
        p = Path(c)
        _checar_pasta_alteravel(p, f"«{p}»")
        if p.exists():
            avisos.append(f"«{p}» já existe")
            continue
        faltando = [x for x in [p, *p.parents] if not x.exists()]
        for x in faltando:
            validar_nome(x.name)
        novas.append(str(p))
    if not novas:
        raise ValueError("essa pasta já existe" if len(caminhos) == 1 else "todas essas pastas já existem")
    return {"itens": [], "pastas_novas": novas, "ignorados": {}, "avisos": avisos, "incompleto": False, "importante": False}


def planejar_remover_duplicados(raizes, extensoes=None, categoria=None, padrao=False):
    """Prévia: em cada grupo de arquivos idênticos fica o mais antigo; os outros iriam para a quarentena (dá para desfazer)."""
    r = achar_duplicados(raizes, extensoes, categoria, padrao=padrao)
    itens = [{"de": a["caminho"], "para": "(quarentena)", "tipo": "arquivo", "tamanho": g["tamanho"], "mantido": g["arquivos"][0]["caminho"]}
             for g in r["grupos"] for a in g["arquivos"][1:] if not protegido_escrita(a["caminho"])]
    if not itens:
        raise ValueError("não encontrei arquivos duplicados")
    avisos = ["Em cada grupo fica o arquivo mais antigo; os outros vão para a quarentena (nada é apagado de verdade)."]
    if r["incompleto"]:
        avisos.append("A busca foi interrompida pelo limite de tempo: pode haver mais duplicados")
    if r["total_grupos"] > len(r["grupos"]):
        avisos.append(f"Mostrando os {len(r['grupos'])} grupos que mais ocupam espaço (de {r['total_grupos']}); rode de novo para os demais")
    return {**_resultado_plano(itens, [], {}, avisos, importante=True), "liberaria": sum(i["tamanho"] for i in itens)}


# ---- executar (só depois da confirmação)
def _mover_seguro(src, dst):
    """Move sem sobrescrever. No mesmo disco é instantâneo; entre discos copia, confere o tamanho e só então tira o original."""
    src, dst = Path(src), Path(dst)
    mesmo = os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst))  # só troca maiúscula/minúscula
    if not mesmo and os.path.lexists(dst):
        raise ValueError("já existe algo com esse nome no destino")
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV and not (WIN and getattr(e, "winerror", 0) == 17):
            raise
    if src.is_dir():
        raise ValueError("não movo pastas entre discos diferentes (mova os arquivos de dentro)")
    parcial = dst.with_name(dst.name + ".assistente.part")
    try:
        shutil.copy2(src, parcial)
        if parcial.stat().st_size != src.stat().st_size:
            raise OSError("a cópia saiu incompleta")
        os.rename(parcial, dst)
    except BaseException:
        try:
            parcial.unlink()
        except OSError:
            pass
        raise
    try:
        os.remove(src)
    except OSError as e:
        dst.unlink()  # não deixa duas cópias se não deu para tirar o original
        raise ValueError(f"o arquivo está em uso por um programa aberto ({e.strerror or e})")


def _criar_pasta_rastreada(p):
    """Cria a pasta (e as que faltam acima dela) e devolve só as que ELA criou: são as únicas que o 'desfazer' pode remover."""
    faltando, q = [], Path(p)
    while not q.exists() and q.parent != q:
        faltando.append(q)
        q = q.parent
    criadas = []
    for d in reversed(faltando):
        try:
            d.mkdir()
            criadas.append(str(d))
        except FileExistsError:
            pass
    return criadas


def executar_lote(itens, pastas_novas, texto, tipo_log="organizar"):
    """Executa um plano JÁ APROVADO. Revalida item por item (o disco pode ter mudado desde a prévia) e nunca sobrescreve."""
    if len(itens) > MAX_LOTE:
        raise ValueError(f"mais de {MAX_LOTE} itens de uma vez")
    with _op_lock:
        criadas, feitos, falhas, reserv = [], [], [], set()
        for d in pastas_novas:
            try:
                if (m := protegido_escrita(d)):
                    raise ValueError(f"não mexo: {m}")
                criadas += _criar_pasta_rastreada(d)
            except (OSError, ValueError) as e:
                falhas.append({"caminho": str(d), "erro": _msg(e)})
        for it in itens:
            de, para = Path(it["de"]), Path(it["para"])
            try:
                if not os.path.lexists(de):
                    raise ValueError("o arquivo não está mais lá")
                if (m := protegido_escrita(de)) or (m := protegido_escrita(para.parent)):
                    raise ValueError(f"não mexo: {m}")
                if not para.parent.is_dir():
                    raise ValueError("a pasta de destino não existe")
                mesmo = os.path.normcase(os.path.abspath(de)) == os.path.normcase(os.path.abspath(para))
                final = para if mesmo else para.parent / _nome_livre(para.parent, para.name, reserv)
                _mover_seguro(de, final)
                feitos.append({"de": str(de), "para": str(final)})
            except (OSError, ValueError, shutil.Error) as e:
                falhas.append({"caminho": str(de), "erro": _msg(e)})
        if not feitos and not criadas:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = _registrar(tipo_log, texto.format(n=len(feitos) if itens else len(criadas)), {"tipo": "mover_lote", "itens": feitos, "pastas_criadas": criadas}, n=len(feitos))
        return {"id": e["id"], "texto": e["texto"], "feitos": len(feitos), "pastas_criadas": len(criadas), "falhas": falhas[:50],
                "total_falhas": len(falhas), "pode_desfazer": True}


def quarentenar_lote(caminhos, motivo=""):
    """Manda vários arquivos (duplicados) para a quarentena de uma vez, num único registro que o 'desfazer' reverte inteiro."""
    with _op_lock:
        QUAR.mkdir(exist_ok=True)
        lote, feitos, falhas = _novo_id(), [], []
        for i, c in enumerate(caminhos):
            p = Path(c)
            try:
                if not p.is_file():
                    raise ValueError("o arquivo não está mais lá")
                if (m := protegido_escrita(p)):
                    raise ValueError(f"não mexo: {m}")
                destino = QUAR / f"{lote}-{i:04d}.quarentena"  # índice no nome: ids por segundo colidiriam em lotes grandes
                _mover_seguro(p, destino)
                feitos.append({"guardado": str(destino), "original": str(p)})
            except (OSError, ValueError, shutil.Error) as e:
                falhas.append({"caminho": str(p), "erro": _msg(e)})
        if not feitos:
            raise ValueError(falhas[0]["erro"] if falhas else "não havia nada para fazer")
        e = _registrar("duplicados", f"Isolei {len(feitos)} arquivo(s) duplicado(s) na quarentena",
                       {"tipo": "quarentena_lote", "itens": feitos}, n=len(feitos), motivo=motivo)
        return {"id": e["id"], "texto": e["texto"], "feitos": len(feitos), "pastas_criadas": 0, "falhas": falhas[:50],
                "total_falhas": len(falhas), "pode_desfazer": True}


def _e_caminho_abs(s):
    s = str(s or "").strip()
    return Path(s).is_absolute() or bool(re.match(r"^[A-Za-z]:[\\/]", s)) or s.startswith("\\\\")


def resolver_item(ref, base=None):
    """Texto do usuário -> arquivo ou pasta que existe: caminho completo, ou nome dentro de `base` (ou das pastas conhecidas)."""
    t = os.path.expandvars(str(ref or "").strip().strip("\"'“”«»"))
    if _e_caminho_abs(t):
        if not os.path.lexists(t):
            raise ValueError(f"«{t}» não existe")
        return Path(t)
    pastas = [Path(base)] if base else [Path.home(), *pastas_conhecidas().values()]
    achados = {str(p.resolve()): p for p in (b / t for b in pastas) if os.path.lexists(p)}
    if len(achados) > 1:
        raise ValueError(f"há mais de um «{t}»: " + "; ".join(achados) + ". Diga o endereço completo")
    if not achados:
        raise ValueError(f"não encontrei «{t}». Diga o endereço completo ou a pasta onde ele está")
    return next(iter(achados.values()))
