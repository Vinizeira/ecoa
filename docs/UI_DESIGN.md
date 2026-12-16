# Ecoa: design system e UI premium

Este documento descreve a camada visual premium do Ecoa (`ecoa/ui/`): a identidade visual, os componentes e as decisões de UX por trás de cada um. A interface usa glassmorphism em modo escuro com um acento neon. O ciano `#22D3EE` é o padrão e o roxo `#A855F7` é a alternativa. A ideia é parecer nativa no Windows 11 e no macOS sem perder uma personalidade própria.

> Status: o código compila (`py_compile`) e os autotestes em Python puro passam (tokens do QSS, contraste WCAG, mapeamento dBFS e suavização). **A GUI não foi executada**, porque o PyQt6 não está instalado nesta máquina. Na primeira execução real, rode `py -m ecoa.ui.app_window` e confira o resultado visualmente.

---

## 1. Arquitetura

| Arquivo | Papel |
|---|---|
| `ui/theme.py` | Tokens (cores, tipografia, espaçamento, raios, movimento), paletas dark/light/custom, cálculo de contraste WCAG e motor de template QSS (`{{token}}`). Python puro. |
| `ui/styles.qss` | Identidade visual completa em formato de template: botões, sliders, combos, scrollbars, tooltips, menus, diálogo, chips. |
| `ui/icons.py` | Ícones SVG inline (24×24, traço de 2 px). As mesmas SVGs ficam em `ui/assets/icons/`. |
| `ui/ui_components.py` | Widgets desenhados com QPainter: `WaveformVisualizer`, `TranscriptionLabel`, `StatusDot`, `IconButton`, `GlassPanel`, `Toast`, além de `enable_native_backdrop`. |
| `ui/windows.py` | `FocusPill` (modo Foco), `DockedWindow` (modo Completo) e `SettingsDialog`. |
| `ui/app_window.py` | `PremiumUI`, a fachada compatível com `OverlayGUI`. Inclui a demo (`py -m ecoa.ui.app_window`). |

**Por que um template?** O QSS não tem variáveis. Por isso o `styles.qss` usa `{{accent}}`, `{{r_md}}` e similares, e `theme.render_qss()` faz a substituição a partir do tema ativo. Os widgets desenhados à mão (onda, ponto de status, vidro) leem as mesmas cores de `current_theme()` e se inscrevem para receber mudanças de tema. Assim, uma troca de tema repinta tudo de forma coerente.

**Integração (para o coordenador).** Em `main.py`, troque `OverlayGUI(cfg.ui)` por `PremiumUI(cfg.ui)`. Os sinais e slots são os mesmos. Para aproveitar os extras:

```python
gui.requestClear.connect(...)              # já existia no contrato
gui.requestSettings.connect(on_settings)   # dict: model_size, language (None = auto), opacity, theme, accent
```

`QSettings("Ecoa", "PremiumUI")` guarda a vista (`view`), a posição do pill (`focus/pos`), o lado e a largura da janela ancorada (`dock/side`, `dock/width`) e as configurações (`settings/*`).

---

## 2. Paleta e contraste

As superfícies de vidro são translúcidas. O contraste é calculado sobre a **superfície efetiva** (a cor opaca equivalente ao vidro): `#141821` no escuro e `#FAFBFD` no claro. Para atender WCAG AA, texto normal precisa de ≥ 4.5:1, e texto grande ou elementos de UI precisam de ≥ 3:1.

### Escuro (padrão)

| Token | Cor | Contraste sobre `#141821` | Uso |
|---|---|---|---|
| `text` | `#F1F5F9` | 16.21:1 | Texto confirmado (finals), títulos |
| `text_secondary` | `#A8B1C2` | 8.23:1 | Legendas, ícones em repouso |
| `text_muted` | `#848FA3` | 5.45:1 | **Texto provisório** (partial), placeholders |
| `text_disabled` | `#586173` | 2.85:1 | Controles desabilitados (a WCAG isenta) |
| `accent` | `#22D3EE` | 9.83:1 | Ciano neon: onda, sliders, foco, destaque do "settle" |
| `accent_2` | `#6C8EF3` | 5.75:1 | Parceiro de gradiente (ciano → índigo) |
| `on_accent` | `#04141A` | 10.37:1 sobre o acento | Ícone ou texto sobre botão preenchido |
| `success` | `#34D399` | 9.24:1 | Ouvindo |
| `warning` | `#FBBF24` | 10.64:1 | Processando / carregando |
| `danger` | `#F87171` | 6.42:1 | Erro |
| `idle` | `#94A3B8` | 6.93:1 | Pausado |

