"""Ferramentas para o professor: entender pastas, checar arquivos suspeitos,
deixar tabelas (Excel/HTML) mais organizadas.
Nada aqui apaga, move ou altera arquivos do usuário."""
import csv
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from collections import Counter, deque
from datetime import date, datetime
from pathlib import Path

import armazenamento
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

# ------------------------------------------------------------------ pastas

EXEC = {".exe", ".scr", ".bat", ".cmd", ".com", ".pif", ".msi", ".vbs", ".vbe", ".wsf", ".hta", ".lnk", ".jar", ".jse", ".ps1"}
OFFICE = {".docx", ".xlsx", ".pptx"}
MACRO = {".docm", ".xlsm", ".pptm", ".xlam"}
IGNORAR = {"node_modules", ".git", "__pycache__", ".venv", "venv", "$RECYCLE.BIN", "System Volume Information", armazenamento.PASTA.name}
TIPOS = {
    "documentos": {".doc", ".docx", ".odt", ".txt", ".pdf", ".rtf", ".md"},
    "planilhas": {".xls", ".xlsx", ".xlsm", ".csv", ".ods"},
    "apresentações": {".ppt", ".pptx", ".odp"},
    "imagens": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg"},
    "vídeos e áudios": {".mp4", ".mkv", ".avi", ".mov", ".mp3", ".wav", ".m4a"},
    "compactados": {".zip", ".rar", ".7z"},
    "código": {".py", ".js", ".html", ".css", ".php", ".sql", ".ipynb"},
    "programas": EXEC,
}
TEMAS = {
    "provas e avaliações": ("prova", "avalia", "teste", "simulado", "gabarito"),
    "planejamento": ("plano", "planej", "cronograma", "bncc", "ementa", "calendário", "calendario"),
    "notas e frequência": ("nota", "frequ", "diário", "diario", "boletim", "chamada", "presen"),
    "atividades": ("atividade", "exerc", "lista", "trabalho", "tarefa", "lição"),
    "aulas e slides": ("aula", "slide", "apresent", "material"),
    "alunos e turmas": ("aluno", "turma", "estudante", "matr"),
    "documentos administrativos": ("ofício", "oficio", "relatório", "relatorio", "declara", "contrato", "reunião", "reuniao"),
}


def _tipo(ext):
    return next((t for t, e in TIPOS.items() if ext in e), "outros")


def _temas(nomes):
    texto = " ".join(nomes)
    pontos = {t: sum(texto.count(k) for k in ks) for t, ks in TEMAS.items()}
    return [t for t, n in sorted(pontos.items(), key=lambda x:-x[1]) if n][:2]


def _pasta(p, nivel, prof, cont, limite):
    arqs, subs = [], []
    try:
        with os.scandir(p) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in IGNORAR:
                        subs.append(e)
                elif e.is_file(follow_symlinks=False):
                    arqs.append(e)
    except OSError:
        pass
    tipos, tam, rec, nomes = Counter(), 0, 0.0, [p.name.lower()]
    for e in arqs:
        try:
            st = e.stat()
        except OSError:
            continue
        tipos[_tipo(Path(e.name).suffix.lower())] += 1
        tam += st.st_size
        rec = max(rec, st.st_mtime)
        nomes.append(e.name.lower())
    cont[0] += len(arqs)
    filhas = []
    for e in subs:
        if cont[0] > limite:
            break
        f, n, r = _pasta(Path(e.path), nivel + 1, prof, cont, limite)
        tipos.update(f["tipos"])
        tam += f["tamanho"]
        rec = max(rec, r)
        nomes += n[:100]
        if nivel < prof:
            filhas.append(f)
    nomes = nomes[:300]
    pub = {"nome": p.name or str(p), "caminho": str(p), "arquivos": sum(tipos.values()), "tamanho": tam,
           "tipos": dict(tipos.most_common()), "temas": _temas(nomes), "filhas": filhas,
           "recente": datetime.fromtimestamp(rec).strftime("%d/%m/%Y") if rec else None}
    return pub, nomes, rec


