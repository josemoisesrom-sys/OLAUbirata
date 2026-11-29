"""Gerador visual: planilha/CSV/HTML (ou só um prompt) -> HTML, XLSX, DOCX ou PDF estilizado.
A IA só escolhe paleta e humor (JSON); o visual em si vem de estilos.py, então nunca sai quebrado."""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from html import escape
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
from openpyxl.styles import Alignment, Border, Font, GradientFill, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

import estilos as E
import organizador as org

MIMES = {"html": "text/html", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "pdf": "application/pdf"}
MAX_LINHAS_DOC = 1000  # docx/pdf: acima disso o arquivo fica pesado demais

# ------------------------------------------------------------------ dados


def _num(v):
    """'1.234,56' / '12,5' / '42' -> número. O resto continua texto (ids com zero à esquerda, %, etc.)."""
    if not isinstance(v, str):
        return v
    s = v.strip().replace("R$", "").replace(" ", "")
    try:
        if re.fullmatch(r"-?[1-9]\d{0,14}|0", s):
            return int(s)
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d+", s):
            return float(s.replace(".", "").replace(",", "."))
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+\.\d+", s):
            return float(s.replace(",", ""))
        if re.fullmatch(r"-?\d+,\d+", s):
            return float(s.replace(",", "."))
        if re.fullmatch(r"-?\d+\.\d+", s):
            return float(s)
    except ValueError:
        pass
    return v


def normalizar(linhas):
    """Todas as linhas com o mesmo tamanho, cabeçalho em texto e números de verdade no corpo."""
    larg = max(len(l) for l in linhas)
    out = [["" if v is None else str(v) for v in linhas[0]] + [""] * (larg - len(linhas[0]))]
    for l in linhas[1:]:
        l = list(l) + [None] * (larg - len(l))
        out.append([_num(v) for v in l])
    return out


def _eh_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def colunas_num(linhas):
    r = []
    for j in range(len(linhas[0])):
        vals = [l[j] for l in linhas[1:] if l[j] not in (None, "")]
        r.append(bool(vals) and sum(_eh_num(v) for v in vals) / len(vals) >= .8)
    return r


def texto(v):
    return org._fmt(v)[0]


def fonte_office(e):
    """Fontes do Google nem sempre existem no Office: mapeia para uma segura do mesmo gênero."""
    c = e["fonte_css"]
    return "Georgia" if "serif" in c and "sans" not in c else "Consolas" if "monospace" in c else "Calibri"

# ------------------------------------------------------------------ IA (só decide paleta/humor/tabela)


def _json_llm(modelo, trava, system, user, max_tokens, temp):
    with trava:
        r = modelo.create_chat_completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_object"}, temperature=temp, max_tokens=max_tokens)
    return json.loads(r["choices"][0]["message"]["content"])


def sugerir_paleta(modelo, trava, prompt, amostra):
    """(cores, humor) a partir do pedido e do conteúdo. Sem modelo ou se falhar, deriva do conteúdo."""
    base = f"{prompt}|{amostra}"
    if modelo is not None:
        try:
            d = _json_llm(modelo, trava,
                          "Você é diretor de arte. Escolha uma paleta e um humor para o visual de um documento. "
                          'Responda SÓ JSON: {"cores": [2 a 4 cores "#rrggbb"], "humor": "futurista|elegante|ousado|suave|retro"}. '
                          "Seja ousado e variado, evite o azul padrão.",
                          f"Pedido: {prompt or '(nenhum, adivinhe pelo conteúdo)'}\nConteúdo:\n{amostra[:600]}", 120, .9)
            cores = [c for c in d.get("cores", []) if E.hex_valido(c)][:4]
            humor = d.get("humor") if d.get("humor") in E.HUMOR else None
            if cores:
                return cores, humor
        except Exception:
            pass
    h = int(hashlib.md5(base.encode()).hexdigest()[:6], 16)
    return [E.de_hls((h % 360) / 360, .55, .7), E.de_hls(((h >> 8) % 360) / 360, .5, .6)], list(E.HUMOR)[h % len(E.HUMOR)]


def tabela_do_prompt(modelo, trava, prompt):
    """Só prompt, sem arquivo: o modelo escreve o conteúdo (título + tabela) em JSON."""
    if modelo is None:
        raise ValueError("sem modelo carregado para gerar a tabela")
    try:
        d = _json_llm(modelo, trava,
                      "Crie uma tabela de dados realista em português para o pedido. Responda SÓ JSON: "
                      '{"titulo": "...", "colunas": ["..."], "linhas": [[...]]} com 3 a 6 colunas e 8 a 15 linhas. '
                      "Números como números JSON, sem texto dentro de colunas numéricas.", prompt, 900, .5)
        cols, lin = d["colunas"], [l for l in d["linhas"] if isinstance(l, list)]
        if not cols or not lin:
            raise ValueError
    except Exception:
        raise ValueError("não consegui gerar a tabela a partir do pedido; tente descrever melhor ou envie um arquivo")
    return str(d.get("titulo") or "Tabela"), [cols] + lin

# ------------------------------------------------------------------ HTML


