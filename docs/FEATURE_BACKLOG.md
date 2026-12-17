# Ideias de funcionalidades para o Ecoa

## Objetivo

Fazer do Ecoa um assistente de voz local que ajuda a escrever e concluir tarefas, não apenas
um aplicativo que converte fala em texto. Priorizar recursos úteis no dia a dia, privacidade,
baixa latência e integração com o fluxo de trabalho no Windows.

## Contexto existente

- Faster-Whisper/CTranslate2 já é o modelo padrão; sherpa-onnx também está disponível.
- A transcrição pode aparecer no overlay enquanto a pessoa fala.
- O Modo reunião captura microfone e áudio do sistema, identifica falantes e mantém a conversa
  na Visão completa até Limpar.
- Há vocabulário personalizado, dica opcional baseada no título da janela e limpeza de texto por
  IA opcional. A limpeza envia somente o texto final, nunca áudio ou credenciais.

Não duplicar esses recursos. Evoluí-los mantendo o processamento local e os limites entre as
threads de áudio, inferência e interface descritos em `INTERFACES.md`.

## Backlog sugerido

### Correção prioritária: acessar a posição da pílula pelos menus

Hoje, os menus rápidos mostram a posição da Visão completa, mas a pessoa não encontra a posição
da pílula. Adicionar essa opção aos menus de três pontos, à setinha e ao menu de contexto aberto
com o botão direito sobre o Ecoa, tanto na pílula quanto na Visão completa.

**Critérios de aceite**
- Mostrar as posições disponíveis para a pílula (topo, baixo, esquerda e direita) e indicar a
  posição atual.
- Aplicar a escolha imediatamente e persistir a configuração, usando a mesma lógica das
  Configurações.
- Manter também a opção de posição da Visão completa; uma não deve substituir a outra.
- Garantir acesso equivalente pelos menus rápidos e pelo clique com o botão direito.

### Repetição de frase como correção da transcrição

Quando a pessoa repetir uma frase logo após vê-la transcrita, interpretar a repetição como uma
tentativa de corrigir o resultado anterior: substituir a transcrição errada pela nova, em vez de
manter duas cópias consecutivas. A detecção deve considerar o texto e o intervalo entre as falas,
sem presumir que toda repetição seja uma correção.

**Critérios de aceite**
- Reconhecer repetições exatas e pequenas variações de uma frase dentro de uma janela de tempo
  configurável ou claramente definida.
- Substituir somente o trecho anterior correspondente, preservando o restante da transcrição e
  mantendo uma ação para desfazer a substituição.
- Evitar substituir falas intencionais, como refrões, ênfases ou repetições separadas por um
  intervalo maior; quando houver dúvida, manter ambas ou pedir confirmação.
- No Modo reunião, não remover a fala de outra pessoa nem combinar falas de participantes
  diferentes como se fossem uma correção.
- Permitir desativar o comportamento e manter a transcrição local, sem enviar áudio ou texto para
  serviços externos para detectar a repetição.

### 1. Aprender o vocabulário com correções

Quando a pessoa corrigir uma palavra ou nome, oferecer salvar a correção no vocabulário pessoal.
Permitir revisar, editar e remover as sugestões antes de aplicá-las.

**Critérios de aceite**
- A sugestão não altera silenciosamente o texto nem o vocabulário.
- O vocabulário fica no armazenamento local e pode ser gerenciado nas configurações.
- Correções não enviam áudio nem texto para serviços externos.
- Cobrir palavras, nomes próprios, termos técnicos e correções que não devem afetar palavras
  maiores por engano.

### 2. Perfis de escrita por aplicativo

Permitir perfis como “código”, “e-mail”, “chat” e “documento”, com vocabulário e preferências
de estilo próprios. O perfil pode ser escolhido manualmente ou associado a um aplicativo com
consentimento explícito.

**Critérios de aceite**
- A pessoa pode criar, editar, escolher e desativar perfis.
- A troca de perfil não recarrega o modelo de voz.
- O comportamento padrão continua funcionando se não houver perfil associado.
- Não coletar nem transmitir o conteúdo das janelas; usar apenas os dados locais necessários.

### 3. Comandos de voz para editar texto

Adicionar uma forma explícita de alternar entre ditado e comandos, para ações como “apagar a
última frase”, “transformar em tópicos”, “novo parágrafo” e “corrigir o último trecho”.

**Critérios de aceite**
- Comandos não são confundidos com texto ditado; usar um modo ou atalho explícito.
- Ações de edição têm resultado previsível e podem ser desfeitas quando alterarem texto existente.
- No Modo reunião, comandos não são inseridos como fala de participantes.
- Testes cobrem comandos válidos, fala semelhante a um comando e falhas de execução.