def analisar_pasta(caminho, profundidade=2, limite=20000):
    """Árvore de pastas com contagem por tipo, tamanho, data recente e tema provável."""
    raiz = Path(caminho).expanduser()
    if not raiz.is_dir():
        raise ValueError("pasta não encontrada")
    cont = [0]
    pub, _, _ = _pasta(raiz, 0, profundidade, cont, limite)
    pub["truncado"] = cont[0] > limite
    return pub


def _texto(p, n=600):
    ext = p.suffix.lower()
    try:
        if ext in {".txt", ".md", ".csv"}:
            return " ".join(p.read_text("utf-8", errors="ignore").split())[:n]
        if ext == ".pdf":
            from pypdf import PdfReader
            return " ".join((PdfReader(p).pages[0].extract_text() or "").split())[:n]
        if ext == ".docx":
            with zipfile.ZipFile(p) as z:
                x = z.read("word/document.xml").decode("utf-8", "ignore")
            return " ".join(re.sub(r"<[^>]+>", " ", x).split())[:n]
    except Exception:
        pass
    return ""


def prompt_pasta(caminho):
    """Monta a conversa para o LLM explicar o que a pasta guarda."""
    p = Path(caminho).expanduser()
    if not p.is_dir():
        raise ValueError("pasta não encontrada")
    try:
        itens = list(p.iterdir())
    except OSError:
        raise ValueError("sem permissão para ler a pasta")
    arqs = sorted(x.name for x in itens if x.is_file())[:40]
    subs = sorted(x.name for x in itens if x.is_dir())[:20]
    amostras = []
    for nome in arqs:
        t = _texto(p / nome)
        if t:
            amostras.append(f"[{nome}] {t}")
        if len(amostras) == 3:
            break
    sep = "\n"
    return [
        {"role": "system", "content": "Você ajuda um professor a se organizar. Responda em português, em até 3 frases curtas: "
                                      "diga o que a pasta parece guardar e, se fizer sentido, uma sugestão de organização. "
                                      "Use só o que foi informado, sem inventar."},
        {"role": "user", "content": f"Pasta: {p.name}\nSubpastas: {', '.join(subs) or 'nenhuma'}\n"
                                    f"Arquivos: {', '.join(arqs) or 'nenhum'}\n\nTrechos:\n{sep.join(amostras) or '(sem texto lido)'}"},
    ]

# ------------------------------------------------------------- segurança


DUPLA = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|txt|jpe?g|png|gif|zip|mp3|mp4)\s*\.(exe|scr|bat|cmd|com|pif|vbs|js|lnk|msi|jar)$", re.I)
EXE_REAIS = {".exe", ".dll", ".scr", ".sys", ".com", ".ocx"}
ORDEM = {"alto": 0, "medio": 1}


def _riscos(p):
    ext, r = p.suffix.lower(), []
    if DUPLA.search(p.name):
        r.append(("alto", "extensão dupla: parece um documento, mas termina como programa"))
    try:
        with open(p, "rb") as f:
            cab = f.read(8)
        if cab[:2] == b"MZ" and ext not in EXE_REAIS:
            r.append(("alto", f"é um programa do Windows disfarçado de {ext or 'arquivo sem extensão'}"))
        elif ext in EXEC:
            r.append(("medio", "programa ou script: confira se a origem é confiável"))
        if (ext in OFFICE or ext in MACRO) and zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                if any(n.lower().endswith("vbaproject.bin") for n in z.namelist()):
                    r.append(("medio", "documento com macros (VBA)") if ext in MACRO
                             else ("alto", "macros escondidas num arquivo que não deveria tê-las"))
        if ext == ".pdf":
            with open(p, "rb") as f:
                b = f.read(2_000_000)
            marcas = [m.decode()[1:] for m in (b"/JavaScript", b"/Launch", b"/EmbeddedFile") if m in b]
            if marcas:
                r.append(("medio", "PDF com recursos ativos: " + ", ".join(marcas)))
    except (OSError, zipfile.BadZipFile):
        pass
    return r


