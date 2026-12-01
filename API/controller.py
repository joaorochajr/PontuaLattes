import ast
import re
import time
import unicodedata
from datetime import date
from html import unescape

from database import (
	get_editais,
	registrar_barema,
	registrar_barema_aeri,
	registrar_barema_extensao_discente,
	registrar_barema_extensao_docente,
	registrar_consulta,
)
from service import coletar_lattes


# Armazena o conteúdo retornado
conteudo_lattes = None


def _is_request_error(value):
	return isinstance(value, str) and (
		"http" in value.lower()
		or "erro" in value.lower()
		or "failed" in value.lower()
		or "timed out" in value.lower()
	)


def _normalizar_pontuacao(valor):
	return round(valor, 2)


_JANELA_ANOS_IC = 5
_cache_ano_edital_ic = {"valor": None, "expira_em": 0.0}


def _ano_do_edital_ic():
	# O Edital IC conta "os ultimos cinco anos" a partir do ano do proprio
	# edital (edital 2026 -> producoes a partir de 2021). O ano vem do que foi
	# cadastrado na pagina de admin; consulta em cache curto para nao ir ao
	# banco varias vezes na mesma busca.
	agora = time.monotonic()
	if agora < _cache_ano_edital_ic["expira_em"]:
		return _cache_ano_edital_ic["valor"]

	ano = None
	try:
		edital = (get_editais() or {}).get("ic") or {}
		achado = re.search(r"(?<!\d)(20\d{2})(?!\d)", str(edital.get("ano") or ""))
		if achado:
			ano = int(achado.group(1))
	except Exception:
		ano = None

	_cache_ano_edital_ic["valor"] = ano
	_cache_ano_edital_ic["expira_em"] = agora + 60
	return ano


def _obter_ano_minimo_barema():
	# Sem edital cadastrado (ou ano invalido), mantem o comportamento antigo:
	# cinco anos para tras a partir do ano atual.
	ano_base = _ano_do_edital_ic() or date.today().year
	return ano_base - _JANELA_ANOS_IC


def _expandir_anos_ate_ano_vigente(anos):
	anos_validos = [int(ano) for ano in anos if str(ano).isdigit()]
	if not anos_validos:
		return anos

	ano_atual = date.today().year
	ultimo_ano = max(anos_validos)

	if ultimo_ano >= ano_atual:
		return anos

	anos_expandidos = list(anos)
	for ano in range(ultimo_ano + 1, ano_atual + 1):
		anos_expandidos.append(str(ano))

	return anos_expandidos


def _extrair_variaveis_js(html):
	variaveis = {}

	if not html:
		return variaveis

	for nome, conteudo in re.findall(r"var\s+([A-Za-z0-9_]+)\s*=\s*(\[.*?\]);", html, re.DOTALL):
		array_text = re.sub(r"\bnull\b", "None", conteudo)

		try:
			variaveis[nome] = ast.literal_eval(array_text)
		except (ValueError, SyntaxError):
			continue

	return variaveis


def _normalizar_serie(valores, tamanho):
	if valores in (None, [], [None], [[None]]):
		return [0] * tamanho

	if isinstance(valores, list) and len(valores) == 1 and isinstance(valores[0], list):
		valores = valores[0]

	serie = []
	for valor in valores:
		if valor is None:
			serie.append(0)
			continue

		try:
			serie.append(int(valor))
		except (TypeError, ValueError):
			serie.append(0)

	if len(serie) < tamanho:
		serie.extend([0] * (tamanho - len(serie)))

	return serie[:tamanho]


def _normalizar_anos(anos):
	if not anos:
		return []

	anchors = [
		(indice, int(ano))
		for indice, ano in enumerate(anos)
		if str(ano).isdigit()
	]

	if not anchors:
		return [str(ano).strip() for ano in anos]

	if len(anchors) == 1:
		base = anchors[0][1] - anchors[0][0]
		anos_normalizados = [str(base + indice) for indice in range(len(anos))]
		return _expandir_anos_ate_ano_vigente(anos_normalizados)

	sequencia_continua = all(
		indice_atual - indice_anterior == ano_atual - ano_anterior
		for (indice_anterior, ano_anterior), (indice_atual, ano_atual) in zip(anchors, anchors[1:])
	)

	if sequencia_continua:
		base = anchors[0][1] - anchors[0][0]
		anos_normalizados = [str(base + indice) for indice in range(len(anos))]
		return _expandir_anos_ate_ano_vigente(anos_normalizados)

	anos_normalizados = [str(ano).strip() for ano in anos]
	return _expandir_anos_ate_ano_vigente(anos_normalizados)


def _indices_validos_anos(anos, ano_minimo):
	anos = _normalizar_anos(anos)
	return [
		indice
		for indice, ano in enumerate(anos)
		if str(ano).isdigit() and int(ano) >= ano_minimo
	]


def extract_publications(index_html, variaveis_js=None):
	if variaveis_js is None:
		variaveis_js = _extrair_variaveis_js(index_html)
	if not variaveis_js:
		return {"anos": [], "series": [], "anos_ultimos_5_anos": [], "series_ultimos_5_anos": [], "total_geral": 0}

	years = _normalizar_anos(variaveis_js.get("barraAnosProducoesBibliograficas") or [])
	ano_minimo_periodo = _obter_ano_minimo_barema()
	labels = {
		"valoresArtigosPublicadosPeriodicos": "Artigos completos publicados em periódicos",
		"valoresArtigosResumidosPublicadosPeriodicos": "Resumos publicados em periódicos",
		"valoresTrabalhosPublicadosEventos": "Trabalhos publicados em anais de evento",
		"valoresTrabalhosResumidosPublicadosEventos": "Resumos publicados em anais de eventos",
		"valoresLivros": "Livros",
		"valoresCapitulos": "Capítulos de livros",
		"valoresOutrasProducoesBibliograficas": "Outras produções bibliográficas",
	}

	series = []
	for variable_name, label in labels.items():
		values = _normalizar_serie(variaveis_js.get(variable_name), len(years))
		total = sum(values)

		if total == 0:
			continue

		series.append({
			"nome": label,
			"valores": values,
			"por_ano": dict(zip(years, values)),
			"total": total,
		})

	years_last_five_years = [
		year
		for year in years
		if str(year).isdigit() and int(year) >= ano_minimo_periodo
	]
	start_index = len(years) - len(years_last_five_years)

	series_last_five_years = []
	for item in series:
		values_last_five_years = item["valores"][start_index:] if years_last_five_years else []
		total_last_five_years = sum(values_last_five_years)

		if total_last_five_years == 0:
			continue

		series_last_five_years.append({
			"nome": item["nome"],
			"valores": values_last_five_years,
			"por_ano": dict(zip(years_last_five_years, values_last_five_years)),
			"total": total_last_five_years,
		})

	return {
		"anos": years,
		"series": series,
		"anos_ultimos_5_anos": years_last_five_years,
		"series_ultimos_5_anos": series_last_five_years,
		"total_geral": sum(item["total"] for item in series),
	}


def _e_variavel_de_anos(nome_variavel):
	# As series de rotulos ("barraAnos...") nao sao producoes; se entrarem na
	# busca por padroes, os proprios anos acabam somados como pontuacao.
	return nome_variavel.lower().startswith("barraanos")


