"""
PROJECT — abre o programa numa janela própria, sem console e sem navegador.

O servidor do PROJECT roda escondido em segundo plano, dentro deste mesmo
processo; ao fechar a janela, tudo é encerrado.

    PROJECT.pyw            -> uso normal (abre o assistente se o Odoo ainda não foi configurado)
    PROJECT.pyw --demo     -> dados de exemplo, nada vai para o Odoo
"""
import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.join(BASE, "lib")]
os.chdir(BASE)
ICONE = os.path.join(BASE, "PROJECT.ico")
LOG = os.path.join(BASE, "project-erros.log")

# pythonw não tem console: o que seria impresso vai para um arquivo de registro
if sys.stdout is None or sys.stderr is None:
    _f = open(LOG, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _f


def registrar(msg):
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg)


def ping(porta):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{porta}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == "PROJECT"
    except Exception:  # noqa: BLE001
        return False


def porta_livre(porta):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", porta))
            return True
        except OSError:
            return False


def aviso(titulo, texto):
    """Caixa de mensagem do Windows (sem depender da janela)."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, titulo, 0x40)
    except Exception:  # noqa: BLE001
        registrar(f"{titulo}: {texto}")


def preparar_webview():
    """Carrega a biblioteca da janela (WebView2). Devolve (webview, opções do start)."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Qualitas.PROJECT")
    except Exception:  # noqa: BLE001
        pass
    dll = os.path.join(os.path.dirname(sys.executable), f"python{sys.version_info[0]}{sys.version_info[1]}.dll")
    if os.path.isfile(dll):
        os.environ.setdefault("PYTHONNET_PYDLL", dll)
    import webview
    dados = os.path.join(os.environ.get("LOCALAPPDATA") or BASE, "PROJECT", "janela")
    os.makedirs(dados, exist_ok=True)
    return webview, dict(gui="edgechromium", icon=ICONE, private_mode=False, storage_path=dados)


JANELA = dict(width=1300, height=860, min_size=(1100, 680), background_color="#F4F1EA", text_select=True)


def posicao_central(largura, altura):
    """x, y (em pixels lógicos) para centralizar no monitor principal, fora a barra de tarefas. {} se não der."""
    try:
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):   # SPI_GETWORKAREA
            return {}
        escala = (ctypes.windll.user32.GetDpiForSystem() or 96) / 96
        return dict(x=int((area.left + area.right) / 2 / escala - largura / 2),
                    y=int((area.top + area.bottom) / 2 / escala - altura / 2))
    except Exception:  # noqa: BLE001
        return {}


