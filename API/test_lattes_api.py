"""Regressões da migração para o novo Lattes. Executar: python -m unittest discover -s API."""

import copy
import json
import unittest
from unittest.mock import MagicMock, patch

import requests

import controller
from lattes_api import coletar_lattes, extrair_codigo_publico, extrair_titulacao, normalizar_indicadores


CODIGO = "1234567890123456"


def painel_exemplo():
	return {"producao": {
		"bibliografica": [
			{"name": "Artigos Completos Publicados em Periódicos", "valores": {"2020": 9, "2024": 2}},
			{"name": "Livros", "valores": {"2020": 1}},
			{"name": "Capítulos de Livros", "valores": {"2025": 1}},
			{"name": "Outras", "valores": {"2024": 3}},
		],
		"tecnica": [
			{"name": "Apresentações de trabalho", "valores": {"2024": 4}},
			{"name": "Programa de Computador sem Registro", "valores": {"2024": 2}},
			{"name": "Outras", "valores": {"2024": 7}},
		],
		"patentes": [{"name": "Outros", "valores": {"2024": 1}}],
		"cultural": [{"name": "Outras", "valores": {"2024": 2}}],
		"orientacoes": [
			{"name": "Mestrado", "valores": {"2020": 10, "2024": 1}},
			{"name": "Outras", "valores": {"2024": 2}},
		],
	}}


def response_json(data, status=200):
	r = requests.Response()
	r.status_code = status
	r.encoding = "utf-8"
	r._content = json.dumps(data, ensure_ascii=False).encode("utf-8")
	return r


def respostas_exemplo():
	doc = {"NUMERO-IDENTIFICADOR": CODIGO, "DADOS-GERAIS": {"NOME-COMPLETO": "Pessoa de Teste"}}
	formacao = requests.Response()
	formacao.status_code = 200
	formacao._content = b'<formacao><FORMACAO-ACADEMICA-TITULACAO><DOUTORADO STATUS-DO-CURSO="CONCLUIDO"/></FORMACAO-ACADEMICA-TITULACAO></formacao>'
	atuacoes = requests.Response()
	atuacoes.status_code = 200
	atuacoes._content = b'<ATUACOES-PROFISSIONAIS/>'
	return [response_json({"cvdoc": json.dumps(doc)}), response_json(painel_exemplo()), formacao, response_json([]), atuacoes]


def respostas_aeri_vazias():
	premios = requests.Response()
	premios.status_code = 200
	premios._content = b"<PREMIOS-TITULOS/>"
	return [premios, response_json({"content": [], "number": 0, "totalElements": 0, "last": True})]


class EntradaTests(unittest.TestCase):
	def test_codigo_e_links_antigo_e_novo(self):
		for entrada in (CODIGO, f"https://lattes.cnpq.br/{CODIGO}", f"http://lattes.cnpq.br/{CODIGO}",
			f"lattes.cnpq.br/{CODIGO}/", f"https://busca-cv-lattes.cnpq.br/curriculo/{CODIGO}?idioma=pt#formacao"):
			with self.subTest(entrada=entrada):
				self.assertEqual(extrair_codigo_publico(entrada), CODIGO)

	def test_rejeita_entrada_invalida_sem_requisicao(self):
		with patch("lattes_api.requests.Session") as session:
			for entrada in ("", "123", "K1234567A1", f"https://falso-lattes.cnpq.br/{CODIGO}", f"https://example.com/{CODIGO}"):
				with self.subTest(entrada=entrada):
					self.assertFalse(coletar_lattes(entrada)["success"])
			session.assert_not_called()


