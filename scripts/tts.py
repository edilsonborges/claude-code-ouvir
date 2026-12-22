#!/usr/bin/env python3
"""ouvir: lê em voz alta as respostas do Claude Code.

Faz parte do plugin "ouvir", que tem duas peças:
- o hook Stop guarda a última resposta de cada sessão e, com a leitura
  automática ligada, já começa a falar;
- o comando /ouvir lê, interrompe e configura.

Motor: edge-tts (vozes neurais da Microsoft, serviço online). Com ffplay ou
mpv o áudio toca em streaming. Sem eles, o texto é gerado em pedaços e
tocado pelo player do sistema (pw-play ou paplay no Linux, afplay no macOS).
Sem rede, a leitura cai para a voz do sistema (say, espeak-ng ou spd-say).

Nada é instalado sem o usuário pedir. Sem edge-tts, a leitura usa a voz do
sistema e avisa o que falta. "/ouvir instalar" mostra o que seria instalado
(e de onde); só "/ouvir instalar sim" instala, sem sudo: uv, pipx, um
ambiente virtual próprio em ~/.claude/ouvir/venv ou pip --user.

Uso:
  tts.py hook                    hook Stop: lê o JSON do stdin
  tts.py <id_da_sessao> [acao]   chamado pelo /ouvir
  tts.py _tocar <arquivo>        processo interno, roda em segundo plano

Ações: ler (padrão), parar, on, off, status, instalar, voz [NOME], vel N, texto

O estado fica em ~/.claude/ouvir/ (ou no diretório apontado por OUVIR_DIR).
"""
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(os.environ.get("OUVIR_DIR") or Path.home() / ".claude" / "ouvir")
MSG = BASE / "msg"
AUTO = BASE / "auto"
FALA = BASE / "fala"
PID = BASE / "fala.pid"
CONF = BASE / "config.json"
VENV = BASE / "venv"
LOG = BASE / "erro.log"

MARCA = "🔊"  # respostas ao próprio /ouvir começam com isso e não são guardadas
PADRAO = {"voz": "pt-BR-FranciscaNeural", "vel": 10}
VOZES_CONHECIDAS = [
    "pt-BR-FranciscaNeural",
    "pt-BR-AntonioNeural",
    "pt-BR-ThalitaMultilingualNeural",
    "pt-PT-RaquelNeural",
    "pt-PT-DuarteNeural",
]
DIAS_GUARDADOS = 7
PASTAS_EXTRAS = [p for p in (
    os.environ.get("UV_TOOL_BIN_DIR"), os.environ.get("PIPX_BIN_DIR"), os.environ.get("XDG_BIN_HOME"),
    "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", str(Path.home() / ".local/bin"),
) if p]
DEVNULL = subprocess.DEVNULL
TAMANHO_PEDACO = 500  # caracteres por pedaço quando não há tocador de streaming
LINHAS_DE_LOG = 50


# ---------------------------------------------------------------- ferramentas

def achar(nome, extras=()):
    """Acha o executável mesmo quando o hook roda com PATH reduzido."""
    candidatos = [shutil.which(nome)]
    candidatos += [os.path.join(p, nome) for p in PASTAS_EXTRAS]
    candidatos += list(extras)
    for c in candidatos:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def cmd_edge():
    b = achar("edge-tts", [str(VENV / "bin" / "edge-tts")]
              + glob.glob("/Library/Frameworks/Python.framework/Versions/*/bin/edge-tts")
              + glob.glob(str(Path.home() / "Library/Python/*/bin/edge-tts")))
    if b:
        return [b]
    if importlib.util.find_spec("edge_tts"):
        return [sys.executable, "-m", "edge_tts"]
    return None


def cmd_tocador():
    """Tocador que aceita o áudio em streaming pelo stdin."""
    ffplay = achar("ffplay")
    if ffplay:
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "-"]
    mpv = achar("mpv")
    if mpv:
        return [mpv, "--no-video", "--really-quiet", "-"]
    return None


def cmd_tocador_arquivo():
    """Tocador que só toca arquivo pronto: o texto é gerado em pedaços."""
    afplay = achar("afplay")  # macOS
    if afplay:
        return [afplay]
    pw_play = achar("pw-play")  # PipeWire (lê MP3 com libsndfile 1.1 ou mais novo)
    if pw_play:
        return [pw_play]
    paplay = achar("paplay")  # PulseAudio
    if paplay:
        return [paplay]
    return None