def _somar_series_por_ano(variaveis_js, nome_anos, padroes, ano_minimo=None):
	ano_minimo = _obter_ano_minimo_barema() if ano_minimo is None else ano_minimo
	anos_originais = variaveis_js.get(nome_anos) or []
	anos = _normalizar_anos(anos_originais)
	indices_validos = [
		indice
		for indice, ano in enumerate(anos)
		if str(ano).isdigit() and int(ano) >= ano_minimo
	]

	if not indices_validos:
		return 0

	variaveis_encontradas = set()
	for nome_variavel in variaveis_js:
		if _e_variavel_de_anos(nome_variavel):
			continue
		nome_variavel_lower = nome_variavel.lower()
		if any(all(token in nome_variavel_lower for token in padrao) for padrao in padroes):
			variaveis_encontradas.add(nome_variavel)

	total = 0
	for nome_variavel in variaveis_encontradas:
		serie = _normalizar_serie(variaveis_js.get(nome_variavel), len(anos))
		total += sum(serie[indice] for indice in indices_validos)

	return total


def _somar_variaveis_por_ano(variaveis_js, nome_anos, nomes_variaveis, ano_minimo=None):
	ano_minimo = _obter_ano_minimo_barema() if ano_minimo is None else ano_minimo
	anos_originais = variaveis_js.get(nome_anos) or []
	anos = _normalizar_anos(anos_originais)
	indices_validos = [
		indice
		for indice, ano in enumerate(anos)
		if str(ano).isdigit() and int(ano) >= ano_minimo
	]

	if not indices_validos:
		return 0

	total = 0
	for nome_variavel in nomes_variaveis:
		serie = _normalizar_serie(variaveis_js.get(nome_variavel), len(anos))
		total += sum(serie[indice] for indice in indices_validos)

	return total


def _calcular_titulacao(preview_html):
	texto = unescape(re.sub(r"<[^>]+>", " ", preview_html or ""))
	texto = re.sub(r"\s+", " ", texto).strip().lower()

	if re.search(r"\bdoutor(?:a|ado)?\b|\bph\.?d\b", texto):
		return "Doutorado", 12

	if re.search(r"\bmestrado\b|\bmestre\b|\bmestra\b", texto):
		return "Mestrado", 8

	return "Não identificado", 0


def _extrair_nome_pessoa(preview_html):
	if not preview_html:
		return None

	match = re.search(r"var\s+nome\s*=\s*'([^']+)'", preview_html, re.IGNORECASE)
	if match:
		return unescape(match.group(1)).strip()

	texto = unescape(re.sub(r"<[^>]+>", " ", preview_html))
	texto = re.sub(r"\s+", " ", texto).strip()
	return texto[:255] if texto else None


def _contar_itens_numerados_secao(html, titulo_secao):
	if not html:
		return 0

	padrao_inicio = re.compile(re.escape(titulo_secao), re.IGNORECASE)
	inicio = padrao_inicio.search(html)
	if not inicio:
		return 0

	resto = html[inicio.start():]
	proximo_titulo = re.search(r'<h[1-6][^>]*class="[^"]*title-wrapper[^"]*"[^>]*>', resto, re.IGNORECASE)
	if proximo_titulo and proximo_titulo.start() > 0:
		bloco = resto[:proximo_titulo.start()]
	else:
		bloco = resto

	marcadores = re.findall(r">\s*(\d+)\.\s*<", bloco)
	if not marcadores:
		texto_bloco = unescape(re.sub(r"<[^>]+>", " ", bloco))
		marcadores = re.findall(r"\b(\d+)\.", texto_bloco)

	if not marcadores:
		return 0

	sequencia = []
	vistos = set()
	for marcador in marcadores:
		if marcador not in vistos:
			vistos.add(marcador)
			sequencia.append(marcador)

	return len(sequencia)


def _contar_patentes(preview_html, index_html):
	quantidade_preview = _contar_itens_numerados_secao(preview_html, "Patentes e registros")
	if quantidade_preview:
		return quantidade_preview

	quantidade_index = _contar_itens_numerados_secao(index_html, "Patentes e registros")
	if quantidade_index:
		return quantidade_index

	return 0


def _detalhar_item(quantidade, peso, teto_pontos=None):
	pontos = quantidade * peso
	if teto_pontos is not None:
		pontos = min(pontos, teto_pontos)

	detalhe = {
		"quantidade": quantidade,
		"peso": peso,
		"pontos": _normalizar_pontuacao(pontos),
	}
	if teto_pontos is not None:
		detalhe["teto_pontos"] = teto_pontos
	return detalhe


def _obter_total_publicacoes_periodo(publicacoes, ano_minimo):
	series = publicacoes.get("series", []) if publicacoes else []
	totais = {}

	for item in series:
		por_ano = item.get("por_ano") or {}
		totais[item.get("nome")] = sum(
			int(valor)
			for ano, valor in por_ano.items()
			if str(ano).isdigit() and int(ano) >= ano_minimo
		)

	return totais


# Guarda o conteúdo da busca
def getConteudo(resultado):
	global conteudo_lattes
	conteudo_lattes = resultado
	return conteudo_lattes


def calcularBarema(resultado=None):
	dados_lattes = getConteudo(resultado) if resultado is not None else conteudo_lattes

	if not dados_lattes:
		return {
			"success": False,
			"message": "Nenhum conteúdo do Lattes foi carregado.",
		}

	if not dados_lattes.get("success"):
		return {
			"success": False,
			"message": "Não foi possível calcular o barema sem uma coleta válida.",
			"detalhe": dados_lattes.get("message"),
		}

	preview_html = dados_lattes.get("preview_html") or ""
	index_html = dados_lattes.get("index_html") or ""
	publicacoes = dados_lattes.get("publicacoes") or {}
	variaveis_js = dados_lattes.get("variaveis_js") or _extrair_variaveis_js(index_html)
	ano_minimo = _obter_ano_minimo_barema()
	publicacoes_periodo = _obter_total_publicacoes_periodo(publicacoes, ano_minimo)

	nivel_titulacao, pontos_titulacao = _calcular_titulacao(dados_lattes.get("titulacao") or preview_html)

	quantidade_patentes = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosPatentes",
		["valoesPatentes", "valoesOutrasPatentesRegistros", "valoesCultivarProtegida"],
	)
	if quantidade_patentes == 0:
		quantidade_patentes = _contar_patentes(preview_html, index_html)
	quantidade_producao_artistica = _somar_series_por_ano(
		variaveis_js,
		"barraAnosProducoesCulturais",
		[("artes",), ("music",), ("cultur",), ("artist",)],
	)
	quantidade_trabalho_tecnico = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosProducoesTecnicas",
		["valoesTrabalhosTecnicos"],
	)
	quantidade_apresentacao_trabalho = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosProducoesTecnicas",
		["valoesApresentacoesDeTrabalhos"],
	)
	quantidade_orientacao_doutorado = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosOrientacoes",
		["valoresDoutorado"],
	)
	quantidade_orientacao_mestrado = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosOrientacoes",
		["valoresMestrado"],
	)
	quantidade_orientacao_demais = _somar_variaveis_por_ano(
		variaveis_js,
		"barraAnosOrientacoes",
		["valoresOutrasOrientacoes"],
	)

	producao_itens = {
		"Artigo completo publicado em periódico": _detalhar_item(
			publicacoes_periodo.get("Artigos completos publicados em periódicos", 0),
			3,
		),
		"Livro": _detalhar_item(publicacoes_periodo.get("Livros", 0), 3),
		"Capítulo de livro": _detalhar_item(publicacoes_periodo.get("Capítulos de livros", 0), 2),
		"Resumo publicado em periódico": _detalhar_item(
			publicacoes_periodo.get("Resumos publicados em periódicos", 0),
			1.5,
		),
		"Resumo e trabalho publicado em Anais de evento": _detalhar_item(
			publicacoes_periodo.get("Trabalhos publicados em anais de evento", 0)
			+ publicacoes_periodo.get("Resumos publicados em anais de eventos", 0),
			1,
		),
		"Outras produções bibliográficas": _detalhar_item(
			publicacoes_periodo.get("Outras produções bibliográficas", 0),
			1,
		),
		"Patente": _detalhar_item(quantidade_patentes, 3),
		"Produção artística/cultural": _detalhar_item(quantidade_producao_artistica, 3),
		"Trabalho Técnico": _detalhar_item(quantidade_trabalho_tecnico, 1),
	}
	producao_bruta = _normalizar_pontuacao(sum(item["pontos"] for item in producao_itens.values()))
	producao_limitada = min(producao_bruta, 30)
	titulacao_limitada = min(pontos_titulacao, 12)

	formacao_itens = {
		"Doutorado (orientador)": _detalhar_item(quantidade_orientacao_doutorado, 1.5),
		"Mestrado (orientador)": _detalhar_item(quantidade_orientacao_mestrado, 1),
		"IC, IT, TCC, Especialização, PIBID, PIBEX, PET, Monitoria": _detalhar_item(
			quantidade_orientacao_demais,
			0.5,
		),
	}
	formacao_bruta = _normalizar_pontuacao(sum(item["pontos"] for item in formacao_itens.values()))
	formacao_limitada = min(formacao_bruta, 12)

	eventos_itens = {
		"Apresentação de trabalho": _detalhar_item(quantidade_apresentacao_trabalho, 0.5),
	}
	eventos_bruto = _normalizar_pontuacao(sum(item["pontos"] for item in eventos_itens.values()))
	eventos_limitado = min(eventos_bruto, 6)

	total_bruto = _normalizar_pontuacao(pontos_titulacao + producao_bruta + formacao_bruta + eventos_bruto)
	total_limitado = _normalizar_pontuacao(
		titulacao_limitada + producao_limitada + formacao_limitada + eventos_limitado
	)

	observacoes = []
	if pontos_titulacao == 0:
		observacoes.append("Titulação não identificada automaticamente.")
	if quantidade_patentes == 0:
		observacoes.append(f"Nenhuma patente identificada nos índices carregados a partir de {ano_minimo}.")
	if quantidade_orientacao_doutorado == 0 and quantidade_orientacao_mestrado == 0 and quantidade_orientacao_demais == 0:
		observacoes.append(f"Nenhuma orientação concluída foi encontrada nos índices carregados a partir de {ano_minimo}.")

	return {
		"success": True,
		"message": "Barema calculado com sucesso.",
		"titulacao": {
			"nivel_maximo": nivel_titulacao,
			"subtotal_bruto": _normalizar_pontuacao(pontos_titulacao),
			"subtotal_limitado": titulacao_limitada,
		},
		"producao": {
			"itens": producao_itens,
			"subtotal_bruto": producao_bruta,
			"subtotal_limitado": producao_limitada,
		},
		"formacao_recursos_humanos": {
			"itens": formacao_itens,
			"subtotal_bruto": formacao_bruta,
			"subtotal_limitado": formacao_limitada,
		},
		"participacao_eventos_comite": {
			"itens": eventos_itens,
			"subtotal_bruto": eventos_bruto,
			"subtotal_limitado": eventos_limitado,
		},
		"total_bruto": total_bruto,
		"total_limitado": total_limitado,
		"observacoes": observacoes,
	}