EXTRA_CSS = """h1{margin:0 0 4px;font-size:clamp(1.5rem,3vw,2.3rem)}h2{margin:0 0 12px;font-size:1.05rem}
.sub{color:var(--mudo);margin:0 0 22px}
.bar{margin-bottom:14px}.bar input{width:100%;padding:.65rem .95rem;border-radius:min(var(--raio),14px);border:1px solid color-mix(in srgb,var(--txt) 25%,transparent);background:color-mix(in srgb,var(--sup) 60%,transparent);color:var(--txt);font:inherit}
th{cursor:pointer;user-select:none;white-space:nowrap}th.asc::after{content:' ▲'}th.desc::after{content:' ▼'}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tbody tr:hover{background:color-mix(in srgb,var(--accent) 14%,transparent)}
.grafico text{fill:var(--txt);font-size:12px}"""
JS = """const t=document.querySelector('table'),b=t.tBodies[0];
document.getElementById('q').oninput=e=>{const q=e.target.value.toLowerCase();[...b.rows].forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(q))};
t.tHead.querySelectorAll('th').forEach((th,i)=>th.onclick=()=>{const d=th.classList.contains('asc')?-1:1;
t.tHead.querySelectorAll('th').forEach(x=>x.classList.remove('asc','desc'));th.classList.add(d>0?'asc':'desc');
const v=r=>{const c=r.cells[i];return c.dataset.v!==undefined?parseFloat(c.dataset.v):c.textContent.trim().toLowerCase()};
[...b.rows].sort((x,y)=>{const a=v(x),c=v(y);return(a>c?1:a<c?-1:0)*d}).forEach(r=>b.appendChild(r))});"""


def _grafico(linhas, nums):
    j = next((k for k in range(1, len(nums)) if nums[k]), None)
    pts = [(str(l[0]), l[j]) for l in linhas[1:13] if j is not None and _eh_num(l[j])]
    if len(pts) < 3:
        return ""
    mx, W, L, H = max(abs(v) for _, v in pts) or 1, 640, 150, 28
    barras = ""
    for i, (rot, v) in enumerate(pts):
        w, y = max(2, (W - L - 80) * abs(v) / mx), i * H + 6
        barras += (f'<text x="{L - 8}" y="{y + 14}" text-anchor="end">{escape(rot[:22])}</text>'
                   f'<rect x="{L}" y="{y}" width="{w:.1f}" height="18" rx="4" fill="url(#g)"/>'
                   f'<text x="{L + w + 6:.1f}" y="{y + 14}">{escape(texto(v))}</text>')
    return (f'<div class="card"><h2>{escape(linhas[0][j])}</h2><svg class="grafico" viewBox="0 0 {W} {len(pts) * H + 12}" width="100%" role="img">'
            '<defs><linearGradient id="g"><stop offset="0" style="stop-color:var(--accent)"/><stop offset="1" style="stop-color:var(--accent2)"/></linearGradient></defs>'
            f'{barras}</svg></div>')


def _pagina(e, titulo, sub, corpo, js=""):
    return ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(titulo)}</title>{E.link_fonte(e)}<style>{E.css(e)}\n{EXTRA_CSS}</style></head>'
            f'<body><h1>{escape(titulo)}</h1><p class="sub">{escape(sub)}</p>{corpo}{f"<script>{js}</script>" if js else ""}</body></html>')


def html_tabela(e, titulo, linhas):
    cab, corpo = linhas[0], linhas[1:]
    nums = colunas_num(linhas)
    ths = "".join(f'<th scope="col"{" class=n" if nums[j] else ""}>{escape(c)}</th>' for j, c in enumerate(cab))
    trs = ""
    for l in corpo:
        tds = ""
        for j, v in enumerate(l):
            dv = f' data-v="{v}"' if _eh_num(v) else ""
            tds += f'<td{" class=n" if nums[j] else ""}{dv}>{escape(texto(v))}</td>'
        trs += f"<tr>{tds}</tr>"
    tabela = (f'<div class="bar"><input id="q" type="search" placeholder="Buscar..."></div>'
              f'<div class="card"><table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table></div>')
    sub = f"{len(corpo)} linhas · {len(cab)} colunas"
    return _pagina(e, titulo, sub, _grafico(linhas, nums) + tabela, JS)


def html_de_html(e, titulo, texto_html):
    """Reaproveita as <table> de um HTML qualquer e aplica o estilo."""
    texto_html = re.sub(r"<script\b.*?</script>", "", texto_html, flags=re.S | re.I)
    tabs = re.findall(r"<table\b.*?</table>", texto_html, flags=re.S | re.I)
    if not tabs:
        raise ValueError("não encontrei nenhuma <table> no HTML")
    corpo = "".join(f'<div class="card">{org._limpar_tabela(t)}</div>' for t in tabs)
    return _pagina(e, titulo, f"{len(tabs)} tabela(s)", corpo)

# ------------------------------------------------------------------ XLSX


def _sem(c):
    return c[1:].upper()


def _cab_xlsx(e, base):
    """(fill, cor_fonte, borda_inferior, caps) do cabeçalho conforme o eixo 'cabecalho'."""
    t, a, a2 = e["cabecalho"], e["accent"], e["accent2"]
    lado = lambda cor, s = "medium": Border(bottom=Side(style=s, color=_sem(cor)))
    if t == "cheio":
        return PatternFill("solid", fgColor=_sem(a)), e["texto_accent"], None, False
    if t == "gradiente":
        return (GradientFill(type="linear", degree=0, stop=(_sem(a), _sem(a2))),
                E.texto_sobre(E.misturar(a, a2, .5)), None, False)
    if t == "translucido":
        return PatternFill("solid", fgColor=_sem(E.misturar(base, a, .25))), e["txt"], None, False
    if t == "sublinhado":
        return PatternFill("solid", fgColor=_sem(base)), e["txt"], lado(a), False
    return PatternFill("solid", fgColor=_sem(base)), e["mudo"], lado(e["mudo"], "thin"), True


