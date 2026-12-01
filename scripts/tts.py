#!/usr/bin/env python3
"""ouvir: lê em voz alta as respostas do Claude Code.

Faz parte do plugin "ouvir", que tem duas peças:
- o hook Stop guarda a última resposta de cada sessão e, com a leitura
  automática ligada, já começa a falar;
- o comando /ouvir lê, interrompe e configura.

Motor: edge-tts (vozes neurais da Microsoft, serviço online) em streaming
para o ffplay ou o mpv. Sem rede ou sem essas ferramentas, a leitura cai
para a voz do sistema (say no macOS, espeak-ng no Linux).

Uso:
  tts.py hook                    hook Stop: lê o JSON do stdin
  tts.py <id_da_sessao> [acao]   chamado pelo /ouvir
  tts.py _tocar <arquivo>        processo interno, roda em segundo plano

Ações: ler (padrão), parar, on, off, status, voz [NOME], vel N, texto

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
PASTAS_EXTRAS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", str(Path.home() / ".local/bin")]
DEVNULL = subprocess.DEVNULL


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
    b = achar("edge-tts", glob.glob("/Library/Frameworks/Python.framework/Versions/*/bin/edge-tts")
              + glob.glob(str(Path.home() / "Library/Python/*/bin/edge-tts")))
    if b:
        return [b]
    if importlib.util.find_spec("edge_tts"):
        return [sys.executable, "-m", "edge_tts"]
    return None


def cmd_tocador():
    ffplay = achar("ffplay")
    if ffplay:
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "-"]
    mpv = achar("mpv")
    if mpv:
        return [mpv, "--no-video", "--really-quiet", "-"]
    return None


def cmd_voz_sistema(arq):
    say = achar("say")
    if say:
        return [say, "-v", "Luciana", "-r", "190", "-f", arq]
    espeak = achar("espeak-ng") or achar("espeak")
    if espeak:
        return [espeak, "-v", "pt-br", "-f", arq]
    return None


def descrever_motor():
    faltando = []
    if not cmd_edge():
        faltando.append("edge-tts")
    if not cmd_tocador():
        faltando.append("ffplay ou mpv")
    if not faltando:
        return "edge-tts"
    return f"voz do sistema (falta {' e '.join(faltando)})"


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


def tocar(arq):
    """Processo de fundo: o edge-tts gera em streaming e o tocador toca o que chega."""
    c = config()
    edge, tocador = cmd_edge(), cmd_tocador()
    ok = False
    if edge and tocador:
        gerador = subprocess.Popen(
            edge + ["--voice", c["voz"], f"--rate={int(c['vel']):+d}%", "-f", arq],
            stdin=DEVNULL, stdout=subprocess.PIPE, stderr=DEVNULL,
        )
        player = subprocess.Popen(tocador, stdin=gerador.stdout, stdout=DEVNULL, stderr=DEVNULL)
        gerador.stdout.close()
        ok = gerador.wait() == 0
        player.wait()
    if not ok:
        reserva = cmd_voz_sistema(arq)
        if reserva:
            subprocess.run(reserva, stdout=DEVNULL, stderr=DEVNULL)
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
        falar(texto)
        palavras_por_min = 160 * (1 + int(c["vel"]) / 100)
        mins = max(1, round(len(texto.split()) / palavras_por_min))
        print(f"{MARCA} lendo a última resposta (~{mins} min, {c['voz']}). "
              "Para interromper: /ouvir parar")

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
        print(f"{MARCA} {descrever_motor()} | {c['voz']} | vel {int(c['vel']):+d}% | "
              f"automática {auto} | resposta guardada nesta sessão: {guardada}")

    else:
        print(f"{MARCA} uso: /ouvir [parar | on | off | status | voz NOME | vel N | texto]")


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