def calcularBaremaAERI(resultado=None, ano_ingresso=None):
	# Edital AERI (item 10.2): so pontua o que foi feito a partir do ingresso no
	# curso de graduacao atual. O ano e informado pelo avaliador; sem ele, o
	# curriculo e considerado por inteiro.
	ano_minimo = ano_ingresso if isinstance(ano_ingresso, int) and ano_ingresso > 0 else 0
	dados_lattes = getConteudo(resultado) if resultado is not None else conteudo_lattes

	if not dados_lattes:
		return {"success": False, "message": "Nenhum conteúdo do Lattes foi carregado."}

	if not dados_lattes.get("success"):
		return {
			"success": False,
			"message": "Não foi possível calcular o barema AERI sem uma coleta válida.",
			"detalhe": dados_lattes.get("message"),
		}

	index_html = dados_lattes.get("index_html") or ""
	variaveis_js = dados_lattes.get("variaveis_js") or _extrair_variaveis_js(index_html)

	quantidades = {
		"apresentacoes": _somar_variaveis_por_ano(
			variaveis_js, "barraAnosProducoesTecnicas",
			["valoesApresentacoesDeTrabalhos"],
			ano_minimo=ano_minimo,
		),
		"artigos_periodicos": _somar_variaveis_por_ano(
			variaveis_js, "barraAnosProducoesBibliograficas",
			["valoresArtigosPublicadosPeriodicos"],
			ano_minimo=ano_minimo,
		),
		"resumos_anais": _somar_variaveis_por_ano(
			variaveis_js, "barraAnosProducoesBibliograficas",
			["valoresTrabalhosResumidosPublicadosEventos"],
			ano_minimo=ano_minimo,
		),
		"trabalhos_anais": _somar_variaveis_por_ano(
			variaveis_js, "barraAnosProducoesBibliograficas",
			["valoresTrabalhosPublicadosEventos"],
			ano_minimo=ano_minimo,
		),
		"producao_artistica": _somar_series_por_ano(
			variaveis_js, "barraAnosProducoesCulturais",
			[("cultur",), ("artist",)],
			ano_minimo=ano_minimo,
		),
	}

	# As quatro secoes ficam editaveis: o grafico publico do CNPq nao traz
	# eventos por funcao, representacao estudantil nem bolsas, e tambem nao tem
	# serie para textos de jornal e resumos expandidos. Esses campos vem do PDF
	# do curriculo ou sao digitados pelo avaliador.
	participacoes = _montar_secao(_AERI_EVENTOS, quantidades, 10, editavel=True)
	producao = _montar_secao(_AERI_PRODUCAO, quantidades, 10, editavel=True)
	representacao = _montar_secao(_AERI_REPRESENTACAO, quantidades, 10, editavel=True)
	programas = _montar_secao(_AERI_PROGRAMAS, quantidades, 10, editavel=True)

	secoes = (participacoes, producao, representacao, programas)
	total_bruto = _normalizar_pontuacao(sum(secao["subtotal_bruto"] for secao in secoes))
	total_limitado = _normalizar_pontuacao(sum(secao["subtotal_limitado"] for secao in secoes))

	observacoes = [
		(
			f"Considerado o que foi produzido a partir de {ano_minimo} (ano de ingresso informado)."
			if ano_minimo
			else "Ano de ingresso não informado: foi considerado o currículo inteiro. O edital só pontua o que é posterior ao ingresso na graduação."
		),
		"Confira os valores coletados. Complete funções em eventos, representação estudantil, bolsas, estágios, cursos de idioma e outras atividades que o Lattes não permita identificar.",
	]

	return {
		"success": True,
		"message": "Barema AERI calculado com sucesso.",
		"participacoes_eventos": participacoes,
		"producao_cientifica": producao,
		"representacao_lideranca": representacao,
		"participacao_programas": programas,
		"total_bruto": total_bruto,
		"total_limitado": total_limitado,
		"observacoes": observacoes,
	}


# ---------------------------------------------------------------------------
# Barema PIBEX (Extensao) - Anexo II do Edital PIBEX 01/2026 - PROEX/UEFS
#
# A - Docente/Orientador  (total maximo 40): titulacao 4, atuacao na extensao 8,
#     indicadores de producao 18, formacao de recursos humanos 10.
# B - Discente/Candidato  (total maximo 20): atuacao na extensao 6,
#     indicadores de producao 5, participacao/organizacao de eventos 9.
#
# O edital nao define recorte temporal para estes baremas, portanto o curriculo
# e considerado por inteiro (ano_minimo = 0).
# ---------------------------------------------------------------------------

_ANOS_BIBLIOGRAFICAS = "barraAnosProducoesBibliograficas"
_ANOS_TECNICAS = "barraAnosProducoesTecnicas"
_ANOS_PATENTES = "barraAnosPatentes"
_ANOS_CULTURAIS = "barraAnosProducoesCulturais"
_ANOS_ORIENTACOES = "barraAnosOrientacoes"