def xlsx_estilizado(dados, e):
    """Devolve (bytes, relatório). Mantém abas e dados; aplica cores, cabeçalho, linhas, barras, escala de cor e gráfico."""
    wb = load_workbook(io.BytesIO(dados))
    base = e["sup"]
    fonte = fonte_office(e)
    cab_fill, cab_cor, cab_borda, caps = _cab_xlsx(e, base)
    zebra = PatternFill("solid", fgColor=_sem(E.misturar(base, e["accent"], .10)))
    plano = PatternFill("solid", fgColor=_sem(base))
    linha_cor = _sem(E.misturar(base, e["txt"], .16))
    fino = Side(style="thin", color=linha_cor)
    rel = []
    for ws in wb.worksheets:
        if ws.max_row < 2:
            continue
        aparados = 0
        ws.sheet_view.showGridLines = False
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c, MergedCell):
                    continue
                if isinstance(c.value, str) and not c.value.startswith("=") and c.value != c.value.strip():
                    c.value, aparados = c.value.strip(), aparados + 1
                if c.row == 1:
                    if caps and isinstance(c.value, str):
                        c.value = c.value.upper()
                    c.fill = cab_fill
                    c.font = Font(name=fonte, bold=True, color=_sem(cab_cor), size=9 if caps else 11)
                    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    c.border = cab_borda or Border()
                    continue
                c.fill = zebra if (e["linhas"] == "zebra" and c.row % 2 == 1) else plano
                c.font = Font(name=fonte, color=_sem(e["txt"]))
                c.alignment = Alignment(horizontal=c.alignment.horizontal, vertical="center", wrap_text=c.alignment.wrap_text)
                c.border = (Border(bottom=fino) if e["linhas"] == "divisoria" else
                            Border(left=fino, right=fino, top=fino, bottom=fino) if e["linhas"] == "cartoes" else Border())
                if isinstance(c.value, datetime) and c.number_format in ("General", "yyyy-mm-dd h:mm:ss"):
                    c.number_format = "dd/mm/yyyy" if c.value.time() == datetime.min.time() else "dd/mm/yyyy hh:mm"
        numericas = []
        for i, col in enumerate(ws.iter_cols(min_row=2), 1):
            vals = [c for c in col if not isinstance(c, MergedCell) and c.value not in (None, "")]
            nums = [c for c in vals if _eh_num(c.value) or (isinstance(c.value, str) and c.value.startswith("="))]
            if not vals or len(nums) != len(vals):
                continue
            numericas.append(i)
            nome = str(ws.cell(1, i).value or "").lower()
            reais = [c.value for c in nums if _eh_num(c.value)]
            if re.search(r"pre[çc]o|valor|total|custo|receita|sal[áa]rio|faturamento", nome):
                fmt = 'R$ #,##0.00'
            elif reais and re.search(r"%|taxa|percent|margem", nome) and all(0 <= v <= 1 for v in reais):
                fmt = "0.0%"
            elif any(isinstance(v, float) and not float(v).is_integer() for v in reais):
                fmt = "#,##0.00"
            else:
                fmt = "#,##0"
            for c in nums:
                if c.number_format == "General":
                    c.number_format = fmt
                c.alignment = Alignment(horizontal="right", vertical="center")
        n = ws.max_row
        if n >= 3:
            for k, i in enumerate(numericas[:3]):
                ref = f"{get_column_letter(i)}2:{get_column_letter(i)}{n}"
                if k == 0:
                    ws.conditional_formatting.add(ref, DataBarRule(start_type="min", end_type="max", color=_sem(E.misturar(base, e["accent2"], .45 if e["escuro"] else .6))))
                else:
                    ws.conditional_formatting.add(ref, ColorScaleRule(
                        start_type="min", start_color=_sem(E.misturar(base, e["accent3"], .08)),
                        end_type="max", end_color=_sem(E.misturar(base, e["accent3"], .45 if e["escuro"] else .6))))
        for i, col in enumerate(ws.iter_cols(), 1):
            larg = max((len(str(c.value)) for c in col if not isinstance(c, MergedCell) and c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(i)].width = min(max(larg + 4, 11), 50)
        ws.row_dimensions[1].height = 26
        ws.freeze_panes = "A2"
        if not ws.tables:
            ws.auto_filter.ref = ws.dimensions
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        ws.sheet_properties.tabColor = _sem(e["accent"])
        graf = [i for i in numericas if i > 1]
        if graf and n >= 3:
            ch = BarChart()
            ch.type, ch.style, ch.legend = "col", 10, None
            ch.title = str(ws.cell(1, graf[0]).value)
            ultimo = min(n, 16)
            ch.add_data(Reference(ws, min_col=graf[0], min_row=1, max_row=ultimo), titles_from_data=True)
            ch.set_categories(Reference(ws, min_col=1, min_row=2, max_row=ultimo))
            ch.series[0].graphicalProperties.solidFill = _sem(e["accent"])
            ch.series[0].graphicalProperties.line.solidFill = _sem(e["accent"])
            ch.height, ch.width = 8, 16
            ws.add_chart(ch, f"{get_column_letter(ws.max_column + 2)}2")
        rel += org._diagnostico(ws, aparados)
    rel.append(f"Estilo: modo {'escuro' if e['escuro'] else 'claro'}, harmonia {e['harmonia']}, cabeçalho {e['cabecalho']}, linhas {e['linhas']}. "
               "Fundo em degradê, vidro e brilho só existem no HTML; no Excel viram cores e destaques.")
    rel.append("A planilha original não foi alterada. Gráficos existentes podem não ser preservados na cópia.")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), rel