class Abertura:
    """Tela de abertura: janela pequena com as etapas do carregamento, enquanto a principal carrega escondida.
    Se algo aqui falhar, o PROJECT abre do jeito antigo (abrir_janela)."""
    TENTAR_A_CADA = 15   # segundos, quando o Odoo não responde
    ESPERA_PAGINA = 25   # a janela principal aparece mesmo que a página não avise que terminou

    def __init__(self, versao):
        self.versao = versao
        self.ativa = False           # a tela está de pé e pode mostrar falhas
        self.no_navegador = False
        self._resolvida = threading.Event()   # a tela já subiu, ou já se sabe que não vai subir
        self.acabou = False
        self.decisao = None
        self._acorda = threading.Event()

    # botões da tela (chamados pela página)
    def tentar(self):
        self.decisao = True
        self._acorda.set()

    def configurar(self):
        self.decisao = False
        self._acorda.set()

    def fechar(self):
        os._exit(0)

    def _js(self, codigo):
        try:
            self._win.evaluate_js(codigo)
        except Exception:  # noqa: BLE001
            pass

    def _html(self):
        import base64
        with open(os.path.join(BASE, "pagina", "abertura.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(BASE, "pagina", "logo.png"), "rb") as f:
            logo = "data:image/png;base64," + base64.b64encode(f.read()).decode()
        return html.replace("__LOGO__", logo).replace("__VERSAO__", self.versao)

    def ao_falhar(self, msg):
        """O Odoo não respondeu. Mostra a falha e espera: True = tentar de novo; False = abrir o assistente."""
        self._resolvida.wait(15)   # sem internet a falha chega antes de a tela terminar de abrir
        if not self.ativa:
            return False
        registrar(f"Odoo sem resposta ao abrir: {msg}")
        self._acorda.clear()
        self.decisao = True
        try:
            self._win.on_top = False
        except Exception:  # noqa: BLE001
            pass
        self._js(f"falhou({json.dumps(msg)}, {self.TENTAR_A_CADA})")
        self._acorda.wait(self.TENTAR_A_CADA)
        if self.decisao:
            self._js("etapa(1)")
        return self.decisao

    def _centralizar(self):
        """Ajuste fino com o tamanho real da janela, no monitor em que ela abriu."""
        try:
            import ctypes
            from ctypes import wintypes

            class Monitor(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("tela", wintypes.RECT), ("area", wintypes.RECT), ("flags", wintypes.DWORD)]
            u = ctypes.windll.user32
            u.MonitorFromWindow.restype = wintypes.HMONITOR
            u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(Monitor)]
            h = wintypes.HWND(self._win.native.Handle.ToInt32())
            r, m = wintypes.RECT(), Monitor()
            m.cbSize = ctypes.sizeof(Monitor)
            if u.GetWindowRect(h, ctypes.byref(r)) and u.GetMonitorInfoW(u.MonitorFromWindow(h, 2), ctypes.byref(m)):
                x = (m.area.left + m.area.right - (r.right - r.left)) // 2
                y = (m.area.top + m.area.bottom - (r.bottom - r.top)) // 2
                u.SetWindowPos(h, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)   # sem mudar tamanho, ordem nem foco
        except Exception:  # noqa: BLE001
            registrar("Não consegui centralizar a tela de abertura:\n" + traceback.format_exc())

    def _cantos(self):
        """Cantos arredondados no Windows 11."""
        try:
            import ctypes
            v = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(self._win.native.Handle.ToInt32(), 33, ctypes.byref(v), 4)
        except Exception:  # noqa: BLE001
            pass

    def _conduzir(self, webview, estado, pronto, etapa_pagina):
        principal = None
        try:
            self._centralizar()
            self._cantos()
            self._win.events.loaded.wait(10)
            self._js("etapa(1)")
            self.ativa = True
            self._resolvida.set()
            pronto.wait()
            self.ativa = False
            if estado.get("erro"):
                self.acabou = True
                self._win.destroy()
                return
            config = estado.get("modo") == "config"
            if not config:
                self._js("etapa(2)")
            principal = webview.create_window("PROJECT", estado["url"], hidden=True, maximized=True, **JANELA)
            if config:
                principal.events.loaded.wait(10)
            else:
                limite, vista = time.time() + self.ESPERA_PAGINA, 2
                while time.time() < limite:
                    n = etapa_pagina()
                    if n >= 3 and vista < 3:
                        self._js("etapa(3)")
                        vista = 3
                    if n >= 4:
                        self._js("etapa(4)")
                        time.sleep(0.25)   # deixa o último andar aparecer
                        break
                    time.sleep(0.08)
        except Exception:  # noqa: BLE001
            registrar("Falha na tela de abertura:\n" + traceback.format_exc())
            self.ativa = False
            self._resolvida.set()
        # daqui em diante, aconteça o que for, a janela principal precisa aparecer
        self.acabou = True
        try:
            if principal is None:
                pronto.wait()
                principal = webview.create_window("PROJECT", estado["url"], maximized=True, **JANELA)
            else:
                principal.show()
        except Exception:  # noqa: BLE001
            registrar("Falha ao mostrar a janela:\n" + traceback.format_exc())
            self.no_navegador = True
            webbrowser.open(estado["url"])
        try:
            self._win.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _fechou(self, *_):
        if not self.acabou:   # fechada pela pessoa (Alt+F4) antes de o PROJECT abrir
            os._exit(0)

    def rodar(self, estado, pronto, etapa_pagina):
        """Mostra a tela e segura até a janela principal fechar. False = não deu, usar o jeito antigo."""
        try:
            webview, opcoes = preparar_webview()
            api = BotoesAbertura(self)
            self._win = webview.create_window("PROJECT", html=self._html(), js_api=api, width=860, height=470, resizable=False,
                                              frameless=True, easy_drag=False, on_top=True, background_color="#121A33", **posicao_central(844, 431))
            self._win.events.closed += self._fechou
            webview.start(self._conduzir, (webview, estado, pronto, etapa_pagina), **opcoes)
            if self.no_navegador:
                threading.Event().wait()   # mantém o servidor vivo para o navegador
            return self.acabou
        except Exception:  # noqa: BLE001
            self.ativa = False
            self._resolvida.set()
            registrar("Tela de abertura indisponível:\n" + traceback.format_exc())
            return False


class BotoesAbertura:
    """Só o que os botões da tela podem chamar."""
    def __init__(self, abertura):
        self._abertura = abertura

    def tentar(self):
        self._abertura.tentar()

    def configurar(self):
        self._abertura.configurar()

    def fechar(self):
        self._abertura.fechar()


def abrir_janela(url, nova=False):
    """Janela própria (WebView2). Sem WebView2, usa o Edge em modo aplicativo."""
    try:
        webview, opcoes = preparar_webview()
        webview.create_window("PROJECT", url, maximized=not nova, **JANELA)
        webview.start(**opcoes)
        return True
    except Exception:  # noqa: BLE001
        registrar("Janela própria indisponível, tentando o Edge:\n" + traceback.format_exc())
    for edge in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(edge):
            import subprocess
            perfil = os.path.join(os.environ.get("LOCALAPPDATA") or BASE, "PROJECT", "edge")
            p = subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={perfil}", "--start-maximized"])
            p.wait()  # com perfil próprio, o processo só termina quando a janela fecha
            return True
    webbrowser.open(url)
    return False


def argumento(nome):
    if nome in sys.argv:
        i = sys.argv.index(nome)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def main():
    demo = "--demo" in sys.argv
    # outra janela pedida de dentro do PROJECT (ex.: para o segundo monitor)
    vista, porta_j = argumento("--janela"), argumento("--porta")
    if vista and porta_j and porta_j.isdigit() and ping(int(porta_j)):
        import re as _re
        vista = vista if _re.match(r"^[a-z]{2,20}(/[a-z]{2,20})?$", vista) else "semana"
        abrir_janela(f"http://localhost:{porta_j}/#{vista}", nova=True)
        return
    import project
    cfg = project.Config(project.ARQ_CONFIG)
    porta = cfg.porta

    # já está aberto? só abre outra janela para ele
    if not demo and ping(porta):
        abrir_janela(f"http://localhost:{porta}")
        return
    if not porta_livre(porta):
        porta = next((p for p in range(porta + 1, porta + 40) if porta_livre(p)), None)
        if porta is None:
            aviso("PROJECT", "Não achei uma porta livre no computador para abrir o PROJECT.")
            return

    pronto = threading.Event()
    estado = {}
    abertura = Abertura(project.VERSAO)

    def ao_iniciar(url, modo):
        estado["url"], estado["modo"] = url, modo
        pronto.set()

    def rodar():
        try:
            project.executar(demo=demo, porta=porta, ao_iniciar=ao_iniciar, ao_falhar=abertura.ao_falhar)
        except BaseException as e:  # noqa: BLE001
            estado["erro"] = f"{type(e).__name__}: {e}"
            registrar(traceback.format_exc())
            pronto.set()

    threading.Thread(target=rodar, daemon=True).start()
    mostrou = abertura.rodar(estado, pronto, lambda: project.ABERTURA["etapa"])
    if mostrou and not estado.get("erro"):
        return
    if not pronto.wait(60) or estado.get("erro"):
        aviso("PROJECT", "O PROJECT não conseguiu iniciar.\n\n" + estado.get("erro", "Tempo esgotado.")
              + f"\n\nDetalhes em:\n{LOG}")
        return
    sem_navegador = abrir_janela(estado["url"])
    if not sem_navegador:
        # caiu no navegador comum: mantém o servidor vivo enquanto o computador estiver ligado
        threading.Event().wait()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        registrar(traceback.format_exc())
        aviso("PROJECT", f"Erro ao abrir o PROJECT. Detalhes em:\n{LOG}")
    finally:
        os._exit(0)
