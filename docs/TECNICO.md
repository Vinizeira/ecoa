# Ecoa — Documentação técnica (pt-BR)

Ditado por voz **local e em tempo real** para o desktop (estilo Wispr Flow): você fala, o texto aparece num overlay translúcido ou é digitado direto no app em foco. Tudo roda na sua máquina com [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CTranslate2, INT8), sem enviar áudio para a nuvem.

## Sumário

1. [Visão geral e arquitetura](#1-visão-geral-e-arquitetura)
2. [Estrutura de arquivos](#2-estrutura-de-arquivos)
3. [Instalação](#3-instalação)
4. [Uso](#4-uso)
5. [Pipeline de áudio (explicação técnica)](#5-pipeline-de-áudio-explicação-técnica)
6. [Camada de UX Premium](#6-camada-de-ux-premium)
7. [Limitações conhecidas e roadmap](#7-limitações-conhecidas-e-roadmap)

---

## 1. Visão geral e arquitetura

O app é um pipeline de produtor/consumidor com **filas limitadas** entre os estágios. Nada lento roda na thread da GUI, e nenhum widget é tocado fora dela: todo salto entre threads passa por uma fila ou por um sinal Qt.

```
 Microfone
    │  (PortAudio, 16 kHz mono float32, blocos de 30 ms)
    ▼
┌────────────────────────┐   frames    ┌──────────────────────────────────────┐
│ PortAudio callback     │───────────▶ │ audio_q  (Queue limitada, ~2000      │
│ (AudioStreamer)        │  RMS→nível  │ frames; cheia = descarta o MAIS      │
│ + thread AudioWatchdog │──────┐      │ ANTIGO)                              │
└────────────────────────┘      │      └───────────────────┬──────────────────┘
                                │                          ▼
                                │      ┌──────────────────────────────────────┐
                                │      │ Thread Segmenter                     │
                                │      │ VAD por frame → máquina de estados   │
                                │      │ SILENCE ⇄ SPEECH                     │
                                │      │ emite AudioSegment parcial / final   │
                                │      └───────────────────┬──────────────────┘
                                │                          ▼
                                │      ┌──────────────────────────────────────┐
                                │      │ segment_q (maxsize=16; cheia =       │
                                │      │ descarta PARCIAIS, nunca finais)     │
                                │      └───────────────────┬──────────────────┘
                                │                          ▼
                                │      ┌──────────────────────────────────────┐
                                │      │ Thread "inference" (Orchestrator)    │
                                │      │ pula parciais velhos →               │
                                │      │ Transcriber (faster-whisper) →       │
                                │      │ TextCleaner → TranscriptEvent        │
                                │      └───────┬──────────────┬───────────┬───┘
                                │              │              │           │
                                ▼              ▼              ▼           ▼
                      ┌─────────────────────────────┐  ┌────────────┐ ┌──────────────┐
                      │ QtBridge (sinais Qt, fila   │  │ TextTyper  │ │ HistoryStore │
                      │ para a thread da GUI)       │  │ thread própria│ │ SQLite (WAL) │
                      │ → OverlayGUI                │  │ (modo      │ │ (só finais)  │
                      │   (parcial cinza / final    │  │ typing,    │ └──────────────┘
                      │    branco, nível, toasts)   │  │ só finais) │
                      └─────────────────────────────┘  └────────────┘

 Thread do listener pynput ─▶ HotkeyManager ─▶ callbacks rápidos ─▶ sinais Qt / métodos do Orchestrator
 Thread "model-loader"     ─▶ carrega o modelo + warmup, sem travar o overlay
```

Princípios:

- **Local-first**: o modelo é baixado uma vez e roda offline.
- **VAD antes do Whisper**: o modelo só é chamado quando há fala (veja a [seção 5](#5-pipeline-de-áudio-explicação-técnica)).
- **Back-pressure explícito**: cada fila tem política de overflow (descartar o mais antigo, ou descartar parciais, nunca finais).
- **Nunca roubar o foco**: o overlay usa `WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus`.

---

## 2. Estrutura de arquivos

| Arquivo | Responsabilidade |
|---|---|
| `run.py` | Launcher fino: chama `ecoa.main.main()`. |
| `requirements.txt` | Dependências Python. |
| `INTERFACES.md` | Contrato entre módulos (fonte da verdade da arquitetura). |
| `ecoa/domain/` | Regras puras de texto e vocabulário, sem dependências de UI ou sistema operacional. |
| `ecoa/application/` | Contratos do pipeline, portas e caso de uso de processamento de transcrição. |
| `ecoa/infrastructure/windows/window_title.py` | Adaptador Windows para obter o título da janela em foco. |
| `ecoa/application/settings.py` | Dataclasses de configuração tipadas, sem I/O. |
| `ecoa/infrastructure/configuration.py` | Leitura/gravação de `config.json`, migração de valores antigos e overrides `ECOA_*`/`WF_*`. |
| `ecoa/infrastructure/paths.py` | Localização de `~/.ecoa` com suporte a `ECOA_HOME`/`WF_HOME`. |
| `ecoa/config.py` | Facade de compatibilidade para imports e métodos `load`/`save` antigos. |
| `ecoa/application/contracts.py` | Tipos compartilhados: `AudioSegment`, `TranscriptEvent`, `StatusEvent`, `AppState`; `ecoa/events.py` mantém compatibilidade. |
| `ecoa/infrastructure/audio.py` | `AudioStreamer` (captura + watchdog), `VoiceActivityDetector` (webrtcvad / energia), `Segmenter` (máquina de estados). |
| `ecoa/infrastructure/transcriber.py` | `Transcriber`: carga do modelo, escolha de device, fallback CUDA→CPU, warmup, parciais/finais, guardas contra alucinação. |
| `ecoa/domain/text_cleaner.py` | `TextCleaner`: fillers, repetições, dedup de overlap, pontuação e capitalização (só `re`). |
| `ecoa/presentation/overlay.py` | `OverlayGUI`: overlay, pílula de estado, medidor de nível, toasts, tray e menu de contexto. |
| `ecoa/infrastructure/typer.py` | `TextTyper`: injeção de texto por colar (clipboard) ou por teclas, em thread própria. |
| `ecoa/infrastructure/hotkeys.py` | `HotkeyManager`: atalhos globais e push-to-talk (press/release) via pynput. |
| `ecoa/infrastructure/storage.py` | `HistoryStore`: histórico em SQLite (WAL, FTS5 quando disponível), busca e exportação JSON. |
| `ecoa/runtime/orchestrator.py` | `Orchestrator`, `QtBridge` e coordenação das threads do pipeline. |
| `ecoa/main.py` | Composition root, CLI (`_parse_args`) e ponto de entrada desktop. |

---

## 3. Instalação

### Requisitos

- **Python 3.10–3.12 recomendado.** Os wheels de `ctranslate2`/`onnxruntime` costumam demorar a sair para versões mais novas do Python; em 3.13+ a instalação pode falhar ou cair em compilação.
- Microfone funcional e ~500 MB livres para o modelo `small` (cache do Hugging Face).

### Windows (PowerShell)

```powershell
cd C:\caminho\para\Whisper  # raiz do projeto
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python run.py
```

> Se o PowerShell bloquear o script de ativação: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Linux

```bash
sudo apt install libportaudio2          # PortAudio (sounddevice)
sudo apt install xclip                  # ou xsel (X11) / wl-clipboard (Wayland): clipboard do modo "paste"
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python run.py
```

Notas para Linux:

- **Clipboard**: o `TextTyper` procura `wl-copy`/`wl-paste` (Wayland), `xclip` ou `xsel`. Sem nenhum deles, o modo `paste` não funciona; use `typing_method = "type"`.
- **X11 vs Wayland**: o pynput só captura teclas globais em **X11**. Em Wayland nativo o compositor bloqueia a captura global, então os atalhos só funcionam enquanto uma janela XWayland tem foco. Recomendado: sessão X11 (ou rodar via XWayland). Veja [limitações](#7-limitações-conhecidas-e-roadmap).
- Pode ser necessário o pacote do Qt xcb (`libxcb-cursor0`) em distribuições recentes.

### GPU NVIDIA (opcional)

Para CUDA 12 é preciso cuBLAS e cuDNN 9:

```bash
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

Depois rode com `--device cuda --compute-type float16` (ou deixe `--device auto`, que usa CUDA quando o CTranslate2 enxerga um device). Se a carga na GPU falhar, o `Transcriber` cai automaticamente para CPU/INT8.

### Primeira execução

Na primeira vez, o modelo (`small` por padrão) é **baixado para o cache do Hugging Face** (`~/.cache/huggingface` por padrão; sobrescreva com `HF_HOME`). O overlay mostra o estado *Loading* até o download e o warmup terminarem. Nas execuções seguintes o modelo é carregado do disco, offline.

---

## 4. Uso

```bash
python run.py [opções]
```

### Flags da CLI

| Flag | Valores | Efeito |
|---|---|---|
| `--model` | `tiny`, `base`, `small`, `medium`, `large-v3`, `distil-large-v3` | Tamanho do modelo (`model.model_size`). |
| `--language` | ex.: `pt`, `en` | Força o idioma (padrão: detecção automática, travada após o primeiro final com áudio suficiente). |
| `--device` | `auto`, `cpu`, `cuda` | Dispositivo de inferência. |
| `--compute-type` | `int8`, `int8_float16`, `float16`, `float32` | Precisão do CTranslate2. |
| `--mic` | índice ou parte do nome | Microfone de entrada (número vira índice, texto vira nome). |
| `--mode` | `overlay`, `typing` | Modo inicial. |
| `--list-devices` | — | Lista os microfones e sai. |
| `--save-config` | — | Grava a configuração efetiva em `~/.ecoa/config.json` e sai. |
| `-v`, `--verbose` | — | Logs em nível DEBUG. |

Exemplo: `python run.py --model small --language pt --mode typing`.

### Atalhos padrão (`HotkeyConfig`)

| Ação | Atalho padrão | Campo de config |
|---|---|---|
| Push-to-talk (segurar para falar) | `Ctrl+Alt+Espaço` (`<ctrl>+<alt>+<space>`) | `push_to_talk` |
| Ligar/desligar escuta contínua | `Ctrl+Alt+L` (`<ctrl>+<alt>+l`) | `toggle_listen` |
| Alternar modo overlay ⇄ typing | `Ctrl+Alt+M` (`<ctrl>+<alt>+m`) | `toggle_mode` |
| Mostrar/ocultar a janela (o app vive na bandeja) | `Ctrl+Alt+E` (`<ctrl>+<alt>+e`) | `toggle_visibility` |

Todos os atalhos são editáveis em **Configurações → Atalhos** (clique no campo e pressione a combinação; o `config.json` é a fonte única) e são re-registrados na hora, sem reiniciar. A validação rejeita teclas sozinhas, combinações já usadas e combinações reservadas do Windows, e avisa quando falta Alt/Win (ex.: `Ctrl+E` conflita com apps).

O método de injeção é `typing_method` (`"paste"` por padrão, rápido via clipboard; ou `"type"`, tecla a tecla).

### Os dois modos

| Modo | O que acontece com o texto final |
|---|---|
| **Overlay** (padrão) | Aparece só no card do overlay (parcial em cinza itálico, final em branco). Nada é enviado a outros apps. Use "Copy last" para copiar. |
| **Typing** | Cada final também é injetado no app em foco (colar ou digitar). |

O **push-to-talk sempre digita** no app em foco: ao apertar, o modo vira `typing` temporariamente; ao soltar, o segmento é fechado (`flush`) e o modo anterior é restaurado depois que o final foi digitado.

### Bandeja primeiro e `--background`

`Ecoa.exe --background` (alias `--minimized`) inicia só com o ícone da bandeja: sem janela e **sem modelo na memória**. O modelo carrega ao mostrar a janela (clique no ícone ou `Ctrl+Alt+E`) ou ao começar a ouvir, e é liberado após 5/10/30 min de inatividade (Configurações → Avançado). Trocar de modelo carrega o novo em segundo plano e mantém o atual ativo até o novo ficar pronto. Mudar só o idioma não recarrega nada.

### Catálogo de modelos, microfone, palavras e limpeza

- **Modelos de voz:** catálogo (Whisper, Parakeet, Nemotron, SenseVoice) com download verificado; os modelos não-Whisper usam sherpa-onnx na CPU.
- **Microfone:** escolha do dispositivo, teste de nível e parada automática após silêncio.
- **Palavras:** remoção de palavras de preenchimento e vocabulário próprio.
- **Limpeza com IA (opt-in):** envia **somente o texto** final à API do Claude com a sua chave (guardada no Gerenciador de Credenciais do Windows); se falhar, insere o texto original. O áudio nunca sai do computador.

### Bandeja e menu de contexto

O ícone da bandeja (e o clique direito no overlay) oferecem: **Start/Stop listening**, **Switch to typing/overlay mode**, **Hide/Show overlay**, **Compact view**, **Copy last**, **Clear** e **Quit Ecoa**. Fechar o overlay não encerra o app (ele continua na bandeja). O overlay é arrastável e lembra a posição (QSettings).

### Configuração, logs e histórico

| Item | Local |
|---|---|
| Configuração | `~/.ecoa/config.json` (criado por `--save-config`; seções `audio`, `model`, `ui`, `hotkeys`) |
| Log (rotativo, 2 MB × 3) | `~/.ecoa/ecoa.log` |
| Histórico (SQLite) | `~/.ecoa/history.sqlite3` |
| Pasta base | `~/.ecoa` (troque com a variável `ECOA_HOME`) |

**Overrides por variável de ambiente**: qualquer campo de qualquer seção pode ser sobrescrito com `ECOA_<NOME_DO_CAMPO>` (maiúsculas), por exemplo:

```bash
ECOA_MODEL_SIZE=base ECOA_LANGUAGE=pt ECOA_DEVICE=cuda python run.py
```

```powershell
$env:ECOA_MODEL_SIZE = "base"; $env:ECOA_SILENCE_TO_END_MS = "500"; python run.py
```

Ordem de precedência: valores padrão → `config.json` → variáveis `ECOA_*` → flags da CLI. Use `none` ou vazio para voltar um campo opcional a `None`.

Campos úteis: `model.initial_prompt` (vocabulário/estilo), `audio.silence_to_end_ms`, `audio.vad_aggressiveness` (0–3), `model.cpu_threads`, `model.use_internal_vad`.

---

## 5. Pipeline de áudio (explicação técnica)

### 5.1 Captura

- **16 kHz, mono, float32**: é o formato nativo do Whisper, então não há reamostragem no caminho quente.
- **Frames de 30 ms** (480 amostras): tamanho aceito pelo webrtcvad e granularidade boa para a máquina de estados.
- O callback do PortAudio só copia o frame para `audio_q` e calcula o RMS (nível do medidor, ~20 Hz). Nada que bloqueie ou aloque pesado roda ali.
- A `audio_q` é **limitada** (`max_queue_frames = 2000`, ~60 s). Quando enche, descarta o **frame mais antigo** e incrementa `dropped_frames`: a latência não cresce indefinidamente.

### 5.2 VAD (Voice Activity Detection)

| Backend | Como funciona |
|---|---|
| **webrtcvad** (padrão) | Modelo de misturas gaussianas (GMM) sobre energia por sub-banda; classifica cada frame de 30 ms em microssegundos. Agressividade 0–3 (padrão 2). |
| **Energia** (fallback) | Se `webrtcvad` não estiver instalado: um frame é fala quando `RMS > max(energy_threshold, 3 × piso_de_ruído)`. O piso de ruído é uma média móvel exponencial medida só nos frames de silêncio (adapta-se a ventilador, ar-condicionado etc.). |

**Histerese de entrada (hangover 3 de 5):** em `SILENCE`, o segmenter olha os últimos 5 frames e só entra em `SPEECH` quando pelo menos 3 são vozeados. Isso filtra cliques, estalos e tosses curtas.

### 5.3 Segmenter (máquina de estados)

```
              ≥3 de 5 frames com voz
  SILENCE ──────────────────────────────▶ SPEECH
     ▲                                      │  a cada 1 s: emite PARCIAL (áudio todo da fala até agora)
     │   700 ms de silêncio                 │  a cada 30 s: corte forçado (final + overlap de 1 s)
     └──────── emite FINAL ◀────────────────┘
```

| Parâmetro | Padrão | Papel |
|---|---|---|
| `pre_roll_ms` | 300 ms | Áudio guardado **antes** do onset, para não cortar o começo da primeira palavra. |
| `partial_interval_s` | 1,0 s | Intervalo entre parciais; cada parcial contém **a fala inteira até o momento** (o texto se auto-corrige). |
| `silence_to_end_ms` | 700 ms | Silêncio que fecha a fala e emite o final. |
| `max_segment_s` | 30 s | Corte forçado = janela nativa de 30 s do Whisper. |
| `overlap_s` | 1,0 s | Áudio repetido no início da próxima fala após um corte forçado (não perde palavras na emenda). |
| `min_speech_ms` | 250 ms | Falas mais curtas são descartadas (a menos que parciais já tenham sido exibidos, aí o final sempre é emitido para não deixar texto cinza pendurado). |

Todo o tempo é medido em **amostras de áudio**, não em relógio de parede, então o comportamento é determinístico mesmo com jitter de scheduling. Se a `segment_q` estiver cheia, o segmenter descarta os **parciais** pendentes primeiro; **finais nunca são descartados**. `flush()` fecha a fala atual como final (usado ao soltar o push-to-talk).

### 5.4 Segunda passada de VAD e inferência

- Nos **finais**, o faster-whisper ainda aplica o **Silero VAD embutido** (`use_internal_vad`) para aparar ruído/silêncio nas bordas do segmento. É uma segunda opinião, mais precisa que o GMM, barata porque roda só em segmentos já selecionados.
- **INT8 no CTranslate2**: pesos quantizados reduzem memória e aceleram a CPU com perda de qualidade pequena.
- **Parciais**: decodificação **gulosa** (`beam_size=1`), temperatura única, sem VAD interno, sem contexto anterior. Priorizam latência.
- **Finais**: **beam 5** (`final_beam_size`), fallback de temperatura (0 → 0,6) e `initial_prompt` com o final anterior. Priorizam qualidade.
- **Parciais velhos são pulados** em `main.py`: se já existe áudio mais novo na fila, o parcial antigo é descartado antes de gastar centenas de ms em um texto que seria substituído.
- **Pós-processamento** (`TextCleaner`) antes de exibir/digitar: veja a [seção 6.c](#c-tratamento-de-erros).

### 5.5 Por que o VAD economiza recursos

Chamar o Whisper em áudio contínuo seria desperdício. O VAD faz o papel de porteiro:

- **A inferência roda só durante a fala.** Num ditado típico, **40–60 % do tempo é silêncio** (pausas para pensar, leitura, digitação). Esse tempo custa **zero** de inferência.
- **Custo assimétrico:** o VAD custa **microssegundos por frame de 30 ms**; uma chamada do Whisper custa **centenas de milissegundos** (ou mais, em CPU). Detectar silêncio é ordens de grandeza mais barato do que transcrevê-lo.
- **Ocioso ≈ CPU quase zero:** sem fala, a thread de inferência fica bloqueada na fila e o segmenter só roda o VAD leve.
- **Menos alucinação:** o Whisper inventa texto em silêncio ou ruído ("Obrigado.", "Thank you.", "Legendas pela comunidade…"). Se o silêncio nunca chega ao modelo, essas frases fantasmas quase não aparecem; as guardas do `Transcriber` cobrem o resto.
- **Menos latência percebida:** sem fila de áudio inútil, o modelo está livre quando a fala chega.

---

## 6. Camada de UX Premium

Análise de produto: o que faz um ditado local parecer "premium" não é só a acurácia, é **feedback imediato, baixa latência percebida e falhas que não assustam**. Abaixo, o que já está no código e o que propomos como próximo passo.

### a. Três melhorias de qualidade de vida

#### (1) Feedback visual

| Elemento | Comportamento |
|---|---|
| **Pílula de estado** | Loading / Ready / Listening / Processing / Error, com cor e ponto vermelho pulsante enquanto escuta. |
| **Forma de onda / medidor ao vivo** | `AudioStreamer` calcula o RMS por frame e chama `on_level` (~20 Hz); a GUI anima o medidor. O usuário vê que o microfone está ouvindo **antes** de qualquer texto aparecer. |
| **Texto parcial cinza → final branco** | Parcial é uma "cauda" cinza itálica que se reescreve a cada ~1 s; ao chegar o final, o trecho é *commitado* em branco. Um final vazio limpa o parcial pendente. |
| **Sem roubar foco** | `WA_ShowWithoutActivating` + `WindowDoesNotAcceptFocus` + `Tool` + `StaysOnTop`: o cursor do app onde você digita nunca perde o foco. |

Lógica do commit parcial → final (em `Orchestrator._process`):

```python
ev = transcriber.transcribe(seg, prompt=prompt)      # parcial: guloso; final: beam 5
ev.text = cleaner.clean(ev.text, previous=last_final, is_final=seg.is_final)
bridge.transcript.emit(ev)                           # GUI: parcial vira cinza, final vira branco
if seg.is_final:
    last_final = (last_final + " " + ev.text)[-1000:]  # contexto + dedup de overlap
    if mode == "typing":
        typer.type_text(ev.text)                     # só finais são injetados
```

#### (2) Latência percebida

- **Parciais em streaming:** o usuário lê texto ~1 s depois de começar a falar, mesmo que o final só chegue ao fim da frase.
- **Warmup do modelo:** `Transcriber.warmup()` passa 1 s de silêncio pelo modelo na thread `model-loader`, pagando o custo da primeira chamada (~1–2 s) antes de o usuário precisar dele.
- **Feedback otimista em < 100 ms:** ao apertar o atalho, o estado da pílula e o ponto pulsante mudam imediatamente (o `AudioStreamer` já está abrindo o stream); a ideia de produto é complementar com um **chime** curto opcional. O usuário nunca fica na dúvida se "pegou".
- **Colar em vez de digitar:** `typing_method="paste"` injeta o final inteiro com um único `Ctrl+V` (e restaura o clipboard em ~150 ms) em vez de dezenas de teclas, o que é instantâneo e não "pisca" em editores lentos.
- **Pular parciais velhos** (seção 5.4) e **parciais desligados sob carga** (6.c) mantêm os finais fluindo.

#### (3) UX de erros

- **Toasts acionáveis:** mensagens dizem o que fazer, não só o que quebrou. Ex.: `"Could not open microphone: ..."`, `"Model still loading — one moment…"`, `"System busy — live preview paused, final text unaffected"`.
- **Reconexão automática do microfone:** watchdog reabre o dispositivo com backoff, sem o usuário precisar reiniciar.
- **Degradação graciosa:** sem GPU → CPU; sem webrtcvad → VAD por energia; sem hotkeys globais → o app continua funcionando pela bandeja/overlay e avisa por toast; sistema sobrecarregado → pausa os parciais, preserva os finais.

#### Próximas ideias (roadmap de UX)

| Ideia | Como |
|---|---|
| **Vocabulário customizado** | Já existe `model.initial_prompt`; evoluir para uma lista de termos (nomes, jargões, marcas) injetada no prompt, editável pela UI. |
| **Comandos de voz** | Interceptar finais como "nova linha", "novo parágrafo", "apagar isso", "ponto final" e traduzi-los em teclas/pontuação antes de injetar. |
| **Tom por aplicativo** | Detectar a janela em foco (e-mail, chat, IDE) e ajustar pontuação/capitalização e remoção de fillers. |
| **Desfazer a última inserção** | Guardar o tamanho do último texto injetado e enviar N × Backspace (ou `Ctrl+Z`) por atalho; hoje o histórico e "Copy last" ajudam a recuperar. |

### b. Estratégia de latência

**Tempo até o texto (time-to-text)** é a soma de cinco parcelas:

```
time-to-text = espera de endpoint + fila + inferência + pós-processamento + injeção
               (silence_to_end)     (queue) (RTF × áudio)   (TextCleaner)    (paste/type)
                 ~700 ms            0–50 ms   ~300–1500 ms     < 5 ms         ~20–80 ms
```

> Os números abaixo são **estimativas** para uma CPU de desktop comum com `small` INT8 (~4–8 threads); variam muito com o hardware, o tamanho da fala e o idioma. Meça na sua máquina: o log mostra `final (<ttt> ms ttt, rtf <x>)` a cada final, e `TranscriptEvent.time_to_text_ms` mede `emitted_at → texto pronto`.

| Alavanca | Efeito | Ordem de grandeza (estimada, CPU `small` int8) |
|---|---|---|
| **Modelo menor / distil** (`base`, `tiny`, `distil-large-v3` em GPU) | Menos computação por segundo de áudio | `small` RTF ~0,3–0,6; `base` ~0,15–0,3; `tiny` ~0,08–0,15 (menos acurácia) |
| **INT8** (`compute_type`) | ~2× mais rápido e ~½ da memória vs. FP32 em CPU | já é o padrão |
| **Beam 1 nos parciais** | Decodificação gulosa: prévia rápida | ~2–3× mais rápido que beam 5 |
| **`cpu_threads`** | Evita sub/sobre-assinatura de núcleos | `0` = automático; ajustar para núcleos físicos pode ganhar 10–30 % |
| **Push-to-talk com `flush`** | Ao soltar a tecla o final é emitido na hora, **pulando os 700 ms** de espera de silêncio | −700 ms |
| **Pular parciais velhos** | Não gasta inferência em prévias obsoletas | evita acúmulo de fila (centenas de ms por parcial) |
| **Warmup** | Elimina o custo da 1ª chamada | −1 a 2 s só na primeira fala |
| **Injeção por colar** | Um `Ctrl+V` em vez de N teclas | ~20–80 ms vs. possivelmente centenas de ms para frases longas |
| **`silence_to_end_ms` menor** (`ECOA_SILENCE_TO_END_MS=500`) | Fecha o final antes, ao custo de cortar pausas naturais | −200 ms, mais risco de dividir frases |
| **GPU (`--device cuda`)** | Inferência muito mais rápida | RTF tipicamente < 0,1 com `small`/`medium` em GPU recente |

Exemplo de leitura: uma frase de 4 s em CPU com `small` int8 ≈ 700 ms (endpoint) + ~1,2 s (inferência, beam 5) + ~50 ms (injeção) ≈ **~2 s** após terminar de falar; no push-to-talk, ≈ **~1,3 s**. Os parciais mostram texto *durante* a fala, então a sensação é bem melhor do que o número sugere.

### c. Tratamento de erros

#### Falha do microfone

| Mecanismo | Detalhe |
|---|---|
| **Watchdog** | Thread `AudioWatchdog`: se não houver callback por ~2 s com o stream ativo (ou se o PortAudio levantar erro), reporta e tenta reabrir. |
| **Backoff exponencial** | Atrasos de **0,5 → 1 → 2 → 4 → 8 s** (`AudioStreamer.BACKOFF_S`, 5 tentativas). |
| **Fallback para o dispositivo padrão** | A 1ª tentativa usa o microfone configurado; as seguintes caem para o input padrão do sistema (cobre USB desconectado ou índice alterado). Esgotadas as 5 tentativas, a escuta é encerrada com aviso. |
| **Toast + estado ERROR** | `Orchestrator._on_audio_error` emite `StatusEvent(ERROR, "Microphone problem", ...)` e um toast com a mensagem (ex.: "Microphone stopped responding. Trying to reconnect..."). |

#### Sobrecarga de CPU/GPU

| Mecanismo | Detalhe |
|---|---|
| **Monitoramento de RTF** | Cada resultado traz `rtf = inferência / duração do áudio`. RTF > 1 significa mais lento que tempo real. |
| **Desligar parciais** | Após **3** resultados lentos seguidos (`_slow_streak >= 3`), os parciais são desativados com toast ("System busy — live preview paused, final text unaffected"); voltam quando a máquina se recupera. |
| **CUDA → CPU** | Se a carga na GPU falhar (ou a inferência falhar em CUDA), o `Transcriber` recarrega em CPU/INT8 e avisa por status. |
| **Filas limitadas** | `audio_q` descarta o frame mais antigo; `segment_q` descarta **parciais, nunca finais**. A memória não cresce. |

#### Fala rápida ou muito longa

| Mecanismo | Detalhe |
|---|---|
| **Cortes forçados em 30 s** | Respeita a janela do Whisper; emite um final e continua com **1 s de overlap** para não perder palavras na emenda. |
| **Dedup de overlap no `TextCleaner`** | Remove o maior prefixo repetido entre o final anterior e o atual (mín. 2 palavras, até 12), evitando "palavra palavra" na junção. |
| **Colapso de n-gramas repetidos** | "eu eu eu" → "eu" (runs de ≥ 3 palavras iguais), "I think I think" → "I think" (frases n = 2..4 repetidas). |
| **Guardas anti-alucinação** | Descarta segmentos com `no_speech_prob > 0.6` e `avg_logprob < -1`; descarta razão de compressão alta (loops); e frases-fantasma conhecidas ("Obrigado.", "Thank you.", "Legendas pela comunidade…", "Subtitles by", "♪") quando o áudio tem RMS baixo. |
| **Limpeza** | Remove fillers pt/en ("é...", "ãh", "uh", "um", "hmm"), normaliza espaços/pontuação, capitaliza inícios de frase e garante pontuação final nos finais. |

---

## 7. Limitações conhecidas e roadmap

**Limitações**

- **Wayland (Linux):** o compositor bloqueia a captura global de teclas; o pynput só vê eventos de janelas XWayland. Use uma sessão X11 ou acione o app pela bandeja/overlay.
- **Clipboard:** no modo `paste` só o conteúdo **de texto** do clipboard é restaurado; imagens, arquivos ou formatos ricos copiados antes do ditado são perdidos.
- **macOS não testado:** o código prevê `Cmd+V` e `pbcopy/pbpaste`, mas não foi validado. É preciso conceder permissão de **Acessibilidade** (e de Monitoramento de Entrada) ao terminal/app para os atalhos globais e a injeção de teclas.
- **Idioma:** com detecção automática, o idioma é travado após o primeiro final com áudio suficiente; para alternar entre idiomas na mesma sessão, force `--language` ou reinicie.
- Apps com privilégios elevados (Windows, "Executar como administrador") podem ignorar teclas injetadas por um processo sem privilégios.

**Roadmap**

- Vocabulário customizado editável e comandos de voz ("nova linha", "apagar isso").
- Tom/estilo por aplicativo em foco.
- Desfazer a última inserção por atalho.
- Janela de histórico com busca (o `HistoryStore` já expõe `recent`, `search` e `export_json`).
- Suporte a atalhos globais em Wayland (via portal `GlobalShortcuts` ou integração com o compositor).
- Validação e empacotamento para macOS; instalador/executável para Windows.

**Publicação de releases (repositório público `ecoa-releases`)**

O código-fonte fica no repositório público `Vinizeira/ecoa` (GPL v3); os instaladores e as notas ficam no repositório público `Vinizeira/ecoa-releases`, que é de onde o instalador é baixado e de onde o atualizador do app lê a última versão. Duas formas de publicar lá:

- **Automática:** o workflow `release.yml` (ao enviar a tag `v*`) também cria a release no repositório público se existir o secret `ECOA_RELEASES_TOKEN` (token fine-grained com **Contents: read/write** apenas em `Vinizeira/ecoa-releases`). Sem o secret, esse passo é ignorado.
- **Manual:** com o `gh` logado, rode `packaging\publish_public_release.ps1 -Tag v0.1.5`. Ele baixa o instalador da release privada, confere o sha256 e cria a release pública.