def _resolver_variaveis(variaveis_js, nomes_exatos=(), padroes=()):
	# Resolve os nomes das series anuais do grafico do Lattes. Os nomes exatos
	# sao tentados primeiro; os padroes de tokens funcionam apenas como reserva,
	# o que evita somar a mesma serie mais de uma vez.
	mapa = {nome.lower(): nome for nome in variaveis_js}
	encontrados = []

	for nome in nomes_exatos:
		real = mapa.get(nome.lower())
		if real and real not in encontrados:
			encontrados.append(real)

	if encontrados:
		return encontrados

	for nome_lower, nome in mapa.items():
		if _e_variavel_de_anos(nome):
			continue
		if any(all(token in nome_lower for token in padrao) for padrao in padroes):
			if nome not in encontrados:
				encontrados.append(nome)

	return encontrados


def _somar_grupo(variaveis_js, nome_anos, nomes_exatos=(), padroes=(), ano_minimo=0):
	anos = _normalizar_anos(variaveis_js.get(nome_anos) or [])
	indices = [
		indice
		for indice, ano in enumerate(anos)
		if str(ano).isdigit() and int(ano) >= ano_minimo
	]

	if not indices:
		return 0

	total = 0
	for nome in _resolver_variaveis(variaveis_js, nomes_exatos, padroes):
		serie = _normalizar_serie(variaveis_js.get(nome), len(anos))
		total += sum(serie[indice] for indice in indices)

	return total


def _calcular_titulacao_extensao(preview_html):
	# Somente a maior titulacao, nao cumulativa: doutorado 4, mestrado 3,
	# especializacao 1.
	texto = unescape(re.sub(r"<[^>]+>", " ", preview_html or ""))
	texto = re.sub(r"\s+", " ", texto).strip().lower()

	if re.search(r"\bdoutor(?:a|ado)?\b|\bph\.?d\b", texto):
		return "Doutorado", 4

	if re.search(r"\bmestrado\b|\bmestre\b|\bmestra\b", texto):
		return "Mestrado", 3

	if re.search(r"\bespecializa(?:ção|cao)\b|\bespecialista\b", texto):
		return "Especialização", 1

	return "Não identificado", 0


def _coletar_quantidades_extensao(variaveis_js, preview_html, index_html):
	quantidades = {}

	quantidades["artigos_periodicos"] = _somar_grupo(
		variaveis_js, _ANOS_BIBLIOGRAFICAS, ("valoresArtigosPublicadosPeriodicos",)
	)
	quantidades["trabalhos_anais"] = _somar_grupo(
		variaveis_js, _ANOS_BIBLIOGRAFICAS, ("valoresTrabalhosPublicadosEventos",)
	)
	quantidades["resumos_anais"] = _somar_grupo(
		variaveis_js, _ANOS_BIBLIOGRAFICAS, ("valoresTrabalhosResumidosPublicadosEventos",)
	)
	quantidades["livros"] = _somar_grupo(
		variaveis_js, _ANOS_BIBLIOGRAFICAS, ("valoresLivros",)
	)
	quantidades["capitulos"] = _somar_grupo(
		variaveis_js, _ANOS_BIBLIOGRAFICAS, ("valoresCapitulos",)
	)

	quantidades["apresentacao_trabalho"] = _somar_grupo(
		variaveis_js,
		_ANOS_TECNICAS,
		("valoesApresentacoesDeTrabalhos", "valoresApresentacoesDeTrabalhos"),
		(("apresenta", "trabalho"),),
	)
	quantidades["programa_computador"] = _somar_grupo(
		variaveis_js,
		_ANOS_TECNICAS,
		(
			"valoesProgramasComputadorSemRegistro",
			"valoesProgramasComputador",
			"valoesProgramaComputador",
		),
		(("programa", "computador"),),
	)
	# O barema docente do PIBEX so pontua "Programa de Computador sem Registro";
	# o discente nao qualifica. Guarda a contagem sem registro a parte.
	quantidades["programa_computador_sem_registro"] = quantidades["programa_computador"]
	# Programa de computador COM registro (INPI) nao entra na producao tecnica:
	# o Lattes o lista em "Patentes e registros", e o grafico o agrupa em
	# "Outras patentes e registros" (junto de desenho industrial e topografia
	# de circuito, que o grafico nao separa).
	quantidades["programa_computador"] += _somar_grupo(
		variaveis_js,
		_ANOS_PATENTES,
		("valoesOutrasPatentesRegistros",),
	)
	quantidades["produtos"] = _somar_grupo(
		variaveis_js,
		_ANOS_TECNICAS,
		("valoesProdutos", "valoresProdutos"),
		(("produto",),),
	)
	quantidades["processos"] = _somar_grupo(
		variaveis_js,
		_ANOS_TECNICAS,
		("valoesProcessoOuTecnica", "valoesProcessosOuTecnicas", "valoesProcessos"),
		(("processo",),),
	)
	quantidades["trabalhos_tecnicos"] = _somar_grupo(
		variaveis_js,
		_ANOS_TECNICAS,
		("valoesTrabalhosTecnicos", "valoresTrabalhosTecnicos"),
		(("trabalhostecnicos",),),
	)

	quantidades["patentes"] = _somar_grupo(
		variaveis_js,
		_ANOS_PATENTES,
		("valoesPatentes", "valoresPatentes"),
		(("patente",),),
	)
	if not quantidades["patentes"]:
		quantidades["patentes"] = _contar_patentes(preview_html, index_html)

	quantidades["cultivar"] = _somar_grupo(
		variaveis_js,
		_ANOS_PATENTES,
		("valoesCultivarProtegida", "valoresCultivarProtegida"),
		(("cultivar",),),
	)

	quantidades["artes_cenicas"] = _somar_grupo(
		variaveis_js,
		_ANOS_CULTURAIS,
		("valoesArtesCenicas", "valoresArtesCenicas"),
		(("cenic",),),
	)
	quantidades["artes_visuais"] = _somar_grupo(
		variaveis_js,
		_ANOS_CULTURAIS,
		("valoesArtesVisuais", "valoresArtesVisuais"),
		(("visuai",), ("visual",)),
	)
	quantidades["musica"] = _somar_grupo(
		variaveis_js,
		_ANOS_CULTURAIS,
		("valoesMusica", "valoresMusica"),
		(("music",),),
	)

	# Sobra das producoes culturais que nao caiu em nenhuma das tres linhas
	# acima (por exemplo, "outras producoes artisticas").
	total_culturais = _somar_grupo(
		variaveis_js,
		_ANOS_CULTURAIS,
		(),
		(("artes",), ("music",), ("cultur",), ("artist",)),
	)
	quantidades["outras_culturais"] = max(
		0,
		total_culturais
		- quantidades["artes_cenicas"]
		- quantidades["artes_visuais"]
		- quantidades["musica"],
	)

	quantidades["orientacao_doutorado"] = _somar_grupo(
		variaveis_js, _ANOS_ORIENTACOES, ("valoresDoutorado",)
	)
	quantidades["orientacao_mestrado"] = _somar_grupo(
		variaveis_js, _ANOS_ORIENTACOES, ("valoresMestrado",)
	)
	quantidades["supervisao_pos_doutorado"] = _somar_grupo(
		variaveis_js,
		_ANOS_ORIENTACOES,
		("valoresPosDoutorado", "valoresSupervisaoPosDoutorado"),
		(("pos", "doutorado"),),
	)
	quantidades["orientacao_demais"] = _somar_grupo(
		variaveis_js,
		_ANOS_ORIENTACOES,
		("valoresOutrasOrientacoes",),
		(("outras", "orienta"),),
	)

	return quantidades


