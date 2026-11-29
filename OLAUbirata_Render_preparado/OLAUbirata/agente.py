"""Agente do PC: investiga sozinho, mostra cada achado com o ENDEREÇO do problema e conserta quando você pede.

Tudo que aparece aqui vem de checagens reais do código (nome, pasta, assinatura digital, hash, Windows Defender,
ClamAV, MalwareBazaar/VirusTotal se tiver chave), nunca de um palpite do LLM. Nenhuma ação apaga nada: arquivos vão
para a quarentena e configurações ficam no histórico, então quase tudo tem "Desfazer" (ver acoes.py).
Limite honesto: heurística + antivírus não pegam tudo. "Nada encontrado" não é garantia de PC limpo.
"""
import hashlib
import caminhos
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

import psutil

import acoes
import organizador as org
import sistema

WIN = sys.platform == "win32"
NIVEL = {"alto": 0, "medio": 1, "baixo": 2}
EXT_PROG = {".exe", ".dll", ".scr", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".hta", ".jar", ".com",
            ".pif", ".wsf"}
EXT_BIN = {".exe", ".dll", ".scr", ".msi", ".com"}
EXT_PACOTE = {".zip", ".rar", ".7z", ".iso", ".img"}
PIRATA = re.compile(r"(?<![a-z])(crack(ed|eado)?|keygen|key[-_. ]?gen|patcher|repack|warez|nulled|activator|ativador|cr[aá]ck)(?![a-z])", re.I)
ATIVADOR = re.compile(r"kms[-_ ]?pico|kmsauto|kms[-_ ]?nano|re[-_ ]?loader|hwid[-_ ]?gen|microsoft[-_ ]?toolkit|windows[-_ ]?loader|"
                      r"autokms|kmsemu|oem[-_ ]?activ", re.I)
USUARIO = re.compile(r"[\\/]users[\\/][^\\/]+[\\/](downloads|desktop|documents|appdata[\\/]roaming|appdata[\\/]local[\\/]temp)[\\/]|"
                     r"[\\/]users[\\/]public[\\/]|[\\/]programdata[\\/]|[\\/]temp[\\/]|^/tmp/|^/dev/shm/", re.I)
FORNECEDORES = re.compile(r"adobe|microsoft|windowsupdate|symantec|norton|kaspersky|avast|avg\.|eset|malwarebytes|autodesk|mcafee|"
                          r"bitdefender|virustotal|defender|sophos|trendmicro|avira|corel|jetbrains|vmware", re.I)
PORTAS_REMOTO = {3389: "Área de Trabalho Remota", 5900: "VNC", 5985: "PowerShell remoto", 23: "Telnet"}

_f, _lock = {}, threading.RLock()  # achados {id: dict}; chaves que começam com "_" são privadas (nunca vão para o navegador)
_run = {}  # {caminho normalizado: [pids]} dos programas rodando (refeito a cada varredura)
_epoca = [0]
estado = {"rodando": False, "etapa": "", "pct": 0, "ultimo": None, "segundos": None, "erro": None, "arquivos": 0,
          "clamav": None, "auto": False, "ciclos": 0, "admin": None}


def _agora():
    return datetime.now().strftime("%H:%M:%S")


def _nc(p):
    return os.path.normcase(os.path.abspath(p))


# ------------------------------------------------------------------ achados
def _registrar(cat, pontos, titulo, motivos, caminho=None, conf=False, piso=None, passos=(), vai=(), meta=None, **priv):
    """Cria ou funde um achado. Dois sinais sobre o mesmo arquivo viram UM cartão com os pontos somados."""
    aid = hashlib.sha1((_nc(caminho) if caminho else f"{cat}|{titulo}").encode()).hexdigest()[:10]
    with _lock:
        a = _f.get(aid)
        if a and a["_epoca"] == _epoca[0]:  # já visto nesta varredura: funde
            a["_pontos"] = max(a["_pontos"], pontos) + (1 if pontos and a["_pontos"] else 0)
            a["porque"] += [m for m in motivos if m not in a["porque"]]
            a["vai"] += [v for v in vai if v not in a["vai"]]
            a["passos"] += [p for p in passos if p not in a["passos"]]
            a["confirmado"] = a["confirmado"] or conf
            a["_acoes"] += [x for x in priv.pop("_acoes", []) if x not in a["_acoes"]]
            a["meta"].update(meta or {})
            a["_piso"] = min(a["_piso"], NIVEL[piso or "baixo"])
            a.update(priv)
        else:
            a = {"id": aid, "cat": cat, "titulo": titulo, "caminho": caminho, "porque": list(motivos), "confirmado": conf,
                 "passos": list(passos), "vai": list(vai), "meta": dict(meta or {}), "visto": _agora(), "_pontos": pontos,
                 "_piso": NIVEL[piso or "baixo"], "_epoca": _epoca[0], "_acoes": priv.pop("_acoes", []),
                 "ignorado": bool(a and a.get("ignorado")), "resolvido": False, "log": None, **priv}
            _f[aid] = a
        niv = 0 if a["confirmado"] or a["_pontos"] >= 5 else 1 if a["_pontos"] >= 2 else 2
        a["nivel"] = ("alto", "medio", "baixo")[min(niv, a["_piso"])]
    return a


def publico(a):
    return {k: v for k, v in a.items() if not k.startswith("_")}


def listar():
    with _lock:
        return [publico(a) for a in sorted(_f.values(), key=lambda a: (a["resolvido"], NIVEL[a["nivel"]], -a["_pontos"]))]


def _limpar_antigos():
    with _lock:
        for k in [k for k, a in _f.items() if a["_epoca"] != _epoca[0] and not a["resolvido"]]:
            del _f[k]


# ------------------------------------------------------------------ ação por tipo de achado
def _acoes_arquivo(caminho):
    """(lista de ações, motivo de recusa). Fecha o programa se estiver rodando e manda o arquivo para a quarentena."""
    if m := acoes.protegido_caminho(caminho):
        return [], f"não mexo: {m}"
    rodando = _nc(caminho) in _run
    return [{"tipo": "isolar" if rodando else "quarentena", "caminho": caminho}], None


def _vai(ac):
    t = ac["tipo"]
    return {"isolar": lambda: f"Fechar e isolar {ac.get('caminho')}", "quarentena": lambda: f"Isolar {ac.get('caminho')} (quarentena)",
            "encerrar": lambda: f"Fechar {Path(ac.get('caminho', '?')).name}", "inicio": lambda: "Tirar da inicialização do Windows",
            "tarefa": lambda: "Desativar a tarefa agendada", "defender": lambda: "Tirar a exclusão do Defender",
            "hosts": lambda: "Comentar as linhas suspeitas do arquivo hosts", "temp": lambda: "Apagar temporários com mais de 2 dias",
            "config": lambda: "Abrir a tela certa do Windows"}[t]()


def _passos_arquivo(caminho, rodando):
    nome = Path(caminho).name
    p = [f"Clique em “Abrir local” aqui para ir direto à pasta de {nome}."]
    if rodando:
        p.append(f"Abra o Gerenciador de Tarefas (Ctrl+Shift+Esc), ache “{nome}” e clique em Finalizar tarefa.")
    p += ["Mova o arquivo para fora da pasta (ou apague) e esvazie a Lixeira.",
          "Se for crack ou ativador, apague também o instalador original e a pasta de onde veio."]
    return p


# ------------------------------------------------------------------ avaliação de um arquivo
def _empacotado(p):
    try:
        with open(p, "rb") as f:
            b = f.read(1 << 20)
    except OSError:
        return False
    return len(b) > 50_000 and len(zlib.compress(b, 1)) / len(b) > 0.95


def _ler_verif(v):
    """Transforma a verificação real do sistema.verificar_exe em (pontos, motivos, confirmado)."""
    pts, mot, conf = 0, [], False
    if not v:
        return pts, mot, conf
    if "AMEAÇA" in (v.get("defender") or ""):
        pts, conf = pts + 8, True
        mot.append("O Windows Defender detectou ameaça neste arquivo")
    if (v.get("malwarebazaar") or "").startswith("MALWARE"):
        pts, conf = pts + 8, True
        mot.append(v["malwarebazaar"].capitalize() + " (base abuse.ch)")
    vt = v.get("virustotal") or ""
    if n := re.match(r"(\d+) detec", vt):
        if int(n.group(1)) >= 3:
            pts, conf = pts + 6, True
        elif int(n.group(1)):
            pts += 2
        if int(n.group(1)):
            mot.append("VirusTotal: " + vt)
    ass = v.get("assinatura")
    if ass == "válida":
        pts -= 3
    elif ass == "HashMismatch":
        pts += 5
        mot.append("A assinatura digital está quebrada: o arquivo foi alterado depois de assinado")
    elif ass == "sem assinatura":
        pts += 1
        mot.append("Sem assinatura digital (não dá para saber quem fez)")
    elif ass == "NotTrusted":
        pts += 2
        mot.append("Assinatura digital de um fabricante que o Windows não confia")
    return pts, mot, conf


def _sinais_nome(p):
    pts, mot = 0, []
    if ATIVADOR.search(p.name) or ATIVADOR.search(p.parent.name):
        pts += 4
        mot.append("Nome de ativador de Windows/Office (KMS e parecidos): quase sempre vem com malware junto")
    elif PIRATA.search(p.name) or PIRATA.search(p.parent.name):
        pts += 2
        mot.append("Nome ou pasta de programa crackeado (crack, keygen, patch…): a forma mais comum de pegar vírus")
    return pts, mot


def _avaliar(caminho, pontos=0, motivos=(), profundo=True):
    """Soma todos os sinais de um arquivo: (pontos, motivos, verificação, confirmado)."""
    p, mot, conf, v = Path(caminho), list(motivos), False, None
    pts, m = _sinais_nome(p)
    pontos, mot = pontos + pts, mot + [x for x in m if x not in mot]
    if USUARIO.search(str(p)) and p.suffix.lower() in EXT_PROG:
        pontos += 1
    if p.is_file() and p.suffix.lower() in EXT_BIN:
        if profundo:
            v = sistema.verificar_exe(str(p))
            pts, m, conf = _ler_verif(v)
            pontos, mot = pontos + pts, mot + [x for x in m if x not in mot]
        if pontos >= 1 and p.suffix.lower() in {".exe", ".dll", ".scr"} and _empacotado(p):
            pontos += 1
            mot.append("Arquivo compactado/embaralhado (comum em malware, mas também em instaladores legítimos)")
    return pontos, mot, v, conf


# ------------------------------------------------------------------ varreduras
def _etapa(txt, pct):
    estado.update(etapa=txt, pct=pct)


