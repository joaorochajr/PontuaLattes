import unittest
from unittest.mock import patch

import controller
from lattes_aeri import coletar_producao, extrair_cursos_livres, extrair_premiacoes
from test_lattes_api import CODIGO, response_json, respostas_aeri_vazias, respostas_exemplo


def producao(seq, grupo, tipo, ano="2024"):
	return {"seqProducao": seq, "subTipoproducao": grupo, "producaoNomeTipo": tipo, "anoProducao": ano}


def pagina(numero, itens, total, ultima):
	return response_json({"content": itens, "number": numero, "totalElements": total, "last": ultima})


class DetalhesAeriTests(unittest.TestCase):
	def test_cursos_e_premios_exigem_evidencia(self):
		cursos = """<formacao><FORMACAO-COMPLEMENTAR>
			<FORMACAO-COMPLEMENTAR-CURSO-DE-CURTA-DURACAO NOME-CURSO="A" STATUS-DO-CURSO="CONCLUIDO" ANO-DE-CONCLUSAO="2024" CARGA-HORARIA="40"/>
			<FORMACAO-COMPLEMENTAR-CURSO-DE-CURTA-DURACAO NOME-CURSO="B" STATUS-DO-CURSO="CONCLUIDO" ANO-DE-CONCLUSAO="2024" CARGA-HORARIA="30"/>
			<FORMACAO-COMPLEMENTAR-CURSO-DE-CURTA-DURACAO NOME-CURSO="C" STATUS-DO-CURSO="EM_ANDAMENTO" ANO-DE-CONCLUSAO="2024" CARGA-HORARIA="50"/>
		</FORMACAO-COMPLEMENTAR></formacao>"""
		self.assertEqual(extrair_cursos_livres(cursos), [2024])
		premios = """<PREMIOS-TITULOS>
			<PREMIO-TITULO ANO-DA-PREMIACAO="2024" NOME-DO-PREMIO-OU-TITULO="Melhor pôster"/>
			<PREMIO-TITULO ANO-DA-PREMIACAO="2024" NOME-DO-PREMIO-OU-TITULO="Título honorífico"/>
		</PREMIOS-TITULOS>"""
		self.assertEqual(extrair_premiacoes(premios), {"anos_premiacoes": [2024], "premiacoes_para_conferir": True})

	@patch("lattes_api.requests.Session")
	def test_usa_todas_as_paginas_e_separa_resumos_sem_duplicar(self, session):
		base = respostas_exemplo()
		painel = base[1].json()
		painel["producao"]["bibliografica"].append(
			{"name": "Resumos Publicados em Anais de Eventos", "valores": {"2024": 2}}
		)
		base[1] = response_json(painel)
		anais = "Trabalhos publicados em anais de congressos"
		itens = [
			producao(1, anais, "Resumo"),
			producao(2, anais, "Resumo expandido"),
			producao(3, anais, "Resumo expandido", ano="2020"),
			producao(4, "Textos em jornais de notícias/revistas", ""),
		]
		premios, _ = respostas_aeri_vazias()
		http = session.return_value.__enter__.return_value
		http.get.side_effect = base + [premios, pagina(0, itens[:2], 4, False), pagina(1, itens[2:], 4, True)]
		with patch.object(controller, "registrar_consulta"), patch.object(controller, "_registrar_barema_por_tipo"), patch.object(controller, "_ano_do_edital_ic", return_value=2026):
			r = controller.buscaLattes(CODIGO, "aeri", 2024)
		barema = r["barema_aeri"]["producao_cientifica"]["itens"]
		self.assertEqual(barema["Resumo publicado em anais"]["quantidade"], 1)
		self.assertEqual(barema["Resumo expandido publicado em anais"]["quantidade"], 1)
		self.assertEqual(barema["Texto em jornal/revista"]["quantidade"], 1)

	def test_paginacao_incompleta_nao_devolve_contagem_parcial(self):
		with patch("lattes_aeri.requests.Session") as session:
			http = session.return_value
			http.get.return_value = pagina(0, [], 101, False)
			with self.assertRaises(ValueError):
				coletar_producao(http, "https://example.com/cv")
