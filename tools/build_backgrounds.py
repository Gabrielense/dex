#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gera data/backgrounds.json: os backgrounds (planos de fundo colecionaveis)
de Pokemon GO e quais Pokemon (por ID do esqueleto) cada um aceita.
Generates data/backgrounds.json: Pokemon GO's collectible summary-page
backgrounds and which Pokemon (by skeleton ID) each one accepts.

Fonte / Source: pokemongo.fandom.com/wiki/Backgrounds, via a API MediaWiki
do Fandom (a pagina normal bloqueia scraping, mas o endpoint action=parse
devolve o wikitext limpo):
    https://pokemongo.fandom.com/api.php?action=parse&page=Backgrounds&prop=wikitext

Como funciona / How it works:
  1. Baixa o wikitext e faz o parse manual das tabelas wiki (rowspan
     inclusive - varios backgrounds reaparecem em eventos diferentes ao
     longo dos anos, tudo na MESMA linha da tabela via rowspan).
     Downloads the wikitext and hand-parses the wiki tables (rowspan
     included - several backgrounds recur across different events over the
     years, all on the SAME table row via rowspan).
  2. Cada background e identificado pelo NOME DO ARQUIVO da imagem (nao
     pelo texto exibido - o mesmo texto "Los Angeles, California" e usado
     por duas imagens/backgrounds diferentes em anos diferentes).
     Each background is identified by the image FILENAME (not the display
     text - the same text "Los Angeles, California" is used by two
     different images/backgrounds in different years).
  3. Cada Pokemon do template {{I|Nome||ci=Forma|70px}} e casado com uma
     entrada do esqueleto por especie + costume/forma (ci=), com fallback
     difuso (normaliza e compara por substring) quando o texto do wiki nao
     bate exatamente com costumeEn/regFormEn/altFormEn.
     Each {{I|Name||ci=Form|70px}} Pokemon is matched to a skeleton entry by
     species + costume/form (ci=), with a fuzzy fallback (normalize and
     compare by substring) when the wiki text doesn't exactly match
     costumeEn/regFormEn/altFormEn.
  4. Expande a lista seguindo data/evolutions.json PARA FRENTE (o background
     acompanha o Pokemon quando ele evolui), respeitando a forma do no.
     Entradas SEM fantasia expandem livremente (mesma regra do item 1 de
     PLANS.md). Entradas COM fantasia só continuam a cadeia enquanto a
     MESMA fantasia existir na proxima etapa (ex.: Eevee "Explorer" evolui
     pras 8 eeveelutions "Explorer" - isso existe de verdade no jogo,
     confirmado olhando data/skeleton.json) - na maioria dos casos a
     fantasia simplesmente nao existe la e a cadeia para, que e o
     comportamento default esperado (ver build_costume_index).
     Expands the list FORWARD through data/evolutions.json (the background
     follows the Pokemon when it evolves), respecting node form. Entries
     WITHOUT a costume expand freely (same rule as PLANS.md item 1).
     Entries WITH a costume only continue the chain while the SAME costume
     exists at the next stage (e.g. Eevee "Explorer" evolves into all 8
     eeveelutions "Explorer" - this really exists in the game, confirmed by
     checking data/skeleton.json) - in most cases the costume simply
     doesn't exist there and the chain stops, which is the expected default
     (see build_costume_index).

  5. `namePt` vem de um dicionario curado a mao (NAME_PT); `debut` e a
     primeira data reconhecida no texto dos eventos (ISO, ordena a lista);
     `regionExclusive` marca "Special" que na pratica so saem numa regiao.
     MANUAL_OVERRIDES corrige nome/imagem pontuais quando o Fandom tem
     texto cru ou arte errada/provisoria.
     `namePt` comes from a hand-curated dictionary (NAME_PT); `debut` is
     the first recognized date in the event text (ISO, sorts the list);
     `regionExclusive` flags "Special" backgrounds that in practice only
     came from one region. MANUAL_OVERRIDES fixes one-off name/image
     issues when Fandom has raw placeholder text or wrong/provisional art.

Uso / Usage:
    python tools/build_backgrounds.py [--test]
    --test: mostra um resumo e near-misses, mas NAO grava backgrounds.json.
            shows a summary and near-misses, but does NOT write backgrounds.json.
"""

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKELETON_PATH = os.path.join(ROOT, "data", "skeleton.json")
EVO_PATH = os.path.join(ROOT, "data", "evolutions.json")
OUT_PATH = os.path.join(ROOT, "data", "backgrounds.json")
API_URL = ("https://pokemongo.fandom.com/api.php"
           "?action=parse&page=Backgrounds&prop=wikitext&format=json")
# A pagina ao vivo. Em nov/2026 o Fandom trocou as tabelas por ano por UMA tabela de 5
# colunas por secao; o parser le os dois formatos (ver iter_rows_new), entao nao ha mais
# revisao fixa. BACKGROUNDS_OLDID continua existindo pra comparar com uma revisao antiga.
# The live page. In Nov 2026 Fandom replaced the per-year tables with ONE 5-column table
# per section; the parser reads both layouts (see iter_rows_new), so the revision is no
# longer pinned. BACKGROUNDS_OLDID still works, to compare against an old revision.
if os.environ.get("BACKGROUNDS_OLDID"):
    API_URL = ("https://pokemongo.fandom.com/api.php?action=parse&oldid=%s&prop=wikitext&format=json"
               % os.environ["BACKGROUNDS_OLDID"])
FILEPATH_BASE = "https://pokemongo.fandom.com/wiki/Special:FilePath/"

ROWSPAN_RE = re.compile(r'^rowspan\s*=\s*"(\d+)"\s*\|(.*)$', re.DOTALL)
FILE_RE = re.compile(r'\[\[File:([^|\]]+)')
# O Fandom nao e consistente sobre ONDE o ci= aparece dentro do template -
# a maioria e {{I|Nome||ci=X|70px}} (2o parametro vazio, DEPOIS o ci=), mas
# tem linha (ex.: as cores de Flabebe) escrita {{I|Nome|ci=X||70px}} (ci=
# logo apos o nome, o parametro vazio DEPOIS). Um regex fixo pra uma ordem
# so perdia a segunda forma inteira, silenciosamente (nem entrava no
# relatorio de "nao casou" - o template inteiro não batia com o regex).
# Fandom isn't consistent about WHERE ci= appears inside the template -
# most are {{I|Name||ci=X|70px}} (empty 2nd param, THEN ci=), but some
# rows (e.g. Flabébé's colors) are written {{I|Name|ci=X||70px}} (ci=
# right after the name, empty param AFTER). A regex fixed to one order
# silently lost the second form entirely (didn't even show up in the "no
# match" report - the whole template just never matched the regex).
POKEMON_TPL_RE = re.compile(r'\{\{I\|([^}]*)\}\}')


def parse_pokemon_template(inner):
    """'Nome|ci=X||70px|t=t' ou 'Nome||ci=X|70px|t=t' -> (nome, ci)."""
    parts = inner.split("|")
    name = parts[0].strip()
    ci = ""
    for part in parts[1:]:
        part = part.strip()
        if part.lower().startswith("ci="):
            ci = part[3:].strip()
            break
    return name, ci

SECTION_SPECIAL = "==List of Special Backgrounds=="
SECTION_LOCATION = "==List of Location Backgrounds=="
SECTION_END_MARKERS = ["==Unused==", "==Trivia==", "==References=="]


# ------------------------------------------------------------------ fetch
def fetch_wikitext():
    print("Baixando / Downloading: %s" % API_URL)
    req = urllib.request.Request(API_URL, headers={"User-Agent": "pokeagenda-build-backgrounds"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["parse"]["wikitext"]["*"]


def resolve_image_urls(filenames):
    """nome do arquivo -> URL direta no CDN (static.wikia.nocookie.net), via
    prop=imageinfo, 50 por chamada. Desde out/2026 o redirecionamento
    Special:FilePath falha quando o navegador carrega a imagem de outro site
    (os banners do site ficaram em branco); a URL direta do CDN carrega.
    Arquivo que a API nao resolver fica com Special:FilePath.
    filename -> direct CDN URL, via prop=imageinfo, 50 per call. Since Oct
    2026 the Special:FilePath redirect fails when a browser loads the image
    from another site (the site's banners went blank); the direct CDN URL
    loads. Anything the API doesn't resolve keeps Special:FilePath."""
    out = {}
    names = sorted(set(filenames))
    for i in range(0, len(names), 50):
        chunk = names[i:i + 50]
        url = ("https://pokemongo.fandom.com/api.php?action=query&prop=imageinfo&iiprop=url"
               "&format=json&titles=" + urllib.parse.quote("|".join("File:" + n for n in chunk)))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pokeagenda-build-backgrounds"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                q = json.loads(resp.read().decode("utf-8"))["query"]
        except Exception as exc:
            print("AVISO: imageinfo falhou / failed: %r" % exc)
            continue
        # a API normaliza "_" -> " " e a 1a letra; mapeia de volta pro nome original
        # the API normalizes "_" -> " " and the first letter; map back to the original name
        back = {n["to"]: n["from"] for n in q.get("normalized", [])}
        for page in q.get("pages", {}).values():
            info = page.get("imageinfo")
            if info:
                title = back.get(page["title"], page["title"])
                out[title[len("File:"):]] = info[0]["url"]
    missing = [n for n in names if n not in out]
    if missing:
        print("AVISO: %d imagem(ns) sem URL direta (ficam com Special:FilePath) / image(s) "
              "without a direct URL: %s" % (len(missing), ", ".join(missing[:10])))
    return out


# -------------------------------------------------------------- wikitext
def clean_wikitext(s):
    """Texto legivel a partir de wikitext cru: derruba templates, links e
    tags comuns. Human-readable text from raw wikitext: drops templates,
    links and common tags."""
    # {{Nth|..}} e {{nth|..}} - o Fandom usa os dois; so o maiusculo era
    # reconhecido, e as linhas novas (2026) perdiam o dia e ficavam sem data.
    # Fandom uses both {{Nth|..}} and {{nth|..}}; only the capitalised one
    # was matched, so newer (2026) rows lost their day and got no debut date.
    s = re.sub(r"\{\{Nth\|(\d+)\}\}", r"\1", s, flags=re.I)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[File:[^\]]*\]\]", "", s)
    s = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r"\1", s)
    s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
    s = re.sub(r"<br\s*/?>", " · ", s, flags=re.I)
    s = re.sub(r"'''?", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ·").strip()
    return s


NAME_PREFIX_RE = re.compile(
    r"^(Location Background|Location Card|Special Background)[\s_]+", re.I)


def name_from_filename(filename):
    """Ultimo recurso quando a celula do background nao tem texto (existe -
    algumas linhas novas do wiki chegam so com a imagem). Last resort for
    when the background cell has no text (it happens - some new wiki rows
    arrive with only the image)."""
    base = re.sub(r"\.(png|jpg|jpeg|gif)$", "", filename, flags=re.I)
    base = base.replace("_", " ")
    base = NAME_PREFIX_RE.sub("", base)
    return base.strip()


def first_piece(cleaned):
    """1o pedaco real de um texto ja limpo separado por ' · ' - a celula Note
    junta a legenda com observacoes ('Black and White Fusion · Requires
    Fusion'), e o nome do fundo e so a 1a parte.
    First real piece of an already-cleaned ' · '-separated text - the Note cell
    joins the caption with remarks ('Black and White Fusion · Requires
    Fusion'), and the background's name is only the first part."""
    for piece in (cleaned or "").split(" \u00b7 "):
        piece = piece.strip()
        if piece and not re.fullmatch(r"[-\u2013\u2014\s]*", piece):
            return piece
    return ""


def bg_display_name(bg_cell, filename):
    without_file = re.sub(r"\[\[File:[^\]]*\]\]", "", bg_cell)
    cleaned = clean_wikitext(without_file)
    # pula pedacos vazios ou so-hifen (sobra de linhas "|-" de tabelas
    # aninhadas achatadas em texto - ver parse_table) ate achar algo real.
    # skips empty or dash-only pieces (leftover from nested-table "|-" row
    # separators flattened into text - see parse_table) until something real.
    for piece in cleaned.split(" · "):
        piece = piece.strip()
        if piece and not re.fullmatch(r"[-–—\s]*", piece):
            return piece
    return name_from_filename(filename)


def slugify(filename):
    base = re.sub(r"\.(png|jpg|jpeg|gif)$", "", filename, flags=re.I)
    base = base.strip().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base)
    return base.strip("-")