### Claro

| Token | Cor | Contraste sobre `#FAFBFD` |
|---|---|---|
| `text` | `#0F172A` | 17.24:1 |
| `text_secondary` | `#475569` | 7.32:1 |
| `text_muted` | `#5F6D82` | 5.08:1 |
| `accent` (preenchimentos) | `#22D3EE` | 1.75:1. Só serve como **preenchimento**, nunca como texto |
| `accent_text` | `#147F8F` | 4.55:1. Gerado automaticamente por `ensure_contrast()` |
| `success` / `warning` / `danger` / `idle` | `#047857` / `#B45309` / `#DC2626` / `#64748B` | 5.30 / 4.85 / 4.66 / 4.60 |

### Custom

O tema custom usa a base escura com um acento escolhido no seletor (com swatches prontos: ciano, roxo, esmeralda, âmbar, rosa). Duas regras protegem o contraste com qualquer cor escolhida:

- `accent_text` é escurecido ou clareado até atingir 4.5:1. Com o roxo `#A855F7`, por exemplo, vira `#AC5EF7` (4.82:1).
- `on_accent` escolhe preto ou branco, o que contrastar mais.

O autoteste `py -m ecoa.ui.theme` verifica cinco variações de tema e falha se algum par de texto ficar abaixo de 4.5:1.

**Opacidade:** o slider (40–100 %) escala o alfa do vidro com a fórmula `alfa × (0.35 + 0.65 × opacidade)`. Mesmo no mínimo resta cerca de 61 % do alfa original, então o texto nunca perde o fundo.

---

## 3. Tipografia, espaçamento, raios e elevação

**Fonte:** Segoe UI (Windows), configurável por `UIConfig.font_family`. No macOS recomenda-se SF Pro.

| Escala | px | Uso |
|---|---|---|
| `caption` | 11 | Chips, cabeçalhos de seção (bold, tracking +1 px) |
| `small` | 12 | Legendas, descrições, tooltips |
| `body` | 14 | Texto padrão, frase do pill |
| `body_lg` | 16 | Histórico de transcrição (entrelinha de 140 %), valores |
| `title` | 18 | Títulos de janela e diálogo |
| `display` | 22 | Reservado para destaques |

**Grid de 8 pt:** os espaçamentos são 4 / 8 / 12 / 16 / 24 / 32 px. Botões de ícone medem 32 px (ou 36 px no primário do header). A altura do pill é 48 px. Os parágrafos do histórico ficam separados por 12 px.

**Raios:** 6 / 8 / 12 / 16 / 20 / 24 px. As janelas usam 20, o pill usa 24 (cápsula completa), inputs e botões usam 12, itens de menu usam 8, swatches são círculos de 24 px e chips usam 11 px.

**Elevação:** o QSS não tem `box-shadow`. Usamos duas estratégias:

1. **Sombra pintada** (`GlassPanel`, com anéis concêntricos de alfa decrescente) nas janelas que animam a 60 fps (pill e janela ancorada). Um `QGraphicsDropShadowEffect` re-borraria a janela inteira a cada quadro.
2. **`QGraphicsDropShadowEffect`** em superfícies estáticas: o diálogo de configurações (blur 40, deslocamento y = 12) e o brilho de hover dos `IconButton`. Nos botões o efeito só fica ligado durante o hover.

**Vidro:** o vidro é simulado em camadas. São elas: gradiente translúcido de cima para baixo, uma "aurora" (brilho radial suave do acento no canto superior esquerdo, que dá a personalidade da marca), um reflexo branco no terço superior e uma borda interna de 1 px, mais clara no topo. Não há textura de ruído.

**Blur real (Windows)** é feito por `enable_native_backdrop()` como melhor esforço. Qualquer falha é silenciosa e o vidro simulado continua.

