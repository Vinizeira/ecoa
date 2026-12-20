# 🎙️ Ecoa

<p align="left"><a href="README.md">🇺🇸 English</a> | <b>🇧🇷 Português</b></p>

> Ditado por voz em tempo real e privado para Windows: segure um atalho ou deixe ouvindo, e veja a transcrição ou digite-a direto no aplicativo em uso.

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12-blue?style=for-the-badge" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/PyQt6-GUI-41CD52?style=for-the-badge" alt="PyQt6" />
  <img src="https://img.shields.io/badge/faster--whisper-CTranslate2-orange?style=for-the-badge" alt="faster-whisper" />
  <img src="https://img.shields.io/badge/sherpa--onnx-Modelos-5C6BC0?style=for-the-badge" alt="sherpa-onnx" />
  <img src="https://img.shields.io/badge/Windows-10%2F11-0078D6?style=for-the-badge" alt="Windows" />
  <img src="https://img.shields.io/badge/Vers%C3%A3o-0.1.12-8A2BE2?style=for-the-badge" alt="Versão 0.1.12" />
  <img src="https://img.shields.io/badge/Licen%C3%A7a-GPL%20v3-blue?style=for-the-badge" alt="Licença: GPL v3" />
  <img src="https://img.shields.io/badge/Status-Em%20desenvolvimento-yellow?style=for-the-badge" alt="Status: em desenvolvimento" />
</p>

<p align="center">
  <img src="docs/images/pt-br/readme-hero.png" alt="Ecoa, ditado por voz para Windows" width="100%">
</p>

---

## 🎬 Demonstração

https://github.com/user-attachments/assets/542594f9-ec1d-4e0c-a46b-dcc03bc32240

<p align="center"><sub>Tour de 2 minutos (em inglês): o app real transcrevendo numa GPU local, os modos overlay e digitação, a janela acoplada e a privacidade. Não aparece o player? <a href="https://raw.githubusercontent.com/Vinizeira/ecoa/develop/docs/media/ecoa-launch.mp4">Baixe o MP4</a>.</sub></p>

---

## 📌 Sobre o projeto

O Ecoa é um app desktop de ditado por voz feito primeiro para Windows, com Python e PyQt6. Ele captura áudio mono a 16 kHz, segmenta a fala localmente e transcreve com modelos faster-whisper/CTranslate2 ou sherpa-onnx.

Todo o áudio e os ditados ficam no PC. Histórico e configurações são salvos localmente, e a limpeza opcional com IA envia só o texto final para o Claude, e apenas quando você ativa.

<p align="center">
  <img src="docs/images/pt-br/readme-how-it-works.png" alt="Como o Ecoa captura, transcreve e insere o ditado" width="100%">
</p>

---

## 🚀 Funcionalidades

<p align="center">
  <img src="docs/images/pt-br/readme-modes.png" alt="Modos overlay e digitação do Ecoa" width="100%">
</p>

- 🪟 **Modos overlay e digitação:** mostre a transcrição ao vivo no Ecoa ou insira o texto final no aplicativo que está com o foco do teclado.
- 🧲 **Funciona pela bandeja:** inicie escondido com `--background`; a bandeja mantém o Ecoa rodando sem carregar o modelo de voz até ele ser necessário.
- ⌨️ **Aperte para falar:** segure `Ctrl + Alt + Espaço`, fale e solte para inserir o texto no aplicativo em uso.
- 🎛️ **Atalhos globais:** comece/pare de ouvir, troque de modo e mostre/esconda o Ecoa de qualquer aplicativo. Padrões e conflitos são tratados nas Configurações.
- 🎤 **Controle do microfone:** escolha o dispositivo de entrada, teste o nível e, se quiser, pare de ouvir depois de um tempo em silêncio.
- 🧠 **Escolha do modelo de voz:** escolha no catálogo embutido, com modelos Whisper, Parakeet, Nemotron e SenseVoice.
- 🗣️ **Vocabulário e vícios de linguagem:** adicione palavras ou correções, remova vícios comuns ("é…", "tipo…") e, se quiser, use o título da janela ativa como dica para a transcrição.
- **Correções de frases:** ative a detecção por repetição nas configurações de Palavras; repita naturalmente a frase corrigida e o Ecoa substitui uma correspondência de alta confiança no histórico, com opção para desfazer. Repetições ambíguas ficam separadas, e o modo digitação mantém as duas falas.
- **Perfis de escrita e modelos pessoais:** escolha um perfil e gerencie modelos reutilizáveis, inclusive com várias linhas, localmente nas Configurações.
- **Notas de reunião:** peça um resumo após confirmar o envio do texto ou exporte a transcrição para TXT/Markdown ou legenda SRT local, com horários e falantes.
- **Revisão e desempenho:** transcrições com baixa confiança ficam marcadas para revisão; o tempo local de inferência e o fator de tempo real aparecem em cada resultado.
- **Posição da pílula:** altere a posição pelos menus rápidos e de contexto; a escolha fica indicada e salva imediatamente.
- ✨ **Transcrição ao vivo:** WebRTC VAD (ou um detector de energia como alternativa) segmenta a fala e mostra prévias parciais antes do texto final.
- 🧹 **Limpeza opcional com IA:** com o recurso ativado, só o texto final vai para a API do Claude, da Anthropic; o áudio nunca é enviado.
- 🗂️ **Histórico local:** pesquise e copie transcrições salvas num banco SQLite local.
- 🦇 **Interface caprichada:** visões Foco e Acoplada, status ao vivo, cards de histórico, Configurações, ações na bandeja, avisos e o Eco, um morceguinho mascote.
- ⚡ **Aceleração NVIDIA opcional:** baixa só as DLLs cuBLAS/cuDNN necessárias, cerca de 570 MB, em vez de embutir o runtime CUDA inteiro.