def _sha256(p):
    if p.stat().st_size > 300_000_000:
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


CLAM_PADRAO = [r"C:\Program Files\ClamAV\clamscan.exe", r"C:\Program Files (x86)\ClamAV\clamscan.exe"]


def _clamav(raiz, timeout=900):
    """Roda o ClamAV (se instalado). Devolve ([(caminho, assinatura)], estado)."""
    exe = os.getenv("CLAMSCAN") or shutil.which("clamscan") or next((c for c in CLAM_PADRAO if os.path.exists(c)), None)
    if not exe:
        return [], "não instalado"
    try:
        r = subprocess.run([exe, "-r", "--infected", "--no-summary", str(raiz)],
                           capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], "tempo esgotado"
    achados = [tuple(l.rsplit(": ", 1)) for l in r.stdout.splitlines() if l.endswith(" FOUND")]
    if r.returncode == 2 and not achados:  # 0 = limpo, 1 = vírus, 2 = erro (ex.: banco de vírus ausente)
        return [], "erro: " + ((r.stderr.strip().splitlines() or ["desconhecido"])[-1])
    return [(p, sig[:-6]) for p, sig in achados], "ativo"


def verificar(caminho, limite=5000):
    """Triagem por sinais suspeitos + ClamAV (assinaturas), se estiver instalado."""
    raiz = Path(caminho).expanduser()
    if not raiz.is_dir():
        raise ValueError("pasta não encontrada")
    achados, n, truncado = [], 0, False
    for dp, dns, fns in os.walk(raiz):
        dns[:] = [d for d in dns if d not in IGNORAR]
        for fn in fns:
            if n >= limite:
                truncado = True
                break
            n += 1
            p = Path(dp) / fn
            r = _riscos(p)
            if r:
                try:
                    h = _sha256(p)
                except OSError:
                    h = None
                achados.append({"nivel": min((x[0] for x in r), key=ORDEM.get), "motivos": [x[1] for x in r],
                                "caminho": str(p), "sha256": h})
        if truncado:
            break
    clam, estado = _clamav(raiz)
    por = {a["caminho"]: a for a in achados}
    for p, sig in clam:
        if p in por:
            por[p]["nivel"] = "alto"
            por[p]["motivos"].insert(0, f"ClamAV: {sig}")
        else:
            try:
                h = _sha256(Path(p))
            except OSError:
                h = None
            achados.append({"nivel": "alto", "motivos": [f"ClamAV: {sig}"], "caminho": p, "sha256": h})
    achados.sort(key=lambda a: ORDEM[a["nivel"]])
    return {"verificados": n, "achados": achados, "truncado": truncado, "clamav": estado}

# ------------------------------------------------- monitor em tempo real
# Thread de fundo que nasce junto com o servidor e nunca para: vigia as pastas,
# confere cada arquivo novo/alterado (triagem + ClamAV) e registra tudo como evento.


ARQ_M = str(armazenamento.caminho(armazenamento.ARQ_MONITOR))
INTERVALO = float(os.getenv("MONITOR_INTERVALO", 3))  # segundos entre varreduras
RAJADA = 30  # arquivos mudando num único ciclo = atividade em massa (parece ransomware)
_mon = {"ativo": False, "pastas": [], "vigiados": 0, "ciclos": 0, "ultimo": None,
        "clamav": "verificando...", "alertas": 0, "erros": 0}
_eventos = deque(maxlen=1000)
_cond = threading.Condition()
_prox = [1]
_ml = threading.Lock()