def _atualizar_rodando():
    _run.clear()
    for p in psutil.process_iter(["pid", "exe"]):
        try:
            if p.info["exe"]:
                _run.setdefault(_nc(p.info["exe"]), []).append(p.info["pid"])
        except (psutil.Error, OSError):
            pass


def _processos():
    grupos = {}
    for i in sistema._procs():
        mot = sistema._motivos(i)
        if mot:
            g = grupos.setdefault(i["exe"] or i["name"] or "?", {"i": i, "mot": [], "pids": [], "ram": 0.0})
            g["mot"] += mot
            g["pids"].append(i["pid"])
            g["ram"] += (i["memory_info"].rss if i["memory_info"] else 0) / 2 ** 20
    for exe, g in grupos.items():
        i, nome = g["i"], (g["i"]["name"] or "?")
        pts = sum(5 if n == "alto" else 1.5 for n, _ in {(n, t) for n, t in g["mot"]})
        textos = sorted({t for _, t in g["mot"]})
        remoto = any(r in nome.lower() for r in sistema.REMOTO)
        existe = os.path.isfile(exe)
        conf = False
        if existe:
            pts, textos, _, conf = _avaliar(exe, pts, textos)
        ac, recusa = _acoes_arquivo(exe) if existe else ([], "o arquivo não está mais no disco")
        passos = _passos_arquivo(exe, True) if existe else ["O arquivo já sumiu do disco, mas o programa continua na memória: reiniciar o PC encerra."]
        if remoto:
            passos = ["Se foi você quem instalou e abriu, está tudo certo. Se não, feche e desinstale em Configurações > Aplicativos."] + passos
        _registrar("vigilancia" if remoto else "programa", pts, f"{nome} está rodando agora", textos + ([recusa] if recusa else []),
                   exe if existe else None, conf, "medio" if remoto else None, passos, [_vai(x) for x in ac],
                   {"pids": g["pids"][:6], "ram_mb": round(g["ram"]), "processos": len(g["pids"])}, _acoes=ac)


def _inicio():
    for it in acoes.listar_inicio():
        cam, cmd, mot, pts = it.get("caminho") or "", it["comando"], [], 0
        existe = os.path.isfile(cam)
        if sistema.PERIGOSO.search(cmd):
            pts += 5
            mot.append("O comando de inicialização baixa ou executa código escondido da internet")
        elif sistema.OCULTO.search(cmd):
            pts += 2
            mot.append("Liga escondido ou ignorando as travas de segurança do PowerShell")
        if cam and not existe:
            pts += 2
            mot.append("Aponta para um arquivo que já não existe (resto de programa apagado ou malware que se escondeu)")
        if USUARIO.search(cmd):
            pts += 2
            mot.append("Liga junto com o PC a partir de uma pasta de usuário/temporária")
        conf = False
        if existe:
            pts, mot, _, conf = _avaliar(cam, pts, mot, profundo=pts > 0)
        if pts < 2 and not conf:
            continue
        ac = [{"tipo": "inicio"}]
        if existe and not conf and pts < 5:
            pass
        elif existe:
            ac += _acoes_arquivo(cam)[0]
        _registrar("inicio", pts, f"Liga com o Windows: {it['nome']}", mot, cam if existe else None, conf, None,
                   ["Abra o Gerenciador de Tarefas (Ctrl+Shift+Esc) > aba “Aplicativos de inicialização”.", f"Clique em “{it['nome']}” e depois em Desabilitar."],
                   [_vai(x) | {} if False else _vai({**x, "caminho": cam}) for x in ac], {"comando": cmd[:200]}, _acoes=ac, _item=it)


def _powershell_json(script):
    try:
        out = acoes._ps(script, timeout=60).strip()
    except (ValueError, subprocess.SubprocessError, OSError):
        return []
    try:
        d = json.loads(out) if out else []
    except ValueError:
        return []
    return d if isinstance(d, list) else [d]


def _tarefas():
    for t in _powershell_json(
            r"Get-ScheduledTask | Where-Object {$_.TaskPath -notlike '\Microsoft\*' -and $_.State -ne 'Disabled'} | ForEach-Object {"
            r"$a=$_.Actions | Select-Object -First 1; [pscustomobject]@{p=$_.TaskPath;n=$_.TaskName;e=$a.Execute;a=$a.Arguments}} | ConvertTo-Json -Compress"):
        exe, args, nome = os.path.expandvars(t.get("e") or ""), t.get("a") or "", t.get("n") or "?"
        cmd, pts, mot = f"{exe} {args}", 0, []
        if sistema.PERIGOSO.search(cmd):
            pts += 5
            mot.append("A tarefa baixa ou executa código escondido da internet")
        elif sistema.OCULTO.search(cmd):
            pts += 2
            mot.append("A tarefa roda escondida ou ignorando as travas de segurança")
        if USUARIO.search(exe):
            pts += 2
            mot.append("A tarefa executa um programa de pasta de usuário/temporária")
        conf = False
        if os.path.isfile(exe):
            pts, mot, _, conf = _avaliar(exe, pts, mot, profundo=pts > 0)
        if pts < 2 and not conf:
            continue
        cam = exe if os.path.isfile(exe) else None
        ac = [{"tipo": "tarefa", "caminho": (t.get("p") or "\\") + nome}] + (_acoes_arquivo(cam)[0] if cam and (conf or pts >= 5) else [])
        _registrar("tarefa", pts, f"Tarefa agendada suspeita: {nome}", mot, cam, conf, None,
                   ["Aperte Win+R, digite taskschd.msc e Enter.", f"Em “Biblioteca do Agendador de Tarefas” ache “{nome}”.", "Clique com o botão direito > Desabilitar."],
                   [_vai({**x, "caminho": cam}) for x in ac], {"comando": cmd[:200]}, _acoes=ac)


def _defender():
    st = _powershell_json("Get-MpComputerStatus | Select-Object RealTimeProtectionEnabled,AntivirusEnabled,AntivirusSignatureAge | ConvertTo-Json -Compress")
    if st and (st[0].get("RealTimeProtectionEnabled") is False or st[0].get("AntivirusEnabled") is False):
        _registrar("defender", 6, "A proteção em tempo real do Windows Defender está DESLIGADA",
                   ["Malware e cracks costumam desligar o antivírus para não serem vistos. Se você usa outro antivírus, ignore."],
                   vai=[_vai({"tipo": "config"})], passos=["Configurações > Privacidade e segurança > Segurança do Windows > Proteção contra vírus > ative a Proteção em tempo real."],
                   _acoes=[{"tipo": "config", "uri": "windowsdefender:"}])
    ex = _powershell_json("Get-MpPreference | Select-Object ExclusionPath,ExclusionProcess,ExclusionExtension | ConvertTo-Json -Compress")
    for campo, tipo in (("ExclusionPath", "caminho"), ("ExclusionProcess", "processo"), ("ExclusionExtension", "extensao")):
        for v in (ex[0].get(campo) or [] if ex else []):
            pts = 2 + (3 if USUARIO.search(str(v)) or PIRATA.search(str(v)) else 0)
            _registrar("defender", pts, f"Exclusão no Defender: {v}",
                       ["O antivírus foi instruído a NÃO olhar isto. Instaladores de crack fazem isso; jogos e ferramentas de desenvolvedor também (confira se foi você)."],
                       str(v) if tipo == "caminho" and os.path.exists(str(v)) else None, vai=[_vai({"tipo": "defender"})],
                       passos=["Segurança do Windows > Proteção contra vírus > Gerenciar configurações > Exclusões > remova o item."],
                       _acoes=[{"tipo": "defender", "campo": tipo, "valor": str(v)}])
    ameacas = {a.get("ThreatID"): a for a in _powershell_json("Get-MpThreat | Select-Object ThreatID,ThreatName,IsActive | ConvertTo-Json -Compress")}
    for d in _powershell_json("Get-MpThreatDetection | Select-Object ThreatID,Resources,ActionSuccess | ConvertTo-Json -Compress"):
        a = ameacas.get(d.get("ThreatID"), {})
        for r in d.get("Resources") or []:
            cam = re.sub(r"^file:_", "", str(r))
            if os.path.isfile(cam):
                ac, recusa = _acoes_arquivo(cam)
                _registrar("arquivo", 9, f"O Defender detectou {a.get('ThreatName') or 'uma ameaça'} e o arquivo ainda está aqui",
                           ["Detecção do próprio Windows Defender" + (" (ainda ativa)" if a.get("IsActive") else "")] + ([recusa] if recusa else []), cam, True, None,
                           _passos_arquivo(cam, _nc(cam) in _run), [_vai(x) for x in ac], _acoes=ac)


def _hosts():
    h = acoes.RAIZ_WIN / "System32" / "drivers" / "etc" / "hosts"
    try:
        linhas = h.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    ruins = []
    for l in linhas:
        t = l.split("#")[0].split()
        if len(t) >= 2 and t[1].lower() != "localhost" and (t[0] not in ("127.0.0.1", "::1", "0.0.0.0") or FORNECEDORES.search(" ".join(t[1:]))):
            ruins.append(l.strip())
    if ruins:
        _registrar("hosts", 5, f"O arquivo hosts bloqueia ou desvia {len(ruins)} site(s)",
                   ["Cracks bloqueiam sites de fabricantes (Adobe, Microsoft, antivírus) aqui, e malware desvia bancos para sites falsos."] + ruins[:4],
                   str(h), vai=[_vai({"tipo": "hosts"})],
                   passos=["Abra o Bloco de Notas como administrador.", f"Abra {h}", "Apague as linhas citadas acima e salve."],
                   _acoes=[{"tipo": "hosts", "linhas": ruins}])


def _filetime(v):
    return datetime.fromtimestamp((v - 116444736000000000) / 1e7) if v else None


def _camera_microfone():
    """Quem usou câmera/microfone: o Windows registra cada programa (e quando). Aberto agora = Stop zerado."""
    import winreg
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"
    for dev, nome in (("webcam", "câmera"), ("microphone", "microfone")):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{base}\\{dev}\\NonPackaged") as k:
                for n in range(winreg.QueryInfoKey(k)[0]):
                    sub = winreg.EnumKey(k, n)
                    cam = sub.replace("#", "\\")
                    with winreg.OpenKey(k, sub) as s:
                        ini, fim = (winreg.QueryValueEx(s, x)[0] for x in ("LastUsedTimeStart", "LastUsedTimeStop"))
                    agora, recente = fim == 0 and ini, _filetime(fim) and (datetime.now() - _filetime(fim)).days < 2
                    if not (agora or recente) or not os.path.isfile(cam):
                        continue
                    pts, mot, v, conf = _avaliar(cam, 2 if agora else 0, [f"Usando a {nome} AGORA" if agora else f"Usou a {nome} em {_filetime(fim):%d/%m %H:%M}"])
                    if USUARIO.search(cam):
                        pts += 2
                    if pts < 2 and not conf:
                        continue
                    ac, recusa = _acoes_arquivo(cam)
                    _registrar("vigilancia", pts, f"{Path(cam).name} usa a {nome}", mot + ([recusa] if recusa else []), cam, conf, "medio", _passos_arquivo(cam, bool(agora)),
                               [_vai(x) for x in ac], _acoes=ac)
        except OSError:
            continue


