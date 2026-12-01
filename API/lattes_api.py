"""Coleta pública do Lattes atual, sem depender do HTML renderizado no navegador."""

import json
import re
import unicodedata
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests

from lattes_secoes import coletar_secoes
from lattes_aeri import coletar_detalhes_aeri


API_URL = "https://busca-cv-lattes-api.cnpq.br/busca-textual-api/v1/"
TIMEOUT = 15

# Mantém os nomes usados nos cálculos existentes. O grupo faz parte da chave:
# "Outras" tem significados diferentes em cada indicador do CNPq.
_GRUPOS = {
	"bibliografica": ("barraAnosProducoesBibliograficas", {
		"Artigos Completos Publicados em Periódicos": "valoresArtigosPublicadosPeriodicos",
		"Resumos Publicados em Periódicos": "valoresArtigosResumidosPublicadosPeriodicos",
		"Trabalhos Publicados em Anais de Evento": "valoresTrabalhosPublicadosEventos",
		"Resumos Publicados em Anais de Eventos": "valoresTrabalhosResumidosPublicadosEventos",
		"Livros": "valoresLivros",
		"Capítulos de Livros": "valoresCapitulos",
		"Outras": "valoresOutrasProducoesBibliograficas",
	}),
	"tecnica": ("barraAnosProducoesTecnicas", {
		"Apresentações de trabalho": "valoesApresentacoesDeTrabalhos",
		"Programa de Computador sem Registro": "valoesProgramasComputadorSemRegistro",
		"Produtos tecnológicos": "valoesProdutos",
		"Processos ou Técnica": "valoesProcessoOuTecnica",
		"Trabalhos técnicos": "valoesTrabalhosTecnicos",
		"Outras": "valoesOutrasProducoesTecnicas",
	}),
	"patentes": ("barraAnosPatentes", {
		"Patentes": "valoesPatentes",
		"Cultivar protegida": "valoesCultivarProtegida",
		"Outros": "valoesOutrasPatentesRegistros",
	}),
	"cultural": ("barraAnosProducoesCulturais", {
		"Artes Cênicas": "valoesArtesCenicas",
		"Artes Visuais": "valoesArtesVisuais",
		"Música": "valoesMusica",
		"Outras": "valoesOutrasProducoesCulturais",
	}),
	"orientacoes": ("barraAnosOrientacoes", {
		"Mestrado": "valoresMestrado",
		"Doutorado": "valoresDoutorado",
		"Supervisão de pós-doutorado": "valoresPosDoutorado",
		"Outras": "valoresOutrasOrientacoes",
	}),
}


def extrair_codigo_publico(entrada):
	entrada = str(entrada or "").strip()
	if re.fullmatch(r"\d{16}", entrada):
		return entrada
	parsed = urlparse(entrada if "://" in entrada else f"https://{entrada}")
	if parsed.scheme not in ("http", "https"):
		return None
	padrao = {
		"lattes.cnpq.br": r"/(\d{16})/?",
		"busca-cv-lattes.cnpq.br": r"/curriculo/(\d{16})/?",
	}.get(parsed.hostname)
	match = re.fullmatch(padrao, parsed.path) if padrao else None
	return match.group(1) if match else None


def _normalizar_nome(nome):
	texto = unicodedata.normalize("NFKD", nome)
	return re.sub(r"[^a-z0-9]", "", texto.lower())


def normalizar_indicadores(painel):
	"""Converte contagens por ano para as séries já utilizadas pelos baremas."""
	producao = painel.get("producao") if isinstance(painel, dict) else None
	if not isinstance(producao, dict):
		raise ValueError("Indicadores do Lattes em formato inesperado.")
	variaveis = {}
	for grupo, (nome_anos, nomes) in _GRUPOS.items():
		series = producao.get(grupo)
		if not isinstance(series, list):
			raise ValueError(f"Grupo de indicadores ausente ou inválido: {grupo}.")
		mapa = {_normalizar_nome(nome): variavel for nome, variavel in nomes.items()}
		por_variavel = {}
		anos = set()
		for serie in series:
			if not isinstance(serie, dict) or not isinstance(serie.get("name"), str) or not isinstance(serie.get("valores"), dict):
				raise ValueError(f"Série do Lattes em formato inesperado: {grupo}.")
			valores = serie["valores"]
			for ano, valor in valores.items():
				if not re.fullmatch(r"(?:19|20)\d{2}", ano) or type(valor) is not int or valor < 0:
					raise ValueError(f"Contagem anual inválida no indicador {serie['name']}.")
			variavel = mapa.get(_normalizar_nome(serie["name"]))
			if not variavel:
				if any(valores.values()):
					raise ValueError(f"Indicador do Lattes ainda não reconhecido: {grupo}/{serie['name']}.")
				continue
			if variavel in por_variavel:
				raise ValueError(f"Indicador duplicado: {grupo}/{serie['name']}.")
			por_variavel[variavel] = valores
			anos.update(int(ano) for ano in valores)
		# Preenche os anos intermediários, mantendo cada valor na posição correta.
		anos = [str(ano) for ano in range(min(anos), max(anos) + 1)] if anos else []
		variaveis[nome_anos] = anos
		for variavel, valores in por_variavel.items():
			variaveis[variavel] = [valores.get(ano, 0) for ano in anos]
	return variaveis


