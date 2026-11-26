"""Eventos e projetos públicos que complementam os indicadores do Lattes."""

import re
import unicodedata
from datetime import date
from xml.etree import ElementTree

import requests


def _texto(valor):
	base = unicodedata.normalize("NFKD", str(valor or ""))
	return " ".join("".join(c for c in base if not unicodedata.combining(c)).lower().split())


def _ano(valor):
	texto = str(valor or "").strip()
	return int(texto) if re.fullmatch(r"(?:19|20)\d{2}", texto) else None


def normalizar_eventos(dados):
	if not isinstance(dados, list):
		raise ValueError("Lista de eventos inválida.")
	resultado = {"eventos_participacao": [], "eventos_organizacao": [], "eventos_nao_classificados": []}
	vistos = set()
	for item in dados:
		if not isinstance(item, dict) or not isinstance(item.get("tipoEvento"), str):
			raise ValueError("Evento em formato inesperado.")
		tipo = _texto(item["tipoEvento"])
		chave = ("eventos_participacao" if tipo.startswith("participa") else
			"eventos_organizacao" if tipo.startswith("organiza") else "eventos_nao_classificados")
		evento = {
			"titulo": str(item.get("nomeEvento") or item.get("tituloProducao") or "Evento sem título"),
			"ano": _ano(item.get("anoProducao")), "tipo": str(item.get("tipoProducao") or ""),
			"id": item.get("seqProducao"),
		}
		# A sequência pode se repetir entre participação e organização.
		identidade = (chave, str(evento["id"])) if evento["id"] is not None else (
			chave, evento["titulo"], evento["ano"], evento["tipo"])
		if identidade not in vistos:
			vistos.add(identidade)
			resultado[chave].append(evento)
	return resultado


def extrair_projetos_extensao(xml, codigo, nome, ano_atual=None):
	root = ElementTree.fromstring(xml)
	if root.tag not in ("ATUACOES-PROFISSIONAIS", "root"):
		raise ValueError("Seção de atuação profissional inválida.")
	ano_atual = ano_atual or date.today().year
	projetos = []
	vistos = set()
	for atuacao in root.iter("ATUACAO-PROFISSIONAL"):
		for projeto in atuacao.iter("PROJETO-DE-PESQUISA"):
			if _texto(projeto.get("NATUREZA")) != "extensao":
				continue
			titulo = projeto.get("NOME-DO-PROJETO") or "Projeto sem título"
			inicio = _ano(projeto.get("ANO-INICIO"))
			fim = _ano(projeto.get("ANO-FIM"))
			if not (projeto.get("ANO-FIM") or "").strip() and _texto(projeto.get("SITUACAO")) == "em_andamento":
				fim = ano_atual
			# Não projeta pontuação sobre anos futuros de um projeto em andamento.
			fim = min(fim, ano_atual) if fim is not None else None
			duracao = fim - inicio if inicio is not None and fim is not None and inicio <= fim else None
			integrantes = list(projeto.iter("INTEGRANTES-DO-PROJETO"))
			titulares = [p for p in integrantes if p.get("NRO-ID-CNPQ") == codigo]
			if not titulares and nome:
				# Nome completo é reserva apenas para registros sem identificador.
				titulares = [p for p in integrantes if not p.get("NRO-ID-CNPQ") and _texto(p.get("NOME-COMPLETO")) == _texto(nome)]
			flags = {p.get("FLAG-RESPONSAVEL") for p in titulares}
			papel = "Coordenador" if flags == {"SIM"} else "Integrante" if flags == {"NAO"} else None
			identidade = projeto.get("SEQUENCIA-PROJETO") or (
				atuacao.get("CODIGO-INSTITUICAO"), titulo, inicio, fim)
			registro = {
				"id": projeto.get("SEQUENCIA-PROJETO"), "titulo": titulo,
				"ano_inicial": inicio, "ano_final": fim, "duracao_anos": duracao, "papel": papel,
			}
			if identidade in vistos:
				# Uma repetição conflitante não autoriza escolher a versão que pontua mais.
				anterior = next(p for chave, p in projetos if chave == identidade)
				if anterior != registro:
					anterior["papel"] = None
				continue
			vistos.add(identidade)
			projetos.append((identidade, registro))
	return [projeto for _, projeto in projetos]


def coletar_secoes(sessao, base_url, codigo, nome):
	"""Falhas complementares ficam explícitas e não invalidam os indicadores."""
	resultado = {
		"eventos_participacao": [], "eventos_organizacao": [], "eventos_nao_classificados": [],
		"projetos_extensao": [], "status": {}, "avisos": [],
	}
	base = f"{base_url}busca-curriculo/cv/{codigo}"
	for secao, url, params in (("eventos", f"{base}/eventos", None),
		("projetos", f"{base}/secao.xml", {"secao": "atuacoes"})):
		try:
			response = sessao.get(url, params=params, timeout=8)
			response.raise_for_status()
			if response.status_code == 204:
				resultado["status"][secao] = "sem_dados_publicos"
				resultado["avisos"].append(f"O CNPq não disponibilizou dados públicos de {secao}; confira essa parte manualmente.")
				continue
			if secao == "eventos":
				resultado.update(normalizar_eventos(response.json()))
			else:
				resultado["projetos_extensao"] = extrair_projetos_extensao(response.content, codigo, nome)
			resultado["status"][secao] = "ok"
		except (requests.RequestException, ValueError, ElementTree.ParseError):
			resultado["status"][secao] = "indisponivel"
			resultado["avisos"].append(f"Não foi possível coletar {secao} do Lattes. A consulta está parcial; confira essa parte manualmente ou tente novamente.")
	return resultado