def wb_de_linhas(linhas):
    wb = Workbook()
    ws = wb.active
    for l in linhas:
        ws.append([None if v == "" else v for v in l])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

# ------------------------------------------------------------------ DOCX


def _cor_doc(base_branco, e, cima):
    return E.misturar("#ffffff", e["accent"], cima)


def docx_tabela(e, titulo, linhas):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    def sombra(cell, cor):
        pr = cell._tc.get_or_add_tcPr()
        s = OxmlElement("w:shd")
        s.set(qn("w:val"), "clear"), s.set(qn("w:color"), "auto"), s.set(qn("w:fill"), _sem(cor))
        pr.append(s)

    def borda(cell, lados, cor, sz=6):
        pr = cell._tc.get_or_add_tcPr()
        b = OxmlElement("w:tcBorders")
        for lado in lados:
            x = OxmlElement(f"w:{lado}")
            x.set(qn("w:val"), "single"), x.set(qn("w:sz"), str(sz)), x.set(qn("w:color"), _sem(cor))
            b.append(x)
        pr.append(b)

    def escreve(cell, txt, cor, bold=False, dir=False, tam=10):
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if dir else WD_ALIGN_PARAGRAPH.LEFT
        r = p.add_run(txt)
        r.font.name, r.font.size, r.bold = fonte, Pt(tam), bold
        r.font.color.rgb = RGBColor.from_string(_sem(cor))

    fonte = fonte_office(e)
    cab, corpo = linhas[0], linhas[1:MAX_LINHAS_DOC + 1]
    nums, n = colunas_num(linhas), len(linhas[0])
    doc = Document()
    sec = doc.sections[0]
    if n > 6:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for m in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, m, Cm(1.8))
    p = doc.add_paragraph()
    r = p.add_run(titulo)
    r.font.name, r.font.size, r.bold = fonte, Pt(24), True
    r.font.color.rgb = RGBColor.from_string(_sem(e["accent"]))
    s = doc.add_paragraph()
    r = s.add_run(f"{len(corpo)} linhas · {len(cab)} colunas · {datetime.now():%d/%m/%Y}")
    r.font.name, r.font.size = fonte, Pt(9)
    r.font.color.rgb = RGBColor.from_string(_sem(E.misturar("#ffffff", "#000000", .45)))
    t = doc.add_table(rows=1, cols=n)
    t.autofit = True
    tp = e["cabecalho"]
    cor_cab = (e["texto_accent"] if tp == "cheio" else E.texto_sobre(E.misturar(e["accent"], e["accent2"], .5)) if tp == "gradiente"
               else "#111111" if tp == "translucido" else "#111111" if tp == "sublinhado" else "#666666")
    for j, c in enumerate(cab):
        cell = t.rows[0].cells[j]
        escreve(cell, c.upper() if tp == "minusculo-caps" else c, cor_cab, True, nums[j], 8 if tp == "minusculo-caps" else 10)
        if tp == "cheio":
            sombra(cell, e["accent"])
        elif tp == "gradiente":
            sombra(cell, E.misturar(e["accent"], e["accent2"], .5))
        elif tp == "translucido":
            sombra(cell, _cor_doc(None, e, .22))
        else:
            borda(cell, ["bottom"], e["accent"] if tp == "sublinhado" else "#999999", 12 if tp == "sublinhado" else 4)
    for i, l in enumerate(corpo):
        row = t.add_row()
        for j, v in enumerate(l):
            cell = row.cells[j]
            escreve(cell, texto(v), "#1b1b22", False, nums[j])
            if e["linhas"] == "zebra" and i % 2 == 1:
                sombra(cell, _cor_doc(None, e, .09))
            elif e["linhas"] == "divisoria":
                borda(cell, ["bottom"], "#DDDDDD", 4)
            elif e["linhas"] == "cartoes":
                borda(cell, ["top", "bottom", "left", "right"], _cor_doc(None, e, .25), 4)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

# ------------------------------------------------------------------ PDF