### 4. Resumo de reunião com próximos passos

Ao terminar uma reunião, oferecer um resumo separado em decisões, tarefas, responsáveis e
perguntas em aberto, com referência ao horário e ao trecho que originou cada item.

**Critérios de aceite**
- A pessoa inicia a geração explicitamente e pode revisar antes de copiar ou exportar.
- Preservar os rótulos dos falantes e não inventar responsáveis quando forem desconhecidos.
- Se usar IA externa, seguir o consentimento existente e enviar apenas texto final; nunca áudio
  ou credenciais.
- Exibir claramente quando o recurso não estiver disponível e preservar a transcrição original.

### 5. Atalhos de texto e modelos pessoais

Permitir cadastrar frases ou modelos e inseri-los por um comando curto, por exemplo, “resposta de
orçamento”. Útil para respostas recorrentes, assinaturas e estruturas de documentos.

**Critérios de aceite**
- Modelos podem conter texto e quebras de linha e são editáveis/removíveis.
- A inserção exige uma ativação inequívoca para não substituir fala comum por engano.
- Modelos ficam locais e podem ser exportados/importados por escolha da pessoa.

### 6. Revisão de palavras incertas

Quando houver baixa confiança ou alternativas plausíveis, destacar o trecho e permitir escolher
uma alternativa ou corrigir a palavra sem reditar a frase inteira.

**Critérios de aceite**
- Não apresentar uma estimativa como certeza; permitir ignorar a sugestão.
- A revisão não bloqueia a chegada de novas transcrições.
- Qualquer correção aprovada pode, opcionalmente, alimentar a tarefa 1.

### 7. Diagnóstico rápido de áudio e desempenho

Criar um assistente de configuração que verifica microfone, áudio do sistema, modelo ativo,
aceleração disponível e latência observada, explicando recomendações em linguagem simples.

**Critérios de aceite**
- Verificações são locais e não enviam áudio.
- Diferenciar claramente GPU indisponível, fallback para CPU e modelo ainda carregando.
- Recomendações não alteram configurações sem confirmação.
- Mostrar a latência real medida, sem prometer velocidade que o computador não alcança.

### 8. Exportar uma sessão de reunião

Permitir exportar uma reunião selecionada como texto ou Markdown, incluindo transcrição,
participantes e horários; incluir decisões e tarefas somente se a pessoa as tiver gerado.

**Critérios de aceite**
- A pessoa escolhe o destino e confirma o conteúdo antes de salvar.
- Exportação é local e funciona sem conta ou serviço de nuvem.
- Limpar continua removendo a conversa da interface e do histórico local conforme a ação atual.

## Ordem recomendada

1. Aprender o vocabulário com correções.
2. Perfis de escrita por aplicativo.
3. Comandos de voz para editar texto.
4. Resumo de reunião e exportação.
5. Diagnóstico rápido, revisão de incerteza e modelos pessoais.

Implementar e revisar uma funcionalidade por vez, com testes focados e sem enfraquecer os
limites de privacidade ou de thread do Ecoa.

## Verificação da integração — 2026-12-17

- Menus de contexto, menus rápidos e menus da pílula mostram as posições da pílula e da Visão
  completa, mantêm as seleções independentes e salvam a posição escolhida imediatamente.
- A correção local de repetição fica desativada por padrão. Quando ativada, só substitui uma
  frase correspondente com uma pequena alteração clara, mantém o restante e permite desfazer;
  falas ambíguas, repetições exatas, participantes diferentes e saída no modo de digitação ficam
  separadas.
- Perfis e modelos pessoais são persistidos; modelos aceitam várias linhas. Resumo e exportação
  exigem confirmação, incluem horário e rótulo do falante, e só o resumo envia texto confirmado
  à Anthropic. O áudio permanece local.
- A revisão de confiança baixa é indicada sem alterar a transcrição; o cartão também mostra
  métricas locais de inferência e latência.

**Evidência:** `.venv\Scripts\python.exe -m pytest -q` — 170 passaram. A execução focada dos
testes de correção, interface Qt, digitação, diagnósticos, exportação, perfis, configuração e
expiração — 55 passaram. `.venv\Scripts\python.exe -m compileall -q ecoa run.py tests` e
`git diff --check` passaram.

**Validação pendente:** nenhum teste automatizado ficou bloqueado. Não foi feita chamada real à
Anthropic nem validação com microfone/reunião ao vivo; os testes de serviços usam respostas
simuladas e os testes de interface usam Qt offscreen.
