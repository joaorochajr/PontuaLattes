"""Dados públicos que exigem mais detalhe que os indicadores anuais do AERI."""

from collections import defaultdict
import re
from time import monotonic
from xml.etree import ElementTree

import requests

from lattes_secoes import _ano, _texto


def extrair_cursos_livres(formacao_xml):
	root = ElementTree.fromstring(formacao_xml)
	cursos = set()
	for curso in root.iter("FORMACAO-COMPLEMENTAR-CURSO-DE-CURTA-DURACAO"):
		ano = _ano(curso.get("ANO-DE-CONCLUSAO"))
		nome = _texto(curso.get("NOME-CURSO"))
		carga = (curso.get("CARGA-HORARIA") or "").strip().replace(",", ".")
		if (curso.get("STATUS-DO-CURSO") == "CONCLUIDO" and ano and nome
			and re.fullmatch(r"\d+(?:\.\d+)?", carga) and float(carga) > 30):
			cursos.add((ano, nome, _texto(curso.get("NOME-INSTITUICAO"))))
	return sorted(ano for ano, _, _ in cursos)


def extrair_premiacoes(xml):
	root = ElementTree.fromstring(xml)
	if root.tag.lower() != "premios-titulos":
		raise ValueError("Seção de prêmios e títulos inválida.")
	premios = set()
	para_conferir = False
	for item in root.iter("PREMIO-TITULO"):
		ano = _ano(item.get("ANO-DA-PREMIACAO"))
		titulo = _texto(item.get("NOME-DO-PREMIO-OU-TITULO"))
		# A seção também contém títulos honoríficos, que não equivalem a prêmios.
		if ano and re.search(r"\b(premio|premiacao|melhor|mencao honrosa|[123][ºo]? lugar)\b", titulo):
			premios.add((ano, titulo, _texto(item.get("NOME-DA-ENTIDADE-PROMOTORA"))))
		else:
			para_conferir = True
	return {"anos_premiacoes": sorted(ano for ano, _, _ in premios), "premiacoes_para_conferir": para_conferir}


def coletar_producao(sessao, base):
	"""Lê todas as páginas dentro do orçamento e só usa contagens completas."""
	prazo = monotonic() + 8
	pagina = 0
	total = None
	registros = []
	while True:
		restante = prazo - monotonic()
		if restante <= 0:
			raise ValueError("Coleta da produção detalhada incompleta.")
		resposta = sessao.get(f"{base}/producao/paginado", params={"page": pagina, "size": 100}, timeout=restante)
		resposta.raise_for_status()
		dados = resposta.json()
		if not isinstance(dados, dict) or dados.get("number") != pagina or not isinstance(dados.get("content"), list):
			raise ValueError("Página de produção inválida.")
		if total is None:
			total = dados.get("totalElements")
		if type(total) is not int or total < 0 or total != dados.get("totalElements"):
			raise ValueError("Total de produção inconsistente.")
		registros.extend(dados["content"])
		if dados.get("last") is True and len(registros) == total:
			return normalizar_producao(registros)
		if not dados["content"] or len(registros) >= total or dados.get("last") is not False:
			raise ValueError("Coleta da produção detalhada incompleta.")
		pagina += 1


def normalizar_producao(registros):
	anos = defaultdict(list)
	vistos = set()
	for item in registros:
		if not isinstance(item, dict):
			raise ValueError("Registro de produção inválido.")
		grupo = _texto(item.get("subTipoproducao"))
		tipo = _texto(item.get("producaoNomeTipo"))
		ano = _ano(item.get("anoProducao"))
		chave = (grupo, str(item["seqProducao"])) if item.get("seqProducao") is not None else (
			grupo, tipo, ano, _texto(item.get("tituloProducao")))
		if chave in vistos:
			continue
		vistos.add(chave)
		if grupo == "trabalhos publicados em anais de congressos":
			if tipo in ("resumo", "resumo expandido"):
				anos["resumos" if tipo == "resumo" else "resumos_expandidos"].append(ano)
		elif grupo == "textos em jornais de noticias/revistas":
			anos["textos_jornal"].append(ano)
		elif grupo == "apresentacoes de trabalho":
			anos["apresentacoes"].append(ano)
			if tipo in ("conferencia ou palestra", "conferencia", "palestra"):
				anos["palestras"].append(ano)
			elif tipo in ("comunicacao", "comunicacao oral", "poster", "painel"):
				anos["comunicacoes"].append(ano)
		elif grupo == "cursos de curta duracao ministrados" and re.match(
			r"^(oficina|mini[ -]?curso)\b", _texto(item.get("tituloProducao"))
		):
			anos["oficinas_ministradas"].append(ano)
	return dict(anos)


def coletar_detalhes_aeri(sessao, base, formacao_xml):
	dados = {}
	avisos = []
	if formacao_xml is not None:
		dados["cursos_livres"] = extrair_cursos_livres(formacao_xml)
	else:
		avisos.append("O Lattes não disponibilizou a seção pública de formação complementar.")
	try:
		resposta = sessao.get(f"{base}/secao.xml", params={"secao": "premios-titulos"}, timeout=4)
		resposta.raise_for_status()
		if resposta.status_code == 204:
			avisos.append("O Lattes não disponibilizou a seção pública de premiações.")
		else:
			dados.update(extrair_premiacoes(resposta.content))
	except (requests.RequestException, ElementTree.ParseError, ValueError):
		avisos.append("Não foi possível consultar as premiações do Lattes.")
	try:
		dados["producao_detalhada"] = coletar_producao(sessao, base)
	except (requests.RequestException, ValueError):
		avisos.append("A lista detalhada de produções está incompleta. Confira as categorias de produção no AERI.")
	return dados, avisos