def _emitir(tipo, texto, nivel=None, caminho=None, motivos=None, sha256=None):
    with _cond:
        e = {"id": _prox[0], "t": datetime.now().strftime("%H:%M:%S"), "tipo": tipo, "texto": texto,
             "nivel": nivel, "caminho": caminho, "motivos": motivos or [], "sha256": sha256}
        _prox[0] += 1
        _eventos.append(e)
        if tipo == "alerta":
            _mon["alertas"] += 1
        _cond.notify_all()
    return e


def _pastas_padrao():
    env = os.getenv("MONITORAR")
    if env:
        return [p for p in env.split(os.pathsep) if p]
    home = Path.home()
    return [str(home / n) for n in ("Downloads", "Desktop", "Documents") if (home / n).is_dir()]


def _salvar_pastas():
    with open(ARQ_M, "w", encoding="utf-8") as f:
        json.dump(_mon["pastas"], f, ensure_ascii=False)


def monitor_adicionar(caminho):
    p = Path(caminho).expanduser()
    if not p.is_dir():
        raise ValueError("pasta não encontrada")
    with _ml:
        if str(p) not in _mon["pastas"]:
            _mon["pastas"] = _mon["pastas"] + [str(p)]
            _salvar_pastas()
    return _mon["pastas"]


def monitor_remover(caminho):
    with _ml:
        _mon["pastas"] = [x for x in _mon["pastas"] if x != caminho]
        _salvar_pastas()
    _emitir("info", f"Parou de vigiar {caminho}")
    return _mon["pastas"]


