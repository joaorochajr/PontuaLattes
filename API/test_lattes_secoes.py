"""Regressões de eventos, projetos, coleta parcial e aplicação dos baremas."""

import unittest
from datetime import date
from unittest.mock import patch

import requests

import controller
from lattes_api import coletar_lattes
from lattes_secoes import extrair_projetos_extensao, normalizar_eventos
from test_lattes_api import CODIGO, response_json, respostas_aeri_vazias, respostas_exemplo


def projeto(seq, natureza="EXTENSAO", flag="SIM", inicio="2020", fim="", situacao="EM_ANDAMENTO", codigo=CODIGO):
	return f'''<PROJETO-DE-PESQUISA SEQUENCIA-PROJETO="{seq}" NATUREZA="{natureza}"
		NOME-DO-PROJETO="Projeto {seq}" ANO-INICIO="{inicio}" ANO-FIM="{fim}" SITUACAO="{situacao}">
		<INTEGRANTES-DO-PROJETO FLAG-RESPONSAVEL="{flag}" NRO-ID-CNPQ="{codigo}" NOME-COMPLETO="Pessoa de Teste"/>
		<FINANCIADOR-DO-PROJETO NATUREZA="BOLSA" NOME-INSTITUICAO="Financiador"/>
	</PROJETO-DE-PESQUISA>'''


def atuacoes(*projetos):
	return '<ATUACOES-PROFISSIONAIS><ATUACAO-PROFISSIONAL CODIGO-INSTITUICAO="1"><PARTICIPACAO-EM-PROJETO>' + ''.join(projetos) + '</PARTICIPACAO-EM-PROJETO></ATUACAO-PROFISSIONAL></ATUACOES-PROFISSIONAIS>'


def evento(seq, ano="2024", modalidade="Participação", tipo="Congresso"):
	return {"seqProducao": seq, "anoProducao": ano, "tipoEvento": modalidade,
		"tipoProducao": tipo, "nomeEvento": f"Evento {seq}"}


class EventosTests(unittest.TestCase):
	def test_nao_duplica_registro_mas_preserva_modalidades_distintas(self):
		participacao = evento(1)
		dados = normalizar_eventos([participacao, dict(participacao), evento(1, modalidade="Organização")])
		self.assertEqual(len(dados["eventos_participacao"]), 1)
		self.assertEqual(len(dados["eventos_organizacao"]), 1)

	def test_nao_inventa_ano_ou_funcao_pelo_titulo(self):
		e = evento(2, ano="", tipo="Outro")
		e["nomeEvento"] = "Mesa redonda de coordenadores"
		dados = normalizar_eventos([e, evento(3, modalidade="Categoria nova")])
		self.assertIsNone(dados["eventos_participacao"][0]["ano"])
		self.assertEqual(len(dados["eventos_nao_classificados"]), 1)

	def test_rejeita_resposta_invalida(self):
		for dados in ({}, [None], [{"tipoEvento": None}], "<html>erro</html>"):
			with self.subTest(dados=dados), self.assertRaises(ValueError):
				normalizar_eventos(dados)


class ProjetosTests(unittest.TestCase):
	def test_somente_extensao_identifica_papel_e_duracao(self):
		xml = atuacoes(projeto(1), projeto(2, flag="NAO", inicio="2024", fim="2026"), projeto(3, natureza="PESQUISA"))
		p = extrair_projetos_extensao(xml, CODIGO, "Pessoa de Teste", ano_atual=2026)
		self.assertEqual(len(p), 2)
		self.assertEqual((p[0]["papel"], p[0]["duracao_anos"]), ("Coordenador", 6))
		self.assertEqual((p[1]["papel"], p[1]["duracao_anos"]), ("Integrante", 2))

	def test_identificador_prevalece_sobre_homonimo(self):
		xml = atuacoes(projeto(1, codigo="9999999999999999"))
		self.assertIsNone(extrair_projetos_extensao(xml, CODIGO, "Pessoa de Teste")[0]["papel"])
		xml = atuacoes(projeto(1, codigo=""))
		self.assertEqual(extrair_projetos_extensao(xml, CODIGO, "pessoa de teste")[0]["papel"], "Coordenador")

	def test_periodo_incompleto_nao_vira_ate_dois_anos(self):
		for item in (projeto(1, inicio=""), projeto(1, inicio="2027"), projeto(1, situacao="CONCLUIDO"), projeto(1, fim="inválido")):
			with self.subTest(item=item):
				p = extrair_projetos_extensao(atuacoes(item), CODIGO, "Pessoa de Teste", ano_atual=2026)
				self.assertIsNone(p[0]["duracao_anos"])

	def test_projeto_duplicado_e_conflito(self):
		p = extrair_projetos_extensao(atuacoes(projeto(1), projeto(1)), CODIGO, "Pessoa de Teste", ano_atual=2026)
		self.assertEqual(len(p), 1)
		self.assertEqual(p[0]["papel"], "Coordenador")
		p = extrair_projetos_extensao(atuacoes(projeto(1), projeto(1, flag="NAO")), CODIGO, "Pessoa de Teste", ano_atual=2026)
		self.assertIsNone(p[0]["papel"])

	def test_resposta_html_nao_vira_lista_vazia(self):
		with self.assertRaises(ValueError):
			extrair_projetos_extensao('<html>Indisponível</html>', CODIGO, "Pessoa de Teste")