def cmd_voz_sistema(arq):
    say = achar("say")
    if say:
        return [say, "-v", "Luciana", "-r", "190", "-f", arq]
    espeak = achar("espeak-ng") or achar("espeak")
    if espeak:
        return [espeak, "-v", "pt-br", "-f", arq]
    spd_say = achar("spd-say")  # speech-dispatcher, comum no Ubuntu
    if spd_say:
        return [spd_say, "-w", "-l", "pt-BR", "-e"]  # -e: lê o texto do stdin
    return None


def descrever_motor():
    edge, stream, arquivo = cmd_edge(), cmd_tocador(), cmd_tocador_arquivo()
    if edge and stream:
        return f"edge-tts + {os.path.basename(stream[0])}"
    if edge and arquivo:
        return f"edge-tts + {os.path.basename(arquivo[0])} (em pedaços)"
    faltando = []
    if not edge:
        faltando.append("edge-tts")
    if not (stream or arquivo):
        faltando.append("um tocador de áudio")
    reserva = cmd_voz_sistema("-")
    nome = os.path.basename(reserva[0]) if reserva else "nenhuma"
    return f"voz do sistema: {nome} (falta {' e '.join(faltando)})"


# ---------------------------------------------------------------- instalação

def registrar(msg):
    """Guarda erros do processo de fundo, que não tem terminal para mostrar."""
    try:
        BASE.mkdir(parents=True, exist_ok=True)
        linhas = LOG.read_text().splitlines() if LOG.exists() else []
        linhas.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}")
        LOG.write_text("\n".join(linhas[-LINHAS_DE_LOG:]) + "\n")
    except Exception:
        pass


def ultimo_erro():
    try:
        return LOG.read_text().splitlines()[-1]
    except Exception:
        return ""


def _rodar(cmd, nome):
    try:
        r = subprocess.run(cmd, stdin=DEVNULL, capture_output=True, text=True, timeout=300)
    except Exception as e:
        registrar(f"instalar edge-tts via {nome}: {e}")
        return False
    if r.returncode != 0:
        detalhe = (r.stderr or r.stdout).strip().replace("\n", " ")[-300:]
        registrar(f"instalar edge-tts via {nome}: {detalhe}")
    return r.returncode == 0


def _instalar_venv():
    shutil.rmtree(VENV, ignore_errors=True)
    BASE.mkdir(parents=True, exist_ok=True)
    if not _rodar([sys.executable, "-m", "venv", str(VENV)], "venv"):
        shutil.rmtree(VENV, ignore_errors=True)
        return False
    return _rodar([str(VENV / "bin" / "python"), "-m", "pip", "install", "--quiet", "edge-tts"], "venv/pip")


def meios_de_instalacao():
    """Formas de instalar o edge-tts sem sudo, na ordem em que são tentadas.

    Cada item: (nome, comando mostrado ao usuário, função que instala).
    """
    meios = []
    uv = achar("uv")
    if uv:
        meios.append(("uv", "uv tool install edge-tts",
                      lambda: _rodar([uv, "tool", "install", "edge-tts"], "uv")))
    pipx = achar("pipx")
    if pipx:
        meios.append(("pipx", "pipx install edge-tts",
                      lambda: _rodar([pipx, "install", "edge-tts"], "pipx")))
    meios.append(("ambiente virtual próprio", f"python3 -m venv {VENV} e pip install edge-tts nele",
                  _instalar_venv))
    meios.append(("pip --user", "python3 -m pip install --user edge-tts", lambda: _rodar(
        [sys.executable, "-m", "pip", "install", "--user", "--quiet", "edge-tts"], "pip --user")))
    return meios


def instalar_edge():
    """Instala o edge-tts sem sudo. Só roda a pedido do usuário (/ouvir instalar sim).

    Devolve o meio usado, ou None se nada deu certo.
    """
    if cmd_edge():
        return "já estava instalado"
    for nome, _, instalar in meios_de_instalacao():
        if instalar() and cmd_edge():
            return nome
    return None


# ---------------------------------------------------------------- estado

