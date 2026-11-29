"""Testes da Etapa 2: protocolo, cérebro e cliente HTTP real em localhost."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import agente
import cerebro
import cerebro_cliente
import integracao_cerebro
import protocolo as P


class BackendTeste:
    nome = "teste"
    modelo = "modelo-falso"

    def __init__(self, resultado=None):
        self.resultado = resultado or {
            "intencao": "organizar", "confianca": 0.95,
            "instrucao": {"operacao": "organizar", "pastas": ["Downloads"], "criterio": "categoria"}
        }
        self.mensagens = []

    def gerar(self, mensagens):
        self.mensagens.append(mensagens)
        return json.dumps(self.resultado, ensure_ascii=False)


class ServidorLocal:
    def __init__(self, servico):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, obj = servico.tratar("GET", self.path, dict(self.headers), b"", "127.0.0.1")
                self._responder(status, obj)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                corpo = self.rfile.read(n)
                status, obj = servico.tratar("POST", self.path, dict(self.headers), corpo, "127.0.0.1")
                self._responder(status, obj)

            def _responder(self, status, obj):
                obj = dict(obj)
                cab = obj.pop("_cabecalhos", {})
                dados = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(dados)))
                for k, v in cab.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(dados)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.http.server_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=2)


class Etapa2(unittest.TestCase):
    def test_operacoes_do_protocolo_coincidem_com_agente(self):
        self.assertEqual(set(P.OPERACOES_ARQUIVOS), set(agente.OPERACOES))

    def test_protocolo_recusa_conteudo_de_arquivo(self):
        req = P.montar_requisicao("organize Downloads")
        req["arquivo_pdf"] = "conteudo privado"
        with self.assertRaises(P.ErroProtocolo):
            P.validar_requisicao(req)

    def test_servico_recusa_token_ausente(self):
        s = cerebro.Servico(backend=BackendTeste(), tokens=["segredo-teste"])
        status, obj = s.tratar("GET", "/v1/saude", {}, b"", "127.0.0.1")
        self.assertEqual(status, 401)
        self.assertFalse(obj["ok"])

    def test_servico_autenticado_valida_saida(self):
        b = BackendTeste()
        s = cerebro.Servico(backend=b, tokens=["segredo-teste"])
        req = P.montar_requisicao("organize Downloads por tipo")
        status, obj = s.tratar("POST", "/v1/interpretar", {"X-Cerebro-Token": "segredo-teste"}, P.para_bytes(req), "127.0.0.1")
        self.assertEqual(status, 200)
        valido = P.validar_resposta(obj, req["id"])
        self.assertEqual(valido["resultado"]["instrucao"]["operacao"], "organizar")


    def test_healthz_publico_nao_expoe_detalhes(self):
        s = cerebro.Servico(backend=None, tokens=["segredo-teste"])
        status, obj = s.tratar("GET", "/healthz", {}, b"", "127.0.0.1")
        self.assertEqual(status, 200)
        self.assertEqual(obj, {"ok": True})

    def test_saude_autenticada_informa_backend_indisponivel(self):
        s = cerebro.Servico(backend=None, tokens=["segredo-teste"])
        status, obj = s.tratar("GET", "/v1/saude", {"X-Cerebro-Token": "segredo-teste"}, b"", "")
        self.assertEqual(status, 503)
        self.assertFalse(obj["ok"])

    def test_cliente_faz_ciclo_http_e_anonimiza_email(self):
        b = BackendTeste()
        s = cerebro.Servico(backend=b, tokens=["segredo-teste"])
        cfg = {"url": "", "token": "segredo-teste", "hf_token": "", "autorizado": True,
               "timeout_s": 5, "tentativas": 1}
        with ServidorLocal(s) as srv:
            cfg["url"] = srv.url
            r = cerebro_cliente.interpretar("organize Downloads; contato ana.exemplo@example.com", cfg=cfg, usuarios=[])
        self.assertTrue(r.ok, r.detalhe)
        self.assertEqual(r.resultado["instrucao"]["operacao"], "organizar")
        texto_enviado = json.dumps(b.mensagens, ensure_ascii=False)
        self.assertNotIn("ana.exemplo@example.com", texto_enviado)
        self.assertIn("<EMAIL_1>", texto_enviado)

    def test_cliente_nao_envia_sem_autorizacao(self):
        cfg = {"url": "https://example.invalid", "token": "abc", "hf_token": "", "autorizado": False,
               "timeout_s": 2, "tentativas": 1}
        with patch.object(cerebro_cliente, "_requisitar") as requisitar:
            r = cerebro_cliente.interpretar("organize Downloads", cfg=cfg, usuarios=[])
        self.assertFalse(r.ok)
        self.assertEqual(r.motivo, "sem_autorizacao")
        requisitar.assert_not_called()

    def test_space_tem_copias_iguais_do_protocolo_e_cerebro(self):
        from pathlib import Path
        raiz = Path(__file__).resolve().parents[1]
        self.assertEqual((raiz / "protocolo.py").read_bytes(), (raiz / "space" / "protocolo.py").read_bytes())
        self.assertEqual((raiz / "cerebro.py").read_bytes(), (raiz / "space" / "cerebro.py").read_bytes())

    def test_adaptador_devolve_instrucao_json_validavel(self):
        fake = cerebro_cliente.Resultado(ok=True, resultado={
            "intencao": "organizar", "confianca": 0.9,
            "instrucao": {"operacao": "organizar", "pastas": ["Downloads"], "criterio": "categoria"}
        })
        with patch.object(cerebro_cliente, "interpretar", return_value=fake):
            bruto = integracao_cerebro.llm_json([{"role": "user", "content": "Pedido: organize Downloads"}])
        self.assertEqual(json.loads(bruto)["operacao"], "organizar")
        self.assertEqual(agente.normalizar(json.loads(bruto))["pastas"], ["Downloads"])

    def test_adaptador_nao_aceita_confianca_baixa(self):
        fake = cerebro_cliente.Resultado(ok=True, resultado={"intencao": "organizar", "confianca": 0.1,
            "instrucao": {"operacao": "organizar", "pastas": ["Downloads"]}})
        with patch.object(cerebro_cliente, "interpretar", return_value=fake):
            with self.assertRaises(ValueError):
                integracao_cerebro.llm_json([{"role": "user", "content": "Pedido: organize Downloads"}])

    def test_adaptador_falha_sem_autorizacao_sem_tentar_executar(self):
        fake = cerebro_cliente.Resultado(ok=False, motivo="sem_autorizacao", detalhe="envio não autorizado")
        with patch.object(cerebro_cliente, "interpretar", return_value=fake):
            with self.assertRaises(ValueError):
                integracao_cerebro.llm_json([{"role": "user", "content": "Pedido: organize Downloads"}])


if __name__ == "__main__":
    unittest.main()
