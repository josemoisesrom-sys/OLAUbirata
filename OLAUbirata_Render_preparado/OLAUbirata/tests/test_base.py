"""Testes de base (Etapa 0): fixam o comportamento ATUAL que precisa continuar valendo depois das mudanças.
Rodar:  python -m unittest discover -s tests -v
"""
import ast
import glob
import importlib
import os
import unittest
from pathlib import Path

from tests.base import RAIZ, CasoTemp

import acoes
import agente
import caminhos
import contexto
import interpretador
import navegacao
import orquestrador
import validacao


def tipos(frase):
    return [i.tipo for i in interpretador.interpretar(frase).intencoes]


class Interpretador(unittest.TestCase):

    def test_navegacao_basica(self):
        self.assertEqual(tipos("vá para Downloads"), ["navegar"])
        self.assertEqual(tipos("volte"), ["voltar"])
        self.assertEqual(tipos("suba uma pasta"), ["subir"])
        self.assertEqual(tipos("onde estou?"), ["onde_estou"])
        self.assertEqual(tipos("quanto pesa Documentos?"), ["tamanho"])

    def test_alvo_e_referencia(self):
        i = interpretador.interpretar("vá para Downloads").intencoes[0]
        self.assertEqual(i.alvo, "Downloads")
        i = interpretador.interpretar("liste os arquivos aqui").intencoes[0]
        self.assertEqual((i.referencia, i.filtro), ("atual", "arquivos"))

    def test_sequencia_de_pedidos(self):
        self.assertEqual(tipos("vá para Downloads e liste os arquivos"), ["navegar", "listar"])

    def test_arquivos_e_controle(self):
        self.assertEqual(tipos("organize minha pasta Downloads por tipo"), ["organizar"])
        self.assertEqual(tipos("mova os PDFs de Downloads para Documentos/PDFs"), ["mover"])
        self.assertEqual(tipos("sim"), ["confirmar"])
        self.assertEqual(tipos("cancela"), ["cancelar"])
        self.assertEqual(tipos("faça o mesmo em Documentos"), ["repetir"])

    def test_fora_do_assunto(self):
        self.assertEqual(tipos("qual a capital da França?"), ["desconhecida"])


class RegrasDoAgente(unittest.TestCase):

    def test_por_regras(self):
        p = agente.por_regras("ache os PDFs em Downloads que falam de orçamento")
        self.assertEqual((p["operacao"], p["pastas"], p["extensoes"]), ("buscar", ["Downloads"], ["pdf"]))
        p = agente.por_regras("crie as pastas Física e Química dentro de Documentos")
        self.assertEqual((p["operacao"], p["nomes_pastas"]), ("criar_pasta", ["Física", "Química"]))

    def test_normalizar_aceita_instrucao_valida(self):
        p = agente.normalizar({"operacao": "buscar", "pastas": ["Downloads"], "extensoes": ["pdf"]})
        self.assertEqual(p["operacao"], "buscar")
        self.assertEqual(p["extensoes"], ["pdf"])

    def test_normalizar_recusa_operacao_inventada(self):
        for ruim in ({"operacao": "formatar_disco"}, {"operacao": "rm -rf /"}, {}):
            with self.assertRaises(ValueError):
                agente.normalizar(ruim)

    def test_a_ia_nao_executa_nada_so_preenche_campos(self):
        self.assertTrue(set(agente.ESQUEMA_JSON["properties"]["operacao"]["enum"]) >= set(agente.OPERACOES))


