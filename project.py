# -*- coding: utf-8 -*-
"""
PROJECT — servidor local.

Mostra as SUAS tarefas do Odoo por semana e deixa criar, mover, duplicar,
editar e concluir sem burocracia. Grava no Odoo com a sua chave de API.

Uso:
    python project.py           -> usa o Odoo configurado em config.ini
    python project.py --demo    -> dados de exemplo, nada vai para o Odoo
    python project.py --teste   -> testa a conexão e mostra os campos encontrados (não grava nada)

Regras de status (campo "Status da Tarefa"):
    sem data -> Não Alocada · com data -> Alocada
    concluir -> Estado Concluído + Concluída
    concluir com pendências -> Estado Alterações solicitadas + Com pendências
Nada é apagado: desfazer uma criação ARQUIVA a tarefa.
"""
import configparser
import datetime as dt
import hashlib
import base64
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
VERSAO = "1.17.0"
PRODUTIVIDADE = False  # relatório da equipe para gerentes: pronto, guardado para outra atualização
URL_VERSOES = "https://raw.githubusercontent.com/joaopdecastro/project-qualitas-versoes/main/versao.json"
# primeira execução a partir do repositório: cria o config.ini a partir do modelo
if not os.path.exists(os.path.join(BASE, "config.ini")) and os.path.exists(os.path.join(BASE, "config.exemplo.ini")):
    import shutil
    shutil.copyfile(os.path.join(BASE, "config.exemplo.ini"), os.path.join(BASE, "config.ini"))
PASTA_PAGINA = os.path.join(BASE, "pagina")
ARQ_HIST = os.path.join(BASE, "mesa-historico.jsonl")
ARQ_CRONO = os.path.join(BASE, "mesa-cronometro.json")
ARQ_PACOTES = os.path.join(BASE, "mesa-pacotes.json")
ARQ_PACOTES_MARCOS = os.path.join(BASE, "mesa-pacotes-marcos.json")
ARQ_ANOTACOES = os.path.join(BASE, "mesa-anotacoes.json")
ARQ_AJUSTES = os.path.join(BASE, "mesa-ajustes.json")
ARQ_CAPA = os.path.join(BASE, "mesa-capa.img")
ARQ_HORAS_PEND = os.path.join(BASE, "mesa-horas-pendentes.json")

FEITO, CANCELADO, ANDAMENTO, PENDENTE = "1_done", "1_canceled", "01_in_progress", "02_changes_requested"


# ================================================================ utilidades
def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def norm(t):
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().lower()


def sem_zeros(t):
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", t)


def codigo_estagio(nome):
    return sem_zeros(norm(nome).split(":")[0].strip())


def lista(v):
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def fmt_h(h):
    """7.5 -> '7h30'"""
    m = int(round(float(h or 0) * 60))
    return f"{m // 60}h{m % 60:02d}" if m % 60 else f"{m // 60}h"


def m2o(v):
    if isinstance(v, (list, tuple)) and v:
        return v[0], (str(v[1]) if len(v) > 1 else "")
    if isinstance(v, dict):
        return v.get("id"), str(v.get("display_name") or v.get("name") or "")
    if isinstance(v, int) and not isinstance(v, bool):
        return v, ""
    return None, ""


def tipo_atividade(nome):
    """'CALHAU - ESCADA 1/2 - 8H' -> 'ESCADA' (o que vem depois do elemento, sem partes e horas)"""
    t = re.sub(r"\s*-\s*\d+(?:[.,]\d+)?\s*H\s*$", "", str(nome or ""), flags=re.I)
    t = re.sub(r"\s*\(CONTINUAÇÃO(?: \d+)?\)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", t).strip()
    if " - " in t:
        t = t.split(" - ", 1)[1]
    return re.sub(r"\s+", " ", t).strip().upper()


def sim(v):
    return str(v or "").strip().lower() in ("sim", "s", "true", "1", "yes")


def pascoa(ano):
    a, b, c = ano % 19, ano // 100, ano % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    return dt.date(ano, (h + l_ - 7 * m + 114) // 31, ((h + l_ - 7 * m + 114) % 31) + 1)


def feriados(anos, extras=()):
    """Nacionais + Ceará + Fortaleza (+ extras do config.ini)."""
    s = set()
    for a in anos:
        for m, d in [(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25),
                     (3, 19), (3, 25), (4, 13), (8, 15)]:
            s.add(dt.date(a, m, d))
        p = pascoa(a)
        s.update({p - dt.timedelta(days=48), p - dt.timedelta(days=47), p - dt.timedelta(days=2),
                  p + dt.timedelta(days=60)})
    for x in extras:
        try:
            s.add(dt.date.fromisoformat(x))
        except ValueError:
            pass
    return s


# ================================================================ configuração
class Config:
    def __init__(self, caminho):
        if not os.path.exists(caminho):
            raise SystemExit(f"Não encontrei o arquivo de configuração: {caminho}")
        cp = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        cp.optionxform = str
        cp.read(caminho, encoding="utf-8")
        o = cp["odoo"]
        self.url = o.get("url", "").strip().rstrip("/")
        self.banco = o.get("banco", "").strip()
        self.login = o.get("login", "").strip()
        self.chave = o.get("chave_api", "").strip()
        c = cp["campos"] if cp.has_section("campos") else {}
        self.rot_status = c.get("status_tarefa", "Status da Tarefa").strip()
        self.rot_interno = c.get("prazo_interno", "Prazo Interno").strip()
        self.rot_oficial = c.get("prazo_oficial", "Prazo Oficial").strip()
        j = cp["jornada"] if cp.has_section("jornada") else {}
        self.inicio = j.get("inicio", "08:00").strip()
        self.fim = j.get("fim", "17:00").strip()
        self.almoco = j.get("almoco", "12:00-13:00").strip()
        self.capacidade = float(j.get("horas_por_dia", "8").replace(",", "."))
        self.fuso = float(j.get("fuso_horario", "-3").replace(",", "."))
        self.horas_dia_semana = [None] * 7  # seg..dom; None = usa horas_por_dia
        self.feriados_extras = lista(j.get("feriados_extras", ""))
        p = cp["mesa"] if cp.has_section("mesa") else {}
        self.porta = int(p.get("porta", "8020"))
        self.abrir_navegador = sim(p.get("abrir_navegador", "sim"))
        self.escritorio = [norm(x) for x in lista(p.get("projetos_escritorio", "ESCRITÓRIO, ESCRITORIO"))]
        self.copiar_marcadores = sim(p.get("copiar_marcadores", "nao"))
        self.guardar_no_odoo = sim(p.get("guardar_no_odoo", "sim"))
        a = cp["atualizacao"] if cp.has_section("atualizacao") else {}
        self.url_versoes = (a.get("endereco", "") or URL_VERSOES).strip()
        self.verificar_versoes = sim(a.get("verificar", "sim"))

    def cap(self, dia=None):
        """Horas de trabalho do dia (respeita o ajuste por dia da semana)."""
        if dia is not None:
            v = self.horas_dia_semana[dia.weekday()]
            if v is not None:
                return float(v)
        return self.capacidade

    def aplicar_ajustes(self, a):
        if not isinstance(a, dict):
            return
        if a.get("horas_por_dia") not in (None, ""):
            self.capacidade = float(a["horas_por_dia"])
        for k in ("inicio", "fim"):
            if re.fullmatch(r"\d{1,2}:\d{2}", str(a.get(k) or "")):
                setattr(self, k, a[k])
        if "almoco" in a:
            al = str(a.get("almoco") or "").strip()
            self.almoco = al if re.fullmatch(r"\d{1,2}:\d{2}-\d{1,2}:\d{2}", al) else ""
        if isinstance(a.get("dias"), list) and len(a["dias"]) == 7:
            self.horas_dia_semana = [None if v in (None, "") else float(v) for v in a["dias"]]

    def chave_ok(self):
        return bool(self.chave) and "COLE" not in self.chave.upper()

    def hm(self, s):
        h, m = (s.split(":") + ["0"])[:2]
        return int(h) + int(m) / 60

    @property
    def almoco_ini(self):
        return self.hm(self.almoco.split("-")[0]) if self.almoco else 0

    @property
    def almoco_fim(self):
        return self.hm(self.almoco.split("-")[1]) if self.almoco else 0


# ================================================================ cliente Odoo
class OdooErro(Exception):
    pass


class OdooTemporario(OdooErro):
    """Falha passageira (Odoo ocupado, limite de acessos, sem internet): vale tentar de novo depois."""


class Odoo:
    """API JSON-2 (Odoo 19+) com volta para a JSON-RPC antiga."""

    def __init__(self, cfg, timeout=60):
        self.cfg, self.timeout, self.modo, self.uid, self._id = cfg, timeout, None, None, 0

    def _post(self, url, corpo, cab):
        import painel
        return painel.post_odoo(url, corpo, cab, self.timeout, f"PROJECT/{VERSAO}")

    def _rpc(self, servico, metodo, args):
        self._id += 1
        r = self._post(f"{self.cfg.url}/jsonrpc", {"jsonrpc": "2.0", "method": "call", "id": self._id,
                                                   "params": {"service": servico, "method": metodo, "args": args}}, {})
        if isinstance(r, dict) and r.get("error"):
            e = r["error"]
            raise OdooErro((e.get("data") or {}).get("message") or e.get("message") or str(e))
        return r.get("result") if isinstance(r, dict) else r

    def chamar(self, modelo, metodo, args=None, **kw):
        """args = argumentos posicionais da API antiga; kw = nomes da JSON-2."""
        try:
            if self.modo in (None, "json2"):
                cab = {"Authorization": f"bearer {self.cfg.chave}"}
                if self.cfg.banco:
                    cab["X-Odoo-Database"] = self.cfg.banco
                try:
                    r = self._post(f"{self.cfg.url}/json/2/{modelo}/{metodo}", kw, cab)
                    self.modo = "json2"
                    return r
                except urllib.error.HTTPError as e:
                    texto = e.read().decode("utf-8", "replace")
                    if e.code == 404 and self.modo is None:
                        self.modo = "jsonrpc"
                    elif e.code == 401:
                        raise OdooErro("O Odoo recusou a chave de API. Gere uma nova e cole no config.ini.") from None
                    elif e.code == 403:
                        raise OdooErro(f"Sem permissão para '{modelo}.{metodo}' com este usuário.") from None
                    elif e.code == 429:
                        raise OdooTemporario("O Odoo está limitando os acessos agora (erro 429). Tente de novo em instantes.") from None
                    elif e.code in (502, 503, 504):
                        raise OdooTemporario(f"O Odoo está ocupado ou fora do ar agora (erro {e.code}). Tente de novo em instantes.") from None
                    else:
                        try:
                            msg = json.loads(texto).get("message") or texto
                        except Exception:
                            msg = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", texto)).strip()
                        raise OdooErro(f"O Odoo respondeu com erro ({e.code}) em {modelo}.{metodo}: {msg[:300]}") from None
            if not self.uid:
                if not self.cfg.login:
                    raise OdooErro("Este Odoo usa a API antiga: preencha 'login' no config.ini.")
                self.uid = self._rpc("common", "authenticate", [self.cfg.banco, self.cfg.login, self.cfg.chave, {}])
                if not self.uid:
                    raise OdooErro("Login ou chave recusados pelo Odoo.")
            # na API antiga, ids/vals vão como argumentos posicionais
            pos = list(args or [])
            resto = {k: v for k, v in kw.items() if k not in ("ids", "vals", "vals_list")}
            return self._rpc("object", "execute_kw", [self.cfg.banco, self.uid, self.cfg.chave, modelo, metodo, pos, resto])
        except urllib.error.URLError as e:
            raise OdooTemporario(f"Não consegui falar com {self.cfg.url}: {getattr(e, 'reason', e)}") from None
        except (TimeoutError, ConnectionError) as e:
            raise OdooTemporario(f"Não consegui falar com {self.cfg.url}: {e}") from None

    # atalhos que funcionam nas duas APIs
    def ler(self, modelo, dominio, campos, **kw):
        return self.chamar(modelo, "search_read", domain=dominio, fields=campos, **kw) or []

    def criar(self, modelo, vals_list):
        r = self.chamar(modelo, "create", args=[vals_list], vals_list=vals_list)
        return r if isinstance(r, list) else [r]

    def gravar(self, modelo, ids, vals):
        return self.chamar(modelo, "write", args=[ids, vals], ids=ids, vals=vals)

    def apagar(self, modelo, ids):
        return self.chamar(modelo, "unlink", [list(ids)], ids=list(ids))

    def nota(self, modelo, id_, corpo):
        try:
            self.chamar(modelo, "message_post", args=[[id_]], ids=[id_], body=corpo, message_type="comment",
                        subtype_xmlid="mail.mt_note")
        except OdooErro:
            pass  # a nota é um extra: não trava a ação

    def meu_uid(self):
        if self.uid:
            return self.uid
        r = self.ler("res.users", [["login", "=", self.cfg.login]], ["id", "name"], limit=1)
        if not r:
            raise OdooErro(f"Não achei o usuário com login '{self.cfg.login}'. Confira o login no config.ini.")
        self.uid = r[0]["id"]
        return self.uid


