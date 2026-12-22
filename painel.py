# -*- coding: utf-8 -*-
"""
Painel de Projetos (Escritório) — coleta usada pelo PROJECT.

Lê projetos e tarefas do Odoo (somente leitura), calcula a situação de cada
projeto e serve o painel em http://localhost:8000.

Uso:
    python servidor.py          -> usa o Odoo configurado em config.ini
    python servidor.py --demo   -> dados de exemplo, sem acessar o Odoo
    python servidor.py --teste  -> testa a conexão e mostra o que encontrou
"""
import configparser
import datetime as dt
import json
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
PASTA_PAINEL = os.path.join(BASE, "pagina", "escritorio")


# ---------------------------------------------------------------- utilidades
def norm(texto):
    """minúsculas, sem acento, espaços simples"""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().lower()


def lista(valor):
    return [x.strip() for x in str(valor or "").split(",") if x.strip()]


def nome_m2o(valor):
    """many2one vem como [id, "nome"] (ou só id / False)"""
    if isinstance(valor, (list, tuple)) and len(valor) >= 2:
        return str(valor[1])
    if isinstance(valor, dict):
        return str(valor.get("display_name") or valor.get("name") or "")
    return ""


def id_m2o(valor):
    if isinstance(valor, (list, tuple)) and valor:
        return valor[0]
    if isinstance(valor, dict):
        return valor.get("id")
    if isinstance(valor, int) and not isinstance(valor, bool):
        return valor
    return None


def data(valor):
    if not valor:
        return None
    try:
        return dt.date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def data_local(valor, fuso=-3):
    """Data no horário de Fortaleza. Campos datetime do Odoo vêm em UTC
    ('AAAA-MM-DD HH:MM:SS'); campos date vêm só com a data."""
    if not valor:
        return None
    txt = str(valor)
    if len(txt) <= 10:
        return data(txt)
    try:
        return (dt.datetime.fromisoformat(txt[:19].replace("T", " ")) + dt.timedelta(hours=fuso)).date()
    except ValueError:
        return data(txt)


# ---------------------------------------------------------------- configuração
class Config:
    def __init__(self, caminho):
        if not os.path.exists(caminho):
            raise SystemExit(f"Não encontrei o arquivo de configuração: {caminho}")
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str  # mantém maiúsculas e acentos nos nomes das fases
        cp.read(caminho, encoding="utf-8")
        o = cp["odoo"]
        self.url = o.get("url", "").strip().rstrip("/")
        self.banco = o.get("banco", "").strip()
        self.login = o.get("login", "").strip()
        self.chave = o.get("chave_api", "").strip()

        c = cp["campos"] if cp.has_section("campos") else {}
        self.rotulo_interno = c.get("prazo_interno", "Prazo Interno").strip()
        self.rotulo_oficial = c.get("prazo_oficial", "Prazo Oficial").strip()

        p = cp["painel"] if cp.has_section("painel") else {}
        self.porta = int(p.get("porta", "8000"))
        self.intervalo = max(20, int(p.get("atualizar_a_cada_segundos", "60")))
        self.abrir_navegador = p.get("abrir_navegador", "sim").strip().lower() in ("sim", "s", "true", "1")
        self.fases_sem_atraso = [norm(x) for x in lista(p.get("fases_sem_atraso", "Entrega"))]
        self.janela_entregas = int(p.get("entregas_nos_proximos_dias", "15"))
        self.status_concluido = p.get("status_concluido", "nao").strip().lower() in ("sim", "s", "true", "1")
        self.estagios_concluidos = [sem_zeros(norm(x)) for x in lista(p.get("estagios_concluidos", "ETAPA 9"))]

        # fases: ordem do arquivo = ordem no painel
        self.fases = []  # [(nome_fase, [prefixos normalizados])]
        if cp.has_section("fases"):
            for nome, valor in cp["fases"].items():
                self.fases.append((nome.strip(), [sem_zeros(norm(x)) for x in lista(valor)]))

    def chave_preenchida(self):
        return self.chave and "COLE" not in self.chave.upper()


def sem_zeros(t):
    """'etapa 09' -> 'etapa 9' (para 'ETAPA 06' e 'ETAPA 6' serem o mesmo estágio)"""
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", t)


def codigo_estagio(nome):
    """'ETAPA 5B: PRÉ-FORMA (REVISÃO)' -> 'etapa 5b' ; 'SUSPENSOS' -> 'suspensos'"""
    n = norm(nome)
    return sem_zeros(n.split(":")[0].strip())


def fase_do_estagio(cfg, nome_estagio):
    cod = codigo_estagio(nome_estagio)
    n = norm(nome_estagio)
    for fase, prefixos in cfg.fases:
        for pref in prefixos:
            if cod == pref or n == pref:
                return fase
    return None


