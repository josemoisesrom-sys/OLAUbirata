"""Memória contextual da conversa (por sessão).

Guarda ONDE a conversa está e O QUE aconteceu: pasta atual, último diretório consultado, histórico para "voltar",
última operação pedida, último resultado, itens citados e o plano que aguarda confirmação.

Contexto NÃO é autorização:
- aqui não existe campo nem método que "aprove" algo; `pendente` só diz QUAL plano espera confirmação;
- quem autoriza é exclusivamente agente.executar_plano(confirmar=True), acionado pelo botão da prévia;
- por isso "faça o mesmo nos Documentos" gera uma prévia nova e pede confirmação de novo.

Os caminhos ficam guardados já resolvidos (absolutos, texto). Nada de "Downloads" solto: se a pasta atual é
C:\\Users\\<usuario>\\Downloads, ela continua sendo essa mesmo que a conversa mude de assunto.
"""
import threading
import time
from dataclasses import dataclass, field

MAX_HISTORICO = 50
MAX_MENCIONADOS = 20
VALIDADE_SESSAO_S = 12 * 3600
MAX_SESSOES = 100
INTENCOES_NAVEGACAO = {"navegar", "voltar", "subir", "listar", "metadados", "tamanho", "ocultos", "onde_estou"}


@dataclass
class Sessao:
    id: str = "padrao"
    diretorio_atual: str | None = None
    ultimo_diretorio: str | None = None  # último diretório CONSULTADO (pode ser diferente da pasta atual: «quanto pesa Documentos?»)
    historico: list = field(default_factory=list)  # pastas anteriores, a mais recente por último
    ultima_operacao: dict | None = None  # qualquer pedido: {"intencao","operacao","params","quando"}
    ultima_acao: dict | None = None  # último pedido que NÃO é só navegar/consultar (base de «faça o mesmo»)
    ultimo_resultado: dict | None = None  # resumo estruturado do que as funções Python realmente devolveram
    mencionados: list = field(default_factory=list)  # arquivos/pastas citados, o mais recente primeiro
    pendentes: list = field(default_factory=list)  # planos aguardando confirmação (só a referência: NÃO autoriza nada)
    fila: list = field(default_factory=list)  # pedidos que vieram depois de uma alteração e ainda não foram preparados
    criado: float = field(default_factory=time.time)
    atualizado: float = field(default_factory=time.time)
    lock: object = field(default_factory=threading.RLock, repr=False, compare=False)

    # ---------------------------------------------------------- navegação
    def entrar(self, caminho):
        """A conversa passa a estar em `caminho`. A pasta de onde saiu vai para o histórico (para «voltar»)."""
        caminho = str(caminho)
        if self.diretorio_atual and self.diretorio_atual != caminho and (not self.historico or self.historico[-1] != self.diretorio_atual):
            self.historico.append(self.diretorio_atual)
            del self.historico[:-MAX_HISTORICO]
        self.diretorio_atual = self.ultimo_diretorio = caminho
        self.tocar()

    def consultar(self, caminho):
        """Olhou uma pasta sem entrar nela: muda só o «último consultado»."""
        self.ultimo_diretorio = str(caminho)
        self.tocar()

    def anterior(self, valida=None):
        """Pasta anterior (sem mudar nada). `valida(caminho)->bool` pula as que não existem mais."""
        return next((p for p in reversed(self.historico) if p != self.diretorio_atual and (valida is None or valida(p))), None)

    def voltar(self, valida=None):
        """Volta para a pasta anterior que ainda existe. Devolve (caminho|None, [pastas puladas porque sumiram])."""
        puladas = []
        while self.historico:
            p = self.historico.pop()
            if p == self.diretorio_atual:
                continue
            if valida is None or valida(p):
                self.diretorio_atual = self.ultimo_diretorio = p
                self.tocar()
                return p, puladas
            puladas.append(p)
        return None, puladas

    def esquecer_diretorio(self):
        """A pasta atual deixou de existir: a conversa fica sem pasta (e não finge que ainda está lá)."""
        self.diretorio_atual = None
        self.tocar()

    # ---------------------------------------------------------- operações e resultados
    def registrar(self, intencao, operacao, params, resultado=None):
        """Guarda o pedido e um RESUMO do que as funções devolveram (nunca texto escrito pelo LLM)."""
        reg = {"intencao": intencao, "operacao": operacao, "params": dict(params or {}), "quando": time.time()}
        self.ultima_operacao = reg
        if intencao not in INTENCOES_NAVEGACAO:
            self.ultima_acao = reg
        if resultado is not None:
            self.ultimo_resultado = {**resultado, "operacao": operacao, "quando": time.time()}
        self.tocar()

    def mencionar(self, *caminhos):
        for c in reversed([str(c) for c in caminhos if c]):
            if c in self.mencionados:
                self.mencionados.remove(c)
            self.mencionados.insert(0, c)
        del self.mencionados[MAX_MENCIONADOS:]
        self.tocar()

    # ---------------------------------------------------------- pendência (referência, não autorização)
    def adicionar_pendente(self, plano_id, operacao, resumo, diretorio, validade_s):
        """Anota que o plano `plano_id` aguarda confirmação. Isto NÃO o autoriza: só o botão «Confirmar e executar» (confirmar=True) autoriza."""
        self.pendentes.append({"plano_id": plano_id, "operacao": operacao, "resumo": resumo, "diretorio": str(diretorio) if diretorio else None,
                               "criado": time.time(), "expira": time.time() + validade_s, "autorizado": False})
        del self.pendentes[:-5]
        self.tocar()

    def pendentes_validos(self, existe=None):
        """Pendências que ainda valem: não expiradas e (se `existe` for dado) que o servidor ainda guarda
        (um plano executado ou cancelado pelo botão some sozinho daqui)."""
        agora = time.time()
        self.pendentes = [p for p in self.pendentes if p["expira"] > agora and (existe is None or existe(p["plano_id"]))]
        return list(self.pendentes)

    def remover_pendentes(self, ids):
        """Esquece estas pendências (o plano em si é cancelado por quem chama)."""
        self.pendentes = [p for p in self.pendentes if p["plano_id"] not in set(ids)]
        self.tocar()

    def limpar_pendentes(self):
        self.pendentes.clear()
        self.tocar()

    # ---------------------------------------------------------- utilidades
    def tocar(self):
        self.atualizado = time.time()

    def reset(self):
        self.__init__(id=self.id)

    def snapshot(self):
        """Visão serializável (para a API e para depuração)."""
        return {"sessao": self.id, "diretorio_atual": self.diretorio_atual, "ultimo_diretorio": self.ultimo_diretorio,
                "historico": list(self.historico), "ultima_operacao": self.ultima_operacao,
                "ultima_acao": self.ultima_acao, "ultimo_resultado": self.ultimo_resultado,
                "mencionados": list(self.mencionados), "pendentes": self.pendentes_validos(), "fila": list(self.fila)}

    def texto_para_llm(self):
        """Bloco de FATOS para o LLM (só o que as funções Python devolveram). Vazio se não houve nada."""
        l = []
        if self.diretorio_atual:
            l.append(f"Pasta atual da conversa: {self.diretorio_atual}")
        if self.ultima_operacao:
            l.append(f"Último pedido: {self.ultima_operacao['operacao']}")
        r = self.ultimo_resultado
        if r:
            l.append(f"Resultado real da última operação ({r.get('operacao')}): {r.get('resumo', '')}")
        for p in self.pendentes_validos():
            l.append(f"Aguardando confirmação do usuário (nada foi alterado ainda): {p['resumo']}")
        return "\n".join(l)


# ---------------------------------------------------------------- gerenciador de sessões
_sessoes, _trava = {}, threading.Lock()


def obter(sessao_id="padrao"):
    """A sessão (criada se não existir). Sessões paradas há muito tempo somem: o contexto perdido é tratado como «sem contexto»."""
    sid = (str(sessao_id or "padrao"))[:64]
    with _trava:
        agora = time.time()
        for k in [k for k, s in _sessoes.items() if agora - s.atualizado > VALIDADE_SESSAO_S]:
            del _sessoes[k]
        s = _sessoes.get(sid)
        if s is None:
            while len(_sessoes) >= MAX_SESSOES:
                del _sessoes[min(_sessoes, key=lambda k: _sessoes[k].atualizado)]
            s = _sessoes[sid] = Sessao(id=sid)
        return s


def limpar_tudo():
    with _trava:
        _sessoes.clear()