| Sistema | Técnica | Observação |
|---|---|---|
| Windows 11 22H2+ (build ≥ 22621) | `DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE=38, DWMSBT_TRANSIENTWINDOW)` após `DwmExtendFrameIntoClientArea(-1)`, mais cantos arredondados (attr 33) e modo escuro (attr 20) | Janelas translúcidas do Qt são *layered*. Algumas builds aceitam a chamada mas não desenham o fundo, por isso o vidro mantém alfa suficiente para ficar legível nos dois casos |
| Windows 10 1803+ / 11 21H2 | `SetWindowCompositionAttribute` com `ACCENT_ENABLE_ACRYLICBLURBEHIND` (API não documentada) | Funciona em janelas sem moldura; no Windows 10 pode travar ao arrastar |
| macOS / Linux | Não implementado (exigiria NSVisualEffectView via PyObjC ou hints do KWin) | Vidro simulado |

O blur cobre o retângulo inteiro da janela. Por isso ele só é tentado na **janela ancorada**. Quando o blur está ativo, a janela perde a margem de sombra pintada e o raio cai para 8 px, igual aos cantos do DWM. O pill, que tem formato de cápsula, sempre usa vidro simulado. Para desligar o blur, use `ECOA_BACKDROP=0` ou `QSettings ui/native_backdrop=false`.

---

## 4. Movimento

| Token | ms | Curva | Onde |
|---|---|---|---|
| `instant` | 90 | OutQuad | Botão pressionado (escala de 94 %) |
| `fast` | 160 | OutCubic | Hover (cor do ícone, fundo, brilho), fade-out de janela |
| `base` | 240 | OutCubic | Slide-up e fade-in de um novo final, fade-in de janela, toast, cor do StatusDot |
| `slow` | 400 | OutCubic | Decaimento da onda até ficar plana, rolagem automática até o fim |
| `settle` | 900 | InOutSine | Destaque do acento voltando para o texto normal, mais o ✓ |
| `breath` | 2600 | seno | Onda "respirando" quando pausado |

Os timers de animação (16 ms, ou seja, 60 fps) só rodam enquanto o widget está **visível e animando**. Se a janela está oculta ou o widget está parado, o custo é zero.

---

## 5. Inventário de componentes

- **WaveformVisualizer:** 40 barras arredondadas, espelhadas em torno da linha central, com gradiente horizontal `accent → accent_2 → accent` e um brilho barato (o próprio traçado, largo e com 16 % de opacidade). A entrada é o RMS do microfone, mapeado para 0..1 via dBFS: −60 dB vira 0 e −10 dB vira 1, de modo que a fala (0.02–0.2 RMS) cai entre 0.52 e 0.92. O envelope tem ataque de 25 ms e release de 180 ms. Leituras com mais de 150 ms contam como silêncio. Cada barra tem um perfil gaussiano centralizado e uma oscilação senoidal com fase própria, o que parece um espectro sem precisar de FFT. Há três modos: `active`, `paused` (respiração) e `error` (vermelho e plano).
- **TranscriptionLabel:** três `QTextDocument`s empilhados (antigos, o mais recente e o provisório), com um parágrafo por enunciado. Tem um modo de linha única (pill) que corta o texto **à esquerda**, para que as palavras mais novas fiquem visíveis.
- **StatusDot:** um ponto de 8 px com halo radial. Ouvindo mostra um anel de radar de 1,6 s (0,9 s enquanto você fala). Processando "respira" a cada 0,9 s. Pausado fica cinza e estático. Erro fica vermelho com halo maior. As trocas de cor fazem cross-fade em 240 ms.
- **IconButton:** usa SVG inline via `QSvgRenderer`, com cache por cor, tamanho e DPR. As variantes são `ghost` e `primary` (gradiente do acento). Tem estados de hover, pressed, disabled e checked. Por ser um triângulo, o ícone de play é deslocado 1 px para a direita (correção óptica).
- **GlassPanel:** vidro simulado com sombra pintada opcional (ver seção 3).
- **Toast:** banner pintado dentro da janela (desliza 8 px e faz fade). Os níveis info, success, warn e error usam cores diferentes, e um clique dispensa o toast. Com a UI oculta, warn e error viram balões da bandeja.
- **FocusPill:** 440 × 48 px, sempre no topo, e **nunca recebe foco** (`WindowDoesNotAcceptFocus` + `WA_ShowWithoutActivating`). Pode ser arrastado por qualquer área vazia, e um duplo clique abre a vista completa. A posição é persistida e reposicionada caso o monitor tenha sido desconectado.
- **DockedWindow:** ocupa a altura útil da tela, ancorada à direita ou à esquerda. A largura vai de 320 a 720 px, redimensionável pela borda interna. A rolagem é animada (220 ms) e acompanha o fim do texto, a menos que o usuário tenha rolado para cima para ler. Abaixo de 380 px de largura ela esconde a legenda de estado, o botão de copiar e o chip de idioma. `Ctrl+,` abre as configurações.
- **SettingsDialog:** diálogo modal de vidro. Tem slider de opacidade com **prévia ao vivo**, tema Escuro, Claro ou Custom (este com swatches e o seletor de cor do Qt) e um slider de modelo **Desempenho ↔ Precisão** (tiny, base, small, medium, large-v3), com velocidade, download e RAM de cada passo. Tem também combo de idioma (auto, pt, en, es) e botões Salvar e Cancelar. `Esc` e Cancelar desfazem a prévia.
- **Bandeja:** ícone de microfone na cor do estado sobre um disco escuro. O menu tem ouvir ou pausar, modo, vista Foco ou Completa, lado da ancoragem, mostrar ou ocultar, copiar, limpar, configurações e sair. O mesmo menu aparece com o botão direito nas duas janelas.