class IndicadoresTests(unittest.TestCase):
	def test_anos_esparsos_sao_alinhados_e_outros_separados_por_grupo(self):
		v = normalizar_indicadores(painel_exemplo())
		self.assertEqual(v["barraAnosProducoesBibliograficas"], ["2020", "2021", "2022", "2023", "2024", "2025"])
		self.assertEqual(v["valoresArtigosPublicadosPeriodicos"], [9, 0, 0, 0, 2, 0])
		self.assertEqual(v["valoresCapitulos"], [0, 0, 0, 0, 0, 1])
		self.assertEqual(v["valoresOutrasProducoesBibliograficas"], [0, 0, 0, 0, 3, 0])
		self.assertEqual(v["valoesOutrasProducoesTecnicas"], [7])
		self.assertEqual(v["valoesOutrasPatentesRegistros"], [1])
		self.assertEqual(v["valoesOutrasProducoesCulturais"], [2])
		self.assertEqual(v["valoresOutrasOrientacoes"], [0, 0, 0, 0, 2])

	def test_aceita_curriculo_sem_producao(self):
		painel = {"producao": {grupo: [] for grupo in painel_exemplo()["producao"]}}
		v = normalizar_indicadores(painel)
		self.assertTrue(v)
		self.assertTrue(all(anos == [] for anos in v.values()))

	def test_rejeita_resposta_incompleta_ou_pagina_html(self):
		for painel in ({}, "<html>Indisponível</html>", {"producao": {}}, {"producao": {"bibliografica": []}}):
			with self.subTest(painel=painel), self.assertRaises(ValueError):
				normalizar_indicadores(painel)

	def test_indicador_novo_com_producao_nao_vira_zero(self):
		painel = painel_exemplo()
		painel["producao"]["bibliografica"].append({"name": "Nova categoria", "valores": {"2024": 2}})
		with self.assertRaises(ValueError):
			normalizar_indicadores(painel)

	def test_contagens_invalidas_e_series_duplicadas(self):
		for valores in ({"2024": -1}, {"2024": "2"}, {"ano": 2}, {"2024": True}):
			painel = painel_exemplo()
			painel["producao"]["bibliografica"][0]["valores"] = valores
			with self.subTest(valores=valores), self.assertRaises(ValueError):
				normalizar_indicadores(painel)
		painel = painel_exemplo()
		painel["producao"]["bibliografica"].append(copy.deepcopy(painel["producao"]["bibliografica"][0]))
		with self.assertRaises(ValueError):
			normalizar_indicadores(painel)


class TitulacaoTests(unittest.TestCase):
	def test_apenas_a_maior_formacao_concluida(self):
		xml = '<formacao><FORMACAO-ACADEMICA-TITULACAO><DOUTORADO STATUS-DO-CURSO="EM_ANDAMENTO"/><MESTRADO STATUS-DO-CURSO="CONCLUIDO" NOME-CURSO="Doutorado no título"/><ESPECIALIZACAO STATUS-DO-CURSO="CONCLUIDO"/></FORMACAO-ACADEMICA-TITULACAO></formacao>'
		self.assertEqual(extrair_titulacao(xml), "Mestrado")
		self.assertEqual(extrair_titulacao(xml.replace('STATUS-DO-CURSO="EM_ANDAMENTO"', 'STATUS-DO-CURSO="CONCLUIDO"')), "Doutorado")

	def test_mestrado_profissional_prevalece_sobre_especializacao(self):
		xml = '<formacao><FORMACAO-ACADEMICA-TITULACAO><ESPECIALIZACAO STATUS-DO-CURSO="CONCLUIDO"/><MESTRADO-PROFISSIONALIZANTE STATUS-DO-CURSO="CONCLUIDO"/></FORMACAO-ACADEMICA-TITULACAO></formacao>'
		self.assertEqual(extrair_titulacao(xml), "Mestrado")

	def test_sem_formacao_nao_inventa_titulacao(self):
		self.assertEqual(extrair_titulacao('<root/>'), "Não identificado")
		self.assertEqual(extrair_titulacao('<formacao><FORMACAO-ACADEMICA-TITULACAO><DOUTORADO STATUS-DO-CURSO="INCOMPLETO"/></FORMACAO-ACADEMICA-TITULACAO></formacao>'), "Não identificado")

	def test_pagina_de_erro_nao_e_formacao_valida(self):
		with self.assertRaises(ValueError):
			extrair_titulacao('<html><body>Indisponível</body></html>')


