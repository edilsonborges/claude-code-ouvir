---
description: Lê em voz alta a última resposta do Claude (edge-tts)
argument-hint: "[parar | on | off | status | instalar [sim] | voz NOME | vel N | texto]"
allowed-tools: ["Bash(${CLAUDE_PLUGIN_ROOT}/scripts/tts.py:*)"]
---

```!
"${CLAUDE_PLUGIN_ROOT}/scripts/tts.py" "${CLAUDE_SESSION_ID}" $ARGUMENTS
```

Repita o resultado acima exatamente como está, em uma única linha, começando por 🔊. Nada mais.
