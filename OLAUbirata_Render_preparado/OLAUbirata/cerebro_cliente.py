"""Cliente do cérebro (Space no Hugging Face): roda no computador do professor.

Contrato com o resto do aplicativo: interpretar() NUNCA levanta exceção e NUNCA devolve algo não validado.
Se der qualquer problema devolve Resultado(ok=False, motivo=...) e o chamador segue com as regras locais, como antes.

Garantias:
- só chama o cérebro se houver endereço + token + autorização do professor (config: cerebro.autorizado);
- o pedido sai anonimizado (privacidade.py) e sem nenhum conteúdo de arquivo (o protocolo não tem onde pôr isso);
- o token vai no header X-Cerebro-Token (e, só para Space privado, o token do Hugging Face em Authorization). Nunca na URL,
  nunca em log, nunca em mensagem de erro, nunca em estado(). Nenhum token existe no código nem no executável (armazenamento.py);
- sem HTTPS (exceto localhost), sem seguir redirecionamentos (um redirecionamento levaria o token para outro endereço);
- tempo máximo total por pedido = cerebro.timeout_s; tentativas só em falha passageira (rede, 429, 5xx), com espera crescente;
- disjuntor: depois de 3 falhas seguidas o cérebro fica «aberto» por 60 s (dobra até 10 min); nesse período o aplicativo nem tenta
  (nada de esperar 30 s a cada frase com o Space fora do ar). Token recusado (401/403) abre por 10 min;
- toda resposta passa por protocolo.validar_resposta e, depois de restaurar os dados anonimizados, de novo por validar_resultado.
"""
import json
import random
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import armazenamento
import privacidade
import protocolo as P

USER_AGENT = "OLAUbirata-cerebro/2"
FALHAS_PARA_ABRIR = 3
ABERTO_INICIAL_S = 60
ABERTO_MAX_S = 600
ABERTO_AUTH_S = 600
RETRY_AFTER_MAX_S = 5


@dataclass
class Resultado:
    ok: bool
    resultado: dict | None = None  # protocolo.validar_resultado(...) já com os dados pessoais restaurados
    modelo: str = ""
    motivo: str = ""  # curto e fixo (ver MOTIVOS); vazio quando ok
    detalhe: str = ""  # texto seguro para o usuário/estado (nunca contém token nem o pedido)
    tentativas: int = 0
    latencia_ms: int = 0
    anonimizado: dict = field(default_factory=dict)  # {"EMAIL": 1}: o que foi trocado, sem os valores

    def __bool__(self):
        return self.ok


MOTIVOS = {"nao_configurado": "cérebro não configurado", "sem_token": "falta o token do cérebro", "sem_autorizacao": "envio de pedidos não autorizado",
           "circuito_aberto": "cérebro em pausa depois de falhas seguidas", "pedido_invalido": "pedido inválido para enviar",
           "timeout": "o cérebro demorou demais", "rede": "sem conexão com o cérebro", "token_recusado": "token recusado pelo cérebro",
           "limite": "limite de uso do cérebro atingido", "indisponivel": "cérebro indisponível", "resposta_invalida": "resposta fora do protocolo",
           "versao_incompativel": "versão do protocolo incompatível", "redirecionamento_recusado": "o endereço do cérebro redireciona (recusado por segurança)",
           "erro_http": "o cérebro recusou o pedido"}


class Falha(Exception):
    def __init__(self, motivo, detalhe="", retentavel=False, espera=0.0):
        super().__init__(detalhe or motivo)
        self.motivo, self.detalhe, self.retentavel, self.espera = motivo, detalhe or MOTIVOS.get(motivo, motivo), retentavel, espera


# ---------------------------------------------------------------- estado (disjuntor)
_lock = threading.Lock()
_est = {"falhas": 0, "aberto_ate": 0.0, "proxima_pausa": ABERTO_INICIAL_S, "ultimo_motivo": "", "ultimo_detalhe": "", "ultimo_ok": None,
        "ultima_falha": None, "ok_total": 0, "falhas_total": 0}


def _agora():
    return time.monotonic()


def reiniciar_estado():
    with _lock:
        _est.update(falhas=0, aberto_ate=0.0, proxima_pausa=ABERTO_INICIAL_S, ultimo_motivo="", ultimo_detalhe="", ultimo_ok=None, ultima_falha=None,
                    ok_total=0, falhas_total=0)


def _registrar_ok():
    with _lock:
        _est.update(falhas=0, aberto_ate=0.0, proxima_pausa=ABERTO_INICIAL_S, ultimo_motivo="", ultimo_detalhe="", ultimo_ok=time.time())
        _est["ok_total"] += 1


