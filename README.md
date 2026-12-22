# ouvir

Ouça as respostas do Claude Code em voz alta, sem sair do terminal.

Digite `/ouvir` e a última resposta é lida por uma voz neural em português.
Se preferir, ligue a leitura automática e escute cada resposta assim que ela termina.

## Como funciona

- Um hook `Stop` guarda a última resposta de cada sessão.
- O `/ouvir` transforma o markdown em texto corrido: tabelas viram frases,
  blocos de código são pulados e links viram a palavra "link".
- O texto vai para o [edge-tts](https://github.com/rany2/edge-tts) e o áudio toca
  em streaming no `ffplay` (ou no `mpv`). A fala começa em cerca de 1 segundo,
  mesmo em respostas longas.
- Sem `ffplay` nem `mpv`, o texto é gerado em pedaços e tocado pelo player que já
  vem no sistema: `pw-play` ou `paplay` no Linux, `afplay` no macOS. O pedaço
  seguinte é gerado enquanto o atual toca.
- Sem internet ou sem edge-tts, a leitura cai para a voz do sistema: `say` no
  macOS, `espeak-ng` ou `spd-say` no Linux. O `/ouvir` avisa quando isso acontece.

## Requisitos

- macOS ou Linux (Windows ainda não é suportado).
- Python 3.8 ou mais novo.
- edge-tts. O plugin **não instala nada sem você pedir**:
  - `/ouvir instalar` mostra o que seria instalado, com qual comando e de onde;
  - `/ouvir instalar sim` instala, sem sudo, tentando nesta ordem: `uv tool install
    edge-tts`, `pipx install edge-tts`, um ambiente virtual próprio em
    `~/.claude/ouvir/venv` e `pip install --user edge-tts`.

  Se preferir instalar por conta própria, qualquer um destes serve:

  ```bash
  uv tool install edge-tts
  # ou
  pipx install edge-tts
  ```

- Um tocador de áudio. O melhor é o `ffplay` (vem com o ffmpeg) ou o `mpv`, que
  tocam em streaming. Sem eles, servem o `pw-play` ou o `paplay` (Linux) e o
  `afplay` (macOS), que normalmente já vêm instalados. O ffmpeg precisa de sudo e
  fica por sua conta:

  ```bash
  brew install ffmpeg          # macOS
  sudo apt install ffmpeg      # Debian e Ubuntu
  ```

## Instalação

Dentro do Claude Code:

```
/plugin marketplace add edilsonborges/claude-code-ouvir
/plugin install ouvir@claude-code-ouvir
```

Depois abra uma sessão nova e confira com `/ouvir status`. Se faltar o edge-tts,
`/ouvir instalar` explica o que fazer.

## Uso

| Comando | O que faz |
|---|---|
| `/ouvir` | lê em voz alta a última resposta |
| `/ouvir parar` | interrompe a leitura |
| `/ouvir on` | liga a leitura automática no projeto atual |
| `/ouvir off` | desliga a leitura automática no projeto atual |
| `/ouvir voz` | mostra a voz atual e lista as vozes em português |
| `/ouvir voz antonio` | troca a voz (aceita atalho ou o nome completo) |
| `/ouvir vel 20` | muda a velocidade em %, aceita negativo (padrão `+10`) |
| `/ouvir texto` | mostra o texto exatamente como vai ser lido |
| `/ouvir status` | mostra motor, voz, velocidade, leitura automática e o último erro |
| `/ouvir instalar` | mostra o que falta e como seria instalado, sem instalar nada |
| `/ouvir instalar sim` | instala o edge-tts, sem sudo |

Se outro comando já usar o nome `/ouvir`, chame pelo nome completo: `/ouvir:ouvir`.

## Vozes

| Atalho | Voz |
|---|---|
| `francisca` (padrão) | `pt-BR-FranciscaNeural` |
| `antonio` | `pt-BR-AntonioNeural` |
| `thalita` | `pt-BR-ThalitaMultilingualNeural` |
| `raquel` | `pt-PT-RaquelNeural` |
| `duarte` | `pt-PT-DuarteNeural` |

Qualquer voz do edge-tts funciona pelo nome completo. Para ver todas:
`edge-tts --list-voices`.

## Privacidade

- O edge-tts usa um serviço online da Microsoft. O texto lido é enviado para os
  servidores deles.
- Nada é enviado só por usar o Claude Code: o envio acontece quando você pede a
  leitura com `/ouvir` ou quando a leitura automática está ligada.
- O plugin só baixa algo (o pacote edge-tts, do PyPI) quando você confirma com
  `/ouvir instalar sim`.
- Em conversas com conteúdo sensível, deixe a leitura automática desligada.

## Onde ficam os dados

Tudo fica em `~/.claude/ouvir/` (ou no diretório da variável `OUVIR_DIR`):

| Caminho | Conteúdo |
|---|---|
| `msg/` | última resposta de cada sessão, apagada depois de 7 dias |
| `auto/` | projetos com leitura automática ligada |
| `config.json` | voz e velocidade |
| `fala/` | texto e áudio da leitura em andamento |
| `venv/` | edge-tts, quando instalado no ambiente virtual próprio |
| `erro.log` | últimos erros da leitura em segundo plano |

## Desinstalar

```
/plugin uninstall ouvir@claude-code-ouvir
```

Para apagar também os dados: `rm -rf ~/.claude/ouvir`.

## Licença

MIT. Veja o arquivo [LICENSE](LICENSE).