def _vigilancia():
    if WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Terminal Server") as k:
                if winreg.QueryValueEx(k, "fDenyTSConnections")[0] == 0:
                    _registrar("vigilancia", 3, "A Área de Trabalho Remota está LIGADA: alguém na rede pode tentar controlar este PC",
                               ["Se você não usa, desligue. É uma porta clássica de invasão."], vai=[_vai({"tipo": "config"})],
                               passos=["Configurações > Sistema > Área de Trabalho Remota > desligue."],
                               _acoes=[{"tipo": "config", "uri": "ms-settings:remotedesktop"}])
        except OSError:
            pass
        _camera_microfone()
    nomes = {}
    for pid, porta in sistema._rede()[1]:
        if porta in PORTAS_REMOTO:
            try:
                nomes[porta] = psutil.Process(pid).name()
            except psutil.Error:
                nomes[porta] = "?"
    for porta, quem in nomes.items():
        _registrar("vigilancia", 2, f"Porta {porta} ({PORTAS_REMOTO[porta]}) aberta para a rede por {quem}", ["Controle remoto exposto na rede. Confira se é você que usa."],
                   passos=["Se não usa acesso remoto, desligue o serviço ou bloqueie a porta no Firewall."])


def _raizes():
    h = Path.home()
    r = [h / n for n in ("Downloads", "Desktop", "Documents")] + [h / "AppData" / "Roaming", Path(os.environ.get("PUBLIC", "/nonexistent"))]
    r += [Path(d) for d in acoes.pastas_temp()] + [Path(p) for p in org._mon.get("pastas", [])]
    vistos, out = set(), []
    for p in r:
        if p.is_dir() and _nc(str(p)) not in vistos and not acoes._sob(p, acoes.BASE):
            vistos.add(_nc(str(p)))
            out.append(p)
    return out


