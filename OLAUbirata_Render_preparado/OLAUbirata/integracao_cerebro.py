"""Adapta o cérebro remoto ao contrato antigo de agente.interpretar().

O agente continua tentando as regras locais primeiro. Esta função só é chamada como
fallback e devolve apenas a instrução JSON já validada pelo protocolo remoto.
Nunca executa operações no computador.
"""
import json

import cerebro_cliente
import protocolo


def _pedido_das_mensagens(mensagens):
    for mensagem in reversed(mensagens or []):
        if isinstance(mensagem, dict) and mensagem.get("role") == "user":
            conteudo = mensagem.get("content")
            if isinstance(conteudo, str):
                texto = conteudo.strip()
                if texto.lower().startswith("pedido:"):
                    texto = texto.split(":", 1)[1].strip()
                return texto
    raise ValueError("não encontrei o pedido do usuário")


def llm_json(mensagens):
    """Retorna JSON no formato de agente.ESQUEMA_JSON ou levanta ValueError.

    O cliente remoto anonimiza o pedido, verifica autorização, autentica, valida a
    resposta e restaura marcadores localmente. O agente ainda chama normalizar().
    """
    pedido = _pedido_das_mensagens(mensagens)
    r = cerebro_cliente.interpretar(pedido)
    if not r.ok or not isinstance(r.resultado, dict):
        raise ValueError(r.detalhe or "cérebro remoto indisponível; usando regras locais")

    resultado = r.resultado
    if resultado.get("confianca", 0) < protocolo.CONFIANCA_MINIMA:
        raise ValueError("confiança baixa; usando regras locais")
    if resultado.get("intencao") not in protocolo.OPERACOES_ARQUIVOS:
        raise ValueError("o cérebro não identificou uma operação de arquivos")

    instrucao = resultado.get("instrucao")
    if not isinstance(instrucao, dict):
        raise ValueError("o cérebro não devolveu uma instrução válida")

    # Segunda validação independente antes de devolver ao agente.
    instrucao = protocolo.validar_instrucao(instrucao)
    return json.dumps(instrucao, ensure_ascii=False)