def _registrar_falha(f):
    with _lock:
        _est["falhas"] += 1
        _est["falhas_total"] += 1
        _est.update(ultimo_motivo=f.motivo, ultimo_detalhe=f.detalhe, ultima_falha=time.time())
        if f.motivo == "token_recusado":
            _est["aberto_ate"] = _agora() + ABERTO_AUTH_S
        elif _est["falhas"] >= FALHAS_PARA_ABRIR:
            _est["aberto_ate"] = _agora() + _est["proxima_pausa"]
            _est["proxima_pausa"] = min(_est["proxima_pausa"] * 2, ABERTO_MAX_S)


def _circuito_aberto():
    with _lock:
        return max(0.0, _est["aberto_ate"] - _agora())


# ---------------------------------------------------------------- configuração
def configuracao():
    """(cfg do cérebro + privacidade, avisos). Nunca levanta."""
    try:
        cfg, avisos = armazenamento.ler_config()
    except Exception as e:  # config ilegível não pode derrubar o assistente
        return {"url": "", "token": "", "hf_token": "", "autorizado": False, "timeout_s": 30, "tentativas": 2, "enviar_conteudo": "nunca"}, [type(e).__name__]
    return {**cfg["cerebro"], "enviar_conteudo": cfg["privacidade"]["enviar_conteudo"]}, avisos


def _url_segura(url):
    u = urlsplit(url or "")
    return bool(u.hostname) and (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))) and not u.username


def _pre_requisitos(cfg, exigir_autorizacao=True):
    if not cfg.get("url") or not _url_segura(cfg["url"]):
        return "nao_configurado"
    if not cfg.get("token"):
        return "sem_token"
    if exigir_autorizacao and cfg.get("autorizado") is not True:
        return "sem_autorizacao"
    return ""


# ---------------------------------------------------------------- HTTP
class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # vira HTTPError 3xx: o token não é reenviado para outro lugar


_opener = urllib.request.build_opener(_SemRedirecionar)