def _arquivos():
    """Varre pastas de usuário e temporárias: sinais baratos em todos, verificação pesada só nos suspeitos, ClamAV em lote."""
    cands, total, binarios = {}, 0, []
    raizes = _raizes()
    for ri, raiz in enumerate(raizes):
        _etapa(f"Examinando {raiz}", 35 + 40 * ri // max(len(raizes), 1))
        n, fim = 0, time.time() + 90
        for dp, dns, fns in os.walk(raiz):
            dns[:] = [d for d in dns if d not in org.IGNORAR]
            for fn in fns:
                p = Path(dp) / fn
                ext = p.suffix.lower()
                if ext not in EXT_PROG | EXT_PACOTE | org.OFFICE | org.MACRO | {".pdf", ".lnk"} and not org.DUPLA.search(fn):
                    continue
                n += 1
                try:
                    r = org._riscos(p)
                except OSError:
                    continue
                pts, mot = sum(5 if x[0] == "alto" else 1 for x in r), [x[1] for x in r if x[0] == "alto" or ext in EXT_PROG]
                pn, mn = _sinais_nome(p)
                pts, mot = pts + pn, mot + mn
                if USUARIO.search(str(p)) and ext in EXT_PROG:
                    pts += 1
                if ext in EXT_BIN | {".bat", ".cmd", ".ps1", ".vbs", ".js", ".jar", ".scr"}:
                    binarios.append(str(p))
                if pts >= 2:
                    cands[str(p)] = (pts, mot)
            if n > 8000 or time.time() > fim:
                break
        total += n
    estado["arquivos"] = total
    for e in org.monitor_eventos():  # alertas que o vigia em tempo real já levantou
        if e["tipo"] == "alerta" and e["caminho"] and os.path.isfile(e["caminho"]):
            pts, mot = cands.get(e["caminho"], (0, []))
            cands[e["caminho"]] = (max(pts, 5 if e["nivel"] == "alto" else 2), mot + [m for m in e["motivos"] if m not in mot])
    _etapa("Conferindo com o ClamAV", 78)
    clam, est = org._clam_lote(binarios[:2000]) if binarios else ([], "sem executáveis")
    estado["clamav"] = est
    for p, sig in clam:
        pts, mot = cands.get(p, (0, []))
        cands[p] = (pts + 8, mot + [f"ClamAV identificou: {sig}"])
    ordem = sorted(cands.items(), key=lambda kv:-kv[1][0])
    for i, (p, (pts, mot)) in enumerate(ordem):
        _etapa(f"Verificando {Path(p).name}", 82 + 15 * i // max(len(ordem), 1))
        pts, mot, v, conf = _avaliar(p, pts, mot, profundo=i < 30)
        conf = conf or any(m.startswith("ClamAV identificou") for m in mot)
        if pts < 2 and not conf:
            continue
        ac, recusa = _acoes_arquivo(p)
        pirata = bool(PIRATA.search(p) or ATIVADOR.search(p))
        _registrar("arquivo", pts, ("Provável crack/ativador: " if pirata and not conf else "Arquivo suspeito: ") + Path(p).name, mot + ([recusa] if recusa else []),
                   p, conf, None, _passos_arquivo(p, _nc(p) in _run), [_vai(x) for x in ac], {"tamanho": os.path.getsize(p) if os.path.exists(p) else None,
                                                                                            "sha256": (v or {}).get("sha256")}, _acoes=ac)


def _peso():
    """Por que o PC está pesado: nunca marca como vírus, só aponta o que consome e oferece a correção."""
    m, apps = psutil.virtual_memory(), sistema.apps()
    for a in apps[:8]:
        if (a["ram_mb"] > 1500 or a["cpu"] > 40) and a["exe"]:
            ac = [] if acoes.protegido_caminho(a["exe"]) else [{"tipo": "encerrar", "caminho": a["exe"]}]
            _registrar("peso", 0, f"{a['app']} está pesando: {a['ram_mb'] / 1024:.1f} GB de memória, CPU {a['cpu']:.0f}%",
                       [f"Usa {100 * a['ram_mb'] / (m.total / 2 ** 20):.0f}% da memória do PC. Navegador, jogo e editor com muita memória é normal; feche se não estiver usando."],
                       a["exe"], piso="baixo", passos=["Abra o Gerenciador de Tarefas (Ctrl+Shift+Esc), clique em “" + a["app"] + "” e em Finalizar tarefa."],
                       vai=[_vai(x) for x in ac], meta={"ram_mb": round(a["ram_mb"]), "cpu": round(a["cpu"], 1), "processos": a["processos"]},
                       _acoes=ac, confirmar=True)
    t = acoes.tamanho_temp()
    if t > 300 * 2 ** 20:
        _registrar("peso", 0, f"{t / 2 ** 30:.1f} GB de arquivos temporários velhos ocupando o disco",
                   ["Sobras de instalações e programas. Apagar é seguro (só os com mais de 2 dias e que nenhum programa está usando)."], None, piso="baixo",
                   vai=[_vai({"tipo": "temp"})], passos=["Configurações > Sistema > Armazenamento > Arquivos temporários > Remover arquivos."],
                   _acoes=[{"tipo": "temp"}], confirmar=True)


# ------------------------------------------------------------------ varredura completa
def varrer():
    """Roda tudo (leva de 1 a alguns minutos, em segundo plano). Seguro chamar várias vezes: só uma roda por vez."""
    if estado["rodando"]:
        return False
    estado.update(rodando=True, erro=None, pct=0, etapa="Começando", admin=sistema.admin())
    threading.Thread(target=_varrer, name="agente-varredura", daemon=True).start()
    return True


def _varrer():
    t0 = time.time()
    _epoca[0] += 1
    try:
        _atualizar_rodando()
        passos = [("Programas rodando agora", 5, _processos), ("Programas que ligam com o PC", 12, _inicio)]
        if WIN:
            passos += [("Tarefas agendadas", 18, _tarefas), ("Windows Defender e exclusões", 24, _defender), ("Arquivo hosts", 29, _hosts)]
        passos += [("Câmera, microfone e acesso remoto", 32, _vigilancia)]
        for nome, pct, fn in passos:
            _etapa(nome, pct)
            try:
                fn()
            except Exception as e:  # uma etapa que falha não derruba as outras
                estado["erro"] = f"{fn.__name__}: {type(e).__name__}: {e}"
        _arquivos()
        _etapa("Calculando o que está pesando", 98)
        _peso()
        _limpar_antigos()
        if estado["auto"]:
            _etapa("Modo automático: resolvendo o que o antivírus confirmou", 99)
            resolver_tudo(so_confirmados=True)
    except Exception as e:
        estado["erro"] = f"{type(e).__name__}: {e}"
    estado.update(rodando=False, pct=100, etapa="Pronto", ultimo=_agora(), segundos=round(time.time() - t0), ciclos=estado["ciclos"] + 1)


def _ciclo(intervalo):
    time.sleep(8)  # deixa o servidor terminar de subir
    while True:
        varrer()
        time.sleep(intervalo)


def iniciar(intervalo=900):
    """Chame uma vez ao subir o servidor: examina na hora e depois a cada 15 minutos."""
    threading.Thread(target=_ciclo, args=(intervalo,), name="agente", daemon=True).start()


# ------------------------------------------------------------------ executar (o agente faz por você)
def _exec_um(ac, a):
    t = ac["tipo"]
    if t == "isolar":
        return acoes.isolar(ac["caminho"], a["titulo"])
    if t == "quarentena":
        return acoes.quarentenar(ac["caminho"], a["titulo"])
    if t == "encerrar":
        return acoes.encerrar_exe(ac["caminho"])
    if t == "inicio":
        return acoes.desativar_inicio(a["_item"])
    if t == "tarefa":
        return acoes.desativar_tarefa(ac["caminho"])
    if t == "defender":
        return acoes.remover_exclusao_defender(ac["campo"], ac["valor"])
    if t == "hosts":
        return acoes.corrigir_hosts(ac["linhas"])
    if t == "temp":
        return acoes.limpar_temp()
    if t == "config":
        acoes.abrir_configuracao(ac["uri"])
        return None
    raise ValueError("ação desconhecida")


def resolver(aid):
    """Executa tudo que o cartão promete. Só o servidor decide o que roda: o navegador manda apenas o id do achado."""
    with _lock:
        a = _f.get(aid)
    if not a or not a["_acoes"]:
        raise ValueError("não tenho como corrigir isso sozinho; use “Como fazer eu mesmo”")
    if a["resolvido"]:
        raise ValueError("isso já foi resolvido")
    logs, ordem = [], sorted(a["_acoes"], key=lambda x: x["tipo"] not in ("inicio", "tarefa"))  # primeiro corta o que religa, depois isola
    for ac in ordem:
        e = _exec_um(ac, a)
        if e:
            logs.append(e)
    with _lock:
        a["resolvido"], a["log"] = ac["tipo"] != "config", [e["id"] for e in logs]
    return {"id": aid, "titulo": a["titulo"], "feito": [e["texto"] for e in logs] or ["Abri a tela certa do Windows"], "log": a["log"]}


def resolver_tudo(nivel="medio", so_confirmados=False, incluir_peso=False):
    """Resolve de uma vez tudo que é reversível. Peso (fechar apps, apagar temporários) só entra se pedido."""
    lim, feitos, falhas = NIVEL[nivel], [], []
    for a in listar():
        if a["resolvido"] or a["ignorado"] or NIVEL[a["nivel"]] > lim or (so_confirmados and not a["confirmado"]):
            continue
        if a["cat"] == "peso" and not incluir_peso or a["cat"] == "vigilancia" and not a["confirmado"] and nivel != "alto":
            continue
        if any(x["tipo"] == "config" for x in _f[a["id"]]["_acoes"]):
            continue
        try:
            feitos.append(resolver(a["id"]))
        except (ValueError, OSError, psutil.Error) as e:
            if _f[a["id"]]["_acoes"]:
                falhas.append({"titulo": a["titulo"], "erro": str(e)})
    return {"feitos": feitos, "falhas": falhas}


def ignorar(aid):
    with _lock:
        if aid not in _f:
            raise ValueError("achado não encontrado")
        _f[aid]["ignorado"] = True


def caminho_do_achado(aid):
    """Só abre/mostra propriedades de endereços que o próprio agente achou (a API não aceita caminho solto)."""
    a = _f.get(aid)
    if not a or not a["caminho"]:
        raise ValueError("esse achado não tem um endereço")
    return a["caminho"]


def propriedades(caminho):
    """Janela “Propriedades” do Windows. Roda num processo à parte que fica vivo enquanto a janela existir
    (a janela some se a thread que a criou terminar, e a do servidor termina logo)."""
    if not WIN:
        raise ValueError("a janela de propriedades só existe no Windows")
    if not os.path.exists(caminho):
        raise ValueError("esse endereço não existe mais")
    codigo = (
        "import ctypes,sys,time\nfrom ctypes import wintypes as w\n"
        "class S(ctypes.Structure):\n _fields_=[('cb',w.DWORD),('m',w.ULONG),('h',w.HWND),('v',w.LPCWSTR),('f',w.LPCWSTR),('p',w.LPCWSTR),('d',w.LPCWSTR),"
        "('n',ctypes.c_int),('i',w.HINSTANCE),('l',ctypes.c_void_p),('c',w.LPCWSTR),('k',w.HKEY),('hk',w.DWORD),('ic',w.HANDLE),('pr',w.HANDLE)]\n"
        "s=S();s.cb=ctypes.sizeof(S);s.m=0x0C;s.v='properties';s.f=sys.argv[1];s.n=5\n"
        "ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(s))\n"
        "u=ctypes.windll.user32;pid=ctypes.windll.kernel32.GetCurrentProcessId();vis=[0]\n"
        "E=ctypes.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)\n"
        "def cb(h,l):\n p=w.DWORD();u.GetWindowThreadProcessId(h,ctypes.byref(p))\n"
        " if p.value==pid and u.IsWindowVisible(h): vis[0]+=1\n return True\n"
        "msg=w.MSG();fim=time.time()+3600;sem=0;ini=time.time()\n"
        "while time.time()<fim:\n"
        " while u.PeekMessageW(ctypes.byref(msg),None,0,0,1): u.TranslateMessage(ctypes.byref(msg));u.DispatchMessageW(ctypes.byref(msg))\n"
        " vis[0]=0;u.EnumWindows(E(cb),0)\n"
        " sem=0 if vis[0] else sem+1\n"
        " if sem>20 and time.time()-ini>4: break\n"
        " time.sleep(0.1)\n")
    subprocess.Popen([sys.executable, "-c", codigo, caminho], creationflags=0x08000000)
    return {"aberto": caminho}


# ------------------------------------------------------------------ para o chat
def contexto():
    ab = [a for a in listar() if not a["resolvido"] and not a["ignorado"]]
    l = [f"Varredura do agente: {'em andamento (' + estado['etapa'] + ')' if estado['rodando'] else 'última às ' + str(estado['ultimo'])}; "
         f"{estado['arquivos']} arquivos de programa/pacote examinados; ClamAV: {estado['clamav'] or 'não verificado'}; Defender/assinaturas checados nos suspeitos.",
         f"Achados abertos: {sum(a['nivel'] == 'alto' for a in ab)} alto, {sum(a['nivel'] == 'medio' for a in ab)} médio, {sum(a['nivel'] == 'baixo' for a in ab)} baixo (peso)."]
    for a in ab[:10]:
        l.append(f"- [{a['nivel']}{', CONFIRMADO por antivírus' if a['confirmado'] else ''}] {a['titulo']}"
                 f"{' | endereço: ' + a['caminho'] if a['caminho'] else ''} | por quê: {'; '.join(a['porque'][:3])} | posso fazer: {'; '.join(a['vai']) or 'só avisar'}")
    return "\n".join(l)[:3000]


# ------------------------------------------------------------------ comandos em linguagem natural
# O pedido vira uma instrução JSON (por regras ou pela IA). A IA só PREENCHE CAMPOS: nunca escreve comando de terminal.
# O Python valida cada campo contra uma lista fechada, resolve as pastas, calcula uma PRÉVIA e só executa depois que o
# usuário confirma. O navegador só manda o id do plano: o que roda é o que o servidor guardou (como em resolver()).
OPERACOES = {"buscar": "leitura", "duplicados": "leitura", "grandes_antigos": "leitura", "projetos": "leitura", "historico": "leitura",
             "organizar": "alteracao", "mover": "alteracao", "renomear": "alteracao", "criar_pasta": "alteracao",
             "remover_duplicados": "alteracao", "desfazer": "alteracao"}
CRITERIOS = ("categoria", "extensao", "data", "linguagem", "assunto", "alfabetico")
ROTULO_CRITERIO = {"categoria": "tipo de arquivo", "extensao": "extensão", "data": "data", "linguagem": "linguagem de programação", "assunto": "assunto", "alfabetico": "ordem alfabética (pastas A, B, C...)"}
ROTULO_IGNORADOS = {"ocultos_ou_sistema": "ocultos ou de sistema", "protegidos": "protegidos (sistema ou programas)", "ja_no_lugar": "já estão no lugar certo",
                    "nao_codigo": "não são arquivos de código", "sem_assunto": "sem assunto identificado", "dentro_de_si": "pastas que cairiam dentro de si mesmas",
                    "entre_discos": "pastas entre discos diferentes", "sem_mudanca": "já estão com o nome desejado", "nome_invalido": "com nome resultante inválido"}
VALIDADE_PLANO_S = 1800
ESQUEMA_JSON = {  # a IA é obrigada (gramática do llama.cpp) a responder neste formato
    "type": "object",
    "properties": {
        "operacao": {"type": "string", "enum": [*OPERACOES, "nao_entendi"]},
        "pastas": {"type": "array", "items": {"type": "string"}}, "origem": {"type": "string"}, "destino": {"type": "string"},
        "nome": {"type": "string"}, "extensoes": {"type": "array", "items": {"type": "string"}}, "categoria": {"type": "string"},
        "conteudo": {"type": "string"}, "criterio": {"type": "string", "enum": list(CRITERIOS)},
        "assuntos": {"type": "array", "items": {"type": "string"}}, "granularidade": {"type": "string", "enum": ["ano", "mes"]},
        "tamanho_min_mb": {"type": "number"}, "dias": {"type": "integer"}, "novo_nome": {"type": "string"},
        "prefixo": {"type": "string"}, "sufixo": {"type": "string"}, "trocar_de": {"type": "string"}, "trocar_para": {"type": "string"},
        "caixa": {"type": "string", "enum": ["minusculas", "maiusculas", "titulo"]}, "sem_espacos": {"type": "boolean"},
        "recursivo": {"type": "boolean"}, "todos": {"type": "boolean"}, "nomes_pastas": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["operacao"],
}
PROMPT_IA = (
    "Você converte pedidos em português sobre arquivos do computador em UMA instrução JSON. Você NÃO executa nada e NÃO escreve comandos: só preenche campos.\n"
    "Operações: buscar (procurar por nome/tipo/texto), duplicados (listar iguais), grandes_antigos (listar pesados ou velhos), projetos (achar pastas de código), "
    "historico, organizar (separar em pastas por criterio), mover, renomear, criar_pasta, remover_duplicados, desfazer, nao_entendi.\n"
    "Campos (use só os necessários): pastas (lista: Downloads, Documentos, Área de Trabalho, Imagens, Vídeos, Músicas ou caminho completo), origem (arquivo ou pasta específica), "
    "destino (pasta), nome (parte do nome), extensoes (sem ponto), categoria (Imagens, Vídeos, Áudios, Documentos, Planilhas, Apresentações, Compactados, Instaladores, Código, Dados), "
    "conteudo (texto dentro dos arquivos), criterio (categoria, extensao, data, linguagem, assunto, alfabetico = pastas pela letra inicial), assuntos, granularidade (ano ou mes), tamanho_min_mb, dias, "
    "novo_nome, prefixo, sufixo, trocar_de, trocar_para, caixa, sem_espacos, recursivo, todos, nomes_pastas.\n"
    "Se o pedido não for sobre arquivos, use nao_entendi. Responda somente o JSON.\n\n"
    "Pedido: ache os PDFs em Downloads que falam de orçamento\n"
    '{"operacao":"buscar","pastas":["Downloads"],"extensoes":["pdf"],"conteudo":"orçamento"}\n'
    "Pedido: organize minha área de trabalho por tipo\n"
    '{"operacao":"organizar","pastas":["Área de Trabalho"],"criterio":"categoria"}\n'
    "Pedido: mova as fotos de Downloads para Imagens/Viagem\n"
    '{"operacao":"mover","pastas":["Downloads"],"categoria":"Imagens","destino":"Imagens/Viagem"}\n'
    "Pedido: quais arquivos com mais de 1 GB eu não abro há 2 anos?\n"
    '{"operacao":"grandes_antigos","tamanho_min_mb":1024,"dias":730}\n'
    "Pedido: crie as pastas Física e Química dentro de Documentos\n"
    '{"operacao":"criar_pasta","pastas":["Documentos"],"nomes_pastas":["Física","Química"]}\n'
    "Pedido: renomeie relatorio.docx para versão final\n"
    '{"operacao":"renomear","origem":"relatorio.docx","novo_nome":"versão final"}\n'
    "Pedido: qual a capital da França?\n"
    '{"operacao":"nao_entendi"}\n'
)
EXEMPLOS = ["procure PDFs em Downloads que falem de orçamento", "organize minha pasta Downloads por tipo", "ache arquivos duplicados em Documentos",
            "mostre arquivos com mais de 500 MB", "onde estão meus projetos de programação?", "mova os PDFs de Downloads para Documentos/PDFs",
            "desfaça a última operação"]
_planos, _planos_lock = {}, threading.Lock()  # {id: dict} só o servidor guarda; o navegador só manda o id


class FaltaConfirmacao(ValueError):
    pass


# ---- validação: tudo que vem da IA ou das regras passa por aqui antes de virar ação
def _texto(v, n=200):
    s = " ".join(str(v).split()) if v not in (None, "", [], {}) and not isinstance(v, (list, dict)) else ""
    return s[:n] or None


def _lista(v, n=20, tam=120):
    itens = v if isinstance(v, list) else ([v] if v else [])
    return [t for t in (_texto(x, tam) for x in itens[:n]) if t]


def _afixo(v):  # prefixo/sufixo mantêm espaços; só tiramos caracteres de controle
    s = re.sub(r"[\x00-\x1f]", "", str(v)) if v not in (None, "") and not isinstance(v, (list, dict)) else ""
    return s[:50] or None


def _bool(v):
    return v is True or str(v).strip().lower() in ("true", "sim", "1")


def _categoria(v):
    n = acoes._norm(v or "")
    return next((c for c in acoes.CATEGORIAS if acoes._norm(c) == n), None)


def normalizar(raw):
    """Instrução bruta (da IA ou das regras) -> instrução validada. Campos desconhecidos são descartados."""
    if not isinstance(raw, dict):
        raise ValueError("instrução inválida")
    op = str(raw.get("operacao") or "").strip().lower()
    if op not in OPERACOES:
        raise ValueError("não entendi como uma operação com arquivos")
    p = {"operacao": op, "pastas": _lista(raw.get("pastas") or raw.get("pasta"), 6, 300)}
    for k in ("origem", "destino"):
        p[k] = _texto(raw.get(k), 300)
    for k in ("nome", "conteudo", "novo_nome", "trocar_de", "trocar_para"):
        p[k] = _texto(raw.get(k))
    p["prefixo"], p["sufixo"] = _afixo(raw.get("prefixo")), _afixo(raw.get("sufixo"))
    p["extensoes"] = [e for e in (re.sub(r"[^a-z0-9]", "", str(x).lower()) for x in _lista(raw.get("extensoes"), 20, 12)) if e][:20]
    p["categoria"] = _categoria(raw.get("categoria"))
    c = acoes._norm(raw.get("criterio") or "")
    p["criterio"] = {"tipo": "categoria", "mes": "data", "ano": "data", "programacao": "linguagem", "tema": "assunto", "alfabetica": "alfabetico", "letra": "alfabetico", "inicial": "alfabetico"}.get(c, c) if c else None
    p["criterio"] = p["criterio"] if p["criterio"] in CRITERIOS else None
    g = acoes._norm(raw.get("granularidade") or "")
    p["granularidade"] = g if g in ("ano", "mes") else None
    cx = acoes._norm(raw.get("caixa") or "")
    p["caixa"] = cx if cx in ("minusculas", "maiusculas", "titulo") else None
    try:
        mb = float(raw.get("tamanho_min_mb") or 0)
        p["tamanho_min_mb"] = mb if 0 < mb <= 10_000_000 else None
    except (TypeError, ValueError):
        p["tamanho_min_mb"] = None
    try:
        d = int(float(raw.get("dias") or 0))
        p["dias"] = d if 0 < d <= 36500 else None
    except (TypeError, ValueError):
        p["dias"] = None
    for k in ("recursivo", "todos", "sem_espacos"):
        p[k] = _bool(raw.get(k))
    p["assuntos"], p["nomes_pastas"] = _lista(raw.get("assuntos"), 20, 60), _lista(raw.get("nomes_pastas"), 20, 100)
    if op == "organizar" and not p["criterio"]:
        p["criterio"] = "categoria"
    return p


def _faltando(p):
    """Texto da pergunta que falta responder, ou None se a instrução está completa."""
    op, tem_filtro = p["operacao"], bool(p["nome"] or p["extensoes"] or p["categoria"] or p["conteudo"])
    if op == "buscar" and not tem_filtro:
        return "O que devo procurar? Diga um nome, um tipo de arquivo (ex.: PDF) ou um texto que esteja dentro dos arquivos."
    if op == "grandes_antigos" and not (p["tamanho_min_mb"] or p["dias"]):
        return "Qual o tamanho mínimo (ex.: 500 MB) ou a idade (ex.: mais de 2 anos)?"
    if op in ("organizar", "remover_duplicados") and not p["pastas"]:
        return "Em qual pasta? (ex.: Downloads, Documentos ou um caminho completo como C:\\Users\\...)"
    if op == "mover":
        if not p["destino"]:
            return "Para qual pasta devo mover?"
        if not p["origem"] and not p["pastas"]:
            return "De qual pasta (ou qual arquivo) devo mover?"
        if not p["origem"] and not (tem_filtro or p["todos"]):
            return "Quais arquivos? Diga um tipo (ex.: PDFs), parte do nome, um texto interno, ou «todos os arquivos»."
    if op == "renomear":
        if p["origem"] and p["novo_nome"]:
            return None
        if not p["pastas"]:
            return "Qual arquivo devo renomear, e para qual nome? (ou diga a pasta e o que mudar nos nomes)"
        if not any([p["prefixo"], p["sufixo"], p["trocar_de"], p["caixa"], p["sem_espacos"]]):
            return "O que devo mudar nos nomes? (prefixo, sufixo, trocar um trecho por outro, minúsculas, tirar espaços...)"
        if not (tem_filtro or p["todos"]):
            return "Em quais arquivos? Diga um tipo (ex.: PDFs), parte do nome, ou «todos os arquivos»."
    if op == "criar_pasta" and not (p["nomes_pastas"] or p["destino"]):
        return "Qual o nome da pasta, e onde criar? (ex.: «crie a pasta Provas em Documentos»)"
    return None


# ---- interpretação por regras (rápida e previsível; cobre os pedidos mais comuns)
_ASPAS = re.compile(r'"([^"]+)"|“([^”]+)”|«([^»]+)»|(?<![\w])\'([^\']+)\'(?![\w])')
_CAMINHO = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|?*]*|(?<![\w/:.])/(?:[\w.~\-]+/?)+")
EXT_CONHECIDAS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "jpg", "jpeg", "png", "gif", "mp3", "mp4", "zip", "rar", "7z", "exe",
                  "msi", "py", "js", "ts", "html", "css", "java", "cpp", "odt", "md", "json", "xml", "sql", "iso", "mkv", "avi", "webp", "svg", "bat",
                  "ps1", "dll", "log", "rtf", "wav", "flac", "mov", "tsv", "ods", "odp", "ipynb"}
EXT_APELIDO = {"word": ["doc", "docx"], "excel": ["xls", "xlsx"], "powerpoint": ["ppt", "pptx"]}
CAT_PALAVRAS = {"imagens": "Imagens", "imagem": "Imagens", "fotos": "Imagens", "foto": "Imagens", "figuras": "Imagens", "videos": "Vídeos", "video": "Vídeos",
                "filmes": "Vídeos", "musicas": "Áudios", "musica": "Áudios", "audios": "Áudios", "audio": "Áudios", "documentos": "Documentos",
                "documento": "Documentos", "textos": "Documentos", "planilhas": "Planilhas", "planilha": "Planilhas", "apresentacoes": "Apresentações",
                "apresentacao": "Apresentações", "slides": "Apresentações", "compactados": "Compactados", "zips": "Compactados", "instaladores": "Instaladores",
                "codigos": "Código", "codigo": "Código", "scripts": "Código", "fontes": "Fontes", "atalhos": "Atalhos"}
ALIAS_PASTA = {"downloads": "Downloads", "download": "Downloads", "baixados": "Downloads", "documentos": "Documentos", "documents": "Documentos",
               "desktop": "Área de Trabalho", "imagens": "Imagens", "pictures": "Imagens", "videos": "Vídeos", "musicas": "Músicas", "music": "Músicas"}
AMBIGUAS = {"imagens", "documentos", "videos", "musicas"}  # tanto pasta quanto tipo de arquivo: o contexto decide
_NUM = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "doze": 12}
_PARA_NOME = set("o a os as um uma uns umas de da do das dos em na no nas nos para pra pro por com e ou que me meu meus minha minhas seu seus sua suas "
                 "procure procurar ache achar encontre encontrar busque buscar localize localizar pesquise liste listar mostre mostrar onde esta estao ficam "
                 "quais qual arquivo arquivos pasta pastas favor pode poderia quero preciso todos todas tudo qualquer algum alguns alguma algumas ver "
                 "aqui la dentro sobre contendo".split())