### Possíveis melhorias futuras

- 🐧 Suporte a Linux e macOS.
- 🪟 Perfis de ditado por aplicativo.
- 🔏 Instaladores e atualizações assinados.

---

## 📸 Telas

<p align="center">
  <img src="docs/images/pt-br/readme-screens.png" alt="Telas do Ecoa no desktop" width="100%">
</p>

---

## 🦇 Conheça o Eco

<p align="center">
  <img src="docs/images/pt-br/readme-mascot.png" alt="Eco, o morcego mascote do Ecoa, nos estados parado, ouvindo, falando, processando, sucesso, erro e dormindo" width="100%">
</p>

---

## 🏗️ Arquitetura

```text
Microfone
   │ callback do PortAudio
   ▼
AudioStreamer ── frames limitados ──▶ Segmenter ──▶ Thread de inferência
   16 kHz mono                          WebRTC VAD        │
                                        ou alternativa    ▼
                                                    Transcriber
                                                        │
                                        ┌───────────────┼───────────────┐
                                        ▼               ▼               ▼
                                   TextCleaner      TextTyper       Histórico
                                   final/parcial    texto final     SQLite local
                                        │
                                        ▼
                              QtBridge ──▶ Thread da interface PyQt6

Listener global pynput ──▶ HotkeyManager ──▶ Orchestrator / QtBridge
```

O callback do PortAudio, o segmentador, a inferência, a digitação e o listener do pynput rodam em threads de trabalho. A comunicação entre threads usa filas limitadas ou sinais Qt; os widgets só são tocados na thread da interface Qt.

---

## ⌨️ Atalhos

| Ação | Padrão |
|---|---|
| Aperte para falar | `Ctrl + Alt + Espaço` |
| Começar / parar de ouvir | `Ctrl + Alt + L` |
| Alternar Overlay / Digitação | `Ctrl + Alt + M` |
| Mostrar / esconder o Ecoa | `Ctrl + Alt + E` |

Todos os atalhos podem ser editados em **Configurações → Atalhos** e passam a valer na hora, com o Ecoa aberto.

---

## 🧠 Modelos de voz

| Modelo | Backend | Uso típico |
|---|---|---|
| Whisper Small | faster-whisper | Padrão equilibrado para português, inglês e espanhol |
| Whisper Large v3 Turbo | faster-whisper | Melhor qualidade do Whisper; o modelo grande mais rápido |
| Whisper Tiny | faster-whisper | Pequeno e rápido; menos preciso |
| Parakeet TDT v3 | sherpa-onnx | Idiomas europeus, incluindo português, inglês e espanhol |
| Parakeet Unified EN | sherpa-onnx | Inglês com pontuação |
| Nemotron 3.5 ASR | sherpa-onnx | Fala multilíngue em streaming |
| SenseVoice Small | sherpa-onnx | Chinês, cantonês, japonês, coreano e inglês, rápido |

Os modelos são baixados para a pasta de dados local do Ecoa e verificados antes do uso. Ao trocar de modelo, o atual continua ativo até o novo estar pronto; trocar de idioma não recarrega o modelo.

---

## 📦 Estrutura do projeto

