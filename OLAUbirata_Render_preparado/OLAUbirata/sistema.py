"""Olhos do assistente no próprio computador: vigia processos, rede e programas de
inicialização por conta própria e explica o que cada app está fazendo.
Só lê informações: nunca encerra, apaga ou altera nada."""
import difflib
import ipaddress
import os
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import psutil

import organizador as org

WIN = sys.platform == "win32"
INTERVALO = float(os.getenv("SISTEMA_INTERVALO", 10))
NCPU, EU = psutil.cpu_count() or 1, os.getpid()
RAIZ_WIN = os.environ.get("SystemRoot", r"C:\Windows").lower()
NOMES_WIN = {"svchost.exe", "lsass.exe", "csrss.exe", "winlogon.exe", "services.exe", "smss.exe",
             "wininit.exe", "taskhostw.exe", "explorer.exe", "spoolsv.exe"}
INCOMUM = re.compile(r"[\\/](temp|tmp|downloads|public|\$recycle\.bin)[\\/]|^/dev/shm/", re.I)
MINERADOR = ("xmrig", "minerd", "nicehash", "cpuminer", "nbminer", "phoenixminer", "lolminer")
REMOTO = ("anydesk", "teamviewer", "rustdesk", "vnc", "ngrok", "ammyy", "supremo", "radmin", "screenconnect", "meshagent")
PORTAS_RUINS = {4444, 1337, 31337, 6667, 12345}
PERIGOSO = re.compile(r"-e(nc(odedcommand)?)?\s+[A-Za-z0-9+/=]{40,}|downloadstring|invoke-expression|\biex\b|"
                      r"frombase64string|certutil.*-urlcache|mshta\s+http|bitsadmin.*transfer", re.I)
OCULTO = re.compile(r"-w(indowstyle)?\s+hidden|-ep\s+bypass|-executionpolicy\s+bypass|-nop\b", re.I)
SEGREDO = re.compile(r"(pass\w*|senha|token|secret|key|pwd)(=|\s)\S+", re.I)
VT_KEY = os.getenv("VT_KEY")  # opcional e grátis: virustotal.com > perfil > API key (só o hash é enviado)
ABUSE_KEY = os.getenv("ABUSE_KEY")  # grátis e sem limite apertado: auth.abuse.ch (MalwareBazaar)
ATTRS = ["pid", "name", "exe", "cmdline", "create_time", "ppid", "username", "cpu_percent", "memory_info"]

_s = {"ativo": False, "ciclos": 0, "ultimo": None, "cpu": {}, "inicio": {}}
_alertados, _quente = set(), defaultdict(int)


def _procs():
    for p in psutil.process_iter(ATTRS):
        if p.info["pid"] != EU:
            yield p.info


def _motivos(i):
    """Sinais suspeitos de um processo: [(nivel, texto)]."""
    nome, exe = (i["name"] or "").lower(), i["exe"] or ""
    cmd, r = " ".join(i["cmdline"] or []), []
    if WIN and exe and not exe.lower().startswith(RAIZ_WIN):
        if nome in NOMES_WIN:
            r.append(("alto", "tem nome de processo do Windows, mas roda de fora da pasta do Windows"))
        elif any(difflib.SequenceMatcher(None, nome, s).ratio() > .85 for s in NOMES_WIN):
            r.append(("alto", "nome muito parecido com o de um processo do Windows"))
    if exe.endswith(" (deleted)"):
        r.append(("alto", "o programa foi apagado do disco, mas continua rodando"))
    if INCOMUM.search(exe):
        r.append(("medio", f"roda de uma pasta incomum ({Path(exe).parent})"))
    if any(m in nome for m in MINERADOR):
        r.append(("alto", "nome de programa de mineração de criptomoeda"))
    elif any(m in nome for m in REMOTO):
        r.append(("medio", "ferramenta de acesso remoto: confira se foi você que abriu"))
    if PERIGOSO.search(cmd):
        r.append(("alto", "comando ofuscado ou que baixa e executa código da internet"))
    elif OCULTO.search(cmd):
        r.append(("medio", "comando rodando escondido ou ignorando as travas de segurança"))
    return r