def _quebra(n):
    return re.findall(r"[\w./\\:-]+", n)


def _aspas(t):
    return [next(g for g in m.groups() if g) for m in _ASPAS.finditer(t)]


def _e_caminho(s):
    return bool(re.search(r"[\\/]|^[A-Za-z]:", s))


def _limpa_fim(s):
    return s.strip().rstrip(".,;:!?)").strip()


def _caminhos(t):
    q = [x for x in _aspas(t) if _e_caminho(x)]
    sem_aspas = _ASPAS.sub(" ", t)
    return q + [_limpa_fim(m.group(0)) for m in _CAMINHO.finditer(sem_aspas)]


def _pastas_alias(n):
    """[(apelido, é_pasta)] na ordem do texto. Palavras como «imagens» e «documentos» podem ser pasta ou tipo de arquivo."""
    palavras, out = n.split(), []
    determinantes = {"os", "as", "todos", "todas", "meus", "minhas", "seus", "suas", "so", "somente", "apenas", "tipo", "tipos", "arquivos", "arquivo", "uns"}
    locativos = {"em", "na", "no", "nas", "nos", "da", "do", "para", "pra", "pro", "dentro", "ate", "de", "das", "dos"}
    n2 = re.sub(r"\b(area|ambiente) de trabalho\b", "desktop", n)
    palavras = n2.split()
    for i, w in enumerate(palavras):
        w = w.strip(".,;:!?()\"'")
        base = re.split(r"[\\/]", w)[0]
        if base not in ALIAS_PASTA:
            continue
        p1, p2 = (palavras[i - 1] if i else ""), (palavras[i - 2] if i > 1 else "")
        if base in AMBIGUAS:
            if "pasta" in (p1, p2):
                pasta = True
            elif p1 in determinantes or (p1 in ("de", "das", "dos") and p2 in ("arquivos", "arquivo", "tipo", "tipos")):
                pasta = False
            else:
                pasta = True
        else:
            pasta = True
        out.append((w, pasta))
    return out