class Caminhos(CasoTemp):

    def test_perfis_temporarios_conta_so_defaultuser(self):
        users = self.tmp / "Users"
        for n in ("Maria", "Public", "defaultuser0", "DefaultUser100000"):
            (users / n).mkdir(parents=True)
        (users / "defaultuser_arquivo").write_text("x")  # arquivo não conta
        original = caminhos.perfil
        caminhos.perfil = lambda: users / "Maria"
        try:
            self.assertEqual(caminhos.perfis_temporarios(), 2)
        finally:
            caminhos.perfil = original

    def test_perfis_temporarios_sem_pasta_devolve_zero(self):
        original = caminhos.perfil
        caminhos.perfil = lambda: self.tmp / "nao" / "existe" / "Maria"
        try:
            self.assertEqual(caminhos.perfis_temporarios(), 0)
        finally:
            caminhos.perfil = original

    def test_resolver_absoluto_com_espacos_e_inexistente(self):
        pasta = self.arquivos(self.tmp / "Meus Docs", ["a.txt"])
        r = caminhos.resolver(str(pasta))
        self.assertTrue(r.ok)
        self.assertEqual(r.origem, "absoluto")
        r = caminhos.resolver(str(self.tmp / "nada"))
        self.assertFalse(r.ok)
        self.assertEqual(r.codigo, "nao_existe")

    def test_resolver_ignora_acento_e_caixa_na_pasta_atual(self):
        (self.tmp / "Álgebra").mkdir()
        r = caminhos.resolver("algebra", atual=self.tmp)
        self.assertTrue(r.ok)
        self.assertEqual(r.caminho.name, "Álgebra")

    def test_validar_recusa_arquivo_quando_pede_pasta_e_caminho_relativo(self):
        arq = self.arquivos(self.tmp, ["a.txt"]) / "a.txt"
        self.assertEqual(caminhos.validar(arq).codigo, "nao_e_diretorio")
        self.assertEqual(caminhos.validar("relativo/x").codigo, "invalido")


class Validacao(CasoTemp):

    def setUp(self):
        super().setUp()
        self.pasta = self.arquivos(self.tmp / "Meus Docs", ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])
        self.r = navegacao.listar_entradas(str(self.pasta))

    def test_resultado_de_listagem_valido(self):
        self.assertEqual(validacao.validar_navegacao(self.r), [])

    def test_conta_errada_e_detectada(self):
        self.r["contagem"]["total"] += 1
        self.assertTrue(validacao.validar_navegacao(self.r))

    def test_narracao_com_numero_e_caminho_inventados_e_recusada(self):
        ok, _ = validacao.checar_narracao(f"Há 4 arquivos em {self.pasta}", self.r)
        self.assertTrue(ok)
        ok, problemas = validacao.checar_narracao("Há 99 arquivos em /outra/pasta", self.r)
        self.assertFalse(ok)
        self.assertEqual(len(problemas), 2)

    def test_plano_fora_da_pasta_e_detectado(self):
        calc = {"itens": [{"de": str(self.pasta / "a.pdf"), "para": "/fora/a.pdf"}]}
        self.assertTrue(validacao.plano_dentro_da_pasta(calc, str(self.pasta)))
        calc = {"itens": [{"de": str(self.pasta / "a.pdf"), "para": str(self.pasta / "Documentos" / "a.pdf")}]}
        self.assertEqual(validacao.plano_dentro_da_pasta(calc, str(self.pasta)), [])


class Acoes(CasoTemp):
    """Organizar, desfazer e proteções, com histórico e quarentena isolados numa pasta temporária."""

    def setUp(self):
        super().setUp()
        self._log, self._quar = acoes.LOG, acoes.QUAR
        acoes.LOG, acoes.QUAR = self.tmp / "dados" / "acoes.json", self.tmp / "dados" / "quarentena"
        acoes.LOG.parent.mkdir()
        self.addCleanup(lambda: (setattr(acoes, "LOG", self._log), setattr(acoes, "QUAR", self._quar)))
        self.pasta = self.arquivos(self.tmp / "Meus Docs", ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])

    def test_protecoes(self):
        self.assertIsNone(acoes.protegido_escrita(self.pasta))
        self.assertTrue(acoes.protegido_escrita("/etc/passwd"))
        self.assertTrue(acoes.protegido_escrita(acoes.BASE / "x.py"))  # o próprio assistente
        self.assertTrue(acoes.protegido_escrita("relativo"))

    def test_nomes_invalidos(self):
        for ruim in ("", "..", "a/b", "con", "nome.", "x" * 300):
            with self.assertRaises(ValueError):
                acoes.validar_nome(ruim)
        self.assertEqual(acoes.validar_nome("Relatório final"), "Relatório final")

    def test_organizar_e_desfazer(self):
        plano = acoes.planejar_organizacao(str(self.pasta), "categoria")
        self.assertEqual(len(plano["itens"]), 4)
        self.assertEqual(sorted(os.listdir(self.pasta)), ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])  # planejar não mexe em nada
        r = acoes.executar_lote(plano["itens"], plano["pastas_novas"], "organizei", "organizar")
        self.assertEqual((r["feitos"], r["falhas"]), (4, []))
        self.assertEqual(sorted(os.listdir(self.pasta)), ["Documentos", "Imagens"])
        h = acoes.historico()[0]
        self.assertTrue(h["pode_desfazer"])
        acoes.desfazer(h["id"])
        self.assertEqual(sorted(os.listdir(self.pasta)), ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])
        with self.assertRaises(ValueError):  # só desfaz uma vez
            acoes.desfazer(h["id"])

    def test_quarentena_e_restauracao(self):
        arq = self.pasta / "nota.txt"
        e = acoes.quarentenar(arq, "teste")
        self.assertFalse(arq.exists())
        self.assertTrue(Path(e["desfazer"]["guardado"]).is_file())
        acoes.desfazer(e["id"])
        self.assertTrue(arq.exists())