def pdf_tabela(e, titulo, linhas):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape as esc

    H = colors.HexColor
    cab, corpo = linhas[0], linhas[1:MAX_LINHAS_DOC + 1]
    nums, n = colunas_num(linhas), len(linhas[0])
    pagina = landscape(A4) if n > 5 else A4
    serif = "serif" in e["fonte_css"] and "sans" not in e["fonte_css"]
    fn, fb = ("Times-Roman", "Times-Bold") if serif else ("Courier", "Courier-Bold") if "monospace" in e["fonte_css"] else ("Helvetica", "Helvetica-Bold")
    tp = e["cabecalho"]
    cor_cab = (e["texto_accent"] if tp == "cheio" else E.texto_sobre(E.misturar(e["accent"], e["accent2"], .5)) if tp == "gradiente"
               else "#111111" if tp in ("translucido", "sublinhado") else "#666666")

    def par(txt, cor, dir=False, bold=False, tam=9):
        return Paragraph(esc(txt), ParagraphStyle("c", fontName=fb if bold else fn, fontSize=tam, leading=tam + 3,
                                                  textColor=H(cor), alignment=2 if dir else 0))

    doc = SimpleDocTemplate(io.BytesIO(), pagesize=pagina, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.6 * cm, bottomMargin=1.6 * cm,
                            title=titulo)
    buf = doc.filename
    larg_util = pagina[0] - 3.2 * cm
    pesos = [min(max(max([len(cab[j])] + [len(texto(l[j])) for l in corpo[:60]]), 4), 28) for j in range(n)]
    larguras = [larg_util * p / sum(pesos) for p in pesos]
    dados = [[par(c.upper() if tp == "minusculo-caps" else c, cor_cab, nums[j], True, 8 if tp == "minusculo-caps" else 9) for j, c in enumerate(cab)]]
    dados += [[par(texto(v), "#1b1b22", nums[j]) for j, v in enumerate(l)] for l in corpo]
    est = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]
    if tp == "cheio":
        est.append(("BACKGROUND", (0, 0), (-1, 0), H(e["accent"])))
    elif tp == "gradiente":
        est.append(("BACKGROUND", (0, 0), (-1, 0), H(E.misturar(e["accent"], e["accent2"], .5))))
    elif tp == "translucido":
        est.append(("BACKGROUND", (0, 0), (-1, 0), H(E.misturar("#ffffff", e["accent"], .22))))
    else:
        est.append(("LINEBELOW", (0, 0), (-1, 0), 2 if tp == "sublinhado" else .6, H(e["accent"] if tp == "sublinhado" else "#999999")))
    for i in range(1, len(dados)):
        if e["linhas"] == "zebra" and i % 2 == 0:
            est.append(("BACKGROUND", (0, i), (-1, i), H(E.misturar("#ffffff", e["accent"], .09))))
        elif e["linhas"] == "divisoria":
            est.append(("LINEBELOW", (0, i), (-1, i), .4, H("#DDDDDD")))
    if e["linhas"] == "cartoes":
        est.append(("GRID", (0, 1), (-1, -1), .4, H(E.misturar("#ffffff", e["accent"], .25))))
    t = Table(dados, colWidths=larguras, repeatRows=1)
    t.setStyle(TableStyle(est))
    head = ParagraphStyle("h", fontName=fb, fontSize=22, leading=26, textColor=H(e["accent"]), spaceAfter=4)
    sub = ParagraphStyle("s", fontName=fn, fontSize=9, textColor=H("#777777"), spaceAfter=14)
    doc.build([Paragraph(esc(titulo), head), Paragraph(f"{len(corpo)} linhas · {n} colunas · {datetime.now():%d/%m/%Y}", sub), t])
    return buf.getvalue()

# ------------------------------------------------------------------ PRÉVIAS (mostram na página como o arquivo vai ficar)


def _rgb6(c):
    v = getattr(c, "rgb", c)
    return "#" + v[-6:] if isinstance(v, str) and re.fullmatch(r"[0-9A-Fa-f]{6,8}", v) else None


def _br(x, d):
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_excel(v, nf):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d/%m/%Y %H:%M" if "hh" in nf else "%d/%m/%Y")
    if _eh_num(v):
        if nf.startswith("R$"):
            return "R$ " + _br(v, 2)
        if "%" in nf:
            return _br(v * 100, 1 if "0.0" in nf else 0) + "%"
        if nf == "#,##0.00":
            return _br(v, 2)
        if nf == "#,##0":
            return _br(v, 0)
    return texto(v)


def _estilo_celula(c, extra=""):
    css = []
    f = c.fill
    if f is not None:
        if f.fill_type == "solid" and _rgb6(f.fgColor):
            css.append(f"background:{_rgb6(f.fgColor)}")
        elif getattr(f, "type", "") == "gradient":
            cs = [_rgb6(getattr(st, "color", st)) for st in f.stop]
            if all(cs) and len(cs) >= 2:
                css.append(f"background:linear-gradient(90deg,{','.join(cs)})")
    cor = _rgb6(c.font.color) if c.font and c.font.color else None
    css.append(f"color:{cor or '#000'}")
    css.append(f"font-family:{c.font.name or 'Calibri'},sans-serif;font-size:{(c.font.sz or 11) * 1.25:.0f}px")
    if c.font.bold:
        css.append("font-weight:700")
    h = c.alignment.horizontal
    if h:
        css.append("text-align:" + {"center": "center", "right": "right", "left": "left"}.get(h, "left"))
    for lado, nome in (("top", "top"), ("bottom", "bottom"), ("left", "left"), ("right", "right")):
        b = getattr(c.border, lado)
        if b is not None and b.style:
            esp = {"thin": 1, "medium": 2, "thick": 3}.get(b.style, 1)
            css.append(f"border-{nome}:{esp}px solid {_rgb6(b.color) or '#999'}")
    return ";".join(css) + extra


def _cond(ws):
    """{coluna: [(l1, l2, regra)]} das regras de barra de dados e escala de cor."""
    from openpyxl.utils.cell import range_boundaries
    r = {}
    for cf in ws.conditional_formatting:
        for regra in cf.rules:
            c1, l1, c2, l2 = range_boundaries(str(cf.sqref).split()[0])
            r.setdefault(c1, []).append((l1, l2, regra))
    return r