def _ext_cat(n, categorias_por_contexto):
    """Extensões e categorias citadas (pdf, planilhas, fotos...)."""
    exts, cats = [], []
    for tok in re.findall(r"[\w.]+", n):
        t = tok.lstrip(".")
        if "." in t:
            continue  # «relatorio.docx» é um nome, não um tipo
        if t in EXT_CONHECIDAS:
            exts.append(t)
        elif t.endswith("s") and t[:-1] in EXT_CONHECIDAS:
            exts.append(t[:-1])
        elif t in EXT_APELIDO:
            exts += EXT_APELIDO[t]
    for w, pasta in categorias_por_contexto:
        if not pasta and w in CAT_PALAVRAS:
            cats.append(CAT_PALAVRAS[w])
    for w in n.split():
        w = w.strip(".,;:!?()")
        if w in CAT_PALAVRAS and w not in AMBIGUAS and CAT_PALAVRAS[w] not in cats:
            cats.append(CAT_PALAVRAS[w])
    return list(dict.fromkeys(exts)), cats[:1]


def _conteudo(n, t):
    m = re.search(r"\b(?:contend\w+|que contenh\w+|que contem|contem|com (?:o |a )?(?:texto|termo|palavra|frase|conteudo)|que (?:mencion\w+|cit\w+|"
                  r"fal\w+ (?:de|sobre|do|da)|trat\w+ (?:de|sobre))|(?:falando|tratando) (?:de|sobre)|sobre|dentro dos arquivos)\s+(.+)$", n)
    if not m:
        return None
    q = _aspas(t)
    resto = m.group(1)
    if q and acoes._norm(q[-1]) in resto:
        return acoes._norm(q[-1])
    palavras, out = resto.split(), []
    for w in palavras[:8]:
        if w in ("em", "na", "no", "nas", "nos", "dentro", "pasta", "pastas") or w in ALIAS_PASTA or w.strip(".,;") in ALIAS_PASTA:
            break
        out.append(w.strip(".,;:!?"))
    return " ".join(out).strip() or None


def _tamanho_mb(n):
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(gb|gigas?|g|mb|megas?|m|kb|kilos?)\b", n)
    if not m:
        return None
    v, u = float(m.group(1).replace(",", ".")), m.group(2)
    return v * 1024 if u.startswith("g") else v if u.startswith("m") else v / 1024


def _dias(n):
    m = re.search(r"(\d+|" + "|".join(_NUM) + r")\s*(anos?|mes(?:es)?|dias?|semanas?)\b", n)
    if not m:
        return None
    v = int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1)]
    u = m.group(2)
    return v * (365 if u.startswith("ano") else 30 if u.startswith("mes") else 7 if u.startswith("sem") else 1)


_USUARIO = re.compile(r"\b(?:usuarios?|users?|perfil|conta)\s+(?:d[oae]s?\s+)?([a-z0-9._-]+)")


def _de_usuario(n, pastas):
    """«organize imagens do usuário jakep»: se o texto cita uma conta que existe, vale a pasta DELA (não a de quem está na frente do PC)."""
    m = _USUARIO.search(n)
    base = caminhos.perfil_de(m.group(1)) if m else None
    if not base:
        return pastas
    return [str(caminhos.pasta_do_perfil(base, caminhos.norm(p))) if caminhos.norm(p) in caminhos.NOMES_REAIS else p for p in pastas] or [str(base)]


def _apelidar(w):
    base = re.split(r"([\\/].*)$", w, maxsplit=1)
    return ALIAS_PASTA[base[0]] + (base[1] if len(base) > 1 else "")