class Orquestrador(CasoTemp):
    """Conversa completa: nada é alterado sem o botão (confirmar=True)."""

    def setUp(self):
        super().setUp()
        self._log, self._quar = acoes.LOG, acoes.QUAR
        acoes.LOG, acoes.QUAR = self.tmp / "dados" / "acoes.json", self.tmp / "dados" / "quarentena"
        acoes.LOG.parent.mkdir()
        self.addCleanup(lambda: (setattr(acoes, "LOG", self._log), setattr(acoes, "QUAR", self._quar)))
        self.pasta = self.arquivos(self.tmp / "Meus Docs", ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])
        self.sid = f"teste-{id(self)}"
        self.addCleanup(contexto.limpar_tudo)

    def test_navegar_organizar_e_dizer_sim_nao_executa(self):
        r = orquestrador.processar(f"vá para {self.pasta}", self.sid)
        self.assertEqual((r["tipo"], r["ok"]), ("navegacao", True))
        self.assertEqual(r["contexto"]["pasta_atual"], str(self.pasta))
        r = orquestrador.processar("organize aqui por tipo", self.sid)
        self.assertEqual(r["tipo"], "previa")
        self.assertTrue(r["contexto"]["pendente"])
        r2 = orquestrador.processar("sim", self.sid)
        self.assertEqual(r2["tipo"], "info")
        self.assertEqual(sorted(os.listdir(self.pasta)), ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])
        with self.assertRaises(agente.FaltaConfirmacao):
            agente.executar_plano(r["plano_id"], False)
        self.assertEqual(sorted(os.listdir(self.pasta)), ["a.pdf", "b.pdf", "foto.jpg", "nota.txt"])
        res = agente.executar_plano(r["plano_id"], True)  # o botão
        self.assertEqual(res["feitos"], 4)
        with self.assertRaises(ValueError):  # duplo clique não repete
            agente.executar_plano(r["plano_id"], True)

    def test_pergunta_fora_do_assunto_vai_para_a_conversa(self):
        r = orquestrador.processar("Por que o computador está lento?", self.sid)
        self.assertEqual((r["tipo"], r.get("generico")), ("duvida", True))

    def test_pasta_inexistente_vira_mensagem_e_nao_excecao(self):
        r = orquestrador.processar(f"vá para {self.tmp / 'nao_existe'}", self.sid)
        self.assertEqual((r["tipo"], r["ok"]), ("navegacao", False))


class ReferenciasEntreModulos(unittest.TestCase):
    """Pega o tipo de bug que já aconteceu: chamar modulo.funcao() que não existe (o Python só reclama na hora do uso)."""

    # Problemas JÁ CONHECIDOS em ferramentas.py (módulo que nada importa hoje). Cada novo item reprova o teste.
    CONHECIDOS = {("ferramentas.py", "acoes.autorizadas"), ("ferramentas.py", "acoes.dentro_autorizadas"),
                  ("ferramentas.py", "acoes.autorizar_pasta"), ("ferramentas.py", "acoes._protegido_escrita_base")}

    def test_nenhuma_referencia_quebrada(self):
        projeto = {Path(f).stem for f in glob.glob(str(RAIZ / "*.py"))}
        achados = set()
        for arq in sorted(glob.glob(str(RAIZ / "*.py"))):
            arvore = ast.parse(Path(arq).read_text(encoding="utf-8"))
            apelidos = {(a.asname or a.name): a.name for n in ast.walk(arvore) if isinstance(n, ast.Import) for a in n.names if a.name in projeto}
            for n in ast.walk(arvore):
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in apelidos:
                    try:
                        mod = importlib.import_module(apelidos[n.value.id])
                    except Exception:
                        continue
                    if not hasattr(mod, n.attr):
                        achados.add((Path(arq).name, f"{apelidos[n.value.id]}.{n.attr}"))
        self.assertEqual(achados - self.CONHECIDOS, set())


if __name__ == "__main__":
    unittest.main()