def _alertar(chave, titulo, motivos, caminho=None):
    novos = [m for m in motivos if (chave, m[1]) not in _alertados]
    if not novos:
        return
    _alertados.update((chave, t) for _, t in novos)
    try:
        h = org._sha256(Path(caminho)) if caminho and os.path.isfile(caminho) else None
    except OSError:
        h = None
    org._emitir("alerta", titulo, min((n for n, _ in novos), key=org.ORDEM.get), caminho,
                [f"{titulo}: {t}" for _, t in novos], h)


def _local(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return a.is_private or a.is_loopback or a.is_link_local


def _rede():
    """([(pid, ip, porta)] de conexões para fora, {(pid, porta)} de portas abertas para a rede)."""
    est, esc = [], set()
    try:
        cs = psutil.net_connections("inet")
    except (psutil.AccessDenied, OSError):
        return est, esc
    for c in cs:
        if c.status == psutil.CONN_LISTEN and c.laddr and not ipaddress.ip_address(c.laddr.ip).is_loopback:
            esc.add((c.pid, c.laddr.port))
        elif c.status == psutil.CONN_ESTABLISHED and c.raddr and not _local(c.raddr.ip):
            est.append((c.pid, c.raddr.ip, c.raddr.port))
    return est, esc


def _inicializacao():
    """Tudo que liga junto com o computador: {identificador: comando}."""
    itens, pastas = {}, [Path.home() / ".config" / "autostart"]
    if WIN:
        import winreg
        for raiz, rn in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
            for sub in (r"Software\Microsoft\Windows\CurrentVersion\Run", r"Software\Microsoft\Windows\CurrentVersion\RunOnce"):
                fim = sub.rsplit("\\", 1)[-1]
                try:
                    with winreg.OpenKey(raiz, sub) as k:
                        for n in range(winreg.QueryInfoKey(k)[1]):
                            nome, val, _ = winreg.EnumValue(k, n)
                            itens[f"{rn}\\{fim}\\{nome}"] = str(val)
                except OSError:
                    pass
        pastas = [Path(os.path.expandvars(p)) for p in (r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup",
                                                        r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs\Startup")]
    for p in pastas:
        if p.is_dir():
            itens.update({f"pasta {f.name}": str(f) for f in p.iterdir()})
    return itens


def _ciclo(base):
    cpus, sinalizados, nomes = {}, set(), {}
    for i in _procs():
        pid, nome = i["pid"], i["name"] or "?"
        chave, cpu = (pid, i["create_time"]), (i["cpu_percent"] or 0) / NCPU
        cpus[pid], nomes[pid] = cpu, nome
        _quente[chave] = _quente[chave] + 1 if cpu > 60 else 0
        mot = _motivos(i)
        if _quente[chave] >= 6:
            mot.append(("medio", "CPU alta e contínua há mais de 1 minuto (mineração, ou só um jogo/render pesado)"))
        if mot:
            sinalizados.add(pid)
            _alertar(chave, f"{nome} (PID {pid})", mot, i["exe"])
    _s["cpu"] = cpus
    est, esc = _rede()
    for pid, ip, porta in est:
        if pid in sinalizados or porta in PORTAS_RUINS:
            _alertar((pid, ip, porta), f"{nomes.get(pid, '?')} (PID {pid})",
                     [("alto" if pid in sinalizados else "medio", f"conectado a {ip}:{porta}, fora da sua rede")])
    if "esc" in base:
        for pid, porta in esc - base["esc"]:
            _alertar((pid, porta), f"{nomes.get(pid, '?')} (PID {pid})", [("medio", f"abriu a porta {porta} para a rede")])
    base["esc"] = esc
    ini = _inicializacao()
    if "ini" in base:
        for k, v in ini.items():
            if k not in base["ini"]:
                forte = INCOMUM.search(v) or PERIGOSO.search(v)
                _alertar(k, "Novo programa de inicialização", [("alto" if forte else "medio", f"{k} agora liga com o computador: {v[:150]}")])
    base["ini"], _s["inicio"] = ini, ini


def _vigia():
    base = {}
    org._emitir("status", "Vigia do sistema iniciado (processos, rede e inicialização)")
    while True:
        try:
            _ciclo(base)
            _s.update(ciclos=_s["ciclos"] + 1, ultimo=datetime.now().strftime("%H:%M:%S"))
        except Exception as e:
            org._emitir("erro", f"vigia do sistema: {type(e).__name__}: {e}")
            time.sleep(5)
        time.sleep(INTERVALO)


def iniciar():
    if not _s["ativo"]:
        _s["ativo"] = True
        threading.Thread(target=_vigia, name="vigia-sistema", daemon=True).start()

# ------------------------------------------------------------ inspeção de apps


def _app(nome):
    return re.sub(r"\.exe$", "", nome or "?", flags=re.I).lower()


def apps():
    """Processos agrupados por app, do que mais usa memória para o que menos usa."""
    conx = defaultdict(list)
    for pid, ip, porta in _rede()[0]:
        conx[pid].append(f"{ip}:{porta}")
    g = {}
    for i in _procs():
        a = g.setdefault(_app(i["name"]), {"app": _app(i["name"]), "exe": i["exe"], "processos": 0, "ram_mb": 0.0,
                                          "cpu": 0.0, "conexoes": [], "motivos": [], "pids": []})
        a["processos"] += 1
        a["ram_mb"] += (i["memory_info"].rss if i["memory_info"] else 0) / 2 ** 20
        a["cpu"] += _s["cpu"].get(i["pid"], 0)
        a["conexoes"] += conx.get(i["pid"], [])
        a["motivos"] += [t for _, t in _motivos(i)]
        a["pids"].append(i["pid"])
    return sorted(g.values(), key=lambda a:-a["ram_mb"])


def admin():
    """True se o vigia está rodando com privilégio de administrador (Windows) ou root."""
    if WIN:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def _bazaar(h):
    """Base gratuita da abuse.ch com malwares conhecidos. Não achar = 'não é malware conhecido', não 'é seguro'."""
    req = urllib.request.Request("https://mb-api.abuse.ch/api/v1/", headers={"Auth-Key": ABUSE_KEY},
                                 data=urllib.parse.urlencode({"query": "get_info", "hash": h}).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            r = json.load(resp)
    except (OSError, ValueError):
        return None
    if r.get("query_status") == "hash_not_found":
        return "não consta como malware conhecido"
    return f"MALWARE CONHECIDO: {(r.get('data') or [{}])[0].get('signature') or 'família não informada'}" if r.get("query_status") == "ok" else None


def _defender(exe):
    """Varredura do Windows Defender só neste arquivo, sem remover nada (código 0 = limpo, 2 = ameaça)."""
    mp = r"C:\Program Files\Windows Defender\MpCmdRun.exe"
    if not os.path.isfile(mp):
        return None
    try:
        c = subprocess.run([mp, "-Scan", "-ScanType", "3", "-File", exe, "-DisableRemediation"], capture_output=True,
                           timeout=120, creationflags=0x08000000).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: "nenhuma ameaça encontrada", 2: "AMEAÇA DETECTADA"}.get(c)


_verif = {}  # cache por caminho do exe: assinatura e hash não mudam enquanto o arquivo é o mesmo


def verificar_exe(exe):
    """Fatos reais sobre o executável (feitos pelo código, não pelo LLM): assinatura, SHA-256, VirusTotal."""
    if not exe or not os.path.isfile(exe):
        return None
    if exe in _verif:
        return _verif[exe]
    r = {}
    try:
        r["sha256"] = h = org._sha256(Path(exe))
    except OSError:
        h = None
    if WIN:
        ps = "$s=Get-AuthenticodeSignature -LiteralPath '%s';\"$($s.Status)|$($s.SignerCertificate.Subject)\"" % exe.replace("'", "''")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 timeout=20, creationflags=0x08000000).stdout.strip()
            st, _, quem = out.partition("|")
            r["assinatura"] = {"Valid": "válida", "NotSigned": "sem assinatura"}.get(st, st or None)
            r["assinado_por"] = (re.search(r"CN=([^,]+)", quem) or [None, None])[1]
        except (OSError, subprocess.SubprocessError):
            pass
    if h and VT_KEY:
        try:
            req = urllib.request.Request(f"https://www.virustotal.com/api/v3/files/{h}", headers={"x-apikey": VT_KEY})
            with urllib.request.urlopen(req, timeout=10) as resp:
                st = json.load(resp)["data"]["attributes"]["last_analysis_stats"]
            r["virustotal"] = f"{st['malicious']} detecções maliciosas, {st['suspicious']} suspeitas, {st['harmless'] + st['undetected']} limpas"
        except urllib.error.HTTPError as e:
            r["virustotal"] = "arquivo desconhecido pelo VirusTotal" if e.code == 404 else None
        except (OSError, KeyError, ValueError):
            pass
    if h and ABUSE_KEY:
        r["malwarebazaar"] = _bazaar(h)
    if WIN:
        r["defender"] = _defender(exe)
    _verif[exe] = r
    return r


def inspecionar(nome):
    """Raio-x do app: quem o abriu, o que roda, com quem conversa na internet e que portas abriu."""
    a = next((x for x in apps() if _app(nome) in x["app"]), None)
    if not a:
        raise ValueError("não achei esse app rodando agora")
    p = psutil.Process(a["pids"][0])
    info = {"app": a["app"], "processos": a["processos"], "ram_mb": round(a["ram_mb"]), "cpu": round(a["cpu"], 1),
            "exe": a["exe"], "verificacao": verificar_exe(a["exe"]), "motivos": sorted(set(a["motivos"])), "conexoes": sorted(set(a["conexoes"]))[:8]}
    for campo, fn in (("aberto_por", lambda: p.parent().name() if p.parent() else None),
                      ("usuario", p.username),
                      ("desde", lambda: datetime.fromtimestamp(p.create_time()).strftime("%d/%m %H:%M")),
                      ("comando", lambda: SEGREDO.sub(r"\1=***", " ".join(p.cmdline()))[:200]),
                      ("portas_abertas", lambda: sorted({c.laddr.port for c in (getattr(p, "net_connections", None) or p.connections)() if c.status == psutil.CONN_LISTEN}))):
        try:
            info[campo] = fn()
        except (psutil.Error, OSError):
            info[campo] = None
    return info


def contexto(msg):
    """Relatório curto do computador agora, para o LLM conversar em cima."""
    m, ap = msg.lower(), apps()
    cpu, mem, disco = psutil.cpu_percent(0.3), psutil.virtual_memory(), psutil.disk_usage(os.path.abspath(os.sep))
    dias = (time.time() - psutil.boot_time()) / 86400
    l = [f"CPU {cpu:.0f}% · RAM {mem.percent:.0f}% ({mem.used / 2**30:.1f}/{mem.total / 2**30:.1f} GB) · disco {disco.percent:.0f}% · ligado há {dias:.1f} dias",
         f"Vigia com privilégio de administrador: {'sim' if admin() else 'não (alguns dados podem faltar)'}",
         "Apps que mais usam memória:"]
    l += [f"- {a['app']}: {a['processos']} processos, {a['ram_mb']:.0f} MB, CPU {a['cpu']:.0f}%, {len(a['conexoes'])} conexões externas" for a in ap[:8]]
    for a in ap:  # apps citados na pergunta ganham raio-x completo
        if len(a["app"]) > 3 and a["app"] in m:
            try:
                l.append("Raio-x de " + a["app"] + ": " + "; ".join(f"{k}={v}" for k, v in inspecionar(a["app"]).items() if v not in (None, [], "")))
            except (ValueError, psutil.Error):
                pass
    atencao = []
    if mem.percent > 85:
        atencao.append(f"memória quase cheia; o maior consumidor é {ap[0]['app']}")
    if disco.percent > 90:
        atencao.append("disco quase cheio")
    if dias > 14:
        atencao.append(f"computador ligado há {dias:.0f} dias sem reiniciar")
    if len(_s["inicio"]) > 15:
        atencao.append(f"{len(_s['inicio'])} programas ligam junto com o computador")
    atencao += [f"{a['app']} usando muita CPU agora" for a in ap if a["cpu"] > 50]
    l.append("Pontos de atenção: " + ("; ".join(atencao) or "nenhum"))
    al = [e for e in org.monitor_eventos() if e["tipo"] == "alerta"][-8:]
    l.append("Alertas recentes do vigia: " + ("" if al else "nenhum"))
    l += [f"- {e['t']} [{e['nivel']}] {'; '.join(e['motivos'])}" for e in al]
    return "\n".join(l)[:3500]