def previa_xlsx(dados, e, max_linhas=60, max_cols=20):
    """Redesenha cada aba lendo as células já estilizadas do .xlsx: é o mesmo arquivo que será baixado."""
    wb = load_workbook(io.BytesIO(dados))
    abas, corpos = "", ""
    for k, ws in enumerate(wb.worksheets):
        ncol, nlin = min(ws.max_column, max_cols), min(ws.max_row, max_linhas)
        cond = _cond(ws)
        extremos = {}
        for j, regras in cond.items():
            for l1, l2, _ in regras:
                vs = [ws.cell(i, j).value for i in range(l1, l2 + 1) if _eh_num(ws.cell(i, j).value)]
                if vs:
                    extremos[(j, l1)] = (min(vs), max(vs))
        grade = "" if not ws.sheet_view.showGridLines else "border:1px solid #d4d4d4;"
        t = '<table><thead><tr><th class="rh"></th>' + "".join(
            f'<th class="ch" style="min-width:{(ws.column_dimensions[get_column_letter(j)].width or 10) * 7:.0f}px">{get_column_letter(j)}</th>'
            for j in range(1, ncol + 1)) + "</tr></thead><tbody>"
        for i in range(1, nlin + 1):
            alt = f' style="height:{ws.row_dimensions[i].height * 1.33:.0f}px"' if ws.row_dimensions[i].height else ""
            t += f'<tr{alt}><th class="rh">{i}</th>'
            for j in range(1, ncol + 1):
                c = ws.cell(i, j)
                extra = ""
                for l1, l2, regra in cond.get(j, []):
                    ex = extremos.get((j, l1))
                    if ex and l1 <= i <= l2 and _eh_num(c.value):
                        t_ = (c.value - ex[0]) / ((ex[1] - ex[0]) or 1)
                        if regra.type == "dataBar":
                            cor = _rgb6(regra.dataBar.color) or "#99c"
                            extra = f";background:linear-gradient(90deg,{cor} {t_ * 100:.0f}%,transparent {t_ * 100:.0f}%)"
                        elif regra.type == "colorScale":
                            c1, c2 = (_rgb6(x) for x in regra.colorScale.color[:2])
                            if c1 and c2:
                                extra = f";background:{E.misturar(c1, c2, t_)}"
                num = _eh_num(c.value) and not c.alignment.horizontal
                st = _estilo_celula(c, extra + (";text-align:right" if num else ""))
                t += f'<td style="{grade}{st}">{escape(_fmt_excel(c.value, c.number_format))}</td>'
            t += "</tr>"
        t += "</tbody></table>"
        # gráfico como o do Excel: 1ª coluna numérica depois da primeira, até 15 linhas
        graf = ""
        for j in range(2, ncol + 1):
            vals = [ws.cell(i, j).value for i in range(2, ws.max_row + 1) if ws.cell(i, j).value not in (None, "")]
            if vals and all(_eh_num(v) for v in vals) and ws.max_row >= 3:
                pts = [(str(ws.cell(i, 1).value or ""), ws.cell(i, j).value) for i in range(2, min(ws.max_row, 16) + 1) if _eh_num(ws.cell(i, j).value)]
                mx = max(abs(v) for _, v in pts) or 1
                bw = 560 / len(pts)
                bs = "".join(f'<rect x="{30 + n * bw + 3:.0f}" y="{190 - 160 * abs(v) / mx:.0f}" width="{bw - 6:.0f}" height="{160 * abs(v) / mx:.0f}" fill="{e["accent"]}"/>'
                             f'<text x="{30 + n * bw + bw / 2:.0f}" y="206" text-anchor="middle" font-size="9">{escape(r[:9])}</text>' for n, (r, v) in enumerate(pts))
                graf = (f'<div class="graf"><b>{escape(str(ws.cell(1, j).value))}</b><svg viewBox="0 0 600 215" width="100%">'
                        f'<line x1="30" y1="190" x2="595" y2="190" stroke="#999"/>{bs}</svg><small>No Excel, o gráfico fica ao lado da tabela.</small></div>')
                break
        aba_cor = _rgb6(ws.sheet_properties.tabColor) or e["accent"]
        abas += f'<button class="aba{" on" if k == 0 else ""}" style="border-top:3px solid {aba_cor}" data-k="{k}">{escape(ws.title)}</button>'
        corpos += f'<div class="folha" data-k="{k}"{"" if k == 0 else " hidden"}><div class="rolar">{t}</div>{graf}'
        if ws.max_row > nlin or ws.max_column > ncol:
            corpos += f'<p class="nota">Prévia: mostrando {nlin} de {ws.max_row} linhas e {ncol} de {ws.max_column} colunas.</p>'
        corpos += "</div>"
    css = ("body{margin:0;font:13px Calibri,Arial,sans-serif;background:#fff;color:#000}.rolar{overflow:auto;max-height:70vh}"
           "table{border-collapse:collapse;table-layout:auto}td{padding:3px 8px;white-space:nowrap;background:#fff}"
           "th.rh,th.ch{background:#f0f0f0;color:#555;font-weight:400;border:1px solid #d4d4d4;padding:2px 6px;text-align:center;position:sticky;top:0}"
           "th.rh{left:0;min-width:34px}.abas{position:sticky;bottom:0;display:flex;background:#f3f3f3;border-top:1px solid #ccc}"
           ".aba{border:0;padding:6px 16px;background:#e6e6e6;cursor:pointer;font:inherit}.aba.on{background:#fff;font-weight:700}"
           ".graf{margin:14px;max-width:620px;border:1px solid #ddd;padding:10px}.nota,small{color:#777;font-size:11px;margin:6px 10px}")
    js = ("document.querySelectorAll('.aba').forEach(b=>b.onclick=()=>{document.querySelectorAll('.aba').forEach(x=>x.classList.toggle('on',x===b));"
          "document.querySelectorAll('.folha').forEach(f=>f.hidden=f.dataset.k!==b.dataset.k)})")
    return f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body>{corpos}<div class="abas">{abas}</div><script>{js}</script></body></html>'