def config():
    try:
        return {**PADRAO, **json.loads(CONF.read_text())}
    except Exception:
        return dict(PADRAO)


def salvar_config(c):
    BASE.mkdir(parents=True, exist_ok=True)
    CONF.write_text(json.dumps(c, ensure_ascii=False))


def chave_dir(cwd=None):
    d = os.environ.get("CLAUDE_PROJECT_DIR") or cwd or os.getcwd()
    return d, hashlib.sha1(d.encode()).hexdigest()


def ultima_msg(sid):
    f = MSG / f"{sid}.md"
    if sid and f.exists():
        return f
    todas = sorted(MSG.glob("*.md"), key=lambda p: p.stat().st_mtime)
    return todas[-1] if todas else None


# ---------------------------------------------------------------- texto

INICIO_DE_BLOCO = re.compile(r"\s*([-*+]\s|\d+[.)]\s|#{1,6}\s|>|\|)")
TITULO_EM_NEGRITO = re.compile(r"\*\*[^*]+\*\*:?")


def juntar_blocos(t):
    """Desfaz as quebras de linha "moles" e devolve um bloco por unidade de texto.

    Em markdown, uma quebra de linha simples vale um espaço: o texto foi
    quebrado para caber na tela, não para pausar. Pausa de verdade vem da
    estrutura: linha em branco, item de lista, título, linha de tabela,
    citação ou uma linha só com um título em negrito.
    """
    blocos, atual = [], ""
    for linha in t.splitlines():
        s = linha.strip()
        if not s:
            if atual:
                blocos.append(atual)
            atual = ""
        elif s.startswith(">") and atual.startswith(">"):
            atual += " " + s.lstrip("> ")  # citação em várias linhas
        elif (not atual or INICIO_DE_BLOCO.match(linha)
              or atual.startswith(("|", "#")) or TITULO_EM_NEGRITO.fullmatch(atual)):
            if atual:
                blocos.append(atual)
            atual = s
        else:
            atual += " " + s  # continuação da mesma frase
    if atual:
        blocos.append(atual)
    return blocos


def limpar(t):
    """Markdown vira texto corrido, que soa natural quando lido."""
    t = re.sub(r"```.*?```", "\n\nTrecho de código omitido.\n\n", t, flags=re.S)
    frases = []
    for b in juntar_blocos(t):
        if "-" in b and re.fullmatch(r"\|?[\s:|-]+\|?", b):
            continue  # separador de tabela |---|---|
        if b.startswith("|"):
            celulas = [c.strip() for c in b.strip("|").split("|")]
            b = ", ".join(c for c in celulas if c)
        b = re.sub(r"^#+\s*", "", b)
        b = re.sub(r"^([-*+]|\d+[.)])\s+", "", b)
        b = re.sub(r"^>\s?", "", b)
        frases.append(b)
    t = "\n".join(frases)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "link", t)
    t = t.replace("**", "").replace("__", "").replace("`", "")
    t = re.sub(r"(?<![\w*])\*(?=\S)|(?<=\S)\*(?![\w*])", "", t)
    for seta in ("→", "->", "—", "–", "⇒"):
        t = t.replace(seta, ", ")
    t = re.sub(r"[│├└┌┐┘┬┴┼─▼▲►◄]", " ", t)
    t = re.sub(r"[\U0001F300-\U0001FAFF☀-➿️]", "", t)
    t = re.sub(r"[ \t]+,", ",", t)
    t = re.sub(r",(\s*,)+", ",", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    # cada linha agora é um bloco inteiro: o ponto no fim marca a pausa estrutural
    return "\n".join(
        l if re.search(r"[.!?:;,]$", l) else l + "." for l in t.splitlines() if l.strip()
    )


# ---------------------------------------------------------------- áudio

def parar():
    """Derruba o grupo de processos da leitura atual (edge-tts, tocador, say)."""
    try:
        pid = int(PID.read_text())
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True).stdout
        if "_tocar" in cmd:
            os.killpg(pid, signal.SIGTERM)
    except Exception:
        pass
    PID.unlink(missing_ok=True)
    # o spd-say entrega o texto ao speech-dispatcher, que segue falando mesmo com o processo morto
    if (FALA / "usando-spd-say").exists():
        spd_say = achar("spd-say")
        if spd_say:
            subprocess.run([spd_say, "-C"], stdout=DEVNULL, stderr=DEVNULL)
        (FALA / "usando-spd-say").unlink(missing_ok=True)


