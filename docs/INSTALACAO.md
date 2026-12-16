# Instalação do Ecoa (Windows)

O Ecoa é distribuído como um instalador comum do Windows: **`Ecoa-Setup-x.y.z.exe`**.
Baixe-o na página de [Releases](https://github.com/Vinizeira/ecoa-releases/releases/latest) e dê dois cliques.
Não precisa de Python, de conta de administrador nem de internet para instalar (a internet só é usada
para baixar o modelo de voz no primeiro uso e, se você quiser, a aceleração NVIDIA).

## Aviso do SmartScreen ("O Windows protegeu o computador")

O instalador ainda **não é assinado digitalmente** (certificados de assinatura são pagos), então o
Windows SmartScreen mostra um aviso azul na primeira execução. Isso é esperado para programas novos
e pequenos; não significa que o arquivo seja perigoso. Para continuar:

1. Na janela azul, clique em **Mais informações**.
2. Clique em **Executar assim mesmo**.

Se preferir conferir antes, o código-fonte completo está no repositório e o instalador é gerado pelo
GitHub Actions a partir dele (workflow `Release`).

## Passo a passo do assistente

O assistente abre em português se o Windows estiver em português; caso contrário, em inglês.

1. **Bem-vindo** – apresentação do Ecoa. Clique em **Avançar**.
2. **Licença** – licença GNU GPL v3 (software livre). Marque **Aceito o acordo** e clique em **Avançar**.
3. **Pasta de destino** – por padrão `C:\Users\<você>\AppData\Local\Programs\Ecoa`. A instalação é
   **por usuário e não pede senha de administrador**. (Se você abrir o instalador como administrador,
   uma janela pergunta se quer instalar só para você ou para todos os usuários.)
4. **Pasta do Menu Iniciar** – nome da pasta dos atalhos (padrão: *Ecoa*).
5. **Tarefas adicionais**
   - *Criar um ícone na área de trabalho* — desmarcado.
   - *Iniciar o Ecoa com o Windows* — desmarcado. Quando marcado, o Ecoa inicia na bandeja (`--background`), sem janela e sem carregar o modelo.
   - *Baixar aceleração para placas NVIDIA (opcional, ~1,2 GB)* — aparece **somente** se o instalador
     detectar uma placa NVIDIA; desmarcado. Veja a seção abaixo.
6. **Pronto para instalar** – resumo das escolhas. Clique em **Instalar**.
7. **Instalando** – barra de progresso. Se você marcou a aceleração NVIDIA, uma janela do Ecoa mostra o
   download das bibliotecas ao final.
8. **Concluindo** – deixe marcado **Executar o Ecoa** e clique em **Concluir**.

O Ecoa aparece no **Menu Iniciar** (pasta *Ecoa*) e em *Configurações → Aplicativos*. Se o Ecoa
estiver aberto durante uma atualização ou desinstalação, o instalador pede para fechá-lo.

Só pode haver uma janela do Ecoa aberta: abrir o programa de novo apenas traz a janela existente
para a frente.

### Primeiro uso

Na primeira execução o Ecoa baixa o modelo de voz (`small`, ~500 MB) e o guarda no cache local; nas
vezes seguintes tudo funciona offline.

### Aceleração para placas NVIDIA (opcional)

Com uma placa NVIDIA o reconhecimento fica ~20× mais rápido. Para não inflar o instalador, as
bibliotecas CUDA (cuBLAS e cuDNN, ~1,2 GB) são baixadas **sob demanda** do PyPI (pacotes oficiais
`nvidia-cublas-cu12` e `nvidia-cudnn-cu12`, com verificação SHA-256) para
`%LOCALAPPDATA%\Ecoa\cuda`. Você pode:

- marcar a tarefa no instalador, ou
- rodar depois, a qualquer momento: `"%LOCALAPPDATA%\Programs\Ecoa\Ecoa.exe" --setup-gpu`
  (`--setup-gpu --dry-run` só consulta URLs e tamanhos, sem baixar).

Sem as bibliotecas, o Ecoa usa o processador (CPU) normalmente e, ao detectar uma placa NVIDIA, mostra
uma única vez a dica "Placa NVIDIA detectada".

## Desinstalar

*Configurações → Aplicativos → Ecoa → Desinstalar* (ou *Menu Iniciar → Ecoa → Desinstalar o Ecoa*).
O desinstalador pergunta se você quer **apagar também seus dados** — histórico, configurações e logs em
`%USERPROFILE%\.ecoa` e os modelos de voz baixados. A resposta padrão é **Não**, para que uma
reinstalação encontre tudo como estava. A aceleração NVIDIA baixada é sempre removida.

## Instalação silenciosa

```powershell
.\Ecoa-Setup-0.1.5.exe /VERYSILENT /SUPPRESSMSGBOXES /CURRENTUSER /DIR="C:\Apps\Ecoa" /TASKS="desktopicon,startup"
& "C:\Apps\Ecoa\unins000.exe" /VERYSILENT        # desinstala (mantém os dados do usuário)
```

## Gerar o instalador localmente

Requisitos: Windows 10/11 x64, Python 3.12 e as dependências do projeto.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

O `build.ps1` executa, em ordem:

1. `packaging\make_icons.py` – gera `ecoa.ico` e as imagens do assistente a partir de `design\brand`;
2. PyInstaller com `packaging\ecoa.spec` – pasta `dist\Ecoa\` (sem as bibliotecas CUDA);
3. Inno Setup (`ISCC.exe`) com `packaging\ecoa.iss` – `dist\installer\Ecoa-Setup-0.1.5.exe`.

Se o Inno Setup 6 não estiver instalado, o script o instala via
`winget install --id JRSoftware.InnoSetup`. No fim ele imprime o caminho e o tamanho do instalador
(~85 MB).

Para publicar uma versão: atualize `AppVersion` em `packaging/ecoa.iss` e `VERSION` em
`packaging/ecoa.spec`, crie a tag (`git tag v0.1.5 && git push origin v0.1.5`) e o workflow
`.github/workflows/release.yml` anexa o instalador à Release.