# ================================================================ a Mesa
class Mesa:
    def __init__(self, cfg, odoo, hoje=None):
        self.cfg, self.odoo = cfg, odoo
        self.trava = threading.RLock()
        self.desfazer_pilha = []
        self.campos = None
        self._hoje = hoje
        self.nome_usuario = ""
        try:
            with open(ARQ_AJUSTES, encoding="utf-8") as f:
                self.cfg.aplicar_ajustes(json.load(f))
        except (OSError, ValueError):
            pass

    # ---------- tempo (Odoo guarda em UTC)
    def hoje(self):
        return self._hoje or (utcnow() + dt.timedelta(hours=self.cfg.fuso)).date()

    def agora_local(self):
        return utcnow() + dt.timedelta(hours=self.cfg.fuso)

    def para_utc(self, dia, hora):
        base = dt.datetime.combine(dia, dt.time()) + dt.timedelta(hours=hora)
        return (base - dt.timedelta(hours=self.cfg.fuso)).strftime("%Y-%m-%d %H:%M:%S")

    def de_utc(self, valor):
        if not valor:
            return None
        s = str(valor)
        if len(s) == 10:  # campo date
            return dt.datetime.fromisoformat(s + " 00:00:00")
        return dt.datetime.fromisoformat(s[:19]) + dt.timedelta(hours=self.cfg.fuso)

    def fer(self, pessoal=True):
        """Dias sem expediente: feriados + dias do escritório + (pessoal=True) as suas folgas de dia inteiro."""
        a = self.hoje().year
        base = feriados(range(a - 2, a + 3), self.cfg.feriados_extras)
        dias = self.folgas_coletivas().get("dias", {})
        r = base | {dt.date.fromisoformat(k) for k, v in dias.items() if v["tipo"] == "sem"}
        if pessoal:
            r |= {dt.date.fromisoformat(k) for k in self.folgas_minhas()["dias"]}
        return r

    def parciais(self, pessoal=True):
        """Dias de meio expediente: {AAAA-MM-DD: horas de trabalho} (do escritório e, se pessoal=True, as suas)."""
        r = {k: v["horas"] for k, v in self.folgas_coletivas().get("dias", {}).items() if v["tipo"] == "meio"}
        if pessoal:
            for k, h in self.folgas_minhas()["parciais"].items():
                r[k] = min(h, r.get(k, h))
        return r

    def folgas_minhas(self, forcar=False):
        """Suas folgas individuais (cadastro de funcionário no Odoo), guardadas por 10 minutos."""
        import time as _t
        c = getattr(self, "_fm", None)
        if c and not forcar and _t.time() - c[0] < 600:
            return c[1]
        r = {"dias": {}, "parciais": {}, "nomes": {}}
        try:
            uid = self.odoo.meu_uid()
            j = self.jornadas([uid]).get(uid, {})
            par = j.get("parciais", {})
            for k, nome in (j.get("folgas") or {}).items():
                r["nomes"][k] = nome
                if k in par:
                    r["parciais"][k] = par[k]
                else:
                    r["dias"][k] = nome
        except Exception:  # noqa: BLE001
            pass
        self._fm = (_t.time(), r)
        return r

    # ---------- feriados e dias sem expediente: folgas coletivas do horário de trabalho no Odoo
    def _horas_fora(self, d, h0, h1):
        """Horas de trabalho do dia d que caem dentro de [h0, h1] (pula o almoço)."""
        j0, j1 = self.cfg.hm(self.cfg.inicio), self.cfg.hm(self.cfg.fim)
        a0, a1 = self.cfg.almoco_ini, self.cfg.almoco_fim
        ini, fim = max(h0, j0), min(h1, j1)
        if fim <= ini:
            return 0.0
        tot = fim - ini
        if a1 > a0:
            tot -= max(0.0, min(fim, a1) - max(ini, a0))
        return tot

    def folgas_coletivas(self, forcar=False):
        import time as _t
        cache = getattr(self, "_folgas", None)
        if cache and not forcar and _t.time() - cache[0] < 600:
            return cache[1]
        r = {"dias": {}, "lista": []}
        try:
            hoje = self.hoje()
            a = self.para_utc(hoje - dt.timedelta(days=400), 0)
            b = self.para_utc(hoje + dt.timedelta(days=800), 0)
            regs = self.odoo.ler("resource.calendar.leaves", [["resource_id", "=", False], ["date_to", ">=", a], ["date_from", "<=", b]],
                                 ["name", "date_from", "date_to"])
            for x in sorted(regs, key=lambda x: x.get("date_from") or ""):
                ini, fim = self.de_utc(x["date_from"]), self.de_utc(x["date_to"])
                if not ini or not fim:
                    continue
                d = ini.date()
                tipo_geral, horas_geral = "sem", 0.0
                while d <= fim.date():
                    h0 = (ini.hour + ini.minute / 60) if d == ini.date() else 0.0
                    h1 = (fim.hour + fim.minute / 60) if d == fim.date() else 24.0
                    cap = self.cfg.cap(d)
                    fora = self._horas_fora(d, h0, h1)
                    trab = round(max(0.0, cap - fora), 2)
                    tipo = "sem" if trab <= 0.01 or (h0 <= 0.01 and h1 >= 23.9) else "meio"
                    if fora > 0.01 or d.weekday() >= 5 or tipo == "sem":
                        r["dias"][d.isoformat()] = {"nome": x.get("name") or "Sem expediente", "tipo": tipo,
                                                    "horas": 0.0 if tipo == "sem" else trab, "id": x["id"]}
                        if tipo == "meio":
                            tipo_geral, horas_geral = "meio", trab
                    d += dt.timedelta(days=1)
                r["lista"].append({"id": x["id"], "nome": x.get("name") or "Sem expediente", "de": ini.date().isoformat(),
                                   "ate": fim.date().isoformat(), "tipo": tipo_geral, "horas": horas_geral})
        except Exception as e:  # noqa: BLE001
            r["erro"] = str(e)
        self._folgas = (_t.time(), r)
        return r

    def lista_feriados(self):
        f = self.folgas_coletivas(forcar=True)
        a = self.hoje().year
        lim = self.hoje() - dt.timedelta(days=31)
        padrao = sorted(d for d in feriados([a, a + 1], self.cfg.feriados_extras) if d >= lim)
        pessoais = []
        try:
            regs = self.odoo.ler("resource.calendar.leaves", [["resource_id", "!=", False],
                                                               ["date_to", ">=", self.para_utc(lim, 0)]],
                                 ["name", "date_from", "date_to", "resource_id"])
            for x in sorted(regs, key=lambda x: x.get("date_from") or ""):
                ini, fim = self.de_utc(x["date_from"]), self.de_utc(x["date_to"])
                if not ini or not fim:
                    continue
                parcial = ini.date() == fim.date() and (fim - ini).total_seconds() < 20 * 3600
                pessoais.append({"id": x["id"], "nome": x.get("name") or "Folga", "pessoa": m2o(x.get("resource_id"))[1],
                                 "de": ini.date().isoformat(), "ate": fim.date().isoformat(), "tipo": "meio" if parcial else "sem",
                                 "horas": round(max(0.0, self.cfg.cap(ini.date()) - self._horas_fora(ini.date(), ini.hour + ini.minute / 60,
                                                                                                    fim.hour + fim.minute / 60)), 2) if parcial else 0})
        except Exception:  # noqa: BLE001
            pass
        return {"odoo": [x for x in f["lista"] if x["ate"] >= lim.isoformat()], "erro": f.get("erro"),
                "padrao": [d.isoformat() for d in padrao], "pessoais": pessoais, "pode_outros": self._gerente_algum()}

    # Cargos (cadastro de funcionários do Odoo) que editam os prazos de todos os projetos:
    # direção, gerência de projetos e coordenação de projetos. Precisa começar pelo cargo:
    # "Gerente Administrativo" e "Assistente da Diretoria" não entram.
    CARGO_GESTOR = re.compile(r"^(diretora?|direcao|diretoria)\b|^(gerente|gerencia|coordenadora?|coordenacao|coord\.?)(\s.*)?\bprojetos?\b")

    def cargo(self):
        """Meu cargo no Odoo. Guardado por 30 minutos; se a leitura falhar, tenta de novo na próxima."""
        agora = utcnow()
        c = getattr(self, "_cargo", None)
        if not c or (agora - c[0]).total_seconds() > 1800:
            e = self._eu_funcionario()
            if not e:
                return ""
            c = self._cargo = (agora, str(e.get("job_title") or m2o(e.get("job_id"))[1] or "").strip())
        return c[1]

    def gestor(self):
        """Pelo cargo: edita os prazos de qualquer projeto."""
        return bool(self.CARGO_GESTOR.search(norm(self.cargo())))

    def _gerente_algum(self):
        """Gestor pelo cargo, ou gerente de pelo menos um projeto: pode marcar folga para outra pessoa."""
        if self.gestor():
            return True
        try:
            return bool(self.odoo.ler("project.project", [["user_id", "=", self.odoo.meu_uid()]], ["id"], limit=1))
        except OdooErro:
            return False

    def _recurso_de(self, uid):
        """Recurso (resource.resource) da pessoa no Odoo: é nele que a folga individual fica presa."""
        r = self.odoo.ler("resource.resource", [["user_id", "=", int(uid)]], ["id", "name", "calendar_id"], limit=1)
        if not r:
            raise OdooErro("Não achei essa pessoa nos Recursos do Odoo (ela precisa ser funcionária com usuário).")
        return r[0]["id"], r[0].get("name") or "", m2o(r[0].get("calendar_id"))[0]

    def _campos_folga(self, vals_list):
        """Manda só os campos que existem no Odoo de vocês (time_type, por ex., só existe com o módulo de Folgas)."""
        if not hasattr(self, "_cf_folga"):
            try:
                self._cf_folga = set(self.odoo.chamar("resource.calendar.leaves", "fields_get", attributes=["type"]))
            except Exception:  # noqa: BLE001
                self._cf_folga = None
        out = []
        for v in vals_list:
            v = dict(v)
            if self._cf_folga and "time_type" in self._cf_folga:
                v.setdefault("time_type", "leave")
            if self._cf_folga:
                v = {k: x for k, x in v.items() if k in self._cf_folga}
            out.append(v)
        return out

    def salvar_feriado(self, d):
        with self.trava:
            nome = " ".join(str(d.get("nome") or "").split())[:80] or "Sem expediente"
            de = dt.date.fromisoformat(d["de"])
            ate = dt.date.fromisoformat(d.get("ate") or d["de"])
            if ate < de:
                de, ate = ate, de
            if (ate - de).days > 60:
                return {"ok": False, "msg": "Período longo demais (no máximo 60 dias)."}
            tipo = "meio" if d.get("tipo") == "meio" else "sem"
            base = {"resource_id": False}
            quem = None
            if d.get("pessoa"):
                pessoa = int(d["pessoa"])
                if pessoa != self.odoo.meu_uid() and not self._gerente_algum():
                    return {"ok": False, "msg": "Só gerentes de projeto marcam folga para outra pessoa."}
                rid, quem, cal = self._recurso_de(pessoa)
                base = {"resource_id": rid, **({"calendar_id": cal} if cal else {})}
                if nome == "Sem expediente":
                    nome = "Folga"
            vals_list = []
            if tipo == "sem":
                vals_list.append({"name": nome, "date_from": self.para_utc(de, 0), "date_to": self.para_utc(ate, 23 + 59 / 60), **base})
            else:
                horas = max(0.5, min(float(d.get("horas") or 4), 12))
                dia = de
                while dia <= ate:
                    j0, j1 = self.cfg.hm(self.cfg.inicio), self.cfg.hm(self.cfg.fim)
                    a0, a1 = self.cfg.almoco_ini, self.cfg.almoco_fim
                    corte = j0 + horas + ((a1 - a0) if a1 > a0 and j0 + horas > a0 else 0)
                    if corte < j1:
                        vals_list.append({"name": nome, "date_from": self.para_utc(dia, corte), "date_to": self.para_utc(dia, j1), **base})
                    dia += dt.timedelta(days=1)
            if not vals_list:
                return {"ok": False, "msg": "Com essas horas o dia fica completo; nada a marcar."}
            try:
                vals_list = self._campos_folga(vals_list)
                ids = self.odoo.criar("resource.calendar.leaves", vals_list)
            except OdooErro as e:
                if "calendar" not in str(e).lower():
                    raise OdooErro(f"O Odoo não aceitou cadastrar o dia: {e}") from None
                uid = self.odoo.meu_uid()
                us = self.odoo.ler("res.users", [["id", "=", uid]], ["company_id"])
                comp = m2o(us[0].get("company_id"))[0] if us else None
                cal = self.odoo.ler("res.company", [["id", "=", comp]], ["resource_calendar_id"]) if comp else []
                cid = m2o(cal[0].get("resource_calendar_id"))[0] if cal else None
                ids = self.odoo.criar("resource.calendar.leaves", self._campos_folga([{"calendar_id": cid, **v} for v in vals_list]))
            self.empilhar("marcar feriado", [{"tipo": "apagar", "modelo": "resource.calendar.leaves", "ids": ids}])
            self.registrar("feriado", {"nome": nome, "de": de.isoformat(), "ate": ate.isoformat(), "tipo": tipo, "pessoa": quem})
            self.folgas_coletivas(forcar=True)
            self._fm = None
            return {"ok": True, "msg": f"{nome} de {quem} marcada no Odoo" if quem else f"{nome} marcado no calendário"}

    def remover_feriado(self, fid):
        with self.trava:
            r = self.odoo.ler("resource.calendar.leaves", [["id", "=", int(fid)]],
                              ["name", "date_from", "date_to", "resource_id", "calendar_id"])
            if not r:
                return {"ok": False, "msg": "Esse dia não está mais cadastrado."}
            x = r[0]
            rid = m2o(x.get("resource_id"))[0] if x.get("resource_id") else None
            if rid:
                try:
                    eu = self._recurso_de(self.odoo.meu_uid())[0]
                except OdooErro:
                    eu = None
                if rid != eu and not self._gerente_algum():
                    return {"ok": False, "msg": "Só gerentes de projeto removem folga de outra pessoa."}
            self.odoo.apagar("resource.calendar.leaves", [x["id"]])
            volta = {"name": x["name"], "date_from": x["date_from"], "date_to": x["date_to"], "resource_id": rid or False}
            if rid and x.get("calendar_id"):
                volta["calendar_id"] = m2o(x.get("calendar_id"))[0]
            self.empilhar("remover feriado", [{"tipo": "criar", "modelo": "resource.calendar.leaves", "vals_list": [volta]}])
            self.registrar("remover feriado", {"nome": x["name"]})
            self.folgas_coletivas(forcar=True)
            self._fm = None
            return {"ok": True, "msg": f"Removido do calendário: {x['name']}"}

    # ---------- horário de trabalho e folgas de cada pessoa (Odoo: cadastro de funcionários)
    def jornadas(self, uids, desde=None):
        padrao = [self.cfg.capacidade] * 5 + [0.0, 0.0]
        r = {u: {"cap": list(padrao), "fonte": "padrao", "folgas": {}, "parciais": {}} for u in uids}
        if not uids:
            return r
        try:
            emps = self.odoo.ler("hr.employee.public", [["user_id", "in", list(uids)]], ["user_id", "resource_calendar_id", "name"])
            por_cal = {}
            for e in emps:
                cid = m2o(e.get("resource_calendar_id"))[0]
                uid = m2o(e.get("user_id"))[0]
                if cid and uid in r:
                    por_cal.setdefault(cid, []).append(uid)
            if por_cal:
                att = self.odoo.ler("resource.calendar.attendance", [["calendar_id", "in", list(por_cal)]],
                                    ["calendar_id", "dayofweek", "hour_from", "hour_to", "day_period"])
                horas = {}
                for a in att:
                    if a.get("day_period") == "lunch":
                        continue
                    cid = m2o(a.get("calendar_id"))[0]
                    hs = horas.setdefault(cid, [0.0] * 7)
                    hs[int(a.get("dayofweek") or 0)] += float(a.get("hour_to") or 0) - float(a.get("hour_from") or 0)
                for cid, us in por_cal.items():
                    if cid in horas:
                        for u in us:
                            r[u]["cap"] = [round(h, 2) for h in horas[cid]]
                            r[u]["fonte"] = "odoo"
            nome_uid = {norm(e.get("name") or ""): m2o(e.get("user_id"))[0] for e in emps}
            hoje = self.hoje()
            lv = self.odoo.ler("resource.calendar.leaves", [["resource_id", "!=", False],
                                                             ["date_to", ">=", self.para_utc(min(hoje - dt.timedelta(days=60), desde or hoje), 0)],
                                                             ["date_from", "<=", self.para_utc(hoje + dt.timedelta(days=240), 0)]],
                               ["resource_id", "name", "date_from", "date_to"])
            for x in lv:
                uid = nome_uid.get(norm(m2o(x.get("resource_id"))[1] or ""))
                if uid not in r:
                    continue
                ini, fim = self.de_utc(x["date_from"]), self.de_utc(x["date_to"])
                d = ini.date()
                if d == fim.date() and (fim - ini).total_seconds() < 20 * 3600:
                    # folga de parte do dia: a pessoa ainda trabalha o resto
                    fora = self._horas_fora(d, ini.hour + ini.minute / 60, fim.hour + fim.minute / 60)
                    resta = round(max(0.0, self.cfg.cap(d) - fora), 2)
                    if resta > 0.01:
                        r[uid]["parciais"][d.isoformat()] = min(resta, r[uid]["parciais"].get(d.isoformat(), 99))
                        r[uid]["folgas"][d.isoformat()] = x.get("name") or "Folga"
                        continue
                while d <= fim.date():
                    r[uid]["folgas"][d.isoformat()] = x.get("name") or "Folga"
                    r[uid]["parciais"].pop(d.isoformat(), None)
                    d += dt.timedelta(days=1)
        except Exception as e:  # noqa: BLE001
            for v in r.values():
                v["aviso"] = str(e)
        return r

    # ---------- marcos do projeto (project.milestone): data do cliente + prazo interno opcional
    def _campos_marco(self):
        if not getattr(self, "_cm", None):
            import painel
            f = self.odoo.chamar("project.milestone", "fields_get", attributes=["string", "type", "selection"]) or {}
            self._cm = (set(f), painel.achar_campo(f, "Prazo interno"))
            # campos do Studio "Etapa" (seleção ou texto) e "Palavras-chave" (texto), achados pelo rótulo
            def achar(rotulos, tipos):
                alvos = {norm(r) for r in rotulos}
                c = [n for n, a in f.items() if norm(a.get("string")) in alvos and a.get("type") in tipos]
                c.sort(key=lambda n: (not n.startswith("x_"), n))
                return c[0] if c else None
            et = achar(["Etapa"], ("selection", "char"))
            pc = achar(["Palavras-chave", "Palavras chave", "Palavras-chaves", "Palavras"], ("char", "text"))
            ext = {"etapa": et, "palavras": pc, "etapa_tipo": (f.get(et) or {}).get("type"), "de_valor": {}, "para_valor": {}}
            if et and ext["etapa_tipo"] == "selection":
                for valor, rotulo in (f[et].get("selection") or []):
                    t = self._etapa_de_texto(rotulo)
                    ext["de_valor"][valor] = t
                    ext["para_valor"].setdefault(t, valor)
            self._cm_ext = ext
        return self._cm

    @staticmethod
    def _etapa_de_texto(txt):
        n = norm(txt or "")
        if not n:
            return None
        if n.startswith("pre") or "forma" in n:
            return "preforma"
        if "execut" in n:
            return "executivo"
        if "revis" in n:
            return "revisao"
        return "outro"

    def _ext_marco(self):
        self._campos_marco()
        return self._cm_ext

    @staticmethod
    def _palavra_no_nome(palavra, nome):
        """'fundação' acha 'FUNDAÇÕES', 'bloco' acha 'BLOCOS'; expressões com espaço procuram o trecho inteiro."""
        def raiz(x):
            for suf in ("oes", "aes", "aos", "ao", "es", "s"):
                if x.endswith(suf) and len(x) - len(suf) >= 3:
                    return x[:-len(suf)]
            return x
        k = " ".join(re.sub(r"[^\w ]+", " ", norm(palavra or "")).split())
        n = " ".join(re.sub(r"[^\w ]+", " ", norm(nome or "")).split())
        if not k or not n:
            return False
        if " " in k:
            return k in n
        r = raiz(k)
        return any(w.startswith(r) for w in n.split())

    @staticmethod
    def _palavras(txt):
        return [w for w in (" ".join(x.split()) for x in re.split(r"[,;\n]+", str(txt or ""))) if w][:30]

    def _tipo_tarefa(self, estagio, nome):
        """Que tipo de marco a tarefa atende: revisao, preforma, executivo ou None (reunião, e-mail, fora das etapas)."""
        import painel
        n, st = norm(nome or ""), norm(estagio or "")
        if any(w in n for w in ("reuniao", "e-mail", "email", "e mail")):
            return None
        if "revis" in st or "revis" in n:
            return "revisao"
        if not hasattr(self, "_cfg_painel"):
            self._fase_projeto("x")
        pc = self._cfg_painel
        fase = painel.fase_do_estagio(pc, estagio) if (pc and pc.fases and estagio) else None
        if fase is None:
            m = re.match(r"^\s*etapa\s*0*([0-9]+)", estagio or "", re.I)
            num = int(m.group(1)) if m else None
            return None if num is None else ("preforma" if num <= 5 else "executivo" if num <= 8 else None)
        f = norm(fase)
        if f.startswith("inic") or f.startswith("conce") or f.startswith("pre"):
            return "executivo" if "execut" in f else "preforma"
        if "execut" in f:
            return "executivo"
        return None

    @staticmethod
    def _sugerir(tipo, marcos, nome="", motivo=False):
        """Marco pendente da etapa: o que tem uma palavra no nome da tarefa; senão o mais próximo sem palavras."""
        r = (None, None)
        if tipo:
            pend = sorted((m for m in marcos if m["tipo"] == tipo and not m["entregue"] and m["data"]), key=lambda m: m["data"])
            for m in pend:
                w = next((w for w in m.get("palavras") or [] if Mesa._palavra_no_nome(w, nome)), None)
                if w:
                    r = (m["id"], f"palavra {w.upper()}")
                    break
            else:
                livres = [m for m in pend if not m.get("palavras")]
                if livres:
                    r = (livres[0]["id"], None)
                elif pend:
                    r = (None, "nenhuma palavra dos marcos bate")
        return r if motivo else r[0]

    def _ler_marcos(self, pid):
        import painel
        campos, ci = self._campos_marco()
        ex = self._cm_ext
        fs = [f for f in ("name", "deadline", "is_reached", "reached_date", "project_id", ci, ex["etapa"], ex["palavras"]) if f and f in campos]
        r = []
        for m in self.odoo.ler("project.milestone", [["project_id", "=", int(pid)]], fs):
            etapa = None
            if ex["etapa"] and m.get(ex["etapa"]):
                v = m[ex["etapa"]]
                etapa = ex["de_valor"].get(v) if ex["etapa_tipo"] == "selection" else self._etapa_de_texto(v)
            r.append({"id": m["id"], "nome": (m.get("name") or "").strip(), "etapa": etapa,
                      "palavras": self._palavras(m.get(ex["palavras"])) if ex["palavras"] else [],
                      "tipo": etapa or painel.tipo_marco(m.get("name")),
                      "sigla": painel.sigla_marco(m.get("name")), "data": m.get("deadline") or None,
                      "interno": (m.get(ci) or None) if ci else None, "entregue": bool(m.get("is_reached")),
                      "entregue_em": m.get("reached_date") or None, "feitas": 0, "total": 0, "sem_data": 0})
        r.sort(key=lambda m: (m["data"] or "9999", m["id"]))
        return r

    def marcos_projeto(self, pid):
        c = self.preparar()
        pid = int(pid)
        pr = self.odoo.ler("project.project", [["id", "=", pid]], ["name", "user_id"])
        if not pr:
            raise OdooErro("Projeto não encontrado.")
        uid = self.odoo.meu_uid()
        marcos = self._ler_marcos(pid)
        por_id = {m["id"]: m for m in marcos}
        cs = [f for f in ("name", "stage_id", "state", "milestone_id", c["fim"], c.get("ini")) if f]
        sem = []
        for t in self.odoo.ler("project.task", [["project_id", "=", pid], ["state", "!=", CANCELADO]], cs, limit=2000):
            feita = t.get("state") == FEITO
            mid = m2o(t.get("milestone_id"))[0] if t.get("milestone_id") else None
            if mid in por_id:
                m = por_id[mid]
                m["total"] += 1
                m["feitas"] += 1 if feita else 0
                m["sem_data"] += 1 if (not feita and not t.get(c["fim"])) else 0
            elif not feita:
                est = m2o(t.get("stage_id"))[1]
                tipo = self._tipo_tarefa(est, t.get("name"))
                sug, porque = self._sugerir(tipo, marcos, t.get("name") or "", motivo=True)
                motivo = (porque if porque else "reunião ou e-mail" if tipo is None and any(w in norm(t.get("name") or "") for w in ("reuniao", "email", "e-mail"))
                          else "estágio de revisão" if tipo == "revisao" and "revis" in norm(est)
                          else "nome “REVISÃO” (exceção)" if tipo == "revisao"
                          else "pela etapa" if sug else "não se encaixa" if tipo is None else "sem marco desse tipo pendente")
                sem.append({"id": t["id"], "nome": t.get("name") or "", "estagio": est, "sugerido": sug, "motivo": motivo})
        ger = m2o(pr[0].get("user_id"))
        return {"projeto": {"id": pid, "nome": pr[0]["name"], "gerente": ger[1], "gerente_id": ger[0]},
                "pode_editar": ger[0] == uid or self.gestor(), "cargo": self.cargo(), "tem_interno": bool(self._campos_marco()[1]),
                "tem_etapa": bool(self._cm_ext["etapa"]), "tem_palavras": bool(self._cm_ext["palavras"]),
                "marcos": marcos, "sem_marco": sem}

    def _gerente_ou_erro(self, pid):
        pr = self.odoo.ler("project.project", [["id", "=", int(pid)]], ["user_id"])
        dono = m2o(pr[0].get("user_id"))[0] if pr else None
        if not pr or (dono != self.odoo.meu_uid() and not self.gestor()):
            raise OdooErro("Só o gerente do projeto, a direção, a gerência e a coordenação de projetos alteram os marcos. "
                           f"Seu cargo no Odoo: {self.cargo() or 'não informado'}.")
        return dono == self.odoo.meu_uid()

    def salvar_marcos(self, pid, marcos, remover=()):
        with self.trava:
            pid = int(pid)
            meu = self._gerente_ou_erro(pid)
            campos, ci = self._campos_marco()
            ex = self._cm_ext
            antes = {m["id"]: m for m in self._ler_marcos(pid)}

            def extra(etapa, palavras):
                v = {}
                if ex["etapa"]:
                    if ex["etapa_tipo"] == "selection":
                        v[ex["etapa"]] = ex["para_valor"].get(etapa) or False if etapa else False
                    else:
                        v[ex["etapa"]] = {"preforma": "Pré-forma", "executivo": "Executivo", "revisao": "Revisão",
                                          "outro": "Outra"}.get(etapa) or False
                if ex["palavras"]:
                    v[ex["palavras"]] = ", ".join(self._palavras(palavras if isinstance(palavras, str) else ", ".join(palavras or []))) or False
                return v
            desfaz, novos, n = [], [], 0
            for m in marcos:
                nome = " ".join(str(m.get("nome") or "").split())[:80]
                if not nome or not m.get("data"):
                    raise OdooErro("Cada marco precisa de nome e data do cliente.")
                vals = {"name": nome, "deadline": m["data"], "is_reached": bool(m.get("entregue"))}
                if ci:
                    vals[ci] = m.get("interno") or False
                if "etapa" in m or "palavras" in m:
                    vals.update(extra(m.get("etapa") or None, m.get("palavras") or ""))
                if m.get("id") and int(m["id"]) in antes:
                    a = antes[int(m["id"])]
                    velho = {"name": a["nome"], "deadline": a["data"] or False, "is_reached": a["entregue"]}
                    if ci:
                        velho[ci] = a["interno"] or False
                    velho.update(extra(a["etapa"], a["palavras"]))
                    if any(velho.get(k) != v for k, v in vals.items()):
                        self.odoo.gravar("project.milestone", [a["id"]], vals)
                        desfaz.append({"tipo": "write", "modelo": "project.milestone", "ids": [a["id"]], "vals": velho})
                        n += 1
                elif not m.get("id"):
                    novos.append({**vals, "project_id": pid})
            if novos:
                ids = self.odoo.criar("project.milestone", novos)
                desfaz.append({"tipo": "apagar", "modelo": "project.milestone", "ids": list(ids)})
                n += len(novos)
            rem = [int(x) for x in (remover or []) if int(x) in antes]
            if rem:
                ligadas = self.odoo.ler("project.task", [["milestone_id", "in", rem]], ["milestone_id"], limit=5000)
                self.odoo.apagar("project.milestone", rem)
                vl = []
                for x in rem:
                    a = antes[x]
                    v = {"name": a["nome"], "deadline": a["data"] or False, "is_reached": a["entregue"], "project_id": pid}
                    if ci:
                        v[ci] = a["interno"] or False
                    v.update(extra(a["etapa"], a["palavras"]))
                    vl.append(v)
                desfaz.append({"tipo": "criar", "modelo": "project.milestone", "vals_list": vl})
                n += len(rem)
                if ligadas:
                    self.registrar("marcos: tarefas soltas", {"tarefas": [t["id"] for t in ligadas]})
            if "allow_milestones" in self._campos_proj_set():
                try:
                    pr = self.odoo.ler("project.project", [["id", "=", pid]], ["allow_milestones"])
                    if pr and not pr[0].get("allow_milestones"):
                        self.odoo.gravar("project.project", [pid], {"allow_milestones": True})
                except OdooErro:
                    pass
            if not n:
                return {"ok": True, "msg": "Nada mudou nos marcos"}
            if not meu:   # prazo mexido por quem não é o gerente responsável: fica registrado no projeto
                try:
                    self.odoo.nota("project.project", pid, f"Prazos (marcos) alterados por {self.nome_usuario or 'um gestor'} "
                                                          f"({self.cargo()}) pelo PROJECT: {n} {'mudança' if n == 1 else 'mudanças'}.")
                except OdooErro:
                    pass
            self.empilhar("marcos", desfaz)
            self.registrar("marcos", {"projeto": pid, "mudancas": n})
            return {"ok": True, "msg": f"Marcos salvos no Odoo ({n} {'mudança' if n == 1 else 'mudanças'})"}

    def _campos_proj_set(self):
        if not getattr(self, "_cps", None):
            try:
                self._cps = set(self.odoo.chamar("project.project", "fields_get", attributes=["type"]) or {})
            except OdooErro:
                self._cps = set()
        return self._cps

    def vincular_marcos(self, pares):
        with self.trava:
            pares = [(int(p["id"]), int(p["marco"])) for p in pares if p.get("marco")]
            if not pares:
                return {"ok": False, "msg": "Nenhuma tarefa escolhida"}
            atuais = {t["id"]: t for t in self.odoo.ler("project.task", [["id", "in", [a for a, _ in pares]]], ["milestone_id", "project_id"])}
            desfaz, n = [], 0
            por_marco = {}
            for tid, mid in pares:
                t = atuais.get(tid)
                if not t or t.get("milestone_id"):
                    continue  # tarefa que já tem marco não é mexida
                por_marco.setdefault(mid, []).append(tid)
            for mid, ids in por_marco.items():
                self.odoo.gravar("project.task", ids, {"milestone_id": mid})
                desfaz.append({"tipo": "write", "ids": ids, "vals": {"milestone_id": False}})
                n += len(ids)
            if not n:
                return {"ok": False, "msg": "Essas tarefas já têm marco"}
            self.empilhar("vincular marcos", desfaz)
            self.registrar("vincular marcos", {"tarefas": n})
            return {"ok": True, "msg": f"{n} tarefa{'s' if n > 1 else ''} ligada{'s' if n > 1 else ''} aos marcos"}

    def marco_sugerido(self, pid, estagio_id=None, nome=""):
        marcos = self._ler_marcos(int(pid))
        est = ""
        if estagio_id:
            r = self.odoo.ler("project.task.type", [["id", "=", int(estagio_id)]], ["name"])
            est = r[0]["name"] if r else ""
        tipo = self._tipo_tarefa(est, nome)
        return {"marcos": [m for m in marcos if not m["entregue"]], "sugerido": self._sugerir(tipo, marcos, nome), "tipo": tipo}

    # ---------- montar scrum (semana da equipe)
    def _fase_projeto(self, estagio):
        """Fase do Escritório do estágio do projeto; None quando não está em andamento
        (fora das fases, em Entrega, concluído, Stand-by, Suspensos, Estudos, Cancelados…)."""
        if not estagio:
            return None
        if not hasattr(self, "_cfg_painel"):
            try:
                import painel
                self._cfg_painel = painel.Config(ARQ_CONFIG)
            except BaseException:  # noqa: BLE001
                self._cfg_painel = None
        pc = self._cfg_painel
        if pc is None or not pc.fases:
            return "Em andamento" if self.situacao_projeto(estagio) == "ativo" else None
        import painel
        fase = painel.fase_do_estagio(pc, estagio)
        if not fase or painel.norm(fase) in pc.fases_sem_atraso or painel.codigo_estagio(estagio) in pc.estagios_concluidos:
            # já entregue, mas em revisão (ex.: ETAPA 10: REVISÃO PÓS-EXECUTIVO): ainda pode ter demanda
            if fase and "revisao" in painel.norm(estagio) and painel.codigo_estagio(estagio) not in pc.estagios_concluidos:
                return "Revisão"
            return None
        return fase

    def _scrum_dominios(self):
        """O que ainda precisa ser planejado no Montar scrum: aberto e sem data, sem pessoa ou com a data vencida."""
        c, hoje = self.preparar(), self.hoje()
        ab = [["state", "not in", [FEITO, CANCELADO]]]
        return {"sem_data": ab + [[c["fim"], "=", False]] + ([[c["ini"], "=", False]] if c.get("ini") else []),
                "sem_pessoa": ab + [["user_ids", "=", False]],
                "atrasadas": ab + [[c["fim"], "<", self.para_utc(hoje, 0)]]}

    def scrum_projetos(self):
        """Projetos em andamento e em revisão de todo o escritório, com o número de atividades de cada um."""
        uid = self.odoo.meu_uid()
        projetos = []
        for p in self.odoo.ler("project.project", [], ["id", "name", "stage_id", "user_id", "partner_id"], limit=3000):
            fase = self._fase_projeto(m2o(p.get("stage_id"))[1] or "")
            if fase:
                projetos.append({"id": p["id"], "nome": p["name"], "fase": fase, "meu": m2o(p.get("user_id"))[0] == uid,
                                 "gerente_id": m2o(p.get("user_id"))[0], "gerente": m2o(p.get("user_id"))[1] or "", "cliente": m2o(p.get("partner_id"))[1] or ""})
        conta = {}
        if projetos:
            base = [["project_id", "in", [p["id"] for p in projetos]]]
            for dom in self._scrum_dominios().values():
                for t in self.odoo.ler("project.task", base + dom, ["project_id"]):
                    conta.setdefault(m2o(t.get("project_id"))[0], set()).add(t["id"])
        for p in projetos:
            p["n"] = len(conta.get(p["id"], ()))
        projetos.sort(key=lambda p: p["nome"])
        return {"projetos": projetos}

    def scrum_atividades(self, pid):
        """Lista única do projeto: primeiro as sem data, depois as datadas, da mais recente para a mais antiga."""
        cs, vistas = self.campos_tarefa(), {}
        for dom in self._scrum_dominios().values():
            for t in self.odoo.ler("project.task", [["project_id", "=", pid]] + dom, cs):
                vistas[t["id"]] = self.simplificar(t)
        ts = sorted(vistas.values(), key=lambda t: t["nome"])
        ts.sort(key=lambda t: t["dia"] or "9999", reverse=True)
        return {"projeto": pid, "tarefas": ts}

    def scrum(self, ini, pessoas=None):
        """A semana da equipe. Os projetos e as atividades da coluna da esquerda são lidos à parte."""
        self.preparar()
        usuarios = self.usuarios()
        validos = {u["id"] for u in usuarios}
        sel = [int(x) for x in (pessoas or []) if int(x) in validos] or [u["id"] for u in usuarios]
        fim = ini + dt.timedelta(days=7)
        tarefas = [t for t in self.ler_intervalo(ini, fim, pessoa="todos") if set(t["pessoas_ids"]) & set(sel)]
        hoje = self.hoje()
        fer = self.fer(pessoal=False)
        # horas já planejadas de cada pessoa nas próximas 13 semanas, para achar o próximo dia livre
        horizonte = hoje + dt.timedelta(days=91)
        carga = {str(u): {} for u in sel}
        for t in self.ler_intervalo(hoje, horizonte, pessoa=sel):
            if t["dia"] and t["dia"] >= hoje.isoformat():
                for u in set(t["pessoas_ids"]) & set(sel):
                    carga[str(u)][t["dia"]] = round(carga[str(u)].get(t["dia"], 0) + (t["horas"] or 0), 2)
        return {"ini": ini.isoformat(), "hoje": hoje.isoformat(), "usuarios": usuarios, "selecionadas": sel, "carga": carga,
                "jornadas": {str(k): v for k, v in self.jornadas(sel).items()},
                "tarefas": tarefas,
                "feriados": sorted(d.isoformat() for d in fer if min(ini, hoje) <= d < max(fim + dt.timedelta(days=7), horizonte)),
                "nomes_feriados": {k: v["nome"] for k, v in self.folgas_coletivas().get("dias", {}).items()},
                "parciais": self.parciais(pessoal=False)}

    def aplicar_scrum(self, ops, avisar=False):
        """ops = [{id, dia: 'AAAA-MM-DD' | None, pessoa: uid | None, de_pessoa: uid | None, horas: previstas novas | None}]"""
        with self.trava:
            c = self.preparar()
            ids = [int(o["id"]) for o in ops]
            if not ids:
                return {"ok": False, "msg": "Nenhuma mudança para aplicar"}
            brutas = self.ler_brutas(ids)
            chaves = [k for k in (c.get("ini"), c["fim"], c.get("status"), c.get("horas"), "user_ids") if k]
            antes = self.guardar_antes(brutas, chaves)
            eu = self.odoo.meu_uid()
            nomes = {u["id"]: u["nome"] for u in self.usuarios()}
            planejado, feitas = {}, 0
            for o in ops:
                t = brutas.get(int(o["id"]))
                if not t:
                    continue
                s = self.simplificar(t)
                donos = list(t.get("user_ids") or [])
                vals = {}
                horas = round(float(o.get("horas") or 0), 2)
                if horas and not 0 < horas <= 999:
                    raise OdooErro("Horas previstas inválidas.")
                if horas and c.get("horas"):
                    vals[c["horas"]] = horas
                pessoa = int(o["pessoa"]) if o.get("pessoa") else (donos[0] if donos else eu)
                if o.get("pessoa") and pessoa not in donos:
                    de = int(o["de_pessoa"]) if o.get("de_pessoa") else None
                    vals["user_ids"] = [[6, 0, [x for x in donos if x != de] + [pessoa]]]
                if o.get("dia"):
                    dia = dt.date.fromisoformat(o["dia"])
                    ocup = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(dia, exceto=ids, pessoa=pessoa) if x["fim"]]
                    ocup += planejado.get((pessoa, dia), [])
                    h0, h1 = self.encaixe(dia, horas or s["horas"] or self.cfg.capacidade, ocup)
                    planejado.setdefault((pessoa, dia), []).append(h1)
                    vals.update(self.vals_horario(dia, h0, h1))
                    vals.update(self.vals_status("Alocada"))
                else:
                    vals.update({c["fim"]: False, **({c["ini"]: False} if c.get("ini") else {}), **self.vals_status("Não Alocada")})
                self.odoo.gravar("project.task", [t["id"]], vals)
                feitas += 1
                if avisar:
                    quando = dt.date.fromisoformat(o["dia"]).strftime("%d/%m") if o.get("dia") else "sem data (backlog)"
                    self.odoo.nota("project.task", t["id"], f"Planejada por {self.nome_usuario or 'gerente'} para "
                                                             f"{nomes.get(pessoa, 'a equipe')} em {quando} (PROJECT · Montar scrum).")
            self.empilhar("montar scrum", antes)
            self.registrar("montar scrum", {"mudancas": feitas})
            return {"ok": True, "msg": f"{feitas} {'mudança aplicada' if feitas == 1 else 'mudanças aplicadas'} no Odoo"}

    def excluir(self, tid):
        with self.trava:
            r = self.odoo.ler("project.task", [["id", "=", int(tid)]], ["name"])
            if not r:
                return {"ok": False, "msg": "Tarefa não encontrada"}
            self.odoo.gravar("project.task", [int(tid)], {"active": False})
            self.empilhar("excluir tarefa", [{"tipo": "write", "ids": [int(tid)], "vals": {"active": True}}])
            self.registrar("excluir", {"id": int(tid), "nome": r[0]["name"]})
            return {"ok": True, "msg": f"Excluída: {r[0]['name']} (arquivada no Odoo)"}

    def util(self, d, fer=None):
        return d.weekday() < 5 and d not in (fer or self.fer())

    def proximo_util(self, d, fer=None):
        fer = fer or self.fer()
        d += dt.timedelta(days=1)
        while not self.util(d, fer):
            d += dt.timedelta(days=1)
        return d

    # ---------- campos do Odoo
    def preparar(self):
        if self.campos:
            return self.campos
        f = self.odoo.chamar("project.task", "fields_get", attributes=["string", "type", "selection"])
        c = {}
        c["ini"] = "planned_date_begin" if "planned_date_begin" in f else None
        c["fim"] = "date_deadline" if "date_deadline" in f else ("date_end" if "date_end" in f else None)
        c["fim_tipo"] = (f.get(c["fim"]) or {}).get("type", "datetime")
        c["horas"] = "allocated_hours" if "allocated_hours" in f else ("planned_hours" if "planned_hours" in f else None)
        c["gastas"] = "effective_hours" if "effective_hours" in f else None
        c["tags"] = "tag_ids" if "tag_ids" in f else None
        c["marco"] = "milestone_id" if "milestone_id" in f else None
        alvo = norm(self.cfg.rot_status)
        st = self.cfg.rot_status if self.cfg.rot_status in f else None
        if not st:
            cand = [n for n, a in f.items() if norm(a.get("string")) == alvo and a.get("type") == "selection"]
            cand.sort(key=lambda n: (not n.startswith("x_"), n))
            st = cand[0] if cand else None
        c["status"] = st
        c["status_valores"] = {}
        if st:
            for valor, rotulo in (f[st].get("selection") or []):
                c["status_valores"][norm(rotulo)] = valor
        if not c["fim"]:
            raise OdooErro("Não achei o campo de prazo/data da tarefa no Odoo.")
        uid = self.odoo.meu_uid()
        try:
            u = self.odoo.ler("res.users", [["id", "=", uid]], ["name"], limit=1)
            self.nome_usuario = u[0]["name"] if u else ""
        except OdooErro:
            pass
        self.campos = c
        return c

    def status_val(self, rotulo):
        return (self.campos or {}).get("status_valores", {}).get(norm(rotulo))

    def vals_status(self, rotulo):
        c = self.campos
        v = self.status_val(rotulo)
        return {c["status"]: v} if c.get("status") and v else {}

    def campos_tarefa(self):
        c = self.campos
        cs = ["id", "name", "project_id", "stage_id", "state", "user_ids", c["fim"]]
        for k in ("ini", "horas", "gastas", "status", "marco"):
            if c.get(k):
                cs.append(c[k])
        return cs

    # ---------- horas de uma tarefa
    def horas(self, t, ini, fim):
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*H\s*$", t.get("name") or "", re.I)
        if m:
            return float(m.group(1).replace(",", "."))
        c = self.campos
        if c.get("horas") and t.get(c["horas"]):
            return float(t[c["horas"]])
        if ini and fim and fim > ini:
            h = (fim - ini).total_seconds() / 3600
            if ini.date() == fim.date():
                a0, a1 = self.cfg.almoco_ini, self.cfg.almoco_fim
                hi, hf = ini.hour + ini.minute / 60, fim.hour + fim.minute / 60
                h -= max(0, min(hf, a1) - max(hi, a0))
                return round(h, 2)
        return 0.0

    def simplificar(self, t):
        c = self.campos
        ini = self.de_utc(t.get(c["ini"])) if c.get("ini") else None
        fim = self.de_utc(t.get(c["fim"]))
        if c["fim_tipo"] == "date" and fim:
            fim = fim.replace(hour=int(self.cfg.hm(self.cfg.fim)))
        pid, pnome = m2o(t.get("project_id"))
        sid, snome = m2o(t.get("stage_id"))
        codigo = (re.match(r"^\s*(\d{3,5})", pnome or "") or [None, ""])[1]
        dia = (ini or fim).date().isoformat() if (ini or fim) else None
        st_val = t.get(c["status"]) if c.get("status") else None
        st_rot = ""
        for rot, val in c.get("status_valores", {}).items():
            if val == st_val:
                st_rot = rot
        return {
            "id": t["id"], "nome": t.get("name") or "", "projeto_id": pid, "projeto": pnome, "codigo": codigo,
            "estagio": snome, "estagio_id": sid, "estado": t.get("state"),
            "pessoas_ids": list(t.get("user_ids") or []),
            "marco_id": (m2o(t.get(c["marco"]))[0] if c.get("marco") and t.get(c["marco"]) else None),
            "status": st_rot,
            "dia": dia,
            "dia_fim": fim.date().isoformat() if fim else None,
            "ini": ini.strftime("%H:%M") if ini else None,
            "fim": fim.strftime("%H:%M") if fim else None,
            "horas": self.horas(t, ini, fim),
            "gastas": round(float(t.get(c["gastas"]) or 0), 2) if c.get("gastas") else None,
        }

    # ---------- leitura
    def ler_intervalo(self, a, b, pessoa=None, projeto=None):
        """Tarefas com data em [a, b): suas (padrão), de uma pessoa, de todos ('todos') e/ou de um projeto."""
        c = self.preparar()
        uid = self.odoo.meu_uid()
        au, bu = self.para_utc(a, 0), self.para_utc(b, 0)
        cs = self.campos_tarefa()
        if pessoa == "todos":
            eu = [["project_id", "!=", False]]
        else:
            quem = list(pessoa) if isinstance(pessoa, (list, tuple)) else [int(pessoa) if pessoa else uid]
            eu = [["user_ids", "in", quem], ["project_id", "!=", False]]
        if projeto:
            eu = eu + [["project_id", "=", int(projeto)]]
        vistos, semana = set(), []
        consultas = []
        if c.get("ini"):
            consultas.append(eu + [[c["ini"], "<", bu], [c["fim"], ">=", au]])
            consultas.append(eu + [[c["ini"], "=", False], [c["fim"], ">=", au], [c["fim"], "<", bu]])
        else:
            consultas.append(eu + [[c["fim"], ">=", au], [c["fim"], "<", bu]])
        for dom in consultas:
            for t in self.odoo.ler("project.task", dom, cs):
                if t["id"] not in vistos and t.get("state") != CANCELADO:
                    vistos.add(t["id"])
                    semana.append(self.simplificar(t))
        return semana

    def ler_semana(self, ini):
        c = self.preparar()
        uid = self.odoo.meu_uid()
        cs = self.campos_tarefa()
        eu = [["user_ids", "in", [uid]], ["project_id", "!=", False]]
        semana = self.ler_intervalo(ini, ini + dt.timedelta(days=7))
        abertas = [self.simplificar(t) for t in self.odoo.ler(
            "project.task", eu + [["state", "not in", [FEITO, CANCELADO]]], cs)]
        hoje = self.hoje()
        sem_data = [t for t in abertas if not t["dia_fim"]]
        pend = [t for t in abertas if t["estado"] == PENDENTE]
        limite = (hoje - dt.timedelta(days=45)).isoformat()
        corte = min(ini, hoje).isoformat()
        atrasadas = [t for t in abertas if t["dia_fim"] and limite <= t["dia_fim"] < corte
                     and t["estado"] != PENDENTE]
        antigas = [t for t in abertas if t["dia_fim"] and t["dia_fim"] < corte and t["estado"] != PENDENTE]
        atrasadas = sorted(atrasadas, key=lambda t: t["dia_fim"], reverse=True)[:40]
        return {"semana": semana, "sem_data": sem_data, "pendencias": pend, "atrasadas": atrasadas,
                "n_antigas": len(antigas), "marcos": self._info_marcos(semana + sem_data + atrasadas + pend)}

    def _info_marcos(self, tarefas):
        """Marcos ligados às tarefas: {id: {nome, sigla, data, interno, entregue, projeto_id}} (para as etiquetas)."""
        ids = sorted({t["marco_id"] for t in tarefas if t.get("marco_id")})
        if not ids:
            return {}
        try:
            import painel
            campos, ci = self._campos_marco()
            fs = [f for f in ("name", "deadline", "is_reached", "project_id", ci) if f and f in campos]
            r = {}
            for m in self.odoo.ler("project.milestone", [["id", "in", ids]], fs):
                r[str(m["id"])] = {"nome": m.get("name") or "", "sigla": painel.sigla_marco(m.get("name")),
                                   "data": m.get("deadline") or None, "interno": (m.get(ci) or None) if ci else None,
                                   "entregue": bool(m.get("is_reached")), "projeto_id": m2o(m.get("project_id"))[0]}
            return r
        except Exception:  # noqa: BLE001
            return {}

    # ---------- fechar o dia: lançar as horas de hoje e concluir de uma vez
    def _lancado_hoje(self, dia=None):
        hoje = (dia or self.hoje()).isoformat()
        uid = self.odoo.meu_uid()
        r = {}
        try:
            for l in self.odoo.ler("account.analytic.line", [["user_id", "=", uid], ["date", "=", hoje]], ["task_id", "unit_amount"]):
                tid = m2o(l.get("task_id"))[0] if l.get("task_id") else None
                # horas sem tarefa entram na chave 0: contam no total do dia
                r[tid or 0] = round(r.get(tid or 0, 0) + float(l.get("unit_amount") or 0), 2)
        except OdooErro:
            pass
        return r

    def fechar_dia_dados(self, dia=None):
        self.preparar()
        hoje = dt.date.fromisoformat(dia) if dia else self.hoje()
        tarefas = [t for t in self.ler_intervalo(hoje, hoje + dt.timedelta(days=1)) if t["dia"] == hoje.isoformat()]
        lanc = self._lancado_hoje(hoje)
        cr = self.crono() or {}
        rodando = 0.0
        if cr.get("inicio"):
            rodando = round((utcnow() - dt.datetime.fromisoformat(cr["inicio"])).total_seconds() / 3600, 2)
        itens = []
        for t in tarefas:
            if t["estado"] == CANCELADO:
                continue
            cron = rodando if cr.get("id") == t["id"] else 0.0
            itens.append({"id": t["id"], "nome": t["nome"], "projeto_id": t["projeto_id"], "codigo": t["codigo"],
                          "planejadas": t["horas"], "lancadas": lanc.get(t["id"], 0.0), "cronometro": cron,
                          "feita": t["estado"] == FEITO})
        return {"dia": hoje.isoformat(), "itens": itens, "total_lancado": round(sum(lanc.values()), 2),
                "capacidade": self._capacidades([self.odoo.meu_uid()], hoje)[self.odoo.meu_uid()](hoje)}

    def fechar_dia(self, itens, dia=None, sobra=None, extra=None):
        """itens = [{id, horas (total do dia), concluir: bool}] — lança só o que falta e conclui; o resto vai para o próximo dia útil.
        sobra = "pendente" guarda o dia para lançar depois; extra = {id, horas} lança a sobra em tarefa que não era do dia."""
        feitos, horas_tot, adiadas = 0, 0.0, []
        hoje = dt.date.fromisoformat(dia) if dia else self.hoje()
        for it in itens:
            tid = int(it["id"])
            if self.crono() and self.crono().get("id") == tid:
                with self.trava:
                    self.parar_crono(se_for=tid)
        lanc = self._lancado_hoje(hoje)
        for it in itens:
            tid = int(it["id"])
            try:
                h = float(str(it.get("horas") or 0).replace(",", ".").replace("h", ""))
            except ValueError:
                h = 0.0
            falta = round(h - lanc.get(tid, 0.0), 2)
            if falta > 0.01:
                self.lancar_horas(tid, falta, hoje.isoformat())
                horas_tot += falta
            if it.get("concluir") and not it.get("feita"):
                self.concluir(tid)
                feitos += 1
            elif not it.get("concluir") and not it.get("feita"):
                adiadas.append(tid)
        if adiadas:
            prox = max(hoje + dt.timedelta(days=1), self.hoje())
            while prox.weekday() >= 5 or prox in self.fer():
                prox += dt.timedelta(days=1)
            self.mover([{"id": t, "dia": prox.isoformat()} for t in adiadas], "PROJECT (fechar o dia)")
        if extra and extra.get("id"):
            h = float(extra.get("horas") or 0)
            if h > 0.01:
                self.lancar_horas(int(extra["id"]), h, hoje.isoformat())
                horas_tot += h
        self.marcar_horas_pend(hoje.isoformat(), sobra == "pendente")
        partes = []
        if horas_tot:
            partes.append(f"{fmt_h(horas_tot)} lançadas")
        if feitos:
            partes.append(f"{feitos} concluída{'s' if feitos > 1 else ''}")
        if adiadas:
            partes.append(f"{len(adiadas)} para o próximo dia útil")
        if sobra == "pendente":
            partes.append("horas que faltaram ficaram pendentes")
        return {"ok": True, "msg": "Dia fechado: " + (", ".join(partes) if partes else "nada a lançar")}

    def projetos(self):
        self.preparar()
        uid = self.odoo.meu_uid()
        # projetos em que você já teve tarefa (mais recentes primeiro) + todos os ativos
        meus = {}
        for t in self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False]], ["project_id"], limit=1500,
                               order="id desc"):
            pid, nome = m2o(t.get("project_id"))
            if pid and pid not in meus:
                meus[pid] = nome
        todos = self.odoo.ler("project.project", [], ["id", "name", "stage_id"], limit=3000)
        saida, vistos = [], set()
        for p in todos:
            _, est = m2o(p.get("stage_id"))
            if norm(est) in ("cancelados", "cancelado") or norm(est).startswith("etapa 9"):
                if p["id"] not in meus:
                    continue
            saida.append({"id": p["id"], "nome": p.get("name") or "", "estagio": est, "meu": p["id"] in meus,
                          "ordem": list(meus).index(p["id"]) if p["id"] in meus else 99999})
            vistos.add(p["id"])
        for pid, nome in meus.items():
            if pid not in vistos:
                saida.append({"id": pid, "nome": nome, "estagio": "", "meu": True, "ordem": list(meus).index(pid)})
        saida.sort(key=lambda p: (p["ordem"], p["nome"]))
        return saida

    # ---------- agendar tarefas do backlog
    def plano_agendar(self, ids, inicio, pular=True, cheios=True):
        brutas = self.ler_brutas(ids)
        fer = self.fer()
        carga = {}
        cursor = dt.date.fromisoformat(inicio)
        r = []
        for tid in ids:
            t = brutas.get(int(tid))
            if not t:
                continue
            s_ = self.simplificar(t)
            h = s_["horas"] or self.cfg.capacidade
            d = cursor
            for _ in range(120):
                if (not pular or self.util(d, fer)):
                    if not cheios:
                        break
                    if d not in carga:
                        carga[d] = sum(x["horas"] or 0 for x in self.tarefas_do_dia(d))
                    if carga[d] + h <= self.cfg.cap(d) + 0.01:
                        break
                d += dt.timedelta(days=1)
            carga[d] = carga.get(d, 0) + h
            r.append({"id": s_["id"], "nome": s_["nome"], "horas": h, "dia": d.isoformat()})
            cursor = d
        return r

    def agendar(self, d):
        plano = self.plano_agendar([int(i) for i in d.get("ids") or []], d.get("inicio") or self.hoje().isoformat(),
                                   d.get("pular", True), d.get("pular_cheios", True))
        if not plano:
            raise OdooErro("Nada para agendar.")
        return self.mover([{"id": p["id"], "dia": p["dia"]} for p in plano], "PROJECT (backlog)")

    # ---------- meus projetos
    def campos_projeto(self):
        if getattr(self, "_cproj", None):
            return self._cproj
        f = self.odoo.chamar("project.project", "fields_get", attributes=["string", "type"])

        def achar(rot):
            if rot in f:
                return rot
            alvo = norm(rot)
            cand = sorted([n for n, a in f.items() if norm(a.get("string")) == alvo and a.get("type") in ("date", "datetime")],
                          key=lambda n: (not n.startswith("x_"), n))
            return cand[0] if cand else None
        c = {"interno": achar(self.cfg.rot_interno), "oficial": achar(self.cfg.rot_oficial),
             "tags": "tag_ids" if "tag_ids" in f else None, "cliente": "partner_id" if "partner_id" in f else None}
        c["lista"] = ["id", "name", "stage_id", "user_id"] + [v for k, v in c.items() if v and k != "lista"]
        self._cproj = c
        return c

    @staticmethod
    def situacao_projeto(est):
        n = norm(est)
        cod = codigo_estagio(est)
        if cod.startswith("etapa 9") or n.startswith("cancelad") or n.startswith("estudo"):
            return "encerrado"
        if n.startswith("suspens") or "stand" in n:
            return "pausado"
        return "ativo"

    def _proj_simples(self, p, papel, nomes_tags):
        cp = self.campos_projeto()
        _, est = m2o(p.get("stage_id"))
        _, ger = m2o(p.get("user_id"))
        _, cli = m2o(p.get(cp["cliente"])) if cp["cliente"] else (None, "")
        nome = p.get("name") or ""
        return {"id": p["id"], "nome": nome, "codigo": (re.match(r"^\s*(\d{3,5})", nome) or [None, ""])[1],
                "estagio": est, "situacao": self.situacao_projeto(est), "gerente": ger, "cliente": cli, "papel": papel,
                "prazo_interno": str(p.get(cp["interno"]))[:10] if cp["interno"] and p.get(cp["interno"]) else None,
                "prazo_oficial": str(p.get(cp["oficial"]))[:10] if cp["oficial"] and p.get(cp["oficial"]) else None,
                "tags": [nomes_tags.get(i, "") for i in (p.get(cp["tags"]) or [])] if cp["tags"] else []}

    def meus_projetos(self):
        c = self.preparar()
        cp = self.campos_projeto()
        uid = self.odoo.meu_uid()
        ger = self.odoo.ler("project.project", [["user_id", "=", uid]], cp["lista"])
        ids_ger = {p["id"] for p in ger}
        desde = self.para_utc(self.hoje() - dt.timedelta(days=180), 0)
        abertas = [self.simplificar(t) for t in self.odoo.ler(
            "project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], ["state", "not in", [FEITO, CANCELADO]]], self.campos_tarefa())]
        ids_colab = {t["projeto_id"] for t in abertas if t["projeto_id"]}
        for t in self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], [c["fim"], ">=", desde]], ["project_id"]):
            pid, _ = m2o(t.get("project_id"))
            if pid:
                ids_colab.add(pid)
        ids_colab -= ids_ger
        colab = self.odoo.ler("project.project", [["id", "in", sorted(ids_colab)]], cp["lista"]) if ids_colab else []
        tag_ids = set()
        for p in ger + colab:
            tag_ids.update(p.get(cp["tags"]) or [] if cp["tags"] else [])
        nomes_tags = {}
        if tag_ids:
            try:
                nomes_tags = {t["id"]: t["name"] for t in self.odoo.ler("project.tags", [["id", "in", sorted(tag_ids)]], ["name"])}
            except OdooErro:
                pass
        hoje = self.hoje().isoformat()
        saida = []
        for p, papel in [(x, "gerente") for x in ger] + [(x, "colaborador") for x in colab]:
            r = self._proj_simples(p, papel, nomes_tags)
            minhas = [t for t in abertas if t["projeto_id"] == p["id"]]
            futuras = [t for t in minhas if t["dia"] and t["dia"] >= hoje]
            r.update({"minhas_abertas": len(minhas), "backlog": len([t for t in minhas if not t["dia_fim"]]),
                      "atrasadas": len([t for t in minhas if t["dia_fim"] and t["dia_fim"] < hoje]),
                      "horas_futuras": round(sum(t["horas"] or 0 for t in futuras), 2),
                      "proxima": min([t["dia"] for t in futuras], default=None)})
            saida.append(r)
        saida.sort(key=lambda r: ({"ativo": 0, "pausado": 1, "encerrado": 2}[r["situacao"]], r["papel"] != "gerente",
                                  r["proxima"] or "9999", r["nome"]))
        return saida

    def projeto_detalhe(self, pid):
        c = self.preparar()
        cp = self.campos_projeto()
        uid = self.odoo.meu_uid()
        p = self.odoo.ler("project.project", [["id", "=", pid]], cp["lista"])
        if not p:
            raise OdooErro("Projeto não encontrado.")
        p = p[0]
        gid, _ = m2o(p.get("user_id"))
        papel = "gerente" if gid == uid else "colaborador"
        desde = self.para_utc(self.hoje() - dt.timedelta(days=30), 0)
        dom = [["project_id", "=", pid]] + ([] if papel == "gerente" else [["user_ids", "in", [uid]]])
        cs = self.campos_tarefa()
        brutas = self.odoo.ler("project.task", dom + [["state", "not in", [FEITO, CANCELADO]]], cs)
        brutas += self.odoo.ler("project.task", dom + [["state", "=", FEITO], [c["fim"], ">=", desde]], cs)
        uids = set()
        for t in brutas:
            uids.update(t.get("user_ids") or [])
        nomes = {}
        if uids:
            try:
                nomes = {u["id"]: u["name"] for u in self.odoo.ler("res.users", [["id", "in", sorted(uids)]], ["name"])}
            except OdooErro:
                pass
        tarefas = []
        for t in brutas:
            s_ = self.simplificar(t)
            s_["pessoas"] = [nomes.get(i, "?") for i in (t.get("user_ids") or [])]
            s_["minha"] = uid in (t.get("user_ids") or [])
            tarefas.append(s_)
        tarefas.sort(key=lambda t: (t["dia"] or "9999", t["ini"] or ""))
        tags = {}
        if cp["tags"] and p.get(cp["tags"]):
            try:
                tags = {t["id"]: t["name"] for t in self.odoo.ler("project.tags", [["id", "in", p[cp["tags"]]]], ["name"])}
            except OdooErro:
                pass
        return {"projeto": self._proj_simples(p, papel, tags), "tarefas": tarefas, "eu": uid}

    def tarefa(self, tid):
        self.preparar()
        t = self.ler_brutas([tid]).get(tid)
        if not t:
            raise OdooErro("Tarefa não encontrada (pode ter sido arquivada).")
        return self.simplificar(t)

    def kanban(self, escritorio=None):
        cp = self.campos_projeto()
        try:
            est = self.odoo.ler("project.project.stage", [], ["id", "name", "sequence", "fold"])
        except OdooErro:
            est = []
        est.sort(key=lambda x: (x.get("sequence") or 0, x["id"]))
        projs = self.odoo.ler("project.project", [], cp["lista"])
        tag_ids = set()
        for p in projs:
            tag_ids.update((p.get(cp["tags"]) or []) if cp["tags"] else [])
        nomes_tags = {}
        if tag_ids:
            try:
                nomes_tags = {t["id"]: t["name"] for t in self.odoo.ler("project.tags", [["id", "in", sorted(tag_ids)]], ["name"])}
            except OdooErro:
                pass
        prog = {}
        if escritorio and escritorio.estado:
            with escritorio.estado.trava:
                d = escritorio.estado.dados or {}
            for p in d.get("projetos", []):
                prog[p["id"]] = {"feitas": p["feitas"], "total": p["total"], "situacao": p["situacao"], "dias": p["dias"],
                                 "n_marcos": len(p.get("marcos") or []), "proximo_marco": p.get("proximo")}
        uid = self.odoo.meu_uid()
        lista = []
        for p in projs:
            r = self._proj_simples(p, "gerente" if m2o(p.get("user_id"))[0] == uid else "", nomes_tags)
            r["estagio_id"], _ = m2o(p.get("stage_id"))
            r["gerente_id"], _ = m2o(p.get("user_id"))
            r.update(prog.get(p["id"], {}))
            lista.append(r)
        lista.sort(key=lambda r: (-(int(r["codigo"]) if r["codigo"].isdigit() else 0), r["nome"]))
        return {"estagios": [{"id": e["id"], "nome": e["name"], "fold": bool(e.get("fold"))} for e in est],
                "projetos": lista, "eu": uid, "gestor": self.gestor(), "campos": {"interno": bool(cp["interno"]), "oficial": bool(cp["oficial"])}}

    def editar_projeto(self, pid, d):
        with self.trava:
            cp = self.campos_projeto()
            chaves = ["stage_id", "user_id"] + [x for x in (cp["interno"], cp["oficial"]) if x]
            antes = self.odoo.ler("project.project", [["id", "=", pid]], ["id"] + chaves)
            if not antes:
                raise OdooErro("Projeto não encontrado.")
            ops = []
            for op in self.guardar_antes({pid: antes[0]}, chaves):
                op["modelo"] = "project.project"
                ops.append(op)
            v = {}
            if d.get("estagio_id"):
                v["stage_id"] = int(d["estagio_id"])
            if "gerente_id" in d:
                v["user_id"] = int(d["gerente_id"]) if d["gerente_id"] else False
            for k, campo in (("prazo_interno", cp["interno"]), ("prazo_oficial", cp["oficial"])):
                if campo and k in d:
                    v[campo] = d[k] or False
            if not v:
                return {"ok": False, "msg": "Nada mudou"}
            self.odoo.gravar("project.project", [pid], v)
            self.empilhar("editar projeto", ops)
            self.registrar("editar_projeto", {"id": pid, "mudou": list(v)})
            nome = antes[0].get("name", "")
            if list(v) == ["stage_id"]:
                return {"ok": True, "msg": f"Projeto movido de estágio"}
            return {"ok": True, "msg": "Projeto atualizado"}

    def salvar_ajustes(self, a):
        with self.trava:
            novo = {"horas_por_dia": float(str(a.get("horas_por_dia") or self.cfg.capacidade).replace(",", ".")),
                    "inicio": a.get("inicio") or self.cfg.inicio, "fim": a.get("fim") or self.cfg.fim,
                    "almoco": a.get("almoco", self.cfg.almoco) or "",
                    "dias": [None if v in (None, "") else float(str(v).replace(",", ".")) for v in (a.get("dias") or [None] * 7)]}
            if not 0.5 <= novo["horas_por_dia"] <= 16:
                raise OdooErro("Horas por dia deve ficar entre 0,5 e 16.")
            if any(v is not None and not 0 <= v <= 16 for v in novo["dias"]):
                raise OdooErro("As horas de cada dia devem ficar entre 0 e 16.")
            self.cfg.aplicar_ajustes(novo)
            self._gravar_local(ARQ_AJUSTES, novo)
            try:
                self._garantir_nuvem()
            except OdooTemporario:
                pass
            if getattr(self, "_dados", None) is not None:
                self._dados["ajustes"] = novo
                self._enviar_registro()
            return {"ok": True, "msg": "Jornada atualizada"}

    def jornada(self):
        cfg = self.cfg
        seg = self.hoje() - dt.timedelta(days=self.hoje().weekday())
        return {"inicio": cfg.inicio, "fim": cfg.fim, "almoco": cfg.almoco, "horas_por_dia": cfg.capacidade,
                "dias": cfg.horas_dia_semana,
                "cap": [cfg.cap(seg + dt.timedelta(days=i)) for i in range(7)]}

    def faxina_lista(self, ate, sem_escritorio=True):
        self.preparar()
        uid = self.odoo.meu_uid()
        cs = self.campos_tarefa()
        r = []
        for t in self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], ["state", "not in", [FEITO, CANCELADO, PENDENTE]]], cs):
            s = self.simplificar(t)
            if not s["dia_fim"] or s["dia_fim"] >= ate:
                continue
            s["escritorio"] = any(e in norm(s["projeto"]) for e in self.cfg.escritorio)
            r.append(s)
        r.sort(key=lambda t: t["dia_fim"], reverse=True)
        return r

    # ---------- horários
    def encaixe(self, dia, horas, ocupados):
        """Primeiro horário livre do dia depois do que já está lá (pula o almoço)."""
        j0, j1 = self.cfg.hm(self.cfg.inicio), self.cfg.hm(self.cfg.fim)
        a0, a1 = self.cfg.almoco_ini, self.cfg.almoco_fim
        if horas >= self.cfg.cap(dia) - 0.01:
            return j0, max(j1, j0 + horas + (a1 - a0 if a0 > j0 else 0))
        h = max([j0] + [f for f in ocupados if f <= j1])
        if a0 <= h < a1:
            h = a1
        fim = h + horas
        if h < a0 < fim:
            fim += a1 - a0
        if fim > j1 + 0.01:
            # o dia já está cheio: em vez de jogar para a noite, fica no horário normal
            # (a Mesa mostra o dia como acima da capacidade e oferece "Empurrar")
            h = j0
            fim = j0 + horas + (a1 - a0 if j0 < a0 < j0 + horas else 0)
            fim = min(fim, 23.99)
        return h, fim

    def tarefas_do_dia(self, dia, exceto=(), pessoa=None):
        c = self.preparar()
        uid = pessoa or self.odoo.meu_uid()
        a, b = self.para_utc(dia, 0), self.para_utc(dia + dt.timedelta(days=1), 0)
        campo = c.get("ini") or c["fim"]
        r = self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], [campo, ">=", a], [campo, "<", b],
                                           ["state", "!=", CANCELADO]], self.campos_tarefa())
        return [self.simplificar(t) for t in r if t["id"] not in exceto]

    def vals_horario(self, dia, h_ini, h_fim):
        c = self.campos
        v = {}
        if c["fim_tipo"] == "date":
            v[c["fim"]] = dia.isoformat()
        else:
            v[c["fim"]] = self.para_utc(dia, h_fim)
        if c.get("ini"):
            v[c["ini"]] = self.para_utc(dia, h_ini)
        return v

    def ler_brutas(self, ids):
        return {t["id"]: t for t in self.odoo.ler("project.task", [["id", "in", list(ids)]], self.campos_tarefa())}

    def guardar_antes(self, brutas, chaves):
        ops = []
        for tid, t in brutas.items():
            vals = {}
            for k in chaves:
                v = t.get(k)
                if isinstance(v, (list, tuple)) and v and not isinstance(v[0], (list, tuple)) and k.endswith("_id"):
                    v = v[0]
                if k.endswith("_ids"):
                    v = [[6, 0, list(v or [])]]
                vals[k] = v if v is not None else False
            ops.append({"tipo": "write", "ids": [tid], "vals": vals})
        return ops

    def empilhar(self, descricao, ops):
        self.desfazer_pilha.append({"desc": descricao, "ops": ops})
        self.desfazer_pilha = self.desfazer_pilha[-30:]

    def registrar(self, acao, detalhe):
        try:
            with open(ARQ_HIST, "a", encoding="utf-8") as f:
                f.write(json.dumps({"quando": self.agora_local().isoformat(timespec="seconds"), "acao": acao,
                                    **detalhe}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ---------- ações
    def mover(self, movimentos, motivo="PROJECT"):
        """movimentos = [{id, dia: 'AAAA-MM-DD' | None}]"""
        with self.trava:
            c = self.preparar()
            ids = [m["id"] for m in movimentos]
            brutas = self.ler_brutas(ids)
            chaves = [k for k in (c.get("ini"), c["fim"], c.get("status")) if k]
            antes = self.guardar_antes(brutas, chaves)
            planejado = {}  # dia -> horas finais já usadas pelos movimentos desta mesma ação
            textos, estrut = [], []
            for m in movimentos:
                t = brutas.get(m["id"])
                if not t:
                    continue
                s = self.simplificar(t)
                if not m.get("dia"):
                    v = {c["fim"]: False, **({c["ini"]: False} if c.get("ini") else {}), **self.vals_status("Não Alocada")}
                    self.odoo.gravar("project.task", [t["id"]], v)
                    textos.append(f"{s['nome']}: sem data")
                    estrut.append({"id": t["id"], "nome": s["nome"], "de": s["dia"], "para": None})
                    self.odoo.nota("project.task", t["id"], f"PROJECT: data removida (era {s['dia'] or '—'}).")
                    continue
                dia = dt.date.fromisoformat(m["dia"])
                eu = self.odoo.meu_uid()
                donos = list(t.get("user_ids") or [])
                pessoa = eu if (eu in donos or not donos) else donos[0]
                ocup = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(dia, exceto=ids, pessoa=pessoa) if x["fim"]]
                ocup += planejado.get(dia, [])
                h0, h1 = self.encaixe(dia, s["horas"] or self.cfg.capacidade, ocup)
                planejado.setdefault(dia, []).append(h1)
                v = {**self.vals_horario(dia, h0, h1), **self.vals_status("Alocada")}
                self.odoo.gravar("project.task", [t["id"]], v)
                textos.append(f"{s['nome']}: {s['dia'] or 'sem data'} → {m['dia']}")
                estrut.append({"id": t["id"], "nome": s["nome"], "de": s["dia"], "para": m["dia"]})
                self.odoo.nota("project.task", t["id"],
                               f"{motivo}: movida de {s['dia'] or 'sem data'} {s['ini'] or ''} para {m['dia']} "
                               f"{int(h0):02d}:{int(round(h0 % 1 * 60)):02d}.")
            self.empilhar("mover", antes)
            self.registrar("mover", {"motivo": motivo, "itens": textos, "movidas": estrut})
            return {"ok": True, "msg": textos[0] if len(textos) == 1 else f"{len(textos)} tarefas movidas"}

    @staticmethod
    def _nome_continuacao(nome, horas):
        """'CALHAU - ESCADA - 8H' + 4h -> 'CALHAU - ESCADA (CONTINUAÇÃO) - 4H'; a seguinte vira (CONTINUAÇÃO 2)."""
        base = re.sub(r"\s*-\s*\d+(?:[.,]\d+)?\s*H\s*$", "", (nome or "").strip(), flags=re.I).strip()
        m = re.search(r"\s*\(CONTINUAÇÃO(?: (\d+))?\)$", base, re.I)
        rot = "(CONTINUAÇÃO)"
        if m:
            base, rot = base[:m.start()], f"(CONTINUAÇÃO {int(m.group(1) or 1) + 1})"
        hh = int(horas) if float(horas).is_integer() else str(round(horas, 2)).replace(".", ",")
        return f"{base} {rot} - {hh}H"

    def _criar_continuacao(self, t, d):
        """O que faltou de uma tarefa vira outra, em outro dia: mesmo projeto, etapa, responsáveis e marco. Sem dia = backlog."""
        c, s_ = self.campos, self.simplificar(t)
        horas = round(float(d.get("horas") or 0), 2)
        if not 0 < horas <= 24:
            raise OdooErro("Informe as horas da continuação, entre 0 e 24 (ex.: 4h).")
        v = {"name": self._nome_continuacao(t.get("name"), horas), "project_id": s_["projeto_id"],
             "user_ids": [[6, 0, list(t.get("user_ids") or [])]]}
        sid, _ = m2o(t.get("stage_id"))
        if sid:
            v["stage_id"] = sid
        if c.get("marco") and t.get(c["marco"]):
            v[c["marco"]] = m2o(t.get(c["marco"]))[0]
        if c.get("horas"):
            v[c["horas"]] = horas
        quando = "no backlog"
        if d.get("dia"):
            alvo = dt.date.fromisoformat(d["dia"])
            if alvo < self.hoje():
                raise OdooErro("O dia da continuação não pode ser no passado.")
            h0, h1 = self.encaixe(alvo, horas, [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(alvo, exceto=(t["id"],)) if x["fim"]])
            v.update(self.vals_horario(alvo, h0, h1))
            v.update(self.vals_status("Alocada"))
            quando = "em " + alvo.strftime("%d/%m")
        else:
            v.update(self.vals_status("Não Alocada"))
        return list(self.odoo.criar("project.task", [v])), quando

    def concluir(self, tid, pendencia=False, nota="", horas=None, dia=None, continua=None):
        """horas = None: como sempre (o cronômetro, se estiver ligado nela, é lançado).
        horas = número (0 = nenhuma): a pessoa escolheu; vale no lugar do cronômetro, no dia informado.
        continua = {dia, horas}: não terminou; cria a continuação junto."""
        with self.trava:
            c = self.preparar()
            brutas = self.ler_brutas([tid])
            linhas, novas, quando = [], [], ""
            if horas is None:
                parado = self.parar_crono(se_for=tid)
            else:
                horas = round(float(horas), 2)
                if not 0 <= horas <= 24:
                    raise OdooErro("Informe as horas entre 0 e 24 (ex.: 2h ou 1h30).")
                dia = dt.date.fromisoformat(dia) if dia else self.hoje()
                if dia > self.hoje():
                    raise OdooErro("O dia das horas não pode ser no futuro.")
                parado = fmt_h(horas) if horas else None
                if horas:
                    pid, _ = m2o((brutas.get(tid) or {}).get("project_id"))
                    linhas = self.odoo.criar("account.analytic.line", [{
                        "task_id": tid, "project_id": pid, "unit_amount": horas,
                        "name": "PROJECT · lançamento", "date": dia.isoformat()}])
            if continua:
                try:
                    if tid not in brutas:
                        raise OdooErro("Tarefa não encontrada.")
                    novas, quando = self._criar_continuacao(brutas[tid], continua)
                except (OdooErro, ValueError):
                    if linhas:
                        self.odoo.apagar("account.analytic.line", list(linhas))
                    raise
            antes = self.guardar_antes(brutas, ["state"] + ([c["status"]] if c.get("status") else []))
            if pendencia:
                v = {"state": PENDENTE, **self.vals_status("Com pendências")}
            else:
                v = {"state": FEITO, **self.vals_status("Concluída")}
            try:
                self.odoo.gravar("project.task", [tid], v)
            except OdooErro:
                if linhas:   # não concluiu: não deixa as horas nem a continuação sozinhas
                    self.odoo.apagar("account.analytic.line", list(linhas))
                if novas:
                    self.odoo.gravar("project.task", novas, {"active": False})
                raise
            if horas is not None:
                atual = self.crono()
                if atual and atual.get("id") == tid:
                    try:
                        os.remove(ARQ_CRONO)
                    except OSError:
                        pass
                if horas:
                    self.registrar("horas", {"id": tid, "horas": horas, "dia": dia.isoformat()})
            if nota.strip():
                self.odoo.nota("project.task", tid, ("Pendência: " if pendencia else "") + nota.strip())
            nome = (brutas.get(tid) or {}).get("name", "")
            if novas:
                self.odoo.nota("project.task", novas[0], f"Continuação de “{nome}”." + (f" Pendência: {nota.strip()}" if pendencia and nota.strip() else ""))
                antes = antes + [{"tipo": "arquivar", "ids": novas}]
            if linhas:
                antes = antes + [{"tipo": "apagar", "modelo": "account.analytic.line", "ids": list(linhas)}]
            self.empilhar("concluir", antes)
            self.registrar("concluir_com_pendencias" if pendencia else "concluir", {"id": tid, "nome": nome, "nota": nota, **({"continuacao": novas} if novas else {})})
            extra = (f" · {parado} lançadas" if parado else "") + (f" · continuação {quando}" if novas else "")
            return {"ok": True, "msg": (f"“{nome}” ficou com pendências" if pendencia else f"“{nome}” concluída") + extra}

    def reabrir(self, tid):
        with self.trava:
            c = self.preparar()
            brutas = self.ler_brutas([tid])
            t = brutas.get(tid) or {}
            antes = self.guardar_antes(brutas, ["state"] + ([c["status"]] if c.get("status") else []))
            st = "Alocada" if t.get(c["fim"]) else "Não Alocada"
            self.odoo.gravar("project.task", [tid], {"state": ANDAMENTO, **self.vals_status(st)})
            self.empilhar("reabrir", antes)
            self.registrar("reabrir", {"id": tid, "nome": t.get("name")})
            return {"ok": True, "msg": f"“{t.get('name', '')}” reaberta"}

    def _estagio_para(self, projeto_id):
        try:
            p = self.odoo.ler("project.project", [["id", "=", projeto_id]], ["stage_id", "type_ids"], limit=1)
        except OdooErro:
            return None
        if not p:
            return None
        _, est = m2o(p[0].get("stage_id"))
        tipos = p[0].get("type_ids") or []
        if not est or not tipos:
            return None
        alvo = codigo_estagio(est)
        for s in self.odoo.ler("project.task.type", [["id", "in", tipos]], ["id", "name"]):
            if codigo_estagio(s["name"]) == alvo:
                return s["id"]
        return None

    def estagios_projeto(self, projeto_id):
        """Estágios de tarefa do projeto, na ordem do Kanban, e qual combina com a etapa atual."""
        p = self.odoo.ler("project.project", [["id", "=", int(projeto_id)]], ["stage_id", "type_ids"], limit=1)
        if not p:
            raise OdooErro("Projeto não encontrado.")
        tipos = p[0].get("type_ids") or []
        lst = self.odoo.ler("project.task.type", [["id", "in", tipos]], ["id", "name", "sequence"]) if tipos else []
        lst.sort(key=lambda x: (x.get("sequence") or 0, x["id"]))
        _, est = m2o(p[0].get("stage_id"))
        alvo = codigo_estagio(est) if est else None
        atual = next((x["id"] for x in lst if alvo and codigo_estagio(x["name"]) == alvo), None)
        return {"estagios": [{"id": x["id"], "nome": x["name"]} for x in lst], "atual": atual, "etapa_projeto": est}

    def usuarios(self):
        agora = utcnow()
        if getattr(self, "_usuarios", None) and (agora - self._usuarios[0]).total_seconds() < 1800:
            return self._usuarios[1]
        dom = [["share", "=", False]]
        try:
            r = self.odoo.ler("res.users", dom, ["id", "name"])
        except OdooErro:
            r = self.odoo.ler("res.users", [], ["id", "name"])
        lst = sorted([{"id": u["id"], "nome": u["name"]} for u in r if u.get("name")], key=lambda u: norm(u["nome"]))
        self._usuarios = (agora, lst)
        return lst

    def estagios_nomes(self):
        """Nomes de estágio usados nos seus projetos (para os pacotes)."""
        agora = utcnow()
        if getattr(self, "_nomes_est", None) and (agora - self._nomes_est[0]).total_seconds() < 600:
            return self._nomes_est[1]
        ids = [p["id"] for p in self.projetos() if p.get("meu")][:200]
        tipos = set()
        if ids:
            for p in self.odoo.ler("project.project", [["id", "in", ids]], ["type_ids"]):
                tipos.update(p.get("type_ids") or [])
        nomes, vistos = [], set()
        if tipos:
            lst = self.odoo.ler("project.task.type", [["id", "in", sorted(tipos)]], ["name", "sequence"])
            lst.sort(key=lambda x: (x.get("sequence") or 0, x["name"]))
            for x in lst:
                k = codigo_estagio(x["name"])
                if k not in vistos:
                    vistos.add(k)
                    nomes.append(x["name"])
        self._nomes_est = (agora, nomes)
        return nomes

    def nome_tarefa(self, atividade, i, n, horas, numerar=True):
        h = int(horas) if float(horas).is_integer() else str(horas).replace(".", ",")
        parte = f" {i}/{n}" if numerar and n > 1 else ""
        return f"{atividade.strip().upper()}{parte} - {h}H"

    def plano_seq(self, blocos, inicio, pular=True, cheios=True, sem_data=False):
        """blocos = [{base, dias, horas, numerar}] -> [{dia, nome, horas}]
        Partes de um mesmo bloco ficam em dias diferentes; o bloco seguinte
        pode começar no último dia do anterior se ainda couber."""
        itens = []
        if sem_data:
            for b in blocos:
                n = max(1, int(b.get("dias") or 1))
                for i in range(1, n + 1):
                    itens.append({"dia": None, "horas": float(b["horas"]), "estagio_id": b.get("estagio_id"),
                                  "nome": self.nome_tarefa(b["base"], i, n, b["horas"], b.get("numerar", True))})
            return itens
        fer = self.fer()
        carga = {}

        def ok(d):
            return (not pular) or self.util(d, fer)

        def cabe(d, h):
            if not cheios:
                return True
            if d not in carga:
                carga[d] = sum(x["horas"] or 0 for x in self.tarefas_do_dia(d))
            return carga[d] + h <= self.cfg.cap(d) + 0.01

        cursor = dt.date.fromisoformat(inicio)
        for b in blocos:
            n = max(1, min(60, int(b.get("dias") or 1)))
            h = float(b.get("horas") or self.cfg.capacidade)
            ultimo = None
            for i in range(1, n + 1):
                d = cursor if ultimo is None else ultimo + dt.timedelta(days=1)
                for _ in range(120):
                    if ok(d) and cabe(d, h):
                        break
                    d += dt.timedelta(days=1)
                carga[d] = carga.get(d, 0) + h if cheios else 0
                itens.append({"dia": d.isoformat(), "horas": h, "estagio_id": b.get("estagio_id"),
                              "nome": self.nome_tarefa(b["base"], i, n, h, b.get("numerar", True))})
                ultimo = d
            cursor = ultimo
        return itens

    def plano_criacao(self, d):
        h = float(d.get("horas") or self.cfg.capacidade)
        bloco = {"base": d.get("atividade") or "", "dias": d.get("dias") or 1, "horas": h, "numerar": d.get("numerar", True),
                 "estagio_id": int(d["estagio_id"]) if d.get("estagio_id") else None}
        return self.plano_seq([bloco], d.get("inicio") or self.hoje().isoformat(), d.get("pular", True),
                              d.get("pular_cheios", True), bool(d.get("sem_data")))

    def criar(self, d):
        if not d.get("projeto_id") or not (d.get("atividade") or "").strip():
            raise OdooErro("Escolha o projeto e escreva a atividade.")
        return self.criar_itens(int(d["projeto_id"]), self.plano_criacao(d), responsaveis=d.get("responsaveis"),
                                marco=int(d["marco"]) if d.get("marco") else None)

    def criar_itens(self, projeto_id, itens, rotulo="criar", responsaveis=None, marco=None):
        with self.trava:
            c = self.preparar()
            uid = self.odoo.meu_uid()
            if not itens:
                raise OdooErro("Nada para criar.")
            estagio = self._estagio_para(projeto_id)
            vals_list, usados = [], {}
            for it in itens:
                horas = float(it.get("horas") or self.cfg.capacidade)
                quem = [int(x) for x in (responsaveis or [])] or [uid]
                v = {"name": it["nome"], "project_id": projeto_id, "user_ids": [[6, 0, quem]]}
                if marco:
                    v["milestone_id"] = marco
                if it.get("estagio_id"):
                    v["stage_id"] = int(it["estagio_id"])
                elif estagio:
                    v["stage_id"] = estagio
                if c.get("horas"):
                    v[c["horas"]] = horas
                if it.get("dia"):
                    dia = dt.date.fromisoformat(it["dia"])
                    if dia not in usados:
                        usados[dia] = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(dia) if x["fim"]]
                    h0, h1 = self.encaixe(dia, horas, usados[dia])
                    usados[dia].append(h1)
                    v.update(self.vals_horario(dia, h0, h1))
                    v.update(self.vals_status("Alocada"))
                else:
                    v.update(self.vals_status("Não Alocada"))
                vals_list.append(v)
            ids = self.odoo.criar("project.task", vals_list)
            self.empilhar(rotulo, [{"tipo": "arquivar", "ids": ids}])
            self.registrar(rotulo, {"ids": ids, "nomes": [v["name"] for v in vals_list]})
            n = len(ids)
            msg = f"{n} tarefa{'s' if n > 1 else ''} criada{'s' if n > 1 else ''} no Odoo"
            if responsaveis and uid not in [int(x) for x in responsaveis]:
                msg += " (para outra pessoa: não aparece na sua semana)"
            return {"ok": True, "msg": msg, "ids": ids}

    # ---------- seus dados pessoais: anotações, pacotes e jornada
    # Ficam no Odoo, ligados ao seu usuário, e acompanham o login em qualquer computador:
    #   anotações -> suas tarefas pessoais (To-do do Odoo: tarefas sem projeto, só suas)
    #   pacotes e jornada -> uma tarefa pessoal ARQUIVADA chamada "PROJECT · dados (não apagar)"
    # Uma cópia fica no computador (mesa-*.json) para abrir rápido e para quando o Odoo não aceitar.
    MARCA_DADOS = "PROJECT · dados (não apagar)"

    def _nuvem_ativa(self):
        return self.cfg.guardar_no_odoo and not getattr(self, "_nuvem_erro", None)

    def _nuvem_falhou(self, e):
        if isinstance(e, OdooTemporario):
            raise e  # passageiro: não desiste do Odoo; a tela avisa e tenta de novo
        self._nuvem_erro = str(e)
        print(f"Aviso: não consegui guardar seus dados pessoais no Odoo ({e}). Ficam só neste computador.")

    @staticmethod
    def _ler_local(arq, padrao):
        try:
            with open(arq, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return padrao

    @staticmethod
    def _gravar_local(arq, dados):
        tmp = arq + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=1)
        os.replace(tmp, arq)

    def _registro_dados(self):
        uid = self.odoo.meu_uid()
        r = self.odoo.ler("project.task", [["name", "=", self.MARCA_DADOS], ["project_id", "=", False],
                                           ["user_ids", "in", [uid]], ["active", "=", False]], ["description"], limit=1)
        if not r:
            return None, {}
        m = re.search(r"PROJECTv1:([A-Za-z0-9+/=\s]+)", r[0].get("description") or "")
        try:
            import base64
            return r[0]["id"], (json.loads(base64.b64decode(re.sub(r"\s", "", m.group(1))).decode("utf-8")) if m else {})
        except (ValueError, TypeError):
            return r[0]["id"], {}

    def _gravar_registro(self, dados):
        import base64
        corpo = "<p>PROJECTv1:" + base64.b64encode(json.dumps(dados, ensure_ascii=False).encode("utf-8")).decode() + "</p>"
        rid = getattr(self, "_registro_id", None)
        if rid:
            self.odoo.gravar("project.task", [rid], {"description": corpo})
        else:
            uid = self.odoo.meu_uid()
            self._registro_id = self.odoo.criar("project.task", [{
                "name": self.MARCA_DADOS, "project_id": False, "user_ids": [[6, 0, [uid]]],
                "description": corpo, "active": False}])[0]

    def _garantir_nuvem(self):
        """Na primeira vez, lê seus dados do Odoo e leva para lá o que só existia neste computador."""
        with self.trava:
            if getattr(self, "_nuvem_lida", False) or not self._nuvem_ativa():
                return
            try:
                rid, dados = self._registro_dados()
                self._registro_id = rid
                local_pac = self._ler_local(ARQ_PACOTES, [])
                local_aj = self._ler_local(ARQ_AJUSTES, None)
                mudou = False
                pacs = list(dados.get("pacotes") or [])
                ids = {x.get("id") for x in pacs}
                for x in local_pac:
                    if x.get("id") not in ids:
                        pacs.append(x); mudou = True
                if dados.get("ajustes") is None and local_aj:
                    dados["ajustes"] = local_aj; mudou = True
                dados["pacotes"] = pacs
                pm = list(dados.get("pacotes_marcos") or [])
                ids_m = {x.get("id") for x in pm}
                for x in self._ler_local(ARQ_PACOTES_MARCOS, []):
                    if x.get("id") not in ids_m:
                        pm.append(x); mudou = True
                dados["pacotes_marcos"] = pm
                if mudou:
                    self._gravar_registro(dados)
                self._dados = dados
                if dados.get("ajustes"):
                    self.cfg.aplicar_ajustes(dados["ajustes"])
                    self._gravar_local(ARQ_AJUSTES, dados["ajustes"])
                self._gravar_local(ARQ_PACOTES, pacs)
                self._gravar_local(ARQ_PACOTES_MARCOS, pm)
                # anotações antigas, só deste computador -> To-do do Odoo (uma vez)
                velhas = [x for x in self._ler_local(ARQ_ANOTACOES, []) if not x.get("feito")]
                if velhas:
                    ja = {norm(t["name"]) for t in self._notas_odoo()}
                    uid = self.odoo.meu_uid()
                    novas = [{"name": x["texto"][:300], "project_id": False, "user_ids": [[6, 0, [uid]]], "sequence": 1000 + k}
                             for k, x in enumerate(velhas) if norm(x.get("texto", "")) not in ja]
                    if novas:
                        self.odoo.criar("project.task", novas)
                if os.path.exists(ARQ_ANOTACOES):
                    os.replace(ARQ_ANOTACOES, ARQ_ANOTACOES + ".migrado")
                self._nuvem_lida = True
            except Exception as e:  # noqa: BLE001
                self._nuvem_falhou(e)

    def _notas_odoo(self):
        """Suas tarefas pessoais abertas e as concluídas nos últimos 30 dias."""
        uid = self.odoo.meu_uid()
        base = [["project_id", "=", False], ["user_ids", "in", [uid]]]
        campos = ["name", "state", "sequence", "create_date"]
        abertas = self.odoo.ler("project.task", base + [["state", "not in", [FEITO, CANCELADO]]], campos)
        desde = (utcnow() - dt.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        feitas = self.odoo.ler("project.task", base + [["state", "=", FEITO], ["write_date", ">=", desde]], campos)
        todas = [t for t in abertas + feitas if t.get("name") != self.MARCA_DADOS]
        todas.sort(key=lambda t: (t.get("state") == FEITO, t.get("sequence") or 0, -t["id"]))
        return todas

    def anotacoes(self):
        self._garantir_nuvem()
        if self._nuvem_ativa():
            try:
                return {"onde": "odoo", "lista": [{"id": f"o{t['id']}", "texto": t["name"], "feito": t.get("state") == FEITO,
                                                   "criada": str(t.get("create_date") or "")} for t in self._notas_odoo()]}
            except Exception as e:  # noqa: BLE001
                self._nuvem_falhou(e)
        return {"onde": "local", "aviso": getattr(self, "_nuvem_erro", None),
                "lista": self._ler_local(ARQ_ANOTACOES, []) or self._ler_local(ARQ_ANOTACOES + ".migrado", [])}

    def salvar_anotacoes(self, lista_, conhecidas=None):
        limpa = []
        for i in (lista_ or [])[:500]:
            txt = " ".join(str(i.get("texto") or "").split())[:300]
            if txt:
                limpa.append({"id": str(i.get("id") or "")[:40], "texto": txt, "feito": bool(i.get("feito")),
                              "criada": str(i.get("criada") or "")[:30]})
        with self.trava:
            if self._nuvem_ativa():
                try:
                    return self._sincronizar_notas(limpa, set(conhecidas or []))
                except Exception as e:  # noqa: BLE001
                    self._nuvem_falhou(e)
            self._gravar_local(ARQ_ANOTACOES, limpa)
        return {"ok": True, "onde": "local", "mapa": {}, "aviso": getattr(self, "_nuvem_erro", None)}

    def _sincronizar_notas(self, limpa, conhecidas):
        uid = self.odoo.meu_uid()
        atuais = {f"o{t['id']}": t for t in self._notas_odoo()}
        mapa = {}
        for pos, i in enumerate(limpa):
            seq = pos + 1
            estado = FEITO if i["feito"] else ANDAMENTO
            t = atuais.pop(i["id"], None)
            if t:
                vals = {}
                if t.get("name") != i["texto"]:
                    vals["name"] = i["texto"]
                if (t.get("state") == FEITO) != i["feito"]:
                    vals["state"] = estado
                if (t.get("sequence") or 0) != seq:
                    vals["sequence"] = seq
                if vals:
                    self.odoo.gravar("project.task", [t["id"]], vals)
            else:
                novo = self.odoo.criar("project.task", [{"name": i["texto"], "project_id": False, "user_ids": [[6, 0, [uid]]],
                                                         "sequence": seq, "state": estado}])[0]
                mapa[i["id"]] = f"o{novo}"
        # só arquiva o que esta tela conhecia e tirou da lista; o que foi criado em outro lugar
        # (outro computador, celular) e esta tela ainda não viu fica intacto
        sairam = [t["id"] for k, t in atuais.items() if k in conhecidas]
        if sairam:  # arquivadas no Odoo (nada é apagado)
            self.odoo.gravar("project.task", sairam, {"active": False})
        return {"ok": True, "onde": "odoo", "mapa": mapa}

    def pacotes(self):
        try:
            self._garantir_nuvem()
        except OdooTemporario:
            pass
        if self._nuvem_ativa() and getattr(self, "_dados", None) is not None:
            return list(self._dados.get("pacotes") or [])
        return self._ler_local(ARQ_PACOTES, [])

    def salvar_pacotes(self, lista_):
        self._gravar_local(ARQ_PACOTES, lista_)
        if getattr(self, "_dados", None) is not None:
            self._dados["pacotes"] = lista_
            self._enviar_registro()

    def _enviar_registro(self, tentativa=0):
        """Grava pacotes e jornada no Odoo; se ele estiver ocupado, tenta de novo sozinho mais tarde."""
        if not self._nuvem_ativa():
            return
        try:
            with self.trava:
                self._gravar_registro(self._dados)
        except OdooTemporario:
            if tentativa < 8:
                t = threading.Timer(min(30 * (tentativa + 1), 300), self._enviar_registro, args=(tentativa + 1,))
                t.daemon = True
                t.start()
        except Exception as e:  # noqa: BLE001
            try:
                self._nuvem_falhou(e)
            except OdooTemporario:
                pass

    def salvar_pacote(self, p):
        with self.trava:
            nome = (p.get("nome") or "").strip()
            itens = [{"atividade": (i.get("atividade") or "").strip(), "dias": max(1, int(i.get("dias") or 1)),
                      "estagio": (i.get("estagio") or "").strip(),
                      "horas": float(str(i.get("horas") or self.cfg.capacidade).replace(",", "."))}
                     for i in (p.get("itens") or []) if (i.get("atividade") or "").strip()]
            if not nome or not itens:
                raise OdooErro("Dê um nome ao pacote e inclua pelo menos uma atividade.")
            todos = self.pacotes()
            pid = p.get("id") or ("p" + secrets.token_hex(4))
            novo = {"id": pid, "nome": nome, "itens": itens}
            todos = [x for x in todos if x["id"] != pid]
            todos.append(novo)
            todos.sort(key=lambda x: norm(x["nome"]))
            self.salvar_pacotes(todos)
            return {"ok": True, "msg": f"Pacote “{nome}” salvo", "id": pid}

    # ---------- pacotes de marcos: só nome, etapa e palavras (as datas são do cliente, em cada projeto)
    def pacotes_marcos(self):
        try:
            self._garantir_nuvem()
        except OdooTemporario:
            pass
        if self._nuvem_ativa() and getattr(self, "_dados", None) is not None:
            return list(self._dados.get("pacotes_marcos") or [])
        return self._ler_local(ARQ_PACOTES_MARCOS, [])

    def _gravar_pacotes_marcos(self, lista_):
        self._gravar_local(ARQ_PACOTES_MARCOS, lista_)
        if getattr(self, "_dados", None) is not None:
            self._dados["pacotes_marcos"] = lista_
            self._enviar_registro()

    def salvar_pacote_marcos(self, p):
        with self.trava:
            nome = " ".join(str(p.get("nome") or "").split())[:80]
            marcos = []
            for m in (p.get("marcos") or [])[:40]:
                n = " ".join(str(m.get("nome") or "").split())[:80]
                if not n:
                    continue
                et = m.get("etapa") if m.get("etapa") in ("preforma", "executivo", "revisao", "outro") else None
                pal = m.get("palavras")
                pal = self._palavras(", ".join(pal) if isinstance(pal, list) else pal)
                marcos.append({"nome": n, "etapa": et, "palavras": pal})
            if not nome or not marcos:
                raise OdooErro("Dê um nome ao pacote e inclua pelo menos um marco.")
            todos = self.pacotes_marcos()
            pid = p.get("id") or ("m" + secrets.token_hex(4))
            todos = [x for x in todos if x["id"] != pid] + [{"id": pid, "nome": nome, "marcos": marcos}]
            todos.sort(key=lambda x: norm(x["nome"]))
            self._gravar_pacotes_marcos(todos)
            return {"ok": True, "msg": f"Pacote de marcos “{nome}” salvo", "id": pid}

    def apagar_pacote_marcos(self, pid):
        with self.trava:
            self._gravar_pacotes_marcos([x for x in self.pacotes_marcos() if x["id"] != pid])
            return {"ok": True, "msg": "Pacote de marcos removido do PROJECT"}

    def apagar_pacote(self, pid):
        with self.trava:
            todos = self.pacotes()
            fica = [x for x in todos if x["id"] != pid]
            self.salvar_pacotes(fica)
            return {"ok": True, "msg": "Pacote removido do PROJECT"}

    def plano_pacote(self, d):
        pac = next((x for x in self.pacotes() if x["id"] == d.get("pacote_id")), None) or d.get("pacote")
        if not pac:
            raise OdooErro("Pacote não encontrado.")
        pre = (d.get("prefixo") or "").strip().upper()
        mapa, nomes = {}, {}
        if d.get("projeto_id"):
            ep = self.estagios_projeto(int(d["projeto_id"]))
            for x in ep["estagios"]:
                mapa[codigo_estagio(x["nome"])] = x["id"]
                nomes[x["id"]] = x["nome"]
            nomes[None] = (ep["etapa_projeto"] or "etapa atual") + " (atual)"
            mapa_atual = ep["atual"]
        else:
            mapa_atual = None
        for i in pac["itens"]:
            alvo = codigo_estagio(i.get("estagio") or "") if i.get("estagio") else None
            i["_est"] = mapa.get(alvo) if alvo else mapa_atual
        blocos = [{"base": f"{pre} - {i['atividade']}" if pre else i["atividade"], "dias": i["dias"], "estagio_id": i.get("_est"),
                   "horas": i["horas"], "numerar": True} for i in pac["itens"]]
        return self.plano_seq(blocos, d.get("inicio") or self.hoje().isoformat(), d.get("pular", True),
                              d.get("pular_cheios", True))

    def previa_pacote(self, d):
        itens = self.plano_pacote(d)
        nomes = {}
        if d.get("projeto_id"):
            nomes = {x["id"]: x["nome"] for x in self.estagios_projeto(int(d["projeto_id"]))["estagios"]}
        for it in itens:
            it["estagio"] = nomes.get(it.get("estagio_id"), "etapa atual do projeto")
        return itens

    def aplicar_pacote(self, d):
        if not d.get("projeto_id"):
            raise OdooErro("Escolha o projeto.")
        return self.criar_itens(int(d["projeto_id"]), self.plano_pacote(d), rotulo="pacote", responsaveis=d.get("responsaveis"))

    # ---------- histórico previsto × real
    def historico(self):
        agora = utcnow()
        if getattr(self, "_hist", None) and (agora - self._hist[0]).total_seconds() < 600:
            return self._hist[1]
        c = self.preparar()
        uid = self.odoo.meu_uid()
        desde = self.para_utc(self.hoje() - dt.timedelta(days=365), 0)
        grupos = {}
        if c.get("gastas"):
            for t in self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], ["state", "=", FEITO],
                                                    [c["fim"], ">=", desde]], self.campos_tarefa()):
                s_ = self.simplificar(t)
                tipo = tipo_atividade(s_["nome"])
                if not tipo:
                    continue
                g = grupos.setdefault((s_["projeto_id"], tipo), {"prev": 0.0, "real": 0.0, "sem": 0})
                g["prev"] += s_["horas"] or 0
                g["real"] += s_["gastas"] or 0
                if not s_["gastas"]:
                    g["sem"] += 1
        por_tipo = {}
        for (pid, tipo), g in grupos.items():
            if g["sem"] or g["prev"] <= 0:
                continue  # só conta quando todas as partes têm horas lançadas
            por_tipo.setdefault(tipo, []).append(g)
        cap = self.cfg.capacidade
        r = []
        for tipo, gs in por_tipo.items():
            prev = sum(g["prev"] for g in gs) / len(gs) / cap
            real = sum(g["real"] for g in gs) / len(gs) / cap
            r.append({"tipo": tipo, "vezes": len(gs), "previsto_dias": round(prev, 2), "real_dias": round(real, 2),
                      "diferenca": round(real / prev - 1, 3) if prev else 0})
        r.sort(key=lambda x: (-x["vezes"], x["tipo"]))
        self._hist = (agora, r)
        return r

    # ---------- planejar a semana
    def sobras(self, ini):
        """O que ficou da semana anterior a 'ini'. Se ela ainda está correndo (planejando a próxima),
        só cobra o que já passou: tarefa de hoje em diante não é "não concluída"."""
        hoje = self.hoje().isoformat()
        anterior = ini - dt.timedelta(days=7)
        sem = self.ler_semana(anterior)["semana"]
        r = []
        for t in sem:
            if not t["dia"] or t["dia"] >= ini.isoformat():
                continue
            if t["estado"] not in (FEITO, CANCELADO, PENDENTE):
                if (t["dia_fim"] or t["dia"]) < hoje:
                    r.append({**t, "motivo": "nao_concluida"})
            elif t["estado"] == FEITO and t["gastas"] is not None and not t["gastas"]:
                r.append({**t, "motivo": "sem_horas"})
        r.sort(key=lambda t: (t["motivo"], t["dia"]))
        return r

    def lancar_horas(self, tid, horas, dia=None):
        with self.trava:
            horas = float(str(horas).replace(",", ".").replace("h", ""))
            if horas <= 0 or horas > 24:
                raise OdooErro("Informe as horas (ex.: 7,5).")
            t = self.ler_brutas([tid]).get(tid) or {}
            pid, _ = m2o(t.get("project_id"))
            self.odoo.criar("account.analytic.line", [{"task_id": tid, "project_id": pid, "unit_amount": horas,
                                                       "name": "PROJECT · lançamento", "date": dia or self.hoje().isoformat()}])
            self.registrar("horas", {"id": tid, "horas": horas, "dia": dia})
            return {"ok": True, "msg": f"{str(horas).replace('.', ',').rstrip('0').rstrip(',')}h lançadas em “{t.get('name', '')}”"}

    # ---------- resumo
    def resumo(self, ini):
        self.preparar()
        uid = self.odoo.meu_uid()
        fim = ini + dt.timedelta(days=7)
        semana = self.ler_semana(ini)["semana"]
        try:
            linhas = self.odoo.ler("account.analytic.line", [["user_id", "=", uid], ["date", ">=", ini.isoformat()],
                                                             ["date", "<", fim.isoformat()]],
                                   ["project_id", "task_id", "unit_amount", "date"])
        except OdooErro:
            linhas = []
        por_proj, por_dia, por_tar = {}, {}, {}
        for l_ in linhas:
            pid, nome = m2o(l_.get("project_id"))
            h = float(l_.get("unit_amount") or 0)
            p = por_proj.setdefault(pid, {"projeto_id": pid, "projeto": nome, "horas": 0.0})
            p["horas"] += h
            k = str(l_.get("date"))[:10]
            por_dia[k] = round(por_dia.get(k, 0) + h, 2)
            tid, tnome = m2o(l_.get("task_id")) if l_.get("task_id") else (None, "Sem tarefa")
            x = por_tar.setdefault((tid, pid), {"id": tid, "nome": tnome, "projeto_id": pid, "projeto": nome,
                                                "codigo": (re.match(r"^\s*(\d{3,5})", nome or "") or [None, ""])[1], "horas": 0.0})
            x["horas"] = round(x["horas"] + h, 2)
        feitas = [t for t in semana if t["estado"] == FEITO]
        prec = self._precisao(feitas)
        cap = self._capacidades([uid], ini)[uid]
        dias = [ini + dt.timedelta(days=i) for i in range(7)]
        return {"ini": ini.isoformat(),
                "planejadas": round(sum(t["horas"] or 0 for t in semana), 2),
                "lancadas": round(sum(l_.get("unit_amount") or 0 for l_ in linhas), 2),
                "concluidas": len(feitas),
                "pendencias": len([t for t in semana if t["estado"] == PENDENTE]),
                "por_projeto": sorted(por_proj.values(), key=lambda x: -x["horas"]),
                "por_dia": [{"dia": d.isoformat(), "horas": por_dia.get(d.isoformat(), 0), "cap": cap(d)} for d in dias
                            if d.weekday() < 5 or por_dia.get(d.isoformat())],
                "por_tarefa": sorted(por_tar.values(), key=lambda x: -x["horas"]),
                "lista_feitas": [self._det(t) for t in sorted(feitas, key=lambda t: t["dia_fim"] or "")],
                "escorregaram": self._escorregaram(ini, fim, semana),
                "precisao": prec["valor"], "certeiras": prec["certeiras"], "n_com_horas": prec["total"],
                "historico": self.historico()}

    # ---------- meus números: horas, tarefas, precisão e o que escorregou em qualquer período
    @staticmethod
    def _soma_meses(d, n):
        k = d.year * 12 + d.month - 1 + n
        return dt.date(k // 12, k % 12 + 1, 1)

    def periodo(self, tipo="mes", ref=None, ini=None, fim=None):
        """(a, b, a_anterior): período [a, b) e o começo do período anterior do mesmo tamanho."""
        if tipo == "livre":
            try:
                a, b = dt.date.fromisoformat(ini), dt.date.fromisoformat(fim) + dt.timedelta(days=1)
            except (TypeError, ValueError):
                raise OdooErro("Informe as duas datas do período.") from None
            if b <= a:
                raise OdooErro("A data final precisa ser depois da inicial.")
            if (b - a).days > 1100:
                raise OdooErro("Escolha um período de até 3 anos.")
            return a, b, a - (b - a)
        n = {"mes": 1, "trimestre": 3, "semestre": 6, "ano": 12}.get(tipo)
        if not n:
            raise OdooErro("Período desconhecido.")
        r = dt.date.fromisoformat(ref) if ref else self.hoje()
        a = dt.date(r.year, (r.month - 1) // n * n + 1, 1)
        return a, self._soma_meses(a, n), self._soma_meses(a, -n)

    def _capacidades(self, uids, desde):
        """{uid: função(dia) -> horas de trabalho}, já sem feriados e folgas de cada pessoa."""
        eu = self.odoo.meu_uid()
        fer, parc = self.fer(pessoal=False), self.parciais(pessoal=False)
        try:
            js = self.jornadas(list(uids), desde)
        except Exception:  # noqa: BLE001
            js = {}

        def faz(uid):
            j = js.get(uid, {})
            folgas, meias, semana = j.get("folgas", {}), j.get("parciais", {}), j.get("cap") or [self.cfg.capacidade] * 5 + [0.0, 0.0]

            def cap(d):
                k, w = d.isoformat(), d.weekday()
                if d in fer:
                    return 0.0
                if uid == eu:
                    base = self.cfg.cap(d) if w < 5 or self.cfg.horas_dia_semana[w] is not None else 0.0
                else:
                    base = semana[w]
                if base <= 0:
                    return 0.0
                base = min(base, parc.get(k, base))
                if k in meias:
                    return float(min(base, meias[k]))
                return 0.0 if k in folgas else float(base)
            cap.folgas, cap.meias = folgas, meias
            return cap
        return {u: faz(u) for u in uids}

    @staticmethod
    def _certeira(t):
        return bool(t["horas"]) and abs((t["gastas"] or 0) / t["horas"] - 1) <= 0.10

    def _precisao(self, tarefas):
        com = [t for t in tarefas if t["estado"] == FEITO and t["gastas"]]
        ok = [t for t in com if self._certeira(t)]
        return {"valor": round(len(ok) / len(com), 2) if com else None, "certeiras": len(ok), "total": len(com)}

    @staticmethod
    def _no_periodo(tarefas, a, b):
        return [t for t in tarefas if t["dia_fim"] and a.isoformat() <= t["dia_fim"] < b.isoformat() and t["estado"] != CANCELADO]

    def _det(self, t):
        d = {k: t[k] for k in ("id", "nome", "codigo", "projeto", "projeto_id", "horas", "gastas", "dia_fim")}
        d["desvio"] = round(t["gastas"] / t["horas"] - 1, 3) if t["gastas"] and t["horas"] else None
        d["certeira"] = self._certeira(t) if t["gastas"] else None
        return d

    def _movidas(self, a, b):
        """O que este computador registrou como movido para frente, com data original em [a, b). Mover e desfazer não conta."""
        acoes = []
        try:
            with open(ARQ_HIST, encoding="utf-8") as f:
                for linha in f:
                    try:
                        e = json.loads(linha)
                    except ValueError:
                        continue
                    if not isinstance(e, dict):
                        continue
                    if e.get("movidas"):
                        acoes.append(e["movidas"])
                    elif e.get("acao") == "mover" and "itens" not in e and acoes:
                        acoes.pop()  # o Desfazer da última movida
        except OSError:
            pass
        r = {}
        for movs in acoes:
            for m in movs:
                de, para = m.get("de"), m.get("para")
                if not de or not a.isoformat() <= de < b.isoformat() or (para and para <= de):
                    continue
                k = m.get("id") or m.get("nome")
                x = r.setdefault(k, {"id": m.get("id"), "nome": m.get("nome") or "", "de": de, "para": para, "vezes": 0})
                x["para"] = para
                x["vezes"] += 1
        return r

    def _escorregaram(self, a, b, tarefas, meu=True):
        """Tarefas do período que mudaram para frente ou passaram da data ainda abertas (uma linha por tarefa)."""
        hoje = self.hoje().isoformat()
        r = self._movidas(a, b) if meu else {}
        for x in r.values():
            x["motivo"] = "movida"
        ids = [k for k in r if isinstance(k, int)]
        atuais = {}
        for i in range(0, len(ids), 200):
            try:
                atuais.update({k: self.simplificar(t) for k, t in self.ler_brutas(ids[i:i + 200]).items()})
            except OdooErro:
                break
        for t in tarefas:
            if t["dia_fim"] and a.isoformat() <= t["dia_fim"] < b.isoformat() and t["dia_fim"] < hoje \
                    and t["estado"] not in (FEITO, CANCELADO):
                x = r.setdefault(t["id"], {"id": t["id"], "nome": t["nome"], "de": t["dia_fim"], "vezes": 0})
                x["para"], x["motivo"] = None, "aberta"
                atuais[t["id"]] = t
        lst = []
        for k, x in r.items():
            t = atuais.get(k)
            if t:
                x.update({c: t[c] for c in ("nome", "codigo", "projeto", "projeto_id", "horas")})
                x["feita"] = t["estado"] == FEITO
            lst.append(x)
        return sorted(lst, key=lambda x: x["de"], reverse=True)

    def _linhas_horas(self, uids, a, b, campos=("user_id", "project_id", "unit_amount", "date")):
        return self.odoo.ler("account.analytic.line", [["user_id", "in", list(uids)], ["project_id", "!=", False],
                                                       ["date", ">=", a.isoformat()], ["date", "<", b.isoformat()]], list(campos))

    def _desde(self, linhas, uids, a):
        """{uid: dia} de quem começou a lançar horas no meio do período (nada nos 60 dias antes dele):
        a jornada esperada conta só a partir daí, para quem entrou depois ou passou a usar as planilhas agora."""
        try:
            antes = {m2o(l_.get("user_id"))[0] for l_ in self._linhas_horas(uids, a - dt.timedelta(days=60), a, ("user_id",))}
        except OdooErro:
            return {}
        r = {}
        for l_ in linhas:
            u, k = m2o(l_.get("user_id"))[0], str(l_.get("date"))[:10]
            if u not in antes and (u not in r or k < r[u]):
                r[u] = k
        return {u: dt.date.fromisoformat(k) for u, k in r.items() if k > a.isoformat()}

    def _pessoa_ok(self, pessoa):
        """Os números de outra pessoa são só para gerentes de projeto."""
        eu = self.odoo.meu_uid()
        uid = int(pessoa) if pessoa else eu
        if uid != eu and not (PRODUTIVIDADE and self.gerente()):
            raise OdooErro("Só gerentes de projeto veem os números de outras pessoas.")
        return uid

    def gerente(self):
        agora = utcnow()
        c = getattr(self, "_ger", None)
        if not c or (agora - c[0]).total_seconds() > 1800:
            c = self._ger = (agora, self._gerente_algum())
        return c[1]

    def numeros(self, tipo="mes", ref=None, ini=None, fim=None, pessoa=None):
        self.preparar()
        uid = self._pessoa_ok(pessoa)
        eu = uid == self.odoo.meu_uid()
        a, b, ant = self.periodo(tipo, ref, ini, fim)
        hoje = self.hoje()
        cap = self._capacidades([uid], a)[uid]
        dias = [a + dt.timedelta(days=i) for i in range((b - a).days)]
        caps = {d: cap(d) for d in dias}
        aviso = None
        try:
            linhas = self._linhas_horas([uid], a, b)
        except OdooErro as e:
            linhas, aviso = [], str(e)
        desde = self._desde(linhas, [uid], a).get(uid)
        if desde:
            caps = {d: (h if d >= desde else 0.0) for d, h in caps.items()}
        por_dia, por_proj = {}, {}
        for l_ in linhas:
            h = float(l_.get("unit_amount") or 0)
            k = str(l_.get("date"))[:10]
            por_dia[k] = por_dia.get(k, 0) + h
            pid, nome = m2o(l_.get("project_id"))
            p = por_proj.setdefault(pid, {"projeto_id": pid, "projeto": nome, "horas": 0.0})
            p["horas"] = round(p["horas"] + h, 2)
        # uma leitura só para o período e o anterior (comparação da precisão)
        todas = self.ler_intervalo(ant, b, pessoa=uid)
        tm = self._no_periodo(todas, a, b)
        feitas = [t for t in tm if t["estado"] == FEITO]
        abertas = [t for t in tm if t["estado"] != FEITO]
        atras = [t for t in abertas if t["dia_fim"] < hoje.isoformat()]
        if not eu and not linhas and any(t["gastas"] for t in feitas):
            aviso = "O Odoo não deixou ver as horas lançadas por esta pessoa. Peça ao administrador acesso às planilhas de horas da equipe."
        soma = lambda L: round(sum(t["horas"] or 0 for t in L), 2)  # noqa: E731
        fer, parc = self.fer(pessoal=False), self.parciais(pessoal=False)
        nomes_fer = {k: v.get("nome") for k, v in self.folgas_coletivas().get("dias", {}).items()}
        folgas = []
        for d in dias:
            k = d.isoformat()
            if d.weekday() >= 5:
                continue
            if d in fer:
                folgas.append({"dia": k, "nome": nomes_fer.get(k) or "Feriado", "tipo": "feriado"})
            elif k in cap.folgas:
                folgas.append({"dia": k, "nome": cap.folgas[k], "tipo": "meio" if k in cap.meias else "folga"})
            elif k in parc:
                folgas.append({"dia": k, "nome": nomes_fer.get(k) or "Meio expediente", "tipo": "meio"})
        return {
            "ini": a.isoformat(), "fim": b.isoformat(), "tipo": tipo, "hoje": hoje.isoformat(), "pessoa": uid, "eu": eu, "aviso": aviso,
            "desde": desde.isoformat() if desde else None,
            "capacidade": round(sum(caps.values()), 2), "esperado": round(sum(h for d, h in caps.items() if d < hoje), 2),
            "lancadas": round(sum(por_dia.values()), 2),
            "lancadas_ate_ontem": round(sum(h for k, h in por_dia.items() if k < hoje.isoformat()), 2),
            "uteis_restantes": sum(1 for d, h in caps.items() if d >= hoje and h > 0),
            "dias": [{"dia": d.isoformat(), "cap": caps[d], "horas": round(por_dia.get(d.isoformat(), 0), 2)} for d in dias],
            "por_projeto": sorted(por_proj.values(), key=lambda x: -x["horas"]),
            "tarefas": {"feitas": len(feitas), "h_feitas": soma(feitas), "abertas": len(abertas), "h_abertas": soma(abertas),
                        "atrasadas": len(atras), "h_atrasadas": soma(atras)},
            "lista_feitas": sorted((self._det(t) for t in feitas), key=lambda t: t["dia_fim"], reverse=True),
            "precisao": self._precisao(tm), "precisao_anterior": self._precisao(self._no_periodo(todas, ant, a)),
            "escorregaram": self._escorregaram(a, b, tm, eu), "folgas": folgas,
        }

    def precisao_historico(self, tipo="ano", ref=None, ini=None, fim=None, pessoa=None):
        """Precisão de previsão ao longo do tempo, para a pessoa se avaliar."""
        self.preparar()
        uid = self._pessoa_ok(pessoa)
        hoje = self.hoje()
        if tipo == "tudo":
            todas = [self.simplificar(t) for t in self.odoo.ler(
                "project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False], ["state", "=", FEITO],
                                 [self.campos["fim"], "!=", False]], self.campos_tarefa())]
            com = [t["dia_fim"] for t in todas if t["gastas"]]
            a = dt.date.fromisoformat(min(com)).replace(day=1) if com else hoje.replace(day=1)
            b, ant = max(self._soma_meses(hoje, 1), dt.date.fromisoformat(max(com)) + dt.timedelta(days=1) if com else hoje), None
        else:
            a, b, ant = self.periodo(tipo, ref, ini, fim)
            todas = self.ler_intervalo(ant, b, pessoa=uid)
        tm = self._no_periodo(todas, a, b)
        com = [t for t in tm if t["estado"] == FEITO and t["gastas"]]
        # barras: semanas (até ~1 mês), meses (até 18) ou trimestres
        ndias = (b - a).days
        passo = "semana" if ndias <= 45 else "mes" if ndias <= 560 else "trimestre"
        cortes, x = [], a
        while x < b:
            if passo == "semana":
                y = x + dt.timedelta(days=7 - x.weekday())
            else:
                n = 1 if passo == "mes" else 3
                y = self._soma_meses(dt.date(x.year, (x.month - 1) // n * n + 1, 1), n)
            cortes.append((x, min(y, b)))
            x = y
        serie = [{"ini": p.isoformat(), "fim": (q - dt.timedelta(days=1)).isoformat(), "futuro": p > hoje,
                  **self._precisao(self._no_periodo(tm, p, q))} for p, q in cortes]
        tipos = {}
        for t in com:
            if t["horas"] and tipo_atividade(t["nome"]):
                g = tipos.setdefault(tipo_atividade(t["nome"]), [0.0, 0.0, 0])
                g[0] += t["horas"]
                g[1] += t["gastas"]
                g[2] += 1
        cp = [t for t in com if t["horas"]]
        prev, real = sum(t["horas"] for t in cp), sum(t["gastas"] for t in cp)
        det = [self._det(t) for t in com]
        return {"ini": a.isoformat(), "fim": b.isoformat(), "tipo": tipo, "passo": passo, "hoje": hoje.isoformat(),
                "precisao": self._precisao(tm), "anterior": self._precisao(self._no_periodo(todas, ant, a)) if ant else {"valor": None},
                "desvio": round(real / prev - 1, 3) if prev else None, "sem_horas": sum(1 for t in tm if t["estado"] == FEITO and not t["gastas"]),
                "serie": serie,
                "tipos": sorted(({"tipo": k, "desvio": round(g[1] / g[0] - 1, 3), "vezes": g[2]} for k, g in tipos.items()),
                                key=lambda x: (-abs(x["desvio"]), x["tipo"]))[:12],
                "tarefas": sorted(det, key=lambda t: -abs(t["desvio"] or 0))}

    def produtividade(self, tipo="mes", ref=None, ini=None, fim=None):
        """Relatório da equipe: uma linha por pessoa. Só para gerentes de projeto."""
        self.preparar()
        if not (PRODUTIVIDADE and self.gerente()):
            raise OdooErro("O relatório de produtividade é só para gerentes de projeto.")
        a, b, _ = self.periodo(tipo, ref, ini, fim)
        eu, hoje = self.odoo.meu_uid(), self.hoje()
        us = self.usuarios()
        try:
            func = {m2o(e.get("user_id"))[0] for e in self.odoo.ler("hr.employee.public", [["user_id", "!=", False]], ["user_id"])}
            us = [u for u in us if u["id"] in func] or us
        except OdooErro:
            pass
        ids = [u["id"] for u in us]
        ultimo = min(b - dt.timedelta(days=1), max(hoje, a)).replace(day=1)
        meses = [self._soma_meses(ultimo, -i) for i in (3, 2, 1, 0)]
        todas = self.ler_intervalo(min(a, meses[0]), max(b, self._soma_meses(ultimo, 1)), pessoa=ids)
        aviso = None
        try:
            linhas = self._linhas_horas(ids, a, b, ("user_id", "unit_amount", "date"))
        except OdooErro as e:
            linhas, aviso = [], str(e)
        horas, ate = {}, {}
        for l_ in linhas:
            u, h = m2o(l_.get("user_id"))[0], float(l_.get("unit_amount") or 0)
            horas[u] = horas.get(u, 0) + h
            if str(l_.get("date"))[:10] < hoje.isoformat():
                ate[u] = ate.get(u, 0) + h
        caps, desde = self._capacidades(ids, a), self._desde(linhas, ids, a)
        dias = [a + dt.timedelta(days=i) for i in range((b - a).days)]
        r = []
        for u in us:
            minhas = [t for t in todas if u["id"] in t["pessoas_ids"]]
            tm = self._no_periodo(minhas, a, b)
            if not tm and not horas.get(u["id"]):
                continue
            feitas = [t for t in tm if t["estado"] == FEITO]
            cap = caps[u["id"]]
            esperado = sum(cap(d) for d in dias if desde.get(u["id"], a) <= d < hoje)
            r.append({"id": u["id"], "nome": u["nome"], "eu": u["id"] == eu, "lancadas": round(horas.get(u["id"], 0), 2),
                      "ate_ontem": round(ate.get(u["id"], 0), 2), "esperado": round(esperado, 2),
                      "desde": desde[u["id"]].isoformat() if u["id"] in desde else None,
                      "ocupacao": round(ate.get(u["id"], 0) / esperado, 3) if esperado else None,
                      "feitas": len(feitas), "h_feitas": round(sum(t["horas"] or 0 for t in feitas), 2),
                      "atrasadas": sum(1 for t in tm if t["estado"] != FEITO and t["dia_fim"] < hoje.isoformat()),
                      "precisao": self._precisao(tm),
                      "tendencia": [{"mes": m.isoformat(), **self._precisao(self._no_periodo(minhas, m, self._soma_meses(m, 1)))} for m in meses]})
        outros = [x for x in r if not x["eu"]]
        if not aviso and outros and not any(x["lancadas"] for x in outros) and \
                any(t["gastas"] for t in self._no_periodo(todas, a, b) if t["pessoas_ids"] != [eu]):
            aviso = ("O Odoo só mostrou as suas horas. Para ver as da equipe, o administrador precisa dar a você acesso "
                     "às planilhas de horas de todos (Planilhas de Horas → Oficial: todas as planilhas).")
        r.sort(key=lambda x: norm(x["nome"]))
        return {"ini": a.isoformat(), "fim": b.isoformat(), "tipo": tipo, "hoje": hoje.isoformat(), "pessoas": r, "aviso": aviso}

    # ---------- horas que sobraram ao fechar o dia e ficaram para lançar depois
    def _ler_horas_pend(self):
        try:
            with open(ARQ_HORAS_PEND, encoding="utf-8") as f:
                return {k for k in json.load(f) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(k))}
        except (OSError, ValueError, TypeError):
            return set()

    def marcar_horas_pend(self, dia, pendente):
        with self.trava:
            dias = self._ler_horas_pend()
            novo = dias | {dia} if pendente else dias - {dia}
            if novo != dias:
                self._gravar_local(ARQ_HORAS_PEND, sorted(novo))

    def horas_pendentes(self):
        """[{dia, horas}] dos dias deixados pendentes; some sozinho quando as horas são lançadas."""
        dias = sorted(self._ler_horas_pend())
        if not dias:
            return []
        a, b = dt.date.fromisoformat(dias[0]), dt.date.fromisoformat(dias[-1]) + dt.timedelta(days=1)
        uid = self.odoo.meu_uid()
        lanc = {}
        for l_ in self.odoo.ler("account.analytic.line", [["user_id", "=", uid], ["date", ">=", a.isoformat()],
                                                         ["date", "<", b.isoformat()]], ["unit_amount", "date"]):
            k = str(l_.get("date"))[:10]
            lanc[k] = lanc.get(k, 0) + float(l_.get("unit_amount") or 0)
        cap = self._capacidades([uid], a)[uid]
        r = []
        for k in dias:
            falta = round(cap(dt.date.fromisoformat(k)) - lanc.get(k, 0), 2)
            if falta > 0.01:
                r.append({"dia": k, "horas": falta})
            else:
                self.marcar_horas_pend(k, False)
        return r

    # ---------- tela inicial: o mês do funcionário
    def _eu_funcionario(self):
        uid = self.odoo.meu_uid()
        try:
            f = self.odoo.chamar("hr.employee.public", "fields_get", attributes=["type"])
            cs = [c for c in ("name", "job_title", "job_id", "image_128", "avatar_128") if c in f]
            e = self.odoo.ler("hr.employee.public", [["user_id", "=", uid]], cs, limit=1)
            return e[0] if e else {}
        except Exception:  # noqa: BLE001
            return {}

    def foto(self):
        """Foto do funcionário no Odoo (bytes) ou None. Guarda por 1 hora."""
        agora = utcnow()
        if getattr(self, "_foto", None) and (agora - self._foto[0]).total_seconds() < 3600:
            return self._foto[1]
        e = self._eu_funcionario()
        img = e.get("image_128") or e.get("avatar_128")
        dados = None
        if img:
            try:
                dados = base64.b64decode(img)
            except Exception:  # noqa: BLE001
                dados = None
        if not dados:
            try:
                u = self.odoo.ler("res.users", [["id", "=", self.odoo.meu_uid()]], ["image_128"], limit=1)
                if u and u[0].get("image_128"):
                    dados = base64.b64decode(u[0]["image_128"])
            except Exception:  # noqa: BLE001
                pass
        if dados and dados.lstrip().startswith(b"<svg"):
            dados = None  # avatar automático do Odoo (só a inicial): a tela desenha a nossa
        self._foto = (agora, dados)
        return dados

    def inicio(self):
        self.preparar()
        uid = self.odoo.meu_uid()
        hoje = self.hoje()
        n = self.numeros("mes")
        cap = self._capacidades([uid], hoje - dt.timedelta(days=7))[uid]
        # agenda de hoje, pendências e próximo dia livre
        seg = hoje - dt.timedelta(days=hoje.weekday())
        sem = self.ler_semana(seg)
        # no Início, atrasada é qualquer tarefa aberta com data antes de hoje (inclusive dias desta semana que já passaram)
        ja = {t["id"] for t in sem["atrasadas"]}
        desta = [t for t in sem["semana"] if t["dia_fim"] and t["dia_fim"] < hoje.isoformat()
                 and t["estado"] not in (FEITO, CANCELADO, PENDENTE) and t["id"] not in ja]
        sem["atrasadas"] = sorted(desta, key=lambda t: t["dia_fim"], reverse=True) + sem["atrasadas"]
        agenda = sorted([t for t in sem["semana"] if t["dia"] == hoje.isoformat() and t["estado"] != CANCELADO],
                        key=lambda t: (t["ini"] or "99", t["nome"]))
        lanc_hoje = self._lancado_hoje(hoje)
        sobras = []
        try:
            sobras = [t for t in self.sobras(seg) if t["motivo"] == "sem_horas"]
        except OdooErro:
            pass
        try:
            horas_pend = self.horas_pendentes()
        except OdooErro:
            horas_pend = []
        futuras = self.ler_intervalo(hoje, hoje + dt.timedelta(days=84))
        ocup = {}
        for t in futuras:
            if t["dia"] and t["estado"] not in (CANCELADO,):
                ocup[t["dia"]] = ocup.get(t["dia"], 0) + (t["horas"] or 0)
        livre = None
        for i in range(84):
            d = hoje + dt.timedelta(days=i)
            sobra = cap(d) - ocup.get(d.isoformat(), 0)
            if cap(d) > 0 and sobra >= 0.5:
                livre = {"dia": d.isoformat(), "livre": round(sobra, 2)}
                break
        ocup_sem = [{"dia": (seg + dt.timedelta(days=i)).isoformat(),
                     "cap": cap(seg + dt.timedelta(days=i)),
                     "horas": round(sum(t["horas"] or 0 for t in sem["semana"] if t["dia"] == (seg + dt.timedelta(days=i)).isoformat()
                                        and t["estado"] != CANCELADO), 2)} for i in range(5)]
        # próximos marcos dos projetos em que tenho tarefa
        marcos = []
        try:
            import painel
            cs_, ci = self._campos_marco()
            eu_t = self.odoo.ler("project.task", [["user_ids", "in", [uid]], ["project_id", "!=", False],
                                                  ["state", "not in", [FEITO, CANCELADO]]], ["project_id"])
            pids = sorted({m2o(t["project_id"])[0] for t in eu_t if t.get("project_id")})
            if pids:
                fs = [f for f in ("name", "deadline", "is_reached", "project_id", ci) if f and f in cs_]
                lim = (hoje + dt.timedelta(days=14)).isoformat()
                ms = []
                for m in self.odoo.ler("project.milestone", [["project_id", "in", pids], ["is_reached", "=", False]], fs):
                    data = (m.get(ci) if ci else None) or m.get("deadline")
                    if not data or str(data)[:10] > lim:
                        continue
                    ms.append(m)
                if ms:
                    ligadas = self.odoo.ler("project.task", [["milestone_id", "in", [m["id"] for m in ms]],
                                                             ["user_ids", "in", [uid]]], ["milestone_id", "state"]) if self.campos.get("marco") else []
                    for m in ms:
                        mine = [t for t in ligadas if m2o(t.get("milestone_id"))[0] == m["id"] and t.get("state") != CANCELADO]
                        pid, pnome = m2o(m.get("project_id"))
                        interno = (m.get(ci) or None) if ci else None
                        marcos.append({"id": m["id"], "nome": m.get("name") or "", "sigla": painel.sigla_marco(m.get("name")),
                                       "projeto_id": pid, "projeto": pnome,
                                       "codigo": (re.match(r"^\s*(\d{3,5})", pnome or "") or [None, ""])[1],
                                       "data": m.get("deadline") or None, "interno": interno,
                                       "alvo": str(interno or m.get("deadline"))[:10],
                                       "feitas": sum(1 for t in mine if t.get("state") == FEITO), "total": len(mine)})
            marcos.sort(key=lambda m: m["alvo"])
        except Exception:  # noqa: BLE001
            marcos = []
        e = self._eu_funcionario()
        cargo = e.get("job_title") or (m2o(e.get("job_id"))[1] if e.get("job_id") else "") or ""
        return {
            "hoje": hoje.isoformat(), "nome": (e.get("name") or self.nome_usuario or ""), "cargo": cargo,
            "tem_foto": bool(self.foto()), "capa": self.capa_info(),
            "numeros": n,
            "agenda": [{**t, "lancado": lanc_hoje.get(t["id"], 0)} for t in agenda],
            "lancado_hoje": round(sum(lanc_hoje.values()), 2), "crono": self.crono(),
            "marcos": marcos[:6],
            "pendencias": {"atrasadas": sem["atrasadas"][:8], "pendencias": sem["pendencias"][:8],
                           "sem_horas": sobras[:5], "backlog": sem["sem_data"][:5],
                           "n": {"atrasadas": len(sem["atrasadas"]), "pendencias": len(sem["pendencias"]),
                                 "sem_horas": len(sobras), "backlog": len(sem["sem_data"])}},
            "livre": livre, "semana": ocup_sem, "folgas_mes": n["folgas"], "horas_pend": horas_pend,
        }

    # capa da tela inicial: guardada só neste computador
    def capa_info(self):
        try:
            with open(ARQ_AJUSTES, encoding="utf-8") as f:
                tipo = json.load(f).get("capa") or "grelha"
        except (OSError, ValueError):
            tipo = "grelha"
        if tipo == "imagem" and not os.path.isfile(ARQ_CAPA):
            tipo = "grelha"
        return {"tipo": tipo, "v": int(os.path.getmtime(ARQ_CAPA)) if tipo == "imagem" else 0}

    def salvar_capa(self, d):
        tipo = str(d.get("tipo") or "")
        if tipo not in ("grelha", "trelica", "curvas", "planta", "imagem"):
            raise OdooErro("Capa desconhecida.")
        if tipo == "imagem":
            m = re.match(r"^data:image/(jpeg|png|webp);base64,(.+)$", str(d.get("imagem") or ""), re.S)
            if not m:
                raise OdooErro("Escolha uma imagem JPG ou PNG.")
            dados = base64.b64decode(m.group(2))
            if len(dados) > 4_000_000:
                raise OdooErro("Imagem grande demais (máximo 4 MB depois de reduzida).")
            with open(ARQ_CAPA, "wb") as f:
                f.write(dados)
        try:
            with open(ARQ_AJUSTES, encoding="utf-8") as f:
                aj = json.load(f)
        except (OSError, ValueError):
            aj = {}
        aj["capa"] = tipo
        with open(ARQ_AJUSTES, "w", encoding="utf-8") as f:
            json.dump(aj, f, ensure_ascii=False, indent=1)
        return {"ok": True, "msg": "Capa trocada", "capa": self.capa_info()}

    def duplicar(self, tid, dia=None):
        with self.trava:
            c = self.preparar()
            brutas = self.ler_brutas([tid])
            t = brutas.get(tid)
            if not t:
                raise OdooErro("Tarefa não encontrada.")
            s = self.simplificar(t)
            fer = self.fer()
            if dia:
                alvo = dt.date.fromisoformat(dia)
            else:
                base = dt.date.fromisoformat(s["dia"]) if s["dia"] else self.hoje()
                alvo = self.proximo_util(base, fer)
            v = {"name": t["name"], "project_id": s["projeto_id"], "user_ids": [[6, 0, list(t.get("user_ids") or [])]]}
            sid, _ = m2o(t.get("stage_id"))
            if sid:
                v["stage_id"] = sid
            if c.get("horas") and t.get(c["horas"]):
                v[c["horas"]] = t[c["horas"]]
            ocup = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(alvo) if x["fim"]]
            h0, h1 = self.encaixe(alvo, s["horas"] or self.cfg.capacidade, ocup)
            v.update(self.vals_horario(alvo, h0, h1))
            v.update(self.vals_status("Alocada"))
            ids = self.odoo.criar("project.task", [v])
            self.empilhar("duplicar", [{"tipo": "arquivar", "ids": ids}])
            self.registrar("duplicar", {"de": tid, "para": ids, "dia": alvo.isoformat()})
            return {"ok": True, "msg": f"Cópia criada em {alvo.strftime('%d/%m')}", "ids": ids}

    # ---------- dividir uma tarefa em partes (a original vira a parte 1)
    @staticmethod
    def _nomes_divisao(nome, n, horas):
        base = re.sub(r"\s*-\s*\d+(?:[.,]\d+)?\s*H\s*$", "", (nome or "").strip(), flags=re.I).strip()
        ja_numerada = bool(re.search(r"\s\d+\s*/\s*\d+$", base))
        r = []
        for i, h in enumerate(horas, 1):
            hh = int(h) if float(h).is_integer() else str(round(h, 2)).replace(".", ",")
            parte = f" ({i}/{n})" if ja_numerada else f" {i}/{n}"
            r.append(f"{base}{parte} - {hh}H")
        return r

    def _fim_de(self, h0, horas):
        a0, a1 = self.cfg.almoco_ini, self.cfg.almoco_fim
        fim = h0 + horas
        if h0 < a0 < fim:
            fim += a1 - a0
        return min(fim, 23.99)

    def plano_divisao(self, d):
        self.preparar()
        tid = int(d["id"])
        t = self.ler_brutas([tid]).get(tid)
        if not t:
            raise OdooErro("Tarefa não encontrada.")
        s_ = self.simplificar(t)
        n = max(2, min(20, int(d.get("partes") or 2)))
        total = float(s_["horas"] or 0) or self.cfg.capacidade
        hs = d.get("horas")
        if isinstance(hs, list) and len(hs) == n and all(hs):
            horas = [round(float(str(x).replace(",", ".")), 2) for x in hs]
            if any(h <= 0 or h > 24 for h in horas):
                raise OdooErro("As horas de cada parte precisam estar entre 0 e 24.")
        else:
            base = max(0.5, (int(total / n * 2)) / 2)
            horas = [base] * (n - 1) + [round(max(0.5, total - base * (n - 1)), 2)]
        nomes = self._nomes_divisao(t.get("name"), n, horas)
        dias_esc = d.get("dias") if isinstance(d.get("dias"), list) and len(d.get("dias")) == n else None
        pular, cheios = d.get("pular", True), d.get("cheios", True)
        fer = self.fer()
        partes = []
        if dias_esc:
            for i in range(n):
                partes.append({"dia": dias_esc[i] or None, "nota": ""})
        elif not s_["dia"]:
            partes = [{"dia": None, "nota": "sem data (backlog)"} for _ in range(n)]
        else:
            carga = {}
            d0 = dt.date.fromisoformat(s_["dia"])
            partes.append({"dia": d0.isoformat(), "nota": ""})
            ult = d0
            for i in range(1, n):
                dd, pulou = ult + dt.timedelta(days=1), []
                for _ in range(120):
                    bom = (not pular) or self.util(dd, fer)
                    if bom and cheios:
                        if dd not in carga:
                            carga[dd] = sum(x["horas"] or 0 for x in self.tarefas_do_dia(dd, exceto=(tid,)))
                        bom = carga[dd] + horas[i] <= self.cfg.cap(dd) + 0.01
                    if bom:
                        break
                    pulou.append(dd)
                    dd += dt.timedelta(days=1)
                carga[dd] = carga.get(dd, 0) + horas[i]
                cheio = [x for x in pulou if self.util(x, fer)]
                nota = ""
                if cheio:
                    nota = "pulou " + ", ".join(x.strftime("%d/%m") for x in cheio[:3]) + (" (cheio)" if len(cheio) == 1 else " (cheios)")
                partes.append({"dia": dd.isoformat(), "nota": nota})
                ult = dd
        for i, p_ in enumerate(partes):
            p_.update({"parte": f"{i + 1}/{n}", "nome": nomes[i], "horas": horas[i]})
        partes[0]["nota"] = ("original" + (f" · {fmt_h(s_['gastas'])} já lançadas ficam aqui" if s_.get("gastas") else "")
                             + (" · " + partes[0]["nota"] if partes[0]["nota"] else ""))
        for p_ in partes[1:]:
            p_["nota"] = "nova" + (" · " + p_["nota"] if p_["nota"] else "")
        return {"tarefa": s_, "previsto": total, "total": round(sum(horas), 2), "partes": partes}

    def dividir(self, d):
        with self.trava:
            c = self.preparar()
            tid = int(d["id"])
            plano = self.plano_divisao(d)
            # nomes editados pelo usuário (opcional)
            nomes = d.get("nomes") if isinstance(d.get("nomes"), list) and len(d.get("nomes")) == len(plano["partes"]) else None
            if nomes:
                for p_, nm in zip(plano["partes"], nomes):
                    nm = " ".join(str(nm or "").split())[:200]
                    if nm:
                        p_["nome"] = nm
            brutas = self.ler_brutas([tid])
            t = brutas[tid]
            s_ = plano["tarefa"]
            chaves = ["name"] + [k for k in (c.get("horas"), c.get("ini"), c["fim"], c.get("status")) if k]
            desfaz = self.guardar_antes(brutas, chaves)
            # parte 1: a própria tarefa
            p1 = plano["partes"][0]
            v1 = {"name": p1["nome"]}
            if c.get("horas"):
                v1[c["horas"]] = p1["horas"]
            if p1["dia"]:
                dia1 = dt.date.fromisoformat(p1["dia"])
                if s_["dia"] == p1["dia"] and s_["ini"]:
                    h0 = self.cfg.hm(s_["ini"])
                else:
                    ocup = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(dia1, exceto=(tid,)) if x["fim"]]
                    h0 = self.encaixe(dia1, p1["horas"], ocup)[0]
                v1.update(self.vals_horario(dia1, h0, self._fim_de(h0, p1["horas"])))
            self.odoo.gravar("project.task", [tid], v1)
            # demais partes: cópias com o mesmo projeto, estágio, responsáveis, marco e marcadores
            base = {"project_id": s_["projeto_id"], "user_ids": [[6, 0, list(t.get("user_ids") or [])]]}
            sid, _ = m2o(t.get("stage_id"))
            if sid:
                base["stage_id"] = sid
            if c.get("marco") and t.get(c["marco"]):
                base[c["marco"]] = m2o(t.get(c["marco"]))[0]
            if c.get("tags") and t.get(c["tags"]):
                base[c["tags"]] = [[6, 0, list(t.get(c["tags"]) or [])]]
            vals_list, usados = [], {}
            for p_ in plano["partes"][1:]:
                v = dict(base, name=p_["nome"])
                if c.get("horas"):
                    v[c["horas"]] = p_["horas"]
                if p_["dia"]:
                    dia = dt.date.fromisoformat(p_["dia"])
                    if dia not in usados:
                        usados[dia] = [self.cfg.hm(x["fim"]) for x in self.tarefas_do_dia(dia, exceto=(tid,)) if x["fim"]]
                    h0, h1 = self.encaixe(dia, p_["horas"], usados[dia])
                    usados[dia].append(h1)
                    v.update(self.vals_horario(dia, h0, h1))
                    v.update(self.vals_status("Alocada"))
                else:
                    v.update(self.vals_status("Não Alocada"))
                vals_list.append(v)
            ids = self.odoo.criar("project.task", vals_list)
            self.empilhar("dividir", desfaz + [{"tipo": "arquivar", "ids": list(ids)}])
            self.registrar("dividir", {"id": tid, "novas": list(ids), "partes": [p_["nome"] for p_ in plano["partes"]]})
            n = len(plano["partes"])
            return {"ok": True, "msg": f"Tarefa dividida em {n} partes no Odoo", "ids": [tid] + list(ids)}

    def editar(self, tid, d):
        with self.trava:
            c = self.preparar()
            brutas = self.ler_brutas([tid])
            chaves = ["name", "stage_id", "user_ids"] + [k for k in (c.get("ini"), c["fim"], c.get("horas"), c.get("status")) if k]
            antes = self.guardar_antes(brutas, chaves)
            v = {}
            if d.get("nome", "").strip():
                v["name"] = d["nome"].strip()
            if d.get("estagio_id"):
                v["stage_id"] = int(d["estagio_id"])
            if isinstance(d.get("responsaveis"), list) and d["responsaveis"]:
                v["user_ids"] = [[6, 0, [int(x) for x in d["responsaveis"]]]]
            if c.get("horas") and d.get("horas") not in (None, ""):
                v[c["horas"]] = float(str(d["horas"]).replace(",", "."))
            if "dia" in d:
                if d["dia"]:
                    dia = dt.date.fromisoformat(d["dia"])
                    h0 = self.cfg.hm(d.get("ini") or self.cfg.inicio)
                    h1 = self.cfg.hm(d.get("fim") or self.cfg.fim)
                    v.update(self.vals_horario(dia, h0, h1))
                    v.update(self.vals_status("Alocada"))
                else:
                    v[c["fim"]] = False
                    if c.get("ini"):
                        v[c["ini"]] = False
                    v.update(self.vals_status("Não Alocada"))
            if v:
                self.odoo.gravar("project.task", [tid], v)
            self.empilhar("editar", antes)
            self.registrar("editar", {"id": tid, "mudou": list(v)})
            return {"ok": True, "msg": "Tarefa atualizada"}

    def faxina(self, ids):
        with self.trava:
            c = self.preparar()
            ids = [int(i) for i in ids]
            feitos = []
            for i in range(0, len(ids), 100):
                lote = ids[i:i + 100]
                self.odoo.gravar("project.task", lote, {"state": FEITO, **self.vals_status("Concluída")})
                feitos += lote
            # para desfazer: volta tudo para em andamento + Alocada
            self.empilhar("faxina", [{"tipo": "write", "ids": feitos,
                                      "vals": {"state": ANDAMENTO, **self.vals_status("Alocada")}}])
            self.registrar("faxina", {"ids": feitos})
            return {"ok": True, "msg": f"{len(feitos)} tarefas marcadas como concluídas"}

    def desfazer(self):
        self._fm = None
        with self.trava:
            if not self.desfazer_pilha:
                return {"ok": False, "msg": "Nada para desfazer"}
            item = self.desfazer_pilha.pop()
            for op in item["ops"]:
                modelo = op.get("modelo", "project.task")
                if op["tipo"] == "write":
                    self.odoo.gravar(modelo, op["ids"], op["vals"])
                elif op["tipo"] == "arquivar":
                    self.odoo.gravar(modelo, op["ids"], {"active": False})
                elif op["tipo"] == "apagar":
                    self.odoo.apagar(modelo, op["ids"])
                elif op["tipo"] == "criar":
                    self.odoo.criar(modelo, self._campos_folga(op["vals_list"]) if modelo == "resource.calendar.leaves" else op["vals_list"])
            if any(op.get("modelo") == "resource.calendar.leaves" for op in item["ops"]):
                self.folgas_coletivas(forcar=True)
            self.registrar("desfazer", {"acao": item["desc"]})
            return {"ok": True, "msg": f"Desfeito: {item['desc']}"}

    # ---------- cronômetro (fica salvo no seu computador)
    def crono(self):
        try:
            with open(ARQ_CRONO, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def iniciar_crono(self, tid, nome="", projeto_id=None):
        with self.trava:
            msg = ""
            atual = self.crono()
            if atual and atual.get("id") != tid:
                msg = self.parar_crono() or ""
            with open(ARQ_CRONO, "w", encoding="utf-8") as f:
                json.dump({"id": tid, "nome": nome, "projeto_id": projeto_id,
                           "inicio": utcnow().isoformat(timespec="seconds")}, f)
            return {"ok": True, "msg": "Cronômetro ligado" + (f" · {msg} lançadas na anterior" if msg else "")}

    def parar_crono(self, se_for=None):
        atual = self.crono()
        if not atual or (se_for is not None and atual.get("id") != se_for):
            return None
        ini = dt.datetime.fromisoformat(atual["inicio"])
        horas = (utcnow() - ini).total_seconds() / 3600
        try:
            os.remove(ARQ_CRONO)
        except OSError:
            pass
        if horas < 1 / 60:
            return None
        horas = round(horas, 2)
        pid = atual.get("projeto_id")
        if not pid:
            t = self.ler_brutas([atual["id"]]).get(atual["id"]) or {}
            pid, _ = m2o(t.get("project_id"))
        self.odoo.criar("account.analytic.line", [{
            "task_id": atual["id"], "project_id": pid, "unit_amount": horas,
            "name": "PROJECT · cronômetro", "date": self.hoje().isoformat()}])
        self.registrar("horas", {"id": atual["id"], "horas": horas})
        hh, mm = int(horas), int(round(horas % 1 * 60))
        return f"{hh}h{mm:02d}"

    def pausar_crono(self):
        with self.trava:
            r = self.parar_crono()
            return {"ok": True, "msg": f"{r} lançadas no Odoo" if r else "Cronômetro parado (menos de 1 min, nada lançado)"}


# ================================================================ demonstração
class OdooFalso:
    """Odoo de mentira, em memória, para --demo e para testes."""

    def __init__(self, hoje):
        self.uid, self.modo = 2, "demo"
        self.prox = 5000
        self.notas, self.horas = [], []
        self.hoje = hoje
        self.status = {"criada": "criada", "nao alocada": "nao_alocada", "alocada": "alocada",
                       "concluida": "concluida", "com pendencias": "pendencias"}
        P = [(1220, "1220 - EDF_MAR-R-CALHAU", "ETAPA 07: PROJETO EXECUTIVO"),
             (1261, "1261 - EDF_TORRE-REMODELAGEM", "ETAPA 04: CONCEPÇÃO"),
             (1266, "1266 - EDF_MARAH", "ETAPA 04: CONCEPÇÃO"),
             (1176, "1176 - IDIBRA", "ETAPA 7: PROJETO EXECUTIVO"),
             (1243, "1243 - MIRANTES", "ETAPA 7: PROJETO EXECUTIVO"),
             (1216, "1216 - RADIER", "ETAPA 8: REVISÃO PRÉ-ENTREGA"),
             (1260, "1260 - CONCEPT", "ETAPA 06: PRÉ-EXECUTIVO"),
             (1178, "1178 - EDF_MEIRELES", "ETAPA 10: REVISÃO PÓS-EXECUTIVO"),
             (9, "ESCRITÓRIO", "")]
        ger = {1178: 2, 1220: 2, 1261: 2, 1266: 7, 1176: 8, 1243: 7, 1216: 2, 1260: 8, 9: 8}
        cli = {1220: "MAR CONSTRUÇÕES", 1261: "BTB ENGENHARIA", 1266: "MARAH INC.", 1176: "IDIBRA", 1243: "MIRANTES SPE",
               1216: "RADIER CONSTRUTORA", 1260: "CONCEPT", 1178: "MEIRELES SPE", 9: ""}
        tp = {1220: [1, 2], 1261: [1, 3], 1266: [4], 1176: [4], 1243: [1, 2], 1216: [3], 1260: [1, 3], 1178: [1], 9: []}
        self.projetos = [{"id": i, "name": n, "stage_id": [i, e] if e else False, "type_ids": [100 + i],
                          "user_id": [ger[i], {2: "Você (demonstração)", 7: "Carla Souza", 8: "Pedro Alves"}[ger[i]]],
                          "partner_id": [500 + i, cli[i]] if cli[i] else False, "tag_ids": tp[i],
                          "x_studio_prazo_interno": (hoje + dt.timedelta(days=(i * 7) % 60 - 10)).isoformat() if i > 9 else False,
                          "x_studio_prazo_oficial": (hoje + dt.timedelta(days=(i * 7) % 60 + 5)).isoformat() if i > 9 else False}
                         for i, n, e in P]
        self.projetos.append({"id": 1150, "name": "1150 - EDF_ANTIGO-ENTREGUE", "stage_id": [1150, "ETAPA 9: ENTREGA/ENTREGUE"],
                              "type_ids": [], "user_id": [2, "Você (demonstração)"], "partner_id": False, "tag_ids": [4],
                              "x_studio_prazo_interno": False, "x_studio_prazo_oficial": False})
        nomes_p = ["ETAPA 00A: CADASTRAMENTO", "ETAPA 01: LIBERADO", "ETAPA 02: NO SPRINT", "ETAPA 03: LANÇAMENTO",
                   "ETAPA 04: CONCEPÇÃO", "ETAPA 5A: PRÉ-FORMA", "ETAPA 06: PRÉ-EXECUTIVO", "ETAPA 7: PROJETO EXECUTIVO",
                   "ETAPA 8: REVISÃO PRÉ-ENTREGA", "ETAPA 9: ENTREGA/ENTREGUE", "ETAPA 10: REVISÃO PÓS-EXECUTIVO", "SUSPENSOS", "CANCELADOS"]
        self.est_proj = [{"id": 900 + k, "name": n_, "sequence": k, "fold": n_ in ("SUSPENSOS", "CANCELADOS")}
                         for k, n_ in enumerate(nomes_p)]
        for p_ in self.projetos:
            if p_.get("stage_id"):
                cod = codigo_estagio(p_["stage_id"][1])
                e_ = next((x for x in self.est_proj if codigo_estagio(x["name"]) == cod), None)
                if e_:
                    p_["stage_id"] = [e_["id"], e_["name"]]
        self.tags = [{"id": 1, "name": "[TP] CONCRETO ARMADO 5+ PAV"}, {"id": 2, "name": "[TP] ALVENARIA ESTRUTURAL"},
                     {"id": 3, "name": "[TP] PROTENDIDO"}, {"id": 4, "name": "[TP] PRÉ-MOLDADO"}]
        self.usuarios = [{"id": 2, "name": "Você (demonstração)", "login": "voce", "share": False},
                         {"id": 7, "name": "Carla Souza", "login": "b", "share": False},
                         {"id": 8, "name": "Pedro Alves", "login": "a", "share": False},
                         {"id": 9, "name": "Marina Costa", "login": "m", "share": False},
                         {"id": 30, "name": "Cliente Portal", "login": "c", "share": True}]
        nomes_et = ["ETAPA 01: LIBERADO", "ETAPA 02: NO SPRINT", "ETAPA 03: LANÇAMENTO", "ETAPA 04: CONCEPÇÃO",
                    "ETAPA 5A: PRÉ-FORMA", "ETAPA 06: PRÉ-EXECUTIVO", "ETAPA 07: PROJETO EXECUTIVO",
                    "ETAPA 08: REVISÃO PRÉ-ENTREGA", "ETAPA 9: ENTREGUE"]
        self.tipos = [{"id": 200 + k, "name": n_, "sequence": k} for k, n_ in enumerate(nomes_et)]
        self.tipos += [{"id": 300, "name": "PLANEJAMENTO", "sequence": 0}, {"id": 301, "name": "REUNIÕES INTERNAS", "sequence": 1}]
        for p_ in self.projetos:
            p_["type_ids"] = [300, 301] if p_["id"] == 9 else [200 + k for k in range(len(nomes_et))]
        self.tarefas = []
        seg = hoje - dt.timedelta(days=hoje.weekday())

        def add(nome, pid, dia, h0=8, h1=17, horas=8, estado=ANDAMENTO, st="alocada"):
            self.prox += 1
            t = {"id": self.prox, "name": nome, "project_id": [pid, dict((p["id"], p["name"]) for p in self.projetos)[pid]],
                 "stage_id": self.estagio_do(pid), "state": estado, "user_ids": [2], "allocated_hours": horas,
                 "effective_hours": 0.0, "x_studio_status_da_tarefa": st, "active": True, "tag_ids": []}
            if dia is None:
                t["planned_date_begin"] = t["date_deadline"] = False
            else:
                t["planned_date_begin"] = (dt.datetime.combine(dia, dt.time()) + dt.timedelta(hours=h0 + 3)).strftime("%Y-%m-%d %H:%M:%S")
                t["date_deadline"] = (dt.datetime.combine(dia, dt.time()) + dt.timedelta(hours=h1 + 3)).strftime("%Y-%m-%d %H:%M:%S")
            self.tarefas.append(t)
            return t

        d = lambda n: seg + dt.timedelta(days=n)
        add("TORRE - ANÁLISE E REMODELAGEM 3/3 - 8H", 1261, d(0), estado=FEITO, st="concluida")
        add("CALHAU - ESCADA - 8H", 1220, d(1))
        add("RADIER - CONFERÊNCIA DE FORMAS - 1H", 1216, d(1), 16, 17, 1)
        add("MARAH - AJUSTES DE MODELO E PRÉ-FORMA R02 1/2 - 8H", 1266, d(2))
        add("MARAH - AJUSTES DE MODELO E PRÉ-FORMA R02 2/2 - 8H", 1266, d(3))
        add("IDIBRA - ARMADURA CISTERNA - 4H", 1176, d(4), 8, 12, 4)
        add("CALHAU - ESCADA 1/2 - 8H", 1220, d(-3))
        add("MIRANTES - PISCINA - 4H", 1243, d(-5), 13, 17, 4)
        add("RADIER - REMODELAGEM BIM 2/2 - 8H", 1216, d(-8), estado=PENDENTE, st="pendencias")
        add("AJUSTAR PROJETO MODELO", 9, None, horas=1.5, st="nao_alocada")
        add("CONCEPT - MODELAGEM TORRE", 1260, None, horas=0, st="nao_alocada")
        for nm in ("REVISÃO R03 - FÔRMAS DO TÉRREO", "REVISÃO R03 - ARMADURA DA RAMPA"):
            add(nm, 1178, None, horas=4, st="nao_alocada")["user_ids"] = []
        nomes = ["MEIRELES - DETALHAMENTO DA ESCADA - 8H", "MIRANTES - LIXEIRA - 4H", "PICI - MODELO BIM 2/3 - 8H",
                 "ED GARAGEM 1/3 - 8H", "MARAH - AJUSTES DE MODELO E PRÉ-FORMA R01 - 8H", "REUNIÃO DE ALINHAMENTO - 1H"]
        for k in range(60):
            dia = seg - dt.timedelta(days=12 + k * 6)
            while dia.weekday() > 4:
                dia -= dt.timedelta(days=1)
            add(nomes[k % len(nomes)], [1243, 1266, 1220, 1176, 1261, 9][k % 6], dia)
        # tarefas da equipe nos projetos que você gerencia
        for nome, pid_, dd, quem in [("CALHAU - FUNDAÇÕES - 8H", 1220, 1, 7), ("CALHAU - PILARES 1/2 - 8H", 1220, 2, 8),
                                     ("CALHAU - PILARES 2/2 - 8H", 1220, 3, 8), ("RADIER - LAJE TÉRREO - 8H", 1216, 2, 7),
                                     ("CALHAU - CAIXA D'ÁGUA - 8H", 1220, 8, 7)]:
            t = add(nome, pid_, d(dd))
            t["user_ids"] = [quem]
        # histórico já concluído, com horas lançadas (para o previsto x real)
        fator = {"ESCADA": 1.4, "LIXEIRA": 0.9, "MODELAGEM ESTRUTURAL": 1.13, "AJUSTES DE REVISÃO": 1.6, "ARMADURAS": 1.0}
        k = 0
        for tipo, f in fator.items():
            for rep_ in range(4 + k % 3):
                dia = seg - dt.timedelta(days=30 + k * 9 + rep_ * 13)
                while dia.weekday() > 4:
                    dia -= dt.timedelta(days=1)
                t = add(f"OBRA{rep_} - {tipo} - 8H", [1243, 1266, 1220, 1176, 1261][rep_ % 5], dia, estado=FEITO, st="concluida")
                t["effective_hours"] = round(8 * f, 2)
            k += 1
        # semana passada: concluídas sem horas e horas lançadas
        add("MARAH - AJUSTES DE MODELO E PRÉ-FORMA R01 - 8H", 1266, d(-4), estado=FEITO, st="concluida")
        add("IDIBRA - ARMADURA RESERVATÓRIO - 8H", 1176, d(-6), estado=FEITO, st="concluida")
        t = add("TORRE - ANÁLISE E REMODELAGEM 2/3 - 8H", 1261, d(-7), estado=FEITO, st="concluida")
        for pid_, h_, dd in [(1261, 7.5, -7), (1266, 6, -4), (1220, 8, -3), (1243, 4, -5), (9, 2, -6)]:
            tt = next((x for x in self.tarefas if x["project_id"][0] == pid_ and str(x["planned_date_begin"]).startswith(d(dd).isoformat())),
                      next(x for x in self.tarefas if x["project_id"][0] == pid_ and x["state"] != FEITO))
            self.lancar(tt["id"], h_, d(dd).isoformat())
        self.lancar(self.tarefas[0]["id"], 7.33, d(0).isoformat())
        # equipe: tarefas concluídas e horas, para o relatório de produtividade
        nomes_u = {7: "Carla Souza", 8: "Pedro Alves", 9: "Marina Costa"}
        for quem, desvios in {7: [1, .95, 1.3, 1.05], 8: [1.4, 1, 1.2, .7, 1.05], 9: [1, 1.08, .92]}.items():
            for i in range(80):
                dia = seg - dt.timedelta(days=i * 7 // 5)
                if dia.weekday() > 4 or (quem == 8 and i % 6 == 0):
                    continue
                h = 6 if quem == 9 else 8
                pid_ = [1220, 1261, 1176, 1243][(i // 3 + quem) % 4]
                curto = {1220: "CALHAU", 1261: "TORRE", 1176: "IDIBRA", 1243: "MIRANTES"}[pid_]
                t = add(f"{curto} - {['VIGAS', 'LAJES', 'PILARES', 'FUNDAÇÕES'][i % 4]} {i % 3 + 1}/3 - {h}H", pid_, dia, 8, 8 + h, h, FEITO, "concluida")
                t["user_ids"] = [quem]
                self.lancar(t["id"], round(h * desvios[i % len(desvios)], 2), dia.isoformat())
                self.horas[-1]["user_id"] = [quem, nomes_u[quem]]
        for quem, nome, pid_, dd in [(8, "CALHAU - VIGAS 2/3 - 8H", 1220, -4), (8, "TORRE - LAJES - 8H", 1261, -6), (7, "IDIBRA - CISTERNA - 4H", 1176, -3)]:
            add(nome, pid_, d(dd))["user_ids"] = [quem]

    def estagio_do(self, pid):
        p_ = next((x for x in self.projetos if x["id"] == pid), None)
        est = p_["stage_id"][1] if p_ and p_.get("stage_id") else ""
        alvo = codigo_estagio(est) if est else None
        for t in self.tipos:
            if t["id"] in (p_ or {}).get("type_ids", []) and (not alvo or codigo_estagio(t["name"]) == alvo):
                return [t["id"], t["name"]]
        return False

    def lancar(self, tid, horas, dia=None):
        for t in self.tarefas:
            if t["id"] == tid:
                t["effective_hours"] = round(t.get("effective_hours", 0) + horas, 2)
                pnome = t["project_id"]
                self.horas.append({"id": max((h["id"] for h in self.horas), default=0) + 1, "user_id": [2, "Você"], "task_id": [tid, t["name"]],
                                   "project_id": pnome, "unit_amount": horas, "date": dia or self.hoje.isoformat(),
                                   "name": "Mesa", "active": True})

    def _vale(self, r, cond):
        if cond in ("&", "|"):
            return True
        campo, op, val = cond
        v = r.get(campo)
        if isinstance(v, list) and v and not isinstance(v[0], int):
            v = v
        if campo.endswith("_id") and isinstance(v, list):
            v = v[0]
        if op == "in":
            return bool(set(v) & set(val)) if isinstance(v, list) else v in val
        if op == "not in":
            return v not in val
        if op == "=":
            return (v or False) == val if val is False else v == val
        if op == "!=":
            return v != val
        if v in (False, None):
            return False
        return {"<": v < val, ">": v > val, "<=": v <= val, ">=": v >= val}[op]

    def chamar(self, modelo, metodo, args=None, **kw):
        if metodo == "fields_get" and modelo == "project.task":
            sel = [[v, r] for r, v in [("Criada", "criada"), ("Não Alocada", "nao_alocada"), ("Alocada", "alocada"),
                                       ("Concluída", "concluida"), ("Com pendências", "pendencias")]]
            return {"project_id": {"string": "Projeto", "type": "many2one"}, "user_ids": {"string": "Responsáveis", "type": "many2many"},
                    "stage_id": {"string": "Estágio", "type": "many2one"}, "name": {"string": "Título", "type": "char"}, "planned_date_begin": {"string": "Data inicial", "type": "datetime"},
                    "date_deadline": {"string": "Prazo", "type": "datetime"}, "allocated_hours": {"string": "Tempo alocado", "type": "float"},
                    "effective_hours": {"string": "Horas gastas", "type": "float"}, "tag_ids": {"string": "Marcadores", "type": "many2many"},
                    "x_studio_status_da_tarefa": {"string": "Status da Tarefa", "type": "selection", "selection": sel},
                    "milestone_id": {"string": "Marco", "type": "many2one"},
                    "state": {"string": "Estado", "type": "selection"}}
        if metodo == "fields_get" and modelo == "project.milestone":
            return {"name": {"string": "Nome", "type": "char"}, "deadline": {"string": "Prazo", "type": "date"},
                    "is_reached": {"string": "Atingido", "type": "boolean"}, "reached_date": {"string": "Data de atingimento", "type": "date"},
                    "project_id": {"string": "Projeto", "type": "many2one"},
                    "x_studio_prazo_interno": {"string": "Prazo interno", "type": "date"},
                    "x_studio_etapa": {"string": "Etapa", "type": "selection",
                                       "selection": [["pre_forma", "Pré-forma"], ["executivo", "Executivo"], ["revisao", "Revisão"], ["outra", "Outra"]]},
                    "x_studio_palavras_chave": {"string": "Palavras-chave", "type": "char"}}
        if metodo == "fields_get" and modelo == "resource.calendar.leaves":  # como no Odoo da Qualitas: sem time_type
            return {k: {"type": "char"} for k in ("name", "date_from", "date_to", "resource_id", "calendar_id", "company_id")}
        if metodo == "fields_get" and modelo == "hr.employee.public":
            return {k: {"type": "char"} for k in ("name", "user_id", "job_title", "resource_calendar_id", "image_128")}
        if metodo == "fields_get" and modelo == "project.project":
            return {"name": {"string": "Nome", "type": "char"}, "stage_id": {"string": "Estágio", "type": "many2one"},
                    "user_id": {"string": "Gerente do Projeto", "type": "many2one"}, "partner_id": {"string": "Cliente", "type": "many2one"},
                    "tag_ids": {"string": "Marcadores", "type": "many2many"},
                    "x_studio_prazo_interno": {"string": "Prazo Interno", "type": "date"},
                    "x_studio_prazo_oficial": {"string": "Prazo Oficial", "type": "date"}}
        if modelo == "project.project.stage" and metodo == "search_read":
            return [dict(x) for x in self.est_proj]
        if not hasattr(self, "folgas_tab"):
            self._dados_rh()
        tabela = {"account.analytic.line": self.horas, "project.task": self.tarefas, "project.project": self.projetos,
                  "project.task.type": self.tipos, "project.tags": self.tags, "res.users": self.usuarios,
                  "resource.calendar.leaves": self.folgas_tab, "hr.employee.public": self.funcionarios, "resource.resource": self.recursos,
                  "resource.calendar.attendance": self.expediente, "project.milestone": self.marcos}.get(modelo)
        if metodo == "unlink":
            if modelo == "account.analytic.line":
                for h in [h for h in self.horas if h["id"] in kw["ids"]]:
                    for t in self.tarefas:
                        if t["id"] == h["task_id"][0]:
                            t["effective_hours"] = round(t.get("effective_hours", 0) - h["unit_amount"], 2)
                    self.horas.remove(h)
                return True
            tabela[:] = [x for x in tabela if x["id"] not in kw["ids"]]
            return True
        if metodo == "search_read":
            dom = kw.get("domain") or []
            pede_ativo = any(isinstance(c, (list, tuple)) and c and c[0] == "active" for c in dom)
            r = [x for x in tabela if (pede_ativo or x.get("active", True)) and all(self._vale(x, c) for c in dom)]
            if kw.get("order") == "id desc":
                r = sorted(r, key=lambda x: -x["id"])
            if kw.get("limit"):
                r = r[:kw["limit"]]
            return [{k: x.get(k) for k in kw.get("fields", x.keys())} | {"id": x["id"]} for x in r]
        if metodo == "write":
            for x in tabela:
                if x["id"] in kw["ids"]:
                    x.update(kw["vals"])
                    x["write_date"] = utcnow().strftime("%Y-%m-%d %H:%M:%S")
                    if isinstance(x.get("user_ids"), list) and x["user_ids"] and isinstance(x["user_ids"][0], list):
                        x["user_ids"] = list(x["user_ids"][0][2])
                    if isinstance(x.get("stage_id"), int) and not isinstance(x.get("stage_id"), bool):
                        fonte = self.est_proj if modelo == "project.project" else self.tipos
                        x["stage_id"] = [x["stage_id"], next((t["name"] for t in fonte if t["id"] == x["stage_id"]), "")]
                    if modelo == "project.project" and isinstance(x.get("user_id"), int) and not isinstance(x.get("user_id"), bool):
                        x["user_id"] = [x["user_id"], next((u["name"] for u in self.usuarios if u["id"] == x["user_id"]), "")]
            return True
        if metodo == "create" and modelo == "project.milestone":
            ids = []
            for v in kw["vals_list"]:
                self.prox += 1
                pnome = dict((p["id"], p["name"]) for p in self.projetos).get(v.get("project_id"), "")
                self.marcos.append({"is_reached": False, "reached_date": False, "x_studio_prazo_interno": False, **v,
                                    "id": self.prox, "project_id": [v["project_id"], pnome]})
                ids.append(self.prox)
            return ids
        if metodo == "create":
            ids = []
            for v in kw["vals_list"]:
                if modelo == "account.analytic.line":
                    self.lancar(v["task_id"], v["unit_amount"], v.get("date"))
                    ids.append(self.horas[-1]["id"])
                    continue
                self.prox += 1
                agora = utcnow().strftime("%Y-%m-%d %H:%M:%S")
                if not v.get("project_id"):  # tarefa pessoal (To-do)
                    t = {"id": self.prox, "active": True, "state": ANDAMENTO, "sequence": 10, "create_date": agora,
                         "write_date": agora, "planned_date_begin": False, "date_deadline": False, **v,
                         "project_id": False, "user_ids": v["user_ids"][0][2], "stage_id": False}
                    self.tarefas.append(t)
                    ids.append(t["id"])
                    continue
                pnome = dict((p["id"], p["name"]) for p in self.projetos)[v["project_id"]]
                t = {"id": self.prox, "active": True, "state": ANDAMENTO, "effective_hours": 0.0,
                     "planned_date_begin": False, "date_deadline": False, **v,
                     "project_id": [v["project_id"], pnome], "user_ids": v["user_ids"][0][2],
                     "stage_id": ([v["stage_id"], next((x["name"] for x in self.tipos if x["id"] == v["stage_id"]), "")]
                                  if v.get("stage_id") else self.estagio_do(v["project_id"]))}
                self.tarefas.append(t)
                ids.append(t["id"])
            return ids
        if metodo == "message_post":
            self.notas.append((kw.get("ids"), kw.get("body")))
            return 1
        raise OdooErro(f"demo: {modelo}.{metodo} não simulado")

    def ler(self, modelo, dominio, campos, **kw):
        return self.chamar(modelo, "search_read", domain=dominio, fields=campos, **kw)

    def _dados_rh(self):
        """Demonstração: horário de trabalho, folgas, um feriado coletivo e os marcos dos projetos."""
        d_ = lambda n: (self.hoje + dt.timedelta(days=n)).isoformat()
        nomes = dict((p["id"], p["name"]) for p in self.projetos)
        M = [(1260, "Pré-forma", -20, None, True), (1260, "Revisão R01", 2, 0, False), (1260, "Executivo", 7, 5, False),
             (1243, "Pré-forma", -11, None, True), (1243, "Revisão R01", -3, -5, False), (1243, "Executivo", 10, 7, False),
             (1220, "Pré-forma", 14, None, False), (1220, "Revisão R01", 25, 22, False), (1220, "Executivo – Fundações", 32, 29, False),
             (1220, "Executivo – Superestrutura", 46, 39, False),
             (1216, "Revisão R02", 65, None, False), (1216, "Executivo", 95, 88, False),
             (1176, "Pré-forma", 1, -2, False), (1176, "Revisão R01", 18, None, False), (1176, "Executivo", 39, 32, False)]
        self.marcos = []
        for k, (pid, nome, dl, di, ok) in enumerate(M):
            self.marcos.append({"id": 700 + k, "name": nome, "project_id": [pid, nomes.get(pid, "")], "deadline": d_(dl),
                                "is_reached": ok, "reached_date": d_(dl - 1) if ok else False,
                                "x_studio_prazo_interno": d_(di) if di is not None else False,
                                "x_studio_etapa": "executivo" if "Executivo" in nome else False,
                                "x_studio_palavras_chave": "fundação, estaca, bloco" if "Fundações" in nome else False})
        for t in self.tarefas:
            pid = m2o(t.get("project_id"))[0]
            if pid == 1220 and "ESCADA" in (t.get("name") or "").upper():
                t["milestone_id"] = [714 - 8, "Pré-forma"]
        def utc(d, h):
            return (dt.datetime.combine(d, dt.time()) + dt.timedelta(hours=h + 3)).strftime("%Y-%m-%d %H:%M:%S")
        seg = self.hoje - dt.timedelta(days=self.hoje.weekday())
        self.funcionarios = [{"id": 1, "name": "Você (demonstração)", "user_id": [2, "Você"], "resource_calendar_id": [1, "40h"], "job_title": "Projetista estrutural"},
                             {"id": 2, "name": "Carla Souza", "user_id": [7, "Carla Souza"], "resource_calendar_id": [1, "40h"]},
                             {"id": 3, "name": "Pedro Alves", "user_id": [8, "Pedro Alves"], "resource_calendar_id": [1, "40h"]},
                             {"id": 4, "name": "Marina Costa", "user_id": [9, "Marina Costa"], "resource_calendar_id": [2, "30h"]}]
        self.expediente = []
        k = 0
        for cal, faixas in ((1, [(8, 12, "morning"), (12, 13, "lunch"), (13, 17, "afternoon")]), (2, [(8, 14, "morning")])):
            for dia in range(5):
                for h0, h1, per in faixas:
                    k += 1
                    self.expediente.append({"id": k, "calendar_id": [cal, ""], "dayofweek": str(dia), "hour_from": h0, "hour_to": h1, "day_period": per})
        qui = seg + dt.timedelta(days=10)
        self.folgas_tab = [{"id": 1, "name": "Recesso do escritório", "resource_id": False,
                            "date_from": utc(seg + dt.timedelta(days=11), 0), "date_to": utc(seg + dt.timedelta(days=11), 23.98)},
                           {"id": 2, "name": "Férias", "resource_id": [9, "Pedro Alves"],
                            "date_from": utc(qui, 0), "date_to": utc(qui, 23.98)}]
        self.prox_folga = 10
        self.recursos = [{"id": 100 + f["user_id"][0], "name": f["name"], "user_id": f["user_id"], "calendar_id": f["resource_calendar_id"]}
                         for f in self.funcionarios]

    def criar(self, modelo, vals_list):
        if modelo == "resource.calendar.leaves":
            if not hasattr(self, "folgas_tab"):
                self._dados_rh()
            ids = []
            for v in vals_list:
                self.prox_folga += 1
                v = dict(v)
                if isinstance(v.get("resource_id"), int) and not isinstance(v.get("resource_id"), bool):
                    v["resource_id"] = [v["resource_id"], next((r["name"] for r in self.recursos if r["id"] == v["resource_id"]), "")]
                self.folgas_tab.append({"id": self.prox_folga, **v})
                ids.append(self.prox_folga)
            return ids
        return self.chamar(modelo, "create", vals_list=vals_list)

    def gravar(self, modelo, ids, vals):
        return self.chamar(modelo, "write", ids=ids, vals=vals)

    def apagar(self, modelo, ids):
        return self.chamar(modelo, "unlink", ids=list(ids))

    def nota(self, modelo, id_, corpo):
        self.notas.append(([id_], corpo))

    def meu_uid(self):
        return 2


# ================================================================ servidor web
class Escritorio:
    """Dados do Painel (visão do escritório), atualizados em segundo plano."""

    def __init__(self, demo, odoo_demo=None):
        self.demo = demo
        self.odoo_demo = odoo_demo
        self.estado = None
        self.cfg = None
        self.erro = None
        self.parar = threading.Event()

    def encerrar(self):
        self.parar.set()

    def iniciar(self):
        try:
            import painel
            self.cfg = painel.Config(os.path.join(BASE, "config.ini"))
            self.estado = painel.Estado()
            if self.demo and self.odoo_demo is not None:
                threading.Thread(target=self._laco_demo, daemon=True).start()
            else:
                threading.Thread(target=painel.laco_atualizacao, args=(self.cfg, self.estado, self.demo, self.parar), daemon=True).start()
        except SystemExit as e:
            self.erro = str(e)
        except Exception as e:  # noqa: BLE001
            self.erro = f"{type(e).__name__}: {e}"

    def _coletar_demo(self):
        import painel
        dados = painel.coletar(self.cfg, self.odoo_demo, hoje=self.odoo_demo.hoje)
        with self.estado.trava:
            self.estado.dados, self.estado.erro, self.estado.historico = dados, None, painel.historico_demo(dados)

    def _laco_demo(self):
        while not self.parar.is_set():
            try:
                self._coletar_demo()
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                with self.estado.trava:
                    self.estado.erro = str(e)
            self.parar.wait(self.cfg.intervalo)

    def atualizar_ja(self):
        """Recoleta em segundo plano depois de uma edição (sem travar a resposta)."""
        if not self.estado:
            return
        if self.demo and self.odoo_demo is not None:
            try:
                self._coletar_demo()
            except Exception:  # noqa: BLE001
                pass
            return

        def rodar():
            try:
                import painel
                dados = painel.coletar(self.cfg, painel.Odoo(self.cfg))
                with self.estado.trava:
                    self.estado.dados, self.estado.erro = dados, None
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=rodar, daemon=True).start()

    def resposta(self):
        if not self.estado:
            return {"dados": None, "erro": self.erro or "Escritório desligado.", "intervalo": 60, "historico": None,
                    "demo": self.demo}
        with self.estado.trava:
            return {"dados": self.estado.dados, "erro": self.estado.erro, "intervalo": self.cfg.intervalo,
                    "historico": self.estado.historico, "demo": self.demo}


# ================================================================ configuração do Odoo (assistente)
ARQ_CONFIG = os.path.join(BASE, "config.ini")
REINICIAR = threading.Event()
ABERTURA = {"etapa": 0}  # até onde a página já carregou (3 = tarefas, 4 = tela pronta); a tela de abertura acompanha


def configurado(cfg):
    return bool(cfg.url) and bool(cfg.login) and "COLE" not in cfg.login.upper() and cfg.chave_ok()


def config_publica(cfg, erro=None):
    """O que o assistente mostra. A chave nunca sai do computador nem volta para a página."""
    return {"url": cfg.url, "banco": cfg.banco,
            "login": "" if "COLE" in cfg.login.upper() else cfg.login,
            "tem_chave": cfg.chave_ok(),
            "final_chave": cfg.chave[-4:] if cfg.chave_ok() else "",
            "erro_inicial": erro}


def _cfg_com(dados, base):
    """Cópia da configuração atual com os campos do formulário."""
    c = Config(ARQ_CONFIG)
    url = (dados.get("url") or "").strip().rstrip("/")
    if url and not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    url = re.sub(r"/(odoo|web)(/.*)?$", "", url)
    c.url = url
    c.login = (dados.get("login") or "").strip()
    chave = (dados.get("chave") or "").strip()
    c.chave = chave or (base.chave if base.chave_ok() else "")
    banco = (dados.get("banco") or "").strip()
    if not banco:
        m = re.match(r"^https?://([^./]+)\.odoo\.com$", url, re.I)
        banco = m.group(1) if m else ""
    c.banco = banco
    return c


def testar_conexao(dados):
    base = Config(ARQ_CONFIG)
    c = _cfg_com(dados, base)
    if not c.url:
        return {"ok": False, "campo": "url", "msg": "Informe o endereço do Odoo."}
    if not c.login:
        return {"ok": False, "campo": "login", "msg": "Informe o e-mail com que você entra no Odoo."}
    if not c.chave_ok():
        return {"ok": False, "campo": "chave", "msg": "Cole a sua chave de API."}
    try:
        o = Odoo(c, timeout=25)
        m = Mesa(c, o)
        prep = m.preparar()
        return {"ok": True, "usuario": m.nome_usuario or c.login, "api": "nova (JSON-2)" if o.modo == "json2" else "antiga (JSON-RPC)",
                "banco": c.banco, "url": c.url, "status": bool(prep.get("status")),
                "msg": f"Conectado como {m.nome_usuario or c.login}."}
    except OdooErro as e:
        t = str(e).replace(" e cole no config.ini", " e cole aqui").replace(" Confira o login no config.ini.", " Confira o e-mail.")
        campo = "chave" if re.search(r"chave|401|recus", t, re.I) else ("login" if "login" in t.lower() else "url")
        return {"ok": False, "campo": campo, "msg": t}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "campo": "url", "msg": f"Não consegui falar com {c.url}: {e}"}


def gravar_config_odoo(c):
    """Troca só as linhas do [odoo] no config.ini, mantendo comentários e o resto."""
    with open(ARQ_CONFIG, encoding="utf-8") as f:
        linhas = f.read().splitlines()
    novos = {"url": c.url, "banco": c.banco, "login": c.login, "chave_api": c.chave}
    secao, vistos, saida = None, set(), []
    for ln in linhas:
        m = re.match(r"^\s*\[([^\]]+)\]", ln)
        if m:
            if secao == "odoo":
                saida.extend(f"{k} = {v}" for k, v in novos.items() if k not in vistos)
            secao = m.group(1).strip().lower()
        else:
            m2 = re.match(r"^\s*([A-Za-z_]+)\s*=", ln)
            if secao == "odoo" and m2 and m2.group(1) in novos:
                k = m2.group(1); vistos.add(k)
                saida.append(f"{k} = {novos[k]}")
                continue
        saida.append(ln)
    if secao == "odoo":
        saida.extend(f"{k} = {v}" for k, v in novos.items() if k not in vistos)
    if "odoo" not in {re.match(r"^\s*\[([^\]]+)\]", x).group(1).strip().lower() for x in saida if re.match(r"^\s*\[([^\]]+)\]", x)}:
        saida = ["[odoo]"] + [f"{k} = {v}" for k, v in novos.items()] + [""] + saida
    tmp = ARQ_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\r\n" if os.name == "nt" else "\n") as f:
        f.write("\n".join(saida) + "\n")
    os.replace(tmp, ARQ_CONFIG)


def salvar_conexao(dados):
    r = testar_conexao(dados)
    if not r.get("ok"):
        return r
    gravar_config_odoo(_cfg_com(dados, Config(ARQ_CONFIG)))
    threading.Timer(0.4, REINICIAR.set).start()
    return {**r, "msg": "Configuração salva. Abrindo o PROJECT…", "reiniciando": True}


# ================================================================ atualização online
HOSTS_ATUALIZACAO = {"raw.githubusercontent.com", "github.com", "objects.githubusercontent.com",
                     "release-assets.githubusercontent.com", "codeload.github.com"}
ATUALIZACAO = {"estado": "parado", "msg": "", "progresso": 0}
_cache_versao = {"em": 0.0, "dados": None}


def _versao_tupla(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


def instalado_pelo_instalador():
    """Só dá para atualizar sozinho quando o PROJECT roda pelo Python que o instalador trouxe."""
    if os.environ.get("PROJECT_TESTE_VERSOES") == "1":
        return True
    py = os.path.join(BASE, "python")
    return os.name == "nt" and os.path.isfile(os.path.join(py, "pythonw.exe")) and \
        os.path.normcase(os.path.abspath(sys.executable)).startswith(os.path.normcase(py))


def _host_ok(url, permitir_http_local=False):
    u = urllib.parse.urlparse(url or "")
    if permitir_http_local and u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"):
        return True
    return u.scheme == "https" and (u.hostname or "").lower() in HOSTS_ATUALIZACAO


def verificar_atualizacao(cfg, forcar=False):
    """Lê o versao.json publicado e diz se há versão mais nova. Guarda o resultado por 3 horas."""
    import time
    base = {"atual": VERSAO, "pode_instalar": instalado_pelo_instalador(), "estado": ATUALIZACAO["estado"]}
    if not cfg.verificar_versoes and not forcar:
        return {**base, "disponivel": False, "desligado": True}
    if not forcar and _cache_versao["dados"] and time.time() - _cache_versao["em"] < 3 * 3600:
        return {**base, **_cache_versao["dados"]}
    local = os.environ.get("PROJECT_TESTE_VERSOES") == "1"
    if not _host_ok(cfg.url_versoes, local):
        return {**base, "disponivel": False, "falha": "Endereço de versões não permitido."}
    try:
        req = urllib.request.Request(cfg.url_versoes + ("&" if "?" in cfg.url_versoes else "?") + f"t={int(time.time())}",
                                     headers={"User-Agent": f"PROJECT/{VERSAO}", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=10) as r:
            info = json.loads(r.read(200_000).decode("utf-8"))
        nova = str(info.get("versao") or "").strip()
        inst = str(info.get("instalador") or "").strip()
        sha = str(info.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"\d+\.\d+\.\d+", nova) or not re.fullmatch(r"[0-9a-f]{64}", sha) or not _host_ok(inst, local):
            raise ValueError("arquivo de versões incompleto")
        notas = [str(n)[:300] for n in (info.get("notas") or [])][:20]
        dados = {"disponivel": _versao_tupla(nova) > _versao_tupla(VERSAO), "versao": nova, "notas": notas,
                 "data": str(info.get("data") or "")[:20], "instalador": inst, "sha256": sha}
        _cache_versao.update(em=time.time(), dados=dados)
        return {**base, **dados}
    except Exception as e:  # noqa: BLE001
        return {**base, "disponivel": False, "falha": f"Não consegui verificar atualizações agora ({e})."}


def _baixar_e_instalar(dados):
    import subprocess
    import tempfile
    import time
    try:
        local = os.environ.get("PROJECT_TESTE_VERSOES") == "1"
        ATUALIZACAO.update(estado="baixando", msg=f"Baixando a versão {dados['versao']}…", progresso=0)
        req = urllib.request.Request(dados["instalador"], headers={"User-Agent": f"PROJECT/{VERSAO}"})
        destino = os.path.join(tempfile.gettempdir(), f"PROJECT-Atualizacao-{dados['versao']}.exe")
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=30) as r:
            if not _host_ok(r.geturl(), local):
                raise ValueError("o download foi redirecionado para um endereço não permitido")
            total = int(r.headers.get("Content-Length") or 0)
            feito = 0
            with open(destino, "wb") as f:
                while True:
                    bloco = r.read(256 * 1024)
                    if not bloco:
                        break
                    f.write(bloco)
                    h.update(bloco)
                    feito += len(bloco)
                    if feito > 200 * 1024 * 1024:
                        raise ValueError("arquivo grande demais")
                    if total:
                        ATUALIZACAO["progresso"] = int(feito * 100 / total)
        if h.hexdigest() != dados["sha256"]:
            os.remove(destino)
            raise ValueError("o arquivo baixado não passou na conferência de segurança (SHA-256)")
        ATUALIZACAO.update(estado="instalando", progresso=100,
                           msg="Instalando. O PROJECT vai fechar e abrir de novo em alguns segundos.")
        if os.environ.get("PROJECT_TESTE_VERSOES") == "1":
            ATUALIZACAO["arquivo"] = destino
            return
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([destino, "/S", "/ATUALIZAR", f"/D={BASE}"], creationflags=flags, close_fds=True)
        time.sleep(2.5)
        os._exit(0)
    except Exception as e:  # noqa: BLE001
        ATUALIZACAO.update(estado="erro", msg=f"A atualização não deu certo: {e}", progresso=0)


def iniciar_atualizacao(cfg):
    if ATUALIZACAO["estado"] in ("baixando", "instalando"):
        return {"ok": True, **ATUALIZACAO}
    if not instalado_pelo_instalador() and os.environ.get("PROJECT_TESTE_VERSOES") != "1":
        return {"ok": False, "msg": "Esta cópia não foi instalada pelo instalador. Baixe e rode o instalador novo."}
    d = verificar_atualizacao(cfg, forcar=True)
    if not d.get("disponivel"):
        return {"ok": False, "msg": d.get("erro") or "Você já está na versão mais nova."}
    threading.Thread(target=_baixar_e_instalar, args=(d,), daemon=True).start()
    return {"ok": True, "estado": "baixando", "msg": f"Baixando a versão {d['versao']}…"}


def abrir_externo(url):
    """Abre um link no navegador do computador (só endereços http/https)."""
    if not re.match(r"^https?://[^\s]+$", url or ""):
        return {"ok": False, "msg": "Endereço inválido."}
    webbrowser.open(url)
    return {"ok": True}


def nova_janela(vista, porta, demo=False):
    """Abre outra janela do PROJECT (WebView2) já na tela pedida. Só no Windows, pelo iniciador."""
    if not re.match(r"^[a-z]{2,20}(/[a-z]{2,20})?$", vista or ""):
        vista = "semana"
    lanc = os.path.join(BASE, "PROJECT.pyw")
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if os.name != "nt" or not os.path.isfile(lanc) or not os.path.isfile(pyw):
        return {"ok": False, "msg": "Abra pelo navegador"}
    import subprocess
    subprocess.Popen([pyw, lanc, "--janela", vista, "--porta", str(porta)] + (["--demo"] if demo else []),
                     cwd=BASE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True}


def criar_handler_config(token, erro=None):
    """Servidor mínimo do assistente de configuração (quando ainda não há conexão com o Odoo)."""
    tipos = {".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml"}
    inst = secrets.token_hex(4)

    class HC(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def enviar(self, cod, corpo, tipo="application/json; charset=utf-8"):
            if not isinstance(corpo, bytes):
                corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(cod)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def host_ok(self):
            return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self.host_ok():
                return self.enviar(403, {"erro": "host"})
            u = urllib.parse.urlparse(self.path)
            if u.path == "/api/ping":
                return self.enviar(200, {"app": "PROJECT", "modo": "config", "inst": inst})
            if u.path == "/api/config":
                return self.enviar(200, config_publica(Config(ARQ_CONFIG), erro))
            ext = os.path.splitext(u.path)[1].lower()
            if ext in tipos:
                arq = os.path.join(PASTA_PAGINA, os.path.basename(u.path))
                if os.path.isfile(arq):
                    with open(arq, "rb") as f:
                        return self.enviar(200, f.read(), tipos[ext])
                return self.enviar(404, {"erro": "não encontrado"})
            with open(os.path.join(PASTA_PAGINA, "configurar.html"), "rb") as f:
                html = f.read().replace(b"__MESA_TOKEN__", token.encode())
            return self.enviar(200, html, "text/html; charset=utf-8")

        def do_POST(self):
            if not self.host_ok() or self.headers.get("X-Mesa") != token:
                return self.enviar(403, {"erro": "Recarregue a página."})
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            a = urllib.parse.urlparse(self.path).path.rsplit("/", 1)[-1]
            if a == "config_testar":
                return self.enviar(200, testar_conexao(d))
            if a == "config_salvar":
                return self.enviar(200, salvar_conexao(d))
            if a == "abrir_externo":
                return self.enviar(200, abrir_externo(d.get("url")))
            if a == "reconectar":
                threading.Timer(0.3, REINICIAR.set).start()
                return self.enviar(200, {"ok": True})
            return self.enviar(404, {"erro": "ação desconhecida"})

    return HC


def criar_handler(cfg, mesa, token, demo, escritorio=None):
    tipos = {".html": "text/html; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
             ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".ico": "image/x-icon"}
    inst = secrets.token_hex(4)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def enviar(self, cod, corpo, tipo="application/json; charset=utf-8"):
            if not isinstance(corpo, bytes):
                corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(cod)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def host_ok(self):
            h = (self.headers.get("Host") or "").split(":")[0]
            return h in ("127.0.0.1", "localhost")

        def do_GET(self):
            if not self.host_ok():
                return self.enviar(403, {"erro": "host"})
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            try:
                if u.path in ("/", "/index.html"):
                    with open(os.path.join(PASTA_PAGINA, "index.html"), "rb") as f:
                        html = f.read().replace(b"__MESA_TOKEN__", token.encode())
                    return self.enviar(200, html, tipos[".html"])
                if u.path == "/api/ping":
                    return self.enviar(200, {"app": "PROJECT", "modo": "demo" if demo else "normal", "inst": inst, "versao": VERSAO})
                if u.path == "/api/scrum":
                    ini = dt.date.fromisoformat(q.get("ini") or (mesa.hoje() - dt.timedelta(days=mesa.hoje().weekday())).isoformat())
                    pes = [x for x in (q.get("pessoas") or "").split(",") if x.strip().isdigit()]
                    return self.enviar(200, mesa.scrum(ini, pes))
                if u.path == "/api/scrum_projetos":
                    return self.enviar(200, mesa.scrum_projetos())
                if u.path == "/api/scrum_atividades":
                    return self.enviar(200, mesa.scrum_atividades(int(q["projeto"])))
                if u.path == "/api/fechar_dia":
                    return self.enviar(200, mesa.fechar_dia_dados(q.get("dia") or None))
                if u.path == "/api/inicio":
                    return self.enviar(200, mesa.inicio())
                if u.path in ("/api/numeros", "/api/precisao", "/api/produtividade"):
                    arg = {k: q.get(k) or None for k in ("ref", "ini", "fim")}
                    arg["tipo"] = q.get("tipo") or "mes"
                    if u.path == "/api/produtividade":
                        return self.enviar(200, mesa.produtividade(**arg))
                    f = mesa.numeros if u.path == "/api/numeros" else mesa.precisao_historico
                    return self.enviar(200, f(pessoa=q.get("pessoa") or None, **arg))
                if u.path == "/api/foto":
                    img = mesa.foto()
                    if not img:
                        return self.enviar(404, {"erro": "sem foto"})
                    tipo = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
                    return self.enviar(200, img, tipo)
                if u.path == "/api/capa":
                    try:
                        with open(ARQ_CAPA, "rb") as f:
                            img = f.read()
                    except OSError:
                        return self.enviar(404, {"erro": "sem capa"})
                    return self.enviar(200, img, "image/png" if img[:4] == b"\x89PNG" else "image/jpeg")
                if u.path == "/api/marcos":
                    return self.enviar(200, mesa.marcos_projeto(q.get("projeto")))
                if u.path == "/api/marco_sugerido":
                    return self.enviar(200, mesa.marco_sugerido(q.get("projeto"), q.get("estagio") or None, q.get("nome") or ""))
                if u.path == "/api/feriados":
                    return self.enviar(200, mesa.lista_feriados())
                if u.path == "/api/folgas":
                    f = mesa.folgas_coletivas()
                    return self.enviar(200, {"dias": f.get("dias", {}), "feriados": sorted(x.isoformat() for x in mesa.fer())})
                if u.path == "/api/versao":
                    q = urllib.parse.parse_qs(u.query)
                    return self.enviar(200, verificar_atualizacao(cfg, forcar=q.get("forcar") == ["1"]))
                if u.path == "/api/atualizacao_estado":
                    return self.enviar(200, {k: v for k, v in ATUALIZACAO.items() if k != "arquivo"})
                if u.path in ("/configurar", "/configurar.html"):
                    with open(os.path.join(PASTA_PAGINA, "configurar.html"), "rb") as f:
                        return self.enviar(200, f.read().replace(b"__MESA_TOKEN__", token.encode()), tipos[".html"])
                if u.path == "/api/config":
                    return self.enviar(200, {**config_publica(cfg), "demo": demo})
                if u.path == "/api/dados":
                    return self.enviar(200, escritorio.resposta() if escritorio else {"dados": None, "erro": "Escritório desligado."})
                if u.path in ("/manual", "/manual/", "/manual.html"):
                    with open(os.path.join(PASTA_PAGINA, "manual.html"), "rb") as f:
                        return self.enviar(200, f.read(), tipos[".html"])
                if u.path in ("/escritorio", "/escritorio/", "/escritorio/index.html"):
                    with open(os.path.join(PASTA_PAGINA, "escritorio", "index.html"), "rb") as f:
                        return self.enviar(200, f.read(), tipos[".html"])
                if u.path.startswith("/escritorio/"):
                    nome = os.path.basename(u.path)
                    ext = os.path.splitext(nome)[1].lower()
                    arq = os.path.join(PASTA_PAGINA, "escritorio", nome)
                    if re.fullmatch(r"[\w.-]+", nome or "") and ext in tipos and os.path.isfile(arq):
                        with open(arq, "rb") as f:
                            return self.enviar(200, f.read(), tipos[ext])
                    return self.enviar(404, {"erro": "não encontrado"})
                if u.path == "/api/semana":
                    ini = dt.date.fromisoformat(q.get("ini") or (mesa.hoje() - dt.timedelta(days=mesa.hoje().weekday())).isoformat())
                    d = mesa.ler_semana(ini)
                    fer = sorted(x.isoformat() for x in mesa.fer())
                    return self.enviar(200, {**d, "hoje": mesa.hoje().isoformat(), "feriados": fer, "crono": mesa.crono(),
                                             "capacidade": cfg.capacidade, "jornada": [cfg.inicio, cfg.fim],
                                             "ajustes": mesa.jornada(), "parciais": mesa.parciais(),
                                             "nomes_feriados": {**{k: f"Folga · {v}" for k, v in mesa.folgas_minhas()["nomes"].items()},
                                                                **{k: v["nome"] for k, v in mesa.folgas_coletivas().get("dias", {}).items()}},
                                             "usuario": mesa.nome_usuario, "demo": demo, "produtividade": PRODUTIVIDADE and mesa.gerente(),
                                             "tem_status": bool(mesa.campos.get("status")),
                                             "agora_utc": utcnow().isoformat(timespec="seconds"),
                                             "pode_desfazer": mesa.desfazer_pilha[-1]["desc"] if mesa.desfazer_pilha else None})
                if u.path == "/api/projetos":
                    return self.enviar(200, mesa.projetos())
                if u.path == "/api/mes":
                    a = dt.date.fromisoformat(q["ini"])
                    b = dt.date.fromisoformat(q["fim"])
                    return self.enviar(200, {"tarefas": mesa.ler_intervalo(a, b, q.get("pessoa") or None, q.get("projeto") or None)})
                if u.path == "/api/tarefa":
                    return self.enviar(200, mesa.tarefa(int(q["id"])))
                if u.path == "/api/kanban":
                    return self.enviar(200, mesa.kanban(escritorio))
                if u.path == "/api/meus_projetos":
                    return self.enviar(200, mesa.meus_projetos())
                if u.path == "/api/projeto":
                    return self.enviar(200, mesa.projeto_detalhe(int(q["id"])))
                if u.path == "/api/estagios":
                    return self.enviar(200, mesa.estagios_projeto(int(q["projeto_id"])))
                if u.path == "/api/usuarios":
                    return self.enviar(200, {"eu": mesa.odoo.meu_uid(), "lista": mesa.usuarios()})
                if u.path == "/api/estagios_nomes":
                    return self.enviar(200, mesa.estagios_nomes())
                if u.path == "/api/pacotes_marcos":
                    return self.enviar(200, mesa.pacotes_marcos())
                if u.path == "/api/pacotes":
                    return self.enviar(200, mesa.pacotes())
                if u.path == "/api/anotacoes":
                    return self.enviar(200, mesa.anotacoes())
                if u.path == "/api/historico":
                    return self.enviar(200, mesa.historico())
                if u.path == "/api/planejar":
                    ini = dt.date.fromisoformat(q.get("ini") or (mesa.hoje() - dt.timedelta(days=mesa.hoje().weekday())).isoformat())
                    return self.enviar(200, mesa.sobras(ini))
                if u.path == "/api/resumo":
                    ini = dt.date.fromisoformat(q.get("ini") or (mesa.hoje() - dt.timedelta(days=mesa.hoje().weekday())).isoformat())
                    return self.enviar(200, mesa.resumo(ini))
                if u.path == "/api/faxina":
                    return self.enviar(200, mesa.faxina_lista(q.get("ate") or mesa.hoje().isoformat()))
                nome = os.path.basename(u.path)
                ext = os.path.splitext(nome)[1].lower()
                if re.fullmatch(r"[\w.-]+", nome or "") and ext in tipos and os.path.exists(os.path.join(PASTA_PAGINA, nome)):
                    with open(os.path.join(PASTA_PAGINA, nome), "rb") as f:
                        return self.enviar(200, f.read(), tipos[ext])
                return self.enviar(404, {"erro": "não encontrado"})
            except OdooErro as e:
                return self.enviar(502, {"erro": str(e)})
            except Exception as e:
                traceback.print_exc()
                return self.enviar(500, {"erro": f"Erro inesperado: {e}"})

        def do_POST(self):
            if not self.host_ok() or self.headers.get("X-Mesa") != token:
                return self.enviar(403, {"erro": "Recarregue a página do PROJECT."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                d = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                a = urllib.parse.urlparse(self.path).path.rsplit("/", 1)[-1]
                if a == "config_testar":
                    r = testar_conexao(d)
                elif a == "config_salvar":
                    r = {"ok": False, "msg": "No modo demonstração nada é salvo."} if demo else salvar_conexao(d)
                elif a == "abrir_externo":
                    r = abrir_externo(d.get("url"))
                elif a == "atualizar":
                    r = iniciar_atualizacao(cfg)
                elif a == "abertura":
                    ABERTURA["etapa"] = max(ABERTURA["etapa"], int(d.get("etapa") or 0))
                    return self.enviar(200, {"ok": True})
                elif a == "nova_janela":
                    r = nova_janela(str(d.get("vista") or ""), self.server.server_address[1], demo)
                elif a == "aplicar_scrum":
                    r = mesa.aplicar_scrum(d.get("ops") or [], bool(d.get("avisar")))
                elif a == "excluir":
                    r = mesa.excluir(d["id"])
                elif a == "capa":
                    r = mesa.salvar_capa(d)
                elif a == "fechar_dia":
                    r = mesa.fechar_dia(d.get("itens") or [], d.get("dia") or None, d.get("sobra"), d.get("extra"))
                elif a == "horas_pend_dispensar":
                    mesa.marcar_horas_pend(str(d.get("dia") or ""), False)
                    r = {"ok": True, "msg": "Pendência de horas retirada"}
                elif a == "marcos_salvar":
                    r = mesa.salvar_marcos(d["projeto"], d.get("marcos") or [], d.get("remover") or [])
                elif a == "vincular_marcos":
                    r = mesa.vincular_marcos(d.get("pares") or [])
                elif a == "feriado_salvar":
                    r = mesa.salvar_feriado(d)
                elif a == "feriado_remover":
                    r = mesa.remover_feriado(d["id"])
                elif a == "mover":
                    r = mesa.mover(d["movimentos"], d.get("motivo") or "PROJECT")
                elif a == "concluir":
                    r = mesa.concluir(int(d["id"]), bool(d.get("pendencia")), d.get("nota") or "", d.get("horas"), d.get("dia") or None, d.get("continua") or None)
                elif a == "reabrir":
                    r = mesa.reabrir(int(d["id"]))
                elif a == "previa":
                    r = {"ok": True, "itens": mesa.plano_criacao(d)}
                elif a == "criar":
                    r = mesa.criar(d)
                elif a == "duplicar":
                    r = mesa.duplicar(int(d["id"]), d.get("dia"))
                elif a == "editar":
                    r = mesa.editar(int(d["id"]), d)
                elif a == "faxina":
                    r = mesa.faxina(d["ids"])
                elif a == "desfazer":
                    r = mesa.desfazer()
                elif a == "crono_iniciar":
                    r = mesa.iniciar_crono(int(d["id"]), d.get("nome") or "", d.get("projeto_id"))
                elif a == "salvar_anotacoes":
                    r = mesa.salvar_anotacoes(d.get("lista"), d.get("conhecidas"))
                elif a == "previa_dividir":
                    r = mesa.plano_divisao(d)
                elif a == "dividir":
                    r = mesa.dividir(d)
                elif a == "salvar_pacote_marcos":
                    r = mesa.salvar_pacote_marcos(d.get("pacote") or {})
                elif a == "apagar_pacote_marcos":
                    r = mesa.apagar_pacote_marcos(d.get("id"))
                elif a == "salvar_pacote":
                    r = mesa.salvar_pacote(d.get("pacote") or {})
                elif a == "apagar_pacote":
                    r = mesa.apagar_pacote(d.get("id"))
                elif a == "previa_pacote":
                    r = {"ok": True, "itens": mesa.previa_pacote(d)}
                elif a == "aplicar_pacote":
                    r = mesa.aplicar_pacote(d)
                elif a == "editar_projeto":
                    r = mesa.editar_projeto(int(d["id"]), d)
                    if escritorio:
                        escritorio.atualizar_ja()
                elif a == "salvar_ajustes":
                    r = mesa.salvar_ajustes(d)
                elif a == "previa_agendar":
                    r = {"ok": True, "itens": mesa.plano_agendar([int(i) for i in d.get("ids") or []],
                                                                 d.get("inicio") or mesa.hoje().isoformat(),
                                                                 d.get("pular", True), d.get("pular_cheios", True))}
                elif a == "agendar":
                    r = mesa.agendar(d)
                elif a == "lancar_horas":
                    r = mesa.lancar_horas(int(d["id"]), d.get("horas"), d.get("dia"))
                elif a == "crono_pausar":
                    r = mesa.pausar_crono()
                else:
                    return self.enviar(404, {"erro": "ação desconhecida"})
                if escritorio and a in ("mover", "concluir", "reabrir", "criar", "duplicar", "dividir", "editar", "faxina", "desfazer", "fechar_dia",
                                        "aplicar_pacote", "agendar", "aplicar_scrum", "excluir", "feriado_salvar", "feriado_remover", "marcos_salvar", "vincular_marcos", "desfazer"):
                    escritorio.atualizar_ja()
                return self.enviar(200, r)
            except OdooErro as e:
                return self.enviar(502, {"ok": False, "erro": str(e)})
            except Exception as e:
                traceback.print_exc()
                return self.enviar(500, {"ok": False, "erro": f"Erro inesperado: {e}"})
    return H


def teste(cfg):
    print("Testando a conexão (nada será gravado)…")
    o = Odoo(cfg)
    m = Mesa(cfg, o)
    c = m.preparar()
    print(f"  API: {o.modo} · usuário: {m.nome_usuario} (id {o.meu_uid()})")
    print(f"  Início planejado: {c.get('ini') or '—'} · Fim/prazo: {c['fim']} ({c['fim_tipo']})")
    print(f"  Horas alocadas: {c.get('horas') or '—'} · Horas gastas: {c.get('gastas') or '—'}")
    if c.get("status"):
        print(f"  Status da Tarefa: {c['status']} -> {', '.join(c['status_valores'])}")
        for r in ("Não Alocada", "Alocada", "Concluída", "Com pendências"):
            print(f"     {r:15s} {'ok' if m.status_val(r) else 'NÃO ENCONTRADO'}")
    else:
        print("  ATENÇÃO: não achei o campo 'Status da Tarefa'. Confira o nome em [campos] no config.ini.")
    hoje = m.hoje()
    d = m.ler_semana(hoje - dt.timedelta(days=hoje.weekday()))
    print(f"  Esta semana: {len(d['semana'])} tarefas · sem data: {len(d['sem_data'])} · "
          f"com pendências: {len(d['pendencias'])} · abertas antigas: {d['n_antigas']}")
    try:
        import painel
        pc = painel.Config(os.path.join(BASE, "config.ini"))
        dd = painel.coletar(pc, painel.Odoo(pc))
        print(f"  Escritório: {sum(1 for p in dd['projetos'] if not p['concluido'])} projetos em andamento, "
              f"{len(dd['pessoas'])} pessoas com tarefas")
        for av in dd["avisos"]:
            print("  AVISO (Escritório):", av)
    except Exception as e:  # noqa: BLE001
        print("  ATENÇÃO: o Escritório não carregou:", e)
    print(f"  Pessoas disponíveis para atribuir: {len(m.usuarios())}")
    print("Tudo certo.")


def preparar_servidor(demo=False, porta=None, ao_falhar=None):
    """Monta o servidor certo para o momento: o PROJECT normal ou o assistente de configuração.
    ao_falhar(mensagem): chamado quando o Odoo não responde; True = tentar de novo, False = abrir o assistente.
    Devolve (servidor, url, modo, escritorio)."""
    cfg = Config(ARQ_CONFIG)
    porta = porta or cfg.porta
    token = secrets.token_urlsafe(24)
    if demo:
        global ARQ_CRONO, ARQ_HIST, ARQ_PACOTES, ARQ_ANOTACOES, ARQ_AJUSTES, ARQ_CAPA, ARQ_PACOTES_MARCOS, ARQ_HORAS_PEND
        ARQ_HORAS_PEND = os.path.join(BASE, "demo-horas-pendentes.json")
        ARQ_CAPA = os.path.join(BASE, "demo-capa.img")
        ARQ_PACOTES_MARCOS = os.path.join(BASE, "demo-pacotes-marcos.json")
        # a demonstração nunca mexe nos seus arquivos de verdade
        ARQ_PACOTES = os.path.join(BASE, "demo-pacotes.json")
        ARQ_ANOTACOES = os.path.join(BASE, "demo-anotacoes.json")
        ARQ_AJUSTES = os.path.join(BASE, "demo-ajustes.json")
        hoje = (utcnow() + dt.timedelta(hours=cfg.fuso)).date()
        mesa = Mesa(cfg, OdooFalso(hoje))
        ARQ_CRONO = os.path.join(BASE, "demo-cronometro.json")
        ARQ_HIST = os.path.join(BASE, "demo-historico.jsonl")
    else:
        erro = None
        if configurado(cfg):
            mesa = Mesa(cfg, Odoo(cfg))
            while True:
                try:
                    mesa.preparar()
                    break
                except Exception as e:  # noqa: BLE001
                    if isinstance(e, OdooTemporario) and ao_falhar and ao_falhar(str(e)):
                        continue
                    erro = f"Não consegui conectar ao Odoo: {e}"
                    break
        else:
            erro = ""
        if erro is not None:
            srv = ThreadingHTTPServer(("127.0.0.1", porta), criar_handler_config(token, erro or None))
            return srv, f"http://localhost:{porta}", "config", None
    def _nuvem_inicial():
        for espera in (0, 20, 60, 180):
            time.sleep(espera)
            try:
                mesa._garantir_nuvem()
                return
            except OdooTemporario:
                continue
            except Exception:  # noqa: BLE001
                return
    threading.Thread(target=_nuvem_inicial, daemon=True).start()
    escritorio = Escritorio(demo, mesa.odoo if demo else None)
    escritorio.iniciar()
    srv = ThreadingHTTPServer(("127.0.0.1", porta), criar_handler(cfg, mesa, token, demo, escritorio))
    return srv, f"http://localhost:{porta}", "demo" if demo else "normal", escritorio


def executar(demo=False, porta=None, ao_iniciar=None, ao_falhar=None):
    """Roda o servidor; quando a configuração do Odoo é salva, recomeça já conectado."""
    while True:
        REINICIAR.clear()
        srv, url, modo, esc = preparar_servidor(demo, porta, ao_falhar)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        if ao_iniciar:
            ao_iniciar(url, modo)
        try:
            while not REINICIAR.wait(0.5):
                pass
        except KeyboardInterrupt:
            srv.shutdown()
            return
        srv.shutdown()
        srv.server_close()
        if esc:
            esc.encerrar()


def main():
    demo = "--demo" in sys.argv
    cfg = Config(ARQ_CONFIG)
    if "--teste" in sys.argv:
        try:
            teste(cfg)
        except OdooErro as e:
            print("ERRO:", e)
        return
    primeira = [True]

    def ao_iniciar(url, modo):
        if modo == "config":
            print(f"PROJECT: configure a conexão com o Odoo em {url}")
        else:
            print(f"PROJECT {'(DEMONSTRAÇÃO, nada vai para o Odoo) ' if demo else ''}em {url}")
        print("Deixe esta janela aberta enquanto usa. Para sair, feche-a ou aperte Ctrl+C.")
        if primeira[0] and cfg.abrir_navegador:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        primeira[0] = False

    executar(demo, ao_iniciar=ao_iniciar)


if __name__ == "__main__":
    main()