def _montar_secao(itens_config, quantidades, teto, editavel=False):
	# itens_config: sequencia de (rotulo, chave_ou_None, peso, teto_do_item).
	# Chave None significa criterio que os graficos publicos do Lattes nao
	# expoem: entra zerado e a secao e marcada como editavel, para o avaliador
	# digitar a quantidade na tela.
	itens = {}
	for rotulo, chave, peso, teto_item in itens_config:
		quantidade = quantidades.get(chave, 0) if chave else 0
		itens[rotulo] = _detalhar_item(quantidade, peso, teto_item)

	bruto = _normalizar_pontuacao(sum(item["pontos"] for item in itens.values()))

	secao = {
		"itens": itens,
		"subtotal_bruto": bruto,
		"subtotal_limitado": _normalizar_pontuacao(min(bruto, teto)),
		"teto": teto,
	}
	if editavel:
		secao["editavel"] = True
	return secao


_EXTENSAO_ATUACAO_DOCENTE = (
	("Coordenação de Programa/Projeto de Extensão (até dois anos)", None, 1.5, None),
	("Coordenação de Programa/Projeto de Extensão (acima de dois anos)", None, 3, None),
	("Integrante da equipe de Programa/Projeto (até dois anos)", None, 0.5, None),
	("Integrante da equipe de Programa/Projeto (acima de dois anos)", None, 1, None),
)

_EXTENSAO_PRODUCAO_DOCENTE = (
	("Artigos completos publicados em periódicos", "artigos_periodicos", 2, None),
	("Trabalhos publicados em anais de evento", "trabalhos_anais", 1, None),
	("Resumos publicados em anais de eventos", "resumos_anais", 0.5, None),
	("Livros organizados ou publicados", "livros", 2, None),
	("Capítulos de livro", "capitulos", 1.5, None),
	("Apresentação de trabalho", "apresentacao_trabalho", 1, None),
	("Programa de computador sem registro", "programa_computador_sem_registro", 0.5, None),
	("Produtos", "produtos", 1, None),
	("Processos ou técnica", "processos", 1, None),
	("Trabalhos técnicos", "trabalhos_tecnicos", 1, None),
	("Patente", "patentes", 1, None),
	("Cultivar protegida", "cultivar", 0.5, None),
	("Artes cênicas", "artes_cenicas", 1, None),
	("Artes visuais", "artes_visuais", 1, None),
	("Música", "musica", 1, None),
	("Outras produções culturais", "outras_culturais", 1, None),
)

_EXTENSAO_FORMACAO_DOCENTE = (
	("Doutorado (orientador)", "orientacao_doutorado", 2, None),
	("Mestrado (orientador)", "orientacao_mestrado", 1, None),
	("Supervisão de pós-doutorado", "supervisao_pos_doutorado", 1, None),
	(
		"Iniciação científica, especialização, TCC e demais orientações concluídas",
		"orientacao_demais",
		1,
		None,
	),
)

_EXTENSAO_ATUACAO_DISCENTE = (
	("Bolsista (acima de 12 meses)", None, 3, None),
	("Bolsista (até 12 meses)", None, 2, None),
	("Voluntário (acima de 12 meses)", None, 1, None),
	("Voluntário (até 12 meses)", None, 0.5, None),
)

_EXTENSAO_PRODUCAO_DISCENTE = (
	("Artigos completos publicados em periódicos", "artigos_periodicos", 2, None),
	("Trabalhos publicados em anais de evento", "trabalhos_anais", 1.5, None),
	("Resumos publicados em anais de eventos", "resumos_anais", 1.5, None),
	("Livros organizados ou publicados", "livros", 2, None),
	("Capítulos de livro", "capitulos", 2, None),
	("Apresentação de trabalho", "apresentacao_trabalho", 1, None),
	("Programa de computador", "programa_computador", 0.5, None),
	("Produtos", "produtos", 0.5, None),
	("Processos ou técnica", "processos", 0.5, None),
	("Trabalhos técnicos", "trabalhos_tecnicos", 0.5, None),
	("Patente", "patentes", 0.5, None),
	("Cultivar protegida", "cultivar", 0.5, None),
	("Artes cênicas", "artes_cenicas", 0.5, None),
	("Artes visuais", "artes_visuais", 0.5, None),
	("Música", "musica", 0.5, None),
	("Outras produções culturais", "outras_culturais", 0.5, None),
)

# No Anexo II-B a coluna e "PONTUACAO MAXIMA": cada linha tem teto proprio.
_EXTENSAO_EVENTOS_DISCENTE = (
	("Participação em eventos", None, 0.5, 5),
	("Coordenação de eventos técnico-científicos", None, 1, 2),
	("Ministrante de oficina/minicurso", None, 1, 2),
)

# Barema AERI - Anexo I do Edital de Mobilidade 03/2026, item 3 (Curriculum Lattes).
# Cada secao tem teto de 10 pontos. Itens com chave None nao existem nos
# graficos publicos do Lattes: entram zerados para o PDF ou o avaliador preencher.
_AERI_ROT_PARTICIPACAO = "Participação em eventos"
_AERI_ROT_OFICINA_PARTICIPANTE = "Participante de oficina/mini-curso"
_AERI_ROT_COMISSAO = "Membro de comissão organizadora"
_AERI_ROT_BOLSISTA = "Bolsista (por ano)"

_AERI_EVENTOS = (
	("Comunicação oral / Apresentação de pôster", "apresentacoes", 1, None),
	("Integrante de mesa-redonda, conferencista/palestrante", None, 1, None),
	("Coordenação de reuniões/eventos científicos", None, 1, None),
	("Coordenação de mesa/debatedor", None, 1, None),
	("Ministrante de oficina/mini-curso", None, 1, None),
	(_AERI_ROT_OFICINA_PARTICIPANTE, None, 0.25, None),
	(_AERI_ROT_COMISSAO, None, 0.5, None),
	("Monitor de evento", None, 0.25, None),
	(_AERI_ROT_PARTICIPACAO, None, 0.1, None),
	("Premiação (até 2 pontos)", None, 1, 2),
	("Participação em eventos da AERI", None, 0.5, None),
	("Curso livre (mais de 30h)", None, 1, None),
	("Cursos de idioma (por ano)", None, 1, None),
	("Outras atividades relevantes na área de formação (até 1 ponto)", None, 1, 1),
)

_AERI_PRODUCAO = (
	("Artigo completo em periódico", "artigos_periodicos", 5, None),
	("Texto em jornal/revista", None, 1, None),
	("Resumo publicado em anais", "resumos_anais", 0.5, None),
	("Resumo expandido publicado em anais", None, 1, None),
	("Trabalho completo em anais", "trabalhos_anais", 5, None),
	("Exposição / Apresentação artística", "producao_artistica", 5, None),
)

_AERI_REPRESENTACAO = (
	("Representação estudantil (por ano)", None, 1, None),
	("Cargo de liderança (por ano)", None, 1, None),
)

_AERI_PROGRAMAS = (
	(_AERI_ROT_BOLSISTA, None, 5, None),
	("Voluntário (por ano)", None, 5, None),
	("Estágio curricular não obrigatório (por ano)", None, 5, None),
)

_OBSERVACAO_PERIODO_EXTENSAO = (
	"O Edital PIBEX não define recorte temporal para o barema: foi considerado o currículo completo."
)


# ---------------------------------------------------------------------------
# Preenchimento a partir do PDF do curriculo
#
# As secoes de atuacao na extensao e de eventos nao existem na pagina publica
# de indicadores do CNPq. Quando o avaliador envia o PDF do curriculo, o
# lattes_pdf le esses dados e aqui eles sao traduzidos para as linhas exatas
# do barema, para a tela preencher os campos editaveis.
# ---------------------------------------------------------------------------

def _rotulo(config, indice):
	return config[indice][0]