def extrair_titulacao(xml):
	root = ElementTree.fromstring(xml)
	if root.tag not in ("formacao", "FORMACAO-ACADEMICA-TITULACAO", "root"):
		raise ValueError("Seção de formação acadêmica em formato inesperado.")
	formacao = root if root.tag == "FORMACAO-ACADEMICA-TITULACAO" else root.find(".//FORMACAO-ACADEMICA-TITULACAO")
	if formacao is not None:
		for tag, nivel in (("DOUTORADO", "Doutorado"), ("MESTRADO", "Mestrado"), ("MESTRADO-PROFISSIONALIZANTE", "Mestrado"), ("ESPECIALIZACAO", "Especialização")):
			if any(item.get("STATUS-DO-CURSO") == "CONCLUIDO" for item in formacao.findall(tag)):
				return nivel
	return "Não identificado"


def coletar_lattes(entrada, *, detalhar_aeri=False):
	code = extrair_codigo_publico(entrada)
	resultado = {
		"success": False, "url": str(entrada or "").strip(), "code": code,
		"nome": None, "preview_html": None, "index_html": None,
	}
	if not code:
		resultado["message"] = "Informe o código Lattes de 16 dígitos ou o link público do currículo."
		return resultado
	resultado["url"] = f"https://lattes.cnpq.br/{code}"
	etapa = "a identificação do currículo"
	try:
		with requests.Session() as sessao:
			response = sessao.get(f"{API_URL}busca-curriculo/cv/{code}/estrutura", timeout=TIMEOUT)
			response.raise_for_status()
			doc = response.json()["cvdoc"]
			doc = json.loads(doc) if isinstance(doc, str) else doc
			if doc.get("NUMERO-IDENTIFICADOR") != code:
				raise ValueError("O CNPq retornou um currículo diferente do solicitado.")
			nome = doc["DADOS-GERAIS"]["NOME-COMPLETO"]
			if not isinstance(nome, str) or not nome.strip():
				raise ValueError("Nome do titular não encontrado no Lattes.")
			etapa = "os indicadores de produção"
			response = sessao.get(f"{API_URL}indicadores/painel", params={"idLattes": code}, timeout=TIMEOUT)
			response.raise_for_status()
			variaveis = normalizar_indicadores(response.json())
			etapa = "a formação acadêmica"
			response = sessao.get(f"{API_URL}busca-curriculo/cv/{code}/secao.xml", params={"secao": "formacao"}, timeout=TIMEOUT)
			response.raise_for_status()
			# 204 é a resposta do CNPq quando a seção não possui dados públicos.
			formacao_xml = None if response.status_code == 204 else response.content
			titulacao = extrair_titulacao(formacao_xml) if formacao_xml is not None else "Não identificado"
			complemento = coletar_secoes(sessao, API_URL, code, nome)
			avisos_aeri = []
			if detalhar_aeri:
				base_cv = f"{API_URL}busca-curriculo/cv/{code}"
				detalhes, avisos_aeri = coletar_detalhes_aeri(sessao, base_cv, formacao_xml)
				complemento["aeri"] = detalhes
				complemento["avisos_aeri"] = avisos_aeri
		resultado.update(success=True, nome=nome.strip(), titulacao=titulacao,
			variaveis_js=variaveis, dados_complementares=complemento,
			consulta_parcial=bool(avisos_aeri) or any(status != "ok" for status in complemento["status"].values()),
			message="Coleta realizada com sucesso.")
	except requests.RequestException:
		resultado["message"] = f"Não foi possível consultar {etapa} no CNPq. Tente novamente em instantes."
	except (ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError):
		resultado["message"] = f"O CNPq retornou dados inválidos ao consultar {etapa}. Não foi possível calcular a pontuação."
	return resultado