def falar(texto):
    parar()
    shutil.rmtree(FALA, ignore_errors=True)
    FALA.mkdir(parents=True, exist_ok=True)
    arq = FALA / "texto.txt"
    arq.write_text(texto)
    p = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "_tocar", str(arq)],
        stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True,
    )
    PID.write_text(str(p.pid))  # sessão nova: pgid == pid


def pedacos(texto, limite=TAMANHO_PEDACO):
    """Agrupa as linhas em pedaços pequenos: o primeiro sai rápido e a fala começa logo."""
    saida, atual = [], ""
    for linha in texto.splitlines():
        if atual and len(atual) + len(linha) + 1 > limite:
            saida.append(atual)
            atual = ""
        atual = f"{atual}\n{linha}" if atual else linha
    if atual:
        saida.append(atual)
    return saida


def _parametros_edge(c):
    return ["--voice", c["voz"], f"--rate={int(c['vel']):+d}%"]


def tocar_streaming(edge, tocador, c, arq):
    """O edge-tts gera em streaming e o tocador toca o que chega."""
    gerador = subprocess.Popen(edge + _parametros_edge(c) + ["-f", str(arq)],
                               stdin=DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    player = subprocess.Popen(tocador, stdin=gerador.stdout, stdout=DEVNULL, stderr=DEVNULL)
    gerador.stdout.close()
    erro = gerador.stderr.read().decode(errors="replace").strip()
    ok = gerador.wait() == 0
    player.wait()
    if not ok:
        registrar(f"edge-tts falhou: {erro[-300:]}")
    return ok


def tocar_em_pedacos(edge, tocador, c, texto):
    """Sem tocador de streaming: gera o pedaço seguinte enquanto o atual toca.

    Devolve o texto que ficou sem ler (vazio quando deu tudo certo), para a
    voz do sistema continuar dali se o edge-tts parar no meio.
    """
    partes = pedacos(texto)

    def gerar(i):
        entrada, saida = FALA / f"pedaco{i}.txt", FALA / f"pedaco{i}.mp3"
        entrada.write_text(partes[i])
        p = subprocess.Popen(edge + _parametros_edge(c) + ["-f", str(entrada), "--write-media", str(saida)],
                             stdin=DEVNULL, stdout=DEVNULL, stderr=subprocess.PIPE)
        return p, saida

    def esperar(p):
        erro = p.stderr.read().decode(errors="replace").strip()
        if p.wait() != 0:
            registrar(f"edge-tts falhou: {erro[-300:]}")
            return False
        return True

    gerando, audio = gerar(0)
    for i in range(len(partes)):
        if not esperar(gerando) or not audio.exists():
            return "\n".join(partes[i:])
        player = subprocess.Popen(tocador + [str(audio)], stdin=DEVNULL, stdout=DEVNULL, stderr=subprocess.PIPE)
        if i + 1 < len(partes):
            gerando, proximo = gerar(i + 1)
        erro_player = player.stderr.read().decode(errors="replace").strip()
        if player.wait() != 0:
            registrar(f"{os.path.basename(tocador[0])} falhou: {erro_player[-300:]}")
            return "\n".join(partes[i:])
        if i + 1 < len(partes):
            audio = proximo
    return ""


def falar_com_voz_do_sistema(texto):
    arq = FALA / "reserva.txt"
    arq.write_text(texto)
    reserva = cmd_voz_sistema(str(arq))
    if not reserva:
        registrar("sem voz do sistema para a leitura de reserva (say, espeak-ng ou spd-say)")
        return
    if os.path.basename(reserva[0]) == "spd-say":
        (FALA / "usando-spd-say").touch()
    with open(arq, "rb") as entrada:  # o spd-say lê do stdin; say e espeak leem o arquivo
        subprocess.run(reserva, stdin=entrada, stdout=DEVNULL, stderr=DEVNULL)


def tocar(arq):
    """Processo de fundo da leitura."""
    c = config()
    texto = Path(arq).read_text()
    edge = cmd_edge()  # nunca instala aqui: instalar é só a pedido (/ouvir instalar sim)
    resto = texto
    if edge:
        stream, arquivo = cmd_tocador(), cmd_tocador_arquivo()
        if stream:
            if tocar_streaming(edge, stream, c, arq):
                resto = ""
        elif arquivo:
            resto = tocar_em_pedacos(edge, arquivo, c, texto)
        else:
            registrar("sem tocador de áudio: instale o ffmpeg (ffplay), o mpv ou o pipewire (pw-play)")
    if resto.strip():
        falar_com_voz_do_sistema(resto)
    try:
        if int(PID.read_text()) == os.getpid():
            PID.unlink()
    except Exception:
        pass


# ---------------------------------------------------------------- hook Stop

def hook():
    try:
        dados = json.load(sys.stdin)
    except Exception:
        return
    sid = dados.get("session_id") or ""
    msg = (dados.get("last_assistant_message") or "").strip()
    if not sid or not msg or msg.startswith(MARCA):
        return
    MSG.mkdir(parents=True, exist_ok=True)
    (MSG / f"{sid}.md").write_text(msg)
    limite = time.time() - DIAS_GUARDADOS * 86400
    for f in MSG.glob("*.md"):
        if f.stat().st_mtime < limite:
            f.unlink(missing_ok=True)
    _, k = chave_dir(dados.get("cwd"))
    if (AUTO / k).exists():
        falar(limpar(msg))


# ---------------------------------------------------------------- /ouvir

def listar_vozes():
    edge = cmd_edge()
    if edge:
        try:
            saida = subprocess.run(edge + ["--list-voices"], capture_output=True,
                                   text=True, timeout=15).stdout
            vozes = [l.split()[0] for l in saida.splitlines() if l.startswith("pt-")]
            if vozes:
                return vozes
        except Exception:
            pass
    return VOZES_CONHECIDAS


def aviso_antes_de_ler():
    """O que avisar ao usuário antes de mandar ler. Começa com "não" quando não há como falar."""
    edge = cmd_edge()
    tocador = cmd_tocador() or cmd_tocador_arquivo()
    if edge and tocador:
        return ""
    # daqui em diante a leitura depende da voz do sistema
    reserva = cmd_voz_sistema("-")
    if not reserva:
        if not tocador:
            return ("não há como tocar áudio nesta máquina: instale o ffmpeg "
                    "(sudo apt install ffmpeg ou brew install ffmpeg) e rode /ouvir de novo")
        return ("não há edge-tts nem voz do sistema para ler: "
                "veja o que seria instalado com /ouvir instalar")
    nome = os.path.basename(reserva[0])
    if not tocador:
        return (f"Sem tocador de áudio, a leitura usa a voz do sistema ({nome}). "
                "Para a voz neural, instale o ffmpeg. ")
    return (f"O edge-tts não está instalado, então a leitura usa a voz do sistema ({nome}). "
            "Para a voz neural, veja o que seria instalado com /ouvir instalar. ")


def plano_de_instalacao():
    """Texto mostrado antes de instalar: o que, como, de onde e onde fica."""
    meios = meios_de_instalacao()
    primeiro = meios[0]
    reservas = ", ".join(m[0] for m in meios[1:])
    tocador = cmd_tocador() or cmd_tocador_arquivo()
    falta_tocador = "" if tocador else (
        " Falta também um tocador de áudio, que precisa de sudo e fica por sua conta: "
        "sudo apt install ffmpeg (Linux) ou brew install ffmpeg (macOS).")
    return (f"para a voz neural falta o edge-tts. Vou instalá-lo sem sudo com: {primeiro[1]} "
            f"(se falhar, tento {reservas}). O pacote vem do PyPI e, ao ler, o texto vai para o "
            f"serviço de voz online da Microsoft.{falta_tocador} Para confirmar: /ouvir instalar sim")


def ctl(sid, args):
    acao = args[0] if args else "ler"
    c = config()
    d, k = chave_dir()

    if acao == "ler":
        f = ultima_msg(sid)
        if not f:
            print(f"{MARCA} nada para ler ainda: a próxima resposta do Claude fica guardada")
            return
        texto = limpar(f.read_text())
        aviso = aviso_antes_de_ler()
        if aviso.startswith("não"):
            print(f"{MARCA} {aviso}")
            return
        falar(texto)
        palavras_por_min = 160 * (1 + int(c["vel"]) / 100)
        mins = max(1, round(len(texto.split()) / palavras_por_min))
        voz = c["voz"] if not aviso else "voz do sistema"
        print(f"{MARCA} lendo a última resposta (~{mins} min, {voz}). "
              f"{aviso}Para interromper: /ouvir parar")

    elif acao == "parar":
        parar()
        print(f"{MARCA} leitura interrompida")

    elif acao == "on":
        AUTO.mkdir(parents=True, exist_ok=True)
        (AUTO / k).write_text(d)
        print(f"{MARCA} leitura automática LIGADA em {d}")

    elif acao == "off":
        (AUTO / k).unlink(missing_ok=True)
        parar()
        print(f"{MARCA} leitura automática DESLIGADA em {d}")

    elif acao == "voz":
        if len(args) < 2:
            print(f"{MARCA} voz atual: {c['voz']}. Em português: {', '.join(listar_vozes())}")
            return
        nome = args[1]
        atalho = [v for v in VOZES_CONHECIDAS if nome.lower() in v.lower()]
        if "-" not in nome and atalho:
            nome = atalho[0]  # /ouvir voz antonio -> pt-BR-AntonioNeural
        c["voz"] = nome
        salvar_config(c)
        falar("Olá, esta é a nova voz.")
        print(f"{MARCA} voz = {c['voz']}")

    elif acao == "vel":
        if len(args) < 2 or not re.fullmatch(r"[+-]?\d+", args[1]):
            print(f"{MARCA} uso: /ouvir vel 20 (em %, aceita negativo; atual {int(c['vel']):+d}%)")
            return
        c["vel"] = int(args[1])
        salvar_config(c)
        print(f"{MARCA} velocidade = {c['vel']:+d}%")

    elif acao == "texto":
        f = ultima_msg(sid)
        print(limpar(f.read_text()) if f else f"{MARCA} nada guardado")

    elif acao == "status":
        auto = "LIGADA" if (AUTO / k).exists() else "desligada"
        guardada = "sim" if sid and (MSG / f"{sid}.md").exists() else "não"
        erro = ultimo_erro()
        print(f"{MARCA} {descrever_motor()} | {c['voz']} | vel {int(c['vel']):+d}% | "
              f"automática {auto} | resposta guardada nesta sessão: {guardada}"
              + (f" | último erro: {erro}" if erro else ""))

    elif acao == "instalar":
        if cmd_edge():
            tocador = cmd_tocador() or cmd_tocador_arquivo()
            print(f"{MARCA} o edge-tts já está instalado" + (
                f" e o áudio sai pelo {os.path.basename(tocador[0])}" if tocador else
                "; falta um tocador de áudio: sudo apt install ffmpeg (Linux) ou brew install ffmpeg (macOS)"))
            return
        if args[1:2] != ["sim"]:  # instalar só com a confirmação explícita do usuário
            print(f"{MARCA} {plano_de_instalacao()}")
            return
        meio = instalar_edge()
        if not meio:
            print(f"{MARCA} não consegui instalar o edge-tts (uv, pipx, venv e pip falharam). "
                  f"Detalhes em {LOG}")
            return
        tocador = cmd_tocador() or cmd_tocador_arquivo()
        if not tocador:
            print(f"{MARCA} edge-tts ok ({meio}), mas falta um tocador de áudio: "
                  "sudo apt install ffmpeg (Linux) ou brew install ffmpeg (macOS)")
            return
        LOG.unlink(missing_ok=True)
        print(f"{MARCA} pronto: edge-tts ({meio}) + {os.path.basename(tocador[0])}")

    else:
        print(f"{MARCA} uso: /ouvir [parar | on | off | status | instalar [sim] | voz NOME | vel N | texto]")


def main():
    if sys.argv[1:2] == ["hook"]:
        hook()
    elif sys.argv[1:2] == ["_tocar"]:
        tocar(sys.argv[2])
    else:
        sid = sys.argv[1] if len(sys.argv) > 1 else ""
        if sid.startswith("$"):  # a substituição de ${CLAUDE_SESSION_ID} não aconteceu
            sid = ""
        ctl(sid, sys.argv[2:])


if __name__ == "__main__":
    main()