def _sem_acento_minusculo(texto):
	base = unicodedata.normalize("NFKD", str(texto or ""))
	return "".join(c for c in base if not unicodedata.combining(c)).lower()


def _sugerir_aeri(dados_pdf, ano_ingresso):
	"""Traduz o PDF para as linhas do barema AERI. Se houver ano de ingresso,
	so entra o que for desse ano em diante."""
	ano_minimo = ano_ingresso if isinstance(ano_ingresso, int) and ano_ingresso > 0 else 0

	def lista(chave):
		return [item for item in (dados_pdf.get(chave) or []) if isinstance(item, dict)]

	def dentro_da_janela(ano):
		# Item sem ano legivel nao e descartado: nao ha como provar que e antigo.
		return not ano_minimo or ano is None or ano >= ano_minimo

	participacoes = lista("eventos_participacao")
	organizacoes = lista("eventos_organizacao")
	participacoes_validas = [e for e in participacoes if dentro_da_janela(e.get("ano"))]
	organizacoes_validas = [e for e in organizacoes if dentro_da_janela(e.get("ano"))]
	descartados = (len(participacoes) - len(participacoes_validas)) + (
		len(organizacoes) - len(organizacoes_validas)
	)

	oficinas = sum(
		1 for e in participacoes_validas if "oficina" in _sem_acento_minusculo(e.get("tipo"))
	)

	anos_com_bolsa = set()
	bolsas_sem_papel = 0
	for projeto in lista("projetos_programas"):
		ano_inicial, ano_final = projeto.get("ano_inicial"), projeto.get("ano_final")
		if not isinstance(ano_inicial, int) or not isinstance(ano_final, int):
			continue
		if projeto.get("bolsista"):
			for ano in range(ano_inicial, max(ano_inicial, ano_final) + 1):
				if not ano_minimo or ano >= ano_minimo:
					anos_com_bolsa.add(ano)
		elif projeto.get("papel") is None and projeto.get("tem_bolsa"):
			bolsas_sem_papel += 1

	avisos = []
	if ano_minimo:
		if descartados:
			avisos.append(
				f"{descartados} evento(s) anteriores a {ano_minimo} foram ignorados (ano de ingresso informado)."
			)
	else:
		avisos.append(
			"Ano de ingresso não informado: todos os anos do PDF foram contados. "
			"Informe o ano de ingresso e envie o PDF de novo para respeitar o edital."
		)
	avisos.append(
		"Eventos do tipo oficina foram lançados como 'Participante de oficina/mini-curso'; "
		"os demais, como 'Participação em eventos'. A organização de eventos entrou como "
		"'Membro de comissão organizadora'. Se a função foi outra (palestrante, coordenador, "
		"ministrante), mova a quantidade para a linha correta."
	)
	avisos.append(
		"Bolsista foi contado pelos anos do período dos projetos em que o financiador é uma bolsa. "
		"Voluntário, estágio, representação estudantil e liderança não constam no Lattes e continuam manuais."
	)
	if bolsas_sem_papel:
		avisos.append(f"{bolsas_sem_papel} projeto(s) com bolsa sem seu nome identificado — confira.")

	return {
		"participacoes_eventos": {
			_AERI_ROT_PARTICIPACAO: len(participacoes_validas) - oficinas,
			_AERI_ROT_OFICINA_PARTICIPANTE: oficinas,
			_AERI_ROT_COMISSAO: len(organizacoes_validas),
		},
		"participacao_programas": {
			_AERI_ROT_BOLSISTA: len(anos_com_bolsa),
		},
	}, avisos


def sugerir_preenchimento_extensao(dados_pdf, ano_ingresso=None):
	dados_pdf = dados_pdf or {}

	def quantidade(chave):
		try:
			return max(0, int(dados_pdf.get(chave) or 0))
		except (TypeError, ValueError):
			return 0

	atuacao_docente = {
		_rotulo(_EXTENSAO_ATUACAO_DOCENTE, 0): quantidade("coordenacao_ate_2_anos"),
		_rotulo(_EXTENSAO_ATUACAO_DOCENTE, 1): quantidade("coordenacao_acima_2_anos"),
		_rotulo(_EXTENSAO_ATUACAO_DOCENTE, 2): quantidade("integrante_ate_2_anos"),
		_rotulo(_EXTENSAO_ATUACAO_DOCENTE, 3): quantidade("integrante_acima_2_anos"),
	}

	eventos_discente = {
		_rotulo(_EXTENSAO_EVENTOS_DISCENTE, 0): quantidade("participacao_eventos"),
		# O Lattes agrupa tudo em "Organizacao de eventos"; o edital separa
		# coordenacao de ministrante de oficina. A sugestao vai na coordenacao
		# e o avaliador confere.
		_rotulo(_EXTENSAO_EVENTOS_DISCENTE, 1): quantidade("organizacao_eventos"),
	}

	avisos = []
	if quantidade("papel_indefinido"):
		avisos.append(
			f"{quantidade('papel_indefinido')} projeto(s) de extensão sem papel identificado "
			"no PDF — confira manualmente."
		)
	if quantidade("organizacao_eventos"):
		avisos.append(
			"A organização de eventos foi lançada em 'Coordenação de eventos técnico-científicos'. "
			"Se algum for oficina ou minicurso ministrado, mova para a linha correspondente."
		)
	avisos.append(
		"O Lattes não distingue bolsista de voluntário em projeto de extensão: "
		"a seção 'Atuação na extensão' do barema discente continua manual."
	)

	aeri, avisos_aeri = _sugerir_aeri(dados_pdf, ano_ingresso)

	return {
		"extensao_docente": {"atuacao_extensao": atuacao_docente},
		"extensao_discente": {"participacao_eventos": eventos_discente},
		"aeri": aeri,
		"avisos": avisos,
		"avisos_aeri": avisos_aeri,
	}


# ---------------------------------------------------------------------------
# Recalculo com as quantidades informadas pelo avaliador
#
# O que o navegador manda sao QUANTIDADES, nunca pontos: os pesos e os tetos
# sao aplicados aqui, no servidor, a partir das mesmas constantes usadas no
# calculo original. Assim o historico nao pode receber um total forjado.
# ---------------------------------------------------------------------------

_SECOES_EDITAVEIS = {
	"aeri": {
		"participacoes_eventos": (_AERI_EVENTOS, 10),
		"producao_cientifica": (_AERI_PRODUCAO, 10),
		"representacao_lideranca": (_AERI_REPRESENTACAO, 10),
		"participacao_programas": (_AERI_PROGRAMAS, 10),
	},
	"extensao_docente": {
		"atuacao_extensao": (_EXTENSAO_ATUACAO_DOCENTE, 8),
	},
	"extensao_discente": {
		"atuacao_extensao": (_EXTENSAO_ATUACAO_DISCENTE, 6),
		"participacao_eventos": (_EXTENSAO_EVENTOS_DISCENTE, 9),
	},
}

_SECOES_POR_TIPO = {
	"aeri": (
		"participacoes_eventos", "producao_cientifica",
		"representacao_lideranca", "participacao_programas",
	),
	"extensao_docente": (
		"titulacao", "atuacao_extensao", "producao", "formacao_recursos_humanos",
	),
	"extensao_discente": (
		"atuacao_extensao", "producao", "participacao_eventos",
	),
}


def _montar_secao_por_rotulo(itens_config, quantidades_por_rotulo, teto):
	itens = {}
	for rotulo, _chave, peso, teto_item in itens_config:
		try:
			quantidade = int(float(quantidades_por_rotulo.get(rotulo, 0) or 0))
		except (TypeError, ValueError):
			quantidade = 0
		itens[rotulo] = _detalhar_item(max(0, quantidade), peso, teto_item)

	bruto = _normalizar_pontuacao(sum(item["pontos"] for item in itens.values()))

	return {
		"itens": itens,
		"subtotal_bruto": bruto,
		"subtotal_limitado": _normalizar_pontuacao(min(bruto, teto)),
		"teto": teto,
		"editavel": True,
	}