def rotulo_estagio(nome):
    """'ETAPA 5B: PRÉ-FORMA (REVISÃO)' -> ('5B', 'Pré-forma (revisão)')"""
    m = re.match(r"^\s*etapa\s*([0-9]+[a-z]?)\s*[:\-]\s*(.+)$", nome or "", re.I)
    if m:
        txt = m.group(2).strip()
        return m.group(1).upper(), txt[:1].upper() + txt[1:].lower()
    t = (nome or "").strip()
    return "", t[:1].upper() + t[1:].lower()


# ---------------------------------------------------------------- cliente Odoo
# ---------------------------------------------------------------- ritmo dos pedidos ao Odoo
# O Odoo online limita quantos pedidos cada um faz por segundo (erro 429). Todos os pedidos do
# PROJECT passam por aqui: no máximo 3 ao mesmo tempo, com um intervalo mínimo entre eles, e,
# quando o Odoo pede para esperar (429) ou está ocupado (502/503/504), espera e tenta de novo.
_SIMULTANEOS = threading.Semaphore(3)
_trava_ritmo = threading.Lock()
_ultimo_envio = [0.0]
INTERVALO_MINIMO = 0.15
ESPERAS = (1.5, 3, 6, 12, 20)


def post_odoo(url, corpo, cabecalhos, timeout, agente="PROJECT"):
    dados = json.dumps(corpo).encode("utf-8")
    for tentativa in range(len(ESPERAS) + 1):
        with _trava_ritmo:
            falta = _ultimo_envio[0] + INTERVALO_MINIMO - time.monotonic()
            if falta > 0:
                time.sleep(falta)
            _ultimo_envio[0] = time.monotonic()
        req = urllib.request.Request(url, data=dados, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": agente, **cabecalhos})
        try:
            with _SIMULTANEOS:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and tentativa < len(ESPERAS):
                pedido = (e.headers.get("Retry-After") or "").strip()
                espera = float(pedido) if re.fullmatch(r"\d+(\.\d+)?", pedido) else ESPERAS[tentativa]
                time.sleep(min(espera, 30))
                continue
            raise


class OdooErro(Exception):
    pass


class Odoo:
    """Tenta a API JSON-2 (Odoo 19+); se não existir, usa a JSON-RPC antiga."""

    def __init__(self, cfg, timeout=40):
        self.cfg = cfg
        self.timeout = timeout
        self.modo = None  # 'json2' | 'jsonrpc'
        self.uid = None
        self._id = 0

    def _post(self, url, corpo, cabecalhos):
        return post_odoo(url, corpo, cabecalhos, self.timeout, "PROJECT-Escritorio")

    def _json2(self, modelo, metodo, kw):
        cab = {"Authorization": f"bearer {self.cfg.chave}"}
        if self.cfg.banco:
            cab["X-Odoo-Database"] = self.cfg.banco
        return self._post(f"{self.cfg.url}/json/2/{modelo}/{metodo}", kw, cab)

    def _rpc(self, servico, metodo, args):
        self._id += 1
        corpo = {"jsonrpc": "2.0", "method": "call", "id": self._id,
                 "params": {"service": servico, "method": metodo, "args": args}}
        r = self._post(f"{self.cfg.url}/jsonrpc", corpo, {})
        if isinstance(r, dict) and r.get("error"):
            e = r["error"]
            msg = (e.get("data") or {}).get("message") or e.get("message") or str(e)
            raise OdooErro(msg)
        return r.get("result") if isinstance(r, dict) else r

    def _legado(self, modelo, metodo, kw):
        if not self.cfg.login:
            raise OdooErro("Este Odoo usa a API antiga: preencha 'login' no config.ini.")
        if not self.uid:
            self.uid = self._rpc("common", "authenticate", [self.cfg.banco, self.cfg.login, self.cfg.chave, {}])
            if not self.uid:
                raise OdooErro("Login ou chave de API recusados pelo Odoo. Confira banco, login e chave no config.ini.")
        return self._rpc("object", "execute_kw",
                         [self.cfg.banco, self.uid, self.cfg.chave, modelo, metodo, [], kw])

    def chamar(self, modelo, metodo, **kw):
        try:
            if self.modo in (None, "json2"):
                try:
                    r = self._json2(modelo, metodo, kw)
                    self.modo = "json2"
                    return r
                except urllib.error.HTTPError as e:
                    texto = e.read().decode("utf-8", "replace")
                    if e.code == 404 and self.modo is None and "/json/2" not in texto:
                        self.modo = "jsonrpc"  # rota não existe: Odoo anterior ao 19
                    elif e.code == 404 and self.modo is None:
                        self.modo = "jsonrpc"
                    elif e.code == 401:
                        raise OdooErro("O Odoo recusou a chave de API (acesso negado). "
                                       "Gere uma chave nova e cole no config.ini.") from None
                    elif e.code == 403:
                        raise OdooErro(f"Sem permissão para ler '{modelo}' com este usuário.") from None
                    else:
                        try:
                            msg = json.loads(texto).get("message") or texto
                        except Exception:
                            msg = texto
                        raise OdooErro(f"Erro do Odoo ({e.code}) em {modelo}.{metodo}: {msg[:400]}") from None
            return self._legado(modelo, metodo, kw)
        except urllib.error.URLError as e:
            raise OdooErro(f"Não consegui falar com {self.cfg.url}: {getattr(e, 'reason', e)}. "
                           "Confira a URL e a internet.") from None


# ---------------------------------------------------------------- coleta
def tipo_marco(nome):
    n = norm(nome or "")
    if n.startswith("pre") or "pre-forma" in n or "preforma" in n or "pre forma" in n:
        return "preforma"
    if n.startswith("revis") or re.match(r"^r\s*\d", n):
        return "revisao"
    if "execut" in n:
        return "executivo"
    return "outro"


def sigla_marco(nome):
    n = (nome or "").strip()
    t = tipo_marco(n)
    if t == "preforma":
        return "PF"
    if t == "executivo":
        return "EX"
    if t == "revisao":
        m = re.search(r"(\d+)", n)
        return f"R{int(m.group(1)):02d}" if m else "REV"
    return re.sub(r"[^A-Za-z0-9]", "", norm(n).upper())[:3] or "M"


def achar_campo(campos, rotulo, fallback=None):
    alvo = norm(rotulo)
    if rotulo in campos:  # já é um nome técnico
        return rotulo
    candidatos = [n for n, a in campos.items()
                  if norm(a.get("string")) == alvo and a.get("type") in ("date", "datetime")]
    candidatos.sort(key=lambda n: (not n.startswith("x_"), n))  # prefere o campo personalizado
    if candidatos:
        return candidatos[0]
    return fallback if fallback in campos else None


def coletar(cfg, odoo, hoje=None):
    hoje = hoje or dt.date.today()
    avisos = []

    pf = odoo.chamar("project.project", "fields_get", attributes=["string", "type"])
    tf = odoo.chamar("project.task", "fields_get", attributes=["string", "type"])

    # os prazos agora vêm dos Marcos do projeto (project.milestone); os campos antigos não são mais usados
    c_int = c_ofi = None
    desejados = ["name", "stage_id", "user_id", "partner_id", "date_start", "create_date", "last_update_status"]
    campos_p = [f for f in dict.fromkeys(desejados) if f and f in pf]
    if "stage_id" not in pf:
        avisos.append("Os estágios de projeto não estão ativos no Odoo.")

    brutos = odoo.chamar("project.project", "search_read", domain=[], fields=campos_p) or []

    projetos = []
    outros = []   # fora das fases (ex.: ESCRITÓRIO): só para o Calendário, não entram na carteira
    for p in brutos:
        estagio_nome = nome_m2o(p.get("stage_id"))
        fase = fase_do_estagio(cfg, estagio_nome)
        cod_norm, nome_norm = codigo_estagio(estagio_nome), norm(estagio_nome)
        concluido = (cfg.status_concluido and p.get("last_update_status") == "done") or any(
            cod_norm == e or nome_norm == e for e in cfg.estagios_concluidos)
        if not fase and not concluido:
            if not norm(estagio_nome).startswith("cancel"):
                t_ = (p.get("name") or "").strip()
                m_ = re.match(r"^\s*(\d+)\s*[-–]\s*(.+)$", t_)
                outros.append({"id": p["id"], "codigo": m_.group(1) if m_ else "", "nome": (m_.group(2) if m_ else t_).strip(),
                               "cliente": "", "resp": "", "tarefas": [], "outro": True})
            continue  # fora das fases do painel (suspensos, cancelados, estudos...)
        fase = fase or "Concluído"
        cod_est, txt_est = rotulo_estagio(estagio_nome)

        titulo = (p.get("name") or "").strip()
        cliente = nome_m2o(p.get("partner_id")).split(",")[0].strip()
        m = re.match(r"^\s*(\d+)\s*[-–]\s*(.+)$", titulo)
        codigo, nome = (m.group(1), m.group(2).strip()) if m else ("", titulo)
        partes = [x.strip() for x in re.split(r"\s+[-–]\s+", nome)]
        if len(partes) > 1:
            if not cliente:
                cliente = partes[-1]
            if norm(partes[-1]) == norm(cliente) or (cliente and norm(cliente) in norm(partes[-1])):
                nome = " - ".join(partes[:-1])

        inicio = data(p.get("date_start")) or data(p.get("create_date"))
        situacao, atraso, interno, oficial = ("done" if concluido else "none"), 0, None, None

        projetos.append({
            "id": p["id"], "codigo": codigo, "nome": nome, "titulo": titulo, "cliente": cliente,
            "fase": fase, "estagio": txt_est, "estagio_cod": cod_est,
            "resp": nome_m2o(p.get("user_id")) or "Sem responsável",
            "inicio": inicio.isoformat() if inicio else None,
            "interno": interno.isoformat() if interno else None,
            "oficial": oficial.isoformat() if oficial else None,
            "situacao": situacao, "dias": atraso, "concluido": concluido, "sem_atraso": norm(fase) in cfg.fases_sem_atraso,
            "feitas": 0, "total": 0, "tarefas": [], "marcos": [], "fim": None, "proximo": None,
        })

    # ---- marcos (prazos do cliente e prazo interno opcional)
    ids = [p["id"] for p in projetos]
    por_id = {p["id"]: p for p in projetos}
    marcos_id = {}
    c_mi = None
    if ids:
        try:
            mf = odoo.chamar("project.milestone", "fields_get", attributes=["string", "type"]) or {}
            c_mi = achar_campo(mf, "Prazo interno")
            campos_m = [f for f in ["name", "deadline", "is_reached", "reached_date", "project_id", c_mi] if f and f in mf]
            for m in odoo.chamar("project.milestone", "search_read", domain=[["project_id", "in", ids]], fields=campos_m) or []:
                proj = por_id.get(id_m2o(m.get("project_id")))
                if not proj:
                    continue
                dl = data(m.get("deadline"))
                it = data(m.get(c_mi)) if c_mi else None
                mm = {"id": m["id"], "nome": (m.get("name") or "").strip(), "sigla": sigla_marco(m.get("name")),
                      "tipo": tipo_marco(m.get("name")), "data": dl.isoformat() if dl else None,
                      "interno": it.isoformat() if it else None, "entregue": bool(m.get("is_reached")),
                      "entregue_em": (data(m.get("reached_date")).isoformat() if data(m.get("reached_date")) else None),
                      "feitas": 0, "total": 0, "sem_data": 0}
                proj["marcos"].append(mm)
                marcos_id[m["id"]] = mm
        except OdooErro as e:
            avisos.append(f"Não consegui ler os marcos dos projetos: {e}")
    for p in projetos:
        p["marcos"].sort(key=lambda m: (m["data"] or "9999", m["id"]))
        datas = [m["data"] for m in p["marcos"] if m["data"]]
        p["fim"] = max(datas) if datas else None
        pend = [m for m in p["marcos"] if not m["entregue"] and m["data"]]
        prox = pend[0] if pend else None
        p["proximo"] = prox
        if prox:
            p["oficial"], p["interno"] = prox["data"], prox["interno"]
        if p["concluido"]:
            continue
        of, it = data(p["oficial"]), data(p["interno"])
        if p.pop("sem_atraso"):
            p["situacao"] = "ok" if p["marcos"] else "none"
        elif not p["marcos"]:
            p["situacao"] = "none"
        elif not prox:
            p["situacao"] = "ok"
        elif hoje > of:
            p["situacao"], p["dias"] = "late", (hoje - of).days
        elif it and hoje > it:
            p["situacao"], p["dias"] = "warn", (hoje - it).days
        else:
            p["situacao"] = "ok"
    for p in projetos:
        p.pop("sem_atraso", None)

    # ---- tarefas
    campo_resp = "user_ids" if "user_ids" in tf else ("user_id" if "user_id" in tf else None)
    campos_t = [f for f in ["name", "project_id", campo_resp, "date_deadline", "planned_date_begin", "allocated_hours", "stage_id", "state", "is_closed", "milestone_id"]
                if f and f in tf]
    tarefas = []
    if ids:
        tarefas = odoo.chamar("project.task", "search_read",
                              domain=[["project_id", "in", ids]], fields=campos_t) or []
    # tarefas dos projetos fora das fases, dos últimos 120 dias em diante (só para o Calendário)
    tarefas_outros = []
    por_id_outros = {p["id"]: p for p in outros}
    if outros:
        lim = (hoje - dt.timedelta(days=120)).isoformat()
        vistos = set()
        for campo in ("planned_date_begin", "date_deadline"):
            if campo not in tf:
                continue
            try:
                for t in odoo.chamar("project.task", "search_read",
                                     domain=[["project_id", "in", list(por_id_outros)], [campo, ">=", lim]], fields=campos_t) or []:
                    if t["id"] not in vistos:
                        vistos.add(t["id"]); tarefas_outros.append(t)
            except OdooErro as e:
                avisos.append(f"Não consegui ler as tarefas dos projetos fora das fases: {e}")
                break

    ids_usuarios = set()
    for t in tarefas + tarefas_outros:
        v = t.get(campo_resp) if campo_resp else None
        if isinstance(v, list) and v and not isinstance(v[0], str) and campo_resp == "user_ids":
            ids_usuarios.update(x if isinstance(x, int) else id_m2o(x) for x in v)
    nomes_usuarios = {}
    if ids_usuarios:
        try:
            for u in odoo.chamar("res.users", "search_read", domain=[["id", "in", sorted(ids_usuarios)]],
                                 fields=["name"]) or []:
                nomes_usuarios[u["id"]] = u["name"]
        except OdooErro as e:
            avisos.append(f"Não consegui ler os nomes dos usuários: {e}")

    pessoas = {}
    for t in tarefas:
        proj = por_id.get(id_m2o(t.get("project_id")))
        if not proj:
            continue
        estado = t.get("state") or ""
        feita = estado in ("1_done",) or (t.get("is_closed") is True and estado != "1_canceled")
        cancelada = estado == "1_canceled"
        if cancelada:
            continue
        v = t.get(campo_resp) if campo_resp else None
        if campo_resp == "user_ids":
            resp = [nomes_usuarios.get(x if isinstance(x, int) else id_m2o(x), "") for x in (v or [])]
            resp = [r for r in resp if r] or ["Sem atribuição"]
        else:
            resp = [nome_m2o(v) or "Sem atribuição"]
        # mesmo dia que a Mesa mostra: o início planejado; sem início, o prazo (ambos no horário local)
        prazo = data_local(t.get("planned_date_begin")) or data_local(t.get("date_deadline"))
        vencida = (not feita) and prazo is not None and prazo < hoje
        etapa_txt = nome_m2o(t.get("stage_id"))
        proj["total"] += 1
        proj["feitas"] += 1 if feita else 0
        mm = marcos_id.get(id_m2o(t.get("milestone_id"))) if t.get("milestone_id") else None
        if mm:
            mm["total"] += 1
            mm["feitas"] += 1 if feita else 0
            mm["sem_data"] += 1 if (not feita and prazo is None) else 0
        proj["tarefas"].append({
            "id": t.get("id"), "nome": t.get("name") or "", "resp": resp,
            "prazo": prazo.isoformat() if prazo else None, "horas": round(float(t.get("allocated_hours") or 0), 2),
            "etapa": etapa_txt, "feita": feita, "vencida": vencida,
        })
        if not feita:
            for r in resp:
                pe = pessoas.setdefault(r, {"nome": r, "abertas": 0, "vencidas": 0, "projetos": set(),
                                            "proximo": None})
                pe["abertas"] += 1
                pe["vencidas"] += 1 if vencida else 0
                pe["projetos"].add(proj["id"])
                if prazo and prazo >= hoje and (pe["proximo"] is None or prazo < pe["proximo"]):
                    pe["proximo"] = prazo

    for t in tarefas_outros:
        proj = por_id_outros.get(id_m2o(t.get("project_id")))
        if not proj or (t.get("state") or "") == "1_canceled":
            continue
        estado = t.get("state") or ""
        feita = estado == "1_done" or (t.get("is_closed") is True and estado != "1_canceled")
        v = t.get(campo_resp) if campo_resp else None
        if campo_resp == "user_ids":
            resp = [nomes_usuarios.get(x if isinstance(x, int) else id_m2o(x), "") for x in (v or [])]
            resp = [r for r in resp if r] or ["Sem atribuição"]
        else:
            resp = [nome_m2o(v) or "Sem atribuição"]
        prazo = data_local(t.get("planned_date_begin")) or data_local(t.get("date_deadline"))
        proj["tarefas"].append({"id": t.get("id"), "nome": t.get("name") or "", "resp": resp,
                                "prazo": prazo.isoformat() if prazo else None, "horas": round(float(t.get("allocated_hours") or 0), 2), "etapa": nome_m2o(t.get("stage_id")),
                                "feita": feita, "vencida": (not feita) and prazo is not None and prazo < hoje})
    for p in projetos + outros:
        p["tarefas"].sort(key=lambda t: (t["feita"], t["prazo"] or "9999"))

    lista_pessoas = sorted(
        ({"nome": v["nome"], "abertas": v["abertas"], "vencidas": v["vencidas"],
          "projetos": len(v["projetos"]), "proximo": v["proximo"].isoformat() if v["proximo"] else None}
         for v in pessoas.values()),
        key=lambda x: (-x["vencidas"], -x["abertas"], x["nome"]))

    ordem = {"late": 0, "warn": 1, "ok": 2, "none": 3, "done": 4}
    projetos.sort(key=lambda p: (ordem[p["situacao"]], p["interno"] or p["oficial"] or "9999", p["codigo"]))

    return {
        "atualizado": dt.datetime.now().isoformat(timespec="seconds"),
        "hoje": hoje.isoformat(),
        "janela_entregas": cfg.janela_entregas,
        "fases": [f for f, _ in cfg.fases],
        "projetos": projetos,
        "outros": [p for p in outros if p["tarefas"]],
        "pessoas": lista_pessoas,
        "campos": {"prazo_interno_marco": c_mi, "api": odoo.modo},
        "avisos": avisos,
    }


# ---------------------------------------------------------------- dados de exemplo
def dados_demo(cfg):
    hoje = dt.date.today()
    d = lambda n: (hoje + dt.timedelta(days=n)).isoformat()

    class FakeOdoo:
        modo = "demo"

        def chamar(self, modelo, metodo, **kw):
            if metodo == "fields_get":
                if modelo == "project.project":
                    return {"name": {"string": "Nome", "type": "char"}, "stage_id": {"string": "Estágio", "type": "many2one"},
                            "user_id": {"string": "Project Manager", "type": "many2one"},
                            "partner_id": {"string": "Cliente", "type": "many2one"},
                            "date_start": {"string": "Data inicial", "type": "date"},
                            "date": {"string": "Data de término", "type": "date"},
                            "x_studio_prazo_interno": {"string": "Prazo Interno", "type": "date"},
                            "x_studio_prazo_oficial": {"string": "Prazo Oficial", "type": "date"},
                            "last_update_status": {"string": "Status", "type": "selection"}}
                return {"name": {"string": "Título", "type": "char"}, "project_id": {"string": "Projeto", "type": "many2one"},
                        "user_ids": {"string": "Atribuídos", "type": "many2many"},
                        "date_deadline": {"string": "Prazo final", "type": "datetime"},
                        "stage_id": {"string": "Estágio", "type": "many2one"},
                        "state": {"string": "Status", "type": "selection"}}
            if modelo == "res.users":
                return [{"id": i, "name": n} for i, n in USUARIOS.items()]
            if modelo == "project.project":
                return PROJ
            return TAR

    USUARIOS = {1: "Você (demonstração)", 2: "Carla Souza", 3: "Pedro Alves", 4: "Marina Costa", 5: "Rafael Lima"}
    E = {"01": "ETAPA 01: LIBERADO P ATIVIDADE", "03": "ETAPA 03: ANÁLISE PRELIMINAR/DEFINIÇÕES",
         "04": "ETAPA 04: CONCEPÇÃO", "5A": "ETAPA 5A: PRÉ-FORMA/BIM", "5B": "ETAPA 5B: PRÉ-FORMA (REVISÃO)",
         "5D": "ETAPA 5D: PRÉ-FORMA (COM CLIENTE)", "7": "ETAPA 7: PROJETO EXECUTIVO",
         "8": "ETAPA 8: REVISÃO PRÉ-ENTREGA", "9": "ETAPA 9: ENTREGA/ENTREGUE",
         "10": "ETAPA 10: REVISÃO PÓS-EXECUTIVO", "S": "SUSPENSOS"}
    def proj(i, nome, cli, est, pm, ini, pi, po):
        return {"id": i, "name": nome, "stage_id": [i, E[est]], "user_id": [pm, USUARIOS[pm]],
                "partner_id": [i, cli], "date_start": d(ini), "date": False,
                "x_studio_prazo_interno": d(pi), "x_studio_prazo_oficial": d(po)}
    PROJ = [
        proj(1, "1261 - EDF_MAR-BELLA GUARARAPES - BTB ENGENHARIA", "BTB ENGENHARIA, Manuel Lima", "7", 1, -70, 27, 27),
        proj(2, "1248 - RESIDENCIAL ALDEOTA PRIME - CONSTRUTORA ATLÂNTICO", "CONSTRUTORA ATLÂNTICO", "8", 2, -110, -9, -3),
        proj(3, "1255 - CLÍNICA MEIRELES - SAÚDE MAIS", "SAÚDE MAIS", "5B", 3, -60, -4, 6),
        proj(4, "1259 - GALPÃO MARACANAÚ - NORTE LOG", "NORTE LOG", "5A", 1, -40, -2, 18),
        proj(5, "1263 - COLÉGIO MESSEJANA - EDUCA ENGENHARIA", "EDUCA ENGENHARIA", "04", 4, -15, 30, 45),
        proj(6, "1264 - HOTEL IRACEMA - ATLÂNTICO HOTÉIS", "ATLÂNTICO HOTÉIS", "03", 5, -8, 40, 60),
        proj(7, "1250 - EDF. COCÓ VIEW - MAR AZUL", "MAR AZUL", "5D", 2, -80, 5, 12),
        proj(8, "1240 - LOJA CENTRO - VAREJO NORTE", "VAREJO NORTE", "S", 3, -200, -50, -30),
        proj(9, "1238 - EDF. PRAIA MANSA - BTB ENGENHARIA", "BTB ENGENHARIA", "9", 1, -150, -20, -15),
        proj(10, "1244 - CENTRO MÉDICO SUL - SAÚDE MAIS", "SAÚDE MAIS", "9", 3, -130, -12, -8),
    ]
    TAR = []
    tid = 0
    import random
    rnd = random.Random(7)
    nomes = ["Lançamento da estrutura", "Fôrmas do pavimento tipo", "Armação das vigas", "Armação das lajes",
             "Detalhamento dos pilares", "Escadas e reservatórios", "Compatibilização com arquitetura",
             "Modelo BIM (IFC)", "Revisão pré-entrega", "Emissão das pranchas"]
    for p in PROJ:
        for k in range(rnd.randint(4, 7)):
            tid += 1
            feita = rnd.random() < 0.45
            TAR.append({"id": tid, "name": nomes[(k + p["id"]) % len(nomes)], "project_id": [p["id"], p["name"]],
                        "user_ids": [rnd.choice(list(USUARIOS))], "date_deadline": d(rnd.randint(-6, 25)) + " 18:00:00",
                        "stage_id": [1, "Concluída" if feita else rnd.choice(["Em andamento", "A fazer"])],
                        "state": "1_done" if feita else "01_in_progress"})
    return coletar(cfg, FakeOdoo(), hoje)


# ---------------------------------------------------------------- histórico
ARQ_HISTORICO = os.path.join(BASE, "historico.json")


def foto_do_dia(dados):
    ativos = [p for p in dados["projetos"] if not p.get("concluido")]
    tarefas = [t for p in ativos for t in p["tarefas"] if not t["feita"]]
    conta = lambda k: sum(1 for p in ativos if p["situacao"] == k)
    return {"data": dados["hoje"], "andamento": len(ativos), "ok": conta("ok"), "warn": conta("warn"),
            "late": conta("late"), "none": conta("none"), "abertas": len(tarefas),
            "vencidas": sum(1 for t in tarefas if t["vencida"]),
            "concluidos": sorted(p["id"] for p in dados["projetos"] if p.get("concluido"))}


def ler_historico():
    try:
        with open(ARQ_HISTORICO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def gravar_historico(dados):
    hist = [h for h in ler_historico() if h.get("data") != dados["hoje"]]
    hist.append(foto_do_dia(dados))
    hist.sort(key=lambda h: h["data"])
    hist = hist[-730:]  # até 2 anos
    tmp = ARQ_HISTORICO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False)
    os.replace(tmp, ARQ_HISTORICO)
    return hist


def resumo_historico(hist):
    """sem as listas de ids; 'entregues' = projetos que viraram concluídos desde a foto anterior"""
    saida, anteriores = [], None
    for h in hist:
        atuais = set(h.get("concluidos") or [])
        item = {k: v for k, v in h.items() if k != "concluidos"}
        item["entregues"] = None if anteriores is None else len(atuais - anteriores)
        saida.append(item)
        anteriores = atuais
    return saida


def historico_demo(dados):
    import random
    rnd = random.Random(3)
    hoje = dt.date.fromisoformat(dados["hoje"])
    base = foto_do_dia(dados)
    saida, concl = [], 0
    for i in range(120, -1, -1):
        d = hoje - dt.timedelta(days=i)
        if d.weekday() >= 5 and i:
            continue
        f = i / 120
        late = max(0, round(base["late"] + 4 * f + rnd.uniform(-1, 1)))
        warn = max(0, round(base["warn"] + 3 * f + rnd.uniform(-1, 1)))
        entregues = None if not saida else (1 if rnd.random() < 0.12 else 0)
        saida.append({"data": d.isoformat(), "andamento": base["andamento"] + round(3 * f), "ok": base["ok"],
                      "warn": warn, "late": late, "none": base["none"], "abertas": base["abertas"] + round(20 * f),
                      "vencidas": max(0, base["vencidas"] + round(6 * f + rnd.uniform(-2, 2))), "entregues": entregues})
    return saida


# ---------------------------------------------------------------- servidor web
class Estado:
    def __init__(self):
        self.dados = None
        self.erro = None
        self.trava = threading.Lock()
        self.historico = []


def laco_atualizacao(cfg, estado, demo, parar=None):
    odoo = Odoo(cfg)
    while not (parar and parar.is_set()):
        try:
            dados = dados_demo(cfg) if demo else coletar(cfg, odoo)
            if demo:
                hist = historico_demo(dados)
            else:
                try:
                    hist = resumo_historico(gravar_historico(dados))
                except OSError as e:
                    hist = resumo_historico(ler_historico())
                    dados["avisos"].append(f"Não consegui gravar o histórico: {e}")
            with estado.trava:
                estado.dados, estado.erro, estado.historico = dados, None, hist
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, OdooErro) else f"{type(e).__name__}: {e}"
            if not isinstance(e, OdooErro):
                traceback.print_exc()
            with estado.trava:
                estado.erro = msg
            print(f"[{time.strftime('%H:%M:%S')}] ERRO: {msg}")
            odoo = Odoo(cfg)  # recomeça a sessão na próxima tentativa
        if parar:
            parar.wait(cfg.intervalo)
        else:
            time.sleep(cfg.intervalo)


