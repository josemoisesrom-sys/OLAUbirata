"""Privacidade: o que pode sair do computador rumo ao cérebro.

Política (Etapa 2):
1. Só o PEDIDO DIGITADO viaja, e só se o professor autorizou (config: cerebro.autorizado = true). Nada de arquivo, PDF,
   planilha, lista de arquivos ou conteúdo de pasta: o protocolo nem tem campo para isso (protocolo.py).
2. Antes de sair, o pedido passa por anonimizar(): nome de usuário do Windows, caminhos de perfil, e-mails, CPF/CNPJ,
   telefones, cartões, números longos e segredos (tokens, senhas) viram marcadores como <EMAIL_1>. Os marcadores são
   trocados de volta LOCALMENTE na resposta (restaurar), então «ache o PDF do CPF 123.456.789-09» continua funcionando.
3. Conteúdo de arquivos só poderia sair com privacidade.enviar_conteudo = «perguntar» E uma autorização explícita para
   AQUELE envio (pode_enviar_conteudo). Nenhum código da Etapa 2 envia conteúdo; a função existe para que as próximas
   etapas tenham um único portão, já testado.

Limite conhecido: nomes de arquivos/pessoas escritos no pedido («boletim da Maria.pdf») não são detectáveis com segurança
por regras e seguem como o professor digitou. É por isso que o envio depende de autorização explícita.
"""
import re

_SEGREDO = re.compile(
    r"\b(?:hf_[A-Za-z0-9]{10,}|sk-[A-Za-z0-9_\-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,})\b"
    r"|(?i:\b(?:bearer|token|senha|password|passwd|chave|secret)(?:\s*[:=]\s*|\s+))[^\s,;]{6,}")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_CNPJ = re.compile(r"(?<!\d)\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?!\d)")
_CPF = re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)")
_CARTAO = re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")
_TELEFONE = re.compile(r"(?<!\d)(?:\+?55\s?)?(?:\(?\d{2}\)?\s?)?(?:9\s?)?\d{4}[\s\-]?\d{4}(?!\d)")
_LONGO = re.compile(r"(?<![\w])\d{9,}(?![\w])")
# C:\Users\Maria\..., /home/maria/..., /Users/maria/...: o nome da conta é o dado pessoal
_PERFIL = re.compile(r"(?i)((?:[a-z]:)?[\\/](?:users|home)[\\/])([^\\/\s\"'<>|?*]+)")
_SISTEMA = {"public", "default", "default user", "all users", "defaultuser0"}


def _luhn(digitos):
    s = [int(c) for c in digitos][::-1]
    return (sum(s[0::2]) + sum(sum(divmod(2 * d, 10)) for d in s[1::2])) % 10 == 0 if s else False


class Anonimizador:
    """Uma instância por pedido: guarda o mapa marcador -> original (só na memória, só neste computador)."""

    def __init__(self, usuarios=()):
        self.mapa, self._cont, self._vistos = {}, {}, {}
        self.usuarios = [u for u in (str(x).strip() for x in usuarios) if len(u) >= 3 and u.lower() not in _SISTEMA]

    def _marcador(self, tipo, original):
        chave = (tipo, original.lower())
        if chave not in self._vistos:
            self._cont[tipo] = self._cont.get(tipo, 0) + 1
            m = f"<{tipo}_{self._cont[tipo]}>"
            self._vistos[chave], self.mapa[m] = m, original
        return self._vistos[chave]

    def aplicar(self, texto):
        t = str(texto)
        t = _SEGREDO.sub(lambda m: self._marcador("SEGREDO", m.group(0)), t)
        t = _EMAIL.sub(lambda m: self._marcador("EMAIL", m.group(0)), t)
        t = _PERFIL.sub(lambda m: m.group(1) + (m.group(2) if m.group(2).lower() in _SISTEMA else self._marcador("USUARIO", m.group(2))), t)
        for u in sorted(self.usuarios, key=len, reverse=True):  # «pasta do jakep»: o nome solto também some
            t = re.sub(rf"(?<![\w<]){re.escape(u)}(?![\w>])", lambda m: self._marcador("USUARIO", m.group(0)), t, flags=re.I)
        t = _CNPJ.sub(lambda m: self._marcador("CNPJ", m.group(0)), t)
        t = _CPF.sub(lambda m: self._marcador("CPF", m.group(0)), t)
        t = _CARTAO.sub(lambda m: self._marcador("CARTAO", m.group(0)) if _luhn(re.sub(r"\D", "", m.group(0))) else m.group(0), t)
        t = _TELEFONE.sub(lambda m: self._marcador("TELEFONE", m.group(0)) if len(re.sub(r"\D", "", m.group(0))) >= 10 or "-" in m.group(0) else m.group(0), t)
        t = _LONGO.sub(lambda m: self._marcador("NUMERO", m.group(0)), t)
        return t

    def restaurar(self, obj):
        """Troca os marcadores de volta, em todo texto de uma estrutura (dict/list/str). Só roda no computador local."""
        if isinstance(obj, str):
            for m, original in self.mapa.items():
                obj = obj.replace(m, original)
            return obj
        if isinstance(obj, list):
            return [self.restaurar(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.restaurar(v) for k, v in obj.items()}
        return obj

    @property
    def relatorio(self):
        """O que foi trocado, SEM os valores (para estado/depuração): {"EMAIL": 1, "USUARIO": 2}."""
        out = {}
        for m in self.mapa:
            tipo = m[1:].rsplit("_", 1)[0]
            out[tipo] = out.get(tipo, 0) + 1
        return out


def anonimizar(texto, usuarios=()):
    """(texto_sem_dados_pessoais, Anonimizador). Guarde o Anonimizador para restaurar() a resposta."""
    a = Anonimizador(usuarios)
    return a.aplicar(texto), a


# ---------------------------------------------------------------- portão do conteúdo de arquivos
def pode_enviar_conteudo(cfg_privacidade, autorizacao_explicita=False):
    """True só se a config diz «perguntar» E o usuário autorizou ESTE envio agora. Qualquer outra coisa = não.
    (Na Etapa 2 nenhum código chama isto para enviar: o protocolo não carrega conteúdo.)"""
    modo = (cfg_privacidade or {}).get("enviar_conteudo")
    return modo == "perguntar" and autorizacao_explicita is True