def _aplicar_quantidades(barema, tipo, quantidades):
	"""Refaz as secoes editaveis do barema com as quantidades informadas e
	recalcula os totais. Devolve None se o tipo nao tiver secoes editaveis ou
	se o barema recebido nao for valido."""
	editaveis = _SECOES_EDITAVEIS.get(tipo)
	secoes = _SECOES_POR_TIPO.get(tipo)

	if not editaveis or not secoes or not barema or not barema.get("success"):
		return None

	atualizado = dict(barema)
	quantidades = quantidades or {}

	for chave, (config, teto) in editaveis.items():
		informado = quantidades.get(chave) or {}
		if not isinstance(informado, dict):
			informado = {}
		atualizado[chave] = _montar_secao_por_rotulo(config, informado, teto)

	atualizado["total_bruto"] = _normalizar_pontuacao(
		sum((atualizado.get(chave) or {}).get("subtotal_bruto", 0) for chave in secoes)
	)
	atualizado["total_limitado"] = _normalizar_pontuacao(
		sum((atualizado.get(chave) or {}).get("subtotal_limitado", 0) for chave in secoes)
	)
	return atualizado


def aplicar_quantidades_manuais(barema, tipo, quantidades):
	atualizado = _aplicar_quantidades(barema, tipo, quantidades)
	if atualizado is not None:
		atualizado["ajuste_manual"] = True
	return atualizado


def _preencher_detalhes_aeri(barema, dados, ano_minimo, ano_atual, preenchimento, avisos):
	detalhes = dados.get("aeri")
	if detalhes is None:
		avisos.append("Selecione o AERI antes de consultar para buscar premiações, cursos e produção detalhada.")
		return
	avisos.extend(dados.get("avisos_aeri", []))

	def contar(anos):
		return sum(1 for ano in anos if ano is not None and ano_minimo <= ano <= ano_atual)

	eventos = preenchimento.setdefault("participacoes_eventos", {})
	if "cursos_livres" in detalhes:
		eventos["Curso livre (mais de 30h)"] = contar(detalhes["cursos_livres"])
	if "anos_premiacoes" in detalhes:
		eventos["Premiação (até 2 pontos)"] = contar(detalhes["anos_premiacoes"])
	if detalhes.get("premiacoes_para_conferir"):
		avisos.append("Há registros em Prêmios e títulos cuja condição de premiação ou cujo ano precisam de conferência.")
	producao = detalhes.get("producao_detalhada")
	if producao is None:
		return

	itens = {"Texto em jornal/revista": contar(producao.get("textos_jornal", []))}
	resumos = contar(producao.get("resumos", []))
	expandidos = contar(producao.get("resumos_expandidos", []))
	rotulo_resumo = "Resumo publicado em anais"
	if resumos + expandidos == barema["producao_cientifica"]["itens"][rotulo_resumo]["quantidade"]:
		itens[rotulo_resumo] = resumos
		itens["Resumo expandido publicado em anais"] = expandidos
	else:
		avisos.append("A lista de resumos em anais diverge do total dos indicadores. Confira a divisão entre simples e expandidos.")
	preenchimento["producao_cientifica"] = itens

	rotulo_apresentacao = "Comunicação oral / Apresentação de pôster"
	total_apresentacoes = contar(producao.get("apresentacoes", []))
	if total_apresentacoes == barema["participacoes_eventos"]["itens"][rotulo_apresentacao]["quantidade"]:
		comunicacoes = contar(producao.get("comunicacoes", []))
		palestras = contar(producao.get("palestras", []))
		eventos[rotulo_apresentacao] = comunicacoes
		eventos["Integrante de mesa-redonda, conferencista/palestrante"] = palestras
		if total_apresentacoes > comunicacoes + palestras:
			avisos.append("Há apresentações sem modalidade suficiente para o barema. Confira se foram comunicação oral, pôster ou palestra.")
	else:
		avisos.append("A lista de apresentações diverge dos indicadores. Confira a quantidade e a modalidade antes de usar a pontuação.")
	eventos["Ministrante de oficina/mini-curso"] = contar(producao.get("oficinas_ministradas", []))


def _completar_baremas_lattes(conteudo, ano_ingresso):
	"""Aplica somente quantidades comprovadas nas seções públicas do currículo."""
	dados = conteudo.get("dados_complementares")
	if not conteudo.get("success") or not dados:
		return
	status = dados.get("status") or {}
	participacoes = dados.get("eventos_participacao") or []
	organizacoes = dados.get("eventos_organizacao") or []
	ano_atual = date.today().year
	for tipo, chave_barema in (("aeri", "barema_aeri"), ("extensao_docente", "barema_extensao_docente"),
		("extensao_discente", "barema_extensao_discente")):
		barema = conteudo[chave_barema]
		avisos = list(dados.get("avisos") or [])
		preenchimento = {}
		if status.get("eventos") == "ok" and tipo in ("aeri", "extensao_discente"):
			minimo = ano_ingresso if tipo == "aeri" and isinstance(ano_ingresso, int) else 0
			validos = [e for e in participacoes if (
				(e.get("ano") is None and not minimo) or
				(isinstance(e.get("ano"), int) and minimo <= e["ano"] <= ano_atual))]
			if tipo == "aeri":
				oficinas = sum(1 for e in validos if re.search(r"oficina|mini[- ]?curso", _sem_acento_minusculo(e.get("tipo"))))
				preenchimento["participacoes_eventos"] = {
					_AERI_ROT_PARTICIPACAO: len(validos) - oficinas,
					_AERI_ROT_OFICINA_PARTICIPANTE: oficinas,
				}
				if minimo and any(e.get("ano") is None for e in participacoes):
					avisos.append("Eventos sem ano informado não foram pontuados automaticamente no AERI; confira se ocorreram após o ingresso.")
			else:
				preenchimento["participacao_eventos"] = {_rotulo(_EXTENSAO_EVENTOS_DISCENTE, 0): len(validos)}
			avisos.append(f"Participação em eventos preenchida a partir da lista pública do Lattes: {len(validos)} registro(s) no período considerado. Confira a função exercida em cada evento.")
			if organizacoes:
				avisos.append(f"O Lattes informa {len(organizacoes)} registro(s) de organização de eventos, mas não comprova a função de coordenador, ministrante ou membro de comissão. Esses registros continuam para conferência manual.")
			if dados.get("eventos_nao_classificados"):
				avisos.append("Há eventos cuja modalidade não foi reconhecida; confira-os manualmente.")
		if status.get("projetos") == "ok" and tipo == "extensao_docente":
			itens = {rotulo: 0 for rotulo, *_ in _EXTENSAO_ATUACAO_DOCENTE}
			pendentes = 0
			for projeto in dados.get("projetos_extensao") or []:
				papel, duracao = projeto.get("papel"), projeto.get("duracao_anos")
				if papel not in ("Coordenador", "Integrante") or duracao is None:
					pendentes += 1
					continue
				indice = (0 if papel == "Coordenador" else 2) + (1 if duracao > 2 else 0)
				itens[_rotulo(_EXTENSAO_ATUACAO_DOCENTE, indice)] += 1
			preenchimento["atuacao_extensao"] = itens
			avisos.append("Atuação na extensão preenchida pelos projetos públicos do Lattes, identificando o titular entre os integrantes e o período informado. Projetos em andamento consideram o ano atual.")
			if pendentes:
				avisos.append(f"{pendentes} projeto(s) de extensão sem papel ou período identificável não foram pontuados automaticamente; confira manualmente.")
		if tipo in ("aeri", "extensao_discente"):
			avisos.append("Financiamento de projeto não comprova bolsa individual. Bolsista, voluntário e demais vínculos continuam para conferência manual.")
		if tipo == "aeri":
			_preencher_detalhes_aeri(barema, dados, ano_ingresso or 0, ano_atual, preenchimento, avisos)
		if any(preenchimento.values()):
			# Preserva os valores dos indicadores nas outras seções editáveis.
			quantidades = {chave: {rotulo: item["quantidade"] for rotulo, item in barema[chave]["itens"].items()}
				for chave in _SECOES_EDITAVEIS[tipo]}
			for chave, itens in preenchimento.items():
				quantidades[chave].update(itens)
			barema = _aplicar_quantidades(barema, tipo, quantidades)
			for chave, itens in preenchimento.items():
				barema[chave]["preenchido_lattes"] = True
				for rotulo in itens:
					barema[chave]["itens"][rotulo]["origem"] = "lattes"
		barema["observacoes"] = list(barema.get("observacoes") or []) + avisos
		conteudo[chave_barema] = barema