---

## 6. Engenharia reversa de UX

### 6.1 O que acontece quando o usuário para de falar?

O objetivo é que o fim da fala pareça um **pouso suave**, sem nenhum corte brusco:

1. **Onda (0–400 ms):** as leituras do microfone voltam ao nível de ruído. Como o release é lento (180 ms), as barras deslizam até virar pontos em cerca de 400 ms, sem tremular. Depois disso o timer para.
2. **Status:** enquanto o usuário fala, o anel do ponto é rápido (0,9 s). Quando o enunciado fecha e vai para inferência, o ponto faz cross-fade para **âmbar** e começa a "respirar" (Transcrevendo…). Quando o final chega, volta ao **verde** com o anel lento de 1,6 s (Ouvindo).
3. **Texto (o "settle"):** o parcial (cinza, itálico, sublinhado pontilhado) é substituído pelo final. A frase sobe 8 px e aparece em 240 ms, já na cor do **acento**, com peso médio e um marca-texto suave. Ao lado dela surge um **✓** verde discreto. Nos 900 ms seguintes a cor, o peso e o marca-texto voltam ao texto normal, e o ✓ some. No pill, quando o final é a mesma frase do parcial, ela não desliza: só "assenta" no lugar.

O resultado comunica que o app ouviu e confirmou o texto, sem o usuário ter de ler um aviso.

### 6.2 Como distinguir texto confirmado de texto provisório?

São quatro canais redundantes, para que nenhum dependa só de cor (acessibilidade):

| Canal | Provisório (partial) | Confirmado (final) |
|---|---|---|
| Cor | `text_muted` (5.45:1, ainda legível) | `text` (16:1) |
| Estilo | *Itálico*, que sugere algo "em movimento" | Regular |
| Decoração | Sublinhado **pontilhado**, como um rascunho | Nenhuma |
| Animação | **Shimmer**: uma faixa de luz varre os glifos a cada 2,2 s (composição `SourceAtop`, só sobre o texto) | Estático, depois do "settle" com acento e ✓ |

O parcial é sempre substituído no lugar, sem animação de entrada, para não "pular" a cada atualização. Só o final ganha movimento. Isso cria uma hierarquia clara: o que se mexe ainda pode mudar, e o que assentou é definitivo.

### 6.3 Como apps no estilo Wispr Flow / Blabbly mantêm o usuário engajado visualmente

Esta é uma análise conceitual de padrões de UX observáveis nessa categoria de produto. Não faz nenhuma afirmação sobre o código-fonte desses apps.

