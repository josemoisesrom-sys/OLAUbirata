"""Inicialização do server.py com as bibliotecas pesadas SUBSTITUÍDAS por stubs (fastapi, torch, llama_cpp, sentence_transformers
não existem no ambiente de testes). Prova a ligação (migração antes de carregar a biblioteca, caminhos novos); NÃO prova a API HTTP nem o modelo."""
import json
import os
import pickle
import subprocess
import sys
import textwrap
import unittest

import numpy as np

from tests.base import RAIZ, CasoTemp

SCRIPT = textwrap.dedent('''
    import sys, types, json
    def mod(nome, **attrs):
        m = types.ModuleType(nome); m.__dict__.update(attrs); sys.modules[nome] = m; return m
    class _App:
        def __getattr__(self, n):
            return lambda *a, **k: (lambda f: f)
        def add_middleware(self, *a, **k): pass
    class UploadFile: pass
    mod("fastapi", FastAPI=lambda: _App(), File=lambda *a, **k: None, Form=lambda *a, **k: None, UploadFile=UploadFile)
    mod("fastapi.middleware"); mod("fastapi.middleware.cors", CORSMiddleware=object)
    mod("fastapi.responses", FileResponse=object, JSONResponse=object, StreamingResponse=object)
    mod("llama_cpp", Llama=lambda **k: object()); mod("pydantic", BaseModel=object)
    mod("sentence_transformers", SentenceTransformer=lambda *a, **k: object())
    nn = mod("torch.nn", Module=object); F = mod("torch.nn.functional")
    mod("torch", nn=nn, cuda=types.SimpleNamespace(is_available=lambda: False), no_grad=lambda: (lambda f: f))
    import organizador, sistema
    chamadas = []
    organizador.monitor_iniciar = lambda: chamadas.append("monitor")   # não iniciar vigias de verdade
    sistema.iniciar = lambda: chamadas.append("sistema")
    import server, armazenamento, acoes, minigpt
    print(json.dumps({"ARQ": server.ARQ, "trechos": [t["livro"] for t in server.trechos], "minigpt": minigpt.ARQ,
                      "quar": str(acoes.QUAR), "log": str(acoes.LOG), "monitor": organizador.ARQ_M, "chamadas": chamadas}))
''')


class InicializacaoDoServidor(CasoTemp):

    def iniciar(self, cwd, dados):
        r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(RAIZ)!r})\n" + SCRIPT], cwd=cwd, capture_output=True, text=True,
                           env={**os.environ, "OLAUBIRATA_DADOS": str(dados)})
        self.assertEqual(r.returncode, 0, r.stderr)
        *avisos, ultima = r.stdout.strip().splitlines()
        return json.loads(ultima), avisos

    def test_migra_antes_de_carregar_a_biblioteca_e_usa_os_caminhos_novos(self):
        antiga, dados = self.tmp / "onde_o_professor_abria", self.tmp / "AppData" / "OLAUbirata"
        antiga.mkdir()
        (antiga / "biblioteca.pkl").write_bytes(pickle.dumps([{"livro": "fisica.pdf", "pagina": 1, "texto": "lei de Ohm", "vec": np.zeros(3)}]))
        original = (antiga / "biblioteca.pkl").read_bytes()

        r, avisos = self.iniciar(antiga, dados)
        self.assertEqual(r["trechos"], ["fisica.pdf"])  # a biblioteca antiga foi encontrada no lugar novo
        self.assertEqual(r["ARQ"], str(dados / "biblioteca.pkl"))
        self.assertEqual((r["minigpt"], r["quar"], r["log"], r["monitor"]),
                         (str(dados / "minigpt.pt"), str(dados / "quarentena"), str(dados / "acoes.json"), str(dados / "monitor.json")))
        self.assertEqual(r["chamadas"], ["monitor", "sistema"])  # o resto da inicialização continua igual
        self.assertTrue(any("copiado" in a for a in avisos), avisos)
        self.assertEqual((antiga / "biblioteca.pkl").read_bytes(), original)  # original intacto

        # segunda abertura: nada a copiar, biblioteca continua lá
        r2, avisos2 = self.iniciar(antiga, dados)
        self.assertEqual(r2["trechos"], ["fisica.pdf"])
        self.assertFalse(any("copiado" in a for a in avisos2), avisos2)

    def test_primeira_vez_sem_nada_antigo_comeca_com_biblioteca_vazia(self):
        vazia, dados = self.tmp / "vazia", self.tmp / "AppData" / "OLAUbirata"
        vazia.mkdir()
        r, _ = self.iniciar(vazia, dados)
        self.assertEqual(r["trechos"], [])
        self.assertTrue((dados / "quarentena").is_dir())


if __name__ == "__main__":
    unittest.main()