def por_regras(texto):
    """Pedidos comuns em português -> instrução bruta (ou None se não reconheço). Tudo passa depois por normalizar()."""
    t = texto.strip()
    n = acoes._norm(t)
    p = {}
    tem = lambda rx: re.search(rx, n)
    if tem(r"\b(desfa[zc]\w*|reverta?|reverter|volt\w+ atras|restaur\w+ (a )?(ultima|operacao|acao))\b"):
        return {"operacao": "desfazer"}
    if tem(r"\b(historico|o que (voce )?(ja )?fez|ultimas (operacoes|acoes))\b"):
        return {"operacao": "historico"}
    alias = _pastas_alias(n)
    pastas_t = _caminhos(t)  # caminhos completos (com aspas ou não)
    pastas = _de_usuario(n, pastas_t + [_apelidar(w) for w, e_pasta in alias if e_pasta])
    exts, cats = _ext_cat(n, alias)
    p.update(extensoes=exts, categoria=cats[0] if cats else None, recursivo=bool(tem(r"\b(subpastas?|recursiv\w+|todas as pastas|inclusive subpastas)\b")))
    p["todos"] = bool(tem(r"\b(tudo|todos os arquivos|todo o conteudo|todos os itens)\b"))
    q = [x for x in _aspas(t) if not _e_caminho(x)]

    # ---- criar pasta
    if tem(r"\bcri(e|ar|a|ando)\b.*\bpastas?\b") and not tem(r"\b(mov\w+|organiz\w+)\b"):
        resto = re.split(r"\bpastas?\b", t, maxsplit=1, flags=re.I)[1]
        esquerda = re.split(r"\s+(?:em|dentro d[eao]s?|dentro|na|no|nas|nos)\s+", resto, maxsplit=1, flags=re.I)[0]
        esquerda = re.sub(r"^\s*(?:chamad[ao]s?|com o nome|nomead[ao]s?|de nome)\s+", "", esquerda, flags=re.I)
        if len(pastas_t) == 1 and (not q) and _e_caminho(esquerda.strip(" \"'")):
            return {"operacao": "criar_pasta", "destino": pastas_t[0]}
        nomes = q or [x for x in re.split(r"\s*(?:,|;|\be\b)\s*", _limpa_fim(esquerda)) if x.strip()]
        nomes = [x.strip(" \"'“”«»") for x in nomes if x.strip(" \"'“”«»") and acoes._norm(x.strip()) not in ALIAS_PASTA]
        return {"operacao": "criar_pasta", "pastas": pastas[:1], "nomes_pastas": nomes}

    # ---- renomear
    if tem(r"\b(renome\w+|mude o nome|troque o nome|altere o nome)\b"):
        r = {"operacao": "renomear", "pastas": pastas[:1], "extensoes": exts, "categoria": p["categoria"], "recursivo": p["recursivo"], "todos": p["todos"]}
        mm = re.search(r"\b(?:para|pra|como)\s+(.+)$", t, re.I)
        esquerda = t[:mm.start()] if mm else t
        if mm:
            novo = [x for x in _aspas(mm.group(1))] or [_limpa_fim(mm.group(1))]
            esq_q = _aspas(esquerda)
            tok = re.findall(r"[^\s\"']+\.\w{1,5}\b", esquerda)
            origem = next((x for x in _caminhos(esquerda)), None) or (esq_q[0] if esq_q else None) or (tok[0] if tok else None)
            if origem and novo[0]:
                r.update(origem=_limpa_fim(origem), novo_nome=novo[0].strip(" \"'“”«»"))
                return r
        pre = re.search(r"(?:prefixo\s+|(?:coloque|adicione|ponha|acrescente|inclua)\s+)(\"[^\"]+\"|“[^”]+”|«[^»]+»|'[^']+'|\S+)\s*(?:no (?:inicio|comeco|começo)|antes|como prefixo)?", t, re.I)
        suf = re.search(r"(?:sufixo\s+|(?:coloque|adicione|ponha|acrescente|inclua)\s+)(\"[^\"]+\"|“[^”]+”|«[^»]+»|'[^']+'|\S+)\s*(?:no fim|no final|ao final|depois|como sufixo)", t, re.I)
        tr = re.search(r"(?:substitu\w+|troque|trocar|troca)\s+(\"[^\"]+\"|“[^”]+”|«[^»]+»|'[^']+')\s+por\s+(\"[^\"]*\"|“[^”]*”|«[^»]*»|'[^']*'|\S+)", t, re.I)
        limpa = lambda s: s.strip("\"'“”«»")
        if suf:
            r["sufixo"] = limpa(suf.group(1))
        elif pre and re.search(r"prefixo|inicio|comeco|antes", n):
            r["prefixo"] = limpa(pre.group(1))
        if tr:
            r.update(trocar_de=limpa(tr.group(1)), trocar_para=limpa(tr.group(2)))
        if tem(r"\bminuscul\w+"):
            r["caixa"] = "minusculas"
        elif tem(r"\b(iniciais maiusculas|titulo|primeira letra)\b"):
            r["caixa"] = "titulo"
        elif tem(r"\bmaiuscul\w+"):
            r["caixa"] = "maiusculas"
        if tem(r"\b(espacos?)\b") and not tr:
            r["sem_espacos"] = True
        if q and not any(r.get(k) for k in ("prefixo", "sufixo", "trocar_de")):
            r["nome"] = q[0]
        return r

    # ---- mover
    if tem(r"\b(mov[ae]\w*|transfir\w+|jog[ue]\w*)\b"):
        r = {"operacao": "mover", "extensoes": exts, "categoria": p["categoria"], "recursivo": p["recursivo"], "todos": p["todos"]}
        mm = re.search(r"\s(?:para|pra|pro)\s+(.+)$", t, re.I)
        if not mm:
            return {**r, "pastas": pastas[:1]}
        esquerda, direita = t[:mm.start()], mm.group(1)
        n_esq = acoes._norm(esquerda)
        alias_e = _pastas_alias(n_esq)
        exts_e, cats_e = _ext_cat(n_esq, alias_e)
        cam_e, q_e = _caminhos(esquerda), [x for x in _aspas(esquerda) if not _e_caminho(x)]
        r.update(extensoes=exts_e, categoria=cats_e[0] if cats_e else None, todos=bool(re.search(r"\b(tudo|todos os arquivos|todo o conteudo)\b", n_esq)))
        pasta_e = cam_e + [_apelidar(w) for w, e_p in alias_e if e_p]
        tok = re.findall(r"[^\s\"']+\.\w{1,5}\b", esquerda)
        nome_arq = (q_e[0] if q_e else None) or (tok[0] if tok and not _e_caminho(tok[0]) else None)
        if cam_e and not q_e and not pasta_e[1:] and os.path.splitext(cam_e[0])[1] and not r["extensoes"]:
            r["origem"] = cam_e[0]  # caminho de um arquivo
        elif nome_arq and not r["extensoes"]:
            r["origem"] = nome_arq
            r["pastas"] = pasta_e[:1]
        else:
            r["pastas"] = pasta_e[:1]
        # destino: caminho/apelido/nome logo depois de «para»
        dq = _aspas(direita)
        dcam = _caminhos(direita)
        da = [w for w, _ in _pastas_alias(acoes._norm(direita))]
        if dq:
            r["destino"] = dq[0]
        elif dcam:
            r["destino"] = dcam[0]
        elif da:
            r["destino"] = _apelidar(da[0]) if "/" not in direita and "\\" not in direita else re.sub(r"^(?:a |o |uma |um )?(?:nova |novo )?(?:pasta )?(?:chamad[ao]s? |de nome |com o nome )?", "", _limpa_fim(direita), flags=re.I)
        else:
            r["destino"] = re.sub(r"^(?:a |o |uma |um )?(?:nova |novo )?(?:pasta |diretorio )?(?:chamad[ao]s? |de nome |com o nome )?", "", _limpa_fim(direita), flags=re.I).strip(" \"'")
        c = _conteudo(n_esq, esquerda)
        if c:
            r["conteudo"] = c
        elif q_e and not r.get("origem"):
            r["nome"] = q_e[0]
        return r

    # ---- duplicados
    if tem(r"\b(duplicad\w*|repetid\w*|copias? (iguais|identicas)|arquivos iguais)\b"):
        apagar = tem(r"\b(remov\w+|apag\w+|exclu\w+|delet\w+|elimin\w+|limp\w+|livr\w+|junt\w+)\b")
        return {"operacao": "remover_duplicados" if apagar else "duplicados", "pastas": pastas[:3], "extensoes": exts, "categoria": p["categoria"]}

    # ---- organizar
    if tem(r"\b(organiz\w+|arrum\w+|separ\w+|classific\w+|agrup\w+|categoriz\w+)\b"):
        r = {"operacao": "organizar", "extensoes": exts, "categoria": p["categoria"], "recursivo": p["recursivo"]}
        if tem(r"\b(linguagens?|programacao)\b"):
            r["criterio"] = "linguagem"
        elif tem(r"\b(assuntos?|temas?|materias?|disciplinas?|topicos?)\b"):
            r["criterio"] = "assunto"
            m = re.search(r"(?:assuntos?|temas?|mat[eé]rias?|disciplinas?|t[oó]picos?)\s*(?:[:\-(]|como|sendo)\s*(.+?)\)?\s*$", t, re.I)
            if m:
                r["assuntos"] = [x.strip(" \"'.") for x in re.split(r"\s*(?:,|;|\be\b)\s*", m.group(1)) if x.strip(" \"'.")]
        elif tem(r"\b(alfabet\w*|por\s+letras?|letras?\s+inicial|inicial\s+do\s+nome)\b"):
            r["criterio"] = "alfabetico"
        elif tem(r"\bpor\s+(data|mes|meses|ano|anos|periodo)\b") or tem(r"\b(data de modificacao|cronologic\w+)\b"):
            r["criterio"] = "data"
            r["granularidade"] = "ano" if tem(r"\bpor\s+(ano|anos)\b") and not tem(r"\b(mes|meses)\b") else "mes"
        elif tem(r"\b(extensao|extensoes|formato|formatos)\b"):
            r["criterio"] = "extensao"
        else:
            r["criterio"] = "categoria"
        mm = re.search(r"\s(?:para|pra)\s+(.+)$", t, re.I)
        if mm and (_caminhos(mm.group(1)) or _pastas_alias(acoes._norm(mm.group(1)))):
            r["destino"] = (_caminhos(mm.group(1)) or [_apelidar(_pastas_alias(acoes._norm(mm.group(1)))[0][0])])[0]
            origem_t = t[:mm.start()]
            pastas = _caminhos(origem_t) + [_apelidar(w) for w, e_p in _pastas_alias(acoes._norm(origem_t)) if e_p]
        if not pastas:  # «organize imagens por data»: a palavra ambígua era a pasta
            pastas = [_apelidar(w) for w, _ in alias][:1]
        r["pastas"] = pastas[:1]
        return r

    # ---- projetos
    if tem(r"\b(projetos?|repositorios?)\b"):
        return {"operacao": "projetos", "pastas": pastas[:3]}

    # ---- grandes / antigos
    grande = tem(r"\b(grand\w+|pesad\w+|maiores|gigante\w*|enorme\w*|ocupa\w* (muito )?(espaco|disco))\b") or _tamanho_mb(n)  # «mais de 500 MB» também conta
    antigo = tem(r"\b(antig\w+|velh\w+|desatualizad\w+|esquecid\w+|parad\w+)\b|\bnao (uso|mexo|abro|acesso|modifico)\b|\bsem (uso|mexer)\b")
    if grande or antigo:
        mb, dias = _tamanho_mb(n), _dias(n)
        if grande and not mb:
            mb = 100
        if antigo and not dias:
            dias = 365
        return {"operacao": "grandes_antigos", "pastas": pastas[:3], "tamanho_min_mb": mb, "dias": dias, "extensoes": exts, "categoria": p["categoria"]}

    # ---- buscar
    if tem(r"\b(procur\w+|ach[ae]\w*|encontr\w+|busc\w+|localiz\w+|pesquis\w+|onde (esta|estao|ficam?)|list\w+|mostr\w+|quais)\b") or exts or p["categoria"]:
        r = {"operacao": "buscar", "pastas": pastas[:3], "extensoes": exts, "categoria": p["categoria"]}
        c = _conteudo(n, t)
        cue = re.search(r"\b(chamad[ao]s?|nome\s+(?:de\s+)?|que se chama|que comece\w* com|com o nome)\s+(.+)$", n)
        if c:
            r["conteudo"] = c
        elif cue:
            r["nome"] = cue.group(2).split(" em ")[0].strip(" \"'.")
        elif q:
            r["nome"] = q[0]
        else:
            tok = re.findall(r"[^\s\"']+\.\w{2,5}\b", t)
            if tok and not _e_caminho(tok[0]):
                r["nome"] = tok[0]
            elif not exts and not p["categoria"]:
                resto = [w.strip(".,;:!?()") for w in n.split()]
                sobra = [w for w in resto if w and w not in _PARA_NOME and w not in ALIAS_PASTA and w not in CAT_PALAVRAS and not _e_caminho(w)]
                if sobra:
                    r["nome"] = " ".join(sobra[:5])
        return r
    return None


# ---- interpretação com IA (só quando as regras não bastam)
def _extrair_json(s):
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("a IA não devolveu JSON")
    return json.loads(s[i:j + 1])


OPS_COM_PASTA = {"buscar", "duplicados", "grandes_antigos", "projetos", "organizar", "remover_duplicados", "mover", "renomear", "criar_pasta"}


def _com_padrao(p, pasta):
    """Contexto da conversa: pedido sem pasta (nem arquivo de origem) usa a pasta indicada. Só preenche o que faltou; nunca troca o que o usuário disse."""
    if not pasta or p["operacao"] not in OPS_COM_PASTA or p["pastas"] or p["origem"]:
        return p
    return {**p, "pastas": [str(pasta)]}


def interpretar(texto, llm=None, pasta_padrao=None):
    """(instrução, quem_interpretou, pergunta_pendente). Regras primeiro: são instantâneas e previsíveis. A IA entra quando elas não resolvem.
    Em qualquer caso a instrução passa por normalizar(): a IA nunca fala direto com o disco."""
    pendente = None
    try:
        bruto = por_regras(texto)
        if bruto:
            p = _com_padrao(normalizar(bruto), pasta_padrao)
            pendente = _faltando(p)
            if not pendente:
                return p, "regras", None
    except ValueError:
        pass
    if llm:
        try:
            p = _com_padrao(normalizar(_extrair_json(llm([{"role": "system", "content": PROMPT_IA}, {"role": "user", "content": "Pedido: " + texto}]))), pasta_padrao)
            f = _faltando(p)
            if not f:
                return p, "ia", None
            pendente = pendente or f
        except (ValueError, TypeError, KeyError):
            pass
    return None, None, pendente


# ---- do pedido à prévia / resultado
def _bytes(b):
    b = b or 0
    return f"{b / 2 ** 30:.1f} GB" if b >= 2 ** 30 else f"{b / 2 ** 20:.1f} MB" if b >= 2 ** 20 else f"{b / 2 ** 10:.0f} KB"


def _raizes_pedido(p):
    if p["pastas"]:
        return [acoes.resolver_pasta(x) for x in p["pastas"]], False
    return acoes.pastas_padrao(), True


def _filtros_texto(p):
    f = []
    if p["extensoes"]:
        f.append("tipo " + "/".join("." + e for e in p["extensoes"]))
    if p["categoria"]:
        f.append("categoria " + p["categoria"])
    if p["nome"]:
        f.append(f"nome com «{p['nome']}»")
    if p["conteudo"]:
        f.append(f"contendo «{p['conteudo']}»")
    return ", ".join(f)


def _guardar(entrada):
    entrada["id"], entrada["criado"] = secrets.token_hex(6), time.time()
    with _planos_lock:
        for k in [k for k, v in _planos.items() if time.time() - v["criado"] > VALIDADE_PLANO_S]:
            del _planos[k]
        while len(_planos) >= 20:
            del _planos[min(_planos, key=lambda k: _planos[k]["criado"])]
        _planos[entrada["id"]] = entrada
    return entrada["id"]


def _caminhos_do_resultado(r):
    out = {i["caminho"] for i in r.get("itens", [])}
    out |= {a["caminho"] for g in r.get("grupos", []) for a in g["arquivos"]}
    return out