def _snap(raiz, limite=100_000):
    """{caminho: (mtime_ns, tamanho)} de todos os arquivos da pasta."""
    out, pilha = {}, [str(raiz)]
    while pilha and len(out) < limite:
        try:
            with os.scandir(pilha.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in IGNORAR:
                                pilha.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat()
                            out[e.path] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        pass
        except OSError:
            pass
    return out


def _clam_lote(caminhos, timeout=300):
    """ClamAV em lote. Prefere clamdscan (daemon, rápido); cai para clamscan."""
    exes = [x for x in (shutil.which("clamdscan"),
                        os.getenv("CLAMSCAN") or shutil.which("clamscan") or next((c for c in CLAM_PADRAO if os.path.exists(c)), None)) if x]
    estado = "não instalado"
    for exe in exes:
        achados, ok = [], True
        for i in range(0, len(caminhos), 50):
            args = [exe, "--infected", "--no-summary"] + (["--fdpass"] if "clamdscan" in Path(exe).name.lower() else []) + caminhos[i:i + 50]
            try:
                r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
            except (subprocess.TimeoutExpired, OSError):
                estado, ok = "tempo esgotado", False
                break
            f = [tuple(l.rsplit(": ", 1)) for l in r.stdout.splitlines() if l.endswith(" FOUND")]
            if r.returncode == 2 and not f:
                estado, ok = "erro: " + ((r.stderr.strip().splitlines() or ["desconhecido"])[-1]), False
                break
            achados += [(p, s[:-6]) for p, s in f]
        if ok:
            return achados, "ativo"
    return [], estado


def _checar(caminhos):
    """Triagem por sinais + ClamAV nos arquivos mudados; um evento por achado."""
    achados = {}
    for c in caminhos:
        try:
            r = _riscos(Path(c))
        except OSError:
            continue
        if r:
            achados[c] = {"nivel": min((x[0] for x in r), key=ORDEM.get), "motivos": [x[1] for x in r]}
    clam, estado = _clam_lote(caminhos)
    if estado != _mon["clamav"]:
        _mon["clamav"] = estado
        _emitir("status" if estado == "ativo" else "erro", f"ClamAV: {estado}")
    for p, sig in clam:
        a = achados.setdefault(p, {"nivel": "alto", "motivos": []})
        a["nivel"] = "alto"
        a["motivos"].insert(0, f"ClamAV: {sig}")
    for c, a in achados.items():
        try:
            h = _sha256(Path(c))
        except OSError:
            h = None
        _emitir("alerta", Path(c).name, a["nivel"], c, a["motivos"], h)


def _vigia():
    base, ultima_rajada = {}, 0.0
    _emitir("status", "Monitor em tempo real iniciado")
    while True:  # nunca termina: qualquer erro vira evento e o ciclo continua
        try:
            pastas = list(_mon["pastas"])
            for r in [r for r in base if r not in pastas]:
                del base[r]
            mudou, removidos, total = [], 0, 0  # mudou: [(mtime, caminho)]
            for r in pastas:
                s = _snap(r)
                if r not in base:  # primeira vez: só memoriza o estado atual
                    base[r] = s
                    total += len(s)
                    _emitir("info", f"Vigiando {r} ({len(s)} arquivos)")
                    continue
                ant, agora = base[r], time.time()
                for c, v in list(s.items()):
                    if ant.get(c) != v and agora - v[0] / 1e9 < 2:  # ainda sendo gravado: confere no próximo ciclo
                        if c in ant:
                            s[c] = ant[c]
                        else:
                            del s[c]
                mudou += [(v[0], c) for c, v in s.items() if ant.get(c) != v]
                removidos += len(ant.keys() - s.keys())
                base[r] = s
                total += len(s)
            if len(mudou) + removidos >= RAJADA and time.time() - ultima_rajada > 60:
                ultima_rajada = time.time()
                _emitir("alerta", "Atividade em massa", "alto", None,
                        [f"{len(mudou)} arquivos alterados e {removidos} removidos em poucos segundos (comportamento típico de ransomware)"])
            if mudou:
                if len(mudou) > 200:
                    _emitir("info", f"{len(mudou)} arquivos mudaram de uma vez: conferindo os 200 mais recentes")
                _checar([c for _, c in sorted(mudou, reverse=True)[:200]])
            _mon.update(vigiados=total, ciclos=_mon["ciclos"] + 1, ultimo=datetime.now().strftime("%H:%M:%S"))
        except Exception as e:
            _mon["erros"] += 1
            _emitir("erro", f"{type(e).__name__}: {e}")
            time.sleep(5)
        time.sleep(INTERVALO)


def monitor_iniciar():
    """Idempotente: chame uma vez ao subir o servidor."""
    if _mon["ativo"]:
        return
    try:
        with open(ARQ_M, encoding="utf-8") as f:
            _mon["pastas"] = [p for p in json.load(f) if isinstance(p, str)]
    except (OSError, ValueError):
        _mon["pastas"] = _pastas_padrao()
    _mon["ativo"] = True
    threading.Thread(target=_vigia, name="monitor", daemon=True).start()


def monitor_estado():
    with _cond:
        return {**_mon, "eventos": len(_eventos)}


def monitor_eventos(desde=0):
    with _cond:
        return [e for e in _eventos if e["id"] > desde]


def monitor_esperar(desde, timeout=15):
    """Bloqueia até haver evento novo (ou o timeout). Usado pelo stream ao vivo."""
    with _cond:
        if _prox[0] - 1 <= desde:
            _cond.wait(timeout)
        return [e for e in _eventos if e["id"] > desde]

# ---------------------------------------------------------------- Excel


def _diagnostico(ws, aparados):
    t = ws.title
    linhas = [tuple(c.value for c in r) for r in ws.iter_rows(min_row=2)]
    linhas = [l for l in linhas if any(v not in (None, "") for v in l)]
    dup = sum(n - 1 for n in Counter(linhas).values() if n > 1)
    msgs = [f"[{t}] {len(linhas)} linhas formatadas, cabeçalho fixo, filtros e impressão em paisagem."]
    if aparados:
        msgs.append(f"[{t}] {aparados} células com espaços sobrando foram corrigidas.")
    if dup:
        msgs.append(f"[{t}] {dup} linhas repetidas: confira se são duplicadas.")
    vazias_msgs = 0
    for i, c in enumerate(ws[1]):
        vazias = sum(1 for l in linhas if i < len(l) and l[i] in (None, ""))
        if vazias and vazias_msgs < 5:
            msgs.append(f'[{t}] coluna "{c.value}": {vazias} células vazias.')
            vazias_msgs += 1
    return msgs


def melhorar_xlsx(dados):
    """Devolve (bytes do xlsx melhorado, relatório). A planilha original não é tocada."""
    wb = load_workbook(io.BytesIO(dados))
    lado = Side(style="thin", color="CFD8E1")
    borda = Border(left=lado, right=lado, top=lado, bottom=lado)
    cab, zebra = PatternFill("solid", fgColor="14213D"), PatternFill("solid", fgColor="EEF2F5")
    rel = []
    for ws in wb.worksheets:
        if ws.max_row < 2:
            continue
        aparados = 0
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c, MergedCell):
                    continue
                if isinstance(c.value, str) and not c.value.startswith("=") and c.value != c.value.strip():
                    c.value, aparados = c.value.strip(), aparados + 1
                c.border = borda
                if c.row == 1:
                    c.fill, c.font = cab, Font(bold=True, color="FFFFFF")
                    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                else:
                    c.alignment = Alignment(horizontal=c.alignment.horizontal, vertical="center", wrap_text=c.alignment.wrap_text)
                    if c.row % 2 == 1 and c.fill.fill_type is None:
                        c.fill = zebra
                    if isinstance(c.value, datetime) and c.number_format in ("General", "yyyy-mm-dd h:mm:ss"):
                        c.number_format = "dd/mm/yyyy" if c.value.time() == datetime.min.time() else "dd/mm/yyyy hh:mm"
        for col in ws.iter_cols(min_row=2):  # colunas só de números com casas decimais: formato único
            vals = [c for c in col if not isinstance(c, MergedCell) and c.value not in (None, "")]
            nums = [c for c in vals if (isinstance(c.value, (int, float)) and not isinstance(c.value, bool))
                    or (isinstance(c.value, str) and c.value.startswith("="))]  # fórmulas contam como número
            if nums and len(nums) == len(vals) and any(isinstance(c.value, float) for c in nums):
                for c in nums:
                    if c.number_format == "General":
                        c.number_format = "#,##0.00"
        for i, col in enumerate(ws.iter_cols(), 1):
            larg = max((len(str(c.value)) for c in col if not isinstance(c, MergedCell) and c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(i)].width = min(max(larg + 3, 10), 50)
        ws.row_dimensions[1].height = 24
        ws.freeze_panes = "A2"
        if not ws.tables:
            ws.auto_filter.ref = ws.dimensions
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        rel += _diagnostico(ws, aparados)
    rel.append("A planilha original não foi alterada. Gráficos existentes podem não ser preservados na cópia.")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), rel