def extract_section(full_text, start_marker, end_markers):
    i = full_text.find(start_marker)
    if i == -1:
        return ""
    i += len(start_marker)
    end = len(full_text)
    for m in end_markers:
        j = full_text.find(m, i)
        if j != -1:
            end = min(end, j)
    return full_text[i:end]


def iter_year_blocks(section_text):
    parts = re.split(r"\n===\s*(\d{4})\s*===\n", "\n" + section_text)
    for k in range(1, len(parts), 2):
        year = int(parts[k])
        text = parts[k + 1] if k + 1 < len(parts) else ""
        yield year, text


def find_tables(block_text):
    """Blocos de linhas de cada tabela wiki de nivel 1 (ignora tabelas
    aninhadas dentro de uma celula - viram uma so celula la na frente).
    Line-blocks for each top-level wiki table (nested tables inside a cell
    are ignored here - they get flattened into a single cell downstream)."""
    lines = block_text.split("\n")
    tables = []
    i = 0
    while i < len(lines):
        if lines[i].strip().startswith("{|"):
            depth = 1
            j = i + 1
            body = []
            while j < len(lines) and depth > 0:
                s = lines[j].strip()
                if s.startswith("{|"):
                    depth += 1
                elif s == "|}" or s.startswith("|}"):
                    depth -= 1
                body.append(lines[j])
                j += 1
            tables.append(body)
            i = j
        else:
            i += 1
    return tables


def parse_table(lines):
    """Linhas de UMA tabela (a partir da linha de abertura '{|' inclusive)
    -> lista de linhas fisicas, cada uma uma lista de celulas cruas na
    ORDEM em que apareceram (rowspan ainda nao resolvido - ver
    resolve_columns). Tabelas aninhadas dentro de uma celula viram texto
    simples dessa celula.
    Lines of ONE table (starting at the opening '{|' line inclusive) ->
    list of physical rows, each a list of raw cells in ENCOUNTER order
    (rowspan not resolved yet - see resolve_columns). Tables nested inside
    a cell get flattened into that cell's plain text."""
    rows = []
    cur_row = []
    cur_cell = None
    depth = 0
    for raw_line in lines:
        s = raw_line.strip()
        if depth > 0:
            if s.startswith("{|"):
                depth += 1
            elif s == "|}" or s.startswith("|}"):
                depth -= 1
            else:
                piece = s.lstrip("|")
                cur_cell = (cur_cell or "") + " " + piece
            continue
        if s.startswith("{|"):
            depth = 1
            continue
        if s == "|}":
            if cur_cell is not None:
                cur_row.append(cur_cell)
                cur_cell = None
            if cur_row:
                rows.append(cur_row)
            break
        if s.startswith("|-"):
            if cur_cell is not None:
                cur_row.append(cur_cell)
                cur_cell = None
            if cur_row:
                rows.append(cur_row)
            cur_row = []
            continue
        if s.startswith("!"):
            continue
        if s.startswith("|"):
            if cur_cell is not None:
                cur_row.append(cur_cell)
            cur_cell = s[1:]
            continue
        if cur_cell is not None:
            cur_cell += "\n" + s
    return rows


def resolve_columns(raw_rows, ncols=3):
    """Aplica rowspan por posicao de coluna -> lista de [bg, pokemon, evento]
    por linha logica. Applies rowspan per column position -> list of
    [bg, pokemon, event] per logical row."""
    pending = {}  # col -> [remaining, content]
    out = []
    for raw_cells in raw_rows:
        row_out = [None] * ncols
        ri = 0
        for col in range(ncols):
            if col in pending and pending[col][0] > 0:
                row_out[col] = pending[col][1]
                pending[col][0] -= 1
                if pending[col][0] == 0:
                    del pending[col]
                continue
            if ri < len(raw_cells):
                cell = raw_cells[ri]
                ri += 1
                m = ROWSPAN_RE.match(cell)
                if m:
                    n = int(m.group(1))
                    content = m.group(2)
                    row_out[col] = content
                    if n > 1:
                        pending[col] = [n - 1, content]
                else:
                    row_out[col] = cell
            else:
                row_out[col] = ""
        out.append(row_out)
    return out


# -------------------------------------------------- layout novo (nov/2026)
# Ate nov/2026 cada secao da pagina tinha uma tabela POR ANO (===2024===) de 3
# colunas (Background | Pokemon | Evento) com rowspan, e o ano vinha do titulo.
# Agora cada secao e UMA tabela de 5 colunas, sem titulos de ano:
#   Event | Date | Background | Note | Pokemon
# O ano de cada linha vem do data-sort-value="YYYY-MM-DD" da celula de data, a
# legenda do fundo (que era o texto depois da imagem) virou a coluna Note, e a
# data (que vinha junto do nome do evento) virou coluna propria.
# Os dois formatos continuam sendo lidos: iter_rows_new cuida do novo, o caminho
# antigo (iter_year_blocks + resolve_columns) serve pra BACKGROUNDS_OLDID.
# Until Nov 2026 each section had one table PER YEAR (===2024===) with 3 columns
# (Background | Pokemon | Event) and rowspan, the year coming from the heading.
# Now each section is ONE 5-column table with no year headings:
#   Event | Date | Background | Note | Pokemon
# Each row's year comes from the date cell's data-sort-value="YYYY-MM-DD", the
# background caption (once the text after the image) became the Note column, and
# the date (once part of the event name) became a column of its own.
# Both layouts are still read: iter_rows_new handles the new one, the old path
# (iter_year_blocks + resolve_columns) is kept for BACKGROUNDS_OLDID.
NEW_LAYOUT_RE = re.compile(r'data-sort-value\s*=\s*"\d{4}-\d{2}-\d{2}"')
SORT_VALUE_RE = re.compile(r'data-sort-value\s*=\s*"(\d{4})-\d{2}-\d{2}"')
CELL_ATTR_RE = re.compile(r'^\s*[A-Za-z-]+\s*=\s*"[^"]*"\s*\|(?!\|)')
YEAR_TAIL_RE = re.compile(r",\s*\d{4}\s*$")


def split_cells(line):
    """Celulas de uma linha de tabela: corta no '||' de nivel 0. Nao da pra
    cortar no '||' cru - {{I|Pikachu||60px|t=t}} tem um dentro, e cada linha de
    Pokemon viraria tres celulas tortas. Cells of a table line: splits on '||'
    at depth 0. A plain split on '||' can't work - {{I|Pikachu||60px|t=t}} has
    one inside, which would tear every Pokemon cell into pieces."""
    out, cur, i, depth = [], "", 0, 0
    while i < len(line):
        two = line[i:i + 2]
        if two in ("{{", "[["):
            depth += 1
            cur += two
            i += 2
            continue
        if two in ("}}", "]]"):
            depth = max(0, depth - 1)
            cur += two
            i += 2
            continue
        if two == "||" and depth == 0:
            out.append(cur)
            cur = ""
            i += 2
            continue
        cur += line[i]
        i += 1
    out.append(cur)
    return out


def parse_table_new(lines):
    """Linhas de UMA tabela -> lista de linhas, cada uma a lista das suas
    celulas. As celulas de uma linha podem vir todas juntas separadas por '||',
    uma por linha com '|' na frente, ou as duas coisas; linha sem '|' na frente
    continua a celula anterior (as listas de Pokemon quebram em varias linhas).
    Lines of ONE table -> list of rows, each the list of its cells. A row's
    cells may come inline separated by '||', one per line prefixed with '|', or
    both; a line with no leading '|' continues the previous cell (Pokemon lists
    are often broken over several lines)."""
    rows, cur = [], None
    for raw in lines:
        s = raw.strip()
        if s.startswith("{|"):
            continue
        if s.startswith("|}"):
            break
        if s.startswith("!"):
            continue
        if s.startswith("|-"):
            if cur:
                rows.append(cur)
            cur = []
            continue
        if cur is None:
            continue
        if s.startswith("|"):
            cur.extend(split_cells(s[1:]))
        elif cur:
            cur[-1] += "\n" + s
    if cur:
        rows.append(cur)
    return [r for r in rows if r]


def strip_cell_attrs(cell):
    """'data-sort-value="2026-11-17"|November 17' -> 'November 17'."""
    return CELL_ATTR_RE.sub("", cell or "", count=1).strip()


def iter_rows_new(section_text):
    for table_lines in find_tables(section_text):
        for cells in parse_table_new(table_lines):
            if len(cells) < 5:
                print("AVISO: linha com %d celulas ignorada / row with %d cells "
                      "skipped: %s" % (len(cells), len(cells),
                                       clean_wikitext(" | ".join(cells))[:90]))
                continue
            event_cell, date_cell, bg_cell, note_cell, pokemon_cell = cells[:5]
            date_text = clean_wikitext(strip_cell_attrs(date_cell))
            m = SORT_VALUE_RE.search(date_cell)
            yield {
                "bg": bg_cell,
                "note": first_piece(clean_wikitext(note_cell)),
                "event": clean_wikitext(strip_cell_attrs(event_cell)),
                "date": date_text,
                "pokemon": pokemon_cell,
                "year": int(m.group(1)) if m else None,
            }