class ColetaTests(unittest.TestCase):
	def setUp(self):
		self.session_patch = patch("lattes_api.requests.Session")
		self.session = self.session_patch.start().return_value.__enter__.return_value
		self.addCleanup(self.session_patch.stop)
		self.session.get.side_effect = respostas_exemplo()

	def test_coleta_sem_html_e_com_identidade_validada(self):
		r = coletar_lattes(f"https://busca-cv-lattes.cnpq.br/curriculo/{CODIGO}")
		self.assertTrue(r["success"], r.get("message"))
		self.assertEqual(r["nome"], "Pessoa de Teste")
		self.assertEqual(r["code"], CODIGO)
		self.assertEqual(r["titulacao"], "Doutorado")
		self.assertIsNone(r["index_html"])
		self.assertEqual(self.session.get.call_count, 5)

	def test_nao_aceita_outro_titular(self):
		self.session.get.side_effect = [response_json({"cvdoc": {"NUMERO-IDENTIFICADOR": "0000000000000000"}})]
		self.assertFalse(coletar_lattes(CODIGO)["success"])
		self.assertEqual(self.session.get.call_count, 1)

	def test_falhas_de_rede_json_e_formacao_nao_geram_sucesso(self):
		for indice, resposta in ((0, requests.Timeout()), (0, response_json({}, 404)),
			(0, response_json("<html>erro</html>")), (1, response_json({})), (2, requests.Timeout())):
			respostas = respostas_exemplo()
			respostas[indice] = resposta
			self.session.get.side_effect = respostas
			with self.subTest(indice=indice, resposta=resposta):
				r = coletar_lattes(CODIGO)
				self.assertFalse(r["success"])
				self.assertNotIn("variaveis_js", r)

	def test_formacao_sem_dados_publicos(self):
		respostas = respostas_exemplo()
		respostas[2].status_code = 204
		respostas[2]._content = b""
		self.session.get.side_effect = respostas
		r = coletar_lattes(CODIGO)
		self.assertTrue(r["success"])
		self.assertEqual(r["titulacao"], "Não identificado")

	@patch.object(controller, "_ano_do_edital_ic", return_value=2026)
	@patch.object(controller, "_registrar_barema_por_tipo")
	@patch.object(controller, "registrar_consulta", return_value=42)
	def test_quatro_baremas_preservam_contagens_e_periodos(self, registro, barema, ano):
		self.session.get.side_effect = respostas_exemplo() + respostas_aeri_vazias()
		r = controller.buscaLattes(CODIGO, "aeri", ano_ingresso=2024)
		for chave in ("barema", "barema_aeri", "barema_extensao_docente", "barema_extensao_discente"):
			self.assertTrue(r[chave]["success"], chave)
		self.assertEqual(r["publicacoes"]["total_geral"], 16)
		self.assertEqual(r["barema"]["producao"]["itens"]["Artigo completo publicado em periódico"]["quantidade"], 2)
		self.assertEqual(r["barema"]["producao"]["itens"]["Livro"]["quantidade"], 0)
		self.assertEqual(r["barema"]["formacao_recursos_humanos"]["itens"]["Mestrado (orientador)"]["quantidade"], 1)
		self.assertEqual(r["barema_extensao_docente"]["titulacao"]["subtotal_limitado"], 4)
		q = controller._coletar_quantidades_extensao(r["variaveis_js"], "", "")
		self.assertEqual(q["programa_computador_sem_registro"], 2)
		self.assertEqual(q["programa_computador"], 3)
		self.assertEqual(q["livros"], 1)
		barema.assert_called_once_with("aeri", 42, r)

	@patch.object(controller, "_registrar_barema_por_tipo")
	@patch.object(controller, "registrar_consulta", return_value=42)
	def test_falha_nao_grava_barema_zerado(self, registro, barema):
		self.session.get.side_effect = requests.Timeout()
		r = controller.buscaLattes(CODIGO)
		self.assertFalse(r["success"])
		self.assertFalse(r["barema"]["success"])
		barema.assert_not_called()
		registro.assert_called_once()


if __name__ == "__main__":
	unittest.main()