class IntegracaoSecoesTests(unittest.TestCase):
	def setUp(self):
		self.session_patch = patch("lattes_api.requests.Session")
		self.session = self.session_patch.start().return_value.__enter__.return_value
		self.addCleanup(self.session_patch.stop)
		self.respostas = respostas_exemplo()

	def coletar(self, eventos=None, xml=None):
		if eventos is not None:
			self.respostas[3] = response_json(eventos)
		if xml is not None:
			self.respostas[4]._content = xml.encode("utf-8")
		self.session.get.side_effect = self.respostas + respostas_aeri_vazias()
		with patch.object(controller, "registrar_consulta", return_value=42), patch.object(controller, "_registrar_barema_por_tipo"), patch.object(controller, "_ano_do_edital_ic", return_value=2026):
			return controller.buscaLattes(CODIGO, "aeri", ano_ingresso=2024)

	def test_preenche_eventos_e_projetos_preservando_indicadores(self):
		eventos = [evento(1, "2020"), evento(2), evento(3, "2025", tipo="Oficina"), evento(4, ""),
			evento(5, str(date.today().year + 1)), evento(6, modalidade="Organização")]
		xml = atuacoes(projeto(1), projeto(2, flag="NAO", inicio="2024", fim="2026"))
		r = self.coletar(eventos, xml)
		aeri = r["barema_aeri"]
		self.assertEqual(aeri["participacoes_eventos"]["itens"][controller._AERI_ROT_PARTICIPACAO]["quantidade"], 1)
		self.assertEqual(aeri["participacoes_eventos"]["itens"][controller._AERI_ROT_OFICINA_PARTICIPANTE]["quantidade"], 1)
		self.assertEqual(aeri["producao_cientifica"]["itens"]["Artigo completo em periódico"]["quantidade"], 2)
		self.assertEqual(aeri["total_limitado"], 14.35)
		self.assertEqual(aeri["participacao_programas"]["itens"][controller._AERI_ROT_BOLSISTA]["quantidade"], 0)
		docente = r["barema_extensao_docente"]
		self.assertEqual(docente["atuacao_extensao"]["subtotal_limitado"], 3.5)
		self.assertTrue(docente["atuacao_extensao"]["preenchido_lattes"])
		self.assertEqual(r["barema_extensao_discente"]["participacao_eventos"]["itens"]["Participação em eventos"]["quantidade"], 4)
		self.assertEqual(r["barema_extensao_discente"]["participacao_eventos"]["itens"]["Coordenação de eventos técnico-científicos"]["quantidade"], 0)
		self.assertEqual(r["barema"], controller.calcularBarema(r))
		self.assertNotIn("ajuste_manual", docente)

	def test_falha_complementar_mantem_consulta_parcial_sem_rotular_zero_como_coletado(self):
		self.respostas[3] = requests.Timeout()
		self.respostas[4].status_code = 503
		r = self.coletar()
		self.assertTrue(r["success"])
		self.assertTrue(r["consulta_parcial"])
		self.assertEqual(r["dados_complementares"]["status"], {"eventos": "indisponivel", "projetos": "indisponivel"})
		self.assertNotIn("preenchido_lattes", r["barema_extensao_docente"]["atuacao_extensao"])
		self.assertNotIn("origem", r["barema_aeri"]["participacoes_eventos"]["itens"]["Participação em eventos"])
		self.assertIn("consulta está parcial", " ".join(r["barema_aeri"]["observacoes"]))

	def test_sem_dados_publicos_e_lista_publica_vazia_sao_distintos(self):
		self.respostas[3].status_code = 204
		r = self.coletar()
		self.assertEqual(r["dados_complementares"]["status"]["eventos"], "sem_dados_publicos")
		self.assertNotIn("preenchido_lattes", r["barema_extensao_discente"]["participacao_eventos"])
		self.respostas = respostas_exemplo()
		r = self.coletar([])
		self.assertFalse(r["consulta_parcial"])
		self.assertTrue(r["barema_extensao_discente"]["participacao_eventos"]["preenchido_lattes"])

	def test_dados_invalidos_de_uma_secao_nao_descartam_a_outra(self):
		r = self.coletar({"erro": "indisponível"}, atuacoes(projeto(1)))
		self.assertTrue(r["consulta_parcial"])
		self.assertEqual(r["dados_complementares"]["status"]["projetos"], "ok")
		self.assertEqual(r["barema_extensao_docente"]["atuacao_extensao"]["subtotal_limitado"], 3)

	def test_projeto_sem_periodo_nao_recebe_pontos_e_permite_ajuste_manual(self):
		r = self.coletar([], atuacoes(projeto(1, inicio="")))
		barema = r["barema_extensao_docente"]
		self.assertEqual(barema["atuacao_extensao"]["subtotal_limitado"], 0)
		self.assertIn("sem papel ou período", " ".join(barema["observacoes"]))
		rotulo = controller._EXTENSAO_ATUACAO_DOCENTE[0][0]
		manual = controller.aplicar_quantidades_manuais(barema, "extensao_docente", {"atuacao_extensao": {rotulo: 1}})
		self.assertEqual(manual["atuacao_extensao"]["subtotal_limitado"], 1.5)
		self.assertTrue(manual["ajuste_manual"])


if __name__ == "__main__":
	unittest.main()