```text
ecoa/
├── ecoa/
│   ├── application/        # Casos de uso, portas, contratos e configurações tipadas
│   ├── domain/             # Regras puras de texto e vocabulário
│   ├── infrastructure/     # Áudio, modelos, persistência, entrada, atualizações, adaptadores do SO
│   ├── presentation/       # Overlay clássico
│   ├── runtime/            # Coordenador do pipeline e ciclo de vida das threads
│   ├── ui/                 # Interface Foco/Acoplada
│   └── main.py             # CLI e composition root do desktop
├── packaging/              # Arquivos do PyInstaller e do Inno Setup
├── docs/                   # Documentação de instalação e técnica
├── tests/                  # Testes de qualidade do ditado e de componentes
├── run.py                  # Ponto de entrada pelo código-fonte
├── CHANGELOG.md
└── README.md
```

---

## ⬇️ Instalação

### Instalador para Windows

Baixe o `Ecoa-Setup-x.y.z.exe` mais recente na página de [Releases](https://github.com/Vinizeira/ecoa/releases/latest) e execute. As cópias instaladas procuram atualizações nessa mesma página.

O instalador ainda não é assinado, então o Windows SmartScreen pode mostrar um aviso. O app é instalado por usuário e não precisa de administrador.

### Aceleração NVIDIA opcional

O Ecoa pode baixar as DLLs cuBLAS e cuDNN da NVIDIA só quando você pedir. São cerca de **570 MB** das DLLs necessárias; o instalador não embute o runtime CUDA completo e não é preciso instalar o CUDA no sistema.

Ative a tarefa opcional durante a instalação ou use o comando de configuração da GPU:

```powershell
"Ecoa.exe" --setup-gpu
"Ecoa.exe" --setup-gpu --dry-run
```

Sem esses arquivos, o Ecoa continua funcionando na CPU.

### Rodar pelo código-fonte

Requer Windows e Python 3.10–3.12.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run.py
```

Variações úteis:

```powershell
python run.py --language pt --mode typing
python run.py --model small --device cuda --compute-type float16
python run.py --background
python run.py --list-devices
python run.py --save-config
```

O primeiro download de modelo pode precisar de internet. Depois disso, os modelos instalados e o ditado funcionam sem enviar áudio para fora do PC.

---

## 🧪 Testes

Rode a suíte de qualidade do ditado:

```powershell
python -m pytest tests
```

A suíte também roda sem pytest:

```powershell
python tests\test_dictation_quality.py
```

Verifique a sintaxe do Python com:

```powershell
python -m compileall -q ecoa run.py tests
```

---

## 🔒 Privacidade

<p align="center">
  <img src="docs/images/pt-br/readme-privacy.png" alt="Privacidade local do Ecoa: o áudio fica no seu PC" width="100%">
</p>

O Ecoa transcreve e guarda os ditados localmente. O áudio do microfone nunca sai do PC durante a transcrição normal.

A limpeza opcional com IA vem desligada. Se você ativar, o Ecoa envia só o texto final para a API do Claude; áudio, credenciais e chaves de API não vão junto.

Verificação de atualização: quando o app instalado abre, ele pergunta ao `api.github.com` qual é a versão mais recente do Ecoa (sem conta, sem identificadores; dá para desligar em Configurações › Avançado) e só baixa um instalador quando você clica em "Baixar e instalar".

---

## 📚 Documentação

- [docs/INSTALACAO.md](docs/INSTALACAO.md) — instalação no Windows
- [docs/TECNICO.md](docs/TECNICO.md) — pipeline técnico e modelo de threads
- [docs/UI_DESIGN.md](docs/UI_DESIGN.md) — design da interface
- [CHANGELOG.md](CHANGELOG.md) — notas das versões (em inglês)

---

## 📄 Licença

O Ecoa é software livre, sob a [GNU General Public License v3.0](LICENSE). Você pode usar, estudar, compartilhar e modificar; cópias distribuídas e versões modificadas precisam continuar sob a GPL v3 e incluir o código-fonte.

A interface do Ecoa é feita com [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) (GPL v3). Os modelos de voz são baixados sob demanda e mantêm as próprias licenças (MIT, CC-BY-4.0, NVIDIA Open Model License e outras), mostradas nas Configurações ao lado de cada modelo. As DLLs opcionais da NVIDIA são baixadas dos pacotes da própria NVIDIA, sob a licença dela.

---

## 👨‍💻 Autor

Desenvolvido por **Vinizeira** — [GitHub](https://github.com/Vinizeira)