def bg_files_from_cell(bg_cell, note):
    """(arquivo, legenda) por fundo da celula Background. Quase sempre uma
    imagem; quando tem duas, a segunda e a arte antiga ao lado da atual
    ('(old background - unused)') e nao conta como fundo.
    (file, caption) per background in the Background cell. Almost always one
    image; when there are two, the second is the superseded art shown next to
    the current one ('(old background - unused)'), which is not a background."""
    files = FILE_RE.findall(bg_cell or "")
    if not files:
        return []
    if len(files) == 1:
        fn = files[0].strip()
        return [(fn, note or name_from_filename(fn))]
    out = []
    for seg in re.split(r"(?=\[\[File:)", bg_cell)[1:]:
        fn = FILE_RE.match(seg).group(1).strip()
        tail = clean_wikitext(re.sub(r"\[\[File:[^\]]*\]\]", "", seg))
        if re.search(r"\bunused\b", tail, re.I):
            continue
        out.append((fn, note or name_from_filename(fn)))
    return out


# --------------------------------------------------------------- skeleton
def load_skeleton():
    with open(SKELETON_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def load_evolutions():
    with open(EVO_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def build_species_index(entries):
    idx = {}
    for e in entries:
        idx.setdefault(e["speciesEn"], []).append(e)
    return idx


def build_numform_index(entries):
    """(num, form) -> entradas SEM fantasia com essa forma (0, 1 ou 2 - o 2
    e o par M/F com o mesmo num+form). Mega e Gigamax ficam de fora: nao sao
    resultado de evolucao por doce, sao um estado a parte (Energia
    Mega/particulas Max) que qualquer exemplar do numero pode alcancar,
    independente de ter vindo de um background ou nao - nao tem "debut"
    ligado a uma linhagem especifica.
    (num, form) -> entries WITHOUT a costume at that form (0, 1, or 2 - the
    2 case is the M/F pair sharing the same num+form). Mega and Gigantamax
    are excluded: they aren't a candy-evolution outcome, they're a separate
    state (Mega Energy/Max particles) any specimen of that number can reach
    regardless of whether it came from a background - it has no "debut"
    tied to a specific lineage."""
    idx = {}
    for e in entries:
        if e.get("costumeEn"):
            continue
        flags = e.get("flags") or []
        if "mega" in flags or "gmax" in flags:
            continue
        key = (e["num"], e.get("regFormEn") or e.get("altFormEn") or "")
        idx.setdefault(key, []).append(e)
    return idx


def build_evo_index(evo_data):
    idx = {}
    for n in evo_data.get("chains", []):
        idx[(n["num"], n["form"])] = n
    return idx


def build_costume_index(entries):
    """texto do costumeEn -> {(num, form): [entradas]}. Uma fantasia como
    "Explorer" existe em varias especies (Eevee E TODAS AS EEVEELUTIONS,
    por exemplo) - isso e o que permite reconhecer "esta fantasia continua
    depois da evolucao" sem precisar de uma lista escrita a mao por
    especie. Lista (nao entrada unica) porque um par M/F pode compartilhar
    o mesmo (num, form).
    costumeEn text -> {(num, form): [entries]}. A costume like "Explorer"
    exists across several species (Eevee AND ALL its eeveelutions, for
    example) - that's what lets us recognize "this costume survives the
    evolution" without a hand-written per-species list. List (not a single
    entry) because an M/F pair can share the same (num, form)."""
    idx = {}
    for e in entries:
        c = e.get("costumeEn")
        if not c:
            continue
        key = (e["num"], e.get("regFormEn") or e.get("altFormEn") or "")
        idx.setdefault(c, {}).setdefault(key, []).append(e)
    return idx


def expand_forward_costume(num, form, costume_en, evo_idx, costume_idx):
    """Igual expand_forward, mas só segue uma aresta quando o alvo da
    evolução tem uma entrada com a MESMA fantasia (costumeEn idêntico) -
    a fantasia é o que autoriza continuar a cadeia (Sylveon com fantasia
    "Explorer" resolvida checa se Eevee "Explorer" -> Sylveon "Explorer"
    existe; se a próxima etapa não tiver a fantasia, a cadeia para ali,
    igual à regra geral de que fantasia não garante fantasia).
    Same as expand_forward, but only follows an edge when the evolution
    target has an entry with the SAME costume (identical costumeEn) - the
    costume is what authorizes continuing the chain (checks whether Eevee
    "Explorer" -> Sylveon "Explorer" exists; if the next stage doesn't
    have the costume, the chain stops there, same general rule that a
    costume isn't guaranteed to survive evolution)."""
    by_key = costume_idx.get(costume_en, {})
    seen = {(num, form)}
    out = []
    stack = [(num, form)]
    while stack:
        n, f = stack.pop()
        node = evo_idx.get((n, f))
        if not node:
            continue
        for t in node.get("evolvesTo", []):
            k2 = (t["num"], t.get("form", ""))
            if k2 in seen or k2 not in by_key:
                continue
            seen.add(k2)
            out.append(k2)
            stack.append(k2)
    return out


# Apelidos do Fandom para o texto de costumeEn/altFormEn/regFormEn da
# planilha, aplicados so no lado do "hint" (nunca no lado do esqueleto).
# Fandom shorthand for the sheet's costumeEn/altFormEn/regFormEn wording,
# applied only to the "hint" side (never to the skeleton side).
HINT_ALIASES = {"worlds": "worldchampionships"}

# Prefixos regionais que o Fandom as vezes cola no NOME em vez de mandar
# via ci= (ex.: "Alolan Vulpix" em vez de "Vulpix" + ci="Vulpix alolan").
# Regional prefixes Fandom sometimes glues onto the NAME instead of
# sending via ci= (e.g. "Alolan Vulpix" instead of "Vulpix" + ci="Vulpix alolan").
REGIONAL_NAME_PREFIXES = ["Alolan", "Galarian", "Hisuian", "Paldean"]


def norm(s):
    s = re.sub(r"[^a-z0-9]", "", s.lower())
    for k, v in HINT_ALIASES.items():
        s = s.replace(k, v)
    return s


def match_costume(species_name, ci_raw, candidates):
    """-> lista de entradas (0+). Uma fantasia/forma pode ter par M/F (ex.:
    Eevee "Explorer" tem 0133-00-00-05 E 0133-00-00-05+F) - o wiki não diz
    gênero, então os dois contam, mesma regra do match_pokemon pra
    entradas sem fantasia.
    -> list of entries (0+). A costume/form can have an M/F pair (e.g.
    Eevee "Explorer" has both 0133-00-00-05 AND 0133-00-00-05+F) - the
    wiki doesn't say gender, so both count, same rule as match_pokemon for
    costume-less entries."""
    hint = ci_raw.strip()
    if hint.lower().startswith(species_name.lower()):
        hint = hint[len(species_name):].strip()
    hint_n = norm(hint)
    if not hint_n:
        return []
    # Gigamax: a pagina nova escreve ci=Blastoise gigantamax onde a antiga
    # usava o parametro gigantamax=t (que este parser ignorava - a linha caia
    # na especie BASE, errado: o fundo e do exemplar Gigamax, que no GO e uma
    # entrada propria, 0009G). Nao e fantasia nem forma, e flag.
    # Gigantamax: the new page writes ci=Blastoise gigantamax where the old one
    # used the gigantamax=t parameter (which this parser ignored - the row fell
    # back to the BASE species, which is wrong: the background belongs to the
    # Gigantamax specimen, its own entry in GO, 0009G). It's a flag, not a
    # costume or a form.
    if hint_n in ("gigantamax", "gmax"):
        gmax = [e for e in candidates if "gmax" in (e.get("flags") or [])]
        if gmax:
            return gmax
    for field in ("costumeEn", "regFormEn", "altFormEn"):
        exact = [e for e in candidates if e.get(field) and norm(e[field]) == hint_n]
        if exact:
            return exact
    for field in ("costumeEn", "regFormEn", "altFormEn"):
        scored = []
        for e in candidates:
            v = e.get(field)
            if not v:
                continue
            vn = norm(v)
            if hint_n in vn or vn in hint_n:
                scored.append((len(vn), e))
        if scored:
            best_len = min(l for l, _ in scored)
            return [e for l, e in scored if l == best_len]
    return []


def match_pokemon(name, ci_raw, by_species):
    """-> (lista de entradas, erro). A lista tem mais de um item quando o
    Fandom nao especifica genero (ci_raw vazio) e a especie tem um par
    macho/femea com diferenca visual como entradas BASE separadas (ex.:
    Pikachu 0025 x 0025+F) - o template {{I|Pikachu||70px}} nao diz qual
    dos dois, entao os dois contam (mesma logica ja usada pra alvo de
    evolucao em build_numform_index/expand_forward).
    -> (list of entries, error). The list has more than one item when
    Fandom doesn't specify gender (empty ci_raw) and the species has a
    visually-different male/female pair as separate BASE entries (e.g.
    Pikachu 0025 vs 0025+F) - the {{I|Pikachu||70px}} template doesn't say
    which one, so both count (same logic already used for evolution
    targets in build_numform_index/expand_forward)."""
    candidates = by_species.get(name)
    if not candidates:
        # Fandom as vezes cola o prefixo regional no NOME em vez do ci=
        # (ver REGIONAL_NAME_PREFIXES). Tenta de novo sem o prefixo,
        # tratando-o como se fosse a forma pedida.
        for prefix in REGIONAL_NAME_PREFIXES:
            if name.startswith(prefix + " "):
                bare = name[len(prefix) + 1:]
                candidates = by_species.get(bare)
                if candidates:
                    name = bare
                    if not ci_raw:
                        ci_raw = prefix
                    break
        if not candidates:
            return None, "species-not-found"
    if ci_raw:
        matches = match_costume(name, ci_raw, candidates)
        if matches:
            return matches, None
        return None, "costume-not-found:%s" % ci_raw
    # Um "{{I|Pikachu||70px}}" sem ci= nunca quer dizer Mega/Gigamax -
    # mesma regra de build_numform_index (nao e resultado de evolucao,
    # nem de uma captura comum; estado a parte, sem "debut" de linhagem).
    # A plain "{{I|Pikachu||70px}}" with no ci= never means Mega/Gigantamax
    # - same rule as build_numform_index (not an evolution outcome, nor a
    # regular catch; a separate state with no lineage "debut").
    plain = [e for e in candidates
             if "mega" not in (e.get("flags") or []) and "gmax" not in (e.get("flags") or [])]
    base = [e for e in plain
            if not e.get("costumeEn") and not e.get("regFormEn") and not e.get("altFormEn")]
    if base:
        canon = [e for e in base if e.get("dexCanon")]
        if canon:
            # o resto do par (ex. a linha +F, que normalmente nao e
            # dexCanon) tambem entra quando existir.
            rest = [e for e in base if e not in canon]
            return canon + rest, None
        return base, None
    canon = [e for e in plain if e.get("dexCanon")]
    if canon:
        return canon, None
    if plain:
        return [plain[0]], None
    return [candidates[0]], None


def expand_forward(num, form, evo_idx):
    key = (num, form)
    seen = {key}
    out = []
    stack = [key]
    while stack:
        k = stack.pop()
        node = evo_idx.get(k)
        if not node:
            continue
        for t in node.get("evolvesTo", []):
            k2 = (t["num"], t.get("form", ""))
            if k2 in seen:
                continue
            seen.add(k2)
            out.append(k2)
            stack.append(k2)
    return out


# ---------------------------------------------------------------- datas
# Extrai a primeira data (mes+dia, ano opcional) de um texto de evento ja
# limpo por clean_wikitext, ex. "Triumph Together · August 23 - 30" ou
# "Road to Kalos · February 23 - February 27, 2026". Quando o texto nao
# tem ano explicito, usa o ano da secao (===YYYY=== de onde a linha veio).
# Extracts the first date (month+day, optional year) from an event text
# already cleaned by clean_wikitext, e.g. "Triumph Together · August 23 -
# 30" or "Road to Kalos · February 23 - February 27, 2026". When the text
# has no explicit year, uses the section year (===YYYY=== the row came from).
MONTH_NUM = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
    "July": 7, "August": 8, "September": 9, "October": 10, "November": 11,
    "December": 12,
}
_MONTHS_ALT = "|".join(MONTH_NUM)
EVENT_DATE_RE = re.compile(
    r"(?P<month>" + _MONTHS_ALT + r")\s+(?P<day>\d{1,2})"
    r"(?:\s*-\s*(?:(?:" + _MONTHS_ALT + r")\s+)?\d{1,2})?"
    r"(?:,\s*(?P<year>\d{4}))?"
)


def parse_event_date(event_text, fallback_year):
    m = EVENT_DATE_RE.search(event_text or "")
    if not m:
        return None
    year = int(m.group("year")) if m.group("year") else fallback_year
    month = MONTH_NUM[m.group("month")]
    day = int(m.group("day"))
    try:
        return "%04d-%02d-%02d" % (year, month, day)
    except ValueError:
        return None


# --------------------------------------------------------- curadoria manual
# Traducoes em PT, curadas a mao (o texto em ingles vem direto da tabela do
# Fandom - nomes proprios de time/versao/temporada nao tem traducao
# automatica confiavel). Cobre os 150 backgrounds catalogados em 2026-08-24;
# o que faltar cai no fallback (mesmo nome em ingles) e aparece no aviso
# final do script, pra curar quando sair background novo.
# PT translations, hand-curated (the English text comes straight from
# Fandom's table - team/version/season proper names don't have a reliable
# automatic translation). Covers the 150 backgrounds catalogued as of
# 2026-08-24; anything missing falls back to the English name and shows up
# in the script's final warning, to curate when a new background appears.
NAME_PT = {
    # ---- location ----
    "location-card-barcelona": "Barcelona, Espanha",
    "location-card-jeju": "Ilha de Jeju, Coreia do Sul",
    "location-card-las-vegas": "Las Vegas, EUA",
    "location-card-london": "Londres, Reino Unido",
    "location-card-mexico-city": "Cidade do México, México",
    "location-card-nyc": "Nova York, EUA",
    "location-card-osaka": "Osaka, Japão",
    "location-card-seoul": "Seul, Coreia do Sul",
    "location-card-bali": "Bali, Indonésia",
    "location-background-fukuoka": "Fukuoka, Japão",
    "location-background-hong-kong": "Hong Kong, China",
    "location-background-honolulu": "Honolulu, Havaí, EUA",
    "location-background-incheon": "Incheon, Coreia do Sul",
    "location-background-jakarta": "Jacarta, Indonésia",
    "location-background-mlb-miami-marlins": "LoanDepot Park, Miami, Flórida, EUA",
    "location-card-los-angeles": "Los Angeles, Califórnia",
    "location-card-madrid": "Madri, Espanha",
    "location-card-nyc-2024": "Nova York, EUA",
    "location-card-sendai": "Sendai, Japão",
    "location-card-surabaya": "Surabaya, Indonésia",
    "location-background-s-o-paulo": "São Paulo, Brasil",
    "location-background-mlb-seattle-mariners": "T-Mobile Park, Seattle, Washington, EUA",
    "location-card-tainan": "Tainan, Taiwan",
    "location-card-yogyakarta": "Yogyakarta, Indonésia",
    "location-background-pokelid-fukuoka": "Fukuoka, Japão",
    "location-background-mlb-milwaukee-brewers": "American Family Field, Milwaukee, Wisconsin, EUA",
    "location-background-city-safari-amsterdam": "Amsterdã, Holanda",
    "location-background-anaheim": "Anaheim, Califórnia, EUA",
    "location-background-city-safari-bangkok": "Bangkok, Tailândia",
    "location-background-road-trip-2025-berlin": "Berlim, Alemanha",
    "location-background-city-safari-buenos-aires": "Buenos Aires, Argentina",
    "location-background-city-safari-cancun": "Cancún, Quintana Roo, México",
    "location-background-mlb-arizona-diamondbacks": "Chase Field, Phoenix, Arizona, EUA",
    "location-background-mlb-new-york-mets": "Citi Field, Nova York, EUA",
    "location-background-road-trip-2025-cologne": "Colônia, Alemanha",
    "location-background-mlb-boston-red-sox": "Fenway Park, Boston, Massachusetts, EUA",
    "location-background-mlb-texas-rangers": "Globe Life Field, Arlington, Texas, EUA",
    "location-background-jangheung-water-festival": "Condado de Jangheung, Coreia do Sul",
    "location-background-jeju-island-stamp-rally": "Ilha de Jeju, Coreia do Sul",
    "location-background-jersey-city": "Jersey City, Nova Jersey, EUA",
    "location-background-road-trip-2025-london": "Londres, Reino Unido",
    "location-background-los-angeles": "Los Angeles, Califórnia",
    "location-background-road-trip-2025-manchester": "Manchester, Inglaterra",
    "location-background-city-safari-miami": "Miami, Flórida, EUA",
    "location-background-milan": "Milão, Itália",
    "location-background-mumbai": "Mumbai, Índia",
    "location-background-wild-area-nagasaki": "Nagasaki, Kyushu, Japão",
    "location-background-mlb-washington-nationals": "Nationals Park, Washington, D.C., EUA",
    "location-background-new-taipei-city": "Nova Taipé, Taiwan",
    "location-background-mlb-san-francisco-giants": "Oracle Park, São Francisco, Califórnia, EUA",
    "location-background-mlb-baltimore-orioles": "Oriole Park at Camden Yards, Baltimore, Maryland, EUA",
    "location-background-osaka-gofest-2025": "Osaka, Japão",
    "location-background-expo2025-starters": "Osaka, Kansai, Japão",
    "location-background-expo2025-pikachu": "Osaka, Kansai, Japão",
    "location-background-paris": "Paris, França",
    "location-background-road-trip-2025-paris": "Paris, França",
    "location-background-paris-2025": "Paris, França",
    "location-background-paris-2025-2": "Paris, França",
    "location-background-mlb-cleveland-guardians": "Progressive Field, Cleveland, Ohio, EUA",
    "location-background-mlb-chicago-white-sox": "Rate Field, Chicago, Illinois, EUA",
    "location-background-sajik-baseball-stadium": "Estádio de Beisebol de Sajik, Busan, Coreia do Sul",
    "location-background-santiago": "Santiago, Chile",
    "location-background-singapore": "Singapura",
    "location-background-springblossom2025": "Coreia do Sul",
    "location-background-nfl-arizona-cardinals": "State Farm Stadium, Glendale, Arizona, EUA",
    "location-background-mlb-tampa-bay-rays": "Steinbrenner Field, Tampa, Flórida, EUA",
    "location-background-osaka-2025": "Suita, Osaka, Japão",
    "location-background-city-safari-sydney": "Sydney, Austrália",
    "location-background-taipei-childrens-amusement-park":
        "Parque de Diversões Infantil Municipal de Taipé, Taiwan",
    "location-background-mlb-minnesota-twins": "Target Field, Minneapolis, Minnesota, EUA",
    "location-background-road-trip-2025-hague": "Haia, Holanda",
    "location-background-road-trip-2025-valencia": "Valência, Espanha",
    "location-background-city-safari-valencia": "Valência, Espanha",
    "location-background-city-safari-vancouver": "Vancouver, Colúmbia Britânica, Canadá",
    "location-background-pokelid-aichi": "Aichi, Japão",
    "location-background-national-trust-anglesey-abbey": "Anglesey Abbey, Cambridgeshire, Reino Unido",
    "location-background-go-fest-2026-chicago": "Chicago, Illinois, EUA",
    "location-background-national-trust-cliveden": "Cliveden, Buckinghamshire, Reino Unido",
    "location-background-cologne": "Colônia, Alemanha",
    "location-background-go-fest-2026-copenhagen": "Copenhague, Dinamarca",
    "location-background-national-trust-dunham-massey": "Dunham Massey, Grande Manchester, Reino Unido",
    "location-background-id-car-free-day": "Jacarta, Indonésia",
    "location-background-national-trust-killerton": "Killerton, Devon, Reino Unido",
    "location-background-los-angeles-2026": "Los Angeles, Califórnia, EUA",
    "location-background-npb-2026-chunichi-dragons": "Vantelin Dome Nagoya, Japão",
    "location-background-npb-2026-hiroshima-carp": "MAZDA Zoom-Zoom Stadium Hiroshima, Japão",
    "location-background-npb-2026-hokkaido-fighters": "ES CON FIELD HOKKAIDO, Kitahiroshima, Hokkaido, Japão",
    "location-background-npb-2026-koshien-hanshin-tigers": "Estádio Hanshin Koshien, Nishinomiya, Japão",
    "location-background-npb-2026-softbank-hawks": "Mizuho PayPay Dome Fukuoka, Japão",
    "location-background-pokemon-park":
        "PokéPark KANTO no Parque de Diversões Yomiuriland, em Inagi, Tóquio, Japão",
    "location-background-pokemoncenter-golab": "Laboratório Pokémon GO",
    "location-background-pyeongchang-winter-festival": "Pyeongchang, Coreia do Sul",
    "location-background-npb-2026-rakuten-eagles": "Rakuten Mobile Park Miyagi, Sendai, Japão",
    "location-background-rio-de-janeiro": "Rio de Janeiro, Brasil",
    "location-background-san-francisco": "São Francisco, Califórnia, EUA",
    "location-background-mlb-tampa-bay-rays-2": "Tropicana Field, St. Petersburg, Flórida, EUA",  # ver MANUAL_OVERRIDES
    "location-background-tainan-2026": "Tainan, Taiwan",
    "location-background-taipei-floral-picnic-2026": "Taipé, Taiwan",
    "location-background-nyc-2026": "Times Square, Nova York, EUA",
    "location-background-tokmun-koto": "TokMun Koto",
    "location-background-tokmun-minato": "TokMun Minato",
    "location-background-tokmun-shinagawa": "TokMun Shinagawa",
    "location-background-npb-2026-yomiuri-giants": "Tokyo Dome, Tóquio, Japão",
    "location-background-go-fest-2026-tokyo": "Tóquio, Japão",
    "location-background-npb-2026-yokohama-stadium": "Estádio de Yokohama, Naka-ku, Yokohama, Japão",
    "location-background-npb-2026-zozo-marine": "ZOZO Marine Stadium, Chiba, Japão",
    "location-background-npb-2026-seibu-lions": "Belluna Dome, Tokorozawa, Saitama, Japão",
    "location-background-npb-2026-orix-buffaloes": "Kyocera Dome Osaka, Japão",
    "location-background-npb-2026-tokyo-swallows": "Estádio Meiji Jingu, Tóquio, Japão",
    "location-background-npb-2026-mynavi-allstar": "NPB 2026 Mynavi AllStar",
    "location-background-rpj": "Red Pokémon Jet",
    "location-background-gpj": "Green Pokémon Jet",
    "location-background-bpj": "Blue Pokémon Jet",
    "location-background-pok-xciting-malaysia": "PokéXciting! Malásia",
    "location-background-pok-xciting-taiwan": "PokéXciting! Taiwan",
    "location-background-pok-xciting-singapore": "PokéXciting! Singapura",
    "location-background-pok-xciting-philippines": "PokéXciting! Filipinas",
    "location-background-city-safari-brisbane": "Brisbane, Austrália",
    "location-background-city-safari-marseille": "Marselha, França",
    "location-background-city-safari-munich": "Munique, Alemanha",
    "location-background-city-safari-lisbon": "Lisboa, Portugal",
    "location-background-city-safari-rio-de-janeiro": "Rio de Janeiro, Brasil",
    "location-background-city-safari-boston": "Boston, EUA",
    "location-background-wild-area-sendai": "Sendai, Miyagi, Japão",
    "location-background-wild-area-mexico-city": "Cidade do México, México",
    # os 6 museus da parceria com a ESA (out/2026 - abr/2027)
    "location-background-esa-science-museum-london": "Science Museum – Londres, Inglaterra",
    "location-background-esa-cite-de-espace": "Cité de l'espace – Toulouse, França",
    "location-background-esa-space-center-germany": "Deutsches Museum – Nuremberg, Alemanha",
    "location-background-esa-ciudad-de-las-artes": "Museu de les Ciències – Valência, Espanha",
    "location-background-esa-space-expo-nl": "Space Expo – Noordwijk, Holanda",
    "location-background-esa-euro-space-center": "Euro Space Center – Transinne, Bélgica",
    # ---- special ----
    "special-background-deccd2024": "Dia Comunitário de Dezembro de 2024",
    "special-background-gofest2024-radiance": "Pokémon GO Fest 2024: Radiância",
    "special-background-gofest2024-umbra": "Pokémon GO Fest 2024: Umbra",
    "special-background-gofest2024-wormhole": "Pokémon GO Fest 2024: Buraco de Minhoca",
    "special-background-gofest2024-wormhole-moon": "Pokémon GO Fest 2024: Buraco de Minhoca da Lua",
    "special-background-gofest2024-wormhole-sun": "Pokémon GO Fest 2024: Buraco de Minhoca do Sol",
    "special-background-gowildarea2024": "Pokémon GO Área Selvagem 2024",
    "special-background-instinct": "Equipe Instinto",
    "special-background-mystic": "Equipe Sabedoria",
    "special-background-valor": "Equipe Valor",
    "special-background-9th-anniversary": "9º Aniversário",
    "special-background-blackversion": "Versão Preta",
    "special-background-greyversion": "Fusão Preto e Branco",
    "special-background-delightfuldays": "Temporada de Dias Encantadores",
    "special-background-dualdestiny": "Temporada Destino Duplo",
    "special-background-enigma": "Enigma",
    "special-background-mightandmastery": "Temporada Força e Maestria",
    "special-background-observatory-exhibition-tour": "Observatório Astronômico Pokémon",
    "special-background-concierge": "Pokémon Concierge",
    "special-background-gofest-2025": "Pokémon GO Fest 2025: Antigos Recuperados",
    "special-background-max-finale": "Céu Dinamax",
    "special-background-wild-area-global-2025": "Pokémon GO Área Selvagem 2025",
    "special-background-wild-area-global-2026": "Pokémon GO Área Selvagem 2026",
    "special-background-duolingo": "Duolingo",
    "special-background-gofest-2025-shield": "Versão Escudo",
    "special-background-gofest-2025-sword": "Versão Espada",
    "special-background-tales-of-transformation": "Temporada Contos de Transformação",
    "special-background-whiteversion": "Versão Branca",
    "special-background-10th-anniversary": "10º Aniversário",
    "special-background-10th-anniversary-mewtwo": "10º Aniversário",
    "special-background-community-2026": "Dias Comunitários de 2026",
    "special-background-arraia-2026": "Arraiá 2026",
    "special-background-diamond": "Versão Diamante",
    "special-background-festival-of-colors-2026": "Festival das Cores 2026",
    "special-background-festival-of-lights-2026": "Festival das Luzes 2026",
    "special-background-gold": "Versão Ouro",
    "special-background-lego": "LEGO",
    "special-background-mega": "Mega Evolução",
    "special-background-pearl": "Versão Pérola",
    "special-background-pokopia": "Pokémon Pokopia",
    "special-background-ruby": "Versão Rubi",
    "special-background-sapphire": "Versão Safira",
    "special-background-silver": "Versão Prata",
    "special-background-x": "Versão X",
    "special-background-y": "Versão Y",
    "special-background-worlds-special-blue": "Campeonato Mundial de Pokémon 2026",
    "special-background-horizons": "Pokémon Horizontes",
    "special-background-dancing-in-the-moonlight-2026": "Dançando ao Luar 2026",
    "special-background-patterns-of-the-wild": "Padrões da Natureza",
    # 2026-11-03
    "special-background-dia-de-muertos-2026": "Día de Muertos 2026",
    "special-background-champions": "Celebração de Pokémon Champions",
    "location-background-2026-comic-con-malaga": "Málaga, Espanha",
    "location-background-nfl-arizona-cardinals-2026": "Arizona, EUA",
    "location-background-fc2026-seoul": "Seul, Coreia do Sul",
    "location-background-night-out-2026-la": "Los Angeles, Califórnia, EUA",
    "location-background-night-out-2026-london": "Londres, Reino Unido",
}

# Regras pras familias grandes que chegam em lote (um fundo por provincia,
# loja ou propriedade), no estilo das entradas curadas acima. NAME_PT ganha
# de qualquer regra. -> None quando nenhuma regra se aplica.
# Rules for the big families that arrive in bulk (one background per
# prefecture, store or property), in the style of the curated entries
# above. NAME_PT always wins over a rule. -> None when no rule applies.
JP_PLACE_PT = {"Tokyo": "Tóquio", "Kyoto": "Quioto"}


def rule_name_pt(bg_id, name):
    if bg_id.startswith("location-background-pokelid-") and name.endswith(", Japan"):
        place = name[:-len(", Japan")]
        return "%s, Japão" % JP_PLACE_PT.get(place, place)
    if bg_id.startswith("location-background-pokemoncenter-") and name.startswith("Pokémon Center"):
        return name  # nome da loja / store name
    if bg_id.startswith("location-background-national-trust-") and "Reino Unido" not in name:
        return name + ", Reino Unido"
    return None


# Sobrescreve nome (as vezes nos dois idiomas) e/ou imagem quando o texto
# ou a imagem que o Fandom tem no momento nao servem - curado a mao, caso a
# caso, com a fonte da correcao anotada.
# Overrides name (sometimes in both languages) and/or image when what
# Fandom currently has isn't good enough - hand-curated, case by case, with
# the source of the fix noted.
MANUAL_OVERRIDES = {
    # A coluna Note do Fandom traz o estadio de cada fundo da NPB 2026, menos
    # neste: diz so "Japan". Fica o nome que o jogo da ao evento (o All-Star
    # de 2026 foi em duas sedes), em vez de um pais como nome de fundo.
    # Fandom's Note column gives each NPB 2026 background's stadium, except
    # this one: it just says "Japan". Keeps the event's own name (the 2026
    # All-Star was played at two venues) instead of a country as a name.
    "location-background-npb-2026-mynavi-allstar": {
        "name": "NPB 2026 Mynavi AllStar",
        "namePt": "NPB 2026 Mynavi AllStar",
    },
    # Erro de digitacao na pagina do Fandom ("Yamaguch, Japan"): a prefeitura
    # e Yamaguchi, como nas outras 46 tampas. / Typo on the Fandom page
    # ("Yamaguch, Japan"): the prefecture is Yamaguchi, as on the other 46 lids.
    "location-background-pokelid-yamaguchi": {
        "name": "Yamaguchi, Japan",
        "namePt": "Yamaguchi, Japão",
    },
    # A celula do Fandom so tem "Special Background for Mewtwo during
    # Pokémon GO Fest 2026: Global" (o proprio texto de referencia da
    # imagem, nao um nome de verdade) e a imagem hospedada la ainda nao e
    # a arte final. leekduck.com/gofest/special-backgrounds confirma a
    # arte correta. Pedido pelo Gabriel em 2026-08-24.
    # The Fandom cell only has "Special Background for Mewtwo during
    # Pokémon GO Fest 2026: Global" (the image's own placeholder caption,
    # not a real name) and the image hosted there isn't the final art yet.
    # leekduck.com/gofest/special-backgrounds confirms the correct art.
    # Requested by Gabriel on 2026-08-24.
    "special-background-go-fest-2026-mewtwo": {
        "name": "GO Fest Global DNA",
        "namePt": "GO Fest Global DNA",
        # copia local da arte (antes hot-link do cdn.leekduck.com; 2026-11-11)
        # local copy of the art (was hot-linked from cdn.leekduck.com; 2026-11-11)
        "image": "assets/backgrounds/gofest-2026-mewtwo.jpg",
    },
    # Mesmo problema de nome cru (o texto da celula e literalmente
    # "[[Pokémon GO Fest 2026: Global]]: Raid Background") - a linha
    # inteira linka pro evento "Road of Legends", que e o nome de verdade.
    # Same raw-name problem (the cell text is literally "[[Pokémon GO Fest
    # 2026: Global]]: Raid Background") - the row links to the "Road of
    # Legends" event, which is the actual name.
    "special-background-road-of-legends": {
        "name": "Road of Legends",
        "namePt": "Caminho das Lendas",
    },
    # A imagem do Fandom pra esse background nao presta (card generico).
    # Usa a arte real de serebii.net/pokemongo/locationcard/th/communityday2026.jpg,
    # recortada uma vez (abaixo do "X" de marca d'agua, acima da barra
    # preta inferior) e commitada em assets/backgrounds/ - um hotlink
    # sempre serviria a imagem INTEIRA, sem o recorte. Pedido pelo Gabriel
    # em 2026-08-24.
    # Fandom's image for this background isn't good (generic card). Uses
    # the real art from serebii.net/pokemongo/locationcard/th/communityday2026.jpg,
    # cropped once (below the watermark "X", above the bottom black bar)
    # and committed to assets/backgrounds/ - a hotlink would always serve
    # the FULL image, without the crop. Requested by Gabriel on 2026-08-24.
    "special-background-community-2026": {
        "image": "assets/backgrounds/community-day-2026.jpg",
    },
    # O Fandom so tem placeholders genericos pra estes dois (Moonlight: colinas
    # sem lua, 512px; Worlds: degrade liso de 256px, ambos de quem subiu antes
    # do evento). Arte real de serebii.net/pokemongo/locationcard/moonlight.jpg
    # e .../pokemonworldchampionships2026.jpg, commitada em assets/backgrounds/
    # (sem marca d'agua, nao precisou recorte). Pedido pelo Gabriel em 2026-10-12.
    # Fandom only has generic placeholders for these two; real art from Serebii,
    # committed locally. Requested by Gabriel on 2026-10-12.
    "special-background-dancing-in-the-moonlight-2026": {
        "image": "assets/backgrounds/dancing-in-the-moonlight-2026.jpg",
    },
    "special-background-worlds-special-blue": {
        "image": "assets/backgrounds/worlds-2026-special.jpg",
    },
    # Mesmo caso: o Fandom ainda hospeda placeholders (Dia de Muertos: textura
    # rosa de papel amassado; Arraia: degrade laranja liso). Arte real de
    # serebii.net/pokemongo/locationcard/diademuertos2026.jpg e
    # .../pokemongoarraia2026.jpg (512px, sem marca d'agua nem barra preta;
    # dittobase.com confirma a mesma arte). Auditoria visual de 2026-11-11,
    # pedido pelo Gabriel.
    # Same case: Fandom still hosts placeholders (Dia de Muertos: pink crumpled
    # paper texture; Arraia: flat orange gradient). Real art from Serebii's
    # full-size locationcard files (512px, no watermark, no black bar; Ditto
    # Base shows the same art). Visual audit of 2026-11-11, requested by Gabriel.
    "special-background-dia-de-muertos-2026": {
        "image": "assets/backgrounds/dia-de-muertos-2026.jpg",
    },
    "special-background-arraia-2026": {
        "image": "assets/backgrounds/arraia-2026.jpg",
    },
    # O wiki copia "Steinbrenner Field" do background de 2025, mas a arte de
    # 2026 e o Tropicana Field (domo) - os Rays voltaram pra la na temporada
    # 2026 (mlb.com, "Rays Return to Tropicana Field"). Auditoria de 2026-11-11.
    # The wiki copies "Steinbrenner Field" from the 2025 background, but the
    # 2026 art is Tropicana Field (domed) - the Rays returned there for the
    # 2026 season (mlb.com, "Rays Return to Tropicana Field"). Audit of 2026-11-11.
    "location-background-mlb-tampa-bay-rays-2": {
        "name": "Tropicana Field, St. Petersburg, Florida, USA",
        "namePt": "Tropicana Field, St. Petersburg, Flórida, EUA",
    },
}

# Backgrounds "Special" que na pratica so saem em evento presencial de uma
# regiao especifica (mesmo classificados como "Special" pelo Fandom, nao
# "Location") - marcados a pedido do Gabriel em 2026-08-24, pra distinguir
# de especiais realmente globais na interface.
# "Special" backgrounds that in practice only came from an in-person event
# in one specific region (even though Fandom classifies them as "Special",
# not "Location") - flagged at Gabriel's request on 2026-08-24, to tell
# them apart from truly global specials in the UI.
REGION_EXCLUSIVE_IDS = {
    "special-background-arraia-2026",
    "special-background-festival-of-colors-2026",
    "special-background-lego",
    "special-background-observatory-exhibition-tour",
    # Gabriel, 2026-10-12: tambem so sairam regionalmente
    "special-background-patterns-of-the-wild",          # Indonesia
    "special-background-dancing-in-the-moonlight-2026",
    "special-background-dia-de-muertos-2026",           # evento regional do Mexico (2026-11-03)
    "special-background-festival-of-lights-2026",       # evento regional da India, como o Festival of Colors (2026-11-11)
}

# O Fandom lista Bulbasaur/Charmander/Squirtle SEM ci= na linha "Ultra
# Unlock: 10th Anniversary Edition" dos 3 backgrounds de time, junto com
# Raticate/Nidorino/Grimer/Gengar/Wobbuffet que TEM ci=...party (a mesma
# linha, o mesmo evento "chapeu de festa"). Confirmado pelo Gabriel: os
# 3 iniciais de Kanto tambem saem de Chapeu de Festa ali - o wiki so
# esqueceu o ci= deles. (bg_id, nome no wiki) -> ci forcado.
# Fandom lists Bulbasaur/Charmander/Squirtle with NO ci= on the "Ultra
# Unlock: 10th Anniversary Edition" row of the 3 team backgrounds,
# alongside Raticate/Nidorino/Grimer/Gengar/Wobbuffet which DO have
# ci=...party (the same row, the same "party hat" event). Confirmed by
# Gabriel: the 3 Kanto starters also come in Party Hat there - the wiki
# just forgot their ci=. (bg_id, wiki name) -> forced ci.
CI_OVERRIDES = {}
for _bg in ("special-background-valor", "special-background-mystic", "special-background-instinct"):
    for _species in ("Bulbasaur", "Charmander", "Squirtle"):
        CI_OVERRIDES[(_bg, _species)] = "%s party hat" % _species

# (nome, ci) exatamente como no template do Fandom -> (nome, ci) corrigidos,
# pra fantasias que o wiki escreve diferente do costumeEn da planilha (ex.:
# "Pikachu female spacesuit" = "Cosmog-themed spacesuit") ou com a fantasia
# colada no nome ({{I|Pikachu adventure||70px}}). Vale pra todos os
# backgrounds. O atualizador (skill update-pokemon-sites, backgrounds.py)
# lista o que nao casou; cada entrada nova aqui vai pro notes.html.
# (name, ci) exactly as in Fandom's template -> fixed (name, ci), for
# costumes the wiki spells differently from the sheet's costumeEn, or with
# the costume glued onto the name. Applies to every background.
TEMPLATE_FIXES = {
    # Pikachu fêmea do traje espacial (Worlds 2026, San Francisco) = 0025-00-00-94
    ("Pikachu", "Pikachu female spacesuit"): ("Pikachu", "Pikachu Cosmog-themed spacesuit"),
    # Confirmados pelo Gabriel / nas paginas dos eventos (2026-10-12):
    # Horizons = Charmander+ de oculos do Friede e Pikachu Capitao
    ("Charmander", "Charmander horizons"): ("Charmander", "Charmander Friede's goggles"),
    ("Charizard", "Charizard horizons"): ("Charizard", "Charizard Friede's goggles"),
    ("Pikachu", "Pikachu horizons"): ("Pikachu", "Pikachu Cap's hat"),
    # Lapras de laco (Water Festival)
    ("Lapras", "Lapras scarf"): ("Lapras", "Lapras Drip"),
    # Jeju Island Stamp Rally: form=Blue shirt (Citrus)
    ("Pikachu", "Pikachu teal"): ("Pikachu", "Pikachu Blue shirt (Citrus)"),
    # Pyeongchang 2026 "Snowflake beanie" = File:Pikachu winter.png, a touca de 2019
    ("Pikachu", "Pikachu winter"): ("Pikachu", "Pikachu Beanie"),
    # Patterns of the Wild: form=Batik shirt (fantasia colada no nome)
    ("Pikachu adventure", ""): ("Pikachu", "Pikachu Batik shirt"),
    ("Pikachu", "Pikachu adventure"): ("Pikachu", "Pikachu Batik shirt"),  # mesma, escrita com ci= (nov/2026)
}

# slug novo -> id antigo, quando o Fandom renomeia o ARQUIVO de um
# background ja publicado: o id e a chave das marcas dos visitantes
# ({ bgId: { pokemonId: 1 } } no localStorage), entao nunca pode mudar.
# new slug -> old id, for when Fandom renames an already-published
# background's FILE: the id keys visitors' saved marks, so it must not change.
BG_ID_ALIASES = {
}

# (bg_id, num) -> "both" (saiu normal E sombroso - dois pares
# independentes pra marcar, ver "+shadow" mais abaixo) ou "only" (SÓ saiu
# sombroso - marca a própria entrada, sem duplicar, porque não existe uma
# "normal" separada pra confundir). Tudo aqui é confirmado pelo Gabriel
# caso a caso, não é dedutível do wikitext do Fandom (que não fala de
# sombroso). Display-only: não afeta contagem, só o selo de canto (ver
# .bg-sprite-badge no site).
# (bg_id, num) -> "both" (came out both normal AND Shadow - two
# independent pairs to mark, see "+shadow" below) or "only" (ONLY came out
# Shadow - flags the entry itself, no duplicate, since there's no
# separate "normal" to disambiguate from). Everything here is confirmed
# by Gabriel case by case, not derivable from Fandom's wikitext (which
# doesn't mention Shadow at all). Display-only: doesn't affect counting,
# just the corner badge (see .bg-sprite-badge on the site).
SHADOW_ELIGIBLE = {}
# Ultra Unlock: 10th Anniversary Edition (as 3 abas de time) - Kanto
# Agua/Fogo/Grama e Hoenn saiam tanto normais quanto sombrosos; as outras
# geracoes de inicial nunca tiveram sombroso no jogo.
for _bg in ("special-background-valor", "special-background-mystic", "special-background-instinct"):
    for _num in (1, 2, 3, 4, 5, 6, 7, 8, 9, 252, 253, 254, 255, 256, 257, 258, 259, 260):
        SHADOW_ELIGIBLE[(_bg, _num)] = "both"
# Into the Wild 2025 / Pokémon GO Wild Area 2025: Global - Darkrai só
# saiu sombroso ali, ao contrario dos outros Pokemon do mesmo fundo.
SHADOW_ELIGIBLE[("special-background-wild-area-global-2025", 491)] = "only"

# bg_id -> [ID do esqueleto, ...] pra Pokemon que o Fandom simplesmente
# nao lista na linha (nao e um problema de ci= ou de parser - a tabela
# so nao menciona), confirmado pelo Gabriel. Sword/Shield Version listam
# só a forma Hero of Many Battles; a Crowned (destrancada ao vencer a
# Raid Battle correspondente) também saía com esses fundos.
# bg_id -> [skeleton ID, ...] for Pokemon the Fandom table simply doesn't
# list on the row at all (not a ci=/parser issue - the table just doesn't
# mention it), confirmed by Gabriel. Sword/Shield Version only list the
# Hero of Many Battles form; the Crowned one (unlocked by winning the
# matching Raid Battle) also came with these backgrounds.
EXTRA_POKEMON = {
    "special-background-gofest-2025-sword": ["0888-00-01"],
    "special-background-gofest-2025-shield": ["0889-00-01"],
}

# bg_id -> [(celula de Pokemon em wikitext, texto do evento)] - linhas que o
# Fandom ainda nao tem, afirmadas pelo Gabriel. Passam pelo MESMO caminho das
# linhas do wiki (casamento + evolucao pra frente + evento), entao Zorua leva
# Zoroark junto. Quando o wiki ganhar a linha, esta vira redundante (inofensiva).
# bg_id -> [(Pokemon cell as wikitext, event text)] - rows Fandom doesn't have
# yet, stated by Gabriel. They go through the SAME path as wiki rows (matching
# + forward evolution + event), so Zorua brings Zoroark along. Once the wiki
# gets the row this becomes redundant (harmless).
EXTRA_ROWS = {
    # Dia Comunitario do Zorua (10/10/2026) tambem deu o fundo de 2026 - o
    # wiki parou no Gible (13/09). Afirmado pelo Gabriel em 2026-10-12.
    "special-background-community-2026": [
        ("{{I|Zorua||70px|t=t}}", "October 2026 Community Day · October 10"),
        # Pawniard (21/11/2026) tambem - afirmado pelo Gabriel em 2026-11-03.
        ("{{I|Pawniard||70px|t=t}}", "November 2026 Community Day · November 21"),
    ],
}

# Fundos inteiros que o Fandom ainda nao tem (mesmo caminho das linhas do wiki:
# get_bg + add_row). Vazio desde 2026-11-18: o parser le a pagina ao vivo, e o
# Festival of Lights 2026 - o unico que estava aqui, por faltar na revisao fixa -
# voltou a vir do wiki.
# Whole backgrounds Fandom doesn't have yet (same path as wiki rows). Empty since
# 2026-11-18: the parser reads the live page, and Festival of Lights 2026 - the only
# one that was here, missing from the pinned revision - comes from the wiki again.
EXTRA_BACKGROUNDS = []

# (bg_id, texto do evento) a ignorar quando o wiki poe o evento no fundo errado.
# Vazio desde 2026-11-18: o unico caso (Festival of Lights 2026 listado no fundo do
# Festival of Colors) era da revisao fixa; a pagina ao vivo ja o poe no fundo certo.
# (bg_id, event text) to ignore when the wiki files an event under the wrong
# background. Empty since 2026-11-18: the only case (Festival of Lights 2026 listed
# under the Festival of Colors background) was the pinned revision's; the live page
# already files it under the right one.
DROP_EVENTS = set()

# (bg_id, num) -> True quando o brilhante daquele Pokemon especifico ainda
# NAO tinha sido lancado no momento em que ESSE background saiu (mesmo que
# o brilhante exista hoje) - confirmado pelo Gabriel caso a caso. O
# background continua existindo/listado, so fica impossivel de completar
# em brilhante -> sai do denominador de "fundos brilhantes possiveis" no
# site (nao so do numerador). pokemon[].shinyAvailable so aparece (false)
# nesses casos - ausente = disponivel, mesmo espirito de viaEvolution/
# viaShadow.
# (bg_id, num) -> True when that specific Pokemon's shiny had NOT been
# released yet at the time THIS background came out (even if the shiny
# exists today) - confirmed by Gabriel case by case. The background stays
# listed, it just becomes impossible to complete in shiny -> excluded from
# the site's "possible shiny backgrounds" denominator (not just the
# numerator). pokemon[].shinyAvailable only appears (false) in these
# cases - absent = available, same spirit as viaEvolution/viaShadow.
SHINY_UNAVAILABLE = {
    # Tauros de Paldea (forma Aquática) nao tinha brilhante lancado no
    # Brasil quando o background Arraiá 2026 saiu.
    ("special-background-arraia-2026", 128): True,
    # Lunala nao tinha brilhante lancado quando GO Fest 2024: Umbra saiu.
    ("special-background-gofest2024-umbra", 792): True,
}


# ------------------------------------------------------------------ main
def main():
    is_test = "--test" in sys.argv

    skeleton = load_skeleton()
    entries = skeleton["entries"]
    by_species = build_species_index(entries)
    numform_idx = build_numform_index(entries)
    costume_idx = build_costume_index(entries)
    evo_idx = build_evo_index(load_evolutions())
    by_id = {e["id"]: e for e in entries}

    try:
        wikitext = fetch_wikitext()
    except Exception as exc:
        sys.exit("Falha ao baixar a fonte / failed to download source:\n  %r" % exc)

    backgrounds = {}       # bg_id -> dict
    unmatched = []         # (bg_id, pk_name, ci, reason)

    def get_bg(bg_id, filename, name, type_, year):
        bg = backgrounds.get(bg_id)
        if bg is None:
            bg = {
                "id": bg_id, "type": type_, "name": name,
                "image": FILEPATH_BASE + urllib.parse.quote(filename),
                "_file": filename,
                "year": year, "events": [], "_dates": [], "pokemon": {},
            }
            backgrounds[bg_id] = bg
        elif year < bg["year"]:
            bg["year"] = year
        return bg

    def add_row(bg, bg_id, pokemon_cell, event_cell, year=None):
        event_text = clean_wikitext(event_cell or "")
        if (bg_id, event_text) in DROP_EVENTS:
            return
        if event_text and event_text not in bg["events"]:
            bg["events"].append(event_text)
        # data de cada evento com o ano da SUA secao: um fundo que volta anos depois
        # (Mexico City 2023 -> Dia de Muertos 2026) nao pode herdar o ano da 1a aparicao.
        # each event dated with ITS OWN section year: a background returning years later
        # must not inherit the year it first appeared in.
        d = parse_event_date(event_text, year or bg["year"])
        if d:
            bg["_dates"].append(d)

        for tpl_inner in POKEMON_TPL_RE.findall(pokemon_cell or ""):
            pk_name, ci = parse_pokemon_template(tpl_inner)
            pk_name, ci = TEMPLATE_FIXES.get((pk_name, ci), (pk_name, ci))
            ci = CI_OVERRIDES.get((bg_id, pk_name), ci)
            entries, err = match_pokemon(pk_name, ci, by_species)
            if not entries:
                unmatched.append((bg_id, pk_name, ci, err))
                continue
            for entry in entries:
                if entry["id"] not in bg["pokemon"]:
                    bg["pokemon"][entry["id"]] = {
                        "id": entry["id"], "num": entry["num"], "viaEvolution": False
                    }
                else:
                    # listado no wiki ganha de "chegou pela evolucao de outro da linha"
                    # (Horizons lista Charmander E Charizard; Charmander vinha primeiro)
                    # listed on the wiki beats "reached by evolving another listed one"
                    bg["pokemon"][entry["id"]]["viaEvolution"] = False
                costume = entry.get("costumeEn")
                form = entry.get("regFormEn") or entry.get("altFormEn") or ""
                flags = entry.get("flags") or []
                if "mega" in flags or "gmax" in flags:
                    # Mega/Gigamax nao evolui (o estado desfaz antes), entao a
                    # linha para aqui: Pikachu Gigamax nao leva Raichu junto.
                    # A Mega/Gigantamax doesn't evolve (the state ends first),
                    # so the chain stops here: Gigantamax Pikachu must not drag
                    # Raichu along.
                    continue
                if not costume:
                    targets = expand_forward(entry["num"], form, evo_idx)
                    target_pool = numform_idx
                else:
                    # só continua a cadeia enquanto a MESMA fantasia
                    # existir na proxima etapa (ex.: Eevee "Explorer"
                    # -> as 8 eeveelutions "Explorer" - a maioria das
                    # fantasias NAO faz isso, e por isso o default
                    # continua sendo parar; ver build_costume_index).
                    targets = expand_forward_costume(
                        entry["num"], form, costume, evo_idx, costume_idx)
                    target_pool = costume_idx.get(costume, {})
                for (tnum, tform) in targets:
                    for te in target_pool.get((tnum, tform), []):
                        if te["id"] not in bg["pokemon"]:
                            bg["pokemon"][te["id"]] = {
                                "id": te["id"], "num": te["num"], "viaEvolution": True
                            }

    sections = [
        ("special", SECTION_SPECIAL, [SECTION_LOCATION] + SECTION_END_MARKERS),
        ("location", SECTION_LOCATION, SECTION_END_MARKERS),
    ]
    for type_, start_marker, end_markers in sections:
        section_text = extract_section(wikitext, start_marker, end_markers)
        if NEW_LAYOUT_RE.search(section_text):
            rows = list(iter_rows_new(section_text))
            # Ano de estreia de cada fundo = menor ano das suas linhas. A pagina
            # antiga so escrevia o ano no texto do evento quando ele era DIFERENTE
            # do titulo da secao (o ano de estreia); a nova escreve sempre. Pra o
            # texto do evento continuar igual ao de antes (e os eventos ja gravados
            # em backgrounds.json nao mudarem todos de uma vez), tiro o ano das
            # linhas do ano de estreia e mantenho nas que voltaram depois.
            # Each background's debut year = the lowest year among its rows. The old
            # page only wrote the year into the event text when it DIFFERED from the
            # section heading (the debut year); the new page always writes it. To keep
            # the event text as it was (and not change every event already recorded
            # in backgrounds.json at once), the year is dropped on rows from the
            # debut year and kept on the ones that came back later.
            first_year = {}
            for r in rows:
                for filename, _name in bg_files_from_cell(r["bg"], r["note"]):
                    bg_id = slugify(filename)
                    bg_id = BG_ID_ALIASES.get(bg_id, bg_id)
                    if r["year"] and (bg_id not in first_year
                                      or r["year"] < first_year[bg_id]):
                        first_year[bg_id] = r["year"]
            for r in rows:
                for filename, name in bg_files_from_cell(r["bg"], r["note"]):
                    bg_id = slugify(filename)
                    bg_id = BG_ID_ALIASES.get(bg_id, bg_id)
                    year = r["year"] or first_year.get(bg_id)
                    date_text = r["date"]
                    if year and first_year.get(bg_id) == year:
                        date_text = YEAR_TAIL_RE.sub("", date_text)
                    event_text = " · ".join(
                        x for x in (r["event"], date_text) if x)
                    add_row(get_bg(bg_id, filename, name, type_, year),
                            bg_id, r["pokemon"], event_text, year)
            continue
        for year, block_text in iter_year_blocks(section_text):
            for table_lines in find_tables(block_text):
                raw_rows = parse_table(table_lines)
                for bg_cell, pokemon_cell, event_cell in resolve_columns(raw_rows):
                    files = FILE_RE.findall(bg_cell or "")
                    if not files:
                        continue
                    if len(files) == 1:
                        found = [(files[0].strip(), bg_display_name(bg_cell, files[0].strip()))]
                    else:
                        # Varios fundos na MESMA linha (tabela aninhada na celula, ex.: os 6
                        # museus da parceria com a ESA, 2026) - mesmos Pokemon e evento, cada
                        # imagem e um fundo proprio com a legenda que vem logo depois dela.
                        # Several backgrounds on ONE row (a table nested in the cell, e.g. the
                        # six ESA partnership museums, 2026) - same Pokemon and event, each
                        # image is its own background, captioned by the text right after it.
                        found = []
                        for seg in re.split(r"(?=\[\[File:)", bg_cell)[1:]:
                            fn = FILE_RE.match(seg).group(1).strip()
                            caption = bg_display_name(seg.strip().rstrip("-").strip(), fn)
                            # arte antiga ao lado da atual: "(old background - unused)"
                            # superseded art shown next to the current one
                            if re.search(r"\bunused\b", caption, re.I):
                                continue
                            found.append((fn, caption))
                    for filename, name in found:
                        bg_id = slugify(filename)
                        bg_id = BG_ID_ALIASES.get(bg_id, bg_id)
                        add_row(get_bg(bg_id, filename, name, type_, year), bg_id, pokemon_cell, event_cell, year)

    for xb in EXTRA_BACKGROUNDS:
        bg_id = slugify(xb["file"])
        bg_id = BG_ID_ALIASES.get(bg_id, bg_id)
        add_row(get_bg(bg_id, xb["file"], xb["name"], xb["type"], xb["year"]),
                bg_id, xb["pokemon"], xb["event"], xb["year"])

    for bg_id, rows in EXTRA_ROWS.items():
        bg = backgrounds.get(bg_id)
        if not bg:
            print("AVISO: EXTRA_ROWS %s nao existe no wiki / not on the wiki" % bg_id)
            continue
        for row in rows:
            add_row(bg, bg_id, row[0], row[1], row[2] if len(row) > 2 else None)

    for bg_id, extra_ids in EXTRA_POKEMON.items():
        bg = backgrounds.get(bg_id)
        if not bg:
            continue
        for eid in extra_ids:
            entry = by_id.get(eid)
            if not entry:
                print("AVISO: EXTRA_POKEMON %s -> %s nao existe no esqueleto" % (bg_id, eid))
                continue
            if entry["id"] not in bg["pokemon"]:
                bg["pokemon"][entry["id"]] = {
                    "id": entry["id"], "num": entry["num"], "viaEvolution": False
                }

    direct = resolve_image_urls([bg["_file"] for bg in backgrounds.values()])
    out_list = []
    untranslated = []
    for bg in backgrounds.values():
        b2 = dict(bg)
        b2["image"] = direct.get(b2.pop("_file"), bg["image"])
        dates = b2.pop("_dates")
        b2["pokemon"] = sorted(bg["pokemon"].values(), key=lambda p: p["num"])
        dupes = []
        for p in b2["pokemon"]:
            mode = SHADOW_ELIGIBLE.get((bg["id"], p["num"]))
            if mode == "both":
                # Duplica, nao marca em cima: normal E sombroso saem os
                # dois, entao precisam de marcas independentes - o
                # "+shadow" no final do id (mesma ideia do "+F"/"+S" ja
                # usados no site) da uma chave de Store diferente sem
                # inventar um ID de esqueleto que nao existe.
                dupes.append({"id": p["id"] + "+shadow", "num": p["num"],
                               "viaEvolution": p["viaEvolution"], "viaShadow": True})
            elif mode == "only":
                # So sombroso saiu - marca a propria entrada, sem duplicar
                # (nao existe uma "normal" separada pra essa captura).
                p["viaShadow"] = True
            if SHINY_UNAVAILABLE.get((bg["id"], p["num"])):
                p["shinyAvailable"] = False
        if dupes:
            b2["pokemon"] = sorted(b2["pokemon"] + dupes, key=lambda p: p["num"])
        b2["debut"] = min(dates) if dates else None

        override = MANUAL_OVERRIDES.get(bg["id"], {})
        if "name" in override:
            b2["name"] = override["name"]
        if "image" in override:
            b2["image"] = override["image"]
        if "namePt" in override:
            b2["namePt"] = override["namePt"]
        elif bg["id"] in NAME_PT:
            b2["namePt"] = NAME_PT[bg["id"]]
        elif rule_name_pt(bg["id"], b2["name"]):
            b2["namePt"] = rule_name_pt(bg["id"], b2["name"])
        else:
            b2["namePt"] = b2["name"]
            untranslated.append(bg["id"])

        b2["regionExclusive"] = bg["id"] in REGION_EXCLUSIVE_IDS
        out_list.append(b2)

    # Mais novo primeiro (mesma ordem da Linha do Tempo); sem data
    # reconhecida cai por ultimo dentro do proprio ano, pelo nome.
    # Newest first (same order as the Timeline); anything without a
    # recognized date sorts last within its own year, by name.
    out_list.sort(key=lambda b: (b["debut"] or "%04d-00-00" % b["year"], b["name"]), reverse=True)

    out = {
        "generated": datetime.now().replace(microsecond=0).isoformat(),
        "source": API_URL,
        "_doc": {
            "pt": "Backgrounds (planos de fundo colecionaveis) de Pokemon GO. "
                  "id = nome do arquivo de imagem no Fandom, normalizado (e o "
                  "identificador estavel - o texto exibido as vezes se repete "
                  "entre backgrounds diferentes). pokemon[].viaEvolution=true "
                  "significa que a entrada nao apareceu na tabela do Fandom - "
                  "foi adicionada porque uma entrada listada evolui pra ela "
                  "(data/evolutions.json), respeitando a forma. Fantasias "
                  "(costumeEn preenchido) so expandem quando a MESMA fantasia "
                  "existe na proxima etapa da evolucao (ver build_costume_index) "
                  "- na maioria dos casos isso nao existe e a cadeia para ali.",
            "en": "Pokemon GO's collectible summary-page backgrounds. id = the "
                  "Fandom image filename, normalized (the stable identifier - "
                  "the displayed text sometimes repeats across different "
                  "backgrounds). pokemon[].viaEvolution=true means the entry "
                  "wasn't in the Fandom table - it was added because a listed "
                  "entry evolves into it (data/evolutions.json), respecting "
                  "form. Costumes (costumeEn set) only expand when the SAME "
                  "costume exists at the next evolution stage (see "
                  "build_costume_index) - in most cases it doesn't and the "
                  "chain stops there.",
        },
        "backgrounds": out_list,
    }

    total_pokemon = sum(len(b["pokemon"]) for b in out_list)
    n_special = sum(1 for b in out_list if b["type"] == "special")
    n_location = sum(1 for b in out_list if b["type"] == "location")
    n_no_debut = sum(1 for b in out_list if not b["debut"])
    print("Backgrounds: %d especiais/special, %d de local/location, %d vinculos pokemon/pokemon links"
          % (n_special, n_location, total_pokemon))
    if n_no_debut:
        print("AVISO: %d background(s) sem data de estreia reconhecida no texto do evento "
              "(entraram so pelo ano da secao) / background(s) with no recognized debut date "
              "in the event text (only the section year was used):"
              % n_no_debut)
        for b in out_list:
            if not b["debut"]:
                print("  %s — %s" % (b["id"], b["events"]))
    if untranslated:
        print("\nAVISO: %d background(s) sem traducao em PT em NAME_PT (usando o nome em "
              "ingles) / background(s) without a PT translation in NAME_PT (using the "
              "English name):" % len(untranslated))
        for bid in untranslated:
            print("  " + bid)

    if unmatched:
        by_reason = {}
        for bg_id, pk_name, ci, err in unmatched:
            by_reason.setdefault(err, []).append("%s (%s)%s" % (pk_name, bg_id, (" ci=" + ci) if ci else ""))
        print("\nAVISO: %d entradas de Pokemon nao casaram com o esqueleto / "
              "did not match the skeleton:" % len(unmatched))
        for reason, items in sorted(by_reason.items()):
            print("  %s (%d):" % (reason, len(items)))
            for it in items[:15]:
                print("    " + it)
            if len(items) > 15:
                print("    ... e mais %d / and %d more" % (len(items) - 15, len(items) - 15))

    if is_test:
        print("\n--- TEST MODE: 3 primeiros backgrounds / first 3 backgrounds ---")
        print(json.dumps(out_list[:3], indent=2, ensure_ascii=False))
        print("\nNada foi gravado (--test). / Nothing was written (--test).")
        return

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    size_kb = os.path.getsize(OUT_PATH) / 1024
    print("\nOK -> %s (%.0f KB)" % (OUT_PATH, size_kb))


if __name__ == "__main__":
    main()