def _requisitar(cfg, metodo, caminho, corpo, prazo):
    """(status, bytes) de UMA tentativa, ou levanta Falha. `prazo` é um instante de time.monotonic()."""
    restante = prazo - _agora()
    if restante <= 0.05:
        raise Falha("timeout")
    cab = {"Accept": "application/json", "User-Agent": USER_AGENT, "X-Cerebro-Token": cfg["token"]}
    if cfg.get("hf_token"):
        cab["Authorization"] = "Bearer " + cfg["hf_token"]  # só para Space privado
    if corpo is not None:
        cab["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(cfg["url"].rstrip("/") + caminho, data=corpo, headers=cab, method=metodo)
    try:
        with _opener.open(req, timeout=restante) as r:
            return r.status, _ler(r, prazo)
    except urllib.error.HTTPError as e:
        try:
            dados = _ler(e, prazo)
        except Falha:
            dados = b""
        raise _falha_http(e.code, dados, e.headers.get("Retry-After")) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise Falha("timeout", retentavel=True) from None
        raise Falha("rede", MOTIVOS["rede"], retentavel=True) from None  # o motivo técnico pode conter o endereço: não repassamos
    except (socket.timeout, TimeoutError):
        raise Falha("timeout", retentavel=True) from None
    except (ConnectionError, OSError, urllib.error.ContentTooShortError):
        raise Falha("rede", retentavel=True) from None


def _ler(r, prazo):
    partes, total = [], 0
    while True:
        if _agora() > prazo:
            raise Falha("timeout", retentavel=True)
        pedaco = r.read(8192)
        if not pedaco:
            return b"".join(partes)
        total += len(pedaco)
        if total > P.MAX_RESPOSTA_BYTES:
            raise Falha("resposta_invalida", "resposta grande demais")
        partes.append(pedaco)


def _falha_http(codigo, dados, retry_after):
    msg = ""
    try:  # o cérebro explica o erro no corpo (protocolo); só usamos se vier no formato certo
        obj = json.loads(dados.decode("utf-8")) if dados else None
        if isinstance(obj, dict) and isinstance(obj.get("erro"), dict):
            msg = P._texto(obj["erro"].get("mensagem"), "mensagem", 200) or ""
    except (ValueError, UnicodeDecodeError, P.ErroProtocolo):
        pass
    if codigo in (401, 403):
        return Falha("token_recusado", msg or MOTIVOS["token_recusado"])
    if codigo == 429:
        try:
            espera = min(float(retry_after), RETRY_AFTER_MAX_S)
        except (TypeError, ValueError):
            espera = 1.0
        return Falha("limite", msg or MOTIVOS["limite"], retentavel=True, espera=espera)
    if codigo in (500, 502, 503, 504):
        return Falha("indisponivel", msg or MOTIVOS["indisponivel"], retentavel=True)
    if codigo == 426:
        return Falha("versao_incompativel", msg or MOTIVOS["versao_incompativel"])
    if 300 <= codigo < 400:
        return Falha("redirecionamento_recusado")
    return Falha("erro_http", msg or f"{MOTIVOS['erro_http']} (HTTP {codigo})")


def _limpar(texto, cfg):
    """Tira qualquer token do texto (um servidor com defeito poderia repetir o que recebeu na mensagem de erro)."""
    for k in ("token", "hf_token"):
        if cfg.get(k):
            texto = str(texto).replace(cfg[k], "***")
    return texto


def _com_tentativas(cfg, metodo, caminho, corpo, dormir=time.sleep):
    """(bytes, nº de tentativas). Todas as tentativas cabem em cfg['timeout_s']."""
    prazo = _agora() + float(cfg["timeout_s"])
    ultima = None
    for n in range(1, int(cfg["tentativas"]) + 1):
        try:
            return _requisitar(cfg, metodo, caminho, corpo, prazo)[1], n
        except Falha as f:
            f.tentativas = n
            f.detalhe = _limpar(f.detalhe, cfg)
            ultima = f
            if not f.retentavel or n >= int(cfg["tentativas"]):
                break
            espera = max(f.espera, 0.3 * 2 ** (n - 1)) * random.uniform(0.8, 1.2)
            if _agora() + espera >= prazo:
                break
            dormir(espera)
    raise ultima


# ---------------------------------------------------------------- API do cliente
def _usuarios_locais():
    try:
        import caminhos
        return [*caminhos.usuarios(), caminhos.usuario()["nome"], caminhos.usuario()["conta_do_processo"]]
    except Exception:
        return []


def contexto_anonimo(pasta_atual=None, ultima_operacao=None):
    """O ÚNICO contexto que viaja: apelido da pasta atual (downloads, documentos... ou «outra») e o nome da última operação.
    Nunca caminho, nome de arquivo ou resultado."""
    apelido = None
    if pasta_atual:
        try:
            import caminhos
            from pathlib import PurePath
            apelido = caminhos.apelido(PurePath(str(pasta_atual).replace("\\", "/")).name) or "outra"
        except Exception:
            apelido = "outra"
    return {"pasta_atual": apelido, "ultima_operacao": ultima_operacao if ultima_operacao in P.INTENCOES else None}


def interpretar(texto, contexto=None, cfg=None, usuarios=None, dormir=time.sleep):
    """Envia o pedido ao cérebro. Sempre devolve Resultado; ok=False significa «use as regras locais»."""
    t0 = _agora()
    cfg = cfg if cfg is not None else configuracao()[0]

    def falhou(f, anon=None, n=0):
        return Resultado(False, motivo=f.motivo, detalhe=f.detalhe, tentativas=n, latencia_ms=int((_agora() - t0) * 1000), anonimizado=anon.relatorio if anon else {})

    pre = _pre_requisitos(cfg)
    if pre:
        return falhou(Falha(pre))  # configuração/consentimento: não conta como falha do cérebro
    espera = _circuito_aberto()
    if espera > 0:
        return falhou(Falha("circuito_aberto", f"{MOTIVOS['circuito_aberto']} (tenta de novo em {int(espera) + 1}s)"))
    anon = None
    try:
        enviado, anon = privacidade.anonimizar(texto, usuarios if usuarios is not None else _usuarios_locais())
        req = P.montar_requisicao(enviado, contexto)
    except P.ErroProtocolo as e:
        return falhou(Falha("pedido_invalido", e.mensagem), anon)
    try:
        corpo = P.para_bytes(req)
        if len(corpo) > P.MAX_REQUISICAO_BYTES:
            raise Falha("pedido_invalido", "pedido grande demais")
        dados, n = _com_tentativas(cfg, "POST", "/v1/interpretar", corpo, dormir)
        try:
            valido = P.validar_resposta(P.ler_json(dados, P.MAX_RESPOSTA_BYTES), req["id"])
            resultado = P.validar_resultado(anon.restaurar(valido["resultado"]))  # volta o que foi anonimizado e confere de novo
        except P.ErroProtocolo as e:
            raise Falha("versao_incompativel" if e.codigo == "versao_incompativel" else "resposta_invalida",
                        e.mensagem if e.codigo != "saida_invalida" else "resposta fora do protocolo") from None
    except Falha as f:
        if f.motivo != "pedido_invalido":  # pedido grande demais é culpa do pedido, não do cérebro
            _registrar_falha(f)
        return falhou(f, anon, getattr(f, "tentativas", 0))
    _registrar_ok()
    return Resultado(True, resultado, valido["modelo"], tentativas=n, latencia_ms=int((_agora() - t0) * 1000), anonimizado=anon.relatorio)


def testar(cfg=None):
    """Confere endereço + token SEM enviar nenhum pedido (GET /v1/saude). Sucesso fecha o disjuntor."""
    t0 = _agora()
    cfg = cfg if cfg is not None else configuracao()[0]
    pre = _pre_requisitos(cfg, exigir_autorizacao=False)
    if pre:
        return {"ok": False, "motivo": pre, "detalhe": MOTIVOS[pre]}
    try:
        dados, n = _com_tentativas(cfg, "GET", "/v1/saude", None)
        obj = P.ler_json(dados, P.MAX_RESPOSTA_BYTES)
        if not isinstance(obj, dict) or obj.get("ok") is not True or obj.get("versao") != P.VERSAO:
            raise Falha("versao_incompativel" if isinstance(obj, dict) and obj.get("versao") != P.VERSAO else "resposta_invalida")
    except P.ErroProtocolo:
        f = Falha("resposta_invalida")
        _registrar_falha(f)
        return {"ok": False, "motivo": f.motivo, "detalhe": f.detalhe}
    except Falha as f:
        _registrar_falha(f)
        return {"ok": False, "motivo": f.motivo, "detalhe": f.detalhe}
    _registrar_ok()
    return {"ok": True, "latencia_ms": int((_agora() - t0) * 1000), "backend": str(obj.get("backend") or "")[:40], "modelo": str(obj.get("modelo") or "")[:80],
            "tentativas": n}


def estado():
    """Para a API e para o professor conferir. NUNCA inclui token (nem parte dele)."""
    cfg, avisos = configuracao()
    host = urlsplit(cfg.get("url") or "").hostname or ""
    pre = _pre_requisitos(cfg)
    with _lock:
        e = dict(_est)
    restante = _circuito_aberto()
    return {"configurado": bool(cfg.get("url")) and _url_segura(cfg["url"]), "endereco": host, "token_configurado": bool(cfg.get("token")),
            "token_hf_configurado": bool(cfg.get("hf_token")), "autorizado": cfg.get("autorizado") is True, "enviar_conteudo": cfg.get("enviar_conteudo"),
            "pronto": not pre, "motivo_inativo": pre or None, "circuito_aberto": restante > 0, "retoma_em_s": int(restante) + 1 if restante > 0 else 0,
            "falhas_seguidas": e["falhas"], "ultimo_motivo": e["ultimo_motivo"] or None, "ultimo_detalhe": e["ultimo_detalhe"] or None,
            "ultimo_sucesso": e["ultimo_ok"], "sucessos": e["ok_total"], "falhas": e["falhas_total"], "timeout_s": cfg.get("timeout_s"),
            "tentativas": cfg.get("tentativas"), "avisos": avisos}


# ---------------------------------------------------------------- linha de comando (configurar sem editar JSON; o token nunca vai na linha de comando)
def _cli(argv):
    import argparse
    import getpass
    ap = argparse.ArgumentParser(prog="cerebro_cliente", description="Configura e testa o cérebro (Hugging Face).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("estado")
    sub.add_parser("testar")
    c = sub.add_parser("configurar")
    c.add_argument("--url", required=True, help="https://SEU-USUARIO-NOME-DO-SPACE.hf.space")
    c.add_argument("--privado", action="store_true", help="o Space é privado (pede também um token de leitura do Hugging Face)")
    c.add_argument("--autorizar", action="store_true", help="autoriza enviar o pedido digitado (anonimizado) ao cérebro")
    sub.add_parser("desligar")
    a = ap.parse_args(argv)
    if a.cmd == "estado":
        print(json.dumps(estado(), ensure_ascii=False, indent=2))
    elif a.cmd == "testar":
        r = testar()
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r["ok"] else 1
    elif a.cmd == "configurar":
        novo = {"url": a.url, "token": getpass.getpass("Token do cérebro (não aparece na tela): ").strip()}
        if a.privado:
            novo["hf_token"] = getpass.getpass("Token de leitura do Hugging Face (Space privado): ").strip()
        parcial = {"cerebro": novo}
        if a.autorizar:
            parcial["cerebro"]["autorizado"] = True
        armazenamento.salvar_config(parcial)
        print(f"Salvo em {armazenamento.caminho(armazenamento.ARQ_CONFIG)}." + ("" if a.autorizar else " O envio de pedidos NÃO está autorizado (use --autorizar)."))
    elif a.cmd == "desligar":
        armazenamento.salvar_config({"cerebro": {"autorizado": False}})
        print("Cérebro desligado: nenhum pedido será enviado.")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
