"""Testes da Etapa 1: pasta de dados em %APPDATA%\\OLAUbirata, config.json e migração sem perda."""
import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.base import RAIZ, CasoTemp

import armazenamento


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class Isolado(CasoTemp):
    """Aponta armazenamento.PASTA e a pasta do programa para pastas temporárias e limpa as variáveis de ambiente do OLAUbirata."""

    def setUp(self):
        super().setUp()
        self.dados = self.tmp / "AppData" / "OLAUbirata"
        self.prog = self.tmp / "Programa"
        self.prog.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("OLAUBIRATA_")}
        for p in (mock.patch.object(armazenamento, "PASTA", self.dados), mock.patch.object(armazenamento, "pasta_programa", lambda: self.prog),
                  mock.patch.dict(os.environ, env, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def json(self, caminho, obj):
        caminho = Path(caminho)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return caminho


class LocalDosDados(unittest.TestCase):

    def test_windows_usa_appdata(self):
        env = {"APPDATA": r"C:\Users\Maria\AppData\Roaming"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(armazenamento._base(), Path(env["APPDATA"]) / "OLAUbirata")

    def test_variavel_de_ambiente_vence(self):
        with mock.patch.dict(os.environ, {"OLAUBIRATA_DADOS": "/x/y", "APPDATA": "/z"}, clear=True):
            self.assertEqual(armazenamento._base(), Path("/x/y"))

    def test_pasta_de_dados_nao_fica_dentro_do_programa(self):
        with mock.patch.dict(os.environ, {"APPDATA": "/appdata"}, clear=True):
            self.assertFalse(str(armazenamento._base()).startswith(str(armazenamento.pasta_programa())))

    def test_importar_nao_cria_nada(self):
        r = subprocess.run([sys.executable, "-c", "import armazenamento, acoes, organizador, os; print(os.path.exists(armazenamento.PASTA))"], cwd=RAIZ,
                           env={**os.environ, "OLAUBIRATA_DADOS": str(RAIZ / "nao_criar_isto")}, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "False", r.stderr)
        self.assertFalse((RAIZ / "nao_criar_isto").exists())


class Config(Isolado):

    def test_padroes_sem_nenhum_arquivo(self):
        cfg, avisos = armazenamento.ler_config()
        self.assertEqual(avisos, [])
        self.assertEqual(cfg["cerebro"]["url"], "")  # cérebro desligado: só regras locais
        self.assertEqual(cfg["privacidade"]["enviar_conteudo"], "perguntar")

    def test_precedencia_usuario_sobre_programa_e_vazio_nao_apaga(self):
        self.json(self.prog / "config.json", {"cerebro": {"url": "https://exemplo.hf.space", "token": "do-programa", "timeout_s": 45}})
        self.json(armazenamento.caminho("config.json"), {"cerebro": {"token": "do-professor", "url": ""}})
        c = armazenamento.config()["cerebro"]
        self.assertEqual((c["url"], c["token"], c["timeout_s"]), ("https://exemplo.hf.space", "do-professor", 45))

    def test_variaveis_de_ambiente_vencem_os_arquivos(self):
        self.json(self.prog / "config.json", {"cerebro": {"url": "https://a.hf.space", "token": "a"}})
        with mock.patch.dict(os.environ, {"OLAUBIRATA_CEREBRO_URL": "https://b.hf.space/", "OLAUBIRATA_TOKEN": "b"}):
            c = armazenamento.config()["cerebro"]
        self.assertEqual((c["url"], c["token"]), ("https://b.hf.space", "b"))

    def test_endereco_sem_https_e_recusado_mas_localhost_vale(self):
        self.json(armazenamento.caminho("config.json"), {"cerebro": {"url": "http://exemplo.com", "token": "t"}})
        cfg, avisos = armazenamento.ler_config()
        self.assertEqual(cfg["cerebro"]["url"], "")
        self.assertTrue(any("https" in a for a in avisos))
        self.json(armazenamento.caminho("config.json"), {"cerebro": {"url": "http://127.0.0.1:7860"}})
        self.assertEqual(armazenamento.config()["cerebro"]["url"], "http://127.0.0.1:7860")

    def test_valores_invalidos_voltam_ao_padrao_seguro(self):
        self.json(armazenamento.caminho("config.json"), {"cerebro": {"timeout_s": True, "tentativas": 2.5}, "privacidade": {"enviar_conteudo": "sempre"}})
        cfg, avisos = armazenamento.ler_config()
        self.assertEqual((cfg["cerebro"]["timeout_s"], cfg["cerebro"]["tentativas"]), (30, 2))
        self.assertEqual(cfg["privacidade"]["enviar_conteudo"], "nunca")  # na dúvida, nada vai à nuvem
        self.assertEqual(len(avisos), 3)

    def test_arquivo_corrompido_nao_derruba_nem_e_alterado(self):
        arq = armazenamento.caminho("config.json")
        arq.parent.mkdir(parents=True)
        arq.write_text("{ isto nao e json", encoding="utf-8")
        antes = arq.read_bytes()
        cfg, avisos = armazenamento.ler_config()
        self.assertTrue(avisos)
        self.assertEqual(cfg["cerebro"]["url"], "")
        self.assertEqual(arq.read_bytes(), antes)

    def test_salvar_junta_com_o_que_ja_existe(self):
        self.json(armazenamento.caminho("config.json"), {"cerebro": {"token": "t1"}, "extra": {"a": 1}})
        armazenamento.salvar_config({"cerebro": {"url": "https://x.hf.space"}})
        obj = json.loads(armazenamento.caminho("config.json").read_text(encoding="utf-8"))
        self.assertEqual(obj["cerebro"], {"token": "t1", "url": "https://x.hf.space"})
        self.assertEqual(obj["extra"], {"a": 1})

    def test_salvar_recusa_valor_invalido_e_arquivo_corrompido(self):
        with self.assertRaises(ValueError):
            armazenamento.salvar_config({"privacidade": {"enviar_conteudo": "sempre"}})
        self.assertFalse(armazenamento.caminho("config.json").exists())
        arq = armazenamento.caminho("config.json")
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text("[1,2", encoding="utf-8")
        with self.assertRaises(ValueError):
            armazenamento.salvar_config({"cerebro": {"token": "x"}})
        self.assertEqual(arq.read_text(encoding="utf-8"), "[1,2")

    @unittest.skipUnless(os.name == "posix", "permissão de arquivo estilo Unix")
    def test_config_com_token_so_o_dono_le(self):
        armazenamento.salvar_config({"cerebro": {"token": "segredo"}})
        self.assertEqual(os.stat(armazenamento.caminho("config.json")).st_mode & 0o777, 0o600)

    def test_config_json_do_projeto_e_valido(self):
        obj = json.loads((RAIZ / "config.json").read_text(encoding="utf-8"))
        with mock.patch.object(armazenamento, "pasta_programa", lambda: RAIZ):
            cfg, avisos = armazenamento.ler_config()
        self.assertEqual(avisos, [])
        self.assertEqual(cfg["cerebro"]["url"], obj["cerebro"]["url"])


class Migracao(Isolado):

    def setUp(self):
        super().setUp()
        self.antigo = self.tmp / "versao_antiga"
        (self.antigo / "quarentena").mkdir(parents=True)
        self.alvo_usuario = self.tmp / "Usuario" / "Documentos"
        # dados como a versão anterior os deixava, ao lado do código
        (self.antigo / "biblioteca.pkl").write_bytes(b"\x80\x04livros-do-professor")
        (self.antigo / "minigpt.pt").write_bytes(b"pesos")
        (self.antigo / "monitor.json").write_text('["c:\\\\"]', encoding="utf-8")
        (self.antigo / "quarentena" / "20260101-a.quarentena").write_bytes(b"arquivo isolado 1")
        (self.antigo / "quarentena" / "lote-0001.quarentena").write_bytes(b"arquivo isolado 2")
        q = self.antigo / "quarentena"
        self.log = [
            {"id": "1", "tipo": "quarentena", "texto": "Isolei a", "desfeito": False,
             "desfazer": {"tipo": "quarentena", "guardado": str(q / "20260101-a.quarentena"), "original": str(self.alvo_usuario / "a.exe")}},
            {"id": "2", "tipo": "duplicados", "texto": "lote", "desfeito": False,
             "desfazer": {"tipo": "quarentena_lote", "itens": [{"guardado": str(q / "lote-0001.quarentena"), "original": str(self.alvo_usuario / "b.pdf")}]}},
            {"id": "3", "tipo": "organizar", "texto": "mover", "desfeito": False,
             "desfazer": {"tipo": "mover_lote", "itens": [{"de": str(self.alvo_usuario / "x.pdf"), "para": str(self.alvo_usuario / "PDFs" / "x.pdf")}]}},
        ]
        self.json(self.antigo / "acoes.json", self.log)
        self.hashes = {p.name: sha(p) for p in self.antigo.rglob("*") if p.is_file()}

    def test_copia_tudo_e_preserva_os_originais(self):
        rel = armazenamento.preparar([self.antigo])
        self.assertEqual(rel["falhas"], [])
        for nome in ("biblioteca.pkl", "minigpt.pt", "monitor.json", "acoes.json"):
            self.assertTrue(armazenamento.caminho(nome).is_file(), nome)
        for n in ("20260101-a.quarentena", "lote-0001.quarentena"):
            self.assertEqual(sha(armazenamento.quarentena() / n), self.hashes[n])
        # originais intactos
        self.assertEqual({p.name: sha(p) for p in self.antigo.rglob("*") if p.is_file()}, self.hashes)
        # arquivos de conteúdo copiados idênticos
        for nome in ("biblioteca.pkl", "minigpt.pt", "monitor.json"):
            self.assertEqual(sha(armazenamento.caminho(nome)), self.hashes[nome])

    def test_historico_passa_a_apontar_para_a_quarentena_nova(self):
        rel = armazenamento.preparar([self.antigo])
        novo = json.loads(armazenamento.caminho("acoes.json").read_text(encoding="utf-8"))
        self.assertEqual(rel["caminhos_reescritos"], 2)
        self.assertEqual(novo[0]["desfazer"]["guardado"], str(armazenamento.quarentena() / "20260101-a.quarentena"))
        self.assertEqual(novo[1]["desfazer"]["itens"][0]["guardado"], str(armazenamento.quarentena() / "lote-0001.quarentena"))
        self.assertTrue(Path(novo[0]["desfazer"]["guardado"]).is_file())
        # caminhos do usuário e entradas sem quarentena ficam exatamente como estavam
        self.assertEqual(novo[0]["desfazer"]["original"], self.log[0]["desfazer"]["original"])
        self.assertEqual(novo[2], self.log[2])

    def test_idempotente(self):
        armazenamento.preparar([self.antigo])
        antes = {p.name: sha(p) for p in self.dados.rglob("*") if p.is_file()}
        rel = armazenamento.preparar([self.antigo])
        self.assertEqual(rel["copiados"], [])
        self.assertEqual({p.name: sha(p) for p in self.dados.rglob("*") if p.is_file()}, antes)

    def test_nunca_sobrescreve_o_que_ja_esta_na_pasta_de_dados(self):
        self.dados.mkdir(parents=True)
        (self.dados / "biblioteca.pkl").write_bytes(b"biblioteca nova do professor")
        rel = armazenamento.preparar([self.antigo])
        self.assertEqual((self.dados / "biblioteca.pkl").read_bytes(), b"biblioteca nova do professor")
        self.assertIn("biblioteca.pkl", rel["preservados"])
        self.assertNotIn("biblioteca.pkl", rel["copiados"])
        self.assertEqual(sha(self.antigo / "biblioteca.pkl"), self.hashes["biblioteca.pkl"])

    def test_cada_item_migra_uma_vez_so(self):
        armazenamento.preparar([self.antigo])
        armazenamento.caminho("biblioteca.pkl").unlink()  # o professor removeu de propósito
        (armazenamento.quarentena() / "20260101-a.quarentena").unlink()  # ou restaurou o arquivo da quarentena
        armazenamento.preparar([self.antigo])
        self.assertFalse(armazenamento.caminho("biblioteca.pkl").exists())
        self.assertFalse((armazenamento.quarentena() / "20260101-a.quarentena").exists())

    def test_duas_origens_vence_a_mais_nova_e_a_outra_e_listada(self):
        outra = self.tmp / "pasta_onde_abriu"
        outra.mkdir()
        (outra / "biblioteca.pkl").write_bytes(b"mais nova")
        os.utime(outra / "biblioteca.pkl", (4_000_000_000, 4_000_000_000))
        rel = armazenamento.preparar([self.antigo, outra])
        self.assertEqual(armazenamento.caminho("biblioteca.pkl").read_bytes(), b"mais nova")
        self.assertIn(str(self.antigo / "biblioteca.pkl"), rel["outras_copias"])
        self.assertEqual((self.antigo / "biblioteca.pkl").read_bytes(), b"\x80\x04livros-do-professor")

    def test_falha_de_copia_nao_derruba_e_tenta_de_novo_depois(self):
        real = armazenamento._copiar_arquivo

        def falha_uma(origem, destino):
            if origem.name == "minigpt.pt":
                raise OSError(28, "Sem espaço no disco")
            return real(origem, destino)

        with mock.patch.object(armazenamento, "_copiar_arquivo", falha_uma):
            rel = armazenamento.preparar([self.antigo])
        self.assertEqual([f["item"] for f in rel["falhas"]], ["minigpt.pt"])
        self.assertTrue(armazenamento.caminho("biblioteca.pkl").exists())
        self.assertFalse(armazenamento.caminho("minigpt.pt").exists())
        rel = armazenamento.preparar([self.antigo])  # espaço liberado
        self.assertEqual(rel["falhas"], [])
        self.assertEqual(armazenamento.caminho("minigpt.pt").read_bytes(), b"pesos")

    def test_historico_que_nao_e_json_e_copiado_igual(self):
        (self.antigo / "acoes.json").write_bytes(b"{ quebrado")
        armazenamento.preparar([self.antigo])
        self.assertEqual(armazenamento.caminho("acoes.json").read_bytes(), b"{ quebrado")

    def test_origem_dentro_ou_igual_ao_destino_e_ignorada(self):
        self.dados.mkdir(parents=True)
        (self.dados / "dentro").mkdir()
        rel = armazenamento.preparar([self.dados, self.dados / "dentro"])
        self.assertEqual(rel["origens"], [])

    def test_sem_nada_antigo_so_cria_a_pasta(self):
        vazio = self.tmp / "vazio"
        vazio.mkdir()
        rel = armazenamento.preparar([vazio])
        self.assertEqual((rel["copiados"], rel["falhas"]), ([], []))
        self.assertTrue(armazenamento.quarentena().is_dir())

    def test_sem_permissao_para_gravar_da_erro_claro(self):
        (self.tmp / "AppData").write_text("sou um arquivo, nao uma pasta")
        with self.assertRaises(RuntimeError) as c:
            armazenamento.preparar([])
        self.assertIn("pasta de dados", str(c.exception))

    def test_atualizar_o_programa_nao_apaga_os_dados(self):
        """Simula a atualização: a pasta do programa é trocada por inteiro; a pasta de dados fica."""
        import shutil
        armazenamento.preparar([self.antigo])
        (self.prog / "OLAUbirata.exe").write_bytes(b"v1")
        antes = {p.name: sha(p) for p in self.dados.rglob("*") if p.is_file()}
        shutil.rmtree(self.prog)
        self.prog.mkdir()
        (self.prog / "OLAUbirata.exe").write_bytes(b"v2")
        armazenamento.preparar([])
        self.assertEqual({p.name: sha(p) for p in self.dados.rglob("*") if p.is_file()}, antes)


class ReescritaDeCaminhosEstiloWindows(unittest.TestCase):
    """Simula as regras do Windows (barra invertida, maiúsculas e minúsculas iguais) sem precisar do Windows."""

    def setUp(self):
        import ntpath
        import types
        for p in (mock.patch.object(armazenamento, "_norm", lambda p: ntpath.normcase(str(p))),
                  mock.patch.object(armazenamento, "os", types.SimpleNamespace(sep="\\"))):
            p.start()
            self.addCleanup(p.stop)

    def test_prefixo_com_caixa_diferente_e_reescrito_e_irmaos_nao(self):
        antigo = "C:\\Programas\\OLAUbirata\\quarentena"
        novo = "C:\\Users\\Maria\\AppData\\Roaming\\OLAUbirata\\quarentena"
        log = [{"guardado": "c:\\programas\\olaubirata\\QUARENTENA\\e1.quarentena", "original": "C:\\Users\\Maria\\Documentos\\a.exe"},
               {"guardado": "C:\\Programas\\OLAUbirata\\quarentena2\\x"}]
        saida, n = armazenamento._reescrever(log, antigo, novo)
        self.assertEqual(n, 1)
        self.assertEqual(saida[0]["guardado"], novo + "\\e1.quarentena")
        self.assertEqual(saida[0]["original"], log[0]["original"])
        self.assertEqual(saida[1], log[1])


class IntegracaoComOsModulos(CasoTemp):
    """Num processo novo (os módulos calculam seus caminhos ao importar), com a pasta de dados apontando para uma pasta temporária."""

    def rodar(self, codigo, dados_dir):
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True,
                           env={**os.environ, "OLAUBIRATA_DADOS": str(dados_dir)})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_modulos_usam_a_pasta_de_dados(self):
        d = self.tmp / "dados"
        saida = self.rodar("import acoes, organizador, armazenamento\nprint(acoes.QUAR, acoes.LOG, organizador.ARQ_M, sep='|')", d)
        self.assertEqual(saida.split("|"), [str(d / "quarentena"), str(d / "acoes.json"), str(d / "monitor.json")])

    def test_pasta_de_dados_e_protegida_e_ignorada_nas_varreduras(self):
        d = self.tmp / "AppData" / "OLAUbirata"
        saida = self.rodar(f"import acoes, organizador, armazenamento\nprint(acoes.protegido_escrita({str(d / 'quarentena' / 'x')!r}))\n"
                           f"print('OLAUbirata' in organizador.IGNORAR, 'olaubirata' in acoes.PASTAS_IGNORADAS)", d)
        self.assertEqual(saida.splitlines(), ["é um arquivo do próprio assistente", "True True"])

    def test_desfazer_funciona_com_historico_migrado(self):
        """Ponta a ponta: arquivo isolado na versão antiga é restaurado pela versão nova, a partir da quarentena nova."""
        antigo, d, usuario = self.tmp / "antigo", self.tmp / "dados", self.tmp / "usuario"
        (antigo / "quarentena").mkdir(parents=True)
        (antigo / "quarentena" / "e1.quarentena").write_bytes(b"conteudo isolado")
        (antigo / "acoes.json").write_text(json.dumps([{"id": "e1", "tipo": "quarentena", "texto": "Isolei a.exe", "desfeito": False,
            "desfazer": {"tipo": "quarentena", "guardado": str(antigo / "quarentena" / "e1.quarentena"), "original": str(usuario / "a.exe")}}]), encoding="utf-8")
        saida = self.rodar(f"import armazenamento\narmazenamento.preparar([{str(antigo)!r}])\nimport acoes\nprint(acoes.desfazer('e1')['texto'])\n"
                           f"print(open({str(usuario / 'a.exe')!r}, 'rb').read())", d)
        self.assertEqual(saida.splitlines(), ["Desfeito: Isolei a.exe", "b'conteudo isolado'"])
        self.assertTrue((antigo / "quarentena" / "e1.quarentena").exists())  # a cópia antiga continua lá


if __name__ == "__main__":
    unittest.main()