def previa_papel(e, titulo, linhas, formato, max_linhas=40):
    """Folha branca com a tabela como sairá no Word/PDF (mesma lógica de cores dos geradores)."""
    cab, corpo = linhas[0], linhas[1:max_linhas + 1]
    nums, tp = colunas_num(linhas), e["cabecalho"]
    if formato == "pdf":
        serif = "serif" in e["fonte_css"] and "sans" not in e["fonte_css"]
        fam = "'Times New Roman',serif" if serif else "'Courier New',monospace" if "monospace" in e["fonte_css"] else "Helvetica,Arial,sans-serif"
    else:
        fam = {"Georgia": "Georgia,serif", "Consolas": "Consolas,monospace"}.get(fonte_office(e), "Calibri,Arial,sans-serif")
    mix = E.misturar
    cor_cab = (e["texto_accent"] if tp == "cheio" else E.texto_sobre(mix(e["accent"], e["accent2"], .5)) if tp == "gradiente"
               else "#111" if tp in ("translucido", "sublinhado") else "#666")
    fundo_cab = {"cheio": e["accent"], "gradiente": mix(e["accent"], e["accent2"], .5), "translucido": mix("#ffffff", e["accent"], .22)}.get(tp, "transparent")
    borda_cab = f"border-bottom:3px solid {e['accent']}" if tp == "sublinhado" else "border-bottom:1px solid #999" if tp == "minusculo-caps" else ""
    ths = "".join(f'<th style="background:{fundo_cab};color:{cor_cab};{borda_cab};text-align:{"right" if nums[j] else "left"}'
                  f'{";text-transform:uppercase;font-size:.8em" if tp == "minusculo-caps" else ""}">{escape(c)}</th>' for j, c in enumerate(cab))
    trs = ""
    for i, l in enumerate(corpo):
        bg = f"background:{mix('#ffffff', e['accent'], .09)};" if e["linhas"] == "zebra" and i % 2 == 1 else ""
        bd = ("border-bottom:1px solid #ddd;" if e["linhas"] == "divisoria" else
              f"border:1px solid {mix('#ffffff', e['accent'], .25)};" if e["linhas"] == "cartoes" else "")
        trs += "<tr>" + "".join(f'<td style="{bg}{bd}text-align:{"right" if nums[j] else "left"}">{escape(texto(v))}</td>' for j, v in enumerate(l)) + "</tr>"
    nota = f'<p class="n">Prévia: mostrando {len(corpo)} de {len(linhas) - 1} linhas.</p>' if len(linhas) - 1 > len(corpo) else ""
    css = (f"body{{margin:0;background:#e5e5e5;padding:20px;font-family:{fam}}}.folha{{background:#fff;color:#1b1b22;max-width:{'1000px' if len(cab) > 5 else '720px'};"
           f"margin:auto;padding:36px;box-shadow:0 2px 14px rgba(0,0,0,.25);overflow-x:auto}}h1{{margin:0;font-size:26px;color:{e['accent']}}}"
           ".s{color:#777;font-size:11px;margin:4px 0 16px}table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:6px 8px}.n{color:#777;font-size:11px}")
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head><body><div class="folha"><h1>{escape(titulo)}</h1>'
            f'<p class="s">{len(linhas) - 1} linhas · {len(cab)} colunas · {datetime.now():%d/%m/%Y}</p><table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>{nota}</div></body></html>')