- **Biofeedback imediato:** uma visualização de áudio que reage em menos de 50 ms à voz prova que o app está ouvindo e cria uma sensação de "conversa". O Ecoa usa ataque de 25 ms e escala em dB, para que até uma fala baixa se mova.
- **Presença mínima e sem interrupção:** um pill pequeno, sempre visível e que nunca rouba o foco. O usuário continua no app em que está trabalhando, e a ferramenta parece parte do sistema.
- **Ritmo e confirmação:** microanimações curtas a cada frase concluída (o "settle" com ✓) funcionam como recompensa e mostram que o trabalho foi feito, mantendo o fluxo.
- **Estados honestos:** cor e movimento distintos para ouvir, processar, pausar e erro. O usuário nunca fica em dúvida se precisa esperar ou repetir.
- **Vivo mesmo em repouso:** a "respiração" lenta quando pausado sinaliza que o app está pronto, sem chamar atenção.
- **Personalidade contida:** um acento vibrante sobre uma base neutra (vidro escuro) cria identidade sem cansar a vista em uso prolongado, e a "aurora" dá assinatura à marca.
- **Fricção zero de controle:** atalhos globais, clique duplo para expandir e um menu único (bandeja e botão direito) para tudo, sem forçar o usuário a abrir janelas.

---

## 7. Verificação feita

- `py -m py_compile` em todos os arquivos `ecoa/ui/*.py`: OK.
- `py -m ecoa.ui.theme`: renderiza o QSS para cinco temas sem nenhum token restante, com as chaves balanceadas e todos os pares de texto ≥ 4.5:1.
- `py -m ecoa.ui.ui_components`: valida o mapeamento dBFS e o envelope (barra cheia abaixo de 15 % em 400 ms, acima de 90 % em 64 ms).
- `py -m ecoa.ui.icons`: as 10 SVGs são XML válido.
- **Não verificado:** a renderização real com Qt, o blur nativo do Windows e o comportamento de foco. O PyQt6 não está instalado aqui.


## Mascote, estado vazio e bandeja (v2)

- **Mascote** (`ecoa/ui/mascot.py`): `MascotView` mostra `ecoa-bat-<estado>.svg` (nítido em qualquer tamanho). Mapeamento: carregando→processing, pronto→idle (sleeping após 60 s), ouvindo→listening, falando→speaking, transcrevendo→processing, erro→error; após um final, `success` por 1,2 s. Balanço suave (2,5 px, 3 s) e cross-fade com escala entre estados; o timer (30 fps) só roda com a janela visível. Sem o arquivo, desenha um morcego placeholder com QPainter.
- **Estado vazio** (`ecoa/ui/empty_state.py`): mascote, título ("Pode falar, eu tô ouvindo." / "Pronto quando você estiver"), uma linha de ajuda, o atalho em `KeycapChip` e o botão primário "Começar a ouvir". Na pílula, versão compacta (só keycaps + 1-2 palavras).
- **Histórico em cards** (`ecoa/ui/history.py`): horário, chip de idioma, botão de copiar ao passar o mouse; texto selecionável; entrada com fade/slide.
- **Janela completa**: arraste pelo cabeçalho ou áreas vazias. Solta a até 24 px da borda esquerda/direita da tela, encaixa ali (altura total); senão fica flutuante onde foi solta. Redimensiona por todas as bordas/cantos; posição e tamanho são salvos (QSettings) e voltam para uma tela conectada se o monitor sumir. Menu: Flutuante / Ancorar à esquerda / à direita / cantos. Duplo clique no cabeçalho oculta.
- **Bandeja primeiro**: `--background` (`--minimized`) inicia só com o ícone da bandeja e sem carregar o modelo. Fechar/ocultar nunca encerra (aviso na primeira vez); "Sair do Ecoa" fica no menu da bandeja. Clique no ícone alterna a janela; duplo clique abre a visão completa. O modelo carrega ao mostrar a janela ou começar a ouvir e é liberado após 5/10/30 min de inatividade (configurável). Sem timers com a janela oculta.
- **Desfoque nativo do Windows** é opcional (Configurações → Desempenho, ou `ECOA_BACKDROP=1`): por padrão só o vidro simulado, que não deixa rastros ao mover a janela.