def _ler(p):
    """Operações que só olham (não alteram nada): rodam na hora."""
    op = p["operacao"]
    if op == "historico":
        h = acoes.historico()
        return {"resumo": "Últimas operações registradas", "historico": h[:15], "caminhos": set()}
    raizes, padrao = _raizes_pedido(p)
    onde = ", ".join(map(str, raizes)) if not padrao else f"sua pasta pessoal ({raizes[0]})"
    if op == "buscar":
        r = acoes.buscar_arquivos(raizes, p["nome"], p["extensoes"], p["categoria"], p["conteudo"], padrao=padrao)
        resumo = f"Procurando {_filtros_texto(p)} em {onde}: {r['total']} arquivo(s)"
    elif op == "duplicados":
        r = acoes.achar_duplicados(raizes, p["extensoes"], p["categoria"], padrao=padrao)
        resumo = (f"Duplicados em {onde}: {r['total_grupos']} grupo(s), {_bytes(r['desperdicio'])} repetidos (ignorei arquivos menores que 1 KB)")
    elif op == "grandes_antigos":
        r = acoes.achar_grandes_antigos(raizes, p["tamanho_min_mb"], p["dias"], p["extensoes"], p["categoria"], padrao=padrao)
        crit = " e ".join(x for x in [f"maiores que {p['tamanho_min_mb']:g} MB" if p["tamanho_min_mb"] else "",
                                       f"sem modificação há mais de {p['dias']} dias" if p["dias"] else ""] if x)
        resumo = f"Arquivos {crit} em {onde}: {r['total']} ({_bytes(r['tamanho_total'])} no total)"
    else:  # projetos
        r = acoes.achar_projetos(raizes, padrao=padrao)
        resumo = f"Projetos de programação em {onde}: {r['total']}"
    if r.get("incompleto"):
        resumo += ". A busca foi interrompida pelo limite de tempo: pode haver mais"
    return {"resumo": resumo, "resultado": r, "caminhos": _caminhos_do_resultado(r)}


def _planejar(p):
    """Operações que alteram: só calcula a prévia. Nada muda no disco aqui."""
    op = p["operacao"]
    if op == "desfazer":
        ult = next((h for h in acoes.historico() if h["pode_desfazer"]), None)
        if not ult:
            raise ValueError("não há nenhuma operação que possa ser desfeita")
        return {"resumo": f"Desfazer: {ult['texto']} ({ult['quando']})", "calc": None, "desfazer_id": ult["id"], "texto_log": None, "tipo_log": None}
    if op == "remover_duplicados":
        raizes = [acoes.resolver_pasta(x) for x in p["pastas"]]
        calc = acoes.planejar_remover_duplicados(raizes, p["extensoes"], p["categoria"])
        return {"resumo": f"Isolar {len(calc['itens'])} arquivo(s) duplicado(s) na quarentena (libera {_bytes(calc['liberaria'])})", "calc": calc,
                "texto_log": None, "tipo_log": "duplicados"}
    if op == "organizar":
        pasta = acoes.resolver_pasta(p["pastas"][0])
        destino = acoes.resolver_pasta(p["destino"], False, pasta) if p["destino"] else None
        calc = acoes.planejar_organizacao(str(pasta), p["criterio"], p["recursivo"], p["assuntos"], p["granularidade"] or "mes",
                                          str(destino) if destino else None, p["extensoes"], p["categoria"])
        return {"resumo": f"Organizar {pasta} por {ROTULO_CRITERIO[p['criterio']]}: {len(calc['itens'])} arquivo(s)",
                "calc": calc, "texto_log": f"Organizei {{n}} arquivo(s) de {pasta} por {ROTULO_CRITERIO[p['criterio']]}", "tipo_log": "organizar"}
    if op == "mover":
        pasta = acoes.resolver_pasta(p["pastas"][0]) if p["pastas"] else None
        origem = acoes.resolver_item(p["origem"], pasta) if p["origem"] else None
        destino = acoes.resolver_pasta(p["destino"], False, pasta or (origem.parent if origem else None))
        calc = acoes.planejar_mover(str(destino), str(origem) if origem else None, str(pasta) if pasta and not origem else None, p["nome"],
                                    p["extensoes"], p["categoria"], p["conteudo"], p["recursivo"], p["todos"])
        return {"resumo": f"Mover {len(calc['itens'])} item(ns) para {destino}", "calc": calc,
                "texto_log": f"Movi {{n}} item(ns) para {destino}", "tipo_log": "mover"}
    if op == "renomear":
        pasta = acoes.resolver_pasta(p["pastas"][0]) if p["pastas"] else None
        origem = acoes.resolver_item(p["origem"], pasta) if p["origem"] else None
        calc = acoes.planejar_renomear(str(origem) if origem else None, p["novo_nome"], str(pasta) if pasta and not origem else None, p["nome"],
                                       p["extensoes"], p["categoria"], p["conteudo"], p["prefixo"], p["sufixo"], p["trocar_de"], p["trocar_para"],
                                       p["caixa"], p["sem_espacos"], p["recursivo"], p["todos"])
        return {"resumo": f"Renomear {len(calc['itens'])} item(ns)", "calc": calc, "texto_log": "Renomeei {n} item(ns)", "tipo_log": "renomear"}
    # criar_pasta
    pai = acoes.resolver_pasta(p["pastas"][0]) if p["pastas"] else None
    nomes = p["nomes_pastas"] or [p["destino"]]
    alvos = []
    for nome in nomes:
        if pai and not acoes._e_caminho_abs(nome):
            alvos.append(pai / acoes.validar_nome(nome))
        elif acoes._e_caminho_abs(nome) or any(acoes._norm(nome).startswith(a) for a in sum(acoes._ALIAS.values(), ())):
            alvos.append(acoes.resolver_pasta(nome, False))
        else:
            raise ValueError(f"Em qual pasta devo criar «{nome}»? (ex.: «crie a pasta {nome} em Documentos»)")
    calc = acoes.planejar_criar_pastas([str(a) for a in alvos])
    return {"resumo": "Criar " + ", ".join(calc["pastas_novas"]), "calc": calc, "texto_log": "Criei {n} pasta(s)", "tipo_log": "pasta"}


def _previa(calc):
    itens = calc["itens"]
    por_pasta = {}
    for i in itens:
        d = os.path.dirname(i["para"]) if i["para"] != "(quarentena)" else "(quarentena)"
        por_pasta[d] = por_pasta.get(d, 0) + 1
    return {"total": len(itens), "tamanho_total": _bytes(sum(i.get("tamanho") or 0 for i in itens)),
            "itens": [{"de": i["de"], "para": i["para"], "tipo": i["tipo"]} for i in itens[:200]],
            "por_pasta": [{"pasta": k, "n": v} for k, v in sorted(por_pasta.items(), key=lambda kv:-kv[1])[:30]],
            "pastas_novas": calc["pastas_novas"][:50], "avisos": calc["avisos"],
            "ignorados": [{"motivo": ROTULO_IGNORADOS.get(k, k), "n": v} for k, v in calc["ignorados"].items()], "incompleto": calc["incompleto"]}


def processar(texto, llm=None, pasta_padrao=None):
    """Pedido em linguagem natural -> resultado (leituras) ou prévia aguardando confirmação (alterações)."""
    texto = (texto or "").strip()
    if not texto:
        raise ValueError("escreva o que você quer fazer")
    if len(texto) > 1000:
        raise ValueError("o pedido está longo demais; seja mais direto")
    p, quem, pendente = interpretar(texto, llm, pasta_padrao)
    if not p:
        return {"tipo": "duvida", "mensagem": pendente or "Não entendi como um pedido sobre arquivos. Tente algo como:", "exemplos": EXEMPLOS, "generico": not pendente}
    return processar_instrucao(p, quem)


def processar_instrucao(p, quem="regras"):
    """Instrução JÁ validada (normalizar) -> resultado ou prévia. É por aqui que «faça o mesmo» refaz uma operação: sempre gera uma prévia NOVA."""
    base = {"interpretado": p, "interpretador": quem, "operacao": p["operacao"]}
    if OPERACOES[p["operacao"]] == "leitura":
        r = _ler(p)
        pid = _guardar({"tipo": "leitura", "caminhos": r.pop("caminhos")})
        return {**base, "tipo": "resultado", "plano_id": pid, **r}
    plano = _planejar(p)
    calc = plano["calc"]
    nivel = 2 if (calc and calc.get("importante")) or p["operacao"] == "remover_duplicados" else 1
    pid = _guardar({"tipo": "alteracao", "operacao": p["operacao"], "calc": calc, "nivel": nivel, "texto_log": plano.get("texto_log"),
                    "tipo_log": plano.get("tipo_log"), "desfazer_id": plano.get("desfazer_id"), "resumo": plano["resumo"]})
    return {**base, "tipo": "previa", "plano_id": pid, "resumo": plano["resumo"], "nivel": nivel, "validade_min": VALIDADE_PLANO_S // 60,
            "previa": _previa(calc) if calc else {"total": 1, "itens": [], "por_pasta": [], "pastas_novas": [], "avisos": [], "ignorados": [], "tamanho_total": "", "incompleto": False}}


def executar_plano(plano_id, confirmar=False, confirmar_forte=False):
    """Executa um plano que o servidor guardou, depois da confirmação. Cada plano só roda uma vez."""
    if not confirmar:
        raise FaltaConfirmacao("Confirme a ação antes de executar.")
    with _planos_lock:
        e = _planos.get(plano_id)
    if not e or e["tipo"] != "alteracao" or time.time() - e["criado"] > VALIDADE_PLANO_S:
        raise ValueError("esse plano expirou ou já foi executado; peça de novo")
    if e["nivel"] >= 2 and not confirmar_forte:
        raise FaltaConfirmacao("Esta operação é importante: marque a confirmação reforçada depois de ler a prévia.")
    with _planos_lock:
        _planos.pop(plano_id, None)  # uma vez só: um duplo clique não repete
    if e["operacao"] == "desfazer":
        return {"feitos": 1, "texto": acoes.desfazer(e["desfazer_id"])["texto"], "falhas": [], "pode_desfazer": False}
    calc = e["calc"]
    if e["operacao"] == "remover_duplicados":
        return acoes.quarentenar_lote([i["de"] for i in calc["itens"]], "duplicados")
    return acoes.executar_lote(calc["itens"], calc["pastas_novas"], e["texto_log"], e["tipo_log"])


def plano_existe(plano_id):
    """O servidor ainda guarda esse plano? (executado, cancelado ou expirado = não)."""
    with _planos_lock:
        e = _planos.get(plano_id)
    return bool(e) and time.time() - e["criado"] <= VALIDADE_PLANO_S


def cancelar_plano(plano_id):
    with _planos_lock:
        _planos.pop(plano_id, None)


def abrir_resultado(plano_id, caminho):
    """Abre no Explorer só um endereço que apareceu num resultado (a API não aceita caminho solto)."""
    with _planos_lock:
        e = _planos.get(plano_id)
    if not e or caminho not in (e.get("caminhos") or ()):
        raise ValueError("esse endereço não faz parte do resultado")
    return acoes.abrir_local(caminho)


def historico():
    return acoes.historico()


def desfazer_operacao(eid, confirmar=False):
    if not confirmar:
        raise FaltaConfirmacao("Confirme antes de desfazer.")
    return acoes.desfazer(eid)
