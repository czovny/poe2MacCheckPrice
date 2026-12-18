# PoE2 Trade Tools (macOS)

> [!IMPORTANT]
> **Funciona apenas no macOS.** Os overlays usam APIs exclusivas do macOS (PyObjC/AppKit/Quartz). No Windows e no Linux, só a parte de cálculo de preços (`stash_pricer.py`) roda. Veja [Como adaptar para Windows](#como-adaptar-para-windows) para o caminho do port.

Dois overlays para **Path of Exile 2** que usam o site oficial de trade:

| | O que faz |
|---|---|
| 💰 **Overlay de preço** | Você copia um item no jogo e aparece um painel ao lado da janela com o preço em **exalted** e **divine**, a faixa de preço e as últimas ofertas. |
| 📦 **Barra do baú** | Uma faixa embaixo da janela do jogo com os itens mais caros de uma aba pública sua, ranqueados (#1, #2, #3…). Cada item tem ícone, preço e um mini baú que mostra onde ele está. |

Os dois seguem a janela do jogo, podem ser arrastados, minimizados e fechados.

### Funcionalidades

**Overlay de preço**
- 💰 Preço em ex e div, com a faixa (P25–P75), o total de ofertas e as cotações usadas (div→ex, chaos→ex…).
- 🕒 As 5 últimas ofertas cadastradas, com "há 2h", "há 1d".
- 🧠 Busca adequada a cada tipo: único pelo nome, raro pelos mods (afrouxa se houver poucos anúncios), mágico pela base, currency pelo exchange.
- 📐 Painel compacto que cresce com o conteúdo, colado à direita do jogo (ou por dentro, em tela cheia).
- 🖱️ Copiar com o atalho do jogo ou com um botão lateral do mouse (opcional).

**Barra do baú**
- 🏆 Ranking dos itens mais caros da aba (#1, #2, #3 em destaque dourado), com o total do baú em ex e div.
- 🗺️ Mini baú em cada item, mostrando a posição e o tamanho dele na aba.
- 🔄 Atualiza sozinha a cada 60 s, ou na hora com F10, e abre já com a última leitura.
- 💾 Histórico de preços em disco (6 h por item), para não repetir buscas.
- ⚠️ Aviso quando o preço se baseia em poucos anúncios.
- 🎞️ Rola com o mouse em cima ou arrastando, e volta ao #1 quando o mouse sai.

**Os dois**
- 🪟 Detectam se o jogo está em janela ou em tela cheia e se posicionam por fora ou por dentro.
- ➖ Uma tecla (à esquerda do 1) minimiza ou abre os dois juntos.
- 🚦 Respeitam o limite de requisições do site (cabeçalhos `X-Rate-Limit-*`, `Retry-After`) e usam cache em disco.
- 🔒 Credenciais e dados pessoais ficam só no seu `config.json`, que está fora do git.

> Ferramenta de fã, sem vínculo com a Grinding Gear Games. Usa só endpoints públicos do site de trade e respeita os limites de requisição que ele informa.

---

## Sumário

1. [Requisitos](#requisitos)
2. [Passo a passo](#passo-a-passo)
3. [Onde pegar cada informação](#onde-pegar-cada-informação)
4. [Exemplo de config.json](#exemplo-de-configjson)
5. [Todas as opções](#todas-as-opções)
6. [Uso no dia a dia](#uso-no-dia-a-dia)
7. [Problemas comuns](#problemas-comuns)
8. [Como o preço é calculado](#como-o-preço-é-calculado)
9. [Segurança](#segurança)
10. [Para assistentes de IA](#para-assistentes-de-ia)
11. [Como adaptar para Windows](#como-adaptar-para-windows)
12. [Estrutura do projeto](#estrutura-do-projeto)

---

## Requisitos

- **macOS** (obrigatório). Os overlays usam PyObjC, que só existe no macOS. No Windows e no Linux só a parte de preços roda; veja [Como adaptar para Windows](#como-adaptar-para-windows).
- **Python 3.9 ou mais novo**. O `python3` do sistema serve. As dependências são instaladas sozinhas num `.venv`.
- Cliente do jogo em **inglês**.
- Jogo em modo **janela** ou **Windowed Fullscreen**. Na tela cheia exclusiva, o macOS não deixa nenhum overlay aparecer por cima do jogo.

---

## Passo a passo

### 1. Baixar o projeto

```bash
git clone <url-deste-repo> poe2-trade-tools
cd poe2-trade-tools
```

### 2. Criar o seu config

```bash
cp config.example.json config.json
chmod 600 config.json
```

O `config.json` é **seu**: ele está no `.gitignore` e nunca vai para o repositório.

### 3. Preencher os 3 campos obrigatórios

Abra o `config.json` e troque os valores marcados com `PREENCHA`:

| Campo | O que colocar | Exemplo |
|---|---|---|
| `league` | Nome exato da liga, como aparece no site de trade | `"Conquerors of Wraeclast"` |
| `stash.trade.account_name` | Sua conta do PoE **com o #número**. Aparece no site de trade, ao lado dos seus anúncios, e no seu perfil | `"MinhaConta#1234"` |
| `stash.trade.tab_tags` | Um pedaço do **nome da aba** que a barra deve ler. Só entram as abas cujo nome contém esse texto | `["50 div"]` |

O `start.sh` se recusa a rodar enquanto sobrar algum `PREENCHA` no arquivo.

### 4. Preparar a aba do baú (só para a barra)

A barra lê os itens pelo site de trade, então a aba precisa estar **à venda**:

1. No baú do jogo, clique com o botão direito na aba e marque **Public**.
2. Dê um preço aos itens. O jeito mais fácil é pôr o preço no **nome da aba**, por exemplo `~price 50 divine`. Assim todos os itens dela ficam a 50 divine.
3. Coloque em `tab_tags` um texto que esteja no nome da aba, por exemplo `"50 div"`.
4. Espere alguns minutos. O site de trade demora para mostrar o que você muda na aba, e **itens sem preço não aparecem**.

> Se você tem mais de 100 itens à venda na conta, preencha também `stash.trade.price_filter` com o preço da aba, por exemplo `{"min": 50, "max": 50, "currency": "divine"}`. A busca do trade devolve no máximo 100 anúncios, e o filtro garante que os dessa aba venham.

### 5. (Opcional) Login: `poesessid`

A maioria das buscas funciona **sem login**. Só preencha se o terminal mostrar erro 401 ou 403. O passo a passo está em [Onde pegar cada informação → POESESSID](#poesessid-cookie-de-login).

### 6. Dar permissão de Acessibilidade

O atalho de minimizar, o F10 e o botão do mouse precisam ler o teclado e o mouse fora do terminal:

**Ajustes do Sistema → Privacidade e Segurança → Acessibilidade →** ligue o app do terminal que você usa (Terminal, iTerm, Warp…). Depois disso, feche e abra o terminal de novo.

### 7. Rodar

```bash
./start.sh
```

Na primeira vez ele cria o `.venv` e instala o PyObjC, o que leva cerca de 1 minuto. Depois:

- **Barra do baú:** aparece embaixo do jogo e lê a aba.
- **Overlay de preço:** passe o mouse sobre um item no jogo e use o atalho de copiar do jogo (Cmd+C ou Ctrl+C). O painel aparece ao lado da janela.
- **Ctrl+C no terminal** fecha os dois.

### 8. Testar sem tocar na API (opcional)

```bash
./start.sh offline                 # barra do baú com dados de exemplo
python3 stash_pricer.py --offline  # tabela de preços de exemplo no terminal
```

---

## Onde pegar cada informação

### `league`: nome da liga

1. Abra o site de trade do PoE2: `https://www.pathofexile.com/trade2`.
2. No seletor de liga, no topo da página, aparece o nome exato, por exemplo `Conquerors of Wraeclast`.
3. Copie igualzinho, com maiúsculas e espaços. Para a liga Hardcore, use o nome com "Hardcore".

### `stash.trade.account_name`: sua conta com `#número`

No PoE2, o nome da conta tem um número no fim, por exemplo `MinhaConta#1234`. Há três jeitos de achar:

- **No site:** entre em `pathofexile.com` e clique no seu nome no canto superior direito. O perfil mostra o nome com o `#número`.
- **No trade:** procure um item que você está vendendo. O vendedor aparece como `MinhaConta#1234`.
- **No jogo:** o painel social (amigos/guilda) mostra o nome da conta.

Use **o nome da conta**, não o do personagem.

### `stash.trade.tab_tags`: nome da aba (mini tutorial)

A barra só lê as abas cujo **nome** contém o texto de `tab_tags`. O próprio nome da aba pode carregar o preço de todos os itens dela. No jogo:

1. **Abra o baú** e escolha a aba que vai ter os itens à venda. Pode ser uma aba nova.
2. **Clique com o botão direito no nome da aba.** Abre a janela de configuração da aba.
3. **Torne a aba pública:** marque **Public**. Se aparecer um modo de preço, escolha o que deixa o nome da aba definir o preço, e não *"Each Item Individually Priced"* sem preço.
4. **Renomeie a aba** com o preço no formato do jogo:

   ```
   ~price 50 divine
   ```

   O jogo entende `~price <quantidade> <moeda>`, e todos os itens da aba passam a valer isso. Outros exemplos: `~price 10 exalted`, `~b/o 1 divine`.
5. **Confirme** e coloque os itens na aba.
6. No `config.json`, use em `tab_tags` um pedaço desse nome que só essa aba tenha:

   ```json
   "tab_tags": ["50 div"]
   ```

   - Maiúsculas e minúsculas não importam.
   - Vale mais de uma aba: `["50 div", "vendas"]`.
   - Se o texto aparecer no nome de outras abas, elas entram também. Use algo único, como `"SP-7f3a"` no fim do nome: `~price 50 divine SP-7f3a`.
7. **Opcional:** se a conta tiver mais de 100 itens à venda, filtre pelo preço da aba:

   ```json
   "price_filter": { "min": 50, "max": 50, "currency": "divine" }
   ```

8. **Espere alguns minutos.** O site de trade demora para mostrar mudanças no baú. Depois aperte **F10** na barra para reler.

**Conferir no site:** abra o trade, filtre por *Account Name* com a sua conta e veja se os itens aparecem com o preço da aba. Se aparecerem lá, a barra também vai mostrar.

### `poesessid`: cookie de login

> Opcional. Só use se aparecer erro 401/403. Ele dá acesso à sua conta no site: **não compartilhe com ninguém.**

**Chrome / Edge / Brave**
1. Entre em `https://www.pathofexile.com` e faça login.
2. Aperte **Cmd+Option+I** para abrir as ferramentas de desenvolvedor.
3. Na aba **Application**, abra **Storage → Cookies → `https://www.pathofexile.com`**.
4. Na lista, encontre `POESESSID` e copie o valor da coluna **Value** (32 letras e números).

**Safari**
1. Ative o menu de desenvolvedor: **Safari → Ajustes → Avançado →** marque *Mostrar recursos para desenvolvedores web*.
2. Entre em `https://www.pathofexile.com` com login e aperte **Cmd+Option+I**.
3. Na aba **Armazenamento**, abra **Cookies → `www.pathofexile.com`** e copie o valor de `POESESSID`.

**Firefox**
1. Entre em `https://www.pathofexile.com` com login e aperte **Cmd+Option+I**.
2. Na aba **Armazenamento**, abra **Cookies → `https://www.pathofexile.com`** e copie o valor de `POESESSID`.

Cole no `config.json`:

```json
"poesessid": "cole-aqui-o-valor-do-cookie"
```

O cookie muda quando você sai da conta no navegador. Se o erro 401/403 voltar, pegue o valor de novo.

### `api_base`: endereço da API (raramente precisa mudar)

O padrão `https://pathofexile2.com/api/trade` funciona hoje. Se um dia o site mudar e o terminal mostrar 404 em todas as buscas:

1. Abra o site de trade e as ferramentas de desenvolvedor (**Cmd+Option+I**), na aba **Network**.
2. Faça uma busca qualquer no site.
3. Procure a requisição `search/poe2/…` e copie a URL até antes de `/search`. Esse é o novo `api_base`.

### `mouse_button`: botão lateral do mouse

1. Coloque `"debug_input": true` no `config.json` e rode `./start.sh price`.
2. Aperte os botões do mouse. O terminal mostra `botão do mouse N`.
3. Coloque esse número em `"mouse_button": N` e volte `debug_input` para `false`.

### Teclas (`rescan_key`, `toggle_key`)

As teclas usam o **keyCode do macOS**. Com `"debug_input": true`, o terminal mostra o código de cada tecla apertada. Exemplos: F10 = `109`, F9 = `101`, F11 = `103`, tecla à esquerda do 1 = `50` (teclado americano) ou `10` (teclado brasileiro/europeu).

---

## Exemplo de config.json

Um config mínimo que funciona. Os campos omitidos usam o padrão do `config.example.json`, e o programa completa o resto sozinho:

```json
{
  "league": "Conquerors of Wraeclast",
  "api_base": "https://pathofexile2.com/api/trade",
  "status": "securable",
  "user_agent": "poe2-trade-tools/0.1 (uso pessoal)",
  "poesessid": "",

  "copy_modifiers": ["cmd"],
  "follow_game": true,

  "skip": {
    "rarities": ["Normal", "Magic", "Quest"],
    "unidentified_rares": true,
    "only_rarities": ["Rare", "Unique"]
  },

  "stash": {
    "source": "trade",
    "trade": {
      "account_name": "MinhaConta#1234",
      "tab_tags": ["50 div"],
      "status": "any",
      "max_results": 100,
      "price_filter": { "min": 50, "max": 50, "currency": "divine" }
    }
  },

  "overlay": {
    "scan_seconds": 60
  }
}
```

> Prefira partir do `config.example.json`, que traz todos os campos. Este exemplo é só para mostrar o formato.

---

## Todas as opções

### Gerais (os dois overlays)

| Campo | Padrão | O que faz |
|---|---|---|
| `league` | — | Liga (obrigatório) |
| `api_base` | `https://pathofexile2.com/api/trade` | Endereço da API de trade |
| `status` | `securable` | Que anúncios contar no preço: `securable` (compra instantânea) ou `online` |
| `listings` | `10` | Quantas ofertas mais baratas entram no preço |
| `min_results` | `10` | Raros: com menos anúncios que isso, a busca afrouxa um mod |
| `mod_min_percent` | `85` | Raros: busca mods com pelo menos X% do valor do seu item |
| `poesessid` | `""` | Cookie de login (opcional, veja [onde pegar](#poesessid-cookie-de-login)) |
| `user_agent` | — | Identificação enviada ao site |

### Overlay de preço

| Campo | Padrão | O que faz |
|---|---|---|
| `copy_modifiers` | `["cmd"]` | Modificador do atalho de copiar do jogo: `["cmd"]` ou `["ctrl"]` |
| `mouse_button` | `null` | Botão lateral do mouse que copia o item (3 ou 4). Com `debug_input: true`, o terminal mostra o número de cada botão |
| `follow_game` | `true` | Painel colado à direita da janela do jogo |
| `toggle_key` | tecla à esquerda do 1 | Minimiza/abre os dois overlays (`code` = keyCode do macOS) |
| `panel_offset` | `null` | Posição arrastada, relativa ao jogo. É gravada sozinha |
| `notify` | `false` | Também manda o preço como notificação do macOS |

### Barra do baú (`stash` e `overlay`)

| Campo | Padrão | O que faz |
|---|---|---|
| `stash.trade.account_name` | — | Conta com `#número` (obrigatório) |
| `stash.trade.tab_tags` | — | Texto no nome da aba (obrigatório) |
| `stash.trade.price_filter` | vazio | Filtra seus anúncios por preço (útil com mais de 100 anúncios) |
| `skip.only_rarities` | `["Rare","Unique"]` | Raridades mostradas. `[]` mostra todas |
| `overlay.scan_seconds` | `60` | De quanto em quanto tempo relê o baú (mínimo 30) |
| `overlay.rescan_key` | F10 | Tecla que força a releitura |
| `overlay.toggle_key` | tecla à esquerda do 1 | Minimiza/abre os dois overlays |
| `overlay.price_ttl_minutes` | `360` | Por quanto tempo o preço de um item fica guardado |
| `overlay.scroll_on_hover` | `true` | Só rola com o mouse em cima; ao sair, volta ao #1 |
| `overlay.minimap` / `tab_size` | `true` / `12` | Mini baú (12 = aba normal, 24 = quad) |
| `overlay.height` / `cell_width` | `146` / `220` | Tamanho dos quadrados |

---

## Uso no dia a dia

```bash
./start.sh            # sobe os dois (Ctrl+C fecha os dois)
./start.sh price      # só o overlay de preço
./start.sh stash      # só a barra do baú
./start.sh scan       # lê o baú uma vez e salva tabela + CSV/JSON em output/
./start.sh offline    # barra com dados de exemplo, sem rede
```

Para ter logs separados, rode `./start.sh price` num terminal e `./start.sh stash` em outro.

### Atalhos

| Atalho | O que faz |
|---|---|
| Copiar item no jogo | Consulta o preço do item sob o mouse |
| **Tecla à esquerda do 1** (`'` no ABNT, `` ` `` no US) | Minimiza/abre os dois overlays. Cuidado: digitar aspas no chat do jogo também aciona |
| **F10** (ou fn+F10) | Relê o baú na hora (mínimo de 20 s entre releituras) |

### Posição

- **Jogo em janela:** o painel de preço fica do lado de fora, à direita da janela. Se o espaço for curto, ele estreita até 250 px. A barra fica embaixo da janela.
- **Tela cheia, ou janela encostada na borda:** os dois ficam por dentro. O painel vai para o canto superior direito e a barra vira rodapé.
- **Arrastar:** o painel arrasta pelo título e a barra pelo cabeçalho. O painel guarda a posição em relação ao jogo e continua seguindo a janela.
- **Voltar ao padrão:** menu **PoE2 $** → *Voltar a seguir a janela do jogo* (painel) e **Baú $** → *Voltar a barra para baixo do jogo* (barra).

### Barra do baú

- Ao abrir, já mostra os itens da última leitura enquanto a nova roda.
- Passe o mouse em cima para rolar, ou clique e arraste a faixa para os lados.
- O mini baú pinta em dourado a posição do item e realça a linha e a coluna dele.
- ⚠ no item indica poucos anúncios parecidos, então o preço é pouco confiável.
- **–** minimiza para uma pílula com o total, **+** abre de novo e **✕** fecha.

---

## Problemas comuns

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| `O config.json ainda tem campos PREENCHA` | Falta preencher campos | Faça o [passo 3](#3-preencher-os-3-campos-obrigatórios) |
| Barra vazia ou "0 itens" | Aba não pública, sem preço, nome sem a tag, ou o trade ainda não atualizou | Confira o [passo 4](#4-preparar-a-aba-do-baú-só-para-a-barra) e espere alguns minutos |
| Faltam itens na barra | Mais de 100 anúncios na conta, ou raridade filtrada | Use `price_filter`. Confira `skip.only_rarities` |
| Overlay não aparece por cima do jogo | Tela cheia exclusiva | Use **Windowed Fullscreen** no jogo |
| F10 ou tecla de minimizar não fazem nada | Falta a permissão de Acessibilidade | Faça o [passo 6](#6-dar-permissão-de-acessibilidade) e reabra o terminal |
| `aguardando … rate limit` frequente | Muitas buscas seguidas | Aumente `overlay.scan_seconds` (ex.: 120) |
| `HTTP 401/403` | O site exigiu login | Preencha o `poesessid` ([onde pegar](#poesessid-cookie-de-login)) |
| Preço de raro estranho | Poucos anúncios parecidos | Veja o ⚠ e a faixa de preço. É uma estimativa |
| Painel de preço no monitor errado | Posição antiga salva | Menu **PoE2 $** → *Voltar a seguir a janela do jogo* |

**Onde ver o que aconteceu:** o terminal mostra cada consulta dos dois overlays. O overlay de preço também grava em `overlay.log`, e `./start.sh scan` grava em `output/last-run.log`.

---

## Como o preço é calculado

- **Único:** busca pelo nome + base.
- **Raro:** busca pela base + mods do item, exigindo todos menos um, cada um com `mod_min_percent`% do valor. Se vierem menos de 10 anúncios, afrouxa um mod por vez (até 2).
- **Mágico:** tira o prefixo e o sufixo do nome para achar a base pura.
- **Currency e fragmentos:** pelo bulk exchange.
- O resultado é a **mediana** das ofertas mais baratas, com todas as moedas convertidas para exalted pela cotação do exchange. Com 5 ou mais ofertas, a mais barata é descartada, porque pode ser isca.

É uma estimativa pelo mercado, não uma avaliação.

**Limites de requisição:** os dois programas leem os cabeçalhos `X-Rate-Limit-*` do site, esperam o `Retry-After` quando recebem 429 e guardam os preços em cache no disco (`.cache/`).

---

## Segurança

- O `config.json` está no `.gitignore` e guarda o POESESSID, a sua conta e as posições dos overlays. **Nunca faça commit dele.**
- Caches (`.cache/`), saídas (`output/`) e logs também ficam fora do git, porque podem conter dados da sua conta.
- Antes do primeiro commit, confira o que vai subir:

```bash
git add -A --dry-run     # não deve listar config.json, .cache, output nem *.log
```

---

## Para assistentes de IA

Instruções para um agente que for instalar ou configurar este projeto para alguém:

1. **Confirme o sistema:** `uname` deve dizer `Darwin`. **Fora do macOS os overlays não funcionam**: rode só `python3 stash_pricer.py` e, se o usuário quiser os overlays no Windows, siga [Como adaptar para Windows](#como-adaptar-para-windows).
2. **Crie o config:** `cp config.example.json config.json && chmod 600 config.json`.
3. **Peça ao usuário** os três valores obrigatórios: `league`, `stash.trade.account_name` (com `#número`) e `stash.trade.tab_tags`. Não invente esses valores. Se ele não souber onde achar, mostre a seção [Onde pegar cada informação](#onde-pegar-cada-informação).
4. **Credencial:** o `poesessid` é opcional e pertence ao usuário. Não leia, não imprima e não copie o valor. Se for preciso, peça para o usuário colar ele mesmo no `config.json`.
5. **Valide sem rede antes:** `python3 stash_pricer.py --offline` deve terminar com `varredura em …` e uma tabela, e `./start.sh offline` deve abrir a barra com itens de exemplo.
6. **Não chame a API por conta própria.** Quem roda `./start.sh` contra o site é o usuário. Respeite os limites de requisição.
7. **Nunca faça commit** de `config.json`, `.cache/`, `output/` ou `*.log`. Confira com `git add -A --dry-run`.
8. **Permissão de Acessibilidade:** só o usuário pode dar, no passo 6. Peça e espere.

---

## Como adaptar para Windows

**Situação atual:** só macOS. O núcleo (`stash_pricer.py`: consultas ao trade, cache, limite de requisições e cálculo de preço) é **Python puro (stdlib)** e já roda no Windows e no Linux:

```bash
python stash_pricer.py            # tabela no terminal + CSV/JSON em output/
```

O que não roda fora do Mac é a **camada visual e de entrada** dos dois overlays. Para portar, troque cada peça do macOS pelo equivalente do Windows:

| Peça | macOS (hoje) | Windows (proposta) |
|---|---|---|
| Janela por cima do jogo, sem roubar foco nem cliques | `NSPanel` não ativante, `setIgnoresMouseEvents`, nível 25 | **PySide6/Qt**: `Qt.FramelessWindowHint \| Qt.WindowStaysOnTopHint \| Qt.Tool` + `WA_TransparentForMouseEvents`; ou Win32: `WS_EX_LAYERED \| WS_EX_TRANSPARENT \| WS_EX_TOPMOST \| WS_EX_TOOLWINDOW` |
| Achar a janela do jogo (posição e tamanho) | `CGWindowListCopyWindowInfo` (Quartz) | `win32gui.FindWindow` / `EnumWindows` + `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` (pywin32) |
| Teclas e mouse globais (F10, aspas, botão lateral, clique no ✕, arrastar) | `NSEvent.addGlobalMonitorForEvents…` | `pynput` (teclado e mouse) ou `SetWindowsHookEx` (`WH_KEYBOARD_LL`, `WH_MOUSE_LL`) |
| Detectar item copiado | `NSPasteboard.changeCount()` | `win32clipboard` + `GetClipboardSequenceNumber()`, ou `AddClipboardFormatListener` |
| Simular o atalho de copiar | `CGEventPost` | `SendInput` (ou `pynput.keyboard.Controller`) |
| Ícone na barra de menus (menu "Baú $" / "PoE2 $") | `NSStatusBar` | Bandeja do sistema: `QSystemTrayIcon` (Qt) ou `pystray` |
| Permissão para ler o teclado | Acessibilidade (Ajustes do Sistema) | Não precisa. Se o jogo rodar como administrador, o overlay também precisa |
| Inicialização | `start.sh` (zsh) | `start.bat` ou `start.ps1` usando `.venv\Scripts\python.exe` |
| Dependências | `pyobjc-framework-*` | `PySide6`, `pywin32`, `pynput` |

**Plano sugerido:**

1. **Separar a plataforma.** Crie `platform_mac.py` (o código atual) e `platform_win.py` com as mesmas funções:
   - `game_window_bounds()`;
   - `on_global_key(code, callback)`;
   - `on_global_mouse(callback)`;
   - `watch_clipboard(callback)`;
   - `send_copy()`.

   Os overlays importam a versão certa com `sys.platform`.
2. **Trocar a interface para PySide6.** Qt roda nos três sistemas, então um só código de janela serve para Mac, Windows e Linux. O desenho dos painéis (rótulos, ícones, mini baú) vira `QWidget`/`QPainter`. As contas de posição (`_place`) continuam iguais, só sem a conversão de coordenadas do macOS (que tem a origem embaixo).
3. **Manter o núcleo intocado.** `stash_pricer.py`, o cache, o limite de requisições e o `config.json` não mudam.
4. **Teclas:** os `keyCode` do macOS (F10 = 109, aspas = 50/10) viram *virtual-key codes* do Windows (F10 = `VK_F10` 0x79, tecla à esquerda do 1 = `VK_OEM_3` 0xC0 no US ou `VK_OEM_7` 0xDE no ABNT2). Mapeie no config por plataforma.
5. **Testar** com o jogo em **Janela sem bordas** (*Windowed Fullscreen*). Em tela cheia exclusiva (DirectX), nenhum overlay comum aparece por cima.

Contribuições são bem-vindas.

---

## Estrutura do projeto

| Arquivo | O que é |
|---|---|
| `start.sh` | Ponto de entrada: venv, dependências e os dois overlays |
| `config.example.json` | Modelo de configuração (copie para `config.json`) |
| `price_overlay.py` | Overlay de preço (cópia do item → painel) |
| `stash_overlay.py` | Barra do baú |
| `stash_pricer.py` | Leitura do baú, consultas ao trade, cache e cálculo de preço (só stdlib) |
| `offline.py`, `fixtures/` | Dados de exemplo para testar sem rede |
| `requirements.txt` | PyObjC (instalado pelo `start.sh`) |