def criar_handler(cfg, estado, demo=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _enviar(self, codigo, corpo, tipo):
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            caminho = self.path.split("?")[0]
            if caminho == "/api/dados":
                with estado.trava:
                    corpo = {"dados": estado.dados, "erro": estado.erro, "intervalo": cfg.intervalo,
                             "historico": estado.historico, "demo": demo}
                return self._enviar(200, json.dumps(corpo, ensure_ascii=False).encode("utf-8"),
                                    "application/json; charset=utf-8")
            if caminho in ("/", "/index.html"):
                with open(os.path.join(PASTA_PAINEL, "index.html"), "rb") as f:
                    return self._enviar(200, f.read(), "text/html; charset=utf-8")
            nome = caminho.lstrip("/")
            ext = os.path.splitext(nome)[1].lower()
            if re.fullmatch(r"[A-Za-z0-9_\-]+\.[a-z0-9]+", nome) and ext in TIPOS:
                arq = os.path.join(PASTA_PAINEL, nome)
                if os.path.isfile(arq):
                    with open(arq, "rb") as f:
                        return self._enviar(200, f.read(), TIPOS[ext])
            return self._enviar(404, b"nao encontrado", "text/plain")

    return Handler


TIPOS = {".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2"}


def main():
    demo = "--demo" in sys.argv
    teste = "--teste" in sys.argv
    cfg = Config(os.path.join(BASE, "config.ini"))

    if not demo:
        if not cfg.url or not cfg.chave_preenchida():
            print("\nPreencha a URL e a chave de API no arquivo config.ini antes de iniciar.\n"
                  "(Para ver o painel com dados de exemplo, use iniciar-demo.bat)\n")
            input("Tecle Enter para sair...")
            sys.exit(1)

    if teste:
        try:
            d = dados_demo(cfg) if demo else coletar(cfg, Odoo(cfg))
        except OdooErro as e:
            print("\nFALHOU:", e)
            sys.exit(1)
        print("\nConexão OK.")
        print("API usada:", d["campos"]["api"])
        print("Campo prazo interno:", d["campos"]["prazo_interno"])
        print("Campo prazo oficial:", d["campos"]["prazo_oficial"])
        print("Projetos em andamento:", sum(1 for p in d["projetos"] if not p["concluido"]))
        print("Projetos concluídos (entregues):", sum(1 for p in d["projetos"] if p["concluido"]))
        for p in d["projetos"][:10]:
            print(f"  {p['codigo']:>5}  {p['fase']:<12} {p['situacao']:<5} {p['nome'][:50]}")
        for a in d["avisos"]:
            print("AVISO:", a)
        return

    estado = Estado()
    threading.Thread(target=laco_atualizacao, args=(cfg, estado, demo), daemon=True).start()
    servidor = ThreadingHTTPServer(("127.0.0.1", cfg.porta), criar_handler(cfg, estado, demo))
    endereco = f"http://localhost:{cfg.porta}"
    print(f"\nPainel {'(DEMONSTRAÇÃO) ' if demo else ''}rodando em {endereco}")
    print("Deixe esta janela aberta. Para parar, feche-a ou tecle Ctrl+C.\n")
    if cfg.abrir_navegador:
        threading.Timer(1.5, lambda: webbrowser.open(endereco)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
