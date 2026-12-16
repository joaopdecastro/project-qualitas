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


def abrir_janela(url, nova=False):
    """Janela própria (WebView2). Sem WebView2, usa o Edge em modo aplicativo."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Qualitas.PROJECT")
    except Exception:  # noqa: BLE001
        pass
    try:
        dll = os.path.join(os.path.dirname(sys.executable), f"python{sys.version_info[0]}{sys.version_info[1]}.dll")
        if os.path.isfile(dll):
            os.environ.setdefault("PYTHONNET_PYDLL", dll)
        import webview
        dados = os.path.join(os.environ.get("LOCALAPPDATA") or BASE, "PROJECT", "janela")
        os.makedirs(dados, exist_ok=True)
        webview.create_window("PROJECT", url, width=1300, height=860, min_size=(1100, 680),
                              background_color="#F4F1EA", text_select=True, maximized=not nova)
        webview.start(gui="edgechromium", icon=ICONE, private_mode=False, storage_path=dados)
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

    def ao_iniciar(url, modo):
        estado["url"], estado["modo"] = url, modo
        pronto.set()

    def rodar():
        try:
            project.executar(demo=demo, porta=porta, ao_iniciar=ao_iniciar)
        except BaseException as e:  # noqa: BLE001
            estado["erro"] = f"{type(e).__name__}: {e}"
            registrar(traceback.format_exc())
            pronto.set()

    threading.Thread(target=rodar, daemon=True).start()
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