# ----------------------------------------------------------------- HTML


PALETAS = {  # cabeçalho, texto do cabeçalho, zebra, linhas
    "azul": ("#14213d", "#ffffff", "#eef2f5", "#cfd8e1"),
    "verde": ("#2f6f5e", "#ffffff", "#e8f1ee", "#c5d9d2"),
    "grafite": ("#2b2d31", "#ffffff", "#f1f1f2", "#d6d6d8"),
}
CSS = """@media(prefers-color-scheme:dark){:root{--zebra:#262a33;--linha:#3a404d;--fundo:#171a21;--texto:#e6e9ef}}
body{margin:0;padding:24px;background:var(--fundo);color:var(--texto);font:16px/1.5 system-ui,sans-serif}
.rolagem{overflow-x:auto;margin-bottom:24px;border-radius:10px;border:1px solid var(--linha)}
.tabela{border-collapse:collapse;width:100%;min-width:480px}
.tabela th,.tabela td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--linha)}
.tabela thead th{background:var(--cab);color:var(--tcab);position:sticky;top:0;font-weight:600}
.tabela tbody tr:nth-child(even){background:var(--zebra)}
.tabela tbody tr:hover{background:color-mix(in srgb,var(--cab) 12%,transparent)}
.tabela td.num{text-align:right;font-variant-numeric:tabular-nums}"""
ATTR = re.compile(r"""\s(?:style|class|bgcolor|border|width|height|align|valign|cellpadding|cellspacing|on\w+)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", re.I)


def _pagina(corpo, tema):
    c, t, z, l = PALETAS.get(tema, PALETAS["azul"])
    root = f":root{{--cab:{c};--tcab:{t};--zebra:{z};--linha:{l};--fundo:#fff;--texto:#1b1f27}}"
    return ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Tabela</title>'
            f"<style>{root}\n{CSS}</style></head><body>{corpo}</body></html>")


def _limpar_tabela(t):
    t = re.sub(r"<(table|thead|tbody|tr|td|th)\b[^>]*>", lambda m: ATTR.sub("", m.group(0)), t, flags=re.I)
    t = re.sub(r"<table\b", '<table class="tabela"', t, count=1, flags=re.I)
    if not re.search(r"<th\b", t, re.I):  # sem cabeçalho: a primeira linha vira <thead>
        m = re.search(r"<tr\b[^>]*>.*?</tr>", t, re.S | re.I)
        if m:
            cab = re.sub(r"<(/?)td\b", r"<\1th", m.group(0), flags=re.I)
            t = t[:m.start()] + "<thead>" + cab + "</thead>" + t[m.end():]
    return t


def melhorar_html(texto, tema="azul"):
    """Pega as <table> de um HTML qualquer e devolve uma página com visual limpo, zebrado e responsivo."""
    texto = re.sub(r"<script\b.*?</script>", "", texto, flags=re.S | re.I)
    tabs = re.findall(r"<table\b.*?</table>", texto, flags=re.S | re.I)
    if not tabs:
        raise ValueError("não encontrei nenhuma <table> no HTML")
    return _pagina("".join(f'<div class="rolagem">{_limpar_tabela(t)}</div>' for t in tabs), tema)


def _fmt(v):
    if v is None:
        return "", False
    if isinstance(v, bool):
        return ("Sim" if v else "Não"), False
    if isinstance(v, float) and not v.is_integer():
        return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."), True
    if isinstance(v, (int, float)):
        return str(int(v)), True
    if isinstance(v, (datetime, date)):
        return v.strftime("%d/%m/%Y"), False
    return str(v), False


def _linhas(nome, dados):
    if nome.lower().endswith(".csv"):
        try:
            txt = dados.decode("utf-8-sig")
        except UnicodeDecodeError:
            txt = dados.decode("latin-1")
        try:
            d = csv.Sniffer().sniff(txt[:2000], delimiters=",;\t")
        except csv.Error:
            d = csv.excel
        linhas = list(csv.reader(io.StringIO(txt), d))
    else:
        wb = load_workbook(io.BytesIO(dados), data_only=True, read_only=True)
        linhas = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    return [l for l in linhas if any(v not in (None, "") for v in l)][:2001]


def html_de_planilha(nome, dados, tema="azul"):
    """Converte a primeira aba de um .xlsx (ou um .csv) em tabela HTML estilizada."""
    linhas = _linhas(nome, dados)
    if not linhas:
        raise ValueError("planilha vazia")
    cab = "".join(f'<th scope="col">{html.escape(_fmt(v)[0])}</th>' for v in linhas[0])
    corpo = ""
    for l in linhas[1:]:
        tds = ""
        for v in l:
            s, num = _fmt(v)
            cl = ' class="num"' if num else ""
            tds += f"<td{cl}>{html.escape(s)}</td>"
        corpo += f"<tr>{tds}</tr>"
    tabela = f'<table class="tabela"><thead><tr>{cab}</tr></thead><tbody>{corpo}</tbody></table>'
    return _pagina(f'<div class="rolagem">{tabela}</div>', tema)