def _preparar_dados_extensao(resultado, rotulo):
	dados_lattes = getConteudo(resultado) if resultado is not None else conteudo_lattes

	if not dados_lattes:
		return None, {
			"success": False,
			"message": "Nenhum conteúdo do Lattes foi carregado.",
		}

	if not dados_lattes.get("success"):
		return None, {
			"success": False,
			"message": f"Não foi possível calcular o barema {rotulo} sem uma coleta válida.",
			"detalhe": dados_lattes.get("message"),
		}

	return dados_lattes, None


def calcularBaremaExtensaoDocente(resultado=None):
	dados_lattes, erro = _preparar_dados_extensao(resultado, "PIBEX docente")
	if erro:
		return erro

	preview_html = dados_lattes.get("preview_html") or ""
	index_html = dados_lattes.get("index_html") or ""
	variaveis_js = dados_lattes.get("variaveis_js") or _extrair_variaveis_js(index_html)
	quantidades = _coletar_quantidades_extensao(variaveis_js, preview_html, index_html)

	nivel_titulacao, pontos_titulacao = _calcular_titulacao_extensao(dados_lattes.get("titulacao") or preview_html)
	titulacao = {
		"nivel_maximo": nivel_titulacao,
		"itens": {
			"Especialização": _detalhar_item(1 if nivel_titulacao == "Especialização" else 0, 1),
			"Mestrado": _detalhar_item(1 if nivel_titulacao == "Mestrado" else 0, 3),
			"Doutorado": _detalhar_item(1 if nivel_titulacao == "Doutorado" else 0, 4),
		},
		"subtotal_bruto": _normalizar_pontuacao(pontos_titulacao),
		"subtotal_limitado": _normalizar_pontuacao(min(pontos_titulacao, 4)),
		"teto": 4,
	}

	atuacao = _montar_secao(_EXTENSAO_ATUACAO_DOCENTE, quantidades, 8, editavel=True)
	producao = _montar_secao(_EXTENSAO_PRODUCAO_DOCENTE, quantidades, 18)
	formacao = _montar_secao(_EXTENSAO_FORMACAO_DOCENTE, quantidades, 10)

	total_bruto = _normalizar_pontuacao(
		titulacao["subtotal_bruto"]
		+ atuacao["subtotal_bruto"]
		+ producao["subtotal_bruto"]
		+ formacao["subtotal_bruto"]
	)
	total_limitado = _normalizar_pontuacao(
		titulacao["subtotal_limitado"]
		+ atuacao["subtotal_limitado"]
		+ producao["subtotal_limitado"]
		+ formacao["subtotal_limitado"]
	)

	observacoes = [
		"Confira a atuação em extensão nas tabelas. Projetos sem identificação do papel do titular ou do período precisam ser complementados manualmente.",
		_OBSERVACAO_PERIODO_EXTENSAO,
	]
	if pontos_titulacao == 0:
		observacoes.insert(0, "Titulação não identificada automaticamente.")

	return {
		"success": True,
		"message": "Barema PIBEX docente calculado com sucesso.",
		"titulacao": titulacao,
		"atuacao_extensao": atuacao,
		"producao": producao,
		"formacao_recursos_humanos": formacao,
		"total_bruto": total_bruto,
		"total_limitado": total_limitado,
		"observacoes": observacoes,
	}


def calcularBaremaExtensaoDiscente(resultado=None):
	dados_lattes, erro = _preparar_dados_extensao(resultado, "PIBEX discente")
	if erro:
		return erro

	preview_html = dados_lattes.get("preview_html") or ""
	index_html = dados_lattes.get("index_html") or ""
	variaveis_js = dados_lattes.get("variaveis_js") or _extrair_variaveis_js(index_html)
	quantidades = _coletar_quantidades_extensao(variaveis_js, preview_html, index_html)

	atuacao = _montar_secao(_EXTENSAO_ATUACAO_DISCENTE, quantidades, 6, editavel=True)
	producao = _montar_secao(_EXTENSAO_PRODUCAO_DISCENTE, quantidades, 5)
	eventos = _montar_secao(_EXTENSAO_EVENTOS_DISCENTE, quantidades, 9, editavel=True)

	total_bruto = _normalizar_pontuacao(
		atuacao["subtotal_bruto"] + producao["subtotal_bruto"] + eventos["subtotal_bruto"]
	)
	total_limitado = _normalizar_pontuacao(
		atuacao["subtotal_limitado"] + producao["subtotal_limitado"] + eventos["subtotal_limitado"]
	)

	observacoes = [
		"Confira a participação em eventos e complemente as funções de coordenação/ministrante e os vínculos de bolsista/voluntário nos campos editáveis.",
		_OBSERVACAO_PERIODO_EXTENSAO,
	]

	return {
		"success": True,
		"message": "Barema PIBEX discente calculado com sucesso.",
		"atuacao_extensao": atuacao,
		"producao": producao,
		"participacao_eventos": eventos,
		"total_bruto": total_bruto,
		"total_limitado": total_limitado,
		"observacoes": observacoes,
	}


def _registrar_barema_por_tipo(tipo, consulta_id, conteudo):
	code = conteudo.get("code")
	nome = conteudo.get("nome")

	if tipo == "aeri":
		registrar_barema_aeri(consulta_id, code, nome, conteudo.get("barema_aeri"))
	elif tipo == "extensao_docente":
		registrar_barema_extensao_docente(
			consulta_id, code, nome, conteudo.get("barema_extensao_docente")
		)
	elif tipo == "extensao_discente":
		registrar_barema_extensao_discente(
			consulta_id, code, nome, conteudo.get("barema_extensao_discente")
		)
	else:
		registrar_barema(consulta_id, code, nome, conteudo.get("barema"))


# Busca os dados no service
def buscaLattes(url, tipo="ic", ano_ingresso=None):
	conteudo = coletar_lattes(url, detalhar_aeri=tipo == "aeri")
	conteudo["ano_ingresso"] = ano_ingresso
	conteudo["publicacoes"] = extract_publications(None, conteudo.get("variaveis_js", {}))
	# Cada cálculo recebe a coleta da própria requisição, inclusive em caso de erro.
	conteudo["barema"] = calcularBarema(conteudo)
	conteudo["barema_aeri"] = calcularBaremaAERI(conteudo, ano_ingresso=ano_ingresso)
	conteudo["barema_extensao_docente"] = calcularBaremaExtensaoDocente(conteudo)
	conteudo["barema_extensao_discente"] = calcularBaremaExtensaoDiscente(conteudo)
	_completar_baremas_lattes(conteudo, ano_ingresso)
	consulta_id = registrar_consulta(url, conteudo, tipo)
	if conteudo.get("success"):
		_registrar_barema_por_tipo(tipo, consulta_id, conteudo)
	return conteudo