def _soffice():
    import shutil
    for n in ("soffice", "libreoffice"):
        if shutil.which(n):
            return shutil.which(n)
    for c in (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
              "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if os.path.exists(c):
            return c
    return None


def previa_real(saida, formato, max_paginas=6):
    """Renderiza o arquivo de verdade (xlsx/docx via LibreOffice -> PDF; pdf direto) e devolve HTML com as páginas
    em imagem. None se não der (falta LibreOffice/PyMuPDF): aí vale a simulação."""
    try:
        import pymupdf as fz
    except ImportError:
        try:
            import fitz as fz
        except ImportError:
            return None
    try:
        if formato == "pdf":
            pdf = saida
        else:
            exe = _soffice()
            if not exe:
                return None
            with tempfile.TemporaryDirectory() as d:
                src = os.path.join(d, f"previa.{formato}")
                open(src, "wb").write(saida)
                subprocess.run([exe, f"-env:UserInstallation={Path(d, 'perfil').as_uri()}", "--headless", "--convert-to", "pdf", "--outdir", d, src],
                               check=True, timeout=90, capture_output=True)
                pdf = open(os.path.join(d, "previa.pdf"), "rb").read()
        doc = fz.open(stream=pdf, filetype="pdf")

        def png(i):
            dados = doc[i].get_pixmap(matrix=fz.Matrix(2, 2)).tobytes("png")
            if formato == "xlsx":  # planilha: corta a margem branca da folha para a tabela ocupar a prévia
                from PIL import Image, ImageChops
                im = Image.open(io.BytesIO(dados)).convert("RGB")
                box = ImageChops.difference(im, Image.new("RGB", im.size, "white")).getbbox()
                if box:
                    im = im.crop((max(box[0] - 24, 0), max(box[1] - 24, 0), min(box[2] + 24, im.width), min(box[3] + 24, im.height)))
                    out = io.BytesIO()
                    im.save(out, "PNG")
                    dados = out.getvalue()
            return base64.b64encode(dados).decode()

        imgs = [png(i) for i in range(min(len(doc), max_paginas))]
        extra = f'<p class="n">Prévia: mostrando {len(imgs)} de {len(doc)} páginas.</p>' if len(doc) > len(imgs) else ""
        corpo = "".join(f'<img src="data:image/png;base64,{b}">' for b in imgs)
        return ('<!doctype html><html><head><meta charset="utf-8"><style>body{margin:0;background:#e5e5e5;padding:16px}'
                'img{display:block;max-width:100%;margin:0 auto 16px;box-shadow:0 2px 14px rgba(0,0,0,.3);background:#fff}'
                '.n{text-align:center;color:#666;font:12px sans-serif}</style></head><body>' + corpo + extra + '</body></html>')
    except Exception:
        return None

# ------------------------------------------------------------------ orquestração


def resumo(e):
    return {k: e[k] for k in ("paleta", "harmonia", "fundo", "superficie", "cabecalho", "linhas", "decoracao", "fonte", "raio")} | \
           {"modo": "escuro" if e["escuro"] else "claro"}


def criar(modelo, trava, nome, dados, imagem, prompt, cores_txt, formato, humor, modo, variacao):
    """Ponto único: arquivo e/ou imagem e/ou prompt -> arquivo estilizado em base64 + o estilo usado."""
    formato = (formato or "html").lower()
    if formato not in MIMES:
        raise ValueError("formato deve ser html, xlsx, docx ou pdf")
    prompt = (prompt or "").strip()
    ext = nome.lower().rsplit(".", 1)[-1] if nome and "." in nome else ""
    html_src = dados.decode("utf-8", "replace") if ext in ("html", "htm") else None
    linhas = titulo = None
    if html_src is not None:
        if formato != "html":
            raise ValueError("de um arquivo HTML só dá para gerar HTML")
        titulo = nome.rsplit(".", 1)[0]
        amostra = re.sub(r"<[^>]+>", " ", html_src)[:600]
    elif dados is not None:
        if ext not in ("xlsx", "xlsm", "csv", "tsv"):
            raise ValueError("envie .xlsx, .csv ou .html")
        try:
            bruto = org._linhas(nome, dados)
        except Exception as ex:
            raise ValueError(f"não consegui abrir o arquivo ({type(ex).__name__})")
        if len(bruto) < 1:
            raise ValueError("arquivo vazio")
        linhas, titulo = normalizar(bruto), nome.rsplit(".", 1)[0]
        amostra = "\n".join(" | ".join(texto(v) for v in l) for l in linhas[:4])
    elif prompt:
        titulo, bruto = tabela_do_prompt(modelo, trava, prompt)
        linhas, amostra = normalizar(bruto), "\n".join(" | ".join(map(str, l)) for l in bruto[:4])
    else:
        raise ValueError("envie um arquivo ou escreva um pedido")
    # cores: digitadas > imagem > IA/conteúdo
    cores = re.findall(r"#[0-9a-fA-F]{6}", cores_txt or "")
    if not cores and imagem:
        try:
            cores = E.paleta_da_imagem(imagem)
        except Exception:
            raise ValueError("não consegui ler a imagem de referência")
    if not cores:
        cores, humor_ia = sugerir_paleta(modelo, trava, prompt, amostra)
        humor = humor or humor_ia
    humor = humor if humor in E.HUMOR else None
    e = E.gerar_estilo(cores, variacao or 0, modo, humor)
    rel = []
    if formato == "html":
        saida = (html_de_html(e, titulo, html_src) if html_src is not None else html_tabela(e, titulo, linhas)).encode("utf-8")
    elif formato == "xlsx":
        base = dados if ext in ("xlsx", "xlsm") else wb_de_linhas(linhas)
        saida, rel = xlsx_estilizado(base, e)
    elif formato == "docx":
        saida = docx_tabela(e, titulo, linhas)
    else:
        saida = pdf_tabela(e, titulo, linhas)
    out = {"nome": f"{titulo}_{e['superficie']}.{formato}", "mime": MIMES[formato], "b64": base64.b64encode(saida).decode(),
           "estilo": resumo(e), "cores_base": cores, "humor": humor, "relatorio": rel}
    if formato == "html":
        out["html"] = saida.decode("utf-8")
    else:
        real = previa_real(saida, formato)
        out["previa_real"] = real is not None
        out["html"] = real or (previa_xlsx(saida, e) if formato == "xlsx" else previa_papel(e, titulo, linhas, formato))
    return out
